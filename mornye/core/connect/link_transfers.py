"""Song transfers between this computer and paired phones (Mornye Link).

Incoming transfers (a phone's ``transfers/offer``, or "Save to this
computer") run one at a time: each song the library lacks is asked of the
phone (link_file_requests) and copied into the download folder. Outgoing
ones are offered to a phone, which runs them and reports back. State is
kept in memory only.
"""

from __future__ import annotations

import asyncio
import contextlib
import filecmp
import logging
import re
import secrets
import shutil
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from collections.abc import Callable
from functools import partial
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from ..device_copy import _remove_leftovers, _rename_new, safe_name
from ..models import MAX_FILENAME_BYTES
from . import link_direct, link_send_format
from .link_file_requests import (
    HOST_FORBIDDEN,
    MAX_UPLOAD,
    NOT_ALLOWED,
    STALE_PART_S,
    FileRequests,
    is_no_space,
)
from .model import CommandError

logger = logging.getLogger(__name__)
TRANSFER_ID = re.compile(r"^[0-9a-f]{32}$")
FILE_ID = re.compile(r"^[0-9a-f]{32}$")
UPLOAD_EXTENSIONS = {
    "flac",
    "mp3",
    "m4a",
    "mp4",
    "aac",
    "ogg",
    "oga",
    "opus",
    "wav",
    "aif",
    "aiff",
    "aifc",
    "wv",
    "ape",
    "dsf",
    "dff",
    "mka",
    "wma",
    "webm",
}
MAX_SONGS = 1000
MAX_ACTIVE_TRANSFERS = 16
#: How long a transfer waits for its dropped phone, and how long one that
#: gave up can still be taken up by the phone's offer (the app's windows).
WAIT_S = 180.0
REVIVE_S = 24 * 3600.0
#: Songs in a row a connected phone may not answer before the transfer stops.
MAX_SILENT = 3
#: The shortest time between two byte progress reports.
PROGRESS_S = 0.25
#: How long a phone has to confirm a Stop before it is taken as stopped.
CANCEL_S = 10.0
#: Finished transfers kept, each way (the app keeps as many).
MAX_FINISHED = 200
#: How long closing waits for a song being saved.
SAVE_GRACE_S = 30.0
_LEFTOVER = re.compile(r"^\.mornye-link-[0-9a-f]{32}\.part$")
_ACTIVE = ("queued", "running")


class _Transfer:
    def __init__(
        self,
        transfer_id: str,
        device_id: str,
        songs: list[dict[str, Any]],
        *,
        name: str,
        can_wait: bool,
        local: bool,
    ):
        self.id = transfer_id
        self.device = device_id
        self.name = name
        self.songs = songs
        #: Its phone offers it again after a drop (``wait``).
        self.can_wait = can_wait
        #: Asked for here ("Save to this computer"), so retried here.
        self.local = local
        self.index = 0
        self.received = 0
        self.size: int | None = None
        self.skipped: list[int] = []
        self.failed: list[int] = []
        self.state = "queued"
        self.reason: str | None = None
        self.cancelled = threading.Event()
        self.waiting = False
        self.scheduled = False
        self.dropped = False
        self.asked_again = False
        self.silent = 0
        self.saved = 0
        self.file = ""
        self.timer: threading.Timer | None = None
        self.gave_up: float | None = None
        self.reported = 0.0
        self.started_ms = int(time.time() * 1000)

    def status(self) -> dict[str, Any]:
        """``transfers.status``, as the phone reads it."""
        active = self.state in _ACTIVE
        return {
            "transferId": self.id,
            "state": self.state,
            "total": len(self.songs),
            "index": self.index,
            "received": self.received if active else 0,
            **({"size": self.size} if active and self.size else {}),
            "skipped": list(self.skipped),
            "failed": list(self.failed),
            **({"reason": self.reason} if self.reason else {}),
            **({"waiting": True} if active and self.waiting else {}),
        }


def _retryable(state: str, index: int, total: int, failed: list[int]) -> list[int]:
    """The songs a Retry copies again: the failed ones and, when the whole
    transfer failed, those it did not reach."""
    if state not in ("done", "failed"):
        return []
    return [i for i in range(total) if i in failed or state == "failed" and i >= index]


def _indexes(raw: Any, total: int) -> list[int]:
    if not isinstance(raw, list):
        return []
    return [i for i in raw[:total] if type(i) is int and 0 <= i < total]


