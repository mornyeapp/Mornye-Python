"""core/player_off.py — Settings → App, "Turn off the player" (`player_off`).

For an account that uses Mornye only to download: nothing plays on this
computer and nothing here is controlled as a player. Nothing is deleted.
Read from the settings file when needed, since restoring a backup writes it
directly (core/backup.py). Link asks at every permission check, so the file
is parsed again only when it changed.
"""

from __future__ import annotations

import json
import threading
from pathlib import Path

from .backup import settings_file

MESSAGE = "The player is turned off in Settings."


_lock = threading.Lock()
#: path -> ((mtime, size, inode), value)
_seen: dict[Path, tuple[tuple[int, int, int], bool]] = {}


def player_off(owner: str = "") -> bool:
    """Whether `owner`'s player is turned off; False without a settings file.
    One that is there but cannot be read keeps the last answer."""
    path = settings_file(owner)
    with _lock:
        key, value = _seen.get(path, (None, False))
        try:
            stat = path.stat()
            now = (stat.st_mtime_ns, stat.st_size, stat.st_ino)
            if now == key:
                return value
            stored = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            _seen.pop(path, None)
            return False
        except (OSError, ValueError):
            return value
        value = isinstance(stored, dict) and stored.get("player_off") is True
        _seen[path] = (now, value)
        return value
