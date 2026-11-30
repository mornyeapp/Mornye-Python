"""A strict Hi-Res request skips a track the catalogue lists at 16-bit.

Qobuz and TIDAL put the track's quality in the metadata checkAvailability()
already returns. With quality fallback off, an explicit 16-bit listing stops
the provider before download() is called; a missing or ambiguous listing
leaves the download (and the check on the file) as before.
"""

from __future__ import annotations

import asyncio

import pytest

from mornye.application.download_engine import _definitive_failure, _is_tier_miss
from mornye.core.catalog_quality import metadata_hires, service_of
from mornye.core.models import TrackMetadata
from mornye.extensions.provider import JSExtensionProvider


@pytest.mark.parametrize(
    ("name", "service"),
    [
        ("ext:qobuz-web", "qobuz"),
        ("ext:tidal-web", "tidal"),
        ("qobuz", "qobuz"),
        ("ext:amazon-web", "amazon"),
    ],
)
def test_service_of(name, service):
    assert service_of(name) == service


@pytest.mark.parametrize(
    ("track", "expected"),
    [
        ({"maximum_bit_depth": 24, "maximum_sampling_rate": 96}, True),
        ({"maximum_bit_depth": 16, "maximum_sampling_rate": 44.1}, False),
        ({"maximum_bit_depth": "16"}, False),
        ({"hires_streamable": True}, True),
        # A false flag alone is not a 16-bit listing.
        ({"hires": False, "hires_streamable": False}, None),
        ({}, None),
    ],
)
def test_qobuz_listing(track, expected):
    assert metadata_hires("qobuz", track) is expected


@pytest.mark.parametrize(
    ("track", "expected"),
    [
        ({"audioQuality": "HI_RES_LOSSLESS"}, True),
        (
            {
                "audioQuality": "LOSSLESS",
                "mediaMetadata": {"tags": ["LOSSLESS", "HIRES_LOSSLESS"]},
            },
            True,
        ),
        ({"audioQuality": "LOSSLESS", "mediaMetadata": {"tags": ["LOSSLESS"]}}, False),
        ({"audioQuality": "HIGH"}, False),
        # MQA: the listing no longer says what the stream is.
        ({"audioQuality": "HI_RES"}, None),
        ({"audioQuality": "LOSSLESS", "mediaMetadata": {"tags": ["MQA"]}}, None),
        ({}, None),
    ],
)
def test_tidal_listing(track, expected):
    assert metadata_hires("tidal", track) is expected


def test_other_services_and_bad_input_say_nothing():
    assert metadata_hires("amazon", {"maximum_bit_depth": 16}) is None
    assert metadata_hires("qobuz", None) is None


def _metadata() -> TrackMetadata:
    return TrackMetadata(
        id="x",
        title="Tone",
        artists="Test",
        album="Fixtures",
        album_artist="Test",
        duration_ms=1000,
    )


def _provider(name: str, raw_track: dict | None) -> JSExtensionProvider:
    instance = JSExtensionProvider.__new__(JSExtensionProvider)
    instance.name = name
    instance._stop_requested = lambda: False
    instance.downloaded = False

    async def match_options(metadata):
        return {}

    def available(**kwargs):
        answer = {"available": True, "track_id": "t1"}
        if raw_track is not None:
            answer["prepared_context"] = {"raw_track": raw_track}
        return answer

    def download(*args, **kwargs):
        instance.downloaded = True
        return {"success": False, "error_message": "stub", "error_type": "api_error"}

    async def stub_poll(*args, **kwargs):
        return None

    instance._provider_match_options = match_options
    instance.check_availability = available
    instance._call = download
    instance._poll_file_progress_async = stub_poll
    return instance


def _run(provider, tmp_path, **kwargs):
    return asyncio.run(
        provider.download_track_async(_metadata(), str(tmp_path / "out"), **kwargs)
    )


@pytest.fixture(autouse=True)
def _no_declared_options(monkeypatch):
    monkeypatch.setattr(
        JSExtensionProvider, "quality_options", property(lambda self: [])
    )


@pytest.mark.parametrize(
    ("name", "raw_track"),
    [
        ("ext:qobuz-web", {"maximum_bit_depth": 16, "maximum_sampling_rate": 44.1}),
        ("ext:tidal-web", {"audioQuality": "LOSSLESS"}),
    ],
)
@pytest.mark.parametrize("tier", ["HI_RES_LOSSLESS", "HI_RES"])
def test_strict_hires_skips_a_16bit_listing_before_download(
    tmp_path, name, raw_track, tier
):
    provider = _provider(name, raw_track)

    result = _run(provider, tmp_path, quality=tier, allow_fallback=False)

    assert not result.success
    assert provider.downloaded is False
    assert "nothing downloaded" in result.error
    # The same answer as a file deleted after the download: not retried,
    # and an expected step of a tier pass rather than a provider failure.
    assert _definitive_failure(result.error)
    assert result.error.startswith("Quality below requested")


@pytest.mark.parametrize(
    ("raw_track", "kwargs"),
    [
        # Fallback on: a 16-bit file is acceptable.
        ({"maximum_bit_depth": 16}, {"quality": "HI_RES_LOSSLESS"}),
        # CD requested.
        ({"maximum_bit_depth": 16}, {"quality": "LOSSLESS", "allow_fallback": False}),
        # Hi-Res listed.
        (
            {"maximum_bit_depth": 24},
            {"quality": "HI_RES_LOSSLESS", "allow_fallback": False},
        ),
        # No listing to go by: the file decides.
        (None, {"quality": "HI_RES_LOSSLESS", "allow_fallback": False}),
        ({}, {"quality": "HI_RES_LOSSLESS", "allow_fallback": False}),
        # A per-service quality is the user's choice, never strict.
        (
            {"maximum_bit_depth": 16},
            {
                "quality": "HI_RES_LOSSLESS",
                "allow_fallback": False,
                "extension_quality": "6",
            },
        ),
    ],
)
def test_otherwise_the_download_goes_ahead(tmp_path, raw_track, kwargs):
    provider = _provider("ext:qobuz-web", raw_track)

    _run(provider, tmp_path, **kwargs)

    assert provider.downloaded is True


def test_a_tier_pass_treats_the_skip_as_a_tier_miss():
    class Opts:
        quality_tier_pass = True

    assert _is_tier_miss(
        Opts(),
        "Quality below requested: catalogue lists 16-bit, wanted HI_RES_LOSSLESS "
        "(nothing downloaded)",
    )
