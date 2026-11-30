"""Spotify tracks in Subsonic search, downloaded when played
(webapi/subsonic_on_demand.py).

Driven through the real app with a TestClient, with the Spotify search and
the download service replaced: nothing reaches the network.
"""

from __future__ import annotations

import asyncio
import hashlib
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from mornye import webapp
from mornye.core import player_library
from mornye.core import subsonic as sub
from mornye.core.config import DownloadFailure, DownloadReport
from mornye.core.models import DownloadResult
from mornye.webapi import subsonic_on_demand as od

PASSWORD = "sesame"

SPOTIFY = {
    "tracks": [
        {
            "id": "4iJyoBOLtHqaGxP12qzhQI",
            "title": "Peaches",
            "artist": "Justin Bieber",
            "album": "Justice",
            "duration_ms": 198082,
            "cover": "https://i.scdn.co/image/peaches",
            "isrc": "USUM72102635",
        },
        {
            # Already in the library (same ISRC): not listed again.
            "id": "748mdHapucXQri7IAO8yFK",
            "title": "Kiss Me More",
            "artist": "Doja Cat, SZA",
            "album": "Planet Her",
            "duration_ms": 208866,
            "cover": "",
            "isrc": "USRC12100543",
        },
    ]
}


class _Service:
    """Stands in for the application DownloadService."""

    def __init__(self, folder: Path, fail: bool = False) -> None:
        self.folder, self.fail = folder, fail
        self.requests: list = []

    async def download(self, request) -> DownloadReport:
        self.requests.append(request)
        await asyncio.sleep(0.05)
        if self.fail:
            return DownloadReport(
                succeeded=[], failed=[DownloadFailure(reason="no provider matched")]
            )
        path = self.folder / "Justin Bieber - Peaches.flac"
        path.write_bytes(b"fLaC" + b"peaches" * 100)
        return DownloadReport(
            succeeded=[DownloadResult.ok("ext:test", str(path))], failed=[]
        )


@pytest.fixture()
def library(tmp_path: Path) -> Path:
    root = tmp_path / "Music"
    root.mkdir()
    kmm = root / "kmm.flac"
    kmm.write_bytes(b"fLaC" + b"kmm" * 500)
    row = {
        "path": str(kmm),
        "title": "Kiss Me More",
        "artist": "Doja Cat;SZA",
        "album": "Planet Her",
        "album_artist": "Doja Cat",
        "track": 3,
        "disc": 1,
        "year": "2021",
        "genre": "Pop",
        "duration_s": 208.0,
        "format": "FLAC",
        "isrc": "USRC12100543",
    }
    player_library.store([(str(kmm), 1, kmm.stat().st_size, row)])
    return root


@pytest.fixture()
def searches(monkeypatch) -> list[str]:
    seen: list[str] = []

    async def fake_search(query, limit=50, source=None):
        seen.append(query)
        return SPOTIFY

    monkeypatch.setattr("mornye.api_mixins.search.search_metadata_async", fake_search)
    return seen


def _client(monkeypatch, on: bool = True) -> TestClient:
    monkeypatch.setenv(sub.PASSWORD_ENV, PASSWORD)
    monkeypatch.setenv(sub.USER_ENV, "me")
    if on:
        monkeypatch.setenv(od.ENV, "1")
    else:
        monkeypatch.delenv(od.ENV, raising=False)
    monkeypatch.setattr(sub, "start_scan", lambda roots: None)
    return TestClient(webapp.create_app(token=None))


def _auth(**params) -> dict:
    salt = "c19b2d"
    token = hashlib.md5((PASSWORD + salt).encode()).hexdigest()
    return {
        "u": "me",
        "t": token,
        "s": salt,
        "c": "test",
        "v": "1.16.1",
        "f": "json",
        **params,
    }


def _get(client: TestClient, method: str, **params) -> dict:
    resp = client.get(f"/rest/{method}.view", params=_auth(**params))
    assert resp.status_code == 200
    return resp.json()["subsonic-response"]


def test_off_by_default_search_lists_only_the_library(monkeypatch, library, searches):
    client = _client(monkeypatch, on=False)

    body = _get(client, "search3", query="peaches")

    assert body["status"] == "ok"
    assert body["searchResult3"].get("song", []) == []
    assert searches == []


