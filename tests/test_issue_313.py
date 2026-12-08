"""Issue #313: disabling album subfolders must keep album tracks at the root."""

from __future__ import annotations

import asyncio

from mornye.application.download_engine import LegacyDownloadWorker
from mornye.application.output_service import OutputService
from mornye.core.config import OutputConfig
from mornye.core.models import TrackMetadata
from mornye.downloader import DownloadOptions


def _track() -> TrackMetadata:
    return TrackMetadata(
        id="track",
        title="Song",
        artists="Artist",
        album="Album",
        album_artist="Artist",
    )


def test_output_service_does_not_create_an_album_folder_when_disabled(tmp_path):
    service = OutputService(OutputConfig(directory=tmp_path, album_subfolders=False))

    path = service.path_for(_track(), collection_name="Album", is_album=True)

    assert path.parent == tmp_path.resolve()


def test_legacy_album_download_does_not_create_a_collection_folder_when_disabled(
    tmp_path,
):
    worker = LegacyDownloadWorker.__new__(LegacyDownloadWorker)
    worker._opts = DownloadOptions(output_dir=str(tmp_path), use_album_subfolders=False)
    worker._is_album = True
    worker._is_playlist = False
    worker._collection_name = "Album"

    output_dir = asyncio.run(worker._resolve_output_dir_async())

    assert output_dir == str(tmp_path)
