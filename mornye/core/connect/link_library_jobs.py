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
    "replayGain",
    "removeReplayGain",
    "editMetadata",
    "saveCover",
    "saveLyrics",
)
ACTION_CHANGES_CATALOG = set(ACTIONS) - {"readMetadata", "saveCover", "saveLyrics"}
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


class LinkLibraryJobs:
    """Idempotent jobs scoped to their requesting paired device."""

    def __init__(self, send, connected, owner, api_for, catalog, changed):
        self.send = send
        self.connected = connected
        self.owner = owner
        self.api_for = api_for
        self.catalog = catalog
        self.changed = changed
        self.lock = threading.RLock()
        self.jobs: dict[str, dict[str, Any]] = {}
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
            edits = {TAG_FIELDS[key]: value for key, value in raw.items()}
            result = api.save_file_tags(
                str(path),
                edits,
                lyrics=options.get("lyrics")
                if isinstance(options.get("lyrics"), str)
                else None,
                cover_data_url=options.get("cover", "")
                if isinstance(options.get("cover", ""), str)
                else "",
                remove_cover=options.get("removeCover") is True,
            )
            return {} if result.get("status") == "ok" else {"error": "metadata_failed"}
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

    def close(self) -> None:
        with self.lock:
            self._closed = True
            for job in self.jobs.values():
                if job["status"] in {"queued", "running"}:
                    job["cancelled"] = True
        self._executor.shutdown(wait=False, cancel_futures=True)


__all__ = ["ACTIONS", "LinkLibraryJobs"]
