"""A song found through the YouTube search downloads through YouTube only.

The search result opens as a `music.youtube.com` link. The services enabled
in Settings, the preferred one and the fallback chain used to apply to it
as to any link, so the batch went to Tidal or Qobuz first and YouTube only
if they failed.
"""

from __future__ import annotations

from typing import Any

import pytest

from mornye.app import MornyeAPI
from mornye.core.source_services import (
    YOUTUBE_NOT_INSTALLED,
    is_youtube_link,
    services_for_source,
)
from tests.application_download_capture import capture_service

YT_TRACK = "https://music.youtube.com/watch?v=dQw4w9WgXcQ"


@pytest.mark.parametrize(
    "url",
    [
        YT_TRACK,
        "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
        "https://youtu.be/dQw4w9WgXcQ",
        "https://music.youtube.com/playlist?list=OLAK5uy_abc",
    ],
)
def test_youtube_links_are_recognised(url) -> None:
    assert is_youtube_link(url)


@pytest.mark.parametrize(
    "url",
    [
        "",
        None,
        "https://open.spotify.com/track/abc",
        "https://tidal.com/browse/track/1",
        "https://notyoutube.com/watch?v=x",
        "https://example.com/?u=https://music.youtube.com/watch?v=x",
    ],
)
def test_other_links_impose_nothing(url) -> None:
    assert not is_youtube_link(url)
    assert services_for_source(url, installed=lambda: ["youtube"]) is None


def test_a_youtube_link_is_limited_to_youtube() -> None:
    installed = lambda: ["tidal", "qobuz", "youtube"]  # noqa: E731
    assert services_for_source(YT_TRACK, installed=installed) == ["youtube"]


def test_without_the_youtube_extension_the_batch_stops_with_a_message() -> None:
    with pytest.raises(ValueError, match="YouTube Music extension"):
        services_for_source(YT_TRACK, installed=lambda: ["tidal", "qobuz"])


class _FakeTrack:
    def __init__(self, n: int, url: str) -> None:
        self.id = f"track-{n}"
        self.title = f"Title {n}"
        self.external_url = url


@pytest.fixture()
def run_batch(tmp_path, monkeypatch) -> Any:
    """Runs one batch from `source` and returns the options it reached the
    downloader with (None when it never got there) and the log."""

    def _run(source: str, config: dict, installed: list[str]):
        seen: list[dict] = []
        capture_service(monkeypatch, seen)
        monkeypatch.setattr(
            "mornye.core.source_services._installed_services", lambda: installed
        )
        logs: list[tuple[str, str]] = []
        api = MornyeAPI()
        api.log = lambda msg, level="info": logs.append((level, str(msg)))
        api.download_dir = str(tmp_path)
        api.current_tracks = [_FakeTrack(0, source)]
        api.current_url = source
        api._download_task([0], config)
        return (seen[0] if seen else None), logs

    return _run


SETTINGS = {
    "services": ["tidal", "qobuz", "amazon"],
    "preferred_service": "tidal",
    "fallback_services": True,
}


def test_a_youtube_search_result_downloads_through_youtube_only(run_batch) -> None:
    options, _ = run_batch(YT_TRACK, SETTINGS, ["tidal", "qobuz", "amazon", "youtube"])
    assert options is not None
    assert options["services"] == ["youtube"]
    assert options["preferred_service"] == "youtube"
    assert options["fallback_services"] is False


def test_a_strict_lossless_setting_does_not_turn_youtube_down(run_batch) -> None:
    """YouTube only has lossy audio: with quality fallback off, the one file
    it can give was downloaded and then thrown away."""
    options, _ = run_batch(
        YT_TRACK, {**SETTINGS, "allow_fallback": False}, ["tidal", "youtube"]
    )
    assert options is not None
    assert options["allow_fallback"] is True


def test_youtube_need_not_be_enabled_in_settings(run_batch) -> None:
    """The user picked the YouTube result: the Settings list, which may
    leave YouTube off, does not get a say."""
    options, _ = run_batch(YT_TRACK, {"services": []}, ["tidal", "youtube"])
    assert options is not None
    assert options["services"] == ["youtube"]


def test_without_the_extension_nothing_else_downloads_it(run_batch) -> None:
    options, logs = run_batch(YT_TRACK, SETTINGS, ["tidal", "qobuz", "amazon"])
    assert options is None, "the batch fell back to another service"
    assert any(level == "error" and YOUTUBE_NOT_INSTALLED in msg for level, msg in logs)


def test_other_sources_keep_their_services_and_fallback(run_batch) -> None:
    options, _ = run_batch(
        "https://open.spotify.com/track/abc",
        SETTINGS,
        ["tidal", "qobuz", "amazon", "youtube"],
    )
    assert options is not None
    assert options["services"] == ["tidal", "qobuz", "amazon"]
    assert options["preferred_service"] == "tidal"
    assert options["fallback_services"] is True


def test_other_sources_keep_a_strict_quality_setting(run_batch) -> None:
    options, _ = run_batch(
        "https://open.spotify.com/track/abc",
        {**SETTINGS, "allow_fallback": False},
        ["tidal", "youtube"],
    )
    assert options is not None
    assert options["allow_fallback"] is False
