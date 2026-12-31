"""Lyrics for several songs at once (api_mixins/bulk_lyrics.py)."""

from __future__ import annotations

import os
import subprocess
import sys
import threading
from pathlib import Path

import pytest
from mutagen.id3 import APIC, ID3, TALB, TIT2, TPE1

from mornye.api_mixins import bulk_lyrics
from mornye.core import db, edit_history, player_library, upkeep
from mornye.core.paths import inside_roots
from mornye.core.tagger import read_embedded_tags


def _song(path, title="Song"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"")
    tags = ID3()
    tags.add(TIT2(encoding=3, text=title))
    tags.add(TPE1(encoding=3, text="Artist"))
    tags.add(TALB(encoding=3, text="Album"))
    tags.save(path)
    return str(path)


class _Api(bulk_lyrics.BulkLyricsMixin):
    def __init__(self, owner, root):
        self.owner, self.root, self.events = owner, root, []

    def load_settings(self):
        return {}

    def log(self, *args):
        pass

    def _push(self, name, state):
        self.events.append((name, state))

    def _is_approved_path(self, path):
        return inside_roots(path, [self.root])

    def run(self, paths):
        assert self.start_find_lyrics(paths) == {"status": "ok", "started": True}
        run = bulk_lyrics._runs.get(self.owner)
        if run:
            run[1].join(30)
        return self.events[-1][1]


@pytest.fixture(autouse=True)
def _open_again():
    """Closing (an app torn down in this process) lasts for the process."""
    bulk_lyrics._deadline = None
    yield
    bulk_lyrics._deadline = None


@pytest.fixture
def looked_up(monkeypatch):
    titles = []

    async def fetch(track_name, **kwargs):
        titles.append(track_name)
        return ("", "") if track_name == "Unknown" else ("[00:01.00]La", "lrclib")

    monkeypatch.setattr("mornye.core.lyrics.fetch_lyrics_async", fetch)
    return titles


def test_lyrics_are_written_recorded_and_the_rest_left_alone(tmp_path, looked_up):
    music = tmp_path / "music"
    new = _song(music / "new.mp3", "New")
    unknown = _song(music / "unknown.mp3", "Unknown")
    beside = _song(music / "beside.mp3", "Beside")
    (music / "beside.lrc").write_text("[00:01.00]Already")
    outside = _song(tmp_path / "other" / "outside.mp3", "Outside")
    st = (music / "new.mp3").stat()
    player_library.store([(new, st.st_mtime_ns, st.st_size, {"path": new, "added": 5})])

    api = _Api("", music)
    state = api.run(
        [new, unknown, beside, outside, "phone://x", "smb://h/s/a.mp3"]
        + [str(music / "a.cue#track-1")]
    )

    assert sorted(looked_up) == ["New", "Unknown"]
    assert (state["found"], state["not_found"], state["skipped"]) == (1, 1, 5)
    assert state["running"] is False and state["done"] == 7
    assert read_embedded_tags(new).lyrics == "[00:01.00]La"
    assert not read_embedded_tags(outside).lyrics
    (entry,) = edit_history.entries("", new)
    assert entry["source"] == "Find lyrics"
    stored = player_library.stored_rows([str(music)])[new]
    assert stored.row["added"] == 5 and stored.row["title"] == "New"
    (song,) = [s for s in upkeep.songs(lambda p: p == new)]
    assert song.checked and song.has_lyrics
    edit_history.undo("", entry["id"])
    assert not read_embedded_tags(new).lyrics
    db.close_thread_connection()


