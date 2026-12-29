"""Centralized Tagger — support for all common audio formats.

FLAC              → Vorbis Comment tags via mutagen.flac
MP3               → ID3v2 tags via mutagen.id3
M4A / AAC / MP4   → MP4 atoms via mutagen.mp4
OGG Vorbis        → Vorbis Comment tags via mutagen.oggvorbis
Opus              → Vorbis Comment tags via mutagen.oggopus
WAV               → ID3v2 tags (RIFF chunk) via mutagen.wave
AIFF              → ID3v2 tags via mutagen.aiff
WMA               → ASF attributes via mutagen.asf
WavPack / APE /
Musepack / TTA    → APEv2 tags via mutagen.apev2 (and format-specific wrappers)

All formats share the same pipeline:
  1. Metadata enrichment (Deezer / Apple / Qobuz / Tidal / SoundCloud)
  2. Cover art (HD if available)
  3. Multi-provider lyrics
  4. MusicBrainz (passed as extra_tags)
  5. Writing tags to file
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import logging
import re
import struct
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

import httpx
from mutagen.flac import FLAC
from mutagen.flac import Picture as FlacPicture
from mutagen.id3 import (
    APIC,
    COMM,
    ID3,
    TALB,
    TBPM,
    TCOM,
    TCON,
    TCOP,
    TDOR,
    TDRC,
    TIT2,
    TPE1,
    TPE2,
    TPOS,
    TPUB,
    TRCK,
    TSO2,
    TSOA,
    TSOP,
    TSOT,
    TSRC,
    TXXX,
    UFID,
    USLT,
    WXXX,
    ID3NoHeaderError,
    PictureType,
)
from mutagen.id3 import PictureType as ID3PictureType

from .errors import ErrorKind, MornyeError

# Runtime import, unlike TrackMetadata below: models imports nothing from
# this package, so there is no cycle to avoid.
from .models import split_credit

if TYPE_CHECKING:
    from .models import TrackMetadata

logger = logging.getLogger(__name__)

#: A FLAC METADATA_BLOCK carries a 24-bit length, so nothing in it may
#: exceed 16 MiB — and mutagen refuses the whole save() with "block is too
#: long to write" rather than dropping the picture, which means one
#: oversized cover loses every tag on the track. A little under the real
#: ceiling, to leave room for the block's own header and description.
MAX_FLAC_PICTURE_BYTES = 16 * 1000 * 1000


def fit_cover(cover_data: bytes) -> bytes | None:
    """Cover art small enough to embed, or None if it cannot be made to fit.

    Re-encodes as progressively lower-quality JPEG and then downscales,
    which is what the artwork services' 3000x3000 PNGs need to survive the
    trip into a FLAC.

    Pillow is a declared dependency, so the ImportError path below is for a
    broken or partial install rather than a normal one. It is kept because
    the alternative — letting the import raise — would turn a missing
    optional-looking library back into a lost tag write, which is the exact
    failure this function exists to prevent.
    """
    if len(cover_data) <= MAX_FLAC_PICTURE_BYTES:
        return cover_data

    try:
        import io

        from PIL import Image
    except Exception:
        logger.warning(
            "[tagger] cover is %.1f MB, over the %.0f MB a FLAC picture block "
            "can hold, and Pillow could not be imported to resize it — "
            "embedding the track without artwork. Reinstall Pillow to keep it.",
            len(cover_data) / 1e6,
            MAX_FLAC_PICTURE_BYTES / 1e6,
        )
        return None

    try:
        image: Any = Image.open(io.BytesIO(cover_data))
        image.load()
        if image.mode not in ("RGB", "L"):
            image = image.convert("RGB")
    except Exception as exc:
        logger.warning("[tagger] cover could not be decoded to resize: %s", exc)
        return None

    for quality in (90, 80, 70, 60):
        buffer = io.BytesIO()
        image.save(buffer, format="JPEG", quality=quality, optimize=True)
        if buffer.tell() <= MAX_FLAC_PICTURE_BYTES:
            logger.debug(
                "[tagger] cover re-encoded at q%d: %.1f MB -> %.1f MB",
                quality,
                len(cover_data) / 1e6,
                buffer.tell() / 1e6,
            )
            return buffer.getvalue()

    # Still too big at q60: the picture is enormous rather than badly
    # compressed, so halve the dimensions until it fits.
    working: Any = image
    resampling = getattr(getattr(Image, "Resampling", Image), "LANCZOS", 1)
    for _ in range(4):
        working = working.resize(
            (max(1, working.width // 2), max(1, working.height // 2)),
            resampling,
        )
        buffer = io.BytesIO()
        working.save(buffer, format="JPEG", quality=85, optimize=True)
        if buffer.tell() <= MAX_FLAC_PICTURE_BYTES:
            logger.debug(
                "[tagger] cover downscaled to %dx%d: %.1f MB",
                working.width,
                working.height,
                buffer.tell() / 1e6,
            )
            return buffer.getvalue()

    logger.warning("[tagger] cover could not be made to fit; embedding without it")
    return None


SOURCE_TAG = "https://github.com/mornyeapp/Mornye-Python"

# ---------------------------------------------------------------------------
# Supported extensions, grouped by tagging system
# ---------------------------------------------------------------------------

_EXT_FLAC = {".flac"}
_EXT_MP3 = {".mp3"}
_EXT_M4A = {".m4a", ".aac", ".mp4", ".m4b", ".m4r"}
_EXT_OGG_VORBIS = {".ogg", ".oga"}
_EXT_OPUS = {".opus"}
_EXT_WAV = {".wav", ".wave"}
_EXT_AIFF = {".aiff", ".aif", ".afc"}
_EXT_WMA = {".wma"}
_EXT_APEV2 = {".wv", ".ape", ".mpc", ".mp+"}
# TrueAudio sits apart from its WavPack/Monkey's Audio neighbours: the format
# carries a leading ID3v2 tag, not a trailing APEv2 one, which is why mutagen
# models it as an ID3FileType. Tagging it through _embed_apev2() raises
# "not a Frame instance" and leaves the file untagged.
_EXT_TTA = {".tta"}

SUPPORTED_SUFFIXES = (
    _EXT_FLAC
    | _EXT_MP3
    | _EXT_M4A
    | _EXT_OGG_VORBIS
    | _EXT_OPUS
    | _EXT_WAV
    | _EXT_AIFF
    | _EXT_WMA
    | _EXT_APEV2
    | _EXT_TTA
)

# ---------------------------------------------------------------------------
# FLAC tag → ID3 frame mapping
# ---------------------------------------------------------------------------

# Vorbis tag  →  (ID3FrameClass, kwargs_override | None)
# If the value is None the tag is written as TXXX with desc=original key.
_FLAC_TO_ID3: dict[str, tuple | None] = {
    "TITLE": (TIT2, {}),
    "ARTIST": (TPE1, {}),
    "ALBUM": (TALB, {}),
    "ALBUMARTIST": (TPE2, {}),
    "DATE": (TDRC, {}),
    "TRACKNUMBER": None,  # gestito a parte (TRCK)
    "TRACKTOTAL": None,  # parte di TRCK
    "DISCNUMBER": None,  # gestito a parte (TPOS)
    "DISCTOTAL": None,  # parte di TPOS
    "ISRC": (TSRC, {}),
    "COPYRIGHT": (TCOP, {}),
    "COMPOSER": (TCOM, {}),
    "ORGANIZATION": (TPUB, {}),
    "LABEL": (TPUB, {}),
    "GENRE": (TCON, {}),
    "BPM": (TBPM, {}),
    "ORIGINALDATE": (TDOR, {}),
    "ARTISTSORT": (TSOP, {}),
    "ALBUMARTISTSORT": (TSO2, {}),
    # URL → WXXX con desc vuota
    "URL": None,
    # Everything else → TXXX
}

# Vorbis tag  →  MP4/M4A key (used for both writing and reading)
_M4A_MAP: dict[str, str] = {
    "TITLE": "\xa9nam",
    "ARTIST": "\xa9ART",
    "ALBUM": "\xa9alb",
    "ALBUMARTIST": "aART",
    "DATE": "\xa9day",
    "GENRE": "\xa9gen",
    "COMPOSER": "\xa9wrt",
    "COPYRIGHT": "cprt",
    "DESCRIPTION": "\xa9cmt",
    "ISRC": "----:com.apple.iTunes:ISRC",
    "ORGANIZATION": "----:com.apple.iTunes:LABEL",
    "LABEL": "----:com.apple.iTunes:LABEL",
    "BPM": "tmpo",
    "TITLESORT": "sonm",
    "ALBUMSORT": "soal",
    # MusicBrainz, spelled the way every reader of it expects. The
    # underscored "MUSICBRAINZ_ALBUMID" is the *Vorbis* spelling, right for
    # FLAC and OGG; handed to the freeform fallback below it produced
    # "----:com.apple.iTunes:MUSICBRAINZ_ALBUMID" — a perfectly valid atom
    # that nothing looks for, so the IDs were in the file and invisible to
    # Picard, foobar2000, beets and the rest.
    #
    # Names verified against what mutagen's own EasyMP4 writes. Note that
    # the country field is "MusicBrainz Release Country" here and
    # "MusicBrainz Album Release Country" in ID3 — the two dialects really
    # do differ, so neither can be derived from the other.
    "MUSICBRAINZ_TRACKID": "----:com.apple.iTunes:MusicBrainz Track Id",
    "MUSICBRAINZ_ALBUMID": "----:com.apple.iTunes:MusicBrainz Album Id",
    "MUSICBRAINZ_ARTISTID": "----:com.apple.iTunes:MusicBrainz Artist Id",
    "MUSICBRAINZ_ALBUMARTISTID": ("----:com.apple.iTunes:MusicBrainz Album Artist Id"),
    "MUSICBRAINZ_RELEASEGROUPID": (
        "----:com.apple.iTunes:MusicBrainz Release Group Id"
    ),
    "RELEASESTATUS": "----:com.apple.iTunes:MusicBrainz Album Status",
    "RELEASETYPE": "----:com.apple.iTunes:MusicBrainz Album Type",
    "RELEASECOUNTRY": "----:com.apple.iTunes:MusicBrainz Release Country",
}

#: iTunes' artist sort atoms. Read, and written when a merge changes them;
#: the download writer keeps its freeform atoms.
_M4A_SORT = {"ARTISTSORT": "soar", "ALBUMARTISTSORT": "soaa"}

# Vorbis tag → chiave ASF/WMA
_ASF_MAP: dict[str, str] = {
    "TITLE": "Title",
    "ARTIST": "Author",
    "ALBUM": "WM/AlbumTitle",
    "ALBUMARTIST": "WM/AlbumArtist",
    "DATE": "WM/Year",
    "GENRE": "WM/Genre",
    "COMPOSER": "WM/Composer",
    "COPYRIGHT": "Copyright",
    "ORGANIZATION": "WM/Publisher",
    "LABEL": "WM/Publisher",
    "ISRC": "WM/ISRC",
    "BPM": "WM/BeatsPerMinute",
    "ORIGINALDATE": "WM/OriginalReleaseYear",
    "ORIGINALYEAR": "WM/OriginalReleaseYear",
}

# Vorbis tag → chiave APEv2 (WavPack / Monkey's Audio / Musepack / TTA)
_APEV2_MAP: dict[str, str] = {
    "TITLE": "Title",
    "ARTIST": "Artist",
    "ALBUM": "Album",
    "ALBUMARTIST": "Album Artist",
    "DATE": "Year",
    "GENRE": "Genre",
    "COMPOSER": "Composer",
    "COPYRIGHT": "Copyright",
    "ORGANIZATION": "Label",
    "LABEL": "Label",
    "ISRC": "ISRC",
    "BPM": "BPM",
    "ORIGINALDATE": "Original Release Year",
}

# Tags that end up in TXXX with the key as desc
_TXXX_TAGS = {
    "MUSICBRAINZ_TRACKID",
    "MUSICBRAINZ_ALBUMID",
    "MUSICBRAINZ_ARTISTID",
    "MUSICBRAINZ_RELEASEGROUPID",
    "MUSICBRAINZ_ALBUMARTISTID",
    "BARCODE",
    "CATALOGNUMBER",
    "RELEASECOUNTRY",
    "RELEASESTATUS",
    "RELEASETYPE",
    "MEDIA",
    "SCRIPT",
    "ORIGINALYEAR",
    "ITUNESADVISORY",
    "UPC",
    "DESCRIPTION",
    "ARTISTS",
    "ALBUMARTISTS",
}


# ---------------------------------------------------------------------------
# MusicBrainz summary helper
# ---------------------------------------------------------------------------


def _print_mb_summary(mb_tags: dict) -> None:
    if not mb_tags:
        return

    _TAG_LABELS = {
        "GENRE": "genre",
        "genre": "genre",
        "BPM": "BPM",
        "bpm": "BPM",
        "LABEL": "label",
        "label": "label",
        "CATALOGNUMBER": "catalog no.",
        "catalognumber": "catalog no.",
        "BARCODE": "barcode",
        "barcode": "barcode",
        "ORIGINALDATE": "date",
        "original_date": "date",
        "RELEASECOUNTRY": "country",
        "country": "country",
        "RELEASESTATUS": "release status",
        "status": "release status",
        "MEDIA": "media",
        "media": "media",
        "RELEASETYPE": "release type",
        "type": "release type",
        "ARTISTSORT": "artist (sort)",
        "artist_sort": "artist (sort)",
        "ALBUMARTISTSORT": "album artist (sort)",
        "albumartist_sort": "album artist (sort)",
        "SCRIPT": "script",
        "script": "script",
    }

    mb_ids = {
        k: v
        for k, v in mb_tags.items()
        if str(k).startswith("MUSICBRAINZ_") or str(k).startswith("mbid_")
    }
    skip_dupes = {"ORIGINALYEAR", "original_year", "DATE", "date"}
    important = {
        k: v
        for k, v in mb_tags.items()
        if k not in mb_ids and k not in skip_dupes and v
    }

    parts = []
    for tag, val in important.items():
        label = _TAG_LABELS.get(tag, str(tag).lower())
        short_val = str(val)[:40] + ("…" if len(str(val)) > 40 else "")
        parts.append(f"{label}: {short_val}")

    if mb_ids:
        parts.append(f"MusicBrainz ID ({len(mb_ids)} fields)")

    if parts:
        pass


# ---------------------------------------------------------------------------
# Shared ID3 frame builder (MP3 / WAV / AIFF all use ID3v2 tags)
# ---------------------------------------------------------------------------

_ID3_FRAME_MAP: dict[str, type] = {
    "TITLE": TIT2,
    "ARTIST": TPE1,
    "ALBUM": TALB,
    "ALBUMARTIST": TPE2,
    "DATE": TDRC,
    "ISRC": TSRC,
    "COPYRIGHT": TCOP,
    "COMPOSER": TCOM,
    "ORGANIZATION": TPUB,
    "LABEL": TPUB,  # alias — one overwrites the other (ok)
    "GENRE": TCON,
    "BPM": TBPM,
    "ORIGINALDATE": TDOR,
    "ARTISTSORT": TSOP,
    "ALBUMARTISTSORT": TSO2,
    "TITLESORT": TSOT,
    "ALBUMSORT": TSOA,
}

_ID3_REVERSE_MAP: dict[str, str] = {
    v.__name__: k for k, v in _ID3_FRAME_MAP.items() if k != "LABEL"
}

#: The owner string MusicBrainz claims in a UFID frame. The *recording* MBID
#: goes there in ID3, not in a TXXX of its own — which is why writing it as
#: "TXXX:MUSICBRAINZ_TRACKID" left it somewhere no reader looks.
_MB_UFID_OWNER = "http://musicbrainz.org"

#: Vorbis name → the TXXX description ID3 readers expect. Verified against
#: what mutagen's own EasyID3 writes. See the note in _M4A_MAP: the country
#: field is spelled differently in the two dialects, so this table is
#: written out rather than derived from that one.
_ID3_TXXX_DESC: dict[str, str] = {
    "MUSICBRAINZ_ALBUMID": "MusicBrainz Album Id",
    "MUSICBRAINZ_ARTISTID": "MusicBrainz Artist Id",
    "MUSICBRAINZ_ALBUMARTISTID": "MusicBrainz Album Artist Id",
    "MUSICBRAINZ_RELEASEGROUPID": "MusicBrainz Release Group Id",
    "MUSICBRAINZ_RELEASETRACKID": "MusicBrainz Release Track Id",
    "RELEASESTATUS": "MusicBrainz Album Status",
    "RELEASETYPE": "MusicBrainz Album Type",
    "RELEASECOUNTRY": "MusicBrainz Album Release Country",
}

#: Read back by description, upper-cased because that is how the reader
#: compares them. Files written before this mapping existed carry the
#: underscored spelling as the description, and the reader's own
#: `desc.upper()` fallback still recognises those.
_ID3_TXXX_REVERSE: dict[str, str] = {
    desc.upper(): name for name, desc in _ID3_TXXX_DESC.items()
}


def _asf_key(name: str) -> str:
    """The ASF attribute the WMA writer uses for the tag `name`."""
    up = name.upper()
    return _ASF_MAP.get(up, f"WM/{up.title().replace('_', '')}")


def _apev2_key(name: str) -> str:
    """The APEv2 item the writer uses for the tag `name`."""
    up = name.upper()
    return _APEV2_MAP.get(up, up.title())


#: ASF attribute → tag name, for every tag Mornye itself writes to a WMA.
#: Other programs' attributes are not in it and are not read.
_ASF_NAMES: dict[str, str] = {
    _asf_key(name): name
    for name in (
        *sorted((_TXXX_TAGS | set(_ID3_TXXX_DESC)) - {"DESCRIPTION"}),
        "MUSICBRAINZ_TRACKID",
        "ACOUSTID_ID",
        "REPLAYGAIN_TRACK_GAIN",
        "REPLAYGAIN_TRACK_PEAK",
        "REPLAYGAIN_REFERENCE_LOUDNESS",
        "ARTISTSORT",
        "ALBUMARTISTSORT",
        "LYRICIST",
        "PRODUCER",
        "PERFORMER",
        "REMIXER",
        "WORKTITLE",
        "RELEASEDATE",
        "PACKAGING",
        "RELEASEQUALITY",
        "RELEASESECONDARYTYPE",
        "DISAMBIGUATION",
        "DURATIONMS",
        "MIXER",
        "ENGINEER",
        # Only the Link editor's (connect/link_library_jobs.TAG_FIELDS).
        "COMMENT",
        "COMPILATION",
        "ALBUMTYPE",
    )
} | {key: name for name, key in _ASF_MAP.items()}


_ID3_SKIP = {
    "TRACKNUMBER",
    "TRACKTOTAL",
    "DISCNUMBER",
    "DISCTOTAL",
    "URL",
}


def _apply_id3_frames(
    audio: ID3,
    tags: dict[str, str],
    cover_data: bytes | None,
    lyrics: str | None,
    lyrics_prov: str,
    cover_mime: str = "image/jpeg",
) -> None:
    """Applies ID3v2 frames onto an already-open, already-cleared tag container.

    Shared by MP3, WAV and AIFF embedding — all three use ID3v2 tags.
    """
    track_num = tags.get("TRACKNUMBER", "0")
    track_total = tags.get("TRACKTOTAL", "0")
    disc_num = tags.get("DISCNUMBER", "1")
    disc_total = tags.get("DISCTOTAL", "1")

    trck = (
        f"{track_num}/{track_total}"
        if track_total and track_total != "0"
        else track_num
    )
    tpos = f"{disc_num}/{disc_total}" if disc_total and disc_total != "1" else disc_num

    audio.add(TRCK(encoding=3, text=trck))
    audio.add(TPOS(encoding=3, text=tpos))

    for key, val in tags.items():
        key_up = key.upper()
        if key_up in _ID3_SKIP or not val:
            continue

        if key_up in _ID3_FRAME_MAP:
            frame_cls = _ID3_FRAME_MAP[key_up]
            audio.add(frame_cls(encoding=3, text=str(val)))

        elif key_up == "URL":
            audio.add(WXXX(encoding=3, desc="", url=str(val)))

        elif key_up == "MUSICBRAINZ_TRACKID":
            audio.add(UFID(owner=_MB_UFID_OWNER, data=str(val).encode("utf-8")))

        elif key_up in _ID3_TXXX_DESC:
            audio.add(TXXX(encoding=3, desc=_ID3_TXXX_DESC[key_up], text=str(val)))

        elif key_up in _TXXX_TAGS or key_up.startswith("MUSICBRAINZ_"):
            audio.add(TXXX(encoding=3, desc=key_up, text=str(val)))

        else:
            # Fallback generico → TXXX
            audio.add(TXXX(encoding=3, desc=key_up, text=str(val)))

    # ── comment / track URL ────────────────────────────────────────────────
    if tags.get("URL"):
        audio.add(COMM(encoding=3, lang="eng", desc="", text=[tags["URL"]]))

    # ── URL if present ────────────────────────────────────────────────────
    if tags.get("URL"):
        audio.add(WXXX(encoding=3, desc="", url=tags["URL"]))

    # ── lyrics ─────────────────────────────────────────────────────────────
    if lyrics and lyrics.strip():
        audio.add(USLT(encoding=3, lang="eng", desc="", text=lyrics))
        logger.debug("[tagger/id3] lyrics embedded (%d chars)", len(lyrics))

    # ── cover art ──────────────────────────────────────────────────────────
    if cover_data:
        audio.add(
            APIC(
                encoding=3,
                mime=cover_mime or "image/jpeg",
                type=ID3PictureType.COVER_FRONT,
                desc="Cover",
                data=cover_data,
            ),
        )


#: Description of the blank USLT an edit leaves where it removed lyrics:
#: ``mornye:removed:<digest of the other frames>:<the description they had>``.
_REMOVED_LYRICS = "mornye:removed:"


def _removed_mark(others: list[Any], desc: str) -> str:
    frames = sorted((f.lang, f.desc, str(f.text)) for f in others)
    return f"{_REMOVED_LYRICS}{hashlib.sha256(repr(frames).encode()).hexdigest()[:8]}:{desc}"


def _lyrics_desc(desc: str) -> str:
    """The description of a frame, without the mark of removed lyrics."""
    return desc.split(":", 3)[3] if desc.startswith(_REMOVED_LYRICS) else desc


def _is_stale_mark(frame: Any, frames: list[Any]) -> bool:
    """A mark whose other frames are no longer those it was written among:
    another program changed the lyrics since."""
    if not frame.desc.startswith(_REMOVED_LYRICS):
        return False
    others = [f for f in frames if not f.desc.startswith(_REMOVED_LYRICS)]
    return frame.desc != _removed_mark(others, _lyrics_desc(frame.desc))


def _shown_lyrics(id3: ID3) -> Any:
    """The one USLT the reader shows: the mark of removed lyrics while it
    holds, else the first with text by description (none first) and language.
    The order of the frames in the file changes with their size when it is
    saved, so it cannot decide."""
    frames = id3.getall("USLT")
    marked = [
        f
        for f in frames
        if f.desc.startswith(_REMOVED_LYRICS) and not _is_stale_mark(f, frames)
    ]
    return min(
        marked or [f for f in frames if str(f.text).strip()],
        key=lambda f: (f.desc, f.lang),
        default=None,
    )


def _read_id3_container_tags(id3: ID3 | None) -> EmbeddedTags:
    """Reads back tags from an already-open ID3 instance (MP3 / WAV / AIFF)."""
    result = EmbeddedTags()
    if id3 is None:
        return result

    for frame in id3.values():
        fid = frame.FrameID
        name = next(iter(_id3_names(frame)), None)
        values = getattr(frame, "text", None)
        if name and fid != "USLT" and isinstance(values, list) and len(values) > 1:
            name = "ORGANIZATION" if fid == "TPUB" else name
            result.multi[name] = [str(v) for v in values]

        if fid == "APIC":
            if result.cover_data is None or frame.type == PictureType.COVER_FRONT:
                result.cover_data = frame.data
                result.cover_mime = frame.mime or "image/jpeg"
        elif fid == "TXXX":
            if frame.text:
                desc = str(frame.desc).upper()
                result.tags[_ID3_TXXX_REVERSE.get(desc, desc)] = str(frame.text[0])
        elif fid == "UFID":
            # Only MusicBrainz's own. Another owner's identifier is not a
            # MusicBrainz recording id and must not be read back as one.
            if frame.owner == _MB_UFID_OWNER and frame.data:
                result.tags["MUSICBRAINZ_TRACKID"] = frame.data.decode(
                    "utf-8", "replace"
                )
        elif fid == "WXXX" and not frame.desc:
            result.tags["URL"] = frame.url
        elif fid == "TRCK":
            parts = str(frame.text[0]).split("/")
            result.tags["TRACKNUMBER"] = parts[0]
            if len(parts) > 1:
                result.tags["TRACKTOTAL"] = parts[1]
        elif fid == "TPOS":
            parts = str(frame.text[0]).split("/")
            result.tags["DISCNUMBER"] = parts[0]
            if len(parts) > 1:
                result.tags["DISCTOTAL"] = parts[1]
        elif fid in _ID3_REVERSE_MAP:
            key = _ID3_REVERSE_MAP[fid]
            if getattr(frame, "text", None):
                result.tags[key] = str(frame.text[0])

    shown = _shown_lyrics(id3)
    if shown is not None:
        result.lyrics = str(shown.text) or None  # blank: removed by an edit
    return result


# ---------------------------------------------------------------------------
# Internal: write ID3 tags to an MP3 file
# ---------------------------------------------------------------------------


def _embed_id3(
    path: Path,
    tags: dict[str, str],
    cover_data: bytes | None,
    lyrics: str | None,
    lyrics_prov: str,
    cover_mime: str = "image/jpeg",
) -> None:
    """Writes all ID3 tags to an MP3 file."""
    try:
        audio = ID3(str(path))
        audio.delete()
    except ID3NoHeaderError:
        audio = ID3()

    _apply_id3_frames(audio, tags, cover_data, lyrics, lyrics_prov, cover_mime)

    audio.save(str(path), v2_version=3)
    logger.debug("[tagger/mp3] tags written: %s", path.name)


# ---------------------------------------------------------------------------
# Internal: write ID3 tags to a WAV file
# ---------------------------------------------------------------------------


def _embed_wav(
    path: Path,
    tags: dict[str, str],
    cover_data: bytes | None,
    lyrics: str | None,
    lyrics_prov: str,
    cover_mime: str = "image/jpeg",
) -> None:
    """Scrive tag ID3v2 (chunk RIFF) su un file WAV."""
    from mutagen.wave import WAVE

    audio = WAVE(str(path))
    if audio.tags is None:
        audio.add_tags()
    assert audio.tags is not None
    audio.tags.clear()

    _apply_id3_frames(audio.tags, tags, cover_data, lyrics, lyrics_prov, cover_mime)

    audio.save()
    logger.debug("[tagger/wav] tags written: %s", path.name)


# ---------------------------------------------------------------------------
# Internal: write ID3 tags to an AIFF file
# ---------------------------------------------------------------------------


def _embed_aiff(
    path: Path,
    tags: dict[str, str],
    cover_data: bytes | None,
    lyrics: str | None,
    lyrics_prov: str,
    cover_mime: str = "image/jpeg",
) -> None:
    """Scrive tag ID3v2 su un file AIFF."""
    from mutagen.aiff import AIFF

    audio = AIFF(str(path))
    if audio.tags is None:
        audio.add_tags()
    assert audio.tags is not None
    audio.tags.clear()

    _apply_id3_frames(audio.tags, tags, cover_data, lyrics, lyrics_prov, cover_mime)

    audio.save()
    logger.debug("[tagger/aiff] tags written: %s", path.name)


# ---------------------------------------------------------------------------
# Internal: write ID3 tags to a TTA file
# ---------------------------------------------------------------------------


def _embed_tta(
    path: Path,
    tags: dict[str, str],
    cover_data: bytes | None,
    lyrics: str | None,
    lyrics_prov: str,
    cover_mime: str = "image/jpeg",
) -> None:
    """Scrive tag ID3v2 su un file TTA (TrueAudio)."""
    from mutagen.trueaudio import TrueAudio

    audio = TrueAudio(str(path))
    if audio.tags is None:
        audio.add_tags()
    assert audio.tags is not None
    audio.tags.clear()

    _apply_id3_frames(audio.tags, tags, cover_data, lyrics, lyrics_prov, cover_mime)

    audio.save()
    logger.debug("[tagger/tta] tags written: %s", path.name)


# ---------------------------------------------------------------------------
# Internal: write Vorbis Comment tags to a FLAC file
# ---------------------------------------------------------------------------


def _embed_flac(
    path: Path,
    tags: dict[str, str],
    cover_data: bytes | None,
    lyrics: str | None,
    lyrics_prov: str,
    multi_artist: bool,
    credits: dict[str, list[str]] | None = None,
) -> None:
    """Writes all Vorbis Comment tags to a FLAC file."""
    audio = FLAC(str(path))
    audio.delete()

    if lyrics and lyrics.strip():
        tags["LYRICS"] = lyrics
        logger.debug("[tagger/flac] lyrics embedded (%d chars)", len(lyrics))

    for key, val in tags.items():
        if multi_artist and key in ("ARTIST", "ALBUMARTIST") and "," in val:
            # Vorbis Comment standard: repeat the tag for each artist value
            audio[key] = split_credit(val, (credits or {}).get(key))
        else:
            audio[key] = val

    cover_data = fit_cover(cover_data) if cover_data else cover_data
    if cover_data:
        pic = FlacPicture()
        pic.data = cover_data
        pic.type = PictureType.COVER_FRONT
        pic.mime = "image/jpeg"
        audio.add_picture(pic)

    audio.save()
    logger.debug("[tagger/flac] tags written: %s", path.name)


# ---------------------------------------------------------------------------
# Internal: write Vorbis Comment tags to OGG Vorbis / Opus files
# ---------------------------------------------------------------------------


def _embed_vorbis_comment(
    path: Path,
    tags: dict[str, str],
    cover_data: bytes | None,
    lyrics: str | None,
    lyrics_prov: str,
    multi_artist: bool,
    file_cls: type,
    credits: dict[str, list[str]] | None = None,
) -> None:
    """Writes Vorbis Comment tags to an OGG Vorbis or Opus file.

    The OGG container has no native image block like FLAC: the cover is
    embedded following the `METADATA_BLOCK_PICTURE` standard (a base64-encoded
    FLAC Picture block), recognized by all modern players and taggers
    (foobar2000, VLC, MusicBee, Picard, etc.).
    """
    audio = file_cls(str(path))
    audio.delete()

    tags = dict(tags)
    if lyrics and lyrics.strip():
        tags["LYRICS"] = lyrics
        logger.debug("[tagger/ogg] lyrics embedded (%d chars)", len(lyrics))

    for key, val in tags.items():
        if multi_artist and key in ("ARTIST", "ALBUMARTIST") and "," in val:
            audio[key] = split_credit(val, (credits or {}).get(key))
        else:
            audio[key] = val

    # No fit_cover() here. It exists to squeeze artwork under
    # MAX_FLAC_PICTURE_BYTES, which is the ceiling on a *FLAC metadata
    # block* — a 24-bit length field in the FLAC container. An Ogg file has
    # no such block: METADATA_BLOCK_PICTURE is a base64 Vorbis comment, and
    # a Vorbis comment carries a 32-bit length. Applying the FLAC ceiling
    # here re-encoded artwork that would have embedded intact.
    if cover_data:
        import base64

        pic = FlacPicture()
        pic.data = cover_data
        pic.type = PictureType.COVER_FRONT
        pic.mime = "image/jpeg"
        pic.desc = "Cover"
        audio["METADATA_BLOCK_PICTURE"] = [
            base64.b64encode(pic.write()).decode("ascii")
        ]

    audio.save()
    logger.debug("[tagger/ogg] tags written: %s", path.name)


def _embed_oggvorbis(
    path, tags, cover_data, lyrics, lyrics_prov, multi_artist, credits=None
) -> None:
    from mutagen.oggvorbis import OggVorbis

    _embed_vorbis_comment(
        path, tags, cover_data, lyrics, lyrics_prov, multi_artist, OggVorbis, credits
    )


def _embed_oggopus(
    path, tags, cover_data, lyrics, lyrics_prov, multi_artist, credits=None
) -> None:
    from mutagen.oggopus import OggOpus

    _embed_vorbis_comment(
        path, tags, cover_data, lyrics, lyrics_prov, multi_artist, OggOpus, credits
    )


def _read_vorbis_comment_tags(path: Path, file_cls: type) -> EmbeddedTags:
    audio = file_cls(str(path))
    result = EmbeddedTags()

    for key in audio:
        if key.upper() == "METADATA_BLOCK_PICTURE":
            continue
        values = [v for v in audio[key] if v]
        if not values:
            continue
        key_up = key.upper()
        if len(values) > 1 and key_up not in _LYRICS_TAGS:
            result.multi[key_up] = list(values)
        if key_up in _LYRICS_TAGS:
            result.lyrics = values[0]
        elif key_up in _MULTI_VALUE_TAGS:
            result.tags[key_up] = ", ".join(values)
        else:
            result.tags[key_up] = values[0]

    pic_values = audio.get("METADATA_BLOCK_PICTURE") or audio.get(
        "metadata_block_picture"
    )
    if pic_values:
        import base64

        pictures = []
        for value in pic_values:
            try:
                pictures.append(FlacPicture(base64.b64decode(value)))
            except Exception as exc:
                logger.debug("[tagger/ogg] could not decode cover: %s", exc)
        if pictures:
            pic = next(
                (p for p in pictures if p.type == PictureType.COVER_FRONT),
                pictures[0],
            )
            result.cover_data = pic.data
            result.cover_mime = pic.mime or "image/jpeg"

    return result


# ---------------------------------------------------------------------------
# Internal: write ASF attributes to a WMA file
# ---------------------------------------------------------------------------


def _build_wm_picture(
    data: bytes, mime: str, desc: str = "Cover", pic_type: int = 3
) -> bytes:
    """Builds a `WM/Picture` attribute value per the ASF picture layout.

    Layout: 1 byte picture type, 4 bytes (LE) image size, UTF-16LE
    null-terminated MIME type, UTF-16LE null-terminated description,
    then the raw image bytes.
    """
    mime_bytes = mime.encode("utf-16-le") + b"\x00\x00"
    desc_bytes = desc.encode("utf-16-le") + b"\x00\x00"
    header = (
        struct.pack("<B", pic_type)
        + struct.pack("<I", len(data))
        + mime_bytes
        + desc_bytes
    )
    return header + data


def _parse_wm_picture(data: bytes) -> tuple[bytes, str]:
    """Parses a `WM/Picture` attribute value back into (image_bytes, mime)."""
    if len(data) < 5:
        return b"", "image/jpeg"

    size = struct.unpack("<I", data[1:5])[0]
    pos = 5

    def _read_wstr(start: int) -> tuple[str, int]:
        end = start
        while end + 1 < len(data) and data[end : end + 2] != b"\x00\x00":
            end += 2
        return data[start:end].decode("utf-16-le", errors="ignore"), end + 2

    mime, pos = _read_wstr(pos)
    _desc, pos = _read_wstr(pos)
    img_data = data[pos : pos + size] if size else data[pos:]
    return img_data, mime or "image/jpeg"


def _embed_asf(
    path: Path,
    tags: dict[str, str],
    cover_data: bytes | None,
    lyrics: str | None,
    lyrics_prov: str,
) -> None:
    """Scrive attributi ASF su un file WMA."""
    from mutagen.asf import ASF, ASFByteArrayAttribute

    audio = ASF(str(path))
    assert audio.tags is not None
    audio.tags.clear()

    track_num = tags.get("TRACKNUMBER")
    disc_num = tags.get("DISCNUMBER")
    if track_num:
        audio.tags["WM/TrackNumber"] = str(track_num)
    if disc_num:
        audio.tags["WM/PartOfSet"] = str(disc_num)

    skip = {
        "TRACKNUMBER",
        "TRACKTOTAL",
        "DISCNUMBER",
        "DISCTOTAL",
        "URL",
        "DESCRIPTION",
    }
    for key, val in tags.items():
        key_up = key.upper()
        if key_up in skip or not val:
            continue
        audio.tags[_asf_key(key_up)] = str(val)

    if lyrics and lyrics.strip():
        audio.tags["WM/Lyrics"] = lyrics
        logger.debug("[tagger/wma] lyrics embedded (%d chars)", len(lyrics))

    if cover_data:
        pic_bytes = _build_wm_picture(cover_data, "image/jpeg")
        audio.tags["WM/Picture"] = [ASFByteArrayAttribute(pic_bytes)]

    audio.save()
    logger.debug("[tagger/wma] tags written: %s", path.name)


def _read_asf_tags(path: Path) -> EmbeddedTags:
    from mutagen.asf import ASF

    audio = ASF(str(path))
    result = EmbeddedTags()

    for key, values in cast("dict[str, Any]", audio.tags or {}).items():
        if not values:
            continue

        if key == "WM/Picture":
            try:
                raw = next(
                    (bytes(v.value) for v in values if bytes(v.value)[:1] == b"\x03"),
                    bytes(values[0].value),
                )
                img, mime = _parse_wm_picture(raw)
                if img:
                    result.cover_data = img
                    result.cover_mime = mime
            except Exception as exc:
                logger.debug("[tagger/wma] could not decode cover: %s", exc)
            continue

        if key == "WM/Lyrics":
            result.lyrics = str(values[0])
            continue

        if key == "WM/TrackNumber":
            result.tags["TRACKNUMBER"] = str(values[0])
            continue

        if key == "WM/PartOfSet":
            result.tags["DISCNUMBER"] = str(values[0])
            continue

        name = _ASF_NAMES.get(key)
        if name is None:
            continue
        result.tags[name] = str(values[0])
        if len(values) > 1:
            result.multi[name] = [str(v) for v in values]

    return result


# ---------------------------------------------------------------------------
# Internal: write APEv2 tags (WavPack / Monkey's Audio / Musepack / TTA)
# ---------------------------------------------------------------------------


def _apev2_class_for(suffix: str) -> type:
    if suffix == ".wv":
        from mutagen.wavpack import WavPack

        return WavPack
    if suffix == ".ape":
        from mutagen.monkeysaudio import MonkeysAudio

        return MonkeysAudio
    if suffix in (".mpc", ".mp+"):
        from mutagen.musepack import Musepack

        return Musepack

    from mutagen.apev2 import APEv2File

    return APEv2File


def _embed_apev2(
    path: Path,
    tags: dict[str, str],
    cover_data: bytes | None,
    lyrics: str | None,
    lyrics_prov: str,
    file_cls: type,
) -> None:
    """Scrive tag APEv2 su file WavPack / Monkey's Audio / Musepack / TrueAudio."""
    from mutagen.apev2 import APEBinaryValue

    audio = file_cls(str(path))
    if audio.tags is None:
        audio.add_tags()
    audio.tags.clear()

    track_num = tags.get("TRACKNUMBER", "0")
    track_total = tags.get("TRACKTOTAL", "0")
    disc_num = tags.get("DISCNUMBER", "1")
    disc_total = tags.get("DISCTOTAL", "1")

    if track_num and track_num != "0":
        audio.tags["Track"] = (
            f"{track_num}/{track_total}"
            if track_total and track_total != "0"
            else track_num
        )
    if disc_num and disc_total and disc_total != "1":
        audio.tags["Disc"] = f"{disc_num}/{disc_total}"

    skip = {
        "TRACKNUMBER",
        "TRACKTOTAL",
        "DISCNUMBER",
        "DISCTOTAL",
        "URL",
        "DESCRIPTION",
    }
    for key, val in tags.items():
        key_up = key.upper()
        if key_up in skip or not val:
            continue
        audio.tags[_apev2_key(key_up)] = str(val)

    if tags.get("URL"):
        audio.tags["Weblink"] = tags["URL"]

    if lyrics and lyrics.strip():
        audio.tags["Lyrics"] = lyrics
        logger.debug("[tagger/apev2] lyrics embedded (%d chars)", len(lyrics))

    if cover_data:
        value = b"Cover Art (Front).jpg\x00" + cover_data
        audio.tags["Cover Art (Front)"] = APEBinaryValue(value)

    audio.save()
    logger.debug("[tagger/apev2] tags written: %s", path.name)


