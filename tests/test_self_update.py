"""Mornye updates itself the way it was installed (core/self_update.py)."""

from __future__ import annotations

import hashlib
import sys
from types import SimpleNamespace

import pytest

from mornye.core import self_update
from mornye.core.self_update import InstallInfo, Release, detect_install


def _detect(
    *,
    frozen=True,
    platform_name="linux",
    executable="/usr/bin/mornye",
    env=None,
    prefix="/usr",
    package_dir="/usr/lib/python3/site-packages/mornye",
    machine="x86_64",
    files=(),
):
    return detect_install(
        frozen=frozen,
        platform_name=platform_name,
        executable=executable,
        env=env or {},
        prefix=prefix,
        package_dir=package_dir,
        machine=machine,
        exists=lambda p: p.replace("\\", "/") in files,
    )


def test_the_dmg_app_is_replaced_by_the_new_dmg():
    info = _detect(
        platform_name="darwin",
        executable="/Applications/Mornye.app/Contents/MacOS/Mornye",
    )
    assert (info.mode, info.asset, info.target) == (
        "macos-app",
        "Mornye-macOS.dmg",
        "/Applications/Mornye.app",
    )


def test_a_single_file_build_replaces_itself():
    mac = _detect(platform_name="darwin", executable="/Users/me/bin/Mornye-macOS")
    assert (mac.mode, mac.asset) == ("binary", "Mornye-macOS")
    arm = _detect(executable="/opt/Mornye-Linux-arm64", machine="aarch64")
    assert arm.asset == "Mornye-Linux-arm64"
    assert _detect(machine="riscv64").auto is False


def test_windows_installer_or_portable_exe():
    installed = _detect(
        platform_name="win32",
        executable=r"C:\Users\me\AppData\Local\Programs\Mornye\Mornye.exe",
        files={"C:/Users/me/AppData/Local/Programs/Mornye/unins000.exe"},
    )
    assert (installed.mode, installed.asset) == (
        "windows-installer",
        "Mornye-Windows-Setup.exe",
    )
    portable = _detect(platform_name="win32", executable=r"D:\Mornye-Windows.exe")
    assert (portable.mode, portable.asset) == ("windows-exe", "Mornye-Windows.exe")


def test_appimage_and_flatpak():
    app = _detect(
        env={"APPIMAGE": "/home/me/Mornye.AppImage"},
        executable="/tmp/.mount_x/usr/bin/Mornye",
    )
    assert (app.mode, app.target) == ("appimage", "/home/me/Mornye.AppImage")
    flat = _detect(env={"FLATPAK_ID": "app.mornye.Mornye"})
    assert flat.mode == "flatpak" and not flat.auto
    assert "flatpak install" in flat.hint


def test_package_installs_upgrade_through_their_package_manager():
    pip = _detect(frozen=False, executable="/venv/bin/python", prefix="/venv")
    assert pip.command == (
        "/venv/bin/python",
        "-m",
        "pip",
        "install",
        "--upgrade",
        "mornye",
    )
    pipx = _detect(frozen=False, prefix="/home/me/.local/pipx/venvs/mornye")
    assert pipx.command == ("pipx", "upgrade", "mornye")
    uv = _detect(frozen=False, prefix="/home/me/.local/share/uv/tools/mornye")
    assert uv.command == ("uv", "tool", "upgrade", "mornye")


def test_checkouts_and_containers_are_left_to_the_user():
    src = _detect(
        frozen=False,
        package_dir="/code/Mornye-Python/mornye",
        files={"/code/Mornye-Python/.git"},
    )
    assert src.mode == "source" and not src.auto and "git -C" in src.hint
    docker = _detect(frozen=False, files={"/.dockerenv"})
    assert docker.mode == "docker" and not docker.auto
    assert "docker compose pull" in docker.hint
    podman = _detect(frozen=False, files={"/run/.containerenv"})
    assert podman.mode == "docker"


def test_version_comparison():
    assert self_update.is_newer("2.3.0", "2.2.9")
    assert self_update.is_newer("2.10.0", "2.9.9")
    assert not self_update.is_newer("2.2.9", "2.2.9")
    assert not self_update.is_newer("", "2.2.9")


def test_a_manual_mode_is_not_attempted():
    info = InstallInfo("docker", "Docker", auto=False, hint="pull it")
    result = self_update.apply_update(info, Release("9.9.9", {}))
    assert not result.ok and result.message == "pull it"


