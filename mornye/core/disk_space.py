"""Free disk space, checked before a track is downloaded."""

from __future__ import annotations

import shutil
from pathlib import Path

#: Below this much free space a download is not started.
MIN_FREE_BYTES = 200 * 1024 * 1024
_MESSAGE = "Not enough disk space in "


def free_bytes(folder: str | Path) -> int | None:
    """Free space where `folder` is, or would be created; None if unknown."""
    path = Path(folder).absolute()
    try:
        while not path.exists() and path != path.parent:
            path = path.parent
        usage = shutil.disk_usage(path)
    except OSError:
        return None
    # Some network and FUSE mounts report no size at all.
    return usage.free if usage.total else None


def low_space_message(folder: str | Path) -> str | None:
    """Why nothing should be downloaded into `folder`, or None to go ahead.

    Blocking (the folder can be on a network mount): run it off the loop.
    """
    free = free_bytes(folder)
    if free is None or free >= MIN_FREE_BYTES:
        return None
    return f"{_MESSAGE}{folder}: {free // (1024 * 1024)} MB free"


def is_low_space_message(message: str | None) -> bool:
    return str(message or "").startswith(_MESSAGE)
