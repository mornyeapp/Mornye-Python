"""Mornye Link before a device is paired: bodies are bounded even when sent
chunked, ``pair/wait`` cannot hold every worker thread, and "Trust this
network" never applies once a public address is set (webapi/link.py,
webapi/body.py, link_server.py)."""

from __future__ import annotations

import threading
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest

from mornye.core import link_exchange
from mornye.link_server import LinkServer
from mornye.webapi import link as link_api
from mornye.webapi import subsonic as subsonic_api

from tests.link_phone import ask_without_pin


def _start(tmp_path: Path, **kwargs) -> LinkServer:
    srv = LinkServer(
        tmp_path / "link",
        bind="127.0.0.1",
        advertise=False,
        pair_interval_s=0,
        **kwargs,
    )
    status = srv.start()
    assert status["running"], status["error"]
    return srv


@pytest.fixture()
def server(tmp_path: Path):
    srv = _start(tmp_path)
    yield srv
    srv.stop()


def _chunks(total: int, size: int = 16 << 10) -> Iterator[bytes]:
    """A body httpx sends chunked: it declares no Content-Length."""
    sent = 0
    while sent < total:
        part = min(size, total - sent)
        sent += part
        yield b" " * part


def _post(srv: LinkServer, path: str, **kwargs) -> httpx.Response:
    with httpx.Client(verify=False, timeout=20) as http:
        return http.post(f"https://127.0.0.1:{srv.port}{path}", **kwargs)


def test_a_chunked_pairing_body_past_the_limit_is_refused(server: LinkServer):
    answer = _post(
        server,
        "/mornye/v1/pair",
        content=_chunks(link_api.MAX_PAIR_BODY + 1),
        headers={"Content-Type": "application/json"},
    )
    assert answer.status_code == 413
    assert answer.json() == {"error": "too_large"}


def test_a_declared_pairing_body_past_the_limit_is_refused(server: LinkServer):
    answer = _post(
        server,
        "/mornye/v1/pair",
        content=b" " * (link_api.MAX_PAIR_BODY + 1),
        headers={"Content-Type": "application/json"},
    )
    assert answer.status_code == 413


def test_a_chunked_pair_request_past_the_limit_is_refused(server: LinkServer):
    answer = _post(
        server,
        "/mornye/v1/pair/request",
        content=_chunks(link_api.MAX_PAIR_BODY + 1),
        headers={"Content-Type": "application/json"},
    )
    assert answer.status_code == 400
    assert server.pair_requests.pending() == []


def test_a_small_chunked_pair_request_still_works(server: LinkServer):
    commitment = link_exchange.encode(bytes(32)).encode()
    answer = _post(
        server,
        "/mornye/v1/pair/request",
        content=iter(
            [b'{"deviceId": "phone-9",', b' "commitment": "' + commitment + b'"}']
        ),
        headers={"Content-Type": "application/json"},
    )
    assert answer.status_code == 200
    assert answer.json()["requestId"]


@pytest.mark.parametrize("path", ["pair/start", "pair/finish", "pair/reveal"])
@pytest.mark.parametrize(
    "body", [b"[]", b"{}", b'{"deviceId": "\\ud800", "session": 1, "value": []}']
)
def test_a_pairing_body_that_says_nothing_is_refused(
    server: LinkServer, path: str, body: bytes
):
    server.begin_pairing()
    answer = _post(server, f"/mornye/v1/{path}", content=body)
    assert answer.status_code in (400, 403)
    assert server.store.devices() == []


def _ask(srv: LinkServer) -> httpx.Response:
    return ask_without_pin(
        lambda path, body: _post(srv, f"/mornye/v1/{path}", json=body),
        srv.fingerprint,
    )[0]


def test_a_chunked_subsonic_form_past_the_limit_is_refused(
    server: LinkServer, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(subsonic_api, "MAX_FORM_BODY", 4096)
    answer = _post(
        server,
        "/rest/ping.view",
        content=_chunks(4097, 1024),
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    assert answer.status_code == 413


def test_a_subsonic_form_within_the_limit_still_reaches_authentication(
    server: LinkServer,
):
    answer = _post(
        server,
        "/rest/ping.view",
        content=iter([b"u=x&p=wrong", b"&f=json"]),
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    assert answer.status_code == 200
    body = answer.json()["subsonic-response"]
    assert body["status"] == "failed" and body["error"]["code"] == 40


def test_pair_waits_held_open_at_once_are_limited(
    server: LinkServer, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(link_api, "MAX_PAIR_WAITS", 1)
    monkeypatch.setattr(link_api, "PAIR_WAIT_S", 2.0)
    asked = _ask(server)
    request_id = asked.json()["requestId"]
    wait = {"requestId": request_id, "deviceId": "phone-9"}

    answers: list[httpx.Response] = []
    lock = threading.Lock()

    def ask() -> None:
        answer = _post(server, "/mornye/v1/pair/wait", json=wait)
        with lock:
            answers.append(answer)

    # One wait is held open for PAIR_WAIT_S; the others are turned away at
    # once rather than each taking a worker thread.
    threads = [threading.Thread(target=ask) for _ in range(3)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    codes = sorted(answer.status_code for answer in answers)
    assert codes == [200, 429, 429]
    held = next(a for a in answers if a.status_code == 200)
    assert held.json()["status"] == "pending"
    refused = next(a for a in answers if a.status_code == 429)
    assert refused.json() == {"error": "rate_limited"}
    # Once the held one is answered, waiting works again.
    assert _post(server, "/mornye/v1/pair/wait", json=wait).status_code == 200


def test_a_public_address_turns_trust_this_network_off(tmp_path: Path):
    srv = _start(tmp_path, public_url="https://music.example.test:8443")
    try:
        status = srv.set_trust_network(True)
        assert status["trustNetwork"] is True
        assert status["trustNetworkIgnored"] is True
        assert srv.network_trusted() is False
        # Loopback is "local", yet the request waits for a click.
        answer = _ask(srv)
        assert answer.status_code == 202
        assert answer.json()["status"] == "pending"
        assert srv.store.devices() == []
    finally:
        srv.stop()


def test_without_a_public_address_trust_this_network_applies(server: LinkServer):
    status = server.set_trust_network(True)
    assert status["trustNetworkIgnored"] is False
    assert server.network_trusted() is True
