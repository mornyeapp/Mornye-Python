"""lrc.red found by title and artist when the ISRC does not do it."""

from __future__ import annotations

import asyncio

import httpx
import pytest

from mornye.core import lyrics as L

HIT = {
    "isrc": "GBAAA0000002",
    "title": "Like That",
    "artist": "Future, Metro Boomin & Kendrick Lamar",
    "duration": 268.0,
}
ARTIST = "Future, Metro Boomin, Kendrick Lamar"


@pytest.fixture
def calls(monkeypatch):
    seen: list[str] = []
    hits: list[dict] = []
    documents: set[str] = set()

    class _Response:
        def __init__(self, ok, text="", data=None):
            self.is_success, self.text, self._data = ok, text, data
            self.status_code = 200 if ok else 404

        def json(self):
            return self._data

    class _Client:
        async def get(self, url, **kwargs):
            seen.append(url)
            if url == "https://lrc.red/search.json":
                return _Response(True, "{}", {"hits": hits})
            isrc = url.rsplit("/", 1)[1].removesuffix(".ttml")
            return _Response(isrc in documents, isrc if isrc in documents else "")

    async def client():
        return _Client()

    monkeypatch.setattr(L.NetworkManager, "get_async_client_safe", client)
    monkeypatch.setattr(
        "mornye.core.apple_ttml.ttml_to_lrc", lambda text: f"[00:01.00]{text}"
    )
    return seen, hits, documents


def _fetch(isrc="", title="Like That", artist=ARTIST, duration=267):
    return asyncio.run(L._fetch_lrcred_async(isrc, title, artist, duration))


def test_the_isrc_is_tried_first(calls):
    seen, _, documents = calls
    documents.add("USAAA0000001")
    assert _fetch("usaaa0000001") == "[00:01.00]USAAA0000001"
    assert seen == ["https://lrc.red/s/USAAA0000001.ttml"]


def test_a_missing_isrc_falls_back_to_the_search_and_the_closest_wins(calls):
    seen, hits, documents = calls
    hits += [
        {**HIT, "isrc": "GBAAA0000003", "duration": 270.0},
        HIT,
        {**HIT, "isrc": "GBAAA0000004", "duration": 0},
    ]
    documents.add("GBAAA0000002")
    assert _fetch("USAAA0000001") == "[00:01.00]GBAAA0000002"
    assert seen == [
        "https://lrc.red/s/USAAA0000001.ttml",
        "https://lrc.red/search.json",
        "https://lrc.red/s/GBAAA0000002.ttml",
    ]


@pytest.mark.parametrize(
    "change",
    [
        {"title": "Like This"},
        {"artist": "Future"},
        {"duration": 280.0},
        {"isrc": "../../etc/passwd"},
        {"isrc": "GBAAA0000002?x=1"},
    ],
)
def test_another_song_or_a_bad_isrc_is_not_asked_for(calls, change):
    seen, hits, _ = calls
    hits.append({**HIT, **change})
    assert _fetch() == ""
    assert seen == ["https://lrc.red/search.json"]


def test_only_an_isrc_never_searches(calls):
    seen, _, _ = calls
    assert asyncio.run(L._fetch_lrcred_async("USAAA0000001")) == ""
    assert seen == ["https://lrc.red/s/USAAA0000001.ttml"]


@pytest.mark.parametrize(
    ("title", "length", "found"),
    [
        ("Like That (Live at Wembley)", 267, False),
        ("Like That (Acoustic Version)", 267, False),
        ("Like That - Remix", 267, False),
        ("Like That - Remastered 2011", 267, True),
        ("Like That - Remastered 2011", None, False),
        ("like that", None, True),
    ],
)
def test_another_version_is_refused(title, length, found):
    hit = {**HIT, "title": title, "duration": length}
    assert bool(L._lrcred_hit([hit], "Like That", ARTIST, 267)) is found


def test_an_unknown_length_of_ours_needs_the_very_title():
    hit = {**HIT, "title": "Like That - Remastered 2011"}
    assert L._lrcred_hit([hit], "Like That", ARTIST, 0) == ""
    assert L._lrcred_hit([HIT], "Like That", ARTIST, 0) == HIT["isrc"]


@pytest.mark.parametrize(
    ("other", "found"),
    [
        ("Like That (Acoustic)", False),
        ("Like That (Live at Wembley)", False),
        ("Like That (live)", True),
    ],
)
def test_two_versions_must_be_the_same_one(other, found):
    hit = {**HIT, "title": other, "duration": 267}
    assert bool(L._lrcred_hit([hit], "Like That (Live)", ARTIST, 267)) is found


@pytest.mark.parametrize(
    ("status", "remembered"), [(429, False), (503, False), (404, True)]
)
@pytest.mark.parametrize(
    "provider",
    [
        "apple",
        "binilyrics",
        "genius",
        "jiosaavn",
        "kugou",
        "lrclib",
        "lrcred",
        "lyricsplus",
        "qq",
        "spotify",
        "unison",
    ],
)
def test_a_failing_service_is_not_remembered_as_having_nothing(
    monkeypatch, provider, status, remembered
):
    asked = []

    def answer(request):
        asked.append(request.url.host)
        return httpx.Response(status, request=request)

    real = L.NetworkManager.get_async_client_safe

    async def client():
        shared = await real()
        shared._transport, shared._mounts = httpx.MockTransport(answer), {}
        return shared

    stored, errors = [], []
    monkeypatch.setattr(L.NetworkManager, "get_async_client_safe", client)
    monkeypatch.setattr(L, "get_cached_response", lambda *a: None)
    monkeypatch.setattr(L, "put_cached_response", lambda *a: stored.append(a))
    run = L._provider_runner(
        "Like That",
        ARTIST,
        "Album",
        267,
        "a" * 22,
        "USAAA0000001",
        True,
        "",
        errors,
    )

    assert asyncio.run(run(provider)) == ("", "")
    assert asked
    assert bool(stored) is remembered
    assert errors == ([] if remembered else [provider])


def test_the_second_server_is_still_tried_and_its_answer_kept(monkeypatch):
    def answer(request):
        if request.url.host == "lyricsplus.prjktla.my.id":
            return httpx.Response(503, request=request)
        line = {"time": 0, "text": "Hello", "isLineEnding": 1}
        return httpx.Response(200, json={"type": "Line", "lyrics": [line]})

    real = L.NetworkManager.get_async_client_safe

    async def client():
        shared = await real()
        shared._transport, shared._mounts = httpx.MockTransport(answer), {}
        return shared

    errors: list[str] = []
    monkeypatch.setattr(L.NetworkManager, "get_async_client_safe", client)
    monkeypatch.setattr(L, "get_cached_response", lambda *a: None)
    monkeypatch.setattr(L, "put_cached_response", lambda *a: None)
    run = L._provider_runner("Hello", "Adele", "", 0, "", "", True, "", errors)

    assert asyncio.run(run("lyricsplus")) == ("[00:00.00]Hello", "lyricsplus")
    assert errors == []