def _read_apev2_tags(path: Path, file_cls: type) -> EmbeddedTags:
    audio = file_cls(str(path))
    result = EmbeddedTags()
    if audio.tags is None:
        return result

    reverse = {v.upper(): k for k, v in _APEV2_MAP.items()}

    for key, value in audio.tags.items():
        key_up = key.upper()

        if key_up.startswith("COVER ART"):
            if result.cover_data is not None and key_up != "COVER ART (FRONT)":
                continue
            raw = bytes(value)
            img = raw.split(b"\x00", 1)[1] if b"\x00" in raw else raw
            result.cover_data = img
            result.cover_mime = (
                "image/png" if img[:8] == b"\x89PNG\r\n\x1a\n" else "image/jpeg"
            )
            continue

        if key_up == "LYRICS":
            result.lyrics = str(value)
            continue

        if key_up == "TRACK":
            parts = str(value).split("/")
            result.tags["TRACKNUMBER"] = parts[0]
            if len(parts) > 1:
                result.tags["TRACKTOTAL"] = parts[1]
            continue

        if key_up == "DISC":
            parts = str(value).split("/")
            result.tags["DISCNUMBER"] = parts[0]
            if len(parts) > 1:
                result.tags["DISCTOTAL"] = parts[1]
            continue

        name = reverse.get(key_up, key_up.replace(" ", ""))
        result.tags[name] = str(value)
        if "\0" in str(value):
            result.multi[name] = str(value).split("\0")
            if name not in _MULTI_VALUE_TAGS:  # as the other readers show it
                result.tags[name] = result.multi[name][0]

    return result


