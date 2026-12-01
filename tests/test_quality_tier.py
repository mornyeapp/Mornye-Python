"""The Now Playing badge: Hi-Res Lossless, Lossless, or the plain format."""

from __future__ import annotations

import pytest

from mornye.core.playback import quality_tier


@pytest.mark.parametrize(
    ("info", "suffix", "tier"),
    [
        ({"bit_depth": 24, "sample_rate": 96000}, ".flac", "hires"),
        ({"bit_depth": 24, "sample_rate": 192000}, ".wav", "hires"),
        ({"bit_depth": 24, "sample_rate": 48000}, ".flac", "lossless"),
        ({"bit_depth": 16, "sample_rate": 44100}, ".flac", "lossless"),
        ({"bit_depth": 16, "sample_rate": 96000}, ".flac", "lossless"),
        (
            {"bit_depth": 24, "sample_rate": 96000, "codec_name": "alac"},
            ".m4a",
            "hires",
        ),
        (
            {"bit_depth": 16, "sample_rate": 44100, "codec_name": "alac"},
            ".m4a",
            "lossless",
        ),
        (
            {"bitrate": 256000, "sample_rate": 44100, "codec_name": "mp4a.40.2"},
            ".m4a",
            "",
        ),
        ({"bitrate": 320000, "sample_rate": 44100}, ".mp3", ""),
        ({"sample_rate": 2822400}, ".dsf", "hires"),
        ({"sample_rate": 48000, "codec_name": "ec-3"}, ".m4a", "atmos"),
        ({"sample_rate": 48000, "codec_name": "truehd"}, ".mka", "atmos"),
        ({"sample_rate": 48000}, ".ec3", "atmos"),
        ({"sample_rate": 48000, "codec_name": "ac3"}, ".ac3", ""),
    ],
)
def test_quality_tier(info: dict, suffix: str, tier: str) -> None:
    assert quality_tier(info, suffix) == tier
