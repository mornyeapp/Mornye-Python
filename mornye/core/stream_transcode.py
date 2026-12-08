"""Transcoding for the Subsonic ``stream``, as a Jellyfin server does it.

A client names the most it wants (``maxBitRate``, in kb/s) and the codec it
would like (``format``: ``mp3``, ``aac`` or ``opus``; ``raw`` for the file as
stored). `plan` decides, with the same rules as the Mornye app's own desktop
server (rust_backend/crates/link/src/subsonic/media.rs):

* Direct play when the client asked for ``raw``, asked for nothing, or the
  song is a lossy file every player opens (MP3, AAC, Opus/Vorbis) whose bit
  rate is within the limit: converting it again would only lose quality.
* Otherwise a transcode to the codec asked for (MP3 when only a limit was
  given), at the limit or the codec's usual rate, whichever is lower.

A transcode is written once into a cache and served from there, so a song
played again starts at once and seeks like a file (HTTP ranges, exact
length). While the first copy is still being written the answer carries an
estimated length (the codec is near constant bit rate), a range asks bytes
that are not there yet wait for them, and the end is padded with zeros or
cut to the estimate, which every MP3/ADTS/Ogg decoder skips. ``timeOffset``
(OpenSubsonic ``transcodeOffset``) starts a live transcode at that second
instead, for a client that seeks by time.
"""

from __future__ import annotations

import hashlib
import logging
import math
import os
import shutil
import subprocess
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Codec:
    name: str
    encoder: str
    muxer: str
    content_type: str
    extension: str
    default_kbps: int
    max_kbps: int
    #: How far over its nominal rate a copy may come out (measured with
    #: ffmpeg 8 on tones and noise): MP3 and CBR Opus are exact within 1%,
    #: ffmpeg's AAC runs up to 8% over at 64 kb/s.
    overshoot: float


CODECS: dict[str, Codec] = {
    "mp3": Codec("mp3", "libmp3lame", "mp3", "audio/mpeg", "mp3", 320, 320, 1.01),
    # ADTS rather than MP4: an MP4 is only playable once it is whole.
    "aac": Codec("aac", "aac", "adts", "audio/aac", "aac", 256, 320, 1.12),
    # Constant rate: libopus' VBR strays 30% either way, too far for an
    # announced length.
    "opus": Codec("opus", "libopus", "ogg", "audio/ogg", "opus", 160, 256, 1.02),
}
_ALIASES = {"ogg": "opus", "m4a": "aac"}
#: Lossy files any player opens; within the limit they go as they are.
PLAYABLE_LOSSY = frozenset({"mp3", "aac", "m4a", "mp4", "opus", "ogg", "oga"})
MIN_KBPS = 32


@dataclass(frozen=True)
class Plan:
    codec: Codec
    kbps: int
    #: Seconds to start at (``timeOffset``); 0 for the whole song.
    offset: float = 0.0


def source_kbps(size: int, duration: int) -> int:
    """The average bit rate of a file, 0 when its length is unknown."""
    return int(size * 8 / duration / 1000) if duration > 0 else 0


def plan(
    suffix: str,
    kbps: int,
    fmt: str | None,
    max_bit_rate: int | None,
    time_offset: float | None = None,
) -> Plan | None:
    """The transcode for a song of `suffix` at `kbps`, or None to send it
    as it is. `fmt`, `max_bit_rate` and `time_offset` are the request's."""
    fmt = (fmt or "").strip().lower()
    if fmt == "raw":
        return None
    suffix = suffix.strip().lower().lstrip(".")
    cap = max_bit_rate if max_bit_rate and max_bit_rate > 0 else None
    # An unknown rate counts as over any limit unless the file is lossy.
    exceeds = cap is not None and (kbps > cap if kbps else suffix not in PLAYABLE_LOSSY)
    if suffix in PLAYABLE_LOSSY and not exceeds:
        return None
    codec = CODECS.get(_ALIASES.get(fmt, fmt))
    if codec is None:
        if not exceeds:
            return None
        codec = CODECS["mp3"]
    rate = min(cap or codec.default_kbps, codec.default_kbps)
    rate = max(MIN_KBPS, min(rate, codec.max_kbps))
    offset = time_offset if time_offset and math.isfinite(time_offset) else 0.0
    return Plan(codec, rate, max(0.0, offset))


