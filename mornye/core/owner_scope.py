"""Which library paths a caller may be shown.

`player_library` and `local_scan_cache` are shared by every account, so in
multi-user `--web` anything read from them is filtered to the caller's own
download folder.
"""

from __future__ import annotations

import os
from collections.abc import Callable


def owner_filter(owner: str, download_dir: str) -> Callable[[str], bool]:
    """A test for "may `owner` see this path". Everything in single-user
    mode (no owner); otherwise only what is inside `download_dir`. Lexical,
    so it costs no disk access per path: a caller about to *open* a file
    passes its real path."""
    if not owner:
        return lambda path: True

    def norm(path: str) -> str:
        return os.path.normcase(os.path.normpath(path))

    prefixes = tuple(
        norm(root).rstrip(os.sep) + os.sep
        for root in (download_dir, os.path.realpath(download_dir))
    )
    return lambda path: norm(path).startswith(prefixes)
