"""Live Radio, Podcasts and Audiobooks (core/spoken.py, api_mixins/spoken.py)."""

from __future__ import annotations

import random

import pytest

from mornye.api_mixins.spoken import SpokenMixin
from mornye.core import spoken

RSS = b"""<?xml version="1.0"?>
<rss version="2.0" xmlns:itunes="http://www.itunes.com/dtds/podcast-1.0.dtd"
     xmlns:podcast="https://podcastindex.org/namespace/1.0">
<channel>
  <title>Show</title><itunes:author>Host</itunes:author>
  <itunes:image href="https://cdn.example/show.jpg"/>
  <description>About <b>things</b></description>
  <item><title>Old</title><guid>a</guid><pubDate>Mon, 01 Jan 2024 10:00:00 GMT</pubDate>
    <enclosure url="https://cdn.example/a.mp3" type="audio/mpeg"/><itunes:duration>1:02:03</itunes:duration></item>
  <item><title>New</title><guid>b</guid><pubDate>Tue, 02 Jan 2024 10:00:00 GMT</pubDate>
    <enclosure url="/b.m4a" type=""/><itunes:duration>95</itunes:duration>
    <podcast:chapters url="https://cdn.example/b.json" type="application/json+chapters"/></item>
  <item><title>Video</title><guid>c</guid><enclosure url="https://cdn.example/c.mov" type="video/quicktime"/></item>
  <item><title>Again</title><guid>a</guid><enclosure url="https://cdn.example/a2.mp3" type="audio/mpeg"/></item>
  <item><title>No audio</title><guid>d</guid></item>
</channel></rss>"""

ATOM = b"""<?xml version="1.0"?>
<feed xmlns="http://www.w3.org/2005/Atom"><title>Atom Show</title>
<author><name>Writer</name></author>
<entry><title>One</title><id>urn:1</id><published>2024-03-01T08:00:00Z</published>
<link rel="enclosure" href="https://x.example/1.mp3" type="audio/mpeg"/></entry>
</feed>"""


def test_an_rss_feed_gives_its_audio_episodes_newest_first():
    show = spoken.parse_feed(RSS, "https://feeds.example/show.xml")
    assert show["title"] == "Show" and show["author"] == "Host"
    assert show["image"] == "https://cdn.example/show.jpg"
    assert show["description"] == "About things"
    eps = show["episodes"]
    assert [e["title"] for e in eps] == ["New", "Old"]
    assert eps[0]["url"] == "https://feeds.example/b.m4a"
    assert eps[0]["chapters_url"] == "https://cdn.example/b.json"
    assert eps[1]["duration_s"] == 3723
    assert eps[0]["key"].startswith(f"podcast:{show['id']}:")


def test_an_atom_feed_reads_too():
    show = spoken.parse_feed(ATOM, "https://x.example/atom")
    assert show["title"] == "Atom Show" and show["author"] == "Writer"
    assert [e["title"] for e in show["episodes"]] == ["One"]
    assert show["episodes"][0]["published_ms"] > 0


def test_a_page_that_is_not_a_feed_says_so():
    with pytest.raises(spoken.SpokenError):
        spoken.parse_feed(b"<html><body>hi</body></html>", "https://x.example")
    with pytest.raises(spoken.SpokenError):
        spoken.parse_feed(b"not xml", "https://x.example")


@pytest.mark.parametrize(
    ("text", "seconds"),
    [
        ("1:02:03", 3723),
        ("02:03", 123),
        ("95", 95),
        ("", 0),
        ("abc", 0),
        ("-1", 0),
        ("nan", 0),
        ("inf", 0),
        ("-inf", 0),
        ("1:nan", 0),
        ("1:inf:00", 0),
    ],
)
def test_durations(text, seconds):
    assert spoken.parse_duration(text) == seconds


