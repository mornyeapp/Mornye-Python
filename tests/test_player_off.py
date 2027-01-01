"""Settings → App, "Turn off the player" (core/player_off.py): nothing plays on
this computer, and nothing else changes."""

from __future__ import annotations

import json
import os
import re
import threading
import time
from html.parser import HTMLParser
from pathlib import Path
from types import SimpleNamespace

import pytest

from mornye.api_mixins import native_player as native_mixin
from mornye.api_mixins.cast import CastMixin
from mornye.api_mixins.connect import ConnectMixin
from mornye.api_mixins.native_player import NativePlayerMixin
from mornye.api_mixins.spoken import SpokenMixin
from mornye.app import MornyeAPI
from mornye.core import (
    backup,
    db,
    listening,
    personal_home,
    player_favorites,
    spoken,
)
from mornye.core.cast import controller as cast_controller
from mornye.core.connect import link_peers
from mornye.core.connect.hub import get_connect_hub, reset_connect_hubs
from mornye.core.player_off import MESSAGE, player_off
from tests.frontend_sources import FRONTEND, app_scripts
from tests.test_connect_api import Page, _page_state
from tests import test_link_permissions as link_permissions_tests
from tests import test_subsonic as subsonic_tests
from tests.test_link_permissions import HTTP, _call, _expect
from tests.test_link_file_transfers import until

#: Fixtures of those files.
host, phones, srv, web = (
    getattr(link_permissions_tests, name) for name in ("host", "phones", "srv", "web")
)
library, client = subsonic_tests.library, subsonic_tests.client


