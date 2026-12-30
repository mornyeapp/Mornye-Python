"""One writer of a file's tags at a time.

Accounts share files, and a write reads them first: two at once would lose
one. Each file has its own lock, so one stuck on a NAS holds up no other.

Taken by threads, never on an event loop, and before edit_history's cover
lock, never while holding it.
"""

from __future__ import annotations

import os
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

#: path key -> [lock, how many hold or wait for it]; empty when nobody does.
_locks: dict[str, list] = {}
_guard = threading.Lock()


@contextmanager
def file_lock(
    path: str | Path, cancel: threading.Event | None = None
) -> Iterator[bool]:
    """Holds the right to write `path`. Yields False, without it, when
    `cancel` is set while waiting. A thread that holds it may take it again."""
    # Case folded everywhere: two files sharing a lock only wait, needlessly.
    key = os.path.realpath(path).casefold()
    with _guard:
        entry = _locks.setdefault(key, [threading.RLock(), 0])
        entry[1] += 1
    held = False
    try:
        while not (held := entry[0].acquire(timeout=0.1)):
            if cancel is not None and cancel.is_set():
                break
        yield held
    finally:
        if held:
            entry[0].release()
        with _guard:
            entry[1] -= 1
            if not entry[1]:
                del _locks[key]