class LinkTransfers:
    """Both directions of Link transfers; state is intentionally in memory."""

    def __init__(
        self,
        send: Callable[[str, dict[str, Any]], None],
        connected: Callable[[], list[str]],
        received_dir: Callable[[], Path],
        owner: Callable[[], str | None],
        api_for: Callable[[str | None], Any],
        catalog: Callable[[], Any],
        scan: Callable[[], None],
        *,
        requests: FileRequests | None = None,
        device_name: Callable[[str], str] = lambda _device: "Phone",
        may_stream: Callable[[str], bool] = lambda _device: True,
        may_receive: Callable[[str], bool] = lambda _device: True,
    ) -> None:
        self.send = send
        self.connected = connected
        self.received_dir = received_dir
        self.owner = owner
        self.api_for = api_for
        self.catalog = catalog
        self.scan = scan
        self.requests = requests or FileRequests(received_dir, send, connected)
        self.device_name = device_name
        self.may_stream = may_stream
        self.may_receive = may_receive
        self.window_s = WAIT_S
        self.lock = threading.RLock()
        #: Held while a song is written to the library.
        self._saving = threading.Lock()
        self._executor = ThreadPoolExecutor(
            max_workers=1, thread_name_prefix="mornye-link-transfer"
        )
        self._closed = False
        self.transfers: dict[str, _Transfer] = {}
        self.outgoing: dict[str, dict[str, Any]] = {}
        #: Cancels a phone could not hear: transfer id → device.
        self.unsent_cancels: dict[str, str] = {}
        #: Library song id → the smaller format it was offered to a phone
        #: in (Settings › Mornye Link), which its download is then served as.
        self.send_formats: dict[str, str] = {}

    def op(self, method: str, args: dict[str, Any], device_id: str) -> dict[str, Any]:
        if method != "POST":
            raise CommandError("invalid", "transfers/offer takes POST")
        transfer_id = args.get("transferId")
        raw_songs = args.get("songs")
        if (
            not isinstance(transfer_id, str)
            or not TRANSFER_ID.fullmatch(transfer_id)
            or not isinstance(raw_songs, list)
        ):
            raise CommandError("invalid", "Pass transferId and songs")
        parsed = [self._parse_song(raw) for raw in raw_songs[:MAX_SONGS]]
        if not any(parsed):
            raise CommandError("invalid", "No valid songs to receive")
        file_ids = [song["fileId"] for song in parsed if song is not None]
        if len(file_ids) != len(set(file_ids)):
            raise CommandError("invalid", "A transfer cannot repeat a file id")
        # One that cannot be taken keeps its place and fails alone.
        songs = [
            song or self._refused(raw)
            for song, raw in zip(parsed, raw_songs[:MAX_SONGS], strict=True)
        ]
        wait = args.get("wait") is True
        name = self.device_name(device_id)
        with self.lock:
            known = self.transfers.get(transfer_id)
            if transfer_id in self.outgoing or (known and known.device != device_id):
                raise CommandError("invalid", "The transfer id is taken")
            if known is None:
                active = sum(t.state in _ACTIVE for t in self.transfers.values())
                if active >= MAX_ACTIVE_TRANSFERS:
                    raise CommandError("unavailable", "Too many transfers are queued")
                transfer = _Transfer(
                    transfer_id,
                    device_id,
                    songs,
                    name=name,
                    can_wait=wait,
                    local=False,
                )
                self.transfers[transfer_id] = transfer
        if known is not None:
            # An offer sent again: a retry, or a phone back after a drop.
            if wait:
                self._offered_again(known)
            return {"accepted": len(known.songs)}
        self._push(transfer)
        self._schedule(transfer)
        return {"accepted": len(songs)}

    def _offered_again(self, transfer: _Transfer) -> None:
        transfer.can_wait = True
        gave_up = transfer.gave_up
        if gave_up is not None and time.monotonic() - gave_up < REVIVE_S:
            transfer.gave_up = None
            transfer.state, transfer.reason = "queued", None
            transfer.cancelled = threading.Event()
            self._push(transfer)
            self._schedule(transfer)
        elif transfer.waiting:
            self._resume(transfer)
        else:
            self.requests.resend(transfer.device)
            self._push(transfer)

    def receive(self, device_id: str, songs: list[dict[str, Any]]) -> int:
        """ "Save to this computer": songs of a phone's library, asked here."""
        if not self.may_receive(device_id):
            raise CommandError("forbidden", NOT_ALLOWED)
        parsed = [song for raw in songs if (song := self._parse_song(raw))]
        for start in range(0, len(parsed), MAX_SONGS):
            self._start(
                _Transfer(
                    secrets.token_hex(16),
                    device_id,
                    parsed[start : start + MAX_SONGS],
                    name=self.device_name(device_id),
                    can_wait=True,
                    local=True,
                )
            )
        return len(parsed)

    def _start(self, transfer: _Transfer) -> None:
        with self.lock:
            self.transfers[transfer.id] = transfer
        self._push(transfer)
        self._schedule(transfer)

    def _schedule(self, transfer: _Transfer) -> None:
        with self.lock:
            if not transfer.scheduled and not self._closed:
                transfer.scheduled = True
                self._executor.submit(self._run, transfer)

    @staticmethod
    def _refused(raw: Any) -> dict[str, Any]:
        """The place of a song that cannot be taken."""
        song = raw if isinstance(raw, dict) else {}
        return {
            "invalid": True,
            "fileId": "",
            "suffix": "",
            "size": 0,
            "title": str(song.get("title") or "")[:500],
            "artist": str(song.get("artist") or "")[:500],
        }

    @staticmethod
    def _parse_song(raw: Any) -> dict[str, Any] | None:
        if not isinstance(raw, dict):
            return None
        file_id, suffix = raw.get("fileId"), raw.get("suffix")
        title = raw.get("title")
        size = raw.get("size", 0)
        if (
            not isinstance(file_id, str)
            or not FILE_ID.fullmatch(file_id)
            or not isinstance(suffix, str)
            or suffix.lower() not in UPLOAD_EXTENSIONS
            or not isinstance(title, str)
            or not title.strip()
            or isinstance(size, bool)
            or not isinstance(size, int)
            or size < 0
            or size > MAX_UPLOAD
        ):
            return None
        cover_url = raw.get("coverUrl")
        if isinstance(cover_url, str):
            parsed = urlsplit(cover_url)
            if parsed.scheme != "https" or not parsed.hostname:
                cover_url = ""
        else:
            cover_url = ""
        fields = (
            "track",
            "disc",
            "year",
            "durationMs",
            "bitRate",
            "sampleRate",
            "bitDepth",
        )
        result = {
            "fileId": file_id,
            "suffix": suffix.lower(),
            "title": title.strip()[:500],
            "artist": str(raw.get("artist") or "")[:500],
            "album": str(raw.get("album") or "")[:500],
            "albumArtist": str(raw.get("albumArtist") or "")[:500],
            "genre": str(raw.get("genre") or "")[:200],
            "isrc": str(raw.get("isrc") or "")[:20],
            "size": size,
            "coverUrl": cover_url,
        }
        for field in fields:
            value = raw.get(field)
            if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
                result[field] = value
        result["explicit"] = raw.get("explicit") is True
        return result

    def on_message(self, device_id: str, message: Any) -> bool:
        """Takes ``transfers.status`` and ``transfers.cancel`` from a phone."""
        if not isinstance(message, dict):
            return False
        kind = message.get("type")
        if kind not in ("transfers.status", "transfers.cancel"):
            return False
        raw_id = message.get("transferId")
        transfer_id = raw_id if isinstance(raw_id, str) else ""
        with self.lock:
            # The phone says it stopped: no need to tell it again.
            if self.unsent_cancels.get(transfer_id) == device_id and (
                kind == "transfers.cancel"
                or message.get("state") in ("done", "cancelled", "failed")
            ):
                del self.unsent_cancels[transfer_id]
            outgoing = self.outgoing.get(transfer_id)
            incoming = self.transfers.get(transfer_id)
        if outgoing is not None and outgoing["device"] == device_id:
            if kind == "transfers.cancel":
                self._end_outgoing(outgoing, "cancelled")
            else:
                self._phone_status(outgoing, message)
        elif (
            kind == "transfers.cancel"
            and incoming is not None
            and incoming.device == device_id
        ):
            self._cancel_incoming(incoming)
        return True

    def _phone_status(self, record: dict[str, Any], message: dict[str, Any]) -> None:
        total = record["total"]
        index = message.get("index", 0)
        state = message.get("state")
        if (
            type(message.get("total")) is not int
            or message["total"] != total
            or type(index) is not int
            or not 0 <= index <= total
            or state not in ("queued", "running", "done", "cancelled", "failed")
        ):
            return
        with self.lock:
            # One that ended here stays so, unless it ended only because
            # the phone was away: the phone may have gone on with it.
            if record["state"] not in _ACTIVE and not record.get("late"):
                return
            progress = state == record["state"] and index == record["index"]
            received, size = message.get("received", 0), message.get("size")
            reason = message.get("reason")
            record.update(
                state=state,
                index=index,
                received=max(0, received) if type(received) is int else 0,
                size=size if type(size) is int and size > 0 else None,
                skipped=_indexes(message.get("skipped"), total),
                failed=_indexes(message.get("failed"), total),
                reason=reason[:100] if isinstance(reason, str) else None,
                waiting=message.get("waiting") is True and state in _ACTIVE,
                late=False,
            )
            progress = progress and not record["waiting"]
            self._drop_timer(record)
        self._notify_outgoing(record, progress=progress)

    @staticmethod
    def _drop_timer(record: dict[str, Any]) -> None:
        timer = record.pop("timer", None)
        if timer is not None:
            timer.cancel()

    def _arm(self, record: dict[str, Any], delay: float, end: Callable[[], None]):
        self._drop_timer(record)
        record["timer"] = threading.Timer(delay, end)
        record["timer"].daemon = True
        record["timer"].start()

    def _end_outgoing(
        self, record: dict[str, Any], state: str, reason: str | None = None
    ) -> None:
        with self.lock:
            if record["state"] not in _ACTIVE:
                return
            self._drop_timer(record)
            record.update(state=state, reason=reason, waiting=False, late=False)
        self._notify_outgoing(record)
        self._trim()

    def _trim(self) -> None:
        """Keeps only the last finished transfers."""
        with self.lock:
            done = [k for k, t in self.transfers.items() if t.state not in _ACTIVE]
            for key in done[:-MAX_FINISHED]:
                del self.transfers[key]
            done = [k for k, r in self.outgoing.items() if r["state"] not in _ACTIVE]
            for key in done[:-MAX_FINISHED]:
                del self.outgoing[key]

    # -- the user's controls --------------------------------------------

    def cancel(self, transfer_id: str) -> None:
        """Stop, from this computer."""
        with self.lock:
            record = self.outgoing.get(transfer_id)
            incoming = self.transfers.get(transfer_id)
        if incoming is not None:
            self._cancel_incoming(incoming)
        elif record is None:
            raise CommandError("not_found", "No such transfer")
        elif record["state"] in _ACTIVE:
            device = record["device"]
            # Kept until the phone confirms: a drop may eat the message.
            with self.lock:
                self.unsent_cancels[transfer_id] = device
                while len(self.unsent_cancels) > MAX_FINISHED:
                    del self.unsent_cancels[next(iter(self.unsent_cancels))]
            if device not in self.connected():
                self._end_outgoing(record, "cancelled")
                return
            self.send(device, {"type": "transfers.cancel", "transferId": transfer_id})
            with self.lock:
                self._arm(
                    record,
                    CANCEL_S,
                    lambda: self._end_outgoing(record, "cancelled"),
                )

    def retry(self, transfer_id: str) -> None:
        """Copies the songs that did not make it, as a new transfer."""
        with self.lock:
            record = self.outgoing.get(transfer_id)
            incoming = self.transfers.get(transfer_id)
        if record is not None:
            left = self._public_status(record).get("retry") or []
            device = record["device"]
        elif incoming is not None:
            left = self._incoming_retry(incoming)
            device = incoming.device
        else:
            raise CommandError("not_found", "No such transfer")
        if not left:
            raise CommandError("invalid", "There is nothing to retry")
        if device not in self.connected():
            raise CommandError("not_found", "That phone is not connected")
        if record is not None:
            self.send_to_phone(device, [record["songs"][i]["songId"] for i in left])
            # Replaced: a phone still running it stops.
            self.send(device, {"type": "transfers.cancel", "transferId": transfer_id})
        elif incoming is not None:
            self.receive(device, [incoming.songs[i] for i in left])
        with self.lock:
            self.outgoing.pop(transfer_id, None)
            self.transfers.pop(transfer_id, None)
        self._changed()

    def clear_finished(self) -> None:
        with self.lock:
            self.outgoing = {
                k: v for k, v in self.outgoing.items() if v["state"] in _ACTIVE
            }
            self.transfers = {
                k: v for k, v in self.transfers.items() if v.state in _ACTIVE
            }
        self._changed()

    def _incoming_retry(self, transfer: _Transfer) -> list[int]:
        # A phone's own offer is retried on the phone, which has its files.
        if not transfer.local or transfer.reason == "unpaired":
            return []
        return _retryable(
            transfer.state, transfer.index, len(transfer.songs), transfer.failed
        )

    # -- phones coming and going ----------------------------------------

    def disconnected(self, device_id: str) -> None:
        """Its transfers wait for the phone when they can."""
        if device_id in self.connected():
            return  # An old session ending after the phone came back.
        with self.lock:
            incoming = [
                t
                for t in self.transfers.values()
                if t.device == device_id and t.state in _ACTIVE
            ]
            outgoing = [
                r
                for r in self.outgoing.values()
                if r["device"] == device_id and r["state"] in _ACTIVE
            ]
        for transfer in incoming:
            self._lost(transfer)
        for record in outgoing:
            if record["transferId"] in self.unsent_cancels:
                self._end_outgoing(record, "cancelled")
                continue
            with self.lock:
                if record.get("waiting"):
                    continue
                record["waiting"] = True
                self._arm(record, self.window_s, partial(self._outgoing_lost, record))
            self._notify_outgoing(record)

    def _outgoing_lost(self, record: dict[str, Any]) -> None:
        if not record.get("waiting"):
            return
        self._end_outgoing(record, "failed", "disconnected")
        record["late"] = True

    def phone_back(self, device_id: str) -> None:
        with self.lock:
            incoming = [t for t in self.transfers.values() if t.device == device_id]
            outgoing = [r for r in self.outgoing.values() if r["device"] == device_id]
            cancels = [k for k, v in self.unsent_cancels.items() if v == device_id]
        for transfer in incoming:
            self._resume(transfer)
        for record in outgoing:
            if record["state"] in _ACTIVE and record.get("waiting"):
                self._drop_timer(record)
                record["waiting"] = False
                self._notify_outgoing(record)
        for transfer_id in cancels:
            self.send(
                device_id, {"type": "transfers.cancel", "transferId": transfer_id}
            )

    def forget(self, device_id: str) -> None:
        """Unpaired: its transfers end here, with nothing to take up."""
        with self.lock:
            incoming = [t for t in self.transfers.values() if t.device == device_id]
            outgoing = [r for r in self.outgoing.values() if r["device"] == device_id]
            for transfer_id, device in list(self.unsent_cancels.items()):
                if device == device_id:
                    del self.unsent_cancels[transfer_id]
        for transfer in incoming:
            transfer.gave_up = None
            transfer.local = False
            transfer.cancelled.set()
            self._finish(transfer, "cancelled", "unpaired")
        for record in outgoing:
            record["late"] = False
            self._end_outgoing(record, "cancelled", "unpaired")

    def stop_device(self, device_id: str) -> None:
        """It may not copy songs any more: as Stop on each of its transfers."""
        with self.lock:
            active = [
                t.id
                for t in self.transfers.values()
                if t.device == device_id and t.state in _ACTIVE
            ]
            active += [
                r["transferId"]
                for r in self.outgoing.values()
                if r["device"] == device_id and r["state"] in _ACTIVE
            ]
        for transfer_id in active:
            with contextlib.suppress(CommandError):  # cleared meanwhile
                self.cancel(transfer_id)

    def _lost(self, transfer: _Transfer) -> None:
        with self.lock:
            if transfer.state not in _ACTIVE or transfer.waiting:
                return
            if transfer.can_wait:
                transfer.waiting = transfer.dropped = True
                transfer.received = 0
                transfer.timer = threading.Timer(
                    self.window_s, self._give_up, (transfer,)
                )
                transfer.timer.daemon = True
                transfer.timer.start()
        if transfer.can_wait:
            self._push(transfer)
        else:
            transfer.cancelled.set()
            self._finish(transfer, "failed", "disconnected")

    def _give_up(self, transfer: _Transfer) -> None:
        with self.lock:
            if not transfer.waiting:
                return
            transfer.gave_up = time.monotonic()
            transfer.cancelled.set()
        self._finish(transfer, "failed", "disconnected")

    def _resume(self, transfer: _Transfer) -> None:
        with self.lock:
            if transfer.state not in _ACTIVE or not transfer.waiting:
                return
            transfer.waiting = False
            if transfer.timer is not None:
                transfer.timer.cancel()
            # A run still saving a song goes straight on.
            if not transfer.scheduled:
                transfer.state = "queued"
        self._push(transfer)
        self._schedule(transfer)

    def _cancel_incoming(self, transfer: _Transfer) -> None:
        transfer.gave_up = None
        transfer.cancelled.set()
        self._finish(transfer, "cancelled")

    def send_to_phone(self, device_id: str, song_ids: list[str]) -> dict[str, Any]:
        # The page knows phones as Mornye Connect devices: ``phone:<id>``.
        device_id = device_id.removeprefix("phone:")
        if device_id not in self.connected():
            raise CommandError("not_found", "That phone is not connected")
        if not isinstance(song_ids, list) or not song_ids:
            raise CommandError("invalid", "Select at least one song")
        if len(song_ids) > 5000 or any(
            not isinstance(value, str) for value in song_ids
        ):
            raise CommandError("invalid", "Invalid song selection")
        catalog = self.catalog()
        if catalog is None:
            raise CommandError("unavailable", "The catalog is not ready")
        selected = []
        for value in song_ids:
            song_id = value.removeprefix("l:")
            song = catalog.index.songs.get(song_id) or catalog.song_for_path(value)
            if song is not None:
                selected.append(song)
        if not selected:
            raise CommandError("not_found", "No selected songs are in this library")
        offered = []
        transfer_ids = []
        fmt = link_send_format.current()
        # A direct link opens for whoever holds it.
        direct = link_direct.current() if self.may_stream(device_id) else None
        for start in range(0, len(selected), MAX_SONGS):
            songs = selected[start : start + MAX_SONGS]
            transfer_id = secrets.token_hex(16)
            wire_songs = [self._outgoing_song(song, fmt, direct) for song in songs]
            record = {
                "transferId": transfer_id,
                "direction": "outgoing",
                "device": device_id,
                "state": "running",
                "total": len(wire_songs),
                "index": 0,
                "received": 0,
                "skipped": [],
                "failed": [],
                "songs": wire_songs,
                "deviceName": self.device_name(device_id),
            }
            with self.lock:
                self.outgoing[transfer_id] = record
                while len(self.outgoing) > 200:
                    oldest = next(iter(self.outgoing))
                    self.outgoing.pop(oldest, None)
            self.send(
                device_id,
                {
                    "type": "transfers.offer",
                    "transferId": transfer_id,
                    "songs": wire_songs,
                },
            )
            self._notify_outgoing(record)
            transfer_ids.append(transfer_id)
            offered.extend(wire_songs)
        return {
            "transferIds": transfer_ids,
            "offered": len(offered),
            "skipped": len(song_ids) - len(offered),
        }

    def _outgoing_song(
        self,
        song: Any,
        fmt: str = link_send_format.LOSSLESS,
        direct: link_direct.DirectSource | None = None,
    ) -> dict[str, Any]:
        path = Path(song.path)
        try:
            size = path.stat().st_size
        except OSError:
            size = 0
        suffix = str(song.suffix or path.suffix.lstrip(".")).lower()
        urls: list[str] = []
        if link_send_format.converts(path, fmt):
            # Sent as a smaller copy, made when the phone downloads it: its
            # size is not known yet.
            suffix, size = link_send_format.extension(fmt), 0
            with self.lock:
                self.send_formats[song.id] = fmt
                while len(self.send_formats) > 20000:
                    self.send_formats.pop(next(iter(self.send_formats)))
        else:
            with self.lock:
                self.send_formats.pop(song.id, None)
            # As stored: the phone may fetch it straight from the library's
            # server (link_direct), else through this computer as before.
            # ``urls`` in the order to try: home, then from outside.
            urls = direct.urls_for(path) if direct is not None else []
        return {
            "songId": f"l:{song.id}",
            "suffix": suffix,
            "title": str(song.title or path.stem),
            "artist": str(song.artist or ""),
            **({"size": size} if size > 0 else {}),
            **({"album": song.album} if song.album else {}),
            **(
                {"albumArtist": ", ".join(song.album_artists)}
                if song.album_artists
                else {}
            ),
            **({"track": song.track} if song.track > 0 else {}),
            **({"disc": song.disc} if song.disc > 0 else {}),
            **({"year": song.year} if song.year > 0 else {}),
            **({"genre": song.genre_tag or song.genre} if song.genre else {}),
            **({"durationMs": song.duration * 1000} if song.duration > 0 else {}),
            **({"isrc": song.isrc} if song.isrc else {}),
            **({"url": urls[0], "urls": urls} if urls else {}),
        }

    def download_copy(self, song_id: str) -> Path | None:
        """The file a phone's Subsonic ``download`` of ``song_id`` gets when
        it was offered in a smaller format (send_formats); None for the
        song as stored. Raises OSError when the copy cannot be made: the
        phone named the song for that format, so the original will not do."""
        song_id = song_id.removeprefix("l:")
        with self.lock:
            fmt = self.send_formats.get(song_id)
        if fmt is None:
            return None
        catalog = self.catalog()
        song = catalog.index.songs.get(song_id)
        if song is None:
            return None
        return link_send_format.send_copy(Path(song.path), fmt)

    def list_status(self) -> dict[str, Any]:
        with self.lock:
            outgoing = [self._public_status(value) for value in self.outgoing.values()]
            incoming = [
                self._incoming_status(value) for value in self.transfers.values()
            ]
        return {"transfers": [*outgoing, *incoming]}

    def _public_status(self, record: dict[str, Any]) -> dict[str, Any]:
        # The song metadata is sent once in transfers.offer. Keep status
        # snapshots small even when a phone is copying a large queue.
        fields = (
            "transferId",
            "direction",
            "device",
            "deviceName",
            "state",
            "total",
            "index",
            "received",
            "size",
            "skipped",
            "failed",
            "reason",
            "waiting",
        )
        out: dict[str, Any] = {
            key: record[key] for key in fields if record.get(key) is not None
        }
        out.update(self._song_at(record["songs"], record["index"]))
        left = _retryable(
            record["state"], record["index"], record["total"], record["failed"]
        )
        if left and record.get("reason") != "unpaired":
            out["retry"] = left
        return out

    def _incoming_status(self, transfer: _Transfer) -> dict[str, Any]:
        out: dict[str, Any] = {
            **transfer.status(),
            "direction": "incoming",
            "device": transfer.device,
            "deviceName": transfer.name,
            **self._song_at(transfer.songs, transfer.index),
        }
        if retry := self._incoming_retry(transfer):
            out["retry"] = retry
        return out

    @staticmethod
    def _song_at(songs: list[dict[str, Any]], index: int) -> dict[str, str]:
        song = songs[min(index, len(songs) - 1)]
        return {"title": song["title"], "artist": song["artist"]}

    def _emit(self, payload: dict[str, Any] | None) -> None:
        try:
            from .hub import get_connect_hub

            get_connect_hub(self.owner()).emit("app_link_transfer_changed", payload)
        except Exception:
            logger.debug("[link] could not notify transfer page", exc_info=True)

    def _changed(self) -> None:
        """Rows came or went: the page reads the list again."""
        self._emit(None)

    def _notify_outgoing(
        self, record: dict[str, Any], *, progress: bool = False
    ) -> None:
        now = time.monotonic()
        if progress and now - record.get("reported", 0.0) < PROGRESS_S:
            return
        record["reported"] = now
        self._emit(self._public_status(record))

    def _push(self, transfer: _Transfer, *, progress: bool = False) -> None:
        """Tells the phone and the page where an incoming transfer stands."""
        now = time.monotonic()
        with self.lock:
            if progress and now - transfer.reported < PROGRESS_S:
                return
            transfer.reported = now
            status = transfer.status()
            page = self._incoming_status(transfer)
        self.send(transfer.device, {"type": "transfers.status", **status})
        self._emit(page)

    def in_use(self) -> set[str]:
        """Received files an unfinished transfer still wants."""
        with self.lock:
            active = [t for t in self.transfers.values() if t.state in _ACTIVE]
            return {t.file for t in active} | {
                f"{song['fileId']}.{song['suffix']}"
                for t in active
                for song in t.songs[t.index :]
            }

    def close(self) -> None:
        with self.lock:
            self._closed = True
            for record in self.outgoing.values():
                self._drop_timer(record)
            for transfer in self.transfers.values():
                if transfer.timer is not None:
                    transfer.timer.cancel()
                if transfer.state in _ACTIVE:
                    transfer.cancelled.set()
        self._executor.shutdown(wait=False, cancel_futures=True)
        # A song being saved is let finish: nothing half written is left.
        if self._saving.acquire(timeout=SAVE_GRACE_S):
            self._saving.release()

    def _finish(
        self, transfer: _Transfer, state: str, reason: str | None = None
    ) -> None:
        with self.lock:
            if transfer.state not in _ACTIVE:
                return
            transfer.state, transfer.reason = state, reason
            transfer.waiting = False
            if transfer.timer is not None:
                transfer.timer.cancel()
            if state == "done":
                transfer.index = len(transfer.songs)
        self._push(transfer)
        self._trim()
        if transfer.saved:
            self._rescan()

    def _rescan(self) -> None:
        try:
            self.scan()
            for peer in self.connected():
                self.send(peer, {"type": "catalog.changed"})
        except Exception:
            logger.warning("[link] catalog scan after transfer failed", exc_info=True)

    def _run(self, transfer: _Transfer) -> None:
        try:
            self._copy(transfer)
        except Exception:
            logger.warning("[link] a transfer stopped", exc_info=True)
            self._finish(transfer, "failed", "error")
        finally:
            with self.lock:
                transfer.scheduled = False
                # Its phone came back while this run was leaving.
                if transfer.state in _ACTIVE and not transfer.waiting:
                    self._schedule(transfer)

    def _copy(self, transfer: _Transfer) -> None:
        """Goes on from ``transfer.index`` until it ends or has to wait."""
        with self.lock:
            if transfer.state not in _ACTIVE or transfer.waiting:
                return
            transfer.state = "running"
        self._push(transfer)
        while transfer.index < len(transfer.songs):
            if transfer.state not in _ACTIVE or transfer.waiting:
                return
            if transfer.device not in self.connected():
                self._lost(transfer)
                return
            # Narrowed between the offer or an earlier song and this one.
            if not self.may_receive(transfer.device):
                self._finish(transfer, "failed", HOST_FORBIDDEN)
                return
            index = transfer.index
            song = transfer.songs[index]
            transfer.received, transfer.size = 0, song["size"] or None
            self._push(transfer, progress=True)
            outcome = self._receive_song(transfer, song)
            if outcome is None:
                return
            if outcome == "saved":
                transfer.saved += 1
                # Stopped while it was being saved: _finish saw none yet.
                if transfer.state not in _ACTIVE:
                    self._rescan()
            elif outcome == "skipped":
                transfer.skipped.append(index)
            else:
                transfer.failed.append(index)
            transfer.index = index + 1
            transfer.received, transfer.size, transfer.file = 0, None, ""
            transfer.dropped = transfer.asked_again = False
            if outcome == "no_space":
                # The next songs would not fit either.
                self._finish(transfer, "failed", "no_space")
                return
            if transfer.silent >= MAX_SILENT:
                self._finish(transfer, "failed", "timeout")
                return
            self._push(transfer)
        self._finish(transfer, "done")

    def _receive_song(self, transfer: _Transfer, song: dict[str, Any]) -> str | None:
        """saved, skipped, failed or no_space; None when the transfer stopped
        or waits."""
        if song.get("invalid"):
            return "failed"
        if self._library_has(song):
            return "skipped"
        name = f"{song['fileId']}.{song['suffix']}"

        def progress(received: int, size: int) -> None:
            transfer.received, transfer.size = received, size or transfer.size
            self._push(transfer, progress=True)

        while True:
            cancel = transfer.cancelled
            try:
                path = self.requests.fetch(
                    transfer.device,
                    name,
                    keep=True,
                    size=song["size"],
                    cancel=cancel,
                    progress=progress,
                )
            except CommandError as error:
                if cancel.is_set() or transfer.state not in _ACTIVE:
                    return None
                if error.code == "disconnected":
                    if transfer.device in self.connected():
                        # Back already: asked again at once.
                        transfer.dropped = True
                        continue
                    self._lost(transfer)
                    return None
                if transfer.waiting:
                    return None
                if error.code == "no_space":
                    return "no_space"
                if error.code in ("forbidden", HOST_FORBIDDEN):
                    self._finish(transfer, "failed", error.code)
                    return None
                # An upload the drop cut off fails late: asked once more.
                if transfer.dropped and not transfer.asked_again:
                    transfer.dropped, transfer.asked_again = False, True
                    continue
                if error.code == "timeout":
                    transfer.silent += 1
                logger.info("[link] could not receive a song: %s", error.message)
                return "failed"
            break
        transfer.silent = 0
        transfer.file = path.name
        try:
            with self._saving:
                if cancel.is_set():
                    return None
                return self._save_song(transfer.device, path, song)
        except Exception as error:
            logger.warning("[link] could not save received song", exc_info=True)
            return "no_space" if is_no_space(error) else "failed"

    def _library_has(self, song: dict[str, Any]) -> bool:
        from .model import TrackRef

        try:
            catalog = self.catalog()
            if catalog is None:
                return False
            ref = TrackRef(
                title=song["title"],
                artist=song["artist"],
                album=song["album"] or None,
                durationMs=song.get("durationMs") or None,
                isrc=song["isrc"] or None,
            )
            return catalog.song_for_ref(ref) is not None
        except Exception:
            logger.warning("[link] could not look up a received song", exc_info=True)
            return False

    def _save_song(self, device_id: str, source: Path, song: dict[str, Any]) -> str:
        from ..config import OutputConfig, apply_output_layout
        from ..models import TrackMetadata
        from ...application.output_service import OutputService

        api = self.api_for(self.owner())
        output = OutputConfig(directory=Path(api.download_dir))
        apply_output_layout(output, api.load_settings())
        metadata = TrackMetadata(
            id=f"link:{device_id}:{song['fileId']}",
            title=song["title"],
            artists=song["artist"],
            album=song["album"],
            album_artist=song["albumArtist"] or song["artist"],
            isrc=song["isrc"],
            track_number=song.get("track", 0),
            disc_number=song.get("disc", 1),
            release_date=str(song.get("year") or ""),
            duration_ms=song.get("durationMs", 0),
            genre=song["genre"],
            cover_url=song["coverUrl"],
            is_explicit=song["explicit"],
        )
        extension = source.suffix.lower()
        target = OutputService(output).path_for(
            metadata, extension=extension, position=song.get("track", 1)
        )
        # Names Windows takes too (CON, NUL.txt, a trailing dot).
        root = Path(output.directory).resolve()
        *folders, filename = target.relative_to(root).parts
        folder = root.joinpath(
            *(safe_name(part, max_bytes=MAX_FILENAME_BYTES) for part in folders)
        )
        stem = filename[: -len(extension)]
        from ..local_processor import retag_keeping_async
        from ..tagger import SUPPORTED_SUFFIXES, EmbedOptions, read_embedded_tags

        folder.mkdir(parents=True, exist_ok=True)
        # Only old ones: another computer may be writing to this NAS folder.
        _remove_leftovers(str(folder), _LEFTOVER, STALE_PART_S)
        token = secrets.token_hex(16)
        # Tagged as a copy: the received file may be playing. Both temporary
        # names are ones no library scan shows.
        work = source.with_name(f".save-{token}{extension}")
        temp = folder / f".mornye-link-{token}.part"
        try:
            shutil.copyfile(source, work)
            # A format with no tag support goes into the library as it arrived.
            if extension in SUPPORTED_SUFFIXES:
                embedded = read_embedded_tags(work)
                asyncio.run(
                    retag_keeping_async(
                        work,
                        metadata,
                        EmbedOptions(
                            cover_url=metadata.cover_url,
                            enrich=False,
                            embed_lyrics=False,
                        ),
                        cover_data=embedded.cover_data,
                        same_recording=True,
                    )
                )
            shutil.copyfile(work, temp)
            result = self._publish(temp, folder, stem, extension, work)
        finally:
            work.unlink(missing_ok=True)
            temp.unlink(missing_ok=True)
        # The song is saved whatever happens here: when in doubt, or while a
        # player holds it open, the received file stays.
        try:
            if source.name not in self.requests.in_use():
                source.unlink(missing_ok=True)
        except Exception:
            logger.warning("[link] kept a received file", exc_info=True)
        return result

    @staticmethod
    def _publish(
        temp: Path, folder: Path, stem: str, extension: str, work: Path
    ) -> str:
        """Gives ``temp`` its name without replacing anything: a different
        song of that name keeps it, and this one is numbered."""
        for number in range(1, 1000):
            suffix = extension if number == 1 else f" ({number}){extension}"
            target = folder / safe_name(stem, "Unknown", suffix, MAX_FILENAME_BYTES)
            if not target.exists():
                try:
                    _rename_new(str(temp), str(target))
                    return "saved"
                except FileExistsError:
                    pass
            if _same_song(target, work):
                return "skipped"
        raise OSError("No free file name")


def _same_song(existing: Path, new: Path) -> bool:
    """Whether two files are surely the same recording: the same bytes, else
    the same track, disc and length, and the same ISRC or else title, artist
    and album. In doubt they are not, and both are kept."""
    import mutagen

    from ..tagger import read_embedded_tags

    try:
        if filecmp.cmp(existing, new, shallow=False):
            return True
        a = read_embedded_tags(existing, include_cover=False).tags
        b = read_embedded_tags(new, include_cover=False).tags
        lengths = [mutagen.File(path).info.length for path in (existing, new)]
    except Exception:
        return False
    if not a.get("TITLE") or not b.get("TITLE") or not all(lengths):
        return False
    if abs(lengths[0] - lengths[1]) > 2 or any(
        str(a.get(key, "")) != str(b.get(key, ""))
        for key in ("TRACKNUMBER", "DISCNUMBER")
    ):
        return False
    if a.get("ISRC") and b.get("ISRC"):
        return a["ISRC"].upper() == b["ISRC"].upper()
    return all(
        str(a.get(key, "")).casefold() == str(b.get(key, "")).casefold()
        for key in ("TITLE", "ARTIST", "ALBUM")
    )


__all__ = ["LinkTransfers"]
