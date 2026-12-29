"""Reorganise an existing library into a folder template.

Downloads are placed by the download template; files that are already on disk
(or were downloaded under an older one) stay wherever they were. This plans
and applies the moves that bring a folder in line with a template such as
``{album_artist}/{album}/{track} - {title}``, using each file's own tags.
Nothing is overwritten and nothing leaves the library root.
"""

from __future__ import annotations

import functools
import logging
import os
import re
import shutil
import unicodedata
from collections.abc import Callable, Iterable
from pathlib import Path

from . import (
    db,
    download_log,
    edit_history,
    listening,
    local_autofix,
    personal_home,
    player_favorites,
    player_library,
    player_playlists,
    subsonic,
    upkeep,
)
from .models import sanitize
from .tagger import SUPPORTED_SUFFIXES, read_embedded_tags

logger = logging.getLogger(__name__)

DEFAULT_TEMPLATE = "{album_artist}/{album}/{track} - {title}"
PLACEHOLDERS = (
    "artist",
    "album_artist",
    "album",
    "title",
    "track",
    "disc",
    "year",
    "genre",
    "explicit",
)
_FIELD_RE = re.compile(r"\{(\w+)\}")
#: Files that travel with a track and share its stem.
_SIDECARS = (".lrc", ".mlrc", ".txt")
#: The language of a translation saved as ``<name>.<language>.lrc``, as
#: save_translated_lyrics (api_mixins/music_extras.py) spells it.
_LANGUAGE_RE = re.compile(r"[A-Za-z0-9-]{1,12}")


def validate_template(template: str) -> str | None:
    """None when `template` is usable, else a message saying why not."""
    if not template or not template.strip():
        return "The template is empty"
    unknown = sorted(set(_FIELD_RE.findall(template)) - set(PLACEHOLDERS))
    if unknown:
        return (
            f"Unknown placeholder(s): {', '.join('{' + u + '}' for u in unknown)}. "
            f"Use: {', '.join('{' + p + '}' for p in PLACEHOLDERS)}"
        )
    if ".." in template.replace("\\", "/").split("/") or template.startswith(
        ("/", "\\")
    ):
        return "The template must be a relative path"
    if "{title}" not in template:
        return "The template must contain {title}, or tracks would collide"
    return None


def _num(value: str, width: int) -> str:
    head = (value or "").split("/")[0].strip()
    return head.zfill(width) if head.isdigit() else ""


def _render(template: str, tags: dict[str, str], fallback_title: str) -> str:
    artist = tags.get("ARTIST", "")
    values = {
        "artist": artist,
        "album_artist": tags.get("ALBUMARTIST") or artist,
        "album": tags.get("ALBUM", ""),
        "title": tags.get("TITLE") or fallback_title,
        "track": _num(tags.get("TRACKNUMBER", ""), 2),
        "disc": _num(tags.get("DISCNUMBER", ""), 1),
        "year": (tags.get("DATE") or tags.get("YEAR") or "")[:4],
        "genre": tags.get("GENRE", ""),
        # Same as filename_format's {explicit} (issue #290).
        "explicit": (
            " (Explicit)" if str(tags.get("ITUNESADVISORY", "")).strip() == "1" else ""
        ),
    }
    parts = []
    for segment in template.replace("\\", "/").split("/"):
        rendered = _FIELD_RE.sub(lambda m: values.get(m.group(1), ""), segment)
        # "01 - Title" with no track number would read " - Title".
        rendered = re.sub(r"^\s*[-–.]\s*", "", rendered)
        parts.append(sanitize(rendered, "Unknown"))
    return "/".join(parts)


def _within(folders: Iterable[str | Path]) -> Callable[[Path], bool]:
    """A test for "is this directory one of `folders`, or inside one": by the
    directory on disk, so a disk that ignores case or a symlink makes no
    difference."""
    skipped = []
    for folder in folders:
        try:
            skipped.append(os.stat(folder))
        except OSError:
            continue

    @functools.cache
    def inside(directory: Path) -> bool:
        try:
            here = os.stat(directory)
        except OSError:
            return False
        if any(os.path.samestat(here, other) for other in skipped):
            return True
        return directory != directory.parent and inside(directory.parent)

    return inside if skipped else lambda _directory: False


