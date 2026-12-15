"""Which installed Flacora extensions have a newer version, the way
Flacora itself says so (src/extension_updates.rs upstream).

The versions come from the public feed Flacora reads. It is information
only: a newer package is downloaded and installed by hand, like any other.
"""

from __future__ import annotations

import hashlib
import html
import json
import re
import threading
import time
from pathlib import Path
from typing import Any

from packaging.version import InvalidVersion, Version

FEED_URL = (
    "https://gist.githubusercontent.com/afkarxyz/62556be30c357c1e8cf02e8c546ea059"
    "/raw/extension-updates.json"
)
#: Where the packages are published (Flacora's "Get Extensions on Rentry").
EXTENSIONS_URL = "https://rentry.org/flacora"
MAX_BYTES = 128 * 1024
#: A feed read is kept this long, so opening Extensions does not fetch it
#: every time.
CACHE_SECONDS = 6 * 60 * 60

_lock = threading.Lock()
_cache: tuple[float, dict[str, Version]] | None = None


class FeedError(Exception):
    """The feed could not be read or understood."""


def _version(raw: Any) -> Version:
    text = str(raw or "").strip()
    if text[:1] in ("v", "V"):
        text = text[1:]
    return Version(text)


def identity_fingerprint(identity: str) -> str:
    """Flacora's fingerprint of an id: the feed can name an extension
    that changed its id by the SHA-256 of the old one."""
    return hashlib.sha256(identity.strip().lower().encode("utf-8")).hexdigest()


def parse(data: bytes) -> dict[str, Version]:
    """``{id: version}``, plus ``{"sha256:<fingerprint>": version}`` for
    each legacy fingerprint. Entries that are not valid are skipped; the
    feed fails only when nothing in it was."""
    from . import flacora

    try:
        feed = json.loads(data)
    except ValueError:
        raise FeedError("The extension version feed is invalid.") from None
    if not isinstance(feed, dict) or not isinstance(feed.get("extensions"), dict):
        raise FeedError("The extension version feed is invalid.")
    if feed.get("schema_version") != 1:
        raise FeedError("The extension version feed uses an unsupported format.")
    entries = feed["extensions"]
    versions: dict[str, Version] = {}
    first_error = ""
    for ext_id, entry in entries.items():
        if not flacora._ID_RE.fullmatch(str(ext_id)) or not isinstance(entry, dict):
            first_error = first_error or f"Invalid extension id {ext_id!r}."
            continue
        try:
            version = _version(entry.get("version"))
        except InvalidVersion:
            first_error = first_error or f"Invalid version for extension {ext_id}."
            continue
        versions[ext_id] = version
        for fingerprint in entry.get("legacy_fingerprints") or []:
            fp = str(fingerprint)
            if len(fp) == 64 and all(c in "0123456789abcdefABCDEF" for c in fp):
                versions[f"sha256:{fp.lower()}"] = version
    if entries and not versions and first_error:
        raise FeedError(first_error)
    return versions


def fetch(url: str = FEED_URL) -> dict[str, Version]:
    import httpx

    try:
        with httpx.Client(timeout=10.0, follow_redirects=True) as client:
            with client.stream("GET", url, headers={"Cache-Control": "no-cache"}) as r:
                if r.status_code != 200:
                    raise FeedError(
                        f"The extension version feed returned HTTP {r.status_code}."
                    )
                data = b""
                for chunk in r.iter_bytes():
                    data += chunk
                    if len(data) > MAX_BYTES:
                        raise FeedError("The extension version feed was too large.")
    except httpx.HTTPError:
        raise FeedError("Could not reach the extension version feed.") from None
    return parse(data)


def latest_versions(force: bool = False) -> dict[str, Version]:
    """The feed, from the cache when it is recent enough."""
    global _cache
    with _lock:
        if not force and _cache and time.monotonic() - _cache[0] < CACHE_SECONDS:
            return _cache[1]
    versions = fetch()
    with _lock:
        _cache = (time.monotonic(), versions)
    return versions


def newer(versions: dict[str, Version], ext_id: str, installed: str) -> str:
    """The feed's version when it is newer than ``installed``, else ""."""
    latest = versions.get(ext_id) or versions.get(
        f"sha256:{identity_fingerprint(ext_id)}"
    )
    if latest is None:
        return ""
    try:
        current = _version(installed)
    except InvalidVersion:
        return ""
    return str(latest) if latest > current else ""


# ── Where the packages are: the link and password on the Rentry page ──────
# The page links the package folder on Proton Drive and gives its password.
# Both are read from it, never written here, so a new link or password
# reaches Mornye on its own. The folder itself is end-to-end encrypted:
# Mornye opens it in the browser with the password copied, and the person
# downloads what they want.