def test_a_release_without_the_asset_says_so():
    info = InstallInfo(
        "binary", "Linux binary", asset="Mornye-Linux-x86_64", target="/x"
    )
    result = self_update.apply_update(info, Release("9.9.9", {}))
    assert not result.ok and "Mornye-Linux-x86_64" in result.message


def test_package_manager_failure_is_reported(monkeypatch):
    done = SimpleNamespace(returncode=1, stdout="", stderr="ERROR: no permission\n")
    monkeypatch.setattr(self_update.subprocess, "run", lambda *a, **k: done)
    info = InstallInfo("pip", "pip", command=("python", "-m", "pip"))
    result = self_update.apply_update(info, Release("9.9.9", {}))
    assert not result.ok and "no permission" in result.message


class _FakeStream:
    def __init__(self, body: bytes):
        self.body = body
        self.headers = {"content-length": str(len(body))}

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def raise_for_status(self):
        pass

    def iter_bytes(self, size):
        yield self.body


def _release(name: str, body: bytes, digest: str | None = None) -> Release:
    return Release(
        "9.9.9",
        {
            name: {
                "browser_download_url": "https://example.invalid/m",
                "digest": digest or "sha256:" + hashlib.sha256(body).hexdigest(),
            }
        },
    )


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX replace path")
def test_a_binary_is_downloaded_checked_and_swapped_in(monkeypatch, tmp_path):
    body = b"new mornye"
    monkeypatch.setattr(self_update.httpx, "stream", lambda *a, **k: _FakeStream(body))
    target = tmp_path / "Mornye-Linux-x86_64"
    target.write_bytes(b"old mornye")
    info = InstallInfo("binary", "b", asset=target.name, target=str(target))
    seen = []
    result = self_update.apply_update(
        info,
        _release(target.name, body),
        lambda *p: seen.append(p),
        relaunch=False,
    )
    assert result.ok and result.restart and not result.quit_now
    assert target.read_bytes() == body
    assert target.stat().st_mode & 0o111
    assert seen and seen[-1][0] == "install"
    assert list(tmp_path.iterdir()) == [target]  # no staging folder left


def test_a_damaged_download_leaves_the_old_copy(monkeypatch, tmp_path):
    monkeypatch.setattr(
        self_update.httpx, "stream", lambda *a, **k: _FakeStream(b"bad")
    )
    target = tmp_path / "Mornye"
    target.write_bytes(b"old")
    info = InstallInfo("binary", "b", asset="Mornye", target=str(target))
    release = _release("Mornye", b"bad", digest="sha256:" + "0" * 64)
    result = self_update.apply_update(info, release, relaunch=False)
    assert not result.ok and "checksum" in result.message
    assert target.read_bytes() == b"old"


def test_update_methods_are_reachable_from_the_web_page():
    from mornye.webapp import ALLOWED_METHODS

    assert {"get_update_info", "start_update"} <= ALLOWED_METHODS
    assert "restart_after_update" not in ALLOWED_METHODS


def _restart(monkeypatch, platform_name, execv, spawn_error=None):
    """Runs restart_after_update() with its timer firing at once."""
    from mornye import app
    from mornye.extensions import flacora

    calls = []
    monkeypatch.setattr(sys, "platform", platform_name)
    monkeypatch.setattr(sys, "argv", ["mornye", "--gui"])
    monkeypatch.setattr(app.os, "execv", execv(calls))
    monkeypatch.setattr(flacora, "kill_running", lambda: calls.append(("flacora",)))

    def spawn(cmd):
        if spawn_error:
            raise spawn_error
        calls.append(("spawn", cmd))

    monkeypatch.setattr(self_update, "spawn_detached", spawn)
    monkeypatch.setattr(
        app.threading,
        "Timer",
        lambda _delay, fn, args=(): SimpleNamespace(start=lambda: fn(*args)),
    )
    api = SimpleNamespace(
        _window=object(),
        _close_native_player=lambda: calls.append(("player",)),
        Quit=lambda: calls.append(("quit",)),
        log=lambda _message, level: calls.append(("log", level)),
    )
    api._restart_in_place = lambda cmd: app.MornyeAPI._restart_in_place(api, cmd)
    assert app.MornyeAPI.restart_after_update(api) == {"status": "ok"}
    return calls


