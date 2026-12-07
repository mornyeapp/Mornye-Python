"""One name per computer: the one chosen in the desktop window (Settings ›
Mornye Connect) is the Link server's too, so the phone no longer lists the
computer once under each (link_server.py set_name, api_mixins/connect.py)."""

from __future__ import annotations

from mornye.api_mixins.connect import ConnectMixin
from mornye.core.connect.hub import reset_connect_hubs
from mornye.link_server import LinkServer


class Window(ConnectMixin):
    def __init__(self, server: LinkServer) -> None:
        self.owner = ""
        self._window = object()
        self._server = server

    def _link(self) -> LinkServer:
        return self._server

    def _push(self, fn, payload):
        pass


def test_chosen_name_becomes_the_servers_and_is_kept(tmp_path) -> None:
    server = LinkServer(tmp_path, advertise=False)
    assert server.set_name("  Media   Center ")
    assert server.name == "Media Center"
    assert not server.set_name("Media Center")
    # Kept across launches.
    assert LinkServer(tmp_path, advertise=False).name == "Media Center"


def test_env_name_is_not_overridden(tmp_path) -> None:
    server = LinkServer(tmp_path, name="Den", advertise=False)
    assert not server.set_name("Media Center")
    assert server.name == "Den"
    assert LinkServer(tmp_path, name="Den", advertise=False).name == "Den"


def test_window_and_server_share_one_name(tmp_path) -> None:
    reset_connect_hubs()
    server = LinkServer(tmp_path, advertise=False)
    window = Window(server)

    # A window with no chosen name takes the server's.
    res = window.connect_register("w1", "", "window")
    assert res["device"]["name"] == server.name

    # A name chosen in the window renames the server too.
    window.connect_rename("w1", "MediaCenter")
    assert server.name == "MediaCenter"
    names = {d["id"]: d["name"] for d in window.connect_devices()["devices"]}
    assert names["w1"] == "MediaCenter"

    # The next launch registers with the stored name.
    res = window.connect_register("w2", "MediaCenter", "window")
    assert res["device"]["name"] == "MediaCenter"
    reset_connect_hubs()
