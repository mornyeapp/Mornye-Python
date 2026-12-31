"""The same tags written into several songs (api_mixins/bulk_tags.py)."""

from __future__ import annotations

import asyncio
import base64
import io
import threading
import time
from pathlib import Path

import pytest
from PIL import Image

from mornye.api_mixins import bulk_lyrics, bulk_tags
from mornye.api_mixins.library_tools import LibraryToolsMixin
from mornye.core import db, edit_history, personal_home, player_library, subsonic
from mornye.core import tag_editor, tag_lock
from mornye.core.library_scan import read_track_row
from mornye.core.paths import inside_roots
from mornye.webapp import ALLOWED_METHODS
from test_bulk_lyrics import _CHILD, _run_child, _song
from test_tag_editor_preserve import _jpeg, _make, _native

GREEN = "data:image/jpeg;base64," + base64.b64encode(_jpeg("green")).decode()


class _Api(bulk_tags.BulkTagsMixin, bulk_lyrics.BulkLyricsMixin):
    def __init__(self, owner, root):
        self.owner, self.root, self.events = owner, Path(root), []
        self.download_dir = str(root)

    def load_settings(self):
        return {}

    def log(self, *args):
        pass

    def _push(self, name, state):
        self.events.append((name, state))

    def _is_approved_path(self, path):
        return inside_roots(path, [self.root])

    def wait(self):
        run = bulk_lyrics._runs.get(self.owner)
        if run:
            run[1].join(30)
        return self.events[-1][1]

    def run(self, paths, edits, cover="", playing=""):
        started = self.start_bulk_tag_edit(paths, edits, cover, playing)
        assert started == {"status": "ok", "started": True}, started
        return self.wait()


class _Editor(_Api):
    """With the single editor and its Undo too."""

    save_file_tags = LibraryToolsMixin.save_file_tags
    _save_tags_locked = LibraryToolsMixin._save_tags_locked
    undo_library_edit = LibraryToolsMixin.undo_library_edit

    def __init__(self, owner, root):
        super().__init__(owner, root)
        self._library_thumb_cache = {}


@pytest.fixture(autouse=True)
def _env(tmp_path, monkeypatch):
    monkeypatch.setenv("MORNYE_DATA_DIR", str(tmp_path / "data"))
    bulk_lyrics._deadline = None
    yield
    bulk_lyrics._deadline = None
    db.close_thread_connection()


def _store(*paths):
    for path in paths:
        st = Path(path).stat()
        player_library.store(
            [(str(path), st.st_mtime_ns, st.st_size, read_track_row(Path(path)))]
        )


def _tags(path):
    return tag_editor.read_file_tags(path).tags


FORMATS = ["v24.mp3", "song.flac", "song.m4a", "song.opus", "song.wav"]


@pytest.mark.parametrize("name", FORMATS)
def test_one_field_changes_and_everything_else_survives(tmp_path, name):
    song = _make(tmp_path, name)
    asyncio.run(tag_editor.save_file_tags_async(song, {}, lyrics="la la"))
    before, read = _native(song), tag_editor.read_file_tags(song)
    api = _Api("", tmp_path)

    state = api.run([str(song)], {"ALBUM": "New", "GENRE": "  "})

    assert state["written"] == 1, state
    after = _native(song)
    gone = [e for e in before if e not in after]
    came = [e for e in after if e not in before]
    assert len(gone) == len(came) == 1 and "New" in came[0], (gone, came)
    now = tag_editor.read_file_tags(song)
    assert (now.lyrics, now.cover, now.multi.get("GENRE")) == (
        read.lyrics,
        read.cover,
        read.multi.get("GENRE"),
    )

    # Clear removes that field and no other; the same values again do nothing.
    assert api.run([str(song)], {"ALBUM": "New"})["unchanged"] == 1
    state = api.run([str(song)], {"ALBUM": None})
    assert state["written"] == 1
    assert [e for e in _native(song) if e not in after] == []
    assert len([e for e in after if e not in _native(song)]) == 1
    assert "ALBUM" not in _tags(song)


