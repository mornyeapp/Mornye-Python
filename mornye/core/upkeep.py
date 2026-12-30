"""core/upkeep.py — what the library is missing, from its own files.

The Player library's rows already say artist, album and quality. Cover and
lyrics need the file opened, which a user-started check does; `upkeep_checks`
remembers what it found with the file's size and modification time, so the
next check opens only what changed. Kept apart from Fix Local Files' cache.
"""

from __future__ import annotations

import logging
import os
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import db

logger = logging.getLogger(__name__)

JOBS = (
    "missing_artist_album",
    "low_quality",
    "missing_cover",
    "missing_lyrics",
    "duplicates",
)

#: Files read between two writes of the markers.
_BATCH = 100


@dataclass(frozen=True)
class Song:
    path: str
    mtime_ns: int
    size: int
    row: dict[str, Any]
    checked: bool
    has_cover: bool
    has_lyrics: bool
    #: Whether the lyrics' text is kept too (not loaded here).
    has_text: bool = True


#: Whether check `u` is of the file library row `l` describes. A row's
#: mtime_ns is 0 once its file was moved and until it is read again
#: (player_library.repoint_paths).
_CHECKED = "u.size = l.size AND (l.mtime_ns = 0 OR u.mtime_ns = l.mtime_ns)"


def _is_of(check: Any, path: str) -> bool:
    try:
        st = os.stat(path)
    except OSError:
        return False
    return (st.st_mtime_ns, st.st_size) == (check["mtime_ns"], check["size"])


def repoint_paths(
    conn,
    new_path: Callable[[str], str | None],
    replaced: Callable[[str], bool],
    restamped: dict[str, tuple[int, int, int]],
) -> None:
    """Keep the checks of files that moved, so they are not read again, and
    follow them in the list of duplicates. Runs in the caller's transaction,
    before the library rows move (core/library_reorganize.py, which also says
    what `replaced` and `restamped` are, as edit_history.repoint_paths)."""
    rows = conn.execute(
        f"SELECT u.*, {_CHECKED} AS checked FROM upkeep_checks u"
        " LEFT JOIN player_library l ON l.path = u.path"
    ).fetchall()
    moved = [(new, dict(row)) for row in rows if (new := new_path(row["path"]))]
    # A check left at a path a moved file took over, unless it is of that file.
    conn.executemany(
        "DELETE FROM upkeep_checks WHERE path = ?",
        [
            (r["path"],)
            for r in rows
            if not new_path(r["path"])
            and replaced(r["path"])
            and not _is_of(r, r["path"])
        ],
    )
    # Every old row goes first: one file may move to where another just was.
    conn.executemany(
        "DELETE FROM upkeep_checks WHERE path = ?", [(r["path"],) for _, r in moved]
    )
    current = []
    for new, row in moved:
        # An outdated check stays behind: it could pass for the moved row's.
        if not row["checked"]:
            continue
        stamp = restamped.get(os.path.realpath(new)) if restamped else None
        if stamp and (row["mtime_ns"], row["size"]) == (stamp[0], stamp[2]):
            row["mtime_ns"] = stamp[1]
        current.append({**row, "path": new})
    conn.executemany(
        "INSERT OR REPLACE INTO upkeep_checks"
        " (path, mtime_ns, size, has_cover, has_lyrics, lyrics, lyrics_folded)"
        " VALUES (:path, :mtime_ns, :size, :has_cover, :has_lyrics, :lyrics,"
        " :lyrics_folded)",
        current,
    )
    # api_mixins/upkeep.duplicates_key, one list per account.
    for row in conn.execute(
        "SELECT key, value FROM meta WHERE key LIKE 'upkeep!_duplicates:%' ESCAPE '!'"
    ).fetchall():
        paths = db.loads(row["value"], None)
        if isinstance(paths, list):
            conn.execute(
                "UPDATE meta SET value = ? WHERE key = ?",
                (db.dumps([new_path(str(p)) or p for p in paths]), row["key"]),
            )


def songs(allowed: Callable[[str], bool]) -> list[Song]:
    """Every library row the caller may see, with its check. No disk access
    beyond the database."""
    found = db.connection().execute(
        "SELECT l.path, l.mtime_ns, l.size, l.row, u.has_cover, u.has_lyrics,"
        f" u.lyrics IS NOT NULL AS has_text, {_CHECKED} AS checked"
        " FROM player_library l LEFT JOIN upkeep_checks u ON u.path = l.path"
        " ORDER BY l.path"
    )
    out = []
    for r in found:
        if not allowed(r["path"]):
            continue
        row = db.loads(r["row"], None)
        if isinstance(row, dict):
            out.append(
                Song(
                    r["path"],
                    int(r["mtime_ns"]),
                    int(r["size"]),
                    {**row, "path": r["path"]},
                    bool(r["checked"]),
                    bool(r["has_cover"]),
                    bool(r["has_lyrics"]),
                    bool(r["has_text"]),
                )
            )
    return out


def jobs_of(song: Song, duplicates: set[str]) -> list[str]:
    from .library_health import is_placeholder

    found = []
    if is_placeholder(song.row.get("artist")) or is_placeholder(song.row.get("album")):
        found.append("missing_artist_album")
    if song.row.get("lossless") is False:
        found.append("low_quality")
    if song.checked and not song.has_cover:
        found.append("missing_cover")
    if song.checked and not song.has_lyrics:
        found.append("missing_lyrics")
    if song.path in duplicates:
        found.append("duplicates")
    return found


