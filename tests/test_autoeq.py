"""Headphone corrections from AutoEq (core/autoeq.py), and how they are kept
and applied per output. Nothing here reaches the network."""

from __future__ import annotations

import json
import os
import time

import httpx
import pytest

from mornye.api_mixins.native_player import NativePlayerMixin
from mornye.core import audio_output, autoeq, backup
from mornye.core import native_player as np_mod
from mornye.core.native_player import (
    DEFAULT_OUTPUT,
    NativePlayer,
    PlayerOptions,
    filter_chain,
)
from tests.test_eq_headroom import chain_peak_db

INDEX = """\
# Index
- [Sony WF-1000XM4 (ANC off)](./Super%20Review/in-ear/Sony%20WF-1000XM4%20(ANC%20off)) by Super Review
- [Sony WH-1000XM4](./Rtings/over-ear/Sony%20WH-1000XM4) by Rtings on HMS II.3
- [Sony WH-1000XM4](./oratory1990/over-ear/Sony%20WH-1000XM4) by oratory1990
- [Acme Sony-style WH 1000XM4](./crinacle/711%20in-ear/Acme) by crinacle on 711
- [Bose QuietComfort (35) II](./oratory1990/over-ear/Bose%20QuietComfort%20(35)%20II) by oratory1990
- [Caf\u00e9 One\u200b](./DHRME/in-ear/Cafe%20One) by DHRME
- [Up](./oratory1990/../Up) by oratory1990
- [Up encoded](./oratory1990/%2E%2E/Up) by oratory1990
- [Absolute](https://example.com/x) by oratory1990
- [Rooted](/x) by oratory1990
- [Foreign](.//example.com/x) by oratory1990
- [Query](./a%3Fb) by oratory1990
"""

PROFILE = """\
Preamp: -6.3 dB
Filter 1: ON LSC Fc 105 Hz Gain 6.5 dB Q 0.70
Filter 2: ON PK Fc 180 Hz Gain 3.0 dB Q 0.90
Filter 3: ON HSC Fc 10000 Hz Gain -2.0 dB Q 0.70
"""

XM4 = "oratory1990/over-ear/Sony WH-1000XM4"


@pytest.fixture(autouse=True)
def files(tmp_path, monkeypatch):
    monkeypatch.setattr(np_mod, "_options_file", lambda: tmp_path / "audio.json")
    monkeypatch.setattr(autoeq, "index_file", lambda: tmp_path / "index.md")
    monkeypatch.setattr(autoeq, "_parsed", None)
    monkeypatch.setattr(
        autoeq, "fetch", lambda url, limit: pytest.fail(f"network: {url}")
    )
    return tmp_path


def serve(monkeypatch, asked: list | None = None, fail: bool = False):
    def fetch(url, limit):
        if asked is not None:
            asked.append(url)
        if fail:
            raise autoeq.AutoEqError("GitHub could not be reached.")
        return (INDEX if url.endswith("INDEX.md") else PROFILE).encode("utf-8")

    monkeypatch.setattr(autoeq, "fetch", fetch)


def test_index_reads_nested_parentheses_and_refuses_links_leading_elsewhere():
    entries = autoeq.parse_index(INDEX)
    names = [e.name for e in entries]
    assert names == [
        "Sony WF-1000XM4 (ANC off)",
        "Sony WH-1000XM4",
        "Sony WH-1000XM4",
        "Acme Sony-style WH 1000XM4",
        "Bose QuietComfort (35) II",
        "Caf\u00e9 One",
    ]
    assert entries[0].path == "Super Review/in-ear/Sony WF-1000XM4 (ANC off)"
    assert (entries[1].source, entries[1].rig) == ("Rtings", "HMS II.3")
    assert autoeq.profile_url(entries[0].path) == (
        autoeq.RESULTS_URL
        + "Super%20Review/in-ear/Sony%20WF-1000XM4%20%28ANC%20off%29/"
        "Sony%20WF-1000XM4%20%28ANC%20off%29%20ParametricEQ.txt"
    )


def test_search_needs_every_word_and_orders_prefixes_then_trust():
    entries = autoeq.parse_index(INDEX)
    found = autoeq.search(entries, "sony wh-1000xm4")
    assert [(e.name, e.source) for e in found] == [
        ("Sony WH-1000XM4", "oratory1990"),
        ("Sony WH-1000XM4", "Rtings"),
        ("Acme Sony-style WH 1000XM4", "crinacle"),
    ]
    assert [e.name for e in autoeq.search(entries, "CAFE")] == ["Caf\u00e9 One"]
    assert autoeq.search(entries, "sony bose") == []
    assert autoeq.search(entries, "  ") == []
    assert len(autoeq.search(entries * 30, "sony")) == autoeq.MAX_RESULTS