@pytest.mark.parametrize(
    "edits", [{"TITLE": "x"}, {"ISRC": "x"}, {"TRACKNUMBER": "1"}, {}, {"ARTIST": ""}]
)
def test_other_fields_and_empty_edits_are_refused(tmp_path, edits):
    song = _song(tmp_path / "a.mp3")
    before = Path(song).read_bytes()

    result = _Api("", tmp_path).start_bulk_tag_edit([song], edits)

    assert result["status"] == "error"
    assert Path(song).read_bytes() == before
    assert {"start_bulk_tag_edit", "start_bulk_tag_undo", "cancel_bulk_tag_edit"} <= (
        set(ALLOWED_METHODS)
    )


def test_skipped_failed_cover_and_the_playing_song(tmp_path):
    music = tmp_path / "music"
    good = _song(music / "good.mp3")
    playing = _song(music / "playing.mp3")
    broken = music / "broken.flac"
    broken.write_bytes(b"not a flac")
    other = _song(tmp_path / "bob" / "other.mp3")
    before = Path(other).read_bytes()
    api = _Api("alice", music)

    state = api.run(
        [str(broken), good, playing, other, "phone://x", "smb://h/s/a.mp3"]
        + [str(music / "a.cue#track-1")],
        {"GENRE": "Jazz"},
        GREEN,
        playing,
    )

    assert (state["written"], state["failed"], state["skipped"]) == (1, 1, 5)
    assert state["failed_names"] == ["broken.flac"] and state["playing_skipped"]
    assert _tags(good)["GENRE"] == "Jazz"
    assert tag_editor.read_file_tags(good).cover
    assert "GENRE" not in _tags(playing)
    assert Path(other).read_bytes() == before
    assert len(state["ids"]) == 1


def test_a_run_stops_at_the_cap(tmp_path, monkeypatch):
    monkeypatch.setattr(bulk_tags, "MAX_WRITTEN", 2)
    paths = [_song(tmp_path / f"{n}.mp3") for n in range(4)]

    state = _Api("", tmp_path).run(paths, {"GENRE": "Jazz"})

    assert (state["written"], state["left"]) == (2, 2)


def test_undo_all_skips_files_changed_since(tmp_path):
    paths = [_song(tmp_path / f"{n}.mp3") for n in range(3)]
    _store(*paths)
    api = _Api("", tmp_path)
    ids = api.run(paths, {"ARTIST": "New"})["ids"]
    asyncio.run(tag_editor.save_file_tags_async(paths[0], {"GENRE": "Changed since"}))

    assert api.start_bulk_tag_undo(ids, paths[1])["started"]
    state = api.wait()

    assert (state["written"], state["skipped"], state["undo"]) == (1, 2, True)
    assert [_tags(p)["ARTIST"] for p in paths] == ["New", "New", "Artist"]
    assert state["rows"][0]["artist"] == "Artist"
    # Nobody else's history is undone.
    assert _Api("bob", tmp_path / "bob").start_bulk_tag_undo(ids)["started"]


def test_cancel_and_one_job_at_a_time(tmp_path, monkeypatch):
    paths = [_song(tmp_path / f"{n}.mp3") for n in range(3)]
    writing, release = threading.Event(), threading.Event()
    real = tag_editor.save_file_tags_async

    async def slow(*args, **kwargs):
        writing.set()
        await asyncio.to_thread(release.wait, 10)
        await real(*args, **kwargs)

    monkeypatch.setattr(tag_editor, "save_file_tags_async", slow)
    api = _Api("", tmp_path)
    assert api.start_bulk_tag_edit(paths, {"GENRE": "Jazz"})["started"]
    thread = bulk_lyrics._runs[""][1]
    assert writing.wait(10)

    assert api.start_bulk_tag_edit(paths, {"GENRE": "Pop"})["started"] is False
    lyrics = api.start_find_lyrics(paths)
    assert lyrics["status"] == "error" and "Tags" in lyrics["error"]
    assert api.cancel_find_lyrics()["cancelled"] is False
    assert api.cancel_bulk_tag_edit()["cancelled"] is True
    release.set()
    thread.join(10)

    state = api.events[-1][1]
    assert (state["written"], state["left"], state["cancelled"]) == (1, 2, True)


