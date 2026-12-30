"""api_mixins/bulk_lyrics.py — lyrics looked up and written for many songs.

Each file is written as the tag editor writes it (core/tag_editor.py) and
recorded in the edit history, so every change can be undone on its own.

The bulk tag editor (api_mixins/bulk_tags.py) runs through the same
functions: an account has one run at a time, of either kind, and the end of
the process waits for the file either is writing.
"""

from __future__ import annotations

import concurrent.futures.thread  # noqa: F401  (see stop_all's registration)
import atexit
import logging
import os
import sys
import threading
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ..core import cue_play, db, edit_history, network_library, player_library, upkeep
from ..core.loop_runner import run_sync
from ..core.tag_lock import file_lock

logger = logging.getLogger(__name__)

#: Songs looked up at once.
CONCURRENCY = 3
#: Songs one run writes: well inside edit_history.MAX_ENTRIES, so that every
#: change of a run can be undone. Songs skipped or not found do not count.
MAX_WRITTEN = 500
_EVENT = "app_bulk_lyrics_progress"

_runs_lock = threading.Lock()
#: owner -> the latest run's cancel flag, thread and kind.
_runs: dict[str, tuple[threading.Event, threading.Thread, str]] = {}
#: What a run of each kind says to one of the other.
_BUSY = {"lyrics": "Lyrics are being looked up.", "tags": "Tags are being edited."}
#: Files being written now; the process does not end while there are any.
_writing = 0
_idle = threading.Condition()
#: The longest a write in progress holds up the end of the process: one to a
#: share that stopped answering may never end.
STOP_WAIT_S = 30.0
#: Set by stop_all: when it gives up waiting. No run starts once it is set.
_deadline: float | None = None


def stop_all() -> bool:
    """Cancels every run and waits for the files being written; False if one
    is still being written after STOP_WAIT_S. The workers are daemon threads,
    so nothing else holds up the end of the process."""
    global _deadline
    with _runs_lock:
        if _deadline is None:
            _deadline = time.monotonic() + STOP_WAIT_S
        for run in _runs.values():
            run[0].set()
    while True:
        try:
            with _idle:
                return _idle.wait_for(
                    lambda: not _writing, max(0.0, _deadline - time.monotonic())
                )
        except KeyboardInterrupt:  # a second Ctrl+C must not cut a write
            continue


def start_run(owner: str, kind: str, target: Any, job: Any) -> dict:
    """Runs `target(job, cancel, previous)` on a thread as `owner`'s run."""
    with _runs_lock:
        if _deadline is not None:
            return {"status": "error", "error": "Mornye is closing."}
        previous = _runs.get(owner)
        if previous is not None and not previous[0].is_set():
            if previous[2] == kind:
                return {"status": "ok", "started": False}
            error = f"{_BUSY[previous[2]]} Wait for it to finish, or cancel it."
            return {"status": "error", "error": error}
        cancel = threading.Event()
        thread = threading.Thread(
            target=target,
            args=(job, cancel, previous[1] if previous else None),
            daemon=True,
        )
        _runs[owner] = (cancel, thread, kind)
        thread.start()
    return {"status": "ok", "started": True}


def cancel_run(owner: str, kind: str) -> dict:
    with _runs_lock:
        run = _runs.get(owner)
    found = run is not None and run[2] == kind
    if run is not None and found:
        run[0].set()
    return {"status": "ok", "cancelled": found}


def finish_run(owner: str, cancel: threading.Event) -> str:
    """Forgets the run of `cancel`. If a later one replaced it, returns its
    kind."""
    with _runs_lock:
        run = _runs.get(owner)
        if run is None or run[0] is not cancel:
            return run[2] if run else ""
        del _runs[owner]
    return ""


def begin_write(
    cancel: threading.Event, places: threading.Semaphore | None = None
) -> bool:
    """Counts a file about to be written; False once cancelled, or when
    `places` has none left. Each True needs one `end_write`."""
    global _writing
    with _idle:
        if cancel.is_set() or (places and not places.acquire(blocking=False)):
            return False
        _writing += 1
    return True


def end_write() -> None:
    global _writing
    with _idle:
        _writing -= 1
        _idle.notify_all()


def _stop_at_exit() -> None:
    if stop_all():
        return
    # The stuck write runs on an executor thread, which the interpreter would
    # wait for without end: run the exit handlers here and leave.
    logger.warning("[lyrics] a file is still being written; closing anyway")
    atexit._run_exitfuncs()
    for stream in (sys.stdout, sys.stderr):
        if stream is not None:
            stream.flush()
    os._exit(0)


# Not atexit: that runs after the executors a write uses (asyncio.to_thread)
# have shut down. These run before, last registered first, hence the import
# of concurrent.futures.thread above.
threading._register_atexit(_stop_at_exit)  # type: ignore[attr-defined]


def _has_lyrics(path: str, tags: dict[str, Any]) -> bool:
    """In the file (`tags` as edit_history.capture read it) or beside it."""
    from ..core.lyric_tags import sidecar_lyrics

    return bool(tags["lyrics"].strip() or sidecar_lyrics(path).strip())