# ---------------------------------------------------------------------------
# Dispatcher: write tags according to the target file's extension
# ---------------------------------------------------------------------------


async def _write_tags_async(
    path: Path,
    tags: dict[str, str],
    cover_data: bytes | None,
    lyrics: str | None,
    lyrics_prov: str,
    multi_artist: bool,
    suffix: str,
    credits: dict[str, list[str]] | None = None,
) -> None:
    if suffix in _EXT_FLAC:
        await asyncio.to_thread(
            _embed_flac,
            path,
            tags,
            cover_data,
            lyrics,
            lyrics_prov,
            multi_artist,
            credits,
        )
    elif suffix in _EXT_MP3:
        await asyncio.to_thread(_embed_id3, path, tags, cover_data, lyrics, lyrics_prov)
    elif suffix in _EXT_M4A:
        await asyncio.to_thread(_embed_m4a, path, tags, cover_data, lyrics, lyrics_prov)
    elif suffix in _EXT_OGG_VORBIS:
        await asyncio.to_thread(
            _embed_oggvorbis,
            path,
            tags,
            cover_data,
            lyrics,
            lyrics_prov,
            multi_artist,
            credits,
        )
    elif suffix in _EXT_OPUS:
        await asyncio.to_thread(
            _embed_oggopus,
            path,
            tags,
            cover_data,
            lyrics,
            lyrics_prov,
            multi_artist,
            credits,
        )
    elif suffix in _EXT_WAV:
        await asyncio.to_thread(_embed_wav, path, tags, cover_data, lyrics, lyrics_prov)
    elif suffix in _EXT_AIFF:
        await asyncio.to_thread(
            _embed_aiff, path, tags, cover_data, lyrics, lyrics_prov
        )
    elif suffix in _EXT_TTA:
        await asyncio.to_thread(_embed_tta, path, tags, cover_data, lyrics, lyrics_prov)
    elif suffix in _EXT_WMA:
        await asyncio.to_thread(_embed_asf, path, tags, cover_data, lyrics, lyrics_prov)
    elif suffix in _EXT_APEV2:
        file_cls = _apev2_class_for(suffix)
        await asyncio.to_thread(
            _embed_apev2,
            path,
            tags,
            cover_data,
            lyrics,
            lyrics_prov,
            file_cls,
        )
    else:
        raise MornyeError(ErrorKind.FILE_IO, f"Unsupported file type: {suffix}")


