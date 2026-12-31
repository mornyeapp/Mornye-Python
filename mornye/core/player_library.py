"""core/player_library.py — the Player's library, kept between visits.

The Player used to read the tags of every file in its folders each time it
opened. This keeps the row it shows for each file (library_scan.read_track_row)
with the size and modification time the file had when it was read. Opening
the Player then shows the stored rows at once, and the scan that follows
re-reads only the files that are new or changed, and drops the ones that are
gone (see LibraryToolsMixin._scan_music_library_thread).

Rows are keyed by path alone, shared by every account: they describe files,
and which files an account may see is decided before anything is read here.
Every function below swallows database errors: without the cache the Player
still works, it only scans everything as it used to.
"""

from __future__ import annotations

import logging
import os
import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import db

logger = logging.getLogger(__name__)

#: How long version() trusts its last count when nothing in this process
#: wrote the library: another process sharing the database (a CLI download)
#: is seen within this long.
VERSION_TTL_S = 2.0

_version_lock = threading.Lock()
_writes = 0
_version_cache: dict[str, Any] = {"key": None, "at": 0.0, "value": (0, 0.0)}


def _wrote() -> None:
    """Marks the stored library as changed by this process."""
    global _writes
    with _version_lock:
        _writes += 1


#: Fields added to the rows over time; see Stored.is_current.
ROW_KEYS = (
    "genre",
    "isrc",
    "codec",
    "lossless",
    "bit_depth",
    "sample_rate",
    "bitrate",
    "source_url",
    "artists",
    "album_artists",
)


@dataclass(frozen=True)
class Stored:
    mtime_ns: int
    size: int
    row: dict[str, Any]

    def matches(self, mtime_ns: int, size: int) -> bool:
        """Whether the file is still the one this row was read from."""
        return self.mtime_ns == mtime_ns and self.size == size

    def is_current(self, mtime_ns: int, size: int) -> bool:
        """Whether this row can be shown as it is: the file is unchanged and
        the row has every field the Player reads now. A row stored before
        a field was added (genre, ISRC, quality) is read once more."""
        return self.matches(mtime_ns, size) and all(key in self.row for key in ROW_KEYS)


def added_at(st: os.stat_result) -> int:
    """When a file arrived in the library, in seconds, for Recently Added.

    Its creation time where the system keeps one (macOS, Windows), so that
    retagging a file does not make it new again; its modification time
    elsewhere.
    """
    born = getattr(st, "st_birthtime", 0) or (st.st_ctime if os.name == "nt" else 0)
    return int(born or st.st_mtime)