@pytest.mark.parametrize(
    "name, kind, query",
    [
        ("Headphones (WH-1000XM4 Stereo)", "bluetooth", "WH-1000XM4"),
        ("Headset (WH-1000XM4 Hands-Free AG Audio)", "bluetooth", "WH-1000XM4"),
        ("Sam\u2019s AirPods Pro", "bluetooth", "AirPods Pro"),
        ("Headphones", "other", ""),
        ("MacBook Pro Speakers", "builtin", ""),
    ],
)
def test_the_output_name_only_prefills_the_search(name, kind, query):
    assert autoeq.suggested_query({"name": name, "kind": kind}) == query


def test_fetch_stops_at_the_cap_and_follows_no_redirect(monkeypatch):
    monkeypatch.undo()  # the real fetch, over a transport that answers here

    def answer(request):
        if request.url.path.endswith("moved"):
            return httpx.Response(302, headers={"Location": "https://example.com/"})
        return httpx.Response(200, content=b"x" * 100)

    async def client():
        return httpx.AsyncClient(transport=httpx.MockTransport(answer))

    monkeypatch.setattr(autoeq.NetworkManager, "get_async_client_safe", client)
    assert autoeq.fetch(autoeq.RESULTS_URL + "a", 100) == b"x" * 100
    with pytest.raises(autoeq.AutoEqError, match="too large"):
        autoeq.fetch(autoeq.RESULTS_URL + "a", 99)
    with pytest.raises(autoeq.AutoEqError, match="302"):
        autoeq.fetch(autoeq.RESULTS_URL + "moved", 100)


def age(path, days):
    stamp = int(time.time()) - days * 24 * 3600
    os.utime(path, (stamp, stamp))


def test_the_list_is_kept_and_used_offline(monkeypatch, files):
    serve(monkeypatch, fail=True)
    with pytest.raises(autoeq.AutoEqError):
        autoeq.load_index()
    assert autoeq.kept_index() is None

    asked: list[str] = []
    serve(monkeypatch, asked)
    assert len(autoeq.load_index()) == 6
    assert len(autoeq.load_index()) == 6
    assert len(asked) == 1

    age(files / "index.md", 31)
    serve(monkeypatch, fail=True)
    assert len(autoeq.load_index()) == 6  # stale, but it serves
    serve(monkeypatch, asked)
    autoeq.load_index()
    assert len(asked) == 2


# ── Options ──────────────────────────────────────────────────────────────────

GOOD = {
    "model": "Sony WH-1000XM4",
    "source": "oratory1990",
    "filters": [{"type": "peak", "freq": 100, "gain": 6, "q": 1}],
}


def test_damaged_and_old_option_files_still_load():
    assert PlayerOptions.from_dict({"eq_enabled": True}).headphones == {}
    for bad in ("x", [], None, 3):
        assert PlayerOptions.from_dict({"headphones": bad}).headphones == {}
    options = PlayerOptions.from_dict(
        {
            "headphones": {
                "a": GOOD,
                "b": "junk",
                "c": {**GOOD, "filters": []},
                "d": {**GOOD, "model": 3},
                "": GOOD,
                "e": {**GOOD, "enabled": "no", "source": None},
            }
        }
    )
    assert list(options.headphones) == ["a", "e"]
    assert options.headphones["e"]["enabled"] is True
    assert options.headphones["e"]["source"] == ""
    many = PlayerOptions.from_dict({"headphones": {str(i): GOOD for i in range(60)}})
    assert list(many.headphones) == [str(i) for i in range(10, 60)]


def test_correction_goes_before_the_eq_and_never_clips():
    options = PlayerOptions.from_dict(
        {
            "eq_enabled": True,
            "eq_gains": [6, 6, 6, 0, 0, 0, 0, 0, 0, 0],
            "headphones": {"a": GOOD},
        }
    )
    chain = filter_chain(options, "a")
    assert chain_peak_db(chain) <= 0.01
    assert chain[0].index("f=100:t=q") < chain[0].index("f=31:t=o")
    assert "f=100:t=q" not in filter_chain(options, "other")[0]
    off = PlayerOptions.from_dict({"headphones": {"a": GOOD}})
    assert chain_peak_db(filter_chain(off, "a")) <= 0.01
    assert filter_chain(off, "b") == []
    off.headphones["a"]["enabled"] = False
    assert filter_chain(off, "a") == []


def test_a_backup_carries_the_corrections(files, monkeypatch):
    monkeypatch.setattr(backup, "audio_file", lambda: files / "audio.json")
    np_mod.save_options(PlayerOptions.from_dict({"headphones": {"a": GOOD}}))
    kept = backup.build()["sections"]["audio"]
    assert PlayerOptions.from_dict(kept).headphones["a"]["model"] == GOOD["model"]