def plan_reorganize(
    root: str | Path, template: str, exclude: Iterable[str | Path] = ()
) -> list[dict[str, str]]:
    """The moves needed to bring `root` in line with `template`.

    Each entry: ``{src, dest, status}`` with status "move", "same" (already
    in place) or "conflict" (the destination exists). Paths are absolute.
    Nothing inside the `exclude` folders is planned (podcast episodes are stored by path).
    """
    root_p = Path(root).resolve()
    error = validate_template(template)
    if error:
        raise ValueError(error)
    if not root_p.is_dir():
        raise ValueError(f"Not a folder: {root_p}")

    skipped = _within(exclude)
    plan: list[dict[str, str]] = []
    claimed: set[Path] = set()
    for src in sorted(root_p.rglob("*")):
        if not src.is_file() or src.suffix.lower() not in SUPPORTED_SUFFIXES:
            continue
        if any(part.startswith(".") for part in src.relative_to(root_p).parts):
            continue
        if skipped(src.parent):
            continue
        tags = read_embedded_tags(src, include_cover=False).tags
        rel = _render(template, tags, src.stem)
        dest = root_p / (rel + src.suffix.lower())
        if src == dest:
            status = "same"
        elif dest in claimed or dest.exists():
            status = "conflict"
        else:
            status = "move"
            claimed.add(dest)
        plan.append({"src": str(src), "dest": str(dest), "status": status})
    return plan


class _Sidecars:
    """The files of one folder that travel with its songs, matched as a disk
    that ignores case and Unicode form would."""

    def __init__(self, folder: Path) -> None:
        try:
            names = sorted(os.listdir(folder))
        except OSError:
            names = []
        self.songs: dict[str, set[str]] = {}  # folded stem -> stems of audio
        for name in names:
            stem, ext = os.path.splitext(name)
            if ext.lower() in SUPPORTED_SUFFIXES:
                self.songs.setdefault(_fold(stem), set()).add(stem)
        # folded stem -> (name, stem as spelled, what follows the stem)
        self.files: dict[str, list[tuple[str, str, str]]] = {}
        for name in names:
            self.add(name)

    def add(self, name: str) -> None:
        base, ext = os.path.splitext(name)
        ext = ext.lower()
        if ext not in _SIDECARS:
            return
        self.files.setdefault(_fold(base), []).append((name, base, ext))
        # A translation, unless it is the plain .lrc of another song
        # ("Song.2.flac").
        stem, dot, language = base.rpartition(".")
        if (
            ext == ".lrc"
            and dot
            and _LANGUAGE_RE.fullmatch(language)
            and _fold(base) not in self.songs
        ):
            found = self.files.setdefault(_fold(stem), [])
            found.append((name, stem, f".{language}.lrc"))

    def of(self, stem: str) -> list[tuple[str, str]]:
        """``(name, what follows the stem)`` of the sidecars of song `stem`,
        those spelled exactly like it first. Where two songs differ only in
        case or form, only the exact ones."""
        alone = len(self.songs.get(_fold(stem), ())) < 2
        found = sorted(self.files.get(_fold(stem), ()), key=lambda f: f[1] != stem)
        return [(name, tail) for name, spelt, tail in found if alone or spelt == stem]


