"""Transfers over Mornye Link against the real server, with a phone that
uploads only when asked (``files.request``), as the app does
(link_phone_library_sync.dart, link_phone_sender.dart)."""

from __future__ import annotations

import errno
import json
import os
import queue
import ssl
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from mornye.core import subsonic
from mornye.core.connect import link_transfers
from mornye.core.connect.hub import get_connect_hub, reset_connect_hubs
from mornye.core.connect.resolver import Catalog
from mornye.link_server import LinkServer

from tests.link_phone import pair_with_pin

TID = "ab" * 16


def fid(n: int) -> str:
    return f"{n:032x}"


def offered(n: int, title: str = "", suffix: str = "webm", **extra) -> dict:
    return {
        "fileId": fid(n),
        "suffix": suffix,
        "title": title or f"Song {n}",
        "artist": "Ann",
        "size": len(audio(n)),
        **extra,
    }


def audio(n: int) -> bytes:
    return f"audio-{n}-".encode() * 20


def until(check, timeout: float = 5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = check()
        if value:
            return value
        time.sleep(0.01)
    raise AssertionError("timed out")


@pytest.fixture()
def host(tmp_path: Path):
    reset_connect_hubs()
    server = LinkServer(
        tmp_path / "link", bind="127.0.0.1", advertise=False, pair_interval_s=0
    )
    assert server.start()["running"]
    library = Catalog(
        subsonic.build_index(
            [("/m/a.flac", 1, {"title": "Alpha", "artist": "Ann", "duration_s": 200})]
        ),
        server.store.server_id,
    )
    api = SimpleNamespace(
        download_dir=str(tmp_path / "music"),
        load_settings=lambda: {
            "use_artist_subfolders": False,
            "use_album_subfolders": False,
            "create_playlist_subfolders": False,
        },
    )
    server.connect._catalog = lambda: library
    server.connect.configure_transfers(lambda _owner: api)
    scans: list[int] = []
    server.connect.transfers.scan = lambda: scans.append(1)
    phones: list[Phone] = []

    def phone(**kwargs) -> Phone:
        phones.append(Phone(server, **kwargs))
        return phones[-1]

    yield SimpleNamespace(
        server=server,
        connect=server.connect,
        transfers=server.connect.transfers,
        phone=phone,
        music=tmp_path / "music",
        received=server.dir / "received",
        scans=scans,
    )
    for item in phones:
        item.close()
        # A kept-alive connection would hold the server's shutdown.
        item.http.close()
    server.connect.close()
    server.stop()
    reset_connect_hubs()


class Phone:
    """The app: answers ``files.request`` as told by ``answers``."""

    def __init__(self, server: LinkServer, device_id: str = "phone-1") -> None:
        self.server = server
        self.device_id = device_id
        self.base = f"https://127.0.0.1:{server.port}/mornye/v1"
        self.http = httpx.Client(verify=False, timeout=10)
        pin = server.begin_pairing()["pairing"]["pin"]
        info = self.http.get(f"{self.base}/info").json()
        key = pair_with_pin(
            lambda path, body: self.http.post(f"{self.base}/{path}", json=body),
            pin,
            info["serverId"],
            server.fingerprint,
            device_id,
        ).json()["apiKey"]
        self.bearer = {"Authorization": f"Bearer {key}"}
        self.frames: list[dict] = []
        self.files: dict[str, bytes] = {}
        #: name → "fail", "silent", or a callable(phone, name)
        self.answers: dict[str, object] = {}
        self.puts: queue.Queue = queue.Queue()
        self.ws = None
        self.features: list[str] = []
        self.connect()

    def connect(self) -> None:
        from websockets.sync.client import connect

        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        url = self.base.replace("https", "wss") + "/ws"
        # A handshake on loopback now and then never completes (about 1 in
        # 400 here, with or without the transfer code): tried once more.
        for attempt in (1, 2):
            try:
                self.ws = connect(
                    url, ssl=ctx, additional_headers=self.bearer, open_timeout=3
                )
                break
            except TimeoutError:
                if attempt == 2:
                    raise
        self.ws.send(
            json.dumps({"type": "hello", "deviceId": self.device_id, "name": "Pixel"})
        )
        welcome = json.loads(self.ws.recv(timeout=5))
        self.features = welcome["features"]
        threading.Thread(target=self._read, args=(self.ws,), daemon=True).start()
        until(lambda: get_connect_hub(None).device(f"phone:{self.device_id}"))

    def _read(self, ws) -> None:
        from websockets.exceptions import ConnectionClosed

        try:
            for text in ws:
                frame = json.loads(text)
                self.frames.append(frame)
                if frame["type"] == "files.request":
                    threading.Thread(
                        target=self._asked, args=(frame["name"],), daemon=True
                    ).start()
        except (ConnectionClosed, OSError):
            pass

    def _asked(self, name: str) -> None:
        answer = self.answers.get(name)
        if answer == "silent":
            return
        if answer == "fail":
            self.say({"type": "files.failed", "name": name, "reason": "unavailable"})
        elif callable(answer):
            answer(self, name)
        elif name in self.files:
            self.upload(name, self.files[name])

    def say(self, frame: dict) -> None:
        self.ws.send(json.dumps(frame))

    def upload(self, name: str, content, size: int | None = None) -> None:
        if size is None:
            size = len(content)
        self.say({"type": "files.sending", "name": name, "file": name, "size": size})
        try:
            self.puts.put(
                self.http.put(
                    f"{self.base}/files/{name}", headers=self.bearer, content=content
                )
            )
        except httpx.HTTPError as exc:
            self.puts.put(exc)

    def has(self, *numbers: int, suffix: str = "webm") -> None:
        for n in numbers:
            self.files[f"{fid(n)}.{suffix}"] = audio(n)

    def offer(self, songs: list[dict], tid: str = TID, wait: bool = True) -> dict:
        body = {"transferId": tid, "songs": songs, **({"wait": True} if wait else {})}
        response = self.http.post(
            f"{self.base}/transfers/offer", headers=self.bearer, json=body
        )
        assert response.status_code == 200, response.text
        return response.json()

    def requested(self) -> list[str]:
        return [f["name"] for f in list(self.frames) if f["type"] == "files.request"]

    def statuses(self, tid: str = TID) -> list[dict]:
        return [
            f
            for f in list(self.frames)
            if f["type"] == "transfers.status" and f["transferId"] == tid
        ]

    def ended(self, tid: str = TID, timeout: float = 5.0) -> dict:
        return until(
            lambda: next(
                (
                    s
                    for s in self.statuses(tid)
                    if s["state"] in ("done", "failed", "cancelled")
                ),
                None,
            ),
            timeout,
        )

    def close(self) -> None:
        if self.ws is not None:
            self.ws.close()

    def drop(self) -> None:
        self.close()
        until(lambda: self.device_id not in self.server.connect._connected())


def saved(host) -> dict[str, bytes]:
    if not host.music.exists():
        return {}
    return {p.name: p.read_bytes() for p in host.music.rglob("*") if p.is_file()}


def row(host, tid: str = TID) -> dict:
    return next(
        t for t in host.connect.transfer_status()["transfers"] if t["transferId"] == tid
    )


def test_offered_songs_are_asked_for_and_saved(host):
    phone = host.phone()
    assert "transfers.wait" in phone.features
    phone.has(1, 2, 3)
    assert phone.offer([offered(1), offered(2), offered(3)]) == {"accepted": 3}
    end = phone.ended()
    assert (end["state"], end["index"], end["failed"], end["skipped"]) == (
        "done",
        3,
        [],
        [],
    )
    asked = [f for f in phone.frames if f["type"] == "files.request"]
    assert [f["name"] for f in asked] == [f"{fid(n)}.webm" for n in (1, 2, 3)]
    assert all(f["keep"] is True for f in asked)
    assert saved(host) == {f"Song {n} - Ann.webm": audio(n) for n in (1, 2, 3)}
    assert not list(host.received.iterdir())
    until(lambda: any(f["type"] == "catalog.changed" for f in phone.frames))
    assert host.scans == [1]


def test_a_song_in_the_library_is_not_asked_for(host):
    phone = host.phone()
    phone.has(2)
    phone.offer([offered(1, "Alpha", durationMs=200_000), offered(2)])
    end = phone.ended()
    assert end["skipped"] == [0] and end["state"] == "done"
    assert phone.requested() == [f"{fid(2)}.webm"]


def test_files_failed_fails_that_song_and_goes_on(host):
    phone = host.phone()
    phone.has(2)
    phone.answers[f"{fid(1)}.webm"] = "fail"
    phone.offer([offered(1), offered(2)])
    end = phone.ended()
    assert end["state"] == "done" and end["failed"] == [0]
    assert list(saved(host)) == ["Song 2 - Ann.webm"]


def test_a_silent_phone_does_not_hold_the_worker(host):
    host.connect.files.silence_s = 0.2
    phone = host.phone()
    for n in range(1, 7):
        phone.answers[f"{fid(n)}.webm"] = "silent"
    phone.offer([offered(n) for n in range(1, 7)])
    end = phone.ended()
    assert (end["state"], end["reason"]) == ("failed", "timeout")
    assert end["failed"] == [0, 1, 2] and len(phone.requested()) == 3


def test_slow_but_steady_bytes_outlast_the_silence_limit(host):
    host.connect.files.silence_s = 0.6
    phone = host.phone()

    def slowly(phone, name):
        def chunks():
            data = audio(1)
            for start in range(0, len(data), len(data) // 6):
                time.sleep(0.25)
                yield data[start : start + len(data) // 6]

        phone.upload(name, chunks(), len(audio(1)))

    phone.answers[f"{fid(1)}.webm"] = slowly
    phone.offer([offered(1)])
    assert phone.ended()["failed"] == []
    assert saved(host) == {"Song 1 - Ann.webm": audio(1)}
    # Progress on the way, at most four times a second.
    moving = [s for s in phone.statuses() if s.get("received")]
    assert moving and len(moving) <= 8


def test_a_drop_waits_and_the_offer_sent_again_goes_on(host):
    phone = host.phone()
    phone.has(1)
    phone.answers[f"{fid(2)}.webm"] = "silent"
    songs = [offered(1), offered(2)]
    phone.offer(songs)
    until(lambda: len(phone.requested()) == 2)
    phone.drop()
    until(lambda: row(host).get("waiting"))
    assert row(host)["state"] in ("queued", "running")
    phone.frames.clear()
    phone.answers.clear()
    phone.has(2)
    phone.connect()
    assert phone.offer(songs) == {"accepted": 2}
    end = phone.ended()
    assert (end["state"], end["index"], end["failed"]) == ("done", 2, [])
    # The finished song is not asked for again.
    assert set(phone.requested()) == {f"{fid(2)}.webm"}
    assert len(saved(host)) == 2


def test_a_drop_without_wait_fails_as_before(host):
    phone = host.phone()
    phone.answers[f"{fid(1)}.webm"] = "silent"
    phone.offer([offered(1)], wait=False)
    until(lambda: phone.requested())
    phone.drop()
    until(lambda: row(host)["state"] == "failed")
    assert row(host)["reason"] == "disconnected"


def test_the_window_runs_out_and_a_later_offer_takes_it_up(host):
    host.transfers.window_s = 0.2
    phone = host.phone()
    phone.answers[f"{fid(1)}.webm"] = "silent"
    phone.offer([offered(1)])
    until(lambda: phone.requested())
    phone.drop()
    until(lambda: row(host)["state"] == "failed")
    assert row(host)["reason"] == "disconnected"
    phone.answers.clear()
    phone.has(1)
    phone.frames.clear()
    phone.connect()
    assert phone.requested() == []
    phone.offer([offered(1)])
    assert phone.ended()["state"] == "done"
    assert list(saved(host)) == ["Song 1 - Ann.webm"]


@pytest.mark.parametrize("by", ["phone", "computer"])
def test_cancel_from_either_side(host, by):
    phone = host.phone()
    phone.answers[f"{fid(1)}.webm"] = "silent"
    phone.offer([offered(1), offered(2)])
    until(lambda: phone.requested())
    if by == "phone":
        phone.say({"type": "transfers.cancel", "transferId": TID})
    else:
        host.connect.cancel_transfer(TID)
    assert phone.ended()["state"] == "cancelled"
    assert "retry" not in row(host)
    # The worker is free for the next one.
    phone.has(3)
    phone.offer([offered(3)], tid="cd" * 16)
    assert phone.ended("cd" * 16)["state"] == "done"
    assert phone.requested() == [f"{fid(1)}.webm", f"{fid(3)}.webm"]
    host.connect.clear_transfers()
    assert host.connect.transfer_status() == {"transfers": []}


def test_unpairing_during_an_upload_leaves_nothing(host):
    phone = host.phone()
    going = threading.Event()

    def stalls(phone, name):
        def chunks():
            yield audio(1)[:40]
            going.wait(5)
            yield audio(1)[40:]

        phone.upload(name, chunks(), len(audio(1)))

    phone.answers[f"{fid(1)}.webm"] = stalls
    phone.offer([offered(1)])
    until(lambda: list(host.received.glob(".arriving-*")))
    host.server.revoke("phone-1")
    going.set()
    until(lambda: not list(host.received.iterdir()))
    assert row(host)["state"] == "cancelled" and row(host)["reason"] == "unpaired"
    assert saved(host) == {}


def test_a_full_disk_on_upload_answers_507_and_stops(host, monkeypatch):
    real = os.fdopen

    class Full:
        def __init__(self, fd, mode):
            self.file = real(fd, mode)

        def write(self, _data):
            raise OSError(errno.ENOSPC, "No space left on device")

        def close(self):
            self.file.close()

    phone = host.phone()
    phone.has(1, 2)
    monkeypatch.setattr(
        os,
        "fdopen",
        lambda fd, mode="r", *a, **k: (
            Full(fd, mode) if mode == "wb" else real(fd, mode, *a, **k)
        ),
    )
    phone.offer([offered(1), offered(2)])
    end = phone.ended()
    put = phone.puts.get(timeout=5)
    assert put.status_code == 507 and put.json()["error"] == "no_space"
    assert (end["state"], end["reason"], end["failed"]) == ("failed", "no_space", [0])
    assert len(phone.requested()) == 1
    assert not list(host.received.iterdir()) and saved(host) == {}


def test_a_full_disk_on_save_stops_and_leaves_nothing_half_written(host, monkeypatch):
    real = link_transfers.shutil.copyfile

    def copyfile(source, target):
        if Path(target).name.startswith(".mornye-link-"):
            Path(target).write_bytes(b"ha")
            raise OSError(errno.ENOSPC, "No space left on device")
        return real(source, target)

    monkeypatch.setattr(link_transfers.shutil, "copyfile", copyfile)
    phone = host.phone()
    phone.has(1, 2)
    phone.offer([offered(1), offered(2)])
    end = phone.ended()
    assert (end["state"], end["reason"]) == ("failed", "no_space")
    assert phone.requested() == [f"{fid(1)}.webm"]
    assert not list(host.music.iterdir())


def test_two_different_songs_of_one_name_are_both_kept(host):
    phone = host.phone()
    phone.has(1, 2)
    phone.offer([offered(1, "Same"), offered(2, "Same")])
    assert phone.ended()["skipped"] == []
    assert saved(host) == {
        "Same - Ann.webm": audio(1),
        "Same - Ann (2).webm": audio(2),
    }
    # The very same file again is skipped, not numbered.
    phone.offer([offered(2, "Same")], tid="cd" * 16)
    assert phone.ended("cd" * 16)["skipped"] == [0]
    assert len(saved(host)) == 2


def test_hostile_and_windows_names_stay_inside_the_folder(host):
    phone = host.phone()
    titles = ["../../escape", "CON", "NUL.txt", "trailing.", "a\\..\\b"]
    phone.has(*range(1, 6))
    host.transfers.api_for(None).load_settings = lambda: {
        "filename_format": "{title}",
        "use_artist_subfolders": True,
        "use_album_subfolders": True,
    }
    phone.offer(
        [
            offered(n, title, artist="..", album="LPT1.")
            for n, title in enumerate(titles, 1)
        ]
    )
    assert phone.ended()["failed"] == []
    files = [p for p in host.music.rglob("*") if p.is_file()]
    assert len(files) == 5
    for path in files:
        parts = path.relative_to(host.music).parts
        assert ".." not in parts
        for part in parts:
            assert part.split(".")[0].upper() not in ("CON", "NUL", "LPT1")
            assert not part.startswith(".") and not part.endswith((".", " "))
    assert not list(host.music.parent.glob("escape*"))


def test_another_extension_than_offered_is_accepted(host):
    phone = host.phone()

    def as_m4a(phone, name):
        other = name.replace(".webm", ".mka")
        phone.say({"type": "files.sending", "name": name, "file": other, "size": 300})
        phone.http.put(
            f"{phone.base}/files/{other}", headers=phone.bearer, content=b"m" * 300
        )

    phone.answers[f"{fid(1)}.webm"] = as_m4a
    phone.offer([offered(1)])
    assert phone.ended()["failed"] == []
    assert saved(host) == {"Song 1 - Ann.mka": b"m" * 300}


def test_two_waiters_share_one_request(host):
    phone = host.phone()
    name = f"{fid(1)}.webm"
    held = threading.Event()

    def later(phone, name):
        held.wait(5)
        phone.upload(name, audio(1))

    phone.answers[name] = later
    got: list[Path] = []
    threads = [
        threading.Thread(
            target=lambda keep=keep: got.append(
                host.connect.files.fetch("phone-1", name, keep=keep)
            )
        )
        for keep in (False, True)
    ]
    for thread in threads:
        thread.start()
    until(
        lambda: host.connect.files._pending
        and host.connect.files._pending[("phone-1", name)].waiters == 2
    )
    held.set()
    for thread in threads:
        thread.join(5)
    assert got == [host.received / name] * 2
    assert phone.requested() == [name]


def test_send_queue_takes_the_id_connect_devices_gives(host):
    phone = host.phone()
    device = next(
        d for d in get_connect_hub(None).snapshot()["devices"] if d["kind"] == "phone"
    )
    assert device["id"] == "phone:phone-1"
    song = subsonic._id("so-", "/m/a.flac")
    assert host.connect.send_tracks_to_phone(device["id"], [song])["offered"] == 1
    offer = until(
        lambda: next((f for f in phone.frames if f["type"] == "transfers.offer"), None)
    )
    assert offer["songs"][0]["songId"] == f"l:{song}"


def _send(host, phone) -> str:
    out = host.connect.send_tracks_to_phone(
        "phone-1", [subsonic._id("so-", "/m/a.flac")]
    )
    return out["transferIds"][0]


def _status(phone, tid, **fields):
    phone.say({"type": "transfers.status", "transferId": tid, "total": 1, **fields})


def test_outgoing_progress_waiting_and_retry(host):
    host.transfers.window_s = 0.3
    phone = host.phone()
    tid = _send(host, phone)
    _status(phone, tid, state="running", index=0, received=5, size=10)
    until(lambda: row(host, tid)["received"] == 5)
    assert row(host, tid)["size"] == 10 and row(host, tid)["title"] == "Alpha"
    assert row(host, tid)["deviceName"] == "Pixel"
    phone.drop()
    until(lambda: row(host, tid).get("waiting"))
    until(lambda: row(host, tid)["state"] == "failed")
    assert row(host, tid)["retry"] == [0]
    phone.connect()
    phone.frames.clear()
    host.connect.retry_transfer(tid)
    again = until(
        lambda: next((f for f in phone.frames if f["type"] == "transfers.offer"), None)
    )
    assert again["transferId"] != tid
    until(
        lambda: any(
            f["type"] == "transfers.cancel" and f["transferId"] == tid
            for f in phone.frames
        )
    )
    assert [t["transferId"] for t in host.connect.transfer_status()["transfers"]] == [
        again["transferId"]
    ]


def test_outgoing_stop_reaches_a_phone_that_was_away(host):
    phone = host.phone()
    tid = _send(host, phone)
    phone.drop()
    until(lambda: row(host, tid).get("waiting"))
    host.connect.cancel_transfer(tid)
    assert row(host, tid)["state"] == "cancelled"
    # A late status does not bring it back.
    phone.frames.clear()
    phone.connect()
    until(lambda: any(f["type"] == "transfers.cancel" for f in phone.frames))
    _status(phone, tid, state="running", index=0)
    time.sleep(0.2)
    assert row(host, tid)["state"] == "cancelled"


def test_save_to_this_computer_from_the_phone_library(host):
    phone = host.phone()
    song = offered(1)
    phone.http.post(
        f"{phone.base}/phone/catalog",
        headers=phone.bearer,
        json={"version": "1", "offset": 0, "total": 1, "songs": [song]},
    )
    path = host.connect.phone_library_rows()[0]["path"]
    name = f"{fid(1)}.webm"
    phone.answers[name] = "fail"
    assert host.connect.save_phone_songs([path]) == {"saving": 1}
    failed = until(
        lambda: next(
            (
                t
                for t in host.connect.transfer_status()["transfers"]
                if t["state"] == "done"
            ),
            None,
        )
    )
    assert failed["failed"] == [0] and failed["retry"] == [0]
    phone.answers.clear()
    phone.has(1)
    host.connect.retry_transfer(failed["transferId"])
    until(lambda: saved(host))
    assert saved(host) == {"Song 1 - Ann.webm": audio(1)}
    assert all(f["keep"] for f in phone.frames if f["type"] == "files.request")


def test_playback_takes_the_smaller_copy_the_phone_sends(host):
    phone = host.phone()
    phone.http.post(
        f"{phone.base}/phone/catalog",
        headers=phone.bearer,
        json={
            "version": "1",
            "offset": 0,
            "total": 1,
            "songs": [offered(1, suffix="flac")],
        },
    )

    def copy(phone, name):
        other = name.replace(".flac", ".mp4")
        phone.say({"type": "files.sending", "name": name, "file": other, "size": 4})
        phone.http.put(
            f"{phone.base}/files/{other}", headers=phone.bearer, content=b"copy"
        )

    phone.answers[f"{fid(1)}.flac"] = copy
    path = host.connect.phone_library_rows()[0]["path"]
    assert host.connect.resolve_phone_song(path).name == f"{fid(1)}.mp4"


def test_the_received_folder_is_bounded_but_keeps_what_is_wanted(host):
    host.received.mkdir(parents=True)
    for age, n in enumerate((1, 2, 3), start=1):
        path = host.received / f"{fid(n)}.webm"
        path.write_bytes(b"x" * 100)
        os.utime(path, (1000 + age, 1000 + age))
    stale = host.received / ".upload-old"
    stale.write_bytes(b"x")
    os.utime(stale, (1, 1))
    (host.received / "notes.txt").write_bytes(b"x" * 1000)
    host.connect.files.hold(f"{fid(1)}.webm")
    host.connect.files.max_bytes = 150
    phone = host.phone()
    phone.upload(f"{fid(4)}.webm", b"y" * 100)
    assert phone.puts.get(timeout=5).status_code == 200
    until(lambda: not (host.received / f"{fid(3)}.webm").exists())
    # The oldest is in use and the newest just came: both stay.
    assert sorted(p.name for p in host.received.iterdir()) == [
        f"{fid(1)}.webm",
        f"{fid(4)}.webm",
        "notes.txt",
    ]


def test_the_desktop_window_has_transfers(tmp_path, monkeypatch):
    import mornye.link_server as module
    from mornye.api_mixins.link import LinkMixin

    server = LinkServer(tmp_path / "link", bind="127.0.0.1", advertise=False)
    monkeypatch.setattr(module, "get_link_server", lambda *_args: server)
    api = LinkMixin()
    assert server.connect.transfers is None
    api._link_autostart()
    until(lambda: server.connect.transfers is not None)
    assert server.connect.transfers.api_for(None) is api
    assert "transfers.wait" in server.info()["features"]
    server.connect.close()


def test_the_controls_are_admin_only_web_methods():
    from mornye import webapp

    for name in (
        "link_send_tracks",
        "link_save_phone_songs",
        "link_transfer_status",
        "link_transfer_cancel",
        "link_transfer_retry",
        "link_transfers_clear",
    ):
        assert name in webapp.ALLOWED_METHODS and name in webapp.LINK_ADMIN_METHODS


def test_a_song_to_keep_joining_a_play_is_asked_for_again(host):
    phone = host.phone()
    name = f"{fid(1)}.flac"
    held = threading.Event()

    def answer(phone, name):
        keep = [f.get("keep") for f in phone.frames if f["type"] == "files.request"]
        file = name if keep[-1] else name.replace(".flac", ".mp4")
        held.wait(5)
        phone.say({"type": "files.sending", "name": name, "file": file, "size": 4})
        phone.http.put(
            f"{phone.base}/files/{file}", headers=phone.bearer, content=b"data"
        )

    phone.answers[name] = answer
    got: dict[bool, Path] = {}

    def ask(keep: bool) -> None:
        got[keep] = host.connect.files.fetch("phone-1", name, keep=keep)

    play = threading.Thread(target=ask, args=(False,))
    play.start()
    until(lambda: phone.requested())
    copy = threading.Thread(target=ask, args=(True,))
    copy.start()
    until(lambda: host.connect.files._pending[("phone-1", name)].waiters == 2)
    held.set()
    play.join(5)
    copy.join(5)
    assert got == {
        False: host.received / f"{fid(1)}.mp4",
        True: host.received / name,
    }
    assert phone.requested() == [name, name]
