"""Per-author playback totals and incremental history sync for Mornye Link."""

from __future__ import annotations

import ipaddress
import base64
import hashlib
import io
import json
import re
import sqlite3
from collections.abc import Iterable, Mapping
from datetime import date
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from .. import db
from .model import CommandError

PAGE_SIZE = 500
_DAY = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_MAX_COUNTER = (1 << 63) - 1


def _remote_artwork(value: Any) -> str | None:
    if not isinstance(value, str) or not value.lower().startswith(
        ("http://", "https://")
    ):
        return None
    try:
        host = (urlsplit(value).hostname or "").lower().rstrip(".")
    except ValueError:
        return None
    if not host or host == "localhost" or host.endswith(".localhost"):
        return None
    try:
        if ipaddress.ip_address(host).is_loopback:
            return None
    except ValueError:
        pass
    return value


def _parse_event(raw: Mapping[str, Any], fallback_origin: str) -> dict[str, Any] | None:
    origin = raw.get("origin")
    origin = origin.strip() if isinstance(origin, str) else ""
    origin = origin or fallback_origin.strip()
    day = raw.get("day")
    key = raw.get("trackKey")
    ms, plays = raw.get("ms"), raw.get("plays")
    if not origin or not isinstance(day, str) or not _DAY.fullmatch(day):
        return None
    try:
        date.fromisoformat(day)
    except ValueError:
        return None
    if not isinstance(key, str) or not key.strip() or len(key) > 4096:
        return None
    if (
        isinstance(ms, bool)
        or not isinstance(ms, int)
        or isinstance(plays, bool)
        or not isinstance(plays, int)
    ):
        return None
    if not (0 <= ms <= _MAX_COUNTER and 0 <= plays <= _MAX_COUNTER):
        return None
    title, artist, album = (
        value if isinstance(value := raw.get(field), str) else ""
        for field in ("title", "artist", "album")
    )
    if max(map(len, (title, artist, album))) > 4096:
        return None
    return {
        "origin": origin,
        "day": day,
        "track_key": key.strip(),
        "title": title,
        "artist": artist,
        "album": album,
        "artwork": _remote_artwork(raw.get("artwork")),
        "milliseconds": ms,
        "plays": plays,
    }


