"""What the in-app player actually plays.

The rule is *never lower the quality*. A file the browser engine can decode
(FLAC, MP3, WAV, Ogg, Opus, AAC) is served byte for byte, untouched. A file it
cannot (ALAC, AIFF, WavPack, TTA, APE, WMA…) is decoded once and re-encoded as
**FLAC**, which is lossless: same sample rate, same bit depth, same samples. The
copy is cached, so the second play is instant. Nothing is ever turned into MP3.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
from pathlib import Path
from typing import Any

from .errors import ErrorKind, MornyeError
from .paths import cache_path
from .transcode import (
    _encode_command,
    _probe_sample_rate,
    _probe_source,
    _run_ffmpeg,
    ensure_ffmpeg_available,
    format_spec,
)

logger = logging.getLogger(__name__)

#: Decoded natively by every engine the app runs in (WKWebView, WebView2,
#: WebKitGTK, Chromium, Firefox).
DIRECT_SUFFIXES = frozenset(
    {".flac", ".mp3", ".wav", ".wave", ".ogg", ".oga", ".opus", ".aac"}
)
#: MPEG-4 audio: plain AAC plays everywhere, ALAC only in some engines.
MP4_SUFFIXES = frozenset({".m4a", ".mp4", ".m4b"})

_CACHE_KEEP = 24  # decoded copies kept on disk


def _mp4_is_alac(path: Path) -> bool:
    try:
        from mutagen.mp4 import MP4

        info = MP4(str(path)).info
        return str(getattr(info, "codec", "")).lower().startswith("alac")
    except Exception:
        return False


def needs_lossless_copy(path: Path) -> bool:
    """True when the engine cannot play `path` as it is."""
    suffix = path.suffix.lower()
    if suffix in DIRECT_SUFFIXES:
        return False
    if suffix in MP4_SUFFIXES:
        return _mp4_is_alac(path)
    return True


def _cache_dir() -> Path:
    directory = cache_path("playback")
    directory.mkdir(parents=True, exist_ok=True)
    return directory


def _copy_path(src: Path) -> Path:
    stat = src.stat()
    key = f"{src}|{stat.st_mtime_ns}|{stat.st_size}".encode()
    return _cache_dir() / f"{hashlib.sha1(key).hexdigest()[:24]}.flac"  # noqa: S324


def _trim_cache() -> None:
    copies = sorted(_cache_dir().glob("*.flac"), key=lambda p: p.stat().st_mtime)
    for old in copies[: max(0, len(copies) - _CACHE_KEEP)]:
        try:
            old.unlink()
        except OSError:
            logger.debug("[playback] could not remove %s", old)


async def playable_file_async(path: str | Path) -> tuple[Path, str]:
    """(file to stream, "original" | "flac-copy") for `path`."""
    src = Path(path)
    if not await asyncio.to_thread(src.is_file):
        raise MornyeError(ErrorKind.FILE_IO, f"File not found: {src}")
    if not await asyncio.to_thread(needs_lossless_copy, src):
        return src, "original"

    dest = await asyncio.to_thread(_copy_path, src)
    if await asyncio.to_thread(lambda: dest.is_file() and dest.stat().st_size > 0):
        dest.touch()
        return dest, "flac-copy"

    await asyncio.to_thread(ensure_ffmpeg_available, "flac")
    bit_depth, _lossless = await asyncio.to_thread(_probe_source, src)
    sample_rate = await asyncio.to_thread(_probe_sample_rate, src)
    tmp = dest.with_name(f".{dest.stem}.part.flac")
    # The same encoder settings as a lossless FLAC conversion (rate and depth
    # carried over untouched), with the cheapest compression: this copy is for
    # listening, so decode speed matters and size does not.
    cmd = _encode_command(
        format_spec("flac"), src, tmp, "", bit_depth, sample_rate=sample_rate
    )
    cmd[cmd.index("-compression_level") + 1] = "1"
    rc, stderr = await _run_ffmpeg(*cmd)
    if rc != 0 or not tmp.is_file() or tmp.stat().st_size == 0:
        tmp.unlink(missing_ok=True)
        raise MornyeError(
            ErrorKind.FILE_IO,
            f"ffmpeg could not decode {src.name} for playback: {stderr}",
        )
    tmp.replace(dest)
    await asyncio.to_thread(_trim_cache)
    return dest, "flac-copy"


_LOSSLESS_SUFFIXES = {"flac", "wav", "aif", "aiff", "ape", "wv", "tak", "alac"}
_DSD_SUFFIXES = {"dsf", "dff"}
#: The codecs Dolby Atmos music arrives in (E-AC-3 JOC from Apple Music and
#: Tidal, AC-4 from Amazon, TrueHD on a disc rip), by codec or suffix. Plain
#: AC-3 cannot carry Atmos and is left out.
_ATMOS_CODECS = {"eac3", "ec3", "ac4", "truehd", "mlp"}
_ATMOS_SUFFIXES = {"ec3", "eac3", "ac4", "thd"}


def quality_tier(info: dict[str, Any], suffix: str) -> str:
    """The badge a music app gives a song: "atmos", "hires", "lossless" or
    "" (lossy).

    Dolby Atmos is the Dolby stream a music service sends for it. Lossless
    is CD quality up to 24-bit / 48 kHz; Hi-Res Lossless is 24-bit above
    48 kHz (and DSD). An M4A is lossless only when it holds ALAC: the same
    suffix carries AAC.
    """
    fmt = suffix.lstrip(".").lower()
    codec = str(info.get("codec_name") or "").lower()
    if fmt in _ATMOS_SUFFIXES or codec.replace("-", "") in _ATMOS_CODECS:
        return "atmos"
    if fmt in _DSD_SUFFIXES:
        return "hires"
    lossless = fmt in _LOSSLESS_SUFFIXES or (
        fmt in {"m4a", "mp4"} and codec.startswith("alac")
    )
    if not lossless:
        return ""
    depth = int(info.get("bit_depth") or 0)
    rate = int(info.get("sample_rate") or 0)
    return "hires" if depth >= 24 and rate > 48000 else "lossless"


def quality_label(info: dict[str, Any], mode: str, suffix: str) -> str:
    """What the listener is hearing, e.g. ``FLAC 24-bit / 96 kHz``, with a note
    when the stream is a lossless copy of a format the engine cannot play."""
    rate = int(info.get("sample_rate") or 0)
    depth = int(info.get("bit_depth") or 0)
    bitrate = int(info.get("bitrate") or 0)
    fmt = suffix.lstrip(".").upper()
    from .audio_analysis import is_lossy, lossy_codec_label

    if is_lossy({"format": fmt, **info}):
        # "AAC 128 kbps": a lossy stream is told by its bitrate. Its sample
        # rate beside a format name read as a CD-quality spec.
        name = lossy_codec_label({"format": fmt, **info}) or fmt
        return f"{name} {round(bitrate / 1000)} kbps" if bitrate else name
    parts = [fmt]
    if depth and rate:
        khz = rate / 1000
        parts.append(f"{depth}-bit / {khz:g} kHz")
    elif rate:
        parts.append(f"{rate / 1000:g} kHz")
    if bitrate and not depth:
        parts.append(f"{round(bitrate / 1000)} kbps")
    label = " ".join(parts)
    if mode == "flac-copy":
        label += " · lossless FLAC copy"
    return label
