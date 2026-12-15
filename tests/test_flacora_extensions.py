"""Flacora extensions: package install, manifest checks, and a real run."""

from __future__ import annotations

import asyncio
import io
import json
import os
import sys
import zipfile

import pytest
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from mornye.core.models import TrackMetadata
from mornye.extensions import flacora

pytestmark = pytest.mark.skipif(
    os.name == "nt", reason="the fake extension is a shell script"
)

SCRIPT = """#!/bin/sh
# args: <url> --output <dir> --quality <value>
url="$1"; out="$3"; quality="$5"
echo '@flacora {"event":"stage","text":"Downloading"}'
echo '@flacora {"event":"progress","value":0.5}'
if [ "$url" = "https://tidal.com/browse/track/404" ]; then
  echo "Error: Track not found"
  exit 3
fi
printf 'fLaC%s' "$quality" > "$out/Song.flac"
echo "@flacora {\\"event\\":\\"saved\\",\\"path\\":\\"$out/Song.flac\\"}"
echo "env=$FLACORA_EVENTS data=$MY_DATA" >&2
"""


def manifest(**overrides):
    plat = flacora.platform_key()
    base = {
        "id": "fake-tidal",
        "name": "Fake Tidal",
        "version": "1.0.0",
        "package_format": 3,
        "services": ["Tidal"],
        "hosts": ["tidal.com"],
        "executable": {plat: "bin/fake"},
        "args": ["{url}", "--output", "{output}"],
        "env": {"MY_DATA": "{data}"},
        "options": [
            {
                "key": "quality",
                "label": "Quality",
                "default": "cd",
                "choices": [
                    {"value": "cd", "label": "CD"},
                    {"value": "hires", "label": "Hi-Res"},
                ],
                "args": ["--quality", "{value}"],
            }
        ],
    }
    base.update(overrides)
    return base


def build_zip(man: dict, script: str = SCRIPT) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("extension.json", json.dumps(man))
        info = zipfile.ZipInfo("bin/fake")
        info.external_attr = (0o100755) << 16
        zf.writestr(info, script)
    return buf.getvalue()


def encrypt(plain: bytes) -> bytes:
    nonce = b"\x01" * 12
    return (
        b"FEXT\x01"
        + nonce
        + AESGCM(b"Flacora extension package key v1").encrypt(nonce, plain, b"FEXT\x01")
    )


@pytest.fixture(autouse=True)
def data_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("MORNYE_DATA_DIR", str(tmp_path / "data"))
    return tmp_path / "data"


def meta() -> TrackMetadata:
    return TrackMetadata(
        id="spotify_x",
        title="Song",
        artists="Artist",
        album="Album",
        album_artist="Artist",
        external_url="https://tidal.com/browse/track/1",
    )


def test_encrypted_package_installs_and_lists(tmp_path):
    pkg = tmp_path / "fake.fext"
    pkg.write_bytes(encrypt(build_zip(manifest())))
    installed = flacora.install_package(pkg)
    assert installed.manifest.service_name == "ext:flacora-fake-tidal"
    assert flacora.status_problem(installed) is None
    assert os.access(installed.executable(), os.X_OK)
    assert [i.manifest.id for i in flacora.load_installed()] == ["fake-tidal"]
    assert flacora.remove("fake-tidal")
    assert flacora.load_installed() == []


def test_damaged_and_unsafe_packages_are_refused(tmp_path):
    damaged = bytearray(encrypt(build_zip(manifest())))
    damaged[-1] ^= 1
    (tmp_path / "bad.fext").write_bytes(bytes(damaged))
    with pytest.raises(flacora.FlacoraError, match="decrypt"):
        flacora.install_package(tmp_path / "bad.fext")

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("extension.json", json.dumps(manifest()))
        zf.writestr("../escape", "x")
    (tmp_path / "evil.zip").write_bytes(buf.getvalue())
    with pytest.raises(flacora.FlacoraError, match="unsafe path"):
        flacora.install_package(tmp_path / "evil.zip")
    assert not (tmp_path / "data" / "flacora" / "escape").exists()


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"id": "Bad Id"}, "Invalid extension id"),
        ({"hosts": []}, "no hosts"),
        ({"args": ["--output", "{output}"]}, "never pass"),
        ({"executable": {"macos-arm64": "../x"}}, "inside the extension"),
        ({"env": {"PATH": "/tmp"}}, "cannot override"),
        ({"hosts": ["evil..com"]}, "invalid host"),
    ],
)
def test_manifest_rules_match_flacora(change, message):
    with pytest.raises(flacora.FlacoraError, match=message):
        flacora.parse_manifest(json.dumps(manifest(**change)))


