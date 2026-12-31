"""network_library.py — a Player library read straight from SMB or WebDAV.

core/network_paths.py opens a share through the OS mount (and
core/share_mount.py mounts it when it can). This module is the other route,
for when there is no mount at all: Docker, a Linux box without GVFS, a share
that will not mount, or a WebDAV server. It speaks to the server itself,
with the account of a saved network destination (Settings ▸ Network
destinations), the same profiles downloads are delivered to:

* ``smb://nas/Music/Albums`` uses the saved SMB destination for that server
  and share (any subfolder of it);
* ``https://nas.example/dav/Music`` uses the saved WebDAV destination whose
  URL it lies under.

A library file is named by its key, which is what the Player stores and
passes back: ``smb://host/share/Artist/Album/01 Song.flac`` (path segments
as they are, never percent-decoded, so a ``#`` or ``%`` in a name survives),
or the file's WebDAV URL.

Tags and covers are read over the network without copying the file (SMB
reads only the bytes the tag parser asks for). Playing, the tag editor and
the analysis need a real file: :func:`materialize` copies the track once
into the playback cache, and :func:`write_back` sends an edited copy back,
replacing the original only once it has arrived whole.

Saving a destination is the user granting access to it, as mounting a share
is for the mounted route: only paths under a saved destination are allowed.
"""

from __future__ import annotations

import contextlib
import hashlib
import logging
import ntpath
import os
import posixpath
import shutil
import threading
import uuid
from collections.abc import Callable
from dataclasses import dataclass, replace
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

logger = logging.getLogger(__name__)

#: The copies made for playback and editing are kept up to this size in all;
#: the least recently used go first.
CACHE_LIMIT_BYTES = 2 * 1024**3
_COPY_CHUNK = 1024 * 1024


def is_remote(path: Any) -> bool:
    """Whether `path` is a library key this module serves (not a local path)."""
    text = str(path or "").strip().lower()
    return text.startswith(("smb://", "cifs://", "http://", "https://"))


def _is_smb(key: str) -> bool:
    return key.lower().startswith(("smb://", "cifs://"))


# ---------------------------------------------------------------------------
# Keys
# ---------------------------------------------------------------------------


def smb_key(host: str, share: str, parts: tuple[str, ...] | list[str]) -> str:
    return "smb://" + "/".join((host, share, *parts))


def _smb_split(key: str) -> tuple[str, str, tuple[str, ...]]:
    """host, share, path parts of an SMB key, segments left as written."""
    body = key.split("://", 1)[1]
    segments = [s for s in body.split("/") if s]
    if len(segments) < 2:
        raise ValueError("An SMB library path names a server and a share.")
    host = segments[0].rsplit("@", 1)[-1].lower()
    if any(s in {".", ".."} or "\\" in s for s in segments[1:]):
        raise ValueError("The library path contains an unsafe component.")
    return host, segments[1], tuple(segments[2:])


def canonical_root(raw: str) -> str:
    """The key for a library folder the user typed (``smb://u@NAS/Music%20A``
    becomes ``smb://nas/Music A``); WebDAV URLs lose a trailing slash."""
    text = (raw or "").strip().strip("'\"")
    if _is_smb(text):
        from .network_paths import parse_share_ref

        ref = parse_share_ref(text)
        if ref is None:
            raise ValueError("An SMB library path names a server and a share.")
        if any(p in {".", ".."} for p in ref.rest):
            raise ValueError("The library path contains an unsafe component.")
        return smb_key(ref.host, ref.share, ref.rest)
    return text.rstrip("/")


def display_name(key: str) -> str:
    """The file name of a key, for titles and formats."""
    if _is_smb(key):
        return key.rstrip("/").rsplit("/", 1)[-1]
    return unquote(urlsplit(key).path.rstrip("/").rsplit("/", 1)[-1])


# ---------------------------------------------------------------------------
# Sources: a saved destination and its backend
# ---------------------------------------------------------------------------


class NetworkLibraryError(RuntimeError):
    """Safe to show: no credentials, says what to do."""


