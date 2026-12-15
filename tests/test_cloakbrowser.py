"""CloakBrowser, installed by Mornye once a Flacora extension is installed."""

from __future__ import annotations

import hashlib
import io
import os
import tarfile
import time
from pathlib import Path

import pytest

from mornye.extensions import cloakbrowser, flacora

EXE = "chrome"


def tarball(*, exe: str = EXE, extra: tarfile.TarInfo | None = None) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as t:
        data = b"#!/bin/sh\necho 'Chromium 145'\n"
        info = tarfile.TarInfo(exe)
        info.size = len(data)
        info.mode = 0o755
        t.addfile(info, io.BytesIO(data))
        if extra is not None:
            t.addfile(extra)
    return buf.getvalue()


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("MORNYE_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.delenv("CLOAKBROWSER_EXECUTABLE", raising=False)
    monkeypatch.delenv("MORNYE_CLOAKBROWSER_AUTO_INSTALL", raising=False)
    monkeypatch.setattr(cloakbrowser, "_flacora_app_homes", lambda: [tmp_path / "app"])
    monkeypatch.setattr(
        cloakbrowser,
        "_state",
        {"state": "missing", "path": "", "error": "", "progress": 0},
    )
    monkeypatch.setattr(cloakbrowser, "_running", False)


def fake_release(monkeypatch, payload: bytes, *, sha: str | None = None):
    """Serve ``payload`` as this machine's release archive."""
    build = cloakbrowser.Build(
        "145.0.1.2",
        "cloakbrowser-test.tar.gz",
        sha or hashlib.sha256(payload).hexdigest(),
        EXE,
    )
    monkeypatch.setattr(cloakbrowser, "build", lambda: build)
    fetched: list[str] = []

    def fetch(url: str, dest: Path) -> str:
        fetched.append(url)
        dest.write_bytes(payload)
        return hashlib.sha256(payload).hexdigest()

    monkeypatch.setattr(cloakbrowser, "_fetch", fetch)
    return build, fetched


def test_the_pinned_builds_cover_flacoras_platforms():
    assert set(cloakbrowser.BUILDS) == {
        "darwin-arm64",
        "darwin-x64",
        "linux-x64",
        "linux-arm64",
        "windows-x64",
    }
    for b in cloakbrowser.BUILDS.values():
        assert len(b.sha256) == 64 and b.archive.startswith("cloakbrowser-")


def test_install_downloads_verifies_and_unpacks(monkeypatch):
    build, fetched = fake_release(monkeypatch, tarball())
    assert cloakbrowser.ensure(timeout_s=10) is not None
    path = Path(cloakbrowser.installed_executable())
    assert path == cloakbrowser.home() / "chromium-145.0.1.2" / EXE
    assert os.access(path, os.X_OK)
    assert fetched == [
        f"{cloakbrowser.RELEASES}/chromium-v145.0.1.2/cloakbrowser-test.tar.gz"
    ]
    assert cloakbrowser.status()["state"] == "installed"
    # Nothing half-done is left behind.
    assert [p.name for p in cloakbrowser.home().iterdir()] == ["chromium-145.0.1.2"]
    # A second ensure downloads nothing.
    cloakbrowser.ensure(timeout_s=10)
    assert len(fetched) == 1


def test_a_wrong_checksum_is_refused(monkeypatch):
    fake_release(monkeypatch, tarball(), sha="0" * 64)
    assert cloakbrowser.ensure(timeout_s=10) is None
    current = cloakbrowser.status()
    assert current["state"] == "failed" and "SHA-256" in current["error"]
    assert not any(cloakbrowser.home().iterdir())


def test_a_link_out_of_the_folder_is_refused(monkeypatch):
    evil = tarfile.TarInfo("escape")
    evil.type = tarfile.SYMTYPE
    evil.linkname = "../../../../outside"
    fake_release(monkeypatch, tarball(extra=evil))
    assert cloakbrowser.ensure(timeout_s=10) is None
    assert cloakbrowser.status()["state"] == "failed"


def test_the_flacora_apps_copy_is_used_instead_of_a_download(tmp_path, monkeypatch):
    _, fetched = fake_release(monkeypatch, tarball())
    exe = tmp_path / "app" / "chromium-145.0.1.2" / EXE
    exe.parent.mkdir(parents=True)
    exe.write_text("")
    assert cloakbrowser.installed_executable() == str(exe)
    assert cloakbrowser.install_in_background() is False
    assert fetched == []


def test_an_own_executable_wins(tmp_path, monkeypatch):
    own = tmp_path / "my-chromium"
    own.write_text("")
    monkeypatch.setenv("CLOAKBROWSER_EXECUTABLE", str(own))
    assert cloakbrowser.installed_executable() == str(own)
    monkeypatch.setenv("CLOAKBROWSER_EXECUTABLE", str(tmp_path / "missing"))
    assert cloakbrowser.installed_executable() is None


def test_installing_a_flacora_extension_installs_cloakbrowser(tmp_path, monkeypatch):
    import test_flacora_extensions as t

    _, fetched = fake_release(monkeypatch, tarball())
    t.install(tmp_path, t.manifest(), t.SCRIPT)
    deadline = time.monotonic() + 10
    while cloakbrowser.status()["state"] != "installed" and time.monotonic() < deadline:
        cloakbrowser.wait(0.2)
    assert len(fetched) == 1 and cloakbrowser.installed_executable()


def test_auto_install_can_be_switched_off(tmp_path, monkeypatch):
    import test_flacora_extensions as t

    _, fetched = fake_release(monkeypatch, tarball())
    monkeypatch.setenv("MORNYE_CLOAKBROWSER_AUTO_INSTALL", "0")
    t.install(tmp_path, t.manifest(), t.SCRIPT)
    assert fetched == [] and cloakbrowser.status()["state"] == "missing"


def test_a_browser_extension_gets_cloakbrowser(tmp_path, monkeypatch):
    fake_release(monkeypatch, tarball())
    exe = cloakbrowser.ensure(timeout_s=10)
    man = flacora.parse_manifest(
        __import__("json").dumps(
            {
                "id": "browsy",
                "name": "Browsy",
                "version": "1.0.0",
                "package_format": 3,
                "hosts": ["tidal.com"],
                "browser": True,
                "executable": {flacora.platform_key(): "bin/x"},
                "args": ["{url}"],
            }
        )
    )
    env = flacora.command_env(man, {"browser": str(cloakbrowser.home())})
    assert env["CLOAKBROWSER_EXECUTABLE"] == exe
    assert env["CLOAKBROWSER_HOME"] == str(cloakbrowser.home())


def test_a_failed_install_makes_browser_extensions_unusable(monkeypatch):
    fake_release(monkeypatch, tarball(), sha="0" * 64)
    cloakbrowser.ensure(timeout_s=10)
    assert "CloakBrowser could not be installed" in flacora._cloakbrowser_problem()


def test_the_utilities_solver_is_pointed_at_cloakbrowser(monkeypatch):
    from mornye.extensions import utilities

    fake_release(monkeypatch, tarball())
    exe = cloakbrowser.ensure(timeout_s=10)
    monkeypatch.delenv("CHROME_PATH", raising=False)
    assert utilities.prefer_cloakbrowser() == exe
    assert os.environ["CHROME_PATH"] == exe
    # A browser chosen by hand stays.
    monkeypatch.setenv("CHROME_PATH", "/opt/my/chrome")
    assert utilities.prefer_cloakbrowser() is None
    assert os.environ["CHROME_PATH"] == "/opt/my/chrome"


def test_the_docker_image_installs_it_at_build_time(monkeypatch, tmp_path):
    fake_release(monkeypatch, tarball())
    target = tmp_path / "opt"
    assert cloakbrowser._main(["install", str(target)]) == 0
    link = target / EXE
    assert link.is_symlink() and link.resolve().is_file()
    assert link.resolve().parent.name == "chromium-145.0.1.2"
    # Run again (a rebuilt layer): same result, nothing left over.
    assert cloakbrowser._main(["install", str(target)]) == 0
    assert sorted(p.name for p in target.iterdir()) == [EXE, "chromium-145.0.1.2"]
    # What the image then sets is what Mornye uses.
    monkeypatch.setenv("CLOAKBROWSER_EXECUTABLE", str(link))
    assert cloakbrowser.installed_executable() == str(link)
    assert cloakbrowser._main(["nope"]) == 2


def test_the_dockerfile_ships_cloakbrowser_not_chromium():
    root = Path(__file__).resolve().parents[1]
    dockerfile = (root / "Dockerfile").read_text()
    packages = dockerfile.split("apt-get install", 1)[1].split("rm -rf", 1)[0]
    assert " chromium " not in packages.replace("\\", " ").replace("\n", " ")
    assert "mornye.extensions.cloakbrowser install /opt/cloakbrowser" in dockerfile
    assert "CLOAKBROWSER_EXECUTABLE=/opt/cloakbrowser/chrome" in dockerfile
    assert "CHROME_PATH=/opt/cloakbrowser/chrome" in dockerfile