class LinkHistory:
    """The Link history endpoint and its per-author counter store."""

    def ensure(self, owner: str = "") -> str:
        conn = db.connection()
        with conn:
            conn.execute(
                "INSERT OR IGNORE INTO link_history_sync_state(owner, device_id) "
                "VALUES (?, lower(hex(randomblob(16))))",
                (owner,),
            )
            state = conn.execute(
                "SELECT device_id, seq, seeded FROM link_history_sync_state WHERE owner=?",
                (owner,),
            ).fetchone()
            if not state["seeded"]:
                rows = conn.execute(
                    "SELECT day, track_key, title, artist, album, artwork, milliseconds, plays "
                    "FROM listening WHERE owner=? AND (milliseconds > 0 OR plays > 0) "
                    "ORDER BY rowid",
                    (owner,),
                ).fetchall()
                seq = int(state["seq"])
                for row in rows:
                    seq += 1
                    conn.execute(
                        "INSERT OR IGNORE INTO link_history_sync "
                        "(owner, origin, day, track_key, local_key, title, artist, album, "
                        "artwork, milliseconds, plays, seq) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (
                            owner,
                            state["device_id"],
                            row["day"],
                            row["track_key"],
                            row["track_key"],
                            row["title"],
                            row["artist"],
                            row["album"],
                            row["artwork"],
                            row["milliseconds"],
                            row["plays"],
                            seq,
                        ),
                    )
                conn.execute(
                    "UPDATE link_history_sync_state SET seq=?, seeded=1 WHERE owner=?",
                    (seq, owner),
                )
        return str(state["device_id"])

    def latest(self, owner: str = "") -> int:
        self.ensure(owner)
        row = (
            db.connection()
            .execute("SELECT seq FROM link_history_sync_state WHERE owner=?", (owner,))
            .fetchone()
        )
        return int(row[0])

    def op(
        self, method: str, args: dict[str, Any], device: str, *, owner: str = ""
    ) -> dict[str, Any]:
        if method == "GET":
            since = _int_arg(args.get("since"), 0)
            limit = _int_arg(args.get("limit"), PAGE_SIZE)
            peer = args.get("device", device)
            if not isinstance(peer, str) or since < 0 or limit < 1:
                raise CommandError("invalid", "Invalid history cursor or device")
            return self.page(since, peer, limit, owner=owner)
        if method != "POST":
            raise CommandError("invalid", f"{method} is not allowed for history")
        peer = args.get("device", device)
        events = args.get("events")
        if not isinstance(peer, str) or not peer.strip():
            raise CommandError("invalid", "device must be text")
        if not isinstance(events, list) or len(events) > PAGE_SIZE * 4:
            raise CommandError(
                "invalid", "events must be an array of at most 2000 items"
            )
        try:
            return self.apply(
                (event for event in events if isinstance(event, Mapping)),
                peer,
                owner=owner,
            )
        except sqlite3.Error as exc:
            raise CommandError(
                "unavailable", "Could not apply listening history"
            ) from exc

    def page(
        self,
        since: int = 0,
        device: str = "",
        limit: int = PAGE_SIZE,
        *,
        owner: str = "",
    ) -> dict[str, Any]:
        identity = self.ensure(owner)
        since = max(0, int(since))
        limit = min(PAGE_SIZE, max(1, int(limit)))
        conn = db.connection()
        latest = int(
            conn.execute(
                "SELECT seq FROM link_history_sync_state WHERE owner=?", (owner,)
            ).fetchone()[0]
        )
        rows = conn.execute(
            "SELECT origin, day, track_key, title, artist, album, artwork, "
            "milliseconds, plays, seq FROM link_history_sync "
            "WHERE owner=? AND seq>? AND origin!=? ORDER BY seq LIMIT ?",
            (owner, since, device, limit + 1),
        ).fetchall()
        more = len(rows) > limit
        rows = rows[:limit]
        cursor = int(rows[-1]["seq"]) if more and rows else latest
        if since > latest:
            cursor, rows, more = latest, [], False
        return {
            "device": identity,
            "cursor": cursor,
            "latest": latest,
            "more": more,
            "events": [
                {
                    "origin": row["origin"],
                    "day": row["day"],
                    "trackKey": row["track_key"],
                    "title": row["title"],
                    "artist": row["artist"],
                    "album": row["album"],
                    **(
                        {"artwork": _remote_artwork(row["artwork"])}
                        if _remote_artwork(row["artwork"])
                        else {}
                    ),
                    "ms": int(row["milliseconds"]),
                    "plays": int(row["plays"]),
                }
                for row in rows
            ],
        }

    def apply(
        self, events: Iterable[Mapping[str, Any]], device: str = "", *, owner: str = ""
    ) -> dict[str, int]:
        own = self.ensure(owner)
        incoming: dict[tuple[str, str, str], dict[str, Any]] = {}
        for raw in events:
            event = _parse_event(raw, device)
            if event is None or event["origin"] == own:
                continue
            ident = (event["origin"], event["day"], event["track_key"])
            prior = incoming.get(ident)
            if prior is None:
                incoming[ident] = event
            else:
                prior["milliseconds"] = max(
                    prior["milliseconds"], event["milliseconds"]
                )
                prior["plays"] = max(prior["plays"], event["plays"])
                prior["artwork"] = event["artwork"] or prior["artwork"]
                for name in ("title", "artist", "album"):
                    prior[name] = event[name] or prior[name]

        conn = db.connection()
        applied = 0
        with conn:
            for (origin, day, track_key), event in incoming.items():
                previous = conn.execute(
                    "SELECT local_key, milliseconds, plays FROM link_history_sync "
                    "WHERE owner=? AND origin=? AND day=? AND track_key=?",
                    (owner, origin, day, track_key),
                ).fetchone()
                previous_ms = int(previous["milliseconds"]) if previous else 0
                previous_plays = int(previous["plays"]) if previous else 0
                add_ms = max(0, event["milliseconds"] - previous_ms)
                add_plays = max(0, event["plays"] - previous_plays)
                if add_ms == 0 and add_plays == 0:
                    continue
                mapping = previous["local_key"] if previous else None
                if mapping is None:
                    row = conn.execute(
                        "SELECT local_key FROM link_history_sync WHERE owner=? AND origin=? "
                        "AND track_key=? ORDER BY day LIMIT 1",
                        (owner, origin, track_key),
                    ).fetchone()
                    mapping = row[0] if row is not None else None
                if mapping is None and event["title"]:
                    candidates = conn.execute(
                        "SELECT track_key, title, artist FROM listening WHERE owner=? "
                        "AND lower(title)=lower(?) AND lower(artist)=lower(?) "
                        "ORDER BY day LIMIT 2",
                        (owner, event["title"], event["artist"]),
                    ).fetchall()
                    if candidates:
                        mapping = candidates[0]["track_key"]
                local_key = str(mapping or track_key)
                conn.execute(
                    "UPDATE link_history_sync_state SET applying=1 WHERE owner=?",
                    (owner,),
                )
                try:
                    conn.execute(
                        "INSERT INTO listening(owner, day, track_key, title, artist, album, "
                        "artwork, milliseconds, plays) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) "
                        "ON CONFLICT(owner, day, track_key) DO UPDATE SET "
                        "title=CASE WHEN excluded.title!='' THEN excluded.title ELSE title END, "
                        "artist=CASE WHEN excluded.artist!='' THEN excluded.artist ELSE artist END, "
                        "album=CASE WHEN excluded.album!='' THEN excluded.album ELSE album END, "
                        "artwork=COALESCE(artwork, excluded.artwork), "
                        "milliseconds=milliseconds+excluded.milliseconds, plays=plays+excluded.plays",
                        (
                            owner,
                            day,
                            local_key,
                            event["title"],
                            event["artist"],
                            event["album"],
                            event["artwork"],
                            add_ms,
                            add_plays,
                        ),
                    )
                    conn.execute(
                        "UPDATE link_history_sync_state SET seq=seq+1 WHERE owner=?",
                        (owner,),
                    )
                    conn.execute(
                        "INSERT INTO link_history_sync "
                        "(owner, origin, day, track_key, local_key, title, artist, album, "
                        "artwork, milliseconds, plays, seq) "
                        "SELECT ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, seq "
                        "FROM link_history_sync_state WHERE owner=? "
                        "ON CONFLICT(owner, origin, day, track_key) DO UPDATE SET "
                        "local_key=excluded.local_key, title=excluded.title, artist=excluded.artist, "
                        "album=excluded.album, artwork=COALESCE(excluded.artwork, artwork), "
                        "milliseconds=MAX(milliseconds, excluded.milliseconds), "
                        "plays=MAX(plays, excluded.plays), seq=excluded.seq",
                        (
                            owner,
                            origin,
                            day,
                            track_key,
                            local_key,
                            event["title"],
                            event["artist"],
                            event["album"],
                            event["artwork"],
                            previous_ms + add_ms,
                            previous_plays + add_plays,
                            owner,
                        ),
                    )
                finally:
                    conn.execute(
                        "UPDATE link_history_sync_state SET applying=0 WHERE owner=?",
                        (owner,),
                    )
                applied += 1
        return {"applied": applied, "cursor": self.latest(owner)}