# ── Through the API ──────────────────────────────────────────────────────────


class FakeMPV:
    def __init__(self, **kwargs):
        self.values: dict = {}
        self.pause = False
        self.audio_device_list = [{"name": "coreaudio/dac", "description": "DAC"}]

    def __setitem__(self, name, value):
        self.values[name] = value

    def command(self, *args):
        pass

    def observe_property(self, *args):
        pass

    def register_event_callback(self, *args):
        pass

    def terminate(self):
        pass


class Api(NativePlayerMixin):
    def __init__(self):
        self._window = object()
        self.mpv = FakeMPV()
        self._native_player = NativePlayer(
            lambda e: None,
            options=PlayerOptions(eq_preset="bass"),
            mpv_factory=lambda **kw: self.mpv,
            output=self._headphone_key,
        )

    def _is_approved_path(self, path):
        return True

    def _push(self, *args):
        pass


def test_choosing_switching_and_removing_follows_the_output(monkeypatch):
    now = {"name": "Headphones (WH-1000XM4 Stereo)", "kind": "bluetooth"}
    monkeypatch.setattr(audio_output, "system_output", lambda: dict(now))
    asked: list[str] = []
    serve(monkeypatch, asked)
    api = Api()
    player = api._native_player
    state = api.native_player_headphones()
    key = state["key"]
    assert state["query"] == "WH-1000XM4" and state["correction"] is None
    assert asked == []  # nothing is fetched until the picker opens
    assert api.native_player_headphones_search("xm4")["status"] == "error"
    assert asked == []
    results = api.native_player_headphones_search("sony wh-1000xm4", True)["results"]
    assert results[0]["path"] == XM4
    before = player.options.to_dict()
    player.load("/m/a.flac")
    assert api.mpv.values["af"] == ""

    assert api.native_player_headphones_apply("../x", key)["status"] == "error"
    assert api.native_player_headphones_apply(XM4, key)["status"] == "ok"
    assert "lowshelf=f=105" in api.mpv.values["af"]
    api.native_player_headphones_enable(key, False)
    assert api.mpv.values["af"] == ""
    api.native_player_headphones_enable(key, True)

    now.update(name="Speakers", kind="builtin")  # another output: no correction
    player.refresh_output()
    assert api.mpv.values["af"] == ""
    now.update(name="Headphones (WH-1000XM4 Stereo)", kind="bluetooth")
    player.refresh_output()
    assert "lowshelf=f=105" in api.mpv.values["af"]

    stored = json.loads(np_mod._options_file().read_text(encoding="utf-8"))
    assert stored["headphones"][key]["source"] == "oratory1990"
    api.native_player_headphones_remove(key)
    assert api.mpv.values["af"] == ""
    assert player.options.to_dict() == before  # the listener's EQ is untouched
    player.close()


def test_outputs_without_a_name_and_picked_devices_have_keys(monkeypatch):
    monkeypatch.setattr(audio_output, "system_output", lambda: None)
    api = Api()
    assert api._headphone_output("auto") == (None, None)
    assert api.native_player_headphones()["key"] == DEFAULT_OUTPUT
    api._native_player.devices()
    key, output = api._headphone_output("coreaudio/dac")
    assert key == "coreaudio/dac" and output["name"] == "DAC"
    api._native_player.close()


def test_headphones_are_desktop_only():
    from mornye.webapp import ALLOWED_METHODS

    api = Api()
    api._window = None
    assert api.native_player_headphones()["status"] == "unavailable"
    assert api.native_player_headphones_search("a", True)["status"] == "unavailable"
    assert not [m for m in ALLOWED_METHODS if "headphones" in m]


def test_the_model_named_comes_before_longer_names_and_look_alikes():
    entries = autoeq.parse_index(
        "".join(
            f"- [{name}](./oratory1990/over-ear/{i}) by oratory1990\n"
            for i, name in enumerate(
                (
                    "Denon AH-D600",
                    "Sennheiser HD 600 (worn pads)",
                    "Sennheiser HD 600",
                    "Sennheiser HD 6000",
                    "Sennheiser HD 800",
                    "Sennheiser HD 800 S Anniversary",
                    "Sennheiser HD 800 S",
                )
            )
        )
    )
    assert [e.name for e in autoeq.search(entries, "HD 600")] == [
        "Sennheiser HD 600",
        "Sennheiser HD 600 (worn pads)",
        "Sennheiser HD 6000",
        "Denon AH-D600",
    ]
    assert autoeq.search(entries, "Sennheiser HD 800 S")[0].name == (
        "Sennheiser HD 800 S"
    )
