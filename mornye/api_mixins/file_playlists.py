"""api_mixins/file_playlists.py — M3U files as read-only playlists.

The entries core/m3u_library.py keeps are matched against the library rows in
memory: no disk access per entry. Deliberately not stored in player_playlists,
which Mornye Link watches and would send to paired phones.
"""

from __future__ import annotations

import hashlib
import logging
import os
import posixpath
import re
import unicodedata
from collections.abc import Callable, Iterable
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import unquote, urlsplit

from ..core import m3u_library, player_playlists
from ..core.network_paths import resolve_library_path
from ..core.owner_scope import owner_filter
from .player_playlists import (
    _PLACEHOLDER_NAMES,
    _artist_names,
    _norm_title,
    _title_and_artist,
)

logger = logging.getLogger(__name__)
_DRIVE = re.compile(r"^[A-Za-z]:")


def _fold(text: str) -> str:
    return unicodedata.normalize("NFC", text.casefold())


def _norm(path: str) -> str:
    return posixpath.normpath(path.replace("\\", "/"))


def _parts(path: str) -> list[str]:
    """The folder and file names of `path`, without drive, "." and ".."."""
    return [
        part
        for part in _fold(_norm(path)).split("/")
        if part not in ("", ".", "..") and not _DRIVE.fullmatch(part)
    ]


def _locations(location: str) -> list[str]:
    """The paths an entry may mean, the literal one first; [] for a web one
    or one that cannot be parsed."""
    low = location.lower()
    if low.startswith("file://"):
        try:
            url = urlsplit(location)
        except ValueError:
            return []
        path = unquote(url.path)
        if url.netloc not in ("", "localhost"):
            path = f"//{url.netloc}{path}"
        elif _DRIVE.match(path[1:]):
            path = path[1:]
        return [path]
    if "://" in low or low.startswith("spotify:"):
        return []
    return list(dict.fromkeys([location, unquote(location)]))


def _absolute(path: str) -> bool:
    return path.startswith("/") or bool(_DRIVE.match(path))


class _PathIndex:
    def __init__(self, paths: Iterable[str]) -> None:
        self.exact: dict[str, str] = {}
        self.folded: dict[str, list[str]] = {}
        #: "parent/name" and longer endings -> the only file with it, or None.
        self.suffixes: dict[str, str | None] = {}
        for path in paths:
            key = _norm(path)
            self.exact[key] = path
            self.folded.setdefault(_fold(key), []).append(path)
            parts = _parts(path)
            for size in range(2, len(parts) + 1):
                suffix = "/".join(parts[-size:])
                self.suffixes[suffix] = None if suffix in self.suffixes else path

    def find(
        self,
        location: str,
        folder: str,
        agrees: Callable[[str, int], bool] = lambda path, size: True,
    ) -> str | None:
        """The library file at `location`, written in an M3U in `folder`. A
        wrong song is worse than a missing one: only a path written on another
        computer is matched by its ending, and only if `agrees` accepts the
        file and how many parts of its path are the same."""
        written = [p.replace("\\", "/") for p in _locations(location)]
        anchored = [_norm(p if _absolute(p) else f"{folder}/{p}") for p in written]
        for path in anchored:
            if path in self.exact:
                return self.exact[path]
        for path in anchored:
            hits = self.folded.get(_fold(path), [])
            if len(hits) == 1:
                return hits[0]
        for path in filter(_absolute, written):
            parts = _parts(path)
            # The longest ending of the path that the library has.
            for size in range(len(parts), 1, -1):
                suffix = "/".join(parts[-size:])
                if suffix in self.suffixes:
                    hit = self.suffixes[suffix]
                    if hit and agrees(hit, size):
                        return hit
                    break
        return None


def _agrees(entry: dict[str, Any], track: dict[str, Any]) -> bool:
    """False when the entry's #EXTINF says it is another song."""
    title, artist = _title_and_artist(track)
    said, have = _norm_title(entry["title"]), _norm_title(title)
    if said and have and said != have:
        return False
    named, known = _artist_names(entry["artist"]), _artist_names(artist)
    if named and known and not named & known:
        return False
    wanted, seconds = entry["duration_s"], track.get("duration_s")
    return not (wanted and seconds and abs(seconds - wanted) > 5)


def _allows(entry: dict[str, Any], rows: dict[str, Any], path: str, size: int) -> bool:
    """Two equal parts, such as "CD1/01 - Intro.mp3", are too common to be
    enough: the #EXTINF must name the title and the artist too."""
    if size < 3:
        title, artist = _title_and_artist(rows[path])
        names = _artist_names(entry["artist"]) & _artist_names(artist)
        if not names or _norm_title(entry["title"]) != _norm_title(title):
            return False
    return _agrees(entry, rows[path])