def test_stations_are_cleaned_and_deduped():
    answer = [
        {
            "name": "One",
            "url_resolved": "https://a.example/live/",
            "tags": "Jazz,jazz, News",
            "favicon": "http://insecure/x.png",
            "bitrate": "128",
            "countrycode": "it",
        },
        {"name": "One again", "url": "HTTPS://A.example/live"},
        {"name": "", "url": "https://b.example"},
        {"name": "File", "url": "file:///etc/passwd"},
    ]
    stations = spoken.parse_stations(answer)
    assert [s["name"] for s in stations] == ["One"]
    assert stations[0]["tags"] == ["jazz", "news"]
    assert stations[0]["favicon"] == "" and stations[0]["bitrate"] == 128
    assert stations[0]["countrycode"] == "IT"
    with pytest.raises(spoken.SpokenError):
        spoken.parse_stations({"oops": 1})


def test_the_directory_moves_to_another_mirror_when_one_fails():
    calls = []

    def get(url):
        calls.append(url)
        if url.endswith("/json/servers"):
            return [
                {"name": "de1.api.radio-browser.info"},
                {"name": "nl1.api.radio-browser.info"},
                {"name": "evil.example.com"},
            ]
        if "de1." in url:
            raise spoken.SpokenError("down")
        return [{"name": "Station", "url": "https://s.example/live"}]

    d = spoken.RadioDirectory(get, rng=random.Random(1))
    for _ in range(3):
        stations = d.search(name="station")
        assert stations[0]["name"] == "Station"
    hosts = {c.split("/")[2] for c in calls if "/json/stations" in c}
    assert hosts <= {"de1.api.radio-browser.info", "nl1.api.radio-browser.info"}
    assert d._mirror == "nl1.api.radio-browser.info"


def test_podcast_search_keeps_results_with_a_feed():
    def get(url):
        assert "media=podcast" in url and "term=jazz" in url
        return {
            "results": [
                {
                    "collectionName": "Jazz Hour",
                    "artistName": "A",
                    "feedUrl": "https://f.example/rss",
                },
                {"collectionName": "No feed"},
            ]
        }

    found = spoken.search_podcasts("jazz", get_json=get)
    assert [r["title"] for r in found] == ["Jazz Hour"]


def test_fetch_refuses_other_schemes_and_private_hosts():
    with pytest.raises(spoken.SpokenError):
        spoken.fetch("file:///etc/passwd")
    with pytest.raises(spoken.SpokenError):
        spoken.fetch("http://127.0.0.1:1/feed", allow_private=False)


def test_new_episodes_are_the_last_two_weeks_not_played():
    day = 86_400_000
    now = 100 * day
    state = {
        "podcasts": {
            "s": {
                "id": "s",
                "title": "S",
                "image": "",
                "episodes": [
                    {"key": "podcast:s:1", "title": "fresh", "published_ms": now - day},
                    {
                        "key": "podcast:s:2",
                        "title": "played",
                        "published_ms": now - 2 * day,
                    },
                    {
                        "key": "podcast:s:3",
                        "title": "old",
                        "published_ms": now - 20 * day,
                    },
                ],
            }
        },
        "progress": {"podcast:s:2": {"played": True}},
    }
    assert [e["title"] for e in spoken.new_episodes(state, now)] == ["fresh"]


def test_chapters_file_is_read_in_order():
    answer = {
        "chapters": [
            {"startTime": 30, "title": "B"},
            {"startTime": 0, "title": "A"},
            {"startTime": 10, "title": "hidden", "toc": False},
            {"title": "no start"},
        ]
    }
    assert spoken.parse_podcast_chapters(answer) == [
        {"start": 0.0, "title": "A"},
        {"start": 30.0, "title": "B"},
    ]


