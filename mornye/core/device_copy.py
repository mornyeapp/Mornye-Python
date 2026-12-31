"""Copying songs to a portable player, a USB stick or an SD card.

Nothing in the library is written to, and nothing already on the device is
overwritten or deleted; only a playlist Mornye wrote itself is replaced.
"""

from __future__ import annotations

import errno
import hashlib
import logging
import os
import re
import stat
import tempfile
import threading
import time
import unicodedata
import uuid
from collections.abc import Callable, Iterable
from contextlib import suppress
from pathlib import Path
from typing import Any

from .disk_space import free_bytes
from .models import fit_name_bytes

logger = logging.getLogger(__name__)

#: Choice -> (transcode format, bit rate, extension); None copies as it is.
FORMATS: dict[str, tuple[str, str, str] | None] = {
    "original": None,
    "mp3": ("mp3", "320k", ".mp3"),
    "aac": ("aac", "256k", ".m4a"),
}
MUSIC_DIR = "Music"
MAX_NAME_BYTES = 120
CHUNK_BYTES = 1024 * 1024
#: FAT keeps modification times to two seconds, and none before 1980.
MTIME_SLACK_S = 2.0
#: FAT keeps local time, so every file moves by this when the clocks change.
_CLOCK_SHIFT_S = 3600.0
_MIN_MTIME = 315_619_200.0
#: A device that does not let a file's time be set; the song is still copied.
_NO_UTIME = {errno.EPERM, errno.EACCES, errno.ENOSYS, errno.ENOTSUP, errno.EOPNOTSUPP}
_TEMP_NAME = re.compile(r"^\.mornye-copy-[0-9a-f]{32}\.part$")
_RESERVED = re.compile(r"^(con|prn|aux|nul|(com|lpt)[0-9¹²³])$", re.IGNORECASE)
_DOLBY_SUFFIXES = frozenset({".m4a", ".mp4", ".m4b", ".ec3", ".eac3", ".ac3", ".ac4"})

GONE = "The device is no longer there. Nothing more was written."
FULL = "No space left on the device."
UNWRITABLE = (
    "Mornye cannot write to that folder. Check its permissions, or the card's "
    "write lock."
)
_DEVICE_ERRNOS = {
    errno.ENOSPC,
    errno.EIO,
    errno.ENODEV,
    errno.ENXIO,
    errno.EROFS,
    getattr(errno, "EDQUOT", errno.ENOSPC),
}
#: Windows: write protected, not ready, disk full (two), no such device,
#: device not connected.
_DEVICE_WINERRORS = {19, 21, 39, 112, 433, 1167}

Converter = Callable[[Path, tuple[str, str, str]], Path]


class _Stop(Exception):
    """Ends the whole run; the message is for the user."""


class _Cancelled(Exception):
    pass


class _SourceError(Exception):
    """A song that could not be read: the others are still copied."""


def safe_name(
    value: str,
    fallback: str = "Unknown",
    suffix: str = "",
    max_bytes: int = MAX_NAME_BYTES,
) -> str:
    """One file or folder name a FAT, exFAT or NTFS volume accepts, at most
    `max_bytes` of UTF-8 with `suffix` (kept whole)."""
    text = "".join(
        "_" if c in '<>:"/\\|?*' or unicodedata.category(c) in ("Cc", "Cs") else c
        for c in unicodedata.normalize("NFC", value or "")
    )
    # No leading dots either: "..", and a tag naming ".rockbox".
    text = text.strip(" .") or fallback
    if _RESERVED.match(text.split(".")[0].rstrip(" ")):
        text = "_" + text
    budget = max_bytes - len(suffix.encode("utf-8"))
    text = fit_name_bytes(text, budget).rstrip(" .") or fallback
    return text + suffix


def _fold(text: str) -> str:
    return unicodedata.normalize("NFC", text).casefold()


def _within(path: str, root: str) -> bool:
    """Whether the resolved `path` is `root` or inside it, also on a volume
    that does not tell upper from lower case."""
    target = _fold(os.path.normcase(root))
    current = path
    while True:
        if _fold(os.path.normcase(current)) == target:
            return True
        with suppress(OSError):
            if os.path.samefile(current, root):
                return True
        parent = os.path.dirname(current)
        if parent == current:
            return False
        current = parent


