"""The library reorganiser takes playlists, favorites and lyrics with it."""

from __future__ import annotations

import os
import time
import unicodedata
from pathlib import Path

import pytest

from mornye.api_mixins.library_tools import LibraryToolsMixin
from mornye.core import (
    db,
    library_reorganize,
    player_favorites,
    player_library,
    player_playlists,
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
    path.write_text(path.name)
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