def test_audiobook_folders_become_books(tmp_path, monkeypatch):
    rows = {
        "01.mp3": {
            "title": "Part 1",
            "album": "Book",
            "artist": "Ann",
            "duration_s": 60,
            "track": 1,
        },
        "02.mp3": {
            "title": "Part 2",
            "album": "Book",
            "artist": "Ann",
            "duration_s": 40,
            "track": 2,
        },
        "single.m4b": {
            "title": "Single",
            "album": "",
            "artist": "Ben",
            "duration_s": 300,
        },
    }
    monkeypatch.setattr(
        "mornye.core.library_scan.read_track_row",
        lambda p: rows[p.name] | {"path": str(p)},
    )
    monkeypatch.setattr(
        spoken,
        "probe_chapters",
        lambda p: [
            {"title": "Intro", "start": 0.0, "end": 100.0},
            {"title": "Rest", "start": 100.0, "end": 300.0},
        ],
    )
    (tmp_path / "Book").mkdir()
    for name in ("02.mp3", "01.mp3"):
        (tmp_path / "Book" / name).write_bytes(b"x")
    (tmp_path / "single.m4b").write_bytes(b"x")
    (tmp_path / ".hidden").mkdir()
    (tmp_path / ".hidden" / "x.mp3").write_bytes(b"x")
    books = {b["title"]: b for b in spoken.scan_audiobooks([str(tmp_path)])}
    assert set(books) == {"Book", "Single"}
    book = books["Book"]
    assert [p["title"] for p in book["parts"]] == ["Part 1", "Part 2"]
    assert [c["book_start"] for c in book["chapters"]] == [0.0, 60]
    assert book["duration_s"] == 100
    assert [c["title"] for c in books["Single"]["chapters"]] == ["Intro", "Rest"]


class Api(SpokenMixin):
    def __init__(self, root):
        self.root = root

    def _is_approved_path(self, path):
        return str(path).startswith(str(self.root))


@pytest.fixture
def api(tmp_path, monkeypatch):
    monkeypatch.setattr(
        spoken, "_store_file", lambda owner="": tmp_path / f"spoken{owner}.json"
    )
    return Api(tmp_path)


def test_off_until_turned_on(api):
    assert api.spoken_status()["enabled"] is False
    assert api.spoken_set_enabled(True)["enabled"] is True
    assert api.spoken_status()["enabled"] is True


def test_following_a_show_and_where_an_episode_was_left(api, monkeypatch):
    monkeypatch.setattr(spoken, "fetch", lambda url, **kw: RSS)
    show = api.podcast_follow("https://feeds.example/show.xml")["show"]
    assert show["episode_count"] == 2 and show["followed_ms"]
    ep = api.podcast_show(show["id"])["show"]["episodes"][0]
    assert api.spoken_save_progress(ep["key"], 30, 95)["progress"]["played"] is False
    assert api.spoken_save_progress(ep["key"], 80, 95)["progress"]["played"] is True
    assert api.podcast_show(show["id"])["show"]["episodes"][0]["progress"]["played"]
    assert api.spoken_save_progress("../etc", 1)["status"] == "error"
    api.podcast_unfollow(show["id"])
    assert api.spoken_status()["podcasts"] == []


def test_saved_stations(api):
    st = {
        "uuid": "1",
        "name": "Live",
        "url": "https://s.example/live",
        "tags": ["jazz"],
    }
    assert [s["name"] for s in api.radio_save(st)["stations"]] == ["Live"]
    assert len(api.radio_save(st)["stations"]) == 1
    assert api.radio_save({"name": "bad", "url": "ftp://x"})["status"] == "error"
    assert api.radio_remove(st["url"])["stations"] == []


def test_audiobook_folders_must_be_readable_and_bookmarks_are_kept(
    api, tmp_path, monkeypatch
):
    assert api.audiobook_set_folders(["/elsewhere"])["status"] == "error"
    book = {
        "id": "b1",
        "title": "B",
        "author": "",
        "cover_path": "",
        "duration_s": 10,
        "parts": [{"path": "p1"}, {"path": "p2"}],
        "chapters": [],
    }
    monkeypatch.setattr(spoken, "scan_audiobooks", lambda folders: [book])
    status = api.audiobook_set_folders([str(tmp_path)])
    assert [b["id"] for b in status["books"]] == ["b1"]
    marks = api.audiobook_bookmark_add("b1", 7, 12.34, "here")["bookmarks"]
    assert marks[0]["part"] == 1 and marks[0]["position"] == 12.3
    api.spoken_save_progress("book:b1", 50, 60, {"part": 1})
    full = api.audiobook_book("b1")["book"]
    assert full["progress"]["part"] == 1 and full["bookmarks"][0]["label"] == "here"
    assert api.audiobook_bookmark_remove("b1", marks[0]["id"])["bookmarks"] == []