def with_added(stored: Stored) -> dict[str, Any]:
    """A stored row with its "added" time; rows read before it was kept
    use the modification time recorded with them."""
    if stored.row.get("added"):
        return stored.row
    return {**stored.row, "added": stored.mtime_ns // 1_000_000_000}


def _under(path: str, roots: list[Path]) -> bool:
    candidate = Path(path)
    return any(candidate == root or candidate.is_relative_to(root) for root in roots)


def stored_rows(roots: Iterable[str]) -> dict[str, Stored]:
    """The stored rows of the files under `roots`, by path. {} on error."""
    bases = [Path(r) for r in roots]
    try:
        rows = (
            db.connection()
            .execute("SELECT path, mtime_ns, size, row FROM player_library")
            .fetchall()
        )
    except Exception:
        logger.debug("[player_library] could not read the library", exc_info=True)
        return {}
    out: dict[str, Stored] = {}
    for row in rows:
        if not _under(row["path"], bases):
            continue
        data = db.loads(row["row"], None)
        if isinstance(data, dict):
            out[row["path"]] = Stored(int(row["mtime_ns"]), int(row["size"]), data)
    return out


def store(entries: Iterable[tuple[str, int, int, dict[str, Any]]]) -> None:
    """Saves `(path, mtime_ns, size, row)` for each file just read."""
    now = time.time()
    values = [
        (path, int(mtime_ns), int(size), db.dumps(row), now)
        for path, mtime_ns, size, row in entries
    ]
    if not values:
        return
    try:
        with db.transaction() as conn:
            conn.executemany(
                "INSERT INTO player_library (path, mtime_ns, size, row, scanned_at)"
                " VALUES (?, ?, ?, ?, ?)"
                " ON CONFLICT(path) DO UPDATE SET mtime_ns = excluded.mtime_ns,"
                " size = excluded.size, row = excluded.row,"
                " scanned_at = excluded.scanned_at",
                values,
            )
        _wrote()
    except Exception:
        logger.debug(
            "[player_library] could not store %d row(s)", len(values), exc_info=True
        )


def refresh(path: str) -> None:
    """Reads the stored row of `path` again, after a change to the file; a
    file the library does not hold is left out. Keeps when it was added."""
    from .cue_play import with_cue_tracks
    from .library_scan import read_track_row

    try:
        known = (
            db.connection()
            .execute(
                "SELECT mtime_ns, size, row FROM player_library WHERE path = ?",
                (path,),
            )
            .fetchone()
        )
        data = db.loads(known["row"], None) if known is not None else None
        st = os.stat(path)
    except Exception:
        logger.debug("[player_library] could not refresh %s", path, exc_info=True)
        return
    if not isinstance(data, dict):
        return
    stored = Stored(int(known["mtime_ns"]), int(known["size"]), data)
    row = with_cue_tracks(
        {**read_track_row(Path(path)), "added": with_added(stored)["added"]},
        Path(path),
    )
    store([(path, st.st_mtime_ns, st.st_size, row)])


def sync(roots: Iterable[str]) -> dict[str, int]:
    """Brings the stored rows of `roots` in step with the disk, headless.

    The same rules as the Player's own scan: a file whose size and
    modification time match its stored row is not read again, a new or
    changed one is, and the rows of files that are gone are dropped (unless
    the walk found nothing at all: a share that stopped answering). Used by
    the Subsonic API, which has no Player page to trigger a scan.
    """
    from . import m3u_library
    from .library_scan import iter_audio_files, read_track_row

    folders = [str(r) for r in roots if r and Path(r).is_dir()]
    stored = stored_rows(folders)
    listed: list[Path] = []
    for root in folders:
        playlists: list[Path] = []
        before = len(listed)
        listed.extend(iter_audio_files(root, on_playlist=playlists.append))
        m3u_library.update(root, playlists, len(listed) > before)
    files = list(dict.fromkeys(listed))
    batch: list = []
    read = 0
    for path in files:
        try:
            st = path.stat()
        except OSError:
            continue
        known = stored.get(str(path))
        if known is not None and known.is_current(st.st_mtime_ns, st.st_size):
            continue
        batch.append((str(path), st.st_mtime_ns, st.st_size, read_track_row(path)))
        read += 1
        if len(batch) >= 200:
            store(batch)
            batch = []
    store(batch)
    gone = sorted(set(stored) - {str(p) for p in files}) if files else []
    forget(gone)
    return {"files": len(files), "read": read, "removed": len(gone)}


def all_rows(
    roots: Iterable[str | Path] | None = None,
) -> list[tuple[str, int, dict[str, Any]]]:
    """Every stored row as (path, size, row), only those under `roots` when
    given. [] on error."""
    bases = None if roots is None else [Path(r) for r in roots]
    try:
        rows = (
            db.connection()
            .execute("SELECT path, size, row FROM player_library ORDER BY path")
            .fetchall()
        )
    except Exception:
        logger.debug("[player_library] could not read the library", exc_info=True)
        return []
    out = []
    for row in rows:
        # By name only, not resolved: libraries are large and often on a NAS.
        if bases is not None and not _under(os.path.normpath(row["path"]), bases):
            continue
        data = db.loads(row["row"], None)
        if isinstance(data, dict):
            out.append((row["path"], int(row["size"] or 0), data))
    return out


def version() -> tuple[int, float]:
    """(rows, last scan time): changes whenever the stored library does.

    Counting walks the whole table, and Link asks for this once per track
    it resolves, so the answer is kept until this process writes the
    library again (store, forget) or VERSION_TTL_S passes.
    """
    key = (str(db.db_path()), _writes)
    now = time.monotonic()
    with _version_lock:
        cached = _version_cache
        if cached["key"] == key and now - cached["at"] < VERSION_TTL_S:
            return cached["value"]
    try:
        row = (
            db.connection()
            .execute("SELECT COUNT(*) AS n, MAX(scanned_at) AS t FROM player_library")
            .fetchone()
        )
        value = (int(row["n"] or 0), float(row["t"] or 0))
    except Exception:
        return 0, 0.0
    with _version_lock:
        _version_cache.update(key=key, at=now, value=value)
    return value


def forget(paths: Iterable[str]) -> None:
    """Drops the rows of files that are no longer on disk."""
    values = [(p,) for p in paths]
    if not values:
        return
    try:
        with db.transaction() as conn:
            conn.executemany("DELETE FROM player_library WHERE path = ?", values)
        _wrote()
    except Exception:
        logger.debug(
            "[player_library] could not forget %d row(s)", len(values), exc_info=True
        )


def repoint_paths(conn, new_path: Callable[[str], str | None]) -> Callable[[], None]:
    """Moves the rows of moved files to their new paths, so that lookups by
    path (Mornye Link's catalog) find them before the next scan.

    `new_path` gives where a stored path points now (None: it stays). A row
    already stored for the new path stays. Runs in the caller's transaction,
    and unlike the rest of this module raises on error; call what it returns
    after the commit, so that indexes built from the rows are rebuilt.
    """
    moved = {
        row["path"]: new
        for row in conn.execute("SELECT path FROM player_library").fetchall()
        if (new := new_path(row["path"]))
    }
    # All read and deleted first: one file may move to where another just was.
    rows = {
        old: conn.execute(
            "SELECT mtime_ns, size, row FROM player_library WHERE path = ?", (old,)
        ).fetchone()
        for old in moved
    }
    conn.executemany(
        "DELETE FROM player_library WHERE path = ?", [(old,) for old in moved]
    )
    now = time.time()
    for old, new in moved.items():
        row = rows[old]
        data = db.loads(row["row"], None)
        if not isinstance(data, dict):
            continue
        added = data.get("added") or row["mtime_ns"] // 1_000_000_000
        # mtime 0: the next scan reads the file again, as what it takes from
        # the name (an untagged song's title) may have changed.
        conn.execute(
            "INSERT OR IGNORE INTO player_library "
            "(path, mtime_ns, size, row, scanned_at) VALUES (?, 0, ?, ?, ?)",
            (new, row["size"], db.dumps({**data, "path": new, "added": added}), now),
        )
    return _wrote if moved else lambda: None
