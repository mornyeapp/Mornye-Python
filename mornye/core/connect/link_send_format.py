"""The format this computer sends songs in over Mornye Link.

Lossless by default: a song goes as it is stored. Settings › Mornye Link can
choose a smaller format instead (``sendFormat`` in ``server.json``), for a
faster hand-off to another computer (link_peers.PeerLink.upload) and a
smaller copy sent to a phone (link_transfers, served by the Subsonic
``download`` the phone fetches it with). Only a lossless song is converted:
a lossy one would lose more for little gain, and Dolby (Atmos) audio is
never decoded. The copy is made once with ffmpeg and kept in a cache.
"""

from __future__ import annotations

import hashlib
import logging
import os
import shutil
import threading
from pathlib import Path

logger = logging.getLogger(__name__)

#: Off: songs go as they are stored.
LOSSLESS = ""
#: format → (ffmpeg format name of core/transcode.py, bitrate, extension).
#: AAC in an M4A is the suggested choice: every phone and engine plays it.
SEND_FORMATS: dict[str, tuple[str, str, str]] = {
    "aac": ("aac", "256k", "m4a"),
    "opus": ("opus", "192k", "opus"),
    "mp3": ("mp3", "320k", "mp3"),
}
#: Copies kept in the cache; the oldest go first.
_CACHE_KEEP = 200
_locks: dict[Path, threading.Lock] = {}
_locks_guard = threading.Lock()


def normalize(value: object) -> str:
    """A known format, else LOSSLESS."""
    text = str(value or "").strip().lower()
    return text if text in SEND_FORMATS else LOSSLESS


def current() -> str:
    """The format chosen in the settings (LOSSLESS when none)."""
    try:
        from ...link_server import get_link_server

        return normalize(get_link_server().store.send_format)
    except Exception:
        return LOSSLESS


#: Lossless by their extension alone; an MPEG-4 is looked into (ALAC).
_LOSSLESS_SUFFIXES = frozenset(
    {"flac", "wav", "wave", "aif", "aiff", "aifc", "wv", "ape", "tta"}
)
_MP4_SUFFIXES = frozenset({"m4a", "mp4", "m4b", "alac"})


def converts(path: Path, fmt: str) -> bool:
    """Whether `path` goes as a `fmt` copy: a lossless, non-Dolby song,
    with ffmpeg here to convert it."""
    if normalize(fmt) == LOSSLESS or shutil.which("ffmpeg") is None:
        return False
    suffix = path.suffix.lstrip(".").lower()
    if suffix in _LOSSLESS_SUFFIXES:
        return True
    if suffix not in _MP4_SUFFIXES:
        return False
    from ..transcode import is_dolby_source, source_is_lossless

    try:
        return source_is_lossless(path) and not is_dolby_source(path)
    except Exception:
        return False


def extension(fmt: str) -> str:
    return SEND_FORMATS[fmt][2]


def _cache_dir() -> Path:
    from ..paths import cache_path

    directory = cache_path("link-send")
    directory.mkdir(parents=True, exist_ok=True)
    return directory


def copy_path(path: Path, fmt: str) -> Path:
    """Where the `fmt` copy of `path` is kept (a new one when it changes)."""
    stat = path.stat()
    name, bitrate, ext = SEND_FORMATS[fmt]
    key = f"{path}|{stat.st_mtime_ns}|{stat.st_size}|{name}|{bitrate}".encode()
    return _cache_dir() / f"{hashlib.sha1(key).hexdigest()[:24]}.{ext}"  # noqa: S324


def send_copy(path: Path, fmt: str) -> Path:
    """The `fmt` copy of `path`, made now unless it is in the cache, with
    the song's tags and cover. Raises OSError when ffmpeg fails."""
    from ..loop_runner import run_sync
    from ..transcode import (
        _encode_command,
        _probe_sample_rate,
        _run_ffmpeg,
        format_spec,
    )

    dest = copy_path(path, fmt)
    with _locks_guard:
        lock = _locks.setdefault(dest, threading.Lock())
    with lock:
        if dest.is_file() and dest.stat().st_size > 0:
            os.utime(dest)
            return dest
        name, bitrate, _ext = SEND_FORMATS[fmt]
        tmp = dest.with_name(f".{dest.stem}.part{dest.suffix}")
        command = _encode_command(
            format_spec(name),
            path,
            tmp,
            bitrate,
            0,
            sample_rate=_probe_sample_rate(path),
        )
        rc, stderr = run_sync(_run_ffmpeg(*command), timeout=900)
        if rc != 0 or not tmp.is_file() or tmp.stat().st_size == 0:
            tmp.unlink(missing_ok=True)
            raise OSError(f"ffmpeg could not convert {path.name}: {stderr}")
        try:
            from ..tagger import transfer_tags_async

            run_sync(transfer_tags_async(path, tmp), timeout=120)
        except Exception as exc:
            logger.info("[link] tags of %s not carried over: %s", path.name, exc)
        os.replace(tmp, dest)
        _trim()
        logger.info("[link] %s sent as %s %s", path.name, name.upper(), bitrate)
        return dest


def _trim() -> None:
    try:
        copies = sorted(
            (p for p in _cache_dir().iterdir() if not p.name.startswith(".")),
            key=lambda p: p.stat().st_mtime,
        )
    except OSError:
        return
    for old in copies[: max(0, len(copies) - _CACHE_KEEP)]:
        old.unlink(missing_ok=True)