def _by_tags(library: Any, entry: dict[str, Any]) -> str | None:
    """The only library file with the #EXTINF title and artist; finds a song
    a reorganize moved."""
    title = _norm_title(entry["title"])
    artists = _artist_names(entry["artist"])
    if not title or title in _PLACEHOLDER_NAMES or not artists:
        return None
    hits = [
        track["path"]
        for track, names in library.by_title.get(title, [])
        if artists & names and _agrees(entry, track)
    ]
    return hits[0] if len(hits) == 1 else None


def _under_folders(folders: list[str]) -> Callable[[str], bool]:
    """Whether a path is inside one of the library's folders as the page lists
    them. A share that is not mounted cannot be placed: then nothing is left
    out."""
    bases = []
    for folder in folders:
        local, error = resolve_library_path(str(folder), auto_mount=False)
        if error:
            return lambda path: True
        bases.append(Path(os.path.normpath(local)))
    return lambda path: any(
        Path(os.path.normpath(path)).is_relative_to(base) for base in bases
    )


class FilePlaylistsMixin:
    if TYPE_CHECKING:
        owner: str
        download_dir: str
        log: Any
        _is_approved_path: Any
        _library_match_index: Any  # api_mixins/player_playlists.py

    def get_file_playlists(self, folders: list[str] | None = None) -> dict:
        """The library folders' M3U files: name, path under its folder, the
        library songs found and how many entries were not. `folders` are the
        library's folders now: files outside them are left out."""
        try:
            return {"status": "ok", "playlists": self._file_playlists(folders)}
        except Exception as e:
            self.log(f"[player] could not read the M3U playlists: {e}", "error")
            return {"status": "error", "error": str(e)}

    def _file_playlists(self, folders: list[str] | None) -> list[dict[str, Any]]:
        allowed = owner_filter(
            self.owner, self.download_dir, getattr(self, "account_roots", None)
        )
        listed = _under_folders(folders) if folders is not None else None
        files = [
            f
            for f in m3u_library.stored()
            if allowed(f[0]) and (listed is None or listed(f[0]))
        ]
        if not files:
            return []
        library = self._library_match_index()[1]
        cached = getattr(self, "_path_index_cache", None)
        if cached is None or cached[0] is not library:
            rows = {t["path"]: t for hits in library.by_title.values() for t, _ in hits}
            cached = self._path_index_cache = (library, rows, _PathIndex(sorted(rows)))
        _, rows, index = cached

        def same(paths: Iterable[str]) -> frozenset[str]:
            return frozenset(os.path.normcase(os.path.realpath(p)) for p in paths)

        ordinary: dict[str, list[list[str]]] = {}
        for playlist in player_playlists.list_playlists(self.owner):
            ordinary.setdefault(playlist["name"].casefold(), []).append(
                [t["path"] for t in playlist["tracks"]]
            )

        def listing(path: str, root: str, entries: list) -> dict[str, Any] | None:
            # A folder that cannot be reached has no file to check or open.
            if os.path.lexists(path) and not self._is_approved_path(
                os.path.realpath(path)
            ):
                return None
            folder = _norm(os.path.dirname(path))
            found: list[str] = []
            missing = 0
            for entry in entries:
                agrees = partial(_allows, entry, rows)
                match = index.find(entry["location"], folder, agrees)
                if match is None and _locations(entry["location"]):
                    match = _by_tags(library, entry)
                if match is None:
                    missing += 1
                else:
                    found.append(match)
            found = list(dict.fromkeys(found))
            name = Path(path).stem
            twins = ordinary.get(name.casefold(), [])
            # An M3U Mornye wrote for one of its own playlists.
            if not found or any(same(found) == same(other) for other in twins):
                return None
            return {
                "id": "file:" + hashlib.sha256(os.fsencode(path)).hexdigest()[:16],
                "name": name,
                "path": os.path.relpath(path, root).replace(os.sep, "/"),
                "paths": found,
                "missing": missing,
            }

        out = []
        for path, root, entries in files:
            try:
                shown = listing(path, root, entries)
            except Exception:  # one broken file must not hide the others
                logger.debug("[m3u] could not list %s", path, exc_info=True)
                continue
            if shown:
                out.append(shown)
        return sorted(out, key=lambda p: (p["name"].casefold(), p["path"]))
