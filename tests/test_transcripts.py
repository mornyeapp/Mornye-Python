"""Podcast transcripts (core/transcripts.py, podcast_transcript)."""

from __future__ import annotations

import gzip
import io
import json
import threading
import time

import pytest
import requests
import urllib3

from mornye.api_mixins.spoken import SpokenMixin
from mornye.core import podcast_downloads, spoken, transcripts

SRT = b"""1
00:00:01,000 --> 00:00:02,000
Alice: Hello there
2
00:00:02,100 --> 00:00:03,000
and welcome.

3
00:00:04,000 --> 00:00:05,000
Bob: Thanks &amp; hi.

4
00:00:06,000 --> 00:00:07,000
Alice: Note this.

5
00:00:08,000 --> 00:00:09,000
Bob: Yes.
"""

VTT = b"""WEBVTT

NOTE not text

00:01.000 --> 00:02.000
<v Ann>So</v> <v Ben>what

00:02.000 --> 00:03.000
<v Ben><i>now</i>?</v>
"""


def rows(data, kind=""):
    return [
        (r["start"], r["speaker"], r["text"]) for r in transcripts.parse(data, kind)
    ]


def test_srt_joins_short_cues_and_reads_speaker_labels():
    assert rows(SRT) == [
        (1.0, "Alice", "Hello there and welcome."),
        (4.0, "Bob", "Thanks & hi."),
        (6.0, "Alice", "Note this."),
        (8.0, "Bob", "Yes."),
    ]


def test_a_colon_is_not_a_speaker_unless_it_is_plainly_a_label():
    text = b"Warning: hot.\nWe said: no.\nhttp: is old."
    assert [r[1:] for r in rows(text)] == [
        ("", "Warning: hot."),
        ("", "We said: no."),
        ("", "http: is old."),
    ]


def test_vtt_voices_are_speakers_and_never_joined_across():
    assert rows(VTT, "text/vtt") == [(1.0, "Ann", "So"), (1.0, "Ben", "what now?")]


def test_json_segments_words_become_a_sentence():
    words = [("Hi", 0, "A"), (",", 0.3, "A"), ("you.", 0.5, "A"), ("Yo.", 1, "B")]
    data = json.dumps(
        {
            "segments": [
                {"body": b, "startTime": s, "endTime": s + 0.2, "speaker": who}
                for b, s, who in words
            ]
            + [{"body": "no time"}, "junk", {"body": "nan", "startTime": "1"}]
        }
    ).encode()
    assert rows(data, "application/json") == [
        (0.0, "A", "Hi, you."),
        (1.0, "B", "Yo."),
    ]


def test_lrc():
    data = b"[ar:x]\n[00:12.50]Second\n[00:01.00][01:00.00]First\n"
    assert rows(data) == [(1.0, "", "First"), (12.5, "", "Second"), (60, "", "First")]


def test_html_with_times_and_without():
    timed = (
        b"<html><head><title>no</title></head><body><nav>menu</nav>"
        b"<cite>Ann:</cite><time>0:05</time><p>Fish &amp; chips</p>"
        b"<script>alert(1)</script><cite>Ben:</cite><time>1:00:00</time><p>Ok</p>"
    )
    assert rows(timed, "text/html") == [
        (5.0, "Ann", "Fish & chips"),
        (3600.0, "Ben", "Ok"),
    ]
    assert rows(b"<p>One</p><p>Two<br>Three</p>") == [
        (None, "", "One"),
        (None, "", "Two"),
        (None, "", "Three"),
    ]


def test_plain_text_is_untimed():
    assert rows(b"\xef\xbb\xbfFirst line\r\n\r\nSecond", "text/plain") == [
        (None, "", "First line"),
        (None, "", "Second"),
    ]


@pytest.mark.parametrize(
    ("data", "kind"),
    [(SRT, "text/plain"), (SRT, "application/json"), (VTT, "text/html")],
)
def test_the_content_decides_when_the_type_is_wrong(data, kind):
    assert rows(data, kind) == rows(data)
    assert rows(data)[0][0] == 1.0


