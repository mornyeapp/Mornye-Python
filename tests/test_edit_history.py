from __future__ import annotations

import asyncio
import base64
import io
import struct
from pathlib import Path

import pytest
from PIL import Image

from mornye.api_mixins.library_tools import LibraryToolsMixin
from mornye.core import edit_history, tag_editor
from mornye.webapp import ALLOWED_METHODS


@pytest.fixture(autouse=True)
def _data(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MORNYE_DATA_DIR", str(tmp_path / "data"))


def _flac(path: Path, **tags: str) -> Path:
    """A FLAC with a STREAMINFO block and no audio: enough to tag."""
    info = struct.pack(">HH", 4096, 4096) + b"\x00" * 6
    packed = (44100 << 44) | (1 << 41) | (15 << 36)
    info += packed.to_bytes(8, "big") + b"\x00" * 16
    path.write_bytes(b"fLaC" + bytes([0x80]) + len(info).to_bytes(3, "big") + info)
    if tags:
        asyncio.run(tag_editor.save_file_tags_async(path, tags, backup=False))
    return path


def _jpeg(color: str) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (8, 8), color).save(out, format="JPEG")
    return out.getvalue()


class _Api(LibraryToolsMixin):
    owner = ""

    def __init__(self, root: Path) -> None:
        self.download_dir = str(root)
        self.logged: list[str] = []

    def log(self, msg: str, kind: str = "") -> None:
        self.logged.append(msg)


def _data_url(data: bytes) -> str:
    return "data:image/jpeg;base64," + base64.b64encode(data).decode()


def test_an_edit_is_recorded_and_undone_exactly(tmp_path: Path):
    song = _flac(tmp_path / "song.flac", TITLE="Old", ARTIST="Band", MOOD="calm")
    api = _Api(tmp_path)
    answer = api.save_file_tags(
        str(song),
        {"TITLE": "New", "GENRE": "Jazz"},
        lyrics="la la",
        cover_data_url=_data_url(_jpeg("red")),
    )
    assert answer["status"] == "ok" and answer["edit_id"]

    [edit] = api.get_library_edits()["edits"]
    assert edit["source"] == "Tag editor" and edit["can_undo"]
    assert edit["summary"] == "Title, Genre, Lyrics, Cover"
    title = next(c for c in edit["changes"] if c["field"] == "Title")
    assert (title["before"], title["after"]) == ("Old", "New")

    assert api.undo_library_edit(edit["id"])["status"] == "ok"
    back = tag_editor.read_file_tags(song)
    assert back.tags == {"TITLE": "Old", "ARTIST": "Band", "MOOD": "calm"}
    assert back.lyrics == "" and back.cover is None
    [edit] = api.get_library_edits()["edits"]
    assert edit["undone"] and not edit["can_undo"]
    assert api.undo_library_edit(edit["id"])["status"] == "error"


def test_the_cover_comes_back_byte_for_byte(tmp_path: Path):
    song = _flac(tmp_path / "song.flac", TITLE="T")
    blue = _jpeg("blue")
    asyncio.run(tag_editor.restore_file_tags_async(song, {"TITLE": "T"}, "", blue))
    api = _Api(tmp_path)
    api.save_file_tags(str(song), {}, cover_data_url=_data_url(_jpeg("green")))
    [edit] = api.get_library_edits()["edits"]
    assert [c["field"] for c in edit["changes"]] == ["Cover"]
    api.undo_library_edit(edit["id"])
    assert tag_editor.read_file_tags(song).cover == blue


def test_edits_are_undone_newest_first(tmp_path: Path):
    song = _flac(tmp_path / "song.flac", TITLE="One")
    api = _Api(tmp_path)
    first = api.save_file_tags(str(song), {"TITLE": "Two"})["edit_id"]
    second = api.save_file_tags(str(song), {"TITLE": "Three"})["edit_id"]

    edits = {e["id"]: e for e in api.get_library_edits(str(song))["edits"]}
    assert not edits[first]["can_undo"]
    assert edits[first]["blocked"] == "Undo the later change to this file first."
    assert api.undo_library_edit(first)["status"] == "error"

    assert api.undo_library_edit(second)["status"] == "ok"
    assert tag_editor.read_file_tags(song).tags["TITLE"] == "Two"
    assert api.undo_library_edit(first)["status"] == "ok"
    assert tag_editor.read_file_tags(song).tags["TITLE"] == "One"


def test_a_file_changed_since_is_not_undone(tmp_path: Path):
    song = _flac(tmp_path / "song.flac", TITLE="One")
    api = _Api(tmp_path)
    edit_id = api.save_file_tags(str(song), {"TITLE": "Two"})["edit_id"]
    # Another program writes the file afterwards.
    asyncio.run(tag_editor.save_file_tags_async(song, {"TITLE": "Elsewhere"}))
    [edit] = api.get_library_edits()["edits"]
    assert edit["blocked"] == "The file changed after this edit."
    answer = api.undo_library_edit(edit_id)
    assert answer["status"] == "error" and "changed" in answer["error"]
    assert tag_editor.read_file_tags(song).tags["TITLE"] == "Elsewhere"


def test_nothing_changed_is_not_recorded(tmp_path: Path):
    song = _flac(tmp_path / "song.flac", TITLE="Same")
    answer = _Api(tmp_path).save_file_tags(str(song), {"TITLE": "Same"})
    assert answer["status"] == "ok" and answer["edit_id"] is None
    assert _Api(tmp_path).get_library_edits()["edits"] == []


def test_the_history_is_per_account_and_bounded(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(edit_history, "MAX_ENTRIES", 2)
    song = _flac(tmp_path / "song.flac", TITLE="0")
    for n in range(1, 4):
        before = edit_history.capture(song)
        asyncio.run(tag_editor.save_file_tags_async(song, {"TITLE": str(n)}))
        edit_history.record("alice", song, "Tag editor", before)
    kept = edit_history.entries("alice")
    assert [e["changes"][0]["after"] for e in kept] == ["3", "2"]
    assert edit_history.entries("bob") == []
    with pytest.raises(edit_history.UndoError):
        edit_history.undo("bob", kept[0]["id"])


def test_unused_covers_are_forgotten(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(edit_history, "MAX_ENTRIES", 1)
    song = _flac(tmp_path / "song.flac", TITLE="T")
    api = _Api(tmp_path)
    for color in ("red", "green", "blue"):
        api.save_file_tags(str(song), {}, cover_data_url=_data_url(_jpeg(color)))
    kept = {p.name for p in edit_history.covers_dir().iterdir()}
    assert len(kept) == 2  # the one edit left: its cover before and after


def test_the_methods_reach_the_page():
    assert {"get_library_edits", "undo_library_edit"} <= ALLOWED_METHODS


def test_a_save_sends_back_the_song_as_the_library_reads_it(tmp_path: Path):
    song = _flac(tmp_path / "song.flac", TITLE="Old", ARTIST="Band")
    answer = _Api(tmp_path).save_file_tags(
        str(song), {"TITLE": "New", "GENRE": "Jazz", "DATE": "1999"}
    )
    row = answer["row"]
    assert row["path"] == str(song)
    assert (row["title"], row["artist"], row["genre"], row["year"]) == (
        "New",
        "Band",
        "Jazz",
        "1999",
    )
