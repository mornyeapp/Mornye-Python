"""The artists of a library song: the file's list, or its text split."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from mutagen.id3 import ID3, TALB, TIT2, TPE1, TPE2

from mornye.core import subsonic as sub
from mornye.core.library_scan import read_track_row

CASES = json.loads(
    (Path(__file__).parent / "fixtures" / "artist_names.json").read_text("utf-8")
)


@pytest.mark.parametrize(("value", "names"), CASES)
def test_the_same_names_as_the_page(value, names):
    assert sub.artist_names(value) == names


def test_a_row_keeps_the_list_its_tag_holds(tmp_path):
    path = tmp_path / "song.mp3"
    path.write_bytes(b"")
    tags = ID3()
    tags.add(TIT2(encoding=3, text="Like Him"))
    tags.add(TALB(encoding=3, text="Chromakopia"))
    tags.add(TPE1(encoding=3, text=["Tyler, The Creator", "Lola Young"]))
    tags.add(TPE2(encoding=3, text="Tyler, The Creator"))
    tags.save(path)

    row = read_track_row(path)

    assert row["artist"] == "Tyler, The Creator"  # the text is unchanged
    assert row["artists"] == ["Tyler, The Creator", "Lola Young"]
    assert row["album_artists"] == []


@pytest.mark.parametrize(
    ("row", "owner"),
    [
        ({"artist": "A feat. B"}, "A feat. B"),
        ({"artist": "Drake, Lil Baby"}, "Drake, Lil Baby"),
        ({"artist": "x", "album_artist": "A, B", "album_artists": ["A", "B"]}, "A, B"),
        ({"artist": "A;B"}, "A"),
    ],
)
def test_album_ids_are_what_they_were(row, owner):
    index = sub.build_index([("/m/s.flac", 1, {"album": "Al", **row})])
    assert list(index.albums) == [sub._id("al-", owner, "Al")]
    assert list(index.songs) == [sub.song_id("/m/s.flac")]


def test_subsonic_uses_the_list():
    row = {"artist": "A", "artists": ["A", "B & C"], "album": "Al"}
    (song,) = sub.build_index([("/m/s.flac", 1, row)]).songs.values()
    assert song.artists == ["A", "B & C"]