@pytest.fixture(autouse=True)
def dirs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("MORNYE_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("MORNYE_CACHE_DIR", str(tmp_path / "cache"))
    (tmp_path / "data").mkdir()
    (tmp_path / "cache").mkdir()
    reset_connect_hubs()
    yield
    reset_connect_hubs()


def switch(off: bool, owner: str = "") -> None:
    path = backup.settings_file(owner)
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        stored = json.loads(path.read_text("utf-8"))
    except OSError:
        stored = {}
    path.write_text(json.dumps({**stored, "player_off": off}), encoding="utf-8")


def make_api(owner: str = "") -> MornyeAPI:
    api = MornyeAPI()
    api.owner = owner
    api.pushed = []
    api._push = lambda fn, *args: api.pushed.append((fn, *args))
    return api


# -- the setting --------------------------------------------------------------


def test_off_by_default_and_per_account():
    assert player_off() is False and player_off("ann") is False
    api = make_api("ann")
    assert api.patch_settings({"player_off": True})["status"] == "ok"
    assert player_off("ann") is True
    assert player_off() is False and player_off("bob") is False
    assert ("app_player_off", True) in api.pushed
    assert api.patch_settings({"player_off": "yes"})["status"] == "error"


def test_on_then_off_loses_nothing():
    api = make_api()
    resume = {"path": "/m/a.flac", "title": "A", "position_s": 40, "duration_s": 90}
    api.save_resume_state(resume)
    player_favorites.set_favorite("", ["/m/a.flac"], True)
    listening.record("", {"title": "A", "artist": "B", "ms": 60000})
    api.save_home_layout(order=["pins", "quickPlay", "recentlyAdded"])
    backup.audio_file().write_text('{"eq_enabled": true}', encoding="utf-8")

    def kept():
        rows = db.connection().execute("SELECT * FROM listening").fetchall()
        return (
            db.get_meta("resume:"),
            player_favorites.list_favorites(""),
            [tuple(r) for r in rows],
            personal_home.load_layout(""),
            backup.audio_file().read_bytes(),
        )

    before = kept()
    assert before[0] and before[2]
    for off in (True, False):
        assert api.patch_settings({"player_off": off})["status"] == "ok"
        assert kept() == before


def test_restoring_a_backup_applies_it():
    switch(True)
    text = json.dumps(backup.build(""))
    switch(False)
    api = make_api()
    result = api.restore_backup(text, ["settings"])
    assert result["status"] == "ok", result
    assert player_off() is True
    assert ("app_player_off", True) in api.pushed


# -- every way to play ---------------------------------------------------------

#: Refused with the player off: each would load an engine or move playback.
GATED = {
    NativePlayerMixin: {
        "native_player_load",
        "native_player_set_next",
        "native_player_command",
        "native_player_devices",
        "native_player_set_options",
        "native_player_status",
        "native_player_stats",
        "native_player_headphones_apply",
        "native_player_headphones_enable",
        "native_player_headphones_remove",
    },
    CastMixin: {
        "cast_devices",
        "cast_connect",
        "cast_load",
        "cast_command",
        "cast_status",
    },
    ConnectMixin: {"connect_command", "connect_transfer"},
}
#: Left working: they read, stop, or keep the page known to Connect.
ALLOWED = {
    NativePlayerMixin: {
        "playback_output",
        "native_player_eq_import",
        "native_player_eq_export",
        "native_player_headphones",
        "native_player_headphones_search",
    },
    CastMixin: {"cast_disconnect"},
    ConnectMixin: {
        "connect_register",
        "connect_heartbeat",
        "connect_unregister",
        "connect_rename",
        "connect_devices",
        "connect_web_players_set",
        "connect_speaker_status",
        "connect_speaker_set",
        "connect_report_state",
        "connect_song_info",
        "connect_resolve",
    },
}


@pytest.mark.parametrize("mixin", GATED)
def test_every_player_method_is_listed(mixin):
    """A new one says here whether "Turn off the player" refuses it."""
    public = {n for n, v in vars(mixin).items() if callable(v) and n[0] != "_"}
    assert public == GATED[mixin] | ALLOWED[mixin]


def test_no_engine_is_reached_with_the_player_off(monkeypatch):
    reached: list[str] = []

    def never(name):
        def make(*_args, **_kwargs):
            reached.append(name)
            raise AssertionError(name)

        return make

    monkeypatch.setattr(native_mixin, "NativePlayer", never("libmpv"))
    monkeypatch.setattr("mornye.core.native_player.load_mpv", never("load_mpv"))
    monkeypatch.setattr(
        "mornye.core.windows_media_player.WindowsMediaPlayer", never("windows")
    )
    monkeypatch.setattr(cast_controller, "CastController", never("cast"))
    monkeypatch.setattr(cast_controller, "_controller", None)
    switch(True)
    api = make_api()
    api._window = object()  # the desktop window
    args = {
        "native_player_load": ("/m/a.flac",),
        "native_player_command": ("play",),
        "native_player_set_options": ({},),
        "native_player_headphones_apply": ("p", "k"),
        "native_player_headphones_enable": ("k", True),
        "native_player_headphones_remove": ("k",),
        "cast_connect": ("d",),
        "cast_load": ("/m/a.flac",),
        "cast_command": ("play",),
        "connect_command": ("play",),
        "connect_transfer": ("tab",),
    }
    for mixin in (NativePlayerMixin, CastMixin):
        for name in sorted(GATED[mixin]):
            try:
                getattr(api, name)(*args.get(name, ()))
            except RuntimeError as exc:  # webapp turns it into an error answer
                assert "turned off" in str(exc), name
    for name in GATED[ConnectMixin]:
        assert getattr(api, name)(*args[name])["status"] != "ok", name
    assert api.native_player_status()["available"] is False
    assert api.cast_disconnect() == {"status": "ok"}
    # The path does not exist: only the message tells the gate from that.
    assert api.prepare_playback("/m/a.flac")["error"] == MESSAGE
    with pytest.raises(Exception, match="turned off"):
        api._windows()
    assert reached == []


def test_turning_off_closes_what_runs(monkeypatch):
    closed: list[str] = []
    api = make_api()
    monkeypatch.setattr(api, "_close_native_player", lambda: closed.append("native"))
    assert api.patch_settings({"player_off": True})["status"] == "ok"
    assert closed == ["native"]
    assert api.patch_settings({"player_off": True})["status"] == "ok"
    assert closed == ["native"]  # no change, nothing to apply


# -- Connect ------------------------------------------------------------------


def test_the_page_stays_registered_but_plays_nothing(monkeypatch, tmp_path):
    monkeypatch.setattr("mornye.core.link.link_dir", lambda: tmp_path)
    switch(True, "ann")
    page = Page("ann")
    devices = page.connect_register("tab", "Tab")["devices"]
    assert [d["canPlay"] for d in devices] == [False]
    page.connect_report_state("tab", _page_state(playing=False, index=-1))  # idle
    assert not page.connect_devices()["activeId"]
    page.pushed.clear()
    get_connect_hub("ann").register("other", "Other", "browser")
    assert page.pushed, "events still reach the page"
    assert page.connect_command("play", None, "tab")["status"] != "ok"
    other = Page("bob")
    assert [d["canPlay"] for d in other.connect_register("b", "B")["devices"]] == [True]


def test_outbound_connections_wait(tmp_path, monkeypatch):
    made: list[str] = []
    monkeypatch.setattr(link_peers, "PeerLink", lambda *a, **k: made.append("link"))
    peers = link_peers.LinkPeers(tmp_path, lambda: None, off=lambda: True)
    peers._connect(object())
    assert made == []


# -- the phone ----------------------------------------------------------------

QUEUE_OPS = ("subsonic/getPlayQueue",)


def test_only_player_is_withheld_from_every_device(web):
    switch(True)
    for method, path, needed in HTTP:
        refused = (
            needed == "player" and path not in QUEUE_OPS
        )  # the phone's own queue stays
        _expect(_call(web, method, path), "player" if refused else None, path)
    for path in ("files/x", "files/x?for=transfers"):
        _expect(_call(web, "PUT", path), None, path)
    for method in ("getPlayQueue", "savePlayQueue", "stream"):
        response = web.client.get(f"/rest/{method}", params={"apiKey": web.key})
        assert response.status_code != 403, method
    now = web.server.store.permissions("phone-1")
    assert "player" not in now["permissions"] and "relay" in now["permissions"]
    assert "player" in now["chosen"]
    assert web.server.status()["playerOff"] is True
    switch(False)
    _expect(_call(web, "GET", "state"), None, "state")
    assert web.server.status()["playerOff"] is False


def test_a_connected_phone_hears_the_change(host, phones):
    phone = phones()
    host.server.set_permissions("phone-1", {"files": False})
    until(lambda: phone.of("permissions"))
    saved = next(host.server.dir.rglob("permissions.json"))
    before = saved.read_bytes()
    together = host.connect.together
    together._session, together._device_id, together._role = "s", "phone-1", "follower"
    for off in (True, False):
        phone.frames.clear()
        switch(off)
        host.server.player_off_changed()
        until(lambda: phone.of("permissions"))
        assert ("player" in phone.of("permissions")[0]["permissions"]) is not off
    assert together.device_id is None
    assert saved.read_bytes() == before


# -- what stays ---------------------------------------------------------------


def test_subsonic_answers_the_same(client, monkeypatch):
    # The play queue says when it was saved: both rounds must save at the same time.
    clock = SimpleNamespace(time=lambda: 1_800_000_000.0)
    monkeypatch.setattr("mornye.core.subsonic.time", clock)
    calls = [
        ("ping", {}),
        ("getArtists", {}),
        ("savePlayQueue", {}),
        ("getPlayQueue", {}),
        ("scrobble", {"id": "x"}),
    ]

    def answers():
        return [
            client.get(f"/rest/{m}.view", params=subsonic_tests._auth(**p)).content
            for m, p in calls
        ]

    on = answers()
    switch(True)
    assert answers() == on


def test_podcasts_still_download_by_themselves(monkeypatch):
    scheduled: list[bool] = []
    state = spoken.load("")
    state["enabled"] = True
    state["podcast_downloads"] = {"shows": ["p1"]}
    spoken.save("", state)
    monkeypatch.setattr(
        "mornye.core.podcast_downloads.settings", lambda _s: {"shows": ["p1"]}
    )
    api = make_api()
    monkeypatch.setattr(
        SpokenMixin, "_podcast_schedule", lambda self: scheduled.append(True)
    )
    switch(True)
    api.spoken_status()
    assert scheduled


def test_home_keeps_all_but_recent_playback():
    api = make_api()
    api.pin_to_home({"kind": "genre", "id": "Rock", "title": "Rock"})
    api.pin_to_home({"kind": "album", "id": "x|y", "title": "Y"})
    on = personal_home.home("", recommend=False)
    layout = personal_home.load_layout("")
    switch(True)
    off = personal_home.home("", recommend=False)
    gone = set(personal_home.PLAYER_SECTIONS)
    assert [s["id"] for s in off["layout"]] == [
        s["id"] for s in on["layout"] if s["id"] not in gone
    ]
    assert not gone & set(off["sections"])
    assert all(p["kind"] != "genre" for p in off["sections"].get("shortcuts", []))
    assert personal_home.load_layout("") == layout
    # Rearranging what is shown leaves the others where they were.
    before = personal_home.layout_sections(layout)
    api.save_home_layout(order=[s["id"] for s in off["layout"]])
    assert personal_home.layout_sections(personal_home.load_layout("")) == before


# -- the page -----------------------------------------------------------------

#: The only files that may load or start audio. Each one's ways in refuse with
#: the player off (tests/js/player_off.test.mjs), or are search previews.
SOUND_FILES = {
    "js/connect.js",
    "js/local-tools.js",
    "js/now-playing.js",
    "js/player.js",
    "js/radio.js",
    "js/search.js",
    "js/side-panel.js",
}
PLAYS = re.compile(
    r"data-onclick=\\?[\"'](?:play(?!Preview)[A-Z]\w*|player(?:Toggle\w*|Prev|Next|SideToggle)"
    r"|loadPlayerTrack|startPlayback|resume(?!OpenAlbum)[A-Z]\w*|statsPlay\w+|rewindPlay"
    r"|open(?:NowPlaying|PlayerStats|CastPicker))\("
)
#: Attributes a click handler plays from.
PLAY_MARKS = re.compile(r'data-(?:play|shuffle)-|data-[\w-]*-play\b|data-up="play"')
#: Drawn into a part of the page that is hidden whole.
INSIDE_HIDDEN = {
    "js/now-playing.js": "loadPlayerTrack(",  # #np-view
    "js/listen.js": "resumePlay(",  # #listen-hero
    "js/rewind.js": "rewindPlay(",  # no action with the player off
    "js/services.js": "statsPlaySong(",  # the same
}


def _scripts():
    for name in ["palette.js", "web-shim.js", "toast-system.js", *app_scripts()]:
        yield name, (FRONTEND / name).read_text("utf-8")


def test_only_known_files_start_audio():
    starts = re.compile(r"playerEngine\.load\(|\.play\(|new Audio\b")
    found = {name for name, text in _scripts() if starts.search(text)}
    assert found == SOUND_FILES


def test_every_play_button_is_hidden_with_the_player_off():
    class Page(HTMLParser):
        def __init__(self):
            super().__init__()
            self.stack: list[tuple[str, bool]] = []
            self.bare: list[str] = []

        def handle_starttag(self, tag, attrs):
            names = dict(attrs)
            hidden = "data-player" in names or any(h for _t, h in self.stack)
            handler = f'data-onclick="{names.get("data-onclick")}'
            if PLAYS.match(handler) and not hidden:
                self.bare.append(handler)
            if tag not in {"br", "hr", "img", "input", "link", "meta", "source"}:
                self.stack.append((tag, hidden))

        def handle_endtag(self, tag):
            for i in range(len(self.stack) - 1, -1, -1):
                if self.stack[i][0] == tag:
                    del self.stack[i:]
                    break

    page = Page()
    page.feed((FRONTEND / "index.html").read_text("utf-8"))
    assert page.bare == []
    bare = [
        (name, line.strip())
        for name, text in _scripts()
        for line in text.splitlines()
        if (PLAYS.search(line) or PLAY_MARKS.search(line))
        and re.search(r"<(?:button|a|div)\b", line)
        and "data-player " not in line
        and not (name in INSIDE_HIDDEN and INSIDE_HIDDEN[name] in line)
    ]
    assert bare == []


def test_every_play_menu_item_is_marked():
    calls = re.compile(
        r"\b(?:queueLibraryTracks|loadPlayerTrack"
        r"|play(?!list|Preview|erSetSpeed)\w*)\("
    )
    items = [
        (name, line.strip())
        for name, text in _scripts()
        for line in text.splitlines()
        if "label:" in line
        and "action:" in line
        and calls.search(line.split("action:", 1)[1])
        and name != "js/albums.js"  # search previews
    ]
    assert len(items) > 10
    assert [i for i in items if "play: true" not in i[1]] == []


# -- reading the setting ------------------------------------------------------


def test_read_again_only_when_the_file_changes(monkeypatch):
    path = backup.settings_file()
    assert player_off() is False
    path.write_text('{"player_off": true, "x": 1}', "utf-8")
    assert player_off() is True
    reads: list[Path] = []
    read = Path.read_text
    monkeypatch.setattr(
        Path,
        "read_text",
        lambda self, *a, **k: reads.append(self) or read(self, *a, **k),
    )
    assert player_off() is True and reads == []
    # Replaced by one of the same size and time, as a restore may.
    before = path.stat()
    other = path.with_name("new.json")
    other.write_text('{"player_off": 1234, "x": 1}', "utf-8")
    os.utime(other, ns=(before.st_atime_ns, before.st_mtime_ns))
    os.replace(other, path)
    assert path.stat().st_size == before.st_size
    assert player_off() is False


def test_an_unreadable_file_keeps_the_last_answer(monkeypatch):
    path = backup.settings_file()
    switch(True)
    assert player_off() is True
    path.write_text("{half", "utf-8")
    assert player_off() is True

    def locked(*_args, **_kwargs):
        raise PermissionError

    path.write_text('{"player_off": false}', "utf-8")
    with monkeypatch.context() as m:
        m.setattr(Path, "read_text", locked)
        assert player_off() is True
    assert player_off() is False
    switch(True)
    assert player_off() is True
    path.unlink()
    assert player_off() is False


# -- applying it --------------------------------------------------------------


class SlowPeers:
    def __init__(self) -> None:
        self.running = True
        self.calls: list[str] = []
        self.release = threading.Event()

    def stop(self) -> None:
        self.calls.append("stop")
        self.release.wait(5)
        self.running = False

    def start(self) -> None:
        self.calls.append("start")
        self.running = True


def _linked(api, monkeypatch):
    peers, told = SlowPeers(), []
    link = SimpleNamespace(
        connect_owner=lambda: "", player_off_changed=lambda: told.append(True)
    )
    monkeypatch.setattr(api, "_link", lambda: link)
    monkeypatch.setattr(api, "_link_peers", lambda: peers)
    return peers, told


def test_the_answer_does_not_wait_for_other_computers(monkeypatch):
    api = make_api()
    peers, _told = _linked(api, monkeypatch)
    began = time.monotonic()
    assert api.patch_settings({"player_off": True})["status"] == "ok"
    assert ("app_player_off", True) in api.pushed
    until(lambda: peers.calls == ["stop"])
    # On again while the stop still waits.
    assert api.patch_settings({"player_off": False})["status"] == "ok"
    assert time.monotonic() - began < 3
    peers.release.set()
    until(lambda: peers.calls == ["stop", "start"])
    assert peers.running


def test_one_failure_does_not_skip_the_rest(monkeypatch):
    api = make_api()
    peers, told = _linked(api, monkeypatch)
    peers.release.set()

    def broken(*_args):
        raise RuntimeError("broken")

    monkeypatch.setattr(api, "_close_native_player", broken)
    monkeypatch.setattr(api, "_connect_hub", broken)
    assert api.patch_settings({"player_off": True})["status"] == "ok"
    assert told and ("app_player_off", True) in api.pushed
    until(lambda: not peers.running)
