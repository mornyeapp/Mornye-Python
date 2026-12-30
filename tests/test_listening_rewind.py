"""Rewind, "your year in music" (core/listener_profile.py `rewind`)."""

from __future__ import annotations

from datetime import date, datetime

from mornye.api_mixins.personal import PersonalMixin
from mornye.core import listener_profile as lp, listening, player_library

NOW = datetime(2026, 12, 15, 12)
MIN = 60_000


def _play(day, title="Song", artist="A", ms=2 * MIN, *, owner="", plays=1, **extra):
    at = datetime.combine(date.fromisoformat(day), datetime.min.time()).timestamp()
    entry = {"title": title, "artist": artist, "ms": ms, **extra}
    listening.record(owner, entry, at=at + 12 * 3600)
    for _ in range(plays):
        listening.record(owner, {**entry, "ms": 0, "play": True}, at=at + 12 * 3600)


def _rewind(year=2026, now=NOW, owner="", **kwargs):
    return lp.rewind(owner, year, now, **kwargs)


def _library(path):
    player_library.store([(str(path), 1, 1, {"path": str(path)})])


def test_no_data_and_under_a_minute_are_empty():
    assert _rewind() == {
        "year": 2026,
        "years": [],
        "current": True,
        "empty": True,
    }
    _play("2026-03-01", ms=59_000)
    assert _rewind()["empty"]
    _play("2026-03-02", ms=1_000, plays=0)
    assert not _rewind()["empty"]


def test_the_year_ends_on_31_december_and_starts_on_1_january():
    _play("2025-12-31", "Old", "B")
    _play("2026-01-01", "First")
    _play("2026-12-31", "Last")
    now = datetime(2027, 1, 10)
    out = _rewind(2026, now)
    assert (out["songs"], out["milliseconds"], out["current"]) == (2, 4 * MIN, False)
    assert out["first_day"]["title"] == "First" and out["first_day"]["songs"] == 1
    assert out["years"] == [2026, 2025]
    assert len(out["months"]) == 12 and out["months"][11] == 2 * MIN
    assert out["previous_ms"] == 2 * MIN and out["change_percent"] == 100


def test_a_streak_is_counted_inside_the_year():
    for day in ("2025-12-30", "2025-12-31", "2026-01-01", "2026-01-02"):
        _play(day)
    assert _rewind()["longest_streak"] == 2
    assert _rewind(2025)["longest_streak"] == 2


def test_the_running_year_compares_the_same_dates_and_a_finished_one_it_all():
    _play("2025-02-01", ms=2 * MIN)
    _play("2025-12-20", ms=6 * MIN)
    _play("2026-02-01", ms=4 * MIN)
    assert _rewind(2026)["change_percent"] == 100
    assert _rewind(2026, datetime(2027, 1, 2))["change_percent"] == -50
    assert _rewind(2025)["change_percent"] is None


def test_29_february():
    _play("2027-02-28", ms=2 * MIN)
    _play("2027-03-01", ms=8 * MIN)
    _play("2028-02-29", ms=4 * MIN)
    out = _rewind(2028, datetime(2028, 2, 29))
    assert out["previous_ms"] == 2 * MIN and out["change_percent"] == 100
    # The year after a leap year stops at 28 February, the 29th excluded.
    _play("2029-02-01", ms=2 * MIN)
    assert _rewind(2029, datetime(2029, 2, 28))["previous_ms"] == 0


def test_only_one_song_without_path_or_genre():
    _play("2026-05-04", plays=3)
    out = _rewind()
    assert out["songs"] == out["artists"] == out["active_days"] == 1
    assert out["top_tracks"][0]["path"] == "" and out["top_albums"] == []
    assert out["genre"] is None and out["loyal_artist"] is None
    assert out["new_artist_count"] == 0 and out["change_percent"] is None
    assert out["month_artists"][4] == "A" and out["biggest_month"] == 4
    assert out["favorite_weekday"] == 0 and out["peak_day"] == "2026-05-04"


def test_new_and_loyal_artists():
    _play("2025-06-01", "o", "Old")
    _play("2026-01-05", "o", "Old", ms=9 * MIN)
    _play("2026-01-06", "n", "New")
    _play("2026-01-07", "n", "New")
    _play("2026-01-08", "n", "New")
    out = _rewind()
    assert out["new_artists"] == ["New"]
    assert out["loyal_artist"] == {"name": "New", "days": 3}
    assert out["month_artists"][0] == "Old"