def destination_error(
    destination: str,
    libraries: Iterable[str],
    data_folder: str,
    sources: Iterable[str] = (),
    stored: Iterable[str] = (),
) -> str:
    """Why nothing may be copied to `destination`, or "". `libraries` may
    neither contain it nor be in it; `sources` (the folders of the songs to
    copy) may not be in it; `stored` are the files of the stored library."""
    if not os.path.isabs(destination) or not os.path.isdir(destination):
        return "Choose a folder that exists."
    real = os.path.realpath(destination)
    if ".rockbox" in (part.casefold() for part in Path(real).parts):
        return "That folder belongs to Rockbox. Choose another one."
    for root in libraries:
        other = os.path.realpath(root)
        if _within(real, other) or _within(other, real):
            return "Choose a folder outside your music and download folders."
    if any(_within(os.path.realpath(s), real) for s in set(sources)):
        return "That folder holds the songs themselves. Choose another one."
    if _holds_library(real, stored):
        return "That folder is part of your music library. Choose another one."
    data = os.path.realpath(data_folder)
    if _within(real, data) or _within(data, real):
        return "That folder holds Mornye's own data. Choose another one."
    return ""


def _holds_library(folder: str, stored: Iterable[str]) -> bool:
    """Whether a stored song that is there now lies in `folder`, or directly
    in a folder above it (which makes `folder` part of the library too). By
    name, and only matches are looked up: a path that is gone blocks nothing."""
    target = _fold(os.path.normcase(folder))
    above = {_fold(os.path.normcase(str(p))) for p in Path(folder).parents}
    above.add(target)
    below = os.path.join(target, "")
    for path in stored:
        name = _fold(os.path.normcase(path))
        if name.startswith(below) or os.path.dirname(name) in above:
            if os.path.exists(path):
                return True
    return False


def album_key(tags: dict[str, Any]) -> tuple[str, str]:
    artist = str(tags.get("album_artist") or "").strip() or str(
        tags.get("artist") or ""
    )
    return _fold(artist.strip()), _fold(str(tags.get("album") or "").strip())


def _number(value: Any) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _transcode(source: Path, choice: tuple[str, str, str]) -> Path:
    """Converts `source`, which must be a temporary copy: the converter
    writes beside it."""
    from .loop_runner import run_sync
    from .transcode import transcode_file_async

    fmt, bitrate, _ext = choice
    return run_sync(
        transcode_file_async(source, fmt=fmt, bitrate=bitrate, keep_original=True)
    )


def _needs_converting(source: Path) -> tuple[bool, bool]:
    """(convert, Dolby) for a lossy target: a lossy song is copied as it is."""
    from .transcode import is_dolby_source, source_is_lossless

    if source.suffix.lower() in _DOLBY_SUFFIXES and is_dolby_source(source):
        return False, True
    return source_is_lossless(source), False


