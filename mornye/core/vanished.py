"""Whether a playlist's file is really gone, or only out of reach.

A drive not plugged in or a share not mounted makes every file of it look
deleted. A file counts as gone only when the library folders holding it, and
the nearest folder above it that is still there, can be read and have
something in them.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from typing import Any

from . import cue_play, network_library


def _has_files(folder: str) -> bool:
    """An unmounted share leaves its mount point behind, empty."""
    try:
        with os.scandir(folder) as entries:
            return any(not e.name.startswith(".") for e in entries)
    except OSError:
        return False


def _holds(folder: str, path: str) -> bool:
    path = os.path.normcase(os.path.normpath(path))
    return any(
        path.startswith(os.path.normcase(os.path.normpath(f)).rstrip(os.sep) + os.sep)
        for f in (folder, os.path.realpath(folder))
    )


def state(path: str, folders: Any, approved: Callable[[str], bool]) -> str:
    """ "gone", "there" or "offline" for a file of the library's `folders`;
    "" for anything this cannot tell about (not downloaded, on the network or
    a phone, a CUE track, outside the folders or what the caller may use)."""
    if (
        path.startswith(("remote:", "phone://"))
        or network_library.is_remote(path)
        or cue_play.parse_cue_track_path(path) is not None
        or not approved(path)
    ):
        return ""
    roots = [
        f
        for f in (folders if isinstance(folders, list) else [])
        if isinstance(f, str) and f and "://" not in f and _holds(f, path)
    ]
    if not roots:
        return ""
    if not all(approved(f) and _has_files(f) for f in roots):
        return "offline"
    try:
        os.stat(path)
    except FileNotFoundError:
        # A share mounted inside the folder leaves its own empty mount point.
        parent = os.path.dirname(path)
        while not os.path.exists(parent) and os.path.dirname(parent) != parent:
            parent = os.path.dirname(parent)
        return "gone" if _has_files(parent) else "offline"
    except OSError:
        return "offline"
    return "there"