COMMAND = [sys.executable, "-m", "mornye", "--gui"]


def _execv_works(calls):
    return lambda path, cmd: calls.append(("exec", path, cmd))


def _execv_fails(calls):
    def execv(path, cmd):
        raise OSError("no such file")

    return execv


def test_restart_on_linux_keeps_the_process(monkeypatch):
    calls = _restart(monkeypatch, "linux", _execv_works)
    assert calls == [("player",), ("flacora",), ("exec", COMMAND[0], COMMAND)]


def test_restart_on_linux_falls_back_to_a_new_process(monkeypatch):
    calls = _restart(monkeypatch, "linux", _execv_fails)
    assert calls == [("player",), ("flacora",), ("spawn", COMMAND), ("quit",)]


def test_restart_on_linux_stays_open_when_nothing_starts(monkeypatch):
    calls = _restart(monkeypatch, "linux", _execv_fails, OSError("no such file"))
    assert calls == [("player",), ("flacora",), ("log", "error")]


def test_restart_elsewhere_starts_a_new_process(monkeypatch):
    calls = _restart(monkeypatch, "darwin", _execv_works)
    assert calls == [("spawn", COMMAND), ("quit",)]


def test_a_multi_user_account_cannot_update_the_server(monkeypatch):
    from mornye.app import MornyeAPI

    monkeypatch.setattr(self_update, "latest_release", lambda: Release("99.0.0", {}))
    api = SimpleNamespace(app_version="2.2.9", owner="alice", _window=None)
    info = MornyeAPI.get_update_info(api)
    assert info["available"] and info["latest"] == "99.0.0"
    assert info["auto"] is False and "administrator" in info["hint"]
    assert MornyeAPI.start_update(api)["status"] == "error"


def test_docker_with_a_watchtower_token_updates_itself():
    info = _detect(
        frozen=False,
        files={"/.dockerenv"},
        env={"MORNYE_WATCHTOWER_TOKEN": "t0k"},
    )
    assert (info.mode, info.auto, info.target) == (
        "docker-watchtower",
        True,
        "http://watchtower:8080",
    )
    custom = _detect(
        frozen=False,
        files={"/.dockerenv"},
        env={"MORNYE_WATCHTOWER_TOKEN": "t", "MORNYE_WATCHTOWER_URL": "http://wt:9"},
    )
    assert custom.target == "http://wt:9"
    assert (
        _detect(
            frozen=False, files={"/.dockerenv"}, env={"MORNYE_WATCHTOWER_TOKEN": ""}
        ).mode
        == "docker"
    )


def _watchtower(monkeypatch, outcome):
    sent = {}

    def post(url, headers=None, params=None, timeout=None):
        sent.update(url=url, headers=headers, params=params)
        if isinstance(outcome, Exception):
            raise outcome
        return SimpleNamespace(status_code=outcome)

    monkeypatch.setenv("MORNYE_WATCHTOWER_TOKEN", "s3cret")
    monkeypatch.setattr(self_update.httpx, "post", post)
    info = InstallInfo(
        "docker-watchtower", "Docker (Watchtower)", target="http://wt:8080/"
    )
    return self_update.apply_update(info, Release("9.9.9", {})), sent


def test_watchtower_replacing_the_container_cuts_the_request(monkeypatch):
    import httpx

    result, sent = _watchtower(monkeypatch, httpx.RemoteProtocolError("closed"))
    assert result.ok and result.reload_when_back
    assert sent["url"] == "http://wt:8080/v1/update"
    assert sent["headers"] == {"Authorization": "Bearer s3cret"}
    assert sent["params"] == {"image": "ghcr.io/mornyeapp/mornye-python"}


def test_watchtower_answers_mean_no_new_image_or_a_bad_token(monkeypatch):
    import httpx

    nothing, _ = _watchtower(monkeypatch, 200)
    assert (
        nothing.ok
        and not nothing.reload_when_back
        and "no newer image" in nothing.message
    )
    refused, _ = _watchtower(monkeypatch, 401)
    assert not refused.ok and "WATCHTOWER_HTTP_API_TOKEN" in refused.message
    away, _ = _watchtower(monkeypatch, httpx.ConnectError("no route"))
    assert not away.ok and "not reachable" in away.message