def test_nothing_readable():
    for data in (b"", b"  \n", b'{"a": 1}', b"<?xml version='1.0'?><tt/>", b"a\x00b"):
        assert transcripts.parse(data) == []


def test_markup_written_as_text_stays_text():
    data = (
        b"WEBVTT\n\n00:01.000 --> 00:02.000\n"
        b"<v onload=alert(1)>&lt;script&gt;alert(2)&lt;/script&gt;"
    )
    assert rows(data) == [(1.0, "onload=alert(1)", "<script>alert(2)</script>")]


def test_caps(monkeypatch):
    monkeypatch.setattr(transcripts, "MAX_LINES", 3)
    assert len(transcripts.parse(b"a.\nb.\nc.\nd.\ne.")) == 3
    monkeypatch.setattr(transcripts, "MAX_LINE_CHARS", 4)
    assert [r["text"] for r in transcripts.parse(b"abcdefgh")] == ["abcd", "efgh"]
    monkeypatch.setattr(transcripts, "MAX_TOTAL_CHARS", 5)
    assert [r["text"] for r in transcripts.parse(b"abcdefgh")] == ["abcd"]


def test_timed_formats_first_then_the_language_then_feed_order():
    listed = [
        {"url": "h", "type": "text/html", "language": "it"},
        {"url": "en", "type": "text/vtt", "language": "en"},
        {"url": "it", "type": "application/srt", "language": "it-IT"},
        {"url": "j", "type": "application/json", "language": ""},
        {"url": "t", "type": "text/plain", "language": ""},
    ]
    got = transcripts.candidates({"transcripts": listed}, "it")
    assert [t["url"] for t in got] == ["it", "en", "j", "h", "t"]


# ── The feed and the API ─────────────────────────────────────────────────────

FEED_URL = "https://feeds.example/show.xml"
RSS = b"""<?xml version="1.0"?>
<rss version="2.0" xmlns:podcast="https://podcastindex.org/namespace/1.0"><channel>
<title>Show</title><language>en-US</language>
<item><title>One</title><guid>a</guid>
  <enclosure url="https://cdn.example/a.mp3" type="audio/mpeg"/>
  <podcast:transcript url="/a.html" type="text/html"/>
  <podcast:transcript url="https://cdn.example/a.vtt" type="text/VTT" language="en"/>
  <podcast:transcript url="ftp://cdn.example/a.srt" type="application/srt"/>
  <podcast:transcript url="http://[bad" type="text/plain"/>
  <podcast:transcript type="text/plain"/>
</item></channel></rss>"""
PAGE = b"<p>Read along</p>"


class Api(SpokenMixin):
    def __init__(self, owner=""):
        self.owner = owner


@pytest.fixture
def web(tmp_path, monkeypatch):
    """url → bytes or an exception; `web.asked` lists what was fetched."""
    monkeypatch.setattr(
        spoken, "_store_file", lambda owner="": tmp_path / f"spoken{owner}.json"
    )
    monkeypatch.setattr(
        transcripts, "data_path", lambda *p: tmp_path.joinpath("data", *p)
    )

    class Web(dict):
        asked: list[str] = []

    web = Web(
        {
            FEED_URL: RSS,
            "https://cdn.example/a.vtt": VTT,
            "https://feeds.example/a.html": PAGE,
        }
    )
    web.asked = []

    def fetch(url, **kw):
        web.asked.append(url)
        answer = web.get(url, spoken.SpokenError("gone"))
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(spoken, "fetch", fetch)
    return web


def follow(api):
    show = api.podcast_follow(FEED_URL)["show"]
    return show["id"], api.podcast_show(show["id"])["show"]["episodes"][0]


def test_the_feed_keeps_http_transcripts_only():
    show = spoken.parse_feed(RSS, FEED_URL)
    assert show["language"] == "en-US"
    assert show["episodes"][0]["transcripts"] == [
        {"url": "https://feeds.example/a.html", "type": "text/html", "language": ""},
        {"url": "https://cdn.example/a.vtt", "type": "text/vtt", "language": "en"},
    ]