class _Copy:
    def __init__(
        self,
        destination: str,
        cancel: threading.Event,
        approved: Callable[[str], bool],
        converter: Converter,
    ) -> None:
        self.root = os.path.realpath(destination)
        self.device = os.stat(self.root).st_dev
        # A folder already called Music is the music folder itself.
        named_music = os.path.basename(self.root).casefold() == MUSIC_DIR.casefold()
        self.music: tuple[str, ...] = () if named_music else (MUSIC_DIR,)
        self.cancel = cancel
        self.approved = approved
        self.converter = converter
        #: (source, target) -> whether their bytes are equal, read once.
        self.compared: dict[tuple[Path, str], bool] = {}

    def check(self) -> None:
        if self.cancel.is_set():
            raise _Cancelled

    def same_bytes(self, source: Path, target: str) -> bool:
        """Chunk by chunk, so that Cancel answers on a slow stick."""
        key = (source, target)
        if key not in self.compared:
            with open(source, "rb") as ours, open(target, "rb") as theirs:
                while True:
                    self.check()
                    chunk = ours.read(CHUNK_BYTES)
                    same = theirs.read(CHUNK_BYTES) == chunk
                    if not same or not chunk:
                        break
            self.compared[key] = same
        return self.compared[key]

    def check_device(self) -> None:
        """The destination is never created: what is left of an unplugged
        disk's mount point would fill the internal one."""
        try:
            st = os.stat(self.root)
        except OSError:
            raise _Stop(GONE) from None
        if not stat.S_ISDIR(st.st_mode) or st.st_dev != self.device:
            raise _Stop(GONE)

    def folder(self, parts: Iterable[str]) -> str:
        """`parts` below the destination, created; never through a link."""
        current = self.root
        for part in parts:
            current = os.path.join(current, part)
            with suppress(FileExistsError):
                os.mkdir(current)
            if not _is_folder(current):
                raise OSError(f"{current} is not a folder")
        return current

    def write(self, source: Path, target: str, mtime: float | None = None) -> None:
        """`source` under the new name `target`, whole or not at all.
        Raises FileExistsError rather than replace anything."""
        temp = self._temp(source, target, mtime)
        try:
            _rename_new(temp, target)
        finally:
            with suppress(OSError):
                os.unlink(temp)

    def replace(self, source: Path, target: str) -> None:
        """For a playlist Mornye wrote itself, and for nothing else."""
        temp = self._temp(source, target, None)
        try:
            os.replace(temp, target)
        finally:
            with suppress(OSError):
                os.unlink(temp)

    def _temp(self, source: Path, target: str, mtime: float | None) -> str:
        temp = os.path.join(
            os.path.dirname(target), f".mornye-copy-{uuid.uuid4().hex}.part"
        )
        done = False
        try:
            with open(temp, "xb") as out:
                size = self.stream(source, out.write)
                out.flush()
                os.fsync(out.fileno())
            if os.path.getsize(temp) != size:
                raise OSError("The copy is incomplete")
            if mtime is not None:
                try:
                    os.utime(temp, (mtime, mtime))
                except OSError as e:
                    if e.errno not in _NO_UTIME:
                        raise
            done = True
        finally:
            if not done:
                with suppress(OSError):
                    os.unlink(temp)
        return temp

    def stream(self, source: Path, write: Callable[[bytes], Any]) -> int:
        size = 0
        try:
            handle = open(source, "rb")
        except OSError as e:
            raise _SourceError(str(e)) from e
        with handle:
            while True:
                self.check()
                try:
                    chunk = handle.read(CHUNK_BYTES)
                except OSError as e:
                    raise _SourceError(str(e)) from e
                if not chunk:
                    return size
                write(chunk)
                size += len(chunk)


def _is_folder(path: str) -> bool:
    try:
        st = os.lstat(path)
    except OSError:
        return False
    # A Windows junction is a folder to lstat, but leads elsewhere.
    reparse = getattr(st, "st_file_attributes", 0) & getattr(
        stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0
    )
    return stat.S_ISDIR(st.st_mode) and not reparse


def _rename_new(temp: str, target: str) -> None:
    if os.name == "nt":
        os.rename(temp, target)  # fails when the name is taken
        return
    # rename() would replace; FAT has no hard links. So the name is taken
    # first, exclusively, and only that empty file is replaced.
    os.close(os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644))
    try:
        os.replace(temp, target)
    except BaseException:
        with suppress(OSError):
            os.unlink(target)
        raise


def _mtime(path: Path) -> float:
    return max(path.stat().st_mtime, _MIN_MTIME)


def _there(run: _Copy, target: str, source: Path, converted: bool) -> str:
    """ "" when `target` is free, "present" when it is this song already,
    else "different"."""
    try:
        found = os.lstat(target)
    except FileNotFoundError:
        return ""
    if not stat.S_ISREG(found.st_mode):
        return "different"
    apart = abs(found.st_mtime - _mtime(source))
    on_time = min(apart, abs(apart - _CLOCK_SHIFT_S)) <= MTIME_SLACK_S
    if converted:
        from .transcode import source_is_lossless

        # The same time and name may be the original, copied as it was.
        same = on_time and not source_is_lossless(target)
    else:
        # Without the time (a device may not keep it), the bytes decide.
        same = found.st_size == source.stat().st_size and (
            on_time or run.same_bytes(source, target)
        )
    return "present" if same else "different"


def _is_file(path: str) -> bool:
    try:
        return stat.S_ISREG(os.lstat(path).st_mode)
    except OSError:
        return False


def _remove_leftovers(
    folder: str, name: re.Pattern[str] = _TEMP_NAME, older_than_s: float = 0
) -> None:
    with suppress(OSError):
        with os.scandir(folder) as entries:
            for entry in entries:
                if name.match(entry.name) and entry.is_file(follow_symlinks=False):
                    with suppress(OSError):
                        age = time.time() - entry.stat().st_mtime
                        if not older_than_s or age > older_than_s:
                            os.unlink(entry.path)


