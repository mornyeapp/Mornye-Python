"""Asking a phone for a file (``files.request``) and waiting until it is here.

One path for playback (link_phone_library) and transfers (link_transfers):
the phone uploads only when asked, with ``PUT files/<name>`` into
``received/``. Its answers (``files.preparing``, ``files.sending``,
``files.failed``) come over the socket. This is also where the received
folder is kept bounded, since it knows which files are wanted.
"""

from __future__ import annotations

import contextlib
import errno
import re
import threading
import time
from collections import deque
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .model import CommandError

#: A request ends after this long without a sign of the phone: no answer, no
#: ``files.preparing``, no bytes. Never a limit on the whole song.
SILENCE_S = 60.0
#: How long a phone may stay at "preparing" before it starts to send.
PREPARING_LIMIT_S = 600.0
#: The received files kept, oldest first to go (files.rs of the app).
MAX_RECEIVED = 4 << 30
#: A temporary file of an upload or a save that is this old was left behind.
STALE_PART_S = 3600.0
_TEMPORARY = (".upload-", ".arriving-", ".save-")
_RECEIVED_NAME = re.compile(r"^[0-9a-f]{32}\.([a-z0-9]{2,5})$")
_AUDIO = frozenset(
    "flac mp3 m4a mp4 aac ogg oga opus wav aif aiff aifc wv ape dsf dff mka wma "
    "webm alac".split()
)


def is_no_space(error: BaseException) -> bool:
    """Whether ``error`` is a full disk (Windows has its own two codes)."""
    return isinstance(error, OSError) and (
        error.errno in (errno.ENOSPC, getattr(errno, "EDQUOT", errno.ENOSPC))
        or getattr(error, "winerror", None) in (39, 112)
    )


def _stamp(path: Path) -> tuple[int, int, int] | None:
    try:
        stat = path.stat()
    except OSError:
        return None
    return (stat.st_mtime_ns, stat.st_size, stat.st_ino)


class _Request:
    def __init__(self, name: str, keep: bool, size: int, folder: Path) -> None:
        self.name = name
        self.file_id = name.partition(".")[0]
        self.keep = keep
        self.size = size
        #: The name the phone sends it under: the extension may differ.
        self.file = name
        #: What was in the folder under that id before asking.
        self.before = {p.name: _stamp(p) for p in folder.glob(f"{self.file_id}.*")}
        self.asked = self.heard = time.monotonic()
        self.sending = False
        self.received = 0
        self.error: tuple[str, str] | None = None
        self.waiters = 0


