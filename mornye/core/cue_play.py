"""Play an album kept as one file and a ``.cue`` sheet track by track.

cue_split.py cuts such an album into files; this plays it as it is. The
library scan gives the long file one row per track of its sheet, each with a
path of its own, ``<sheet>.cue#track-03`` (``cue_track_path``), so the rest
of the Player — the queue, favorites, playlists — sees ordinary songs. When
one plays, its stretch of the file is decoded once to a lossless FLAC in the
playback cache (``segment_file_async``), cut on the sheet's frame (1/75 s),
so one track runs into the next without a gap on the native engine.

A sheet is used for a file when it sits in the same folder and every track
it lists is in that file; a sheet that names several files, or only one
track, leaves the file as it is.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import re
from pathlib import Path
from typing import Any

from .cue_split import CueError, CueSheet, ffmpeg_command, plan_split, read_cue

logger = logging.getLogger(__name__)

_MARK = re.compile(r"^(?P<cue>.+\.cue)#track-(?P<n>\d{1,3})$", re.IGNORECASE)

#: Sheets read during this process, by path, with the mtime they had.
_SHEETS: dict[str, tuple[int, CueSheet | None]] = {}


def cue_track_path(cue: str | Path, number: int) -> str:
    return f"{cue}#track-{int(number):02d}"


def parse_cue_track_path(path: Any) -> tuple[Path, int] | None:
    """(sheet, track number) of a CUE track path, or None for a real file."""
    m = _MARK.match(str(path or ""))
    return (Path(m.group("cue")), int(m.group("n"))) if m else None


def is_cue_track(path: Any) -> bool:
    return parse_cue_track_path(path) is not None


def _sheet(cue: Path) -> CueSheet | None:
    try:
        mtime = cue.stat().st_mtime_ns
    except OSError:
        return None
    key = str(cue)
    known = _SHEETS.get(key)
    if known and known[0] == mtime:
        return known[1]
    try:
        sheet: CueSheet | None = read_cue(cue)
    except (CueError, OSError, ValueError, UnicodeError) as exc:
        logger.debug("[cue] %s unreadable: %s", cue.name, exc)
        sheet = None
    _SHEETS[key] = (mtime, sheet)
    return sheet


def _cues_in(folder: Path) -> list[Path]:
    try:
        return sorted(
            Path(e.path)
            for e in os.scandir(folder)
            if e.name.lower().endswith(".cue") and not e.name.startswith(".")
        )
    except OSError:
        return []


def cue_signature(audio: Path, cache: dict[str, str] | None = None) -> str:
    """What the sheets beside `audio` look like (names and mtimes), so a scan
    reads a file again when a sheet is added, edited or removed. "" when
    its folder has none."""
    folder = str(audio.parent)
    if cache is not None and folder in cache:
        return cache[folder]
    parts = []
    for cue in _cues_in(audio.parent):
        try:
            parts.append(f"{cue.name}:{cue.stat().st_mtime_ns}")
        except OSError:
            continue
    sig = "|".join(parts)
    if cache is not None:
        cache[folder] = sig
    return sig


def _plans(cue: Path, sheet: CueSheet) -> list[Any]:
    # The output folder only names files that are never written here.
    return plan_split(sheet, output_dir=cue.parent / ".mornye-cue")


def sheet_for(audio: Path) -> tuple[Path, CueSheet] | None:
    """The sheet beside `audio` that splits it, if any."""
    for cue in _cues_in(audio.parent):
        sheet = _sheet(cue)
        if sheet is None or len(sheet.tracks) < 2 or len(sheet.files) != 1:
            continue
        try:
            plans = _plans(cue, sheet)
        except CueError:
            continue
        if all(p.source.resolve() == audio.resolve() for p in plans):
            return cue, sheet
    return None


def cue_rows(row: dict[str, Any], audio: Path) -> list[dict[str, Any]]:
    """The rows of `audio`'s tracks, from its sheet and its own row; [] when
    no sheet splits it."""
    found = sheet_for(audio)
    if found is None:
        return []
    cue, sheet = found
    plans = _plans(cue, sheet)
    total = len(plans)
    length = float(row.get("duration_s") or 0)
    rows = []
    for plan in plans:
        t = plan.track
        end = plan.end_s if plan.end_s is not None else length
        rows.append(
            {
                **row,
                "path": cue_track_path(cue, t.number),
                "title": t.title or f"Track {t.number}",
                "artist": t.performer or sheet.performer or row.get("artist", ""),
                "album": sheet.title or row.get("album", ""),
                "album_artist": sheet.performer or row.get("album_artist", ""),
                # A performer the sheet names replaces the file's list too.
                "artists": (
                    [] if t.performer or sheet.performer else row.get("artists", [])
                ),
                "album_artists": (
                    [] if sheet.performer else row.get("album_artists", [])
                ),
                "track": t.number,
                "track_total": total,
                "year": (sheet.date or row.get("year") or "")[:4],
                "genre": sheet.genre or row.get("genre", ""),
                "isrc": (t.isrc or "").strip().upper(),
                "duration_s": round(max(0.0, end - plan.start_s), 1),
                "cue_source": str(audio),
                "cue_start": round(plan.start_s, 6),
            }
        )
    return rows


def with_cue_tracks(row: dict[str, Any], audio: Path) -> dict[str, Any]:
    """`row` with the sheets' signature, and its tracks when a sheet splits
    the file (``cue_tracks``), as the library stores it."""
    out = {**row, "cue_sig": cue_signature(audio)}
    out.pop("cue_tracks", None)
    if out["cue_sig"]:
        try:
            tracks = cue_rows(row, audio)
        except (CueError, OSError) as exc:
            logger.debug("[cue] %s: %s", audio.name, exc)
            tracks = []
        if tracks:
            out["cue_tracks"] = tracks
    return out


def expand_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The rows the Player shows: a file a sheet splits becomes its tracks."""
    out: list[dict[str, Any]] = []
    for row in rows:
        tracks = row.get("cue_tracks")
        if not tracks:
            out.append(row)
            continue
        added = row.get("added")
        out.extend({**t, "added": added} if added else t for t in tracks)
    return out


