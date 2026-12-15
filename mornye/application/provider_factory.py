from __future__ import annotations

import logging
from typing import Any, cast

from mornye.core.base import BaseProvider

logger = logging.getLogger(__name__)


def build_providers_for_name(name: str, options: Any) -> list[BaseProvider]:
    """Build the installed provider implementations for one service id.

    Provider ranking belongs to ``ProviderResolver``; this factory only builds
    the runtime implementations needed by the compatibility adapter.
    """
    from mornye.extensions.catalog import extension_id
    from mornye.extensions.flacora import FlacoraExtensionProvider, service_ext_id
    from mornye.extensions.manager import ExtensionManager
    from mornye.extensions.provider import JSExtensionProvider

    # ext:flacora-<id> is a Flacora extension (a command-line program), kept
    # apart from Mornye's own JS/Python extensions.
    flacora_id = service_ext_id(name)
    if flacora_id is not None:
        try:
            return [
                FlacoraExtensionProvider(
                    flacora_id, timeout_s=max(options.timeout_s or 0, 600)
                )
            ]
        except Exception as exc:
            logger.warning("Flacora extension '%s' is not usable: %s", flacora_id, exc)
            return []

    providers: list[BaseProvider] = []
    try:
        manager = ExtensionManager(
            ext_dir=options.ext_dir,
            auto_install_downloads=True,
        )
        original_ext_id = extension_id(name, manager)
        base_name = (
            original_ext_id.lower()
            .replace("-web", "")
            .replace("ext:", "")
            .replace("-py", "")
        )
        wants_explicit_js = "-web" in name.lower()
        wants_explicit_py = "-py" in name.lower()

        # JS extensions are the primary implementation of every service; a
        # Python extension for the same service is only a fallback, tried
        # after the JS one fails. "-web" asks for JS only, "-py" for Python
        # only.
        installed_js = manager.get_installed(original_ext_id)
        installed_types = installed_js.types if installed_js is not None else []
        not_a_downloader = bool(installed_types) and not (
            installed_js is None or installed_js.is_download_provider
        )
        if not_a_downloader:
            logger.debug(
                "'%s' is installed but is not a download provider (%s); "
                "not using it to download",
                original_ext_id,
                ", ".join(installed_types),
            )
        elif not wants_explicit_py:
            try:
                js_provider = JSExtensionProvider(
                    original_ext_id,
                    ext_dir=options.ext_dir,
                    timeout_s=options.timeout_s or 180,
                )
                providers.append(js_provider)
                logger.debug("Added JS provider (primary): %s", original_ext_id)
            except Exception as exc:
                logger.debug(
                    "JS extension not available for '%s': %s",
                    original_ext_id,
                    exc,
                )

        if not wants_explicit_js:
            py_candidate_name = manager.find_python_extension(base_name)
            if py_candidate_name:
                try:
                    from mornye.extensions.python_provider import (
                        PythonExtensionProvider,
                    )

                    py_provider = cast(Any, PythonExtensionProvider)(
                        py_candidate_name,
                        ext_dir=options.ext_dir,
                    )
                    providers.append(py_provider)
                    logger.debug(
                        "Added Python provider (fallback): %s", py_candidate_name
                    )
                except Exception as exc:
                    logger.warning(
                        "Python extension '%s' failed to initialize: %s",
                        py_candidate_name,
                        exc,
                    )
    except Exception as exc:
        logger.warning("Failed to resolve providers for %s: %s", name, exc)

    # Installed Flacora downloaders that serve this service come after
    # Mornye's own extensions, as more of its sources.
    if "-web" not in name.lower() and "-py" not in name.lower():
        providers.extend(_flacora_providers_for(name, options))
    return providers


def _flacora_providers_for(name: str, options: Any) -> list[BaseProvider]:
    from mornye.extensions.catalog import canonical_service_name
    from mornye.extensions.flacora import (
        FlacoraExtensionProvider,
        downloaders_by_service,
    )

    service = canonical_service_name(name) or ""
    try:
        downloaders = downloaders_by_service().get(service, [])
    except Exception as exc:
        logger.warning("Flacora extensions could not be listed: %s", exc)
        return []
    providers: list[BaseProvider] = []
    for installed in downloaders:
        try:
            providers.append(
                FlacoraExtensionProvider(
                    installed.manifest.id,
                    timeout_s=max(options.timeout_s or 0, 600),
                    service=service,
                )
            )
        except Exception as exc:
            logger.warning(
                "Flacora extension '%s' is not usable: %s", installed.manifest.id, exc
            )
    return providers
