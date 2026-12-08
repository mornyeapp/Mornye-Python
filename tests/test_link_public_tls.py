"""Conformance fixtures for the opt-in public TLS advertisement."""

from __future__ import annotations

import json
from pathlib import Path

from mornye.link_server import LinkServer

FIXTURE = (
    Path(__file__).parent / "link_conformance/fixtures/public-tls-advertisement.json"
)


def test_info_and_welcome_match_public_tls_fixtures(tmp_path):
    expected = json.loads(FIXTURE.read_text(encoding="utf-8"))
    for enabled in (False, True):
        server = LinkServer(
            tmp_path / str(enabled),
            name="Fixture Link",
            public_url="https://link.example.org:443",
            public_tls=enabled,
        )
        welcome = server.announce(
            {
                "type": "welcome",
                "serverId": server.store.server_id,
                "name": server.name,
                "protocol": 1,
            }
        )
        for endpoint, payload in (("info", server.info()), ("welcome", welcome)):
            fixture = expected[endpoint]["with" if enabled else "without"]
            assert sorted(payload) == fixture["keys"]
            if enabled:
                assert payload["public"] == fixture["public"]
            else:
                assert "public" not in payload
