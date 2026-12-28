"""Each `--web-multiuser` account's own settings, profiles and recent links.

    <cache>/gui-settings.json, profiles.json, session.json
        single-user (owner ""), and the server's settings for every account
    <data>/accounts/<hash of the username>/
        the same three files, one set per account

An account starts from a copy of the shared settings, without folders and
secrets. The first admin also receives, once, everything saved before files
had an owner; the shared files themselves are left as they were.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import threading
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from . import web_users
from .atomic_io import write_json_atomic
from .paths import cache_path, data_path

logger = logging.getLogger(__name__)

#: One value for the whole server, kept in the shared gui-settings.json and
#: changed by an admin only.
SERVER_SETTINGS = frozenset(
    {
        "post_download_action",
        "post_download_command",
        "acoustid_api_key",
        "animated_artwork_api_url",
        "log_level",
        "max_concurrent_downloads",
        "metadata_delay_min_s",
        "metadata_delay_max_s",
        "provider_delay_min_s",
        "provider_delay_max_s",
        "auto_rate_limit_cooldown",
    }
)
#: Server settings whose value is never shown to anyone but an admin.
HIDDEN_SETTINGS = frozenset({"acoustid_api_key", "post_download_command"})
#: Settings naming a place on the server: not part of a new account's copy.
_PLACES = frozenset(
    {
        "library_scan_dirs",
        "network_destination_id",
        "output_path",
        "lrc_library_dir",
        "canvas_library_dir",
    }
)

_lock = threading.RLock()


def _folder(owner: str) -> Path:
    digest = hashlib.sha256(owner.encode("utf-8")).hexdigest()[:16]
    return data_path("accounts", digest)


def account_file(owner: str, name: str, *, prepare: bool = True) -> Path:
    """Where `owner` keeps `name`; the shared file for no owner.

    `prepare` gives the account its starting data first. The write that ends a
    read-change-write goes without: what arrived in between would be lost.
    """
    if not owner:
        return cache_path(name)
    folder = _folder(owner)
    if prepare:
        with _lock:
            for step in (_claim, _seed):
                try:
                    step(owner, folder)
                except (OSError, ValueError) as exc:
                    # Tried again at the next request: nothing is lost meanwhile.
                    logger.warning("Could not prepare %s's files: %s", owner, exc)
    return folder / name


def set_aside(owner: str) -> None:
    """Moves a removed account's files away: a new account of the same name
    must not find them."""
    folder = _folder(owner)
    with _lock:
        if folder.exists():
            os.replace(
                folder, folder.with_name(f"{folder.name}.removed-{time.time_ns()}")
            )


def split_settings(values: Mapping[str, Any]) -> tuple[dict, dict]:
    """(the server's settings in `values`, the account's own)."""
    server = {k: v for k, v in values.items() if k in SERVER_SETTINGS}
    own = {k: v for k, v in values.items() if k not in SERVER_SETTINGS}
    return server, own


def _read(path: Path) -> dict:
    """The JSON object in `path`, {} if absent. Raises if it is unreadable."""
    if not path.exists():
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"expected a JSON object, got {type(data).__name__}")
    return data


def _claim(owner: str, folder: Path) -> None:
    """Gives the first admin the data saved before it had an owner, once.
    What the account already has of its own wins."""
    marker = data_path("accounts", "claimed.json")
    if marker.exists():
        return
    admins = (u["username"] for u in web_users.list_users() if u["role"] == "admin")
    if next(admins, None) != owner:
        return
    from .session_memory import _MAX_HISTORY

    names = ("gui-settings.json", "profiles.json", "session.json")
    settings, profiles, session = (_read(cache_path(n)) for n in names)
    own_settings, own_profiles, own_session = (_read(folder / n) for n in names)
    if settings:
        shared = split_settings(settings)[1]
        write_json_atomic(folder / names[0], {**shared, **own_settings})
    if profiles:
        write_json_atomic(folder / names[1], {**profiles, **own_profiles})
    history, shared_history = (
        [h for h in s.get("url_history") or [] if isinstance(h, dict)]
        for s in (own_session, session)
    )
    if shared_history:
        seen = {h.get("url") for h in history}
        history += [h for h in shared_history if h.get("url") not in seen]
        write_json_atomic(
            folder / names[2], {**own_session, "url_history": history[:_MAX_HISTORY]}
        )
    write_json_atomic(marker, {"owner": owner})


def _seed(owner: str, folder: Path) -> None:
    """Starts an account from the shared settings, without what is private.
    Once: what the account already has of its own wins."""
    marker = folder / "seeded.json"
    if marker.exists():
        return
    from .backup import is_secret
    from .settings_schema import schema

    path = folder / "gui-settings.json"
    shared, own = _read(cache_path("gui-settings.json")), _read(path)
    known = schema((), ())
    copy = {
        key: value
        for key, value in split_settings(shared)[1].items()
        if key not in _PLACES and not is_secret(key)
        # An unknown string could be a path.
        and (key in known or key == "brand" or isinstance(value, (bool, int, float)))
    }
    write_json_atomic(path, {**copy, **own})
    write_json_atomic(marker, {"at": int(time.time())})