def _plan(
    run: _Copy,
    paths: list[str],
    choice: tuple[str, str, str] | None,
    tags_of: Callable[[Path], dict[str, Any]],
    multi_disc: set[tuple[str, str]],
    counts: dict[str, Any],
    progress: Callable[[dict[str, Any]], None],
) -> list[dict[str, Any]]:
    songs: list[dict[str, Any]] = []
    for path in paths:
        run.check()
        try:
            source = Path(path)
            tags = tags_of(source)
            convert, dolby = _needs_converting(source) if choice else (False, False)
        except Exception as e:
            logger.warning("[device] could not read %s: %s", path, e)
            counts["failed"] += 1
            continue
        counts["dolby"] += dolby
        songs.append(
            {"source": source, "tags": tags, "convert": convert, "dolby": dolby}
        )

    multi = multi_disc | {
        album_key(s["tags"]) for s in songs if _number(s["tags"].get("disc")) > 1
    }
    for song in songs:
        tags, source = song["tags"], song["source"]
        artist = str(tags.get("album_artist") or "").strip() or str(
            tags.get("artist") or ""
        )
        song["folders"] = [
            *run.music,
            safe_name(artist, "Unknown artist"),
            safe_name(str(tags.get("album") or ""), "Unknown album"),
        ]
        track, disc = _number(tags.get("track")), _number(tags.get("disc"))
        title = str(tags.get("title") or "").strip() or source.stem
        if track > 0:
            title = f"{track:02d} - {title}"
            if album_key(tags) in multi:
                title = f"{max(disc, 1)}-{title}"
        song["title"] = title
        song["ext"] = choice[2] if choice and song["convert"] else source.suffix.lower()
    _name(run, songs, counts, progress)
    return songs


def _stem(song: dict[str, Any], number: int) -> str:
    mark = f" ({number})" if number > 1 else ""
    # Room for the longest extension, so the .lrc keeps the same stem.
    room = max(len(song["ext"].encode("utf-8")), 5)
    return safe_name(song["title"], max_bytes=MAX_NAME_BYTES - room - len(mark)) + mark


def _key(song: dict[str, Any], stem: str) -> str:
    return _fold("/".join([*song["folders"], stem + song["ext"]]))


def _name(
    run: _Copy,
    songs: list[dict[str, Any]],
    counts: dict[str, Any],
    progress: Callable[[dict[str, Any]], None],
) -> None:
    """Gives each song its "stem". First the songs already on the device keep
    the name they have there, whatever the order of this run; then the others
    take the first name no song of this run has. Songs with different lyrics
    never share a stem, as they would share the .lrc."""
    taken: set[str] = set()
    lyrics: dict[str, bytes] = {}
    listed: dict[str, set[str]] = {}

    def claim(song: dict[str, Any], stem: str) -> None:
        song["stem"] = stem
        taken.add(_key(song, stem))
        if song["lrc"] is not None:
            lyrics.setdefault(_fold("/".join([*song["folders"], stem])), song["lrc"])

    def free(song: dict[str, Any], stem: str) -> bool:
        claimed = lyrics.get(_fold("/".join([*song["folders"], stem])))
        return _key(song, stem) not in taken and (
            song["lrc"] is None or claimed in (None, song["lrc"])
        )

    for song in songs:
        run.check()
        song["taken"], song["lrc"] = taken, None
        sidecar = _sidecar(run, song["source"])
        if sidecar is not None:
            with suppress(OSError):
                song["lrc"] = sidecar.read_bytes()
        folder = os.path.join(run.root, *song["folders"])
        if folder not in listed:
            try:
                listed[folder] = {_fold(n) for n in os.listdir(folder)}
            except OSError:
                listed[folder] = set()
        if not listed[folder]:
            continue
        for number in range(1, 100):
            stem = _stem(song, number)
            if _fold(stem + song["ext"]) not in listed[folder]:
                continue
            if _key(song, stem) in taken:
                continue
            target = os.path.join(folder, stem + song["ext"])
            try:
                found = _there(run, target, song["source"], song["convert"])
            except OSError:
                continue
            if found == "present":
                claim(song, stem)
                break
        counts["checked"] += 1
        progress(counts)
    for song in songs:
        number = 1
        while "stem" not in song:
            stem = _stem(song, number)
            if free(song, stem):
                claim(song, stem)
            number += 1


