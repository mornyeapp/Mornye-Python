"""Downloading again the playlist songs whose file is gone, in their place."""

from __future__ import annotations

from pathlib import Path

import pytest

from mornye.core import (
    db,
    download_log,
    player_favorites,
    player_library,
    player_playlists,
    vanished,
)
from test_player_playlists import _PlaylistApi, _track

LINK = "https://open.spotify.com/track/" + "a" * 22
ISRC = "AA0000000001"


@pytest.fixture(autouse=True)
def _env(tmp_path, monkeypatch):
    monkeypatch.setenv("MORNYE_DATA_DIR", str(tmp_path / "data"))
    yield
    db.close_thread_connection()


class _Api(_PlaylistApi):
    def __init__(self, root: Path) -> None:
        super().__init__(root)
        self.download_dir = str(root)
        self.jobs: list[dict] = []
        self._start_download_job = self.jobs.append

    def log(self, *args):
        pass


def _setup(tmp_path, link=LINK, isrc=ISRC):
    root = tmp_path.resolve() / "music"
    api = _Api(root)
    tracks = [
        _track(root / "first.flac", "First"),
        {**_track(root / "old.flac", "Lost"), "source_url": link, "isrc": isrc},
        _track(root / "last.flac", "Last"),
    ]
    created = api.create_player_playlist("Mix", "", "", tracks)["playlist"]
    old = created["tracks"][1]["path"]
    api.set_player_favorite([old])
    player_favorites.set_favorite("bob", [old], True)
    Path(old).unlink()
    return api, root, created["id"], old


def _scan(path: Path, **row):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x")
    row = {"path": str(path), "title": "Lost", "artist": "Artist", **row}
    player_library.store([(str(path), 1, 1, row)])


def _paths(playlist_id):
    playlist = player_playlists.get_playlist(playlist_id, "alice")
    return [Path(t["path"]).name for t in playlist["tracks"]]


def _favorites(owner="alice"):
    return [Path(f["path"]).name for f in player_favorites.list_favorites(owner)]


def test_download_again_then_relink_in_place(tmp_path):
    api, root, playlist_id, old = _setup(tmp_path)

    result = api.download_player_playlist_tracks(playlist_id, [old], {}, [str(root)])

    assert result == {"status": "ok", "queued": 1, "skipped": 0}
    assert api.jobs[0]["tracks"][0]["external_url"] == LINK
    # A download that fails leaves everything as it was.
    assert api.link_player_playlist_tracks([{"key": old}], [str(root)])["linked"] == 0
    assert _paths(playlist_id) == ["first.flac", "old.flac", "last.flac"]

    _scan(root / "new" / "song.flac", source_url=LINK + "?si=1", isrc=ISRC)
    result = api.link_player_playlist_tracks([{"key": old}], [str(root)])

    assert result["linked"] == 1
    assert _paths(playlist_id) == ["first.flac", "song.flac", "last.flac"]
    assert _favorites() == ["song.flac"]
    assert _favorites("bob") == ["old.flac"]


def test_a_file_back_at_the_same_path_changes_nothing(tmp_path):
    api, root, playlist_id, old = _setup(tmp_path)
    _scan(Path(old), source_url=LINK)

    assert api.link_player_playlist_tracks([{"key": old}], [str(root)])["linked"] == 0
    assert _paths(playlist_id) == ["first.flac", "old.flac", "last.flac"]
    assert _favorites() == ["old.flac"]


@pytest.mark.parametrize(
    "row", [{"source_url": LINK, "isrc": "ZZ9999999999"}, {"title": "Lost"}]
)
def test_another_isrc_or_only_the_same_title_never_links(tmp_path, row):
    api, root, playlist_id, old = _setup(tmp_path)
    _scan(root / "other.flac", **row)

    assert api.link_player_playlist_tracks([{"key": old}], [str(root)])["linked"] == 0
    assert _favorites() == ["old.flac"]


def test_without_a_stored_link_the_download_history_gives_it(tmp_path):
    api, root, playlist_id, old = _setup(tmp_path, "", "")

    result = api.download_player_playlist_tracks(playlist_id, [old], {}, [str(root)])
    assert result["status"] == "error" and not api.jobs

    download_log.record(owner="bob", spotify_id="b" * 22, file_path=old)
    download_log.record(owner="alice", spotify_id="a" * 22, file_path=old)
    result = api.download_player_playlist_tracks(playlist_id, [old], {}, [str(root)])
    assert result["queued"] == 1
    assert api.jobs[0]["tracks"][0]["external_url"] == LINK