class BulkLyricsMixin:
    if TYPE_CHECKING:
        owner: str
        log: Any
        _push: Any
        _is_approved_path: Any
        load_settings: Any

    def start_find_lyrics(self, paths: list) -> dict:
        """Looks up and embeds lyrics for the songs of `paths` that have
        none. Progress and the summary are pushed to the page."""
        if not isinstance(paths, list) or not paths:
            return {"status": "error", "error": "No songs to look up."}
        wanted = list(dict.fromkeys(str(p) for p in paths if p))
        return start_run(self.owner, "lyrics", self._find_lyrics_thread, wanted)

    def cancel_find_lyrics(self) -> dict:
        return cancel_run(self.owner, "lyrics")

    def _find_lyrics_thread(
        self,
        paths: list[str],
        cancel: threading.Event,
        previous: threading.Thread | None,
    ) -> None:
        if previous is not None:
            previous.join()
        counts = dict.fromkeys(
            ("found", "not_found", "unavailable", "skipped", "failed"), 0
        )
        # One taken for each file written, and given back if it was not.
        places = threading.Semaphore(MAX_WRITTEN)
        lock = threading.Lock()
        done = 0

        def state(running: bool) -> dict:
            return {
                **counts,
                "done": done,
                "total": len(paths),
                "left": 0 if running else len(paths) - done,
                "running": running,
                "cancelled": cancel.is_set(),
            }

        def one(path: str) -> None:
            nonlocal done
            try:
                outcome = self._find_lyrics_for(path, cancel, places)
            except Exception as e:
                outcome = "failed"
                self.log(f"[lyrics] {Path(path).name}: {e}", "warn")
            finally:
                db.close_thread_connection()
            with lock:
                if outcome:
                    done += 1
                    counts[outcome] += 1
                self._push(_EVENT, state(True))

        try:
            self._push(_EVENT, state(True))
            settings = self.load_settings() or {}
            self._bulk_lyrics_settings = settings
            todo = iter(paths)

            def work() -> None:
                while not cancel.is_set() and counts["found"] < MAX_WRITTEN:
                    with lock:
                        path = next(todo, None)
                    if path is None:
                        return
                    one(path)

            workers = [
                threading.Thread(target=work, name="bulk-lyrics", daemon=True)
                for _ in range(CONCURRENCY)
            ]
            for worker in workers:
                worker.start()
            for worker in workers:
                worker.join()
        except Exception as e:
            self.log(f"[lyrics] the search stopped: {e}", "error")
        finally:
            replaced_by = finish_run(self.owner, cancel)
            db.close_thread_connection()
        # A later search goes on in this one's toast; anything else does not.
        if replaced_by != "lyrics":
            self._push(_EVENT, state(False))

    def _find_lyrics_for(
        self, path: str, cancel: threading.Event, places: threading.Semaphore
    ) -> str:
        """What happened to `path`: a key of the summary, or "" when the run
        was cancelled, or had written all it may, before it was written."""
        from ..core.lyrics import DEFAULT_LYRICS_PROVIDERS, fetch_lyrics_async
        from ..core.tag_editor import save_file_tags_async

        if (
            path.startswith("phone://")
            or network_library.is_remote(path)
            or cue_play.parse_cue_track_path(path) is not None
            or not self._is_approved_path(path)
            or not Path(path).is_file()
        ):
            return "skipped"
        before = edit_history.capture(path)
        if before is None:
            return "failed"
        if _has_lyrics(path, before):
            self._refresh_lyrics_rows(path)
            return "skipped"
        tags = before["tags"]
        title = (tags.get("TITLE") or "").strip()
        artist = (tags.get("ARTIST") or tags.get("ALBUMARTIST") or "").strip()
        if not title or not artist:
            return "skipped"
        try:
            import mutagen

            duration_s = int(mutagen.File(path).info.length)
        except Exception:
            duration_s = 0
        settings = self._bulk_lyrics_settings
        providers = settings.get("lyrics_providers") or DEFAULT_LYRICS_PROVIDERS
        errors: list[str] = []
        text, _provider = run_sync(
            fetch_lyrics_async(
                track_name=title,
                artist_name=artist,
                album_name=(tags.get("ALBUM") or "").strip(),
                duration_s=duration_s,
                isrc=(tags.get("ISRC") or "").strip(),
                providers=providers,
                errors=errors,
                apple_word_by_word=settings.get("apple_lyrics_word_by_word", True),
            ),
            timeout=120,
        )
        if cancel.is_set():
            return ""
        if not text:
            # "Not found" only if one of those that can be asked here answered
            # (Spotify needs a track id, a Flacora extension a finished FLAC).
            asked = {
                p for p in providers if p != "spotify" and not p.startswith("flacora:")
            }
            return "unavailable" if asked and asked <= set(errors) else "not_found"
        with file_lock(path, cancel) as held:
            if not held or not begin_write(cancel, places):
                return ""
            written = False
            try:
                # Read again: the song may have gained lyrics during the lookup.
                before = edit_history.capture(path)
                if before is None:
                    return "failed"
                if _has_lyrics(path, before):
                    return "skipped"
                run_sync(save_file_tags_async(path, {}, lyrics=text))
                written = True
                edit_history.record(self.owner or "", path, "Find lyrics", before)
            finally:
                if not written:
                    places.release()
                end_write()
        self._refresh_lyrics_rows(path)
        return "found"

    def _refresh_lyrics_rows(self, path: str) -> None:
        """The library's row and Upkeep's check of `path`, read again."""
        try:
            player_library.refresh(path)
            upkeep.recheck(path)
        except Exception:
            logger.debug("[lyrics] could not refresh %s", path, exc_info=True)
