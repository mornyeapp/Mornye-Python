"""The computer side of Mornye Link's Play together session."""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from typing import Any

from .model import CommandError, PlayerState, TrackRef, now_ms
from .router import LinkHostRouter

logger = logging.getLogger(__name__)


def _same_track(left: TrackRef | None, right: TrackRef | None) -> bool:
    if left is None or right is None:
        return left is right
    return bool(
        (
            left.songId
            and left.songId == right.songId
            and (
                left.serverId is None
                or right.serverId is None
                or left.serverId == right.serverId
            )
        )
        or (left.fileId and left.fileId == right.fileId)
        or (left.isrc and left.isrc == right.isrc)
        or (left.matchKey and left.matchKey == right.matchKey)
        or (left.title == right.title and left.artist == right.artist)
    )


class LinkTogether:
    """Routes time-aligned cues to the account's active player.

    The player itself remains the owner of its queue. While this host follows,
    cues can select only a track already present in the reported queue; the
    phone can resend its queue through the normal handoff flow when needed.
    """

    def __init__(
        self,
        read_player: Callable[[str], tuple[str | None, PlayerState | None]],
        command: Callable[[str, str, str, dict[str, Any]], Any],
        send: Callable[[str, dict[str, Any]], None],
    ) -> None:
        self._read_player = read_player
        self._command = command
        self._send = send
        self._lock = threading.RLock()
        self._session: str | None = None
        self._device_id: str | None = None
        self._role: str | None = None
        self._silent = False
        self._busy_until_ms = 0
        self._last_action_ms = 0
        self._last_report: dict[str, Any] | None = None
        self._timer: threading.Timer | None = None
        self._operation = 0

    @property
    def device_id(self) -> str | None:
        return self._device_id

    @property
    def active(self) -> bool:
        return self._session is not None

    def register(self, router: LinkHostRouter) -> None:
        from types import SimpleNamespace

        def request_handler(fn):
            return lambda _op, _method, args, device: fn(
                SimpleNamespace(args=args, device_id=device)
            )

        router.register("together/time", "GET", request_handler(self._time))
        router.register("together/start", "POST", request_handler(self._start))
        router.register("together/align", "POST", request_handler(self._align))
        router.register("together/stop", "POST", request_handler(self._stop))

    def report(self) -> dict[str, Any]:
        device_id = self._device_id
        state = self._read_player(device_id or "")[1]
        at = now_ms()
        current = state.at(at) if state is not None else None
        return {
            "nowMs": at,
            **({"session": self._session} if self._session else {}),
            **({"track": current.track.to_json()} if current and current.track else {}),
            "index": current.index if current else -1,
            "playing": bool(current and current.playing),
            "ready": bool(current and current.track),
            "positionMs": current.positionMs if current else 0,
            **(
                {"durationMs": current.durationMs}
                if current and current.durationMs is not None
                else {}
            ),
            "repeat": current.repeat if current else "none",
            "silent": self._silent,
            "busy": now_ms() < self._busy_until_ms,
            "canNudge": False,
            "rate": 1.0,
        }

    def on_change(self) -> None:
        with self._lock:
            session, device_id, role = self._session, self._device_id, self._role
        if not session or not device_id:
            return
        current = self.report()
        with self._lock:
            previous = self._last_report
            self._last_report = current
            busy = current["busy"] or now_ms() - self._last_action_ms < 1500
        if previous is not None and role == "follower" and not busy:
            action = self._own_action(previous, current)
            if action:
                self._send(
                    device_id,
                    {"type": "together.action", "session": session, "action": action},
                )
                if action == "left":
                    self._end(pause=False)
                    return
        if previous is None or self._differs(previous, current):
            self._send(
                device_id,
                {"type": "together.state", "session": session, "report": current},
            )

    @staticmethod
    def _differs(before: dict[str, Any], after: dict[str, Any]) -> bool:
        if any(
            before.get(key) != after.get(key)
            for key in (
                "track",
                "index",
                "playing",
                "ready",
                "silent",
                "busy",
                "repeat",
            )
        ):
            return True
        projected = before.get("positionMs", 0)
        if before.get("playing"):
            projected += max(0, after["nowMs"] - before["nowMs"])
        return abs(projected - after.get("positionMs", 0)) > 300

    @staticmethod
    def _own_action(before: dict[str, Any], after: dict[str, Any]) -> str | None:
        if _same_track(
            TrackRef.from_json(before.get("track")),
            TrackRef.from_json(after.get("track")),
        ):
            if (
                before.get("playing")
                and not after.get("playing")
                and after.get("ready")
            ):
                return "pause"
            if not before.get("playing") and after.get("playing"):
                return "play"
            return None
        if after.get("track") is None:
            return None
        duration = before.get("durationMs")
        remaining = duration - before.get("positionMs", 0) if duration else None
        if remaining is None or remaining < 2500:
            return None
        old_index, new_index = before.get("index"), after.get("index")
        if isinstance(old_index, int) and new_index == old_index + 1:
            return "next"
        if isinstance(old_index, int) and new_index == old_index - 1:
            return "previous"
        return "left"

    @staticmethod
    def _session_arg(request) -> str:
        session = request.args.get("session")
        if not isinstance(session, str) or not session or len(session) > 128:
            raise CommandError("invalid", "Missing session")
        return session

    def _check(self, request) -> None:
        if (
            request.args.get("session") != self._session
            or request.device_id != self._device_id
        ):
            raise CommandError("invalid", "Not playing together now")

    def _time(self, _request):
        return self.report()

    def _start(self, request):
        session = self._session_arg(request)
        role = request.args.get("role")
        if role not in {"leader", "follower"}:
            raise CommandError("invalid", "Unknown role")
        self._end(pause=False)
        with self._lock:
            self._session = session
            self._device_id = request.device_id
            self._role = role
            self._silent = False
            self._last_report = None
        logger.info("[link] together started; computer %s", role)
        report = self.report()
        with self._lock:
            self._last_report = report
        return report

    def _align(self, request):
        self._check(request)
        nudge = request.args.get("nudge")
        if isinstance(nudge, dict):
            # This host's players do not expose pitch-preserving tempo control.
            factor, duration = nudge.get("factor"), nudge.get("durationMs")
            if (
                isinstance(factor, bool)
                or not isinstance(factor, (int, float))
                or isinstance(duration, bool)
                or not isinstance(duration, (int, float))
            ):
                raise CommandError("invalid", "Missing nudge")
            return {"ok": True}
        raw = request.args.get("rejoin")
        cue = LinkTogetherCue.from_json(raw)
        if cue is None:
            raise CommandError("invalid", "Missing cue")
        target, state = self._read_player(request.device_id)
        if target is None or state is None:
            self._silent = True
            self.on_change()
            return {"found": False}
        index = next(
            (i for i, ref in enumerate(state.queue) if _same_track(ref, cue.track)),
            None,
        )
        if index is None:
            self._silent = True
            if state.playing:
                self._command(request.device_id, target, "pause", {})
            self.on_change()
            return {"found": False}

        same_current = state.index == index and _same_track(state.track, cue.track)
        self._silent = False
        with self._lock:
            self._operation += 1
            operation = self._operation
            self._busy_until_ms = now_ms() + 2000
            self._last_action_ms = now_ms()
            if self._timer is not None:
                self._timer.cancel()
                self._timer = None

        if not cue.playing:
            if not same_current:
                self._command(
                    request.device_id,
                    target,
                    "play_queue",
                    self._queue_args(state, index, cue.position_ms, False),
                )
            else:
                if state.playing:
                    self._command(request.device_id, target, "pause", {})
                self._command(
                    request.device_id,
                    target,
                    "seek",
                    {"positionMs": cue.position_ms},
                )
            self.on_change()
            return {"found": True}

        start = max(now_ms() + 600 + cue.lead_ms, cue.at_ms + cue.lead_ms)
        position = cue.position_at(start)
        if not same_current:
            self._command(
                request.device_id,
                target,
                "play_queue",
                self._queue_args(state, index, position, False),
            )
        else:
            if state.playing:
                self._command(request.device_id, target, "pause", {})
            self._command(
                request.device_id,
                target,
                "seek",
                {"positionMs": position},
            )
        delay = max(0.0, (start - cue.lead_ms - now_ms()) / 1000)
        timer = threading.Timer(
            delay,
            self._play_if_current,
            args=(operation, request.device_id, target),
        )
        timer.daemon = True
        with self._lock:
            self._timer = timer
        timer.start()
        return {"found": True}

    @staticmethod
    def _queue_args(
        state: PlayerState, index: int, position_ms: int, playing: bool
    ) -> dict[str, Any]:
        return {
            "queue": [ref.to_json() for ref in state.queue],
            "index": index,
            "positionMs": position_ms,
            "playing": playing,
            "shuffle": state.shuffle,
            "repeat": state.repeat,
        }

    def _play_if_current(self, operation: int, device_id: str, target: str) -> None:
        with self._lock:
            if operation != self._operation or self._device_id != device_id:
                return
            self._timer = None
            self._busy_until_ms = now_ms() + 500
            self._last_action_ms = now_ms()
        try:
            self._command(device_id, target, "play", {})
        except Exception:
            logger.debug("[link] together scheduled play failed", exc_info=True)
        self.on_change()

    def _stop(self, request):
        self._check(request)
        pause = request.args.get("pause") is True
        self._end(pause=pause)
        return {"ok": True}

    def disconnected(self, device_id: str) -> None:
        with self._lock:
            if self._device_id != device_id:
                return
        self._end(pause=False)

    def left_for_phone(self) -> None:
        with self._lock:
            device_id, session = self._device_id, self._session
        if not device_id or not session:
            return
        self._send(
            device_id,
            {
                "type": "together.action",
                "session": session,
                "action": "left_for_phone",
            },
        )
        self._end(pause=True)

    def close(self) -> None:
        self._end(pause=False)

    def _end(self, *, pause: bool) -> None:
        with self._lock:
            device_id, session = self._device_id, self._session
            self._session = self._device_id = self._role = None
            self._silent = False
            self._operation += 1
            if self._timer is not None:
                self._timer.cancel()
                self._timer = None
        if pause and device_id:
            target, _state = self._read_player(device_id)
            if target:
                try:
                    self._command(device_id, target, "pause", {})
                except Exception:
                    logger.debug("[link] together pause failed", exc_info=True)
        if session:
            logger.info("[link] together ended")