def child_paths(row: dict[str, Any] | None) -> list[str]:
    """The track paths a stored row stands for."""
    return [t["path"] for t in (row or {}).get("cue_tracks") or [] if t.get("path")]


def source_of(path: Any) -> Path | None:
    """The audio file a CUE track path plays from; None for a real file or
    a sheet that no longer splits one."""
    parsed = parse_cue_track_path(path)
    if parsed is None:
        return None
    cue, number = parsed
    sheet = _sheet(cue)
    if sheet is None:
        return None
    try:
        plans = _plans(cue, sheet)
    except CueError:
        return None
    plan = next((p for p in plans if p.track.number == number), None)
    return plan.source if plan else None


def _segment_path(plan: Any, cache: Path) -> Path:
    st = plan.source.stat()
    key = f"{plan.source}|{st.st_mtime_ns}|{st.st_size}|{plan.start_s}|{plan.end_s}"
    digest = hashlib.sha1(key.encode()).hexdigest()[:24]  # noqa: S324
    return cache / f"cue-{digest}.flac"


async def segment_file_async(path: str) -> Path:
    """The FLAC of one CUE track, decoded from its sheet's file once and
    kept in the playback cache."""
    from .transcode import ensure_ffmpeg_available
    from .playback import _cache_dir, _trim_cache

    parsed = parse_cue_track_path(path)
    if parsed is None:
        raise CueError(f"not a CUE track: {path}")
    cue, number = parsed
    sheet = await asyncio.to_thread(_sheet, cue)
    if sheet is None:
        raise CueError(f"the sheet {cue.name} cannot be read any more")
    plans = await asyncio.to_thread(_plans, cue, sheet)
    plan = next((p for p in plans if p.track.number == number), None)
    if plan is None:
        raise CueError(f"the sheet {cue.name} has no track {number}")
    cache = await asyncio.to_thread(_cache_dir)
    dest = await asyncio.to_thread(_segment_path, plan, cache)
    if await asyncio.to_thread(lambda: dest.is_file() and dest.stat().st_size > 0):
        await asyncio.to_thread(dest.touch)
        return dest
    await asyncio.to_thread(ensure_ffmpeg_available, "flac")
    tmp = dest.with_name(f".{dest.stem}.{os.getpid()}.tmp.flac")
    plan.output = tmp
    cmd = ffmpeg_command(plan, sheet, "flac", len(plans))
    proc = await asyncio.create_subprocess_exec(
        *cmd, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE
    )
    _, err = await proc.communicate()
    if proc.returncode != 0 or not tmp.is_file():
        tmp.unlink(missing_ok=True)
        raise CueError(
            f"could not decode track {number} of {cue.name}: "
            f"{err.decode(errors='replace').strip()[-300:]}"
        )
    await asyncio.to_thread(os.replace, tmp, dest)
    await asyncio.to_thread(_trim_cache)
    return dest