class FileRequests:
    """The ``files.request`` calls in flight, one per device and file."""

    def __init__(
        self,
        received_dir: Callable[[], Path],
        send: Callable[[str, dict[str, Any]], None],
        connected: Callable[[], list[str]],
    ) -> None:
        self.received_dir = received_dir
        self.send = send
        self.connected = connected
        self.silence_s = SILENCE_S
        self.preparing_limit_s = PREPARING_LIMIT_S
        self.max_bytes = MAX_RECEIVED
        self._changed = threading.Condition()
        self._pending: dict[tuple[str, str], _Request] = {}
        #: Files last handed to the player: never pruned.
        self._held: deque[str] = deque(maxlen=64)

    def fetch(
        self,
        device_id: str,
        name: str,
        *,
        keep: bool = False,
        size: int = 0,
        cancel: threading.Event | None = None,
        progress: Callable[[int, int], None] | None = None,
        silence_s: float | None = None,
    ) -> Path:
        """The whole file ``<fileId>.<suffix>`` of a phone's song: one here
        already, else asked of the phone and waited for. ``keep`` asks for
        the song itself, not a smaller copy to play. Callers asking for the
        same file meanwhile share the request. Raises CommandError:
        ``disconnected``, ``timeout``, ``cancelled``, ``no_space``,
        ``forbidden`` or ``unavailable``."""
        while True:
            path, asked_to_keep = self._fetch(
                device_id, name, keep, size, cancel, progress, silence_s
            )
            # Joined a request made to play, answered with a smaller copy
            # (.mp4): that is no song to keep, so it is asked for again.
            if keep and not asked_to_keep and path.name != name:
                if path.suffix == ".mp4":
                    continue
            return path

    def _fetch(
        self,
        device_id: str,
        name: str,
        keep: bool,
        size: int,
        cancel: threading.Event | None,
        progress: Callable[[int, int], None] | None,
        silence_s: float | None,
    ) -> tuple[Path, bool]:
        folder = self.received_dir()
        key = (device_id, name)
        fresh = _Request(name, keep, size, folder)
        here = folder / name
        stamp = _stamp(here)
        if stamp and stamp[1] and (not size or stamp[1] == size):
            return here, True
        if device_id not in self.connected():
            raise CommandError("disconnected", "That phone is not connected")
        with self._changed:
            request = self._pending.setdefault(key, fresh)
            request.waiters += 1
        try:
            if request is fresh:
                self._ask(device_id, request)
            while True:
                if cancel is not None and cancel.is_set():
                    raise CommandError("cancelled", "Cancelled")
                path = self._arrived(folder, request)
                if path is not None:
                    with self._changed:
                        if self._pending.get(key) is request:
                            del self._pending[key]
                    return path, request.keep
                with self._changed:
                    if request.error:
                        raise CommandError(*request.error)
                    now = time.monotonic()
                    if now - request.heard > (silence_s or self.silence_s) or (
                        not request.sending
                        and now - request.asked > self.preparing_limit_s
                    ):
                        raise CommandError(
                            "timeout", "The phone did not send the song in time"
                        )
                if progress is not None and request.received:
                    progress(request.received, request.size)
                with self._changed:
                    if not request.error:
                        self._changed.wait(0.05)
        finally:
            with self._changed:
                request.waiters -= 1
                if not request.waiters and self._pending.get(key) is request:
                    del self._pending[key]

    def _arrived(self, folder: Path, request: _Request) -> Path | None:
        path = folder / request.file
        stamp = _stamp(path)
        if not stamp or not stamp[1] or stamp == request.before.get(path.name):
            return None
        if request.size and stamp[1] != request.size:
            raise CommandError("unavailable", "The file is not the one announced")
        return path

    def _ask(self, device_id: str, request: _Request) -> None:
        message: dict[str, Any] = {"type": "files.request", "name": request.name}
        if request.keep:
            message["keep"] = True
        self.send(device_id, message)

    def on_message(self, device_id: str, message: dict[str, Any]) -> bool:
        kind = message.get("type")
        if kind not in ("files.preparing", "files.sending", "files.failed"):
            return False
        name = message.get("name")
        with self._changed:
            request = (
                self._pending.get((device_id, name)) if isinstance(name, str) else None
            )
            if request is None:
                return True
            request.heard = time.monotonic()
            if kind == "files.failed":
                reason = str(message.get("reason") or "")[:200]
                code = reason if reason in ("no_space", "forbidden") else "unavailable"
                request.error = (code, reason or "The phone could not send that song")
            elif kind == "files.sending":
                file, size = message.get("file"), message.get("size")
                if isinstance(file, str):
                    match = _RECEIVED_NAME.match(file)
                    if (
                        match
                        and match.group(1) in _AUDIO
                        and file.startswith(request.file_id)
                    ):
                        request.sending = True
                        request.file = file
                        if type(size) is int and size > 0:
                            request.size = size
            self._changed.notify_all()
        return True

    def progress(self, name: str, received: int, *, final: bool = False) -> None:
        """Bytes of an upload arrived (``PUT files/<name>``)."""
        file_id = name.partition(".")[0]
        with self._changed:
            for request in self._pending.values():
                if request.file_id != file_id:
                    continue
                request.heard = time.monotonic()
                request.sending = True
                request.received = received
                if final:
                    # Whole, whatever size was announced for the offer.
                    request.file, request.size = name, received
            self._changed.notify_all()

    def fail(self, name: str, code: str, message: str) -> None:
        """This computer could not take an upload of ``name``."""
        file_id = name.partition(".")[0]
        with self._changed:
            for request in self._pending.values():
                if request.file_id == file_id:
                    request.error = (code, message)
            self._changed.notify_all()

    def resend(self, device_id: str) -> None:
        """Asks again what ``device_id`` still owes: a phone drops the
        requests it had not started when its session drops, and ignores one
        for a file it is sending."""
        with self._changed:
            owed = [r for (d, _), r in self._pending.items() if d == device_id]
            for request in owed:
                request.heard = time.monotonic()
        for request in owed:
            self._ask(device_id, request)

    def disconnected(self, device_id: str) -> None:
        with self._changed:
            for key in [k for k in self._pending if k[0] == device_id]:
                self._pending.pop(key).error = (
                    "disconnected",
                    "The phone disconnected",
                )
            self._changed.notify_all()

    # -- the received folder --------------------------------------------

    def hold(self, name: str) -> None:
        """``name`` was handed to the player: keep it."""
        with self._changed:
            if name in self._held:
                self._held.remove(name)
            self._held.append(name)

    def in_use(self) -> set[str]:
        with self._changed:
            wanted = set(self._held)
            for request in self._pending.values():
                wanted |= {request.name, request.file}
        return wanted

    def prune(self, keep: set[str]) -> None:
        """Removes temporary files left behind, then the oldest received
        files until the rest fit; ``keep`` and what is in use stay."""
        keep = keep | self.in_use()
        total = 0
        files: list[tuple[float, int, Path]] = []
        for path in self.received_dir().glob("*"):
            try:
                stat = path.stat()
            except OSError:
                continue
            if path.name.startswith(_TEMPORARY):
                if time.time() - stat.st_mtime > STALE_PART_S:
                    with contextlib.suppress(OSError):
                        path.unlink()
                continue
            if not _RECEIVED_NAME.match(path.name):
                continue
            total += stat.st_size
            if path.name not in keep:
                files.append((stat.st_mtime, stat.st_size, path))
        for _, size, path in sorted(files):
            if total <= self.max_bytes:
                return
            with contextlib.suppress(OSError):
                path.unlink()
                total -= size


__all__ = ["FileRequests", "is_no_space"]
