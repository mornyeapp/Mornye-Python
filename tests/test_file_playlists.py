"""The library folders' M3U files as read-only playlists."""

from __future__ import annotations

import os
import shutil
from pathlib import Path

import pytest

from mornye.api_mixins.file_playlists import FilePlaylistsMixin, _PathIndex
from mornye.api_mixins.player_playlists import PlayerPlaylistsMixin
from mornye.core import db, m3u_library, player_library
from mornye.webapp import ALLOWED_METHODS


class _Api(PlayerPlaylistsMixin, FilePlaylistsMixin):
    def __init__(self, root: Path, owner: str = "") -> None:
        self.owner = owner
        self.root = root.resolve()
        self.download_dir = str(root)
        self.log = lambda *_: None

    def _is_approved_path(self, path: str) -> bool:
        return Path(path).resolve().is_relative_to(self.root)


def _song(path: Path, title: str = "", artist: str = "") -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"audio")
    st = path.stat()
    row = {
        "title": title or path.stem,
        "artist": artist,
        "duration_s": 100,
        **dict.fromkeys(player_library.ROW_KEYS, ""),
    }
    player_library.store([(str(path), st.st_mtime_ns, st.st_size, row)])
    return str(path)


def _m3u(path: Path, *lines: str, encoding: str = "utf-8") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes("\r\n".join(lines).encode(encoding))
    return path


def _lists(api: _Api, root: Path) -> list[dict]:
    player_library.sync([str(root)])
    res = api.get_file_playlists()
    assert res["status"] == "ok"
    return res["playlists"]


def test_bom_crlf_and_cp1252():
    for encoding in ("utf-8-sig", "cp1252"):
        data = "#EXTM3U\r\n#EXTINF:12,Beyoncé - Halo\r\nà.flac\r\n".encode(encoding)
        assert m3u_library.parse(data) == [
            {
                "location": "à.flac",
                "artist": "Beyoncé",
                "title": "Halo",
                "duration_s": 12.0,
            }
        ]
    assert m3u_library.parse(b"#EXTM3U\n#EXT-X-TARGETDURATION:10\nseg.ts\n") == []


@pytest.mark.parametrize(
    "location",
    [
        "One Song.flac",
        "One%20Song.flac",
        "..\\Album\\One Song.flac",
        "../Album/one song.FLAC",
        "file:///music/Album/One%20Song.flac",
        "C:\\Users\\me\\Music\\Album\\One Song.flac",
        "/elsewhere/Album/One Song.flac",
    ],
)
def test_locations_that_name_the_song(location):
    index = _PathIndex(["/music/Album/One Song.flac", "/music/Other/Two.flac"])
    assert index.find(location, "/music/Album") == "/music/Album/One Song.flac"


def test_literal_percent_name_wins_and_ambiguous_or_web_is_missing():
    index = _PathIndex(["/m/a%20b.flac", "/m/a b.flac", "/m/x/s.flac", "/m/y/s.flac"])
    assert index.find("a%20b.flac", "/m") == "/m/a%20b.flac"
    assert index.find("s.flac", "/m") is None
    assert index.find("/other/y/s.flac", "/m/q") == "/m/y/s.flac"
    assert index.find("http://example.com/a b.flac", "/m") is None
    assert index.find("nothing.flac", "/m") is None


def test_listed_with_missing_count_and_never_written(tmp_path):
    one = _song(tmp_path / "Album" / "One.flac")
    two = _song(tmp_path / "Album" / "Two.flac", "Two", "Band")
    playlist = _m3u(
        tmp_path / "Lists" / "Mix.m3u8",
        "#EXTM3U",
        "../Album/One.flac",
        "#EXTINF:100,Band - Two",
        "old/place/02.flac",
        "https://example.com/live.mp3",
        "gone.flac",
    )
    _m3u(tmp_path / "Nothing.m3u", "nowhere.flac")
    before = playlist.read_bytes()
    listed = _lists(_Api(tmp_path), tmp_path)
    assert [(p["name"], p["path"], p["paths"], p["missing"]) for p in listed] == [
        ("Mix", "Lists/Mix.m3u8", [one, two], 2)
    ]
    assert playlist.read_bytes() == before
    assert "get_file_playlists" in ALLOWED_METHODS


