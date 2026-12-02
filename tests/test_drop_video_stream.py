"""A download that came as a music video keeps its sound only.

YouTube Music falls back to format 18 — the 360p clip with its AAC — when
no audio-only format can be had, and Mornye saved the whole video as the
song's .m4a.
"""

from __future__ import annotations

import asyncio
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from mornye.extensions.provider import _drop_video_async

pytestmark = pytest.mark.skipif(
    not (shutil.which("ffmpeg") and shutil.which("ffprobe")),
    reason="needs ffmpeg and ffprobe",
)


def _ffmpeg(*args: str) -> None:
    subprocess.run(["ffmpeg", "-y", "-v", "error", *args], check=True)


def _streams(path: Path) -> list[str]:
    out = subprocess.run(
        [
            "ffprobe",
            "-v",
            "quiet",
            "-show_entries",
            "stream=codec_type",
            "-of",
            "json",
            str(path),
        ],
        capture_output=True,
        check=True,
    ).stdout
    return [s["codec_type"] for s in json.loads(out)["streams"]]


def test_a_music_video_becomes_its_audio(tmp_path) -> None:
    clip = tmp_path / "Higuain - Enzo Dong.mp4"
    _ffmpeg(
        "-f",
        "lavfi",
        "-i",
        "testsrc=size=320x180:rate=10:duration=2",
        "-f",
        "lavfi",
        "-i",
        "sine=frequency=440:duration=2",
        "-c:v",
        "libx264",
        "-c:a",
        "aac",
        "-shortest",
        str(clip),
    )
    assert _streams(clip) == ["video", "audio"]

    result = Path(asyncio.run(_drop_video_async(str(clip))))

    assert result == clip.with_suffix(".m4a")
    assert _streams(result) == ["audio"]
    assert not clip.exists(), "the video file is replaced, not left beside"


def test_a_video_saved_as_m4a_is_cleaned_in_place(tmp_path) -> None:
    clip = tmp_path / "song.m4a"
    _ffmpeg(
        "-f",
        "lavfi",
        "-i",
        "testsrc=size=320x180:rate=10:duration=2",
        "-f",
        "lavfi",
        "-i",
        "sine=frequency=440:duration=2",
        "-c:v",
        "libx264",
        "-c:a",
        "aac",
        "-shortest",
        "-f",
        "mp4",
        str(clip),
    )
    result = asyncio.run(_drop_video_async(str(clip)))
    assert result == str(clip)
    assert _streams(clip) == ["audio"]


def test_audio_only_files_are_left_alone(tmp_path) -> None:
    song = tmp_path / "song.m4a"
    _ffmpeg(
        "-f", "lavfi", "-i", "sine=frequency=440:duration=2", "-c:a", "aac", str(song)
    )
    before = song.stat().st_mtime_ns
    assert asyncio.run(_drop_video_async(str(song))) == str(song)
    assert song.stat().st_mtime_ns == before
