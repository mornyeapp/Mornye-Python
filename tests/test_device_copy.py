"""Copying songs to a player (core/device_copy.py, api_mixins/device_copy.py)."""

from __future__ import annotations

import errno
import hashlib
import os
import shutil
import subprocess
import sys
import threading
import unicodedata
from pathlib import Path

import pytest
from mutagen.id3 import APIC, TALB, TIT2, TPE1, TRCK

from mornye.api_mixins import device_copy as mixin
from mornye.core import device_copy, player_library
from mornye.core.library_scan import read_track_row
from mornye.core.paths import inside_roots
from mornye.core.tagger import read_embedded_tags
from mornye.webapp import ALLOWED_METHODS

REPO = Path(__file__).resolve().parents[1]


def _tags(path, **extra):
    return {"title": Path(path).stem, "artist": "Artist", "album": "Album", **extra}


def _file(path, data=b"audio"):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    os.utime(path, (1_600_000_000, 1_600_000_000))
    return str(path)


def _copy(paths, device, fmt="original", **kwargs):
    kwargs.setdefault("cancel", threading.Event())
    kwargs.setdefault("approved", lambda p: True)
    kwargs.setdefault("tags_of", _tags)
    return device_copy.copy_songs([str(p) for p in paths], str(device), fmt, **kwargs)


def _tree(root):
    return {
        p.relative_to(root).as_posix(): (
            hashlib.sha256(p.read_bytes()).hexdigest() if p.is_file() else ""
        )
        for p in sorted(Path(root).rglob("*"))
    }


@pytest.fixture
def places(tmp_path):
    library, device = tmp_path / "library", tmp_path / "device"
    library.mkdir()
    device.mkdir()
    return library, device


def test_layout_lyrics_and_a_second_run_copies_nothing(places):
    library, device = places
    song = _file(library / "Song.flac")
    _file(library / "Song.lrc", b"[00:01.00]la")

    def tags(path):
        return _tags(path, album_artist="Band", track=3)

    first = _copy([song], device, tags_of=tags)
    assert (first["copied"], first["error"]) == (1, "")
    target = device / "Music" / "Band" / "Album" / "03 - Song.flac"
    assert target.read_bytes() == b"audio"
    assert target.with_suffix(".lrc").read_bytes() == b"[00:01.00]la"
    assert abs(target.stat().st_mtime - 1_600_000_000) <= 2
    before = _tree(device)
    second = _copy([song], device, tags_of=tags)
    assert (second["copied"], second["present"], second["different"]) == (0, 1, 0)
    assert _tree(device) == before


@pytest.mark.parametrize("name", ["Music", "MUSIC"])
def test_a_folder_named_music_is_used_directly(places, name):
    library, device = places
    music = device / name
    music.mkdir()
    leftover = music / f".mornye-copy-{'0' * 32}.part"
    _file(leftover)
    result = _copy([_file(library / "Song.flac")], music, playlist=("id", "Mix"))
    assert (result["copied"], result["playlist"]) == (1, "Mix.m3u8")
    assert (music / "Artist" / "Album" / "Song.flac").is_file()
    assert "\nArtist/Album/Song.flac\n" in (music / "Mix.m3u8").read_text("utf-8")
    assert sorted(p.name for p in music.iterdir()) == ["Artist", "Mix.m3u8"]


@pytest.mark.parametrize(
    "shift,size,verdict",
    [
        (3600, 5, "present"),
        (-3600, 5, "present"),
        (3602, 5, "present"),
        (3610, 5, "different"),
        (1800, 5, "different"),
        (7200, 5, "different"),
        (3600, 6, "different"),
    ],
)
def test_a_clock_change_of_one_hour_is_the_same_song(places, shift, size, verdict):
    library, device = places
    song = _file(library / "Song.flac")
    _copy([song], device)
    target = device / "Music" / "Artist" / "Album" / "Song.flac"
    target.write_bytes(b"x" * size)
    os.utime(target, (1_600_000_000 + shift, 1_600_000_000 + shift))
    assert _copy([song], device)[verdict] == 1


