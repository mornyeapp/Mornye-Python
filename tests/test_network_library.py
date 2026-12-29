"""A Player library read straight from SMB, with no mount
(core/network_library.py), through a stand-in for smbclient that keeps the
share in a temporary folder."""

from __future__ import annotations

import io
import os
import sys
from pathlib import Path
from types import ModuleType

import pytest
from mutagen.flac import FLAC, Picture
from PIL import Image

from mornye.api_mixins import library_tools as lt
from mornye.app import MornyeAPI
from mornye.core import network_destinations as nd
from mornye.core import network_library as nl

PROFILE = nd.validate_profile(
    {
        "id": "nas-profile-1",
        "name": "Home NAS",
        "host": "nas.local",
        "share": "Music",
        "subdirectory": "Mornye",
        "username": "me",
    }
)


def _flac(path: Path, cover: bytes | None = None, **tags: str) -> None:
    """A FLAC mutagen reads: STREAMINFO for 3 s of 44.1 kHz stereo, tags."""
    path.parent.mkdir(parents=True, exist_ok=True)
    rate, channels, bits, total = 44100, 2, 16, 44100 * 3
    packed = (rate << 44) | ((channels - 1) << 41) | ((bits - 1) << 36) | total
    info = (4096).to_bytes(2, "big") * 2 + b"\0" * 6 + packed.to_bytes(8, "big")
    path.write_bytes(b"fLaC" + bytes([0x80, 0, 0, 34]) + info + b"\0" * 16)
    audio = FLAC(path)
    audio.add_tags()
    for key, value in tags.items():
        audio[key] = value
    if cover:
        picture = Picture()
        picture.type, picture.mime, picture.data = 3, "image/png", cover
        audio.add_picture(picture)
    audio.save()


def _png() -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (300, 300), (200, 30, 30)).save(out, format="PNG")
    return out.getvalue()


@pytest.fixture
def share(tmp_path, monkeypatch):
    """`\\\\nas.local\\Music` is `tmp_path/share`."""
    root = tmp_path / "share"
    root.mkdir()

    def local(unc: str) -> str:
        prefix = r"\\nas.local\Music"
        assert unc.lower().startswith(prefix.lower()), unc
        rest = [p for p in unc[len(prefix) :].split("\\") if p]
        return str(root.joinpath(*rest))

    client = ModuleType("smbclient")
    client.sessions = []
    client.register_session = lambda host, **kw: client.sessions.append(
        (host, kw.get("username"), kw.get("password"))
    )
    client.scandir = lambda p: os.scandir(local(p))
    client.stat = lambda p: os.stat(local(p))
    client.open_file = lambda p, mode="rb": open(local(p), mode)  # noqa: SIM115
    client.replace = lambda a, b: os.replace(local(a), local(b))
    client.remove = lambda p: os.remove(local(p))
    client.makedirs = lambda p, exist_ok=False: os.makedirs(local(p), exist_ok=exist_ok)
    monkeypatch.setitem(sys.modules, "smbclient", client)

    monkeypatch.setattr(nd.DESTINATIONS, "list", lambda: [{"id": PROFILE.id}])
    monkeypatch.setattr(
        nd.DESTINATIONS, "get", lambda pid: PROFILE if pid == PROFILE.id else None
    )
    monkeypatch.setattr(nd.DESTINATIONS, "credentials", lambda profile, **_k: "pw")
    monkeypatch.setattr(nl, "cache_dir", lambda: tmp_path / "cache")
    nl.forget_sources()
    yield root, client
    nl.forget_sources()


def test_keys_keep_names_as_written_and_refuse_dot_dot() -> None:
    assert nl.canonical_root("smb://me@NAS.local/Music/Rock%20Pop/") == (
        "smb://nas.local/Music/Rock Pop"
    )
    assert nl.display_name("smb://nas/Music/A/50% #1.flac") == "50% #1.flac"
    with pytest.raises(ValueError):
        nl.canonical_root("smb://nas/Music/../secret")
    assert nl.is_remote("smb://nas/Music") and nl.is_remote("https://dav/x")
    assert not nl.is_remote("/Volumes/Music")


