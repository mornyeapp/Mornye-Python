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
    monkeypatch.setattr(flacora_updates, "_source_cache", None)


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


def test_api_reports_updates_with_where_to_get_them(monkeypatch):
    api = FlacoraMixin()
    source = {"url": "https://drive.proton.me/urls/ABCDEF#k", "password": "pw"}
    monkeypatch.setattr(
        flacora_updates, "available_updates", lambda force=False: {"hermes": "1.0.3"}
    )
    monkeypatch.setattr(flacora_updates, "package_source", lambda force=False: source)
    assert api.check_flacora_extension_updates() == {
        "ok": True,
        "updates": {"hermes": "1.0.3"},
        **source,
    }

    def fail(force=False):
        raise flacora_updates.FeedError("Could not reach the extension version feed.")

    monkeypatch.setattr(flacora_updates, "available_updates", fail)
    result = api.check_flacora_extension_updates(force=True)
    assert not result["ok"] and result["updates"] == {}
    assert result["error"] == "Could not reach the extension version feed."
    # Nothing to download: the Rentry page is not even read.
    assert result["url"] == flacora_updates.EXTENSIONS_URL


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


# ── Where the packages are, and the ones already downloaded ───────────────

RENTRY = """<article><div><p><a class="external" href="https://example.com/x">x</a>
<a class="external" href="https://drive.proton.me/urls/J96AYTCWD0#Dh33Hq0Ij5fP"
rel="" target="_blank">Flacora Extension Packages</a></p>
<p>Password <br>
<code>Secret&amp;Pass</code></p></div></article>"""


def test_parse_source_takes_the_proton_link_and_the_password():
    assert flacora_updates.parse_source(RENTRY) == {
        "url": "https://drive.proton.me/urls/J96AYTCWD0#Dh33Hq0Ij5fP",
        "password": "Secret&Pass",
    }
    # Any other link is never taken as where the packages are.
    assert (
        flacora_updates.parse_source('<a href="https://evil.example/urls/x">')["url"]
        == ""
    )


def test_package_source_falls_back_to_the_rentry_page(monkeypatch):
    import httpx

    class Down:
        def __init__(self, *a, **k):
            raise httpx.ConnectError("offline")

    monkeypatch.setattr(httpx, "Client", Down)
    monkeypatch.setattr(flacora_updates, "_source_cache", None)
    assert flacora_updates.package_source() == {
        "url": flacora_updates.EXTENSIONS_URL,
        "password": "",
    }


@pytest.fixture
def data_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("MORNYE_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("MORNYE_CLOAKBROWSER_AUTO_INSTALL", "0")
    monkeypatch.setattr(flacora_updates, "_manifest_cache", {})
    return tmp_path / "data"


def write_package(folder: Path, name: str, **overrides) -> Path:
    from tests.test_flacora_extensions import build_zip, encrypt, manifest

    path = folder / name
    data = build_zip(manifest(**overrides))
    path.write_bytes(encrypt(data) if name.endswith(".fext") else data)
    return path


def test_read_package_manifest_does_not_install(data_dir, tmp_path):
    path = write_package(tmp_path, "a.fext", id="hermes", version="1.0.4")
    m = flacora.read_package_manifest(path)
    assert (m.id, m.version) == ("hermes", "1.0.4")
    assert flacora.load_installed() == []


def test_downloaded_packages_match_pending_updates_only(data_dir, tmp_path):
    import os

    downloads = tmp_path / "Downloads"
    downloads.mkdir()
    write_package(downloads, "hermes-old.zip", id="hermes", version="1.0.2")
    write_package(downloads, "hermes.fext", id="hermes", version="1.0.3")
    write_package(downloads, "hermes-newer.fext", id="hermes", version="1.0.4")
    write_package(downloads, "other.fext", id="other", version="9.0.0")
    stale = write_package(downloads, "nereus.fext", id="nereus", version="2.0.0")
    os.utime(stale, (0, 0))
    (downloads / "broken.fext").write_bytes(b"FEXT\x01nope")

    found = flacora_updates.downloaded_packages(
        {"hermes": "1.0.3", "nereus": "2.0.0"}, downloads
    )
    assert list(found) == ["hermes"]
    assert found["hermes"]["version"] == "1.0.4"
    assert found["hermes"]["file"] == "hermes-newer.fext"


def test_api_installs_a_downloaded_update_by_id_only(data_dir, tmp_path, monkeypatch):
    downloads = tmp_path / "Downloads"
    downloads.mkdir()
    write_package(downloads, "hermes.fext", id="hermes", version="1.0.3")
    monkeypatch.setattr(flacora_updates, "downloads_dir", lambda: downloads)
    monkeypatch.setattr(
        flacora_updates, "available_updates", lambda force=False: {"hermes": "1.0.3"}
    )
    api = FlacoraMixin()
    offered = api.find_downloaded_flacora_updates()["packages"]
    assert offered == [
        {
            "id": "hermes",
            "name": "Fake Tidal",
            "version": "1.0.3",
            "file": "hermes.fext",
        }
    ]
    assert "path" not in offered[0], "a path never leaves the server"

    assert not api.install_downloaded_flacora_update("nereus")["ok"]
    result = api.install_downloaded_flacora_update("hermes")
    assert result["ok"], result
    assert [(i.manifest.id, i.manifest.version) for i in flacora.load_installed()] == [
        ("hermes", "1.0.3")
    ]


def test_downloads_folder_methods_are_desktop_only():
    for name in (
        "find_downloaded_flacora_updates",
        "install_downloaded_flacora_update",
    ):
        assert name not in ALLOWED_METHODS
    shim = (FRONT / "web-shim.js").read_text(encoding="utf-8")
    assert "find_downloaded_flacora_updates" not in shim


def test_the_link_copies_the_password_and_watches_downloads():
    js = (FRONT / "js" / "extensions.js").read_text(encoding="utf-8")
    assert "openFlacoraPackages()" in js
    assert "copyText(u.password)" in js
    assert "find_downloaded_flacora_updates" in js
    assert "install_downloaded_flacora_update" in js