def test_tags_wait_for_a_lyrics_run(tmp_path, monkeypatch):
    song = _song(tmp_path / "a.mp3")
    asked, release = threading.Event(), threading.Event()

    async def fetch(**kwargs):
        asked.set()
        await asyncio.to_thread(release.wait, 10)
        return "", ""

    monkeypatch.setattr("mornye.core.lyrics.fetch_lyrics_async", fetch)
    api = _Api("", tmp_path)
    api.start_find_lyrics([song])
    thread = bulk_lyrics._runs[""][1]
    assert asked.wait(10)

    result = api.start_bulk_tag_edit([song], {"GENRE": "Jazz"})

    assert result["status"] == "error" and "Lyrics" in result["error"]
    release.set()
    thread.join(10)


def test_the_process_ends_after_the_write_in_progress(tmp_path):
    code = _CHILD.replace(
        '_Api("", music).start_find_lyrics(paths)',
        "from test_bulk_tags import _Api as Tags\n"
        'Tags("", music).start_bulk_tag_edit(paths, {"GENRE": "Jazz"})',
    )

    child = _run_child(code, tmp_path, "closed")

    out = child.stdout.split()
    assert child.returncode == 0, child.stderr
    assert out.count("start") == out.count("done") >= 1, child.stderr
    assert _tags(tmp_path / "music" / "0.mp3")["GENRE"] == "Jazz"


def test_the_home_pin_and_star_follow_a_whole_album(tmp_path):
    paths = [_song(tmp_path / f"{n}.mp3") for n in range(2)]
    _store(*paths)
    pin = {"kind": "album", "id": "artist /// album", "title": "Album"}
    personal_home.add_pin("", pin)
    old = subsonic.album_id_of(read_track_row(Path(paths[0])))
    subsonic.set_starred("me", [old], True)
    api = _Api("", tmp_path)

    api.run(paths[:1], {"ALBUM": "Part"})
    assert personal_home.load_pins("")[0]["id"] == "artist /// album"
    assert old in subsonic.starred("me")
    api.run(paths[:1], {"ALBUM": "Album"})

    api.run(paths, {"ALBUM": "Renamed", "ALBUMARTIST": "Band"})

    (moved,) = personal_home.load_pins("")
    assert (moved["id"], moved["title"]) == ("band /// renamed", "Renamed")
    new = subsonic.album_id_of(read_track_row(Path(paths[0])))
    assert list(subsonic.starred("me")) == [new]
    assert edit_history.entries("", paths[0])[0]["source"] == "Edit tags"


def _slow_merge(monkeypatch):
    """Makes two unlocked writes of a file overlap for certain."""
    real = tag_editor.merge_native_tags

    def merge(*args):
        time.sleep(0.3)
        real(*args)

    monkeypatch.setattr(tag_editor, "merge_native_tags", merge)


@pytest.mark.parametrize("second", ["bulk", "editor"])
def test_two_accounts_writing_one_file_lose_nothing(tmp_path, monkeypatch, second):
    song = _song(tmp_path / "a.mp3")
    _slow_merge(monkeypatch)
    alice, bob = _Api("alice", tmp_path), _Editor("bob", tmp_path)

    alice.start_bulk_tag_edit([song], {"GENRE": "Jazz"})
    if second == "bulk":
        bob.run([song], {"COMPOSER": "Bach"})
    else:
        assert bob.save_file_tags(song, {"COMPOSER": "Bach"})["status"] == "ok"
    alice.wait()

    assert (_tags(song)["GENRE"], _tags(song)["COMPOSER"]) == ("Jazz", "Bach")


@pytest.mark.parametrize("writer", ["bulk", "lyrics", "editor", "undo"])
def test_every_writer_waits_for_the_file_it_writes_only(tmp_path, monkeypatch, writer):
    async def fetch(**kwargs):
        return "[00:01.00]La", "lrclib"

    monkeypatch.setattr("mornye.core.lyrics.fetch_lyrics_async", fetch)
    song = _song(tmp_path / "a.mp3")
    other = _song(tmp_path / "b.mp3")
    api = _Editor("", tmp_path)
    edit = api.save_file_tags(song, {"GENRE": "Jazz"})["edit_id"]
    before = Path(song).read_bytes()
    write = {
        "bulk": lambda: api.run([song], {"COMPOSER": "Bach"}),
        "lyrics": lambda: (api.start_find_lyrics([song]), api.wait()),
        "editor": lambda: api.save_file_tags(song, {"COMPOSER": "Bach"}),
        "undo": lambda: api.undo_library_edit(edit),
    }[writer]

    with tag_lock.file_lock(song):
        thread = threading.Thread(target=write, daemon=True)
        thread.start()
        thread.join(0.5)
        assert thread.is_alive() and Path(song).read_bytes() == before
        assert api.save_file_tags(other, {"COMPOSER": "x"})["status"] == "ok"
    thread.join(10)

    assert Path(song).read_bytes() != before
    assert not tag_lock._locks


