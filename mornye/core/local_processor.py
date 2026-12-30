"""mornye/core/local_processor.py — Phase 3: Safe Tagger, plus the
orchestration glue used by the GUI/web
"Fix Local Files" tab.

Tag-writing itself is NOT reimplemented here — tagger.embed_metadata_async()
already accepts an arbitrary pre-existing file_path. It strips every old tag
before writing, so here it writes a temporary copy, and only what the match
supplies is carried over to the user's file (_merge_match_async). What this
module adds on top:
  - a temporary .bak backup before overwriting, restored automatically if
    anything goes wrong partway through
  - MusicBrainz enrichment by ISRC (genre, MBIDs, barcode, label, ...),
    merged into EmbedOptions.extra_tags right before the write — see
    _with_musicbrainz_tags()
  - tying local_scanner (Phase 1) + local_matcher (Phase 2) + the tagger
    together into the "scan a folder, decide what to do with each file"
    workflows used by the CLI and the API layer
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import logging
import shutil
import tempfile
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING

from mutagen.flac import FLAC

from .isrc_utils import normalize_isrc
from .local_matcher import MatchCandidate, match_local_file
from .local_scanner import LocalFileInfo, scan_file, scan_path
from .tag_editor import (
    FileTags,
    keep_number_totals,
    read_file_tags,
    write_changes_async,
)
from .tagger import EmbedOptions, _run_flacora_metadata, embed_metadata_async

if TYPE_CHECKING:
    from .models import TrackMetadata

logger = logging.getLogger(__name__)

#: Files matched in parallel. Each is a Spotify query, so this is a
#: politeness limit rather than a throughput one.
MATCH_CONCURRENCY = 4


@dataclass
class LocalScanEntry:
    """One file's full picture: what's there now, and what it could become."""

    info: LocalFileInfo
    candidates: list[MatchCandidate] = field(default_factory=list)

    @property
    def best(self) -> MatchCandidate | None:
        return self.candidates[0] if self.candidates else None

    @property
    def is_safe_match(self) -> bool:
        return bool(self.best and self.best.is_safe)


@dataclass
class RetagResult:
    file_path: str
    success: bool
    error: str = ""
    backup_path: str = ""


async def scan_and_match_async(
    path: str | Path,
    *,
    recursive: bool = True,
    candidates_per_file: int = 5,
    acoustid_key: str = "",
) -> list[LocalScanEntry]:
    """Phases 1+2 combined: scan every supported file under `path`, then
    search a match for each. Matching is done concurrently (search is I/O
    bound), scanning is done up front (it's local disk I/O, already fast).
    """
    infos = await asyncio.to_thread(scan_path, path, recursive=recursive)

    # Every match is one Spotify query, so this is a politeness limit on a
    # network resource — it used to be derived from os.cpu_count(), which
    # measures the wrong thing entirely and left a 4-core machine at 4.
    # Same value the CSV importer uses for the same reason.
    semaphore = asyncio.Semaphore(MATCH_CONCURRENCY)

    # One client for the whole folder. Constructing a SpotifyMetadataClient
    # bootstraps a Spotify session — ~640 ms — and this used to happen once
    # per file inside match_local_file(), so scanning 500 files spent over
    # five minutes doing nothing but re-authenticating.
    client = None
    if any(not i.error for i in infos):
        try:
            from .spotify_metadata import SpotifyMetadataClient

            client = await asyncio.to_thread(SpotifyMetadataClient)
        except Exception as exc:
            # Not fatal: match_local_file() builds its own when passed None,
            # which is merely the old, slower behaviour.
            logger.warning(
                "[local_processor] shared metadata client unavailable, "
                "falling back to one per file: %s",
                exc,
            )

    async def _match_one(info: LocalFileInfo) -> LocalScanEntry:
        if info.error:
            return LocalScanEntry(info=info, candidates=[])
        async with semaphore:
            candidates = await match_local_file(
                info, limit=candidates_per_file, client=client
            )
        return LocalScanEntry(info=info, candidates=candidates)

    entries = list(await asyncio.gather(*(_match_one(i) for i in infos)))
    return await _identify_unresolved_async(
        entries,
        client=client,
        candidates_per_file=candidates_per_file,
        acoustid_key=acoustid_key,
    )


#: Files read and matched together by scan_and_match_files_async before
#: their results are handed on: small enough for the list to fill in steadily.
MATCH_BATCH = 20


async def scan_and_match_files_async(
    files: Sequence[str | Path],
    *,
    on_batch: Callable[[list[LocalScanEntry]], None],
    candidates_per_file: int = 5,
    acoustid_key: str = "",
    batch_size: int = MATCH_BATCH,
    cancelled: Callable[[], bool] = lambda: False,
) -> None:
    """scan_and_match_async for a given list of files, in batches.

    Each batch is read, matched and (for what its tags could not settle)
    identified by fingerprint, then handed to `on_batch`, so a long scan of
    a network share shows its results as it goes instead of all at the end.
    Stops as soon as `cancelled()` is true: between batches, or within one
    before its next fingerprint (that batch is then dropped, not handed on).
    """
    semaphore = asyncio.Semaphore(MATCH_CONCURRENCY)

    async def _match_one(info: LocalFileInfo, client) -> LocalScanEntry:
        if info.error:
            return LocalScanEntry(info=info, candidates=[])
        async with semaphore:
            candidates = await match_local_file(
                info, limit=candidates_per_file, client=client
            )
        return LocalScanEntry(info=info, candidates=candidates)

    def _read(chunk: list[str | Path]) -> list[LocalFileInfo]:
        return [scan_file(f) for f in chunk]

    client = None
    client_tried = False
    step = max(1, batch_size)
    for start in range(0, len(files), step):
        if cancelled():
            return
        infos = await asyncio.to_thread(_read, list(files[start : start + step]))
        if not client_tried and any(not i.error for i in infos):
            client_tried = True
            try:
                from .spotify_metadata import SpotifyMetadataClient

                client = await asyncio.to_thread(SpotifyMetadataClient)
            except Exception as exc:  # the slower per-file client still works
                logger.warning(
                    "[local_processor] shared metadata client unavailable: %s", exc
                )
        entries = list(await asyncio.gather(*(_match_one(i, client) for i in infos)))
        if cancelled():
            return
        entries = await _identify_unresolved_async(
            entries,
            client=client,
            candidates_per_file=candidates_per_file,
            acoustid_key=acoustid_key,
            cancelled=cancelled,
        )
        # A batch cut short is not handed on: half identified, it would be
        # stored as if its files had been settled.
        if cancelled():
            return
        on_batch(entries)


def _needs_identifying(entry: LocalScanEntry) -> bool:
    """Whether the cheap path left this file without a usable answer.

    Two cases, and they are the same case underneath: the tags were no good.
    Either the search found nothing at all, or it found something the
    matcher will not stand behind — which for a file with no artist to
    compare is the normal outcome (see local_matcher.SAFE_TITLE_RATIO and
    `artist_known`). Anything already resolved safely is left alone: it cost
    nothing and a fingerprint could not improve on it.
    """
    if entry.info.error:
        return False
    if normalize_isrc(entry.info.old_isrc):
        return False  # the file already names its own recording
    return not entry.is_safe_match


async def _identify_unresolved_async(
    entries: list[LocalScanEntry],
    *,
    client,
    candidates_per_file: int,
    acoustid_key: str = "",
    cancelled: Callable[[], bool] | None = None,
) -> list[LocalScanEntry]:
    """Second pass over the files text matching could not settle: identify
    them by sound, then re-match on the ISRC that comes back.

    Runs strictly on the leftovers. On a folder whose tags are in decent
    shape this does nothing at all and costs one availability check.
    Stops before the next file once `cancelled()` is true (each one is a
    fingerprint of the whole file, seconds on a network share).
    """
    from .acoustid_lookup import identify_isrc_async
    from .acoustid_lookup import is_available as acoustid_available

    pending = [i for i, e in enumerate(entries) if _needs_identifying(e)]
    if not pending or not acoustid_available(acoustid_key):
        return entries

    logger.info(
        "[local_processor] identifying %d unresolved file(s) by fingerprint",
        len(pending),
    )

    # Serial on purpose. The lookup is rate-limited to 3/s globally anyway,
    # so concurrency here would only queue up inside the limiter, and fpcalc
    # is a subprocess per file.
    for index in pending:
        if cancelled is not None and cancelled():
            break
        entry = entries[index]
        try:
            isrc, acoustid_id = await identify_isrc_async(
                entry.info.file_path, settings_key=acoustid_key
            )
        except Exception as exc:  # never abort a scan over one file
            logger.debug(
                "[local_processor] identification failed for %s: %s",
                entry.info.file_path,
                exc,
            )
            continue
        if not isrc:
            continue

        candidate = await _track_for_isrc(
            isrc, client=client, expected_duration_ms=entry.info.old_duration_ms
        )
        if candidate is not None:
            if acoustid_id:
                # Carried on the metadata so the apply step can write it into
                # the file: a track that names its own fingerprint makes every
                # later identification free, and ACOUSTID_ID is the tag
                # MusicBrainz Picard reads as well.
                candidate.metadata.extra_info["acoustid_id"] = acoustid_id
            entries[index] = LocalScanEntry(info=entry.info, candidates=[candidate])

    return entries


async def _track_for_isrc(
    isrc: str, *, client, expected_duration_ms: int = 0
) -> MatchCandidate | None:
    """The Spotify track a recording *is*, found by its ISRC.

    Deliberately not a text search on the file's own metadata. The whole
    reason this file reached the second pass is that its text was unusable,
    so searching by that same text reproduces the failure — an early version
    did exactly that and answered a file guessed as "01" with "Vaz Tè -
    010", having already identified it correctly.

    `isrc:` is an exact operator in Spotify's search, so this is an identity
    lookup rather than a guess, which is why the candidate comes back with
    how="isrc". (The obvious route, link_resolver.spotify_url_for_isrc_async,
    is not usable as a cross-platform link lookup.)

    The duration cross-check is the one piece of doubt worth keeping. It
    costs nothing — both numbers are already in hand — and catches the case
    where an ISRC is shared by, or misattributed to, a different cut.
    """
    from .local_matcher import ISRC_MATCH_CONFIDENCE
    from .text_match import DURATION_TOLERANCE_MS

    try:
        if client is None:
            from .spotify_metadata import SpotifyMetadataClient

            client = SpotifyMetadataClient()
        results = await asyncio.to_thread(client.search, f"isrc:{isrc}", 3)
    except Exception as exc:
        logger.debug("[local_processor] ISRC search failed for %s: %s", isrc, exc)
        return None

    tracks = results.get("tracks", []) if isinstance(results, dict) else []
    if not tracks:
        logger.debug("[local_processor] Spotify knows no track for ISRC %s", isrc)
        return None

    track = tracks[0]
    candidate_duration = int(getattr(track, "duration_ms", 0) or 0)
    if expected_duration_ms and candidate_duration:
        delta = abs(expected_duration_ms - candidate_duration)
        if delta > DURATION_TOLERANCE_MS:
            logger.debug(
                "[local_processor] discarding ISRC %s: %s is %.1fs from the file",
                isrc,
                getattr(track, "title", "?"),
                delta / 1000,
            )
            return None

    # search() leaves several fields blank; the local tagger writes them, so
    # fetch the full record the way local_matcher does for its best match.
    try:
        track = await client.get_track_async(track.id)
    except Exception as exc:
        logger.debug("[local_processor] full detail fetch failed for %s: %s", isrc, exc)

    return MatchCandidate(
        metadata=track,
        confidence=ISRC_MATCH_CONFIDENCE,
        how="isrc",
        title_ratio=1.0,
        artist_known=True,
    )


async def _with_musicbrainz_tags(
    metadata: TrackMetadata, opts: EmbedOptions
) -> EmbedOptions:
    """Looks up `metadata.isrc` on MusicBrainz and merges the resulting tags
    (genre, MBIDs, barcode, label, ...) into `opts.extra_tags`.

    Written as its own step (rather than inside embed_metadata_async) so a
    MusicBrainz outage or missing ISRC never blocks the retag — on any
    failure this just returns `opts` unchanged, same as if MusicBrainz
    enrichment had never been requested. User-supplied `opts.extra_tags`
    values still win over MusicBrainz's on a key clash.
    """
    if not metadata.isrc:
        return opts

    try:
        from .musicbrainz import fetch_mb_metadata_async, mb_result_to_tags

        mb_data = await fetch_mb_metadata_async(
            metadata.isrc,
            title=metadata.title,
            artist=metadata.first_artist or metadata.artists,
            duration_ms=metadata.duration_ms,
            album=metadata.album,
            total_tracks=metadata.total_tracks,
            release_date=metadata.release_date,
        )
        mb_tags = mb_result_to_tags(mb_data)
    except Exception as exc:
        logger.debug(
            "[local_processor] MusicBrainz enrichment failed for isrc=%s: %s",
            metadata.isrc,
            exc,
        )
        return opts

    if not mb_tags:
        return opts

    merged = {**mb_tags, **(opts.extra_tags or {})}
    return replace(opts, extra_tags=merged)


def _is_identifier(name: str) -> bool:
    """A tag that names one recording or release: the old song's must not
    stay on a file that now says it is another."""
    name = name.replace("_", "").replace(" ", "")
    return name.startswith("MUSICBRAINZ") or name in {
        "ISRC",
        "UPC",
        "BARCODE",
        "CATALOGNUMBER",
        "ACOUSTIDID",
    }


#: What describes another tag's value, and goes stale with it.
_COMPANIONS = {
    "TITLE": ("TITLESORT",),
    "ARTIST": ("ARTISTS", "ARTISTSORT"),
    "ALBUM": ("ALBUMSORT",),
    "ALBUMARTIST": ("ALBUMARTISTS", "ALBUMARTISTSORT", "ALBUM ARTIST"),
}
_NUMBERS = ("TRACKNUMBER", "TRACKTOTAL", "DISCNUMBER", "DISCTOTAL")


async def _merge_match_async(
    path: Path,
    match: FileTags,
    numbers: dict[str, str],
    same_recording: bool = False,
) -> None:
    """Writes over `path` what `match` (the tags of a copy the match was
    written to) supplies, its track and disc `numbers` being only those
    something supplied. Everything else the file has stays, except what
    belonged to the old song: its identifiers, the companions of a changed
    name and, on another album, its numbers. With `same_recording` the
    identifiers stay, and so do the file's artist values when the supplied
    string is all of them or the first."""
    current = await asyncio.to_thread(read_file_tags, path)
    new = {k: v for k, v in match.tags.items() if k not in _NUMBERS}
    new.update(numbers)
    if current.tags.get("DESCRIPTION"):
        new.pop("DESCRIPTION", None)
    for date in ("DATE", "ORIGINALDATE", "ORIGINALYEAR"):
        # A year does not replace the whole date it is the start of.
        if date in new and current.tags.get(date, "").startswith(new[date]):
            del new[date]

    if same_recording:
        # A sender running Mornye may name only the first artist of an MP3.
        # Splitting a supplied string again could break a name apart.
        spelled = {}
        for name in ("ARTIST", "ALBUMARTIST"):
            values = current.multi.get(name) or [current.tags.get(name, "")]
            spelled[name] = (", ".join(values), values[0])
            if name in current.tags and new.get(name) in spelled[name]:
                del new[name]
        if new.get("ALBUMARTIST") in spelled["ARTIST"]:
            match.multi.pop("ALBUMARTIST", None)

    other_album = "ALBUM" in new and new["ALBUM"] != current.tags.get("ALBUM")
    for number, total in (_NUMBERS[:2], _NUMBERS[2:]):
        # A total says nothing without a number, supplied or staying.
        if number not in new and (other_album or number not in current.tags):
            new.pop(total, None)

    tags = {
        k: v
        for k, v in current.tags.items()
        if same_recording or k in new or not _is_identifier(k)
    }
    for name, companions in _COMPANIONS.items():
        if name in new and (
            new[name] != current.tags.get(name)
            or match.multi.get(name) != current.multi.get(name)
        ):
            for companion in companions:
                if companion not in new:
                    tags.pop(companion, None)
    for total, alias in (("TRACKTOTAL", "TOTALTRACKS"), ("DISCTOTAL", "TOTALDISCS")):
        if other_album or new.get(total, tags.get(total)) != tags.get(total):
            tags.pop(alias, None)
    if other_album:
        for name in _NUMBERS:
            tags.pop(name, None)
    tags.update(new)
    if not other_album:
        keep_number_totals(current.tags, tags, set(new))

    multi = {k: v for k, v in current.multi.items() if k in tags}
    for name, value in new.items():
        # The artists also change when only how they are split does.
        if value != current.tags.get(name) or name in ("ARTIST", "ALBUMARTIST"):
            multi.pop(name, None)
            if name in match.multi:
                multi[name] = match.multi[name]

    await write_changes_async(
        path,
        tags,
        match.cover or current.cover,
        match.lyrics or current.lyrics or None,
        False,  # the caller keeps the backup
        multi,
    )


def _drop_pictures(path: Path) -> None:
    audio = FLAC(str(path))
    audio.clear_pictures()
    audio.save()


def _audio_identity(path: Path) -> tuple[object, ...]:
    """The stream info of a FLAC and a digest of its audio frames, read
    without decoding them. Raises when it does not open as a FLAC."""
    info = FLAC(str(path)).info
    data = path.read_bytes()
    position, last = data.index(b"fLaC") + 4, False
    while not last:
        last = bool(data[position] & 0x80)
        position += 4 + int.from_bytes(data[position + 1 : position + 4], "big")
    return (
        info.sample_rate,
        info.channels,
        info.bits_per_sample,
        info.total_samples,
        info.md5_signature,
        hashlib.sha256(data[position:]).digest(),
    )


def _restore_if_damaged(path: Path, before: Path, audio: tuple[object, ...]) -> None:
    try:
        intact = _audio_identity(path) == audio
    except Exception:
        intact = False
    if not intact:
        shutil.copy2(before, path)
        logger.warning(
            "[local_processor] a metadata extension damaged %s: its changes "
            "were discarded",
            path.name,
        )


async def _run_extensions_safely(
    path: Path, metadata: TrackMetadata, opts: EmbedOptions
) -> None:
    """Runs the metadata extensions on `path`, and puts it back as it was when
    it no longer opens as a FLAC with the same stream info and audio frames."""
    from ..extensions import flacora

    if not flacora.lookup_ids(opts.enrich_providers):
        return
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        before = Path(folder) / path.name
        await asyncio.to_thread(shutil.copy2, path, before)
        audio = await asyncio.to_thread(_audio_identity, before)
        try:
            await _run_flacora_metadata(
                path, metadata, opts.enrich_providers, opts.source_url
            )
        finally:
            await asyncio.to_thread(_restore_if_damaged, path, before, audio)


@dataclass
class FoundMatch:
    """What the lookups for a match gave, ready to write over the file."""

    match: FileTags
    numbers: dict[str, str]


async def _look_up_async(
    path: Path,
    metadata: TrackMetadata,
    opts: EmbedOptions,
    cover_data: bytes | None = None,
) -> FoundMatch:
    """Writes `metadata` to a copy of `path` and reads it back."""
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        copy = Path(folder) / path.name
        await asyncio.to_thread(shutil.copyfile, path, copy)
        if copy.suffix.lower() == ".flac":
            # The FLAC writer keeps old pictures, which would read as found.
            await asyncio.to_thread(_drop_pictures, copy)
        numbers = await embed_metadata_async(
            path, metadata, opts, cover_data=cover_data, write_to=copy
        )
        return FoundMatch(await asyncio.to_thread(read_file_tags, copy), numbers)


async def retag_keeping_async(
    path: Path,
    metadata: TrackMetadata,
    opts: EmbedOptions,
    *,
    cover_data: bytes | None = None,
    same_recording: bool = False,
    found: FoundMatch | None = None,
) -> None:
    """Tags `path` with `metadata`, keeping what the match does not supply.
    `cover_data` is used instead of looking the artwork up, and
    `same_recording` says `metadata` describes the recording in the file.
    `found` is the lookups' answer when they were made before."""
    if found is None:
        found = await _look_up_async(path, metadata, opts, cover_data)
    await _merge_match_async(path, found.match, found.numbers, same_recording)
    # Metadata extensions work on the file itself: they may read and save
    # what lies beside it, so not before the file is the matched one.
    if opts.enrich and path.suffix.lower() == ".flac":
        await _run_extensions_safely(path, metadata, opts)


async def find_match_async(
    file_path: str | Path, metadata: TrackMetadata, opts: EmbedOptions
) -> FoundMatch:
    """The slow half of :func:`retag_local_file_async`: asks MusicBrainz and
    the cover and lyrics services, and leaves the file as it is."""
    path = Path(file_path)
    if not path.exists():
        raise FileNotFoundError("File not found")

    opts = await _with_musicbrainz_tags(metadata, opts)

    acoustid_id = ""
    with contextlib.suppress(Exception):
        acoustid_id = str((metadata.extra_info or {}).get("acoustid_id") or "")
    if acoustid_id:
        opts = replace(
            opts, extra_tags={"ACOUSTID_ID": acoustid_id, **(opts.extra_tags or {})}
        )
    return await _look_up_async(path, metadata, opts)


async def retag_local_file_async(
    file_path: str | Path,
    metadata: TrackMetadata,
    opts: EmbedOptions,
    *,
    found: FoundMatch | None = None,
    backup: bool = True,
    keep_backup: bool = False,
) -> RetagResult:
    """Phase 3, Task 2 (Safety First): backs up `file_path` to a sibling
    `.bak` file before writing the match over its tags. If embedding fails,
    the backup is restored over the (possibly partially-written) file before
    returning, so a crash mid-write can't leave the file corrupted. On
    success the backup is deleted unless `keep_backup=True`.

    `found` is what :func:`find_match_async` gave. A caller that shares the
    file with other writers asks for it first, then holds the file's lock
    (core/tag_lock.py) around this call.
    """
    path = Path(file_path)
    backup_path: Path | None = None

    if not path.exists():
        return RetagResult(str(path), success=False, error="File not found")

    if found is None:
        try:
            found = await find_match_async(path, metadata, opts)
        except Exception as exc:
            return RetagResult(str(path), success=False, error=str(exc))

    if backup:
        # Find an unused backup path to avoid overwriting existing backups
        backup_path = path.with_suffix(path.suffix + ".bak")
        counter = 1
        while backup_path.exists():
            backup_path = path.with_suffix(f"{path.suffix}.bak.{counter}")
            counter += 1
        try:
            await asyncio.to_thread(shutil.copy2, path, backup_path)
        except Exception as exc:
            return RetagResult(
                str(path),
                success=False,
                error=f"Could not create backup, aborting before any write: {exc}",
            )

    try:
        await retag_keeping_async(path, metadata, opts, found=found)
    except Exception as exc:
        logger.warning("[local_processor] retag failed for %s: %s", path.name, exc)
        if backup_path and backup_path.exists():
            try:
                await asyncio.to_thread(shutil.copy2, backup_path, path)
                logger.info("[local_processor] restored backup for %s", path.name)
            except Exception as restore_exc:
                logger.error(
                    "[local_processor] backup restore ALSO failed for %s: %s — "
                    "original is preserved at %s, please recover it manually",
                    path.name,
                    restore_exc,
                    backup_path,
                )
                return RetagResult(
                    str(path),
                    success=False,
                    error=(
                        f"Retag failed ({exc}), AND restoring the backup also "
                        f"failed ({restore_exc}). Your original file is safe "
                        f"at {backup_path} — restore it manually."
                    ),
                    backup_path=str(backup_path),
                )
        return RetagResult(str(path), success=False, error=str(exc))

    if backup_path and backup_path.exists() and not keep_backup:
        try:
            await asyncio.to_thread(backup_path.unlink)
        except Exception:
            pass  # harmless leftover .bak, not worth failing the whole result over

    return RetagResult(
        str(path),
        success=True,
        backup_path=str(backup_path) if (backup_path and keep_backup) else "",
    )


def default_embed_options(
    *,
    embed_lyrics: bool = True,
    enrich: bool = True,
    artist_separator: str | None = None,
) -> EmbedOptions:
    """A reasonable EmbedOptions default for local re-tagging — cover art
    from the matched metadata, lyrics and MusicBrainz enrichment on, nothing
    exotic. CLI/web callers can build their own EmbedOptions instead if they
    want different behavior.

    artist_separator: pass e.g. ", " or " / " to write multiple artists as
    one joined string instead of a multi-value ARTIST field (see
    EmbedOptions.artist_separator for why — some players, notably
    Rekordbox, mangle multi-value fields).
    """
    return EmbedOptions(
        embed_lyrics=embed_lyrics,
        lyrics_providers=[
            "apple",
            "binilyrics",
            "lrclib",
        ],
        enrich=enrich,
        enrich_providers=["deezer", "apple"],
        artist_separator=artist_separator,
    )