def test_search_adds_the_spotify_tracks_the_library_lacks(
    monkeypatch, library, searches
):
    client = _client(monkeypatch)

    songs = _get(client, "search3", query="kiss")["searchResult3"]["song"]

    ids = [s["id"] for s in songs]
    assert ids[0].startswith("so-")  # the library song first
    assert "sp-4iJyoBOLtHqaGxP12qzhQI" in ids
    assert "sp-748mdHapucXQri7IAO8yFK" not in ids  # same ISRC as the library's
    peaches = songs[ids.index("sp-4iJyoBOLtHqaGxP12qzhQI")]
    assert peaches["title"] == "Peaches"
    assert peaches["duration"] == 198
    assert peaches["isrc"] == ["USUM72102635"]


def test_an_empty_query_or_a_later_page_is_the_library_only(
    monkeypatch, library, searches
):
    client = _client(monkeypatch)

    _get(client, "search3", query="")
    _get(client, "search3", query="peaches", songOffset="20")

    assert searches == []


def test_playing_one_downloads_it_once_and_streams_the_file(
    monkeypatch, library, searches, tmp_path
):
    client = _client(monkeypatch)
    service = _Service(tmp_path)
    client.app.state.application_download_service = service
    _get(client, "search3", query="peaches")

    song = {"id": "sp-4iJyoBOLtHqaGxP12qzhQI"}
    first = client.get("/rest/stream.view", params=_auth(**song))
    again = client.get("/rest/stream.view", params=_auth(**song))

    assert first.status_code == 200
    assert first.headers["content-type"] == "audio/flac"
    assert first.content.startswith(b"fLaC")
    assert again.content == first.content
    assert len(service.requests) == 1
    assert service.requests[0].sources == [
        "https://open.spotify.com/track/4iJyoBOLtHqaGxP12qzhQI"
    ]


def test_a_download_that_fails_is_a_subsonic_not_found(
    monkeypatch, library, searches, tmp_path
):
    client = _client(monkeypatch)
    client.app.state.application_download_service = _Service(tmp_path, fail=True)
    _get(client, "search3", query="peaches")

    body = _get(client, "stream", id="sp-4iJyoBOLtHqaGxP12qzhQI")

    assert body["status"] == "failed"
    assert body["error"]["code"] == 70
    assert "Peaches" in body["error"]["message"]


def test_get_song_answers_for_a_searched_track_and_not_for_an_unknown_one(
    monkeypatch, library, searches
):
    client = _client(monkeypatch)
    _get(client, "search3", query="peaches")

    known = _get(client, "getSong", id="sp-4iJyoBOLtHqaGxP12qzhQI")
    unknown = _get(client, "getSong", id="sp-nothing")

    assert known["song"]["title"] == "Peaches"
    assert unknown["status"] == "failed"
    assert unknown["error"]["code"] == 70


def test_concurrent_plays_share_one_download() -> None:
    calls: list[str] = []

    async def search(query, limit):
        return SPOTIFY

    async def download(spotify_id):
        calls.append(spotify_id)
        await asyncio.sleep(0.05)
        return "/music/peaches.flac"

    async def run() -> list[str]:
        demand = od.OnDemand(search, download)
        await demand.search("peaches", 5)
        return list(
            await asyncio.gather(
                demand.fetch("sp-4iJyoBOLtHqaGxP12qzhQI"),
                demand.fetch("sp-4iJyoBOLtHqaGxP12qzhQI"),
            )
        )

    assert asyncio.run(run()) == ["/music/peaches.flac"] * 2
    assert calls == ["4iJyoBOLtHqaGxP12qzhQI"]


def test_a_failing_spotify_search_still_answers_with_the_library(monkeypatch, library):
    async def broken(query, limit=50, source=None):
        raise RuntimeError("Spotify is down")

    monkeypatch.setattr("mornye.api_mixins.search.search_metadata_async", broken)
    client = _client(monkeypatch)

    body = _get(client, "search3", query="kiss")

    assert body["status"] == "ok"
    assert [s["title"] for s in body["searchResult3"]["song"]] == ["Kiss Me More"]
