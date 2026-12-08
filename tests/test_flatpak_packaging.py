"""Flatpak for Linux (packaging/linux/flatpak, package_flatpak.sh)."""

from __future__ import annotations

import configparser
import os
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

yaml = pytest.importorskip("yaml")

ROOT = Path(__file__).resolve().parent.parent
FLATPAK = ROOT / "packaging" / "linux" / "flatpak"
APP_ID = "app.mornye.Mornye"


def test_the_manifest_runs_the_launcher_and_ships_ffmpeg_and_libmpv():
    manifest = yaml.safe_load((FLATPAK / f"{APP_ID}.yml").read_text())
    assert manifest["id"] == APP_ID
    assert manifest["command"] == "mornye"
    names = [m["name"] for m in manifest["modules"]]
    assert names[-1] == "mornye"
    assert {"ffmpeg", "libmpv"} <= set(names)
    libplacebo = next(m for m in manifest["modules"] if m["name"] == "libplacebo")
    # libplacebo builds glad, jinja and Vulkan-Headers from its submodules.
    assert not libplacebo["sources"][0].get("disable-submodules", False)
    # flatpak-builder clones them from its local mirror over file://, which
    # git >= 2.38.1 refuses unless the release job allows it.
    workflow = (ROOT / ".github" / "workflows" / "build-release.yml").read_text(
        encoding="utf-8"
    )
    assert "protocol.file.allow always" in workflow
    for module in manifest["modules"]:
        for source in module["sources"]:
            if source["type"] == "archive":
                assert len(source["sha256"]) == 64
    args = manifest["finish-args"]
    assert "--socket=pulseaudio" in args and "--share=network" in args
    # The GNOME runtime's WebKit2GTK draws the window: no Qt build inside.
    assert manifest["runtime"] == "org.gnome.Platform"
    assert manifest["sdk"] == "org.gnome.Sdk"
    assert not any("QTWEBENGINE" in a for a in args)
    mornye = manifest["modules"][-1]
    assert any("pip3 install --prefix=/app" in c for c in mornye["build-commands"])
    assert "--share=network" in mornye["build-options"]["build-args"]


def test_the_desktop_entry_and_metainfo_name_the_app():
    entry = configparser.ConfigParser(interpolation=None)
    entry.optionxform = str
    entry.read(FLATPAK / f"{APP_ID}.desktop")
    desktop = entry["Desktop Entry"]
    assert desktop["Exec"] == "mornye" and desktop["Icon"] == APP_ID
    assert "Audio;" in desktop["Categories"]
    meta = ET.parse(FLATPAK / f"{APP_ID}.metainfo.xml").getroot()
    assert meta.findtext("id") == APP_ID
    assert meta.find("launchable").text == f"{APP_ID}.desktop"


def test_the_launcher_points_at_the_bundled_build_and_libmpv():
    text = (FLATPAK / "mornye.sh").read_text()
    assert "from mornye.desktop_app import main" in text
    assert 'PYWEBVIEW_GUI="${PYWEBVIEW_GUI:-gtk}"' in text
    assert "MORNYE_LIBMPV" in text and "PYWEBVIEW_GUI" in text
    assert os.access(FLATPAK / "mornye.sh", os.X_OK)


@pytest.mark.skipif(sys.platform == "win32" or not shutil.which("bash"), reason="bash")
def test_the_script_lays_out_the_tree_and_builds_the_bundle(tmp_path):
    """flatpak and flatpak-builder stubbed: the tree it hands them is real."""
    wheel = tmp_path / "dist" / "mornye-9.9.9-py3-none-any.whl"
    wheel.parent.mkdir(parents=True)
    wheel.write_bytes(b"PK")
    stubs = tmp_path / "stubs"
    stubs.mkdir()
    log = tmp_path / "calls.log"
    for tool in ("flatpak", "flatpak-builder"):
        stub = stubs / tool
        stub.write_text(f'#!/bin/sh\necho "{tool} $*" >> "{log}"\n')
        stub.chmod(0o755)
    env = {
        **os.environ,
        "PATH": f"{stubs}{os.pathsep}{Path(sys.executable).parent}{os.pathsep}{os.environ['PATH']}",
    }
    out = tmp_path / "Mornye.flatpak"
    subprocess.run(
        [
            "bash",
            str(ROOT / "packaging/linux/package_flatpak.sh"),
            str(wheel),
            "v9.9.9",
            str(out),
        ],
        check=True,
        env=env,
        cwd=ROOT,
    )
    tree = ROOT / "build" / "flatpak" / "tree"
    try:
        assert (tree / "wheels" / wheel.name).is_file()
        assert (tree / "bin/mornye").is_file()
        assert (tree / f"share/applications/{APP_ID}.desktop").is_file()
        assert (tree / f"share/icons/hicolor/512x512/apps/{APP_ID}.png").is_file()
        meta = (tree / f"share/metainfo/{APP_ID}.metainfo.xml").read_text()
        assert '<release version="9.9.9"' in meta
        calls = log.read_text()
        # Flathub's builder: Ubuntu 22.04's still runs appstream-compose.
        assert (
            "flatpak install --user -y --noninteractive flathub org.flatpak.Builder"
            in calls
        )
        assert (
            "flatpak run org.flatpak.Builder --user --install-deps-from=flathub"
            in calls
        )
        # The runtime and SDK the manifest names, installed from the host.
        assert "org.gnome.Platform//51 org.gnome.Sdk//51" in calls
        assert "flatpak build-bundle --runtime-repo=" in calls and str(out) in calls
    finally:
        shutil.rmtree(ROOT / "build" / "flatpak", ignore_errors=True)
