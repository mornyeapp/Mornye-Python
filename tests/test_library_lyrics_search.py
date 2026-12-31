"""Searching the library by the words of the lyrics (core/upkeep.py)."""

from __future__ import annotations

import os
from pathlib import Path

from mornye.api_mixins.upkeep import UpkeepMixin
from mornye.core import db, player_library, upkeep
from mornye.core.lyric_tags import plain_lyrics
from mornye.webapp import ALLOWED_METHODS


class _Api(UpkeepMixin):
    def __init__(self, root: Path, owner: str = "") -> None:
        self.owner = owner
        self.download_dir = str(root)
        self.log = lambda *_: None


def _song(path: Path, lyrics: str | None = None) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"audio")
    if lyrics is not None:
        path.with_suffix(".lrc").write_text(lyrics, encoding="utf-8")
    st = path.stat()
    player_library.store(
        [(str(path), st.st_mtime_ns, st.st_size, {"title": path.stem})]
    )
    return str(path)


def _check() -> tuple[int, int]:
    return upkeep.check(lambda _: True, lambda: False, lambda *_: None)


def _found(api: _Api, query: str) -> list[tuple[str, str]]:
    res = api.search_library_lyrics(query)
    assert res["status"] == "ok"
    return [(m["path"], m["line"]) for m in res["matches"]]


def test_timestamps_and_tags_are_stripped():
    text = (
        "[ar:Someone]\n[00:12.34]<00:12.34>Hello <00:13.00>world\n"
        "[x-translated:12340:Ciao]\n[00:15.00]v1: again\n\n"
    )
    assert plain_lyrics(text) == "Hello world\nagain"


def test_every_word_in_any_order_with_the_best_line(tmp_path):
    song = _song(tmp_path / "a.flac", "[00:01.00]Perché sei qui\n[00:02.00]la notte\n")
    _song(tmp_path / "b.flac", "[00:01.00]something else\n")
    _check()
    api = _Api(tmp_path)
    assert _found(api, "NOTTE perché") == [(song, "Perché sei qui")]
    # A decomposed accent in the query is the same word.
    assert _found(api, "PERCHE\u0301 qui") == [(song, "Perché sei qui")]
    assert _found(api, "notte giorno") == []
    assert _found(api, "qu") == []  # under three characters


def test_percent_and_underscore_are_literal(tmp_path):
    song = _song(tmp_path / "a.flac", "100% sure_thing\n")
    _song(tmp_path / "b.flac", "1000 surely thing\n")
    _check()
    api = _Api(tmp_path)
    assert [p for p, _ in _found(api, "100%")] == [song]
    assert [p for p, _ in _found(api, "sure_")] == [song]
    assert _found(api, "%%%") == []


def test_a_failed_read_is_not_stored_as_no_lyrics(tmp_path, monkeypatch):
    path = _song(tmp_path / "a.flac", "words\n")
    real = Path.read_bytes

    def broken(self):
        if self.suffix == ".lrc":
            raise OSError("gone")
        return real(self)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "read_bytes", broken)
        patch.setattr("mornye.core.lyric_tags.sidecar_lyrics", lambda _: "")
        assert _check() == (0, 1)
    assert db.connection().execute("SELECT * FROM upkeep_checks").fetchall() == []
    res = _Api(tmp_path).search_library_lyrics("words")
    assert (res["unread"], res["total"]) == (1, 1)
    _check()
    assert [p for p, _ in _found(_Api(tmp_path), "words")] == [path]