def apply_reorganize(root: str | Path, moves: list[dict[str, str]]) -> list[dict]:
    """Performs the "move" entries of a plan. Re-checks everything: a move
    that would leave `root`, or land on an existing file, is refused.

    A moved entry may carry ``warning`` (a sidecar stayed behind) and
    ``restamped`` (see edit_history.repoint_paths)."""
    root_p = Path(root).resolve()
    results: list[dict] = []
    touched_dirs: set[Path] = set()
    # Read before a folder's first move, while its songs are all still there.
    sidecars: dict[Path, _Sidecars] = {}
    for move in moves:
        src, dest = Path(move["src"]).resolve(), Path(move["dest"]).resolve()
        res = {"src": str(src), "dest": str(dest), "success": False}
        try:
            if not (src.is_relative_to(root_p) and dest.is_relative_to(root_p)):
                raise ValueError("Outside the library folder")
            if not src.is_file():
                raise ValueError("Source no longer exists")
            if dest.exists():
                raise ValueError("A file already exists at the destination")
            dest.parent.mkdir(parents=True, exist_ok=True)
            if src.parent not in sidecars:
                sidecars[src.parent] = _Sidecars(src.parent)
            before = src.stat()
            shutil.move(str(src), str(dest))
            try:
                after = dest.stat()
                if after.st_mtime_ns != before.st_mtime_ns:
                    res["restamped"] = (
                        before.st_mtime_ns,
                        after.st_mtime_ns,
                        before.st_size,
                    )
            except OSError:
                pass  # unreadable now: its edits are not restamped
            stayed = []
            arrived = sidecars.get(dest.parent)
            if arrived is not None:  # a later move of this run may name it
                arrived.songs.setdefault(_fold(dest.stem), set()).add(dest.stem)
            for name, tail in sidecars[src.parent].of(src.stem):
                side = src.with_name(name)
                target = dest.with_name(dest.stem + tail)
                try:
                    if not side.is_file():
                        continue
                    if target.exists():
                        stayed.append(f"{side.name} (already at the destination)")
                    else:
                        shutil.move(str(side), str(target))
                        if arrived is not None:
                            arrived.add(target.name)
                except OSError as exc:  # the song has moved all the same
                    logger.warning("[reorganize] %s stayed behind: %s", side, exc)
                    stayed.append(f"{side.name} ({exc.strerror or exc})")
            if stayed:
                res["warning"] = f"Left behind: {', '.join(stayed)}"
            touched_dirs.add(src.parent)
            res["success"] = True
        except Exception as exc:
            res["error"] = str(exc)
        results.append(res)

    # Tidy up folders the moves emptied, never the root itself.
    for directory in sorted(touched_dirs, key=lambda d: len(d.parts), reverse=True):
        d = directory
        while d != root_p and d.is_relative_to(root_p):
            try:
                d.rmdir()
            except OSError:
                break
            d = d.parent

    listings: dict[Path, tuple[set[str], dict[str, list[str]]]] = {}
    for res in results:
        if res["success"]:
            res["dest"] = str(_on_disk(root_p, Path(str(res["dest"])), listings))
    return results


def _fold(name: str) -> str:
    return unicodedata.normalize("NFC", name).casefold()


def _on_disk(
    root: Path,
    path: Path,
    listings: dict[Path, tuple[set[str], dict[str, list[str]]]],
) -> Path:
    """`path` spelled below `root` as its folders list it, which is what a
    scan yields: a disk that ignores case or Unicode form (macOS) keeps the
    spelling a folder already had. `listings` caches each folder read."""
    spelled = root
    for part in path.relative_to(root).parts:
        try:
            if spelled not in listings:
                names = set(os.listdir(spelled))
                folded: dict[str, list[str]] = {}
                for name in names:
                    folded.setdefault(_fold(name), []).append(name)
                listings[spelled] = names, folded
            names, folded = listings[spelled]
            if part not in names:
                part = next(
                    (
                        name
                        for name in folded.get(_fold(part), [])
                        if os.path.samefile(spelled / name, spelled / part)
                    ),
                    part,
                )
        except OSError:
            pass  # unreadable: keep the spelling asked for
        spelled /= part
    return spelled


def _path_mapper(
    root: str | Path, moves: list[dict[str, str]], results: list[dict]
) -> tuple[Callable[[str], str | None], Callable[[str], bool], dict[str, str]]:
    """Three views of what `moves` did to stored paths: where one stored before
    them points now (None: it stays); whether one is at a path a moved file
    took over, so is about a file that is gone; and every old to new found
    by the first, filled in as it is asked.

    A stored path is spelled as the library scan found it, which under a
    symlinked folder is neither the plan's spelling nor the resolved one, so
    it is matched resolved and keeps its own leading folders.
    """
    root_p = Path(root).resolve()
    final: dict[str, str] = {}  # resolved path before the run -> after it
    holder: dict[str, str] = {}  # where a moved file is now -> where it was
    given_src: dict[str, str] = {}
    for move, result in zip(moves, results, strict=True):
        if not result["success"]:
            continue
        src = result["src"]
        original = holder.pop(src, src)
        final[original] = result["dest"]
        # By the spelling asked for, which a later move of this file names.
        holder[str(Path(move["dest"]).resolve())] = original
        given_src[move["src"]] = src
    names = {Path(path).name for path in (*final, *given_src)}
    taken = set(final.values())
    taken_names = {Path(path).name for path in taken}
    found: dict[str, str] = {}

    @functools.cache
    def new_path(stored: str) -> str | None:
        # The name check spares a disk lookup for every other stored song.
        if player_playlists.is_remote(stored) or Path(stored).name not in names:
            return None
        old = given_src.get(stored) or os.path.realpath(stored)
        new = final.get(old)
        if new is None or new == old:
            return None
        rel = Path(old).relative_to(root_p).parts
        parts = Path(stored).parts
        if parts[-len(rel) :] == rel:
            new = str(Path(*parts[: -len(rel)], Path(new).relative_to(root_p)))
        found[stored] = new
        return new

    def replaced(stored: str) -> bool:
        if player_playlists.is_remote(stored) or Path(stored).name not in taken_names:
            return False
        real = os.path.realpath(stored)
        return real in taken and real not in final

    return new_path, replaced, found


