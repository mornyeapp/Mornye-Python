"""Podcast episodes downloaded on their own, within a space limit.

For each show with auto-download on, the newest episodes not played yet
(:data:`DEFAULT_KEEP` of them, or as chosen) are kept on disk under
``<download folder>/Podcasts/<show>/``, so they play offline and without
waiting. An episode played to the end is removed when *Remove played
episodes* is on; one that falls out of the newest few, or whose show is
unfollowed or no longer auto-downloaded, is removed too. The space limit
caps everything downloaded: the oldest episodes are the first left out.

What is on disk is kept in the spoken-word state (core/spoken.py) under
``downloads`` (episode key → file), the choices under ``auto_download``.
Only files inside the podcasts folder are ever removed.
"""

from __future__ import annotations

import json
import logging
import os
import re
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlparse

from . import spoken, transcripts
from .paths import data_path

logger = logging.getLogger(__name__)

DEFAULT_KEEP = 3
MAX_KEEP = 50
DEFAULT_MAX_MB = 2000
MIN_MAX_MB = 50
MAX_MAX_MB = 1_000_000
#: The largest single episode taken: a feed pointing at a huge file is not
#: allowed to fill the disk.
MAX_EPISODE_BYTES = 2 << 30
CHUNK = 256 * 1024
_EXTENSIONS = {
    "audio/mpeg": ".mp3",
    "audio/mp3": ".mp3",
    "audio/mp4": ".m4a",
    "audio/x-m4a": ".m4a",
    "audio/aac": ".aac",
    "audio/ogg": ".ogg",
    "audio/opus": ".opus",
    "audio/flac": ".flac",
    "audio/wav": ".wav",
    "audio/x-wav": ".wav",
}
_KNOWN_SUFFIXES = {".mp3", ".m4a", ".aac", ".ogg", ".opus", ".flac", ".wav", ".m4b"}
_TOO_LARGE = "The episode is larger than the space left."
#: An episode counts as played in its last 30 seconds (api_mixins/spoken.py),
#: while it still plays: its file stays this long after it was last heard.
PLAYED_GRACE_MS = 15 * 60 * 1000

_runs: dict[str, threading.Lock] = {}
_runs_lock = threading.Lock()


def defaults() -> dict[str, Any]:
    return {
        "shows": [],
        "keep": DEFAULT_KEEP,
        "max_mb": DEFAULT_MAX_MB,
        "delete_played": True,
    }


def _bounded(value: Any, low: int, high: int, default: int) -> int:
    if isinstance(value, bool):
        return default
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    return max(low, min(high, number))


def settings(state: dict[str, Any]) -> dict[str, Any]:
    """The auto-download choices in `state`, each within its limits."""
    raw = state.get("auto_download")
    raw = raw if isinstance(raw, dict) else {}
    out = defaults()
    shows = raw.get("shows")
    if isinstance(shows, list):
        out["shows"] = [s for s in dict.fromkeys(shows) if isinstance(s, str) and s]
    out["keep"] = _bounded(raw.get("keep"), 1, MAX_KEEP, DEFAULT_KEEP)
    out["max_mb"] = _bounded(raw.get("max_mb"), MIN_MAX_MB, MAX_MAX_MB, DEFAULT_MAX_MB)
    if isinstance(raw.get("delete_played"), bool):
        out["delete_played"] = raw["delete_played"]
    return out


