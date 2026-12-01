"""JavaScript extension URL metadata through the downloader's client contract."""

from __future__ import annotations

import asyncio

import pytest

from mornye.application.download_engine import _call_metadata_get_url
from mornye.core.errors import ErrorKind, MornyeError
from mornye.core.models import TrackMetadata
from mornye.extensions.provider import JSExtensionProvider

_URL = "https://soundcloud.com/artist/track"


def _track(track_id: str = "123456", name: str = "Track") -> dict:
    return {
        "id": track_id,
        "name": name,
        "artists": "Artist",
        "album_name": "Release",
        "album_artist": "Album Artist",
        "duration_ms": 123456,
        "cover_url": "https://img.test/track.jpg",
        "release_date": "2026-01-02",
        "track_number": 0,
        "disc_number": 1,
        "isrc": "USRC17607839",
        "label": "Label",
        "copyright": "Copyright",
        "genre": "Electronic",
        "composer": "Composer",
        "external_urls": _URL,
        "provider_id": "soundcloud",
        "item_type": "track",
    }


class _Provider(JSExtensionProvider):
    def __init__(self, response: dict):
        self.name = "ext:soundcloud"
        self._response = response

    def handle_url(self, url: str) -> dict:
        return self._response


def _resolve(response: dict):
    return asyncio.run(_call_metadata_get_url(_Provider(response), _URL))


def test_track_url_becomes_typed_track_metadata():
    collection_name, tracks, cover = _resolve(
        {"success": True, "type": "track", "track": _track()}
    )

    assert collection_name == "Track"
    assert cover == "https://img.test/track.jpg"
    assert len(tracks) == 1
    track = tracks[0]
    assert isinstance(track, TrackMetadata)
    assert (track.id, track.title, track.artists) == ("123456", "Track", "Artist")
    assert track.external_url == _URL
    assert track.extra_info["provider_id"] == "soundcloud"
    assert track.publisher == "Label"
    assert track.duration_ms == 123456


@pytest.mark.parametrize(
    ("kind", "track_album", "expected_album", "expected_number", "expected_total"),
    [("album", "", "Collection", 2, 2), ("playlist", "Release", "Release", 0, 0)],
)
def test_collection_url_preserves_collection_semantics(
    kind, track_album, expected_album, expected_number, expected_total
):
    raw_tracks = [
        dict(_track("first", "First"), album_name=track_album),
        dict(_track("second", "Second"), album_name=track_album),
    ]
    collection_name, tracks, cover = _resolve(
        {
            "success": True,
            "type": kind,
            kind: {
                "id": "collection-1",
                "name": "Collection",
                "artists": "Collection Artist",
                "images": "https://img.test/collection.jpg",
                "tracks": raw_tracks,
            },
        }
    )

    assert collection_name == "Collection"
    assert cover == "https://img.test/collection.jpg"
    assert [track.id for track in tracks] == ["first", "second"]
    assert tracks[1].album == expected_album
    assert tracks[1].track_number == expected_number
    assert tracks[1].total_tracks == expected_total


def test_artist_url_uses_top_tracks_not_albums():
    artist = {
        "id": "artist-1",
        "name": "Artist",
        "images": "https://img.test/artist.jpg",
        "top_tracks": [_track()],
        "albums": [{"id": "must-not-be-a-track"}],
    }

    collection_name, tracks, cover = _resolve(
        {"success": True, "type": "artist", "artist": artist}
    )

    assert collection_name == "Artist"
    assert cover == "https://img.test/artist.jpg"
    assert [track.id for track in tracks] == ["123456"]
    assert tracks[0].track_number == 0


def test_extension_url_error_keeps_not_found_semantics():
    with pytest.raises(MornyeError) as caught:
        _resolve({"success": False, "error": "Invalid SoundCloud URL"})

    assert caught.value.kind is ErrorKind.TRACK_NOT_FOUND
    assert "Invalid SoundCloud URL" in str(caught.value)


# YouTube Music's handleUrl answers a video link it has not cached yet with
# this stand-in and fetches the song in the background.
_PLACEHOLDER = {
    "id": "gx7GyiDZQms",
    "title": "Loading...",
    "artist": "",
    "album": "",
    "duration": 0,
    "thumbnail": None,
    "source": "youtube",
}


class _PlaceholderProvider(_Provider):
    def __init__(self, response: dict, full: dict | None):
        super().__init__(response)
        self.name = "ext:ytmusic-spotiflac"
        self._full = full
        self.asked: list[str] = []

    def get_track(self, track_id: str) -> dict:
        self.asked.append(track_id)
        return self._full or {}


