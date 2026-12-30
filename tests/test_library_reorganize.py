"""The library reorganiser takes playlists, favorites and lyrics with it."""

from __future__ import annotations

import json
import os
import time
import unicodedata
from pathlib import Path

import pytest

from mornye.api_mixins.library_tools import LibraryToolsMixin
from mornye.api_mixins.upkeep import duplicates_key
from mornye.core import (
    db,
    download_log,
    edit_history,
    library_reorganize,
    listening,
    local_autofix,
    personal_home,
    player_favorites,
    player_library,
    player_playlists,
    podcast_downloads,
    spoken,
    subsonic,
    upkeep,
)
from mornye.core.connect import resolver
from mornye.core.connect.link_collections import LinkCollections
from mornye.core.library_reorganize import apply_reorganize
from mornye.core.library_scan import iter_audio_files


class _Api(LibraryToolsMixin):
    def __init__(self) -> None:
        self.messages: list[str] = []

    def _is_approved_path(self, candidate: str) -> bool:
        return True

    def log(self, message: str, level: str = "info") -> None:
        self.messages.append(message)


def _file(path: Path) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(path.name, encoding="utf-8")
    return str(path)


def _move(src, dest) -> dict[str, str]:
    return {"src": str(src), "dest": str(dest), "status": "move"}


def _playlist(owner: str, *paths: str) -> str:
    tracks = [{"path": p, "title": Path(p).stem} for p in paths]
    return player_playlists.create_playlist("Mix", tracks=tracks, owner=owner)["id"]


def _paths(playlist_id: str, owner: str) -> list[str]:
    playlist = player_playlists.get_playlist(playlist_id, owner)
    return [t["path"] for t in playlist["tracks"]]


def _favorites(owner: str) -> dict[str, float]:
    return {f["path"]: f["added_at"] for f in player_favorites.list_favorites(owner)}


def test_sidecars_travel_with_the_song(tmp_path: Path) -> None:
    for suffix in (".flac", ".lrc", ".mlrc", ".txt"):
        _file(tmp_path / f"old{suffix}")
    apply_reorganize(tmp_path, [_move(tmp_path / "old.flac", tmp_path / "A/new.flac")])
    assert sorted(p.name for p in (tmp_path / "A").iterdir()) == [
        "new.flac",
        "new.lrc",
        "new.mlrc",
        "new.txt",
    ]


def test_every_accounts_playlists_and_favorites_follow(tmp_path: Path) -> None:
    root = tmp_path.resolve()
    song, other = _file(root / "song.flac"), _file(root / "other.flac")
    new = str(root / "A" / "song.flac")
    lists = {owner: _playlist(owner, song, other) for owner in ("alice", "bob")}
    player_favorites.set_favorite("alice", [song], True)
    player_favorites.set_favorite("bob", [song], True)
    before = _favorites("alice")[song]
    stamp = player_playlists.get_playlist(lists["bob"], "bob")["updated_at"]
    heard: list = []
    stop = [
        player_playlists.add_change_listener(
            lambda owner, ids, deleted: heard.append((owner, ids))
        ),
        player_favorites.add_change_listener(
            lambda owner, paths, on: heard.append((owner, paths, on))
        ),
    ]
    try:
        res = _Api().apply_library_reorganize(str(root), [_move(song, new)])
    finally:
        for remove in stop:
            remove()

    assert res["status"] == "ok" and "warning" not in res
    for owner, playlist_id in lists.items():
        assert _paths(playlist_id, owner) == [new, other]
        assert (owner, [playlist_id]) in heard
        assert (owner, [song], False) in heard and (owner, [new], True) in heard
    assert _favorites("alice") == {new: before}
    assert player_playlists.get_playlist(lists["bob"], "bob")["updated_at"] > stamp


