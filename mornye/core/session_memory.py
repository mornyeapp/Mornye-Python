from __future__ import annotations

import asyncio
import json
import logging
import time

from .account_files import account_file
from .cross_loop_lock import CrossLoopLock
from .paths import cache_path

logger = logging.getLogger(__name__)

#: Called from the GUI's shared loop and from each batch's own asyncio.run().
_io_lock = CrossLoopLock()
_SESSION_FILE = cache_path("session.json")
_MAX_HISTORY = 20


def _file(owner: str, *, prepare: bool = True):
    """A `--web-multiuser` account's own file; the shared one for no owner."""
    if not owner:
        return _SESSION_FILE
    return account_file(owner, "session.json", prepare=prepare)


def _read_file_sync(owner: str = "") -> dict:
    """Sync helper run in the thread pool for reading from disk."""
    path = _file(owner)
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    return {"last_folder": "", "url_history": []}


def _write_file_sync(data: dict, owner: str = "") -> None:
    """Sync helper run in the thread pool for writing to disk."""
    path = _file(owner, prepare=False)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")


async def _load_async(owner: str = "") -> dict:
    async with _io_lock:
        try:
            # Delegate disk read and JSON parsing to a worker thread
            return await asyncio.to_thread(_read_file_sync, owner)
        except Exception as exc:
            logger.debug("[session] Read error: %s", exc)
    return {"last_folder": "", "url_history": []}


async def _save_async(data: dict, owner: str = "") -> None:
    async with _io_lock:
        try:
            # Delegate disk write and JSON dump to a worker thread
            await asyncio.to_thread(_write_file_sync, data, owner)
        except Exception as exc:
            logger.debug("[session] Write error: %s", exc)


# ---------------------------------------------------------------------------
# Output folder
# ---------------------------------------------------------------------------


async def get_last_folder_async() -> str:
    """Returns the last used output folder, or an empty string."""
    data = await _load_async()
    return data.get("last_folder", "")


async def set_last_folder_async(folder: str) -> None:
    """Stores the last used output folder."""
    if not folder:
        return
    data = await _load_async()
    data["last_folder"] = folder
    await _save_async(data)


# ---------------------------------------------------------------------------
# URL history
# ---------------------------------------------------------------------------


async def get_url_history_async(*, owner: str = "") -> list[dict]:
    """Returns the URL history ordered from most recent to oldest.
    Each entry is: {"url": str, "label": str, "cover": str, "track_count": int,
                   "url_type": str, "artist": str, "at": int (unix timestamp)}.
    """
    data = await _load_async(owner)
    return data.get("url_history", [])


def _normalize_history_url(url: str) -> str:
    """Normalizes URLs saved in history (fast string-based operation, remains sync).
    - spotify:track:ID -> https://open.spotify.com/track/ID
    - open.spotify.com/... -> https://open.spotify.com/...
    - leaves http(s) unchanged.
    """
    if not url:
        return ""
    s = str(url).strip()
    try:
        if s.startswith("spotify:"):
            parts = s.split(":")
            if len(parts) >= 3:
                typ = parts[1]
                id_part = ":".join(parts[2:])
                return f"https://open.spotify.com/{typ}/{id_part}"
        if s.startswith(("http://", "https://")):
            return s
        if s.startswith(("open.spotify.com", "play.spotify.com")):
            return f"https://{s}"
        return s
    except Exception:
        return s


async def add_url_to_history_async(
    url: str,
    label: str = "",
    cover: str = "",
    track_count: int = 0,
    url_type: str = "",
    artist: str = "",
    owner: str = "",
) -> None:
    """Adds a URL to history (or moves it to the top if already present)."""
    if not url:
        return
    nurl = _normalize_history_url(url)
    data = await _load_async(owner)

    # Remove any occurrences of the same normalized URL. What the previous
    # entry knew and this one does not (its picture) is carried over, so a
    # later record without one never blanks the card.
    previous: dict = next(
        (h for h in data.get("url_history", []) if h.get("url") == nurl), {}
    )
    history = [h for h in data.get("url_history", []) if h.get("url") != nurl]
    history.insert(
        0,
        {
            "url": nurl,
            "label": label or previous.get("label") or nurl[:65],
            "cover": cover or previous.get("cover") or "",
            "track_count": track_count,
            "url_type": url_type,
            "artist": artist,
            "at": int(time.time()),
        },
    )

    data["url_history"] = history[:_MAX_HISTORY]
    await _save_async(data, owner)


async def clear_url_history_async(*, owner: str = "") -> None:
    """Clears the URL history completely."""
    data = await _load_async(owner)
    data["url_history"] = []
    await _save_async(data, owner)


async def remove_url_from_history_async(url: str, *, owner: str = "") -> None:
    """Removes a single URL from history."""
    if not url:
        return
    nurl = _normalize_history_url(url)
    data = await _load_async(owner)

    history = [h for h in data.get("url_history", []) if h.get("url") != nurl]
    data["url_history"] = history
    await _save_async(data, owner)