def test_a_transcript_is_kept_offline_until_the_show_is_unfollowed(web, tmp_path):
    api = Api()
    sid, ep = follow(api)
    lines = api.podcast_transcript(ep["key"])["lines"]
    assert lines[0]["speaker"] == "Ann"
    web.clear()
    assert api.podcast_transcript(ep["key"])["lines"] == lines
    assert list(tmp_path.rglob("data/transcripts/*/*/*.json"))
    api.podcast_unfollow(sid)
    assert not list(tmp_path.rglob("data/transcripts/*/*/*.json"))
    assert api.podcast_transcript(ep["key"])["status"] == "error"


def test_a_failure_moves_on_and_the_preferred_file_is_tried_again(web):
    api = Api()
    _, ep = follow(api)
    web["https://cdn.example/a.vtt"] = spoken.SpokenError("down")
    assert api.podcast_transcript(ep["key"])["lines"][0]["text"] == "Read along"
    web["https://cdn.example/a.vtt"] = VTT
    assert api.podcast_transcript(ep["key"])["lines"][0]["speaker"] == "Ann"


def test_an_empty_file_moves_on(web):
    api = Api()
    _, ep = follow(api)
    web["https://cdn.example/a.vtt"] = b"WEBVTT\n"
    assert api.podcast_transcript(ep["key"])["lines"][0]["text"] == "Read along"


def test_a_failed_fetch_is_not_kept(web):
    api = Api()
    _, ep = follow(api)
    saved = dict(web)
    web.clear()
    assert api.podcast_transcript(ep["key"])["status"] == "error"
    web.update(saved)
    assert api.podcast_transcript(ep["key"])["lines"]


def test_only_a_followed_episode_of_this_account(web):
    _, ep = follow(Api("ann"))
    before = len(web.asked)
    assert Api("bob").podcast_transcript(ep["key"])["status"] == "error"
    for key in ("", "https://cdn.example/a.vtt", "podcast:x:y"):
        assert Api("ann").podcast_transcript(key)["status"] == "error"
    assert len(web.asked) == before


def test_an_episode_saved_without_the_field_is_read_again_once(web):
    api = Api()
    sid, ep = follow(api)

    def drop_field():
        state = spoken.load("")
        del state["podcasts"][sid]["episodes"][0]["transcripts"]
        spoken.save("", state)

    drop_field()
    web.asked.clear()
    assert api.podcast_transcript(ep["key"])["lines"]
    assert web.asked.count(FEED_URL) == 1
    # The feed cannot be read: tried once, not at every opening.
    transcripts.forget("", sid)
    drop_field()
    api = Api()
    web.pop(FEED_URL)
    web.asked.clear()
    for _ in range(3):
        assert api.podcast_transcript(ep["key"]) == {"status": "ok", "lines": []}
    assert web.asked == [FEED_URL]


def test_a_download_keeps_the_transcript(web, tmp_path):
    api = Api()
    sid, ep = follow(api)
    state = spoken.load("")
    state["auto_download"] = {"shows": [sid]}
    spoken.save("", state)

    def get(url, target, limit):
        target.write_bytes(b"audio")
        return 5

    assert podcast_downloads.run("", tmp_path, fetcher=get)["downloaded"] == 1
    web.clear()
    assert api.podcast_transcript(ep["key"])["lines"]


# ── Fetching ─────────────────────────────────────────────────────────────────


class Response:
    def __init__(self, status=200, chunks=(), location="", pause=0.0):
        self.status_code, self.chunks, self.pause = status, chunks, pause
        self.headers = {"location": location}

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def iter_content(self, size):
        for chunk in self.chunks:
            time.sleep(self.pause)
            if isinstance(chunk, Exception):
                raise chunk
            yield chunk


