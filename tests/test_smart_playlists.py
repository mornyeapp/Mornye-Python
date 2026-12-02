from __future__ import annotations

import time
from datetime import date, timedelta

import pytest

from mornye.api_mixins.player_playlists import PlayerPlaylistsMixin
from mornye.core import (
    db,
    listening,
    player_favorites,
    player_library,
    player_playlists,
    smart_playlists,
)
from mornye.webapp import ALLOWED_METHODS

TODAY = date.today()


class _Api(PlayerPlaylistsMixin):
    owner = ""


@pytest.fixture(autouse=True)
def _fresh_refresh_times():
    smart_playlists._refreshed.clear()
    yield
    smart_playlists._refreshed.clear()


def _song(
    path, title, artist="A", *, added_days=400, genre="Rock", year="2001", **extra
):
    added = time.mktime((TODAY - timedelta(days=added_days)).timetuple())
    row = {
        "path": path,
        "title": title,
        "artist": artist,
        "album": "Album",
        "genre": genre,
        "year": year,
        "duration_s": 200.0,
        "added": int(added),
        **extra,
    }
    player_library.store([(path, 1, 1, row)])


def _played(title, artist="A", *, plays, days_ago):
    day = (TODAY - timedelta(days=days_ago)).isoformat()
    with db.transaction() as conn:
        conn.execute(
            "INSERT INTO listening (owner, day, track_key, title, artist, plays, "
            "milliseconds) VALUES ('', ?, ?, ?, ?, ?, 60000)",
            (day, listening.track_key(title, artist), title, artist, plays),
        )


def _skipped(title, times, artist="A"):
    with db.transaction() as conn:
        for _ in range(times):
            conn.execute(
                "INSERT INTO listening_sessions (owner, at, track_key, outcome) "
                "VALUES ('', ?, ?, 'skipped')",
                (time.time(), listening.track_key(title, artist)),
            )


@pytest.fixture
def library():
    _song("/m/old.flac", "Old Hit")
    _song("/m/now.flac", "Now Hit")
    _song("/m/new.flac", "Brand New", added_days=3, genre="Jazz", year="2026")
    _song("/m/hires.flac", "Hi Res", bit_depth=24, sample_rate=96000, lossless=True)
    _played("Old Hit", plays=9, days_ago=200)
    _played("Now Hit", plays=4, days_ago=2)
    _played("Now Hit", plays=1, days_ago=60)
    _played("Hi Res", plays=1, days_ago=10)
    _skipped("Hi Res", 3)


def _paths(spec):
    return [
        t["path"] for t in smart_playlists.evaluate(smart_playlists.clean_spec(spec))
    ]


def _template(template_id):
    return next(t["spec"] for t in smart_playlists.TEMPLATES if t["id"] == template_id)


def test_templates_choose_from_plays_and_dates(library):
    assert _paths(_template("on_repeat")) == ["/m/now.flac"]
    assert _paths(_template("forgotten")) == ["/m/old.flac"]
    assert _paths(_template("never_played")) == ["/m/new.flac"]
    assert _paths(_template("recently_added")) == ["/m/new.flac"]
    assert _paths(_template("skipped")) == ["/m/hires.flac"]


def test_rules_on_text_years_quality_and_favorites(library):
    player_favorites.set_favorite("", ["/m/old.flac"], True)
    assert _paths({"rules": [{"field": "genre", "op": "is", "value": "jazz"}]}) == [
        "/m/new.flac"
    ]
    assert _paths({"rules": [{"field": "year", "op": "at_least", "value": 2020}]}) == [
        "/m/new.flac"
    ]
    assert _paths({"rules": [{"field": "hires", "op": "is", "value": True}]}) == [
        "/m/hires.flac"
    ]
    assert _paths({"rules": [{"field": "favorite", "op": "is", "value": True}]}) == [
        "/m/old.flac"
    ]
    either = {
        "match": "any",
        "rules": [
            {"field": "title", "op": "contains", "value": "brand"},
            {"field": "favorite", "op": "is", "value": True},
        ],
        "sort": "title",
    }
    assert _paths(either) == ["/m/new.flac", "/m/old.flac"]


