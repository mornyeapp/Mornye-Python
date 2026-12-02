"""A light scan of a music folder, for the Player.

`scan_local` (Fix Local Files) identifies every file against Spotify, which is
what makes it slow. The Player only needs what is already in the files: title,
artist, album, track number, year, duration, format and the audio's quality
(codec, bit depth, sample rate, bitrate) from the same header read. No cover is
read here — thumbnails are fetched on demand for the rows that are on screen.
"""

from __future__ import annotations

import io
import logging
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

from .tagger import SUPPORTED_SUFFIXES, read_embedded_tags

logger = logging.getLogger(__name__)

THUMB_PX = 96


def iter_audio_files(
    root: str | Path, on_found: Callable[[int], None] | None = None
) -> Iterator[Path]:
    """Audio files under `root` (or `root` itself if it is a file), sorted, with
    hidden folders and backup files left out.

    The whole folder is listed before the first file is yielded (they come
    sorted). On a network share that listing is most of the wait, so
    `on_found`, when given, is called with the count of audio files found so
    far as the listing goes."""
    base = Path(root)
    if base.is_file():
        if base.suffix.lower() in SUPPORTED_SUFFIXES:
            yield base
        return
    if not base.is_dir():
        return
    found: list[Path] = []
    for path in base.rglob("*"):
        if path.suffix.lower() not in SUPPORTED_SUFFIXES:
            continue
        if any(part.startswith(".") for part in path.relative_to(base).parts):
            continue
        found.append(path)
        if on_found is not None:
            on_found(len(found))
    for path in sorted(found, key=lambda p: str(p).lower()):
        if path.is_file():
            yield path


#: mutagen's MP4 codec names, as people know them. Elsewhere the container
#: is the codec (FLAC, MP3, …) and the file's extension says it.
_MP4_CODECS = {"alac": "ALAC", "mp4a": "AAC", "ac-3": "AC-3", "ec-3": "E-AC-3"}


def quality_fields(info: Any, suffix: str) -> dict[str, Any]:
    """The audio's quality for the Player's Quality column, from the stream
    info mutagen read with the tags (no decode, no second read).

    `codec` names what is inside the container: an .m4a is "ALAC" or "AAC".
    `bit_depth` is kept only for lossless audio (mutagen reports 16 for AAC,
    the decoder's output, not the file's), `sample_rate` is in Hz and
    `bitrate` in kbps. Zero where the file does not say."""
    from .library_upgrade import is_lossless

    suffix = suffix.lower() if suffix.startswith(".") else f".{suffix.lower()}"
    raw = str(getattr(info, "codec", "") or "").lower()
    codec = next((name for key, name in _MP4_CODECS.items() if raw.startswith(key)), "")
    lossless = is_lossless(suffix, raw)
    return {
        "codec": codec or suffix.lstrip(".").upper(),
        "lossless": lossless,
        "bit_depth": int(getattr(info, "bits_per_sample", 0) or 0) if lossless else 0,
        "sample_rate": int(getattr(info, "sample_rate", 0) or 0),
        "bitrate": round(int(getattr(info, "bitrate", 0) or 0) / 1000),
    }


def _audio_info(path: Path) -> tuple[float, dict[str, Any]]:
    """(duration in seconds, quality fields) of `path`; (0, defaults) if
    the stream cannot be read."""
    info = None
    try:
        from mutagen import File as MutagenFile

        info = getattr(MutagenFile(str(path)), "info", None)
    except Exception:
        pass
    length = round(float(getattr(info, "length", 0) or 0), 1)
    return length, quality_fields(info, path.suffix)


def _num(value: str) -> int:
    head = (value or "").split("/")[0].strip()
    return int(head) if head.isdigit() else 0


def _total(number: str, total: str) -> int:
    """A count tag (TRACKTOTAL), or the "/n" of a "3/12" track number."""
    text = (total or "").strip()
    if not text and "/" in (number or ""):
        text = number.split("/", 1)[1].strip()
    return int(text) if text.isdigit() else 0


def source_link(value: str) -> str:
    """A URL tag kept as the file's source link, or "" when it is not a
    web link."""
    value = (value or "").strip()
    return (
        value
        if value.startswith(("http://", "https://")) and len(value) <= 2048
        else ""
    )


def read_track_row(path: Path) -> dict[str, Any]:
    """The row the Player shows for `path`. Never raises: an unreadable file
    still gets a row, named after the file."""
    tags: dict[str, str] = {}
    try:
        tags = read_embedded_tags(path, include_cover=False).tags
    except Exception as exc:  # a broken tag block must not drop the file
        logger.debug("[library] tags unreadable for %s: %s", path.name, exc)
    duration_s, quality = _audio_info(path)
    return {
        "path": str(path),
        "title": tags.get("TITLE") or path.stem,
        "artist": tags.get("ARTIST", ""),
        "album": tags.get("ALBUM", ""),
        "album_artist": tags.get("ALBUMARTIST", ""),
        "track": _num(tags.get("TRACKNUMBER", "")),
        "disc": _num(tags.get("DISCNUMBER", "")),
        # The album's song count, so Home can tell an album missing songs
        # from another edition of it (core/album_completion.py).
        "track_total": _total(
            tags.get("TRACKNUMBER", ""),
            tags.get("TRACKTOTAL") or tags.get("TOTALTRACKS") or "",
        ),
        "year": (tags.get("DATE") or tags.get("YEAR") or "")[:4],
        # Not shown by the Player; read for the Stats page, which counts the
        # library's files from before Mornye too (core/stats.py).
        "genre": tags.get("GENRE", ""),
        # Lets a playlist imported from a provider find the file it lists
        # (api_mixins/player_playlists.py).
        "isrc": tags.get("ISRC", "").strip().upper(),
        # The link the file was downloaded from (Mornye writes it as URL):
        # the surest way to tell which playlist song it is.
        "source_url": source_link(tags.get("URL", "")),
        "duration_s": duration_s,
        "format": path.suffix.lstrip(".").upper(),
        **quality,
    }


def thumbnail_jpeg(path: str | Path, size: int = THUMB_PX) -> bytes | None:
    """The embedded cover of `path` as a small JPEG, or None."""
    emb = read_embedded_tags(Path(path), include_cover=True)
    if not emb.cover_data:
        return None
    from PIL import Image

    with Image.open(io.BytesIO(emb.cover_data)) as source:
        img = source.convert("RGB")
        img.thumbnail((size, size))
        out = io.BytesIO()
        img.save(out, format="JPEG", quality=82)
    return out.getvalue()