def test_a_new_path_already_listed_wins(tmp_path: Path) -> None:
    root = tmp_path.resolve()
    song = _file(root / "song.flac")
    new = str(root / "new.flac")  # a leftover entry: no file there yet
    playlist = _playlist("", song, str(root / "x.flac"), new)
    player_favorites.set_favorite("", [new], True)
    kept = _favorites("")[new]
    player_favorites.set_favorite("", [song], True)

    res = _Api().apply_library_reorganize(str(root), [_move(song, new)])

    assert "warning" not in res
    assert _paths(playlist, "") == [str(root / "x.flac"), new]
    assert _favorites("") == {new: kept}


def test_one_song_moving_where_another_was(tmp_path: Path) -> None:
    root = tmp_path.resolve()
    a, b = _file(root / "a.flac"), _file(root / "b.flac")
    c = str(root / "c.flac")
    playlist = _playlist("", a, b)
    player_favorites.set_favorite("", [a], True)

    _Api().apply_library_reorganize(str(root), [_move(b, c), _move(a, b)])

    assert _paths(playlist, "") == [b, c]
    assert list(_favorites("")) == [b]


def test_one_song_moved_twice(tmp_path: Path) -> None:
    root = tmp_path.resolve()
    a = _file(root / "a.flac")
    b, c = str(root / "b.flac"), str(root / "c.flac")
    playlist = _playlist("", a)

    _Api().apply_library_reorganize(str(root), [_move(a, b), _move(b, c)])

    assert _paths(playlist, "") == [c]


def test_a_failed_move_changes_nothing(tmp_path: Path) -> None:
    root = tmp_path.resolve()
    a, b = _file(root / "a.flac"), _file(root / "b.flac")
    playlist = _playlist("", a)

    _Api().apply_library_reorganize(str(root), [_move(a, b)])

    assert _paths(playlist, "") == [a]


@pytest.mark.parametrize("plan_is_resolved", [True, False])
def test_a_symlinked_root_keeps_its_spelling(
    tmp_path: Path, plan_is_resolved: bool
) -> None:
    real = tmp_path.resolve() / "real"
    real.mkdir()
    link = tmp_path.resolve() / "link"
    try:
        link.symlink_to(real, target_is_directory=True)
    except OSError:
        pytest.skip("symlinks not available")
    _file(real / "Old" / "song.flac")
    stored = str(link / "Old" / "song.flac")  # as a scan of `link` spells it
    playlist = _playlist("", stored)
    player_favorites.set_favorite("", [stored], True)
    base = real if plan_is_resolved else link
    move = _move(base / "Old" / "song.flac", base / "New" / "song.flac")

    res = _Api().apply_library_reorganize(str(link), [move])

    assert res["results"][0]["success"] and "warning" not in res
    expected = str(link / "New" / "song.flac")
    assert _paths(playlist, "") == [expected]
    assert list(_favorites("")) == [expected]


def test_a_database_failure_leaves_the_moves_standing(
    tmp_path: Path, monkeypatch
) -> None:
    root = tmp_path.resolve()
    song = _file(root / "song.flac")

    def broken():
        raise db.DatabaseError("disk full")

    monkeypatch.setattr(db, "transaction", broken)
    api = _Api()

    res = api.apply_library_reorganize(str(root), [_move(song, root / "new.flac")])

    assert res["status"] == "ok" and res["results"][0]["success"]
    assert "disk full" in res["warning"] and api.messages
    assert (root / "new.flac").is_file()


def _library_row(path: str, title: str) -> tuple:
    row = {"path": path, "title": title, "artist": "A", "album": "B"}
    return (path, 5, 1, row)


def test_the_stored_library_follows(tmp_path: Path) -> None:
    root = tmp_path.resolve()
    a, b = _file(root / "a.flac"), _file(root / "b.flac")
    c = str(root / "c.flac")
    player_library.store([_library_row(a, "A"), _library_row(b, "B")])

    _Api().apply_library_reorganize(str(root), [_move(b, c), _move(a, b)])

    rows = {path: row for path, _size, row in player_library.all_rows()}
    assert {p: (r["title"], r["path"]) for p, r in rows.items()} == {
        b: ("A", b),
        c: ("B", c),
    }
    # Read again by the next scan.
    assert not player_library.stored_rows([str(root)])[c].matches(5, 1)


def test_link_keeps_the_loved_song_and_the_playlist_entry(tmp_path: Path) -> None:
    root = tmp_path.resolve()
    song, other = _file(root / "s.flac"), _file(root / "q.flac")
    new = str(root / "New" / "s.flac")
    player_library.store([_library_row(song, "S"), _library_row(other, "Q")])
    link = LinkCollections(
        lambda: "", lambda *a: None, lambda: resolver.catalog("server")
    )
    try:
        player_favorites.set_favorite("", [song], True)
        playlist = _playlist("", song, other)
        old_id = resolver.catalog("server").song_for_path(song).id

        _Api().apply_library_reorganize(str(root), [_move(song, new)])

        new_id = resolver.catalog("server").song_for_path(new).id
        changes = link.store.page(0, "phone")["changes"]
        loved = {c["key"]: c["deleted"] for c in changes if c["kind"] == "loved"}
        assert loved == {f"l:{old_id}": True, f"l:{new_id}": False}
        tracks = {
            c["key"]: c
            for c in changes
            if c["kind"] == "playlistTrack" and not c["deleted"]
        }
        assert tracks[f"l:{new_id}"]["data"]["track"]["songId"] == new_id
        assert len(tracks) == 2

        removal = {
            "kind": "playlistTrack",
            "playlistId": playlist,
            "key": f"l:{new_id}",
            "deleted": True,
            "updatedMs": int(time.time() * 1000) + 5000,
            "origin": "phone",
        }
        link.op("POST", {"device": "phone", "changes": [removal]}, "phone")
        assert _paths(playlist, "") == [other]
    finally:
        link.close()


@pytest.mark.parametrize(
    "first, second",
    [
        ("Abba", "ABBA"),
        (
            unicodedata.normalize("NFC", "Beyonc\u00e9"),
            unicodedata.normalize("NFD", "Beyonc\u00e9"),
        ),
    ],
)
def test_the_stored_spelling_is_the_disks(
    tmp_path: Path, first: str, second: str
) -> None:
    """One folder on a disk that ignores case and form, two on one that
    does not: either way the playlist names what a scan finds."""
    root = tmp_path.resolve()
    a, b = _file(root / "in/1.flac"), _file(root / "in/2.flac")
    playlist = _playlist("", a, b)

    res = _Api().apply_library_reorganize(
        str(root),
        [_move(a, root / first / "1.flac"), _move(b, root / second / "2.flac")],
    )

    scanned = [str(p) for p in iter_audio_files(root)]
    assert sorted(_paths(playlist, "")) == sorted(scanned)
    assert sorted(r["dest"] for r in res["results"]) == sorted(scanned)


def test_a_folder_spelled_otherwise_on_disk(tmp_path: Path, monkeypatch) -> None:
    """The same on any disk, with a samefile that ignores case."""
    root = tmp_path.resolve()
    _file(root / "Abba/1.flac")
    monkeypatch.setattr(
        os.path, "samefile", lambda a, b: str(a).casefold() == str(b).casefold()
    )

    spelled = library_reorganize._on_disk(root, root / "ABBA/1.flac", {})

    assert spelled == root / "Abba/1.flac"


def test_a_stuck_sidecar_does_not_fail_the_song(tmp_path: Path, monkeypatch) -> None:
    root = tmp_path.resolve()
    song = _file(root / "s.flac")
    _file(root / "s.lrc")
    playlist = _playlist("", song)
    move = library_reorganize.shutil.move

    def locked(src, dest):
        if src.endswith(".lrc"):
            raise PermissionError("in use")
        return move(src, dest)

    monkeypatch.setattr(library_reorganize.shutil, "move", locked)
    new = root / "A" / "s.flac"

    res = _Api().apply_library_reorganize(str(root), [_move(song, new)])

    assert res["results"][0]["success"]
    assert _paths(playlist, "") == [str(new)]
    assert (root / "s.lrc").is_file()