def test_a_cut_connection_is_a_clean_error(monkeypatch):
    cut = Response(chunks=[b"a", requests.exceptions.ChunkedEncodingError("cut")])
    monkeypatch.setattr(requests, "get", lambda url, **kw: cut)
    with pytest.raises(spoken.SpokenError, match="cut"):
        spoken.fetch("https://x.example/t")


def test_too_large(monkeypatch):
    monkeypatch.setattr(requests, "get", lambda url, **kw: Response(chunks=[b"abc"]))
    with pytest.raises(spoken.SpokenError, match="large"):
        spoken.fetch("https://x.example/t", limit=2)


def test_a_slow_server_meets_the_total_limit(monkeypatch):
    slow = Response(chunks=[b"a"] * 50, pause=0.1)
    monkeypatch.setattr(requests, "get", lambda url, **kw: slow)
    started = time.monotonic()
    with pytest.raises(spoken.SpokenError):
        transcripts._fetch_within("https://x.example/t", True, started + 0.3)
    assert time.monotonic() - started < 2


@pytest.mark.parametrize(
    "url", ["http://127.0.0.1/t.srt", "https://public.example/t.srt"]
)
def test_private_hosts_and_redirects_are_refused_when_shared(
    monkeypatch, tmp_path, url
):
    asked = []

    def get(target, **kw):
        asked.append(target)
        return Response(302, location="http://10.0.0.1/secret")

    monkeypatch.setattr(requests, "get", get)
    monkeypatch.setattr(spoken, "_public_host", lambda h: h == "public.example")
    monkeypatch.setattr(transcripts, "data_path", lambda *p: tmp_path.joinpath(*p))
    episode = {"key": "k", "transcripts": [{"url": url, "type": ""}]}
    with pytest.raises(spoken.SpokenError, match="not on the internet"):
        transcripts.load("ann", "show", episode, allow_private=False)
    assert all("10.0.0.1" not in u and "127.0.0.1" not in u for u in asked)


def test_the_web_server_offers_it():
    from mornye.webapp import ALLOWED_METHODS

    assert "podcast_transcript" in ALLOWED_METHODS


# ── Hostile and unusual files ────────────────────────────────────────────────


def test_three_part_times_are_hours_minutes_seconds():
    data = b"[00:05:30] Ann: Hello\n[01:02.50]Then"
    assert [r[0] for r in rows(data)] == [62.5, 330.0]


def test_a_lone_surrogate_is_dropped(web):
    api = Api()
    _, ep = follow(api)
    web["https://cdn.example/a.vtt"] = (
        b'{"segments":[{"startTime":1,"body":"a\\ud800","speaker":"\\udfff"}]}'
    )
    assert api.podcast_transcript(ep["key"])["lines"][0]["text"] == "a"


def test_no_error_from_a_transcript_stops_the_downloads(web, tmp_path, monkeypatch):
    two = RSS.replace(
        b"</channel>",
        b"<item><guid>b</guid><enclosure url='https://cdn.example/b.mp3'/></item>"
        b"</channel>",
    )
    web[FEED_URL] = two
    sid, _ = follow(Api())
    state = spoken.load("")
    state["auto_download"] = {"shows": [sid]}
    spoken.save("", state)

    def broken(*a, **kw):
        raise RuntimeError("boom")

    monkeypatch.setattr(transcripts, "load", broken)

    def get(url, target, limit):
        target.write_bytes(b"audio")
        return 5

    assert podcast_downloads.run("", tmp_path, fetcher=get)["downloaded"] == 2


def test_cues_stop_being_collected_at_the_caps(monkeypatch):
    monkeypatch.setattr(transcripts, "MAX_CUES", 3)
    for data in (
        b"a\n" * 10,
        b"<p>a</p>" * 10,
        b"[00:01.00]" * 10 + b"a",
        b"WEBVTT\n\n" + b"00:01.000 --> 00:02.000\na.\n\n" * 10,
        json.dumps({"segments": [{"startTime": 1, "body": "a."}] * 10}).encode(),
    ):
        assert len(transcripts.parse(data)) == 3


