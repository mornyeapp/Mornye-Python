"""core/song_radio.py and `get_similar_songs`: what follows a song."""

from __future__ import annotations

import time
from datetime import datetime

from mornye.api_mixins.personal import PersonalMixin
from mornye.core import listening, player_library, song_radio
from mornye.webapp import ALLOWED_METHODS

NOW = datetime(2026, 6, 15, 12, 0)


def row(name: str, artist: str = "Other", **extra) -> dict:
    return {
        "path": f"/m/{name}.flac",
        "title": name,
        "artist": artist,
        "album": "",
        "genre": "",
        "year": "",
        "duration_s": 200,
        **extra,
    }


def names(rows) -> list[str]:
    return [r["title"] for r in rows]


def rank(seed, candidates, exclude=(), limit=10, **listener):
    return song_radio.rank(seed, candidates, exclude, limit, NOW, **listener)


SEED = row("seed", "Ada", album="One", genre="Rock; Pop", year="2000")


def test_artist_album_genre_and_year_decide_the_order():
    library = [
        row("stranger", genre="Jazz", year="1950"),
        row("genre", genre="Pop/Rock"),
        row("credit", "Bo feat. Ada"),
        row("artist", "Ada"),
        row("album", "Ada", album="One"),
        SEED,
    ]
    assert names(rank(SEED, library)) == [
        "album",
        "artist",
        "credit",
        "genre",
        "stranger",
    ]


def test_taste_recent_plays_and_short_songs():
    seed = row("seed", "Ada", genre="Rock")
    library = [
        row(n, n, genre="Rock") for n in ("plain", "star", "played", "fresh", "skit")
    ]
    library[-1]["duration_s"] = 30
    found = rank(
        seed,
        library,
        favorites={"/m/star.flac"},
        plays={
            listening.track_key("played", "played"): (20, NOW.timestamp() - 10**6),
            listening.track_key("fresh", "fresh"): (0, NOW.timestamp() - 60),
        },
    )
    assert names(found) == ["star", "played", "plain", "skit", "fresh"]


def test_excluded_songs_and_other_copies_stay_out():
    library = [
        row("seed", "Ada", path="/other/seed.flac"),
        row("queued", "Ada"),
        row("queued", "Ada", path="/other/queued.flac"),
        row("twice", "Ada"),
        row("twice", "Ada", path="/other/twice.flac"),
    ]
    assert names(rank(SEED, library, {"/m/queued.flac"})) == ["twice"]
    assert rank(SEED, library, limit=0) == []


def test_artists_are_spread_but_the_list_is_not_cut_short():
    library = [row(f"a{i}", "Ada") for i in range(10)]
    library += [row(f"{a}{i}", a) for a in ("Bo", "Cy", "Di") for i in range(3)]
    found = [r["artist"] for r in rank(SEED, library, limit=12)]
    assert found.count("Ada") == 3
    assert all(len(set(found[i : i + 3])) > 1 for i in range(len(found) - 2))
    only = [row(f"a{i}", "Ada") for i in range(10)]
    assert len(rank(SEED, only, limit=8)) == 8


def test_the_same_request_gives_the_same_list_quickly():
    library = [
        row(f"s{i}", f"artist {i % 900}", genre="Rock", year=str(1980 + i % 40))
        for i in range(20_000)
    ]
    started = time.perf_counter()
    first = rank(SEED, library, limit=50)
    assert time.perf_counter() - started < 5
    assert first == rank(SEED, library, limit=50)


class Api(PersonalMixin):
    def log(self, *args):
        pass


def test_the_api_reads_the_library_and_checks_its_input():
    player_library.store(
        [(r["path"], 1, 1, r) for r in (row("seed", "Ada"), row("next", "Ada"))]
    )
    api = Api()
    assert names(api.get_similar_songs("/m/seed.flac")["songs"]) == ["next"]
    assert api.get_similar_songs("/m/seed.flac", ["/m/next.flac", 3])["songs"] == []
    assert api.get_similar_songs("/elsewhere.flac") == {"status": "ok", "songs": []}
    assert api.get_similar_songs(None)["status"] == "error"
    assert len(api.get_similar_songs("/m/seed.flac", "junk", "junk")["songs"]) == 1
    assert "get_similar_songs" in ALLOWED_METHODS