def test_history_listening_resume_and_pins_follow(tmp_path: Path) -> None:
    root = tmp_path.resolve()
    song = _file(root / "song.flac")
    new = str(root / "new.flac")
    pin = {"kind": "album", "id": "a", "title": "A", "cover_path": song}
    for owner in ("alice", "bob"):
        download_log.record(owner=owner, file_path=song)
        listening.record(owner, {"title": "T", "path": song, "ms": 1000})
        db.set_meta(f"resume:{owner}", db.dumps({"path": song, "position_s": 7}))
        personal_home.add_pin(owner, pin)

    res = _Api().apply_library_reorganize(str(root), [_move(song, new)])

    assert "warning" not in res and res["paths"] == {song: new}
    for owner in ("alice", "bob"):
        assert [r.file_path for r in download_log.recent(owner=owner)] == [new]
        assert download_log._already_recorded(owner, new)
        assert [r["path"] for r in listening.rows(owner)] == [new]
        assert db.loads(db.get_meta(f"resume:{owner}"))["path"] == new
        assert personal_home.load_pins(owner)[0]["cover_path"] == new


@pytest.mark.parametrize("same_time", [True, False])
def test_edits_can_still_be_undone(
    tmp_path: Path, monkeypatch, same_time: bool
) -> None:
    root = tmp_path.resolve()
    song = _file(root / "song.flac")
    new = str(root / "new.flac")
    edit = edit_history.record_lyrics("", song, "editor", ["a"], ["b"])
    if not same_time:  # as a move to another disk that rounds the time
        real_move = library_reorganize.shutil.move

        def move(src, dest):
            real_move(src, dest)
            os.utime(dest, ns=(1_000_000_000, 1_000_000_000))

        monkeypatch.setattr(library_reorganize.shutil, "move", move)

    _Api().apply_library_reorganize(str(root), [_move(song, new)])

    [entry] = edit_history.entries("")
    assert (entry["id"], entry["path"], entry["can_undo"]) == (edit, new, True)


def test_a_file_changed_before_the_move_stays_not_undoable(
    tmp_path: Path, monkeypatch
) -> None:
    root = tmp_path.resolve()
    song = _file(root / "song.flac")
    edit_history.record_lyrics("", song, "editor", ["a"], ["b"])
    Path(song).write_text("changed by another program")
    real_move = library_reorganize.shutil.move

    def move(src, dest):
        real_move(src, dest)
        os.utime(dest, ns=(1_000_000_000, 1_000_000_000))

    monkeypatch.setattr(library_reorganize.shutil, "move", move)
    _Api().apply_library_reorganize(str(root), [_move(song, root / "new.flac")])

    assert not edit_history.entries("")[0]["can_undo"]


def test_what_subsonic_clients_keep_follows(tmp_path: Path) -> None:
    root = tmp_path.resolve()
    a, b = _file(root / "a.flac"), _file(root / "b.flac")
    c, d = str(root / "c.flac"), str(root / "d.flac")
    player_library.store([(p, 1, 1, {"path": p}) for p in (a, b)])
    ida, idb, idc, idd = map(subsonic.song_id, (a, b, c, d))
    subsonic.set_starred("u", [ida], True)
    # A leftover play count at a new path: the two add up.
    subsonic.scrobble("u", [ida, ida], when=100)
    subsonic.scrobble("u", [idd], when=200)
    subsonic.scrobble("u", [idb], when=50)
    playlist = subsonic.save_playlist("u", name="P", songs=[ida, idb, "so-other"])
    subsonic.save_play_queue("u", [ida, idb], ida, 5, "app")

    # b moves on to c, a takes d, which has plays of its own.
    _Api().apply_library_reorganize(str(root), [_move(b, c), _move(a, d)])

    assert list(subsonic.starred("u")) == [idd]
    assert subsonic.plays("u") == {idd: (3, 200.0), idc: (1, 50.0)}
    assert subsonic.playlist(playlist)["songs"] == [idd, idc, "so-other"]
    queue = subsonic.play_queue("u")
    assert (queue["current"], queue["songs"]) == (idd, [idd, idc])