def test_disc_prefix_when_the_album_has_several(places):
    library, device = places
    one, two = _file(library / "a.flac"), _file(library / "b.flac")
    discs = {one: 1, two: 2}
    _copy([one, two], device, tags_of=lambda p: _tags(p, track=1, disc=discs[str(p)]))
    names = sorted(p.name for p in (device / "Music" / "Artist" / "Album").iterdir())
    assert names == ["1-01 - a.flac", "2-01 - b.flac"]


def test_a_foreign_file_is_kept(places):
    library, device = places
    song = _file(library / "Song.flac")
    foreign = device / "Music" / "Artist" / "Album" / "Song.flac"
    _file(foreign, b"someone else's")
    _file(foreign.with_suffix(".lrc"), b"theirs")
    _file(library / "Song.lrc", b"ours")
    result = _copy([song], device, playlist=("id", "Mix"))
    assert (result["different"], result["copied"]) == (1, 0)
    assert foreign.read_bytes() == b"someone else's"
    assert foreign.with_suffix(".lrc").read_bytes() == b"theirs"


@pytest.mark.parametrize(
    "value",
    ["CON", "nul.txt", "COM1", "..", ".rockbox", 'a<>:"/\\|?*\x01b', "end. . ", ""],
)
def test_safe_names(value):
    name = device_copy.safe_name(value)
    assert name and name not in (".", "..")
    assert not set('<>:"/\\|?*\x01') & set(name)
    assert name[-1] not in ". " and name[0] != "."
    assert name.split(".")[0].casefold() not in ("con", "nul", "com1")


def test_long_names_are_cut_between_characters():
    name = device_copy.safe_name("曲" * 100, suffix=".flac")
    assert name.endswith(".flac") and len(name.encode("utf-8")) <= 120
    assert name[:-5] == "曲" * 38


def test_names_equal_but_for_case_or_accents_get_a_number(places):
    library, device = places
    titles = ["Caf\u00e9", "cafe\u0301", "CAF\u00c9"]
    songs = [_file(library / str(i) / "x.flac", bytes([i])) for i in range(3)]
    by_path = dict(zip(songs, titles, strict=True))
    result = _copy(songs, device, tags_of=lambda p: _tags(p, title=by_path[str(p)]))
    assert result["copied"] == 3
    names = sorted(p.name for p in (device / "Music" / "Artist" / "Album").iterdir())
    assert len({unicodedata.normalize("NFC", n).casefold() for n in names}) == 3
    assert any(n.endswith("(3).flac") for n in names)


def test_leftover_temp_files_and_only_those_are_removed(places):
    library, device = places
    album = device / "Music" / "Artist" / "Album"
    ours = album / f".mornye-copy-{'0' * 32}.part"
    theirs = album / ".mornye-copy-notes.part"
    _file(ours)
    _file(theirs)
    _copy([_file(library / "Song.flac")], device)
    assert not ours.exists() and theirs.exists()