def test_only_paths_under_a_saved_destination_are_known(share) -> None:
    assert nl.is_known("smb://nas/Music/Anything/song.flac")  # short host name
    assert not nl.is_known("smb://nas.local/Other/song.flac")
    assert not nl.is_known("smb://elsewhere/Music/song.flac")
    assert not nl.is_known("https://dav.example/Music")
    assert not nl.is_known("smb://nas.local/Music/../Other/x.flac")


def test_saved_destinations_are_offered_unless_mounted(share) -> None:
    from mornye.core.network_paths import Mount

    assert nl.saved_libraries([]) == [
        {"label": "Home NAS", "url": "smb://nas.local/Music/Mornye", "type": "smb"}
    ]
    mounted = [Mount("nas", "music", "/Volumes/Music", "smbfs")]
    assert nl.saved_libraries(mounted) == []


def test_listing_and_rows_come_from_the_server(share) -> None:
    root, client = share
    _flac(
        root / "Albums" / "Artist" / "01 Song #1.flac",
        title="Song",
        artist="Artist",
        album="Album",
        tracknumber="1/10",
        date="2021-04-02",
        genre="Rock",
    )
    _flac(root / "Albums" / ".hidden" / "x.flac", title="Hidden")
    (root / "Albums" / "notes.txt").write_text("not audio")

    files = nl.list_audio("smb://nas.local/Music/Albums")
    assert [f.key for f in files] == [
        "smb://nas.local/Music/Albums/Artist/01 Song #1.flac"
    ]
    row = nl.read_row(files[0])
    assert isinstance(row.pop("bitrate"), int)  # from the file's size and length
    assert row == {
        "path": "smb://nas.local/Music/Albums/Artist/01 Song #1.flac",
        "title": "Song",
        "artist": "Artist",
        "album": "Album",
        "album_artist": "",
        "artists": [],
        "album_artists": [],
        "track": 1,
        "disc": 0,
        "year": "2021",
        "genre": "Rock",
        "isrc": "",
        "source_url": "",
        "duration_s": 3.0,
        "format": "FLAC",
        "codec": "FLAC",
        "lossless": True,
        "bit_depth": 16,
        "sample_rate": 44100,
    }
    # The saved destination's own account.
    assert client.sessions[0] == ("nas.local", "me", "pw")


def test_a_cover_is_read_without_copying_the_file(share, tmp_path) -> None:
    root, _client = share
    _flac(root / "a.flac", cover=_png(), title="A")
    jpeg = nl.thumbnail_jpeg("smb://nas.local/Music/a.flac", 96)
    with Image.open(io.BytesIO(jpeg)) as img:
        assert img.format == "JPEG" and max(img.size) == 96
    assert not (tmp_path / "cache").exists()


def test_a_copy_is_made_once_and_edits_go_back_whole(share) -> None:
    root, _client = share
    _flac(root / "a.flac", title="Old")
    key = "smb://nas.local/Music/a.flac"
    first = nl.materialize(key)
    assert first.read_bytes() == (root / "a.flac").read_bytes()
    assert nl.materialize(key) == first  # same version: same copy

    audio = FLAC(first)
    audio["title"] = "New"
    audio.save()
    nl.write_back(key, first)
    assert FLAC(root / "a.flac")["title"] == ["New"]
    # No temporary file is left next to the track.
    assert sorted(p.name for p in root.iterdir()) == ["a.flac"]


def test_the_cache_drops_the_oldest_copies_first(share, tmp_path) -> None:
    cache = tmp_path / "cache"
    cache.mkdir()
    old, keep = cache / "old.flac", cache / "keep.flac"
    old.write_bytes(b"x" * 600)
    os.utime(old, (1, 1))
    keep.write_bytes(b"y" * 600)
    nl._prune(keep=keep, limit=1000)
    assert not old.exists() and keep.exists()


# ── through the Player ───────────────────────────────────────────────────


@pytest.fixture
def api(tmp_path, monkeypatch, share):
    api = MornyeAPI()
    api.download_dir = str(tmp_path / "downloads")
    Path(api.download_dir).mkdir()
    monkeypatch.setattr(lt, "_network_roots_cached", lambda: [])
    import mornye.core.network_paths as np_

    monkeypatch.setattr(np_.sys, "platform", "darwin")
    monkeypatch.setattr(np_, "current_mounts", lambda: [])
    return api


