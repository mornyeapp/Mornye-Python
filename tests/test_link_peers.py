"""Two computers running Mornye, paired over Link (core/connect/link_peers.py).

Both run here, in one process: computer B is a real LinkServer (its devices
in the Connect hub of account "b"), computer A a LinkPeers client (its
devices in the desktop hub). A pairs with B's PIN, then each can hand
playback to the other.
"""

from __future__ import annotations

import json
import socket
import threading
import time
from pathlib import Path

import httpx
import pytest

from mornye import link_server
from mornye.core import subsonic
from mornye.core.connect import link_peers
from mornye.core.connect.hub import get_connect_hub, reset_connect_hubs
from mornye.core.connect.link_bridge import phone_device_id
from mornye.core.connect.link_peers import (
    PEERS_FILE,
    LinkPeers,
    Local,
    PeerError,
    peer_device_id,
)
from mornye.core.connect.model import CommandError, now_ms
from mornye.core.connect.resolver import Catalog
from mornye.link_server import LinkServer

A_ID = "srv-a"


def _until(check, timeout=10.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if check():
            return True
        time.sleep(0.05)
    return False


#: Long enough for a second try at connecting: one that stalls takes 10 s to
#: give up, then the other computer is looked for and a pause follows.
CONNECT_S = 30.0


@pytest.fixture
def pair_of(tmp_path: Path):
    reset_connect_hubs()
    song = tmp_path / "music" / "alpha.flac"
    song.parent.mkdir()
    song.write_bytes(b"fLaC" + b"a" * 400)
    catalog_a = Catalog(
        subsonic.build_index(
            [(str(song), 1, {"title": "Alpha", "artist": "Ann", "duration_s": 200})]
        ),
        A_ID,
    )
    b = LinkServer(tmp_path / "b", bind="127.0.0.1", advertise=False, pair_interval_s=0)
    b.connect_owner = lambda: "b"
    empty = Catalog(subsonic.build_index([]), "srv-b")
    b.connect._catalog = lambda: empty
    assert b.start()["running"]
    hub_a, hub_b = get_connect_hub(None), get_connect_hub("b")
    events_a: list[tuple[str, dict]] = []
    events_b: list[tuple[str, dict]] = []
    hub_a.set_broadcast(lambda fn, p: events_a.append((fn, p)))
    hub_b.set_broadcast(lambda fn, p: events_b.append((fn, p)))
    hub_a.register("a-win", "Computer A", "window")
    hub_b.register("b-win", "Computer B", "window")
    peers = LinkPeers(
        tmp_path / "a",
        lambda: Local(
            device_id=A_ID,
            name="Computer A",
            platform="macos",
            app_version="test",
            hub=lambda: get_connect_hub(None),
            catalog=lambda: catalog_a,
        ),
    )
    yield {
        "a": peers,
        "b": b,
        "hub_a": hub_a,
        "hub_b": hub_b,
        "events_a": events_a,
        "events_b": events_b,
        "song": song,
    }
    peers.stop()
    b.stop()
    reset_connect_hubs()


def _pair(env) -> str:
    b = env["b"]
    pin = b.begin_pairing()["pairing"]["pin"]
    env["a"].pair("127.0.0.1", b.port, pin, b.fingerprint)
    server_id = b.store.server_id
    assert _until(
        lambda: env["hub_a"].device(peer_device_id(server_id)) is not None,
        timeout=CONNECT_S,
    )
    assert _until(
        lambda: env["hub_b"].device(phone_device_id(A_ID)) is not None,
        timeout=CONNECT_S,
    )
    return server_id


def _commands(events, target):
    return [
        (p["action"], p["args"])
        for fn, p in events
        if fn == "app_connect_command" and p["target"] == target
    ]


def test_pairing_lists_each_computer_on_the_other(pair_of):
    env = pair_of
    server_id = _pair(env)
    there = env["hub_a"].device(peer_device_id(server_id))
    assert there.kind == "mornye" and there.name == env["b"].name
    here = env["hub_b"].device(phone_device_id(A_ID))
    assert here.kind == "mornye" and here.name == "Computer A"
    (status,) = env["a"].status()
    assert status["state"] == "connected" and "apiKey" not in status
    saved = (env["a"].dir / PEERS_FILE).read_text()
    assert "BEGIN CERTIFICATE" in saved  # the pinned certificate
    # A short PIN, or no PIN shown there, is refused with a reason.
    with pytest.raises(PeerError, match="PIN"):
        env["a"].pair("127.0.0.1", env["b"].port, "12")
    with pytest.raises(PeerError, match="Show a PIN"):
        env["a"].pair("127.0.0.1", env["b"].port, "123456")


def test_play_on_the_other_computer_sends_the_song_it_lacks(pair_of):
    env = pair_of
    server_id = _pair(env)
    track = {
        "title": "Alpha",
        "artist": "Ann",
        "songId": subsonic._id("so-", str(env["song"])),
        "serverId": A_ID,
    }
    env["hub_a"].report_state(
        "a-win",
        {
            "track": track,
            "playing": True,
            "positionMs": 12_000,
            "durationMs": 200_000,
            "updatedMs": now_ms(),
            "queue": [track],
            "index": 0,
        },
    )
    env["hub_a"].transfer(peer_device_id(server_id))
    assert _until(lambda: _commands(env["events_b"], "b-win"))
    ((action, args),) = _commands(env["events_b"], "b-win")
    assert action == "play_queue" and args["positionMs"] >= 12_000
    file_id = args["queue"][0]["fileId"]
    received = env["b"].dir / "received" / f"{file_id}.flac"
    assert received.read_bytes() == env["song"].read_bytes()
    assert ("pause", {}) in _commands(env["events_a"], "a-win")
    # Commands follow it there.
    env["hub_b"].report_state(
        "b-win",
        {
            "track": track,
            "playing": True,
            "positionMs": 12_000,
            "queue": [track],
            "index": 0,
        },
    )
    env["hub_a"].command("pause", target=peer_device_id(server_id))
    assert _until(lambda: ("pause", {}) in _commands(env["events_b"], "b-win"))


def test_it_plays_there_before_the_songs_after_it_are_sent(pair_of):
    env = pair_of
    server_id = _pair(env)
    link = env["a"].connection(server_id)
    sent: list[str] = []
    gate = threading.Event()
    upload = link.upload

    def slow_upload(raw):
        sent.append(raw["title"])
        if raw["title"] == "Later":
            gate.wait(10)
        return upload(raw)

    link.upload = slow_upload
    track = {
        "title": "Alpha",
        "artist": "Ann",
        "songId": subsonic._id("so-", str(env["song"])),
        "serverId": A_ID,
    }
    later = {**track, "title": "Later"}
    env["hub_a"].report_state(
        "a-win",
        {
            "track": track,
            "playing": True,
            "positionMs": 0,
            "queue": [track, later],
            "index": 0,
        },
    )
    env["hub_a"].transfer(peer_device_id(server_id))
    # It plays there with the song it has, while the next one is sent.
    assert _until(lambda: _commands(env["events_b"], "b-win"))
    ((action, args),) = _commands(env["events_b"], "b-win")
    assert action == "play_queue" and [q["title"] for q in args["queue"]] == ["Alpha"]
    gate.set()
    assert _until(lambda: len(_commands(env["events_b"], "b-win")) == 2)
    action, args = _commands(env["events_b"], "b-win")[1]
    assert action == "queue_add" and args["queue"][0]["title"] == "Later"
    assert sent == ["Alpha", "Later"]


def test_a_smaller_copy_is_sent_when_the_settings_choose_one(
    pair_of, tmp_path, monkeypatch
):
    from mornye.core.connect import link_send_format

    env = pair_of
    server_id = _pair(env)
    copy = tmp_path / "copy.m4a"
    copy.write_bytes(b"smaller")
    asked: list[tuple[Path, str]] = []

    def send_copy(path: Path, fmt: str) -> Path:
        asked.append((path, fmt))
        return copy

    monkeypatch.setattr(link_send_format, "current", lambda: "aac")
    monkeypatch.setattr(link_send_format, "converts", lambda path, fmt: True)
    monkeypatch.setattr(link_send_format, "send_copy", send_copy)
    track = {
        "title": "Alpha",
        "artist": "Ann",
        "songId": subsonic._id("so-", str(env["song"])),
        "serverId": A_ID,
    }
    env["hub_a"].report_state(
        "a-win",
        {
            "track": track,
            "playing": True,
            "positionMs": 0,
            "queue": [track],
            "index": 0,
        },
    )
    env["hub_a"].transfer(peer_device_id(server_id))
    assert _until(lambda: _commands(env["events_b"], "b-win"))
    ((action, args),) = _commands(env["events_b"], "b-win")
    file_id = args["queue"][0]["fileId"]
    received = env["b"].dir / "received" / f"{file_id}.m4a"
    assert received.read_bytes() == b"smaller"
    assert asked == [(env["song"], "aac")]


def test_the_other_computer_can_hand_playback_back(pair_of):
    env = pair_of
    _pair(env)
    queue = [{"title": "Alpha", "artist": "Ann"}]
    env["hub_b"].report_state(
        "b-win",
        {
            "track": queue[0],
            "playing": True,
            "positionMs": 5_000,
            "queue": queue,
            "index": 0,
        },
    )
    env["hub_b"].transfer(phone_device_id(A_ID))
    assert _until(lambda: _commands(env["events_a"], "a-win"))
    ((action, args),) = _commands(env["events_a"], "a-win")
    assert action == "play_queue" and args["queue"][0]["title"] == "Alpha"
    assert env["hub_a"].active_id == "a-win"


def test_pairing_a_connected_computer_again_stays_connected(pair_of):
    _pair(pair_of)
    a, b = pair_of["a"], pair_of["b"]
    for _ in range(3):
        assert _until(lambda: a.status()[0]["state"] == "connected", CONNECT_S)
        pin = b.begin_pairing()["pairing"]["pin"]
        a.pair("127.0.0.1", b.port, pin, b.fingerprint)
    assert _until(lambda: a.status()[0]["state"] == "connected", CONNECT_S)


def test_unpaired_there_stops_trying(pair_of):
    env = pair_of
    server_id = _pair(env)
    env["b"].revoke(A_ID)
    assert _until(lambda: env["a"].status()[0]["state"] == "unauthorized")
    assert env["hub_a"].device(peer_device_id(server_id)) is None
    assert env["a"].remove(server_id) is True
    assert env["a"].status() == []


def test_connecting_without_a_pin_waits_for_a_click_there(pair_of):
    env = pair_of
    b = env["b"]
    env["a"].ask("127.0.0.1", b.port, b.fingerprint, "Computer B")
    assert _until(lambda: b.status()["requests"])
    ((waiting,),) = [env["a"].status()]
    assert waiting["state"] == "waiting"
    (asked,) = b.status()["requests"]
    # Both screens show the same code; both people have to agree.
    assert _until(lambda: env["a"].status()[0]["code"] == asked["code"])
    b.answer_request(asked["id"], True)
    assert _until(lambda: env["a"].status()[0]["state"] == "confirm")
    assert not (env["a"].dir / PEERS_FILE).exists()
    assert env["a"].agree(waiting["serverId"])
    server_id = b.store.server_id
    assert _until(
        lambda: env["hub_a"].device(peer_device_id(server_id)) is not None,
        timeout=CONNECT_S,
    )
    (paired,) = env["a"].status()
    assert paired["serverId"] == server_id and paired["state"] == "connected"


def test_agreeing_first_pairs_once_it_is_allowed_there(pair_of):
    env = pair_of
    b = env["b"]
    env["a"].ask("127.0.0.1", b.port, b.fingerprint, "Computer B")
    assert _until(lambda: env["a"].status()[0]["code"])
    assert env["a"].agree(env["a"].status()[0]["serverId"])
    assert env["a"].status()[0]["state"] == "waiting"
    b.answer_request(b.status()["requests"][0]["id"], True)
    assert _until(
        lambda: env["a"].status()[0]["state"] == "connected", timeout=CONNECT_S
    )


def test_a_wrong_pin_pairs_nothing(pair_of):
    env = pair_of
    b = env["b"]
    pin = b.begin_pairing()["pairing"]["pin"]
    wrong = "000000" if pin != "000000" else "111111"
    with pytest.raises(PeerError, match="Wrong PIN"):
        env["a"].pair("127.0.0.1", b.port, wrong, b.fingerprint)
    assert env["a"].status() == [] and b.store.devices() == []


def test_a_computer_without_the_new_pairing_is_not_paired_the_old_way(
    pair_of, monkeypatch
):
    env = pair_of
    b = env["b"]
    monkeypatch.setattr(link_server, "FEATURES", ("pair.request",))
    pin = b.begin_pairing()["pairing"]["pin"]
    with pytest.raises(PeerError, match="Update Mornye"):
        env["a"].pair("127.0.0.1", b.port, pin, b.fingerprint)
    env["a"].ask("127.0.0.1", b.port, b.fingerprint)
    assert _until(lambda: env["a"].status()[0]["state"] == "failed")
    assert "Update Mornye" in env["a"].status()[0]["message"]


def test_an_answer_that_does_not_prove_the_pin_is_not_kept(pair_of, monkeypatch):
    """Anyone can answer 200 with a key (as 5.6.0 does to the old way)."""
    env = pair_of
    b = env["b"]
    pin = b.begin_pairing()["pairing"]["pin"]
    finish = b.pairing.finish
    monkeypatch.setattr(
        b.pairing, "finish", lambda *args: (finish(*args)[0], "update_required")
    )
    with pytest.raises(PeerError, match="did not prove"):
        env["a"].pair("127.0.0.1", b.port, pin, b.fingerprint)
    assert env["a"].status() == []


def test_a_refusal_there_is_shown_and_can_be_dismissed(pair_of):
    env = pair_of
    b = env["b"]
    env["a"].ask("127.0.0.1", b.port, b.fingerprint, "Computer B")
    assert _until(lambda: b.status()["requests"])
    b.answer_request(b.status()["requests"][0]["id"], False)
    assert _until(lambda: env["a"].status()[0]["state"] == "refused")
    key = env["a"].status()[0]["serverId"]
    assert env["a"].remove(key) and env["a"].status() == []


def test_a_trusting_computer_lets_it_in_at_once(pair_of):
    env = pair_of
    b = env["b"]
    b.set_trust_network(True)
    env["a"].ask("127.0.0.1", b.port, b.fingerprint)
    # No code was compared: the person here decides.
    assert _until(lambda: env["a"].status()[0]["state"] == "confirm")
    (asking,) = env["a"].status()
    assert asking["code"] == "" and asking["agreed"] is False
    assert env["a"].agree(asking["serverId"])
    assert _until(
        lambda: env["a"].status()[0]["state"] == "connected", timeout=CONNECT_S
    )


@pytest.mark.parametrize("agree_first", [True, False])
def test_a_computer_stays_listed_while_its_request_becomes_a_pairing(
    pair_of, agree_first
):
    env = pair_of
    a, b = env["a"], env["b"]
    listed: list[bool] = []

    class WatchedLock:
        """Notes, each time the lock is let go, whether status() has an entry."""

        def __init__(self, lock):
            self._lock = lock

        def __enter__(self):
            return self._lock.__enter__()

        def __exit__(self, *exc):
            listed.append(bool(a._asking or a._peers))
            return self._lock.__exit__(*exc)

    a.ask("127.0.0.1", b.port, b.fingerprint, "Computer B")
    a._lock = WatchedLock(a._lock)
    assert _until(lambda: a.status()[0]["code"])
    key = a.status()[0]["serverId"]
    if agree_first:
        assert a.agree(key)
    b.answer_request(b.status()["requests"][0]["id"], True)
    if not agree_first:
        assert _until(lambda: a.status()[0]["state"] == "confirm")
        assert a.agree(key)
    # Connected, so that no link starts after the fixture has stopped them.
    assert _until(lambda: a.status()[0]["state"] == "connected", timeout=CONNECT_S)
    assert all(listed)


def test_what_plays_here_shows_on_the_other_computer(pair_of):
    env = pair_of
    _pair(env)
    track = {"title": "Alpha", "artist": "Ann"}
    env["hub_a"].report_state(
        "a-win",
        {
            "track": track,
            "playing": True,
            "positionMs": 3_000,
            "queue": [track],
            "index": 0,
        },
    )
    here_there = phone_device_id(A_ID)

    def shown() -> bool:
        device = env["hub_b"].device(here_there)
        return device is not None and device.state is not None and device.state.playing

    assert _until(shown)
    # Nothing played there: a page opened there now follows this computer.
    assert env["hub_b"].active_id == here_there

    def state_reported() -> bool:
        states = [p for fn, p in env["events_b"] if fn == "app_connect_state"]
        return bool(states and states[-1]["deviceId"] == here_there)

    assert _until(state_reported)
    states = [p for fn, p in env["events_b"] if fn == "app_connect_state"]
    assert states and states[-1]["deviceId"] == here_there
    # And it can be paused from there.
    env["hub_b"].command("pause", target=here_there)
    assert _until(lambda: ("pause", {}) in _commands(env["events_a"], "a-win"))


def test_the_computer_it_moved_to_keeps_its_own_controls(pair_of):
    """A hands playback to B; B pauses, skips, turns it down on its own, and
    stays the one that plays (A shows each change), as in Spotify Connect —
    even though A's window last said it was playing."""
    env = pair_of
    server_id = _pair(env)
    track = {"title": "Alpha", "artist": "Ann"}
    playing = {
        "track": track,
        "playing": True,
        "positionMs": 3_000,
        "queue": [track],
        "index": 0,
    }
    env["hub_a"].report_state("a-win", playing)
    env["hub_a"].transfer(peer_device_id(server_id))
    assert _until(lambda: _commands(env["events_b"], "b-win"))
    env["hub_b"].report_state("b-win", playing)
    there = peer_device_id(server_id)

    def a_sees(**want) -> bool:
        device = env["hub_a"].device(there)
        state = device.state if device is not None else None
        return state is not None and all(
            getattr(state, k) == v for k, v in want.items()
        )

    assert _until(lambda: a_sees(playing=True))
    # Paused on B itself: A never sends "playing" back over it.
    env["hub_b"].report_state("b-win", {**playing, "playing": False})
    assert _until(lambda: a_sees(playing=False))
    env["a"].connection(server_id)._report(force=True)  # A's heartbeat
    time.sleep(0.5)
    assert env["hub_b"].active_id == "b-win"
    here_there = env["hub_b"].device(phone_device_id(A_ID))
    assert here_there.state is None or not here_there.state.playing
    # Turned down on B: A shows it, and A still controls B.
    env["hub_b"].report_state("b-win", {**playing, "volume": 0.3})
    assert _until(lambda: a_sees(playing=True, volume=0.3))
    assert env["hub_a"].active_id == there


# ── a paired computer found again at a new address ──


def _closed_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def _moved_away(env, monkeypatch, found) -> tuple[str, list]:
    """Pairs, then the other computer "moves": the address saved here no
    longer answers, and mDNS gives ``found(fingerprint)`` for its id."""
    server_id = _pair(env)
    peers = env["a"]
    peers.stop()
    peer = peers._peers[server_id]
    peer.port = _closed_port()
    looked: list = []

    def find(sid, fingerprint, timeout_s=0.0):
        looked.append((sid, fingerprint))
        return found(fingerprint) if sid == server_id else []

    monkeypatch.setattr(link_peers, "find_peer", find)
    peers.start()
    return server_id, looked


def test_a_computer_with_a_new_address_is_found_by_its_id(pair_of, monkeypatch):
    env = pair_of
    b = env["b"]
    gone = _closed_port()
    server_id, looked = _moved_away(
        env,
        monkeypatch,
        # Each address it announces is tried: the first no longer answers.
        lambda fp: (
            [("127.0.0.1", gone), ("127.0.0.1", b.port)] if fp == b.fingerprint else []
        ),
    )
    assert _until(lambda: env["a"].status()[0]["state"] == "connected", 30.0)
    assert looked and looked[0] == (server_id, b.fingerprint)
    (status,) = env["a"].status()
    assert status["address"] == f"127.0.0.1:{b.port}"
    (saved,) = json.loads((env["a"].dir / PEERS_FILE).read_text())
    assert (saved["host"], saved["port"]) == ("127.0.0.1", b.port)
    assert env["hub_a"].device(peer_device_id(server_id)) is not None


def test_another_certificate_at_the_new_address_is_ignored(
    pair_of, monkeypatch, tmp_path
):
    env = pair_of
    impostor = LinkServer(
        tmp_path / "c", bind="127.0.0.1", advertise=False, pair_interval_s=0
    )
    assert impostor.start()["running"]
    try:
        # Announced under its id, but with another certificate.
        server_id, looked = _moved_away(
            env, monkeypatch, lambda fp: [("127.0.0.1", impostor.port)]
        )
        assert _until(lambda: looked)
        time.sleep(0.5)
        (status,) = env["a"].status()
        assert status["state"] != "connected"
        assert status["address"] != f"127.0.0.1:{impostor.port}"
        (saved,) = json.loads((env["a"].dir / PEERS_FILE).read_text())
        assert saved["port"] != impostor.port
    finally:
        env["a"].stop()
        impostor.stop()


def test_it_is_looked_for_at_most_every_so_often(pair_of, monkeypatch):
    env = pair_of
    monkeypatch.setattr(link_peers, "RETRY_MIN_S", 0.05)
    monkeypatch.setattr(link_peers, "RETRY_MAX_S", 0.05)
    _, looked = _moved_away(env, monkeypatch, lambda fp: [])
    assert _until(lambda: looked)
    time.sleep(0.6)  # Many tries meanwhile, one look.
    assert len(looked) == 1


def test_find_peer_keeps_every_address_of_the_right_certificate(monkeypatch):
    entry = {
        "serverId": "srv-b",
        "host": "10.0.0.5",
        "addresses": ["10.0.0.5", "192.168.1.5"],
        "port": 47711,
        "fingerprint": "AB" * 32,
    }
    monkeypatch.setattr(
        link_peers, "_browse", lambda timeout_s, exclude="", want="": {"srv-b": entry}
    )
    assert link_peers.find_peer("srv-b", "ab" * 32) == [
        ("10.0.0.5", 47711),
        ("192.168.1.5", 47711),
    ]
    assert link_peers.find_peer("srv-b", "cd" * 32) == []
    assert link_peers.find_peer("srv-x", "ab" * 32) == []


# ── this computer announced again on a new network ──


class _Announced:
    def __init__(self, addresses):
        self.addresses = addresses

    def parsed_addresses(self):
        return list(self.addresses)


class _Zeroconf:
    def unregister_service(self, info):
        pass

    def close(self):
        pass


def test_a_new_lan_address_is_announced_again(tmp_path, monkeypatch):
    server = LinkServer(
        tmp_path / "s", bind="127.0.0.1", advertise=False, pair_interval_s=0
    )
    assert server.start()["running"]
    addresses = ["192.168.1.20"]
    announced: list[list[str]] = []

    def advertise():
        announced.append(list(addresses))
        server._zeroconf = (_Zeroconf(), _Announced(addresses))

    monkeypatch.setattr(link_server, "NETWORK_CHECK_S", 0.05)
    monkeypatch.setattr(link_server, "lan_addresses", lambda: list(addresses))
    monkeypatch.setattr(server, "_advertise", advertise)
    server._zeroconf = (_Zeroconf(), _Announced(["192.168.1.20"]))
    stop = threading.Event()
    watch = threading.Thread(target=server._watch_network, args=(stop,))
    watch.start()
    try:
        time.sleep(0.3)
        assert announced == []  # Same network: nothing to do.
        addresses[:] = ["10.0.0.7"]
        assert _until(lambda: announced == [["10.0.0.7"]], 5.0)
        addresses[:] = []  # Offline for a moment: the last one stays.
        time.sleep(0.3)
        assert announced == [["10.0.0.7"]]
    finally:
        stop.set()
        watch.join(5)
        server.stop()


def test_a_song_of_the_other_computer_brings_its_details(pair_of, monkeypatch):
    env = pair_of
    server_id = _pair(env)
    song = env["song"]
    index = subsonic.build_index(
        [
            (
                str(song),
                1_000_000,
                {"title": "Alpha", "artist": "Ann", "album": "One", "duration_s": 10},
            )
        ]
    )
    monkeypatch.setattr(subsonic, "index", lambda: index)
    monkeypatch.setattr("mornye.webapi.subsonic._cover_bytes", lambda path, size: b"J")
    song.with_suffix(".lrc").write_text(
        "[00:01.00]<00:01.00>Caffè <00:01.50>nero<00:02.00>\n"
        "[00:05.00]v2:<00:05.00>Hel<00:05.50> <00:07.00>lo<00:08.00>\n"
        "[01:05.25]plain\n",
        encoding="utf-8",
    )
    link = env["a"].connection(server_id)
    info = link.song_info(next(iter(index.songs)))
    assert (info["title"], info["artist"], info["album"]) == ("Alpha", "Ann", "One")
    assert info["quality"] == "FLAC 800 kbps"
    assert info["cover"] == "data:image/jpeg;base64,Sg=="
    assert info["lyrics"].splitlines() == [
        "[00:01.000]<00:01.000>Caffè <00:01.500>nero<00:02.000>",
        "[00:05.000]v2:<00:05.000>Hel <00:05.500><00:07.000>lo<00:08.000>",
        "[01:05.250]plain",
    ]
    assert info["info"] == {"format": "flac", "bitrate": 800_000}
    with pytest.raises(CommandError):
        link.song_info("so-unknown")

    # A cover that cannot be read there does not take the rest with it.
    def no_answer(*args):
        raise httpx.ReadTimeout("slow disk")

    monkeypatch.setattr(link_peers.base64, "b64encode", no_answer)
    info = link.song_info(next(iter(index.songs)))
    assert info["cover"] == "" and info["album"] == "One" and info["lyrics"]