def test_one_run_per_account_and_cancel_stops_before_writing(tmp_path, monkeypatch):
    music = tmp_path / "music"
    path = _song(music / "a.mp3")
    asked, release = threading.Event(), threading.Event()

    async def fetch(**kwargs):
        import asyncio

        asked.set()
        await asyncio.to_thread(release.wait, 10)
        return "[00:01.00]La", "lrclib"

    monkeypatch.setattr("mornye.core.lyrics.fetch_lyrics_async", fetch)
    alice, bob = _Api("alice", music), _Api("bob", tmp_path / "bob")

    assert alice.start_find_lyrics([path])["started"] is True
    thread = bulk_lyrics._runs["alice"][1]
    assert asked.wait(10)
    assert alice.start_find_lyrics([path])["started"] is False
    # Another account neither cancels this run nor may write the file.
    assert bob.cancel_find_lyrics()["cancelled"] is False
    assert bob.run([path])["skipped"] == 1
    assert alice.cancel_find_lyrics()["cancelled"] is True
    release.set()
    thread.join(10)

    assert alice.events[-1][1]["cancelled"] is True
    assert alice.events[-1][1]["found"] == 0
    assert not read_embedded_tags(path).lyrics


def test_a_run_stops_at_so_many_written_and_says_how_many_it_did_not_reach(
    tmp_path, monkeypatch, looked_up
):
    monkeypatch.setattr(bulk_lyrics, "MAX_WRITTEN", 2)
    music = tmp_path / "music"
    paths = [_song(music / f"{n}.mp3", f"S{n}") for n in range(8)]
    api = _Api("", music)

    state = api.run(paths)

    assert state["found"] == 2 and state["left"] == 6
    assert [bool(read_embedded_tags(p).lyrics) for p in paths].count(True) == 2
    # Running it again goes on; the ones done use up no places.
    again = api.run(paths)
    assert (again["found"], again["skipped"]) == (2, 2)
    assert bulk_lyrics.MAX_WRITTEN == 2
    assert [bool(read_embedded_tags(p).lyrics) for p in paths].count(True) == 4


def test_songs_not_found_do_not_use_up_places(tmp_path, monkeypatch, looked_up):
    monkeypatch.setattr(bulk_lyrics, "MAX_WRITTEN", 2)
    music = tmp_path / "music"
    missing = [_song(music / f"u{n}.mp3", "Unknown") for n in range(6)]
    later = [_song(music / f"{n}.mp3", f"S{n}") for n in range(2)]

    state = _Api("", music).run(missing + later)

    assert (state["found"], state["not_found"], state["left"]) == (2, 6, 0)
    assert all(read_embedded_tags(p).lyrics for p in later)


#: A process that ends (the window closed, or Ctrl+C) while a file is written
#: and many songs still wait.
_CHILD = """
import asyncio, sys, threading
from pathlib import Path
from mornye.api_mixins import bulk_lyrics
from mornye.core import tag_editor
from test_bulk_lyrics import _Api, _song

music = Path(sys.argv[1])
paths = [_song(music / f"{n}.mp3", f"S{n}") for n in range(60)]
writing = threading.Event()
real = tag_editor.save_file_tags_async

async def slow_save(path, edits, **kwargs):
    print("start", flush=True)
    writing.set()
    await asyncio.sleep(1)
    await real(path, edits, **kwargs)  # uses asyncio.to_thread
    print("done", flush=True)

async def fetch(**kwargs):
    await asyncio.sleep(0 if kwargs["track_name"] == "S0" else 2)
    return "[00:01.00]La", "lrclib"

tag_editor.save_file_tags_async = slow_save
import mornye.core.lyrics
mornye.core.lyrics.fetch_lyrics_async = fetch
_Api("", music).start_find_lyrics(paths)
assert writing.wait(20)
if sys.argv[2] == "ctrl-c":
    raise KeyboardInterrupt
"""


@pytest.mark.parametrize("how", ["closed", "ctrl-c"])
def test_the_process_ends_promptly_and_finishes_the_write(tmp_path, how):
    # 60 songs of 2 s, three at a time, would take 40 s.
    child = _run_child(_CHILD, tmp_path, how)

    assert (child.returncode != 0) == (how == "ctrl-c"), child.stderr
    out = child.stdout.split()
    assert out.count("start") == out.count("done") >= 1, child.stderr
    assert read_embedded_tags(tmp_path / "music" / "0.mp3").lyrics


