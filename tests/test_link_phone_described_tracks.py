"""Songs a paired phone sends over Mornye Link are downloaded from the
metadata they come with.

The phone sends a song found through one of its extensions with that
extension's id (an Amazon ASIN here) and its name in ``source``. The
server dropped ``source`` and later turned the id into
``https://open.spotify.com/track/B0HRZTNPGD``, a link that does not exist,
so the download failed with "Unsupported or invalid URL".
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from mornye.app import MornyeAPI
from mornye.core.connect.hub import reset_connect_hubs
from mornye.core.connect.link_bridge import LinkConnect
from mornye.core.job_queue import JobQueue
from mornye.core.models import TrackMetadata
from tests.application_download_capture import capture_service

PHONE_SONG = {
    "id": "B0HRZTNPGD",
    "name": "Ti ricordi",
    "artistName": "Sfera Ebbasta, Ghali",
    "albumName": "PUROSANGUE",
    "albumArtist": "Sfera Ebbasta",
    "duration": 200,
    "source": "amazon",
}


# --- Link keeps what the phone said about the song ---------------------------


@pytest.fixture
def bridge(tmp_path):
    reset_connect_hubs()
    submitted: list[dict] = []
    queue = JobQueue(lambda payload: {"tracks": 0}, max_pending_per_owner=None)
    queue.submit = lambda owner, payload: (  # type: ignore[method-assign]
        submitted.append(payload) or SimpleNamespace(id="job-1")
    )
    link = LinkConnect(
        lambda device, message: None,
        lambda: [],
        received_dir=lambda: tmp_path / "received",
        catalog=lambda: None,
        owner=lambda: "",
    )
    settings = {"transcode_to": "alac", "quality": "LOSSLESS", "services": ["qobuz"]}
    link.configure_download_queue(
        queue, lambda _owner: SimpleNamespace(load_settings=lambda: dict(settings))
    )
    yield SimpleNamespace(link=link, submitted=submitted)
    link.close()
    reset_connect_hubs()


def test_phone_songs_are_described_and_keep_their_service(bridge) -> None:
    bridge.link.op("downloads", "POST", {"tracks": [PHONE_SONG]}, "p1")

    payload = bridge.submitted[-1]
    assert payload["described"] is True
    track = TrackMetadata.model_validate(payload["tracks"][0])
    assert track.id == "B0HRZTNPGD"
    assert track.title == "Ti ricordi"
    assert track.extra_info == {
        "provider_id": "amazon",
        "source_extension": "amazon",
    }


def test_a_song_without_a_service_gets_no_extra_info(bridge) -> None:
    song = {k: v for k, v in PHONE_SONG.items() if k != "source"}
    bridge.link.op("downloads", "POST", {"tracks": [song]}, "p1")

    track = TrackMetadata.model_validate(bridge.submitted[-1]["tracks"][0])
    assert track.extra_info == {}


def test_phone_downloads_use_the_saved_settings(bridge) -> None:
    """ALAC on the Settings page means ALAC for a phone's download too."""
    bridge.link.op("downloads", "POST", {"tracks": [PHONE_SONG]}, "p1")
    config = bridge.submitted[-1]["config"]
    assert config["transcode_to"] == "alac"
    assert config["quality"] == "LOSSLESS"
    assert config["services"] == ["qobuz"]


def test_the_phone_choice_goes_on_top_of_the_saved_settings(bridge) -> None:
    bridge.link.op(
        "downloads",
        "POST",
        {"tracks": [PHONE_SONG], "quality": "HI_RES", "service": "deezer"},
        "p1",
    )
    config = bridge.submitted[-1]["config"]
    assert config["transcode_to"] == "alac"
    assert config["quality"] == "HI_RES"
    assert config["services"] == ["deezer"]
    assert config["preferred_service"] == "deezer"


# --- the batch downloads them from that metadata -----------------------------


@pytest.fixture
def run_job(tmp_path, monkeypatch):
    seen: list[dict] = []
    capture_service(monkeypatch, seen)

    def _run(tracks: list[TrackMetadata], *, described: bool) -> dict:
        api = MornyeAPI()
        api.download_dir = str(tmp_path)
        api._run_download_job(
            {
                "indices": list(range(len(tracks))),
                "tracks": [t.model_dump(mode="json") for t in tracks],
                "source_url": "",
                "whole": True,
                "config": {"services": ["tidal"]},
                "described": described,
            }
        )
        return seen[-1]

    return _run


def _song(**fields) -> TrackMetadata:
    return TrackMetadata(
        **{
            "id": "B0HRZTNPGD",
            "title": "Ti ricordi",
            "artists": "Sfera Ebbasta, Ghali",
            "album": "PUROSANGUE",
            "album_artist": "Sfera Ebbasta",
            **fields,
        }
    )


def test_a_described_song_is_not_looked_up_through_a_made_up_link(run_job) -> None:
    call = run_job([_song(), _song(id="B0OTHER000", title="Other")], described=True)

    assert not any("open.spotify.com" in url for url in call["url"])
    prefetched = call["prefetched_tracks"]
    assert list(prefetched) == call["url"]
    assert [t.title for t in prefetched.values()] == ["Ti ricordi", "Other"]


def test_a_described_song_keeps_its_own_link(run_job) -> None:
    link = "https://music.amazon.com/tracks/B0HRZTNPGD"
    call = run_job([_song(external_url=link)], described=True)

    assert call["url"] in (link, [link])
    assert call["prefetched_tracks"][link].title == "Ti ricordi"


def test_other_jobs_still_look_their_tracks_up(run_job) -> None:
    """A CSV list or a retry carries little more than a title."""
    call = run_job([_song(id="4uLU6hMCjMI75M1A2tKUQC")], described=False)

    spotify = "https://open.spotify.com/track/4uLU6hMCjMI75M1A2tKUQC"
    assert call["url"] in (spotify, [spotify])
    assert call["prefetched_tracks"] is None


@pytest.mark.parametrize(
    "link", ["", "https://www.deezer.com/track/3135556"], ids=["no link", "unread link"]
)
def test_a_described_song_reaches_the_provider(tmp_path, monkeypatch, link) -> None:
    """Through the real download service, which refused it as
    "source_not_supported": it has no link this computer can read."""
    from mornye.core.models import DownloadResult
    from mornye.downloader import MornyeDownloader

    asked: list[str] = []

    async def run_tracks_async(self, urls, prefetched=None):
        asked.extend(prefetched[url].title for url in urls)
        return DownloadResult.ok("tidal", str(tmp_path / "song.flac"))

    monkeypatch.setattr(MornyeDownloader, "run_tracks_async", run_tracks_async)
    api = MornyeAPI()
    api.download_dir = str(tmp_path)
    logged: list[str] = []
    monkeypatch.setattr(api, "log", lambda text, *_a, **_k: logged.append(str(text)))
    api._run_download_job(
        {
            "indices": [0],
            "tracks": [_song(external_url=link).model_dump(mode="json")],
            "source_url": "",
            "whole": True,
            "config": {"services": ["tidal"]},
            "described": True,
        }
    )

    assert asked == ["Ti ricordi"]
    assert not any("source_not_supported" in line for line in logged)