def test_a_cancelled_wait_for_a_busy_file_ends_the_run(tmp_path):
    song = _song(tmp_path / "a.mp3")
    api = _Api("", tmp_path)
    with tag_lock.file_lock(song):
        api.start_bulk_tag_edit([song], {"GENRE": "Jazz"})
        time.sleep(0.2)
        api.cancel_bulk_tag_edit()
        state = api.wait()
    assert state["cancelled"] and not state["written"]


@pytest.mark.parametrize("second", ["tags", "lyrics"])
def test_a_cancelled_run_still_says_how_it_ended(tmp_path, monkeypatch, second):
    async def fetch(**kwargs):
        return "", ""

    monkeypatch.setattr("mornye.core.lyrics.fetch_lyrics_async", fetch)
    song = _song(tmp_path / "a.mp3")
    writing, release = threading.Event(), threading.Event()
    real = tag_editor.save_file_tags_async

    async def slow(*args, **kwargs):
        writing.set()
        await asyncio.to_thread(release.wait, 10)
        await real(*args, **kwargs)

    monkeypatch.setattr(tag_editor, "save_file_tags_async", slow)
    api = _Api("", tmp_path)
    api.start_bulk_tag_edit([song], {"GENRE": "Jazz"})
    first = bulk_lyrics._runs[""][1]
    assert writing.wait(10)
    api.cancel_bulk_tag_edit()
    if second == "tags":
        api.start_bulk_tag_edit([song], {"GENRE": "Pop"})
    else:
        api.start_find_lyrics([song])
    later = bulk_lyrics._runs[""][1]
    release.set()
    first.join(10)
    later.join(10)

    ends = [s for n, s in api.events if "tags" in n and not s["running"]]
    assert ends[0]["ids"] and ends[0]["cancelled"]
    if second == "tags":
        assert len({s["run"] for s in ends}) == 2


def test_a_cancelled_lyrics_run_ends_before_a_tag_run(tmp_path, monkeypatch):
    song = _song(tmp_path / "a.mp3")
    asked, release = threading.Event(), threading.Event()

    async def fetch(**kwargs):
        asked.set()
        await asyncio.to_thread(release.wait, 10)
        return "", ""

    monkeypatch.setattr("mornye.core.lyrics.fetch_lyrics_async", fetch)
    api = _Api("", tmp_path)
    api.start_find_lyrics([song])
    assert asked.wait(10)
    api.cancel_find_lyrics()
    api.start_bulk_tag_edit([song], {"GENRE": "Jazz"})
    later = bulk_lyrics._runs[""][1]
    release.set()
    later.join(10)

    assert any("lyrics" in n and not s["running"] for n, s in api.events)


def test_merging_into_an_album_that_exists_moves_no_pin_or_star(tmp_path):
    paths = [_song(tmp_path / f"{n}.mp3") for n in range(2)]
    there = _song(tmp_path / "there.mp3")
    asyncio.run(tag_editor.save_file_tags_async(there, {"ALBUM": "Other"}))
    _store(*paths, there)
    pin = {"kind": "album", "id": "artist /// album", "title": "Album"}
    personal_home.add_pin("", pin)
    old = subsonic.album_id_of(read_track_row(Path(paths[0])))
    subsonic.set_starred("me", [old], True)

    _Api("", tmp_path).run(paths, {"ALBUM": "Other"})

    assert personal_home.load_pins("")[0]["id"] == "artist /// album"
    assert list(subsonic.starred("me")) == [old]


def test_a_decompression_bomb_is_a_clean_error(tmp_path, monkeypatch):
    song = _song(tmp_path / "a.mp3")
    out = io.BytesIO()
    Image.new("RGB", (8, 8)).save(out, format="PNG")
    monkeypatch.setattr(Image, "MAX_IMAGE_PIXELS", 10)
    cover = "data:image/png;base64," + base64.b64encode(out.getvalue()).decode()

    result = _Api("", tmp_path).start_bulk_tag_edit([song], {}, cover)

    assert result == {"status": "error", "error": "The cover image is not valid"}