class LinkHistoryArtwork:
    """Requested, bounded cover repair for songs in listening history."""

    PAGE_SIZE = 100
    BATCH_SIZE = 4
    MAX_COVER_BYTES = 512 * 1024
    MAX_SOURCE_BYTES = 24 * 1024 * 1024
    MAX_STORE_BYTES = 128 * 1024 * 1024

    def __init__(self, directory) -> None:
        self.directory = directory

    def _tracks(self, owner: str) -> list[dict[str, Any]]:
        rows = (
            db.connection()
            .execute(
                "SELECT details.track_key, details.title, details.artist, details.album, "
                "covered.artwork FROM ("
                "SELECT track_key, MAX(day) AS last_day, "
                "MAX(CASE WHEN LENGTH(TRIM(COALESCE(artwork,'')))>0 THEN day END) AS cover_day "
                "FROM listening WHERE owner=? GROUP BY track_key "
                "HAVING SUM(milliseconds)>0 OR SUM(plays)>0) totals "
                "JOIN listening details ON details.owner=? AND details.track_key=totals.track_key "
                "AND details.day=totals.last_day "
                "LEFT JOIN listening covered ON covered.owner=? "
                "AND covered.track_key=totals.track_key AND covered.day=totals.cover_day "
                "ORDER BY details.track_key",
                (owner, owner, owner),
            )
            .fetchall()
        )
        return [
            {
                "key": row["track_key"],
                "title": row["title"],
                "artist": row["artist"],
                "album": row["album"],
                "artwork": row["artwork"],
            }
            for row in rows
            if row["title"]
        ]

    @staticmethod
    def _norm(value: str) -> str:
        return " ".join(value.strip().lower().split())

    @classmethod
    def _identity(cls, track: Mapping[str, Any], without_album: bool = False) -> str:
        fields = [
            cls._norm(str(track.get("title") or "")),
            cls._norm(str(track.get("artist") or "")),
            "" if without_album else cls._norm(str(track.get("album") or "")),
        ]
        raw = json.dumps(fields, ensure_ascii=False, separators=(",", ":"))
        return hashlib.sha256(raw.encode()).hexdigest()

    @staticmethod
    def _descriptor(track: Mapping[str, Any]) -> dict[str, str]:
        return {
            name: str(track.get(name) or "")
            for name in ("key", "title", "artist", "album")
        }

    @staticmethod
    def _matches(
        wanted: Mapping[str, Any], tracks: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        title, artist = (
            LinkHistoryArtwork._norm(str(wanted.get("title") or "")),
            LinkHistoryArtwork._norm(str(wanted.get("artist") or "")),
        )
        album = LinkHistoryArtwork._norm(str(wanted.get("album") or ""))
        candidates = [
            track
            for track in tracks
            if LinkHistoryArtwork._norm(track["title"]) == title
            and LinkHistoryArtwork._norm(track["artist"]) == artist
        ]
        exact = [
            track
            for track in candidates
            if LinkHistoryArtwork._norm(track["album"]) == album
        ]
        if exact:
            return exact
        if len({LinkHistoryArtwork._norm(track["album"]) for track in candidates}) == 1:
            return candidates
        return []

    @staticmethod
    def _available(track: Mapping[str, Any]) -> bool:
        artwork = track.get("artwork")
        return bool(
            _remote_artwork(artwork)
            or (isinstance(artwork, str) and Path(artwork).is_file())
        )

    def _thumbnail(self, raw: bytes) -> bytes | None:
        if not raw or len(raw) > self.MAX_SOURCE_BYTES:
            return None
        try:
            from PIL import Image

            with Image.open(io.BytesIO(raw)) as opened:
                image: Image.Image = opened
                image.thumbnail((256, 256))
                if image.mode not in {"RGB", "L"}:
                    image = image.convert("RGB")
                elif image.mode == "L":
                    image = image.convert("RGB")
                out = io.BytesIO()
                image.save(out, format="JPEG", quality=85, optimize=True)
                result = out.getvalue()
        except Exception:
            return None
        return result if result and len(result) <= self.MAX_COVER_BYTES else None

    def _export(self, track: Mapping[str, Any]) -> dict[str, Any] | None:
        artwork = track.get("artwork")
        url = _remote_artwork(artwork)
        if url:
            return {"track": self._descriptor(track), "url": url}
        if not isinstance(artwork, str):
            return None
        try:
            path = Path(artwork)
            if path.stat().st_size > self.MAX_SOURCE_BYTES:
                return None
            image = self._thumbnail(path.read_bytes())
        except OSError:
            return None
        if image is None:
            return None
        return {
            "track": self._descriptor(track),
            "data": base64.b64encode(image).decode("ascii"),
        }

    def _save(self, image: bytes) -> str | None:
        root = Path(self.directory())
        digest = hashlib.sha256(image).hexdigest()
        root.mkdir(parents=True, exist_ok=True)
        target = root / f"{digest}.jpg"
        if target.is_file():
            return str(target)
        try:
            used = sum(path.stat().st_size for path in root.iterdir() if path.is_file())
            if used + len(image) > self.MAX_STORE_BYTES:
                return None
            staged = root / f".{digest}.part"
            staged.write_bytes(image)
            staged.replace(target)
            return str(target)
        except OSError:
            return None

    def _apply(self, covers: list[Any], owner: str) -> int:
        tracks = self._tracks(owner)
        applied = 0
        for raw in covers:
            if not isinstance(raw, Mapping) or not isinstance(
                raw.get("track"), Mapping
            ):
                continue
            wanted = raw["track"]
            matches = self._matches(wanted, tracks)
            if not matches or all(self._available(track) for track in matches):
                continue
            reference = _remote_artwork(raw.get("url"))
            if reference is None:
                encoded = raw.get("data")
                if (
                    not isinstance(encoded, str)
                    or len(encoded) > ((self.MAX_COVER_BYTES + 2) // 3) * 4
                ):
                    continue
                try:
                    source = base64.b64decode(encoded, validate=True)
                except ValueError:  # binascii.Error is one
                    continue
                if len(source) > self.MAX_COVER_BYTES:
                    continue
                thumbnail = self._thumbnail(source)
                if thumbnail is None:
                    continue
                reference = self._save(thumbnail)
            if reference is None:
                continue
            keys = {track["key"] for track in matches if not self._available(track)}
            if not keys:
                continue
            conn = db.connection()
            with conn:
                for key in keys:
                    cursor = conn.execute(
                        "UPDATE listening SET artwork=? WHERE owner=? AND track_key=? "
                        "AND (artwork IS NULL OR TRIM(artwork)='' OR artwork=?)",
                        (
                            reference,
                            owner,
                            key,
                            next(
                                (
                                    track["artwork"]
                                    for track in matches
                                    if track["key"] == key
                                ),
                                None,
                            ),
                        ),
                    )
                    applied += cursor.rowcount
            for track in matches:
                if track["key"] in keys:
                    track["artwork"] = reference
        return applied

    def op(
        self, method: str, args: dict[str, Any], *, owner: str = ""
    ) -> dict[str, Any]:
        if method == "GET":
            after = args.get("after", "")
            if not isinstance(after, str):
                raise CommandError("invalid", "after must be text")
            tracks = self._tracks(owner)
            page = [track for track in tracks if track["key"] > after][: self.PAGE_SIZE]
            missing, available = [], set()
            for track in page:
                if self._available(track):
                    available.add(self._identity(track))
                else:
                    missing.append(self._descriptor(track))
            for track in page:
                matches = self._matches({**track, "album": ""}, tracks)
                if (
                    self._available(track)
                    and len({self._norm(t["album"]) for t in matches}) == 1
                ):
                    available.add(self._identity(track, without_album=True))
            return {
                "tracks": missing,
                "available": sorted(available),
                "cursor": page[-1]["key"] if page else after,
                "more": len(page) == self.PAGE_SIZE,
            }
        want, covers = args.get("want"), args.get("covers")
        if isinstance(want, list) and len(want) <= self.BATCH_SIZE:
            tracks = self._tracks(owner)
            return {
                "covers": [
                    exported
                    for item in want
                    if isinstance(item, Mapping)
                    for match in self._matches(item, tracks)[:1]
                    if (exported := self._export(match)) is not None
                ]
            }
        if isinstance(covers, list) and len(covers) <= self.BATCH_SIZE:
            return {"applied": self._apply(covers, owner)}
        raise CommandError("invalid", "Invalid history artwork batch")


__all__ = ["LinkHistory", "LinkHistoryArtwork", "PAGE_SIZE"]


def _int_arg(value: Any, default: int) -> int:
    if value is None:
        return default
    if isinstance(value, bool):
        raise CommandError("invalid", "Expected an integer")
    try:
        result = int(value)
    except (TypeError, ValueError):
        raise CommandError("invalid", "Expected an integer") from None
    if isinstance(value, float) and value != result:
        raise CommandError("invalid", "Expected an integer")
    return result
