"""A download that arrives without the page runs with the saved Settings.

A queued REST job (an Apple Shortcut) used to run with MornyeConfig() and the
folder layout only: services, conversion, lyrics and Hi-Res verification were
the defaults whatever the Settings page showed.
"""

from __future__ import annotations

from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient

from mornye.app import MornyeAPI
from mornye.core.models import TrackMetadata
from mornye.webapi import ApiDeps, build_v1_router

SAVED = {
    "quality": "DOLBY_ATMOS",
    "services": ["tidal", "qobuz", "amazon"],
    "preferred_service": "tidal",
    "transcode_to": "alac",
    "verify_hires": True,
    "lyrics": True,
}


def _api_with(monkeypatch, tracks):
    api = MornyeAPI.__new__(MornyeAPI)
    seen: dict = {}
    monkeypatch.setattr(api, "_release_tracks", lambda url: tracks, raising=False)
    monkeypatch.setattr(api, "load_settings", lambda: dict(SAVED), raising=False)

    def run_download_job(payload):
        seen["payload"] = payload
        return {"tracks": len(payload["tracks"])}

    monkeypatch.setattr(api, "run_download_job", run_download_job, raising=False)
    return api, seen


def _track(title: str) -> TrackMetadata:
    return TrackMetadata(
        id=title.lower(),
        title=title,
        artists=["Artist"],
        album="Album",
        album_artist="Artist",
    )


def test_a_link_downloads_with_the_saved_settings(monkeypatch):
    api, seen = _api_with(monkeypatch, [_track("One"), _track("Two")])

    result = api.download_link_with_settings("https://open.spotify.com/album/x")

    payload = seen["payload"]
    assert result == {"tracks": 2}
    assert payload["whole"] is True
    assert payload["source_url"] == "https://open.spotify.com/album/x"
    assert payload["indices"] == [0, 1]
    assert payload["config"]["transcode_to"] == "alac"
    assert payload["config"]["verify_hires"] is True
    assert payload["config"]["quality"] == "DOLBY_ATMOS"


def test_what_the_request_names_goes_over_the_saved_settings(monkeypatch):
    api, seen = _api_with(monkeypatch, [_track("One")])

    api.download_link_with_settings(
        "https://open.spotify.com/track/x",
        {"quality": "LOSSLESS", "services": ["amazon"], "network_destination_id": None},
    )

    config = seen["payload"]["config"]
    assert config["quality"] == "LOSSLESS"
    assert config["services"] == ["amazon"]
    assert config["preferred_service"] == "amazon"
    assert config["transcode_to"] == "alac"
    assert "network_destination_id" not in config


def test_a_link_with_nothing_on_it_is_an_error(monkeypatch):
    api, _seen = _api_with(monkeypatch, [])

    try:
        api.download_link_with_settings("https://open.spotify.com/album/empty")
    except ValueError as exc:
        assert "Nothing to download" in str(exc)
    else:
        raise AssertionError("expected ValueError")


def _client():
    seen: dict = {}

    def download_link_with_settings(url, overrides):
        seen["url"] = url
        seen["overrides"] = dict(overrides)
        return {"tracks": 1}

    api = SimpleNamespace(
        download_dir="/srv/music",
        load_settings=lambda: dict(SAVED),
        download_link_with_settings=download_link_with_settings,
    )

    class UnusedService:
        async def download(self, request):  # pragma: no cover - must not run
            raise AssertionError("the MornyeConfig path should not be used")

    app = FastAPI()
    app.include_router(
        build_v1_router(
            ApiDeps(
                api_for=lambda _request: api,
                download_service=UnusedService(),
                job_queue=None,
            )
        )
    )
    return TestClient(app), seen


def test_single_user_rest_download_keeps_the_saved_quality_when_none_is_asked():
    client, seen = _client()

    response = client.post(
        "/api/v1/downloads", json={"url": "https://open.spotify.com/track/x"}
    )

    assert response.status_code == 202
    assert seen["url"] == "https://open.spotify.com/track/x"
    assert "quality" not in seen["overrides"]


def test_single_user_rest_download_honours_a_quality_it_names():
    client, seen = _client()

    client.post(
        "/api/v1/downloads",
        json={"url": "https://open.spotify.com/track/x", "quality": "HI_RES_LOSSLESS"},
    )

    assert seen["overrides"]["quality"] == "HI_RES_LOSSLESS"
