"""Trusted reverse-proxy behavior for Mornye Link."""

from __future__ import annotations

from fastapi.testclient import TestClient

from mornye.link_server import LinkServer
from mornye.webapi.link import build_link_app

from tests.link_phone import pair_with_pin


def _client(server: LinkServer, peer: str = "198.51.100.10") -> TestClient:
    return TestClient(build_link_app(server), client=(peer, 45000))


def _wrong_pin(server: LinkServer, http: TestClient, headers: dict[str, str]):
    pin = server.pairing.current()
    wrong = "000000" if not pin or pin["pin"] != "000000" else "111111"
    return pair_with_pin(
        lambda path, body: http.post(f"/mornye/v1/{path}", headers=headers, json=body),
        wrong,
        server.store.server_id,
        server.fingerprint,
    )


def test_untrusted_forwarded_headers_do_not_change_real_pin_client(tmp_path):
    server = LinkServer(tmp_path, pair_interval_s=0)
    server.pairing.begin()
    with _client(server) as http:
        response = _wrong_pin(
            server,
            http,
            {"X-Forwarded-For": "127.0.0.1", "X-Forwarded-Proto": "https"},
        )
    assert response.json() == {"error": "bad_proof"}
    assert "198.51.100.10" in server._pin_failures
    assert "127.0.0.1" not in server._pin_failures


def test_proxy_forwarded_loopback_cannot_reach_local_control(tmp_path):
    server = LinkServer(
        tmp_path,
        trusted_proxy=("127.0.0.1",),
    )
    server.control_token = "secret"
    with _client(server, peer="127.0.0.1") as http:
        response = http.get(
            "/mornye/local/status",
            headers={"X-Mornye-Control": "secret", "X-Forwarded-For": "127.0.0.1"},
        )
    assert response.status_code == 401
    assert response.json() == {"error": "unauthorized"}


def test_plain_http_listener_rejects_non_proxy_socket_peer(tmp_path):
    server = LinkServer(
        tmp_path,
        trusted_proxy=("192.0.2.0/24",),
        plain_http=True,
    )
    with _client(server, peer="198.51.100.10") as http:
        response = http.get("/mornye/v1/info")
    assert response.status_code == 403
    assert response.json() == {"error": "proxy_required"}


def test_fifth_bad_pin_is_followed_by_per_ip_429(tmp_path):
    server = LinkServer(
        tmp_path,
        pair_interval_s=0,
        trusted_proxy=("127.0.0.1",),
    )
    server.pairing.begin()
    headers = {"X-Forwarded-For": "198.51.100.77"}
    with _client(server, peer="127.0.0.1") as http:
        for _ in range(5):
            response = _wrong_pin(server, http, headers)
            assert response.status_code == 403
        response = _wrong_pin(server, http, headers)
    assert response.status_code == 429
    assert response.headers["Retry-After"].isdigit()
    assert "198.51.100.77" in server._pin_failures
    assert "127.0.0.1" not in server._pin_failures
