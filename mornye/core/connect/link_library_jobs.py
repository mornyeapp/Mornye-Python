"""Phone-requested, serialized work on files in the Link catalog."""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from .model import CommandError

logger = logging.getLogger(__name__)

JOB_ID = re.compile(r"^[A-Za-z0-9_-]{8,80}$")
SONG_ID = re.compile(r"^[ld]:[^/\\\x00-\x1f]{1,256}$")
MAX_SONGS = 100
MAX_ACTIVE = 10
MAX_JOBS = 80

# Only advertise operations that this host can execute. A phone uses this
# list to hide operations that need desktop-only services.
ACTIONS = (
    "readMetadata",
    "delete",
    "convert",
    "reEnrichPreview",
    "reEnrich",
    "replayGain",
    "removeReplayGain",
    "editMetadata",
    "saveCover",
    "saveLyrics",
)
ACTION_CHANGES_CATALOG = set(ACTIONS) - {
    "readMetadata",
    "reEnrichPreview",
    "saveCover",
    "saveLyrics",
}
TAG_FIELDS = {
    "title": "TITLE",
    "artist": "ARTIST",
    "album": "ALBUM",
    "album_artist": "ALBUMARTIST",
    "date": "DATE",
    "track_number": "TRACKNUMBER",
    "track_total": "TRACKTOTAL",
    "disc_number": "DISCNUMBER",
    "disc_total": "DISCTOTAL",
    "genre": "GENRE",
    "isrc": "ISRC",
    "lyrics": "LYRICS",
    "label": "LABEL",
    "copyright": "COPYRIGHT",
    "composer": "COMPOSER",
    "comment": "COMMENT",
    "album_type": "ALBUMTYPE",
    "explicit": "ITUNESADVISORY",
    "upc": "BARCODE",
    "compilation": "COMPILATION",
}
RE_ENRICH_GROUPS = {
    "basic_tags": ("track_name", "artist_name", "album_name", "album_artist"),
    "track_info": ("track_number", "total_tracks", "disc_number", "total_discs"),
    "release_info": ("release_date", "genre", "isrc"),
    "extra": ("composer", "label", "copyright"),
}
RE_ENRICH_FIELDS = {*RE_ENRICH_GROUPS, "isrc", "cover", "lyrics"}
RE_ENRICH_TAGS = {
    "track_name": "TITLE",
    "artist_name": "ARTIST",
    "album_name": "ALBUM",
    "album_artist": "ALBUMARTIST",
    "release_date": "DATE",
    "track_number": "TRACKNUMBER",
    "total_tracks": "TRACKTOTAL",
    "disc_number": "DISCNUMBER",
    "total_discs": "DISCTOTAL",
    "genre": "GENRE",
    "isrc": "ISRC",
    "composer": "COMPOSER",
    "label": "LABEL",
    "copyright": "COPYRIGHT",
}