def _tag_int(value: object, default: int = 0) -> int:
    """A tag's numeric value, or `default` when it does not have one.

    Track and disc numbers are text by the time they reach here, and text is
    not always a number. MusicBrainz reports a vinyl track under the
    designation printed on the sleeve — "B2" for side B, track 2 — and a tag
    copied off another file can carry the "3/12" form. int() raises on both.

    That mattered more than it sounds: in _embed_m4a() the conversion ran
    *after* audio.delete(), so one "B2" from MusicBrainz raised, the caller
    in core/transcode.py logged the failure and kept the conversion, and the
    finished ALAC file was left with no tags whatsoever. Reported as
    "Uuugly di Drake non va coi metadata"; the vinyl pressing of C,XOXO is
    the release MusicBrainz picked for that ISRC.
    """
    text = str(value or "").strip()
    if not text:
        return default
    head = text.split("/", 1)[0].strip()
    if head.lstrip("+-").isdigit():
        return int(head)
    # "B2" → 2, "A1" → 1: the digits of a printed designation are still the
    # track's place on its side, which beats discarding the field.
    digits = re.search(r"\d+", head)
    return int(digits.group()) if digits else default


def _embed_m4a(
    path: Path,
    tags: dict[str, str],
    cover_data: bytes | None,
    lyrics: str | None,
    lyrics_prov: str,
) -> None:
    """Writes tags to an M4A/AAC file via mutagen.mp4.MP4."""
    from mutagen.mp4 import MP4, MP4Cover

    # Parsed before the delete, not after: whatever else changes here, the
    # window in which this function can leave a file stripped of the tags it
    # arrived with stays closed.
    track_num = _tag_int(tags.get("TRACKNUMBER"))
    track_total = _tag_int(tags.get("TRACKTOTAL"))
    disc_num = _tag_int(tags.get("DISCNUMBER"), 1)
    disc_total = _tag_int(tags.get("DISCTOTAL"), 1)

    audio = MP4(str(path))
    audio.delete()

    skip = {"TRACKNUMBER", "TRACKTOTAL", "DISCNUMBER", "DISCTOTAL"}

    if track_num:
        audio["trkn"] = [(track_num, track_total)]
    if disc_num:
        audio["disk"] = [(disc_num, disc_total)]

    for key, val in tags.items():
        key_up = key.upper()
        if key_up in skip or not val:
            continue
        m4a_key = _M4A_MAP.get(key_up)
        if m4a_key == "tmpo":
            # Strict on purpose, unlike the track and disc numbers above: a
            # tempo is either a number or it is not, and guessing one out of
            # surrounding text would write a BPM nobody measured.
            with contextlib.suppress(ValueError, TypeError):
                audio[m4a_key] = [int(str(val).strip())]
        elif m4a_key and m4a_key.startswith("----"):
            audio[m4a_key] = [str(val).encode("utf-8")]
        elif m4a_key:
            audio[m4a_key] = [str(val)]
        else:
            freeform = f"----:com.apple.iTunes:{key_up}"
            audio[freeform] = [str(val).encode("utf-8")]

    if lyrics and lyrics.strip():
        audio["\xa9lyr"] = [lyrics]
        logger.debug("[tagger/m4a] lyrics embedded (%d chars)", len(lyrics))

    if cover_data:
        audio["covr"] = [MP4Cover(cover_data, imageformat=MP4Cover.FORMAT_JPEG)]

    audio.save()
    logger.debug("[tagger/m4a] tags written: %s", path.name)