def downloads(state: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Episode key → the file it was downloaded to."""
    raw = state.get("downloads")
    if not isinstance(raw, dict):
        return {}
    return {k: v for k, v in raw.items() if isinstance(v, dict) and v.get("path")}


def usage(state: dict[str, Any]) -> dict[str, int]:
    have = downloads(state)
    return {
        "episodes": len(have),
        "bytes": sum(int(v.get("bytes") or 0) for v in have.values()),
    }


def folder(base: str | Path) -> Path:
    return Path(base).expanduser() / "Podcasts"


def episode_folders() -> set[Path]:
    """The ``Podcasts`` folders that hold a downloaded episode of any account,
    under the download folder of today or an earlier one."""
    folders: set[Path] = set()
    for file in data_path().glob("spoken*.json"):  # core/spoken.py
        try:
            state = json.loads(file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        for entry in downloads(state if isinstance(state, dict) else {}).values():
            # <folder>/<show>/<episode>
            parents = Path(str(entry["path"])).parents
            if len(parents) > 1 and parents[1].name.casefold() == "podcasts":
                folders.add(parents[1])
    return folders


def local_path(state: dict[str, Any], key: str) -> str:
    """The file a downloaded episode is in, when it is still there."""
    entry = downloads(state).get(key)
    if entry and Path(entry["path"]).is_file():
        return str(entry["path"])
    return ""


def _safe_name(text: str, fallback: str) -> str:
    name = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', " ", text or "")
    name = re.sub(r"\s+", " ", name).strip(" .")[:80].strip(" .")
    return name or fallback


def _inside(path: Path, root: Path) -> bool:
    try:
        return path.resolve().is_relative_to(root.resolve())
    except (OSError, ValueError):
        return False


# ── Planning ─────────────────────────────────────────────────────────────────


def plan(
    state: dict[str, Any], now_ms: int | None = None
) -> tuple[list[tuple[dict, dict]], list[str]]:
    """(episodes to download as (show, episode), keys of files to remove).

    Pure: it only reads `state`, so it can be checked without a disk or a
    network. The space limit is applied to the files on disk here (when it
    was lowered); :func:`run` keeps to it while downloading.
    """
    cfg = settings(state)
    have = downloads(state)
    progress = state.get("progress") or {}
    podcasts = state.get("podcasts") or {}
    played = {k for k, v in progress.items() if isinstance(v, dict) and v.get("played")}
    now = spoken.now_ms() if now_ms is None else now_ms
    just_heard = {
        k
        for k in played
        if now - int(progress[k].get("updated_ms") or 0) < PLAYED_GRACE_MS
    }

    wanted: list[tuple[dict, dict]] = []
    for show_id in cfg["shows"]:
        show = podcasts.get(show_id)
        if not isinstance(show, dict):
            continue
        fresh = [
            e
            for e in show.get("episodes") or []
            if isinstance(e, dict) and e.get("key") and e["key"] not in played
        ]
        wanted.extend((show, e) for e in fresh[: cfg["keep"]])
    wanted_keys = {e["key"] for _, e in wanted}

    remove = [
        key
        for key in have
        if key not in wanted_keys
        # Heard, but kept by choice.
        and not (key in played and not cfg["delete_played"])
        # Heard a moment ago: it may still be playing.
        and key not in just_heard
    ]

    budget = cfg["max_mb"] * 1024 * 1024
    kept = [k for k in have if k not in remove]
    used = sum(int(have[k].get("bytes") or 0) for k in kept)
    if used > budget:
        # Over the limit already (it was lowered): the oldest files go first,
        # and nothing new is fetched this time.
        for key in sorted(kept, key=lambda k: have[k].get("published_ms") or 0):
            if used <= budget:
                break
            used -= int(have[key].get("bytes") or 0)
            remove.append(key)
        return [], remove
    # Newest first: the oldest are what the space limit leaves out.
    to_get = sorted(
        ((s, e) for s, e in wanted if e["key"] not in have),
        key=lambda se: se[1].get("published_ms") or 0,
        reverse=True,
    )
    return to_get, remove


# ── Doing it ─────────────────────────────────────────────────────────────────

#: (url, target file, most bytes allowed) → bytes written.
Fetcher = Callable[[str, Path, int], int]


def _suffix(url: str, kind: str) -> str:
    suffix = Path(urlparse(url).path).suffix.lower()
    if suffix in _KNOWN_SUFFIXES:
        return suffix
    return _EXTENSIONS.get((kind or "").split(";")[0].strip().lower(), ".mp3")


def fetch_to_file(
    url: str, target: Path, limit: int, *, allow_private: bool = True
) -> int:
    """Streams `url` into `target` through a temporary file; returns its
    size. Raises SpokenError past `limit` bytes or on any failure."""
    import requests

    tmp = target.with_name(target.name + ".part")
    for _ in range(6):
        parts = urlparse(url)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise spoken.SpokenError("Only http and https addresses can be read.")
        if not allow_private and not spoken._public_host(parts.hostname):
            raise spoken.SpokenError("That address is not on the internet.")
        try:
            resp = requests.get(
                url,
                headers={"User-Agent": spoken.USER_AGENT},
                timeout=(spoken.TIMEOUT_S, 60),
                stream=True,
                allow_redirects=False,
            )
        except requests.RequestException as exc:
            raise spoken.SpokenError(f"Could not reach {parts.hostname}.") from exc
        with resp:
            if resp.status_code in (301, 302, 303, 307, 308):
                url = urljoin(url, resp.headers.get("location", ""))
                continue
            if resp.status_code >= 400:
                raise spoken.SpokenError(
                    f"{parts.hostname} answered {resp.status_code}."
                )
            size = 0
            try:
                with tmp.open("wb") as out:
                    for chunk in resp.iter_content(CHUNK):
                        size += len(chunk)
                        if size > limit:
                            raise spoken.SpokenError(_TOO_LARGE)
                        out.write(chunk)
                os.replace(tmp, target)
            except (OSError, requests.RequestException) as exc:
                tmp.unlink(missing_ok=True)
                raise spoken.SpokenError(f"The download stopped: {exc}") from exc
            except spoken.SpokenError:
                tmp.unlink(missing_ok=True)
                raise
            return size
    raise spoken.SpokenError("Too many redirects.")


def _remove_file(path: str, root: Path) -> None:
    file = Path(path)
    if not _inside(file, root):
        logger.warning("[podcasts] not removing %s: outside %s", path, root)
        return
    try:
        file.unlink(missing_ok=True)
        parent = file.parent
        if parent != root and _inside(parent, root) and not any(parent.iterdir()):
            parent.rmdir()
    except OSError:
        logger.debug("[podcasts] could not remove %s", path, exc_info=True)


def forget(state: dict[str, Any], show_id: str, base: str | Path) -> None:
    """Takes `show_id` out of auto-download and deletes its files at once: a
    run that is on would not get to them. Changes `state`; the caller holds
    ``spoken._lock`` and saves."""
    cfg = settings(state)
    cfg["shows"] = [s for s in cfg["shows"] if s != show_id]
    state["auto_download"] = cfg
    have = downloads(state)
    for key in [k for k, v in have.items() if v.get("show_id") == show_id]:
        _remove_file(str(have.pop(key)["path"]), folder(base))
    state["downloads"] = have


def run(
    owner: str,
    base: str | Path,
    *,
    allow_private: bool = True,
    fetcher: Fetcher | None = None,
) -> dict[str, Any]:
    """Removes what is no longer wanted and downloads what is missing.

    One run at a time per account: a call while one runs returns at once
    with ``busy``. `fetcher` replaces the network in tests.
    """
    with _runs_lock:
        lock = _runs.setdefault(owner, threading.Lock())
    if not lock.acquire(blocking=False):
        return {"busy": True, "downloaded": 0, "removed": 0, "errors": []}
    try:
        return _run(owner, folder(base), allow_private, fetcher)
    finally:
        lock.release()


def _run(
    owner: str, root: Path, allow_private: bool, fetcher: Fetcher | None
) -> dict[str, Any]:
    with spoken._lock:
        state = spoken.load(owner)
        to_get, remove = plan(state)
        have = downloads(state)
        for key in remove:
            entry = have.pop(key, None)
            if entry:
                _remove_file(str(entry["path"]), root)
        state["downloads"] = have
        spoken.save(owner, state)
        budget = settings(state)["max_mb"] * 1024 * 1024

    def network(url: str, target: Path, limit: int) -> int:
        return fetch_to_file(url, target, limit, allow_private=allow_private)

    get = fetcher or network
    downloaded, errors = 0, []
    for show, ep in to_get:
        with spoken._lock:
            used = usage(spoken.load(owner))["bytes"]
        room = min(MAX_EPISODE_BYTES, budget - used)
        if room <= 0:
            break
        show_dir = root / _safe_name(str(show.get("title") or ""), str(show["id"]))
        stem = _safe_name(str(ep.get("title") or ""), "Episode")
        suffix = _suffix(str(ep.get("url") or ""), str(ep.get("type") or ""))
        target = show_dir / f"{stem} [{ep['key'][-8:]}]{suffix}"
        try:
            show_dir.mkdir(parents=True, exist_ok=True)
            size = get(str(ep["url"]), target, room)
        except (spoken.SpokenError, OSError) as exc:
            errors.append(f"{ep.get('title') or 'Episode'}: {exc}")
            if str(exc) == _TOO_LARGE:
                break
            continue
        with spoken._lock:
            state = spoken.load(owner)
            # Unfollowed or turned off while it downloaded: not kept.
            if show["id"] not in settings(state)["shows"]:
                _remove_file(str(target), root)
                continue
            have = downloads(state)
            have[ep["key"]] = {
                "path": str(target),
                "bytes": size,
                "show_id": show["id"],
                "published_ms": ep.get("published_ms") or 0,
                "downloaded_ms": spoken.now_ms(),
            }
            state["downloads"] = have
            spoken.save(owner, state)
        downloaded += 1
        # Its transcript too, to be there offline.
        try:
            transcripts.load(
                owner,
                show["id"],
                ep,
                show.get("language", ""),
                allow_private=allow_private,
            )
        except Exception as exc:  # whatever it is, the downloads go on
            logger.warning("[podcasts] no transcript for %s: %s", ep["key"], exc)
    return {
        "busy": False,
        "downloaded": downloaded,
        "removed": len(remove),
        "errors": errors,
    }