def test_prose_is_read_only_so_far_and_huge_json_not_at_all(monkeypatch):
    monkeypatch.setattr(transcripts, "MAX_PROSE_CHARS", 5)
    assert [r["text"] for r in transcripts.parse(b"abc\ndefgh")] == ["abc", "d"]
    monkeypatch.setattr(transcripts, "MAX_JSON_VALUES", 5)
    data = json.dumps({"segments": [{"startTime": 1, "body": "a"}] * 5}).encode()
    assert transcripts.parse(data) == []


def test_a_compressed_answer_is_cut_off_while_it_streams(monkeypatch):
    raw = urllib3.HTTPResponse(
        body=io.BytesIO(gzip.compress(b"a" * (64 << 20))),
        headers={"content-encoding": "gzip"},
        status=200,
        preload_content=False,
    )
    answer = requests.Response()
    answer.raw, answer.status_code = raw, 200
    taken = []
    whole = answer.iter_content

    def counted(size):
        for chunk in whole(size):
            taken.append(len(chunk))
            yield chunk

    answer.iter_content = counted
    monkeypatch.setattr(requests, "get", lambda url, **kw: answer)
    with pytest.raises(spoken.SpokenError, match="large"):
        spoken.fetch("https://x.example/t", limit=1 << 20)
    assert sum(taken) < 8 << 20


def test_html_that_never_closes_its_head():
    data = b"<html><head><title>No</title><meta charset=utf-8><body><p>Yes</p>"
    assert [r[2] for r in rows(data)] == ["Yes"]


def test_attributes_never_reach_the_html_parser():
    data = b'<p title="a>b">One</p><br/><p ' + b'a=">" ' * 500
    assert [r[2] for r in rows(data)] == ["One"]
    fed = transcripts._ATTRS.sub(transcripts._bare_tag, data.decode())
    assert fed == "<p>One</p><br/><p>"
    end = "</p " + 'a=">" ' * 500
    assert transcripts._ATTRS.sub(transcripts._bare_tag, end) == "</p>"


def test_a_slow_file_leaves_time_for_the_next(web, monkeypatch):
    api = Api()
    _, ep = follow(api)
    quick = spoken.fetch

    def fetch(url, **kw):
        if url.endswith(".vtt"):
            time.sleep(1)
        return quick(url, **kw)

    monkeypatch.setattr(spoken, "fetch", fetch)
    monkeypatch.setattr(transcripts, "TOTAL_TIMEOUT_S", 0.6)
    assert api.podcast_transcript(ep["key"])["lines"][0]["text"] == "Read along"


def test_chinese_and_japanese_join_without_spaces_and_arabic_sentences_end():
    def cues(*texts):
        return json.dumps(
            {"segments": [{"startTime": i, "body": t} for i, t in enumerate(texts)]}
        ).encode()

    assert [r[2] for r in rows(cues("今天", "天气", "です"))] == ["今天天气です"]
    assert len(rows(cues("لماذا؟", "نعم۔", "لا"))) == 3


def test_a_file_that_is_not_utf8_is_read_as_cp1252():
    assert rows("Caf\u00e9 \u2019".encode("cp1252"))[0][2] == "Caf\u00e9 \u2019"


def test_words_before_a_colon_that_are_no_speaker_stay():
    text = b"Note: a.\nNote: b.\nRoom 12: c.\nRoom 12: d."
    assert [r[2] for r in rows(text)] == [
        "Note: a.",
        "Note: b.",
        "Room 12: c.",
        "Room 12: d.",
    ]
    assert rows(b"Speaker 1: a\nSpeaker 1: b")[0][1:] == ("Speaker 1", "a")
    vtt = b"WEBVTT\n\n00:01.000 --> 00:02.000\n<v Ann>Bob: hi.\n\n" * 1
    vtt += b"00:03.000 --> 00:04.000\nBob: yes."
    assert rows(vtt)[0][1:] == ("Ann", "Bob: hi.")