# ---------------------------------------------------------------------------
# Reading tags back out of a file (used when transcoding)
# ---------------------------------------------------------------------------

_MULTI_VALUE_TAGS = {"ARTIST", "ALBUMARTIST", "ARTISTS", "ALBUMARTISTS"}
_LYRICS_TAGS = {"LYRICS", "UNSYNCEDLYRICS"}


@dataclass
class EmbeddedTags:
    """Tags, cover art and lyrics already written into an audio file."""

    tags: dict[str, str] = field(default_factory=dict)
    cover_data: bytes | None = None
    cover_mime: str = "image/jpeg"
    lyrics: str | None = None
    #: All the values of the tags that hold more than one (`tags` shows the
    #: first, or the artists joined). The tag editor's undo needs them.
    multi: dict[str, list[str]] = field(default_factory=dict)

    def __bool__(self) -> bool:
        return bool(self.tags or self.cover_data or self.lyrics)


def _read_flac_tags(path: Path, *, include_cover: bool = True) -> EmbeddedTags:
    audio = FLAC(str(path))
    result = EmbeddedTags()

    for key in audio:
        values = [v for v in audio[key] if v]
        if not values:
            continue
        key_up = key.upper()
        if len(values) > 1 and key_up not in _LYRICS_TAGS:
            result.multi[key_up] = list(values)
        if key_up in _LYRICS_TAGS:
            result.lyrics = values[0]
        elif key_up in _MULTI_VALUE_TAGS:
            result.tags[key_up] = ", ".join(values)
        else:
            result.tags[key_up] = values[0]

    if include_cover and audio.pictures:
        picture = next(
            (p for p in audio.pictures if p.type == PictureType.COVER_FRONT),
            audio.pictures[0],
        )
        result.cover_data = picture.data
        result.cover_mime = picture.mime or "image/jpeg"

    return result


def _cmt_is_comment(tags: Any) -> bool:
    """Whether an MP4 comment atom holds a comment rather than the description:
    the description has an atom of its own, or the comment is repeated in the
    COMMENT one."""
    if "----:com.apple.iTunes:DESCRIPTION" in tags:
        return True
    atom = {str(v) for v in tags.get("\xa9cmt", [])}
    if atom == {""}:  # a removed comment
        return True
    repeated = tags.get("----:com.apple.iTunes:COMMENT", [])
    return bool(atom) and atom <= {bytes(v).decode("utf-8", "ignore") for v in repeated}


def _read_m4a_tags(path: Path, *, include_cover: bool = True) -> EmbeddedTags:
    from mutagen.mp4 import MP4, MP4Cover

    audio = MP4(str(path))
    result = EmbeddedTags()
    # LABEL and ORGANIZATION share the same atom: ORGANIZATION wins on read
    reverse_map = {v: k for k, v in _M4A_MAP.items() if k != "LABEL"}
    reverse_map |= {v: k for k, v in _M4A_SORT.items()}

    for key, value in cast("dict[str, Any]", audio.tags or {}).items():
        if not value or (key == "\xa9cmt" and _cmt_is_comment(audio.tags)):
            continue

        if key == "covr" and include_cover:
            cover = value[0]
            result.cover_data = bytes(cover)
            result.cover_mime = (
                "image/png"
                if getattr(cover, "imageformat", None) == MP4Cover.FORMAT_PNG
                else "image/jpeg"
            )
            continue

        if key == "\xa9lyr":
            result.lyrics = str(value[0])
            continue

        if key in ("trkn", "disk"):
            number, total = (list(value[0]) + [0, 0])[:2]
            prefix = "TRACK" if key == "trkn" else "DISC"
            if number:
                result.tags[f"{prefix}NUMBER"] = str(number)
            if total:
                result.tags[f"{prefix}TOTAL"] = str(total)
            continue

        name = reverse_map.get(key)
        if name is None and key.startswith("----:"):
            name = key.rsplit(":", 1)[-1].upper()
        if name is None:
            continue  # atom applicativo (encoder, purchase date, …)

        values = [
            v.decode("utf-8", errors="ignore") if isinstance(v, bytes) else str(v)
            for v in (value if isinstance(value, list) else [value])
        ]
        result.tags[name] = values[0]
        if len(values) > 1:
            result.multi[name] = values

    return result


def read_embedded_tags(
    filepath: str | Path,
    *,
    include_cover: bool = True,
) -> EmbeddedTags:
    """Reads back the tags a provider embedded into a downloaded file.

    Returns an empty `EmbeddedTags` for formats we do not need to read
    (the caller then keeps whatever tags the converter carried over).
    """
    path = Path(filepath)
    suffix = path.suffix.lower()

    try:
        if suffix in _EXT_FLAC:
            return _read_flac_tags(path, include_cover=include_cover)
        if suffix in _EXT_M4A:
            return _read_m4a_tags(path, include_cover=include_cover)
        if suffix in _EXT_MP3:
            return _read_id3_container_tags(ID3(str(path)))
        if suffix in _EXT_WAV:
            from mutagen.wave import WAVE

            return _read_id3_container_tags(WAVE(str(path)).tags)
        if suffix in _EXT_AIFF:
            from mutagen.aiff import AIFF

            return _read_id3_container_tags(AIFF(str(path)).tags)
        if suffix in _EXT_OGG_VORBIS:
            from mutagen.oggvorbis import OggVorbis

            return _read_vorbis_comment_tags(path, OggVorbis)
        if suffix in _EXT_OPUS:
            from mutagen.oggopus import OggOpus

            return _read_vorbis_comment_tags(path, OggOpus)
        if suffix in _EXT_TTA:
            from mutagen.trueaudio import TrueAudio

            return _read_id3_container_tags(TrueAudio(str(path)).tags)
        if suffix in _EXT_WMA:
            return _read_asf_tags(path)
        if suffix in _EXT_APEV2:
            file_cls = _apev2_class_for(suffix)
            return _read_apev2_tags(path, file_cls)
    except ID3NoHeaderError:
        return EmbeddedTags()
    except Exception as exc:
        logger.warning("[tagger] could not read tags from %s: %s", path.name, exc)
        return EmbeddedTags()

    logger.debug("[tagger] no tag reader for %s — skipping transfer", suffix)
    return EmbeddedTags()


# ---------------------------------------------------------------------------
# Keeping what a file has when only some of its tags change (the tag editor)
# ---------------------------------------------------------------------------

#: Stand-ins for the lyrics and the cover in a set of changed tag names.
LYRICS_CHANGE = "\0lyrics"
COVER_CHANGE = "\0cover"

_NUMBER_PAIRS = {
    "TRACK": {"TRACKNUMBER", "TRACKTOTAL"},
    "DISC": {"DISCNUMBER", "DISCTOTAL"},
}


def _shared_names(table: dict[str, str], key: str) -> set[str]:
    """Every tag name a mapping table sends to the native `key`."""
    return {name for name, native in table.items() if native.upper() == key.upper()}


def _id3_names(frame: Any) -> set[str]:
    fid = frame.FrameID
    if fid == "USLT":
        return {LYRICS_CHANGE}
    if fid == "TXXX":
        desc = str(frame.desc).upper()
        return {_ID3_TXXX_REVERSE.get(desc, desc)}
    if fid == "UFID":
        return {"MUSICBRAINZ_TRACKID"} if frame.owner == _MB_UFID_OWNER else set()
    if fid == "WXXX":  # a described link ("Artist page") is not the URL
        return set() if frame.desc else {"URL"}
    if fid in ("TRCK", "TPOS"):
        return _NUMBER_PAIRS["TRACK" if fid == "TRCK" else "DISC"]
    if fid == "TPUB":
        return {"LABEL", "ORGANIZATION"}
    if fid in ("TYER", "TDAT", "TIME"):  # v2.3 dates
        return {"DATE"}
    if fid == "TORY":
        return {"ORIGINALDATE"}
    return {_ID3_REVERSE_MAP[fid]} if fid in _ID3_REVERSE_MAP else set()


def _vorbis_names(key: str) -> set[str]:
    return {LYRICS_CHANGE} if key.upper() in _LYRICS_TAGS else {key.upper()}


def _mp4_names(key: str) -> set[str]:
    if key == "\xa9lyr":
        return {LYRICS_CHANGE}
    if key in ("trkn", "disk"):
        return _NUMBER_PAIRS["TRACK" if key == "trkn" else "DISC"]
    names = _shared_names(_M4A_MAP | _M4A_SORT, key)
    if not names and key.startswith("----:"):
        names = {key.rsplit(":", 1)[-1].upper()}
    return names


def _asf_names(key: str, candidates: set[str]) -> set[str]:
    if key == "WM/Lyrics":
        return {LYRICS_CHANGE}
    if key == "WM/TrackNumber":
        return {"TRACKNUMBER"}
    if key == "WM/PartOfSet":
        return {"DISCNUMBER"}
    return {n for n in candidates if _asf_key(n).casefold() == key.casefold()}


def _apev2_names(key: str, candidates: set[str]) -> set[str]:
    key_up = key.upper()
    if key_up == "LYRICS":
        return {LYRICS_CHANGE}
    if key_up in _NUMBER_PAIRS:
        return _NUMBER_PAIRS[key_up]
    if key_up == "WEBLINK":
        return {"WEBLINK", "URL"}
    # Both the name the writer gives this item and the one the reader does.
    return {n for n in candidates if _apev2_key(n).upper() == key_up} | (
        _shared_names(_APEV2_MAP, key) or {key_up.replace(" ", "")}
    )


def _open_id3(path: Path, file_cls: Any) -> Any:
    """Opens the ID3 tags of `path` with the frames as stored: translating
    them drops frames and turns v2.3 dates into v2.4 ones."""
    audio = file_cls(str(path), translate=False)
    tags = audio if isinstance(audio, ID3) else audio.tags
    if tags is None:
        return audio
    if tags.version[:2] == (2, 3):
        # So that an ID3v1 trailer is read as v2.3 frames too.
        audio = file_cls(str(path), translate=False, v2_version=3)
    elif tags.version[1] != 4:
        return file_cls(str(path), v2_version=3)  # v2.2 and v1 need translating
    if file_cls is ID3:
        # A year in the ID3v1 trailer must not join the one already there.
        stored = ID3(str(path), translate=False, load_v1=False)
        years = [fid for fid in ("TDRC", "TYER") if fid in stored]
        for fid in ("TDRC", "TYER"):
            if years and fid not in years:
                audio.delall(fid)
    return audio


def open_native_tags(path: Path) -> Any:
    """The mutagen object of `path` with its tags exactly as stored. Raises
    when they cannot be read; a file with no tags gets an empty container."""
    suffix = path.suffix.lower()
    if suffix in _EXT_MP3:
        try:
            return _open_id3(path, ID3)
        except ID3NoHeaderError:
            empty = ID3()
            empty.version = (2, 3, 0)
            return empty
    file_cls: Any
    if suffix in _EXT_FLAC:
        file_cls = FLAC
    elif suffix in _EXT_M4A:
        from mutagen.mp4 import MP4 as file_cls
    elif suffix in _EXT_OGG_VORBIS:
        from mutagen.oggvorbis import OggVorbis as file_cls
    elif suffix in _EXT_OPUS:
        from mutagen.oggopus import OggOpus as file_cls
    elif suffix in _EXT_WAV:
        from mutagen.wave import WAVE as file_cls
    elif suffix in _EXT_AIFF:
        from mutagen.aiff import AIFF as file_cls
    elif suffix in _EXT_TTA:
        from mutagen.trueaudio import TrueAudio as file_cls
    elif suffix in _EXT_WMA:
        from mutagen.asf import ASF as file_cls
    else:
        file_cls = _apev2_class_for(suffix)
    if suffix in _EXT_WAV | _EXT_AIFF | _EXT_TTA:
        audio = _open_id3(path, file_cls)
    else:
        audio = file_cls(str(path))
    if audio.tags is None:
        audio.add_tags()
        if isinstance(audio.tags, ID3):
            audio.tags.version = (2, 3, 0)
    return audio


