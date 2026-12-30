"""api_mixins/bulk_tags.py — the same tags written into many songs at once.

Each file is written as the tag editor writes it (core/tag_editor.py) and
recorded in the edit history, so every change can be undone on its own, or
all those of a run together. Runs and the end of the process are handled by
api_mixins/bulk_lyrics.py.
"""

from __future__ import annotations

import base64
import itertools
import logging
import os
import threading
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ..core import (
    cue_play,
    db,
    edit_history,
    network_library,
    personal_home,
    player_library,
    subsonic,
    upkeep,
)
from ..core.loop_runner import run_sync
from ..core.owner_scope import owner_filter
from ..core.tag_lock import file_lock
from . import bulk_lyrics

logger = logging.getLogger(__name__)

#: The fields many songs may share. Not titles, numbers or ISRC.
BULK_FIELDS = (
    "ARTIST",
    "ALBUM",
    "ALBUMARTIST",
    "DATE",
    "GENRE",
    "COMPOSER",
    "COPYRIGHT",
)
#: Songs one run writes: well inside edit_history.MAX_ENTRIES.
MAX_WRITTEN = 500
_EVENT = "app_bulk_tags_progress"
#: Tells the events of one run from those of another.
_run_ids = itertools.count(1)


def _same_file(path: str) -> str:
    return os.path.normcase(os.path.realpath(path))


def _moved(
    before: dict[str, dict], after: dict[str, dict], key: Callable[[dict], str]
) -> dict[str, tuple[str, dict]]:
    """{old key: (new key, a row)} of the albums whose songs all moved to the
    other album, one that was not there before (a merge leaves the pin and
    star of both). `after` holds the rows of the files written."""
    moves = {}
    existing = {key(row) for row in before.values()}
    for old in {key(before[p]) for p in after if p in before}:
        rows = [after.get(p, row) for p, row in before.items() if key(row) == old]
        new = {key(row) for row in rows}
        if len(new) == 1 and not new & existing:
            moves[old] = (new.pop(), rows[0])
    return moves