@pytest.mark.parametrize("status", [404, 410])
def test_a_file_gone_for_good_is_not_asked_for_again(web, monkeypatch, status):
    api = Api()
    _, ep = follow(api)
    web["https://cdn.example/a.vtt"] = spoken.GoneError(str(status))
    assert api.podcast_transcript(ep["key"])["lines"]
    web.asked.clear()
    assert api.podcast_transcript(ep["key"])["lines"]
    assert web.asked == []
    monkeypatch.undo()
    monkeypatch.setattr(requests, "get", lambda url, **kw: Response(status))
    with pytest.raises(spoken.GoneError):
        spoken.fetch("https://x.example/t")


def drop_field(sid):
    state = spoken.load("")
    for episode in state["podcasts"][sid]["episodes"]:
        del episode["transcripts"]
    spoken.save("", state)


def test_a_second_opening_waits_for_the_reading_under_way(web, monkeypatch):
    api = Api()
    sid, ep = follow(api)
    drop_field(sid)
    quick, reading, go = spoken.fetch, threading.Event(), threading.Event()

    def fetch(url, **kw):
        if url == FEED_URL:
            reading.set()
            assert go.wait(5)
        return quick(url, **kw)

    monkeypatch.setattr(spoken, "fetch", fetch)
    answers = []

    def ask():
        answers.append(api.podcast_transcript(ep["key"]))

    first, second = threading.Thread(target=ask), threading.Thread(target=ask)
    first.start()
    assert reading.wait(5)
    second.start()
    second.join(0.2)
    assert not answers
    go.set()
    first.join(5)
    second.join(5)
    assert [bool(a["lines"]) for a in answers] == [True, True]


def test_an_older_reading_does_not_replace_a_newer_one(web):
    api = Api()
    sid, _ = follow(api)
    stale = spoken.load("")
    del stale["podcasts"][sid]["episodes"][0]["transcripts"]
    stale["podcasts"][sid]["refreshed_ms"] -= 1
    api._save_feeds(stale)
    assert "transcripts" in spoken.load("")["podcasts"][sid]["episodes"][0]


def test_an_episode_downloaded_before_gets_it_when_opened(web, tmp_path):
    api = Api()
    sid, ep = follow(api)
    drop_field(sid)
    state = spoken.load("")
    state["auto_download"] = {"shows": [sid]}
    spoken.save("", state)

    def get(url, target, limit):
        target.write_bytes(b"audio")
        return 5

    assert podcast_downloads.run("", tmp_path, fetcher=get)["downloaded"] == 1
    assert api.podcast_transcript(ep["key"])["lines"]
    web.clear()
    assert api.podcast_transcript(ep["key"])["lines"]


def test_a_quote_in_a_script_does_not_swallow_the_page():
    data = (
        b'<p>One</p><SCRIPT>for(i=0;i<n ; /["]/g){}</script ><p>Two</p>'
        b'<style>a<b{content:"}</style><p>Three</p><script>i<n "'
    )
    assert [r[2] for r in rows(data)] == ["One", "Two", "Three"]


@pytest.mark.parametrize(
    "name", ["SPEAKER_00", "speaker_1", "SPEAKER 1", "Interviewer 1"]
)
def test_numbered_voices_are_speakers(name):
    data = f"{name}: a.\n{name}: b.".encode()
    assert [r[1] for r in rows(data)] == [name, name]


def test_one_bad_byte_leaves_the_file_utf8():
    data = "Caf\u00e9".encode() + b" \xff ok"
    assert rows(data)[0][2] == "Caf\u00e9 \ufffd ok"


def test_a_reading_dated_in_the_future_is_replaced(web):
    api = Api()
    sid, _ = follow(api)
    state = spoken.load("")
    state["podcasts"][sid]["refreshed_ms"] = spoken.now_ms() + 10**10
    spoken.save("", state)
    web[FEED_URL] = RSS.replace(b"<title>Show", b"<title>Renamed")
    api.podcast_refresh(sid)
    assert spoken.load("")["podcasts"][sid]["title"] == "Renamed"
