"""api_mixins/upkeep.py — the library upkeep summary and its check."""

from __future__ import annotations

import threading
import time
from typing import TYPE_CHECKING, Any

from ..core import db, upkeep
from ..core.owner_scope import owner_filter
from .dedup import last_cleanup

PROGRESS_INTERVAL_S = 0.25
MAX_PAGE = 500

_runs_lock = threading.Lock()
#: owner -> the latest check's cancel flag and thread.
_runs: dict[str, tuple[threading.Event, threading.Thread]] = {}


def duplicates_key(owner: str) -> str:
    """`meta` key of the redundant copies the last duplicate scan found."""
    return f"upkeep_duplicates:{owner}"


class UpkeepMixin:
    if TYPE_CHECKING:
        download_dir: str
        owner: str
        log: Any
        _push: Any

    def _upkeep_songs(self) -> list[upkeep.Song]:
        return upkeep.songs(
            owner_filter(
                self.owner, self.download_dir, getattr(self, "account_roots", None)
            )
        )

    def _duplicate_paths(self) -> set[str] | None:
        stored = db.loads(db.get_meta(duplicates_key(self.owner)), None)
        return set(stored) if isinstance(stored, list) else None

    def get_upkeep_summary(self) -> dict:
        try:
            listed = self._upkeep_songs()
            duplicates = self._duplicate_paths()
            counts = dict.fromkeys(upkeep.JOBS, 0)
            checked = good = 0
            for song in listed:
                found = upkeep.jobs_of(song, duplicates or set())
                for job in found:
                    counts[job] += 1
                checked += song.checked
                good += song.checked and not found
            stamp = db.get_meta(f"upkeep_checked:{self.owner}")
            return {
                "status": "ok",
                "last_cleanup": last_cleanup(self.owner),
                "total": len(listed),
                "checked": checked,
                "good": good,
                "last_checked": float(stamp) if stamp else None,
                "running": self.owner in _runs,
                "unreachable": int(
                    db.get_meta(f"upkeep_unreachable:{self.owner}") or 0
                ),
                "jobs": [
                    {
                        "id": job,
                        "count": (
                            None
                            if job == "duplicates" and duplicates is None
                            else counts[job]
                        ),
                    }
                    for job in upkeep.JOBS
                ],
            }
        except Exception as e:
            self.log(f"[upkeep] could not read the library: {e}", "error")
            return {"status": "error", "error": str(e)}

    def get_upkeep_files(self, job: str, offset: int = 0, limit: int = 100) -> dict:
        from ..core import personal_home

        if job not in upkeep.JOBS:
            return {"status": "error", "error": f"Unknown job: {job}"}
        try:
            start = max(0, int(offset))
            size = max(1, min(MAX_PAGE, int(limit)))
            duplicates = self._duplicate_paths() or set()
            found = [
                s for s in self._upkeep_songs() if job in upkeep.jobs_of(s, duplicates)
            ]
            return {
                "status": "ok",
                "job": job,
                "total": len(found),
                "offset": start,
                "files": [
                    personal_home.song(s.row) for s in found[start : start + size]
                ],
            }
        except Exception as e:
            self.log(f"[upkeep] could not list {job}: {e}", "error")
            return {"status": "error", "error": str(e)}

    def search_library_lyrics(self, query: str) -> dict:
        """Songs whose lyrics hold the words of `query`, from what the upkeep
        check read; `unread` of `total` songs it has not read yet."""
        try:
            found, unread, total = upkeep.search_lyrics(
                str(query or "")[:200],
                owner_filter(
                    self.owner, self.download_dir, getattr(self, "account_roots", None)
                ),
            )
        except Exception as e:
            self.log(f"[upkeep] could not search the lyrics: {e}", "error")
            return {"status": "error", "error": str(e)}
        return {
            "status": "ok",
            "matches": [{"path": path, "line": line} for path, line in found],
            "unread": unread,
            "total": total,
        }

    def start_upkeep_check(self) -> dict:
        with _runs_lock:
            previous = _runs.get(self.owner)
            if previous is not None and not previous[0].is_set():
                return {"status": "ok", "started": False}
            # A cancelled run still finishing its file: start after it.
            cancel = threading.Event()
            thread = threading.Thread(
                target=self._upkeep_check_thread,
                args=(cancel, previous[1] if previous else None),
                daemon=True,
            )
            _runs[self.owner] = (cancel, thread)
            thread.start()
        return {"status": "ok", "started": True}

    def cancel_upkeep_check(self) -> dict:
        with _runs_lock:
            run = _runs.get(self.owner)
        if run is not None:
            run[0].set()
        return {"status": "ok", "cancelled": run is not None}

    def _upkeep_check_thread(
        self, cancel: threading.Event, previous: threading.Thread | None
    ) -> None:
        if previous is not None:
            previous.join()
        state: dict[str, Any] = {"done": 0, "total": 0}
        last_push = 0.0

        def progress(done: int, total: int) -> None:
            nonlocal last_push
            state.update(done=done, total=total)
            now = time.monotonic()
            if now - last_push >= PROGRESS_INTERVAL_S:
                last_push = now
                self._push("app_upkeep_progress", {**state, "running": True})

        error = ""
        unreachable = 0
        try:
            reached, unreachable = upkeep.check(
                owner_filter(
                    self.owner, self.download_dir, getattr(self, "account_roots", None)
                ),
                cancel.is_set,
                progress,
            )
            if unreachable:
                error = f"{unreachable} file(s) could not be read."
            if not cancel.is_set():
                db.set_meta(f"upkeep_unreachable:{self.owner}", str(unreachable))
                if reached or not unreachable:
                    db.set_meta(f"upkeep_checked:{self.owner}", str(time.time()))
        except Exception as e:
            error = str(e)
            self.log(f"[upkeep] check failed: {e}", "error")
        finally:
            with _runs_lock:
                latest = _runs.get(self.owner, (None,))[0] is cancel
                if latest:
                    del _runs[self.owner]
        if latest:
            self._push(
                "app_upkeep_progress",
                {
                    **state,
                    "running": False,
                    "cancelled": cancel.is_set(),
                    "error": error,
                    "unreachable": unreachable,
                },
            )