def available() -> bool:
    return shutil.which("ffmpeg") is not None


def ffmpeg_args(src: Path, plan: Plan, dest: str) -> list[str]:
    """ffmpeg arguments that write `plan` of `src` to `dest` (a path, or
    ``pipe:1``)."""
    # -y: a copy left half written (the server stopped mid-way) is replaced.
    args = ["ffmpeg", "-y", "-nostdin", "-hide_banner", "-loglevel", "error"]
    if plan.offset > 0:
        args += ["-ss", f"{plan.offset:.3f}"]
    args += [
        "-i",
        str(src),
        "-map",
        "0:a:0",
        "-vn",
        "-sn",
        "-dn",
        "-map_metadata",
        "0",
        "-ac",
        "2",
        "-c:a",
        plan.codec.encoder,
        "-b:a",
        f"{plan.kbps}k",
    ]
    if plan.codec.name == "mp3":
        # ID3v2.3 is what every player reads; the LAME header written at the
        # end of a cached copy carries the gapless delay and padding.
        args += ["-id3v2_version", "3"]
    elif plan.codec.name == "opus":
        args += ["-vbr", "off"]
    args += ["-f", plan.codec.muxer, dest]
    return args


def estimated_size(duration: int, plan: Plan) -> int:
    """The length announced for a copy still being written: a little over
    what `plan` makes of `duration` seconds, so the end is padded rather
    than cut."""
    if duration <= 0:
        return 0
    return int(duration * plan.kbps * 125 * plan.codec.overshoot) + 16 * 1024


# --- the cache --------------------------------------------------------------

#: Copies kept; the least recently played go first.
CACHE_KEEP = 300
#: A read waiting for bytes gives up when the copy grew none for this long.
STALL_S = 30.0
_POLL_S = 0.05
_CHUNK = 64 * 1024


def _cache_dir() -> Path:
    from .paths import cache_path

    directory = cache_path("stream-transcode")
    directory.mkdir(parents=True, exist_ok=True)
    return directory


def cache_path(src: Path, plan: Plan) -> Path:
    """Where the `plan` copy of `src` is kept (a new one when it changes)."""
    stat = src.stat()
    key = f"{src}|{stat.st_mtime_ns}|{stat.st_size}|{plan.codec.name}|{plan.kbps}"
    digest = hashlib.sha1(key.encode()).hexdigest()[:24]  # noqa: S324
    return _cache_dir() / f"{digest}.{plan.codec.extension}"


def _done_marker(path: Path) -> Path:
    return path.with_name(path.name + ".ok")


def cached(path: Path) -> bool:
    """Whether the copy at `path` is whole."""
    return _done_marker(path).is_file() and path.is_file()


class Job:
    """ffmpeg writing one copy into the cache."""

    def __init__(self, src: Path, plan: Plan, dest: Path) -> None:
        self.src, self.plan, self.dest = src, plan, dest
        self.finished = threading.Event()
        self.ok = False
        self._thread = threading.Thread(
            target=self._run, name=f"transcode-{dest.stem}", daemon=True
        )

    def start(self) -> None:
        self._thread.start()

    def _run(self) -> None:
        try:
            proc = subprocess.run(  # noqa: S603
                ffmpeg_args(self.src, self.plan, str(self.dest)),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                check=False,
                timeout=1800,
            )
            self.ok = proc.returncode == 0 and self.dest.is_file()
            if self.ok:
                _done_marker(self.dest).touch()
                logger.info(
                    "[stream] %s transcoded to %s %dk",
                    self.src.name,
                    self.plan.codec.name.upper(),
                    self.plan.kbps,
                )
            else:
                logger.warning(
                    "[stream] ffmpeg could not transcode %s: %s",
                    self.src.name,
                    proc.stderr.decode(errors="ignore").strip()[-500:],
                )
        except (OSError, subprocess.SubprocessError) as exc:
            logger.warning("[stream] transcode of %s failed: %s", self.src.name, exc)
        finally:
            if not self.ok:
                try:
                    self.dest.unlink(missing_ok=True)
                except OSError:
                    pass  # Windows: a reader still has it open
            self.finished.set()
            with _jobs_guard:
                if _jobs.get(self.dest) is self:
                    del _jobs[self.dest]
            _trim()