def test_a_share_that_will_not_mount_is_read_directly(api, monkeypatch) -> None:
    started = []
    monkeypatch.setattr(
        lt.threading,
        "Thread",
        lambda target, args, daemon: type(
            "T", (), {"start": lambda self: started.append(args)}
        )(),
    )
    res = api.scan_music_library(["smb://nas/Music/Albums"])
    assert res["status"] == "started", res
    assert res["folders"] == ["smb://nas/Music/Albums"]


def test_a_share_with_no_saved_destination_says_how_to_add_one(api) -> None:
    res = api.scan_music_library(["smb://nas/Other"])
    assert res["status"] == "error"
    assert "not mounted" in res["error"]
    assert "Network destinations" in res["error"]


def test_the_scan_stores_rows_keyed_by_the_network_path(api, share, monkeypatch):
    root, _client = share
    _flac(root / "Albums" / "b.flac", title="B", artist="X")
    pushed = []
    monkeypatch.setattr(api, "_push", lambda name, data: pushed.append((name, data)))
    from mornye.core import player_library

    stored = []
    monkeypatch.setattr(player_library, "stored_rows", lambda roots: {})
    monkeypatch.setattr(player_library, "store", lambda rows: stored.extend(rows))
    monkeypatch.setattr(player_library, "forget", lambda paths: None)
    api._library_scan_id = 7
    api._scan_music_library_thread(7, ["smb://nas.local/Music/Albums"])
    rows = [i for n, d in pushed if n == "app_library_scan_chunk" for i in d["items"]]
    assert [r["title"] for r in rows] == ["B"]
    assert stored[0][0] == "smb://nas.local/Music/Albums/b.flac"
    assert any(n == "app_library_scan_finished" for n, _d in pushed)


def test_playback_and_tags_use_a_local_copy(api, share):
    root, _client = share
    _flac(root / "c.flac", title="C", artist="Y")
    key = "smb://nas.local/Music/c.flac"
    assert api._is_approved_path(key)
    assert not api._is_approved_path("smb://nas.local/Other/c.flac")

    tags = api.read_file_tags(key)
    assert tags["status"] == "ok" and tags["tags"]["TITLE"] == "C"

    res = api.save_file_tags(key, {"TITLE": "C (edit)"})
    # Not in the Edit History: the file was edited in a copy, not in place.
    assert res == {"status": "ok", "edit_id": None}
    assert FLAC(root / "c.flac")["title"] == ["C (edit)"]

    played = api.prepare_playback(key, local_url=False, native=True)
    assert played["status"] == "ok", played
    assert Path(played["path"]).is_relative_to(nl.cache_dir())


def test_moving_files_needs_the_share_mounted(api) -> None:
    res = api.plan_library_reorganize("smb://nas.local/Music", "{artist}")
    assert res["status"] == "error" and "mount" in res["error"]


def test_multi_user_accounts_cannot_use_the_saved_destinations(api) -> None:
    api.owner = "alice"
    assert not api._is_approved_path("smb://nas.local/Music/c.flac")


def test_a_share_mounted_after_the_cache_was_filled_is_approved(
    tmp_path, monkeypatch
) -> None:
    """Mornye mounts the share a library folder names; the mounted-shares
    cache was filled moments before, without it, and must not refuse it."""
    import time

    import mornye.core.network_paths as np_

    mounted = tmp_path / "Volumes" / "musica"
    (mounted / "Musica").mkdir(parents=True)
    api = MornyeAPI()
    api.download_dir = str(tmp_path / "downloads")
    monkeypatch.setattr(lt.Path, "home", classmethod(lambda cls: tmp_path / "home"))
    monkeypatch.setitem(lt._network_roots_state, "at", time.monotonic())
    monkeypatch.setitem(lt._network_roots_state, "roots", [])  # before the mount
    monkeypatch.setattr(np_, "network_roots", lambda: [mounted])
    assert api._is_approved_path(str(mounted / "Musica"))
    assert not api._is_approved_path(str(tmp_path / "elsewhere"))
