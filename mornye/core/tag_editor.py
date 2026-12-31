"""Manual tag editing for a single local audio file.

The automatic path (`local_processor.retag_local_file_async`) writes a matched
track's metadata over a file through the same `write_changes_async`. This is the other half: change exactly
the fields the user typed, keep every other tag, the cover and the lyrics as
they are, and put the original back if the write fails.
"""

from __future__ import annotations

import asyncio
import filecmp
import logging
import os
import shutil
import stat
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from .errors import ErrorKind, MornyeError
from .tagger import (
    COVER_CHANGE,
    LYRICS_CHANGE,
    SUPPORTED_SUFFIXES,
    _write_tags_async,
    fit_cover,
    merge_native_tags,
    open_native_tags,
    read_embedded_tags,
)

logger = logging.getLogger(__name__)

#: The fields the editor shows, in display order. Anything else a file carries
#: (ReplayGain, MusicBrainz ids, label…) is preserved untouched.
EDITABLE_FIELDS: tuple[str, ...] = (
    "TITLE",
    "ARTIST",
    "ALBUM",
    "ALBUMARTIST",
    "DATE",
    "GENRE",
    "TRACKNUMBER",
    "DISCNUMBER",
    "COMPOSER",
    "ISRC",
    "COPYRIGHT",
)


def _as_jpeg(data: bytes) -> bytes:
    """The writers label every embedded cover image/jpeg, so anything else
    (a PNG or WebP the user picked) is converted first."""
    if data[:2] == b"\xff\xd8":
        return data
    import io

    from PIL import Image

    with Image.open(io.BytesIO(data)) as img:
        out = io.BytesIO()
        img.convert("RGB").save(out, format="JPEG", quality=92)
    return out.getvalue()


@dataclass
class FileTags:
    path: str
    tags: dict[str, str] = field(default_factory=dict)
    lyrics: str = ""
    cover: bytes | None = None
    cover_mime: str = "image/jpeg"
    multi: dict[str, list[str]] = field(default_factory=dict)


def read_file_tags(path: str | Path) -> FileTags:
    """The tags, lyrics and cover of `path` as the editor will show them."""
    p = Path(path)
    if not p.is_file():
        raise MornyeError(ErrorKind.FILE_IO, f"File not found: {p}")
    if p.suffix.lower() not in SUPPORTED_SUFFIXES:
        raise MornyeError(ErrorKind.FILE_IO, f"Unsupported file type: {p.suffix}")
    emb = read_embedded_tags(p, include_cover=True)
    return FileTags(
        path=str(p),
        tags=dict(emb.tags),
        lyrics=emb.lyrics or "",
        cover=emb.cover_data,
        cover_mime=emb.cover_mime or "image/jpeg",
        multi=dict(emb.multi),
    )


#: Numbers whose total may ride in the number itself ("3/12").
_NUMBER_TOTALS = (("TRACKNUMBER", "TRACKTOTAL"), ("DISCNUMBER", "DISCTOTAL"))


def keep_number_totals(
    current: dict[str, str],
    tags: dict[str, str],
    edited: set[str] | frozenset = frozenset(),
) -> dict[str, str]:
    """A track or disc number written alone keeps the total it had.

    A file may carry its total inside the number (``TRACKNUMBER=3/12``) with
    no TRACKTOTAL of its own; writing ``4`` over it would drop the 12. As
    Mornye mobile 5.4.5 does when a connected device sends a new number
    ("a track or disc number from a connected device keeps its total"), the
    total moves to its own tag. A total the edit names itself is left as
    the edit says."""
    for number, total in _NUMBER_TOTALS:
        new = str(tags.get(number, "")).strip()
        old = str(current.get(number, "")).strip()
        if not new or new == old or "/" in new or total in edited:
            continue
        if str(tags.get(total, "")).strip() or "/" not in old:
            continue
        had = old.split("/", 1)[1].strip()
        if had.isdigit() and int(had) > 0:
            tags[total] = had
    return tags


async def save_file_tags_async(
    path: str | Path,
    edits: dict[str, str],
    *,
    lyrics: str | None = None,
    cover: bytes | None = None,
    remove_cover: bool = False,
    backup: bool = True,
) -> None:
    """Writes `edits` over the tags `path` already has.

    An empty value removes that tag. `lyrics=None` keeps the embedded lyrics,
    `""` removes them. `cover` replaces the artwork; `remove_cover` drops it.
    """
    p = Path(path)
    current = await asyncio.to_thread(read_file_tags, p)

    tags = dict(current.tags)
    edited: set[str] = set()
    for key, value in (edits or {}).items():
        key = str(key).strip().upper()
        if not key:
            continue
        edited.add(key)
        value = str(value).strip()
        if value == current.tags.get(key, "").strip():
            continue  # sent back as it is: the file's own values stay
        if value:
            tags[key] = value
        else:
            tags.pop(key, None)
    keep_number_totals(current.tags, tags, edited)

    new_lyrics = current.lyrics if lyrics is None else lyrics
    cover_data = current.cover
    if remove_cover:
        cover_data = None
    elif cover:
        try:
            cover = await asyncio.to_thread(_as_jpeg, cover)
        except Exception as exc:
            raise MornyeError(
                ErrorKind.FILE_IO, f"The cover image could not be read: {exc}"
            ) from exc
        fitted = await asyncio.to_thread(fit_cover, cover)
        if fitted is None:
            raise MornyeError(
                ErrorKind.FILE_IO, "The cover image is too large to embed"
            )
        cover_data = fitted

    await write_changes_async(p, tags, cover_data, new_lyrics or None, backup)


