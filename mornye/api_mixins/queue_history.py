"""api_mixins/queue_history.py — the Queue and History pages.

Queue: the staged queue (core/staged_queue.py), and pause, order and dropped
tracks for downloads already in the download queue (core/job_queue.py).
The staged queue: "Add to queue" writes the
selected tracks down in full; Start / Start all hands each item to the same
self-contained download job a retry or a --web download uses
(`run_download_job`), one item after another, so two staged albums never
race each other for the providers.

History: two lists that already existed, made browsable — what was
downloaded (core/download_log.py) and what was opened (the URL history the
Home page's "Recent fetches" shows).
"""

from __future__ import annotations

import threading
from typing import TYPE_CHECKING, Any


def _staged_whole(item: dict) -> bool:
    """Whether the item is everything at its link. One stored without saying
    so is, when its tracks are a whole album by their own count."""
    if item.get("whole") is not None:
        return bool(item["whole"])
    tracks = item.get("tracks") or []
    places = {(t.get("disc_number"), t.get("track_number")) for t in tracks}
    return (
        item.get("kind") == "album"
        and len(places) == len(tracks)
        and all(t.get("total_tracks") == len(tracks) for t in tracks)
    )


class QueueHistoryMixin:
    if TYPE_CHECKING:
        current_tracks: Any
        _tracklists: Any
        current_url: Any
        _download_queue: Any
        _submit_download_job: Any
        _follow_download_jobs: Any
        run_download_job: Any
        log: Any
        _push: Any

    _staged_runner: threading.Thread | None = None
    _staged_active = False
    _staged_following = False
    #: The desktop window's queue ends with the process (app.py).
    _download_queue_in_memory = False
    # One for all accounts, as the staged list's file is.
    _staged_lock = threading.RLock()

    # ── internals ──────────────────────────────────────────────────────

    def _owner(self) -> str:
        return getattr(self, "owner", "") or ""

    def _staged_scope(self) -> dict[str, Any]:
        """Which staged items are this caller's (core/staged_queue.py)."""
        from ..core.web_users import is_admin

        owner = self._owner()
        return {"owner": owner, "unowned": bool(owner) and is_admin(owner)}

    def _staged_items(self) -> list[dict]:
        from ..core import staged_queue

        return staged_queue.list_items(**self._staged_scope())

    def _staged_changed(self) -> None:
        try:
            self._push("app_staged_queue_changed", self.get_staged_queue())
        except Exception:
            pass

    # ── Queue ──────────────────────────────────────────────────────────

    def get_staged_queue(self) -> dict:
        from ..core import staged_queue

        self._follow_staged_jobs()
        self._settle_staged_jobs()
        items = [staged_queue.public(i) for i in self._staged_items()]
        queue = getattr(self, "_download_queue", None)
        get = getattr(queue, "get", None)
        if callable(get):
            for item in items:
                if item.get("status") == "running":
                    # Submitted, but the job may still be behind another.
                    job = get(item.get("job_id") or "")
                    item["waiting"] = job is None or job.status.value in (
                        "queued",
                        "paused",
                    )
        counts = {k: 0 for k in staged_queue.KINDS}
        for item in items:
            counts[item["kind"]] = counts.get(item["kind"], 0) + 1
        running = self._staged_runner is not None and self._staged_runner.is_alive()
        return {"items": items, "counts": counts, "running": running}

    # An item handed to the persisted queue (--web) stays "running" until
    # that job ends. The job outlives a restart, and so does its id on the item.

    def _follow_staged_jobs(self) -> None:
        listen = getattr(
            getattr(self, "_download_queue", None), "add_change_listener", None
        )
        if callable(listen) and not self._staged_following:
            self._staged_following = True
            listen(self._on_staged_job)

    def _on_staged_job(self, _owner: str) -> None:
        # A job started or ended: an item may have, or stopped waiting.
        if self._settle_staged_jobs() or any(
            i.get("status") == "running" and i.get("job_id")
            for i in self._staged_items()
        ):
            self._staged_changed()

    def _settle_staged_jobs(self) -> bool:
        """Give each running item its job's outcome. True if one changed."""
        from ..core import staged_queue

        queue = getattr(self, "_download_queue", None)
        get = getattr(queue, "get", None)
        changed = False
        with self._staged_lock:
            for item in self._staged_items():
                job_id = item.get("job_id")
                if item.get("status") != "running" or not job_id:
                    continue
                job = get(job_id) if callable(get) else None
                status, error = "pending", ""
                dropped = set(job.payload.get("_dropped") or ()) if job else set()
                if job is not None:
                    state = job.status.value
                    if state in ("queued", "running", "paused"):
                        continue
                    error = str(job.error or "")
                    total = (item.get("track_count") or 0) - len(dropped)
                    if state == "done":
                        status = "done"
                        if total and job.failed >= total:
                            status, error = "failed", "No track could be downloaded."
                    elif state != "cancelled" and error != "Cancelled before starting.":
                        # Stopped before it began: still waiting to be started.
                        status = "failed"
                if dropped:
                    # Dropped tracks do not come back with the item.
                    left = [
                        t
                        for t in item.get("tracks") or []
                        if str(t.get("id") or t.get("external_url")) not in dropped
                    ]
                    if not left:
                        staged_queue.set_status(item["id"], "pending")
                        staged_queue.remove([item["id"]])
                        changed = True
                        continue
                    if status == "pending":
                        staged_queue.keep_only(item["id"], left)
                    else:
                        # Finished items stay as they are; a retry leaves
                        # these out (retry_staged_items).
                        staged_queue.set_dropped(item["id"], dropped)
                staged_queue.set_status(
                    item["id"], status, error if status == "failed" else ""
                )
                title = item.get("title")
                if status == "done":
                    self.log(f"Queue: finished '{title}'.", "ok")
                elif status == "failed":
                    self.log(f"Queue: '{title}' failed: {error}", "error")
                changed = True
        return changed

    def _keep_unstarted(self, payload: dict, results: dict) -> None:
        """After a Stop or "Finish current": the item waits to be started
        again, with only the tracks it never got to."""
        from ..core import staged_queue

        left = [
            t
            for t in payload.get("tracks") or []
            if str(t.get("id") or t.get("external_url")) not in results
        ]
        if left:
            staged_queue.keep_only(str(payload["staged_id"]), left)
            self._staged_changed()

    def add_to_staged_queue(
        self, selected_indices, info: dict | None = None, list_id=None
    ) -> dict:
        """Write the selected tracks of a tracklist down for later: the one
        `list_id` names, as in download_tracks, or else the current one.

        `info` carries what the page knows and the tracklist does not: the
        kind (track/album/playlist/artist), the title and subtitle shown on
        the card, and the cover.
        """
        from ..core import staged_queue

        info = dict(info or {})
        listed = self.current_tracks
        source_url = str(info.get("source_url") or self.current_url or "")
        if list_id is not None:
            try:
                context = self._tracklists.get(int(list_id))
            except (TypeError, ValueError, OverflowError):
                context = None
            if context is None:
                return {
                    "ok": False,
                    "error": "That list is no longer loaded: open it again.",
                }
            # The list's own link, not whatever the page's field still says.
            listed, source_url = context[0], context[1]
        from ..app import _covers_whole_list

        try:
            indices = [int(i) for i in selected_indices or []]
            if len(set(indices)) != len(indices) or any(i < 0 for i in indices):
                raise IndexError("not positions in the list")
            tracks = [listed[i].model_dump(mode="json") for i in indices]
        except (AttributeError, IndexError, TypeError, ValueError):
            return {
                "ok": False,
                "error": "Those tracks are no longer loaded; fetch the link again.",
            }
        if not tracks:
            return {"ok": False, "error": "Select at least one track to queue."}
        try:
            item = staged_queue.add(
                kind=str(info.get("kind") or ""),
                title=str(info.get("title") or ""),
                subtitle=str(info.get("subtitle") or ""),
                cover=str(info.get("cover") or ""),
                source_url=source_url,
                tracks=tracks,
                whole=_covers_whole_list(indices, listed),
                owner=self._owner(),
            )
        except ValueError as e:
            return {"ok": False, "error": str(e)}
        self._staged_changed()
        return {"ok": True, "item": staged_queue.public(item)}

    def remove_staged_items(self, ids) -> dict:
        from ..core import staged_queue

        removed = staged_queue.remove(
            [str(i) for i in ids or []], **self._staged_scope()
        )
        self._staged_changed()
        return {"ok": True, "removed": removed}

    def clear_staged_queue(self, scope: str = "all") -> dict:
        from ..core import staged_queue

        removed = staged_queue.clear(str(scope), **self._staged_scope())
        self._staged_changed()
        return {"ok": True, "removed": removed}

    def retry_staged_items(self, ids) -> dict:
        """Failed or finished items back to pending, so Start picks them up."""
        from ..core import staged_queue

        for item_id in ids or []:
            item = staged_queue.get(str(item_id), **self._staged_scope())
            if not item or item.get("status") not in ("failed", "done"):
                continue
            dropped = set(item.get("dropped") or ())
            if dropped:
                left = [
                    t
                    for t in item.get("tracks") or []
                    if str(t.get("id") or t.get("external_url")) not in dropped
                ]
                staged_queue.keep_only(item["id"], left)
            else:
                staged_queue.set_status(item["id"], "pending")
        self._staged_changed()
        return {"ok": True}

    def start_staged_items(self, ids=None, config: dict | None = None) -> dict:
        """Start the given pending items (all pending ones when `ids` is empty).

        One runner thread works through them in order; pressing Start again
        while it runs only adds to what it will pick up next.
        """
        wanted = {str(i) for i in ids or []}
        pending = [
            i
            for i in self._staged_items()
            if i.get("status") == "pending" and (not wanted or i["id"] in wanted)
        ]
        if not pending:
            return {"ok": False, "error": "Nothing waiting to start."}
        with self._staged_lock:
            if not self._staged_active:
                self._staged_all = False
                self._staged_wanted: set[str] = set()
                self._staged_taken: set[str] = set()
            self._staged_config = dict(config or {})
            self._staged_generation = getattr(self, "_stop_generation", 0)
            self._staged_all = self._staged_all or not wanted
            self._staged_wanted |= wanted
            # Asked for again: a retried item runs again.
            self._staged_taken -= {i["id"] for i in pending}
            if not self._staged_active:
                self._staged_active = True
                self._staged_runner = threading.Thread(
                    target=self._run_staged, daemon=True
                )
                self._staged_runner.start()
        return {"ok": True, "started": len(pending)}

    def _next_staged(self) -> dict | None:
        """The next item Start asked for, or None, which ends the runner."""
        from ..core import staged_queue

        with self._staged_lock:
            item = None
            # "Stop all" stops the run too: the rest stay waiting.
            if getattr(self, "_stop_generation", 0) == self._staged_generation:
                item = next(
                    (
                        i
                        for i in self._staged_items()
                        if i.get("status") == "pending"
                        and (
                            i["id"] in self._staged_wanted
                            or (self._staged_all and i["id"] not in self._staged_taken)
                        )
                    ),
                    None,
                )
            if item is None:
                self._staged_active = False
                return None
            self._staged_wanted.discard(item["id"])
            self._staged_taken.add(item["id"])
            staged_queue.claim(item["id"])
            staged_queue.set_status(item["id"], "running")
            return item

    def _run_staged(self) -> None:
        from ..core import staged_queue

        try:
            while (item := self._next_staged()) is not None:
                self._staged_changed()
                try:
                    self._run_staged_item(item)
                finally:
                    staged_queue.release(item["id"])
                self._staged_changed()
        except BaseException:
            self._staged_active = False
            raise
        self._staged_changed()

    def _run_staged_item(self, item: dict) -> None:
        from ..core import staged_queue

        tracks = item.get("tracks") or []
        payload = {
            "indices": list(range(len(tracks))),
            "tracks": tracks,
            "source_url": item.get("source_url") or "",
            "whole": _staged_whole(item),
            "config": dict(self._staged_config),
            # Not this page's session: the live Downloading list is keyed
            # by the tracklist on screen, and these tracks are not on it.
            # It finishes as a background download instead.
            "session": "",
            "staged_id": item["id"],
        }
        if item.get("listing"):
            payload["playlist_name"] = item.get("playlist_name") or ""
            payload["playlist_tracks"] = item["listing"]
        try:
            if self._download_queue is not None:
                self._follow_staged_jobs()
                self._submit_download_job(payload)
                list_for = getattr(self._download_queue, "list_for", None)
                if callable(list_for):
                    jobs = [
                        j
                        for j in list_for(self._owner())
                        if j.payload.get("staged_id") == item["id"]
                    ]
                    if not jobs:
                        msg = "The download queue did not take it; see the log."
                        raise RuntimeError(msg)
                    staged_queue.set_job(
                        item["id"],
                        jobs[-1].id,
                        in_memory=self._download_queue_in_memory,
                    )
                    self._settle_staged_jobs()
                    return
            else:
                self.run_download_job(payload)
            if (staged_queue.get(item["id"]) or {}).get("status") != "running":
                return  # stopped: run_download_job put it back
            staged_queue.set_status(item["id"], "done")
            self.log(f"Queue: finished '{item.get('title')}'.", "ok")
        except Exception as e:  # one bad item must not stop the rest
            if (staged_queue.get(item["id"]) or {}).get("status") != "running":
                return
            staged_queue.set_status(item["id"], "failed", str(e))
            self.log(f"Queue: '{item.get('title')}' failed: {e}", "error")

    # ── Downloads already in the download queue ────────────────────────

    def pause_downloads(self) -> dict:
        """Nothing more of this account's downloads starts; the tracks in
        flight finish."""
        return self._all_downloads("pause_all")

    def resume_downloads(self) -> dict:
        return self._all_downloads("resume_all")

    def _all_downloads(self, action: str) -> dict:
        act = getattr(getattr(self, "_download_queue", None), action, None)
        if not callable(act):
            return {"ok": True, "changed": 0}
        self._follow_download_jobs()
        return {"ok": True, "changed": act(self._owner())}

    def move_downloads_first(self, job_ids=None, staged_ids=None) -> dict:
        """The given waiting jobs and pending staged items go ahead of this
        account's other ones, keeping their order among themselves."""
        from ..core import staged_queue

        changed = staged_queue.move_first(
            [str(i) for i in staged_ids or []], **self._staged_scope()
        )
        if changed:
            self._staged_changed()
        move = getattr(getattr(self, "_download_queue", None), "move_first", None)
        if callable(move):
            self._follow_download_jobs()
            changed += move(self._owner(), {str(i) for i in job_ids or []})
        return {"ok": True, "changed": changed}

    def drop_download_tracks(self, items, drop: bool = True) -> dict:
        """Takes single songs out of downloads already sent, or puts them back.

        `items` are `{"batch", "job", "id"}`; `job` or else `batch` names the
        download, `id` the track (metadata id or external URL). Each one comes
        back in `changed`, or in `late` when it has already started (or, with
        `drop=False`, its turn has gone by) or its download is over.
        """
        queue: Any = getattr(self, "_download_queue", None)
        items = [i for i in items or [] if isinstance(i, dict)]
        if not callable(getattr(queue, "drop_tracks", None)):
            return {"ok": True, "changed": [], "late": items}
        self._follow_download_jobs()
        self._follow_staged_jobs()
        # Looked up once: there can be thousands of items.
        ids: set[str] = set()
        by_batch: dict[tuple[str, str], str] = {}
        for job in queue.list_for(self._owner()):
            ids.add(job.id)
            batch = str((job.payload.get("config") or {}).get("batch_id") or "")
            if batch:
                for t in job.payload.get("tracks") or []:
                    key = str(t.get("id") or t.get("external_url"))
                    by_batch.setdefault((batch, key), job.id)

        def job_of(item: dict) -> str:
            if str(item.get("job")) in ids:
                return str(item["job"])
            key = (str(item.get("batch") or ""), str(item.get("id") or ""))
            return by_batch.get(key, "")

        wanted: dict[str, set[str]] = {}
        owners = [job_of(item) for item in items]
        for job_id, item in zip(owners, items, strict=True):
            wanted.setdefault(job_id, set()).add(str(item.get("id") or ""))
        done = {
            job_id: queue.drop_tracks(job_id, self._owner(), ids, drop is not False)
            for job_id, ids in wanted.items()
        }
        result: dict[str, Any] = {"ok": True, "changed": [], "late": []}
        for job_id, item in zip(owners, items, strict=True):
            ok = str(item.get("id") or "") in done[job_id]
            result["changed" if ok else "late"].append(item)
        return result

    # ── History ────────────────────────────────────────────────────────

    def get_download_history(
        self, query: str = "", sort: str = "newest", limit: int = 500
    ) -> dict:
        from ..core import download_log

        records = download_log.search(
            query, sort=sort, limit=limit, owner=self._owner()
        )
        return {
            "items": [r.to_dict() for r in records],
            "totals": download_log.totals(owner=self._owner()),
        }

    def remove_download_history(self, ids) -> dict:
        from ..core import download_log

        return {
            "ok": True,
            "removed": download_log.delete(list(ids or []), owner=self._owner()),
        }

    def clear_download_history(self) -> dict:
        from ..core import download_log

        return {"ok": True, "removed": download_log.clear(owner=self._owner())}

    def clear_fetch_history(self) -> dict:
        from ..core.loop_runner import run_sync
        from ..core.session_memory import clear_url_history_async

        try:
            run_sync(clear_url_history_async(owner=self._owner()))
            return {"ok": True}
        except Exception as e:
            return {"ok": False, "error": str(e)}
