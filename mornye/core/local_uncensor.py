"""Put censored words back into the lyrics a local file already has.

The embedded lyrics and the ``.lrc`` / ``.mlrc`` next to the file are looked
up on the lyrics providers (core/lyrics.py) and only the masked words are
rewritten (core/lyrics_uncensor.py). The lyrics field is edited in place with
mutagen, not through the tag writers, so every other tag, the cover and the
tag format stay as they are. Nothing is written when no word was found.

Files are changed in place with a backup held until the write has succeeded,
as core/tag_editor.py does: a symlink stays a link, and owner, permissions and
extended attributes stay the file's own (hard links see the same change).

The embedded change can be undone from Edit History (the caller records it),
which puts back the lyrics alone, through :func:`write_lyrics`. A sidecar
cannot be, so the one it replaces is kept as ``<name>.bak``.
"""

from __future__ import annotations

import asyncio
import contextlib
import filecmp
import logging
import os
import shutil
import stat
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from . import db
from . import local_autofix as af
from .local_scanner import is_clean_advisory
from .lyric_tags import sidecar_files
from .lyrics import restore_censored_async
from .lyrics_uncensor import count_masks, is_clean_edition
from .output_lock import output_path_lock
from .tag_lock import file_lock
from .tagger import _LYRICS_TAGS

logger = logging.getLogger(__name__)

#: Lyrics keys of MP4 and ASF files, next to the Vorbis and APEv2 names.
_OTHER_LYRICS_KEYS = ("\xa9lyr", "WM/Lyrics")


@dataclass
class Outcome:
    file_path: str
    #: "restored", "nothing" or "failed".
    status: str
    words: int = 0
    #: Masked words still there.
    left: int = 0
    error: str = ""
    #: Something was written (a failure after the first write included).
    written: bool = False
    #: The providers could be asked: the same search would find the same.
    searched: bool = True
    #: Not a file this can work on (no title or artist, a refused path).
    skipped: bool = False
    #: Every embedded lyrics value before and after, for Edit History.
    before: list[str] = field(default_factory=list)
    after: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        out = asdict(self)
        del out["before"], out["after"]
        return out


def _open(path: Path) -> Any:
    import mutagen
    from mutagen.id3 import ID3

    audio = mutagen.File(path)
    if audio is None:
        raise ValueError("Could not read the audio file.")
    # An ID3v2.3 tag is read as it is, so that it is written back as 2.3.
    if isinstance(audio.tags, ID3) and audio.tags.version[1] == 3:
        audio = type(audio)(path, translate=False)
    return audio


def _edit_lyrics(tags: Any, change: Callable[[str], str]) -> None:
    """Runs every embedded lyrics value through `change`, in place."""
    from mutagen._vorbis import VComment
    from mutagen.id3 import ID3, Encoding

    if tags is None:
        return
    if isinstance(tags, ID3):
        for frame in tags.getall("USLT"):
            new = change(frame.text)
            if new == frame.text:
                continue
            frame.text = new
            if frame.encoding == Encoding.LATIN1 and max(new) > "\xff":
                frame.encoding = Encoding.UTF8
        return
    if isinstance(tags, VComment):
        # A list of (name, value): each keeps its place and spelling.
        for index, (name, value) in enumerate(list(tags)):
            if name.upper() in _LYRICS_TAGS:
                tags[index : index + 1] = [(name, change(value))]
        return
    for key in list(tags.keys()):
        if key.upper() not in _LYRICS_TAGS and key not in _OTHER_LYRICS_KEYS:
            continue
        value = tags[key]
        if isinstance(value, list):  # MP4, ASF
            old = [str(v) for v in value]
            new_values = [change(v) for v in old]
            if new_values != old:
                tags[key] = new_values
        else:  # APEv2
            new = change(str(value))
            if new != str(value):
                tags[key] = new


def read_lyrics(path: Path) -> list[str]:
    """Every embedded lyrics value of `path`, in the file's order."""
    texts: list[str] = []

    def collect(text: str) -> str:
        texts.append(text)
        return text

    _edit_lyrics(_open(path).tags, collect)
    return texts


def _free_backup(path: Path) -> Path:
    backup = path.with_name(f"{path.name}.bak")
    number = 1
    while backup.exists():
        backup = path.with_name(f"{path.name}.bak.{number}")
        number += 1
    return backup


def _discard(backup: Path) -> None:
    """Removes a backup that is no longer needed, never raising. It has the
    file's permissions, and Windows does not delete a read-only file."""
    with contextlib.suppress(OSError):
        backup.chmod(backup.stat().st_mode | stat.S_IWRITE)
        backup.unlink()


def _write_backed_up(path: Path, write: Callable[[Path], object]) -> Path:
    """`write`s `path` in place. Returns the copy of what it was; on a failed
    write the file is put back and the copy removed."""
    backup = _free_backup(path)
    try:
        shutil.copy2(path, backup)
    except BaseException:
        _discard(backup)  # half a copy, on a full disk
        raise
    try:
        write(path)
    except BaseException:
        try:
            if not filecmp.cmp(backup, path, shallow=False):
                shutil.copyfile(backup, path)
        except OSError:
            logger.warning("[uncensor] %s: the original is in %s", path, backup)
        else:
            _discard(backup)
        raise
    return backup


