import os

from mornye.core import system_path
from mornye.core.system_path import extend_path, extra_folders, merged_path


def test_merged_path_appends_existing_missing_folders(tmp_path):
    a, b, missing = tmp_path / "a", tmp_path / "b", tmp_path / "nope"
    a.mkdir()
    b.mkdir()
    result = merged_path(str(a), [str(a), str(b), str(missing), str(b)])
    assert result.split(os.pathsep) == [str(a), str(b)]


def test_merged_path_keeps_user_order_first(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    a.mkdir()
    b.mkdir()
    result = merged_path(os.pathsep.join([str(b), str(a)]), [str(a)])
    assert result.split(os.pathsep) == [str(b), str(a)]


def test_merged_path_from_empty(tmp_path):
    assert merged_path("", [str(tmp_path)]) == str(tmp_path)


def test_extra_folders_macos_includes_homebrew(tmp_path):
    folders = extra_folders("darwin", tmp_path)
    assert "/opt/homebrew/bin" in folders
    assert "/usr/local/bin" in folders


def test_extra_folders_linux_includes_user_bins(tmp_path):
    folders = extra_folders("linux", tmp_path)
    assert str(tmp_path / ".local" / "bin") in folders
    assert "/home/linuxbrew/.linuxbrew/bin" in folders


def test_extra_folders_windows_includes_winget_links(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "Local"))
    monkeypatch.setattr(
        system_path, "_windows_registry_path", lambda: [r"C:\from\registry"]
    )
    folders = extra_folders("win32", tmp_path)
    assert folders[0] == r"C:\from\registry"
    assert any(f.endswith(os.path.join("WinGet", "Links")) for f in folders)


def test_extra_folders_unknown_platform():
    assert extra_folders("plan9") == []


def test_extend_path_updates_environ(tmp_path, monkeypatch):
    tool_dir = tmp_path / "bin"
    tool_dir.mkdir()
    monkeypatch.setenv("PATH", "/usr/bin")
    monkeypatch.setattr(system_path, "extra_folders", lambda: [str(tool_dir)])
    assert extend_path() == [str(tool_dir)]
    assert os.environ["PATH"] == os.pathsep.join(["/usr/bin", str(tool_dir)])
    assert extend_path() == []


def test_extend_path_never_raises(monkeypatch):
    def boom():
        raise RuntimeError("x")

    monkeypatch.setattr(system_path, "extra_folders", boom)
    assert extend_path() == []
