"""api_mixins/setup.py — first-run setup and the remembered download folder."""

from __future__ import annotations

import logging
import os
import stat
import threading
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ..core import db
from ..core.env import env_value
from ..core.owner_scope import owner_filter

logger = logging.getLogger(__name__)

#: `meta` key of the download folder chosen in single-user mode.
DOWNLOAD_DIR_KEY = "download_dir"

#: A dead network mount can block `stat` for minutes: how long to wait.
FOLDER_TIMEOUT_S = 3.0
#: The page asks for the folder before its event channel is surely open.
WARN_DELAY_S = 1.0

#: What the page writes on its own, with the value a new install has. Any
#: other key in gui-settings.json was put there by the user saving.
_BOOT_SETTINGS = {"theme": "auto", "accent": "amber", "density": "comfortable"}
_IGNORED_SETTINGS = {"brand", "sound_enabled", "notification_sound"}


def _folder_has_songs(path: str) -> bool:
    """Whether a scan of `path` would find a song. Looked at off the calling
    thread; a folder too slow to answer counts as having none."""
    from ..core.tagger import SUPPORTED_SUFFIXES

    found: list[bool] = []
    give_up = threading.Event()

    def look() -> None:
        for _folder, _subfolders, names in os.walk(path):
            if any(Path(n).suffix.lower() in SUPPORTED_SUFFIXES for n in names):
                found.append(True)
            if found or give_up.is_set():
                return

    thread = threading.Thread(target=look, daemon=True)
    thread.start()
    thread.join(FOLDER_TIMEOUT_S)
    give_up.set()
    return bool(found)


def _inspect_folder(path: str) -> bool | None:
    """None when `path` is not a folder that can be reached; else whether it
    is on a filesystem of its own, not the one of the home or root folder (a
    mount: unmounted, it may stay behind as an empty folder). Looked at off
    the calling thread, which never waits more than FOLDER_TIMEOUT_S."""
    found: list[bool] = []

    def look() -> None:
        try:
            st = os.stat(path)
            if not stat.S_ISDIR(st.st_mode):
                return
            own = {os.stat(Path.home()).st_dev, os.stat(os.path.abspath(os.sep)).st_dev}
            found.append(st.st_dev not in own)
        except (OSError, RuntimeError, ValueError):
            logger.debug("Could not look at %s", path, exc_info=True)

    thread = threading.Thread(target=look, daemon=True)
    thread.start()
    thread.join(FOLDER_TIMEOUT_S)
    return found[0] if found else None