def write_lyrics(path: str | Path, values: list[str]) -> None:
    """Sets the embedded lyrics values of `path`, as :func:`read_lyrics` gave
    them; nothing else in the file changes."""

    def write(target: Path) -> None:
        from mutagen.id3 import ID3

        audio = _open(target)
        remaining = iter(values)
        _edit_lyrics(audio.tags, lambda _old: next(remaining))
        if isinstance(audio.tags, ID3) and audio.tags.version[1] == 3:
            # v23_sep=None: several values in a frame stay several.
            audio.save(v2_version=3, v23_sep=None)
        else:
            audio.save()

    path = Path(path)
    if len(read_lyrics(path)) != len(values):
        raise ValueError("The file's lyrics are not the ones it had.")
    _discard(_write_backed_up(path, write))


def _read_sidecar(path: Path) -> tuple[str, str]:
    """(text, encoding), so that writing it back changes nothing else."""
    data = path.read_bytes()
    for mark, encoding in ((b"\xff\xfe", "utf-16-le"), (b"\xfe\xff", "utf-16-be")):
        if data.startswith(mark):
            return data.decode(encoding), encoding
    try:
        return data.decode("utf-8"), "utf-8"
    except UnicodeDecodeError:
        return data.decode("latin-1"), "latin-1"


def _write_sidecar(path: Path, data: bytes) -> None:
    _write_backed_up(path, lambda target: target.write_bytes(data))


def _read(path: Path) -> tuple[dict[str, str], int, list[str], list[tuple]]:
    """(tags, seconds, embedded lyrics, [(sidecar, text, encoding)])."""
    import mutagen

    from .tag_editor import read_file_tags

    tags = read_file_tags(path).tags
    audio = mutagen.File(path)
    seconds = int(getattr(getattr(audio, "info", None), "length", 0) or 0)
    sidecars = [(s, *_read_sidecar(s)) for s in sidecar_files(path)]
    return tags, seconds, read_lyrics(path), sidecars


def _write_alone(
    target: Path,
    outcome: Outcome,
    embedded: list[str],
    sidecars: list[tuple],
    restored: list[str],
    record: Callable[[Outcome], object] | None,
) -> None:
    """:func:`_write`, and what is remembered of it, as the only writer."""
    try:
        with file_lock(target):
            was_fixed = af.already_fixed(outcome.file_path)
            try:
                _write(target, outcome, embedded, sidecars, restored)
            finally:
                if outcome.written:
                    if record is not None and outcome.before:
                        record(outcome)
                    # Still the file auto-fix retagged: not to be retagged again.
                    if was_fixed:
                        af.mark_fixed(outcome.file_path)
    finally:
        db.close_thread_connection()


def _write(
    target: Path,
    outcome: Outcome,
    embedded: list[str],
    sidecars: list[tuple],
    restored: list[str],
) -> None:
    """Writes `restored` over the lyrics that were read, if they are still
    the ones there: the lookup takes long enough for an edit."""
    after = restored[: len(embedded)]
    if read_lyrics(target) != embedded or any(
        _read_sidecar(sidecar)[0] != text for sidecar, text, _ in sidecars
    ):
        raise ValueError("The file changed meanwhile.")
    if after != embedded:
        write_lyrics(target, after)
        outcome.written = True
        outcome.before, outcome.after = embedded, after
    for (sidecar, text, encoding), new in zip(
        sidecars, restored[len(embedded) :], strict=True
    ):
        if new != text:
            _write_sidecar(sidecar, new.encode(encoding))
            outcome.written = True


async def restore_file_async(
    path: str | Path,
    *,
    providers: list[str] | None = None,
    apple_word_by_word: bool = True,
    record: Callable[[Outcome], object] | None = None,
) -> Outcome:
    """Restores the censored words of one file's saved lyrics. `providers` is
    the user's lyrics ranking (None: the default; []: lyrics are off).
    `record` is called when embedded lyrics changed, before another writer
    can have the file."""
    outcome = Outcome(str(path), "nothing")
    song = os.path.splitext(os.path.realpath(path))[0]
    async with output_path_lock(song):
        await _restore_locked(
            Path(path), outcome, providers, apple_word_by_word, record
        )
    return outcome


async def _restore_locked(
    target: Path,
    outcome: Outcome,
    providers: list[str] | None,
    apple_word_by_word: bool,
    record: Callable[[Outcome], object] | None,
) -> None:
    try:
        tags, seconds, embedded, sidecars = await asyncio.to_thread(_read, target)
        texts = embedded + [text for _, text, _ in sidecars]
        outcome.left = sum(map(count_masks, texts))
        title, album = tags.get("TITLE", ""), tags.get("ALBUM", "")
        if (
            not outcome.left
            or is_clean_edition(title, album)
            or is_clean_advisory(target, tags)
        ):
            return
        artist = tags.get("ARTIST") or tags.get("ALBUMARTIST") or ""
        if not title or not artist:
            outcome.status, outcome.skipped = "failed", True
            outcome.error = "The file needs a title and an artist to search lyrics."
            return
        restored, outcome.searched = await restore_censored_async(
            texts,
            title,
            artist,
            album,
            seconds,
            tags.get("ISRC", ""),
            providers,
            apple_word_by_word,
            str(target),
        )
        left = sum(map(count_masks, restored))
        if restored == texts:
            return
        # A thread of its own: waiting for the file in the loop's pool could
        # leave no thread there for the writer that has it.
        writer = ThreadPoolExecutor(1)
        try:
            await asyncio.get_running_loop().run_in_executor(
                writer,
                _write_alone,
                target,
                outcome,
                embedded,
                sidecars,
                restored,
                record,
            )
        finally:
            writer.shutdown(wait=False)
        outcome.status = "restored"
        outcome.words, outcome.left = outcome.left - left, left
    except Exception as exc:
        outcome.status, outcome.error = "failed", str(exc)
