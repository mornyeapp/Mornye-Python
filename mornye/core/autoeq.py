"""Headphone corrections from AutoEq (Jaakko Pasanen, MIT License).

A public collection of measurements and the equalizer filters that even them
out. Only its list of models and the profile of a chosen one are read, from a
fixed address; the list is kept in the data folder and works offline. The
network is asked only when the user opens the picker.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import re
import tempfile
import time
import unicodedata
from collections.abc import Mapping
from pathlib import Path
from typing import NamedTuple
from urllib.parse import quote, unquote

import httpx

from .http import NetworkManager
from .loop_runner import run_sync
from .native_player import parse_filter_list
from .paths import data_path

logger = logging.getLogger(__name__)

SITE_URL = "https://github.com/jaakkopasanen/AutoEq"
RESULTS_URL = "https://raw.githubusercontent.com/jaakkopasanen/AutoEq/master/results/"
MAX_INDEX_BYTES = 8 * 1024 * 1024
MAX_PROFILE_BYTES = 64 * 1024
FRESH_FOR_S = 30 * 24 * 3600
TIMEOUT_S = 20.0
MAX_RESULTS = 50

#: The rigs that agree best with a real ear come first.
_TRUSTED = (
    "oratory1990",
    "crinacle on GRAS 43AG-7",
    "Rtings on Bruel & Kjaer 5128",
    "crinacle on Bruel & Kjaer 4620",
    "crinacle on 711",
    "Rtings on HMS II.3",
    "Innerfidelity",
    "Headphone.com Legacy",
    "Super Review",
)
_LINE = re.compile(r"^- \[(.+?)\]\(\./(\S+)\) by (.+)$")


class AutoEqError(ValueError):
    """AutoEq could not be read; the message is for the user."""


class Entry(NamedTuple):
    """One measurement of one model."""

    name: str
    source: str
    rig: str
    #: The profile's folder under results/, decoded.
    path: str
    #: The name as the search compares it.
    plain: str
    #: The same without the first word, the maker.
    model: str
    words: frozenset[str]
    rank: int


def plain_name(text: str) -> str:
    """Small letters and digits alone, without accents."""
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(c for c in decomposed.casefold() if c.isalnum())


def _words(text: str) -> frozenset[str]:
    decomposed = unicodedata.normalize("NFKD", text)
    whole = "".join(c for c in decomposed if not unicodedata.combining(c))
    return frozenset(filter(None, map(plain_name, re.split(r"[\W_]+", whole))))


def _safe_path(link: str) -> str | None:
    """The folder a link of the list names, or None if it leads elsewhere."""
    path = unquote(link)
    if any(c in path for c in ":\\?#") or any(ord(c) < 32 for c in path):
        return None
    if any(part in ("", ".", "..") for part in path.split("/")):
        return None
    return path


def parse_index(text: str) -> list[Entry]:
    """The measurements of AutoEq's results/INDEX.md."""
    entries: list[Entry] = []
    for line in text.splitlines():
        match = _LINE.match(line)
        if not match:
            continue
        path = _safe_path(match[2])
        if path is None:
            continue
        name = match[1].replace("\u200b", "").strip()
        by = match[3].strip()
        source, _, rig = by.partition(" on ")
        rank = _TRUSTED.index(by) if by in _TRUSTED else len(_TRUSTED)
        model = plain_name(name.partition(" ")[2])
        entries.append(
            Entry(name, source, rig, path, plain_name(name), model, _words(name), rank)
        )
    return entries


def search(entries: list[Entry], query: str) -> list[Entry]:
    """The measurements with every word of `query`. The model named exactly
    comes first (with or without its maker), then names holding the words
    whole, then names beginning with them; each model's measurements from
    the most trusted."""
    words = [w for w in (plain_name(w) for w in str(query).split()) if w]
    if not words:
        return []
    whole = "".join(words)
    asked = _words(str(query))

    def tier(e: Entry) -> int:
        if whole in (e.plain, e.model):
            return 0
        if asked <= e.words:
            return 1
        if e.plain.startswith(whole) or e.model.startswith(whole):
            return 2
        return 3 if whole in e.plain else 4

    found = [e for e in entries if all(w in e.plain for w in words)]
    found.sort(key=lambda e: (tier(e), e.name.casefold(), e.rank))
    return found[:MAX_RESULTS]


#: Words a system adds around a headset's own name, and names any device has.
_PROFILE_WORDS = re.compile(r"\s*\b(stereo|hands-free( ag audio)?|headset)\b\s*$", re.I)
_ANY_DEVICE = frozenset(
    "audio bluetooth buds earbuds earphone earphones headphone headphones "
    "headset speaker speakers stereo wireless".split()
)