def test_shared_covers_survive_pruning_and_a_failing_history_is_not_a_failure(
    tmp_path, monkeypatch, looked_up
):
    music = tmp_path / "music"
    paths = []
    for n in range(12):
        path = _song(music / f"{n}.mp3", f"S{n}")
        tags = ID3(path)
        cover = b"\xff\xd8\xff" + f"cover{n // 6}".encode() * 1000
        tags.add(APIC(encoding=3, mime="image/jpeg", type=3, data=cover))
        tags.save(path)
        paths.append(path)
    monkeypatch.setattr(edit_history, "MAX_ENTRIES", 4)

    assert _Api("covers", music).run(paths)["found"] == 12
    kept = edit_history.entries("covers")
    assert len(kept) == 4
    for entry in kept:
        edit_history.undo("covers", entry["id"])

    def full(data):
        raise OSError("disk full")

    monkeypatch.setattr(edit_history, "_store_cover", full)
    new = _song(music / "new.mp3", "New")
    state = _Api("covers", music).run([new])
    assert (state["found"], state["failed"]) == (1, 0)


def test_the_close_button_waits_before_it_ends_the_process(monkeypatch):
    from mornye.app import MornyeAPI

    calls = []
    monkeypatch.setattr(bulk_lyrics, "stop_all", lambda: calls.append("stop_all"))
    monkeypatch.setattr("mornye.app.os._exit", lambda code: calls.append("exit"))
    api = MornyeAPI.__new__(MornyeAPI)
    api._window = None

    api.Quit()

    assert calls == ["stop_all", "exit"]


def test_nothing_starts_once_closing(tmp_path, looked_up):
    path = _song(tmp_path / "music" / "a.mp3")
    assert bulk_lyrics.stop_all() is True

    api = _Api("", tmp_path / "music")

    assert api.start_find_lyrics([path])["status"] == "error"
    assert not looked_up and not api.events


@pytest.mark.parametrize(
    ("failing", "outcome"),
    [(["lrclib", "apple"], "unavailable"), (["apple"], "not_found"), ([], "not_found")],
)
def test_unavailable_services_are_not_a_song_not_found(
    tmp_path, monkeypatch, failing, outcome
):
    async def fetch(errors, **kwargs):
        errors.extend(failing)
        return "", ""

    class _Both(_Api):
        def load_settings(self):
            return {"lyrics_providers": ["apple", "lrclib", "spotify"]}

    monkeypatch.setattr("mornye.core.lyrics.fetch_lyrics_async", fetch)
    path = _song(tmp_path / "music" / "a.mp3")

    assert _Both("", tmp_path / "music").run([path])[outcome] == 1


#: A write that never ends (a share that stopped answering).
_STALLED = """
import asyncio, sys, threading, time
from pathlib import Path
from mornye.api_mixins import bulk_lyrics
from mornye.core import tag_editor
from test_bulk_lyrics import _Api, _song

bulk_lyrics.STOP_WAIT_S = 1
path = _song(Path(sys.argv[1]) / "a.mp3")
writing = threading.Event()

def hang():
    writing.set()
    time.sleep(600)

async def stalled_save(path, edits, **kwargs):
    await asyncio.to_thread(hang)

async def fetch(**kwargs):
    return "[00:01.00]La", "lrclib"

tag_editor.save_file_tags_async = stalled_save
import mornye.core.lyrics
mornye.core.lyrics.fetch_lyrics_async = fetch
_Api("", Path(sys.argv[1])).start_find_lyrics([path])
assert writing.wait(20)
"""


def test_a_stalled_write_does_not_keep_the_process_open(tmp_path):
    child = _run_child(_STALLED, tmp_path)

    assert child.returncode == 0, child.stderr
    assert "closing anyway" in child.stderr


def _run_child(code, tmp_path, *args):
    tests = Path(__file__).parent
    env = {
        **os.environ,
        "MORNYE_DATA_DIR": str(tmp_path / "data"),
        "PYTHONPATH": os.pathsep.join([str(tests.parent), str(tests)]),
    }
    env.pop("MORNYE_DB_PATH", None)
    return subprocess.run(
        [sys.executable, "-c", code, str(tmp_path / "music"), *args],
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )
