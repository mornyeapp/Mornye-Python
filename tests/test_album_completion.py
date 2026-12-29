"""Home's "Download missing songs" (core/album_completion.py)."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from mornye.api_mixins.personal import PersonalMixin
from mornye.core import album_completion as ac
from mornye.core import personal_home as ph
from mornye.core.library_scan import _total
from mornye.core.models import TrackMetadata


def _song(track: int, disc: int = 1, total: int = 0, album: str = "Blue") -> dict:
    return {
        "path": f"/m/{album}/{disc}-{track}.flac",
        "title": f"S{track}",
        "artist": "Ann",
        "album_artist": "Ann",
        "album": album,
        "track": track,
        "disc": disc,
        "track_total": total,
    }


def _tracks(count: int, disc: int = 1) -> list[TrackMetadata]:
    return [
        TrackMetadata(
            id=f"{disc}-{n}",
            title=f"S{n}",
            artists="Ann",
            album="Blue",
            album_artist="Ann",
            track_number=n,
            disc_number=disc,
        )
        for n in range(1, count + 1)
    ]


def test_the_missing_places_are_the_ones_the_library_lacks():
    songs = [_song(1, total=5), _song(4, total=5)]
    missing = ac.missing_from(songs, _tracks(5))
    assert [t.track_number for t in missing] == [2, 3, 5]


def test_another_edition_adds_nothing():
    songs = [_song(1, total=5), _song(4, total=5)]
    # A deluxe edition with bonus tracks.
    assert ac.missing_from(songs, _tracks(8)) is None
    # An edition that lacks a place the Library holds.
    assert ac.missing_from([_song(1), _song(9)], _tracks(5)) is None


def test_a_multi_disc_album_may_count_each_disc():
    songs = [_song(1, 1, total=3), _song(2, 2, total=3)]
    missing = ac.missing_from(songs, _tracks(3, 1) + _tracks(3, 2))
    assert len(missing) == 4


def test_the_tag_total_comes_from_either_spelling():
    assert _total("3/12", "") == 12
    assert _total("3", "10") == 10
    assert _total("3", "") == 0


def test_plans_look_each_album_up_and_summarise():
    library = [_song(1, total=4), _song(3, total=4)]
    library += [_song(1, album="Gone"), _song(3, album="Gone")]
    asked: list[str] = []

    async def search(query: str) -> list[dict]:
        asked.append(query)
        if "Blue" in query:
            return [
                {"name": "Blue (Live)", "artists": "Ann", "external_url": "u-live"},
                {"name": "Blue", "artists": "Ann", "external_url": "u-blue"},
            ]
        return []

    async def fetch(url: str) -> list:
        assert url == "u-blue"
        return _tracks(4)

    plans = asyncio.run(ac.plan_missing_songs_async(library, search, fetch))
    assert sorted(asked) == ["Ann Blue", "Ann Gone"]
    out = ac.summary(plans)
    assert out["songs"] == 2 and out["albums"] == 1
    assert out["not_found"] == [{"title": "Gone", "artist": "Ann"}]


@pytest.mark.parametrize(
    ("name", "places", "missing"),
    json.loads(
        (Path(__file__).parent / "fixtures" / "album_missing.json").read_text("utf-8")
    ),
)
def test_missing_counts_the_last_songs_too(name, places, missing):
    songs = [
        {
            "path": f"/m/{d}-{t}",
            "album": "A",
            "artist": "B",
            "disc": d,
            "track": t,
            "track_total": total,
        }
        for d, t, total in places
    ]
    found = ph.incomplete_albums(songs)
    assert (found[0]["expected"] - found[0]["present"] if found else 0) == missing


def test_one_album_only_and_only_from_the_callers_library(monkeypatch):
    songs = [
        {"path": f"/m/{album}{n}", "album": album, "artist": "B", "track": n}
        for album in ("A", "C")
        for n in (1, 3)
    ]
    looked_up = []

    async def plan(library, search, fetch):
        looked_up.extend(s["path"] for s in library)
        return []

    monkeypatch.setattr(ph, "library_songs", lambda roots=None: songs)
    monkeypatch.setattr(ac, "plan_missing_songs_async", plan)
    api = PersonalMixin()

    assert api.find_missing_album_songs("/m/C3")["status"] == "ok"
    assert looked_up == ["/m/C1", "/m/C3"]
    assert api.find_missing_album_songs("/elsewhere/x")["status"] == "error"
