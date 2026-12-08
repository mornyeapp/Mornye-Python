from __future__ import annotations

from pathlib import Path

from mornye.link_server import LinkServer
from link_conformance.client import FakeLinkClient


def test_fake_client_pairs_and_calls_a_signed_link_operation(tmp_path: Path):
    server = LinkServer(tmp_path / "link", bind="127.0.0.1", advertise=False)
    assert server.start()["running"]
    try:
        pin = server.begin_pairing()["pairing"]["pin"]
        with FakeLinkClient(f"https://127.0.0.1:{server.port}") as client:
            paired = client.pair(pin)
            assert paired["apiKey"]
            status = client.call("state")
            assert status.status_code == 200
            assert status.json()["playing"] is False
    finally:
        server.stop()