@pytest.mark.parametrize("how", ["offline", "empty"])
def test_an_unreachable_or_empty_folder_offers_nothing(tmp_path, how):
    api, root, playlist_id, old = _setup(tmp_path)
    _scan(tmp_path.resolve() / "elsewhere.flac", source_url=LINK)
    for file in root.iterdir():
        file.unlink()
    if how == "offline":
        root.rmdir()

    result = api.download_player_playlist_tracks(playlist_id, [old], {}, [str(root)])

    assert result["status"] == "error" and "offline or empty" in result["error"]
    assert not api.jobs
    assert api.link_player_playlist_tracks([{"key": old}], [str(root)])["linked"] == 0


def test_a_file_that_is_there_or_outside_the_folders_is_left_alone(tmp_path):
    api, root, playlist_id, old = _setup(tmp_path)
    _scan(root / "new.flac", source_url=LINK)
    present = player_playlists.get_playlist(playlist_id, "alice")["tracks"][0]["path"]

    assert api.link_player_playlist_tracks([{"key": present}], [str(root)])[
        "linked"
    ] == (0)
    assert api.link_player_playlist_tracks([{"key": old}], [])["linked"] == 0
    result = api.download_player_playlist_tracks(
        playlist_id, [present], {}, [str(root)]
    )
    assert result["status"] == "error" and not api.jobs


def test_an_offline_entry_does_not_block_the_others(tmp_path):
    api, root, playlist_id, old = _setup(tmp_path)
    usb = tmp_path.resolve() / "usb"
    api._is_approved_path = lambda path: True
    away = {**_track(usb / "away.flac", "Away"), "source_url": LINK}
    api.add_player_playlist_tracks(playlist_id, [away])
    (usb / "away.flac").unlink()
    folders = [str(root), str(usb)]
    away_path = str((usb / "away.flac").resolve())

    result = api.download_player_playlist_tracks(
        playlist_id, [old, away_path], {}, folders
    )

    assert result == {"status": "ok", "queued": 1, "skipped": 0, "offline": 1}
    result = api.download_player_playlist_tracks(playlist_id, [away_path], {}, folders)
    assert result["status"] == "error" and "offline or empty" in result["error"]


@pytest.mark.parametrize("inside", ["s.flac", "Artist/Album/s.flac"])
def test_an_empty_mount_point_inside_the_folder_is_offline(tmp_path, inside):
    api, root, playlist_id, old = _setup(tmp_path)
    (root / "usb").mkdir()

    state = vanished.state(str(root / "usb" / inside), [str(root)], lambda p: True)

    assert state == "offline"


def test_history_under_an_unresolved_path_is_found(tmp_path):
    real, link = tmp_path.resolve() / "real", tmp_path.resolve() / "link"
    real.mkdir()
    try:
        link.symlink_to(real, target_is_directory=True)
    except OSError:
        pytest.skip("needs symlinks")
    download_log.record(
        owner="alice", spotify_id="a" * 22, file_path=str(link / "s.flac")
    )

    path = str(real / "s.flac")
    assert download_log.references_for("alice", [path])[path][0] == "a" * 22
    assert download_log.references_for("bob", [path]) == {}


def test_rows_are_read_once_however_many_entries_are_gone(tmp_path, monkeypatch):
    api, root, playlist_id, old = _setup(tmp_path)
    more = [{**_track(root / f"g{i}.flac"), "isrc": f"ZZ{i:010d}"} for i in range(20)]
    api.add_player_playlist_tracks(playlist_id, more)
    for track in more:
        Path(track["path"]).unlink()
    reads = []

    class _Row(dict):
        def get(self, key, default=None):
            reads.append(key)
            return super().get(key, default)

    rows = [(str(root / f"x{i}"), 1, _Row(isrc=f"QQ{i:010d}")) for i in range(50)]
    monkeypatch.setattr(player_library, "all_rows", lambda: rows)
    keys = [
        {"key": t["path"]}
        for t in player_playlists.get_playlist(playlist_id, "alice")["tracks"]
    ]

    api.link_player_playlist_tracks(keys, [str(root)])

    assert reads.count("isrc") <= len(rows)


@pytest.mark.parametrize("flow", ["download", "relink"])
def test_the_history_is_read_once_for_many_entries(tmp_path, flow):
    api, root, playlist_id, old = _setup(tmp_path, "", "")
    more = [_track(root / f"g{i}.flac") for i in range(5)]
    api.add_player_playlist_tracks(playlist_id, more)
    paths = [old] + [str(Path(t["path"]).resolve()) for t in more]
    for number, path in enumerate(paths):
        download_log.record(owner="alice", spotify_id=f"{number:022d}", file_path=path)
        Path(path).unlink(missing_ok=True)
    queries = []
    db.connection().set_trace_callback(
        lambda sql: queries.append(sql) if "FROM downloads" in sql else None
    )

    if flow == "download":
        result = api.download_player_playlist_tracks(
            playlist_id, paths, {}, [str(root)]
        )
        assert result["queued"] == 6, result
    else:
        keys = [{"key": path} for path in paths]
        api.link_player_playlist_tracks(keys, [str(root)])

    assert len(queries) == 1
