"""Fix Local Files is one writer among the others of a file
(core/tag_lock.py): the tag editor, bulk tags, bulk lyrics and undo."""

from __future__ import annotations

import asyncio
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest
from test_local_uncensor import CENSORED, OPEN, _Api, _song
from test_tag_editor_preserve import FRONT, _jpeg, _make

from mornye.core import (
    edit_history,
    local_autofix,
    local_processor,
    lyrics,
    tag_editor,
    tag_lock,
)
from mornye.core.local_uncensor import restore_file_async

NAMES = ["v24.mp3", "v23.mp3", "song.flac", "song.m4a", "song.opus", "song.wma"]
MATCH = {
    "id": "1",
    "title": "Right",
    "artists": "One",
    "album": "Old",
    "album_artist": "One",
}


@pytest.fixture(autouse=True)
def lookup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """No network; `during` runs in the middle of either lookup."""
    monkeypatch.setenv("MORNYE_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(lyrics, "get_cached_response", lambda *a, **k: None)
    monkeypatch.setattr(lyrics, "put_cached_response", lambda *a, **k: None)
    hooks: dict[str, Any] = {"during": lambda: None}

    async def musicbrainz(_metadata: Any, opts: Any) -> Any:
        await asyncio.to_thread(hooks["during"])
        return opts

    async def no_enrichment(**_k: Any) -> Any:
        raise OSError("offline")

    async def no_lyrics(**_k: Any) -> tuple[str, str]:
        return "", ""

    async def words(_ctx: Any) -> str:
        await asyncio.to_thread(hooks["during"])
        return OPEN

    monkeypatch.setattr(local_processor, "_with_musicbrainz_tags", musicbrainz)
    monkeypatch.setattr(
        "mornye.core.metadata_enrichment.enrich_metadata_async", no_enrichment
    )
    monkeypatch.setattr(lyrics, "fetch_lyrics_async", no_lyrics)
    monkeypatch.setattr(lyrics, "_PROVIDER_MAP", {"lrclib": words})
    return hooks


def _free(path: Path) -> bool:
    """Whether another thread could write `path` right now."""
    answers: list[bool] = []

    def attempt() -> None:
        now = threading.Event()
        now.set()
        with tag_lock.file_lock(path, now) as held:
            answers.append(held)

    thread = threading.Thread(target=attempt)
    thread.start()
    thread.join()
    return answers[0]


def _edit(path: Path, tags: dict[str, str], **kwargs: Any) -> None:
    """What the tag editor does, which must not have to wait."""
    assert _free(path)
    with tag_lock.file_lock(path):
        asyncio.run(tag_editor.save_file_tags_async(path, tags, **kwargs))


def _fix(api: _Api, path: Path, remember: bool = False) -> dict:
    api._apply_local_tags_thread(
        [{"file_path": str(path), "metadata": MATCH}], remember
    )
    [(payload,)] = [a for n, a in api.pushed if n == "app_local_apply_finished"]
    [result] = payload["results"]
    return result


def test_a_failed_retag_keeps_an_edit_made_during_the_lookup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, lookup: dict[str, Any]
):
    song = _make(tmp_path, "song.flac")
    lookup["during"] = lambda: _edit(song, {"COMPOSER": "Bach"})

    async def half_written(path: Path, *_a: Any) -> None:
        path.write_bytes(b"half")
        raise OSError("disk full")

    monkeypatch.setattr(local_processor, "_merge_match_async", half_written)

    result = _fix(_Api(tmp_path), song)

    assert not result["success"] and "disk full" in result["error"]
    assert tag_editor.read_file_tags(song).tags["COMPOSER"] == "Bach"


