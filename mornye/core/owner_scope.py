"""Which library paths a caller may be shown.

`player_library` and `local_scan_cache` are shared by every account, so in
multi-user `--web` anything read from them is filtered to the caller's own
download folder and the folders the operator shares (MornyeAPI.account_roots).
"""

from __future__ import annotations

import os
from collections.abc import Callable, Iterable


def owner_filter(
    owner: str,
    download_dir: str,
    roots: Iterable[str | os.PathLike[str]] | None = None,
) -> Callable[[str], bool]:
    """A test for "may `owner` see this path". Everything in single-user
    mode (no owner); otherwise only what is inside `roots`, or inside
    `download_dir` when the account has no `roots` of its own. Lexical,
    so it costs no disk access per path: a caller about to *open* a file
    passes its real path."""
    if not owner:
        return lambda path: True

    def norm(path: str) -> str:
        return os.path.normcase(os.path.normpath(path))

    prefixes = tuple(
        norm(root).rstrip(os.sep) + os.sep
        for folder in ([download_dir] if roots is None else roots)
        for root in (os.fspath(folder), os.path.realpath(folder))
    )
    return lambda path: norm(path).startswith(prefixes)
