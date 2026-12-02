"""Multi-playlist sync: several playlists, one folder, one M3U each.

``mornye --playlist URL --playlist URL … OUTPUT_DIR`` merges any number of
playlists into a single flat directory: a track appearing in more than one
playlist is downloaded once, tracks already sitting in the output directory are
never fetched again, and every playlist gets its own M3U file listing its
tracks in playlist order — rewritten only when its content actually changed, so
repeated runs are cheap and idempotent.

This module holds the parts that need no network: deduplication, the download
plan, the on-disk index and the M3U rendering. The orchestration lives in
`MornyeDownloader.run_playlists_async()`.
"""

from __future__ import annotations

import asyncio
import os
import re
import unicodedata
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING

from .isrc_utils import normalize_isrc
from .library_dedup import normalize_artist, normalize_title
from .models import build_filename
from .tagger import read_embedded_tags
from .transcode import extension_for

AudioIndex = dict[str, list[Path] | dict[str, list[Path]]]

if TYPE_CHECKING:
    from ..application.download_engine import DownloadOptions
    from .models import TrackMetadata

# Formats a track may already be on disk with. Ordered by preference: when the
# same track exists twice the better source wins the M3U entry.
AUDIO_EXTENSIONS: tuple[str, ...] = (
    ".flac",
    ".m4a",
    ".alac",
    ".wv",
    ".tta",
    ".ogg",
    ".opus",
    ".mp3",
    ".aac",
    ".aiff",
    ".aif",
    ".wav",
)

M3U_FORMATS: tuple[str, ...] = ("m3u8", "m3u")

_UNSAFE_RE = re.compile(r'[<>:"/\\|?*]')
_NON_WORD_RE = re.compile(r"\W+", re.UNICODE)
# A guest credit written into the title: "Song (feat. X)", "Song [ft X]",
# "Song - feat. X", "Song feat. X". The guests are already in ARTIST.
_TITLE_FEAT_RE = re.compile(
    r"\s*(?:[(\[]\s*(?:feat|ft|featuring|with)\b\.?[^)\]]*[)\]]"
    r"|(?:\s-\s*|\s)(?:feat|ft|featuring)\b\.?.*$)",
    re.IGNORECASE,
)


# ---------------------------------------------------------------------------
# Deduplication
# ---------------------------------------------------------------------------


def _fold(value: str) -> str:
    """Casefolds and strips punctuation so near-identical titles collapse."""
    return _NON_WORD_RE.sub(" ", (value or "").casefold()).strip()


def dedup_key(track: TrackMetadata) -> str:
    """Identity of a *recording*, stable across playlists.

    The ISRC identifies the recording itself and is preferred whenever the
    metadata carries one (the downloader resolves the missing ones in bulk
    before planning). Otherwise the artist/title pair is used: the same song
    pulled from two playlists can carry two different catalogue ids, and
    downloading it twice would only produce the very same file twice.
    """
    normalized_isrc = normalize_isrc(track.isrc)
    if normalized_isrc:
        return f"isrc:{normalized_isrc}"

    title = _fold(track.title)
    artist = _fold(track.first_artist)
    if title and artist:
        return f"name:{artist}|{title}"
    return f"id:{track.id}"


# ---------------------------------------------------------------------------
# Plan
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class PlaylistSource:
    """A resolved playlist and its tracks, in playlist order."""

    url: str
    name: str
    tracks: tuple[TrackMetadata, ...]


@dataclass(frozen=True)
class PlannedTrack:
    """A unique track of the merged run."""

    key: str
    track: TrackMetadata
    position: int
    # Path of a copy already on disk: set means "nothing to download".
    existing_path: Path | None = None


@dataclass(frozen=True)
class PlaylistPlan:
    """A playlist and the keys of its tracks, in order and without repeats."""

    source: PlaylistSource
    keys: tuple[str, ...]
    file_name: str


