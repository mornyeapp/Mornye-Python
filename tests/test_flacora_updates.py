"""Newer versions of installed Flacora extensions, from Flacora's public
version feed (extensions/flacora_updates.py)."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from mornye.api_mixins.flacora import FlacoraMixin
from mornye.extensions import flacora, flacora_updates
from mornye.webapp import ALLOWED_METHODS, FLACORA_ADMIN_METHODS

FRONT = Path(__file__).resolve().parents[1] / "mornye" / "frontend"


def feed(extensions: dict, schema: int = 1) -> bytes:
    return json.dumps({"schema_version": schema, "extensions": extensions}).encode()


def installed(ext_id: str, version: str, requires_update: bool = False):
    return SimpleNamespace(
        manifest=SimpleNamespace(
            id=ext_id, version=version, requires_update=requires_update
        )
    )


@pytest.fixture(autouse=True)
def _fresh_cache(monkeypatch):
    monkeypatch.setattr(flacora_updates, "_cache", None)


def test_parse_reads_versions_and_legacy_fingerprints():
    fp = "A" * 64
    versions = flacora_updates.parse(
        feed({"hermes": {"version": "v1.0.3", "legacy_fingerprints": [fp, "short"]}})
    )
    assert str(versions["hermes"]) == "1.0.3"
    assert str(versions["sha256:" + "a" * 64]) == "1.0.3"
    assert len(versions) == 2


def test_parse_skips_bad_entries_but_keeps_the_rest():
    versions = flacora_updates.parse(
        feed({"good": {"version": "1.1.0"}, "bad": {"version": "not a version"}})
    )
    assert list(versions) == ["good"]


@pytest.mark.parametrize(
    ("data", "message"),
    [
        (b"{nope", "invalid"),
        (feed({}, schema=2), "unsupported"),
        (feed({"bad": {"version": "x.y"}}), "Invalid version"),
        (feed({"Bad Id!": {"version": "1.0.0"}}), "Invalid extension id"),
    ],
)
def test_parse_refuses_a_feed_with_nothing_usable(data, message):
    with pytest.raises(flacora_updates.FeedError, match=message):
        flacora_updates.parse(data)


def test_newer_compares_versions_and_falls_back_to_the_fingerprint():
    versions = flacora_updates.parse(
        feed(
            {
                "hermes": {"version": "1.0.3"},
                "apollo": {
                    "version": "2.0.0",
                    "legacy_fingerprints": [
                        flacora_updates.identity_fingerprint("old-apollo")
                    ],
                },
            }
        )
    )
    assert flacora_updates.newer(versions, "hermes", "1.0.2") == "1.0.3"
    assert flacora_updates.newer(versions, "hermes", "v1.0.3") == ""
    assert flacora_updates.newer(versions, "hermes", "1.1.0") == ""
    assert flacora_updates.newer(versions, "old-apollo", "1.0.0") == "2.0.0"
    assert flacora_updates.newer(versions, "unknown", "1.0.0") == ""
    assert flacora_updates.newer(versions, "hermes", "garbage") == ""


def test_available_updates_lists_only_installed_extensions_behind(monkeypatch):
    monkeypatch.setattr(
        flacora_updates,
        "fetch",
        lambda url=flacora_updates.FEED_URL: flacora_updates.parse(
            feed(
                {
                    "hermes": {"version": "1.0.3"},
                    "nereus": {"version": "1.0.2"},
                    "old": {"version": "9.0.0"},
                }
            )
        ),
    )
    monkeypatch.setattr(
        flacora,
        "load_installed",
        lambda: [
            installed("hermes", "1.0.2"),
            installed("nereus", "1.0.2"),
            # Needs a newer package format: says so on its own already.
            installed("old", "1.0.0", requires_update=True),
        ],
    )
    assert flacora_updates.available_updates() == {"hermes": "1.0.3"}


def test_the_feed_is_cached_until_forced(monkeypatch):
    calls = []

    def fake_fetch(url=flacora_updates.FEED_URL):
        calls.append(url)
        return {}

    monkeypatch.setattr(flacora_updates, "fetch", fake_fetch)
    flacora_updates.latest_versions()
    flacora_updates.latest_versions()
    assert len(calls) == 1
    flacora_updates.latest_versions(force=True)
    assert len(calls) == 2


def test_api_reports_updates_and_failures(monkeypatch):
    api = FlacoraMixin()
    monkeypatch.setattr(
        flacora_updates, "available_updates", lambda force=False: {"hermes": "1.0.3"}
    )
    result = api.check_flacora_extension_updates()
    assert result == {
        "ok": True,
        "updates": {"hermes": "1.0.3"},
        "url": flacora_updates.EXTENSIONS_URL,
    }

    def fail(force=False):
        raise flacora_updates.FeedError("Could not reach the extension version feed.")

    monkeypatch.setattr(flacora_updates, "available_updates", fail)
    result = api.check_flacora_extension_updates(force=True)
    assert not result["ok"] and result["updates"] == {}
    assert result["error"] == "Could not reach the extension version feed."


def test_reachable_from_the_web_ui_for_everyone():
    assert "check_flacora_extension_updates" in ALLOWED_METHODS
    assert "check_flacora_extension_updates" not in FLACORA_ADMIN_METHODS
    shim = (FRONT / "web-shim.js").read_text(encoding="utf-8")
    assert "'check_flacora_extension_updates'" in shim


def test_the_extensions_page_shows_the_notice():
    js = (FRONT / "js" / "extensions.js").read_text(encoding="utf-8")
    assert "check_flacora_extension_updates" in js
    assert "' available'" in js, "the newer version is written beside each one"
    assert 'id="flacora-update-summary"' in js