_PROTON_LINK_RE = re.compile(
    r'href="(https://drive\.proton\.me/urls/[A-Za-z0-9]{6,64}(?:#[A-Za-z0-9_-]{1,64})?)"'
)
_PASSWORD_RE = re.compile(
    r"Password\s*(?:<br\s*/?>)?\s*<code>([^<]{1,128})</code>", re.I
)
_source_cache: tuple[float, dict[str, str]] | None = None


def parse_source(page: str) -> dict[str, str]:
    """``{"url", "password"}`` from the Rentry page's HTML; "" for what is
    not there. Only a Proton Drive share link is taken as the url."""
    link = _PROTON_LINK_RE.search(page)
    password = _PASSWORD_RE.search(page)
    return {
        "url": html.unescape(link.group(1)) if link else "",
        "password": html.unescape(password.group(1)).strip() if password else "",
    }


def package_source(force: bool = False) -> dict[str, str]:
    """Where to download the packages: the Proton Drive folder and its
    password, or the Rentry page itself when it cannot be read."""
    global _source_cache
    import httpx

    with _lock:
        if (
            not force
            and _source_cache
            and time.monotonic() - _source_cache[0] < CACHE_SECONDS
        ):
            return _source_cache[1]
    source = {"url": "", "password": ""}
    try:
        with httpx.Client(timeout=10.0, follow_redirects=True) as client:
            r = client.get(EXTENSIONS_URL, headers={"User-Agent": "Mozilla/5.0"})
            if r.status_code == 200 and len(r.content) <= 1024 * 1024:
                source = parse_source(r.text)
    except httpx.HTTPError:
        pass
    if not source["url"]:
        return {"url": EXTENSIONS_URL, "password": ""}
    with _lock:
        _source_cache = (time.monotonic(), source)
    return source


# ── Packages already downloaded ───────────────────────────────────────────
# A package for one of the updates, sitting in the Downloads folder, is
# offered for installation (with a click: never installed on its own).

#: How old a download may be to be offered.
RECENT_SECONDS = 7 * 24 * 60 * 60
_manifest_cache: dict[tuple[str, int, int], tuple[str, str, str]] = {}


def downloads_dir() -> Path:
    return Path.home() / "Downloads"


def _package_identity(path: Path) -> tuple[str, str, str] | None:
    """(id, version, name) of a package, cached by path, size and mtime."""
    from . import flacora

    try:
        st = path.stat()
    except OSError:
        return None
    key = (str(path), st.st_size, int(st.st_mtime))
    if key not in _manifest_cache:
        try:
            m = flacora.read_package_manifest(path)
        except (OSError, flacora.FlacoraError, ValueError):
            return None
        _manifest_cache[key] = (m.id, m.version, m.name)
    return _manifest_cache[key]


def downloaded_packages(
    updates: dict[str, str], folder: Path | None = None
) -> dict[str, dict[str, Any]]:
    """``{id: {"path", "file", "version", "name"}}``: for each update, the
    newest recent package in ``folder`` that is that extension at the
    newer version or later."""
    from . import flacora

    folder = folder or downloads_dir()
    found: dict[str, dict[str, Any]] = {}
    if not updates:
        return found
    try:
        candidates = [
            p
            for p in folder.iterdir()
            if p.suffix.lower() in flacora.PACKAGE_SUFFIXES and p.is_file()
        ]
    except OSError:
        return found
    now = time.time()
    for path in candidates:
        try:
            if now - path.stat().st_mtime > RECENT_SECONDS:
                continue
        except OSError:
            continue
        identity = _package_identity(path)
        if identity is None:
            continue
        ext_id, version, name = identity
        wanted = updates.get(ext_id)
        if not wanted:
            continue
        try:
            if _version(version) < _version(wanted):
                continue
            best = found.get(ext_id)
            if best and _version(best["version"]) >= _version(version):
                continue
        except InvalidVersion:
            continue
        found[ext_id] = {
            "path": str(path),
            "file": path.name,
            "version": version,
            "name": name,
        }
    return found


def available_updates(force: bool = False) -> dict[str, str]:
    """``{id: newer version}`` for the installed extensions that have one.
    One that needs a newer package format already says so on its own, as
    in Flacora, so it is left out here."""
    from . import flacora

    versions = latest_versions(force)
    updates = {}
    for installed in flacora.load_installed():
        m = installed.manifest
        if m.requires_update:
            continue
        latest = newer(versions, m.id, m.version)
        if latest:
            updates[m.id] = latest
    return updates
