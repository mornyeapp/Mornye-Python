"""The Now Playing badge: Hi-Res Lossless, Lossless, or the plain format."""

from __future__ import annotations

import pytest

from mornye.core.playback import quality_tier


@pytest.mark.parametrize(
    ("info", "suffix", "tier"),
    [
        ({"bit_depth": 24, "sample_rate": 96000}, ".flac", "hires"),
        ({"bit_depth": 24, "sample_rate": 192000}, ".wav", "hires"),
        ({"bit_depth": 24, "sample_rate": 44100}, ".flac", "hires"),
        ({"bit_depth": 24, "sample_rate": 48000}, ".flac", "hires"),
        ({"bit_depth": 16, "sample_rate": 44100}, ".flac", "lossless"),
        ({"bit_depth": 16, "sample_rate": 96000}, ".flac", "hires"),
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


# A lossy file is told by its codec and bitrate. mutagen gives an AAC stream
# the 16 bits it decodes to, and "M4A 16-bit / 44.1 kHz" read as CD quality.
@pytest.mark.parametrize(
    ("info", "suffix", "label"),
    [
        (
            {
                "codec_name": "mp4a.40.2",
                "sample_rate": 44100,
                "bit_depth": 16,
                "bitrate": 128000,
            },
            ".m4a",
            "AAC 128 kbps",
        ),
        ({"sample_rate": 44100, "bitrate": 320000}, ".mp3", "MP3 320 kbps"),
        (
            {"codec_name": "opus", "sample_rate": 48000, "bitrate": 160000},
            ".opus",
            "OPUS 160 kbps",
        ),
        (
            {"codec_name": "alac", "sample_rate": 44100, "bit_depth": 16},
            ".m4a",
            "M4A 16-bit / 44.1 kHz",
        ),
        ({"sample_rate": 96000, "bit_depth": 24}, ".flac", "FLAC 24-bit / 96 kHz"),
    ],
)
def test_quality_label(info: dict, suffix: str, label: str) -> None:
    from mornye.core.playback import quality_label

    assert quality_label(info, "direct", suffix) == label


def test_a_lossy_file_has_no_bit_depth(tmp_path) -> None:
    import shutil
    import subprocess

    from mornye.core.audio_analysis import probe_audio

    if not shutil.which("ffmpeg"):
        pytest.skip("needs ffmpeg")
    song = tmp_path / "song.m4a"
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=1",
            "-c:a",
            "aac",
            "-b:a",
            "128k",
            str(song),
        ],
        check=True,
    )
    info = probe_audio(song)
    assert info["bit_depth"] == 0
    assert info["sample_rate"] == 44100