class BulkTagsMixin:
    if TYPE_CHECKING:
        owner: str
        download_dir: str
        log: Any
        _push: Any
        _is_approved_path: Any
        _library_thumb_cache: Any

    def start_bulk_tag_edit(
        self, paths: list, edits: dict, cover: str = "", playing: str = ""
    ) -> dict:
        """Writes `edits` into each song of `paths`. A field holds its new
        value, or None to remove it; an empty value changes nothing. `cover`
        (a data URL) replaces the artwork; `playing`, the song the page is
        playing, is left alone."""
        if not isinstance(paths, list) or not paths:
            return {"status": "error", "error": "No songs to edit."}
        if not isinstance(edits, dict):
            return {"status": "error", "error": "Nothing to change."}
        wanted: dict[str, str] = {}
        for key, value in edits.items():
            if key not in BULK_FIELDS:
                return {
                    "status": "error",
                    "error": f"{key} cannot be edited for several songs at once.",
                }
            if value is None:
                wanted[key] = ""
            elif not isinstance(value, str):
                return {"status": "error", "error": f"{key} must be text."}
            elif value.strip():
                wanted[key] = value.strip()
        image = None
        if cover:
            from ..core.tag_editor import _as_jpeg
            from ..core.tagger import fit_cover

            try:
                image = fit_cover(
                    _as_jpeg(
                        base64.b64decode(str(cover).split(",", 1)[-1], validate=True)
                    )
                )
            except Exception:  # Pillow raises more than OSError
                image = None
            if image is None:
                return {"status": "error", "error": "The cover image is not valid"}
        if not wanted and image is None:
            return {"status": "error", "error": "Nothing to change."}
        job = {
            "items": list(dict.fromkeys(str(p) for p in paths if p)),
            "edits": wanted,
            "cover": image,
            "playing": str(playing or ""),
            "undo": False,
        }
        return bulk_lyrics.start_run(self.owner, "tags", self._bulk_tags_thread, job)

    def start_bulk_tag_undo(self, ids: list, playing: str = "") -> dict:
        """Undoes the edits `ids` of a run; files changed since are skipped."""
        if not isinstance(ids, list) or not ids:
            return {"status": "error", "error": "Nothing to undo."}
        try:
            items = sorted({int(i) for i in ids}, reverse=True)[:MAX_WRITTEN]
        except (TypeError, ValueError, OverflowError):
            return {"status": "error", "error": "Nothing to undo."}
        job = {"items": items, "playing": str(playing or ""), "undo": True}
        return bulk_lyrics.start_run(self.owner, "tags", self._bulk_tags_thread, job)

    def cancel_bulk_tag_edit(self) -> dict:
        return bulk_lyrics.cancel_run(self.owner, "tags")

    def _bulk_tags_thread(
        self,
        job: dict,
        cancel: threading.Event,
        previous: threading.Thread | None,
    ) -> None:
        if previous is not None:
            previous.join()
        items = job["items"]
        counts = dict.fromkeys(("written", "unchanged", "skipped", "failed"), 0)
        names: list[str] = []
        ids: list[int] = []
        written: list[str] = []
        playing_skipped = False
        done = 0
        run_id = next(_run_ids)

        def state(running: bool) -> dict:
            return {
                **counts,
                "run": run_id,
                "failed_names": names[:],
                "done": done,
                "total": len(items),
                "left": 0 if running else len(items) - done,
                "running": running,
                "cancelled": cancel.is_set(),
                "undo": job["undo"],
                "playing_skipped": playing_skipped,
            }

        rows: dict[str, dict] = {}
        try:
            self._push(_EVENT, state(True))
            rows = {path: row for path, _size, row in player_library.all_rows()}
            playing = _same_file(job["playing"]) if job["playing"] else ""
            for item in items:
                if cancel.is_set() or counts["written"] >= MAX_WRITTEN:
                    break
                path = str(item)
                try:
                    if job["undo"]:
                        path = edit_history.path_of(self.owner or "", item)
                    if playing and path and _same_file(path) == playing:
                        outcome, playing_skipped = "skipped", True
                    elif job["undo"]:
                        outcome = self._undo_bulk_tag(item, path, cancel)
                    else:
                        outcome = self._bulk_tag(path, job, cancel, ids)
                except Exception as e:
                    outcome = "failed"
                    self.log(f"[tags] {Path(path).name}: {e}", "warn")
                if not outcome:  # cancelled before it was written
                    break
                done += 1
                counts[outcome] += 1
                if outcome == "failed":
                    names.append(Path(path).name or f"change {item}")
                elif outcome == "written":
                    written.append(path)
                    self._refresh_tag_rows(path)
                self._push(_EVENT, state(True))
        except Exception as e:
            self.log(f"[tags] the edit stopped: {e}", "error")
        finally:
            after: dict[str, dict] = {}
            try:
                if written:
                    after = self._follow_albums(rows, written)
            except Exception as e:
                self.log(f"[tags] Home pins and stars were not moved: {e}", "warn")
            bulk_lyrics.finish_run(self.owner, cancel)
            db.close_thread_connection()
        # Sent even when a later run took over: only this one holds the ids.
        self._push(_EVENT, {**state(False), "ids": ids, "rows": list(after.values())})

    def _bulk_tag(
        self, path: str, job: dict, cancel: threading.Event, ids: list[int]
    ) -> str:
        """What happened to `path`: a key of the summary, or "" when the run
        was cancelled before it was written."""
        from ..core.tag_editor import save_file_tags_async

        if (
            path.startswith("phone://")
            or network_library.is_remote(path)
            or cue_play.parse_cue_track_path(path) is not None
            or not self._is_approved_path(path)
            or not Path(path).is_file()
        ):
            return "skipped"
        with file_lock(path, cancel) as held:
            if not held:
                return ""
            before = edit_history.capture(path)
            if before is None:
                return "failed"
            tags = before["tags"]
            if all(tags.get(k, "").strip() == v for k, v in job["edits"].items()) and (
                job["cover"] in (None, before["cover"])
            ):
                return "unchanged"
            if not bulk_lyrics.begin_write(cancel):
                return ""
            try:
                run_sync(save_file_tags_async(path, job["edits"], cover=job["cover"]))
                edit_id = edit_history.record(
                    self.owner or "", path, "Edit tags", before
                )
            finally:
                bulk_lyrics.end_write()
        if edit_id is not None:
            ids.append(edit_id)
        return "written"

    def _undo_bulk_tag(self, edit_id: int, path: str, cancel: threading.Event) -> str:
        if not path:
            return "skipped"
        with file_lock(path, cancel) as held:
            if not held or not bulk_lyrics.begin_write(cancel):
                return ""
            try:
                edit_history.undo(
                    self.owner or "",
                    edit_id,
                    run_sync,
                    roots=getattr(self, "account_roots", None),
                )
            except edit_history.UndoError:
                return "skipped"
            finally:
                bulk_lyrics.end_write()
        return "written"

    def _refresh_tag_rows(self, path: str) -> None:
        """The library's row and Upkeep's check of `path`, read again."""
        try:
            getattr(self, "_library_thumb_cache", {}).clear()
            player_library.refresh(path)
            upkeep.recheck(path)
        except Exception:
            logger.debug("[tags] could not refresh %s", path, exc_info=True)

    def _follow_albums(
        self, before: dict[str, dict], written: list[str]
    ) -> dict[str, dict]:
        """Moves Home pins and Subsonic album stars with the albums that were
        renamed as a whole; returns the new rows of the files written."""
        now = {path: row for path, _size, row in player_library.all_rows()}
        after = {p: now[p] for p in written if p in now}
        allowed = owner_filter(
            self.owner, self.download_dir, getattr(self, "account_roots", None)
        )
        visible = {p: row for p, row in before.items() if allowed(p)}
        pins = _moved(visible, after, personal_home.album_key)
        if pins:
            personal_home.follow_albums(self.owner or "", pins)
        stars = _moved(before, after, subsonic.album_id_of)
        if stars:
            with db.transaction() as conn:
                subsonic.repoint_ids(
                    conn, {old: new for old, (new, _row) in stars.items()}
                )
        return after