def test_an_old_database_is_migrated_and_read_once_more(tmp_path, monkeypatch):
    # A database as version 25 left it, the one that added upkeep_checks.
    with monkeypatch.context() as patch:
        patch.setattr(db, "_MIGRATIONS", db._MIGRATIONS[:25])
        db.reset_for_tests()
        with_words = _song(tmp_path / "a.flac", "words here\n")
        without = _song(tmp_path / "b.flac")
        with db.transaction() as conn:
            for path, has in ((with_words, 1), (without, 0)):
                st = os.stat(path)
                conn.execute(
                    "INSERT INTO upkeep_checks VALUES (?, ?, ?, 0, ?)",
                    (path, st.st_mtime_ns, st.st_size, has),
                )
    db.reset_for_tests()
    conn = db.connection()
    rows = dict(conn.execute("SELECT path, lyrics FROM upkeep_checks").fetchall())
    assert rows == {with_words: None, without: ""}
    assert {s.path: s.has_text for s in upkeep.songs(lambda _: True)} == {
        with_words: False,
        without: True,
    }
    read: list[str] = []
    real = upkeep._read_marks
    monkeypatch.setattr(upkeep, "_read_marks", lambda p: read.append(str(p)) or real(p))
    _check()
    _check()
    assert read == [with_words]
    assert [p for p, _ in _found(_Api(tmp_path), "words")] == [with_words]


def test_the_text_survives_a_reorganize(tmp_path):
    old = _song(tmp_path / "a.flac", "words here\n")
    _check()
    new = str(tmp_path / "Artist" / "a.flac")

    def moved(path):
        return new if path == old else None

    with db.transaction() as conn:
        upkeep.repoint_paths(conn, moved, lambda _: False, {})
        rebuilt = player_library.repoint_paths(conn, moved)
    rebuilt()
    assert [p for p, _ in _found(_Api(tmp_path), "words")] == [new]


def test_an_account_finds_only_its_own_songs(tmp_path):
    mine = _song(tmp_path / "alice" / "a.flac", "shared words\n")
    _song(tmp_path / "bob" / "b.flac", "shared words\n")
    _check()
    res = _Api(tmp_path / "alice", "alice").search_library_lyrics("shared")
    assert [m["path"] for m in res["matches"]] == [mine]
    assert res["total"] == 1
    assert "search_library_lyrics" in ALLOWED_METHODS


def test_accents_are_optional_and_other_scripts_still_match(tmp_path):
    song = _song(tmp_path / "a.flac", "Perché la notte\n사랑해 きみが\n")
    _check()
    api = _Api(tmp_path)
    assert _found(api, "perche") == [(song, "Perché la notte")]
    assert _found(api, "PERCHÈ notte") == [(song, "Perché la notte")]
    assert [p for p, _ in _found(api, "사랑해")] == [song]
    assert [p for p, _ in _found(api, "きみが")] == [song]


def test_an_edit_and_an_undo_read_the_words_again(tmp_path, monkeypatch):
    from mornye.api_mixins.library_tools import LibraryToolsMixin
    from mornye.core import edit_history, tag_editor

    class _Editor(LibraryToolsMixin):
        owner = ""
        _library_thumb_cache: dict = {}

        def _is_approved_path(self, path):
            return True

    path = _song(tmp_path / "a.flac", "old words\n")
    _check()

    def write(text):
        Path(path).write_bytes(text.encode())
        Path(path).with_suffix(".lrc").write_text(text, encoding="utf-8")

    async def save(*_args, **_kwargs):
        write("new words")

    monkeypatch.setattr(tag_editor, "save_file_tags_async", save)
    monkeypatch.setattr(edit_history, "capture", lambda _: None)
    monkeypatch.setattr(edit_history, "record", lambda *_: 1)
    assert _Editor().save_file_tags(path, {})["status"] == "ok"
    assert [line for _, line in _found(_Api(tmp_path), "words")] == ["new words"]

    def undo(*_args, **_kwargs):
        write("older words")
        return {"id": 1, "path": path}

    monkeypatch.setattr(edit_history, "undo", undo)
    assert _Editor().undo_library_edit(1)["status"] == "ok"
    assert [line for _, line in _found(_Api(tmp_path), "words")] == ["older words"]
    # And a reorganize keeps them.
    new = str(tmp_path / "moved.flac")
    with db.transaction() as conn:
        upkeep.repoint_paths(conn, lambda p: new if p == path else None, bool, {})
        rebuilt = player_library.repoint_paths(
            conn, lambda p: new if p == path else None
        )
    rebuilt()
    assert [p for p, _ in _found(_Api(tmp_path), "older")] == [new]
