"""staged_queue.py — things to download later, kept until you press Start.

The live download queue (the bottom bar, the Downloading list) only exists
while a batch runs, and a batch starts the moment Download is pressed. This
is the other kind: "Add to queue" on a track, album, playlist or discography
puts it here, with its tracks written down in full — the tracklist on screen
is replaced by the next fetch and gone after a restart — and nothing happens
until Start (one item) or Start all.

Stored as one small JSON file under the cache directory; the list is short
and read whole by the page, so a table would buy nothing.

One file for every account of `--web-multiuser`, so each item carries its
`owner`, "" being the single user. `owner=None` below means every item;
`unowned` adds the single user's to an account's (an admin's view of what was
queued before there were accounts).
"""

from __future__ import annotations

import json
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from .paths import cache_path

KINDS = ("track", "album", "playlist", "artist")
STATUSES = ("pending", "running", "done", "failed")
#: Items kept. Generous: this is a to-do list, not a log.
MAX_ITEMS = 500

_lock = threading.RLock()
#: Items this process is downloading now: recovery leaves them alone.
_running_here: set[str] = set()
#: The files already recovered by this process.
_recovered: set[Path] = set()


def _file() -> Path:
    return cache_path("staged-queue.json")


def _read() -> list[dict]:
    try:
        data = json.loads(_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    items = data.get("items") if isinstance(data, dict) else None
    return [i for i in items or [] if isinstance(i, dict) and i.get("id")]


def _write(items: list[dict]) -> None:
    path = _file()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({"items": items}, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def claim(item_id: str) -> None:
    with _lock:
        _running_here.add(item_id)


def release(item_id: str) -> None:
    with _lock:
        _running_here.discard(item_id)


def recover_at_startup() -> None:
    """recover_interrupted(), the first time this process asks."""
    with _lock:
        if _file() not in _recovered:
            _recovered.add(_file())
            recover_interrupted()


def recover_interrupted() -> None:
    """An item left "running" by a process that died goes back to pending.

    Not one with a job in a persisted queue (set_job): that job is restored
    and runs, and whoever follows it settles the item.
    """
    with _lock:
        items = _read()
        changed = False
        for item in items:
            if (
                item.get("status") == "running"
                and (not item.get("job_id") or item.get("job_in_memory"))
                and item["id"] not in _running_here
            ):
                item["status"] = "pending"
                _forget_job(item)
                changed = True
        if changed:
            _write(items)


def public(item: dict) -> dict:
    """The item without its full tracklist (the page needs the count only)."""
    hidden = ("tracks", "listing", "owner", "dropped")
    out = {k: v for k, v in item.items() if k not in hidden}
    out["preview"] = [str(t.get("title") or "") for t in (item.get("tracks") or [])[:3]]
    return out


def _visible(item: dict, owner: str | None, unowned: bool) -> bool:
    if owner is None:
        return True
    of = item.get("owner") or ""
    return of == owner or (unowned and not of)


def list_items(owner: str | None = None, *, unowned: bool = False) -> list[dict]:
    with _lock:
        return [i for i in _read() if _visible(i, owner, unowned)]


def get(
    item_id: str, owner: str | None = None, *, unowned: bool = False
) -> dict | None:
    with _lock:
        return next(
            (i for i in list_items(owner, unowned=unowned) if i["id"] == item_id), None
        )


def add(
    *,
    kind: str,
    title: str,
    tracks: list[dict],
    subtitle: str = "",
    cover: str = "",
    source_url: str = "",
    whole: bool = False,
    owner: str = "",
) -> dict:
    if not tracks:
        raise ValueError("Nothing to queue: no tracks given")
    kind = kind if kind in KINDS else ("track" if len(tracks) == 1 else "album")
    item: dict[str, Any] = {
        "id": uuid.uuid4().hex[:12],
        "kind": kind,
        "title": (title or "").strip() or str(tracks[0].get("title") or "Untitled"),
        "subtitle": (subtitle or "").strip(),
        "cover": cover or "",
        "source_url": source_url or "",
        # Everything at the link, not a pick from it: Start then downloads the
        # collection URL, which keeps the album's own order and numbering.
        "whole": bool(whole),
        "tracks": tracks,
        "track_count": len(tracks),
        "status": "pending",
        "added_at": time.time(),
        "started_at": 0.0,
        "finished_at": 0.0,
        "error": "",
        "owner": owner,
    }
    with _lock:
        items = _read()
        items.append(item)
        if len(items) > MAX_ITEMS:
            # Drop the oldest finished ones first; pending work is never lost.
            finished = [
                i
                for i in items
                if i.get("status") in ("done", "failed") and _visible(i, owner, False)
            ]
            for old in finished[: len(items) - MAX_ITEMS]:
                items.remove(old)
        _write(items)
    return item


def kind_for_url(url: str) -> str:
    """track / album / playlist / artist, as the GUI's detectUrlType() says."""
    u = (url or "").lower()
    if "spotify:track:" in u or "/track/" in u or "watch?v=" in u or "youtu.be/" in u:
        return "track"
    if "spotify:album:" in u or "/album/" in u or ("playlist" in u and "olak5uy_" in u):
        return "album"
    if "spotify:playlist:" in u or "/playlist/" in u or "list=" in u:
        return "playlist"
    if "spotify:artist:" in u or "/artist/" in u:
        return "artist"
    return ""


def download_target(item: dict) -> str | list[str]:
    """What the CLI-style downloader (the TUI's runner) is handed for an item.

    The collection URL when the whole thing was queued, otherwise one link
    per track — the same rule core/tracklist.download_target() applies.
    """
    from types import SimpleNamespace

    from .tracklist import track_url

    if item.get("target"):
        return item["target"]
    source = item.get("source_url") or ""
    if item.get("whole") and source:
        return source
    urls = []
    for raw in item.get("tracks") or []:
        url = track_url(
            SimpleNamespace(**raw) if isinstance(raw, dict) else raw, source
        )
        if url:
            urls.append(url)
    return urls or source


def set_target(item_id: str, target: str | list[str]) -> None:
    """Record the links a TUI pick resolved to (see download_target())."""
    with _lock:
        items = _read()
        for item in items:
            if item["id"] == item_id:
                item["target"] = target
                _write(items)
                return


def set_status(item_id: str, status: str, error: str = "") -> dict | None:
    if status not in STATUSES:
        raise ValueError(f"unknown status: {status}")
    with _lock:
        items = _read()
        for item in items:
            if item["id"] == item_id:
                item["status"] = status
                item["error"] = error
                # Kept once finished: the page matches the job's rows by it.
                if status == "pending":
                    _forget_job(item)
                now = time.time()
                if status == "running":
                    item["started_at"] = now
                elif status in ("done", "failed"):
                    item["finished_at"] = now
                _write(items)
                return item
    return None


def set_dropped(item_id: str, track_ids: set[str]) -> None:
    """The songs the user dropped from a finished item's download."""
    with _lock:
        items = _read()
        for item in items:
            if item["id"] == item_id:
                item["dropped"] = sorted(track_ids)
                _write(items)
                return


def keep_only(item_id: str, tracks: list[dict]) -> None:
    """A stopped item goes back to pending with the tracks it never got to.

    A whole playlist keeps its name and full listing (`listing`), so what is
    left still goes into its folder and playlist file.
    """
    with _lock:
        items = _read()
        for item in items:
            if item["id"] != item_id:
                continue
            if (
                item.get("kind") == "playlist"
                and item.get("whole")
                and len(tracks) < len(item["tracks"])
            ):
                item["playlist_name"] = item["title"]
                item["listing"] = item["tracks"]
            if len(tracks) < len(item["tracks"]):
                item["whole"] = False
            item["tracks"] = tracks
            item["track_count"] = len(tracks)
            item.pop("dropped", None)
            item["status"] = "pending"
            item["error"] = ""
            _forget_job(item)
            _write(items)
            return


def _forget_job(item: dict) -> None:
    item.pop("job_id", None)
    item.pop("job_in_memory", None)


def set_job(item_id: str, job_id: str, *, in_memory: bool = False) -> None:
    """Record which queued download is running an item. `in_memory`: the job
    ends with the process, so recovery takes the item back."""
    with _lock:
        items = _read()
        for item in items:
            if item["id"] == item_id:
                _forget_job(item)
                item["job_id"] = job_id
                if in_memory:
                    item["job_in_memory"] = True
                _write(items)
                return


def remove(
    item_ids: list[str], owner: str | None = None, *, unowned: bool = False
) -> int:
    wanted = set(item_ids or [])
    with _lock:
        items = _read()
        # A running item is mid-download: removing it would orphan the batch.
        kept = [
            i
            for i in items
            if i["id"] not in wanted
            or i.get("status") == "running"
            or not _visible(i, owner, unowned)
        ]
        _write(kept)
        return len(items) - len(kept)


def move_first(
    item_ids: list[str], owner: str | None = None, *, unowned: bool = False
) -> int:
    """The given pending items before the caller's other pending ones, only the
    caller's places changing hands. Returns how many items moved."""
    wanted = set(item_ids or [])
    with _lock:
        items = _read()
        places = [
            n
            for n, i in enumerate(items)
            if i.get("status") == "pending" and _visible(i, owner, unowned)
        ]
        ordered = sorted(
            (items[n] for n in places), key=lambda i: i["id"] not in wanted
        )
        moved = sum(items[n] is not i for n, i in zip(places, ordered, strict=True))
        if moved:
            for n, item in zip(places, ordered, strict=True):
                items[n] = item
            _write(items)
        return moved


#: What clear() drops, by scope.
CLEAR_SCOPES = {
    "all": ("pending", "done", "failed"),
    "finished": ("done", "failed"),
    "done": ("done",),
    "pending": ("pending",),
}


def clear(
    scope: str = "all", owner: str | None = None, *, unowned: bool = False
) -> int:
    """scope: a key of CLEAR_SCOPES; anything else is "all". A running item
    is never dropped."""
    drop = CLEAR_SCOPES.get(scope, CLEAR_SCOPES["all"])
    with _lock:
        items = _read()
        kept = [
            i
            for i in items
            if i.get("status") not in drop or not _visible(i, owner, unowned)
        ]
        _write(kept)
        return len(items) - len(kept)
