"""Phone catalog, covers, on-demand audio and deletion confirmation."""

from __future__ import annotations

import base64
import threading

import pytest

from mornye.core.connect.link_phone_library import LinkPhoneLibrary
from mornye.core.connect.model import CommandError

PHONE = "phone-1"
FILE = "a" * 32
COVER = "b" * 32


@pytest.fixture
def phone_lib(tmp_path):
    connected = [PHONE]
    sent = []
    received = tmp_path / "received"
    received.mkdir()
    lib = LinkPhoneLibrary(
        tmp_path,
        lambda: received,
        lambda device, message: sent.append((device, message)),
        lambda: list(connected),
    )
    return lib, sent, received, connected


def song(**overrides):
    return {
        "fileId": FILE,
        "suffix": "flac",
        "title": "Phone song",
        "artist": "Artist",
        "coverId": COVER,
        "durationMs": 99_900,
        **overrides,
    }


def catalog(lib, version="v1", songs=None):
    return lib.op(
        "phone/catalog",
        "POST",
        {
            "version": version,
            "offset": 0,
            "total": len(songs or [song()]),
            "songs": songs or [song()],
        },
        PHONE,
    )


def test_catalog_is_paged_persistent_per_phone_and_cleans_field_limits(
    phone_lib, tmp_path
):
    lib, _sent, _received, _connected = phone_lib
    rows = [
        song(title="T" * 700, artist="A" * 700, size=10**14),
        {**song(), "fileId": "c" * 32, "title": "Second"},
    ]
    lib.op(
        "phone/catalog",
        "POST",
        {"version": "v1", "offset": 0, "total": 2, "songs": rows[:1]},
        PHONE,
    )
    assert lib.op("phone/catalog", "GET", {}, PHONE) == {"version": None}
    lib.op(
        "phone/catalog",
        "POST",
        {"version": "v1", "offset": 1, "total": 2, "songs": rows[1:]},
        PHONE,
    )
    assert lib.op("phone/catalog", "GET", {}, PHONE) == {"version": "v1"}
    found = lib.rows()
    assert found[0]["title"] == "T" * 500
    assert found[0]["artist"] == "A" * 500
    assert found[0]["size"] == 10**12
    reloaded = LinkPhoneLibrary(
        tmp_path, lambda: tmp_path / "received", lambda *_: None, lambda: [PHONE]
    )
    assert len(reloaded.rows()) == 2
    with pytest.raises(CommandError):
        lib.op(
            "phone/catalog",
            "POST",
            {"version": "v1", "offset": 1, "total": 2, "songs": [song()]},
            PHONE,
        )


def test_cover_upload_and_lookup(phone_lib):
    lib, _sent, _received, _connected = phone_lib
    catalog(lib)
    raw = b"cover bytes"
    lib.op(
        "phone/covers",
        "POST",
        {
            "covers": [
                {"id": COVER, "ext": "jpg", "data": base64.b64encode(raw).decode()}
            ]
        },
        PHONE,
    )
    path = lib.cover_path(lib.rows()[0]["path"])
    assert path is not None and path.read_bytes() == raw
    assert lib.op("phone/covers", "GET", {}, PHONE) == {"ids": [COVER]}


def test_catalog_cover_url_is_cached_and_private_hosts_are_rejected(
    phone_lib, monkeypatch
):
    import httpx
    import socket

    lib, _sent, _received, _connected = phone_lib
    catalog(lib, songs=[song(coverId="", coverUrl="https://covers.example/art.jpg")])
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda *a, **k: [(None, None, None, None, ("93.184.216.34", 443))],
    )
    requested = []

    class Response:
        is_success = True
        headers = {"content-type": "image/jpeg"}

        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

        def iter_bytes(self):
            return iter([b"\xff\xd8\xffimage"])

    class Client:
        def __init__(self, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

        def stream(self, method, url):
            requested.append((method, url))
            return Response()

    monkeypatch.setattr(httpx, "Client", Client)
    path = lib.cover_path(lib.rows()[0]["path"])
    assert path is not None and path.read_bytes() == b"\xff\xd8\xffimage"
    assert lib.cover_path(lib.rows()[0]["path"]) == path
    assert len(requested) == 1
    assert (
        lib._download_catalog_cover(
            "link-phone-0000000000000000", FILE, "http://127.0.0.1/x"
        )
        is None
    )
    assert len(requested) == 1


def test_files_request_sending_stores_audio_and_failed_is_reported(phone_lib):
    lib, sent, received, connected = phone_lib
    catalog(lib)
    expected = received / f"{FILE}.flac"

    def send(device, frame):
        sent.append((device, frame))
        if frame["type"] == "files.request":
            lib.on_message(
                device,
                {
                    "type": "files.sending",
                    "name": frame["name"],
                    "file": frame["name"],
                    "size": 4,
                },
            )
            expected.write_bytes(b"FLAC")

    lib.send = send
    assert lib.resolve(lib.rows()[0]["path"]) == expected
    assert sent[0][1]["type"] == "files.request"
    expected.unlink()

    def fail(device, frame):
        lib.on_message(
            device, {"type": "files.failed", "name": frame["name"], "reason": "offline"}
        )

    lib.send = fail
    with pytest.raises(CommandError, match="offline"):
        lib.resolve(lib.rows()[0]["path"], timeout=0.1)


def test_lyrics_request_and_disconnect_release_waiters(phone_lib):
    lib, sent, _received, connected = phone_lib
    catalog(lib)

    def lyric_reply(device, frame):
        assert frame["type"] == "files.lyrics.request"
        lib.on_message(
            device,
            {
                "type": "files.lyrics",
                "requestId": frame["requestId"],
                "name": frame["name"],
                "lyrics": "[00:01] line",
            },
        )

    lib.send = lyric_reply
    assert lib.lyrics(lib.rows()[0]["path"]) == "[00:01] line"
    connected.clear()
    assert lib.lyrics(lib.rows()[0]["path"]) == ""
    assert sent == []


def test_delete_waits_for_phone_confirmation_and_tombstone_until_next_catalog(
    phone_lib,
):
    lib, _sent, _received, _connected = phone_lib
    catalog(lib)
    path = lib.rows()[0]["path"]

    def confirm(device, frame):
        assert frame["type"] == "files.delete.request"
        lib.on_message(
            device,
            {
                "type": "files.deleted",
                "requestId": frame["requestId"],
                "name": frame["name"],
                "deleted": True,
            },
        )

    lib.send = confirm
    assert lib.delete(path, timeout=0.1) is True
    assert lib.rows() == []
    deleted = next((lib.directory / lib._folder(PHONE).name / "deleted").iterdir())
    assert deleted.name == FILE
    lib.op(
        "phone/catalog",
        "POST",
        {"version": "v2", "offset": 0, "total": 0, "songs": []},
        PHONE,
    )
    assert lib.rows() == []
    assert not deleted.exists()


def test_disconnect_wakes_pending_requests(phone_lib):
    lib, _sent, _received, connected = phone_lib
    catalog(lib)
    started = threading.Event()

    def pending(device, _frame):
        started.set()
        lib.disconnected(device)

    lib.send = pending
    with pytest.raises(CommandError, match="disconnected"):
        lib.resolve(lib.rows()[0]["path"], timeout=1)
    assert started.is_set()