_jobs: dict[Path, Job] = {}
_jobs_guard = threading.Lock()


def job_for(src: Path, plan: Plan) -> Job | None:
    """The job writing the `plan` copy of `src`, started now unless one is
    running; None when the copy is already whole."""
    dest = cache_path(src, plan)
    with _jobs_guard:
        job = _jobs.get(dest)
        if job is not None:
            return job
        if cached(dest):
            return None
        _done_marker(dest).unlink(missing_ok=True)
        job = Job(src, plan, dest)
        _jobs[dest] = job
    job.start()
    return job


def touch(path: Path) -> None:
    """Marks a whole copy as just played, so the cache keeps it longer."""
    try:
        os.utime(path)
    except OSError:
        pass


def _trim() -> None:
    try:
        copies = sorted(
            (p for p in _cache_dir().iterdir() if p.suffix != ".ok"),
            key=lambda p: p.stat().st_mtime,
        )
    except OSError:
        return
    with _jobs_guard:
        busy = set(_jobs)
    for old in copies[: max(0, len(copies) - CACHE_KEEP)]:
        if old in busy:
            continue
        try:
            _done_marker(old).unlink(missing_ok=True)
            old.unlink(missing_ok=True)
        except OSError:
            pass


def read_growing(job: Job, start: int, end: int | None) -> Iterator[bytes]:
    """Bytes `start`..`end` (inclusive; None for all there will be) of the
    copy `job` writes, waiting for those not written yet. Past the copy's
    end, up to `end`, come zeros."""
    position = start
    last_growth = time.monotonic()
    handle = None
    try:
        while end is None or position <= end:
            if handle is None:
                try:
                    handle = open(job.dest, "rb")  # noqa: SIM115
                except FileNotFoundError:
                    if job.finished.is_set():
                        return
                    time.sleep(_POLL_S)
                    continue
            handle.seek(position)
            want = _CHUNK if end is None else min(_CHUNK, end - position + 1)
            data = handle.read(want)
            if data:
                position += len(data)
                last_growth = time.monotonic()
                yield data
                continue
            if job.finished.is_set():
                # Read once more: the last bytes may have landed just now.
                data = handle.read(want)
                if data:
                    position += len(data)
                    yield data
                    continue
                if not job.ok or end is None:
                    return
                while position <= end:
                    pad = min(_CHUNK, end - position + 1)
                    position += pad
                    yield b"\0" * pad
                return
            if time.monotonic() - last_growth > STALL_S:
                return
            time.sleep(_POLL_S)
    finally:
        if handle is not None:
            handle.close()


def wait_for_size(job: Job, size: int, timeout: float = STALL_S) -> None:
    """Waits until the copy has `size` bytes or is finished."""
    deadline = time.monotonic() + timeout
    while not job.finished.is_set() and time.monotonic() < deadline:
        try:
            if job.dest.stat().st_size >= size:
                return
        except OSError:
            pass
        time.sleep(_POLL_S)


def live(src: Path, plan: Plan) -> Iterator[bytes]:
    """A transcode piped straight out (for a ``timeOffset``); ffmpeg is
    stopped when the reader goes away."""
    proc = subprocess.Popen(  # noqa: S603
        ffmpeg_args(src, plan, "pipe:1"),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    )
    try:
        assert proc.stdout is not None
        while chunk := proc.stdout.read(_CHUNK):
            yield chunk
    finally:
        if proc.poll() is None:
            proc.kill()
        proc.wait()
