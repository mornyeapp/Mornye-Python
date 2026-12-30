"""The history of the tags and covers Mornye changed in the library, so a
change can be undone.

Before the tag editor or Fix Local Files (by hand or on its own) writes a
file, its tags, lyrics and cover are read (:func:`capture`); after the
write :func:`record` keeps both versions. :func:`undo` gives back what differs
between them: those tags as they were, and the very cover bytes, not a
re-encoded copy.

An edit can be undone while it is the latest one of its file that is not
undone yet, and the file has not changed since (another program, a new
download): undoing then would throw away what came after. Undoing edits
one after the other walks a file back through its history.

An edit of the lyrics alone (censored words put back, core/local_uncensor.py)
is kept as such and undone in place: rewriting every tag, as the other undos
do, would lose what Mornye's writers do not carry.

Covers are kept once each, by their hash, in ``edit-history/`` beside the
database. The history keeps the last :data:`MAX_ENTRIES` edits per account.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import tempfile
import threading
import time
from collections.abc import Callable, Coroutine
from pathlib import Path
from typing import Any

from . import db
from .paths import data_path, inside_roots
from .tag_lock import file_lock

logger = logging.getLogger(__name__)

MAX_ENTRIES = 2000
_covers_lock = threading.RLock()
#: Names shown for the fields that change most; others show as they are.
FIELD_NAMES = {
    "TITLE": "Title",
    "ARTIST": "Artist",
    "ALBUM": "Album",
    "ALBUMARTIST": "Album artist",
    "DATE": "Year",
    "GENRE": "Genre",
    "TRACKNUMBER": "Track",
    "DISCNUMBER": "Disc",
    "COMPOSER": "Composer",
    "ISRC": "ISRC",
    "COPYRIGHT": "Copyright",
}

Runner = Callable[[Coroutine[Any, Any, Any]], Any]


class UndoError(ValueError):
    """An edit that cannot be undone, with the reason in words."""


def covers_dir() -> Path:
    return data_path("edit-history")


# ── Snapshots ────────────────────────────────────────────────────────────────


def capture(path: str | Path) -> dict[str, Any] | None:
    """The tags, lyrics and cover of `path` now, or None when it cannot be
    read (an edit of it is then simply not recorded)."""
    from .tag_editor import read_file_tags

    try:
        current = read_file_tags(path)
    except Exception:
        logger.debug("[edit_history] could not read %s", path, exc_info=True)
        return None
    return {
        "tags": {str(k): str(v) for k, v in current.tags.items()},
        "lyrics": current.lyrics or "",
        "cover": current.cover,
        "multi": current.multi,
    }


def _digest(data: bytes | None) -> str:
    return hashlib.sha256(data).hexdigest() if data else ""


def _store_cover(data: bytes | None) -> str:
    digest = _digest(data)
    if not digest or data is None:
        return ""
    target = covers_dir() / digest
    if not target.exists():
        target.parent.mkdir(parents=True, exist_ok=True)
        # A name of its own: songs of one album share a cover and are
        # recorded from several threads.
        handle, name = tempfile.mkstemp(dir=target.parent, suffix=".tmp")
        tmp = Path(name)
        try:
            with os.fdopen(handle, "wb") as out:
                out.write(data)
            tmp.replace(target)
        finally:
            tmp.unlink(missing_ok=True)
    return digest


def _load_cover(digest: str) -> bytes | None:
    if not digest:
        return None
    try:
        return (covers_dir() / digest).read_bytes()
    except OSError as exc:
        raise UndoError("The cover this file had is no longer kept.") from exc


def _stat(path: str | Path) -> tuple[int, int]:
    try:
        st = Path(path).stat()
    except OSError:
        return 0, 0
    return st.st_mtime_ns, st.st_size


def changes(before: dict[str, Any], after: dict[str, Any]) -> list[dict[str, str]]:
    """What differs between two snapshots (covers as hashes), one row per
    field: ``{field, before, after}``."""
    rows = []
    a, b = before["tags"], after["tags"]
    order = {k: i for i, k in enumerate(FIELD_NAMES)}  # as the editor shows them
    keys = sorted(set(a) | set(b), key=lambda k: (order.get(k, len(order)), k))
    for key in keys:
        old, new = a.get(key, ""), b.get(key, "")
        if old == new:
            # The change may be in the further values only. Edits kept by
            # an older version have no list of them to compare.
            if "multi" not in before or "multi" not in after:
                continue
            was, now = before["multi"].get(key), after["multi"].get(key)
            if was == now:
                continue
            old, new = "; ".join(was or [old]), "; ".join(now or [new])
        rows.append(
            {
                "field": FIELD_NAMES.get(key, key.title()),
                "before": old,
                "after": new,
            }
        )
    if before["lyrics"] != after["lyrics"]:
        rows.append(
            {
                "field": "Lyrics",
                "before": "Yes" if before["lyrics"] else "None",
                "after": (
                    "Changed"
                    if before["lyrics"] and after["lyrics"]
                    else ("Yes" if after["lyrics"] else "None")
                ),
            }
        )
    if before["cover"] != after["cover"]:
        rows.append(
            {
                "field": "Cover",
                "before": "Yes" if before["cover"] else "None",
                "after": (
                    "Changed"
                    if before["cover"] and after["cover"]
                    else ("Yes" if after["cover"] else "None")
                ),
            }
        )
    return rows


def _hashed(snapshot: dict[str, Any]) -> dict[str, Any]:
    return {**snapshot, "cover": _digest(snapshot["cover"])}


def _stored(snapshot: dict[str, Any]) -> str:
    """A snapshot as the database keeps it: the cover by its hash."""
    return json.dumps(
        {
            "tags": snapshot["tags"],
            "lyrics": snapshot["lyrics"],
            "cover": _store_cover(snapshot["cover"]),
            "multi": snapshot["multi"],
        }
    )


def _loaded(text: str) -> dict[str, Any]:
    data = json.loads(text or "{}")
    loaded = {
        "tags": dict(data.get("tags") or {}),
        "lyrics": str(data.get("lyrics") or ""),
        "cover": str(data.get("cover") or ""),
    }
    if "multi" in data:
        loaded["multi"] = dict(data["multi"])
    return loaded


# ── Recording ────────────────────────────────────────────────────────────────


def record(
    owner: str, path: str | Path, source: str, before: dict[str, Any] | None
) -> int | None:
    """Keeps the edit just written to `path`. Returns its id, or None when
    nothing changed or `before` could not be read."""
    if before is None:
        return None
    after = capture(path)
    if after is None:
        return None
    rows = changes(_hashed(before), _hashed(after))
    if not rows:
        return None
    summary = ", ".join(dict.fromkeys(r["field"] for r in rows))
    try:
        # Held from storing the covers to the row that names them, so that
        # another thread does not delete them in between as unused.
        with _covers_lock:
            return _insert(
                owner, path, source, summary, _stored(before), _stored(after)
            )
    except Exception:
        # The edit itself is done; only its undo is lost.
        logger.warning("[edit_history] could not record %s", path, exc_info=True)
        return None


def record_lyrics(
    owner: str, path: str | Path, source: str, before: list[str], after: list[str]
) -> int | None:
    """Keeps a change to the embedded lyrics values of `path` and nothing
    else, undone the same way."""

    def stored(values: list[str]) -> str:
        return json.dumps(
            {
                "tags": {},
                "lyrics": "\n".join(values),
                "cover": "",
                "lyrics_only": values,
            }
        )

    return _insert(owner, path, source, "Lyrics", stored(before), stored(after))


def _insert(
    owner: str, path: str | Path, source: str, summary: str, before: str, after: str
) -> int | None:
    mtime_ns, size = _stat(path)
    try:
        with db.transaction() as conn:
            cursor = conn.execute(
                "INSERT INTO library_edits (owner, path, at, source, summary, "
                "before, after, undone, mtime_ns, size) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, 0, ?, ?)",
                (
                    owner or "",
                    str(path),
                    time.time(),
                    source,
                    summary,
                    before,
                    after,
                    mtime_ns,
                    size,
                ),
            )
            edit_id = int(cursor.lastrowid or 0)
        _prune(owner or "")
    except Exception:
        # The edit itself is done; only its undo is lost.
        logger.warning("[edit_history] could not record %s", path, exc_info=True)
        return None
    return edit_id


def _prune(owner: str) -> None:
    row = (
        db.connection()
        .execute(
            "SELECT id FROM library_edits WHERE owner = ? ORDER BY id DESC "
            "LIMIT 1 OFFSET ?",
            (owner, MAX_ENTRIES),
        )
        .fetchone()
    )
    if row is None:
        return
    with db.transaction() as conn:
        conn.execute(
            "DELETE FROM library_edits WHERE owner = ? AND id <= ?",
            (owner, row["id"]),
        )
    _forget_unused_covers()


def _forget_unused_covers() -> None:
    with _covers_lock:
        _forget_unused_covers_locked()


def _forget_unused_covers_locked() -> None:
    folder = covers_dir()
    if not folder.is_dir():
        return
    used: set[str] = set()
    for row in db.connection().execute("SELECT before, after FROM library_edits"):
        for text in (row["before"], row["after"]):
            try:
                used.add(str(json.loads(text).get("cover") or ""))
            except ValueError:
                continue
    for file in folder.iterdir():
        if file.is_file() and file.name not in used:
            file.unlink(missing_ok=True)


def repoint_paths(
    conn,
    new_path: Callable[[str], str | None],
    replaced: Callable[[str], bool],
    restamped: dict[str, tuple[int, int, int]],
) -> Callable[[], None]:
    """Follow files that moved, so their edits can still be undone.

    Edits `replaced` answers for are at a path a moved file took over. Those
    of a file that is gone are dropped, or they would block its Undo. One
    that left the file as it is now is the moved file's own (it was there
    before, or was edited during the run) and stays, with the older ones up
    to the first edit that came along with the move. Call what this returns
    after the commit, to remove the covers only the dropped ones used.

    `restamped` gives, by the real new path, ``(mtime_ns before, mtime_ns
    after, size)`` of a file whose move did not keep its time (another disk):
    the edit that left it so is given the new time. Runs in the caller's
    transaction (core/library_reorganize.py).
    """
    updates = []
    arrived: dict[tuple[str, str], list[int]] = {}  # (owner, path) -> ids
    there: dict[tuple[str, str], list[Any]] = {}  # the same, of rows found there
    for row in conn.execute(
        "SELECT id, owner, path, mtime_ns, size, undone FROM library_edits"
        " ORDER BY id DESC"
    ).fetchall():
        new = new_path(row["path"])
        if not new:
            if replaced(row["path"]):
                key = row["owner"], os.path.realpath(row["path"])
                there.setdefault(key, []).append(row)
            continue
        real = os.path.realpath(new)
        arrived.setdefault((row["owner"], real), []).append(row["id"])
        mtime_ns = row["mtime_ns"]
        stamp = restamped.get(real)
        if stamp and (mtime_ns, row["size"]) == (stamp[0], stamp[2]):
            mtime_ns = stamp[1]
        updates.append((new, mtime_ns, row["id"]))
    gone = []
    for key, rows in there.items():
        now = _stat(key[1])
        stamp = restamped.get(key[1])
        kept = None  # the latest of the rows that stay
        for row in rows:  # newest first
            left = row["mtime_ns"], row["size"]
            if stamp and left == (stamp[0], stamp[2]):
                left = stamp[1], stamp[2]
            if not row["undone"] and left == now:
                kept = row["id"]
                updates.append((row["path"], now[0], row["id"]))
            elif kept is None or any(
                row["id"] < i < kept for i in arrived.get(key, ())
            ):
                gone.append((row["id"],))
    conn.executemany("DELETE FROM library_edits WHERE id = ?", gone)
    conn.executemany(
        "UPDATE library_edits SET path = ?, mtime_ns = ? WHERE id = ?", updates
    )
    return _forget_unused_covers if gone else lambda: None


# ── Reading and undoing ──────────────────────────────────────────────────────


def _latest_open(owner: str) -> dict[str, int]:
    """Per file, the newest edit not undone yet."""
    return {
        r["path"]: int(r["id"])
        for r in db.connection().execute(
            "SELECT path, MAX(id) AS id FROM library_edits "
            "WHERE owner = ? AND undone = 0 GROUP BY path",
            (owner or "",),
        )
    }


def _blocker(row: Any, latest: dict[str, int]) -> str:
    """Why an edit cannot be undone now ('' when it can)."""
    if row["undone"]:
        return "This change is already undone."
    if latest.get(row["path"]) != row["id"]:
        return "Undo the later change to this file first."
    if not Path(row["path"]).is_file():
        return "The file is no longer there."
    if _stat(row["path"]) != (row["mtime_ns"], row["size"]):
        return "The file changed after this edit."
    return ""


def entries(
    owner: str = "",
    path: str = "",
    limit: int = 200,
    *,
    roots: list[Path] | None = None,
) -> list[dict[str, Any]]:
    """The edits, newest first (only those of `path` when given), each with
    its changes and whether it can be undone now. With `roots`, only those of
    files inside them."""
    sql = "SELECT * FROM library_edits WHERE owner = ?"
    params: list[Any] = [owner or ""]
    if path:
        sql += " AND path = ?"
        params.append(path)
    sql += " ORDER BY id DESC"
    limit = max(1, min(int(limit), MAX_ENTRIES))
    latest = _latest_open(owner)
    out: list[dict[str, Any]] = []
    for row in db.connection().execute(sql, params):
        if len(out) >= limit:
            break
        if roots is not None and not inside_roots(row["path"], roots):
            continue
        blocker = _blocker(row, latest)
        out.append(
            {
                "id": int(row["id"]),
                "path": row["path"],
                "at": float(row["at"]),
                "source": row["source"],
                "summary": row["summary"],
                "changes": changes(_loaded(row["before"]), _loaded(row["after"])),
                "undone": bool(row["undone"]),
                "can_undo": not blocker,
                "blocked": "" if row["undone"] else blocker,
            }
        )
    return out


def _to_restore(
    path: str, before: dict[str, Any], after: dict[str, Any]
) -> tuple[dict[str, str], str, bytes | None, dict[str, list[str]] | None]:
    """The tags, lyrics, cover and value lists `path` gets back: `before`
    for what the edit changed, what the file has now for the rest. A tag
    the edit did not touch stays even if the version that recorded it read
    it differently, or not at all."""
    from .tag_editor import read_file_tags

    current = read_file_tags(path)
    listed = "multi" in before and "multi" in after  # not in older rows
    tags = dict(current.tags)
    multi = dict(current.multi)
    for key in {*before["tags"], *after["tags"]}:
        if before["tags"].get(key) == after["tags"].get(key) and (
            not listed or before["multi"].get(key) == after["multi"].get(key)
        ):
            continue
        tags.pop(key, None)
        multi.pop(key, None)
        if key in before["tags"]:
            tags[key] = before["tags"][key]
        if listed and key in before["multi"]:
            multi[key] = before["multi"][key]
    lyrics = current.lyrics
    if before["lyrics"] != after["lyrics"]:
        lyrics = before["lyrics"]
    cover = current.cover
    if before["cover"] != after["cover"]:
        cover = _load_cover(before["cover"])
    return tags, lyrics, cover, multi if listed else None


def _undo_lyrics(path: str, values: list[str]) -> None:
    from . import local_autofix as af
    from .local_uncensor import write_lyrics

    was_fixed = af.already_fixed(path)
    write_lyrics(path, values)
    # Or auto-fix would put straight back what was just undone.
    af.mark_censored_tried(path)
    if was_fixed:
        af.mark_fixed(path)


def path_of(owner: str, edit_id: int) -> str:
    """The file edit `edit_id` of `owner` changed, or ""."""
    row = (
        db.connection()
        .execute(
            "SELECT path FROM library_edits WHERE id = ? AND owner = ?",
            (int(edit_id), owner or ""),
        )
        .fetchone()
    )
    return row["path"] if row else ""


def undo(
    owner: str,
    edit_id: int,
    run: Runner = asyncio.run,
    *,
    roots: list[Path] | None = None,
) -> dict[str, Any]:
    """Puts back what edit `edit_id` changed. Raises UndoError
    with the reason when it cannot be undone. `run` runs the write (the
    API's own runner, which works from any thread)."""
    with file_lock(path_of(owner, edit_id)):
        return _undo(owner, edit_id, run, roots)


def _undo(
    owner: str, edit_id: int, run: Runner, roots: list[Path] | None
) -> dict[str, Any]:
    from .tag_editor import restore_file_tags_async

    row = (
        db.connection()
        .execute(
            "SELECT * FROM library_edits WHERE id = ? AND owner = ?",
            (int(edit_id), owner or ""),
        )
        .fetchone()
    )
    if row is None or (roots is not None and not inside_roots(row["path"], roots)):
        raise UndoError("That change is no longer in the history.")
    blocker = _blocker(row, _latest_open(owner))
    if blocker:
        raise UndoError(blocker)
    lyrics_only = json.loads(row["before"]).get("lyrics_only")
    if lyrics_only is not None:
        _undo_lyrics(row["path"], lyrics_only)
    else:
        restored = _to_restore(
            row["path"], _loaded(row["before"]), _loaded(row["after"])
        )
        run(restore_file_tags_async(row["path"], *restored))
    mtime_ns, size = _stat(row["path"])
    with db.transaction() as conn:
        conn.execute("UPDATE library_edits SET undone = 1 WHERE id = ?", (row["id"],))
        # The edit before this one is the file's latest again, and the file
        # is as it left it: it can be undone in turn.
        conn.execute(
            "UPDATE library_edits SET mtime_ns = ?, size = ? WHERE id = ("
            "SELECT MAX(id) FROM library_edits WHERE owner = ? AND path = ? "
            "AND undone = 0)",
            (mtime_ns, size, owner or "", row["path"]),
        )
    return {"id": int(row["id"]), "path": row["path"], "summary": row["summary"]}