@pytest.mark.parametrize("name", NAMES)
def test_a_retag_builds_on_an_edit_made_during_the_lookup(
    tmp_path: Path, name: str, lookup: dict[str, Any]
):
    song = _make(tmp_path, name)
    _edit(song, {}, lyrics="old", cover=FRONT)
    new = _jpeg("green")
    lookup["during"] = lambda: _edit(
        song, {"COMPOSER": "Bach"}, lyrics="mine", cover=new
    )

    assert _fix(_Api(tmp_path), song)["success"]

    now = tag_editor.read_file_tags(song)
    assert (now.tags["TITLE"], now.tags["COMPOSER"]) == ("Right", "Bach")
    assert (now.lyrics, now.cover) == ("mine", new)
    # Undo gives back the edit, not what was there before it.
    [edit] = edit_history.entries()
    edit_history.undo("", edit["id"])
    back = tag_editor.read_file_tags(song)
    assert back.tags["TITLE"] != "Right"
    assert (back.tags["COMPOSER"], back.lyrics) == ("Bach", "mine")


@pytest.mark.parametrize("job", ["retag", "censored"])
def test_it_waits_for_the_file_another_writer_holds(tmp_path: Path, job: str):
    song = _song(tmp_path / "a.flac")
    before = song.read_bytes()
    api = _Api(tmp_path)
    run = {
        "retag": lambda: _fix(api, song),
        "censored": lambda: api._restore_censored_thread([str(song)]),
    }[job]

    with tag_lock.file_lock(song):
        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        thread.join(0.5)
        assert thread.is_alive() and song.read_bytes() == before
        # The shared event loop is not what waits.
        assert _fix(_Api(tmp_path), _song(tmp_path / "b.flac"))["success"]
    thread.join(10)

    assert not thread.is_alive() and song.read_bytes() != before
    assert not tag_lock._locks


@pytest.mark.parametrize("job", ["retag", "censored"])
def test_the_edit_is_recorded_before_the_next_writer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, job: str
):
    song = _song(tmp_path / "a.flac")
    local_autofix.mark_fixed(str(song))
    seen: dict[str, bool] = {}

    def watch(module: Any, name: str) -> None:
        real = getattr(module, name)

        def watched(*args: Any) -> Any:
            seen[name] = _free(song)
            return real(*args)

        monkeypatch.setattr(module, name, watched)

    record = "record" if job == "retag" else "record_lyrics"
    watch(edit_history, record)
    watch(local_autofix, "mark_fixed")
    api = _Api(tmp_path)
    if job == "retag":
        _fix(api, song, remember=True)
    else:
        api._restore_censored_thread([str(song)], remember=True)

    assert seen == {record: False, "mark_fixed": False}
    [edit] = edit_history.entries()
    assert edit["can_undo"] and local_autofix.already_fixed(str(song))


def test_an_edit_during_the_lyrics_lookup_is_not_taken_for_a_fixed_file(
    tmp_path: Path, lookup: dict[str, Any]
):
    song = _song(tmp_path / "a.flac")
    local_autofix.mark_fixed(str(song))
    lookup["during"] = lambda: _edit(song, {"GENRE": "Jazz"})

    _Api(tmp_path)._restore_censored_thread([str(song)])

    now = tag_editor.read_file_tags(song)
    assert (now.lyrics, now.tags["GENRE"]) == (OPEN, "Jazz") and OPEN != CENSORED
    assert not local_autofix.already_fixed(str(song))


def test_waiting_for_a_file_leaves_the_loops_threads_to_its_writer(tmp_path: Path):
    song = _song(tmp_path / "a.flac")
    taken, done = threading.Event(), threading.Event()

    def hold() -> None:
        with tag_lock.file_lock(song):
            taken.set()
            done.wait(20)

    async def restore_while_held() -> str:
        asyncio.get_running_loop().set_default_executor(ThreadPoolExecutor(1))
        task = asyncio.create_task(restore_file_async(song, providers=["lrclib"]))
        try:
            await asyncio.sleep(0.5)  # it is waiting for the file by now
            assert not task.done()
            await asyncio.wait_for(asyncio.to_thread(lambda: None), 5)
        finally:
            done.set()
        return (await task).status

    holder = threading.Thread(target=hold)
    holder.start()
    assert taken.wait(5)
    assert asyncio.run(restore_while_held()) == "restored"
    holder.join()


def test_a_failed_lookup_is_logged(tmp_path: Path, caplog: pytest.LogCaptureFixture):
    song = tmp_path / "broken.flac"
    song.write_bytes(b"not audio")
    assert not _fix(_Api(tmp_path), song)["success"]
    assert "broken.flac" in caplog.text