def _native_entries(tags: Any, suffix: str) -> list[tuple[str, Any]]:
    if isinstance(tags, ID3):
        return list(tags.items())
    if suffix in _EXT_M4A:
        # One entry per picture, so each can be kept or dropped.
        return [
            (key, item)
            for key, value in tags.items()
            for item in (value if key == "covr" else [value])
        ]
    if suffix in _EXT_APEV2:
        return list(tags.items())
    return list(tags)  # Vorbis comments and ASF are lists of pairs


def _picture(suffix: str, key: str, value: Any) -> tuple[int, bytes] | None:
    """(picture type, image) of a native entry, None when it is not one."""
    if key.startswith("APIC"):
        return int(value.type), value.data
    if key == "covr":
        return 0, bytes(value)
    if key.upper() == "METADATA_BLOCK_PICTURE":
        import base64

        try:
            picture = FlacPicture(base64.b64decode(value))
        except Exception:
            return 0, b""
        return int(picture.type), picture.data
    if key == "WM/Picture":
        raw = bytes(value.value)
        return (raw or b"\x00")[0], _parse_wm_picture(raw)[0]
    if suffix in _EXT_APEV2 and key.upper().startswith("COVER ART"):
        front = key.upper() == "COVER ART (FRONT)"
        return 3 if front else 4, bytes(value).split(b"\x00", 1)[-1]
    return None


def _replaced_pictures(types: list[int], removing: bool) -> set[int]:
    """Which pictures go: all of them when the cover is removed. A new cover
    takes the place of the front covers, else of an untyped one shown as the
    cover; booklets and back covers stay."""
    if removing:
        return set(range(len(types)))
    front = {i for i, kind in enumerate(types) if kind == PictureType.COVER_FRONT}
    if not front and types and types[0] == 0:
        return {0}
    return front


def _with_values(suffix: str, key: str, value: Any, values: list[str]) -> list:
    """The writer's entry, holding all of `values`."""
    if hasattr(value, "text"):  # an ID3 frame
        value.text = values
        return [(key, value)]
    if suffix in _EXT_M4A:
        if key.startswith("----"):
            return [(key, [v.encode("utf-8") for v in values])]
        return [(key, [int(v) for v in values] if key == "tmpo" else values)]
    if suffix in _EXT_WMA:
        from mutagen.asf import ASFUnicodeAttribute

        return [(key, ASFUnicodeAttribute(v)) for v in values]
    if suffix in _EXT_APEV2:
        from mutagen.apev2 import TEXT, APEValue

        return [(key, APEValue("\0".join(values), TEXT))]
    if suffix in _EXT_FLAC | _EXT_OGG_VORBIS | _EXT_OPUS:
        return [(key, v) for v in values]
    return [(key, value)]


def merge_native_tags(
    original: Any,
    written: Any,
    path: Path,
    changed: set[str],
    tags: dict[str, str],
    cover_data: bytes | None,
    multi: dict[str, list[str]],
) -> None:
    """Saves to `path` its `original` tags (from open_native_tags()) with
    only the `changed` ones taken from `written`: the same from a copy of
    the file that a format writer has rewritten."""
    suffix = path.suffix.lower()
    old_tags = original if isinstance(original, ID3) else original.tags
    new_tags = written if isinstance(written, ID3) else written.tags
    candidates = changed | set(tags)

    def names(key: str, value: Any) -> set[str]:
        if isinstance(old_tags, ID3):
            return _id3_names(value)
        if suffix in _EXT_M4A:
            return _mp4_names(key)
        if suffix in _EXT_WMA:
            return _asf_names(key, candidates)
        if suffix in _EXT_APEV2:
            return _apev2_names(key, candidates)
        return _vorbis_names(key)

    old = _native_entries(old_tags, suffix)
    pictures = {
        i: picture
        for i, entry in enumerate(old)
        if (picture := _picture(suffix, *entry)) is not None
    }
    dropped: set[int] = set()
    if COVER_CHANGE in changed:
        order = list(pictures)
        types = [pictures[i][0] for i in order]
        dropped = {order[n] for n in _replaced_pictures(types, cover_data is None)}
    kept = [image for i, (_, image) in pictures.items() if i not in dropped]
    if "URL" in changed and isinstance(old_tags, ID3):
        # Mornye's writers repeat the link in a comment; it goes with the link.
        links = {f.url for f in old_tags.getall("WXXX") if not f.desc}
        dropped |= {
            i
            for i, (_, f) in enumerate(old)
            if f.FrameID == "COMM" and not f.desc and str(f) in links
        }
    # Lyrics in further languages or descriptions are not the edited ones.
    shown = None
    if isinstance(old_tags, ID3) and LYRICS_CHANGE in changed:
        shown = _shown_lyrics(old_tags)
    others = {
        i
        for i, (key, frame) in enumerate(old)
        if shown is not None
        and key.startswith("USLT")
        and key != shown.HashKey
        and not frame.desc.startswith(_REMOVED_LYRICS)
    }
    # A comment atom that holds a comment is never the description's to
    # change. It follows the COMMENT atom only when the two say the same.
    comment_atom = suffix in _EXT_M4A and _cmt_is_comment(old_tags)
    in_step = comment_atom and [v for v in old_tags.get("\xa9cmt", []) if v] == [
        bytes(v).decode("utf-8", "ignore")
        for v in old_tags.get("----:com.apple.iTunes:COMMENT", [])
    ]

    def old_names(key: str, value: Any) -> set[str]:
        if comment_atom and key == "\xa9cmt":
            return {"COMMENT"} if in_step else set()
        return names(key, value)

    result = [
        entry
        for i, entry in enumerate(old)
        if i not in dropped
        and (i in pictures or i in others or not old_names(*entry) & changed)
    ]

    if "URL" in changed and isinstance(old_tags, ID3):
        # The writer's link comment, only where it takes no other's place:
        # a file that had no link yet, or whose link comment just went.
        had_link = any(not f.desc for f in old_tags.getall("WXXX"))
        link_gone = any(old[i][1].FrameID == "COMM" for i in dropped)
        if (link_gone or not had_link) and not any(
            f.FrameID == "COMM" and not f.desc for _, f in result
        ):
            result += [
                (k, f)
                for k, f in new_tags.items()
                if f.FrameID == "COMM" and not f.desc
            ]

    present = set(tags) | {LYRICS_CHANGE}
    added: list[tuple[str, Any]] = []
    done: set[str] = set()
    for key, value in _native_entries(new_tags, suffix):
        picture = _picture(suffix, key, value)
        if picture is not None:
            if COVER_CHANGE not in changed or cover_data is None:
                continue
            if key == "covr":
                # MP4 pictures have no type: the first one is the cover.
                result = [e for e in result if e[0] != key or bytes(e[1]) != picture[1]]
                result.insert(0, (key, value))
            elif picture[1] not in kept:
                result.append((key, value))
            continue
        found = names(key, value)
        # A writer also fills in what nobody set (track 0, disc 1).
        if not (found & changed and found & present):
            continue
        if shown is not None and LYRICS_CHANGE in found:
            value.lang, value.desc = shown.lang, _lyrics_desc(shown.desc)
        if comment_atom and key == "\xa9cmt":  # the writer's description
            key = "----:com.apple.iTunes:DESCRIPTION"
            value = [v.encode("utf-8") for v in value]
        several = next((multi[n] for n in found if n in multi), None)
        if several is None:
            added.append((key, value))
        elif key not in done:
            done.add(key)
            added.extend(_with_values(suffix, key, value, several))
    if (
        shown is not None
        and not any(key.startswith("USLT") for key, _ in added)
        and (others or (shown.lang, _lyrics_desc(shown.desc)) != ("eng", ""))
    ):
        # Left blank rather than removed: another language would otherwise
        # take its place, and an undo could not tell where to put it back.
        desc = _removed_mark([old[i][1] for i in others], _lyrics_desc(shown.desc))
        blank = USLT(encoding=shown.encoding, lang=shown.lang, desc=desc, text="")
        added.append((blank.HashKey, blank))
    if in_step and "COMMENT" in changed:
        comment = [
            bytes(v).decode("utf-8")
            for key, value in added
            if key == "----:com.apple.iTunes:COMMENT"
            for v in value
        ]
        # Left empty when removed, so that an undo knows to fill it again.
        added.append(("\xa9cmt", comment or [""]))
    if isinstance(old_tags, ID3) and old_tags.version[1] == 3:
        _keep_v23_dates(old_tags, added)
    if suffix in _EXT_M4A:
        # The writer fills in "of 1" for a disc whose total nobody has.
        for i, (key, value) in enumerate(added):
            if key in ("trkn", "disk"):
                kind = "TRACK" if key == "trkn" else "DISC"
                number, total = value[0]
                if f"{kind}NUMBER" not in tags:
                    number = 0
                if f"{kind}TOTAL" not in tags:
                    total = 0
                added[i] = (key, [(number, total)])
            for name, atom in _M4A_SORT.items():
                if key == f"----:com.apple.iTunes:{name}":
                    added[i] = (atom, [bytes(v).decode("utf-8") for v in value])
    if (
        suffix in _EXT_APEV2
        and changed & _NUMBER_PAIRS["DISC"]
        and "DISCNUMBER" in tags
        and not any(key == "Disc" for key, _ in added)
    ):
        # The writer leaves out a disc with no total.
        from mutagen.apev2 import TEXT, APEValue

        disc = "/".join(filter(None, (tags["DISCNUMBER"], tags.get("DISCTOTAL"))))
        added.append(("Disc", APEValue(disc, TEXT)))
    result.extend(added)

    if isinstance(old_tags, ID3):
        old_tags.clear()
        for _, frame in result:
            # Two pictures can share a description.
            while hasattr(frame, "desc") and frame.HashKey in old_tags:
                frame.desc += " "
            old_tags.add(frame)
    elif suffix in _EXT_M4A:
        old_tags.clear()
        covers = [value for key, value in result if key == "covr"]
        for key, value in result:
            old_tags[key] = covers if key == "covr" else value
    elif suffix in _EXT_APEV2:
        old_tags.clear()
        for key, value in result:
            old_tags[key] = value
    else:
        old_tags[:] = result

    if suffix in _EXT_FLAC and COVER_CHANGE in changed:
        flac_pictures = list(original.pictures)
        types = [p.type for p in flac_pictures]
        gone = _replaced_pictures(types, cover_data is None)
        original.clear_pictures()
        for i, flac_picture in enumerate(flac_pictures):
            if i not in gone:
                original.add_picture(flac_picture)
        if cover_data is not None:
            new = written.pictures[-1]
            if new.data not in [p.data for p in original.pictures]:
                original.add_picture(new)

    if isinstance(old_tags, ID3):
        version = 4 if old_tags.version[1] == 4 else 3
        original.save(str(path), v2_version=version, v23_sep=None)
    else:
        original.save(str(path))


def _keep_v23_dates(old_tags: ID3, added: list[tuple[str, Any]]) -> None:
    """Writes a changed date as TYER/TORY in a file that had those frames,
    when they can hold all of it. `added` (the changed frames only) is
    changed in place."""
    had = {f.FrameID for f in old_tags.values()}
    for new_id, old_id, lengths in (("TDRC", "TYER", (4, 10)), ("TDOR", "TORY", (4,))):
        for entry in list(added):
            frame = entry[1]
            if old_id not in had or frame.FrameID != new_id:
                continue
            if len(frame.text) != 1 or len(str(frame.text[0])) not in lengths:
                continue
            converted = ID3()
            converted.add(frame)
            converted.update_to_v23()
            added.remove(entry)
            added.extend(converted.items())


