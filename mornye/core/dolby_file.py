"""Which Dolby codec a file holds, read from the file itself.

The suffix alone is not enough: an ``.m4a`` carries AAC, ALAC or Dolby
Digital Plus (E-AC-3, the codec of Dolby Atmos music) alike, and Amazon's
Atmos is AC-4 in an ``.mp4``. MP4 files are recognized by their audio
track's sample entry (``ec-3``, ``ac-4``, ``ac-3``), wherever the ``moov``
box sits, reading only box headers on the way to it, so tags and an
embedded cover are never searched. Matroska files are recognized by the
codec id near their start. Raw elementary streams by their suffix.
"""

from __future__ import annotations

import struct
from pathlib import Path
from typing import BinaryIO

EAC3 = "eac3"
AC4 = "ac4"
AC3 = "ac3"
#: The codecs Dolby Atmos music comes in. Plain AC-3 cannot carry Atmos.
ATMOS_CODECS = frozenset({EAC3, AC4})

_RAW_SUFFIXES = {".ec3": EAC3, ".eac3": EAC3, ".ac4": AC4, ".ac3": AC3}
_MP4_SUFFIXES = frozenset({".m4a", ".mp4", ".m4b", ".mov"})
_MATROSKA_SUFFIXES = frozenset({".mka", ".mkv", ".webm"})
_SAMPLE_ENTRIES = {b"ec-3": EAC3, b"ac-4": AC4, b"ac-3": AC3}
_MATROSKA_IDS = ((b"A_EAC3", EAC3), (b"A_AC4", AC4), (b"A_AC3", AC3))
_PATH = (b"moov", b"trak", b"mdia", b"minf", b"stbl", b"stsd")
_MAX_BOXES = 256
_MATROSKA_HEAD = 1 << 20


def _boxes(f: BinaryIO, start: int, end: int) -> list[tuple[bytes, int, int]]:
    """`(type, body_start, box_end)` of the boxes between `start` and `end`,
    by their headers alone. A box that claims to run past `end` ends the
    list."""
    boxes: list[tuple[bytes, int, int]] = []
    pos = start
    while len(boxes) < _MAX_BOXES and pos + 8 <= end:
        f.seek(pos)
        head = f.read(16)
        if len(head) < 8:
            break
        size, kind = struct.unpack_from(">I4s", head)
        header = 8
        if size == 1 and len(head) == 16:
            size = struct.unpack_from(">Q", head, 8)[0]
            header = 16
        elif size == 0:
            size = end - pos
        if size < header or pos + size > end:
            break
        boxes.append((kind, pos + header, pos + size))
        pos += size
    return boxes


def _mp4_sample_entries(f: BinaryIO, length: int) -> list[bytes]:
    """The sample entry types of every track of an MP4 file."""
    level = [(b"", 0, length)]
    for kind in _PATH:
        level = [
            child
            for _, body, end in level
            for child in _boxes(f, body, end)
            if child[0] == kind
        ]
        if not level:
            return []
    # stsd: version/flags and an entry count (8 bytes), then the entries.
    return [kind for _, body, end in level for kind, _, _ in _boxes(f, body + 8, end)]


def dolby_codec(path: str | Path) -> str:
    """``"eac3"``, ``"ac4"``, ``"ac3"`` or ``""`` for the audio of `path`."""
    src = Path(path)
    suffix = src.suffix.lower()
    if suffix in _RAW_SUFFIXES:
        return _RAW_SUFFIXES[suffix]
    if suffix not in _MP4_SUFFIXES and suffix not in _MATROSKA_SUFFIXES:
        return ""
    try:
        with src.open("rb") as f:
            if suffix in _MATROSKA_SUFFIXES:
                head = f.read(_MATROSKA_HEAD)
                for marker, codec in _MATROSKA_IDS:
                    if marker in head:
                        return codec
                return ""
            for kind in _mp4_sample_entries(f, src.stat().st_size):
                if kind in _SAMPLE_ENTRIES:
                    return _SAMPLE_ENTRIES[kind]
    except OSError:
        return ""
    return ""


def is_atmos_codec_file(path: str | Path) -> bool:
    """Whether `path` holds E-AC-3 or AC-4, the codecs Atmos music uses."""
    return dolby_codec(path) in ATMOS_CODECS