async def write_changes_async(
    p: Path,
    tags: dict[str, str],
    cover_data: bytes | None,
    lyrics: str | None,
    backup: bool,
    multi: dict[str, list[str]] | None = None,
) -> None:
    """Gives `p` these tags, cover and lyrics. Only what differs from the
    file is written; every other native entry stays as it was. `multi` (an
    undo) holds all the values of the tags that had several. The original is
    put back when the write fails."""
    current = await asyncio.to_thread(read_file_tags, p)
    changed = {
        key
        for key in {*current.tags, *tags}
        if current.tags.get(key, "") != tags.get(key, "")
        or (multi is not None and current.multi.get(key) != multi.get(key))
    }
    if (lyrics or "") != current.lyrics:
        changed.add(LYRICS_CHANGE)
    if cover_data != current.cover:
        changed.add(COVER_CHANGE)
    if not changed:
        return
    try:
        original = await asyncio.to_thread(open_native_tags, p)
    except Exception as exc:
        raise MornyeError(
            ErrorKind.FILE_IO,
            f"Could not read the tags of {p.name}, so it was left as it is: {exc}",
            cause=exc,
        ) from exc

    backup_path: Path | None = None
    try:
        # The format writer replaces every tag, so it works on a copy; the
        # merge takes what changed from it and writes the file once.
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
            copy = Path(folder) / f"tags{p.suffix.lower()}"
            await asyncio.to_thread(shutil.copyfile, p, copy)
            await _write_tags_async(
                copy,
                dict(tags),
                cover_data,
                lyrics,
                "",
                # An undo that knows the values does not split names on commas.
                multi is None,
                copy.suffix,
                None,
            )
            written = await asyncio.to_thread(open_native_tags, copy)
        if backup:
            target = p.with_suffix(p.suffix + ".bak")
            n = 1
            while target.exists():
                target = p.with_suffix(f"{p.suffix}.bak.{n}")
                n += 1
            await asyncio.to_thread(shutil.copy2, p, target)
            backup_path = target  # only a complete copy is ever put back
        await asyncio.to_thread(
            merge_native_tags,
            original,
            written,
            p,
            changed,
            tags,
            cover_data,
            multi or {},
        )
    except Exception as exc:
        logger.warning("[tag_editor] write failed for %s: %s", p.name, exc)
        if backup_path and backup_path.exists():
            await asyncio.to_thread(_put_back, backup_path, p, exc)
        if isinstance(exc, MornyeError):
            raise
        raise MornyeError(
            ErrorKind.FILE_IO, f"Failed to write tags to {p.name}: {exc}", cause=exc
        ) from exc

    if backup_path and backup_path.exists():
        try:
            await asyncio.to_thread(backup_path.unlink)
        except OSError:  # a stray .bak is harmless
            logger.debug("[tag_editor] could not remove %s", backup_path)


def _put_back(backup: Path, p: Path, cause: Exception) -> None:
    """Gives `p` its original back after a failed write and removes `backup`.
    A file that was not changed (a read-only one) is not written again."""
    try:
        same = filecmp.cmp(backup, p, shallow=False)
    except OSError:
        same = False
    if not same:
        try:
            shutil.copy2(backup, p)
        except OSError:
            raise MornyeError(
                ErrorKind.FILE_IO,
                f"Failed to write tags to {p.name}, and the original could not be "
                f"put back: it is kept as {backup.name}. ({cause})",
                cause=cause,
            ) from cause
    try:
        # The copy took the read-only mark with it, which Windows obeys.
        os.chmod(backup, backup.stat().st_mode | stat.S_IWRITE)
        backup.unlink()
    except OSError:  # a stray .bak is harmless
        logger.debug("[tag_editor] could not remove %s", backup)


async def restore_file_tags_async(
    path: str | Path,
    tags: dict[str, str],
    lyrics: str,
    cover: bytes | None,
    multi: dict[str, list[str]] | None = None,
) -> None:
    """Puts back exactly the tags, lyrics and cover `path` had (an undo,
    core/edit_history.py): every tag not in `tags` is removed, and the
    cover is written as it was, not re-encoded."""
    p = Path(path)
    if not p.is_file():
        raise MornyeError(ErrorKind.FILE_IO, f"File not found: {p}")
    await write_changes_async(p, dict(tags), cover, lyrics or None, True, multi)
