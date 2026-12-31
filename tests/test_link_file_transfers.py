"""Transfers over Mornye Link against the real server, with a phone that
uploads only when asked (``files.request``), as the app does
(link_phone_library_sync.dart, link_phone_sender.dart)."""

from __future__ import annotations

import contextlib
import errno
import json
import os
import queue
import ssl
import threading
import time
import warnings
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from mornye.core import subsonic
from mornye.core.connect import link_transfers
from mornye.core.connect.hub import get_connect_hub, reset_connect_hubs
from mornye.core.connect.model import CommandError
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
        #: As the app: a name asked for is ignored until it was answered
        #: whole, ``linger`` being the way back of the PUT's answer.
        self._requested: set[str] = set()
        self._lock = threading.Lock()
        self.linger = 0.0
        self.ws = None
        self.features: list[str] = []
        self.connect()

    def connect(self) -> None:
        from websockets.sync.client import connect

        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        url = self.base.replace("https", "wss") + "/ws"
        self._requested = set()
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
                warnings.warn(
                    "a Link websocket handshake timed out; trying again",
                    stacklevel=2,
                )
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
        from websockets.exceptions import ConnectionClosed

        with self._lock:
            requested = self._requested
            if name in requested:
                return
            requested.add(name)
        # Dropped, or closed at the end of the test, meanwhile.
        with contextlib.suppress(ConnectionClosed, httpx.HTTPError):
            self._answer(name)
        # A silent phone is still on it.
        if self.answers.get(name) != "silent":
            time.sleep(self.linger)
            requested.discard(name)

    def _answer(self, name: str) -> None:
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
    host.connect.files.preparing_limit_s = 0.2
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
    host.connect.files.resend_s = 0.1
    host.connect.files.preparing_limit_s = 3
    phone = host.phone()
    # The phone still has the name while the second request arrives.
    phone.linger = 0.4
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
    assert len(phone.requested()) > 1 and set(phone.requested()) == {name}


# -- found in review -----------------------------------------------------


def _sending(phone, name: str, size: int = 9) -> None:
    phone.say({"type": "files.sending", "name": name, "file": name, "size": size})


def _file(host, n: int, suffix: str = "webm") -> Path:
    host.received.mkdir(parents=True, exist_ok=True)
    path = host.received / f"{fid(n)}.{suffix}"
    path.write_bytes(audio(n))
    return path


def test_closing_ends_a_wait_on_a_silent_phone(host, monkeypatch):
    import mornye.link_server as module

    phone = host.phone()
    phone.answers[f"{fid(1)}.webm"] = "silent"
    phone.offer([offered(1), offered(2)])
    until(lambda: phone.requested())
    monkeypatch.setattr(module, "_SERVER", host.server)
    started = time.monotonic()
    module.close_link_transfers()
    for thread in host.transfers._executor._threads:
        thread.join(2)
        assert not thread.is_alive()
    assert time.monotonic() - started < 2


def test_closing_lets_a_song_being_saved_finish(host, monkeypatch):
    real = link_transfers.shutil.copyfile
    saving = threading.Event()

    def slow(source, target):
        if Path(target).name.startswith(".mornye-link-"):
            saving.set()
            time.sleep(0.5)
        return real(source, target)

    monkeypatch.setattr(link_transfers.shutil, "copyfile", slow)
    phone = host.phone()
    phone.has(1, 2)
    phone.offer([offered(1), offered(2)])
    assert saving.wait(5)
    host.connect.close()
    # On return the song is whole, with nothing half written beside it.
    assert saved(host) == {"Song 1 - Ann.webm": audio(1)}


def test_every_exit_closes_the_link_transfers():
    import inspect

    from mornye import app, webapp

    for code in (app.run_gui, app.MornyeAPI.Quit):
        assert "close_link_transfers()" in inspect.getsource(code)
    assert "link_server.connect.close" in inspect.getsource(webapp.create_app)


