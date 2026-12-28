"""The page's Connect calls (api_mixins/connect.py): two pages of one account
see and steer each other; another account sees neither."""

from __future__ import annotations

import pytest

from mornye.api_mixins import connect as connect_mixin
from mornye.api_mixins.connect import ConnectMixin
from mornye.core import subsonic
from mornye.core.connect.hub import reset_connect_hubs
from mornye.core.connect.resolver import Catalog


class Page(ConnectMixin):
    def __init__(self, owner: str = "", allowed=lambda path: True) -> None:
        self.owner = owner
        self._window = None
        self.pushed: list[tuple[str, dict]] = []
        self._allowed = allowed

    def _push(self, fn, payload):
        self.pushed.append((fn, payload))

    def _is_media_path(self, path):
        return self._allowed(path)


CATALOG = Catalog(
    subsonic.build_index(
        [
            ("/m/a.flac", 1, {"title": "Alpha", "artist": "Ann", "duration_s": 200}),
            ("/m/b.flac", 1, {"title": "Beta", "artist": "Bob", "duration_s": 100}),
            (
                "/secret/c.flac",
                1,
                {"title": "Gamma", "artist": "Cat", "duration_s": 100},
            ),
        ]
    ),
    "srv",
)


@pytest.fixture(autouse=True)
def fresh(monkeypatch, tmp_path):
    reset_connect_hubs()
    monkeypatch.setattr(ConnectMixin, "_connect_catalog", staticmethod(lambda: CATALOG))
    monkeypatch.setattr("mornye.core.link.link_dir", lambda: tmp_path)
    yield
    reset_connect_hubs()


def _page_state(playing=True, index=0, position=1000):
    return {
        "playing": playing,
        "positionMs": position,
        "durationMs": 200000,
        "items": [
            {"path": "/m/a.flac", "title": "Alpha", "artist": "Ann"},
            {"path": "/m/b.flac", "title": "Beta", "artist": "Bob"},
        ],
        "index": index,
        "shuffle": False,
        "repeat": "off",
        "volume": 0.7,
    }


def test_register_report_and_follow_within_one_account():
    mac, tab = Page("ann"), Page("ann")
    # Only the desktop window may call itself a window.
    assert mac.connect_register("mac", "Mac", "window")["device"]["kind"] == "browser"
    tab.connect_register("tab", "Tab")
    assert mac.connect_report_state("mac", _page_state())["status"] == "ok"
    snap = tab.connect_devices()
    assert snap["activeId"] == "mac"
    active = next(d for d in snap["devices"] if d["id"] == "mac")
    assert active["state"]["track"]["songId"] == subsonic._id("so-", "/m/a.flac")
    assert active["state"]["repeat"] == "none"
    assert active["extra"]["paths"] == ["/m/a.flac", "/m/b.flac"]
    # One Api per account pushes to every page of it; here that is mac's.
    states = [p for fn, p in mac.pushed if fn == "app_connect_state"]
    assert states and states[-1]["deviceId"] == "mac"


def test_another_account_sees_nothing_and_cannot_steer():
    ann, bob = Page("ann"), Page("bob")
    ann.connect_register("mac", "Mac")
    ann.connect_report_state("mac", _page_state())
    assert bob.connect_devices()["devices"] == []
    res = bob.connect_command("pause", None, "mac")
    assert res["status"] == "error" and res["code"] == "not_found"
    assert bob.connect_transfer("mac")["status"] == "error"
    assert not [p for fn, p in bob.pushed if fn != "app_connect_devices"]


def test_commands_and_transfers_reach_the_right_page():
    mac, tab = Page("ann"), Page("ann")
    mac.connect_register("mac", "Mac")
    tab.connect_register("tab", "Tab")
    mac.connect_report_state("mac", _page_state(index=1))
    assert tab.connect_command("seek", {"positionMs": 5000}, "mac")["status"] == "ok"
    cmd = [p for fn, p in tab.pushed if fn == "app_connect_command"][-1]
    assert cmd == {"target": "mac", "action": "seek", "args": {"positionMs": 5000}}
    bad = tab.connect_command("remove", {"index": 1}, "mac")
    assert bad["code"] == "invalid"

    handoff = {
        "items": _page_state()["items"],
        "index": 1,
        "positionMs": 3000,
        "playing": True,
    }
    assert mac.connect_transfer("tab", handoff)["activeId"] == "tab"
    commands = [p for fn, p in mac.pushed if fn == "app_connect_command"]
    assert {"target": "mac", "action": "pause", "args": {}} in commands
    play = next(p for p in commands if p["action"] == "play_queue")
    assert play["target"] == "tab" and play["args"]["index"] == 1
    assert [q["title"] for q in play["args"]["queue"]] == ["Alpha", "Beta"]
    assert "path" not in play["args"]["queue"][0]


