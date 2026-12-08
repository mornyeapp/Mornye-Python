"""Hand-offs that start before the song is whole, and the smaller format
songs can be sent in: a song a phone is still sending plays while it arrives
(webapi/link._receive_file → LinkConnect.growing_file → the media server),
and this computer can send a lossy copy (core/connect/link_send_format.py)."""

from __future__ import annotations

import http.client
import struct
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from mornye.core import media_server, playback
from mornye.core.connect import link_send_format
from mornye.core.connect.hub import reset_connect_hubs
from mornye.core.connect.link_bridge import ARRIVING_PREFIX, LinkConnect
from mornye.core.media_server import GrowingFile, MediaServer

FILE_ID = "ab" * 16
SONG = bytes(range(256)) * 1024  # 256 KiB


@pytest.fixture
def server():
    s = MediaServer(lambda p: True)
    yield s
    s.close()


def _get(url: str, headers: dict[str, str] | None = None):
    parts = url.split("/", 3)
    conn = http.client.HTTPConnection(parts[2], timeout=10)
    conn.request("GET", "/" + parts[3], headers=headers or {})
    return conn.getresponse()


def test_a_growing_file_is_served_at_its_announced_size(server, tmp_path):
    final = tmp_path / f"{FILE_ID}.flac"
    partial = tmp_path / (ARRIVING_PREFIX + final.name)
    partial.write_bytes(SONG[:1000])
    url = server.url_for(final, growing=GrowingFile(partial, len(SONG)))
    got: dict = {}

    def fetch() -> None:
        res = _get(url)
        got["length"] = res.getheader("Content-Length")
        got["body"] = res.read()

    reader = threading.Thread(target=fetch, daemon=True)
    reader.start()
    time.sleep(0.3)
    assert reader.is_alive()  # waiting for the rest
    with partial.open("ab") as out:
        out.write(SONG[1000:])
    partial.replace(final)  # whole: renamed as the receiver does
    reader.join(10)
    assert got == {"length": str(len(SONG)), "body": SONG}
    # Once whole it is an ordinary file.
    res = _get(url, {"Range": "bytes=10-19"})
    assert (res.status, res.read()) == (206, SONG[10:20])


def test_a_range_past_what_arrived_waits_for_it(server, tmp_path):
    final = tmp_path / f"{FILE_ID}.flac"
    partial = tmp_path / (ARRIVING_PREFIX + final.name)
    partial.write_bytes(SONG[:100])
    url = server.url_for(final, growing=GrowingFile(partial, len(SONG)))
    got: dict = {}

    def fetch() -> None:
        res = _get(url, {"Range": "bytes=200000-200009"})
        got["status"], got["range"] = res.status, res.getheader("Content-Range")
        got["body"] = res.read()

    reader = threading.Thread(target=fetch, daemon=True)
    reader.start()
    time.sleep(0.2)
    with partial.open("ab") as out:
        out.write(SONG[100:])
    reader.join(10)
    assert got == {
        "status": 206,
        "range": f"bytes 200000-200009/{len(SONG)}",
        "body": SONG[200000:200010],
    }


def test_a_stalled_upload_ends_the_answer_short(server, tmp_path):
    final = tmp_path / f"{FILE_ID}.flac"
    partial = tmp_path / (ARRIVING_PREFIX + final.name)
    partial.write_bytes(SONG[:500])
    url = server.url_for(final, growing=GrowingFile(partial, len(SONG), 0.3))
    res = _get(url)
    with pytest.raises(http.client.IncompleteRead) as caught:
        res.read()
    assert caught.value.partial == SONG[:500]
    # A failed upload (its file removed) is not served at all.
    partial.unlink()
    assert _get(url).status == 404


@pytest.fixture
def bridge(tmp_path):
    reset_connect_hubs()
    b = LinkConnect(
        lambda device, message: None,
        lambda: [],
        received_dir=lambda: tmp_path / "received",
        catalog=lambda: None,
    )
    yield b
    b.close()
    reset_connect_hubs()


def test_a_song_announced_as_arriving_is_a_growing_file(bridge, tmp_path):
    name = f"{FILE_ID}.flac"
    received = tmp_path / "received"
    final = received / name
    bridge._expect_arrivals([{"name": name, "size": len(SONG)}])
    # Nothing is here yet: it waits until whole, as before.
    assert bridge.growing_file(str(final)) is None
    partial = bridge.incoming_path(name)
    assert partial == received / (ARRIVING_PREFIX + name)
    received.mkdir(parents=True)
    partial.write_bytes(SONG[:10])
    growing = bridge.growing_file(str(final))
    assert (growing.path, growing.size) == (partial, len(SONG))
    assert bridge.growing_file("/m/a.flac") is None
    # A failed upload stops anyone waiting for it.
    bridge.upload_aborted(name)
    assert bridge.growing_file(str(final)) is None
    assert bridge.arriving_files() == {}
    bridge.wait_for_arrival(str(final))  # returns at once


def test_the_receiver_writes_where_the_song_can_be_read_while_it_grows(tmp_path):
    import os

    from mornye.webapi.link import _open_incoming

    path = tmp_path / (ARRIVING_PREFIX + f"{FILE_ID}.flac")
    fd, where = _open_incoming(path)
    assert where == str(path) and fd >= 0
    # A second upload of the same song while the first writes goes elsewhere.
    assert _open_incoming(path) == (-1, "")
    os.close(fd)
    # One left behind by a crash is replaced.
    old = time.time() - 3600
    os.utime(path, (old, old))
    fd, where = _open_incoming(path)
    assert where == str(path)
    os.close(fd)