def suggested_query(output: Mapping[str, object] | None) -> str:
    """What to prefill the search with for this output; "" for no idea.
    Only a suggestion: a correction is never chosen by itself."""
    if not output or output.get("kind") == "builtin":
        return ""
    name = str(output.get("name") or "").strip()
    inside = re.search(r"\((.+)\)\s*$", name)  # Windows: "Headphones (WH-1000XM4)"
    if inside and plain_name(name[: inside.start()]) in _ANY_DEVICE:
        name = inside[1]
    name = re.sub(r"^.+?['’]s\s+", "", name)  # "Sam's AirPods"
    previous = None
    while previous != name:
        previous, name = name, _PROFILE_WORDS.sub("", name).strip()
    return "" if plain_name(name) in _ANY_DEVICE else name


# ── Network ──────────────────────────────────────────────────────────────────


async def _read(url: str, limit: int) -> bytes:
    client = await NetworkManager.get_async_client_safe()
    async with client.stream(
        "GET", url, follow_redirects=False, timeout=TIMEOUT_S
    ) as response:
        if response.status_code != 200:
            raise AutoEqError(f"AutoEq answered HTTP {response.status_code}.")
        data = bytearray()
        async for chunk in response.aiter_bytes():
            data += chunk
            if len(data) > limit:
                raise AutoEqError("AutoEq's answer is too large.")
        return bytes(data)


async def _read_within(url: str, limit: int) -> bytes:
    return await asyncio.wait_for(_read(url, limit), TIMEOUT_S * 2)


def fetch(url: str, limit: int) -> bytes:
    """`url`, at most `limit` bytes. Waits on the shared loop: not for use
    from a coroutine."""
    try:
        return run_sync(_read_within(url, limit))
    except (httpx.HTTPError, OSError, TimeoutError) as exc:
        raise AutoEqError("GitHub could not be reached.") from exc


# ── The kept list ────────────────────────────────────────────────────────────

_parsed: tuple[tuple, list[Entry]] | None = None


def index_file() -> Path:
    return data_path("autoeq-index.md")


def kept_index() -> tuple[list[Entry], float] | None:
    """The list on disk and its age in seconds, without any network."""
    global _parsed
    path = index_file()
    try:
        stat = path.stat()
        stamp = (str(path), stat.st_mtime_ns, stat.st_size)
        if _parsed is None or _parsed[0] != stamp:
            _parsed = (stamp, parse_index(path.read_text(encoding="utf-8")))
    except (OSError, UnicodeError):
        return None
    if not _parsed[1]:
        return None
    return _parsed[1], time.time() - stat.st_mtime


def _keep(data: bytes) -> None:
    path = index_file()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".autoeq-", dir=str(path.parent))
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(data)
            os.replace(tmp, path)
        finally:
            with contextlib.suppress(FileNotFoundError):
                os.unlink(tmp)
    except OSError:
        logger.warning("Could not keep the AutoEq list", exc_info=True)


def load_index() -> list[Entry]:
    """The list, fetched when there is none or it is over 30 days old; a
    failed refresh leaves the old one in use. Only for the picker."""
    kept = kept_index()
    if kept and 0 <= kept[1] < FRESH_FOR_S:
        return kept[0]
    try:
        data = fetch(RESULTS_URL + "INDEX.md", MAX_INDEX_BYTES)
        entries = parse_index(data.decode("utf-8", "replace"))
        if not entries:
            raise AutoEqError("AutoEq's list could not be read.")
    except AutoEqError:
        if kept:
            return kept[0]
        raise
    _keep(data)
    return entries


def profile_url(path: str) -> str:
    folder = path.rsplit("/", 1)[-1]
    return f"{RESULTS_URL}{quote(path)}/{quote(folder + ' ParametricEQ.txt')}"


def correction(entry: Entry) -> list[dict]:
    """The filters of `entry`'s profile. Its Preamp is not used: the level
    comes from the whole chain (core/native_player.py)."""
    data = fetch(profile_url(entry.path), MAX_PROFILE_BYTES)
    try:
        _, filters = parse_filter_list(data.decode("utf-8", "replace"))
    except ValueError as exc:
        raise AutoEqError("This profile could not be read.") from exc
    filters = [f for f in filters if f["enabled"] and f["gain"] != 0]
    if not filters:
        raise AutoEqError("This profile has no filters.")
    return filters
