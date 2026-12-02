"""Dolby Atmos on Windows: Dolby songs play through Windows' own decoders.

libmpv decodes Dolby Digital Plus (E-AC-3) to plain channels, dropping the
Atmos objects, and has no AC-4 decoder at all. Windows has a Dolby Digital
Plus decoder of its own (and an AC-4 one where the PC maker installed it),
and its media engine renders Atmos through the spatial sound format chosen
in the sound settings (Dolby Atmos for headphones, for speakers, or for a
home theater). The upstream app drives that engine from its runner
(windows/runner/dolby_media_player.cpp); here it is Windows.Media.Playback's
``MediaPlayer`` through the WinRT projection for Python (``winrt-*``
packages), which is the same Media Foundation engine. WebView2 is no way
round: it decodes E-AC-3 to PCM for Chromium's own mixer, losing Atmos.

``WindowsMediaPlayer`` speaks the native engine's language: the page's
native adapter sends it the same commands and gets the same events
(``play``, ``pause``, ``timeupdate``, ``loadedmetadata``, ``ended``,
``seeked``, ``output``), so it does not know which one plays. The audio
never passes through Mornye, so the equalizer, ReplayGain and speed do not
apply; volume does. There is no gapless queue: the next song starts as the
page loads it. A song Windows refuses is reported through ``on_failed`` so
the caller can hand it to libmpv instead.
"""

from __future__ import annotations

import logging
import sys
import threading
from collections.abc import Callable
from datetime import timedelta
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

#: The codecs the Windows engine is asked to play (core/dolby_file.py names).
WINDOWS_DOLBY_CODECS = frozenset({"eac3", "ac4"})
TICK_S = 0.25


def _winrt() -> tuple[Any, Any, Any]:
    """(MediaPlayer, MediaSource, Uri); ImportError off Windows or without
    the WinRT packages."""
    if sys.platform != "win32":
        raise ImportError("the Windows media engine is on Windows only")
    from winrt.windows.foundation import Uri  # type: ignore[import-not-found]
    from winrt.windows.media.core import (  # type: ignore[import-not-found]
        MediaSource,
    )
    from winrt.windows.media.playback import (  # type: ignore[import-not-found]
        MediaPlayer,
    )

    return MediaPlayer, MediaSource, Uri


def available() -> bool:
    try:
        _winrt()
    except Exception:
        return False
    return True


def plays_on_windows_engine(path: str | Path, options: Any) -> bool:
    """Whether a song should leave libmpv for Windows' engine: a Dolby song
    (E-AC-3, AC-4), the option on, and libmpv doing nothing Windows cannot —
    no chosen device, no exclusive mode, no E-AC-3 bitstream to a receiver."""
    from .dolby_file import EAC3, dolby_codec

    if sys.platform != "win32" or not getattr(options, "windows_dolby", True):
        return False
    if getattr(options, "exclusive", False):
        return False
    if (getattr(options, "audio_device", "auto") or "auto") != "auto":
        return False
    codec = dolby_codec(path)
    if codec not in WINDOWS_DOLBY_CODECS:
        return False
    return not (codec == EAC3 and EAC3 in (getattr(options, "spdif", None) or []))


def _seconds(value: Any) -> float:
    if isinstance(value, timedelta):
        return value.total_seconds()
    try:  # a raw TimeSpan: 100 ns ticks
        return float(getattr(value, "duration", value)) / 10_000_000
    except (TypeError, ValueError):
        return 0.0