def test_upkeep_checks_follow(tmp_path: Path) -> None:
    root = tmp_path.resolve()
    song = _file(root / "song.flac")
    player_library.store([(song, 1, 2, {"path": song})])
    with db.transaction() as conn:
        conn.execute(
            "INSERT INTO upkeep_checks (path, mtime_ns, size, has_cover, has_lyrics)"
            " VALUES (?, 1, 2, 1, 0)",
            (song,),
        )

    _Api().apply_library_reorganize(str(root), [_move(song, root / "new.flac")])

    rows = db.connection().execute("SELECT path, size FROM upkeep_checks").fetchall()
    assert [tuple(r) for r in rows] == [(str(root / "new.flac"), 2)]


def test_translations_travel_with_their_own_song(tmp_path: Path) -> None:
    for name in (
        "Song.flac",
        "Song.it.lrc",
        "Song.pt-BR.lrc",
        "Song.translation.lrc",
        "Song.2.flac",
        "Song.2.lrc",
        "Song.2.en.lrc",
    ):
        _file(tmp_path / name)

    apply_reorganize(tmp_path, [_move(tmp_path / "Song.flac", tmp_path / "A/New.flac")])

    assert sorted(p.name for p in (tmp_path / "A").iterdir()) == [
        "New.flac",
        "New.it.lrc",
        "New.pt-BR.lrc",
        "New.translation.lrc",
    ]
    assert (tmp_path / "Song.2.lrc").is_file()
    assert (tmp_path / "Song.2.en.lrc").is_file()


def test_a_sidecar_left_behind_is_reported(tmp_path: Path) -> None:
    _file(tmp_path / "old.flac")
    _file(tmp_path / "old.lrc")
    _file(tmp_path / "old.en.lrc")
    _file(tmp_path / "new.en.lrc")

    [res] = apply_reorganize(
        tmp_path, [_move(tmp_path / "old.flac", tmp_path / "new.flac")]
    )

    assert res["success"] and "old.en.lrc" in res["warning"]
    assert "old.lrc" not in res["warning"]
    assert (tmp_path / "old.en.lrc").is_file()


def test_the_page_gets_its_own_spelling(tmp_path: Path) -> None:
    real = tmp_path.resolve() / "real"
    real.mkdir()
    link = tmp_path.resolve() / "link"
    try:
        link.symlink_to(real, target_is_directory=True)
    except OSError:
        pytest.skip("symlinks not available")
    _file(real / "song.flac")
    move = _move(real / "song.flac", real / "new.flac")

    res = _Api().apply_library_reorganize(str(link), [move])

    assert res["paths"] == {
        str(real / "song.flac"): str(real / "new.flac"),
        str(link / "song.flac"): str(link / "new.flac"),
    }


def _restamping_move(monkeypatch) -> None:
    """As a move to another disk that rounds the time."""
    real_move = library_reorganize.shutil.move

    def move(src, dest):
        real_move(src, dest)
        os.utime(dest, ns=(1_000_000_000, 1_000_000_000))

    monkeypatch.setattr(library_reorganize.shutil, "move", move)


