"""A playlist track already on disk is found even when the listing spells it
differently from the file's tags (no ISRC, another album, guests in the
title, a remaster suffix, lost accents)."""

from __future__ import annotations

import pytest

from mornye.core import playlist_sync, tagger
from mornye.core.models import TrackMetadata


def _library(monkeypatch, tmp_path, files: dict[str, dict[str, str]]):
    tags_by_name = {}
    for name, tags in files.items():
        path = tmp_path / name
        path.write_bytes(b"audio")
        tags_by_name[path.name] = tags
    monkeypatch.setattr(
        playlist_sync,
        "read_embedded_tags",
        lambda path, include_cover=False: tagger.EmbeddedTags(
            tags=tags_by_name[path.name]
        ),
    )
    return playlist_sync.index_audio_files(tmp_path, use_cache=False)


def _track(title: str, artists: str, album: str = "Some Single", **extra):
    return TrackMetadata(
        id="t", title=title, artists=artists, album=album, album_artist=artists, **extra
    )


@pytest.mark.parametrize(
    ("file_tags", "listed"),
    [
        # Another release of the same song.
        (
            {"TITLE": "Song", "ARTIST": "Artist", "ALBUM": "The Album"},
            _track("Song", "Artist", "Song - Single"),
        ),
        # Guest in the title on one side, in ARTIST on the other.
        (
            {"TITLE": "Song", "ARTIST": "Lead, Guest", "ALBUM": "Album"},
            _track("Song (feat. Guest)", "Lead"),
        ),
        (
            {"TITLE": "Song [ft. Guest]", "ARTIST": "Lead", "ALBUM": "Album"},
            _track("Song", "Lead & Guest", artist_names=["Lead", "Guest"]),
        ),
        # Remaster suffix and lost accents.
        (
            {"TITLE": "Halo - 2011 Remaster", "ARTIST": "Beyoncé", "ALBUM": "A"},
            _track("Halo (Remastered 2011)", "Beyonce"),
        ),
    ],
)
def test_playlist_track_is_found_across_spellings(
    monkeypatch, tmp_path, file_tags, listed
):
    index = _library(monkeypatch, tmp_path, {"song.flac": file_tags})
    assert playlist_sync.find_existing_track(index, listed, "missing") == (
        tmp_path / "song.flac"
    )


def test_a_different_version_is_not_the_same_song(monkeypatch, tmp_path):
    index = _library(
        monkeypatch,
        tmp_path,
        {"song.flac": {"TITLE": "Song", "ARTIST": "Artist", "ALBUM": "Album"}},
    )
    for title in ("Song (Live)", "Song - Remix", "Song (Acoustic)"):
        assert (
            playlist_sync.find_existing_track(index, _track(title, "Artist"), "missing")
            is None
        )
    assert (
        playlist_sync.find_existing_track(index, _track("Song", "Other"), "missing")
        is None
    )


def test_an_album_download_still_wants_its_own_edition(monkeypatch, tmp_path):
    index = _library(
        monkeypatch,
        tmp_path,
        {"song.flac": {"TITLE": "Song", "ARTIST": "Artist", "ALBUM": "Standard"}},
    )
    deluxe = _track("Song", "Artist", "Deluxe")
    assert (
        playlist_sync.find_existing_track(index, deluxe, "missing", same_album=True)
        is None
    )


def test_playlist_import_links_the_library_file_across_spellings():
    from mornye.api_mixins.player_playlists import _LibraryIndex

    local = {
        "path": "/m/halo.flac",
        "title": "Halo - 2011 Remaster",
        "artist": "Beyoncé, Guest",
        "album": "Album",
        "duration_s": 261,
        "isrc": "",
    }
    index = _LibraryIndex([local])
    remote = {
        "title": "Halo (feat. Guest)",
        "artist": "Beyonce",
        "duration_s": 262,
        "isrc": "",
        "source_url": "https://open.spotify.com/track/x",
    }
    assert index.match(remote)["path"] == "/m/halo.flac"
    assert index.match({**remote, "title": "Halo (Live)"}) is None


def test_a_song_the_provider_lacks_is_only_a_warning():
    from types import SimpleNamespace

    from mornye.app import _only_not_found

    def report(*reasons):
        return SimpleNamespace(failed=[SimpleNamespace(reason=r) for r in reasons])

    assert _only_not_found(report("Track not found for: https://x/1"))
    assert _only_not_found(report("HTTP 404", "Not available in your region"))
    assert not _only_not_found(report("Track not found", "Connection reset"))
    assert not _only_not_found(report())
