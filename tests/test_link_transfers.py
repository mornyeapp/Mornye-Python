"""Phone-to-server Link transfer validation and safe library writes."""

from __future__ import annotations

from types import SimpleNamespace

from mornye.core.connect.link_transfers import LinkTransfers
from mornye.core.tagger import EmbeddedTags


def test_received_transfer_is_tagged_and_saved_in_account_folder(tmp_path, monkeypatch):
    received = tmp_path / "received"
    received.mkdir()
    source = received / ("ab" * 16 + ".flac")
    source.write_bytes(b"audio")
    api = SimpleNamespace(
        download_dir=str(tmp_path / "account"),
        load_settings=lambda: {
            "use_artist_subfolders": False,
            "use_album_subfolders": False,
            "create_playlist_subfolders": False,
        },
    )
    transfers = LinkTransfers(
        send=lambda *_args: None,
        connected=lambda: ["phone"],
        received_dir=lambda: received,
        owner=lambda: "alice",
        api_for=lambda _owner: api,
        catalog=lambda: None,
        scan=lambda: None,
    )

    async def retag(*_args, **_kwargs):
        return None

    monkeypatch.setattr(
        "mornye.core.tagger.read_embedded_tags", lambda _path: EmbeddedTags()
    )
    monkeypatch.setattr("mornye.core.local_processor.retag_keeping_async", retag)
    song = {
        "fileId": "ab" * 16,
        "suffix": "flac",
        "title": "Alpha",
        "artist": "Ann",
        "album": "Album",
        "albumArtist": "Ann",
        "size": 5,
        "coverUrl": "",
        "genre": "",
        "isrc": "",
        "explicit": False,
    }

    assert transfers._save_song("phone", source, song) == "saved"
    target = tmp_path / "account" / "Alpha - Ann.flac"
    assert target.read_bytes() == b"audio"
    assert not source.exists()