@dataclass
class _Source:
    profile: Any
    backend: Any


_sources: dict[str, _Source] = {}
_sources_lock = threading.Lock()


def _profiles() -> list[Any]:
    from .network_destinations import DESTINATIONS

    out = []
    for entry in DESTINATIONS.list():
        profile = DESTINATIONS.get(str(entry.get("id", "")))
        if profile is not None:
            out.append(profile)
    return out


def _under_url(key: str, base: str) -> bool:
    k, b = urlsplit(key), urlsplit(base)
    if (k.scheme.lower(), k.netloc.lower()) != (b.scheme.lower(), b.netloc.lower()):
        return False
    kp, bp = unquote(k.path).rstrip("/"), unquote(b.path).rstrip("/")
    return kp == bp or kp.startswith(bp + "/")


def profile_for(key: str) -> Any | None:
    """The saved destination `key` lies under, or None."""
    from .network_destinations import SMBProfile, WebDAVProfile
    from .share_mount import same_host

    try:
        profiles = _profiles()
    except Exception:
        return None
    if _is_smb(key):
        try:
            host, share, _parts = _smb_split(key)
        except ValueError:
            return None
        for profile in profiles:
            if (
                isinstance(profile, SMBProfile)
                and same_host(profile.host, host)
                and profile.share.lower() == share.lower()
            ):
                return profile
        return None
    candidates = [
        p
        for p in profiles
        if isinstance(p, WebDAVProfile) and _under_url(key, p.url.rstrip("/"))
    ]
    # The deepest collection wins when two saved destinations nest.
    return max(candidates, key=lambda p: len(p.url), default=None)


def is_known(key: str) -> bool:
    """Whether `key` lies under a saved destination (no connection made)."""
    try:
        if _is_smb(key):
            _smb_split(key)
        return profile_for(key) is not None
    except Exception:
        return False


def saved_libraries(mounted: list[Any] | None = None) -> list[dict[str, str]]:
    """The saved SMB and WebDAV destinations as library picks: the folder
    downloads are delivered to, which is where the music is. A share the
    computer has already mounted is left out (it is listed as mounted)."""
    from .network_destinations import SMBProfile, WebDAVProfile
    from .share_mount import same_host

    try:
        profiles = _profiles()
    except Exception:
        return []
    picks = []
    for profile in profiles:
        sub = [p for p in (profile.subdirectory or "").split("/") if p]
        if isinstance(profile, SMBProfile):
            if any(
                same_host(m.host, profile.host)
                and m.share.lower() == profile.share.lower()
                for m in mounted or []
            ):
                continue
            url = smb_key(profile.host, profile.share, sub)
        elif isinstance(profile, WebDAVProfile):
            from urllib.parse import quote

            url = "/".join([profile.url.rstrip("/"), *(quote(p, safe="") for p in sub)])
        else:
            continue
        picks.append({"label": profile.name, "url": url, "type": profile.type})
    return picks


def no_destination_message(key: str) -> str:
    if _is_smb(key):
        return (
            "To open this share without mounting it, save it first in Settings ▸ "
            "Network destinations (SMB, same server and share, with its account)."
        )
    return (
        "To open this WebDAV folder, save it first in Settings ▸ Network "
        "destinations (WebDAV, with its URL and account)."
    )


def _source(key: str, owner: str = "") -> _Source:
    from .network_destinations import DESTINATIONS, DestinationError, SMBBackend
    from .webdav import WebDAVBackend

    profile = profile_for(key)
    if profile is None:
        raise NetworkLibraryError(no_destination_message(key))
    with _sources_lock:
        cached = _sources.get(profile.id)
        if cached is not None and cached.profile == profile:
            return cached
    try:
        password = DESTINATIONS.credentials(profile, owner=owner)
    except DestinationError as exc:
        raise NetworkLibraryError(str(exc)) from None
    # The whole share or collection: a library may sit anywhere in it, not
    # only in the subfolder downloads are delivered to.
    whole = replace(profile, subdirectory="")
    if _is_smb(key):
        backend: Any = SMBBackend(whole, profile.username, password)
    else:
        backend = WebDAVBackend(whole, profile.username, password)
    source = _Source(profile, backend)
    with _sources_lock:
        _sources[profile.id] = source
    return source