def _sidecar(run: _Copy, source: Path) -> Path | None:
    path = source.with_suffix(".lrc")
    return path if path.is_file() and run.approved(str(path)) else None


def _check_space(run: _Copy, songs: list[dict[str, Any]]) -> None:
    needed = 0
    for song in songs:
        stem = os.path.join(run.root, *song["folders"], song["stem"])
        files = [(song["source"], stem + song["ext"])]
        lyrics = _sidecar(run, song["source"])
        if lyrics is not None:
            files.append((lyrics, stem + ".lrc"))
        for source, target in files:
            with suppress(OSError):
                if not os.path.lexists(target):
                    needed += source.stat().st_size
    free = free_bytes(run.root)
    if free is not None and needed > free:
        mb = 1024 * 1024
        raise _Stop(
            f"Not enough space on the device: {needed // mb + 1} MB needed, "
            f"{free // mb} MB free."
        )


def _send(
    run: _Copy,
    song: dict[str, Any],
    choice: tuple[str, str, str] | None,
    counts: dict[str, Any],
) -> str:
    """Copies one song and its .lrc; returns its name on the device, which
    something else may have."""
    source: Path = song["source"]
    folder = run.folder(song["folders"])
    stem = os.path.join(folder, song["stem"])
    ext, converted = song["ext"], song["convert"]
    target = stem + ext
    found = _there(run, target, source, converted)
    if not found:
        try:
            with tempfile.TemporaryDirectory(
                prefix="mornye-device-", ignore_cleanup_errors=True
            ) as work:
                ready = source
                if converted:
                    assert choice is not None
                    ready, done = _convert(run, source, choice, Path(work))
                    if not done:  # handed back as it was
                        ext = source.suffix.lower()
                        counts["dolby"] += 1
                        converted, target = False, stem + ext
                        # Under this extension the name may be another song's.
                        key = _fold("/".join([*song["folders"], song["stem"] + ext]))
                        if key in song["taken"] and ext != song["ext"]:
                            found = "different"
                        else:
                            song["taken"].add(key)
                            found = _there(run, target, source, converted)
                if not found:
                    run.check()
                    run.write(ready, target, _mtime(source))
                    found = "copied"
        except FileExistsError:
            found = "different"
    counts[found] += 1
    if found == "different":
        return target
    lyrics = _sidecar(run, source)
    if lyrics is not None and not _there(run, stem + ".lrc", lyrics, False):
        with suppress(FileExistsError):
            run.write(lyrics, stem + ".lrc", _mtime(lyrics))
    return target


def _convert(
    run: _Copy, source: Path, choice: tuple[str, str, str], work: Path
) -> tuple[Path, bool]:
    """(file, whether it was converted), made in `work` from a copy."""
    copy = work / f"source{source.suffix.lower()}"
    try:
        with open(copy, "xb") as out:
            run.stream(source, out.write)
    except OSError as e:
        if e.errno == errno.ENOSPC:
            raise _Stop("No space left on this computer to convert.") from e
        raise _SourceError(str(e)) from e
    before = copy.stat()
    try:
        result = run.converter(copy, choice)
    except Exception as e:
        raise _SourceError(str(e)) from e
    run.check()
    # ALAC to AAC is converted under the very same name, as a new file.
    after = result.stat()
    unchanged = result == copy and (after.st_ino, after.st_size, after.st_mtime_ns) == (
        before.st_ino,
        before.st_size,
        before.st_mtime_ns,
    )
    return result, not unchanged