#: Formats that store tags the same way: their native entries move as they are.
_TAG_FAMILIES = (
    _EXT_MP3 | _EXT_WAV | _EXT_AIFF | _EXT_TTA,
    _EXT_FLAC | _EXT_OGG_VORBIS | _EXT_OPUS,
    _EXT_M4A,
    _EXT_APEV2,
)

#: Names of entries that describe the encoded stream, not the song.
_ENCODING_NAMES = {
    "ENCODER",
    "ENCODEDBY",
    "ENCODERSETTINGS",
    "ENCODERSOPTIONS",
    "ENCODINGSETTINGS",
    "ENCODINGPARAMS",
    "ENCODINGTOOL",
    "LENGTH",
    "ITUNSMPB",
    "SEEKTABLE",
    "WAVEFORMATEXTENSIBLECHANNELMASK",
    "MAJORBRAND",
    "MINORVERSION",
    "COMPATIBLEBRANDS",
}
_ENCODING_FRAMES = {
    "TSSE",
    "TENC",
    "TLEN",
    "TSIZ",
    "TFLT",
    "TDEN",
    "MLLT",
    "SEEK",
    "ASPI",
}


def _describes_encoding(name: str) -> bool:
    return re.sub(r"[^A-Z0-9]", "", name.upper()) in _ENCODING_NAMES


def _copy_native_tags(source: Path, dest: Path) -> bool:
    """Gives `dest` the native entries and pictures of `source`, both of one
    tag family."""
    src_suffix, suffix = source.suffix.lower(), dest.suffix.lower()
    original = open_native_tags(source)
    old = original if isinstance(original, ID3) else original.tags
    audio = open_native_tags(dest)
    new = audio if isinstance(audio, ID3) else audio.tags

    if isinstance(old, ID3):
        frames = [
            f
            for f in old.values()
            if not (f.FrameID == "USLT" and _is_stale_mark(f, old.getall("USLT")))
            and f.FrameID not in _ENCODING_FRAMES
            and not _describes_encoding(getattr(f, "desc", ""))
        ]
        if not frames:
            return False
        new.clear()
        for frame in frames:
            new.add(frame)
        version = 4 if old.version[1] == 4 else 3
        audio.save(str(dest), v2_version=version, v23_sep=None)
        return True

    if src_suffix in _EXT_M4A:
        entries = {
            key: value
            for key, value in old.items()
            if key not in ("\xa9too", "\xa9enc")
            and not _describes_encoding(key.rsplit(":", 1)[-1])
        }
    elif src_suffix in _EXT_APEV2:
        entries = {k: v for k, v in old.items() if not _describes_encoding(k)}
    else:
        import base64

        pictures = list(getattr(original, "pictures", []))
        comments = []
        for key, value in old:
            if key.upper() == "METADATA_BLOCK_PICTURE":
                try:
                    pictures.append(FlacPicture(base64.b64decode(value)))
                    continue
                except Exception:
                    logger.debug("[tagger] keeping an unreadable picture as it is")
            if not _describes_encoding(key):
                comments.append((key, value))
        if not comments and not pictures:
            return False
        if suffix in _EXT_FLAC:
            audio.clear_pictures()
            for picture in pictures:
                data = fit_cover(picture.data)
                if data is None:
                    continue
                if data != picture.data:
                    picture.data, picture.mime = data, "image/jpeg"
                audio.add_picture(picture)
        else:
            comments += [
                ("METADATA_BLOCK_PICTURE", base64.b64encode(p.write()).decode("ascii"))
                for p in pictures
            ]
        new[:] = comments
        audio.save()
        return True

    if not entries:
        return False
    new.clear()
    for key, value in entries.items():
        new[key] = value
    audio.save()
    return True


def _plain_comments(path: Path) -> list[str]:
    """The comments in the format's own comment field, where that is not the
    tag the reader returns as COMMENT; without the copy of the track's link."""
    suffix = path.suffix.lower()
    if suffix not in _EXT_MP3 | _EXT_WAV | _EXT_AIFF | _EXT_TTA | _EXT_M4A | _EXT_WMA:
        return []
    try:
        audio = open_native_tags(path)
    except Exception as exc:
        logger.debug("[tagger] no comments read from %s: %s", path.name, exc)
        return []
    tags = audio if isinstance(audio, ID3) else audio.tags
    values: list[Any] = []
    if isinstance(tags, ID3):
        links = {f.url for f in tags.getall("WXXX") if not f.desc}
        values = [
            text
            for f in tags.getall("COMM")
            if not f.desc and str(f) not in links
            for text in f.text
        ]
    elif suffix in _EXT_M4A:
        values = tags.get("\xa9cmt", []) if _cmt_is_comment(tags) else []
    else:
        values = tags.get("Description", [])
    return [str(v) for v in values if str(v)]


def _finish_transfer(
    dest: Path,
    tags: dict[str, str],
    cover_data: bytes | None,
    multi: dict[str, list[str]],
    comments: list[str],
) -> None:
    """Adds what the format writers leave out: further values and the comment."""
    suffix = dest.suffix.lower()
    several = set(multi) - set().union(*_NUMBER_PAIRS.values(), {"BPM"})
    if several:
        merge_native_tags(
            open_native_tags(dest),
            open_native_tags(dest),
            dest,
            several,
            tags,
            cover_data,
            multi,
        )
    description = tags.get("DESCRIPTION") if suffix in _EXT_APEV2 else None
    if not comments and not description:
        return
    audio = open_native_tags(dest)
    native = audio if isinstance(audio, ID3) else audio.tags
    if isinstance(native, ID3):
        native.delall("COMM:")
        native.add(COMM(encoding=3, lang="eng", desc="", text=comments))
        version = 4 if native.version[1] == 4 else 3
        audio.save(str(dest), v2_version=version, v23_sep=None)
        return
    if suffix in _EXT_M4A:
        if not comments:
            return
        # The description moves to its own atom; the COMMENT one reads back.
        if tags.get("DESCRIPTION"):
            native["----:com.apple.iTunes:DESCRIPTION"] = [
                tags["DESCRIPTION"].encode("utf-8")
            ]
        native["----:com.apple.iTunes:COMMENT"] = [v.encode("utf-8") for v in comments]
        native["\xa9cmt"] = comments
    elif suffix in _EXT_WMA:
        native["Description"] = comments
    elif suffix in _EXT_APEV2:
        if description:  # the APEv2 writer has no place for it
            native["Description"] = description
        if comments:
            native["Comment"] = "\0".join(comments)
    else:
        native["COMMENT"] = comments
    audio.save()


#: Formats that hold several artists as separate values.
_VORBIS_SUFFIXES = _EXT_FLAC | _EXT_OGG_VORBIS | _EXT_OPUS
#: Written by the encoder about its own stream: the destination keeps its own.
_STREAM_TAG = "WAVEFORMATEXTENSIBLE_CHANNEL_MASK"


def _stream_tag(path: Path) -> list[str]:
    if path.suffix.lower() not in _VORBIS_SUFFIXES:
        return []
    return list(open_native_tags(path).tags.get(_STREAM_TAG) or [])


def _restore_stream_tag(path: Path, value: list[str]) -> None:
    audio = open_native_tags(path)
    audio.tags[_STREAM_TAG] = value
    audio.save()


async def transfer_tags_async(
    source: str | Path,
    dest: str | Path,
) -> bool:
    """Copies tags, cover art and lyrics from `source` onto `dest`.

    Within one tag family (ID3, Vorbis comments, MP4, APEv2) every entry and
    picture moves as it is. Across families (e.g. FLAC → MP3) go all the
    values of the tags Mornye reads, the comments, the lyrics and the front
    cover; several artists become one "A, B" string except in Vorbis comments;
    ratings have no common scale and stay behind. Entries describing the old
    encoding are never copied. Returns True when tags were written, False when
    the source carried nothing worth transferring.
    """
    src, dest_path = Path(source), Path(dest)
    mask = await asyncio.to_thread(_stream_tag, dest_path)
    written = await _transfer(src, dest_path)
    if written and mask:
        await asyncio.to_thread(_restore_stream_tag, dest_path, mask)
    return written


async def _transfer(src: Path, dest_path: Path) -> bool:
    src_suffix, suffix = src.suffix.lower(), dest_path.suffix.lower()
    if any(src_suffix in f and suffix in f for f in _TAG_FAMILIES):
        return await asyncio.to_thread(_copy_native_tags, src, dest_path)

    embedded = await asyncio.to_thread(read_embedded_tags, src)
    plain = await asyncio.to_thread(_plain_comments, src)
    if not embedded and not plain:
        return False

    tags = {k: v for k, v in embedded.tags.items() if not _describes_encoding(k)}
    multi = {k: v for k, v in embedded.multi.items() if k in tags}
    if suffix not in _VORBIS_SUFFIXES:
        for name in _MULTI_VALUE_TAGS & set(multi):
            tags[name] = ", ".join(v for v in multi.pop(name) if v)
    logical = multi.get("COMMENT") or ([tags["COMMENT"]] if "COMMENT" in tags else [])
    comments = [*logical, *plain]
    # A foreign MP4 comment is read as the description; ID3 players want it
    # in the comment frame too.
    description = tags.get("DESCRIPTION", "")
    if (
        src_suffix in _EXT_M4A
        and suffix in _EXT_MP3 | _EXT_WAV | _EXT_AIFF | _EXT_TTA
        and SOURCE_TAG not in description
    ):
        comments.append(description)
    comments = list(dict.fromkeys(v for v in comments if v))
    await _write_tags_async(
        dest_path,
        dict(tags),
        embedded.cover_data,
        embedded.lyrics,
        "",
        True,
        suffix,
    )
    await asyncio.to_thread(
        _finish_transfer, dest_path, tags, embedded.cover_data, multi, comments
    )
    return True


async def transfer_tags_to_mp3_async(
    source: str | Path,
    dest: str | Path,
) -> bool:
    """Copies tags, cover art and lyrics from `source` onto an MP3 at `dest`.

    Kept as a thin, explicitly-named wrapper around `transfer_tags_async`
    for backward compatibility with existing call sites.
    """
    return await transfer_tags_async(source, dest)


@dataclass
class EmbedOptions:
    first_artist_only: bool = False
    cover_url: str = ""
    embed_lyrics: bool = False
    lyrics_providers: list[str] = field(default_factory=list)
    #: When False, Apple lyrics are embedded as plain line-synced LRC instead
    #: of word-by-word (per-syllable) enhanced LRC. Only affects the "apple"
    #: lyrics provider.
    apple_lyrics_word_by_word: bool = True
    enrich: bool = False
    enrich_providers: list[str] | None = None
    enrich_qobuz_token: str | None = None
    is_album: bool = False
    extra_tags: dict[str, str] = field(default_factory=dict)
    #: What the service the file was downloaded from says about the track it
    #: served (label, ℗ line, UPC, composers…), as tags. It describes the
    #: release actually in the file, so it wins over enrichment — which
    #: looks the track up elsewhere and can land on another edition — except
    #: for the genre, where enrichment's English names are preferred.
    #: Applied only when `enrich` is on.
    source_tags: dict[str, str] = field(default_factory=dict)
    #: The extension the file was downloaded from ("tidal-web"). Enrichment
    #: does not ask it again: its answer is `source_tags`.
    source_extension: str = ""
    #: The link the file was downloaded from, when known: a Flacora tag
    #: writer only runs on tracks from its own service.
    source_url: str = ""
    # When set, ARTIST/ALBUMARTIST are written as a single string joined
    # with this separator (e.g. ", " or " / ") instead of as a multi-value
    # Vorbis Comment field. Multi-value ARTIST fields are the "correct"
    # Vorbis Comment way to store several artists, but some players (e.g.
    # Rekordbox) join multi-value fields with a plain space when displaying
    # them, producing "Artist1Artist2"-style mush with no separator at all.
    # Leave as None to keep the previous behavior (multi-value on
    # FLAC/OGG/Opus, single ", "-joined string elsewhere).
    artist_separator: str | None = None
    #: Measure the file's loudness and write REPLAYGAIN_* tags, so players
    #: even out a library whose tracks come from different masters and eras.
    #: Off by default: the analysis decodes the whole file and costs a few
    #: seconds per track. See core/replaygain.py.
    replaygain: bool = False


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