def forget_sources() -> None:
    """Drops the open connections (a destination was edited or removed)."""
    with _sources_lock:
        _sources.clear()


def _unc(source: _Source, key: str) -> str:
    from .network_destinations import _unc_host

    _host, _share, parts = _smb_split(key)
    base = rf"\\{_unc_host(source.profile.host)}\{source.profile.share}"
    return ntpath.join(base, *parts) if parts else base


# ---------------------------------------------------------------------------
# Listing and reading
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class RemoteFile:
    key: str
    size: int
    mtime_ns: int


def _mtime_ns(value: Any) -> int:
    if isinstance(value, (int, float)):
        return int(float(value) * 1_000_000_000)
    if isinstance(value, str) and value:
        with contextlib.suppress(Exception):
            return int(parsedate_to_datetime(value).timestamp() * 1_000_000_000)
    return 0


def list_audio(
    root: str,
    *,
    owner: str = "",
    on_found: Callable[[int], None] | None = None,
) -> list[RemoteFile]:
    """The audio files under the library folder `root`, sorted, hidden folders
    left out (as core/library_scan.iter_audio_files does locally)."""
    from .network_destinations import DestinationError

    key = canonical_root(root)
    source = _source(key, owner)
    backend_type = type(source.backend)
    user, password = source.backend.username, source.backend.password
    found: list[RemoteFile] = []
    try:
        if _is_smb(key):
            _host, share, parts = _smb_split(key)
            listing = replace(source.profile, subdirectory="/".join(parts))
            backend = backend_type(listing, user, password)
            base = backend.root
            for item in backend.list_audio_files():
                rel = ntpath.relpath(item["path"], base)
                rel_parts = tuple(p for p in rel.split("\\") if p and p != ".")
                found.append(
                    RemoteFile(
                        smb_key(
                            source.profile.host,
                            source.profile.share,
                            (*parts, *rel_parts),
                        ),
                        int(item.get("size") or 0),
                        _mtime_ns(item.get("modified")),
                    )
                )
                if on_found is not None:
                    on_found(len(found))
        else:
            listing = replace(source.profile, url=key, subdirectory="")
            backend = backend_type(listing, user, password)
            for item in backend.list_audio_files():
                found.append(
                    RemoteFile(
                        item["path"],
                        int(item.get("size") or 0),
                        _mtime_ns(item.get("modified")),
                    )
                )
                if on_found is not None:
                    on_found(len(found))
    except DestinationError as exc:
        raise NetworkLibraryError(str(exc)) from None
    return sorted(found, key=lambda f: f.key.casefold())


class _NamedStream:
    """A stream with the `name` mutagen reads the format from."""

    def __init__(self, stream: Any, name: str) -> None:
        self._stream = stream
        self.name = name

    def __getattr__(self, attr: str) -> Any:
        return getattr(self._stream, attr)


@contextlib.contextmanager
def open_file(key: str, *, owner: str = ""):
    """A read-only, seekable stream of the file `key`."""
    source = _source(key, owner)
    target = _unc(source, key) if _is_smb(key) else key
    stream = source.backend.open_audio_file(target)
    try:
        yield _NamedStream(stream, display_name(key))
    finally:
        with contextlib.suppress(Exception):
            stream.close()


def stat(key: str, *, owner: str = "") -> RemoteFile:
    """Size and modification time of one file."""
    from .network_destinations import DestinationError

    source = _source(key, owner)
    try:
        if _is_smb(key):
            client = source.backend.connect()
            info = client.stat(_unc(source, key))
            return RemoteFile(key, int(info.st_size), _mtime_ns(info.st_mtime))
        for entry in source.backend._propfind(key):
            if entry["url"].rstrip("/") == key.rstrip("/") and not entry["directory"]:
                return RemoteFile(key, int(entry["size"]), _mtime_ns(entry["modified"]))
    except DestinationError as exc:
        raise NetworkLibraryError(str(exc)) from None
    except FileNotFoundError:
        pass
    raise NetworkLibraryError("The file is no longer on the server.")


