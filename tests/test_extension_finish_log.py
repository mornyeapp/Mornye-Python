"""The "Download finished" line must report the size of the file that was made.

A DASH/fMP4 extension hands back segments, not a file: nothing exists at
``output_path`` until ``_finalize_segments_async`` has merged them. The line
used to be written before that step, so every segmented download was reported
as "0 B" (and without a throughput figure) although the merged file was fine.
"""

from __future__ import annotations

import asyncio
import logging

import pytest

from mornye.core.models import TrackMetadata
from mornye.extensions.provider import (
    JSExtensionProvider,
    _timing_note,
    _TransferProgress,
)

_MERGED = b"fLaC" + b"\x00" * (3 * 1024 * 1024)


@pytest.fixture
def provider(tmp_path, monkeypatch):
    instance = JSExtensionProvider.__new__(JSExtensionProvider)
    instance.name = "ext:segmented"
    instance._stop_requested = lambda: False

    async def match_options(metadata):
        return {}

    def available(**kwargs):
        return {"available": True, "track_id": "t1"}

    def download(method, *args, **kwargs):
        # A segmenting extension reports no ready file, only its segments.
        assert method == "download"
        return {"success": True, "segments": ["unused"]}

    instance._provider_match_options = match_options
    instance.check_availability = available
    instance._call = download

    async def stub_poll(*args, **kwargs):
        return None

    instance._poll_file_progress_async = stub_poll

    async def merge(dl_result, output_path):
        # What the real merge does: the final file appears only now.
        output_path.write_bytes(_MERGED)
        return str(output_path)

    instance._finalize_segments_async = merge

    async def stop_here(*args, **kwargs):
        return False, "stop after the log line under test"

    monkeypatch.setattr(
        "mornye.core.download_validation.validate_downloaded_track_async",
        stop_here,
    )
    return instance


def _finish_lines(caplog) -> list[str]:
    return [
        record.getMessage()
        for record in caplog.records
        if record.getMessage().startswith("[ext:segmented] Download finished")
    ]


def test_a_segmented_download_reports_the_merged_file_size(provider, tmp_path, caplog):
    metadata = TrackMetadata(
        id="x",
        title="Tone",
        artists="Test",
        album="Fixtures",
        album_artist="Test",
        duration_ms=1000,
    )
    with caplog.at_level(logging.INFO, logger="mornye.extensions.provider"):
        asyncio.run(provider.download_track_async(metadata, str(tmp_path / "out")))

    lines = _finish_lines(caplog)
    assert len(lines) == 1, lines
    assert "0 B" not in lines[0], lines[0]
    assert "3.0 MB" in lines[0], lines[0]


def test_an_unmergeable_download_is_not_reported_as_finished(
    provider, tmp_path, caplog
):
    async def nothing_usable(dl_result, output_path):
        return None

    provider._finalize_segments_async = nothing_usable
    metadata = TrackMetadata(
        id="x",
        title="Tone",
        artists="Test",
        album="Fixtures",
        album_artist="Test",
        duration_ms=1000,
    )
    with caplog.at_level(logging.INFO, logger="mornye.extensions.provider"):
        result = asyncio.run(
            provider.download_track_async(metadata, str(tmp_path / "out"))
        )

    assert not result.success
    assert _finish_lines(caplog) == []


# ---------------------------------------------------------------------------
# Preparing the stream vs moving its bytes
# ---------------------------------------------------------------------------

_MB = 1024 * 1024


def test_the_transfer_speed_leaves_out_the_wait_for_the_stream():
    # 30 MB: 10 s asking the service for the stream, then 3 s of transfer.
    note = _timing_note(30 * _MB, 13.0, 100.0, 110.0, 113.0)

    assert note == " (preparing 10.0s, transfer 3.0s at 10.0 MB/s)"


@pytest.mark.parametrize("first_byte_at", [None, 99.0, 113.0, 120.0])
def test_without_a_usable_first_byte_the_whole_call_is_used(first_byte_at):
    assert _timing_note(26 * _MB, 13.0, 100.0, first_byte_at, 113.0) == (" (2.0 MB/s)")


def test_no_bytes_or_no_time_gives_no_figure():
    assert _timing_note(0, 13.0, 100.0, 110.0, 113.0) == ""
    assert _timing_note(_MB, 0.0, 100.0, None, 100.0) == ""


def test_the_first_byte_is_the_first_nonzero_count():
    transfer = _TransferProgress()
    transfer.saw_bytes(0)
    transfer.saw_bytes(None)
    assert transfer.first_byte_at is None

    transfer.note(4096, 0, from_bridge=True)
    first = transfer.first_byte_at
    assert first is not None

    transfer.note(8192, 0, from_bridge=True)
    assert transfer.first_byte_at == first


class _Clock:
    """time, with a monotonic() that moves 1 s per reading.

    The real clock cannot be used: on Windows it ticks every ~15 ms, and a
    stub download that takes no time reads as "0.0s" with no split.
    """

    def __init__(self) -> None:
        self.now = 1000.0

    def monotonic(self) -> float:
        self.now += 1.0
        return self.now

    def __getattr__(self, name):
        import time

        return getattr(time, name)


def test_the_finish_line_splits_preparing_from_transfer(
    provider, tmp_path, caplog, monkeypatch
):
    monkeypatch.setattr("mornye.extensions.provider.time", _Clock())
    provider._progress_cb = None  # nobody listening: still timed

    def download(method, *args, progress_cb=None, **kwargs):
        progress_cb(0.0, 0, 0)  # the opening event carries no bytes
        progress_cb(0.5, 1024, 2048)
        return {"success": True, "segments": ["unused"]}

    provider._call = download
    metadata = TrackMetadata(
        id="x",
        title="Tone",
        artists="Test",
        album="Fixtures",
        album_artist="Test",
        duration_ms=1000,
    )
    with caplog.at_level(logging.INFO, logger="mornye.extensions.provider"):
        asyncio.run(provider.download_track_async(metadata, str(tmp_path / "out")))

    lines = _finish_lines(caplog)
    assert len(lines) == 1, lines
    assert "(preparing " in lines[0] and ", transfer " in lines[0], lines[0]
