"""A strict Hi-Res request skips a track the catalogue lists at 16-bit.

Qobuz and TIDAL put the track's quality in the metadata checkAvailability()
already returns. With quality fallback off, an explicit 16-bit listing stops
the provider before download() is called; a missing or ambiguous listing
leaves the download (and the check on the file) as before.
"""

from __future__ import annotations

import asyncio

import pytest

from mornye.application import download_engine as DE
from mornye.application.download_engine import _definitive_failure, _is_tier_miss
from mornye.core.catalog_quality import availability_hires, metadata_hires, service_of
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


def _provider(
    name: str, raw_track: dict | None, quality: dict | None = None
) -> JSExtensionProvider:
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
        if quality is not None:
            answer["quality"] = quality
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


# ---------------------------------------------------------------------------
# The extension's own ``quality`` object (what the track list's check shows)
# ---------------------------------------------------------------------------


def _avail(raw_track=None, quality=None) -> dict:
    answer: dict = {"available": True, "track_id": "t1"}
    if raw_track is not None:
        answer["prepared_context"] = {"raw_track": raw_track}
    if quality is not None:
        answer["quality"] = quality
    return answer


@pytest.mark.parametrize(
    ("service", "quality", "expected"),
    [
        ("qobuz", {"max_bit_depth": 16, "max_sampling_rate": 44.1}, False),
        ("qobuz", {"max_bit_depth": 24, "max_sampling_rate": 96}, True),
        ("qobuz", {"quality_label": "16bit/44.1kHz", "hires": False}, False),
        ("qobuz", {"hires": None}, None),
        ("tidal", {"hires": False, "max_quality": "LOSSLESS"}, False),
        ("tidal", {"quality_label": "16bit/44.1kHz"}, False),
        ("tidal", {"hires": True, "max_quality": "HI_RES_LOSSLESS"}, True),
        # MQA is no refusal, whatever the flag says.
        ("tidal", {"hires": False, "max_quality": "MQA"}, None),
        ("tidal", {"quality_label": "MQA"}, None),
        # A label and a flag that disagree say nothing.
        ("tidal", {"hires": False, "quality_label": "24bit"}, None),
        ("tidal", {"hires": None, "max_quality": "UNKNOWN"}, None),
        # Services that report no Hi-Res listing are never refused.
        ("amazon", {"max_bit_depth": 16}, None),
    ],
)
def test_quality_object_without_a_raw_listing(service, quality, expected):
    assert availability_hires(service, _avail(quality=quality))[0] is expected
    # An empty raw track is no listing either.
    assert availability_hires(service, _avail({}, quality))[0] is expected


def test_a_raw_listing_outweighs_the_quality_object():
    # tidal-web reports hires False for a LOSSLESS listing tagged MQA; the
    # host reads that raw listing as ambiguous and keeps doing so.
    raw = {"audioQuality": "LOSSLESS", "mediaMetadata": {"tags": ["MQA"]}}
    assert availability_hires("tidal", _avail(raw, {"hires": False}))[0] is None
    raw = {"maximum_bit_depth": 24}
    assert availability_hires("qobuz", _avail(raw, {"max_bit_depth": 16}))[0] is True


@pytest.mark.parametrize(
    ("name", "quality", "listing"),
    [
        ("ext:qobuz-web", {"max_bit_depth": 16, "max_sampling_rate": 44.1}, "16-bit"),
        ("ext:tidal-web", {"hires": False, "max_quality": "LOSSLESS"}, "LOSSLESS"),
    ],
)
def test_strict_hires_skips_on_the_quality_object(tmp_path, name, quality, listing):
    provider = _provider(name, None, quality)

    result = _run(provider, tmp_path, quality="HI_RES_LOSSLESS", allow_fallback=False)

    assert provider.downloaded is False
    assert result.error.startswith("Quality below requested")
    assert f"catalogue lists {listing}," in result.error


@pytest.mark.parametrize(
    "quality",
    [{"hires": None}, {"max_quality": "MQA", "hires": True}, {"max_bit_depth": 24}],
)
def test_an_unknown_or_hires_quality_object_downloads(tmp_path, quality):
    provider = _provider("ext:tidal-web", None, quality)

    _run(provider, tmp_path, quality="HI_RES_LOSSLESS", allow_fallback=False)

    assert provider.downloaded is True


@pytest.mark.parametrize(
    ("name", "answer", "asked_again"),
    [
        # qobuz-web and tidal-web turn a strict Hi-Res request down themselves.
        (
            "ext:qobuz-web",
            {
                "reason": "No hi-res on Qobuz (max 16-bit)",
                "quality": {"max_bit_depth": 16, "hires": False},
            },
            True,
        ),
        (
            "ext:tidal-web",
            {
                "reason": "No hi-res on TIDAL",
                "quality": {"max_quality": "HI_RES", "hires": False},
            },
            True,
        ),
        ("ext:tidal-web", {"reason": "No verified TIDAL track match found"}, False),
        ("ext:tidal-web", {"reason": "x", "quality": {"hires": None}}, False),
    ],
)
def test_a_service_without_hires_is_asked_again_for_lossless(
    tmp_path, monkeypatch, name, answer, asked_again
):
    """Its "no hi-res" was kept as "the track is not there" (#326)."""
    monkeypatch.setattr(DE, "_NOT_THERE", {})
    provider = _provider(name, None)
    provider.check_availability = lambda **kwargs: {"available": False, **answer}

    result = _run(provider, tmp_path, quality="HI_RES_LOSSLESS", allow_fallback=False)

    assert not result.success and provider.downloaded is False
    assert answer["reason"] in result.error
    assert result.error.startswith("Quality below requested") is asked_again
    hires = DE.DownloadOptions(output_dir=str(tmp_path), quality="HI_RES_LOSSLESS")
    lossless = DE.DownloadOptions(output_dir=str(tmp_path), quality="LOSSLESS")
    DE._remember_answers(
        "song", hires, {name: DE.ProviderFailure(name, result.error or "")}
    )
    assert (name not in DE._carried_not_there("song", lossless)) is asked_again