def _text(tags: Any, key: str) -> str:
    try:
        value = tags.get(key) if tags is not None else None
    except Exception:
        value = None
    if isinstance(value, (list, tuple)):
        value = value[0] if value else ""
    return str(value or "").strip()


def _num(value: str) -> int:
    head = (value or "").split("/")[0].strip()
    return int(head) if head.isdigit() else 0


def read_row(entry: RemoteFile, *, owner: str = "") -> dict[str, Any]:
    """The Player row for one file, as core/library_scan.read_track_row
    gives for a local one. Never raises: an unreadable file still gets a row,
    named after the file."""
    import mutagen

    name = display_name(entry.key)
    stem, suffix = posixpath.splitext(name)
    from .library_scan import quality_fields, source_link, tag_list

    tags: Any = None
    info: Any = None
    length = 0.0
    try:
        with open_file(entry.key, owner=owner) as stream:
            audio = mutagen.File(stream, easy=True)
        if audio is not None:
            tags = audio.tags
            info = getattr(audio, "info", None)
            length = float(getattr(info, "length", 0) or 0)
    except Exception as exc:
        logger.debug("[network-library] tags unreadable for %s: %s", name, exc)
    date = _text(tags, "date") or _text(tags, "originaldate")
    return {
        "path": entry.key,
        "title": _text(tags, "title") or stem,
        "artist": _text(tags, "artist"),
        "album": _text(tags, "album"),
        "album_artist": _text(tags, "albumartist"),
        "artists": tag_list(tags.get("artist") if tags is not None else None),
        "album_artists": tag_list(
            tags.get("albumartist") if tags is not None else None
        ),
        "track": _num(_text(tags, "tracknumber")),
        "disc": _num(_text(tags, "discnumber")),
        "year": date[:4],
        "genre": _text(tags, "genre"),
        "isrc": _text(tags, "isrc").upper(),
        "source_url": source_link(_text(tags, "url")),
        "duration_s": round(length, 1),
        "format": suffix.lstrip(".").upper(),
        **quality_fields(info, suffix),
    }


def _embedded_cover(audio: Any) -> bytes | None:
    """The front cover (or the first picture) of a file mutagen opened."""
    pictures = list(getattr(audio, "pictures", None) or [])  # FLAC
    tags = getattr(audio, "tags", None)
    if not pictures and tags is not None:
        if hasattr(tags, "getall"):  # ID3: MP3, AIFF, WAV
            pictures = list(tags.getall("APIC"))
        else:
            covr = None
            with contextlib.suppress(Exception):
                covr = tags.get("covr")  # MP4
            if covr:
                return bytes(covr[0])
            blocks = None
            with contextlib.suppress(Exception):
                blocks = tags.get("metadata_block_picture")  # Ogg
            if blocks:
                import base64

                from mutagen.flac import Picture

                with contextlib.suppress(Exception):
                    pictures = [Picture(base64.b64decode(b)) for b in blocks]
    if not pictures:
        return None
    front = next((p for p in pictures if getattr(p, "type", 0) == 3), pictures[0])
    return bytes(front.data)


def thumbnail_jpeg(key: str, size: int, *, owner: str = "") -> bytes | None:
    """The embedded cover of `key` as a small JPEG, or None."""
    import io

    import mutagen
    from PIL import Image

    with open_file(key, owner=owner) as stream:
        audio = mutagen.File(stream)
        raw = _embedded_cover(audio) if audio is not None else None
    if not raw:
        return None
    with Image.open(io.BytesIO(raw)) as source:
        img = source.convert("RGB")
        img.thumbnail((size, size))
        out = io.BytesIO()
        img.save(out, format="JPEG", quality=82)
    return out.getvalue()


