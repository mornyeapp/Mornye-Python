"""core/connect/link_bridge.py — Mornye Link's player ops, answered by Connect.

The phone app drives "the desktop player" through Link (mornyeapp/Mornye,
``link_desktop_ops.dart``, ``link_desktop_host.dart``): ``GET state``,
``POST command``, ``handoff/play``, ``handoff/append``, ``handoff/current``,
``queue/add``, ``player/details``, ``resolve``, ``PUT files/<id>.<ext>``, and
over the socket ``player.state`` both ways and ``command`` to the phone.

Here "the desktop player" is the account's Connect hub (the desktop app's,
or an admin's in multi-user ``--web``): the device that plays, unless that is
a phone, else the desktop window. Each connected phone is a Connect device
too (``phone:<deviceId>``): it shows in "Play on", its own ``player.state``
is kept, and the hub reaches it with ``command`` frames ("Continue on
phone" is a ``play_queue``; the computer starting to play sends ``pause``).
A phone playing on its own never takes over the computer.

Beyond the desktop host (feature ``connect.devices``): ``GET devices`` lists
the account's devices and a ``devices`` frame follows every change;
``POST transfer {target}`` is "Play on" from the phone; ``state``,
``command``, ``handoff/play``, ``handoff/current`` and ``queue/add`` take an
optional ``target`` (a device id), else they reach what the phone sees as the
desktop. A phone handed playback is that device for the other phones.

Play together (`together/*`) lets this computer follow or lead one paired
phone, with timed cues routed to the account's active player.
"""

from __future__ import annotations

import asyncio
import logging
import secrets
import threading
import time
from urllib.parse import urlsplit
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .hub import ConnectHub, get_connect_hub
from .link_file_requests import MAX_UPLOAD as MAX_UPLOAD  # link_peers reads it
from .model import (
    CommandError,
    PlayerState,
    TrackRef,
    is_file_id,
    now_ms,
    state_changed,
    validate_handoff,
)
from .router import Handler, LinkHostRouter

logger = logging.getLogger(__name__)

#: A state push waits this long for more changes (``link_desktop_host.dart``).
PUSH_DEBOUNCE_S = 0.25
#: While something plays, the state is sent again this often.
HEARTBEAT_S = 15.0
#: An uploaded song may be at most this big.
#: A song still arriving for a hand-off that receives nothing for this long
#: is given up on: its player stops waiting for it.
ARRIVAL_STALL_S = 20.0
#: A song being received is written to ``.arriving-<name>`` beside where it
#: ends up, so a hand-off can start playing it while it grows.
ARRIVING_PREFIX = ".arriving-"
AUDIO_EXTENSIONS = {
    "flac", "mp3", "m4a", "mp4", "aac", "ogg", "oga", "opus", "wav",
    "aiff", "aif", "aifc", "wv", "ape", "dsf", "dff", "mka", "wma",
    "webm", "alac",
}  # fmt: skip

PHONE_PREFIX = "phone:"


def phone_device_id(device_id: str) -> str:
    return PHONE_PREFIX + device_id


#: Jobs in a ``downloads.jobs`` snapshot, newest first.
DOWNLOAD_JOBS_LIMIT = 100

#: ``POST downloads/<job>/<action>``, each a JobQueue method of that name.
DOWNLOAD_JOB_ACTIONS = frozenset({"pause", "resume", "cancel", "retry"})

_JOB_STATUS = {
    "queued": "queued",
    "running": "downloading",
    "done": "completed",
    "failed": "failed",
    "paused": "paused",
    "cancelled": "cancelled",
}


def _truthy(value: Any) -> bool:
    """A flag from a JSON body (1, true) or a query string ("1", "true")."""
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes"}
    return value is True or (isinstance(value, int) and value == 1)


def _job_kind(payload: dict[str, Any], tracks: list[dict[str, Any]]) -> str:
    """album, playlist, artist or track for a link; else from the tracks."""
    url = str(payload.get("source_url") or "").lower()
    for kind in ("playlist", "album", "artist", "track"):
        if f"/{kind}/" in url or f":{kind}:" in url:
            return kind
    if payload.get("playlist_name"):
        return "playlist"
    if len(tracks) == 1:
        return "track"
    albums = {str(track.get("album") or "") for track in tracks}
    if len(albums) == 1 and "" not in albums:
        return "album"
    return "tracks"


def _track_key(track: dict[str, Any]) -> str:
    """The id a dropped track is recorded under (core/job_queue.py)."""
    return str(track.get("id") or track.get("external_url"))


def download_job_json(job: Any) -> dict[str, Any]:
    """One queued download as ``downloads.jobs`` describes it."""
    payload = getattr(job, "payload", None) or {}
    tracks = [t for t in payload.get("tracks") or [] if isinstance(t, dict)]
    # Songs the user dropped are not part of the job any more; its name is.
    dropped = set(payload.get("_dropped") or ())
    wanted = [t for t in tracks if _track_key(t) not in dropped]
    first = tracks[0] if tracks else {}
    kind = _job_kind(payload, tracks)
    title = str(payload.get("playlist_name") or payload.get("collection_name") or "")
    if not title and kind == "album":
        title = str(first.get("album") or "")
    if not title and tracks:
        title = str(first.get("title") or first.get("name") or "")
        if len(tracks) > 1:
            title = f"{title} + {len(tracks) - 1}"
    if not title:
        title = str(payload.get("source_url") or payload.get("url") or "")
    cover = str(
        payload.get("cover")
        or payload.get("cover_url")
        or first.get("cover_url")
        or first.get("coverUrl")
        or ""
    )
    status = getattr(getattr(job, "status", None), "value", "queued")
    completed = int(getattr(job, "completed", 0) or 0)
    failed = int(getattr(job, "failed", 0) or 0)
    skipped = int(getattr(job, "skipped", 0) or 0)
    current = ""
    done = completed + failed + skipped
    if status == "running" and done < len(wanted):
        # Tracks finish in about the order they were queued; the first one
        # not yet counted is the one downloading (one of them, with several
        # in parallel).
        current = str(wanted[done].get("title") or wanted[done].get("name") or "")
    return {
        "id": str(getattr(job, "id", "")),
        "title": title,
        "kind": kind,
        "cover": cover,
        "status": _JOB_STATUS.get(status, status),
        "total": len(wanted),
        "completed": completed,
        "failed": failed,
        "skipped": skipped,
        "current": current,
        "created_at": getattr(job, "created_at", None),
        "finished_at": getattr(job, "finished_at", None),
        "error": getattr(job, "error", None),
    }


