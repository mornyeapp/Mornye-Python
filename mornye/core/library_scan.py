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
import os
import threading
from collections import OrderedDict
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

from .tagger import SUPPORTED_SUFFIXES, read_embedded_tags

logger = logging.getLogger(__name__)

THUMB_PX = 96
M3U_SUFFIXES = (".m3u", ".m3u8")


def iter_audio_files(
    root: str | Path,
    on_found: Callable[[int], None] | None = None,
    on_playlist: Callable[[Path], None] | None = None,
) -> Iterator[Path]:
    """Audio files under `root` (or `root` itself if it is a file), sorted, with
    hidden folders and backup files left out.

    The whole folder is listed before the first file is yielded (they come
    sorted). On a network share that listing is most of the wait, so
    `on_found`, when given, is called with the count of audio files found so
    far as the listing goes. `on_playlist` is given each M3U file met on the
    way (core/m3u_library.py), so a share is not listed a second time."""
    base = Path(root)
    if base.is_file():
        if base.suffix.lower() in SUPPORTED_SUFFIXES:
            yield base
        return
    if not base.is_dir():
        return
    found: list[Path] = []
    for path in base.rglob("*"):
        suffix = path.suffix.lower()
        playlist = on_playlist is not None and suffix in M3U_SUFFIXES
        if suffix not in SUPPORTED_SUFFIXES and not playlist:
            continue
        if any(part.startswith(".") for part in path.relative_to(base).parts):
            continue
        if on_playlist is not None and playlist:
            on_playlist(path)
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


def tag_list(values: Any) -> list[str]:
    """The values of a tag that holds several (the artists), one by one; []
    when it holds one, which is then read from the row's text."""
    if not isinstance(values, (list, tuple)):
        return []
    found = [str(v).strip() for v in values if str(v).strip()]
    return found if len(found) > 1 else []


def read_track_row(path: Path) -> dict[str, Any]:
    """The row the Player shows for `path`. Never raises: an unreadable file
    still gets a row, named after the file."""
    tags: dict[str, str] = {}
    multi: dict[str, list[str]] = {}
    try:
        embedded = read_embedded_tags(path, include_cover=False)
        tags, multi = embedded.tags, embedded.multi
    except Exception as exc:  # a broken tag block must not drop the file
        logger.debug("[library] tags unreadable for %s: %s", path.name, exc)
    duration_s, quality = _audio_info(path)
    return {
        "path": str(path),
        "title": tags.get("TITLE") or path.stem,
        "artist": tags.get("ARTIST", ""),
        "album": tags.get("ALBUM", ""),
        "album_artist": tags.get("ALBUMARTIST", ""),
        # The texts above join or cut a list of artists; these keep it.
        "artists": tag_list(multi.get("ARTIST")),
        "album_artists": tag_list(multi.get("ALBUMARTIST")),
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


#: An album's cover kept as a picture in its folder, in the order looked for.
FOLDER_COVER_NAMES = (
    "cover.jpg",
    "cover.jpeg",
    "cover.png",
    "folder.jpg",
    "folder.jpeg",
    "folder.png",
    "front.jpg",
    "front.png",
    "album.jpg",
    "album.png",
)
#: At most this many other songs of the folder are opened for their cover.
_SIBLINGS_READ = 40
#: (folder, its mtime, album) -> where the album's cover is, or None.
_album_cover_sources: OrderedDict[tuple[str, int, str], tuple[str, bool] | None] = (
    OrderedDict()
)
_album_cover_lock = threading.Lock()


def _album_key(tags: dict[str, str]) -> str:
    return " ".join((tags.get("ALBUM") or "").lower().split())


def _album_cover_source(path: Path, album: str) -> tuple[str, bool] | None:
    """Where the cover of `path`'s album is when `path` has none: a picture
    in its folder (path, True), else another song of the same album in the
    folder that has one (path, False). Remembered per folder and album, so
    the album's other songs do not look again."""
    folder = path.parent
    try:
        stamp = folder.stat().st_mtime_ns
        names = sorted(entry.name for entry in os.scandir(folder) if entry.is_file())
    except OSError:
        return None
    key = (str(folder), stamp, album)
    with _album_cover_lock:
        if key in _album_cover_sources:
            _album_cover_sources.move_to_end(key)
            return _album_cover_sources[key]
    lowered = {name.lower(): name for name in names}
    found: tuple[str, bool] | None = None
    for wanted in FOLDER_COVER_NAMES:
        if wanted in lowered:
            found = (str(folder / lowered[wanted]), True)
            break
    if found is None and album:
        siblings = [
            folder / name
            for name in names
            if name != path.name
            and not name.startswith(".")
            and Path(name).suffix.lower() in SUPPORTED_SUFFIXES
        ][:_SIBLINGS_READ]
        for sibling in siblings:
            try:
                emb = read_embedded_tags(sibling, include_cover=True)
            except Exception:
                continue
            if emb.cover_data and _album_key(emb.tags) == album:
                found = (str(sibling), False)
                break
    with _album_cover_lock:
        _album_cover_sources[key] = found
        while len(_album_cover_sources) > 512:
            _album_cover_sources.popitem(last=False)
    return found


def _cover_data(path: Path) -> bytes | None:
    """The cover of `path`: its own, else its album's (a picture in the
    folder, or another song of the album). Songs of one album downloaded
    at different times often carry the cover on only some of them."""
    emb = read_embedded_tags(path, include_cover=True)
    if emb.cover_data:
        return emb.cover_data
    return _album_cover_of(path, emb.tags)


def album_cover(path: str | Path, album: str) -> tuple[bytes, str] | None:
    """(picture, MIME type) of the album `path` belongs to, for a song with
    no cover of its own (the Player's Now Playing): a picture in its folder,
    else another song of the same album there. None when there is none."""
    data = _album_cover_of(Path(path), {"ALBUM": album})
    if not data:
        return None
    mime = "image/png" if data.startswith(b"\x89PNG") else "image/jpeg"
    return data, mime


def _album_cover_of(path: Path, tags: dict[str, str]) -> bytes | None:
    source = _album_cover_source(path, _album_key(tags))
    if source is None:
        return None
    where, is_picture = source
    try:
        if is_picture:
            return Path(where).read_bytes()
        return read_embedded_tags(Path(where), include_cover=True).cover_data
    except Exception:
        return None


def thumbnail_jpeg(path: str | Path, size: int = THUMB_PX) -> bytes | None:
    """The cover of `path` as a small JPEG, or None: its own, else its
    album's (see `_cover_data`)."""
    data = _cover_data(Path(path))
    if not data:
        return None
    from PIL import Image

    with Image.open(io.BytesIO(data)) as source:
        img = source.convert("RGB")
        img.thumbnail((size, size))
        out = io.BytesIO()
        img.save(out, format="JPEG", quality=82)
    return out.getvalue()
