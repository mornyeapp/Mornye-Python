"""core/m3u_library.py — the M3U files in the library folders.

The library scans hand over the playlists they meet while listing a folder;
their entries are kept here, read again only when a file changes, and shown as
read-only playlists (api_mixins/file_playlists.py). The files themselves are
only ever read. Like player_library, rows are shared by every account and
database errors are swallowed.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

from . import db
from .m3u_source import iter_entries

logger = logging.getLogger(__name__)

MAX_BYTES = 5_000_000
MAX_ENTRIES = 10_000


def parse(data: bytes) -> list[dict[str, Any]]:
    """The entries of an M3U file; [] for an HLS stream's."""
    bom16 = data.startswith((b"\xff\xfe", b"\xfe\xff"))
    try:
        text = data.decode("utf-16" if bom16 else "utf-8-sig")
    except UnicodeDecodeError:
        text = data.decode("cp1252", errors="replace")
    if any(line.lstrip().startswith("#EXT-X-") for line in text.splitlines()):
        return []
    entries: list[dict[str, Any]] = []
    for _number, location, inf, _artist, _album in iter_entries(text):
        duration_ms, artist, title = inf or (0, "", "")
        entries.append(
            {
                "location": location,
                "artist": artist,
                "title": title,
                "duration_s": duration_ms / 1000,
            }
        )
        if len(entries) >= MAX_ENTRIES:
            break
    return entries


def update(
    root: str,
    found: Iterable[Path],
    has_music: bool,
    approved: Callable[[str], bool] | None = None,
) -> None:
    """Keeps the rows of `root` in step with `found`, the M3U files a walk of
    it met. A walk that found nothing at all (a share that stopped answering)
    drops nothing. A file is opened only if `approved` accepts its real path;
    by default it must be inside `root`."""
    paths = {str(path) for path in found}
    if not paths and not has_music:
        return
    base = Path(root)
    if approved is None:
        real_root = Path(os.path.realpath(root))

        def approved(real: str) -> bool:
            return Path(real).is_relative_to(real_root)

    try:
        known = {
            r["path"]: (r["mtime_ns"], r["size"])
            for r in db.connection().execute(
                "SELECT path, mtime_ns, size FROM m3u_playlists"
            )
        }
        changed = []
        for path in paths:
            try:
                real = os.path.realpath(path)
                if not approved(real):
                    continue
                st = os.stat(real)
                # Not the root: nested folders would read it at every scan.
                if known.get(path) == (st.st_mtime_ns, st.st_size):
                    continue
                data = b""
                if st.st_size <= MAX_BYTES:
                    data = Path(real).read_bytes()
            except Exception:
                logger.debug("[m3u] could not read %s", path, exc_info=True)
                continue
            try:
                entries = parse(data)
            except Exception:  # not a playlist after all: none of its entries
                logger.debug("[m3u] could not parse %s", path, exc_info=True)
                entries = []
            changed.append((path, root, st.st_mtime_ns, st.st_size, db.dumps(entries)))
        gone = [
            (path,)
            for path in known
            if path not in paths and Path(path).is_relative_to(base)
        ]
        with db.transaction() as conn:
            conn.executemany("DELETE FROM m3u_playlists WHERE path = ?", gone)
            for row in changed:
                try:
                    conn.execute(
                        "INSERT OR REPLACE INTO m3u_playlists (path, root,"
                        " mtime_ns, size, entries) VALUES (?, ?, ?, ?, ?)",
                        row,
                    )
                except (UnicodeError, ValueError):  # a name SQLite cannot hold
                    logger.debug("[m3u] could not keep %r", row[0], exc_info=True)
    except Exception:
        logger.debug("[m3u] could not update %s", root, exc_info=True)


def stored() -> list[tuple[str, str, list[dict[str, Any]]]]:
    """(path, root, entries) of every M3U file kept."""
    rows = db.connection().execute(
        "SELECT path, root, entries FROM m3u_playlists ORDER BY path"
    )
    return [(r["path"], r["root"], db.loads(r["entries"], None) or []) for r in rows]
