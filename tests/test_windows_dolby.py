"""Dolby Atmos on Windows: E-AC-3 and AC-4 songs play through Windows' own
media engine (core/windows_media_player.py), routed behind the native
engine's API (api_mixins/native_player.py), with libmpv as the fallback."""

from __future__ import annotations

import sys
from datetime import timedelta
from types import SimpleNamespace

import pytest

from mornye.api_mixins import native_player as mixin
from mornye.core import windows_media_player as wmp
from mornye.core.native_player import PlayerOptions


def opts(**kw):
    return PlayerOptions(**kw)


@pytest.fixture
def on_windows(monkeypatch):
    monkeypatch.setattr(wmp.sys, "platform", "win32")
    codecs = {"atmos.m4a": "eac3", "amazon.mp4": "ac4", "plain.flac": ""}
    monkeypatch.setattr(
        "mornye.core.dolby_file.dolby_codec",
        lambda path: codecs.get(str(path).rsplit("/", 1)[-1], ""),
    )


def test_dolby_songs_go_to_windows_unless_libmpv_must_keep_them(on_windows):
    assert wmp.plays_on_windows_engine("/m/atmos.m4a", opts())
    assert wmp.plays_on_windows_engine("/m/amazon.mp4", opts())
    assert not wmp.plays_on_windows_engine("/m/plain.flac", opts())
    assert not wmp.plays_on_windows_engine("/m/atmos.m4a", opts(windows_dolby=False))
    assert not wmp.plays_on_windows_engine("/m/atmos.m4a", opts(exclusive=True))
    assert not wmp.plays_on_windows_engine(
        "/m/atmos.m4a", opts(audio_device="wasapi/x")
    )
    assert not wmp.plays_on_windows_engine("/m/atmos.m4a", opts(spdif=["eac3"]))
    assert wmp.plays_on_windows_engine("/m/amazon.mp4", opts(spdif=["eac3"]))


def test_only_on_windows():
    if sys.platform != "win32":
        assert not wmp.plays_on_windows_engine("/m/atmos.m4a", opts())
        assert not wmp.available()


def test_the_option_is_stored_and_on_by_default():
    assert PlayerOptions().windows_dolby is True
    assert PlayerOptions.from_dict({"windows_dolby": False}).windows_dolby is False
    assert PlayerOptions.from_dict({"windows_dolby": "yes"}).windows_dolby is True


class FakeMediaPlayer:
    def __init__(self):
        self.handlers = {}
        self.source = None
        self.volume = 1.0
        self.is_muted = False
        self.auto_play = True
        self.calls = []
        self.playback_session = SimpleNamespace(
            position=timedelta(seconds=0), natural_duration=timedelta(seconds=200)
        )

    def add_media_opened(self, fn):
        self.handlers["opened"] = fn

    def add_media_ended(self, fn):
        self.handlers["ended"] = fn

    def add_media_failed(self, fn):
        self.handlers["failed"] = fn

    def play(self):
        self.calls.append("play")

    def pause(self):
        self.calls.append("pause")

    def close(self):
        self.calls.append("close")


class FakeSource:
    @staticmethod
    def create_from_uri(uri):
        return ("source", uri)


def factory_for(players):
    def factory():
        player = FakeMediaPlayer()
        players.append(player)
        return lambda: player, FakeSource, lambda text: text

    return factory


def test_the_windows_player_speaks_the_native_engines_events(tmp_path, monkeypatch):
    monkeypatch.setattr(wmp, "TICK_S", 3600)
    events, players = [], []
    player = wmp.WindowsMediaPlayer(events.append, factory=factory_for(players))
    song = tmp_path / "atmos.m4a"
    song.write_bytes(b"x")
    player.load(str(song))
    fake = players[0]
    assert fake.source == ("source", song.resolve().as_uri())
    assert fake.auto_play is False and fake.calls == ["play"]
    fake.handlers["opened"](fake, None)
    player.command("seek", 42)
    player.command("volume", 0.5)
    player.command("speed", 2)  # not Windows' to apply
    player.command("pause")
    fake.handlers["ended"](fake, None)
    kinds = [e["type"] for e in events]
    assert kinds[:2] == ["play", "timeupdate"]
    assert {"loadedmetadata", "output", "seeked", "pause", "ended"} <= set(kinds)
    assert next(e for e in events if e["type"] == "loadedmetadata")["duration"] == 200
    assert fake.playback_session.position == timedelta(seconds=42)
    assert fake.volume == 0.5
    player.stop()
    assert player.current is None


class FakeMpv:
    def __init__(self):
        self.loads, self.commands = [], []

    def load(self, path, next_path=None):
        self.loads.append((path, next_path))

    def set_next(self, path):
        self.loads.append(("next", path))

    def command(self, name, value=None):
        self.commands.append((name, value))


class FakeWindows:
    def __init__(self):
        self.current = None
        self.loads, self.commands = [], []

    def load(self, path):
        self.current = path
        self.loads.append(path)

    def command(self, name, value=None):
        self.commands.append((name, value))

    def stop(self):
        self.current = None


@pytest.fixture
def api(monkeypatch, on_windows):
    class Api(mixin.NativePlayerMixin):
        _window = object()

        def __init__(self):
            self.pushed = []
            self._windows_refused = set()
            self._native_player = FakeMpv()
            self._windows_player = FakeWindows()

        def _is_approved_path(self, path):
            return True

        def _push(self, name, payload):
            self.pushed.append((name, payload))

    monkeypatch.setattr(mixin, "load_options", lambda: PlayerOptions())
    monkeypatch.setattr(wmp, "available", lambda: True)
    return Api()


def test_a_dolby_song_plays_on_windows_and_the_rest_on_libmpv(api):
    api.native_player_load("/m/atmos.m4a", "/m/plain.flac")
    assert api._windows_player.loads == ["/m/atmos.m4a"]
    assert ("stop", None) in api._native_player.commands
    api.native_player_command("pause")
    assert api._windows_player.commands[-1] == ("pause", None)
    api.native_player_set_next("/m/plain.flac")
    assert api._native_player.loads == []  # nothing queued behind Windows

    api.native_player_load("/m/plain.flac", "/m/atmos.m4a")
    assert api._windows_player.current is None
    # libmpv plays the FLAC and does not queue the Dolby song after it.
    assert api._native_player.loads == [("/m/plain.flac", None)]


def test_a_song_windows_refuses_falls_back_to_libmpv(api):
    api.native_player_load("/m/amazon.mp4")
    api._windows_failed("/m/amazon.mp4", "no AC-4 decoder")
    assert api._native_player.loads == [("/m/amazon.mp4", None)]
    assert any(p.get("type") == "warning" for _, p in api.pushed)
    api.native_player_load("/m/amazon.mp4")  # refused once: stays on libmpv
    assert api._native_player.loads[-1] == ("/m/amazon.mp4", None)