@dataclass(frozen=True)
class SyncPlan:
    tracks: tuple[PlannedTrack, ...]
    playlists: tuple[PlaylistPlan, ...]

    @property
    def pending(self) -> tuple[PlannedTrack, ...]:
        """Tracks that still have to be downloaded."""
        return tuple(t for t in self.tracks if t.existing_path is None)

    @property
    def present(self) -> tuple[PlannedTrack, ...]:
        """Tracks already available in the output directory."""
        return tuple(t for t in self.tracks if t.existing_path is not None)

    def track_by_key(self) -> dict[str, PlannedTrack]:
        return {t.key: t for t in self.tracks}


def playlist_file_name(
    name: str, fmt: str = "m3u8", taken: set[str] | None = None
) -> str:
    """Filesystem-safe M3U name for a playlist, unique within a run."""
    extension = fmt.lstrip(".").lower() or "m3u8"
    safe = _UNSAFE_RE.sub("_", (name or "Playlist").strip()) or "Playlist"

    candidate = f"{safe}.{extension}"
    if taken is None:
        return candidate

    counter = 2
    while candidate.casefold() in taken:
        candidate = f"{safe} ({counter}).{extension}"
        counter += 1
    taken.add(candidate.casefold())
    return candidate


def build_plan(sources: list[PlaylistSource], m3u_format: str = "m3u8") -> SyncPlan:
    """Merges the playlists into one deduplicated track list.

    The first occurrence of a track wins: its metadata and its position in the
    merged list are the ones used for the filename, so a track keeps the same
    file no matter how many playlists reference it.
    """
    unique: dict[str, PlannedTrack] = {}
    playlists: list[PlaylistPlan] = []
    taken_names: set[str] = set()

    for source in sources:
        keys: list[str] = []
        seen_in_playlist: set[str] = set()
        for track in source.tracks:
            key = dedup_key(track)
            if key not in unique:
                unique[key] = PlannedTrack(
                    key=key,
                    track=track,
                    position=len(unique) + 1,
                )
            if key not in seen_in_playlist:
                seen_in_playlist.add(key)
                keys.append(key)

        playlists.append(
            PlaylistPlan(
                source=source,
                keys=tuple(keys),
                file_name=playlist_file_name(source.name, m3u_format, taken_names),
            ),
        )

    return SyncPlan(tracks=tuple(unique.values()), playlists=tuple(playlists))


# ---------------------------------------------------------------------------
# Already-downloaded tracks
# ---------------------------------------------------------------------------


def track_stem(track: TrackMetadata, opts: DownloadOptions, position: int) -> str:
    """Filename a track gets, without extension.

    Mirrors `BaseProvider._build_output_path()` — same template, same options —
    so a track can be looked up on disk before any provider is contacted.
    """
    return build_filename(
        track,
        fmt=opts.filename_format,
        position=position,
        include_track_number=opts.use_track_numbers,
        use_album_track_number=opts.use_album_track_numbers,
        first_artist_only=opts.first_artist_only,
        extension="",
    )