def test_home_shows_new_episodes_only_with_podcasts_on(monkeypatch, tmp_path):
    from datetime import datetime

    from mornye.core import personal_home as ph

    monkeypatch.setattr(
        spoken, "_store_file", lambda owner="": tmp_path / "spoken.json"
    )
    now = datetime(2026, 12, 1, 12)
    state = spoken.load()
    state["podcasts"] = {
        "s": {
            "id": "s",
            "title": "S",
            "episodes": [
                {
                    "key": "podcast:s:1",
                    "title": "E",
                    "published_ms": int(now.timestamp() * 1000) - 1000,
                }
            ],
        }
    }
    spoken.save("", state)
    off = ph.home("", now=now, recommend=False)
    assert "newEpisodes" not in off["order"]
    assert all(s["id"] != "newEpisodes" for s in off["layout"])
    state["enabled"] = True
    spoken.save("", state)
    on = ph.home("", now=now, recommend=False)
    assert "newEpisodes" in on["order"]
    assert [e["title"] for e in on["sections"]["newEpisodes"]] == ["E"]


def test_the_native_engine_never_queues_an_address():
    from mornye.api_mixins.native_player import NativePlayerMixin

    class Native(NativePlayerMixin):
        def _is_approved_path(self, path):
            return True

    assert Native()._native_next("https://s.example/live.mp3") is None


def test_popular_stations_by_country_and_the_list_of_countries():
    calls = []

    def get(url):
        calls.append(url)
        if url.endswith("/json/servers"):
            return []
        if "/json/countries" in url:
            return [
                {"name": "Italy", "iso_3166_1": "it", "stationcount": 900},
                {"name": "Italy again", "iso_3166_1": "IT", "stationcount": 1},
                {"name": "Nowhere", "iso_3166_1": "", "stationcount": 5},
            ]
        return [{"name": "Station", "url": "https://s.example/live"}]

    d = spoken.RadioDirectory(get, rng=random.Random(1))
    assert d.countries() == [{"code": "IT", "name": "Italy", "stations": 900}]
    d.countries()
    assert sum("/json/countries" in c for c in calls) == 1
    d.top(10, "it")
    assert "/json/stations/search" in calls[-1] and "countrycode=IT" in calls[-1]
    d.top(10, "")
    assert "/json/stations/topclick/10" in calls[-1]
    d.top(10, "nope")
    assert "/json/stations/topclick/10" in calls[-1]


def test_the_chosen_radio_country_is_kept(api):
    assert api.spoken_status()["radio_country"] == "auto"
    assert api.radio_set_country("it")["radio_country"] == "IT"
    assert api.spoken_status()["radio_country"] == "IT"
    assert api.radio_set_country("")["radio_country"] == ""
    assert api.radio_set_country("AUTO")["radio_country"] == "auto"
    assert api.radio_set_country("Italia")["status"] == "error"
    assert api.spoken_status()["radio_country"] == "auto"


def test_a_new_episode_says_where_it_was_left(api):
    # The Radio page resumes it there instead of saving over the place.
    state = spoken.load()
    state["podcasts"] = {
        "s": {
            "id": "s",
            "title": "S",
            "episodes": [{"key": "podcast:s:1", "published_ms": spoken.now_ms()}],
        }
    }
    spoken.save("", state)
    api.spoken_save_progress("podcast:s:1", 120, 600)
    assert api.spoken_status()["new_episodes"][0]["progress"]["position"] == 120