class LinkLibraryJobs:
    """Idempotent jobs scoped to their requesting paired device."""

    def __init__(
        self,
        send,
        connected,
        owner,
        api_for,
        catalog,
        changed,
        allowed=lambda _device: True,
    ):
        self.send = send
        self.connected = connected
        self.owner = owner
        self.api_for = api_for
        self.catalog = catalog
        self.changed = changed
        #: Whether a device may change files, asked again before each song.
        self.allowed = allowed
        self.lock = threading.RLock()
        self.jobs: dict[str, dict[str, Any]] = {}
        self.previews: dict[tuple[str, str, str], dict[str, Any]] = {}
        self._closed = False
        self._executor = ThreadPoolExecutor(
            max_workers=1, thread_name_prefix="mornye-link-jobs"
        )
        self._running = False

    def op(self, method: str, args: dict[str, Any], device_id: str) -> dict[str, Any]:
        if method == "GET":
            with self.lock:
                return {
                    "actions": list(ACTIONS),
                    "jobs": [
                        self._snapshot(job)
                        for job in self.jobs.values()
                        if job["deviceId"] == device_id
                    ],
                }
        if method != "POST":
            raise CommandError("invalid", "library/jobs takes GET or POST")
        job_id = args.get("id")
        if not isinstance(job_id, str) or not JOB_ID.fullmatch(job_id):
            raise CommandError("invalid", "A valid job ID is required")
        key = f"{device_id}:{job_id}"
        if args.get("cancel") is True:
            with self.lock:
                job = self.jobs.get(key)
                if job is None:
                    raise CommandError("not_found", "No such job")
                if job["status"] in {"queued", "running"}:
                    job["cancelled"] = True
                    if job["status"] == "queued":
                        job["status"] = "cancelled"
                    snapshot = self._snapshot(job)
                else:
                    snapshot = self._snapshot(job)
            self._notify(device_id, snapshot)
            return snapshot

        action = args.get("action")
        raw_ids = args.get("songIds")
        if (
            action not in ACTIONS
            or not isinstance(raw_ids, list)
            or not 1 <= len(raw_ids) <= MAX_SONGS
        ):
            raise CommandError(
                "invalid", "Choose a supported action and up to 100 songs"
            )
        ids = []
        for value in raw_ids:
            if not isinstance(value, str) or not SONG_ID.fullmatch(value):
                raise CommandError(
                    "invalid", "Only desktop catalog song IDs are accepted"
                )
            if value not in ids:
                ids.append(value)
        if action in {"readMetadata", "editMetadata"} and len(ids) != 1:
            raise CommandError("invalid", "Metadata operations require one song")
        options = args.get("options")
        if options is None:
            options = {}
        if not isinstance(options, dict) or len(json.dumps(options)) > 1_000_000:
            raise CommandError("invalid", "Invalid job options")
        fingerprint = hashlib.sha256(
            json.dumps(
                [action, ids, options], sort_keys=True, separators=(",", ":")
            ).encode()
        ).hexdigest()
        with self.lock:
            previous = self.jobs.get(key)
            if previous is not None:
                if previous["fingerprint"] != fingerprint:
                    raise CommandError("invalid", "This job ID was already used")
                return self._snapshot(previous)
            if action == "reEnrich":
                preview_id = options.get("previewJobId")
                preview = self.jobs.get(f"{device_id}:{preview_id}")
                if (
                    preview is None
                    or preview["action"] != "reEnrichPreview"
                    or preview["status"] not in {"completed", "cancelled"}
                    or any(
                        (device_id, str(preview_id), song_id) not in self.previews
                        for song_id in ids
                    )
                ):
                    raise CommandError(
                        "invalid", "Review a completed metadata preview first"
                    )
            active = sum(
                job["status"] in {"queued", "running"} for job in self.jobs.values()
            )
            if active >= MAX_ACTIVE:
                raise CommandError("busy", "The file work queue is full")
            self._prune()
            job = {
                "id": job_id,
                "deviceId": device_id,
                "action": action,
                "songIds": ids,
                "options": dict(options),
                "fingerprint": fingerprint,
                "status": "queued",
                "total": len(ids),
                "finished": 0,
                "succeeded": 0,
                "currentTitle": "",
                "results": [],
                "completedMs": 0,
                "cancelled": False,
            }
            self.jobs[key] = job
            snapshot = self._snapshot(job)
        self._notify(device_id, snapshot)
        self._executor.submit(self._drain)
        return snapshot

    def forget(self, device_id: str) -> None:
        """Unpaired: its jobs stop, a running one after the current file."""
        with self.lock:
            for job in self.jobs.values():
                if job["deviceId"] == device_id:
                    job["cancelled"] = True
                    if job["status"] == "queued":
                        job["status"] = "cancelled"

    def on_message(self, device_id: str, message: Any) -> bool:
        if not isinstance(message, dict) or message.get("type") != "library.jobs":
            return False
        args = message.get("args", message.get("job", message))
        if isinstance(args, dict):
            try:
                self.op("POST", args, device_id)
            except CommandError:
                logger.debug("[link] rejected socket library job from %s", device_id)
        return True

    def local_status(self) -> list[dict[str, Any]]:
        with self.lock:
            return [
                {"deviceId": job["deviceId"], **self._snapshot(job)}
                for job in self.jobs.values()
            ]

    @staticmethod
    def _snapshot(job: dict[str, Any]) -> dict[str, Any]:
        return {
            key: job[key]
            for key in (
                "id",
                "action",
                "status",
                "total",
                "finished",
                "succeeded",
                "currentTitle",
                "results",
                "completedMs",
            )
        }

    def _prune(self) -> None:
        while len(self.jobs) >= MAX_JOBS:
            old_key = next(
                (
                    key
                    for key, job in self.jobs.items()
                    if job["status"] not in {"queued", "running"}
                ),
                None,
            )
            if old_key is None:
                break
            self.jobs.pop(old_key, None)

    def _notify(self, device_id: str, snapshot: dict[str, Any]) -> None:
        try:
            self.send(device_id, {"type": "library.job", "job": snapshot})
            from .hub import get_connect_hub

            get_connect_hub(self.owner()).emit("app_link_library_job_changed", snapshot)
        except Exception:
            logger.debug("[link] could not notify library job", exc_info=True)

    def _drain(self) -> None:
        with self.lock:
            if self._running or self._closed:
                return
            self._running = True
        try:
            while True:
                with self.lock:
                    job = next(
                        (
                            item
                            for item in self.jobs.values()
                            if item["status"] == "queued"
                        ),
                        None,
                    )
                    if job is None or self._closed:
                        break
                    job["status"] = "running"
                self._notify(job["deviceId"], self._snapshot(job))
                for song_id in job["songIds"]:
                    with self.lock:
                        if not self.allowed(job["deviceId"]):
                            job["cancelled"] = True
                        if job["cancelled"] or self._closed:
                            break
                        try:
                            song = self._song(song_id)
                            title = str(getattr(song, "title", "") or song_id)
                        except Exception:
                            title = song_id
                        job["currentTitle"] = title
                        title = job["currentTitle"]
                    self._notify(job["deviceId"], self._snapshot(job))
                    try:
                        result = self._execute(job, song_id)
                    except Exception:
                        logger.warning(
                            "[link] library job %s failed", job["action"], exc_info=True
                        )
                        result = {"error": "operation_failed"}
                    with self.lock:
                        job["results"].append(
                            {"songId": song_id, "title": title, **result}
                        )
                        job["finished"] += 1
                        if "error" not in result:
                            job["succeeded"] += 1
                        snapshot = self._snapshot(job)
                    self._notify(job["deviceId"], snapshot)
                if job["action"] in ACTION_CHANGES_CATALOG and job["succeeded"]:
                    try:
                        self.changed()
                    except Exception:
                        logger.warning(
                            "[link] library changed but catalog scan failed",
                            exc_info=True,
                        )
                with self.lock:
                    job["status"] = (
                        "cancelled" if job["cancelled"] or self._closed else "completed"
                    )
                    job["completedMs"] = int(time.time() * 1000)
                    snapshot = self._snapshot(job)
                self._notify(job["deviceId"], snapshot)
        finally:
            with self.lock:
                self._running = False
                queued = any(job["status"] == "queued" for job in self.jobs.values())
            if queued and not self._closed:
                self._executor.submit(self._drain)

    def _song(self, song_id: str) -> Any:
        catalog = self.catalog()
        if catalog is None:
            raise CommandError("unavailable", "The catalog is not ready")
        song = catalog.index.songs.get(song_id.removeprefix("l:").removeprefix("d:"))
        if song is None:
            song = catalog.index.songs.get(song_id)
        if song is None:
            raise CommandError("not_found", "That song is not in this library")
        return song

    def _execute(self, job: dict[str, Any], song_id: str) -> dict[str, Any]:
        song = self._song(song_id)
        source_path = Path(song.path)
        if source_path.is_symlink():
            return {"error": "path_not_approved"}
        path = source_path.resolve()
        api = self.api_for(self.owner())
        if not callable(
            getattr(api, "_is_approved_path", None)
        ) or not api._is_approved_path(str(path)):
            return {"error": "path_not_approved"}
        action, options = job["action"], job["options"]
        if action == "readMetadata":
            result = api.read_file_tags(str(path))
            if result.get("status") != "ok":
                return {"error": "read_failed"}
            return {
                "metadata": result.get("tags", {}),
                "lyrics": result.get("lyrics", ""),
            }
        if action == "editMetadata":
            raw = options.get("metadata")
            if (
                not isinstance(raw, dict)
                or not raw
                or any(
                    key not in TAG_FIELDS
                    or not isinstance(value, str)
                    or len(value) > 200_000
                    for key, value in raw.items()
                )
            ):
                return {"error": "invalid_fields"}
            edits = {
                TAG_FIELDS[key]: value for key, value in raw.items() if key != "lyrics"
            }
            lyrics = raw.get("lyrics")
            if not isinstance(lyrics, str):
                lyrics = options.get("lyrics")
            result = api.save_file_tags(
                str(path),
                edits,
                lyrics=lyrics if isinstance(lyrics, str) else None,
                cover_data_url=(
                    options.get("cover", "")
                    if isinstance(options.get("cover", ""), str)
                    else ""
                ),
                remove_cover=options.get("removeCover") is True,
            )
            return {} if result.get("status") == "ok" else {"error": "metadata_failed"}
        if action == "reEnrichPreview":
            return self._preview_re_enrich(job, song_id, path, api, song)
        if action == "reEnrich":
            return self._apply_re_enrich(job, song_id, path, api)
        if action == "replayGain":
            from ..loop_runner import run_sync
            from ..replaygain import replaygain_tags_async

            edits = run_sync(replaygain_tags_async(path))
            if not edits:
                return {"error": "replaygain_failed"}
            result = api.save_file_tags(str(path), edits)
            return (
                {} if result.get("status") == "ok" else {"error": "replaygain_failed"}
            )
        if action == "removeReplayGain":
            try:
                import mutagen

                audio = mutagen.File(str(path), easy=False)
                tags = audio.tags if audio is not None else None
                edits = {
                    str(key): ""
                    for key in (tags.keys() if tags is not None else ())
                    if str(key).upper().startswith("REPLAYGAIN_")
                }
            except Exception:
                return {"error": "read_failed"}
            if not edits:
                return {}
            saved = api.save_file_tags(str(path), edits)
            return {} if saved.get("status") == "ok" else {"error": "metadata_failed"}
        if action == "convert":
            from ..loop_runner import run_sync
            from ..transcode import (
                ensure_ffmpeg_available,
                is_lossless,
                normalize_bitrate,
                normalize_dither,
                normalize_transcode_format,
                source_is_lossless,
                transcode_file_async,
            )

            try:
                fmt = normalize_transcode_format(options.get("format"))
                if not fmt:
                    return {"error": "invalid_format"}
                keep_original = options.get("keep_original", False)
                if not isinstance(keep_original, bool):
                    return {"error": "invalid_options"}
                max_rate = options.get("max_sample_rate", 0)
                max_depth = options.get("max_bit_depth", 0)
                if (
                    isinstance(max_rate, bool)
                    or not isinstance(max_rate, int)
                    or not 0 <= max_rate <= 768_000
                    or isinstance(max_depth, bool)
                    or not isinstance(max_depth, int)
                    or max_depth not in (0, 16, 24, 32)
                ):
                    return {"error": "invalid_options"}
                bitrate = normalize_bitrate(options.get("bitrate"))
                dither = normalize_dither(options.get("dither"))
                lossless = is_lossless(fmt)
                ensure_ffmpeg_available(fmt)
                if lossless and not source_is_lossless(path):
                    return {"error": "lossy_source"}
                output = run_sync(
                    transcode_file_async(
                        path,
                        fmt=fmt,
                        bitrate=bitrate,
                        keep_original=keep_original,
                        max_sample_rate=max_rate if lossless else 0,
                        max_bit_depth=max_depth if lossless else 0,
                        dither=dither,
                    )
                )
                return {"outputPath": str(output)}
            except ValueError:
                return {"error": "invalid_options"}
            except Exception as exc:
                logger.info("[link] file conversion failed: %s", exc)
                return {"error": "conversion_failed"}
        if action in {"saveCover", "saveLyrics"}:
            result = api.read_file_tags(str(path))
            if result.get("status") != "ok":
                return {"error": "read_failed"}
            cover = action == "saveCover"
            data = result.get("cover", "") if cover else result.get("lyrics", "")
            if not data:
                return {"error": "cover_missing" if cover else "lyrics_missing"}
            if cover:
                try:
                    payload = base64.b64decode(data.split(",", 1)[-1], validate=True)
                except Exception:
                    return {"error": "cover_missing"}
                suffix = ".jpg"
            else:
                payload, suffix = str(data).encode("utf-8"), ".lrc"
            target = path.with_suffix(suffix)
            if target == path or not api._is_approved_path(str(target)):
                return {"error": "path_not_approved"}
            target.write_bytes(payload)
            return {"fileName": target.name}
        if action == "delete":
            if not path.is_file():
                return {"error": "not_found"}
            path.unlink()
            return {}
        return {"error": "unsupported_action"}

    def _preview_re_enrich(
        self, job: dict[str, Any], song_id: str, path: Path, api: Any, song: Any
    ) -> dict[str, Any]:
        options = job["options"]
        mode = options.get("mode")
        if not isinstance(mode, str) or mode not in {
            "isrcOnly",
            "missingOnly",
            "selectedFields",
            "manualValues",
        }:
            return {"error": "invalid_fields"}
        current = api.read_file_tags(str(path))
        if current.get("status") != "ok":
            return {"error": "read_failed"}
        tags = current.get("tags", {})
        raw_manual = options.get("manualValues", {})
        if mode == "manualValues":
            if not isinstance(raw_manual, dict) or any(
                key
                not in {
                    "artist_name",
                    "album_name",
                    "album_artist",
                    "release_date",
                    "genre",
                    "composer",
                    "label",
                    "copyright",
                }
                or not isinstance(value, str)
                or len(value) > 200_000
                for key, value in raw_manual.items()
            ):
                return {"error": "invalid_fields"}
            proposed = dict(raw_manual)
        else:
            if mode == "isrcOnly":
                selected = ["isrc"]
            elif mode == "missingOnly":
                selected = [
                    field
                    for field, tag in RE_ENRICH_TAGS.items()
                    if not str(tags.get(tag) or "").strip()
                    or str(tags.get(tag) or "").strip().lower().startswith("unknown")
                ]
                if not current.get("cover"):
                    selected.append("cover")
            else:
                raw_fields = options.get("fields", [])
                if not isinstance(raw_fields, list) or any(
                    not isinstance(field, str) or field not in RE_ENRICH_FIELDS
                    for field in raw_fields
                ):
                    return {"error": "invalid_fields"}
                selected = [
                    value
                    for field in raw_fields
                    for value in RE_ENRICH_GROUPS.get(field, (field,))
                ]
            if any(
                field not in RE_ENRICH_TAGS and field not in {"cover", "lyrics"}
                for field in selected
            ):
                return {"error": "unsupported_fields"}
            needs_match = any(field not in {"lyrics"} for field in selected)
            candidates = self._metadata_candidates(path) if needs_match else []
            if not candidates and any(
                field not in {"cover", "lyrics"} for field in selected
            ):
                return {"changes": [], "match": "none"}
            metadata = candidates[0] if candidates else None
            proposed = {
                field: self._candidate_value(metadata, field)
                for field in selected
                if field in RE_ENRICH_TAGS and self._candidate_value(metadata, field)
            }
            cover_url = str(getattr(metadata, "cover_url_hd", "") or "")
            if "cover" in selected and cover_url:
                proposed["cover"] = cover_url
            if "lyrics" in selected:
                lyrics = self._fetch_re_enrich_lyrics(song, tags)
                if lyrics:
                    proposed["lyrics"] = lyrics
        edits = {
            RE_ENRICH_TAGS[field]: str(value)
            for field, value in proposed.items()
            if field in RE_ENRICH_TAGS
            and str(value) != str(tags.get(RE_ENRICH_TAGS[field], ""))
        }
        cover = str(proposed.get("cover") or "")
        lyrics = str(proposed.get("lyrics") or "")
        changes = [
            {
                "field": field,
                "oldValue": str(tags.get(tag, "")),
                "newValue": value,
            }
            for field, tag in RE_ENRICH_TAGS.items()
            if (value := edits.get(tag)) is not None
        ]
        if cover:
            changes.append(
                {
                    "field": "cover_url",
                    "oldValue": "__has_cover__" if current.get("cover") else "",
                    "newValue": cover_url,
                }
            )
        if lyrics:
            changes.append(
                {
                    "field": "lyrics",
                    "oldValue": (
                        "__has_lyrics__"
                        if tags.get("LYRICS") or current.get("lyrics")
                        else ""
                    ),
                    "newValue": "__refresh_online__",
                }
            )
        stat = path.stat()
        preview = {
            "path": str(path),
            "mtimeNs": stat.st_mtime_ns,
            "size": stat.st_size,
            "edits": edits,
            "coverUrl": str(cover) if cover else "",
            "lyrics": lyrics,
        }
        with self.lock:
            key = (job["deviceId"], job["id"], song_id)
            self.previews[key] = preview
            while len(self.previews) > 800:
                self.previews.pop(next(iter(self.previews)))
        return {
            "changes": changes,
            "match": "manual" if mode == "manualValues" else "matched",
        }

    def _fetch_re_enrich_lyrics(self, song: Any, tags: dict[str, Any]) -> str:
        title = str(tags.get("TITLE") or getattr(song, "title", "") or "")
        artist = str(tags.get("ARTIST") or getattr(song, "artist", "") or "")
        if not title or not artist:
            return ""
        from ..lyrics import fetch_lyrics_async
        from ..loop_runner import run_sync

        lyrics, _provider = run_sync(
            fetch_lyrics_async(
                title,
                artist,
                album_name=str(tags.get("ALBUM") or getattr(song, "album", "") or ""),
                duration_s=int(getattr(song, "duration", 0) or 0),
                isrc=str(tags.get("ISRC") or getattr(song, "isrc", "") or ""),
            ),
            timeout=180,
        )
        return lyrics if isinstance(lyrics, str) else ""

    @staticmethod
    def _download_cover(url: str) -> str:
        from urllib.parse import urlsplit

        parsed = urlsplit(url)
        if parsed.scheme not in {"https", "http"} or not parsed.hostname:
            return ""
        try:
            from ..http import NetworkManager
            from ..loop_runner import run_sync

            async def fetch() -> str:
                import base64

                client = await NetworkManager.get_async_client_safe()
                async with client.stream("GET", url, timeout=15) as response:
                    if not response.is_success:
                        return ""
                    content_type = (
                        response.headers.get("content-type", "")
                        .split(";", 1)[0]
                        .lower()
                    )
                    if content_type not in {
                        "image/jpeg",
                        "image/png",
                        "image/webp",
                        "image/gif",
                    }:
                        return ""
                    chunks = bytearray()
                    async for chunk in response.aiter_bytes():
                        chunks.extend(chunk)
                        if len(chunks) > 5 * 1024 * 1024:
                            return ""
                    if not chunks:
                        return ""
                    payload = bytes(chunks)
                    signatures = (
                        (b"\xff\xd8\xff", "image/jpeg"),
                        (b"\x89PNG\r\n\x1a\n", "image/png"),
                        (b"GIF87a", "image/gif"),
                        (b"GIF89a", "image/gif"),
                    )
                    image_type = next(
                        (
                            mime
                            for signature, mime in signatures
                            if payload.startswith(signature)
                        ),
                        "",
                    )
                    is_webp = payload.startswith(b"RIFF") and payload[8:12] == b"WEBP"
                    if not image_type and is_webp:
                        image_type = "image/webp"
                    if image_type != content_type:
                        return ""
                    return f"data:{image_type};base64," + base64.b64encode(
                        payload
                    ).decode("ascii")

            return run_sync(fetch(), timeout=30)
        except Exception:
            logger.debug("[link] could not fetch re-enrichment cover", exc_info=True)
            return ""

    def _metadata_candidates(self, path: Path) -> list[Any]:
        from ..local_processor import scan_and_match_files_async
        from ..loop_runner import run_sync

        batches: list[Any] = []
        run_sync(
            scan_and_match_files_async(
                [str(path)],
                on_batch=batches.extend,
                candidates_per_file=5,
            ),
            timeout=180,
        )
        if not batches or not batches[0].candidates:
            return []
        return [candidate.metadata for candidate in batches[0].candidates]

    @staticmethod
    def _candidate_value(metadata: Any, field: str) -> str:
        values = {
            "track_name": getattr(metadata, "title", ""),
            "artist_name": getattr(metadata, "artists", ""),
            "album_name": getattr(metadata, "album", ""),
            "album_artist": getattr(metadata, "album_artist", ""),
            "release_date": getattr(metadata, "release_date", ""),
            "track_number": getattr(metadata, "track_number", 0),
            "total_tracks": getattr(metadata, "total_tracks", 0),
            "disc_number": getattr(metadata, "disc_number", 0),
            "total_discs": getattr(metadata, "total_discs", 0),
            "genre": getattr(metadata, "genre", ""),
            "isrc": getattr(metadata, "isrc", ""),
            "composer": getattr(metadata, "composer", ""),
            "label": getattr(metadata, "publisher", ""),
            "copyright": getattr(metadata, "copyright", ""),
        }
        value = values.get(field, "")
        return str(value) if value else ""

    def _apply_re_enrich(
        self, job: dict[str, Any], song_id: str, path: Path, api: Any
    ) -> dict[str, Any]:
        preview_id = str(job["options"].get("previewJobId") or "")
        with self.lock:
            preview = self.previews.get((job["deviceId"], preview_id, song_id))
        if preview is None or preview["path"] != str(path):
            return {"error": "preview_expired"}
        try:
            stat = path.stat()
        except OSError:
            return {"error": "not_found"}
        if stat.st_size != preview["size"] or stat.st_mtime_ns != preview["mtimeNs"]:
            return {"error": "file_changed"}
        cover_data_url = ""
        if preview.get("coverUrl"):
            cover_data_url = self._download_cover(str(preview["coverUrl"]))
            if not cover_data_url:
                return {"error": "cover_missing"}
        result = api.save_file_tags(
            str(path),
            preview["edits"],
            lyrics=preview.get("lyrics"),
            cover_data_url=cover_data_url,
        )
        if result.get("status") != "ok":
            return {"error": "metadata_failed"}
        return {"updated": len(preview["edits"])}

    def close(self) -> None:
        with self.lock:
            self._closed = True
            for job in self.jobs.values():
                if job["status"] in {"queued", "running"}:
                    job["cancelled"] = True
        self._executor.shutdown(wait=False, cancel_futures=True)


__all__ = ["ACTIONS", "LinkLibraryJobs"]