def index_audio_files(output_dir: Path | str, *, use_cache: bool = True) -> AudioIndex:
    """Maps audio files by filename stem and lightweight identifying tags.

    Tag reads are cached per file and reused while its mtime and size are
    unchanged, so a second run over an unchanged library stats every file
    instead of decoding it — see core/library_index_cache.py. Pass
    use_cache=False to force a full re-read.
    """
    from .library_index_cache import CachedTags, LibraryIndexCache

    cache = LibraryIndexCache(output_dir) if use_cache else None
    filename_index: dict[str, list[Path]] = {}
    isrc_index: dict[str, list[Path]] = {}
    identity_index: dict[str, list[Path]] = {}
    # Lead artist + bare title, no album: the loose fallback of
    # find_existing_track() — see _recording_key().
    recording_index: dict[str, list[Path]] = {}
    # Folded ALBUM tag → files, so an album download can tell the standard
    # edition of a recording from the deluxe one that shares its ISRC.
    album_index: dict[str, list[Path]] = {}

    def add(bucket: dict[str, list[Path]], key: str, path: Path) -> None:
        if key:
            bucket.setdefault(key, []).append(path)

    for root, dirs, files in os.walk(output_dir):
        dirs[:] = [d for d in dirs if not d.startswith(".")]
        for name in files:
            stem, extension = os.path.splitext(name)
            if extension.lower() not in AUDIO_EXTENSIONS:
                continue
            path = Path(root) / name
            add(filename_index, stem.casefold(), path)
            cached = cache.get(path) if cache else None
            if cached is not None:
                isrc, title = cached.isrc, cached.title
                artist, album = cached.artist, cached.album
            else:
                try:
                    tags = read_embedded_tags(path, include_cover=False).tags
                except Exception:
                    tags = {}
                isrc = normalize_isrc(str(tags.get("ISRC", "")))
                title = str(tags.get("TITLE", "")).strip()
                artist = str(tags.get("ARTIST", "")).strip()
                album = str(tags.get("ALBUM", "")).strip()
                if cache:
                    cache.put(
                        path,
                        CachedTags(isrc=isrc, title=title, artist=artist, album=album),
                    )
            add(isrc_index, isrc, path)
            add(identity_index, _identity_key(title, artist, album), path)
            add(recording_index, _recording_key(title, artist), path)
            add(album_index, _fold(album), path)

    if cache:
        cache.save()
    return {
        **filename_index,
        "__isrc__": isrc_index,
        "__identity__": identity_index,
        "__recording__": recording_index,
        "__album__": album_index,
    }


def _identity_key(title: str, artist: str, album: str = "") -> str:
    if not title or not artist:
        return ""
    return f"{_fold(artist)}|{_fold(title)}|{_fold(album)}"


def _strip_accents(value: str) -> str:
    decomposed = unicodedata.normalize("NFKD", value or "")
    return "".join(c for c in decomposed if not unicodedata.combining(c))


def bare_title(title: str) -> str:
    """A title folded down to the song: no accents, no guest credit, no
    remaster or album-version suffix. See _recording_key()."""
    text = _TITLE_FEAT_RE.sub("", _strip_accents(title or "")).strip()
    return normalize_title(text)


def _recording_key(title: str, artist: str) -> str:
    """Identity of a recording that survives how a listing spells it.

    A playlist names a song the way its service catalogues it, and the file
    on disk may have been tagged by another release of it: the album
    differs ("Song - Single", the deluxe edition, a compilation), guests
    sit in the title or in the artist ("Song (feat. X)", "A & B", "A, B"),
    a remaster suffix comes and goes and accents get lost. Only the lead
    artist and the title stripped of all that are kept. Versions that
    change the audio ("Live", "Remix", "Acoustic") stay in the title, so
    they still don't match the studio take.
    """
    folded_title = bare_title(title)
    folded_artist = normalize_artist(_strip_accents(artist or ""))
    if not folded_title or not folded_artist:
        return ""
    return f"{folded_artist}|{folded_title}"


def _is_usable(path: Path) -> bool:
    try:
        return path.is_file() and path.stat().st_size > 0
    except OSError:
        return False


def _extension_rank(path: Path) -> int:
    suffix = path.suffix.lower()
    return (
        AUDIO_EXTENSIONS.index(suffix)
        if suffix in AUDIO_EXTENSIONS
        else len(
            AUDIO_EXTENSIONS,
        )
    )


