"""Show in Finder / Explorer: a music file, and now a folder too."""

from __future__ import annotations

import sys

import pytest

import mornye.app as app_module
from mornye.app import MornyeAPI


@pytest.fixture
def opened(monkeypatch):
    calls: list = []
    monkeypatch.setattr(app_module.subprocess, "Popen", lambda args: calls.append(args))
    return calls


def test_a_folder_is_shown(tmp_path, opened):
    res = MornyeAPI().reveal_in_folder(str(tmp_path))
    assert res == {"ok": True}
    assert str(tmp_path) in " ".join(opened[0])
    if sys.platform == "darwin":
        assert opened[0][:2] == ["open", "-R"]


def test_a_music_file_is_still_shown(tmp_path, opened):
    song = tmp_path / "a.flac"
    song.write_bytes(b"x")
    assert MornyeAPI().reveal_in_folder(str(song)) == {"ok": True}
    assert opened


def test_other_files_and_missing_paths_are_refused(tmp_path, opened):
    script = tmp_path / "run.sh"
    script.write_text("echo hi")
    assert MornyeAPI().reveal_in_folder(str(script))["ok"] is False
    assert MornyeAPI().reveal_in_folder(str(tmp_path / "gone"))["ok"] is False
    assert MornyeAPI().reveal_in_folder("relative/dir")["ok"] is False
    assert opened == []