def _spellings(
    root: str | Path, moves: list[dict[str, str]], results: list[dict]
) -> list[str]:
    """The moved files as the plan, the disk and `root` as given spell them."""
    root_p = Path(root).resolve()
    spellings = [move["src"] for move in moves]
    for result in results:
        if result["success"]:
            src = Path(result["src"])
            spellings += [str(src), str(Path(root) / src.relative_to(root_p))]
    return spellings


def page_paths(
    root: str | Path,
    moves: list[dict[str, str]],
    results: list[dict],
    allowed: Callable[[str], bool],
) -> dict[str, str]:
    """Old to new path of the moved files, in every spelling a page may hold:
    the resolved one, the one under `root` as given and those of the stored
    library that the caller may see (`allowed`: another account's spelling of
    a shared folder is not theirs to know). Call before
    :func:`repoint_references`, which rewrites the library."""
    new_path, _replaced, _found = _path_mapper(root, moves, results)
    spellings = _spellings(root, moves, results)
    try:
        rows = db.connection().execute("SELECT path FROM player_library").fetchall()
        spellings += [row["path"] for row in rows if allowed(row["path"])]
    except Exception:
        logger.debug("[reorganize] could not read the library", exc_info=True)
    return {old: new for old in spellings if (new := new_path(old))}


def repoint_references(
    root: str | Path, moves: list[dict[str, str]], results: list[dict]
) -> None:
    """Points everything stored by path, for every account, at the moved
    files: library, playlists, favorites, download history, listening record,
    resume position, pin covers, edit history, upkeep checks and what
    Subsonic clients keep. All or nothing.
    `results` is what :func:`apply_reorganize` answered for `moves`."""
    new_path, replaced, found = _path_mapper(root, moves, results)
    restamped = {
        os.path.realpath(r["dest"]): r["restamped"] for r in results if "restamped" in r
    }
    with db.transaction() as conn:
        # Both read the library rows before they move.
        upkeep.repoint_paths(conn, new_path, replaced, restamped)
        ids = {
            subsonic.song_id(row["path"]): subsonic.song_id(new)
            for row in conn.execute("SELECT path FROM player_library").fetchall()
            if (new := new_path(row["path"]))
        }
        announce = (
            # First, so the listeners of the others find the new paths.
            player_library.repoint_paths(conn, new_path),
            player_playlists.repoint_paths(conn, new_path),
            player_favorites.repoint_paths(conn, new_path),
        )
        download_log.repoint_paths(conn, new_path)
        listening.repoint_paths(conn, new_path)
        personal_home.repoint_paths(conn, new_path)
        forget_covers = edit_history.repoint_paths(conn, new_path, replaced, restamped)
        subsonic.repoint_ids(conn, ids)

    def marks() -> None:
        # The auto-fix marks are files, which cannot be listed by path: every
        # spelling met above is asked for.
        for spelling in _spellings(root, moves, results):
            new_path(spelling)
        local_autofix.repoint_marks(found, restamped)

    # All stored by now: what fails from here on must not say otherwise.
    for after in (*announce, forget_covers, marks):
        try:
            after()
        except Exception:
            logger.warning("[reorganize] a step after storing failed", exc_info=True)
