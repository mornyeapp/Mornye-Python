"""The native player's threads against close(), a failed output lookup and
two saves at once. libmpv crashes the process when a terminated handle is
used, so here a use after terminate() is recorded and fails the test."""

from __future__ import annotations

import threading
import time

import pytest

from mornye.core import native_player as np_mod
from mornye.core.native_player import NativePlayer, PlayerOptions

HEADPHONES = {
    key: {
        "model": key,
        "source": "s",
        "filters": [{"type": "peak", "freq": 100, "gain": gain, "q": 1}],
    }
    for key, gain in (("a", 3), ("b", 6))
}


@pytest.fixture(autouse=True)
def options_file(tmp_path, monkeypatch):
    monkeypatch.setattr(np_mod, "_options_file", lambda: tmp_path / "audio.json")


class FakeMPV:
    def __init__(self, **kwargs):
        self.__dict__.update(
            dead=False, late=[], values={}, observers=[], events=[], log=[]
        )

    def _use(self, what):
        if self.dead:
            self.late.append(what)

    def __setitem__(self, name, value):
        self._use(name)
        time.sleep(0.0002)  # room for another thread to get in
        self._use(name)
        self.values[name] = value

    def __setattr__(self, name, value):
        self._use(name)
        self.__dict__[name] = value

    def __getattr__(self, name):
        self._use(name)
        return None

    def command(self, *args):
        self._use(args[0])
        self.log.append(args)

    def observe_property(self, name, handler):
        self._use(name)
        self.observers.append(name)

    def register_event_callback(self, callback):
        self._use("events")

    def terminate(self):
        self.__dict__["dead"] = True


def player_with(output=lambda device: "a", **options):
    fakes: list[FakeMPV] = []

    def factory(**kwargs):
        fakes.append(FakeMPV())
        return fakes[-1]

    player = NativePlayer(
        lambda e: None,
        options=PlayerOptions.from_dict(options),
        mpv_factory=factory,
        output=output,
    )
    return player, fakes


def test_nothing_touches_mpv_after_close():
    player, fakes = player_with(headphones=HEADPHONES, spdif=["ac3"])
    player.load("/m/a.flac")
    player.close()
    player._on_property("audio-codec-name", "flac")
    player._finish_resume(5.0, False)
    player._fall_back_to_pcm()
    player._reopen()
    player.use_output("b")
    player.set_options({"eq_enabled": True, "exclusive": True})
    for call in (
        lambda: player.load("/m/b.flac"),
        lambda: player.command("seek", 1),
        lambda: player.command("pause"),
        lambda: player.set_next("/m/b.flac"),
        player.devices,
        player.stats,
    ):
        with pytest.raises(np_mod.NativePlayerUnavailable):
            call()
    assert fakes[0].late == []


def test_close_while_other_threads_use_mpv(monkeypatch):
    monkeypatch.setattr(np_mod, "OUTPUT_POLL_S", 0.001)
    for round_ in range(40):
        keys = iter(range(10**9))
        player, fakes = player_with(
            output=lambda device, keys=keys: "ab"[next(keys) % 2], headphones=HEADPHONES
        )
        player.load("/m/a.flac")
        stop = threading.Event()

        def hammer(player=player, stop=stop):
            calls = (
                lambda: player._on_property("audio-codec-name", "flac"),
                lambda: player.set_options({"eq_enabled": True}),
                lambda: player._finish_resume(2.0, False),
                lambda: player.command("volume", 0.5),
                player.refresh_output,
                player.stats,
            )
            while not stop.is_set():
                for call in calls:
                    try:
                        call()
                    except np_mod.NativePlayerUnavailable:
                        return

        thread = threading.Thread(target=hammer)
        thread.start()
        time.sleep(0.001 * (round_ % 8))
        player.close()
        stop.set()
        thread.join(5)
        assert not thread.is_alive()
        assert fakes[0].late == []


def test_a_chain_that_cannot_be_built_does_not_stop_playback(monkeypatch):
    def broken(*args, **kwargs):
        raise ZeroDivisionError

    monkeypatch.setattr(np_mod, "filter_chain", broken)
    player, fakes = player_with()
    player.load("/m/a.flac")
    assert ("loadfile", "/m/a.flac", "replace") in fakes[0].log
    assert set(np_mod._OBSERVED) <= set(fakes[0].observers)
    assert fakes[0].values["af"] == ""
    player.close()


def test_resuming_looks_at_the_output_at_once(monkeypatch):
    monkeypatch.setattr(np_mod, "OUTPUT_POLL_S", 60)
    now = ["a"]
    player, fakes = player_with(output=lambda device: now[0], headphones=HEADPHONES)
    player.load("/m/a.flac")
    player._on_property("pause", True)
    now[0] = "b"
    time.sleep(0.05)
    player._on_property("pause", False)
    end = time.monotonic() + 2
    while time.monotonic() < end and player.output != "b":
        time.sleep(0.01)
    assert player.output == "b" and "g=6" in fakes[0].values["af"]
    player.close()


def test_a_failed_lookup_keeps_the_correction():
    now: list = ["b"]

    def output(device):
        if now[0] == "boom":
            raise TimeoutError
        return now[0]

    player, fakes = player_with(output=output, headphones=HEADPHONES)
    player.load("/m/a.flac")
    for failure in (None, "boom"):
        now[0] = failure
        player.refresh_output()
        assert player.output == "b" and "g=6" in fakes[0].values["af"]
    player.close()


def test_another_device_does_not_keep_the_correction_of_the_last():
    player, fakes = player_with(
        output=lambda device: "b" if device == "dac" else None,
        headphones=HEADPHONES,
        audio_device="dac",
    )
    player.load("/m/a.flac")
    assert "g=6" in fakes[0].values["af"]
    player.set_options({"audio_device": "auto"})
    assert player.output == np_mod.DEFAULT_OUTPUT and "g=6" not in fakes[0].values["af"]
    player.close()


def test_a_lookup_that_never_answers_is_waited_for_once(monkeypatch):
    waits = []
    monkeypatch.setattr(
        np_mod.NativePlayer, "refresh_output", lambda self: waits.append(1)
    )
    player, _fakes = player_with(output=lambda device: None, headphones=HEADPHONES)
    player._output_for_load()
    player._output_for_load()
    assert waits == [1]
    player.close()


def test_load_does_not_wait_for_a_slow_lookup(monkeypatch):
    monkeypatch.setattr(np_mod, "OUTPUT_WAIT_S", 0.05)
    release = threading.Event()

    def slow(device):
        release.wait(5)
        return "a"

    player, _ = player_with(output=slow, headphones=HEADPHONES)
    started = time.monotonic()
    player.load("/m/a.flac")  # nothing known yet: a bounded wait
    player.use_output("b")
    player.load("/m/b.flac")  # known: no wait at all
    assert time.monotonic() - started < 2
    assert player.output == "b"
    release.set()
    player.close()


def test_two_saves_at_once_keep_both(monkeypatch):
    save = np_mod.save_options

    def slow_save(options):
        time.sleep(0.05)
        save(options)

    monkeypatch.setattr(np_mod, "save_options", slow_save)
    player, _ = player_with()
    threads = [
        threading.Thread(target=player.set_options, args=(patch,))
        for patch in ({"eq_enabled": True}, {"headphones": HEADPHONES})
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(5)
    assert player.options.eq_enabled and list(player.options.headphones) == ["a", "b"]
    assert np_mod.load_options() == player.options
    player.close()
