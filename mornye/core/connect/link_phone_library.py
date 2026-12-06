"""Phone music catalogs and on-demand files received over Mornye Link.

Phones upload their library in bounded NDJSON pages. The computer keeps one
committed catalog per paired device and exposes rows with stable virtual paths;
audio is requested only when a row is played.
"""

from __future__ import annotations

import base64
import binascii
import contextlib
import hashlib
import ipaddress
import json
import logging
import re
import secrets
import socket
import threading
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from .model import CommandError

logger = logging.getLogger(__name__)

_ID = re.compile(r"^[0-9a-f]{32}$")
_SOURCE = re.compile(
    r"^phone://(link-phone-[0-9a-f]{16})/([0-9a-f]{32})\.([a-z0-9]{2,8})$"
)
_MAX_SONGS = 100_000
_PAGE_SIZE = 500
_MAX_LINE = 4096
_MAX_COVER = 2 << 20
_MAX_COVERS = 1 << 30
_MAX_COVER_POST = 4 << 20
_MAX_COVER_URL = 5 << 20
_AUDIO = {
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


def _phone_key(device_id: str) -> str:
    return "link-phone-" + hashlib.sha256(device_id.encode("utf-8")).hexdigest()[:16]


def _clean_song(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    song_id = raw.get("fileId")
    ext = raw.get("suffix")
    if not isinstance(song_id, str) or not _ID.fullmatch(song_id):
        return None
    if not isinstance(ext, str) or ext.lower() not in _AUDIO:
        return None
    title = raw.get("title")
    if not isinstance(title, str) or not title:
        return None
    out: dict[str, Any] = {
        "fileId": song_id,
        "suffix": ext.lower(),
        "title": title[:500],
    }
    for key, limit in (
        ("artist", 500),
        ("album", 500),
        ("albumArtist", 500),
        ("genre", 300),
        ("isrc", 32),
        ("coverId", 256),
        ("coverUrl", 2048),
    ):
        value = raw.get(key)
        if isinstance(value, str):
            out[key] = value[:limit]
    for key in (
        "track",
        "disc",
        "year",
        "durationMs",
        "bitRate",
        "sampleRate",
        "bitDepth",
        "size",
        "addedMs",
    ):
        value = raw.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            out[key] = max(0, min(int(value), 10**12))
    out["explicit"] = raw.get("explicit") is True
    return out


class LinkPhoneLibrary:
    """Catalog storage and phone requests, scoped to one Link server."""

    def __init__(self, directory, received_dir, send, connected):
        self.directory = Path(directory) / "phone-catalogs"
        self.received_dir = received_dir
        self.send = send
        self.connected = connected
        self.lock = threading.RLock()
        self.pages: dict[str, dict[str, Any]] = {}
        self.waiters: dict[tuple[str, str, str], dict[str, Any]] = {}
        self._song_cache: dict[str, tuple[int, int, dict[str, dict[str, Any]]]] = {}

    def _folder(self, device_id: str) -> Path:
        return self.directory / _phone_key(device_id)

    def _catalog(self, device_id: str) -> tuple[str, list[dict[str, Any]]]:
        path = self._folder(device_id) / "catalog.ndjson"
        try:
            with path.open("r", encoding="utf-8") as file:
                header = json.loads(file.readline())
                version = (
                    str(header.get("version") or "") if isinstance(header, dict) else ""
                )
                songs = []
                for line in file:
                    if len(line.encode("utf-8")) > _MAX_LINE:
                        continue
                    with contextlib.suppress(ValueError):
                        song = _clean_song(json.loads(line))
                        if song:
                            songs.append(song)
                return version, songs
        except (OSError, ValueError):
            return "", []

    def op(self, op: str, method: str, args: dict[str, Any], device_id: str):
        if op == "phone/catalog":
            if method == "GET":
                version, _ = self._catalog(device_id)
                return {"version": version or None}
            if method != "POST":
                raise CommandError("invalid", "phone/catalog takes GET or POST")
            return self._catalog_page(args, device_id)
        if op == "phone/covers":
            if method == "GET":
                available = {
                    p.stem for p in (self._folder(device_id) / "covers").glob("*")
                }
                return {"ids": sorted(available)}
            if method != "POST":
                raise CommandError("invalid", "phone/covers takes GET or POST")
            return self._save_covers(args, device_id)
        raise CommandError("not_found", f"No such op: {op}")

    def _catalog_page(self, args: dict[str, Any], device_id: str) -> dict[str, Any]:
        version, offset, total, songs = (
            args.get("version"),
            args.get("offset"),
            args.get("total"),
            args.get("songs"),
        )
        if (
            not isinstance(version, str)
            or not version
            or len(version) > 128
            or isinstance(offset, bool)
            or not isinstance(offset, int)
            or offset < 0
            or isinstance(total, bool)
            or not isinstance(total, int)
            or not 0 <= total <= _MAX_SONGS
            or not isinstance(songs, list)
            or len(songs) > _PAGE_SIZE
            or offset + len(songs) > total
            or (not songs and total > 0)
        ):
            raise CommandError("invalid", "Invalid phone catalog page")
        cleaned = [_clean_song(row) for row in songs]
        if any(row is None for row in cleaned):
            raise CommandError("invalid", "A phone catalog song is malformed")
        with self.lock:
            state = self.pages.get(device_id)
            if offset == 0:
                state = {
                    "version": version,
                    "total": total,
                    "offset": 0,
                    "path": self._folder(device_id) / "catalog.ndjson.part",
                }
                self.pages[device_id] = state
                state["path"].parent.mkdir(parents=True, exist_ok=True)
                state["path"].write_text(
                    json.dumps({"version": version}) + "\n", encoding="utf-8"
                )
            if (
                state is None
                or state["version"] != version
                or state["total"] != total
                or state["offset"] != offset
            ):
                raise CommandError("conflict", "Phone catalog pages are out of order")
            with state["path"].open("a", encoding="utf-8") as file:
                for row in cleaned:
                    line = json.dumps(row, ensure_ascii=False, separators=(",", ":"))
                    if len(line.encode("utf-8")) > _MAX_LINE:
                        continue
                    file.write(line + "\n")
            state["offset"] += len(cleaned)
            if state["offset"] == total:
                state["path"].replace(self._folder(device_id) / "catalog.ndjson")
                self.pages.pop(device_id, None)
                committed = self._catalog(device_id)[1]
                self._song_cache.pop(_phone_key(device_id), None)
                self._prune_covers(device_id, {s.get("coverId", "") for s in committed})
                self._prune_deleted(device_id, {s["fileId"] for s in committed})
            return {"ok": True}

    def _save_covers(self, args: dict[str, Any], device_id: str) -> dict[str, Any]:
        covers = args.get("covers")
        if not isinstance(covers, list) or len(covers) > 100:
            raise CommandError("invalid", "covers must be a list")
        if len(json.dumps(args, separators=(",", ":"))) > _MAX_COVER_POST:
            raise CommandError("invalid", "Cover upload is too large")
        folder = self._folder(device_id) / "covers"
        folder.mkdir(parents=True, exist_ok=True)
        total = sum(p.stat().st_size for p in folder.glob("*") if p.is_file())
        for item in covers:
            if not isinstance(item, dict):
                continue
            cover_id, ext, data = item.get("id"), item.get("ext"), item.get("data")
            if (
                not isinstance(cover_id, str)
                or not _ID.fullmatch(cover_id)
                or ext not in ("jpg", "png", "webp")
                or not isinstance(data, str)
            ):
                continue
            if any(p.stem == cover_id for p in folder.glob(f"{cover_id}.*")):
                continue
            try:
                raw = base64.b64decode(data, validate=True)
            except (binascii.Error, ValueError):
                continue
            if not raw or len(raw) > _MAX_COVER or total + len(raw) > _MAX_COVERS:
                continue
            (folder / f"{cover_id}.{ext}").write_bytes(raw)
            total += len(raw)
        return {"ok": True}

    def _prune_covers(self, device_id: str, keep: set[str]) -> None:
        folder = self._folder(device_id) / "covers"
        if not folder.exists():
            return
        _, songs = self._catalog(device_id)
        keep = {song.get("coverId", "") for song in songs} | keep
        for path in folder.glob("*"):
            if path.stem not in keep:
                with contextlib.suppress(OSError):
                    path.unlink()

    def _prune_deleted(self, device_id: str, current_ids: set[str]) -> None:
        folder = self._folder(device_id) / "deleted"
        for path in folder.glob("*") if folder.exists() else ():
            if path.name not in current_ids:
                with contextlib.suppress(OSError):
                    path.unlink()

    def rows(self) -> list[dict[str, Any]]:
        rows = []
        for folder in self.directory.iterdir() if self.directory.exists() else ():
            if not re.fullmatch(r"link-phone-[0-9a-f]{16}", folder.name):
                continue
            try:
                with (folder / "catalog.ndjson").open("r", encoding="utf-8") as file:
                    file.readline()
                    for line in file:
                        if len(line.encode("utf-8")) > _MAX_LINE:
                            continue
                        try:
                            song = _clean_song(json.loads(line))
                        except ValueError:
                            song = None
                        if song is None:
                            continue
                        if (folder / "deleted" / song["fileId"]).exists():
                            continue
                        ext = song["suffix"]
                        path = f"phone://{folder.name}/{song['fileId']}.{ext}"
                        cover = song.get("coverId", "")
                        candidates = (
                            list((folder / "covers").glob(f"{cover}.*"))
                            if cover and _ID.fullmatch(cover)
                            else []
                        )
                        rows.append(
                            {
                                "path": path,
                                "title": song.get("title") or song["fileId"],
                                "artist": song.get("artist", ""),
                                "album": song.get("album", ""),
                                "album_artist": song.get("albumArtist", ""),
                                "genre": song.get("genre", ""),
                                "isrc": song.get("isrc", ""),
                                "duration_s": round(song.get("durationMs", 0) / 1000),
                                "track_number": song.get("track", 0),
                                "disc_number": song.get("disc", 0),
                                "year": song.get("year", 0),
                                "bitrate": song.get("bitRate", 0),
                                "sample_rate": song.get("sampleRate", 0),
                                "bit_depth": song.get("bitDepth", 0),
                                "size": song.get("size", 0),
                                "added": round(song.get("addedMs", 0) / 1000),
                                "source": "phone",
                                "cover_path": str(candidates[0]) if candidates else "",
                            }
                        )
            except (OSError, ValueError):
                logger.debug("Could not read phone catalog %s", folder, exc_info=True)
        return rows

    def source(self, path: str) -> tuple[str, str, str] | None:
        match = _SOURCE.fullmatch(str(path or ""))
        if match and match.group(3) in _AUDIO:
            return match.group(1), match.group(2), match.group(3)
        return None

    def cover_path(self, path: str) -> Path | None:
        parsed = self.source(path)
        if not parsed:
            return None
        phone_key, file_id, _ext = parsed
        song = self._catalog_for_key(phone_key)[1].get(file_id)
        cover_id = song.get("coverId", "") if song else ""
        candidates = (
            list((self.directory / phone_key / "covers").glob(f"{cover_id}.*"))
            if isinstance(cover_id, str) and _ID.fullmatch(cover_id)
            else []
        )
        if candidates and candidates[0].suffix.lower() in (".jpg", ".png", ".webp"):
            return candidates[0]
        url = song.get("coverUrl", "") if song else ""
        return self._download_catalog_cover(phone_key, file_id, url)

    def _download_catalog_cover(
        self, phone_key: str, file_id: str, url: str
    ) -> Path | None:
        """Fetch and cache a catalog cover only from a public HTTP(S) host."""
        try:
            parsed = urlsplit(url)
            host = parsed.hostname or ""
            if (
                parsed.scheme not in {"http", "https"}
                or not host
                or parsed.username
                or parsed.password
            ):
                return None
            try:
                literal = ipaddress.ip_address(host)
            except ValueError:
                literal = None
            if literal is not None and (
                literal.is_private
                or literal.is_loopback
                or literal.is_link_local
                or literal.is_reserved
                or literal.is_multicast
                or literal.is_unspecified
            ):
                return None
            addresses = {
                entry[4][0]
                for entry in socket.getaddrinfo(
                    host,
                    parsed.port or (443 if parsed.scheme == "https" else 80),
                    type=socket.SOCK_STREAM,
                )
            }
            if not addresses or any(
                (address := ipaddress.ip_address(value)).is_private
                or address.is_loopback
                or address.is_link_local
                or address.is_reserved
                or address.is_multicast
                or address.is_unspecified
                for value in addresses
            ):
                return None
            import httpx

            folder = self.directory / phone_key / "covers"
            folder.mkdir(parents=True, exist_ok=True)
            stem = "url-" + hashlib.sha256(url.encode("utf-8")).hexdigest()
            for suffix in (".jpg", ".png", ".webp"):
                cached = folder / f"{stem}{suffix}"
                if cached.is_file():
                    return cached
            with httpx.Client(
                timeout=httpx.Timeout(12, connect=5), follow_redirects=False
            ) as client:
                with client.stream("GET", url) as response:
                    if not response.is_success:
                        return None
                    mime = (
                        response.headers.get("content-type", "")
                        .split(";", 1)[0]
                        .lower()
                    )
                    found = {
                        "image/jpeg": ".jpg",
                        "image/png": ".png",
                        "image/webp": ".webp",
                    }.get(mime)
                    if not found:
                        return None
                    suffix = found
                    body = bytearray()
                    for chunk in response.iter_bytes():
                        body.extend(chunk)
                        if len(body) > _MAX_COVER_URL:
                            return None
            signatures = {
                ".jpg": body.startswith(b"\xff\xd8\xff"),
                ".png": body.startswith(b"\x89PNG\r\n\x1a\n"),
                ".webp": body.startswith(b"RIFF") and body[8:12] == b"WEBP",
            }
            if not body or not signatures[suffix]:
                return None
            target = folder / f"{stem}{suffix}"
            target.write_bytes(body)
            return target
        except Exception:
            logger.debug("Could not download phone catalog cover", exc_info=True)
            return None

    def _catalog_for_key(self, phone_key: str) -> tuple[str, dict[str, dict[str, Any]]]:
        path = self.directory / phone_key / "catalog.ndjson"
        try:
            stat = path.stat()
            cached = self._song_cache.get(phone_key)
            if cached and cached[:2] == (stat.st_mtime_ns, stat.st_size):
                return "", cached[2]
            with path.open("r", encoding="utf-8") as file:
                header = json.loads(file.readline())
                version = (
                    str(header.get("version") or "") if isinstance(header, dict) else ""
                )
                songs = {}
                for line in file:
                    if len(line.encode("utf-8")) <= _MAX_LINE:
                        with contextlib.suppress(ValueError):
                            song = _clean_song(json.loads(line))
                            if song:
                                songs[song["fileId"]] = song
                self._song_cache[phone_key] = (stat.st_mtime_ns, stat.st_size, songs)
                return version, songs
        except (OSError, ValueError):
            return "", {}

    def resolve(self, path: str, timeout: float = 90.0) -> Path:
        parsed = self.source(path)
        if not parsed:
            raise CommandError("invalid", "Invalid phone song path")
        phone_key, file_id, ext = parsed
        song = self._catalog_for_key(phone_key)[1].get(file_id)
        if (
            song is None
            or song["suffix"] != ext
            or (self.directory / phone_key / "deleted" / file_id).exists()
        ):
            raise CommandError("not_found", "That phone song is no longer shared")
        target = self.received_dir() / f"{file_id}.{ext}"
        if target.is_file() and target.stat().st_size:
            return target
        device_id = None
        # A source ID maps back to a device only while that phone is connected.
        for device in self.connected():
            if _phone_key(device) == phone_key:
                device_id = device
                break
        if device_id is None:
            raise CommandError("unavailable", "That phone is not connected")
        name = f"{file_id}.{ext}"
        key = (device_id, "file", name)
        waiter: dict[str, Any] = {"event": threading.Event(), "error": "", "name": name}
        with self.lock:
            self.waiters[key] = waiter
        deadline = time.monotonic() + timeout
        try:
            self.send(device_id, {"type": "files.request", "name": waiter["name"]})
            while time.monotonic() < deadline:
                if target.is_file() and target.stat().st_size:
                    return target
                if waiter["event"].wait(0.25):
                    if waiter["error"]:
                        raise CommandError("unavailable", waiter["error"])
            raise CommandError("timeout", "The phone did not send the song in time")
        finally:
            with self.lock:
                self.waiters.pop(key, None)

    def lyrics(self, path: str, timeout: float = 6.0) -> str:
        parsed = self.source(path)
        if not parsed:
            return ""
        phone_key, file_id, ext = parsed
        song = self._catalog_for_key(phone_key)[1].get(file_id)
        if (
            song is None
            or song["suffix"] != ext
            or (self.directory / phone_key / "deleted" / file_id).exists()
        ):
            return ""
        device_id = next(
            (d for d in self.connected() if _phone_key(d) == phone_key), None
        )
        if device_id is None:
            return ""
        request_id = secrets.token_hex(16)
        key = (device_id, "lyrics", request_id)
        waiter: dict[str, Any] = {
            "event": threading.Event(),
            "lyrics": "",
            "name": f"{file_id}.{ext}",
        }
        with self.lock:
            self.waiters[key] = waiter
        try:
            self.send(
                device_id,
                {
                    "type": "files.lyrics.request",
                    "requestId": request_id,
                    "name": waiter["name"],
                },
            )
            waiter["event"].wait(timeout)
            return str(waiter["lyrics"] or "")
        finally:
            with self.lock:
                self.waiters.pop(key, None)

    def delete(self, path: str, timeout: float = 20.0) -> bool:
        parsed = self.source(path)
        if not parsed:
            return False
        phone_key, file_id, ext = parsed
        device_id = next(
            (d for d in self.connected() if _phone_key(d) == phone_key), None
        )
        name = f"{file_id}.{ext}"
        if (
            device_id is None
            or file_id not in self._catalog_for_key(phone_key)[1]
            or (self.directory / phone_key / "deleted" / file_id).exists()
        ):
            return False
        request_id = secrets.token_hex(16)
        key = (device_id, "delete", request_id)
        waiter: dict[str, Any] = {
            "event": threading.Event(),
            "name": name,
            "deleted": False,
        }
        with self.lock:
            self.waiters[key] = waiter
        try:
            self.send(
                device_id,
                {
                    "type": "files.delete.request",
                    "requestId": request_id,
                    "name": name,
                },
            )
            if not waiter["event"].wait(timeout) or not waiter["deleted"]:
                return False
            tombstone = self.directory / phone_key / "deleted" / file_id
            tombstone.parent.mkdir(parents=True, exist_ok=True)
            tombstone.write_text("", encoding="utf-8")
            return True
        finally:
            with self.lock:
                self.waiters.pop(key, None)

    def on_message(self, device_id: str, message: dict[str, Any]) -> bool:
        kind = message.get("type")
        with self.lock:
            if kind in ("files.sending", "files.failed"):
                name = message.get("name")
                if isinstance(name, str):
                    waiter = self.waiters.get((device_id, "file", name))
                    if waiter:
                        if kind == "files.failed":
                            waiter["error"] = str(
                                message.get("reason")
                                or "The phone could not send that song"
                            )
                            waiter["event"].set()
                        else:
                            file = message.get("file")
                            if file == waiter["name"]:
                                waiter["file"] = file
                                waiter["size"] = message.get("size")
                        return True
            elif kind == "files.lyrics":
                request_id = message.get("requestId")
                waiter = (
                    self.waiters.get((device_id, "lyrics", request_id))
                    if isinstance(request_id, str)
                    else None
                )
                if waiter:
                    lyrics = message.get("lyrics")
                    if (
                        message.get("name") == waiter["name"]
                        and message.get("error") is None
                        and isinstance(lyrics, str)
                        and len(lyrics.encode("utf-8")) <= 128 * 1024
                    ):
                        waiter["lyrics"] = lyrics
                    waiter["event"].set()
                    return True
            elif kind == "files.deleted":
                request_id = message.get("requestId")
                waiter = (
                    self.waiters.get((device_id, "delete", request_id))
                    if isinstance(request_id, str)
                    else None
                )
                if waiter and message.get("name") == waiter["name"]:
                    waiter["deleted"] = (
                        message.get("deleted") is True and message.get("error") is None
                    )
                    waiter["event"].set()
                return True
        return False

    def disconnected(self, device_id: str) -> None:
        with self.lock:
            for key, waiter in list(self.waiters.items()):
                if key[0] == device_id:
                    waiter["error"] = "The phone disconnected"
                    waiter["event"].set()


__all__ = ["LinkPhoneLibrary"]
