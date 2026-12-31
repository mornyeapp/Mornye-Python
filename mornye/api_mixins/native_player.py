"""The page's handle on the native audio engine (core/native_player.py).

Desktop window only. These methods are deliberately absent from webapp.py's
ALLOWED_METHODS: in ``--web`` the music must play on the listener's device,
and over HTTP they would let anyone who reaches the server play files on
its speakers and list its audio devices.
"""

from __future__ import annotations

import logging
import threading
from typing import Any

from ..core import autoeq
from ..core.audio_output import AudioOutput
from ..core.loop_runner import run_sync
from ..core.native_player import (
    NativePlayer,
    NativePlayerUnavailable,
    format_filter_list,
    load_options,
    parse_filter_list,
)
from ..core.player_off import MESSAGE as _PLAYER_OFF, player_off

logger = logging.getLogger(__name__)

_COMMANDS = {"play", "pause", "seek", "volume", "mute", "speed", "ab_loop", "stop"}
_DESKTOP_ONLY = "The native player runs in the desktop app only."


class NativePlayerMixin:
    """`native_player_*` methods; events reach the page as
    ``window.app_native_player_event(event)``."""

    _native_player: NativePlayer | None = None
    _native_player_lock = threading.Lock()
    #: A .cue track's segment file → the track's path, so events name the
    #: song the page queued (core/cue_play.py).
    _native_aliases: dict[str, str] = {}

    # Provided by MornyeAPI / LibraryToolsMixin.
    _window: Any
    _is_approved_path: Any
    _push: Any

    def _desktop(self) -> bool:
        return getattr(self, "_window", None) is not None

    def _player_off(self) -> bool:
        return player_off(getattr(self, "owner", "") or "")

    def _native(self) -> NativePlayer:
        if self._player_off():
            raise NativePlayerUnavailable(_PLAYER_OFF)
        if not self._desktop():
            raise NativePlayerUnavailable(_DESKTOP_ONLY)
        with self._native_player_lock:
            if self._native_player is None:
                self._native_player = NativePlayer(
                    lambda event: self._push(
                        "app_native_player_event", self._native_alias(event)
                    ),
                    output=self._headphone_key,
                )
            return self._native_player

    def _native_alias(self, event: dict) -> dict:
        """`event` with a .cue track's segment named by the track's path."""
        path = event.get("path") if isinstance(event, dict) else None
        if isinstance(path, str) and path in self._native_aliases:
            return {**event, "path": self._native_aliases[path]}
        return event

    @staticmethod
    def _native_call(fn) -> dict:
        try:
            return {"status": "ok", **(fn() or {})}
        except NativePlayerUnavailable as exc:
            return {"status": "unavailable", "error": str(exc)}
        except (ValueError, TypeError) as exc:
            return {"status": "error", "error": str(exc)}
        except Exception as exc:
            logger.warning("native player call failed", exc_info=True)
            return {"status": "error", "error": str(exc)}

    def native_player_status(self) -> dict:
        """Whether the native engine can play here, and its stored options."""
        if not self._desktop():
            return {"status": "ok", "available": False, "reason": _DESKTOP_ONLY}
        if self._player_off():
            return {"status": "ok", "available": False, "reason": _PLAYER_OFF}
        return self._native_call(lambda: self._native().status())

    def _native_next(self, path: Any) -> str | None:
        """`path` as the file libmpv queues next, or None. A Dolby Atmos song
        that plays on the window's engine is not queued: mpv stops at the end
        of the current song and the page loads that one on the other engine
        (core/playback.plays_on_system_engine)."""
        # A radio station or podcast episode (an address, js/radio.js) plays
        # on the window's engine, never queued in libmpv.
        if not isinstance(path, str) or "://" in path:
            return None
        if not self._is_approved_path(path):
            return None
        from ..core import cue_play
        from ..core.playback import plays_on_system_engine

        if cue_play.is_cue_track(path):
            # Its own stretch of the album's file, cut now so the change to
            # it is gapless; mpv reports it back under the track's path.
            try:
                segment = str(run_sync(cue_play.segment_file_async(path), timeout=900))
            except Exception:
                logger.debug("could not prepare %s", path, exc_info=True)
                return None
            aliases = self._native_aliases
            aliases[segment] = path
            while len(aliases) > 64:
                aliases.pop(next(iter(aliases)))
            return segment

        options = load_options()
        if plays_on_system_engine(path, options) or self._on_windows_engine(
            path, options
        ):
            return None
        return path

    # -- Dolby Atmos on Windows (core/windows_media_player.py) ----------------

    _windows_player: Any = None
    #: Songs Windows refused this run: they stay on libmpv.
    _windows_refused: set[str] = set()

    def _on_windows_engine(self, path: str, options: Any) -> bool:
        from ..core import windows_media_player as wmp

        if path in self._windows_refused:
            return False
        return wmp.plays_on_windows_engine(path, options) and wmp.available()

    def _windows(self) -> Any:
        from ..core.windows_media_player import WindowsMediaPlayer

        if self._player_off():
            raise NativePlayerUnavailable(_PLAYER_OFF)
        with self._native_player_lock:
            if self._windows_player is None:
                self._windows_player = WindowsMediaPlayer(
                    lambda event: self._push("app_native_player_event", event),
                    on_failed=self._windows_failed,
                )
            return self._windows_player

    def _windows_playing(self) -> bool:
        player = self._windows_player
        return player is not None and player.current is not None

    def _windows_failed(self, path: str, message: str) -> None:
        """Windows could not open a Dolby song: libmpv plays it instead."""
        player = self._windows_player
        if not path or player is None or player.current != path:
            return
        self._windows_refused.add(path)
        player.stop()
        self._push(
            "app_native_player_event",
            {
                "type": "warning",
                "message": f"Windows cannot play this Dolby song ({message}); "
                "playing it without Atmos.",
            },
        )
        try:
            self._native().load(path, None)
        except Exception as exc:
            self._push(
                "app_native_player_event", {"type": "error", "message": str(exc)}
            )

    def native_player_load(self, path: str, next_path: str | None = None) -> dict:
        """Plays `path` now, with `next_path` queued for a gapless change.
        A Dolby song plays through Windows' engine on Windows."""

        def run():
            if not isinstance(path, str) or not self._is_approved_path(path):
                raise ValueError("Path is outside approved directories")
            if self._desktop() and self._on_windows_engine(path, load_options()):
                if self._native_player is not None:
                    self._native_player.command("stop")
                self._windows().load(path)
                return
            if self._windows_playing():
                self._windows_player.stop()
            self._native().load(path, self._native_next(next_path))

        return self._native_call(run)

    def native_player_set_next(self, path: str | None = None) -> dict:
        """Replaces the file queued after the current one (None: nothing)."""

        def run():
            if self._windows_playing():
                return  # no gapless queue on Windows' engine
            self._native().set_next(self._native_next(path))

        return self._native_call(run)

    def native_player_command(self, name: str, value: Any = None) -> dict:
        def run():
            if name not in _COMMANDS:
                raise ValueError(f"Unknown command: {name}")
            if self._windows_playing():
                self._windows().command(name, value)
                # Volume and mute carry over to the next song on libmpv.
                if name in ("volume", "mute") and self._native_player is not None:
                    self._native_player.command(name, value)
                return
            self._native().command(name, value)
            if name in ("volume", "mute") and self._windows_player is not None:
                self._windows_player.command(name, value)

        return self._native_call(run)

    def native_player_devices(self) -> dict:
        return self._native_call(lambda: {"devices": self._native().devices()})

    def playback_output(self, engine: str = "") -> dict:
        """The output this computer plays on, for "Playing on" in the player:
        {"name", "kind"} or None. With the native `engine` playing on a
        device picked in Settings, that device; otherwise the system's
        default output. Desktop window only, like the rest of this mixin."""
        from ..core.audio_output import describe_output, system_output

        if not self._desktop():
            return {"status": "unavailable", "error": _DESKTOP_ONLY}
        output = system_output()
        if engine == "native" and self._native_player is not None:
            try:
                chosen = load_options().audio_device
                if chosen and chosen != "auto":
                    output = describe_output(
                        output, chosen, self._native_player.devices()
                    )
            except Exception:
                logger.debug("native output device lookup failed", exc_info=True)
        return {"status": "ok", "output": output}

    def native_player_set_options(self, options: dict) -> dict:
        """Stores the Player audio settings and applies them at once."""
        return self._native_call(
            lambda: {"options": self._native().set_options(options).to_dict()}
        )

    def native_player_eq_import(self, text: str) -> dict:
        """Reads an AutoEQ-style filter list (``Preamp:`` and ``Filter N:``
        lines) into the parametric equalizer and switches it on."""

        def run():
            if not isinstance(text, str) or len(text) > 64_000:
                raise ValueError("The filter list must be plain text.")
            preamp, filters = parse_filter_list(text)
            options = self._native().set_options(
                {
                    "eq_enabled": True,
                    "eq_mode": "parametric",
                    "eq_preamp": preamp,
                    "eq_filters": filters,
                }
            )
            return {"options": options.to_dict(), "imported": len(filters)}

        return self._native_call(run)

    def native_player_eq_export(self) -> dict:
        """The parametric equalizer as an AutoEQ-style text filter list."""

        def run():
            if not self._desktop():
                raise NativePlayerUnavailable(_DESKTOP_ONLY)
            options = load_options()
            return {"text": format_filter_list(options.eq_preamp, options.eq_filters)}

        return self._native_call(run)

    def native_player_stats(self) -> dict:
        return self._native_call(lambda: {"stats": self._native().stats()})

    # -- Headphone corrections from AutoEq (core/autoeq.py) -------------------

    def _headphone_key(self, device: str) -> str | None:
        """The key of the output mpv plays on with the `device` setting, None
        when the system does not say. A device picked in Settings is its own
        key; the system's default is told apart by kind and name."""
        from ..core.audio_output import system_output

        if device and device != "auto":
            return device[:300]
        output = system_output()
        return f"{output['kind']}:{output['name']}"[:300] if output else None

    def _headphone_output(self, device: str) -> tuple[str | None, AudioOutput | None]:
        """The key, and {"name", "kind"} to show (or None)."""
        from ..core.audio_output import describe_output, system_output

        output = system_output()
        if device and device != "auto":
            player = self._native_player
            devices = player.devices() if player is not None else []
            return device[:300], describe_output(output, device, devices)
        if not output:
            return None, None
        return f"{output['kind']}:{output['name']}"[:300], output

    def _headphones_state(self, key: str, output: AudioOutput | None) -> dict:
        chosen = self._native().options.headphones.get(key)
        return {
            "key": key,
            "output": output,
            "correction": chosen,
            "query": autoeq.suggested_query(output),
        }

    def _set_headphones(self, key: str, correction: dict | None) -> None:
        if not isinstance(key, str) or not key:
            raise ValueError("No audio output was named.")
        player = self._native()
        with player.options_lock:
            headphones = dict(player.options.headphones)
            headphones.pop(key, None)  # back at the end: the newest choice
            if correction is not None:
                headphones[key] = correction
            player.set_options({"headphones": headphones})

    def native_player_headphones(self) -> dict:
        """The output playing now and the correction chosen for it."""

        def run():
            player = self._native()
            key, output = self._headphone_output(player.options.audio_device)
            if key is not None:
                player.use_output(key)
            # A lookup that failed: still the last output seen.
            return self._headphones_state(key or player.output, output)

        return self._native_call(run)

    def native_player_headphones_search(
        self, query: str = "", opening: bool = False
    ) -> dict:
        """AutoEq's measurements matching `query`. Only `opening` the picker
        may ask the network, for the list."""

        def run():
            self._native()  # desktop only
            if opening:
                entries = autoeq.load_index()
            else:
                kept = autoeq.kept_index()
                if kept is None:
                    raise autoeq.AutoEqError("The list of headphones is not here.")
                entries = kept[0]
            return {
                "results": [
                    {"name": e.name, "source": e.source, "rig": e.rig, "path": e.path}
                    for e in autoeq.search(entries, str(query)[:200])
                ]
            }

        return self._native_call(run)

    def native_player_headphones_apply(self, path: str, key: str) -> dict:
        """Fetches the measurement at `path` and keeps it for the output `key`."""

        def run():
            self._native()
            kept = autoeq.kept_index()
            entry = next((e for e in kept[0] if e.path == path), None) if kept else None
            if entry is None:
                raise ValueError("That measurement is not in AutoEq's list.")
            source = f"{entry.source} on {entry.rig}" if entry.rig else entry.source
            self._set_headphones(
                key,
                {
                    "model": entry.name,
                    "source": source,
                    "filters": autoeq.correction(entry),
                    "enabled": True,
                },
            )

        return self._native_call(run)

    def native_player_headphones_enable(self, key: str, enabled: bool) -> dict:
        def run():
            player = self._native()
            with player.options_lock:
                chosen = player.options.headphones.get(key)
                if chosen is None:
                    raise ValueError("No headphones are chosen for this output.")
                self._set_headphones(key, {**chosen, "enabled": bool(enabled)})

        return self._native_call(run)

    def native_player_headphones_remove(self, key: str) -> dict:
        return self._native_call(lambda: self._set_headphones(key, None))

    def _close_native_player(self) -> None:
        """Stops mpv when the window closes: python-mpv's event thread is
        not a daemon, and a live one would keep the process from exiting."""
        with self._native_player_lock:
            player, self._native_player = self._native_player, None
        if player is not None:
            player.close()