def _write_playlist(
    run: _Copy,
    playlist: tuple[str, str],
    entries: list[tuple[str, dict[str, Any]]],
) -> str:
    """<name>.m3u8 in the music folder, with relative paths; a file that is not this
    playlist, as Mornye wrote it, is left alone."""
    playlist_id, name = playlist
    key = hashlib.sha256(playlist_id.encode("utf-8")).hexdigest()
    header = f"#EXTM3U\n#MORNYE:{key}\n".encode()
    music = run.folder(run.music)
    lines = []
    for path, tags in entries:
        relative = Path(path).relative_to(music).as_posix()
        if relative.startswith("#"):
            relative = "./" + relative
        label = f"{tags.get('artist') or ''} - {tags.get('title') or ''}"
        label = re.sub(r"[\r\n\x00]", " ", label)
        lines.append(f"#EXTINF:{_number(tags.get('duration_s'))},{label}\n{relative}\n")
    with tempfile.TemporaryDirectory(prefix="mornye-device-") as work:
        made = Path(work) / "playlist"
        made.write_bytes(header + "".join(lines).encode("utf-8"))
        for number in range(1, 100):
            mark = f" ({number})" if number > 1 else ""
            file_name = safe_name(name, "Playlist", mark + ".m3u8")
            target = os.path.join(music, file_name)
            if not os.path.lexists(target):
                with suppress(FileExistsError):
                    run.write(made, target)
                    return file_name
                continue
            if stat.S_ISREG(os.lstat(target).st_mode):
                with open(target, "rb") as old:
                    ours = old.read(len(header)) == header
                if ours:
                    run.replace(made, target)
                    return file_name
    raise OSError("Too many playlists with this name")


def copy_songs(
    paths: list[str],
    destination: str,
    fmt: str,
    *,
    cancel: threading.Event,
    approved: Callable[[str], bool],
    tags_of: Callable[[Path], dict[str, Any]],
    multi_disc: set[tuple[str, str]] | None = None,
    playlist: tuple[str, str] | None = None,
    progress: Callable[[dict[str, Any]], None] = lambda state: None,
    converter: Converter | None = None,
) -> dict[str, Any]:
    """Copies `paths` (already checked by the caller) into `destination`.

    `playlist` is (id, name): its M3U8 is written last, unless the run was
    cancelled or stopped. Returns the counts, "error" when the run stopped.
    """
    counts: dict[str, Any] = dict.fromkeys(
        ("checked", "done", "copied", "present", "different", "failed", "dolby"), 0
    )
    counts.update(total=len(paths), cancelled=False, error="", playlist="")
    choice = FORMATS[fmt]
    entries: list[tuple[str, dict[str, Any]]] = []
    try:
        try:
            run = _Copy(destination, cancel, approved, converter or _transcode)
        except OSError:
            raise _Stop(GONE) from None
        progress(counts)
        songs = _plan(
            run, paths, choice, tags_of, multi_disc or set(), counts, progress
        )
        if converter is None and any(s["convert"] for s in songs):
            from .transcode import ensure_ffmpeg_available

            try:
                ensure_ffmpeg_available(fmt)
            except Exception as e:
                raise _Stop(str(e)) from e
        run.check_device()
        for parts in {run.music, *(tuple(s["folders"]) for s in songs)}:
            folder = run.root
            for part in parts:
                folder = os.path.join(folder, part)
                if not _is_folder(folder):
                    break
            else:
                _remove_leftovers(folder)
        if choice is None:
            _check_space(run, songs)
        for song in songs:
            run.check()
            run.check_device()
            target = os.path.join(
                run.root, *song["folders"], song["stem"] + song["ext"]
            )
            try:
                target = _send(run, song, choice, counts)
            except OSError as e:
                run.check_device()
                written = (run.root, os.path.join(run.root, *run.music))
                if e.errno == errno.EROFS or (
                    e.errno in (errno.EACCES, errno.EPERM)
                    and os.path.dirname(str(e.filename or "")) in written
                ):
                    raise _Stop(UNWRITABLE) from e
                if (
                    e.errno in _DEVICE_ERRNOS
                    or getattr(e, "winerror", None) in _DEVICE_WINERRORS
                ):
                    full = e.errno == errno.ENOSPC or getattr(e, "winerror", 0) in (
                        39,
                        112,
                    )
                    raise _Stop(FULL if full else f"The device failed: {e}") from e
                logger.warning("[device] could not copy %s: %s", song["source"], e)
                counts["failed"] += 1
            except _SourceError as e:
                logger.warning("[device] could not copy %s: %s", song["source"], e)
                counts["failed"] += 1
            counts["done"] += 1
            # A copy from before stays listed, also when this one differs.
            if _is_file(target):
                entries.append((target, song["tags"]))
            progress(counts)
        run.check()
        if playlist and entries:
            run.check_device()
            try:
                counts["playlist"] = _write_playlist(run, playlist, entries)
            except OSError as e:
                run.check_device()
                counts["error"] = f"The playlist could not be written: {e}"
    except _Cancelled:
        counts["cancelled"] = True
    except _Stop as e:
        counts["error"] = str(e)
    return counts