def test_a_placeholder_track_is_completed_through_get_track():
    full = _track("gx7GyiDZQms", "Get Lucky")
    provider = _PlaceholderProvider(
        {"type": "track", "track": dict(_PLACEHOLDER)}, full
    )
    name, tracks, cover = asyncio.run(_call_metadata_get_url(provider, _URL))

    assert provider.asked == ["gx7GyiDZQms"]
    assert name == "Get Lucky"
    assert tracks[0].title == "Get Lucky"
    assert tracks[0].artists == "Artist"
    assert tracks[0].duration_ms == 123456
    assert cover == "https://img.test/track.jpg"


def test_the_placeholder_stays_when_get_track_brings_nothing():
    provider = _PlaceholderProvider(
        {"type": "track", "track": dict(_PLACEHOLDER)}, None
    )
    name, tracks, _ = asyncio.run(_call_metadata_get_url(provider, _URL))

    assert name == "Loading..."
    assert tracks[0].id == "gx7GyiDZQms"


def test_a_complete_track_is_not_asked_for_again():
    provider = _PlaceholderProvider(
        {"type": "track", "track": _track()}, _track("other", "Other")
    )
    name, _, _ = asyncio.run(_call_metadata_get_url(provider, _URL))

    assert provider.asked == []
    assert name == "Track"


@pytest.mark.parametrize(
    ("title", "artists", "expected"),
    [
        ("Enzo Dong - Higuain", "Enzo Dong", "Higuain"),
        ("Enzo Dong – Higuain (Official Video)", "Enzo Dong", "Higuain"),
        (
            "Sfera Ebbasta, Shiva - Mohammed (Video Ufficiale)",
            "Sfera Ebbasta, Shiva",
            "Mohammed",
        ),
        ("Higuain [Official Music Video]", "Enzo Dong", "Higuain"),
        # The part before the dash is not (only) the artist: kept.
        ("Interlude - Part 2", "Enzo Dong", "Interlude - Part 2"),
        ("Enzo Dong & Guest - Song", "Enzo Dong", "Enzo Dong & Guest - Song"),
        ("Get Lucky (Radio Edit)", "Daft Punk", "Get Lucky (Radio Edit)"),
    ],
)
def test_a_youtube_video_title_loses_its_artist_and_upload_labels(
    title, artists, expected
):
    from mornye.extensions.provider import tidy_youtube_track

    item = {
        "id": "v",
        "name": title,
        "artists": artists,
        "provider_id": "ytmusic-spotiflac",
    }
    assert tidy_youtube_track(item)["name"] == expected


def test_other_extensions_keep_their_titles():
    from mornye.extensions.provider import tidy_youtube_track

    item = {
        "id": "1",
        "name": "Artist - Song",
        "artists": "Artist",
        "provider_id": "tidal",
    }
    assert tidy_youtube_track(item) is item


def test_a_youtube_link_resolves_to_the_song_title():
    full = {
        **_track("b271M6BFzro", "Enzo Dong - Higuain"),
        "artists": "Enzo Dong",
        "album_name": "",
        "provider_id": "ytmusic-spotiflac",
    }
    provider = _PlaceholderProvider(
        {"type": "track", "track": dict(_PLACEHOLDER)}, full
    )
    name, tracks, _ = asyncio.run(_call_metadata_get_url(provider, _URL))
    assert name == "Higuain"
    assert tracks[0].title == "Higuain"
    assert tracks[0].artists == "Enzo Dong"
    # No album: the video is a single named after itself.
    assert tracks[0].album == "Higuain"


def test_a_youtube_song_keeps_the_album_it_has():
    from mornye.extensions.provider import tidy_youtube_track

    item = {
        "id": "v",
        "name": "Get Lucky",
        "artists": "Daft Punk",
        "album_name": "Random Access Memories",
        "provider_id": "ytmusic-spotiflac",
    }
    assert tidy_youtube_track(item) is item


@pytest.mark.parametrize("album", ["", "Unknown", None])
def test_a_youtube_song_without_an_album_is_its_own_single(album):
    from mornye.extensions.provider import tidy_youtube_track

    item = {
        "id": "v",
        "name": "Get Lucky",
        "artists": "Daft Punk",
        "album_name": album,
        "provider_id": "ytmusic-spotiflac",
    }
    assert tidy_youtube_track(item)["album_name"] == "Get Lucky"
