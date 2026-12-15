"""A service that said "not there" at Hi-Res is not asked again at Lossless.

The log of a song only Apple Music carries: quality fallback asked every
service for Hi-Res, then every service again for Lossless, and each one
(with its chain of extensions) answered "Track not available" twice —
Qobuz repeating 18 s of searches.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from mornye.application import download_engine as DE
from mornye.core.models import DownloadResult, TrackMetadata


class Answering:
    handles_metadata_injection = True

    def __init__(self, name: str, error: str | None = None) -> None:
        self.name = name
        self.error = error
        self.calls = 0

    def set_progress_callback(self, callback) -> None:
        pass

    async def download_track_async(self, metadata, output_dir, **kwargs):
        self.calls += 1
        if self.error:
            return DownloadResult.fail(self.name, self.error)
        path = Path(output_dir) / f"{self.name.replace(':', '-')}.flac"
        path.write_bytes(b"audio")
        return DownloadResult.ok(self.name, str(path), "flac")


@pytest.fixture(autouse=True)
def engine(monkeypatch):
    DE._HELD.clear()
    DE._NOT_THERE.clear()

    async def same_recording(metadata, requested, result, provider_name):
        return result

    async def no_outcome(*args, **kwargs):
        return None

    monkeypatch.setattr(DE, "_reject_wrong_recording_async", same_recording)
    monkeypatch.setattr(DE, "_record_provider_outcome", no_outcome)
    monkeypatch.setattr(
        DE, "_delivered_tier", lambda path: ("LOSSLESS", "16-bit/44.1 kHz stereo")
    )
    yield
    DE._HELD.clear()
    DE._NOT_THERE.clear()


def _pass(folder: Path, providers, quality: str, strict: bool):
    opts = DE.DownloadOptions(output_dir=str(folder), quality=quality)
    opts.allow_fallback = not strict
    opts.quality_tier_pass = strict
    track = TrackMetadata(
        id="apple-156116981",
        title="Prelude",
        artists=["Dou Wei"],
        album="Sunny Days",
        album_artist="Dou Wei",
    )
    return asyncio.run(DE._download_one_pass_async(track, str(folder), providers, opts))


def test_the_lossless_pass_skips_what_the_hi_res_pass_did_not_find(tmp_path):
    qobuz = Answering("ext:qobuz-web", "Track not available: no match")
    apollo = Answering("ext:flacora-apollo", "Track not available on Qobuz, Tidal")
    apple = Answering("ext:apple-music")

    first = _pass(tmp_path, [qobuz, apollo], "HI_RES_LOSSLESS", strict=True)
    assert not first.success

    second = _pass(tmp_path, [qobuz, apollo, apple], "LOSSLESS", strict=False)
    assert second.success and second.provider == "ext:apple-music"
    assert (qobuz.calls, apollo.calls, apple.calls) == (1, 1, 1)


def test_when_every_service_already_answered_the_pass_ends_at_once(tmp_path):
    qobuz = Answering("ext:qobuz-web", "Track not available: no match")
    _pass(tmp_path, [qobuz], "HI_RES_LOSSLESS", strict=True)

    result = _pass(tmp_path, [qobuz], "LOSSLESS", strict=False)
    assert not result.success
    assert "ext:qobuz-web: Track not available" in (result.error or "")
    assert qobuz.calls == 1


def test_a_quality_miss_or_a_hiccup_is_not_carried(tmp_path):
    # Only a 16-bit file at Hi-Res: the very reason Lossless is tried.
    amazon = Answering("ext:amazon")
    # A 503 is never an answer.
    busy = Answering("ext:deezer", "HTTP 503")
    _pass(tmp_path, [busy, amazon], "HI_RES_LOSSLESS", strict=True)

    track = TrackMetadata(
        id="apple-156116981",
        title="Prelude",
        artists=["Dou Wei"],
        album="Sunny Days",
        album_artist="Dou Wei",
    )
    lossless = DE.DownloadOptions(output_dir=str(tmp_path), quality="LOSSLESS")
    key = DE._hold_key(track, str(tmp_path))
    assert DE._carried_not_there(key, lossless) == {}


def test_a_new_attempt_from_the_top_tier_asks_everyone_again(tmp_path):
    qobuz = Answering("ext:qobuz-web", "Track not available: no match")
    _pass(tmp_path, [qobuz], "HI_RES_LOSSLESS", strict=True)
    _pass(tmp_path, [qobuz], "HI_RES_LOSSLESS", strict=True)
    assert qobuz.calls == 2


def test_a_success_forgets_the_answers(tmp_path):
    qobuz = Answering("ext:qobuz-web", "Track not available: no match")
    apple = Answering("ext:apple-music")
    _pass(tmp_path, [qobuz, apple], "HI_RES_LOSSLESS", strict=False)
    assert DE._NOT_THERE == {}