def test_edits_renames_deletions_and_an_unreachable_folder(tmp_path):
    root = tmp_path / "music"
    one = _song(root / "One.flac")
    two = _song(root / "Two.flac")
    api = _Api(root)
    playlist = _m3u(root / "a.m3u", "One.flac")
    assert [p["paths"] for p in _lists(api, root)] == [[one]]

    _m3u(playlist, "One.flac", "Two.flac")
    assert [p["paths"] for p in _lists(api, root)] == [[one, two]]

    playlist.rename(root / "b.m3u")
    assert [p["name"] for p in _lists(api, root)] == ["b"]

    away = tmp_path / "away"
    root.rename(away)
    player_library.sync([str(root)])
    m3u_library.update(str(root), [], False)  # a share that lists nothing
    assert len(m3u_library.stored()) == 1
    away.rename(root)

    (root / "b.m3u").unlink()
    assert _lists(api, root) == []
    assert m3u_library.stored() == []


def test_a_reorganized_song_is_found_by_its_tags(tmp_path):
    old = _song(tmp_path / "01.flac", "Halo", "Band")
    _m3u(tmp_path / "a.m3u", "#EXTINF:100,Band - Halo", "01.flac")
    api = _Api(tmp_path)
    assert [p["paths"] for p in _lists(api, tmp_path)] == [[old]]
    new = tmp_path / "Band" / "Halo.flac"
    new.parent.mkdir()
    shutil.move(old, new)

    def moved(path):
        return str(new) if path == old else None

    with db.transaction() as conn:
        rebuilt = player_library.repoint_paths(conn, moved)
    rebuilt()
    assert [p["paths"] for p in api.get_file_playlists()["playlists"]] == [[str(new)]]


def test_an_ordinary_playlist_with_the_same_songs_hides_the_file(tmp_path):
    one = _song(tmp_path / "One.flac")
    _m3u(tmp_path / "Mine.m3u", "One.flac")
    api = _Api(tmp_path)
    assert len(_lists(api, tmp_path)) == 1
    api.create_player_playlist("mine", "", "", [{"path": one}])
    assert api.get_file_playlists()["playlists"] == []


def test_another_account_sees_nothing(tmp_path):
    alice, bob = tmp_path / "alice", tmp_path / "bob"
    mine = _song(alice / "A.flac")
    _song(bob / "B.flac")
    _m3u(bob / "b.m3u", "B.flac")
    _m3u(alice / "a.m3u", "A.flac", str(bob / "B.flac"))
    api = _Api(alice, "alice")
    _lists(_Api(bob, "bob"), bob)
    listed = _lists(api, alice)
    assert [(p["name"], p["paths"], p["missing"]) for p in listed] == [("a", [mine], 1)]


def test_a_symlink_to_another_accounts_file_is_not_read(tmp_path):
    alice, bob = tmp_path / "alice", tmp_path / "bob"
    _song(alice / "A.flac")
    target = _m3u(bob / "b.m3u", "A.flac")
    try:
        os.symlink(target, alice / "link.m3u")
    except (OSError, NotImplementedError):
        pytest.skip("symlinks are not available")
    api = _Api(alice, "alice")
    assert _lists(api, alice) == []
    assert m3u_library.stored() == []
    # A row another walk stored under the same path is still not shown.
    m3u_library.update(str(alice), [alice / "link.m3u"], True, lambda _: True)
    assert len(m3u_library.stored()) == 1
    assert api.get_file_playlists()["playlists"] == []


@pytest.mark.parametrize(
    "location",
    [
        "../Queen/01 - Intro.mp3",  # relative: no guessing by the ending
        "C:\\Zed\\01 - Intro.mp3",  # only the file name agrees
    ],
)
def test_a_name_alone_never_matches(location):
    index = _PathIndex(["/music/ABBA/01 - Intro.mp3"])
    assert index.find(location, "/music/lists") is None


@pytest.mark.parametrize(
    "extinf, found",
    [
        ("#EXTINF:100,Band - Halo", True),
        ("#EXTINF:100,Queen - Halo", False),
        ("#EXTINF:100,Band - Other", False),
        ("#EXTINF:200,Band - Halo", False),
    ],
)
def test_an_ending_match_is_refused_when_extinf_disagrees(tmp_path, extinf, found):
    song = _song(tmp_path / "Band" / "h.flac", "Halo", "Band")
    _song(tmp_path / "Band" / "other.flac", "Unrelated", "Band")
    _m3u(tmp_path / "a.m3u", extinf, "C:\\x\\Band\\h.flac", "Band/other.flac")
    listed = _lists(_Api(tmp_path), tmp_path)
    assert (song in listed[0]["paths"]) is found


