"""Settings › Backup: save what makes Mornye yours to one file, and bring
it back after a preview (core/backup.py)."""

from __future__ import annotations

import json
import logging
from typing import Any

from .. import __version__
from ..core import backup, smart_playlists
from ..core.atomic_io import write_json_atomic

logger = logging.getLogger(__name__)


class BackupMixin:
    owner: str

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
