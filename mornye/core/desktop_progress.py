"""The download run's progress, for the app's icon (see desktop_icon.py).

A run lasts while the queue has a job waiting, running or paused. The queue
alone knows the whole of it: DownloadManager is emptied at every batch, and
only says how far the songs downloading now have got.

One daemon thread does everything, the calls to the platform adapter
included, so that nothing here can delay a download: the queue's listener
only sets an event.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from typing import Any, Protocol

from .job_queue import Job, JobStatus, track_names

logger = logging.getLogger(__name__)

#: Seconds between two samples while a run goes on.
INTERVAL_S = 0.5
#: A run left paused this long is no longer something going on.
PAUSED_FOR_S = 60.0

#: (state, percent); state is "none", "running", "paused" or "failing".
Progress = tuple[str, int]
NO_PROGRESS: Progress = ("none", 0)

_UNFINISHED = (JobStatus.QUEUED, JobStatus.RUNNING, JobStatus.PAUSED)


class Adapter(Protocol):
    """A platform's icon. All three are called on the tracker's thread."""

    def open(self) -> None: ...

    def show(self, state: str, percent: int) -> bool:
        """False when it could not be shown yet, to be tried again."""
        ...

    def close(self) -> None: ...


def _size(job: Job) -> int:
    return len(set(track_names(job.payload.get("tracks") or []).values()))


def run_progress(
    jobs: Sequence[Job], active: Mapping[str, Sequence[float]]
) -> Progress:
    """Where a run made of `jobs` stands.

    `active` is, per job id, how far each song downloading now has got (0 to 1,
    0 when its size is unknown). Dropped and skipped songs count as done, and
    so does everything in a job that has ended.
    """
    if not any(job.status in _UNFINISHED for job in jobs):
        return NO_PROGRESS
    total = 0
    done = 0.0
    any_ok = any_failed = False
    for job in jobs:
        size = _size(job)
        total += size
        finished = job.payload.get("_finished") or {}
        outcomes = set(finished.values())
        any_ok = any_ok or bool(
            job.completed or job.skipped or outcomes & {"completed", "skipped"}
        )
        # A job that ran and ended by exception, with or without track results.
        # One cancelled before it started is FAILED too, but never started.
        crashed = job.status is JobStatus.FAILED and job.started_at is not None
        # The songs a Stop or Cancel cut off are reported as failed.
        stopped = (
            job.status is JobStatus.CANCELLED
            or job.payload.get("_stopped")
            or job.payload.get("_asked") == "cancel"
        )
        if not stopped and (crashed or job.failed or "failed" in outcomes):
            any_failed = True
        if job.status not in _UNFINISHED:
            done += size
            continue
        dropped = set(job.payload.get("_dropped") or ())
        # Both, because neither is enough: a resumed job counts from zero
        # again, and a link may return songs the job does not list.
        over = max(
            len(set(finished) | dropped),
            job.completed + job.failed + job.skipped + len(dropped - set(finished)),
        )
        if job.status is JobStatus.RUNNING:
            done += min(size, over + sum(active.get(job.id, ())))
        else:
            done += min(size, over)
    percent = min(99, int(done * 100 / total)) if total else 0
    if all(job.status not in (JobStatus.QUEUED, JobStatus.RUNNING) for job in jobs):
        return ("paused", percent)
    return ("failing" if any_failed and not any_ok else "running", percent)


def active_fractions(owner: str) -> dict[str, list[float]]:
    """How far the songs downloading now have got, by job."""
    from .progress import DownloadManager

    found: dict[str, list[float]] = {}
    for item in DownloadManager().get_stats_sync(owner)["downloads"]:
        if item["status"] != "downloading":
            continue
        size = item["total_size"]
        part = min(1.0, max(0.0, item["progress"] / size)) if size > 0 else 0.0
        found.setdefault(item["job"], []).append(part)
    return found


class ProgressTracker:
    """Follows `queue` and tells `adapter` when the value changes."""

    def __init__(
        self,
        queue: Any,
        adapter: Adapter,
        *,
        owner: str = "",
        fractions: Callable[[str], Mapping[str, Sequence[float]]] = active_fractions,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._queue = queue
        self._adapter: Adapter | None = adapter
        self._owner = owner
        self._fractions = fractions
        self._clock = clock
        self._shown = NO_PROGRESS
        self._run: set[str] = set()
        # Paused jobs that no longer show: not part of a run until resumed.
        self._left_out: set[str] = set()
        self._total = 0
        self._percent = 0
        self._paused_since: float | None = None
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._done = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        self._remove_listener = self._queue.add_change_listener(
            lambda _owner: self._wake.set()
        )
        self._thread = threading.Thread(
            target=self._loop, name="desktop-progress", daemon=True
        )
        self._thread.start()

    def close(self, timeout: float = 0.5) -> None:
        """Clears the icon and ends the thread, waiting `timeout` at most."""
        self._stop.set()
        self._wake.set()
        if self._thread is not None:
            self._done.wait(timeout)

    def step(self) -> float | None:
        """One sample. Returns how long to sleep, None until the queue changes."""
        jobs = self._queue.list_for(self._owner)
        paused = {job.id for job in jobs if job.status is JobStatus.PAUSED}
        self._left_out &= paused
        unfinished = {job.id for job in jobs if job.status in _UNFINISHED}
        unfinished -= self._left_out
        if not unfinished:
            self._end_run()
            return None
        self._run |= unfinished
        self._run -= self._left_out
        run = [job for job in jobs if job.id in self._run]
        running = any(job.status is JobStatus.RUNNING for job in run)
        state, percent = run_progress(
            run, self._fractions(self._owner) if running else {}
        )
        # Only songs added to the run may take the bar back: not a download
        # starting over with another provider.
        total = sum(_size(job) for job in run)
        if total <= self._total:
            percent = max(percent, self._percent)
        self._total, self._percent = total, percent
        if state != "paused":
            self._paused_since = None
        else:
            if self._paused_since is None and self._shown != NO_PROGRESS:
                self._paused_since = self._clock()
            # Paused all along (never a bar), or for too long.
            if (
                self._paused_since is None
                or self._clock() - self._paused_since >= PAUSED_FOR_S
            ):
                self._left_out |= paused
                self._end_run()
                return None
        self._show((state, percent))
        return INTERVAL_S

    def _end_run(self) -> None:
        self._run.clear()
        self._total = self._percent = 0
        self._paused_since = None
        self._show(NO_PROGRESS)

    def _show(self, progress: Progress) -> None:
        if self._adapter is None or progress == self._shown:
            return
        try:
            if self._adapter.show(*progress):
                self._shown = progress
        except Exception:
            # Quitting, the window may already be gone.
            logger.log(
                logging.DEBUG if self._stop.is_set() else logging.WARNING,
                "Could not show the download progress on the app icon; turned off",
                exc_info=True,
            )
            self._adapter = None

    def _loop(self) -> None:
        adapter = self._adapter
        try:
            if adapter is None:
                return
            try:
                adapter.open()
            except Exception:
                logger.debug("No download progress on the app icon", exc_info=True)
                return
            while self._adapter is not None:
                self._wake.clear()
                if self._stop.is_set():
                    break
                try:
                    wait = self.step()
                except Exception:
                    logger.debug("Could not read the progress", exc_info=True)
                    wait = INTERVAL_S
                if self._adapter is not None:
                    self._wake.wait(wait)
            self._show(NO_PROGRESS)
        finally:
            try:
                if adapter is not None:
                    adapter.close()
            except Exception:
                logger.debug("Could not close the icon adapter", exc_info=True)
            self._remove_listener()
            self._done.set()