def test_sorting_and_the_limit(library):
    spec = {
        "rules": [{"field": "plays", "op": "at_least", "value": 1}],
        "sort": "plays",
    }
    assert _paths(spec) == ["/m/old.flac", "/m/now.flac", "/m/hires.flac"]
    assert _paths({**spec, "sort": "last_played"}) == [
        "/m/now.flac",
        "/m/hires.flac",
        "/m/old.flac",
    ]
    assert _paths({**spec, "limit": 1}) == ["/m/old.flac"]
    # Random is the same all day long, so the list does not churn.
    shuffled = {**spec, "sort": "random"}
    assert _paths(shuffled) == _paths(shuffled)


@pytest.mark.parametrize(
    "spec",
    [
        None,
        {"rules": []},
        {"rules": [{"field": "mood", "op": "is", "value": 1}]},
        {"rules": [{"field": "plays", "op": "contains", "value": 1}]},
        {"rules": [{"field": "plays", "op": "at_least", "value": "nan"}]},
        {"rules": [{"field": "plays", "op": "at_least", "value": -1}]},
        {"rules": [{"field": "artist", "op": "is", "value": "  "}]},
        {"rules": [{"field": "plays", "op": "is", "value": 0}] * 13},
    ],
)
def test_rule_sets_that_say_nothing_or_too_much_are_refused(spec):
    with pytest.raises(ValueError):
        smart_playlists.clean_spec(spec)


def test_a_smart_playlist_fills_itself_and_follows_its_rules(library):
    api = _Api()
    created = api.create_player_playlist("Repeat")["playlist"]
    answer = api.set_player_playlist_smart(created["id"], _template("on_repeat"))
    assert answer["status"] == "ok"
    playlist = answer["playlist"]
    assert [t["path"] for t in playlist["tracks"]] == ["/m/now.flac"]
    assert playlist["smart"]["sort"] == "plays_month"
    assert "Plays in the last 30 days at least 3" in playlist["smart_summary"]

    # Its songs are the rules' to choose, not the user's.
    for answer in (
        api.add_player_playlist_tracks(created["id"], []),
        api.remove_player_playlist_track(created["id"], "/m/now.flac"),
        api.reorder_player_playlist_tracks(created["id"], ["/m/now.flac"]),
    ):
        assert answer["status"] == "error" and "smart playlist" in answer["error"]

    # Listening moves it: once stale, reading the playlists refreshes it.
    _played("Old Hit", plays=5, days_ago=1)
    smart_playlists._refreshed.clear()
    [repeat] = api.get_player_playlists()["playlists"]
    assert [t["path"] for t in repeat["tracks"]] == ["/m/old.flac", "/m/now.flac"]

    # Turned back into an ordinary playlist, it keeps its songs.
    plain = api.set_player_playlist_smart(created["id"], None)["playlist"]
    assert plain["smart"] is None and len(plain["tracks"]) == 2
    assert api.add_player_playlist_tracks(created["id"], [])["status"] == "ok"


def test_an_unchanged_list_is_not_written_again(library):
    api = _Api()
    pid = api.create_player_playlist("Repeat")["playlist"]["id"]
    first = api.set_player_playlist_smart(pid, _template("on_repeat"))["playlist"]
    again = api.refresh_smart_playlist(pid)["playlist"]
    assert again["updated_at"] == first["updated_at"]


def test_preview_counts_without_saving(library):
    answer = _Api().preview_smart_playlist(_template("forgotten"))
    assert answer["status"] == "ok" and answer["count"] == 1
    assert answer["tracks"][0]["title"] == "Old Hit"
    assert player_playlists.list_playlists() == []
    assert _Api().preview_smart_playlist({"rules": []})["status"] == "error"


def test_the_options_and_methods_reach_the_page():
    options = _Api().get_smart_playlist_options()
    assert {f["id"] for f in options["fields"]} == set(smart_playlists.FIELDS)
    assert {t["id"] for t in options["templates"]} >= {"on_repeat", "forgotten"}
    assert {
        "get_smart_playlist_options",
        "preview_smart_playlist",
        "set_player_playlist_smart",
        "refresh_smart_playlist",
    } <= ALLOWED_METHODS
