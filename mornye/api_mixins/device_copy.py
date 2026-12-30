"""api_mixins/device_copy.py — songs copied to a portable player, a USB stick
or an SD card (core/device_copy.py).

Desktop window only: in --web the disk would be the server's (webapp.py).
"""

from __future__ import annotations

import logging
import os
import threading
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ..core import cue_play, db, device_copy, network_library, player_library
from ..core import player_playlists
from ..core.paths import data_dir, default_download_dir

logger = logging.getLogger(__name__)

_EVENT = "app_device_copy_progress"
_FOLDER_KEY = "device_copy_folder"
_FORMAT_KEY = "device_copy_format"

_runs_lock = threading.Lock()
#: owner -> the latest run's cancel flag and thread.
_runs: dict[str, tuple[threading.Event, threading.Thread]] = {}


def _multi_disc_albums() -> set[tuple[str, str]]:
    """Albums the library knows to have several discs, so that a song copied
    on its own gets the same name as with the whole album."""
    return {
        device_copy.album_key(row)
        for _path, _size, row in player_library.all_rows()
        if str(row.get("disc") or "").isdigit() and int(row["disc"]) > 1
    }


class DeviceCopyMixin:
    if TYPE_CHECKING:
        owner: str
        download_dir: str
        log: Any
        _push: Any
        _window: Any
        _is_approved_path: Any
        _update_settings: Any
        _read_saved_settings: Any
        load_settings: Any

    def _device_copy_sources(self, paths: list) -> tuple[list[str], dict[str, int]]:
        """(the songs that can be copied, how many cannot and why)."""
        songs: list[str] = []
        skipped: dict[str, int] = {}
        for path in dict.fromkeys(str(p) for p in paths if p):
            if path.startswith("phone://"):
                why = "phone"
            elif network_library.is_remote(path):
                why = "network"
            elif cue_play.parse_cue_track_path(path) is not None:
                why = "cue"
            elif not os.path.isfile(path):
                why = "missing"
            elif not self._is_approved_path(path):
                why = "outside"
            else:
                songs.append(path)
                continue
            skipped[why] = skipped.get(why, 0) + 1
        return songs, skipped

    def get_device_copy(self, paths: list) -> dict:
        """What the dialog shows: the songs, their size, the last choices."""
        if not isinstance(paths, list) or not paths:
            return {"status": "error", "error": "No songs to copy."}
        songs, skipped = self._device_copy_sources(paths)
        size = 0
        for path in songs:
            try:
                size += os.path.getsize(path)
            except OSError:
                pass
        saved = self._read_saved_settings()
        fmt = saved.get(_FORMAT_KEY)
        return {
            "status": "ok",
            "songs": len(songs),
            "bytes": size,
            "skipped": skipped,
            "destination": str(saved.get(_FOLDER_KEY) or ""),
            "format": fmt if fmt in device_copy.FORMATS else "original",
        }

    def choose_device_folder(self) -> dict:
        """The native folder picker. Not choose_folder, which changes where
        downloads go."""
        import webview

        from ..app import folder_dialog_is_builtin

        # The dialog's field takes a typed path where there is no picker.
        if not self._window or folder_dialog_is_builtin():
            return {"status": "unsupported"}
        dialog_type = getattr(webview, "FileDialog", None)
        folder = (
            dialog_type.FOLDER
            if dialog_type is not None
            else getattr(webview, "FOLDER_DIALOG", None)
        )
        if folder is None:
            return {"status": "unsupported"}
        try:
            result = self._window.create_file_dialog(folder)
        except Exception as e:
            return {"status": "error", "error": f"Could not open the dialog: {e}"}
        if not result:
            return {"status": "cancelled"}
        return {
            "status": "ok",
            "path": str(result if isinstance(result, str) else result[0]),
        }

    def start_device_copy(
        self,
        paths: list,
        destination: str,
        fmt: str = "original",
        playlist_id: str = "",
        library_folders: list | None = None,
    ) -> dict:
        """Copies the songs of `paths` to `destination`; progress and the
        summary are pushed to the page. `library_folders` are the Player's,
        which only the page knows."""
        from ..core.network_paths import resolve_library_path
        from ..core.playlist_sync import library_scan_dirs_from

        if not isinstance(paths, list) or not paths:
            return {"status": "error", "error": "No songs to copy."}
        if fmt not in device_copy.FORMATS:
            return {"status": "error", "error": "Unknown format."}
        songs, skipped = self._device_copy_sources(paths)
        if not songs:
            return {"status": "error", "error": "None of these songs can be copied."}
        destination = os.path.expanduser(str(destination or "").strip())
        settings = self.load_settings() or {}
        libraries = [self.download_dir, default_download_dir()]
        for folder in (
            *library_scan_dirs_from(settings.get("library_scan_dirs")),
            *(library_folders or []),
        ):
            # smb://, \\nas\share and ~/ name local folders, as to the scanner.
            local, _error = resolve_library_path(str(folder), auto_mount=False)
            if os.path.isabs(local):
                libraries.append(local)
        error = device_copy.destination_error(
            destination,
            libraries,
            str(data_dir()),
            [os.path.dirname(p) for p in songs],
            # Removing a folder leaves its rows: they only count when the page
            # sends no library folders of its own.
            (
                []
                if library_folders
                else (path for path, _size, _row in player_library.all_rows())
            ),
        )
        if error:
            return {"status": "error", "error": error}
        playlist = None
        if playlist_id:
            found = player_playlists.get_playlist(str(playlist_id), self.owner)
            if found is None:
                return {"status": "error", "error": "Playlist not found."}
            playlist = (str(playlist_id), str(found["name"]))
        with _runs_lock:
            previous = _runs.get(self.owner)
            if previous is not None and not previous[0].is_set():
                return {"status": "ok", "started": False}
            try:
                self._update_settings({_FOLDER_KEY: destination, _FORMAT_KEY: fmt})
            except Exception as e:
                self.log(f"[device] the choice was not remembered: {e}", "warn")
            cancel = threading.Event()
            thread = threading.Thread(
                target=self._device_copy_thread,
                args=(songs, destination, fmt, playlist, skipped, cancel),
                kwargs={"previous": previous[1] if previous else None},
                name="device-copy",
                daemon=True,  # the end of the process does not wait for it
            )
            thread.start()
            _runs[self.owner] = (cancel, thread)  # only a thread that runs
        return {"status": "ok", "started": True}

    def cancel_device_copy(self) -> dict:
        with _runs_lock:
            run = _runs.get(self.owner)
        if run is not None:
            run[0].set()
        return {"status": "ok", "cancelled": run is not None}

    def _device_copy_thread(
        self,
        songs: list[str],
        destination: str,
        fmt: str,
        playlist: tuple[str, str] | None,
        skipped: dict[str, int],
        cancel: threading.Event,
        previous: threading.Thread | None,
    ) -> None:
        from ..core.library_scan import read_track_row

        if previous is not None:
            previous.join()
        state: dict[str, Any] = {"done": 0, "total": len(songs)}

        def progress(counts: dict[str, Any]) -> None:
            state.update(counts)
            self._push(_EVENT, {**state, "skipped": skipped, "running": True})

        try:
            state = device_copy.copy_songs(
                songs,
                destination,
                fmt,
                cancel=cancel,
                approved=self._is_approved_path,
                tags_of=lambda path: read_track_row(Path(path)),
                multi_disc=_multi_disc_albums(),
                playlist=playlist,
                progress=progress,
            )
        except Exception as e:
            self.log(f"[device] the copy stopped: {e}", "error")
            state["error"] = f"The copy stopped: {e}"
        finally:
            with _runs_lock:
                latest = _runs.get(self.owner, (None,))[0] is cancel
                if latest:
                    del _runs[self.owner]
            db.close_thread_connection()
        if latest:
            self._push(_EVENT, {**state, "skipped": skipped, "running": False})
