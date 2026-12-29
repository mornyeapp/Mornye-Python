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
from collections.abc import Callable
from pathlib import Path

from . import db, player_favorites, player_library, player_playlists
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


def plan_reorganize(root: str | Path, template: str) -> list[dict[str, str]]:
    """The moves needed to bring `root` in line with `template`.

    Each entry: ``{src, dest, status}`` with status "move", "same" (already
    in place) or "conflict" (the destination exists). Paths are absolute.
    """
    root_p = Path(root).resolve()
    error = validate_template(template)
    if error:
        raise ValueError(error)
    if not root_p.is_dir():
        raise ValueError(f"Not a folder: {root_p}")

    plan: list[dict[str, str]] = []
    claimed: set[Path] = set()
    for src in sorted(root_p.rglob("*")):
        if not src.is_file() or src.suffix.lower() not in SUPPORTED_SUFFIXES:
            continue
        if any(part.startswith(".") for part in src.relative_to(root_p).parts):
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


def apply_reorganize(root: str | Path, moves: list[dict[str, str]]) -> list[dict]:
    """Performs the "move" entries of a plan. Re-checks everything: a move
    that would leave `root`, or land on an existing file, is refused."""
    root_p = Path(root).resolve()
    results: list[dict] = []
    touched_dirs: set[Path] = set()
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
            shutil.move(str(src), str(dest))
            for ext in _SIDECARS:
                side = src.with_suffix(ext)
                target = dest.with_suffix(ext)
                try:
                    if side.is_file() and not target.exists():
                        shutil.move(str(side), str(target))
                except OSError as exc:  # the song has moved all the same
                    logger.warning("[reorganize] %s stayed behind: %s", side, exc)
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
) -> Callable[[str], str | None]:
    """Where a path stored before `moves` ran points now, or None.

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
        if parts[-len(rel) :] != rel:
            return new
        return str(Path(*parts[: -len(rel)], Path(new).relative_to(root_p)))

    return new_path


def repoint_references(
    root: str | Path, moves: list[dict[str, str]], results: list[dict]
) -> None:
    """Points the stored library and every account's playlists and favorites
    at the moved files.
    `results` is what :func:`apply_reorganize` answered for `moves`."""
    new_path = _path_mapper(root, moves, results)
    with db.transaction() as conn:
        announce = (
            # First, so the listeners of the others find the new paths.
            player_library.repoint_paths(conn, new_path),
            player_playlists.repoint_paths(conn, new_path),
            player_favorites.repoint_paths(conn, new_path),
        )
    for tell in announce:
        tell()