# ---------------------------------------------------------------------------
# Local copies: play, edit, write back
# ---------------------------------------------------------------------------


def cache_dir() -> Path:
    """Inside the playback cache, so the media routes already serve it."""
    from .paths import cache_path

    return cache_path("playback", "network")


def _cache_file(entry: RemoteFile) -> Path:
    digest = hashlib.sha1(
        f"{entry.key}\0{entry.size}\0{entry.mtime_ns}".encode("utf-8", "surrogatepass")
    ).hexdigest()
    suffix = posixpath.splitext(display_name(entry.key))[1].lower()
    return cache_dir() / f"{digest}{suffix}"


_copy_locks: dict[str, threading.Lock] = {}
_copy_locks_lock = threading.Lock()


def materialize(key: str, *, owner: str = "") -> Path:
    """A local copy of `key`, made once per version of the file."""
    entry = stat(key, owner=owner)
    target = _cache_file(entry)
    with _copy_locks_lock:
        lock = _copy_locks.setdefault(str(target), threading.Lock())
    with lock:
        if target.is_file() and target.stat().st_size == entry.size:
            with contextlib.suppress(OSError):
                os.utime(target)  # most recently used
            return target
        target.parent.mkdir(parents=True, exist_ok=True)
        part = target.with_name(f"{target.name}.{uuid.uuid4().hex}.part")
        try:
            with open_file(key, owner=owner) as stream, part.open("wb") as out:
                shutil.copyfileobj(stream, out, _COPY_CHUNK)
            if part.stat().st_size != entry.size:
                raise NetworkLibraryError(
                    "The copy from the server came out incomplete; try again."
                )
            os.replace(part, target)
        finally:
            with contextlib.suppress(OSError):
                part.unlink()
    _prune(keep=target)
    return target


def _prune(*, keep: Path, limit: int = CACHE_LIMIT_BYTES) -> None:
    try:
        files = [
            p
            for p in cache_dir().iterdir()
            if p.is_file() and p != keep and not p.name.endswith(".part")
        ]
        sizes = {p: p.stat() for p in files}
    except OSError:
        return
    total = sum(st.st_size for st in sizes.values())
    with contextlib.suppress(OSError):
        total += keep.stat().st_size
    for path in sorted(files, key=lambda p: sizes[p].st_mtime):
        if total <= limit:
            break
        with contextlib.suppress(OSError):
            path.unlink()
            total -= sizes[path].st_size


def write_back(key: str, local: Path, *, owner: str = "") -> None:
    """Puts the edited copy `local` in place of `key` on the server.

    SMB: written next to the original under a temporary name, checked for
    size, then renamed over it, so a dropped connection never leaves a
    half-written track. WebDAV: one PUT, which servers apply whole.
    """
    from .network_destinations import DestinationError

    source = _source(key, owner)
    size = local.stat().st_size
    try:
        if _is_smb(key):
            client = source.backend.connect()
            target = _unc(source, key)
            temp = ntpath.join(
                ntpath.dirname(target), f".mornye-{uuid.uuid4().hex}.tmp"
            )
            try:
                with local.open("rb") as src, client.open_file(temp, mode="xb") as dst:
                    shutil.copyfileobj(src, dst, _COPY_CHUNK)
                if int(client.stat(temp).st_size) != size:
                    raise NetworkLibraryError(
                        "The edited file did not arrive whole; the original is untouched."
                    )
                client.replace(temp, target)
            except Exception:
                with contextlib.suppress(Exception):
                    client.remove(temp)
                raise
        else:
            with local.open("rb") as src:
                source.backend._request(
                    "PUT",
                    key,
                    expected=(200, 201, 204),
                    content=src.read(),
                    writing=True,
                )
    except DestinationError as exc:
        raise NetworkLibraryError(str(exc)) from None
    # The copy now matches the server's new version: keep it under that name.
    with contextlib.suppress(Exception):
        fresh = _cache_file(stat(key, owner=owner))
        if fresh != local:
            os.replace(local, fresh)