@pytest.mark.parametrize(
    "lines, found",
    [
        (["D:\\Queen\\CD1\\01 - Intro.mp3"], False),
        (["#EXTINF:-1,Intro", "D:\\Queen\\CD1\\01 - Intro.mp3"], False),
        (["#EXTINF:-1,ABBA - Intro", "D:\\x\\CD1\\01 - Intro.mp3"], True),
        (["D:\\x\\ABBA\\CD1\\01 - Intro.mp3"], True),
    ],
)
def test_a_folder_and_a_file_name_alone_are_not_enough(tmp_path, lines, found):
    song = _song(tmp_path / "ABBA" / "CD1" / "01 - Intro.mp3", "Intro", "ABBA")
    _song(tmp_path / "other.flac", "Unrelated", "Band")
    _m3u(tmp_path / "a.m3u", *lines, "other.flac")
    assert (song in _lists(_Api(tmp_path), tmp_path)[0]["paths"]) is found


def test_many_equal_file_names_are_indexed_by_ending():
    index = _PathIndex([f"/m/{i}/D/01.flac" for i in range(100)])
    assert index.suffixes["d/01.flac"] is None
    assert index.find("C:\\x\\7\\D\\01.flac", "/m") == "/m/7/D/01.flac"


def test_an_entry_or_row_that_cannot_be_read_hides_nothing_else(tmp_path):
    one = _song(tmp_path / "One.flac")
    _m3u(tmp_path / "bad.m3u", "file://[oops/x.mp3", "One.flac")
    api = _Api(tmp_path)
    assert [(p["paths"], p["missing"]) for p in _lists(api, tmp_path)] == [([one], 1)]
    with db.transaction() as conn:
        conn.execute(
            "INSERT INTO m3u_playlists VALUES (?, ?, 1, 1, '[1]')",
            (str(tmp_path / "broken.m3u"), str(tmp_path)),
        )
    assert [p["name"] for p in api.get_file_playlists()["playlists"]] == ["bad"]


def test_a_bad_file_does_not_block_the_others(tmp_path, monkeypatch):
    good = _m3u(tmp_path / "good.m3u", "a.flac")
    huge = _m3u(tmp_path / "huge.m3u", "#EXTINF:" + "9" * 400 + ",A - B", "x.mp3")
    unnamed = tmp_path / "caf\udce9.m3u"
    real_stat, real_read = os.stat, Path.read_bytes
    with monkeypatch.context() as patch:
        patch.setattr(
            m3u_library.os,
            "stat",
            lambda p, **kw: real_stat(good if "caf" in str(p) else p, **kw),
        )
        patch.setattr(
            Path,
            "read_bytes",
            lambda self: real_read(good if "caf" in str(self) else self),
        )
        m3u_library.update(str(tmp_path), [unnamed, huge, good], True)
    kept = {Path(path).name: entries for path, _, entries in m3u_library.stored()}
    assert len(kept["huge.m3u"]) == 1
    assert len(kept["good.m3u"]) == 1


def test_only_the_library_folders_playlists_are_shown(tmp_path):
    kept, removed = tmp_path / "kept", tmp_path / "removed"
    _song(kept / "A.flac")
    _song(removed / "B.flac")
    _m3u(kept / "a.m3u", "A.flac")
    _m3u(removed / "b.m3u", "B.flac")
    api = _Api(tmp_path)
    player_library.sync([str(kept), str(removed)])

    def names(*folders):
        res = api.get_file_playlists([str(f) for f in folders])
        return [p["name"] for p in res["playlists"]]

    assert names(kept, removed) == ["a", "b"]
    assert names(kept) == ["a"]
    assert names() == []
    # Unreachable but still listed: kept.
    removed.rename(tmp_path / "away")
    assert names(kept, removed) == ["a", "b"]


def test_nested_folders_do_not_read_an_unchanged_file_again(tmp_path, monkeypatch):
    inner = tmp_path / "inner"
    playlist = _m3u(inner / "a.m3u", "x.flac")
    m3u_library.update(str(tmp_path), [playlist], True)
    read: list[Path] = []
    with monkeypatch.context() as patch:
        patch.setattr(Path, "read_bytes", lambda self: read.append(self) or b"")
        for _ in range(2):
            m3u_library.update(str(inner), [playlist], True)
            m3u_library.update(str(tmp_path), [playlist], True)
    assert read == []


def test_utf16_with_a_bom():
    for encoding in ("utf-16-le", "utf-16-be"):
        data = "\ufeff#EXTM3U\r\nà.flac\r\n".encode(encoding)
        assert [e["location"] for e in m3u_library.parse(data)] == ["à.flac"]