def test_edits_of_a_file_that_is_gone_give_way(tmp_path: Path) -> None:
    root = tmp_path.resolve()
    a, b = _file(root / "a.flac"), _file(root / "b.flac")
    c = str(root / "c.flac")
    of_a = edit_history.record_lyrics("", a, "editor", ["1"], ["2"])
    of_b = edit_history.record_lyrics("", b, "editor", ["1"], ["2"])
    gone = _file(root / "d.flac")
    edit_history.record_lyrics("bob", gone, "editor", ["1"], ["2"])
    cover = edit_history.covers_dir() / edit_history._store_cover(b"old")
    with db.transaction() as conn:
        conn.execute(
            "UPDATE library_edits SET before = ? WHERE path = ?",
            (json.dumps({"tags": {}, "cover": cover.name}), gone),
        )
    os.unlink(gone)

    # a takes b's place while b moves on, and c's leftover row is b's to take.
    _Api().apply_library_reorganize(str(root), [_move(b, c), _move(a, b)])
    _Api().apply_library_reorganize(str(root), [_move(b, gone)])

    entries = {e["id"]: (e["path"], e["can_undo"]) for e in edit_history.entries("")}
    assert entries == {of_a: (gone, True), of_b: (c, True)}
    assert edit_history.entries("bob") == []
    assert not cover.exists()


def test_the_duplicates_list_follows(tmp_path: Path) -> None:
    root = tmp_path.resolve()
    song = _file(root / "song.flac")
    for owner in ("", "bob"):
        db.set_meta(duplicates_key(owner), db.dumps([song, "/away.flac"]))

    _Api().apply_library_reorganize(str(root), [_move(song, root / "new.flac")])

    for owner in ("", "bob"):
        assert db.loads(db.get_meta(duplicates_key(owner))) == [
            str(root / "new.flac"),
            "/away.flac",
        ]


@pytest.mark.parametrize("same_time", [True, False])
def test_autofix_marks_follow(tmp_path: Path, monkeypatch, same_time: bool) -> None:
    root = tmp_path.resolve()
    song, stale = _file(root / "song.flac"), _file(root / "stale.flac")
    for path in (song, stale):
        local_autofix.mark_fixed(path)
        local_autofix.mark_censored_tried(path)
    Path(stale).write_text("changed since")
    if not same_time:
        _restamping_move(monkeypatch)
    new, other = str(root / "new.flac"), str(root / "other.flac")

    _Api().apply_library_reorganize(str(root), [_move(song, new), _move(stale, other)])

    assert local_autofix.already_fixed(new) and local_autofix.censored_tried(new)
    assert not local_autofix.already_fixed(other)


@pytest.mark.parametrize("stored", ["null", "5", '[{"a": 1}, null]'])
def test_unreadable_subsonic_lists_do_not_stop_the_rest(
    tmp_path: Path, stored: str
) -> None:
    root = tmp_path.resolve()
    song = _file(root / "song.flac")
    player_library.store([(song, 1, 1, {"path": song})])
    old = subsonic.song_id(song)
    subsonic.save_play_queue("u", [old], old, 0, "app")
    with db.transaction() as conn:
        conn.execute(
            "INSERT INTO subsonic_playlists VALUES ('x','u','n','',0,?,0,0)", (stored,)
        )
        conn.execute("UPDATE subsonic_play_queue SET songs = ?", (stored,))

    res = _Api().apply_library_reorganize(str(root), [_move(song, root / "n.flac")])

    assert "warning" not in res
    new = subsonic.song_id(str(root / "n.flac"))
    assert subsonic.play_queue("u")["current"] == new


def test_the_page_is_not_told_another_accounts_spelling(tmp_path: Path) -> None:
    root = tmp_path.resolve() / "music"
    song = _file(root / "song.flac")
    other = tmp_path.resolve() / "bob-private"
    try:
        other.symlink_to(root, target_is_directory=True)
    except OSError:
        pytest.skip("symlinks not available")
    player_library.store([(str(other / "song.flac"), 1, 1, {"path": "p"})])
    api = _Api()
    api.owner, api.account_roots = "alice", [str(root)]

    res = api.apply_library_reorganize(str(root), [_move(song, root / "new.flac")])

    assert res["paths"] == {song: str(root / "new.flac")}