def _fold(text: str) -> str:
    """`text` without case or accents, as lyrics are searched."""
    text = text.casefold()
    if text.isascii():
        return text
    # NFC again, so that Hangul syllables stay whole.
    parts = unicodedata.normalize("NFKD", text)
    return unicodedata.normalize(
        "NFC", "".join(c for c in parts if not unicodedata.combining(c))
    )


def _folded(lyrics: str) -> str | None:
    """What `lyrics_folded` keeps: None when casefolding `lyrics` is enough."""
    folded = _fold(lyrics)
    return None if folded == lyrics.casefold() else folded


def search_lyrics(
    query: str, allowed: Callable[[str], bool], limit: int = 50
) -> tuple[list[tuple[str, str]], int, int]:
    """The songs whose lyrics hold every word of `query`, in any order, each
    with its line holding most of them; then how many of the caller's songs
    have no lyrics text read yet, and how many there are. Database only."""
    from .network_library import is_remote

    # Matched here rather than with LIKE, which folds only ASCII.
    words = _fold(query).split()
    wanted = sum(map(len, words)) >= 3
    matches: list[tuple[str, str]] = []
    unread = total = 0
    for r in db.connection().execute(
        f"SELECT l.path, u.lyrics, u.lyrics_folded, {_CHECKED} AS checked"
        " FROM player_library l LEFT JOIN upkeep_checks u ON u.path = l.path"
        " ORDER BY l.path"
    ):
        # A share read without a mount is never checked: not "to be read".
        if not allowed(r["path"]) or is_remote(r["path"]):
            continue
        total += 1
        unread += r["lyrics"] is None or not r["checked"]
        if not wanted or not r["lyrics"] or len(matches) >= limit:
            continue
        text = r["lyrics_folded"] or r["lyrics"].casefold()
        if all(word in text for word in words):
            line = max(
                r["lyrics"].split("\n"),
                key=lambda line: sum(word in _fold(line) for word in words),
            )
            matches.append((r["path"], line))
    return matches, unread, total


def _read_marks(path: Path) -> tuple[bool, bool, str]:
    """(has a cover, has lyrics, their words), from the file and its
    sidecar. Raises OSError for a sidecar that cannot be read."""
    from .lyric_tags import plain_lyrics, sidecar_files, sidecar_lyrics
    from .tagger import read_embedded_tags

    tags = read_embedded_tags(path, include_cover=True)
    lyrics = (tags.lyrics or "").strip()
    if not lyrics:
        lyrics = sidecar_lyrics(path).strip()
        if not lyrics:
            # sidecar_lyrics swallows errors: not the same as no lyrics.
            for sidecar in sidecar_files(path):
                sidecar.read_bytes()
    return bool(tags.cover_data), bool(lyrics), plain_lyrics(lyrics)


def recheck(path: str) -> None:
    """Marks again one file of the library that was just changed."""
    st = os.stat(path)
    cover, lyrics, text = _read_marks(Path(path))
    with db.transaction() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO upkeep_checks"
            " (path, mtime_ns, size, has_cover, has_lyrics, lyrics, lyrics_folded)"
            " SELECT path, ?, ?, ?, ?, ?, ? FROM player_library WHERE path = ?",
            (
                st.st_mtime_ns,
                st.st_size,
                int(cover),
                int(lyrics),
                text,
                _folded(text),
                path,
            ),
        )


def check(
    allowed: Callable[[str], bool],
    cancelled: Callable[[], bool],
    progress: Callable[[int, int], None],
) -> tuple[int, int]:
    """Reads the files that have no current check. A file that changed since
    the library last read it has its library row read again too. Returns
    (files reached, files that could not be)."""
    from . import player_library
    from .library_scan import read_track_row

    listed = songs(allowed)
    batch: list[tuple[str, int, int, int, int, str, str | None]] = []
    reached = unreachable = 0

    def flush() -> None:
        with db.transaction() as conn:
            conn.executemany(
                "INSERT OR REPLACE INTO upkeep_checks"
                " (path, mtime_ns, size, has_cover, has_lyrics, lyrics,"
                " lyrics_folded) VALUES (?, ?, ?, ?, ?, ?, ?)",
                batch,
            )
        batch.clear()

    for done, song in enumerate(listed, 1):
        if cancelled():
            break
        path = Path(song.path)
        try:
            st = path.stat()
            current = st.st_mtime_ns == song.mtime_ns and st.st_size == song.size
            if not current:
                player_library.store(
                    [(song.path, st.st_mtime_ns, st.st_size, read_track_row(path))]
                )
            if not (current and song.checked and song.has_text):
                # The tag readers swallow errors: a file that cannot be
                # opened must not read as one without a cover.
                with path.open("rb") as handle:
                    handle.read(1)
                cover, lyrics, text = _read_marks(path)
                marks = (int(cover), int(lyrics), text, _folded(text))
                batch.append((song.path, st.st_mtime_ns, st.st_size, *marks))
            reached += 1
        except Exception:
            unreachable += 1
            # Unreadable or gone: stays unchecked, never counted as good.
            logger.debug("[upkeep] could not check %s", song.path, exc_info=True)
        if len(batch) >= _BATCH:
            flush()
        progress(done, len(listed))
    flush()
    return reached, unreachable
