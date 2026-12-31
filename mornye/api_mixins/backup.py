"""Settings › Backup: save what makes Mornye yours to one file, and bring
it back after a preview (core/backup.py)."""

from __future__ import annotations

import json
import logging
import threading
from typing import TYPE_CHECKING, Any

from .. import __version__
from ..core import backup, smart_playlists
from ..core.atomic_io import write_json_atomic
from ..core.player_off import player_off

logger = logging.getLogger(__name__)


class BackupMixin:
    owner: str

    if TYPE_CHECKING:
        load_settings: Any
        _update_settings: Any

    # ── Automatic backups (core/backup.py) ──

    # One operator's data in one folder, so not for the accounts of a
    # multi-user instance: they get `available` false and nothing else.
    def get_auto_backups(self) -> dict:
        if self.owner:
            return {"status": "ok", "available": False, "backups": []}
        settings = self.load_settings()
        files = []
        for path in backup.auto_files():
            try:
                made = path.stat().st_mtime
            except OSError:
                continue
            files.append({"name": path.name, "created_ms": int(made * 1000)})
        return {
            "status": "ok",
            "available": True,
            "interval": backup.auto_interval(settings),
            "keep": backup.auto_keep(settings),
            "backups": files,
        }

    def set_auto_backup(self, interval: str, keep: int = 5) -> dict:
        """`interval` is "daily", "weekly" or "" (off)."""
        if self.owner:
            return {"status": "error", "error": "Not available with accounts."}
        if interval not in ("", *backup.AUTO_INTERVALS) or keep not in backup.AUTO_KEEP:
            return {"status": "error", "error": "Unknown choice."}
        self._update_settings(
            {backup.AUTO_INTERVAL_KEY: interval, backup.AUTO_KEEP_KEY: keep}
        )
        return self.get_auto_backups()

    def read_auto_backup(self, name: str) -> dict:
        """The text of one automatic backup, for the restore preview."""
        if self.owner:
            return {"status": "error", "error": "Not available with accounts."}
        try:
            return {"status": "ok", "name": name, "text": backup.auto_read(name)}
        except (backup.BackupError, ValueError) as exc:
            return {"status": "error", "error": str(exc)}

    def _auto_backup_tick(self) -> None:
        """Makes the scheduled backup when it is due."""
        settings = self.load_settings()
        if backup.auto_due(backup.auto_interval(settings)):
            backup.auto_run(backup.auto_keep(settings), __version__)

    def _start_auto_backup_scheduler(
        self, poll_seconds: float = 600.0, first_seconds: float = 60.0
    ):
        """Once per instance."""
        existing = getattr(self, "_auto_backup_stop", None)
        if existing is not None:
            return existing
        stop = threading.Event()

        def loop() -> None:
            wait = first_seconds
            while not stop.wait(wait):
                wait = poll_seconds
                try:
                    self._auto_backup_tick()
                except Exception:
                    # Never end the thread: nothing would restart it.
                    logger.warning("the automatic backup failed", exc_info=True)

        threading.Thread(target=loop, name="auto-backup", daemon=True).start()
        self._auto_backup_stop = stop
        return stop

    def export_backup(self, device: Any = None) -> dict:
        """The backup as JSON text, with the file name to save it under.

        `device` is this window's localStorage, which only the frontend has.
        """
        try:
            data = backup.build(self.owner, device, __version__)
        except (OSError, ValueError) as exc:
            return {"status": "error", "error": str(exc)}
        return {
            "status": "ok",
            "name": backup.filename(data["created_ms"]),
            "text": json.dumps(data, ensure_ascii=False, indent=1),
        }

    def preview_backup(self, text: str) -> dict:
        """What the backup in `text` holds and what restoring it would change."""
        try:
            parsed = backup.parse(text)
            rows = backup.preview(parsed, self.owner)
        except backup.BackupError as exc:
            return {"status": "error", "error": str(exc)}
        except (OSError, ValueError) as exc:
            return {"status": "error", "error": f"The backup could not be read: {exc}"}
        return {
            "status": "ok",
            "created_ms": parsed["created_ms"],
            "app_version": parsed["app_version"],
            "sections": rows,
        }

    def restore_backup(self, text: str, sections: Any) -> dict:
        """Restores the chosen `sections` of the backup in `text`.

        The device preferences come back in the answer for the frontend to
        write, since they live in the window rather than here.
        """
        if not isinstance(sections, list) or not all(
            isinstance(s, str) for s in sections
        ):
            return {"status": "error", "error": "Choose what to restore."}
        try:
            parsed = backup.parse(text)
            was_off = player_off(self.owner)
            restored = backup.restore(
                parsed, sections, self.owner, apply_audio=self._restore_audio
            )
        except backup.BackupError as exc:
            return {"status": "error", "error": str(exc)}
        except (OSError, ValueError) as exc:
            logger.warning("restoring a backup failed", exc_info=True)
            return {
                "status": "error",
                "error": f"The backup could not be restored: {exc}",
            }
        if player_off(self.owner) != was_off:
            getattr(self, "_player_off_changed", lambda: None)()
        # core/backup.py fills restored smart playlists from the whole library.
        roots = getattr(self, "account_roots", None)
        if roots is not None:
            smart_playlists.refresh(self.owner, force=True, roots=roots)
        device = parsed["sections"]["device"] if "device" in restored else {}
        return {"status": "ok", "restored": restored, "device": device}

    def _restore_audio(self, options: dict[str, Any]) -> None:
        setter = getattr(self, "native_player_set_options", None)
        answer = setter(options) if callable(setter) else None
        if not (isinstance(answer, dict) and answer.get("status") == "ok"):
            # No player to hand them to (mpv missing): saved for its next start.
            write_json_atomic(backup.audio_file(), options)