def test_songs_of_a_hand_off_outlast_pruning_and_saving(host):
    names = [_file(host, n).name for n in range(1, 101)]
    phone = host.phone()
    get_connect_hub(None).register("window-1", "Mac", "window")
    queue_refs = [
        {"title": f"Song {n}", "artist": "Ann", "fileId": fid(n)} for n in range(1, 101)
    ]
    host.connect.op(
        "handoff/play", "POST", {"queue": queue_refs, "target": "window-1"}, "phone-1"
    )
    host.connect.files.max_bytes = 0
    host.connect.prune_received("")
    assert sorted(p.name for p in host.received.iterdir()) == names
    phone.offer([offered(n) for n in (1, 70)])
    assert phone.ended()["state"] == "done" and len(saved(host)) == 2
    assert sorted(p.name for p in host.received.iterdir()) == names


def test_queued_and_resumed_songs_are_wanted(host):
    from mornye.core import db

    page, state, gone = (_file(host, n) for n in (1, 2, 3))
    hub = get_connect_hub("ann")
    hub.register("window-1", "Mac", "window")
    hub.report_state(
        "window-1", {"playing": False, "queue": [], "index": -1}, {"paths": [str(page)]}
    )
    db.set_meta("resume:ann", db.dumps({"path": str(state)}))
    try:
        host.connect.files.max_bytes = 0
        host.connect.prune_received("")
        assert page.exists() and state.exists() and not gone.exists()
    finally:
        db.set_meta("resume:ann", "")


def test_only_surely_the_same_recording_is_skipped(tmp_path, monkeypatch):
    import mutagen

    from mornye.core import tagger

    a, b = tmp_path / "a", tmp_path / "b"
    a.write_bytes(b"one")
    b.write_bytes(b"two")
    tags = {"TITLE": "Interlude", "ARTIST": "Ann", "ALBUM": "LP", "ISRC": "X"}
    found = {a: dict(tags), b: dict(tags)}
    lengths = {a: 30.0, b: 30.0}
    monkeypatch.setattr(
        tagger,
        "read_embedded_tags",
        lambda path, **_: SimpleNamespace(tags=found[path]),
    )
    monkeypatch.setattr(
        mutagen,
        "File",
        lambda path: SimpleNamespace(info=SimpleNamespace(length=lengths[path])),
    )
    same = link_transfers._same_song
    assert same(a, b)
    for key in ("TRACKNUMBER", "DISCNUMBER"):
        found[b] = {**tags, key: "2"}
        assert not same(a, b)
    found[b] = dict(tags)
    lengths[b] = 0.0
    assert not same(a, b)
    monkeypatch.setattr(mutagen, "File", lambda path: None)
    assert not same(a, b)


def test_a_copy_already_here_is_played_without_asking(host):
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
    path = host.connect.phone_library_rows()[0]["path"]
    copy = _file(host, 1, "mp4")
    assert host.connect.resolve_phone_song(path) == copy
    assert phone.requested() == []
    phone.drop()
    assert host.connect.resolve_phone_song(path) == copy


def test_the_player_cache_keeps_the_copys_extension(tmp_path, monkeypatch):
    from mornye.app import MornyeAPI

    copy = tmp_path / f"{fid(1)}.mp4"
    copy.write_bytes(b"copy")
    path = f"phone://link-phone-1/{fid(1)}.flac"
    phone = SimpleNamespace(
        growing_file=lambda p: None,
        wait_for_arrival=lambda p: None,
        phone_library=SimpleNamespace(source=lambda p: True),
        resolve_phone_song=lambda p: copy,
    )
    api = MornyeAPI()
    monkeypatch.setattr(api, "_phone_link_connect", lambda: phone)
    result = api.prepare_playback(path, False)
    assert result["status"] == "ok", result
    assert result["path"].endswith(f"{fid(1)}.mp4")


