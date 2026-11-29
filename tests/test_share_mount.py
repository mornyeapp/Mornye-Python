"""A share that is not mounted is mounted by Mornye (core/share_mount.py)."""

from __future__ import annotations

import subprocess
from types import SimpleNamespace

import pytest

from mornye.core import network_paths, share_mount
from mornye.core.network_destinations import validate_profile
from mornye.core.network_paths import Mount

# conftest.py stubs auto_mount for the rest of the suite; this is the real one.
auto_mount = share_mount.auto_mount


@pytest.fixture(autouse=True)
def _fresh():
    share_mount.forget_failures()
    yield
    share_mount.forget_failures()


PROFILE = validate_profile(
    {
        "id": "nas-profile-1",
        "name": "Home NAS",
        "host": "nas.local",
        "share": "Music",
        "username": "me",
        "domain": "HOME",
    }
)


def test_the_script_carries_the_account_and_escapes_quotes() -> None:
    creds = share_mount.Credentials("me", 'pa"ss\\word', "HOME")
    script = share_mount.macos_mount_script("nas.local", "My Music", creds)
    assert script.startswith('mount volume "smb://nas.local/My%20Music"')
    assert 'as user name "HOME;me"' in script
    assert 'with password "pa\\"ss\\\\word"' in script
    # Without a saved account the Keychain is used: no user, no password.
    assert share_mount.macos_mount_script("nas", "Music", None) == (
        'mount volume "smb://nas/Music"\n'
    )


def test_the_password_goes_to_stdin_never_to_the_command_line(monkeypatch) -> None:
    calls = []

    def fake_run(args, **kwargs):
        calls.append((args, kwargs.get("input", "")))
        return SimpleNamespace(returncode=0, stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    monkeypatch.setattr(
        share_mount,
        "credentials_for",
        lambda *_a, **_k: share_mount.Credentials("me", "s3cret", ""),
    )
    assert auto_mount("nas", "Music", platform="darwin")
    args, stdin = calls[0]
    assert args == ["osascript", "-"]
    assert "s3cret" not in " ".join(args) and "s3cret" in stdin


def test_a_failed_mount_is_not_retried_at_once(monkeypatch) -> None:
    runs = []

    def fake_run(args, **kwargs):
        runs.append(args)
        return SimpleNamespace(returncode=1, stderr="cancelled")

    monkeypatch.setattr(subprocess, "run", fake_run)
    monkeypatch.setattr(share_mount, "credentials_for", lambda *_a, **_k: None)
    assert not auto_mount("nas", "Music", platform="darwin")
    assert not auto_mount("nas", "Music", platform="darwin")
    assert len(runs) == 1
    share_mount.forget_failures()  # a destination was saved
    auto_mount("nas", "Music", platform="darwin")
    assert len(runs) == 2


def test_linux_without_a_saved_account_does_not_prompt(monkeypatch) -> None:
    monkeypatch.setattr(
        subprocess, "run", lambda *a, **k: pytest.fail("gio must not run")
    )
    monkeypatch.setattr(share_mount, "credentials_for", lambda *_a, **_k: None)
    assert not auto_mount("nas", "Music", platform="linux")


def test_linux_answers_gio_from_the_saved_account(monkeypatch) -> None:
    seen = {}

    def fake_run(args, **kwargs):
        seen["args"], seen["input"] = args, kwargs.get("input")
        return SimpleNamespace(returncode=0, stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    monkeypatch.setattr(share_mount.shutil, "which", lambda _n: "/usr/bin/gio")
    monkeypatch.setattr(
        share_mount,
        "credentials_for",
        lambda *_a, **_k: share_mount.Credentials("me", "pw", ""),
    )
    assert auto_mount("nas", "Music", platform="linux")
    assert seen["args"] == ["/usr/bin/gio", "mount", "smb://nas/Music"]
    assert seen["input"] == "me\nWORKGROUP\npw\n"


def test_windows_never_mounts() -> None:
    assert not auto_mount("nas", "Music", platform="win32")


def test_the_saved_destination_is_found_by_short_host_and_share(monkeypatch) -> None:
    from mornye.core import network_destinations as nd

    monkeypatch.setattr(nd.DESTINATIONS, "list", lambda: [{"id": PROFILE.id}])
    monkeypatch.setattr(nd.DESTINATIONS, "get", lambda _id: PROFILE)
    monkeypatch.setattr(nd.DESTINATIONS, "credentials", lambda profile, **_k: "pw")
    assert share_mount.saved_smb_profile("NAS", "music") == PROFILE
    assert share_mount.saved_smb_profile("other", "Music") is None
    assert share_mount.credentials_for("nas", "Music") == share_mount.Credentials(
        "me", "pw", "HOME"
    )


def test_resolve_mounts_then_maps_the_path(monkeypatch) -> None:
    tables = [[], [Mount("nas.local", "Music", "/Volumes/Music", "smbfs")]]
    monkeypatch.setattr(network_paths, "current_mounts", lambda: tables.pop(0))
    mounted = []
    monkeypatch.setattr(
        share_mount,
        "auto_mount",
        lambda host, share, **_k: mounted.append((host, share)) or True,
    )
    path, error = network_paths.resolve_library_path(
        "smb://nas.local/Music/Albums", platform="darwin"
    )
    assert error == "" and path.replace("\\", "/").endswith("Music/Albums")
    assert mounted == [("nas.local", "Music")]


def test_resolve_never_mounts_an_nfs_share_or_when_told_not_to(monkeypatch) -> None:
    monkeypatch.setattr(network_paths, "current_mounts", lambda: [])
    monkeypatch.setattr(
        share_mount, "auto_mount", lambda *a, **k: pytest.fail("must not mount")
    )
    _path, error = network_paths.resolve_library_path(
        "nfs://nas/media", platform="darwin"
    )
    assert "not mounted" in error
    _path, error = network_paths.resolve_library_path(
        "smb://nas/Music", platform="darwin", auto_mount=False
    )
    assert "Network destinations" in error