@pytest.mark.parametrize(
    "stem, side",
    [
        (unicodedata.normalize("NFC", "Canci\u00f3n"), "Canci\u00f3n"),
        ("Song", "song"),
    ],
)
def test_sidecars_spelled_otherwise_travel(
    tmp_path: Path, stem: str, side: str
) -> None:
    side = unicodedata.normalize("NFD", side)
    _file(tmp_path / f"{stem}.flac")
    _file(tmp_path / f"{side}.lrc")
    _file(tmp_path / f"{side}.it.lrc")

    apply_reorganize(
        tmp_path, [_move(tmp_path / f"{stem}.flac", tmp_path / "A/New.flac")]
    )

    assert sorted(p.name for p in (tmp_path / "A").iterdir()) == [
        "New.flac",
        "New.it.lrc",
        "New.lrc",
    ]


def test_songs_differing_in_case_keep_their_own_sidecars(tmp_path: Path) -> None:
    sidecars = library_reorganize._Sidecars(tmp_path)
    for stem in ("Song", "song"):  # as a disk that tells them apart lists them
        sidecars.songs.setdefault("song", set()).add(stem)
        sidecars.add(f"{stem}.it.lrc")

    assert sidecars.of("Song") == [("Song.it.lrc", ".it.lrc")]


def test_upkeep_checks_still_count_after_a_move(tmp_path: Path) -> None:
    root = tmp_path.resolve()
    song, stale = _file(root / "song.flac"), _file(root / "stale.flac")
    for path, checked_size in ((song, 0), (stale, 1)):
        st = os.stat(path)
        player_library.store([(path, st.st_mtime_ns, st.st_size, {"path": path})])
        with db.transaction() as conn:
            conn.execute(
                "INSERT INTO upkeep_checks (path, mtime_ns, size, has_cover, has_lyrics)"
                " VALUES (?, ?, ?, 0, 0)",
                (path, st.st_mtime_ns - checked_size, st.st_size),
            )
    new, other = str(root / "new.flac"), str(root / "other.flac")

    def checked() -> dict[str, bool]:
        return {s.path: s.checked for s in upkeep.songs(lambda _: True)}

    _Api().apply_library_reorganize(str(root), [_move(song, new), _move(stale, other)])

    assert checked() == {new: True, other: False}
    player_library.sync([str(root)])  # the rows are read again
    assert checked() == {new: True, other: False}
    os.utime(new, (1, 1))  # not 1 ns: Windows rounds that to 0
    player_library.sync([str(root)])
    assert checked()[new] is False


def test_the_page_still_follows_when_the_database_failed(
    tmp_path: Path, monkeypatch
) -> None:
    root = tmp_path.resolve()
    song = _file(root / "song.flac")

    def broken():
        raise db.DatabaseError("disk full")

    monkeypatch.setattr(db, "transaction", broken)

    res = _Api().apply_library_reorganize(str(root), [_move(song, root / "new.flac")])

    assert "warning" in res and res["paths"] == {song: str(root / "new.flac")}


def test_podcast_episodes_are_left_where_they_are(tmp_path: Path) -> None:
    root = tmp_path.resolve()
    _file(podcast_downloads.folder(root) / "Show" / "ep.mp3")
    song = _file(root / "song.mp3")
    api = _Api()
    api._podcast_base = lambda: str(root)

    res = api.plan_library_reorganize(str(root), "{artist}/{title}")

    assert [m["src"] for m in res["moves"]] == [song]


