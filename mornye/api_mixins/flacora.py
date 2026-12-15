"""Flacora extensions in the GUI (extensions/flacora.py).

Installing one puts a program on this machine that Mornye then runs, so
every method that changes something is admin-only in multi-user web mode
(webapp.FLACORA_ADMIN_METHODS).
"""

from __future__ import annotations

import base64
import binascii
import logging
import tempfile
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

#: Packages arrive base64-encoded from the browser: Flacora's own size cap,
#: plus the encoding's third.
_MAX_ENCODED = (256 * 1024 * 1024) * 4 // 3 + 16


def _row(installed: Any) -> dict[str, Any]:
    from ..extensions import flacora

    m = installed.manifest
    problem = flacora.status_problem(installed)
    picks = flacora.load_option_picks(m.id)
    return {
        "id": m.id,
        "name": m.name,
        "version": m.version,
        "kind": m.kind,
        "service": m.service_name if m.kind == "downloader" else "",
        "services": list(m.services),
        "usage": flacora.usage(installed),
        "problem": problem or "",
        "lookup": m.is_lookup,
        # Where a lyrics/metadata extension is switched on and ranked.
        "provider_id": flacora.LOOKUP_PREFIX + m.id if m.is_lookup else "",
        # Quality options are left out: they follow Mornye's own Download
        # quality setting (flacora.quality_picks).
        "follows_quality": any(o.is_quality for o in m.options),
        "options": [
            {
                "key": o.key,
                "label": o.label,
                "value": picks.get(o.key) or o.default_value(),
                "choices": [{"value": c.value, "label": c.label} for c in o.choices],
            }
            for o in m.options
            if not o.is_quality
        ],
    }


class FlacoraMixin:
    def get_flacora_extensions(self) -> dict:
        """Shape: {"extensions": [row, ...], "platform": "macos-arm64",
        "cloakbrowser": {"state", "path", "error", "progress"}}: CloakBrowser,
        which Mornye installs once any Flacora extension is installed."""
        try:
            from ..extensions import cloakbrowser, flacora

            return {
                "extensions": [_row(i) for i in flacora.load_installed()],
                "platform": flacora.platform_key(),
                "cloakbrowser": cloakbrowser.status(),
            }
        except Exception as e:
            return {"extensions": [], "error": str(e)}

    def check_flacora_extension_updates(self, force: bool = False) -> dict:
        """Which installed extensions have a newer version in Flacora's
        public version feed (extensions/flacora_updates.py). Information
        only: nothing is downloaded or installed. Shape: {"ok", "updates":
        {id: version}, "url": where the packages are (the Proton Drive
        folder when the Rentry page could be read), "password": the
        folder's password, or "", "error"}."""
        from ..extensions import flacora_updates

        try:
            updates = flacora_updates.available_updates(force=bool(force))
        except flacora_updates.FeedError as e:
            result = {"ok": False, "updates": {}, "error": str(e)}
        except Exception as e:
            logger.warning("[flacora] extension update check failed: %s", e)
            result = {"ok": False, "updates": {}, "error": "Could not check updates."}
        else:
            result = {"ok": True, "updates": updates}
        source = {"url": flacora_updates.EXTENSIONS_URL, "password": ""}
        if result["updates"]:
            try:
                source = flacora_updates.package_source(force=bool(force))
            except Exception as e:
                logger.warning("[flacora] could not read the package page: %s", e)
        return {**result, **source}

    def find_downloaded_flacora_updates(self) -> dict:
        """The packages for the pending updates already in the Downloads
        folder (desktop only: in web mode that folder is the server's).
        Shape: {"packages": [{"id", "name", "version", "file"}]}; never a
        path, which stays here for install_downloaded_flacora_update()."""
        from ..extensions import flacora_updates

        try:
            updates = flacora_updates.available_updates()
            found = flacora_updates.downloaded_packages(updates)
        except Exception as e:
            logger.debug("[flacora] downloaded update scan failed: %s", e)
            return {"packages": []}
        return {
            "packages": [
                {"id": i, "name": p["name"], "version": p["version"], "file": p["file"]}
                for i, p in sorted(found.items())
            ]
        }

    def install_downloaded_flacora_update(self, ext_id: str) -> dict:
        """Install the downloaded package find_downloaded_flacora_updates()
        offered for ``ext_id``. The path is looked up again here, never
        taken from the caller."""
        from ..extensions import flacora, flacora_updates

        ext_id = str(ext_id or "")
        try:
            updates = flacora_updates.available_updates()
            package = flacora_updates.downloaded_packages(updates).get(ext_id)
        except Exception:
            package = None
        if not package:
            return {"ok": False, "error": "The downloaded package is no longer there."}
        try:
            installed = flacora.install_package(package["path"])
        except (OSError, flacora.FlacoraError) as e:
            return {"ok": False, "error": str(e)}
        if installed.manifest.id != ext_id:
            return {"ok": False, "error": "The package is a different extension."}
        logger.info(
            "[flacora] updated %s to %s from %s",
            ext_id,
            installed.manifest.version,
            package["file"],
        )
        return {
            "ok": True,
            "extension": _row(installed),
            **self.get_flacora_extensions(),
        }

    def install_flacora_extension(self, data_b64: str, filename: str = "") -> dict:
        """Install a package the browser read, sent as base64 (never a path)."""
        from ..extensions import flacora

        if not isinstance(data_b64, str) or not data_b64:
            return {"ok": False, "error": "Choose a .fext or .zip package."}
        if len(data_b64) > _MAX_ENCODED:
            return {
                "ok": False,
                "error": "This package exceeds the maximum allowed size",
            }
        try:
            data = base64.b64decode(data_b64, validate=True)
        except (binascii.Error, ValueError):
            return {"ok": False, "error": "The package could not be read."}
        suffix = Path(str(filename or "")).suffix.lower()
        if suffix not in flacora.PACKAGE_SUFFIXES:
            suffix = ".fext"
        try:
            with tempfile.TemporaryDirectory(prefix="mornye-flacora-") as tmp:
                package = Path(tmp) / f"package{suffix}"
                package.write_bytes(data)
                installed = flacora.install_package(package)
        except (OSError, flacora.FlacoraError) as e:
            return {"ok": False, "error": str(e)}
        logger.info(
            "[flacora] installed %s %s from the GUI",
            installed.manifest.id,
            installed.manifest.version,
        )
        return {
            "ok": True,
            "extension": _row(installed),
            **self.get_flacora_extensions(),
        }

    def remove_flacora_extension(self, ext_id: str) -> dict:
        from ..extensions import flacora

        try:
            removed = flacora.remove(str(ext_id or ""))
        except OSError as e:
            return {"ok": False, "error": str(e)}
        if not removed:
            return {"ok": False, "error": "This extension is not installed."}
        return {"ok": True, **self.get_flacora_extensions()}

    def set_flacora_option(self, ext_id: str, key: str, value: str) -> dict:
        from ..extensions import flacora

        try:
            flacora.save_option_pick(
                str(ext_id or ""), str(key or ""), str(value or "")
            )
        except (OSError, flacora.FlacoraError) as e:
            return {"ok": False, "error": str(e)}
        return {"ok": True, **self.get_flacora_extensions()}