def _symlink(link, target):
    try:
        os.symlink(target, link, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks not available")


def test_destinations_that_are_refused(places, tmp_path):
    library, device = places
    data = tmp_path / "data"
    data.mkdir()
    (library / "sub").mkdir()
    (device / ".rockbox").mkdir()

    def why(destination):
        return device_copy.destination_error(
            str(destination), [str(library)], str(data)
        )

    assert why(device) == ""
    for refused in (library, library / "sub", tmp_path, data, device / ".rockbox"):
        assert why(refused), refused
    assert why(device / "gone") and not (device / "gone").exists()
    assert device_copy.destination_error(
        str(device), [], str(data), [str(device / "songs")]
    )
    _symlink(tmp_path / "link", library)
    assert why(tmp_path / "link")


def test_a_linked_folder_on_the_device_is_not_followed(places):
    library, device = places
    song = _file(library / "Song.flac")
    _symlink(device / "Music", library)
    before = _tree(library)
    result = _copy([song], device)
    assert (result["failed"], result["copied"]) == (1, 0)
    assert _tree(library) == before


def test_a_vanished_device_stops_the_run_and_is_not_recreated(places):
    library, device = places
    songs = [_file(library / f"{n}.flac") for n in "abc"]

    def unplug(state):
        if state["done"] == 1 and device.exists():
            shutil.rmtree(device)

    result = _copy(songs, device, progress=unplug, playlist=("id", "Mix"))
    assert result["error"] == device_copy.GONE
    assert not device.exists()


def test_another_device_at_the_same_path_stops_the_run(places, monkeypatch):
    library, device = places
    songs = [_file(library / f"{n}.flac") for n in "abc"]
    real, root, changed = os.stat, os.path.realpath(device), []

    def stat(path, *args, **kwargs):
        found = real(path, *args, **kwargs)
        if changed and str(path) == root:
            values = list(found)
            values[2] += 1  # st_dev
            return os.stat_result(values)
        return found

    monkeypatch.setattr(device_copy.os, "stat", stat)
    result = _copy(songs, device, progress=lambda s: s["done"] and changed.append(1))
    assert (result["error"], result["copied"]) == (device_copy.GONE, 1)


def test_a_full_device_stops_the_run_and_leaves_no_partial_song(places, monkeypatch):
    library, device = places
    songs = [_file(library / f"{n}.flac") for n in "ab"]

    def full(fd):
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(device_copy.os, "fsync", full)
    result = _copy(songs, device, playlist=("id", "Mix"))
    assert (result["error"], result["playlist"]) == (device_copy.FULL, "")
    assert not [p for p in device.rglob("*") if p.is_file()]


def test_free_space_is_checked_before_originals(places, monkeypatch):
    library, device = places
    monkeypatch.setattr(device_copy, "free_bytes", lambda folder: 2)
    result = _copy([_file(library / "a.flac")], device)
    assert "needed" in result["error"]
    assert not list(device.iterdir())


def test_cancel_in_the_middle_of_a_file(places, monkeypatch):
    library, device = places
    songs = [_file(library / "a.flac", b"x" * 100)]
    cancel = threading.Event()
    monkeypatch.setattr(device_copy, "CHUNK_BYTES", 10)
    check = device_copy._Copy.check
    calls = []

    def later(self):
        calls.append(1)
        if len(calls) > 6:
            cancel.set()
        check(self)

    monkeypatch.setattr(device_copy._Copy, "check", later)
    result = _copy(songs, device, cancel=cancel, playlist=("id", "Mix"))
    assert result["cancelled"] and len(calls) > 6
    assert not [p for p in device.rglob("*") if p.is_file()]


def test_playlist_is_ours_to_replace_and_nothing_else(places):
    library, device = places
    a, b = _file(library / "a.flac"), _file(library / "b.flac")
    foreign = device / "Music" / "Mix.m3u8"
    _file(foreign, b"#EXTM3U\nmine.mp3\n")
    first = _copy([a], device, playlist=("id", "Mix"))
    assert first["playlist"] == "Mix (2).m3u8"
    ours = device / "Music" / "Mix (2).m3u8"
    assert "Artist/Album/a.flac\n" in ours.read_text(encoding="utf-8")
    second = _copy([a, b], device, playlist=("id", "Mix"))
    assert second["playlist"] == "Mix (2).m3u8"
    assert "Artist/Album/b.flac\n" in ours.read_text(encoding="utf-8")
    assert foreign.read_bytes() == b"#EXTM3U\nmine.mp3\n"
    # A run that stops early keeps the complete list.
    before = ours.read_bytes()
    cancel = threading.Event()
    stopped = _copy(
        [a, b],
        device,
        playlist=("id", "Mix"),
        cancel=cancel,
        progress=lambda s: s["done"] == 1 and cancel.set(),
    )
    assert stopped["cancelled"] and ours.read_bytes() == before


def test_a_song_that_cannot_be_read_is_left_out_of_the_playlist(places):
    library, device = places
    result = _copy(
        [_file(library / "a.flac"), library / "gone.flac"],
        device,
        playlist=("id", "Mix"),
    )
    assert (result["copied"], result["failed"]) == (1, 1)
    assert "gone" not in (device / "Music" / "Mix.m3u8").read_text(encoding="utf-8")


def test_conversion_never_touches_the_library(places, monkeypatch):
    library, device = places
    flac, mp3 = _file(library / "Song.flac"), _file(library / "Song.mp3", b"mp3!")
    monkeypatch.setattr(
        device_copy, "_needs_converting", lambda p: (p.suffix == ".flac", False)
    )
    made = []

    def fake(copy, choice):
        assert library not in copy.parents
        made.append(copy)
        out = copy.with_suffix(".mp3")
        out.write_bytes(b"converted")
        return out

    before = _tree(library)
    result = _copy([flac, mp3], device, "mp3", converter=fake)
    assert _tree(library) == before
    assert result["copied"] == 2 and len(made) == 1
    album = device / "Music" / "Artist" / "Album"
    assert sorted(p.read_bytes() for p in album.iterdir()) == [b"converted", b"mp3!"]
    again = _copy([flac, mp3], device, "mp3", converter=fake)
    assert (again["copied"], again["present"], len(made)) == (0, 2, 1)


def test_a_song_handed_back_unconverted_is_copied_as_it_is(places, monkeypatch):
    library, device = places
    monkeypatch.setattr(device_copy, "_needs_converting", lambda p: (True, False))
    song = _file(library / "Atmos.m4a")
    result = _copy([song], device, "mp3", converter=lambda copy, choice: copy)
    assert (result["copied"], result["dolby"]) == (1, 1)
    assert (device / "Music" / "Artist" / "Album" / "Atmos.m4a").is_file()


def test_a_conversion_under_the_same_name_counts_as_converted(places, monkeypatch):
    library, device = places
    monkeypatch.setattr(device_copy, "_needs_converting", lambda p: (True, False))

    def fake(copy, choice):
        made = copy.with_name("made")
        made.write_bytes(b"aac")
        os.replace(made, copy)
        return copy

    result = _copy([_file(library / "Alac.m4a")], device, "aac", converter=fake)
    assert (result["copied"], result["dolby"]) == (1, 0)
    assert (device / "Music" / "Artist" / "Album" / "Alac.m4a").read_bytes() == b"aac"


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not installed")
def test_real_alac_to_aac(places):
    library, device = places
    song = library / "Song.m4a"
    subprocess.run(
        ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=duration=1"]
        + ["-c:a", "alac", str(song)],
        check=True,
    )
    before = _tree(library)
    result = _copy([song], device, "aac")
    assert (result["copied"], result["dolby"], result["error"]) == (1, 0, "")
    assert _tree(library) == before
    from mutagen.mp4 import MP4

    out = device / "Music" / "Artist" / "Album" / "Song.m4a"
    assert MP4(out).info.codec.startswith("mp4a")


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not installed")
@pytest.mark.parametrize("fmt,ext", [("mp3", ".mp3"), ("aac", ".m4a")])
def test_real_conversion_keeps_tags_and_cover(places, fmt, ext):
    library, device = places
    song = library / "Song.wav"
    subprocess.run(
        ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=duration=1", str(song)],
        check=True,
    )
    from mutagen.wave import WAVE

    wave = WAVE(song)
    wave.add_tags()
    for frame in (
        TIT2(encoding=3, text="Titolo"),
        TPE1(encoding=3, text="Artist"),
        TALB(encoding=3, text="Album"),
        TRCK(encoding=3, text="2"),
        APIC(encoding=3, mime="image/jpeg", type=3, data=b"\xff\xd8\xff\xd9"),
    ):
        wave.tags.add(frame)
    wave.save()
    _file(library / "Song.mp3", b"keep me")
    before = _tree(library)
    result = _copy([song], device, fmt, tags_of=lambda p: read_track_row(Path(p)))
    assert (result["copied"], result["error"]) == (1, "")
    assert _tree(library) == before
    out = device / "Music" / "Artist" / "Album" / f"02 - Titolo{ext}"
    tags = read_embedded_tags(out)
    assert tags.tags["TITLE"] == "Titolo" and tags.cover_data


class _Api(mixin.DeviceCopyMixin):
    def __init__(self, root):
        self.root, self.events, self.saved = root, [], {}
        self.owner, self.download_dir, self._window = "", str(root), None

    def load_settings(self):
        return {}

    def _read_saved_settings(self):
        return self.saved

    def _update_settings(self, changes):
        self.saved.update(changes)

    def log(self, *args):
        pass

    def _push(self, name, state):
        self.events.append(state)

    def _is_approved_path(self, path):
        return inside_roots(path, [self.root])


def test_the_api_counts_what_it_leaves_out_and_remembers(places, tmp_path):
    library, device = places
    song = _file(library / "Song.flac")
    api = _Api(library)
    paths = [
        song,
        "phone://x",
        "smb://nas/a.flac",
        str(library / "a.cue#track-1"),
        str(library / "missing.flac"),
        _file(tmp_path / "outside.flac"),
    ]
    info = api.get_device_copy(paths)
    assert (info["songs"], info["bytes"]) == (1, 5)
    assert info["skipped"] == dict.fromkeys(
        ("phone", "network", "cue", "missing", "outside"), 1
    )
    refused = api.start_device_copy(paths, str(library), "original")
    assert refused["status"] == "error"
    assert api.start_device_copy(paths, str(device), "original") == {
        "status": "ok",
        "started": True,
    }
    run = mixin._runs.get("")
    if run:
        run[1].join(20)
    assert api.events[-1]["running"] is False and api.events[-1]["copied"] == 1
    assert api.get_device_copy([song])["destination"] == str(device)
    assert api.choose_device_folder() == {"status": "unsupported"}


def _run(api, *args):
    result = api.start_device_copy(*args)
    run = mixin._runs.get("")
    if run and run[1].is_alive():
        run[1].join(20)
    return result


@pytest.mark.parametrize("written", ["smb://nas/Music", r"\\nas\Music", "~/lib"])
def test_library_folders_are_read_as_the_scanner_does(places, monkeypatch, written):
    library, device = places
    song = _file(library / "Artist" / "s.flac")
    (library / "Other").mkdir()

    def resolve(raw, **kwargs):
        assert kwargs == {"auto_mount": False}
        return (str(library), "") if raw == written else (raw, "")

    monkeypatch.setattr("mornye.core.network_paths.resolve_library_path", resolve)
    other = str(library / "Other")
    api = _Api(library)
    api.download_dir = str(device.parent / "downloads")
    result = _run(api, [song], other, "original", "", [written])
    assert result["status"] == "error"
    assert not list((library / "Other").iterdir())


def test_a_destination_of_the_stored_library_is_refused(places, tmp_path):
    library, device = places
    song = _file(library / "s.flac")
    stick = tmp_path / "stick"
    old = _file(stick / "Music" / "old.flac")
    (stick / "Music" / "new").mkdir()
    player_library.store([(old, 1, 1, {"path": old})])
    for destination in (stick, stick / "Music", stick / "Music" / "new"):
        result = _run(_Api(library), [song], str(destination))
        assert "library" in result.get("error", ""), destination
    os.unlink(old)  # a stale row blocks nothing
    assert _run(_Api(library), [song], str(stick))["status"] == "ok"


def test_settings_that_cannot_be_saved_do_not_block_later_copies(places):
    library, device = places
    song = _file(library / "s.flac")
    api = _Api(library)

    def fail(changes):
        raise OSError(errno.ENOSPC, "full")

    api._update_settings = fail
    try:
        for _ in range(2):
            assert _run(api, [song], str(device)) == {"status": "ok", "started": True}
    finally:
        mixin._runs.clear()


def test_an_original_already_there_is_not_the_converted_song(places, monkeypatch):
    library, device = places
    monkeypatch.setattr(device_copy, "_needs_converting", lambda p: (True, False))
    monkeypatch.setattr(
        "mornye.core.transcode.source_is_lossless",
        lambda p: Path(p).read_bytes() == b"alac",
    )
    song = _file(library / "s.m4a", b"alac")
    _copy([song], device)
    result = _copy([song], device, "aac", converter=lambda c, ch: c)
    assert (result["present"], result["different"]) == (0, 1)


def _same_title(path):
    return _tags(path, title="x")


def test_names_do_not_depend_on_the_order(places):
    library, device = places
    a = _file(library / "1" / "x.mp3", b"a" * 9)
    b = _file(library / "2" / "x.mp3", b"b" * 5)
    c = _file(library / "x.flac", b"c" * 7)
    assert _copy([a, b, c], device, tags_of=_same_title)["copied"] == 3
    before = _tree(device)
    assert [n for n in before if n.startswith("Music/Artist/Album/")] == [
        "Music/Artist/Album/x (2).mp3",
        "Music/Artist/Album/x.flac",
        "Music/Artist/Album/x.mp3",
    ]
    for order in ([c, b, a], [b], [c], [a]):
        result = _copy(order, device, tags_of=_same_title)
        assert (result["copied"], result["present"]) == (0, len(order))
    assert _tree(device) == before


def test_a_song_alone_on_the_device_is_not_taken_by_its_namesake(places):
    library, device = places
    a = _file(library / "1" / "x.mp3", b"a" * 9)
    b = _file(library / "2" / "x.mp3", b"b" * 5)
    _copy([b], device)
    result = _copy([a, b], device)
    assert (result["copied"], result["present"]) == (1, 1)
    assert len(list((device / "Music" / "Artist" / "Album").iterdir())) == 2


def test_two_songs_of_a_run_are_never_one(places, monkeypatch):
    library, device = places
    monkeypatch.setattr(device_copy, "_needs_converting", lambda p: (True, False))
    a, b = (_file(library / n / "x.flac", n.encode()) for n in "ab")

    def fake(copy, choice):
        out = copy.with_suffix(".mp3")
        out.write_bytes(copy.read_bytes())
        return out

    _copy([a], device, "mp3", converter=fake)
    result = _copy([a, b], device, "mp3", converter=fake)
    assert (result["present"], result["copied"]) == (1, 1)


def test_a_song_handed_back_never_takes_another_songs_file(places, monkeypatch):
    library, device = places
    a = _file(library / "1" / "x.m4a", b"aaaa")
    b = _file(library / "2" / "x.m4a", b"bbbb")
    monkeypatch.setattr(
        device_copy, "_needs_converting", lambda p: (p.parent.name == "2", False)
    )
    result = _copy(
        [a, b], device, "mp3", converter=lambda c, ch: c, tags_of=_same_title
    )
    assert (result["copied"], result["present"], result["different"]) == (1, 0, 1)


def test_different_lyrics_do_not_share_a_name(places):
    library, device = places
    songs = [_file(library / "x.flac", b"a"), _file(library / "2" / "x.mp3", b"b")]
    _file(library / "x.lrc", b"one")
    _file(library / "2" / "x.lrc", b"two")
    for order in (songs, songs[::-1]):
        _copy(order, device, tags_of=_same_title)
    album = device / "Music" / "Artist" / "Album"
    assert sorted(p.name for p in album.iterdir()) == [
        "x (2).lrc",
        "x (2).mp3",
        "x.flac",
        "x.lrc",
    ]
    assert (album / "x (2).lrc").read_bytes() == b"two"


def test_comparing_can_be_cancelled_and_shows_progress(places, monkeypatch):
    library, device = places
    songs = [_file(library / f"{n}.flac", n.encode() * 100) for n in "abc"]
    _copy(songs, device)
    for song in songs:
        os.utime(song, (1_700_000_000, 1_700_000_000))
    monkeypatch.setattr(device_copy, "CHUNK_BYTES", 10)
    seen = []
    assert _copy(songs, device, progress=lambda s: seen.append(s["checked"]))[
        "present"
    ] == len(songs)
    assert seen[:4] == [0, 1, 2, 3]
    cancel, checks = threading.Event(), []
    check = device_copy._Copy.check

    def later(self):
        checks.append(1)
        if len(checks) == 8:  # inside the first file
            cancel.set()
        check(self)

    monkeypatch.setattr(device_copy._Copy, "check", later)
    result = _copy(songs, device, cancel=cancel)
    assert result["cancelled"] and len(checks) == 8


def test_stored_rows_count_only_without_folders_from_the_page(places, tmp_path):
    library, device = places
    song = _file(library / "s.flac")
    old = _file(device / "old.flac")  # once in the library, still on the stick
    player_library.store([(old, 1, 1, {"path": old})])
    api = _Api(library)
    assert _run(api, [song], str(device))["status"] == "error"
    folders = [str(library)]
    assert _run(api, [song], str(device), "original", "", folders)["status"] == "ok"


def test_a_recopied_playlist_keeps_the_copies_still_there(places):
    library, device = places
    songs = [_file(library / f"{n}.flac", n.encode()) for n in "abc"]
    _copy(songs, device, playlist=("id", "Mix"))
    playlist = device / "Music" / "Mix.m3u8"
    before = playlist.read_bytes()
    Path(songs[1]).write_bytes(b"edited")
    result = _copy(songs, device, playlist=("id", "Mix"))
    assert (result["different"], result["present"]) == (1, 2)
    assert playlist.read_bytes() == before


def test_a_song_that_fails_keeps_its_line(places, monkeypatch):
    library, device = places
    monkeypatch.setattr(device_copy, "_needs_converting", lambda p: (True, False))
    song = _file(library / "a.flac")
    _file(device / "Music" / "Artist" / "Album" / "a.mp3", b"older")

    def broken(copy, choice):
        raise RuntimeError("no")

    # Reaches the converter although something is there, and fails there.
    monkeypatch.setattr(device_copy, "_there", lambda *args: "")
    result = _copy([song], device, "mp3", converter=broken, playlist=("id", "Mix"))
    assert (result["failed"], result["playlist"]) == (1, "Mix.m3u8")


@pytest.mark.parametrize("code", [errno.EACCES, errno.EPERM, errno.EROFS])
def test_an_unwritable_destination_stops_with_a_reason(places, monkeypatch, code):
    library, device = places
    songs = [_file(library / f"{n}.flac") for n in "ab"]

    def refused(path, *args):
        raise OSError(code, "no", path)

    monkeypatch.setattr(device_copy.os, "mkdir", refused)
    result = _copy(songs, device)
    assert "cannot write" in result["error"] and result["done"] == 0


def test_a_device_that_refuses_the_time_still_gets_the_song(places, monkeypatch):
    library, device = places
    song = _file(library / "a.flac")
    utime = os.utime

    def refuse(path, *args, **kwargs):
        if str(path).endswith(".part"):
            raise OSError(errno.ENOTSUP, "no")
        utime(path, *args, **kwargs)

    monkeypatch.setattr(device_copy.os, "utime", refuse)
    assert _copy([song], device)["copied"] == 1
    again = _copy([song], device)
    assert (again["present"], again["copied"], again["different"]) == (1, 0, 0)


def test_not_reachable_over_the_web():
    for name in (
        "get_device_copy",
        "choose_device_folder",
        "start_device_copy",
        "cancel_device_copy",
    ):
        assert name not in ALLOWED_METHODS


def test_a_copy_does_not_hold_up_the_end_of_the_process(places):
    library, device = places
    song = _file(library / "Song.flac")
    script = """
import sys, threading, time
from mornye.core import device_copy, player_library
from mornye.api_mixins.device_copy import DeviceCopyMixin

device_copy.copy_songs = lambda *a, **k: time.sleep(600)

class Api(DeviceCopyMixin):
    owner, download_dir = "", sys.argv[1]
    load_settings = lambda self: {}
    _update_settings = lambda self, c: None
    _is_approved_path = lambda self, p: True
    _push = log = lambda self, *a: None

assert Api().start_device_copy([sys.argv[2]], sys.argv[3])["started"]
"""
    env = {**os.environ, "PYTHONPATH": str(REPO)}
    subprocess.run(
        [sys.executable, "-c", script, str(library), song, str(device)],
        check=True,
        timeout=60,
        env=env,
    )