class LinkConnect:
    """One per Link server. ``send(device_id, message)`` writes a frame to a
    phone's socket from any thread; ``connected()`` lists the phones with a
    socket; ``owner()`` names the hub to use."""

    def __init__(
        self,
        send: Callable[[str, dict[str, Any]], None],
        connected: Callable[[], list[str]],
        *,
        received_dir: Callable[[], Path],
        catalog: Callable[[], Any],
        owner: Callable[[], str | None] = lambda: None,
        loop: Callable[[], asyncio.AbstractEventLoop | None] = lambda: None,
    ) -> None:
        self._send = send
        self._connected = connected
        self._owner = owner
        self._received_dir = received_dir
        self._catalog = catalog
        self._loop = loop
        self._lock = threading.Lock()
        self._hub: ConnectHub | None = None
        self._unlisten: Callable[[], None] | None = None
        #: The last ``player.state`` each phone was sent.
        self._last_sent: dict[str, PlayerState] = {}
        self._push_timer: Any = None
        self._beat: threading.Timer | None = None
        self._handoff_id = ""
        self._handoff_target = ""
        #: Songs a phone announced with a hand-off (``arriving``) and is
        #: still sending: name → when bytes of it last arrived.
        self._arrivals: dict[str, float] = {}
        #: Their announced sizes: name → bytes.
        self._arrival_sizes: dict[str, int] = {}
        self._arrived = threading.Condition()
        #: Received files of the last hand-off to each target.
        self._handed: dict[str, set[str]] = {}
        self._saved_play_queues: dict[str, dict[str, Any]] = {}
        self._desktop_queue_changed_ms = 0
        #: Profile and settings sync (link_preferences.py), set by the server.
        self.preferences: Any = None
        from .link_playlists import PAGE_EVENT, LinkPlaylists
        from .link_collections import LinkCollections
        from .link_history import LinkHistory, LinkHistoryArtwork
        from .link_lyrics_translations import LinkLyricsTranslations
        from .link_subsonic import LinkSubsonic
        from .link_phone_library import LinkPhoneLibrary
        from .link_together import LinkTogether
        from .link_file_requests import FileRequests

        #: ``files.request`` in flight, for playback and transfers alike.
        self.files = FileRequests(self._received_dir, send, connected)
        self.files.wanted = self._wanted_received
        self.playlists = LinkPlaylists(
            send,
            connected,
            catalog=catalog,
            owner=owner,
            notify_pages=lambda ids, deleted: self.hub().emit(
                PAGE_EVENT, {"ids": ids, "deleted": deleted}
            ),
        )
        self.collections = LinkCollections(
            owner,
            notify=lambda event, payload: [
                self._send(device, {"type": event, **payload})
                for device in self._connected()
            ],
            catalog=catalog,
        )
        self.together = LinkTogether(
            self.target,
            lambda _device, target, action, args: self.hub().command(
                action, args, target=target
            ),
            send,
        )
        self.subsonic = LinkSubsonic(owner, catalog, self.collections, self.playlists)
        self.history = LinkHistory()
        self.history_artwork = LinkHistoryArtwork(
            lambda: self._received_dir().parent / "history-covers"
        )
        self.lyrics_translations = LinkLyricsTranslations(send, connected)
        self.phone_library = LinkPhoneLibrary(
            self._received_dir().parent,
            self._received_dir,
            send,
            connected,
            self.files,
        )
        self.download_queue: Any = None
        self.download_api: Callable[[str | None], Any] | None = None
        self._download_unlisten: Callable[[], None] | None = None
        self._download_baselines: dict[str, list[dict[str, Any]] | None] = {}
        # Phones that asked for whole jobs (downloads.subscribe with jobs: 1)
        # rather than the flat list of tracks, and what each was last sent.
        self._download_job_baselines: dict[str, list[dict[str, Any]] | None] = {}
        self._download_push_lock = threading.RLock()
        #: "Accept downloads from phones" (link_server.py): off, the
        #: ``downloads`` ops are not_found and nothing is pushed.
        self.accept_downloads: Callable[[], bool] = lambda: True
        #: Whether a device has a permission here (link_server.py).
        self.allows: Callable[[str, str], bool] = lambda _device, _permission: True
        self.transfers: Any = None
        self.library_jobs: Any = None
        self.phone_library.may_receive = lambda d: self.allows(d, "transfers")
        self.router = LinkHostRouter()
        self._register_ops()

    def _register_ops(self) -> None:
        """Install the desktop player operations in the shared host router."""

        routes: dict[str, tuple[str, Callable[[dict[str, Any], str], Any]]] = {
            "state": ("GET", self._state),
            "devices": ("GET", lambda _a, device: self.devices_json(device)),
            "transfer": ("POST", self._transfer),
            "command": ("POST", self._command),
            "handoff/play": ("POST", self._handoff_play),
            "handoff/append": ("POST", self._handoff_append),
            "handoff/current": ("GET", self._handoff_current),
            "subsonic/getPlayQueue": ("GET", self._get_play_queue),
            "subsonic/savePlayQueue": ("POST", self._save_play_queue),
            "queue/add": ("POST", self._queue_add),
            "player/details": ("POST", self._details),
            "resolve": ("POST", self._resolve),
        }

        def handler(fn: Callable[[dict[str, Any], str], Any]) -> Handler:
            return lambda _op, _method, args, device: fn(args, device)

        for op, (method, fn) in routes.items():
            self.router.register(op, method, handler(fn))
        self.router.register(
            "downloads",
            ("GET", "POST"),
            lambda _op, method, args, device: self._downloads(method, args, device),
        )
        self.router.register_prefix(
            "downloads",
            lambda op, method, args, device: self._download_job_op(op, method),
        )
        self.router.register(
            "open", "POST", lambda _op, _method, args, device: self._open(args)
        )
        self.router.register_prefix(
            "transfers",
            lambda op, method, args, device: self._transfers_op(
                op, method, args, device
            ),
        )
        self.router.register(
            "library/jobs",
            ("GET", "POST"),
            lambda _op, method, args, device: self._library_jobs_op(
                method, args, device
            ),
        )
        self.together.register(self.router)
        self.router.register(
            "collections",
            ("GET", "POST"),
            lambda _op, method, args, device: self.collections.op(method, args, device),
        )
        self.router.register(
            "history",
            ("GET", "POST"),
            lambda _op, method, args, device: self.history.op(
                method, args, device, owner=str(self._owner() or "")
            ),
        )
        self.router.register(
            "subsonic/scrobble",
            "POST",
            lambda _op, _method, args, device: self._subsonic_scrobble(args, device),
        )
        for operation, method in {
            "star": "POST",
            "unstar": "POST",
            "getStarred": "GET",
            "getStarred2": "GET",
            "getPlaylists": "GET",
            "getPlaylist": "GET",
            "createPlaylist": "POST",
            "updatePlaylist": "POST",
            "deletePlaylist": "POST",
        }.items():
            op = f"subsonic/{operation}"
            self.router.register(
                op,
                method,
                lambda route, _method, args, device: self.subsonic.op(
                    route, args, device
                ),
            )
        self.router.register(
            "history/artwork",
            ("GET", "POST"),
            lambda _op, method, args, _device: self.history_artwork.op(
                method, args, owner=str(self._owner() or "")
            ),
        )
        self.router.register_prefix(
            "playlists",
            lambda op, method, args, device: self.playlists.op(
                op, method, args, device
            ),
        )
        self.router.register_prefix(
            "phone",
            lambda op, method, args, device: self.phone_library.op(
                op, method, args, device
            ),
        )
        self.router.register_prefix(
            "preferences",
            lambda op, method, args, device: self._preferences_op(
                op, method, args, device
            ),
        )

    def _preferences_op(
        self, op: str, method: str, args: dict[str, Any], device_id: str
    ) -> Any:
        if self.preferences is None:
            raise CommandError("not_found", f"No such op: {op}")
        return self.preferences.op(op, method, args, device_id)

    # ── the hub ──
    def hub(self) -> ConnectHub:
        hub = get_connect_hub(self._owner())
        with self._lock:
            if hub is not self._hub:
                if self._unlisten is not None:
                    self._unlisten()
                self._hub = hub
                self._unlisten = hub.add_listener(self._on_hub)
        return hub

    def target(
        self, viewer: str | None = None
    ) -> tuple[str | None, PlayerState | None]:
        """The player phone ``viewer`` sees as "the desktop": the active
        device unless that is the viewer itself (or, with no viewer, any
        phone), else the desktop window, else any page with a state. A phone
        that was handed playback ("Play on" → another phone) is what the
        other phones control, as in Spotify Connect."""
        hub = self.hub()
        snap = hub.snapshot()
        devices = snap["devices"]
        own = phone_device_id(viewer) if viewer else None
        active = next((d for d in devices if d["id"] == snap["activeId"]), None)
        if active is not None and (
            active["id"] == own or (own is None and active["kind"] == "phone")
        ):
            active = None
        if active is None:
            ranked = sorted(
                (
                    d
                    for d in devices
                    if d["kind"] not in ("phone", "mornye") and d["canPlay"]
                ),
                key=lambda d: (d["kind"] != "window", "state" not in d),
            )
            active = ranked[0] if ranked else None
        if active is None:
            return None, None
        device = hub.device(active["id"])
        state = device.state.at() if device and device.state else None
        return active["id"], state

    def state_json(self, viewer: str | None = None) -> dict[str, Any]:
        """``GET state``: read now, so ``updatedMs`` is fresh (the phone
        estimates the clock offset from it)."""
        _, state = self.target(viewer)
        out = (state or PlayerState(updatedMs=now_ms())).to_json()
        track = out.get("track")
        if state is not None and state.track is not None and isinstance(track, dict):
            cover = self._cover_song_id(state.track)
            if cover:
                out["track"] = {**track, "coverSongId": cover}
        return out

    def _cover_song_id(self, ref: TrackRef) -> str | None:
        """This computer's catalog song for [ref] when another computer
        plays it from its own catalog (two computers sharing a NAS folder):
        the phone's system player, which reaches only this computer, loads
        the cover by that id."""
        catalog = self._catalog()
        if catalog is None or not ref.serverId or ref.serverId == catalog.server_id:
            return None
        try:
            song = catalog.song_for_ref(ref)
        except Exception:
            return None
        return song.id if song is not None else None

    def devices_json(self, viewer: str | None = None) -> dict[str, Any]:
        """``GET devices``: every device of the account, as "Play on" lists
        them. ``targetId`` is the one this phone's ops reach by default;
        ``self`` marks the phone asking. What only the account's own pages
        see (``extra``, ``meta``) stays out."""
        snap = self.hub().snapshot()
        own = phone_device_id(viewer) if viewer else None
        target_id, _ = self.target(viewer)
        devices = []
        for d in snap["devices"]:
            if d["kind"] == "browser" and not d["canPlay"] and not d["active"]:
                # A web page the admin keeps out of "Play on" (Settings →
                # Mornye Connect): the phones have nothing to send it.
                continue
            entry = {
                "id": d["id"],
                "name": d["name"],
                "kind": d["kind"],
                "canPlay": d["canPlay"],
                "active": d["active"],
                "self": d["id"] == own,
            }
            if "state" in d:
                entry["state"] = d["state"]
            devices.append(entry)
        return {"activeId": snap["activeId"], "targetId": target_id, "devices": devices}

    # ── phones as devices ──
    def phone_connected(self, device_id: str, name: str, kind: str = "phone") -> None:
        """A phone (or, ``kind="mornye"``, another computer running Mornye,
        core/connect/link_peers.py) is connected: a device from now on."""

        def sender(action: str, args: dict[str, Any]) -> None:
            self._send(device_id, {"type": "command", "action": action, "args": args})

        # The state first, as the phone expects after `welcome`; registering
        # then sends every phone, this one included, the new `devices`.
        self._send(
            device_id, {"type": "player.state", "state": self.state_json(device_id)}
        )
        self.files.resend(device_id)
        if self.transfers is not None:
            self.transfers.phone_back(device_id)
        kind = "mornye" if kind == "mornye" else "phone"
        if kind == "mornye":
            from .link_peers import peer_device_id

            if self.hub().device(peer_device_id(device_id)) is not None:
                # Paired both ways: this computer already reaches that one
                # as its client, and lists it once, from there.
                return
        self.hub().register(phone_device_id(device_id), name, kind, sender=sender)

    def phone_disconnected(self, device_id: str) -> None:
        with self._lock:
            self._last_sent.pop(device_id, None)
            self._saved_play_queues.pop(device_id, None)
        with self._download_push_lock:
            self._download_baselines.pop(device_id, None)
            self._download_job_baselines.pop(device_id, None)
        self.together.disconnected(device_id)
        if self.transfers is not None:
            self.transfers.disconnected(device_id)
        self.phone_library.disconnected(device_id)
        self.hub().unregister(phone_device_id(device_id))

    def phone_message(self, device_id: str, message: Any) -> None:
        """A frame from a phone: its player state or download subscription."""
        if not isinstance(message, dict):
            return
        if message.get("type") == "downloads.subscribe":
            if not self.accept_downloads():
                return
            with self._download_push_lock:
                # One stream per phone: whole jobs for an app that knows
                # downloads.jobs, the flat track list for one that does not.
                if _truthy(message.get("jobs")):
                    self._download_baselines.pop(device_id, None)
                    self._download_job_baselines[device_id] = None
                else:
                    self._download_job_baselines.pop(device_id, None)
                    self._download_baselines[device_id] = None
                self._send_download_snapshot(device_id)
            return
        if self.transfers is not None and self.transfers.on_message(device_id, message):
            return
        if self.library_jobs is not None and self.library_jobs.on_message(
            device_id, message
        ):
            return
        if self.phone_library.on_message(device_id, message):
            return
        if self.lyrics_translations.on_message(device_id, message):
            return
        if message.get("type") != "player.state":
            return
        state = PlayerState.from_json(message.get("state"))
        if state is None:
            return
        try:
            self.hub().report_state(phone_device_id(device_id), state.at(), claim=False)
        except CommandError:
            pass

    def _get_play_queue(self, _args: dict[str, Any], device_id: str) -> dict[str, Any]:
        """Return this phone's recent saved queue, or the active player's queue."""
        with self._lock:
            saved = self._saved_play_queues.get(device_id)
            desktop_changed = self._desktop_queue_changed_ms
        if saved is not None and saved["changedMs"] >= desktop_changed:
            return dict(saved)
        target, state = self.target(device_id)
        catalog = self._catalog()

        def link_song_id(ref: TrackRef | None) -> str | None:
            if ref is None or catalog is None:
                return None
            song = catalog.song_for_ref(ref)
            return f"l:{song.id}" if song is not None else None

        refs = state.queue if state is not None else ()
        song_ids = [song_id for ref in refs if (song_id := link_song_id(ref))]
        current_id = link_song_id(state.track) if state else None
        if current_id not in song_ids:
            current_id = None
        position_ms = state.positionMs if current_id and state else 0
        device = self.hub().device(target) if target else None
        return {
            "songIds": song_ids[:1000],
            "currentId": current_id,
            "positionMs": position_ms,
            "changedMs": desktop_changed or now_ms(),
            "changedBy": device.name if device else "Mornye",
        }

    def _save_play_queue(self, args: dict[str, Any], device_id: str) -> dict[str, Any]:
        raw_songs = args.get("songs", [])
        if not isinstance(raw_songs, list) or len(raw_songs) > 1000:
            raise CommandError("invalid", "songs must be a list of at most 1000 items")
        song_ids = [
            item["id"]
            for item in raw_songs
            if isinstance(item, dict)
            and isinstance(item.get("id"), str)
            and item["id"].startswith(("l:", "d:"))
        ]
        current = args.get("currentId")
        if not isinstance(current, str) or current not in song_ids:
            current = None
        position = args.get("positionMs", 0)
        if isinstance(position, bool) or not isinstance(position, int):
            position = 0
        position = max(0, min(position, 10**12))
        device = self.hub().device(phone_device_id(device_id))
        saved = {
            "songIds": song_ids,
            "currentId": current,
            "positionMs": position,
            "changedMs": now_ms(),
            "changedBy": device.name if device else "Phone",
        }
        with self._lock:
            self._saved_play_queues[device_id] = saved
        return {}

    def configure_download_queue(
        self,
        queue: Any,
        api_for: Callable[[str | None], Any],
    ) -> None:
        """Connect Link downloads to the web app's persistent job queue."""
        if self._download_unlisten is not None:
            self._download_unlisten()
        self.download_queue = queue
        self.download_api = api_for
        if self.transfers is not None:
            self.transfers.close()
            self.transfers = None
        self.configure_transfers(api_for)
        from .link_library_jobs import LinkLibraryJobs

        self.library_jobs = LinkLibraryJobs(
            self._send,
            self._connected,
            self._owner,
            api_for,
            self._catalog,
            self._scan_library_after_job,
            allowed=lambda device: self.allows(device, "files"),
        )
        listener = getattr(queue, "add_change_listener", None)
        if callable(listener):
            self._download_unlisten = listener(self._download_queue_changed)

    def configure_transfers(self, api_for: Callable[[str | None], Any]) -> None:
        """Song transfers both ways. Apart from the download queue: the
        desktop window has transfers and no queue."""
        if self.transfers is not None:
            return
        from .link_transfers import LinkTransfers

        self.transfers = LinkTransfers(
            self._send,
            self._connected,
            self._received_dir,
            self._owner,
            api_for,
            self._catalog,
            self._scan_library_after_transfer,
            requests=self.files,
            device_name=self._phone_name,
            may_stream=lambda device: self.allows(device, "stream"),
            may_receive=lambda device: self.allows(device, "transfers"),
        )

    def _phone_name(self, device_id: str) -> str:
        device = self.hub().device(phone_device_id(device_id))
        return device.name if device else "Phone"

    def forget_device(self, device_id: str) -> None:
        """Unpaired: what was under way with it ends."""
        if self.transfers is not None:
            self.transfers.forget(device_id)
        if self.library_jobs is not None:
            self.library_jobs.forget(device_id)
        self.files.disconnected(device_id)

    def permissions_changed(self, device_id: str, lost: set[str]) -> None:
        """What the device lost ends here (file jobs check for themselves).
        The player and the downloads are sent whole again: it missed what
        changed while it might not see them."""
        if "player" in lost:
            self.together.disconnected(device_id)
        if "transfers" in lost and self.transfers is not None:
            self.transfers.stop_device(device_id)
        with self._lock:
            self._last_sent.pop(device_id, None)
        with self._download_push_lock:
            for baselines in (self._download_baselines, self._download_job_baselines):
                if device_id in baselines:
                    baselines[device_id] = None
        if device_id in self._connected():
            self._send(device_id, {"type": "devices", **self.devices_json(device_id)})
            self.schedule_push()
            self._send_download_snapshot(device_id)

    def _download_queue_changed(self, owner: str) -> None:
        if str(self._owner() or "") != str(owner or ""):
            return
        self._send_download_snapshot()

    def _transfers_op(
        self, op: str, method: str, args: dict[str, Any], device_id: str
    ) -> Any:
        if op != "transfers/offer" or self.transfers is None:
            raise CommandError("not_found", "Transfer operation not found")
        return self.transfers.op(method, args, device_id)

    def _library_jobs_op(
        self, method: str, args: dict[str, Any], device_id: str
    ) -> Any:
        if self.library_jobs is None:
            raise CommandError("unavailable", "Library jobs are not available")
        return self.library_jobs.op(method, args, device_id)

    def send_tracks_to_phone(
        self, device_id: str, song_ids: list[str]
    ) -> dict[str, Any]:
        if self.transfers is None:
            raise CommandError("unavailable", "Transfers are not available")
        return self.transfers.send_to_phone(device_id, song_ids)

    def transfer_status(self) -> dict[str, Any]:
        if self.transfers is None:
            return {"transfers": []}
        return self.transfers.list_status()

    def _transfers(self) -> Any:
        if self.transfers is None:
            raise CommandError("unavailable", "Transfers are not available")
        return self.transfers

    def cancel_transfer(self, transfer_id: str) -> None:
        self._transfers().cancel(transfer_id)

    def retry_transfer(self, transfer_id: str) -> None:
        self._transfers().retry(transfer_id)

    def clear_transfers(self) -> None:
        self._transfers().clear_finished()

    def save_phone_songs(self, paths: list[str]) -> dict[str, Any]:
        """ "Save to this computer" for songs of phones' libraries."""
        transfers = self._transfers()
        by_device: dict[str, list[dict[str, Any]]] = {}
        for path in paths:
            found = self.phone_library.shared_song(path)
            if found is not None:
                by_device.setdefault(found[0], []).append(found[1])
        saving = 0
        refused: CommandError | None = None
        for device, songs in by_device.items():
            try:
                saving += transfers.receive(device, songs)
            except CommandError as error:
                refused = error
        if not saving:
            raise refused or CommandError(
                "not_found", "None of those songs can be saved"
            )
        left = len(paths) - saving
        return {"saving": saving, **({"left": left} if left else {})}

    def _scan_library_after_transfer(self) -> None:
        from .. import subsonic
        from ...link_server import get_link_server

        subsonic.start_scan(get_link_server().roots())

    def _scan_library_after_job(self) -> None:
        self._scan_library_after_transfer()
        for device in self._connected():
            self._send(device, {"type": "catalog.changed"})

    def file_progress(
        self, name: str, received: int, *, final: bool = False, device_id: str = ""
    ) -> None:
        with self._arrived:
            if name in self._arrivals:
                if final:
                    del self._arrivals[name]
                    self._arrival_sizes.pop(name, None)
                else:
                    self._arrivals[name] = time.monotonic()
                self._arrived.notify_all()
        self.files.progress(name, received, final=final, device_id=device_id)

    def upload_full(self, name: str) -> None:
        """The disk had no room for an upload of ``name``."""
        self.files.fail(name, "no_space", "The computer has no room for the file")

    def prune_received(self, keep: str) -> None:
        """Keeps ``received/`` bounded, after ``keep`` arrived there."""
        wanted = {keep}
        if self.transfers is not None:
            wanted |= self.transfers.in_use()
        self.files.prune(wanted)

    def _wanted_received(self) -> set[str]:
        """Received files of the play queues, the last hand-offs, where the
        Player stopped and the songs still arriving."""
        from ..listening import resume_paths
        from .hub import all_hubs

        folder = self._received_dir()
        with self._arrived:
            names = set(self._arrivals)
        for handed in list(self._handed.values()):
            names |= handed
        ids: set[str] = set()
        paths = resume_paths()
        for hub in all_hubs():
            for device in hub.snapshot()["devices"]:
                paths += device.get("extra", {}).get("paths") or []
                for ref in device.get("state", {}).get("queue") or []:
                    ids.add(ref.get("fileId") or "")
        for value in paths:
            path = Path(str(value))
            if str(value).startswith("phone://") or path.parent == folder:
                ids.add(path.stem)
        return names | {
            p.name for p in folder.glob("*") if p.name.partition(".")[0] in ids
        }

    # ── songs still arriving ──
    def _expect_arrivals(self, arriving: list[dict[str, Any]] | None) -> None:
        now = time.monotonic()
        with self._arrived:
            for a in arriving or []:
                name = str(a.get("name", ""))
                try:
                    path = self.upload_path(name)
                except CommandError:
                    continue
                if not path.is_file():
                    self._arrivals[path.name] = now
                    size = a.get("size")
                    if isinstance(size, int) and size > 0:
                        self._arrival_sizes[path.name] = size

    def arriving_files(self) -> dict[str, str]:
        """fileId → path of the songs a hand-off announced that are still
        being sent: they play as soon as they are whole (wait_for_arrival)."""
        with self._arrived:
            names = list(self._arrivals)
        return {
            name.split(".", 1)[0]: str(self._received_dir() / name) for name in names
        }

    def incoming_path(self, name: str) -> Path:
        """Where ``PUT files/<name>`` writes while the song arrives: readable
        as it grows (growing_file), renamed to upload_path once whole."""
        target = self.upload_path(name)
        return target.with_name(ARRIVING_PREFIX + target.name)

    def upload_aborted(self, name: str) -> None:
        """An upload ended before the song was whole: a player waiting for
        it stops waiting."""
        try:
            name = self.upload_path(name).name
        except CommandError:
            return
        with self._arrived:
            if self._arrivals.pop(name, None) is not None:
                self._arrival_sizes.pop(name, None)
                self._arrived.notify_all()

    def growing_file(self, path: str) -> Any:
        """A :class:`GrowingFile` for ``path`` when it is a song a hand-off
        announced that is still arriving and already partly here, so it can
        play while it grows; None otherwise (it is whole, or not one)."""
        from ..media_server import GrowingFile

        target = Path(path)
        try:
            if target.parent.resolve() != self._received_dir().resolve():
                return None
        except OSError:
            return None
        with self._arrived:
            if target.name not in self._arrivals:
                return None
            size = self._arrival_sizes.get(target.name, 0)
        partial = target.with_name(ARRIVING_PREFIX + target.name)
        if size <= 0 or target.is_file() or not partial.is_file():
            return None
        return GrowingFile(path=partial, size=size, stall_s=ARRIVAL_STALL_S)

    def wait_for_arrival(self, path: str, stall_s: float = ARRIVAL_STALL_S) -> None:
        """Returns once ``path``, a song still being sent for a hand-off, is
        whole, or its upload went quiet for ``stall_s`` (it then fails to
        play as any missing file does). Any other path returns at once."""
        target = Path(path)
        try:
            if target.parent.resolve() != self._received_dir().resolve():
                return
        except OSError:
            return
        name = target.name
        with self._arrived:
            while name in self._arrivals and not target.is_file():
                quiet = time.monotonic() - self._arrivals[name]
                if quiet >= stall_s:
                    self._arrivals.pop(name, None)
                    self._arrival_sizes.pop(name, None)
                    return
                self._arrived.wait(min(1.0, stall_s - quiet))

    def _download_snapshot(self, owner: str | None) -> dict[str, Any]:
        queue = self.download_queue
        if queue is None:
            raise CommandError("unavailable", "Downloads are not available")
        entries = []
        for job in queue.list_for(str(owner or "")):
            # The flat list predates paused and cancelled jobs; an app that
            # reads it knows only these four states.
            status = {
                "queued": "queued",
                "running": "downloading",
                "done": "completed",
                "failed": "failed",
                "paused": "queued",
                "cancelled": "failed",
            }.get(job.status.value, job.status.value)
            tracks = job.payload.get("tracks") or []
            dropped = set(job.payload.get("_dropped") or ())
            for index, raw in enumerate(tracks):
                if not isinstance(raw, dict) or _track_key(raw) in dropped:
                    continue
                artists = raw.get("artists") or raw.get("artist") or ""
                if isinstance(artists, list):
                    artists = ", ".join(str(artist) for artist in artists)
                entries.append(
                    {
                        "id": f"{job.id}:{index}",
                        "title": str(raw.get("title") or raw.get("name") or ""),
                        "artist": str(artists),
                        "status": status,
                        "progress": 1.0 if status == "completed" else 0.0,
                    }
                )
        return {"items": entries[-200:]}

    def _download_jobs_snapshot(self, owner: str | None) -> dict[str, Any]:
        """``downloads.jobs``: the owner's jobs, newest first, at most
        DOWNLOAD_JOBS_LIMIT."""
        queue = self.download_queue
        if queue is None:
            raise CommandError("unavailable", "Downloads are not available")
        jobs = list(queue.list_for(str(owner or "")))
        # Oldest first with ties kept in submission order, then reversed: two
        # jobs created within the clock's resolution (about 15 ms on Windows)
        # still come out with the later submission first. `reverse=True`
        # would keep tied jobs in their original, oldest-first order.
        jobs.sort(key=lambda job: getattr(job, "created_at", 0.0) or 0.0)
        jobs.reverse()
        return {"jobs": [download_job_json(job) for job in jobs[:DOWNLOAD_JOBS_LIMIT]]}

    def _send_download_snapshot(self, device_id: str | None = None) -> None:
        if not self.accept_downloads():
            return
        with self._download_push_lock:
            connected = self._connected()
            recipients = [device_id] if device_id else connected
            flat: list[dict[str, Any]] | None = None
            whole: list[dict[str, Any]] | None = None
            for recipient in recipients:
                if recipient not in connected:
                    continue
                try:
                    if recipient in self._download_job_baselines:
                        if whole is None:
                            whole = self._download_jobs_snapshot(self._owner())["jobs"]
                        self._push_download_list(
                            recipient,
                            whole,
                            self._download_job_baselines,
                            "downloads.jobs",
                            "jobs",
                        )
                    else:
                        # Every other phone gets the flat list, subscribed or
                        # not, as it always has.
                        if flat is None:
                            flat = self._download_snapshot(self._owner())["items"]
                        self._push_download_list(
                            recipient,
                            flat,
                            self._download_baselines,
                            "downloads",
                            "items",
                        )
                except CommandError:
                    return

    def _push_download_list(
        self,
        recipient: str,
        entries: list[dict[str, Any]],
        baselines: dict[str, list[dict[str, Any]] | None],
        prefix: str,
        key: str,
    ) -> None:
        """``<prefix>.changed`` with every entry the first time, then
        ``<prefix>.delta`` with what changed since the last one sent."""
        before = baselines.get(recipient)
        if before is None:
            message: dict[str, Any] = {"type": f"{prefix}.changed", key: entries}
        else:
            old = {entry["id"]: entry for entry in before}
            ids = [entry["id"] for entry in entries]
            changed = [entry for entry in entries if old.get(entry["id"]) != entry]
            removed = [entry_id for entry_id in old if entry_id not in ids]
            order_changed = list(old) != ids
            if not changed and not removed and not order_changed:
                return
            message = {"type": f"{prefix}.delta", key: changed, "removed": removed}
            if order_changed:
                message["order"] = ids
        self._send(recipient, message)
        baselines[recipient] = list(entries)

    def _refuse_turned_off_downloads(self) -> None:
        if not self.accept_downloads():
            raise CommandError("not_found", "Downloads are turned off on this computer")

    def _download_job_op(self, op: str, method: str) -> dict[str, Any]:
        """``POST downloads/<job>/pause|resume|cancel|retry``: the job after
        the change. Someone else's job is ``not_found``, as a missing one."""
        parts = op.split("/")
        if len(parts) != 3 or method != "POST":
            raise CommandError("invalid", f"{method} is not allowed for {op}")
        _, job_id, action = parts
        if action not in DOWNLOAD_JOB_ACTIONS or not job_id:
            raise CommandError("not_found", f"No such op: {op}")
        self._refuse_turned_off_downloads()
        queue = self.download_queue
        change = getattr(queue, action, None)
        if queue is None or not callable(change):
            raise CommandError("not_found", "Download controls are not available")
        try:
            job = change(job_id, str(self._owner() or ""))
        except ValueError as exc:
            raise CommandError("conflict", str(exc)) from None
        if job is None:
            raise CommandError("not_found", "No such download")
        return download_job_json(job)

    def _downloads(
        self, method: str, args: dict[str, Any], device_id: str
    ) -> dict[str, Any]:
        if self.download_queue is None or self.download_api is None:
            raise CommandError("not_found", "Downloads are not available")
        self._refuse_turned_off_downloads()
        owner = str(self._owner() or "")
        if method == "GET":
            if _truthy(args.get("jobs")):
                return self._download_jobs_snapshot(owner)
            return self._download_snapshot(owner)
        url = args.get("url")
        if isinstance(url, str) and url.strip():
            from ..extension_metadata import (
                ExtensionMetadataClient,
                parse_catalogue_url,
            )

            async def resolve() -> Any:
                link = parse_catalogue_url(url.strip())
                if link is not None:
                    client = ExtensionMetadataClient.for_url(url.strip())
                    name, resolved_tracks, cover = await client.get_url_async(
                        url.strip()
                    )
                    return name, resolved_tracks, cover, link.kind
                from ..spotify_metadata import SpotifyMetadataClient, parse_spotify_url

                if await asyncio.to_thread(parse_spotify_url, url.strip()) is None:
                    raise ValueError("unsupported link")
                (
                    name,
                    resolved_tracks,
                    cover,
                    _info,
                ) = await SpotifyMetadataClient().get_url_async(url.strip())
                return name, resolved_tracks, cover, "spotify"

            try:
                _name, tracks, _cover, kind = asyncio.run(resolve())
            except Exception as exc:
                raise CommandError("not_found", "Could not resolve that link") from exc
            playlist_name = _name if kind == "playlist" else ""
        else:
            raw_tracks = args.get("tracks")
            if not isinstance(raw_tracks, list) or not raw_tracks:
                raise CommandError("invalid", "Pass url or tracks")
            if len(raw_tracks) > 500:
                raise CommandError("invalid", "Too many tracks in one request")
            from ..models import TrackMetadata

            tracks = []
            for raw in raw_tracks:
                if not isinstance(raw, dict):
                    raise CommandError("invalid", "Malformed track")
                normalized = {
                    **raw,
                    "title": raw.get("title") or raw.get("name"),
                    "artists": raw.get("artists")
                    or raw.get("artistName")
                    or raw.get("artist"),
                    "album": raw.get("album") or raw.get("albumName") or "",
                    "duration_ms": raw.get("duration_ms") or raw.get("durationMs") or 0,
                    "album_artist": raw.get("album_artist")
                    or raw.get("albumArtist")
                    or raw.get("artists")
                    or raw.get("artistName")
                    or raw.get("artist")
                    or "",
                    **_phone_track_origin(raw),
                }
                try:
                    tracks.append(TrackMetadata.model_validate(normalized))
                except Exception as exc:
                    raise CommandError("invalid", "Malformed track") from exc
            playlist_name = str(args.get("playlistName") or "")[:200]
        if not tracks:
            raise CommandError("invalid", "No tracks to queue")
        api = self.download_api(owner or None)
        quality = args.get("quality")
        # The account's saved Settings, as the web page and the REST API
        # (app.download_link_with_settings) download with; the phone's own
        # quality and service go on top. Left empty, a phone's download ran
        # on the defaults: FLAC whatever the page converts to, so songs
        # already in the library as ALAC were not found and came again.
        load_settings = getattr(api, "load_settings", None)
        saved = load_settings() if callable(load_settings) else None
        config: dict[str, Any] = dict(saved) if isinstance(saved, dict) else {}
        if isinstance(quality, str) and quality.strip():
            config["quality"] = quality.strip()[:40]
        service = args.get("service")
        if isinstance(service, str) and service.strip():
            chosen_service = service.strip()[:80]
            config.update(services=[chosen_service], preferred_service=chosen_service)
        payload = {
            "owner": owner,
            "indices": list(range(len(tracks))),
            "tracks": [track.model_dump(mode="json") for track in tracks],
            "source_url": url.strip() if isinstance(url, str) else "",
            "whole": True,
            "playlist_name": playlist_name,
            "collection_name": playlist_name,
            "config": config,
            "session": getattr(api, "_session_id", ""),
            # Songs the phone picked come with their metadata: download them
            # from it, not through a link they may not have (app.py).
            # Tracks resolved here from a link are the server's own.
            "described": not (isinstance(url, str) and url.strip()),
        }
        try:
            job = self.download_queue.submit(owner, payload)
        except Exception as exc:
            from ..job_queue import QueueFullError

            if isinstance(exc, QueueFullError):
                raise CommandError("unavailable", "Download queue is full") from exc
            raise
        result: dict[str, Any] = {"queued": len(tracks)}
        job_id = getattr(job, "id", None)
        if isinstance(job_id, str) and job_id:
            # downloads.jobs: which job this request became.
            result["job"] = job_id
        return result

    def _open(self, args: dict[str, Any]) -> dict[str, bool]:
        url = args.get("url")
        if not isinstance(url, str) or not url.strip():
            raise CommandError("invalid", "url is required")
        parsed = urlsplit(url.strip())
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
        ):
            raise CommandError("invalid", "Unsupported link")
        if self.download_api is None:
            raise CommandError("not_found", "Link opening is not available")
        api = self.download_api(self._owner())
        try:
            api.open_url(url.strip())
        except Exception as exc:
            raise CommandError("unavailable", "Could not open that link") from exc
        return {"ok": True}

    # ── pushes ──
    def _on_hub(self, event: str, payload: dict[str, Any]) -> None:
        together_phone = self.together.device_id
        if (
            self.together.active
            and together_phone
            and self.hub().active_id == phone_device_id(together_phone)
        ):
            self.together.left_for_phone()
        self.together.on_change()
        if event == "devices":
            self.push_devices()
        self.schedule_push()

    def push_devices(self) -> None:
        """Sends ``devices`` to every phone: one joined, left, was renamed,
        or another one plays now."""
        for device_id in self._connected():
            self._send(device_id, {"type": "devices", **self.devices_json(device_id)})

    def schedule_push(self) -> None:
        """A push after ``PUSH_DEBOUNCE_S`` of quiet (now, without a loop)."""
        loop = self._loop()
        if loop is None or not loop.is_running():
            self.push()
            return

        def arm() -> None:
            if self._push_timer is not None:
                self._push_timer.cancel()
            self._push_timer = loop.call_later(PUSH_DEBOUNCE_S, self._push_soon)

        loop.call_soon_threadsafe(arm)

    def _push_soon(self) -> None:
        self._push_timer = None
        threading.Thread(
            target=self.push, name="link-connect-push", daemon=True
        ).start()

    def push(self, force: bool = False) -> None:
        """Sends ``player.state`` to every phone when it changed enough (or
        always, for the heartbeat)."""
        phones = self._connected()
        if not phones:
            return
        playing = False
        for device_id in phones:
            # Each phone sees its own "desktop": the one that plays is shown
            # the computer instead of itself.
            _, state = self.target(device_id)
            state = state or PlayerState(updatedMs=now_ms())
            playing = playing or state.playing
            with self._lock:
                previous = self._last_sent.get(device_id)
                if not force and not state_changed(previous, state):
                    continue
                self._last_sent[device_id] = state
                if previous is not None and previous.queue != state.queue:
                    self._desktop_queue_changed_ms = now_ms()
            self._send(device_id, {"type": "player.state", "state": state.to_json()})
        self._arm_heartbeat(playing)

    def _arm_heartbeat(self, playing: bool) -> None:
        with self._lock:
            if self._beat is not None:
                self._beat.cancel()
                self._beat = None
            if playing:
                self._beat = threading.Timer(
                    HEARTBEAT_S, self.push, kwargs={"force": True}
                )
                self._beat.daemon = True
                self._beat.start()

    def close(self) -> None:
        self.playlists.close()
        self.collections.close()
        self.lyrics_translations.close()
        self.together.close()
        if self.transfers is not None:
            self.transfers.close()
        # After the transfers: a song being played is fetched too.
        self.files.close()
        if self.library_jobs is not None:
            self.library_jobs.close()
        if self._download_unlisten is not None:
            self._download_unlisten()
            self._download_unlisten = None
        with self._lock:
            if self._beat is not None:
                self._beat.cancel()
                self._beat = None
            if self._unlisten is not None:
                self._unlisten()
                self._unlisten = None
            self._hub = None

    # ── ops ──
    def op(self, op: str, method: str, args: dict[str, Any], device_id: str) -> Any:
        """One ``/mornye/v1/<op>``; raises CommandError with a Link code."""
        return self.router.dispatch(op, method, args, device_id)

    def phone_library_rows(self) -> list[dict[str, Any]]:
        return self.phone_library.rows()

    def resolve_phone_song(self, path: str) -> Path:
        return self.phone_library.resolve(path)

    def phone_song_lyrics(self, path: str) -> str:
        return self.phone_library.lyrics(path)

    def phone_song_cover_path(self, path: str) -> Path | None:
        return self.phone_library.cover_path(path)

    def delete_phone_song(self, path: str) -> bool:
        return self.phone_library.delete(path)

    def _subsonic_scrobble(
        self, args: dict[str, Any], device_id: str
    ) -> dict[str, Any]:
        """Record forwarded Subsonic submissions in the same listening store."""
        if args.get("submission") is False:
            return {}
        songs = args.get("songs")
        if not isinstance(songs, list):
            raise CommandError("invalid", "songs must be a list")
        times = args.get("timesMs")
        times = times if isinstance(times, list) else []
        from .. import listening
        from .model import TrackRef

        owner = str(self._owner() or "")
        self.history.ensure(owner)
        catalog = self._catalog()
        now_ms = int(time.time() * 1000)
        for position, raw in enumerate(songs):
            if not isinstance(raw, dict):
                continue
            title = str(raw.get("title") or "").strip()
            artist = str(raw.get("artist") or "").strip()
            if not title:
                continue
            duration = raw.get("durationMs")
            duration_ms = (
                int(duration)
                if isinstance(duration, (int, float))
                and not isinstance(duration, bool)
                and duration > 0
                else 0
            )
            ref = TrackRef(
                title=title,
                artist=artist,
                album=str(raw.get("album") or "") or None,
                durationMs=duration_ms or None,
                isrc=str(raw.get("isrc") or "") or None,
                matchKey=str(raw.get("matchKey") or "") or None,
                songId=str(raw.get("id") or "").removeprefix("l:") or None,
            )
            song = catalog.song_for_ref(ref) if catalog is not None else None
            stamp = times[position] if position < len(times) else None
            at_ms = (
                int(stamp)
                if isinstance(stamp, (int, float))
                and not isinstance(stamp, bool)
                and stamp > 0
                else now_ms
            )
            listening.record(
                owner,
                {
                    "path": song.path if song is not None else "",
                    "title": title,
                    "artist": artist,
                    "album": str(raw.get("album") or ""),
                    "ms": duration_ms,
                    "play": True,
                },
                at=at_ms / 1000,
            )
        return {}

    def _require_target(self, args: dict[str, Any], device_id: str) -> str:
        """The device an op is for: ``args["target"]`` when the phone names
        one (an id from ``devices``), else the one it sees as the desktop."""
        named = args.get("target")
        if isinstance(named, str) and named:
            device = self.hub().device(named)
            if device is None:
                raise CommandError("not_found", "No such device")
            if not device.can_play:
                raise CommandError("invalid", f"{device.name} cannot play")
            return named
        target, _ = self.target(device_id)
        if target is None:
            raise CommandError("unavailable", "Mornye is not open on this computer")
        return target

    def _state(self, args: dict[str, Any], device_id: str) -> dict[str, Any]:
        named = args.get("target")
        if isinstance(named, str) and named:
            device = self.hub().device(named)
            if device is None:
                raise CommandError("not_found", "No such device")
            state = device.state.at() if device.state else None
            return (state or PlayerState(updatedMs=now_ms())).to_json()
        return self.state_json(device_id)

    def _transfer(self, args: dict[str, Any], device_id: str) -> dict[str, Any]:
        """``POST transfer {target, playing?}``: "Play on" from the phone —
        what plays now moves to ``target``, which may be this phone (it is
        then sent ``command`` ``play_queue``, as for "Continue on phone")."""
        target = args.get("target")
        if not isinstance(target, str) or not target:
            raise CommandError("invalid", "target is required")
        playing = args.get("playing")
        self.hub().transfer(
            target, playing=playing if isinstance(playing, bool) else None
        )
        return self.devices_json(device_id)

    def _command(self, args: dict[str, Any], device_id: str) -> dict[str, Any]:
        action = args.get("action")
        if not isinstance(action, str) or not action:
            raise CommandError("invalid", "action is required")
        raw = args.get("args")
        command_args: dict[str, Any] = raw if isinstance(raw, dict) else {}
        if action == "play_queue":
            # The phone handing its queue over, as handoff/play does.
            if "target" in args and "target" not in command_args:
                command_args = {**command_args, "target": args["target"]}
            self._handoff_play(command_args, device_id)
            return {"ok": True}
        target = self._require_target(args, device_id)
        if action == "pause":
            # "Continue on phone" pauses here; the phone then plays itself.
            command_args = {}
        self.hub().command(action, command_args, target=target)
        return {"ok": True}

    def _resolve_refs(
        self, queue: list[Any], arriving: list[dict[str, Any]] | None = None
    ) -> list[Any]:
        from .resolver import received_files

        catalog = self._catalog()
        if catalog is None:
            raise CommandError("unavailable", "The catalog is not ready")
        refs = [
            r if isinstance(r, TrackRef) or r is None else TrackRef.from_json(r)
            for r in queue
        ]
        received = received_files(self._received_dir())
        for a in arriving or []:
            stem = str(a.get("name", "")).split(".", 1)[0]
            if is_file_id(stem):
                received.setdefault(stem, str(self._received_dir() / a["name"]))
        resolved = catalog.resolve(refs, received)
        folder = self._received_dir()
        for item in resolved:
            if item is not None and item.song is None:
                path = Path(item.path)
                if path.parent == folder:
                    self.files.hold(path.name)
        return resolved

    def _received_names(self, resolved: list[Any]) -> set[str]:
        folder = self._received_dir()
        return {
            Path(item.path).name
            for item in resolved
            if item is not None and Path(item.path).parent == folder
        }

    def _handoff_play(self, args: dict[str, Any], device_id: str) -> dict[str, Any]:
        clean = validate_handoff(args)
        resolved = self._resolve_refs(clean["queue"], clean.get("arriving"))
        missing = [i for i, r in enumerate(resolved) if r is None]
        out: dict[str, Any] = {
            "resolved": len(resolved) - len(missing),
            "missing": missing,
        }
        if clean.get("check") or out["resolved"] == 0:
            return out
        target = self._require_target(args, device_id)
        self._expect_arrivals(clean.get("arriving"))
        handoff = {
            k: v for k, v in args.items() if k not in ("check", "arriving", "target")
        }
        handoff.setdefault("playing", True)
        self._handed[target] = self._received_names(resolved)
        self.hub().transfer(target, handoff=handoff)
        self._handoff_target = target
        self._handoff_id = f"{int(time.time() * 1000)}-{secrets.token_hex(4)}"
        out["handoffId"] = self._handoff_id
        return out

    def _handoff_append(self, args: dict[str, Any], device_id: str) -> dict[str, Any]:
        if not self._handoff_id or args.get("handoffId") != self._handoff_id:
            raise CommandError("invalid", "That hand-off is over")
        return self._queue_add(
            {"queue": args.get("queue"), "next": False, "target": self._handoff_target},
            device_id,
        )

    def _queue_add(self, args: dict[str, Any], device_id: str) -> dict[str, Any]:
        queue = args.get("queue")
        if not isinstance(queue, list):
            raise CommandError("invalid", "queue is required")
        resolved = self._resolve_refs(queue)
        found = [q for q, r in zip(queue, resolved, strict=False) if r is not None]
        if found:
            target = self._require_target(args, device_id)
            self._handed.setdefault(target, set()).update(
                self._received_names(resolved)
            )
            self.hub().command(
                "queue_add",
                {"queue": found, "next": args.get("next") is True},
                target=target,
            )
        return {"resolved": len(found)}

    def _handoff_current(self, args: dict[str, Any], device_id: str) -> dict[str, Any]:
        named = args.get("target")
        if isinstance(named, str) and named:
            device = self.hub().device(named)
            if device is None:
                raise CommandError("not_found", "No such device")
            state = device.state.at() if device.state else None
        else:
            _, state = self.target(device_id)
        if state is None:
            return {
                "queue": [],
                "index": -1,
                "positionMs": 0,
                "playing": False,
                "shuffle": False,
                "repeat": "none",
            }
        return state.handoff_args()

    def _details(self, args: dict[str, Any], device_id: str) -> dict[str, Any]:
        ref = TrackRef.from_json(args.get("track"))
        if ref is None:
            raise CommandError("invalid", "track is required")
        catalog = self._catalog()
        song = catalog.song_for_ref(ref) if catalog is not None else None
        if song is None:
            raise CommandError("unavailable", "That song is not in this library")
        out: dict[str, Any] = {"metadata": {}, "album": song.album}
        if song.suffix:
            out["format"] = song.suffix.upper()
        if song.genre:
            out["genre"] = song.genre
        return out

    def _resolve(self, args: dict[str, Any], device_id: str) -> dict[str, Any]:
        tracks = args.get("tracks")
        if not isinstance(tracks, list):
            raise CommandError("invalid", "tracks is required")
        catalog = self._catalog()
        if catalog is None:
            raise CommandError("unavailable", "The catalog is not ready")
        ids: list[str | None] = []
        for raw in tracks:
            ref = TrackRef.from_json(raw)
            song = catalog.song_for_ref(ref) if ref else None
            ids.append(song.id if song is not None else None)
        return {"songIds": ids}

    # ── uploads ──
    def upload_path(self, name: str) -> Path:
        """Where ``PUT files/<name>`` goes: ``<32 hex>.<audio ext>`` only."""
        stem, _, ext = name.partition(".")
        if not is_file_id(stem) or ext.lower() not in AUDIO_EXTENSIONS or "/" in name:
            raise CommandError("invalid", "The name must be <32 hex>.<audio extension>")
        return self._received_dir() / f"{stem}.{ext.lower()}"


def _phone_track_origin(raw: dict[str, Any]) -> dict[str, Any]:
    """The service a song the phone sends came from, kept on the track.

    The phone sends a song found through one of its extensions with that
    extension's id (an Amazon ASIN, a Deezer number) and the extension's
    name in ``source``. ``TrackMetadata`` has no ``source`` field and drops
    it, so the downloader read the id as Spotify's. As ``provider_id`` and
    ``source_extension`` in ``extra_info`` it reaches the providers the way
    a result of the server's own search does: the matching extension is
    asked for the song by its own id, the others search by ISRC and name.
    """
    source = raw.get("source")
    if not isinstance(source, str) or not source.strip():
        return {}
    name = source.strip().lower()[:80]
    extra = raw.get("extra_info")
    if not isinstance(extra, dict):
        extra = {}
    return {
        "extra_info": {
            "provider_id": name,
            "source_extension": name,
            **extra,
        }
    }
