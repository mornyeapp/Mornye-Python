"""The Player's favorite songs: the star in Now Playing and on a song's
menu, and the "Favorite Songs" page that lists them, newest first.

A favorite is a file of the library, kept per account (`owner`).
"""

from __future__ import annotations

import time
import threading
from collections.abc import Iterable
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