class SetupMixin:
    #: The remembered download folder when it could not be used, else "".
    _unavailable_dir = ""

    if TYPE_CHECKING:
        download_dir: str
        owner: str
        log: Any
        load_settings: Any
        _read_saved_settings: Any

    def _remember_download_dir(self) -> None:
        if self.owner:
            return
        self._unavailable_dir = ""
        mounted = bool(_inspect_folder(self.download_dir))
        db.set_meta(
            DOWNLOAD_DIR_KEY,
            db.dumps({"path": self.download_dir, "mount": mounted}),
        )

    def _restore_download_dir(self) -> None:
        """Back to the folder chosen last time. Called at start-up by the
        desktop window and single-user `--web`. MORNYE_DOWNLOAD_DIR wins. A
        folder that cannot be reached keeps the saved value: this session
        uses the default and says so."""
        if self.owner or (env_value("MORNYE_DOWNLOAD_DIR", "") or "").strip():
            return
        saved = db.loads(db.get_meta(DOWNLOAD_DIR_KEY), None)
        if not isinstance(saved, dict) or not isinstance(saved.get("path"), str):
            return
        path = saved["path"]
        mounted = _inspect_folder(path)
        if mounted is None or (saved.get("mount") and not mounted):
            self._unavailable_dir = path
            logger.warning(
                "The download folder %s is not available; using %s this time.",
                path,
                self.download_dir,
            )
        else:
            self.download_dir = path

    def _follow_dir(self) -> str:
        """Where a new follow saves: the remembered folder even while it is
        unavailable, so it is not tied to the stand-in."""
        return self._unavailable_dir or self.download_dir

    def _warn_unavailable_dir(self) -> None:
        if not self._unavailable_dir:
            return
        message = (
            f"Your download folder {self._unavailable_dir} is not available. "
            f"Saving to {self.download_dir} until it is back."
        )
        timer = threading.Timer(WARN_DELAY_S, self.log, (message, "warn"))
        timer.daemon = True
        timer.start()

    def _has_source(self) -> bool:
        from ..extensions import registry_config
        from ..extensions.manager import ExtensionManager

        return bool(registry_config.effective_urls()) or bool(
            ExtensionManager(auto_install_downloads=False).list_installed()
        )

    def _used_before(self) -> bool:
        """Signs of use that setup itself cannot produce."""
        from ..core import failed_tracks, player_playlists, spoken, subscriptions

        saved = spoken.load(self.owner)
        return bool(
            self._has_history()
            or player_playlists.list_playlists(self.owner)
            or subscriptions.list_all(owner=self.owner)
            or failed_tracks.list_for(self.owner)
            or any(
                saved[key]
                for key in (
                    "stations",
                    "podcasts",
                    "progress",
                    "audiobook_folders",
                    "bookmarks",
                )
            )
            or (not self.owner and self._has_shared_traces())
        )

    def _has_history(self) -> bool:
        from ..core import download_log, listening

        return bool(
            download_log.recent(1, owner=self.owner)
            or listening.rows(self.owner)
            or listening.sessions(self.owner)
        )

    def _has_shared_traces(self) -> bool:
        """What is kept without an owner, so says nothing about an account:
        network destinations and the links looked up."""
        from ..core import history, network_destinations, session_memory

        return bool(
            network_destinations.DESTINATIONS.list()
            or history.get_recent_fetches()
            or session_memory._read_file_sync().get("url_history")
        )

    def _has_library(self) -> bool:
        """Songs already known: a sign of use, unless setup put them there
        by choosing a folder that had music."""
        from ..core import player_library

        allowed = owner_filter(
            self.owner, self.download_dir, getattr(self, "account_roots", None)
        )
        return any(allowed(path) for path, _size, _row in player_library.all_rows())

    def _configured_before(self) -> bool:
        """Sources or saved settings: signs of use, but also what the setup
        screen itself writes."""
        from ..extensions import registry_config

        saved = self._read_saved_settings()
        changed = any(
            key not in _IGNORED_SETTINGS and value != _BOOT_SETTINGS.get(key)
            for key, value in saved.items()
        )
        return changed or bool(registry_config.list_registries()) or self._has_source()

    def _setup_needed(self) -> bool:
        done, pending = f"setup_done:{self.owner}", f"setup_pending:{self.owner}"
        if db.get_meta(done):
            return False
        # Once setup has been asked for, what it causes itself (a source, a
        # setting, the songs of a chosen folder) must not end it.
        if self._used_before() or (
            not db.get_meta(pending)
            and (self._has_library() or self._configured_before())
        ):
            db.set_meta(done)
            return False
        db.set_meta(pending)
        return True

    def get_setup_state(self) -> dict:
        try:
            from ..core.web_users import is_admin

            from_server = not self.owner and bool(
                (env_value("MORNYE_DOWNLOAD_DIR", "") or "").strip()
            )
            return {
                "status": "ok",
                "needed": self._setup_needed(),
                "can_choose_folder": not self.owner and not from_server,
                "folder_from_server": from_server,
                "can_add_source": not self.owner or is_admin(self.owner),
                "has_source": self._has_source(),
                "download_dir": self.download_dir,
                "unavailable_dir": self._unavailable_dir,
            }
        except Exception as e:
            self.log(f"Could not read the setup state: {e}", "error")
            return {"status": "error", "error": str(e)}

    def get_library_presence(self) -> dict:
        """What Listen asks before it says the library is empty."""
        from ..core import player_playlists

        try:
            return {
                "status": "ok",
                "has_files": _folder_has_songs(self.download_dir),
                "has_playlists": bool(player_playlists.list_playlists(self.owner)),
                "has_history": self._has_history(),
            }
        except Exception as e:
            self.log(f"Could not look at the library: {e}", "error")
            return {"status": "error", "error": str(e)}

    def finish_setup(self) -> dict:
        key = f"setup_done:{self.owner}"
        db.set_meta(key)
        # set_meta swallows its errors: read it back.
        if db.get_meta(key) != "1":
            return {"status": "error", "error": "Could not save. Try again."}
        return {"status": "ok"}