def test_other_uploads_keep_a_queued_request_alive(host):
    files = host.connect.files
    files.silence_s = 0.1
    files.preparing_limit_s = 0.6
    phone = host.phone()
    name = f"{fid(1)}.webm"

    def later(phone, name):
        # Longer than both limits, behind other uploads of this phone.
        for _ in range(12):
            time.sleep(0.1)
            host.connect.file_progress(f"{fid(9)}.webm", 1, device_id="phone-1")
        phone.upload(name, audio(1))

    phone.answers[name] = later
    phone.offer([offered(1)])
    assert phone.ended()["failed"] == []


@pytest.mark.parametrize("again", ["files.preparing", "files.sending"])
def test_a_phone_repeating_itself_does_not_hold_the_worker(host, again):
    host.connect.files.silence_s = 0.3
    phone = host.phone()
    stop = threading.Event()

    def chatter(phone, name):
        _sending(phone, name)
        while not stop.wait(0.05):
            if again == "files.sending":
                _sending(phone, name)
            else:
                phone.say({"type": again, "name": name})

    phone.answers[f"{fid(1)}.webm"] = chatter
    phone.offer([offered(1)])
    try:
        assert phone.ended()["failed"] == [0]
    finally:
        stop.set()


def test_a_stop_survives_a_drop_until_the_phone_confirms(host):
    phone = host.phone()
    tid = _send(host, phone)
    host.connect.cancel_transfer(tid)
    until(lambda: any(f["type"] == "transfers.cancel" for f in phone.frames))
    for _ in range(2):
        phone.drop()
        until(lambda: row(host, tid)["state"] == "cancelled")
        phone.frames.clear()
        phone.connect()
        until(lambda: any(f["type"] == "transfers.cancel" for f in phone.frames))
    _status(phone, tid, state="cancelled", index=0)
    until(lambda: not host.transfers.unsent_cancels)


def test_a_transfer_back_during_a_save_reads_running(host, monkeypatch):
    real = host.transfers._save_song
    saving, go = threading.Event(), threading.Event()

    def slow(*args):
        saving.set()
        go.wait(5)
        return real(*args)

    monkeypatch.setattr(host.transfers, "_save_song", slow)
    phone = host.phone()
    for n in (1, 2):
        _file(host, n)
    phone.offer([offered(1), offered(2)])
    assert saving.wait(5)
    phone.drop()
    until(lambda: row(host).get("waiting"))
    phone.connect()
    until(lambda: not row(host).get("waiting"))
    assert row(host)["state"] == "running"
    go.set()
    assert phone.ended()["state"] == "done"


def test_a_late_disconnect_changes_nothing(host):
    phone = host.phone()
    phone.answers[f"{fid(1)}.webm"] = "silent"
    phone.offer([offered(1)])
    until(lambda: phone.requested())
    host.transfers.disconnected("phone-1")
    time.sleep(0.2)
    assert not row(host).get("waiting") and row(host)["failed"] == []
    assert host.connect.files._pending