async def embed_metadata_async(
    filepath: str | Path,
    metadata: TrackMetadata,
    opts: EmbedOptions,
    *,
    cover_data: bytes | None = None,
    session: Any | None = None,
    multi_artist: bool = True,
    write_to: str | Path | None = None,
) -> dict[str, str]:
    """Looks up and writes the tags of a track, and returns the track and disc
    numbers something supplied (the others written are stand-ins). `write_to`
    sends the write to that copy of the file, while the lookups still see
    `filepath`; the metadata extensions are then the caller's to run."""
    path = Path(filepath)
    if not path.exists():
        raise MornyeError(ErrorKind.FILE_IO, f"File not found: {path}")

    suffix = path.suffix.lower()

    if suffix not in SUPPORTED_SUFFIXES:
        logger.warning("[tagger] formato non supportato: %s — skip", path.suffix)
        return {}

    # ── 1. Metadata enrichment ─────────────────────────────────────────────
    enriched_tags: dict[str, str] = {}
    enriched_cover_url: str = ""

    if opts.enrich:
        try:
            from .metadata_enrichment import enrich_metadata_async as _enrich

            enriched = await _enrich(
                track_name=metadata.title,
                artist_name=metadata.first_artist,
                isrc=metadata.isrc,
                providers=opts.enrich_providers,
                qobuz_token=opts.enrich_qobuz_token,
                # What we already know, so the providers' answers can be
                # checked against it: an ISRC lands on a different release
                # at Deezer often enough that its label and barcode need a
                # release to agree with, and iTunes' search needs something
                # to score its hits against.
                album_name=metadata.album,
                duration_ms=metadata.duration_ms,
                skip_extensions=(
                    (opts.source_extension,) if opts.source_extension else ()
                ),
            )
            enriched_tags = enriched.as_tags()
            enriched_cover_url = enriched.cover_url_hd
            if enriched._sources:
                field_names = {"cover_url_hd": "cover", "explicit": "advisory"}
                ", ".join(
                    f"{field_names.get(field, field)} ({provider})"
                    for field, provider in enriched._sources.items()
                )
            logger.debug("[tagger] enriched: %s", list(enriched_tags.keys()))
        except Exception as exc:
            logger.warning("[tagger] enrichment failed: %s", exc)

        for key, value in (opts.source_tags or {}).items():
            if not value or (key == "GENRE" and enriched_tags.get("GENRE")):
                continue
            enriched_tags[key] = value

    # ── 1b. ReplayGain ─────────────────────────────────────────────────────
    # Measured from the file that is about to be tagged, not from the source:
    # a transcode changes the loudness, so anything computed earlier would
    # describe a file the user does not have. Never fatal — a track with no
    # ReplayGain tags plays, it just plays at its own level.
    if opts.replaygain:
        try:
            from .replaygain import replaygain_tags_async

            gain_tags = await replaygain_tags_async(path)
            if gain_tags:
                # Under anything the caller set explicitly: an album-level
                # gain passed in extra_tags should win over a track-level
                # one measured here.
                enriched_tags = {**gain_tags, **enriched_tags}
                logger.debug("[tagger] replaygain: %s", gain_tags)
        except Exception as exc:
            logger.warning("[tagger] replaygain analysis failed: %s", exc)

    # ── 2. Cover art ───────────────────────────────────────────────────────
    if not cover_data:
        best_cover = enriched_cover_url or opts.cover_url or metadata.cover_url
        if best_cover:
            from .spotify_metadata import _maximize_cover_url

            try:
                best_cover = _maximize_cover_url(best_cover)
            except Exception:
                pass
            cover_data = await _fetch_cover_async(best_cover, session)

    # ── 3. Lyrics ──────────────────────────────────────────────────────────
    lyrics: str | None = None
    lyrics_prov: str = ""

    if opts.embed_lyrics and metadata.title and metadata.first_artist:
        try:
            from .lyrics import fetch_lyrics_async

            res = await fetch_lyrics_async(
                track_name=metadata.title,
                artist_name=metadata.first_artist,
                album_name=metadata.album,
                duration_s=metadata.duration_ms // 1000,
                track_id=metadata.id,
                isrc=metadata.isrc,
                providers=opts.lyrics_providers,
                apple_word_by_word=opts.apple_lyrics_word_by_word,
                file_path=str(path),
            )
            if isinstance(res, tuple):
                lyrics, lyrics_prov = res
            else:
                lyrics = res
        except Exception as exc:
            logger.warning("[tagger] lyrics fetch failed: %s", exc)

    # ── 4. Build the base tag dict ──────────────────────────────────────────
    tags = metadata.as_flac_tags(first_artist_only=opts.first_artist_only)
    # The track's own link first, where players that show one line of the
    # description show it; the link also has a tag of its own (URL).
    description = f"Downloaded from: {SOURCE_TAG}"
    if metadata.external_url:
        description = f"{metadata.external_url}\n{description}"
    tags["DESCRIPTION"] = description

    # Merge enrichment + extra (MusicBrainz, ecc.)
    merged_extra: dict[str, str] = {**enriched_tags}
    if opts.extra_tags:
        merged_extra.update(opts.extra_tags)

    # For single tracks, the enrichment GENRE takes priority
    if not opts.is_album:
        enrich_genre = enriched_tags.get("GENRE")
        if enrich_genre:
            tags["GENRE"] = enrich_genre
            for k in [k for k in merged_extra if k.upper() == "GENRE"]:
                del merged_extra[k]

    # Guard: do not overwrite fields already present in the base metadata.
    # Everything in merged_extra is written over the base tags below, so a
    # field the source itself knew has to be taken off the table here or
    # enrichment silently replaces it with a guess.
    _base_known = (
        ("COMPOSER", bool(metadata.composer)),
        ("COPYRIGHT", bool(metadata.copyright)),
        ("DATE", bool(metadata.release_date)),
        ("TRACKTOTAL", metadata.total_tracks > 0),
        # The record the source actually served. MusicBrainz answers an ISRC
        # with a *recording*, which lives on every compilation it was ever
        # licensed to, so letting it write these back turned tracks of
        # "Famoso" into track 21 of "Hot Party Winter 2021" — and left
        # TRACKNUMBER numbered against a release TRACKTOTAL did not come
        # from. musicbrainz._release_score() now prefers the right release,
        # but the source's own answer is the better one either way.
        ("ALBUM", bool(metadata.album)),
        ("TRACKNUMBER", metadata.track_number > 0),
        # disc_number and total_discs both default to 1 in the model, so 1
        # means "single disc or nobody said" — indistinguishable, and
        # enrichment is allowed to improve on it. Above 1 was genuinely
        # counted.
        ("DISCNUMBER", metadata.disc_number > 1),
        ("DISCTOTAL", metadata.total_discs > 1),
    )
    for key, known in _base_known:
        if known:
            merged_extra.pop(key, None)
            merged_extra.pop(key.lower(), None)

    # Handling date originali
    orig_date = merged_extra.get("original_date") or merged_extra.get("ORIGINALDATE")
    if orig_date:
        tags["ORIGINALDATE"] = str(orig_date)
        tags["ORIGINALYEAR"] = str(orig_date)[:4]

    _date_keys = {
        "ORIGINAL_DATE",
        "ORIGINAL_YEAR",
        "ORIGINALDATE",
        "ORIGINALYEAR",
        "original_date",
        "original_year",
    }
    for key, val in merged_extra.items():
        if key not in _date_keys and key.upper() not in _date_keys:
            tags[key.upper()] = str(val)

    # If a custom artist separator was requested, rejoin ARTIST/ALBUMARTIST
    # as one single string right here — after all tag sources (including
    # enriched_tags and opts.extra_tags) have been merged — so every format
    # (FLAC, OGG/Opus, MP3, M4A, WMA, ...) gets the same single joined value
    # instead of a multi-value field.
    # The names the source actually had, so a comma inside one of them
    # ("Tyler, The Creator") is not mistaken for a separator — by the
    # multi-value writers below, or by the artist_separator rejoin.
    credits = {
        "ARTIST": list(metadata.artist_names),
        "ALBUMARTIST": list(metadata.album_artist_names),
    }

    effective_multi_artist = multi_artist
    if opts.artist_separator is not None:
        for key in ("ARTIST", "ALBUMARTIST"):
            val = tags.get(key, "")
            if val:
                tags[key] = opts.artist_separator.join(
                    split_credit(val, credits.get(key))
                )
        effective_multi_artist = False

    target = Path(write_to) if write_to else path
    try:
        await _write_tags_async(
            target,
            tags,
            cover_data,
            lyrics,
            lyrics_prov,
            effective_multi_artist,
            suffix,
            credits,
        )
    except MornyeError:
        raise
    except Exception as exc:
        raise MornyeError(
            ErrorKind.FILE_IO,
            f"Failed to embed metadata in {path.name}: {exc}",
            cause=exc,
        ) from exc

    # ── 6. Flacora metadata extensions ("flacora:<id>" in the list) ────────
    # They write their tags into the file themselves, so they come after
    # Mornye's, in the order the list gives them.
    if opts.enrich and suffix == ".flac" and not write_to:
        await _run_flacora_metadata(
            path, metadata, opts.enrich_providers, opts.source_url
        )

    extra = {key.upper() for key in merged_extra}
    numbers = (
        ("TRACKNUMBER", metadata.track_number > 0),
        ("TRACKTOTAL", metadata.total_tracks > 0),
        ("DISCNUMBER", metadata.disc_number > 1 or metadata.total_discs > 1),
        ("DISCTOTAL", metadata.total_discs > 1),
    )
    return {
        name: tags[name]
        for name, known in numbers
        if name in tags and (known or name in extra)
    }


async def _run_flacora_metadata(
    path: Path,
    metadata: TrackMetadata,
    providers: list[str] | None,
    source_url: str = "",
) -> None:
    try:
        from ..extensions import flacora

        ids = flacora.lookup_ids(providers)
        if not ids:
            return
        source = source_url or str(getattr(metadata, "external_url", "") or "")
        if not source:
            source = flacora._spotify_url(metadata)
        await flacora.run_metadata(ids, path, source)
    except Exception as exc:
        # Never fails a download that is already tagged.
        logger.warning("[tagger] Flacora metadata extensions failed: %s", exc)


async def _fetch_cover_async(url: str, session: Any | None = None) -> bytes | None:
    if not url:
        return None

    for attempt in range(3):
        try:
            # If the session was injected (e.g. by the downloader or a test), use it.
            if session is not None:
                resp = await session.get(url, follow_redirects=True, timeout=15)
            # Otherwise, create a temporary client and close it right after.
            else:
                async with httpx.AsyncClient() as client:
                    resp = await client.get(url, follow_redirects=True, timeout=15)

            if resp.status_code == 200:
                return resp.content

            logger.warning(
                "[tagger] cover HTTP %s (attempt %d)",
                resp.status_code,
                attempt + 1,
            )
        except Exception as exc:
            logger.warning("[tagger] cover attempt %d failed: %s", attempt + 1, exc)

        if attempt < 2:
            await asyncio.sleep(1.5 * (attempt + 1))

    return None


def max_resolution_spotify_cover(url: str) -> str:
    """Convert a Spotify image URL to the maximum resolution variant."""
    import re

    if "i.scdn.co/image/" in url:
        return re.sub(r"(ab67616d0000)[a-z0-9]+", r"\g<1>b273", url)
    return url