def find_existing(
    index: AudioIndex,
    stem: str,
    transcode_to: str | None = None,
) -> Path | None:
    """Returns the copy of `stem` already on disk, if any.

    With transcoding enabled only a file already in the target format counts:
    a leftover FLAC still has to go through ffmpeg, which is what the regular
    download path does for it.
    """
    raw_candidates = index.get(stem.casefold(), [])
    candidates = [p for p in raw_candidates if isinstance(p, Path) and _is_usable(p)]
    if transcode_to:
        target_ext = extension_for(transcode_to)
        candidates = [p for p in candidates if p.suffix.lower() == target_ext]
    if not candidates:
        return None
    return min(candidates, key=lambda p: (_extension_rank(p), str(p)))


def library_scan_dirs_from(value: object) -> list[str]:
    """The "existing library folders" setting as a list of paths (#272).

    The GUI keeps it as one line of text, folders separated by ``;`` or new
    lines; profiles and the Python API pass a list; the environment a
    comma-separated string (see core/env_settings.py, which splits it before
    it gets here). Blank entries are dropped, ``~`` is expanded.
    """
    if not value:
        return []
    if isinstance(value, str):
        parts = re.split(r"[;\n]", value)
    elif isinstance(value, (list, tuple)):
        parts = [str(item) for item in value]
    else:
        return []
    dirs: list[str] = []
    for part in parts:
        part = part.strip()
        if not part:
            continue
        expanded = os.path.expanduser(part)
        if expanded not in dirs:
            dirs.append(expanded)
    return dirs


def find_existing_track(
    index: AudioIndex,
    track: TrackMetadata,
    stem: str,
    transcode_to: str | None = None,
    *,
    same_album: bool = False,
) -> Path | None:
    """Finds a local track by ISRC, tags, then filename stem.

    With `same_album` (an album download), a file found by ISRC counts only
    when its ALBUM tag names the album being downloaded: the standard and
    the deluxe edition share their recordings' ISRCs, and the deluxe one
    asked for is not the standard one already kept (Mornye mobile 5.5.0).
    """
    normalized_isrc = normalize_isrc(track.isrc)
    isrc_index = index.get("__isrc__", {})
    identity_index = index.get("__identity__", {})
    buckets = (
        isrc_index.get(normalized_isrc, ()) if isinstance(isrc_index, dict) else ()
    )
    album_index = index.get("__album__", {})
    if (
        buckets
        and same_album
        and (track.album or "").strip()
        and isinstance(album_index, dict)
    ):
        edition = set(album_index.get(_fold(track.album), ()))
        buckets = [p for p in buckets if p in edition]
    if not buckets and isinstance(identity_index, dict):
        # The ARTIST tag holds every credited artist and reads back joined
        # ("Lead, Guest"), so the lead artist alone never matches a
        # collaboration. A followed playlist's listing has no ISRC, so this
        # is the lookup that keeps those tracks in its rewritten M3U.
        credits = (
            track.first_artist,
            track.artists,
            ", ".join(track.artist_names),
        )
        for artist in dict.fromkeys(credits):
            buckets = identity_index.get(
                _identity_key(track.title, artist, track.album), ()
            )
            if buckets:
                break
    recording_index = index.get("__recording__", {})
    if not buckets and not same_album and isinstance(recording_index, dict):
        # Last resort before the filename: the same song tagged from another
        # release of it. Not for an album download, which asks for one
        # edition in particular (see same_album above).
        for artist in dict.fromkeys((track.first_artist, track.artists)):
            buckets = [
                p
                for p in recording_index.get(_recording_key(track.title, artist), ())
                if _is_usable(p)
            ]
            if buckets:
                break
    if not buckets:
        return find_existing(index, stem, transcode_to)

    candidates = [p for p in buckets if _is_usable(p)]
    if transcode_to:
        target_ext = extension_for(transcode_to)
        candidates = [p for p in candidates if p.suffix.lower() == target_ext]
    if not candidates:
        return find_existing(index, stem, transcode_to)
    return min(candidates, key=lambda p: (_extension_rank(p), str(p)))