def _mp4(*boxes: bytes) -> bytes:
    return b"".join(struct.pack(">I", 8 + len(b[4:])) + b for b in boxes)


def test_which_formats_start_before_they_are_whole(tmp_path):
    for suffix in (".flac", ".mp3", ".ogg", ".opus", ".wav"):
        assert playback.streams_while_arriving(tmp_path / f".arriving-x{suffix}")
    assert not playback.streams_while_arriving(tmp_path / ".arriving-x.wv")
    late = tmp_path / ".arriving-late.m4a"
    late.write_bytes(_mp4(b"ftypM4A ", b"mdat" + b"\0" * 64, b"moov"))
    assert not playback.streams_while_arriving(late)
    assert not playback._mp4_moov_first(late)
    early = tmp_path / ".arriving-early.m4a"
    early.write_bytes(_mp4(b"ftypM4A ", b"moov" + b"\0" * 16, b"mdat"))
    assert playback._mp4_moov_first(early)


def test_prepare_playback_streams_an_arriving_song_on_the_window_engine(
    tmp_path, monkeypatch
):
    from mornye.app import MornyeAPI

    final = tmp_path / f"{FILE_ID}.flac"
    partial = tmp_path / (ARRIVING_PREFIX + final.name)
    partial.write_bytes(b"fLaC" + b"\0" * 100)
    growing = GrowingFile(partial, 12345)
    waited: list[str] = []
    phone = SimpleNamespace(
        growing_file=lambda p: growing if p == str(final) else None,
        wait_for_arrival=waited.append,
        phone_library=SimpleNamespace(source=lambda p: None),
    )
    api = MornyeAPI()
    monkeypatch.setattr(api, "_phone_link_connect", lambda: phone)
    monkeypatch.setattr(api, "_is_approved_path", lambda p: True)
    served = MediaServer(lambda p: True)
    monkeypatch.setattr(media_server, "_server", served)
    try:
        # libmpv is the engine in the settings: this one plays on the window's.
        res = api.prepare_playback(str(final), True, True, True)
        assert res["status"] == "ok"
        assert (res["engine"], res["mode"], res["path"]) == (
            "browser",
            "original",
            str(final),
        )
        assert res["info"]["size_bytes"] == 12345
        assert served._growing[final.resolve()] is growing
        assert res["url"].startswith(f"http://127.0.0.1:{served.port}/")
        assert waited == []
        # A cast receiver reads the file itself: it waits until whole.
        api.prepare_playback(str(final), True, True)
        assert waited == [str(final)]
    finally:
        served.close()


# ── sending a smaller copy ──


def test_send_format_is_off_unless_chosen(tmp_path, monkeypatch):
    from mornye.core import link

    store = link.LinkStore(tmp_path)
    assert store.send_format == ""
    store.set_send_format("aac")
    assert link.LinkStore(tmp_path).send_format == "aac"
    assert link_send_format.normalize("AAC") == "aac"
    assert link_send_format.normalize("wma") == ""
    monkeypatch.setattr(link_send_format.shutil, "which", lambda _n: "/bin/ffmpeg")
    assert link_send_format.converts(Path("/m/a.flac"), "aac")
    assert not link_send_format.converts(Path("/m/a.flac"), "")
    assert not link_send_format.converts(Path("/m/a.mp3"), "aac")
    monkeypatch.setattr(link_send_format.shutil, "which", lambda _n: None)
    assert not link_send_format.converts(Path("/m/a.flac"), "aac")


def test_a_phone_is_offered_and_sent_the_smaller_copy(tmp_path, monkeypatch):
    from mornye.core.connect.link_transfers import LinkTransfers

    song_file = tmp_path / "a.flac"
    song_file.write_bytes(b"fLaC" * 100)
    copy = tmp_path / "copy.m4a"
    copy.write_bytes(b"m4a")
    song = SimpleNamespace(
        id="s1",
        path=str(song_file),
        suffix="flac",
        title="Alpha",
        artist="Ann",
        album="",
        album_artists=[],
        track=0,
        disc=0,
        year=0,
        genre="",
        genre_tag="",
        duration=0,
        isrc="",
    )
    catalog = SimpleNamespace(
        index=SimpleNamespace(songs={"s1": song}), song_for_path=lambda p: None
    )
    frames: list = []
    transfers = LinkTransfers(
        lambda device, message: frames.append(message),
        lambda: ["p1"],
        lambda: tmp_path / "received",
        lambda: None,
        lambda owner: None,
        lambda: catalog,
        lambda: None,
    )
    monkeypatch.setattr(link_send_format, "current", lambda: "aac")
    monkeypatch.setattr(link_send_format, "converts", lambda path, fmt: True)
    monkeypatch.setattr(link_send_format, "send_copy", lambda path, fmt: copy)
    try:
        transfers.send_to_phone("p1", ["l:s1"])
        (offered,) = frames[-1]["songs"]
        assert offered["suffix"] == "m4a" and "size" not in offered
        assert transfers.download_copy("l:s1") == copy
        # Lossless again: offered and downloaded as stored.
        monkeypatch.setattr(link_send_format, "current", lambda: "")
        monkeypatch.setattr(link_send_format, "converts", lambda path, fmt: False)
        transfers.send_to_phone("p1", ["l:s1"])
        (offered,) = frames[-1]["songs"]
        assert offered["suffix"] == "flac" and offered["size"] == 400
        assert transfers.download_copy("l:s1") is None
    finally:
        transfers.close()