def test_fill_in_is_single_pass():
    values = {"url": "https://tidal.com/x?{output}", "output": "/o"}
    assert flacora.fill_in("{url}", values) == "https://tidal.com/x?{output}"
    assert flacora.fill_in("--q={value}", values, "hires") == "--q=hires"


def test_host_matching():
    assert flacora.host_matches(["tidal.com"], "listen.tidal.com")
    assert not flacora.host_matches(["tidal.com"], "eviltidal.com")
    assert flacora.url_host("https://user:pw@tidal.com/") == ""


def test_provider_runs_the_extension(tmp_path):
    pkg = tmp_path / "fake.zip"
    pkg.write_bytes(build_zip(manifest()))
    flacora.install_package(pkg)
    flacora.save_option_pick("fake-tidal", "quality", "hires")

    provider = flacora.FlacoraExtensionProvider("ext:flacora-fake-tidal")
    seen: list[tuple[int, int]] = []
    provider._progress_cb = lambda done, total: seen.append((done, total))
    out = tmp_path / "out"
    result = asyncio.run(provider.download_track_async(meta(), str(out)))

    assert result.success, result.error
    assert result.provider == "ext:flacora-fake-tidal"
    assert result.source == "https://tidal.com/browse/track/1"
    final = out / "Song - Artist.flac"
    assert result.file_path == str(final.resolve())
    assert final.read_bytes() == b"fLaChires"
    assert (500, 1000) in seen
    # The staging folder is gone.
    assert [p.name for p in out.iterdir()] == ["Song - Artist.flac"]


def test_provider_reports_the_extension_error(tmp_path):
    pkg = tmp_path / "fake.zip"
    pkg.write_bytes(build_zip(manifest()))
    flacora.install_package(pkg)
    provider = flacora.FlacoraExtensionProvider("fake-tidal")
    track = meta().model_copy(
        update={"external_url": "https://tidal.com/browse/track/404"}
    )
    result = asyncio.run(provider.download_track_async(track, str(tmp_path / "out")))
    assert not result.success
    assert result.error == "exit code 3: Track not found"


def test_factory_builds_flacora_providers(tmp_path):
    from types import SimpleNamespace

    from mornye.application.provider_factory import build_providers_for_name

    pkg = tmp_path / "fake.zip"
    pkg.write_bytes(build_zip(manifest()))
    flacora.install_package(pkg)
    opts = SimpleNamespace(ext_dir=None, timeout_s=None)
    providers = build_providers_for_name("ext:flacora-fake-tidal", opts)
    assert [p.name for p in providers] == ["ext:flacora-fake-tidal"]
    assert build_providers_for_name("ext:flacora-missing", opts) == []


def test_cli_install_and_list(tmp_path, monkeypatch, capsys):
    from mornye import launcher

    pkg = tmp_path / "fake.fext"
    pkg.write_bytes(encrypt(build_zip(manifest())))
    monkeypatch.setattr(sys, "argv", ["mornye", "--flacora-install", str(pkg)])
    with pytest.raises(SystemExit) as exit_info:
        launcher._cli_flacora()
    assert exit_info.value.code == 0
    assert "as ext:flacora-fake-tidal" in capsys.readouterr().out

    monkeypatch.setattr(sys, "argv", ["mornye", "--flacora-list"])
    with pytest.raises(SystemExit):
        launcher._cli_flacora()
    out = capsys.readouterr().out
    assert "ready" in out and "quality = cd" in out
