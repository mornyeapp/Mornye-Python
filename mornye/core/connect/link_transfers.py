"""Receive phone-to-server Link transfers into the account's library folder."""

from __future__ import annotations

import asyncio
import logging
import re
import shutil
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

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
WAIT_S = 300


class _Transfer:
    def __init__(self, transfer_id: str, device_id: str, songs: list[dict[str, Any]]):
        self.id = transfer_id
        self.device = device_id
        self.songs = songs
        self.index = 0
        self.received = 0
        self.size: int | None = None
        self.skipped: list[int] = []
        self.failed: list[int] = []
        self.state = "queued"
        self.reason: str | None = None
        self.cancelled = threading.Event()
        self.started_ms = int(time.time() * 1000)
        self.lock = threading.RLock()

    def status(self) -> dict[str, Any]:
        with self.lock:
            return {
                "transferId": self.id,
                "state": self.state,
                "total": len(self.songs),
                "index": self.index,
                "received": self.received,
                "size": self.size,
                "skipped": list(self.skipped),
                "failed": list(self.failed),
                **({"reason": self.reason} if self.reason else {}),
            }


class LinkTransfers:
    """The incoming half of Link transfers; state is intentionally in memory."""

    def __init__(
        self,
        send: Callable[[str, dict[str, Any]], None],
        connected: Callable[[], list[str]],
        received_dir: Callable[[], Path],
        owner: Callable[[], str | None],
        api_for: Callable[[str | None], Any],
        catalog: Callable[[], Any],
        scan: Callable[[], None],
    ) -> None:
        self.send = send
        self.connected = connected
        self.received_dir = received_dir
        self.owner = owner
        self.api_for = api_for
        self.catalog = catalog
        self.scan = scan
        self.lock = threading.RLock()
        self._executor = ThreadPoolExecutor(
            max_workers=1, thread_name_prefix="mornye-link-transfer"
        )
        self.transfers: dict[str, _Transfer] = {}
        self.by_file: dict[str, str] = {}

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
        songs = [self._parse_song(raw) for raw in raw_songs[:MAX_SONGS]]
        if not songs or any(song is None for song in songs):
            raise CommandError("invalid", "No valid songs to receive")
        accepted = [song for song in songs if song is not None]
        file_ids = [song["fileId"] for song in accepted]
        if len(file_ids) != len(set(file_ids)):
            raise CommandError("invalid", "A transfer cannot repeat a file id")
        with self.lock:
            known = self.transfers.get(transfer_id)
            if known is not None:
                if known.device == device_id:
                    return {"accepted": len(known.songs)}
                raise CommandError("invalid", "The transfer id is taken")
            if any(file_id in self.by_file for file_id in file_ids):
                raise CommandError("invalid", "A file is already being transferred")
            active = sum(
                transfer.state in {"queued", "running"}
                for transfer in self.transfers.values()
            )
            if active >= MAX_ACTIVE_TRANSFERS:
                raise CommandError("unavailable", "Too many transfers are queued")
            transfer = _Transfer(transfer_id, device_id, accepted)
            self.transfers[transfer_id] = transfer
            for file_id in file_ids:
                self.by_file[file_id] = transfer_id
        self._push(transfer)
        self._executor.submit(self._run, transfer)
        return {"accepted": len(accepted)}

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
            or size > 1 << 30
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
        if not isinstance(message, dict) or message.get("type") != "transfers.cancel":
            return False
        transfer_id = message.get("transferId")
        with self.lock:
            transfer = self.transfers.get(transfer_id)
        if transfer is not None and transfer.device == device_id:
            transfer.cancelled.set()
            self._push(transfer)
        return True

    def disconnected(self, device_id: str) -> None:
        with self.lock:
            active = [
                transfer
                for transfer in self.transfers.values()
                if transfer.device == device_id
                and transfer.state in {"queued", "running"}
            ]
        for transfer in active:
            transfer.cancelled.set()

    def close(self) -> None:
        with self.lock:
            active = list(self.transfers.values())
        for transfer in active:
            if transfer.state in {"queued", "running"}:
                transfer.cancelled.set()
        self._executor.shutdown(wait=False)

    def file_progress(self, name: str, received: int, *, final: bool = False) -> None:
        file_id, dot, _suffix = name.partition(".")
        if not dot:
            return
        with self.lock:
            transfer_id = self.by_file.get(file_id)
            transfer = self.transfers.get(transfer_id or "")
        if transfer is None or transfer.state != "running":
            return
        with transfer.lock:
            if transfer.index >= len(transfer.songs):
                return
            song = transfer.songs[transfer.index]
            if song["fileId"] != file_id:
                return
            transfer.received = max(0, received)
            transfer.size = song["size"] or (received if final else None)
        self._push(transfer)

    def _run(self, transfer: _Transfer) -> None:
        with transfer.lock:
            transfer.state = "running"
        self._push(transfer)
        saved = False
        for index, song in enumerate(transfer.songs):
            if transfer.cancelled.is_set():
                break
            path = self._await_file(transfer, song)
            if path is None:
                if not transfer.cancelled.is_set():
                    transfer.failed.append(index)
                continue
            try:
                result = self._save_song(transfer.device, path, song)
                if result == "skipped":
                    transfer.skipped.append(index)
                else:
                    saved = True
            except Exception:
                logger.warning("[link] could not save received song", exc_info=True)
                transfer.failed.append(index)
            with transfer.lock:
                transfer.index = index + 1
                transfer.received = 0
                transfer.size = None
            self._push(transfer)
        with transfer.lock:
            if transfer.cancelled.is_set():
                transfer.state = "cancelled"
            elif transfer.reason and not saved:
                transfer.state = "failed"
            else:
                transfer.state = "done"
            transfer.index = max(
                transfer.index,
                len(transfer.songs) if transfer.state == "done" else transfer.index,
            )
        self._push(transfer)
        if saved:
            try:
                self.scan()
                for peer in self.connected():
                    self.send(peer, {"type": "catalog.changed"})
            except Exception:
                logger.warning(
                    "[link] catalog scan after transfer failed", exc_info=True
                )
        with self.lock:
            for song in transfer.songs:
                self.by_file.pop(song["fileId"], None)

    def _await_file(self, transfer: _Transfer, song: dict[str, Any]) -> Path | None:
        path = self.received_dir() / f"{song['fileId']}.{song['suffix']}"
        deadline = time.monotonic() + WAIT_S
        with transfer.lock:
            transfer.index = transfer.songs.index(song)
            transfer.size = song["size"] or None
        self._push(transfer)
        while time.monotonic() < deadline:
            if transfer.cancelled.wait(0.2):
                return None
            if path.is_file():
                size = path.stat().st_size
                if song["size"] and size != song["size"]:
                    return None
                return path
            if transfer.device not in self.connected():
                transfer.reason = "disconnected"
                return None
        transfer.reason = "timeout"
        return None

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
        catalog = self.catalog()
        if catalog is not None:
            from .model import TrackRef

            ref = TrackRef(
                title=metadata.title,
                artist=metadata.artists,
                album=metadata.album or None,
                durationMs=metadata.duration_ms or None,
                isrc=metadata.isrc or None,
            )
            if catalog.song_for_ref(ref) is not None:
                source.unlink(missing_ok=True)
                return "skipped"
        target = OutputService(output).path_for(
            metadata, extension=f".{song['suffix']}", position=song.get("track", 1)
        )
        if target.exists():
            source.unlink(missing_ok=True)
            return "skipped"
        target.parent.mkdir(parents=True, exist_ok=True)
        from ..tagger import EmbedOptions, embed_metadata_async, read_embedded_tags

        embedded = read_embedded_tags(source)
        asyncio.run(
            embed_metadata_async(
                source,
                metadata,
                EmbedOptions(
                    cover_url=metadata.cover_url,
                    enrich=False,
                    embed_lyrics=False,
                ),
                cover_data=embedded.cover_data,
            )
        )
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(source), str(target))
        return "saved"

    def _push(self, transfer: _Transfer) -> None:
        self.send(
            transfer.device,
            {"type": "transfers.status", **transfer.status()},
        )


__all__ = ["LinkTransfers"]