def test_two_offers_at_once_make_one_transfer(host, monkeypatch):
    both = threading.Barrier(2)
    started: list[object] = []
    monkeypatch.setattr(host.transfers, "device_name", lambda _d: str(both.wait(5)))
    monkeypatch.setattr(host.transfers, "_schedule", started.append)
    body = {"transferId": TID, "songs": [offered(1)]}
    threads = [
        threading.Thread(target=host.transfers.op, args=("POST", body, "phone-1"))
        for _ in range(2)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(5)
    assert len(started) == 1


def test_a_received_file_that_cannot_be_removed_is_still_saved(host, monkeypatch):
    real = Path.unlink

    def unlink(path, *args, **kwargs):
        if path == host.received / f"{fid(1)}.webm":
            raise PermissionError("in use")
        real(path, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", unlink)
    phone = host.phone()
    phone.has(1)
    phone.offer([offered(1)])
    assert phone.ended()["failed"] == []


def test_leftovers_of_a_crashed_save_are_removed(host):
    host.music.mkdir()
    left = host.music / f".mornye-link-{fid(7)}.part"
    other = host.music / ".mornye-link-mine.part"
    left.write_bytes(b"x")
    other.write_bytes(b"x")
    os.utime(left, (1, 1))
    os.utime(other, (1, 1))
    # Recent: another computer saving into the same folder on a NAS.
    busy = host.music / f".mornye-link-{fid(8)}.part"
    busy.write_bytes(b"x")
    phone = host.phone()
    phone.has(1)
    phone.offer([offered(1)])
    phone.ended()
    assert not left.exists() and other.exists() and busy.exists()


def test_one_bad_song_does_not_refuse_the_offer(host):
    from mornye.core.connect.link_file_requests import MAX_UPLOAD

    assert MAX_UPLOAD == 2 << 30
    phone = host.phone()
    phone.has(1, 4)
    songs = [
        offered(1),
        offered(2, size=MAX_UPLOAD + 1),
        {"fileId": "nope"},
        offered(4),
    ]
    assert phone.offer(songs) == {"accepted": 4}
    end = phone.ended()
    assert (end["state"], end["total"], end["failed"]) == ("done", 4, [1, 2])
    assert phone.requested() == [f"{fid(n)}.webm" for n in (1, 4)]
    assert len(saved(host)) == 2


def test_saving_from_the_library_says_what_it_leaves_out(host):
    phone = host.phone()
    songs = [offered(1), offered(2, size=3 << 30)]
    phone.http.post(
        f"{phone.base}/phone/catalog",
        headers=phone.bearer,
        json={"version": "1", "offset": 0, "total": 2, "songs": songs},
    )
    paths = [r["path"] for r in host.connect.phone_library_rows()]
    phone.has(1)
    assert host.connect.save_phone_songs(paths) == {"saving": 1, "left": 1}


def test_only_the_last_finished_transfers_are_kept(host, monkeypatch):
    # No phone is paired here: only the bookkeeping is looked at.
    monkeypatch.setattr(host.transfers, "may_receive", lambda _device: True)
    for n in range(250):
        tid = f"{n:032x}"
        host.transfers.receive("phone-1", [offered(1)])
        host.transfers.send("phone-1", {"type": "noop", "transferId": tid})
    for transfer in list(host.transfers.transfers.values()):
        host.transfers._finish(transfer, "done")
    assert len(host.connect.transfer_status()["transfers"]) == 200


def test_an_unasked_upload_does_not_replace_a_received_file(host):
    theirs = _file(host, 1)
    other = host.phone(device_id="phone-2")
    other.upload(theirs.name, b"other song")
    assert other.puts.get(timeout=5).status_code == 200
    assert theirs.read_bytes() == audio(1)
    assert not list(host.received.glob(".*"))


def _library(phone, *songs) -> None:
    body = {"version": "1", "offset": 0, "total": len(songs), "songs": list(songs)}
    response = phone.http.post(
        f"{phone.base}/phone/catalog", headers=phone.bearer, json=body
    )
    assert response.status_code == 200, response.text


def test_closing_ends_a_song_fetched_to_play(host):
    phone = host.phone()
    _library(phone, offered(1))
    phone.answers[f"{fid(1)}.webm"] = "silent"
    path = host.connect.phone_library_rows()[0]["path"]
    refused: list[str] = []

    def play() -> None:
        try:
            host.connect.resolve_phone_song(path)
        except CommandError as error:
            refused.append(error.code)

    thread = threading.Thread(target=play, daemon=True)
    thread.start()
    until(lambda: phone.requested())
    host.connect.close()
    thread.join(2)
    assert refused == ["cancelled"]
    # None starts after it either.
    play()
    assert refused == ["cancelled", "cancelled"]


def test_the_web_server_told_to_stop_ends_the_waits(monkeypatch):
    import signal

    import uvicorn

    import mornye.link_server as module
    from mornye import webapp

    closed = threading.Event()
    monkeypatch.setattr(module, "close_link_transfers", closed.set)
    server = webapp._web_server(uvicorn.Config(lambda *_: None))
    server.handle_exit(signal.SIGINT, None)
    assert closed.wait(2) and server.should_exit


def test_host_forbidden_ends_the_whole_transfer(host):
    phone = host.phone()

    def refused(phone, name):
        phone.say(
            {
                "type": "files.failed",
                "name": name,
                "reason": "host_forbidden",
                "permission": "transfers",
            }
        )

    phone.answers[f"{fid(1)}.webm"] = refused
    phone.offer([offered(1), offered(2)])
    end = phone.ended()
    assert (end["state"], end["reason"]) == ("failed", "host_forbidden")
    assert phone.requested() == [f"{fid(1)}.webm"]


def test_saving_and_playing_are_refused_before_asking_the_phone(host):
    phone = host.phone()
    _library(phone, offered(1))
    path = host.connect.phone_library_rows()[0]["path"]
    host.server.set_permissions("phone-1", {"transfers": False})
    for run in (
        lambda: host.connect.save_phone_songs([path]),
        lambda: host.connect.resolve_phone_song(path),
    ):
        with pytest.raises(CommandError, match="Copy songs") as error:
            run()
        assert error.value.code == "forbidden"
    assert phone.requested() == []


def test_what_is_in_use_being_unknown_fails_nothing(host, monkeypatch):
    from mornye.core import listening

    def broken():
        raise RuntimeError("database is locked")

    monkeypatch.setattr(listening, "resume_paths", broken)
    host.connect.files.max_bytes = 0
    old = _file(host, 9)
    phone = host.phone()
    phone.has(1)
    phone.offer([offered(1)])
    assert phone.ended()["failed"] == []
    assert phone.puts.get(timeout=5).status_code == 200
    assert list(saved(host)) == ["Song 1 - Ann.webm"]
    # Neither pruned nor removed after saving.
    assert old.exists() and (host.received / f"{fid(1)}.webm").exists()


def test_narrowing_during_an_upload_cuts_it_off(host):
    phone = host.phone()

    def body():
        yield b"x" * 1000
        until(lambda: list(host.received.glob(".arriving-*")))
        host.server.set_permissions("phone-1", {"transfers": False, "player": False})
        for _ in range(3):
            time.sleep(0.1)
            yield b"x" * 1000

    response = phone.http.put(
        f"{phone.base}/files/{fid(9)}.webm?for=transfers",
        headers=phone.bearer,
        content=body(),
    )
    assert response.status_code == 403 and response.json()["error"] == "forbidden"
    assert not list(host.received.iterdir())


def test_each_song_checks_the_permission_again(host, monkeypatch):
    # Narrowed just before the offer is taken: nothing stops it from outside.
    real = host.transfers.op

    def narrowed_first(*args):
        host.server.set_permissions("phone-1", {"transfers": False})
        return real(*args)

    monkeypatch.setattr(host.transfers, "op", narrowed_first)
    _file(host, 1)
    phone = host.phone()
    phone.offer([offered(1)])
    end = phone.ended()
    assert (end["state"], end["reason"]) == ("failed", "host_forbidden")
    assert saved(host) == {}


def test_a_web_server_that_cannot_start_exits_with_an_error(monkeypatch):
    from types import SimpleNamespace

    from mornye import webapp

    failed = SimpleNamespace(run=lambda: None, started=False)
    monkeypatch.setattr(webapp, "create_app", lambda **_kwargs: None)
    monkeypatch.setattr(webapp, "_web_server", lambda _config: failed)
    with pytest.raises(SystemExit) as stopped:
        webapp.run(port=0)
    assert stopped.value.code == 3