def test_only_a_file_that_is_still_in_the_library_can_be_played(tmp_path):
    here, gone, outside = (tmp_path / n for n in ("a.flac", "b.flac", "c.flac"))
    here.write_bytes(b"x")
    outside.write_bytes(b"x")
    _library(here)
    _library(gone)
    for path, ms in ((here, 3), (gone, 5), (outside, 4)):
        _play("2026-04-01", path.stem, ms=ms * MIN, path=str(path), album="Al")
    out = _rewind()
    assert [t["path"] for t in out["top_tracks"]] == ["", "", str(here)]
    assert out["top_albums"][0]["path"] == str(here)


def test_another_accounts_rows_are_never_included():
    _play("2026-04-01", "Mine", owner="alice")
    _play("2026-04-01", "Theirs", "Bob", owner="bob")
    _play("2024-04-01", "Theirs", "Bob", owner="bob")
    out = _rewind(owner="alice")
    assert out["years"] == [2026]
    assert "Theirs" not in str(out) and "Bob" not in str(out)


def test_equals_keep_one_order():
    for title, artist in (("b", "Zed"), ("c", "Amy"), ("a", "Moe")):
        _play("2026-04-01", title, artist, album=title)
    out = _rewind()
    assert [t["title"] for t in out["top_tracks"]] == ["a", "b", "c"]
    assert [a["name"] for a in out["top_artists"]] == ["Amy", "Moe", "Zed"]
    assert out == _rewind()


def test_the_first_day_names_the_most_played_song_and_how_many_there_were():
    _play("2026-01-01", "Once")
    _play("2026-01-01", "Often", plays=4)
    first = _rewind()["first_day"]
    assert (first["day"], first["title"], first["songs"]) == ("2026-01-01", "Often", 2)


def test_spellings_of_one_artist_and_album_count_as_one():
    _play("2025-03-01", "Old", "Beyoncé", album="Renaissance")
    _play("2026-03-01", "One", "BEYONCE", ms=2 * MIN, album="RENAISSANCE")
    _play("2026-03-02", "Two", "Beyoncé", ms=5 * MIN, album="Renaissance")
    _play("2026-03-03", "Duo", "beyonce, Other", ms=1 * MIN)
    out = _rewind()
    assert [a["name"] for a in out["top_artists"]] == ["Beyoncé", "Other"]
    assert out["top_artists"][0]["milliseconds"] == 8 * MIN
    assert out["new_artists"] == ["Other"] and out["artists"] == 2
    assert out["month_artists"][2] == "Beyoncé"
    assert out["loyal_artist"] == {"name": "Beyoncé", "days": 3}
    assert [(a["album"], a["milliseconds"]) for a in out["top_albums"]] == [
        ("Renaissance", 7 * MIN)
    ]
    assert "BEYONCE" not in str(out)


def test_names_of_other_scripts_are_not_merged():
    names = ["राम", "रीमा", "バンド", "ハント"]
    for i, name in enumerate(names):
        _play("2026-03-01", f"Song {i}", name)
    assert sorted(a["name"] for a in _rewind()["top_artists"]) == sorted(names)


def test_punctuation_does_not_make_another_artist():
    _play("2026-03-01", "One", "Guns N' Roses", ms=3 * MIN)
    _play("2026-03-02", "Two", "Guns N\u2019 Roses")
    assert [a["name"] for a in _rewind()["top_artists"]] == ["Guns N' Roses"]


def test_an_album_keeps_the_spelling_of_its_artist():
    _play("2026-03-01", "One", "Kendrick Lamar", ms=9 * MIN, album="DAMN.")
    _play("2026-03-02", "Two", "Someone", album="Damn")
    found = {a["artist"]: a["album"] for a in _rewind()["top_albums"]}
    assert found == {"Kendrick Lamar": "DAMN.", "Someone": "Damn"}


def test_names_made_of_symbols_are_not_merged():
    _play("2026-03-01", "One", "!!!")
    _play("2026-03-02", "Two", "???")
    assert [a["name"] for a in _rewind()["top_artists"]] == ["!!!", "???"]


def test_the_api_answers_for_the_caller_and_refuses_a_bad_year():
    class Api(PersonalMixin):
        owner = "alice"

        def log(self, *_):
            pass

    _play("2024-04-01", "Mine", owner="alice")
    _play("2024-04-01", "Theirs", owner="bob")
    out = Api().get_listening_rewind(2024)
    assert out["status"] == "ok" and out["songs"] == 1
    for bad in (None, "2024", 2024.0, True, 1969, 10_000, -1):
        assert Api().get_listening_rewind(bad)["status"] == "error", bad
