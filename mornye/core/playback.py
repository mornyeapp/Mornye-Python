"""What the in-app player actually plays.

The rule is *never lower the quality*. A file the browser engine can decode
(FLAC, MP3, WAV, Ogg, Opus, AAC) is served byte for byte, untouched. A file it
cannot (ALAC, AIFF, WavPack, TTA, APE, WMA…) is decoded once and re-encoded as
**FLAC**, which is lossless: same sample rate, same bit depth, same samples. The
copy is cached, so the second play is instant. Nothing is ever turned into MP3.

Dolby Digital Plus (E-AC-3, the codec of Dolby Atmos music) is the exception
where decoding loses something: the Atmos objects. Where the engine is the
system's own (WKWebView on macOS, AVFoundation underneath) it plays E-AC-3 in
an MP4 as it is and renders the Atmos, so an MP4 is served untouched and a
raw ``.ec3`` stream is only re-wrapped into an M4A, the audio copied. Any
other engine gets the FLAC copy (16-bit: the source is lossy).
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import sys
from pathlib import Path
from typing import Any

from .dolby_file import ATMOS_CODECS, EAC3, dolby_codec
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
#: Raw E-AC-3 streams: re-wrapped into an M4A for an engine that has Dolby.
_RAW_EAC3_SUFFIXES = frozenset({".ec3", ".eac3"})

_CACHE_KEEP = 24  # decoded copies kept on disk
_COPY_SUFFIXES = (".flac", ".m4a")
#: Apple's FLAC decoder rejects blocks longer than this, and ffmpeg keeps a
#: decoder's frame length (TTA's is 50155 samples) unless told otherwise.
_FLAC_FRAME_SIZE = "4096"


def _mp4_is_alac(path: Path) -> bool:
    try:
        from mutagen.mp4 import MP4

        info = MP4(str(path)).info
        return str(getattr(info, "codec", "")).lower().startswith("alac")
    except Exception:
        return False


def _mp4_moov_first(path: Path) -> bool:
    """Whether an MPEG-4 file describes its tracks (``moov``) before its
    audio (``mdat``): only then can it play from its first bytes."""
    import struct

    try:
        with path.open("rb") as fh:
            while True:
                head = fh.read(8)
                if len(head) < 8:
                    return False
                size, kind = struct.unpack(">I4s", head)
                if kind == b"moov":
                    return True
                if kind == b"mdat":
                    return False
                if size == 1:
                    size = struct.unpack(">Q", fh.read(8))[0] - 8
                elif size < 8:
                    return False
                fh.seek(size - 8, 1)
    except OSError:
        return False


def streams_while_arriving(partial: Path) -> bool:
    """Whether the window's engine can start `partial`, a song still being
    written, from the bytes already there, untouched: the formats it plays
    as they are (FLAC, MP3, Ogg, Opus, WAV, AAC), and AAC in an MPEG-4 that
    describes itself first. Anything else waits until it is whole."""
    suffix = partial.suffix.lower()
    if suffix in DIRECT_SUFFIXES:
        return True
    if suffix in MP4_SUFFIXES and _mp4_moov_first(partial):
        try:
            from mutagen.mp4 import MP4

            codec = str(getattr(MP4(str(partial)).info, "codec", "")).lower()
        except Exception:
            return False
        return codec.startswith("mp4a")
    return False


def system_engine_has_dolby() -> bool:
    """Whether the desktop window's engine decodes Dolby itself and keeps
    Atmos: WKWebView on macOS. WebView2 and WebKitGTK are not counted on."""
    return sys.platform == "darwin"


def needs_lossless_copy(path: Path, *, dolby: bool = False) -> bool:
    """True when the engine cannot play `path` as it is.

    `dolby`: the engine decodes E-AC-3 and AC-4 itself (see
    :func:`system_engine_has_dolby`).
    """
    suffix = path.suffix.lower()
    if suffix in DIRECT_SUFFIXES:
        return False
    if suffix in MP4_SUFFIXES:
        if _mp4_is_alac(path):
            return True
        codec = dolby_codec(path)
        # AC-4 has no decoder in ffmpeg: the original is the only chance.
        return codec == EAC3 and not dolby
    return True


def _copy_kind(path: Path, dolby: bool) -> str:
    """ "m4a" when `path` is re-wrapped with its audio copied, else "flac"."""
    return "m4a" if dolby and path.suffix.lower() in _RAW_EAC3_SUFFIXES else "flac"


def _cache_dir() -> Path:
    directory = cache_path("playback")
    directory.mkdir(parents=True, exist_ok=True)
    return directory


def _copy_path(src: Path, kind: str = "flac") -> Path:
    stat = src.stat()
    key = f"{src}|{stat.st_mtime_ns}|{stat.st_size}".encode()
    return _cache_dir() / f"{hashlib.sha1(key).hexdigest()[:24]}.{kind}"  # noqa: S324


def _trim_cache() -> None:
    copies = sorted(
        (p for p in _cache_dir().iterdir() if p.suffix in _COPY_SUFFIXES),
        key=lambda p: p.stat().st_mtime,
    )
    for old in copies[: max(0, len(copies) - _CACHE_KEEP)]:
        try:
            old.unlink()
        except OSError:
            logger.debug("[playback] could not remove %s", old)


def _flac_copy_command(
    src: Path, dest: Path, bit_depth: int, lossless: bool, sample_rate: int
) -> list[str]:
    # The same encoder settings as a lossless FLAC conversion (rate and depth
    # carried over untouched), with the cheapest compression: this copy is for
    # listening, so decode speed matters and size does not.
    cmd = _encode_command(
        format_spec("flac"), src, dest, "", bit_depth, sample_rate=sample_rate
    )
    cmd[cmd.index("-compression_level") + 1] = "1"
    extra = ["-frame_size", _FLAC_FRAME_SIZE]
    if not lossless and "-sample_fmt" not in cmd:
        # A lossy decoder hands out float samples, which FLAC would store
        # as 32-bit integers: 16 bits hold everything the codec kept.
        extra += ["-sample_fmt", "s16"]
    at = cmd.index("-f")
    return cmd[:at] + extra + cmd[at:]


def _m4a_copy_command(src: Path, dest: Path) -> list[str]:
    return [
        "-y", "-hide_banner", "-loglevel", "error",
        "-i", str(src),
        "-map", "0:a:0", "-vn",
        "-map_metadata", "0",
        "-c:a", "copy",
        "-f", "mp4", str(dest),
    ]  # fmt: skip


async def playable_file_async(
    path: str | Path, *, dolby: bool = False
) -> tuple[Path, str]:
    """(file to stream, "original" | "flac-copy" | "m4a-copy") for `path`.

    `dolby`: the engine decodes Dolby itself (see :func:`needs_lossless_copy`).
    """
    src = Path(path)
    if not await asyncio.to_thread(src.is_file):
        raise MornyeError(ErrorKind.FILE_IO, f"File not found: {src}")
    if not await asyncio.to_thread(needs_lossless_copy, src, dolby=dolby):
        return src, "original"

    kind = _copy_kind(src, dolby)
    if kind == "m4a":
        copy = await _cached_copy(src, "m4a", lambda tmp: _m4a_copy_command(src, tmp))
        if copy is not None:
            return copy, "m4a-copy"
        logger.info("[playback] %s could not be re-wrapped; decoding it", src.name)

    await asyncio.to_thread(ensure_ffmpeg_available, "flac")
    bit_depth, lossless = await asyncio.to_thread(_probe_source, src)
    sample_rate = await asyncio.to_thread(_probe_sample_rate, src)
    copy = await _cached_copy(
        src,
        "flac",
        lambda tmp: _flac_copy_command(src, tmp, bit_depth, lossless, sample_rate),
        raise_on_error=True,
    )
    assert copy is not None
    return copy, "flac-copy"


async def _cached_copy(
    src: Path, kind: str, command: Any, *, raise_on_error: bool = False
) -> Path | None:
    """The cached `kind` copy of `src`, made with `command(tmp)` when missing."""
    dest = await asyncio.to_thread(_copy_path, src, kind)
    if await asyncio.to_thread(lambda: dest.is_file() and dest.stat().st_size > 0):
        dest.touch()
        return dest
    tmp = dest.with_name(f".{dest.stem}.part.{kind}")
    rc, stderr = await _run_ffmpeg(*command(tmp))
    if rc != 0 or not tmp.is_file() or tmp.stat().st_size == 0:
        tmp.unlink(missing_ok=True)
        if raise_on_error:
            raise MornyeError(
                ErrorKind.FILE_IO,
                f"ffmpeg could not decode {src.name} for playback: {stderr}",
            )
        return None
    tmp.replace(dest)
    await asyncio.to_thread(_trim_cache)
    return dest


def plays_on_system_engine(path: str | Path, options: Any) -> bool:
    """Whether a Dolby Atmos song should leave libmpv for the window's engine.

    libmpv decodes E-AC-3 and AC-4 to plain channels and drops the Atmos
    objects (and has no AC-4 decoder at all); WKWebView hands them to
    AVFoundation, which keeps them. Only with the engine on "auto" and
    libmpv doing nothing the window cannot: no chosen device, no exclusive
    mode, no E-AC-3 bitstream to a receiver.
    """
    if not system_engine_has_dolby() or getattr(options, "engine", "") != "auto":
        return False
    if getattr(options, "exclusive", False):
        return False
    if (getattr(options, "audio_device", "auto") or "auto") != "auto":
        return False
    codec = dolby_codec(path)
    if codec not in ATMOS_CODECS:
        return False
    return not (codec == EAC3 and EAC3 in (getattr(options, "spdif", None) or []))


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
    is CD quality up to 16-bit / 48 kHz; Hi-Res Lossless exceeds either
    limit (and includes DSD). An M4A is lossless only when it holds ALAC:
    the same suffix carries AAC.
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
    return "hires" if depth > 16 or rate > 48000 else "lossless"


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
