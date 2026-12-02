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
"""

from __future__ import annotations

import asyncio
import logging
import secrets
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .hub import ConnectHub, get_connect_hub
from .model import (
    CommandError,
    PlayerState,
    TrackRef,
    is_file_id,
    now_ms,
    state_changed,
    validate_handoff,
)
from .router import LinkHostRouter

logger = logging.getLogger(__name__)

#: A state push waits this long for more changes (``link_desktop_host.dart``).
PUSH_DEBOUNCE_S = 0.25
#: While something plays, the state is sent again this often.
HEARTBEAT_S = 15.0
#: An uploaded song may be at most this big.
MAX_UPLOAD = 1 << 30
AUDIO_EXTENSIONS = {
    "flac", "mp3", "m4a", "mp4", "aac", "ogg", "opus", "wav", "aiff", "aif", "wv", "alac",
}  # fmt: skip

PHONE_PREFIX = "phone:"


def phone_device_id(device_id: str) -> str:
    return PHONE_PREFIX + device_id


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
        #: Profile and settings sync (link_preferences.py), set by the server.
        self.preferences: Any = None
        from .link_playlists import PAGE_EVENT, LinkPlaylists
        from .link_collections import LinkCollections
        from .link_history import LinkHistory, LinkHistoryArtwork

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
        self.history = LinkHistory()
        self.history_artwork = LinkHistoryArtwork(
            lambda: self._received_dir().parent / "history-covers"
        )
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
            "queue/add": ("POST", self._queue_add),
            "player/details": ("POST", self._details),
            "resolve": ("POST", self._resolve),
        }
        for op, (method, fn) in routes.items():
            self.router.register(
                op,
                method,
                lambda _op, _method, args, device, fn=fn: fn(args, device),
            )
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
        return (state or PlayerState(updatedMs=now_ms())).to_json()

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
        self.hub().unregister(phone_device_id(device_id))

    def phone_message(self, device_id: str, message: Any) -> None:
        """A frame from a phone: its own ``player.state`` is kept."""
        if not isinstance(message, dict) or message.get("type") != "player.state":
            return
        state = PlayerState.from_json(message.get("state"))
        if state is None:
            return
        try:
            self.hub().report_state(phone_device_id(device_id), state.at(), claim=False)
        except CommandError:
            pass

    # ── pushes ──
    def _on_hub(self, event: str, payload: dict[str, Any]) -> None:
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
                if not force and not state_changed(
                    self._last_sent.get(device_id), state
                ):
                    continue
                self._last_sent[device_id] = state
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
        return catalog.resolve(refs, received)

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
        handoff = {
            k: v for k, v in args.items() if k not in ("check", "arriving", "target")
        }
        handoff.setdefault("playing", True)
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
            self.hub().command(
                "queue_add",
                {"queue": found, "next": args.get("next") is True},
                target=self._require_target(args, device_id),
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