class WindowsMediaPlayer:
    """One Windows ``MediaPlayer`` for the Dolby songs.

    ``post(event)`` sends an event to the page; ``on_failed(path, message)``
    is called (off the engine's thread) when Windows cannot play a song.
    """

    def __init__(
        self,
        post: Callable[[dict], None],
        on_failed: Callable[[str, str], None] = lambda path, message: None,
        factory: Callable[[], tuple[Any, Any, Any]] = _winrt,
    ) -> None:
        self._post = post
        self._on_failed = on_failed
        self._factory = factory
        self._lock = threading.RLock()
        self._player: Any = None
        self._source_cls: Any = None
        self._uri_cls: Any = None
        self._current: str | None = None
        self._paused = True
        self._ticker: threading.Timer | None = None
        self._volume = 1.0
        self._muted = False

    @property
    def current(self) -> str | None:
        return self._current

    def _ensure(self) -> Any:
        with self._lock:
            if self._player is None:
                player_cls, self._source_cls, self._uri_cls = self._factory()
                player = player_cls()
                player.auto_play = False
                player.add_media_opened(lambda sender, args: self._opened())
                player.add_media_ended(lambda sender, args: self._ended())
                player.add_media_failed(lambda sender, args: self._failed(args))
                self._player = player
            return self._player

    # -- commands (the native engine's) ----------------------------------------

    def load(self, path: str) -> None:
        player = self._ensure()
        with self._lock:
            self._current = path
            self._paused = False
            uri = self._uri_cls(Path(path).resolve().as_uri())
            player.source = self._source_cls.create_from_uri(uri)
            player.volume = self._volume
            player.is_muted = self._muted
            player.play()
        self._post({"type": "play", "time": 0.0})
        self._tick()

    def command(self, name: str, value: Any = None) -> None:
        if name == "stop":
            self.stop()
            return
        player = self._ensure()
        if name == "play":
            player.play()
            self._paused = False
            self._post({"type": "play", "time": self.position()})
            self._tick()
        elif name == "pause":
            player.pause()
            self._paused = True
            self._cancel_tick()
            self._post({"type": "pause", "time": self.position()})
        elif name == "seek":
            seconds = max(0.0, float(value))
            player.playback_session.position = timedelta(seconds=seconds)
            self._post({"type": "seeked", "time": seconds})
        elif name == "volume":
            self._volume = max(0.0, min(1.0, float(value)))
            player.volume = self._volume
        elif name == "mute":
            self._muted = bool(value)
            player.is_muted = self._muted
        elif name in ("speed", "ab_loop"):
            # The audio never passes through Mornye: these are libmpv's.
            return
        else:
            raise ValueError(f"Unknown command: {name}")

    def stop(self) -> None:
        with self._lock:
            self._current = None
            self._paused = True
            self._cancel_tick()
            if self._player is not None:
                try:
                    self._player.pause()
                    self._player.source = None
                except Exception:
                    logger.debug("[windows-media] stop failed", exc_info=True)

    def close(self) -> None:
        self.stop()
        with self._lock:
            player, self._player = self._player, None
        if player is not None:
            try:
                player.close()
            except Exception:
                logger.debug("[windows-media] close failed", exc_info=True)

    def position(self) -> float:
        player = self._player
        if player is None:
            return 0.0
        try:
            return _seconds(player.playback_session.position)
        except Exception:
            return 0.0

    def duration(self) -> float:
        player = self._player
        if player is None:
            return 0.0
        try:
            return _seconds(player.playback_session.natural_duration)
        except Exception:
            return 0.0

    # -- engine events (Media Foundation threads) -------------------------------

    def _opened(self) -> None:
        self._post({"type": "loadedmetadata", "duration": self.duration()})
        self._post(
            {
                "type": "output",
                "label": "Dolby · Windows spatial sound",
                "codec": "",
                "bitstream": False,
                "ao": "Windows Media Foundation",
            }
        )

    def _ended(self) -> None:
        self._cancel_tick()
        self._paused = True
        self._post({"type": "ended"})

    def _failed(self, args: Any) -> None:
        self._cancel_tick()
        path = self._current or ""
        message = str(getattr(args, "error_message", "") or "Windows cannot play it")
        logger.info("[windows-media] %s refused: %s", Path(path).name, message)
        threading.Thread(
            target=self._on_failed, args=(path, message), daemon=True
        ).start()

    # -- time updates -----------------------------------------------------------

    def _cancel_tick(self) -> None:
        if self._ticker is not None:
            self._ticker.cancel()
            self._ticker = None

    def _tick(self) -> None:
        self._cancel_tick()
        if self._paused or self._current is None:
            return
        self._post({"type": "timeupdate", "time": self.position()})
        timer = threading.Timer(TICK_S, self._tick)
        timer.daemon = True
        self._ticker = timer
        timer.start()