def mark_existing(
    plan: SyncPlan,
    index: AudioIndex,
    opts: DownloadOptions,
) -> SyncPlan:
    """Returns the plan with `existing_path` filled for tracks already on disk."""
    resolved = tuple(
        replace(
            planned,
            existing_path=find_existing_track(
                index,
                planned.track,
                track_stem(planned.track, opts, planned.position),
                opts.transcode_to,
            ),
        )
        for planned in plan.tracks
    )
    return replace(plan, tracks=resolved)


# ---------------------------------------------------------------------------
# M3U rendering
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class M3UEntry:
    path: Path
    title: str
    artists: str
    duration_s: int


def entry_for(track: TrackMetadata, path: Path) -> M3UEntry:
    return M3UEntry(
        path=path,
        title=track.title,
        artists=track.artists,
        duration_s=round(track.duration_ms / 1000) if track.duration_ms else -1,
    )


def _relative_to(path: Path, base: Path) -> str:
    """Path as written in the playlist: relative and with forward slashes.

    Both sides are resolved first. A library reached through a symlink
    (~/Music/Mornye -> ~/Music/unknown_folder) had the playlist under the
    link and the track under its target, and relpath, which compares names
    only, wrote "../../unknown_folder/<playlist>/x.flac" for a file in the
    playlist's own folder (issue #277).
    """
    try:
        relative = os.path.relpath(os.path.realpath(path), os.path.realpath(base))
    except ValueError:
        # Different drive on Windows — an absolute path is the only option.
        return str(path)
    return relative.replace(os.sep, "/")


def render_m3u(entries: list[M3UEntry], playlist_path: Path | str) -> str:
    """Renders an extended M3U, with paths relative to the playlist itself.

    Relative paths keep the folder portable: moving or syncing it elsewhere
    leaves the playlists working.
    """
    base = Path(playlist_path).parent
    lines = ["#EXTM3U"]
    for entry in entries:
        lines.append(f"#EXTINF:{entry.duration_s},{entry.artists} - {entry.title}")
        lines.append(_relative_to(entry.path, base))
    return "\n".join(lines) + "\n"


def _canonical_line(line: str, base: Path) -> str:
    """An existing entry rewritten the way _relative_to() writes it now.

    Playlists written through a symlinked library before #277 was fixed hold
    "../../unknown_folder/<playlist>/x.flac" for "x.flac". Left as it was,
    the entry would not match the new spelling of the same file, which would
    then be listed twice; rewritten, the old playlist is repaired by the next
    run that touches it. Comments and URLs are kept untouched.
    """
    text = line.strip()
    if not text or text.startswith("#") or "://" in text:
        return line
    return _relative_to(base / text, base)


def append_m3u(
    existing: str, entries: list[M3UEntry], playlist_path: Path | str
) -> str:
    """Adds `entries` to an existing M3U, skipping paths it already lists.

    Used when loose tracks are added to a playlist folder without the full
    current playlist listing: existing entries keep their place and new ones
    go at the end. An empty or missing file starts a fresh one.
    """
    base = Path(playlist_path).parent
    lines = [
        _canonical_line(line, base) for line in existing.splitlines() if line.strip()
    ]
    if not lines or lines[0].strip() != "#EXTM3U":
        lines.insert(0, "#EXTM3U")
    listed = {line.strip() for line in lines if not line.startswith("#")}
    for entry in entries:
        relative = _relative_to(entry.path, base)
        if relative in listed:
            continue
        listed.add(relative)
        lines.append(f"#EXTINF:{entry.duration_s},{entry.artists} - {entry.title}")
        lines.append(relative)
    return "\n".join(lines) + "\n"


async def write_if_changed_async(path: Path, content: str) -> bool:
    """Writes `content` to `path` only when it differs. True when it changed."""

    def _write() -> bool:
        try:
            if path.is_file() and path.read_text(encoding="utf-8") == content:
                return False
        except (OSError, UnicodeDecodeError):
            pass
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8", newline="\n")
        return True

    return await asyncio.to_thread(_write)
