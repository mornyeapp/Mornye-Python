"""core/listenbrainz.py — ListenBrainz listens, with a stand-in for its API."""

from __future__ import annotations

import json
import stat
import sys
import time

import pytest

from mornye.core import listenbrainz as lb

TOKEN = "11111111-2222-3333-4444-555555555555"
HEARD = {"title": "Song", "artist": "Artist;Guest", "album": "Record"}


@pytest.fixture(autouse=True)
def _isolated_files(monkeypatch, tmp_path):
    monkeypatch.setattr(lb, "_config_file", lambda: tmp_path / "listenbrainz.json")
    monkeypatch.setattr(lb, "_queue_file", lambda: tmp_path / "lb-queue.json")


class FakeListenBrainz:
    """Answers like api.listenbrainz.org and keeps every call."""

    def __init__(self):
        self.calls: list[tuple[str, str, dict, object]] = []
        self.status = 200
        self.valid = True

    def __call__(self, method, url, headers, body):
        self.calls.append((method, url, headers, body))
        if self.status == 0:
            return 0, None
        if url.endswith("/validate-token"):
            if not self.valid:
                return 200, {"valid": False}
            return 200, {"valid": True, "user_name": "ada"}
        return self.status, {"status": "ok"}

    def submitted(self) -> list[dict]:
        return [b for m, u, _, b in self.calls if u.endswith("/submit-listens")]


def _wait(predicate, timeout: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return False


def _signed_in(api: FakeListenBrainz) -> lb.ListenBrainz:
    service = lb.ListenBrainz(http=api)
    service.configure(enabled=True, token=TOKEN)
    assert service.connected
    return service


def test_a_token_is_checked_then_kept_privately(tmp_path) -> None:
    api = FakeListenBrainz()
    service = _signed_in(api)

    method, url, headers, _ = api.calls[0]
    assert (method, url) == ("GET", "https://api.listenbrainz.org/1/validate-token")
    # The token travels in the header only, never in the address.
    assert headers["Authorization"] == f"Token {TOKEN}"
    assert TOKEN not in url
    status = service.status()
    assert status["status_text"] == "Connected as ada"
    assert status["has_token"] and "token" not in status
    if sys.platform != "win32":
        mode = stat.S_IMODE((tmp_path / "listenbrainz.json").stat().st_mode)
        assert mode == 0o600


def test_a_refused_token_is_not_kept() -> None:
    api = FakeListenBrainz()
    api.valid = False
    service = lb.ListenBrainz(http=api)
    service.configure(enabled=True, token="wrong")
    assert not service.connected
    assert service.status()["status_text"] == "ListenBrainz did not accept that token"
    assert lb.load_config().token == ""


def test_a_heard_song_is_submitted_as_a_single_listen() -> None:
    api = FakeListenBrainz()
    service = _signed_in(api)

    assert service.listened({**HEARD, "heard": 120, "duration": 200}, at=1000)
    assert _wait(lambda: api.submitted() and not service._sending)

    body = api.submitted()[0]
    assert body["listen_type"] == "single"
    listen = body["payload"][0]
    assert listen["listened_at"] == 880
    meta = listen["track_metadata"]
    # The main artist, as for Last.fm.
    assert (meta["artist_name"], meta["track_name"]) == ("Artist", "Song")
    assert meta["release_name"] == "Record"
    assert meta["additional_info"]["duration_ms"] == 200_000
    assert meta["additional_info"]["submission_client"] == "Mornye"
    assert service.status()["pending"] == 0


def test_a_skipped_song_is_not_submitted() -> None:
    service = _signed_in(FakeListenBrainz())
    assert not service.listened({**HEARD, "heard": 20, "duration": 200})


def test_offline_listens_wait_and_go_later_as_an_import() -> None:
    api = FakeListenBrainz()
    service = _signed_in(api)
    api.status = 0
    service.listened({**HEARD, "heard": 200, "duration": 200}, at=1000)
    service.listened({**HEARD, "title": "Two", "heard": 200, "duration": 200}, at=2000)
    assert _wait(lambda: not service._sending)
    assert service.status()["pending"] == 2
    # A restart keeps them.
    assert len(lb.ListenBrainz(http=api)._pending) == 2

    api.status = 200
    service.flush(wait=True)
    assert api.submitted()[-1]["listen_type"] == "import"
    assert len(api.submitted()[-1]["payload"]) == 2
    assert service.status()["pending"] == 0


def test_a_revoked_token_signs_out_and_keeps_the_listens() -> None:
    api = FakeListenBrainz()
    service = _signed_in(api)
    api.status = 401
    service.listened({**HEARD, "heard": 200, "duration": 200})
    assert _wait(lambda: not service.connected)
    assert service.status()["pending"] == 1
    assert "again" in service.status()["status_text"]


def test_now_playing_is_sent_once_per_song() -> None:
    api = FakeListenBrainz()
    service = _signed_in(api)
    song = {**HEARD, "duration": 200, "playing": True}
    service.now_playing(song)
    service.now_playing(song)
    assert _wait(lambda: api.submitted())
    time.sleep(0.1)
    sent = api.submitted()
    assert len(sent) == 1 and sent[0]["listen_type"] == "playing_now"


@pytest.mark.parametrize(
    ("typed", "expected"),
    [
        ("", "https://api.listenbrainz.org"),
        ("https://lb.example.org/1/", "https://lb.example.org"),
        ("http://192.168.1.3:8100", "http://192.168.1.3:8100"),
        ("ftp://example.org", None),
        ("https://user:pw@example.org", None),
    ],
)
def test_server_addresses_are_normalized(typed, expected) -> None:
    assert lb.normalize_server(typed) == expected


@pytest.mark.parametrize(
    ("server", "secure"),
    [
        ("https://lb.example.org", True),
        ("http://192.168.1.3:8100", True),
        ("http://nas.local", True),
        ("http://localhost:8100", True),
        ("http://lb.example.org", False),
        ("http://8.8.8.8", False),
    ],
)
def test_the_token_never_crosses_the_internet_in_the_clear(server, secure) -> None:
    assert lb.server_is_secure(server) is secure


def test_a_plain_http_public_server_is_refused_before_anything_is_sent() -> None:
    api = FakeListenBrainz()
    service = lb.ListenBrainz(http=api)
    service.configure(enabled=True, token=TOKEN, server="http://lb.example.org")
    assert api.calls == []
    assert service.status()["status_text"] == "The server must use HTTPS"


def test_a_server_saved_insecure_by_hand_sends_nothing(tmp_path) -> None:
    (tmp_path / "listenbrainz.json").write_text(
        json.dumps(
            {
                "enabled": True,
                "token": TOKEN,
                "user": "ada",
                "server": "http://lb.example.org",
            }
        )
    )
    api = FakeListenBrainz()
    service = lb.ListenBrainz(http=api)
    service.listened({**HEARD, "heard": 200, "duration": 200})
    assert _wait(lambda: not service.connected)
    assert api.calls == []
    assert service.status()["pending"] == 1
