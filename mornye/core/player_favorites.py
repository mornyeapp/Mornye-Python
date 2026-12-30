"""The Player's favorite songs: the star in Now Playing and on a song's
menu, and the "Favorite Songs" page that lists them, newest first.

A favorite is a file of the library, kept per account (`owner`).
"""

from __future__ import annotations

import time
import threading
from collections.abc import Callable, Iterable, Mapping
from typing import Any

from . import db

MAX_FAVORITES = 50_000
_listeners: list = []
_listeners_lock = threading.Lock()


def add_change_listener(fn):
    """Listen for added or removed favorite paths; returns an unsubscribe."""
    with _listeners_lock:
        _listeners.append(fn)

    def remove() -> None:
        with _listeners_lock:
            if fn in _listeners:
                _listeners.remove(fn)

    return remove


def _changed(owner: str, paths: Iterable[str], on: bool) -> None:
    with _listeners_lock:
        listeners = list(_listeners)
    for fn in listeners:
        try:
            fn(owner, list(paths), on)
        except Exception:
            import logging

            logging.getLogger(__name__).debug("Favorite listener failed", exc_info=True)


def list_favorites(owner: str = "") -> list[dict[str, Any]]:
    """Every favorite of `owner`, the one starred last first."""
    rows = (
        db.connection()
        .execute(
            "SELECT path, added_at FROM player_favorites WHERE owner = ? "
            "ORDER BY added_at DESC, path",
            (owner,),
        )
        .fetchall()
    )
    return [{"path": r["path"], "added_at": float(r["added_at"])} for r in rows]


def set_favorite(owner: str, paths: Iterable[str], on: bool) -> list[dict[str, Any]]:
    """Star (`on`) or unstar `paths`; returns the favorites after it."""
    wanted = [str(p) for p in dict.fromkeys(paths) if p]
    now = time.time()
    with db.transaction() as conn:
        if on:
            count = conn.execute(
                "SELECT COUNT(*) FROM player_favorites WHERE owner = ?", (owner,)
            ).fetchone()[0]
            if count + len(wanted) > MAX_FAVORITES:
                raise ValueError(
                    f"You can keep at most {MAX_FAVORITES:,} favorite songs."
                )
            conn.executemany(
                "INSERT OR IGNORE INTO player_favorites (owner, path, added_at) "
                "VALUES (?, ?, ?)",
                [(owner, path, now) for path in wanted],
            )
        else:
            conn.executemany(
                "DELETE FROM player_favorites WHERE owner = ? AND path = ?",
                [(owner, path) for path in wanted],
            )
    if wanted:
        _changed(owner, wanted, on)
    return list_favorites(owner)


def move(conn, owner: str, moves: Mapping[str, str]) -> Callable[[], None]:
    """Moves `owner`'s favorites from the paths of `moves` to their values.
    Runs in the caller's transaction; call what it returns after the commit."""
    moved = []
    for old, new in moves.items():
        row = conn.execute(
            "SELECT added_at FROM player_favorites WHERE owner = ? AND path = ?",
            (owner, old),
        ).fetchone()
        if row is None:
            continue
        conn.execute(
            "DELETE FROM player_favorites WHERE owner = ? AND path = ?", (owner, old)
        )
        conn.execute(
            "INSERT OR IGNORE INTO player_favorites (owner, path, added_at) "
            "VALUES (?, ?, ?)",
            (owner, new, row["added_at"]),
        )
        moved.append((old, new))

    def announce() -> None:
        if moved:
            _changed(owner, [old for old, _new in moved], False)
            _changed(owner, [new for _old, new in moved], True)

    return announce


def repoint_paths(conn, new_path: Callable[[str], str | None]) -> Callable[[], None]:
    """Follow files that moved, in every account's favorites.

    `new_path` gives where a stored path points now (None: it stays). A
    favorite keeps its `added_at`, unless the new path is already starred,
    in which case that one stays. Runs in the caller's transaction; call what
    it returns after the commit, to tell the listeners.
    """
    moved = [
        (row["owner"], row["path"], new, row["added_at"])
        for row in conn.execute(
            "SELECT owner, path, added_at FROM player_favorites"
        ).fetchall()
        if (new := new_path(row["path"]))
    ]
    # Every old row goes first: one file may move to where another just was.
    conn.executemany(
        "DELETE FROM player_favorites WHERE owner = ? AND path = ?",
        [(owner, old) for owner, old, _new, _at in moved],
    )
    conn.executemany(
        "INSERT OR IGNORE INTO player_favorites (owner, path, added_at) "
        "VALUES (?, ?, ?)",
        [(owner, new, at) for owner, _old, new, at in moved],
    )

    def announce() -> None:
        for owner in {m[0] for m in moved}:
            old = {m[1] for m in moved if m[0] == owner}
            new = {m[2] for m in moved if m[0] == owner}
            if old - new:
                _changed(owner, sorted(old - new), False)
            _changed(owner, sorted(new), True)

    return announce