class LinkTogetherCue:
    def __init__(
        self,
        track: TrackRef,
        position_ms: int,
        at_ms: int,
        playing: bool,
        lead_ms: int,
    ):
        self.track = track
        self.position_ms = position_ms
        self.at_ms = at_ms
        self.playing = playing
        self.lead_ms = lead_ms

    @classmethod
    def from_json(cls, raw: Any) -> LinkTogetherCue | None:
        if not isinstance(raw, dict):
            return None
        track = TrackRef.from_json(raw.get("track"))
        position = raw.get("positionMs")
        at = raw.get("atMs")
        if (
            track is None
            or isinstance(position, bool)
            or not isinstance(position, (int, float))
            or isinstance(at, bool)
            or not isinstance(at, (int, float))
        ):
            return None
        lead = raw.get("leadMs", 0)
        lead = (
            lead if isinstance(lead, (int, float)) and not isinstance(lead, bool) else 0
        )
        return cls(
            track,
            max(0, int(position)),
            int(at),
            raw.get("playing") is not False,
            max(-1000, min(1000, int(lead))),
        )

    def position_at(self, at_ms: int) -> int:
        if not self.playing:
            return self.position_ms
        return max(0, self.position_ms + at_ms - self.at_ms)


__all__ = ["LinkTogether"]