def test_a_file_put_back_keeps_its_edits(tmp_path: Path) -> None:
    root = tmp_path.resolve()
    song = str(root / "song.flac")
    _file(root / "song.flac")
    first = edit_history.record_lyrics("", song, "editor", ["1"], ["2"])
    second = edit_history.record_lyrics("", song, "editor", ["2"], ["3"])
    os.rename(song, root / "by-hand.flac")  # by the user, not the organizer

    _Api().apply_library_reorganize(str(root), [_move(root / "by-hand.flac", song)])

    entries = {e["id"]: e["can_undo"] for e in edit_history.entries("")}
    assert entries == {second: True, first: False}


def test_an_edit_made_during_the_run_stays_the_latest(
    tmp_path: Path, monkeypatch
) -> None:
    root = tmp_path.resolve()
    song = _file(root / "song.flac")
    new = str(root / "new.flac")
    _file(root / "new.flac")
    leftover = edit_history.record_lyrics("", new, "editor", ["x"], ["y"])
    os.unlink(new)
    before = edit_history.record_lyrics("", song, "editor", ["1"], ["2"])
    during: list = []
    real = library_reorganize.repoint_references

    def repoint(*args):
        during.append(edit_history.record_lyrics("", new, "editor", ["2"], ["3"]))
        real(*args)

    monkeypatch.setattr(library_reorganize, "repoint_references", repoint)

    _Api().apply_library_reorganize(str(root), [_move(song, new)])

    entries = [(e["id"], e["can_undo"]) for e in edit_history.entries("")]
    assert entries == [(during[0], True), (before, False)]
    assert leftover not in dict(entries)


def test_a_failure_after_storing_is_not_reported_as_one_of_storing(
    tmp_path: Path, monkeypatch
) -> None:
    root = tmp_path.resolve()
    song = _file(root / "song.flac")
    playlist = _playlist("", song)

    def broken(*_args):
        raise RuntimeError("cache unwritable")

    monkeypatch.setattr(local_autofix, "repoint_marks", broken)
    monkeypatch.setattr(player_playlists, "_changed", broken)

    res = _Api().apply_library_reorganize(str(root), [_move(song, root / "new.flac")])

    assert "warning" not in res and res["paths"]
    assert _paths(playlist, "") == [str(root / "new.flac")]


def test_marks_of_a_path_that_is_not_utf8(tmp_path: Path) -> None:
    odd = str(tmp_path / "caf\udce9.flac")

    local_autofix.repoint_marks({odd: str(tmp_path / "new.flac")}, {})


def test_podcasts_of_every_account_and_folder_stay(tmp_path: Path) -> None:
    root = tmp_path.resolve()
    earlier = root / "old-downloads" / "Podcasts" / "Show" / "a.mp3"
    _file(earlier)
    spoken.save("bob", {"downloads": {"k": {"path": str(earlier)}}})
    _file(root / "podcasts" / "Show" / "b.mp3")  # spelled in another case
    ignores_case = (root / "PODCASTS").is_dir()
    song = _file(root / "song.mp3")
    api = _Api()
    api._podcast_base = lambda: str(root)

    res = api.plan_library_reorganize(str(root), "{artist}/{title}")

    planned = [m["src"] for m in res["moves"]]
    assert str(earlier) not in planned and song in planned
    assert (str(root / "podcasts" / "Show" / "b.mp3") in planned) != ignores_case


def test_a_leftover_check_at_a_taken_path_goes(tmp_path: Path) -> None:
    root = tmp_path.resolve()
    song = _file(root / "song.flac")
    new = str(root / "new.flac")
    st = os.stat(song)
    player_library.store([(song, st.st_mtime_ns, st.st_size, {"path": song})])
    with db.transaction() as conn:  # the file that was at `new` is gone
        conn.execute(
            "INSERT INTO upkeep_checks (path, mtime_ns, size, has_cover, has_lyrics)"
            " VALUES (?, 1, ?, 1, 1)",
            (new, st.st_size),
        )

    _Api().apply_library_reorganize(str(root), [_move(song, new)])

    assert [(s.path, s.checked) for s in upkeep.songs(lambda _: True)] == [(new, False)]