def test_play_queue_from_a_remote_is_sent_as_trackrefs():
    mac, tab = Page("ann"), Page("ann")
    mac.connect_register("mac", "Mac")
    tab.connect_register("tab", "Tab")
    mac.connect_report_state("mac", _page_state())
    args = {
        "items": [{"path": "/m/b.flac", "title": "Beta"}],
        "index": 0,
        "playing": True,
    }
    assert tab.connect_command("play_queue", args, "mac")["status"] == "ok"
    cmd = [p for fn, p in tab.pushed if fn == "app_connect_command"][-1]
    assert cmd["args"]["queue"][0]["songId"] == subsonic._id("so-", "/m/b.flac")


def test_resolve_only_returns_files_this_account_may_play():
    page = Page("ann", allowed=lambda path: not path.startswith("/secret/"))
    refs = [
        {"title": "Alpha", "artist": "Ann"},
        {"title": "Gamma", "artist": "Cat"},
        {"title": "Nope"},
    ]
    res = page.connect_resolve(refs)
    assert res["items"][0]["path"] == "/m/a.flac"
    assert res["items"][1] is None and res["items"][2] is None
    assert res["missing"] == [1, 2]


def test_bad_input_is_an_error_not_an_exception():
    page = Page("ann")
    assert page.connect_register("", "x")["status"] == "error"
    assert page.connect_report_state("nobody", _page_state())["code"] == "not_found"
    assert page.connect_report_state("x", "nope")["code"] == "invalid"
    assert page.connect_transfer("x", {"items": []})["status"] == "error"
    assert connect_mixin._error(RuntimeError("boom"))["code"] == "unavailable"


class WebPage(Page):
    """A page of `mornye --web`."""

    def __init__(self, owner: str = "") -> None:
        super().__init__(owner)
        self._ws_broadcast = lambda *a, **k: None


def test_web_pages_out_of_play_on_cannot_be_played_on(monkeypatch, tmp_path):
    from mornye.core.connect import speaker

    monkeypatch.setattr(speaker, "data_path", lambda *parts: tmp_path.joinpath(*parts))
    monkeypatch.setattr(speaker, "env_value", lambda name, default=None: "")
    page = WebPage()
    page.connect_register("tab", "Tab")
    assert page.connect_speaker_status()["webPlayers"] is True
    status = page.connect_web_players_set(False)
    assert status["webPlayers"] is False
    tab = next(d for d in page.connect_devices()["devices"] if d["id"] == "tab")
    assert tab["canPlay"] is False and tab["name"] == "Tab"
    # A page opened afterwards is registered the same way.
    WebPage().connect_register("tab2", "Tab 2")
    devices = {d["id"]: d for d in page.connect_devices()["devices"]}
    assert devices["tab2"]["canPlay"] is False
    page.connect_web_players_set(True)
    devices = {d["id"]: d for d in page.connect_devices()["devices"]}
    assert devices["tab"]["canPlay"] and devices["tab2"]["canPlay"]


def test_the_web_players_switch_is_for_web_only():
    assert Page().connect_web_players_set(False)["status"] == "error"


def test_song_info_is_asked_only_of_a_computer_this_account_sees(monkeypatch):
    asked = []

    class Link:
        def song_info(self, song_id):
            asked.append(song_id)
            return {"title": "Zed", "album": "Z"}

    class Peers:
        def connection(self, server_id):
            return Link()

    monkeypatch.setattr(
        "mornye.core.connect.link_peers.get_link_peers", lambda: Peers()
    )
    ann, bob = Page("ann"), Page("bob")
    ann._connect_hub().register("mornye:srv-b", "MediaCenter", "mornye")
    track = {"title": "Zed", "songId": "so-1", "serverId": "srv-b"}
    assert ann.connect_song_info("mornye:srv-b", track)["album"] == "Z"
    assert bob.connect_song_info("mornye:srv-b", track)["status"] == "error"
    bob.connect_register("mornye:srv-b", "x")  # nor by taking its name
    assert bob.connect_song_info("mornye:srv-b", track)["status"] == "error"
    # An id of another library, or a song without one, is not asked about.
    other = {**track, "serverId": "srv-c"}
    assert ann.connect_song_info("mornye:srv-b", other)["status"] == "error"
    assert ann.connect_song_info("mornye:srv-b", {"title": "Zed"})["status"] == "error"
    assert asked == ["so-1"]
