"""A file the Hi-Res pass turns down is kept for the Lossless pass.

Quality fallback asks every service for Hi-Res before any for Lossless. A
16-bit file served in the Hi-Res pass was deleted, and the Lossless pass then
downloaded the same song again from the first service — twice the transfer
for every track no service has in Hi-Res.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from mornye.application import download_engine as DE
from mornye.core.models import DownloadResult, TrackMetadata


class FakeProvider:
    handles_metadata_injection = True

    def __init__(self, name: str, folder: Path) -> None:
        self.name = name
        self.folder = folder
        self.calls = 0

    def set_progress_callback(self, callback) -> None:
        pass

    async def download_track_async(self, metadata, output_dir, **kwargs):
        self.calls += 1
        # No colon in the name: on Windows "a:b" writes the stream "b" of
        # the file "a" (NTFS alternate data streams), not a file "a:b".
        safe = self.name.replace(":", "-")
        path = Path(output_dir) / f"{metadata.title} - {safe}.flac"
        path.write_bytes(b"audio from " + self.name.encode())
        return DownloadResult.ok(self.name, str(path), "flac")


@pytest.fixture
def engine(monkeypatch):
    DE._HELD.clear()

    async def same_recording(metadata, requested, result, provider_name):
        return result

    async def no_outcome(*args, **kwargs):
        return None

    monkeypatch.setattr(DE, "_reject_wrong_recording_async", same_recording)
    monkeypatch.setattr(DE, "_record_provider_outcome", no_outcome)
    monkeypatch.setattr(
        DE, "_delivered_tier", lambda path: ("LOSSLESS", "16-bit/44.1 kHz stereo")
    )
    yield DE
    DE._HELD.clear()


def _track() -> TrackMetadata:
    return TrackMetadata(
        id="spotify-track-1",
        title="Song",
        artists=["Artist"],
        album="Album",
        album_artist="Artist",
    )


def _opts(folder: Path, quality: str, strict: bool) -> DE.DownloadOptions:
    opts = DE.DownloadOptions(output_dir=str(folder), quality=quality)
    opts.allow_fallback = not strict
    opts.quality_tier_pass = strict
    return opts


def _pass(folder, providers, quality, strict):
    return asyncio.run(
        DE._download_one_pass_async(
            _track(), str(folder), providers, _opts(folder, quality, strict)
        )
    )


def _held_files(folder: Path) -> list[Path]:
    return sorted(folder.glob(f"{DE._HELD_PREFIX}*"))


def test_the_lossless_pass_uses_the_file_the_hi_res_pass_turned_down(engine, tmp_path):
    amazon = FakeProvider("ext:amazon", tmp_path)
    tidal = FakeProvider("ext:tidal-web", tmp_path)

    first = _pass(tmp_path, [amazon], "HI_RES_LOSSLESS", strict=True)

    assert not first.success
    assert "Quality below requested" in (first.error or "")
    assert not (tmp_path / "Song - ext-amazon.flac").exists()
    assert len(_held_files(tmp_path)) == 1

    second = _pass(tmp_path, [tidal], "LOSSLESS", strict=False)

    assert second.success
    assert second.provider == "ext:amazon"
    assert tidal.calls == 0
    assert amazon.calls == 1
    kept = tmp_path / "Song - ext-amazon.flac"
    assert kept.read_bytes() == b"audio from ext:amazon"
    assert _held_files(tmp_path) == []


def test_a_strict_pass_above_the_held_tier_does_not_take_it(engine, tmp_path):
    amazon = FakeProvider("ext:amazon", tmp_path)
    qobuz = FakeProvider("ext:qobuz-web", tmp_path)

    _pass(tmp_path, [amazon], "HI_RES_LOSSLESS", strict=True)
    _pass(tmp_path, [qobuz], "HI_RES_LOSSLESS", strict=True)

    # Qobuz was asked for Hi-Res (and also had only 16-bit): one file is held,
    # the first one, and nothing was handed back as a Hi-Res download.
    assert qobuz.calls == 1
    assert len(_held_files(tmp_path)) == 1


def test_a_track_downloaded_another_way_leaves_nothing_held(
    engine, tmp_path, monkeypatch
):
    amazon = FakeProvider("ext:amazon", tmp_path)
    qobuz = FakeProvider("ext:qobuz-web", tmp_path)

    _pass(tmp_path, [amazon], "HI_RES_LOSSLESS", strict=True)
    monkeypatch.setattr(
        DE, "_delivered_tier", lambda path: ("HI_RES", "24-bit/96 kHz stereo")
    )
    result = _pass(tmp_path, [qobuz], "HI_RES_LOSSLESS", strict=True)

    assert result.success
    assert result.provider == "ext:qobuz-web"
    assert _held_files(tmp_path) == []
    assert DE._HELD == {}


def test_with_fallback_really_off_the_file_is_not_kept(engine, tmp_path):
    amazon = FakeProvider("ext:amazon", tmp_path)
    opts = DE.DownloadOptions(output_dir=str(tmp_path), quality="HI_RES_LOSSLESS")
    opts.allow_fallback = False
    opts.quality_tier_pass = False

    result = asyncio.run(
        DE._download_one_pass_async(_track(), str(tmp_path), [amazon], opts)
    )

    assert not result.success
    assert _held_files(tmp_path) == []
    assert list(tmp_path.iterdir()) == []
