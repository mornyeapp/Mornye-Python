"""CUE sheets play directly: one file plus its .cue shows and plays as its
tracks (core/cue_play.py)."""

from __future__ import annotations

import asyncio
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from mornye.app import MornyeAPI
from mornye.core import cue_play

needs_ffmpeg = pytest.mark.skipif(
    not (shutil.which("ffmpeg") and shutil.which("ffprobe")), reason="ffmpeg"
)

SHEET = """PERFORMER "The Band"
TITLE "One Take"
REM DATE 1999
REM GENRE Jazz
FILE "{name}" WAVE
  TRACK 01 AUDIO
    TITLE "Opening"
    INDEX 01 00:00:00
  TRACK 02 AUDIO
    TITLE "Middle"
    PERFORMER "Guest"
    INDEX 01 00:02:00
  TRACK 03 AUDIO
    TITLE "Closing"
    INDEX 01 00:04:30
"""


def _album(folder: Path, seconds: int = 6, cue: bool = True) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    audio = folder / "album.flac"
    if shutil.which("ffmpeg"):
        subprocess.run(
            [
                "ffmpeg",
                "-loglevel",
                "error",
                "-y",
                "-f",
                "lavfi",
                "-i",
                f"sine=frequency=440:duration={seconds}",
                "-c:a",
                "flac",
                str(audio),
            ],
            check=True,
        )
    else:
        audio.write_bytes(b"fLaC not really")
    if cue:
        (folder / "album.cue").write_text(
            SHEET.format(name="album.wav"), encoding="utf-8"
        )
    return audio


@pytest.fixture(autouse=True)
def _cache(tmp_path, monkeypatch):
    from mornye.core import playback

    cache = tmp_path / "cache"
    cache.mkdir()
    monkeypatch.setattr(playback, "_cache_dir", lambda: cache)
    return cache


def _duration(path: Path) -> float:
    out = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "default=nw=1:nk=1",
            str(path),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    return float(out.stdout)


def test_track_paths_round_trip(tmp_path):
    path = cue_play.cue_track_path(tmp_path / "a.cue", 3)
    assert path.endswith("a.cue#track-03")
    assert cue_play.parse_cue_track_path(path) == (tmp_path / "a.cue", 3)
    assert cue_play.parse_cue_track_path(str(tmp_path / "a.flac")) is None


def test_a_sheet_turns_its_file_into_tracks(tmp_path):
    audio = _album(tmp_path / "Album")
    row = {"path": str(audio), "title": "album", "duration_s": 6.0, "format": "FLAC"}
    out = cue_play.with_cue_tracks(row, audio)
    tracks = out["cue_tracks"]
    assert [t["title"] for t in tracks] == ["Opening", "Middle", "Closing"]
    assert [t["artist"] for t in tracks] == ["The Band", "Guest", "The Band"]
    assert {t["album"] for t in tracks} == {"One Take"}
    assert [t["duration_s"] for t in tracks] == [2.0, 2.4, 1.6]
    assert tracks[1]["cue_start"] == 2.0 and tracks[2]["track_total"] == 3
    assert out["cue_sig"].startswith("album.cue:")
    assert cue_play.source_of(tracks[0]["path"]) == audio.resolve()
    assert [r["path"] for r in cue_play.expand_rows([out])] == [
        t["path"] for t in tracks
    ]


def test_a_sheet_for_another_file_or_a_single_track_is_ignored(tmp_path):
    audio = _album(tmp_path / "Album", cue=False)
    other = audio.with_name("other.flac")
    other.write_bytes(b"x")
    (audio.parent / "other.cue").write_text(SHEET.format(name="other.flac"))
    assert "cue_tracks" not in cue_play.with_cue_tracks({"path": str(audio)}, audio)
    (audio.parent / "other.cue").unlink()
    one = 'FILE "album.flac" WAVE\n  TRACK 01 AUDIO\n    INDEX 01 00:00:00\n'
    (audio.parent / "album.cue").write_text(one)
    assert "cue_tracks" not in cue_play.with_cue_tracks({"path": str(audio)}, audio)


@needs_ffmpeg
def test_a_track_plays_from_its_own_stretch_of_the_file(tmp_path):
    audio = _album(tmp_path / "Album")
    path = cue_play.cue_track_path(audio.parent / "album.cue", 2)
    segment = asyncio.run(cue_play.segment_file_async(path))
    assert segment.suffix == ".flac" and segment.name.startswith("cue-")
    assert abs(_duration(segment) - 2.4) < 0.02
    again = asyncio.run(cue_play.segment_file_async(path))
    assert again == segment


class _Recorder:
    def __init__(self) -> None:
        self.events: list[tuple[str, dict]] = []

    def __call__(self, name: str, payload: dict) -> None:
        self.events.append((name, payload))

    def paths(self, *names: str) -> list[str]:
        return [
            r["path"] for n, p in self.events if n in names for r in p.get("items", [])
        ]

    def removed(self) -> list[str]:
        return [
            x
            for n, p in self.events
            if n == "app_library_scan_delta"
            for x in p.get("removed", [])
        ]


def _scan(api: MornyeAPI, root: Path) -> _Recorder:
    rec = _Recorder()
    api._push = rec
    api._library_scan_id += 1
    api._scan_music_library_thread(api._library_scan_id, [str(root)])
    return rec


def test_the_library_shows_the_tracks_and_follows_a_new_sheet(tmp_path):
    root = tmp_path / "Music"
    audio = _album(root / "Album", cue=False)
    api = MornyeAPI()
    first = _scan(api, root)
    assert first.paths("app_library_scan_chunk") == [str(audio)]

    (audio.parent / "album.cue").write_text(SHEET.format(name="album.flac"))
    second = _scan(api, root)
    tracks = [cue_play.cue_track_path(audio.parent / "album.cue", n) for n in (1, 2, 3)]
    assert second.paths("app_library_scan_delta") == tracks
    assert str(audio) in second.removed()

    third = _scan(api, root)
    assert third.paths("app_library_scan_chunk") == tracks
    assert third.paths("app_library_scan_delta") == []

    (audio.parent / "album.cue").unlink()
    fourth = _scan(api, root)
    assert fourth.paths("app_library_scan_delta") == [str(audio)]
    assert set(tracks) <= set(fourth.removed())


@needs_ffmpeg
def test_prepare_playback_and_the_native_queue_use_the_segment(tmp_path, monkeypatch):
    audio = _album(tmp_path / "Album")
    api = MornyeAPI()
    monkeypatch.setattr(api, "_is_approved_path", lambda p: True)
    path = cue_play.cue_track_path(audio.parent / "album.cue", 3)
    res = api.prepare_playback(path, local_url=False, native=True)
    assert res["status"] == "ok", res
    assert Path(res["path"]).name.startswith("cue-")
    assert res["title"] == "Closing" and res["album"] == "One Take"
    segment = api._native_next(path)
    assert segment == res["path"]
    assert api._native_alias({"type": "advanced", "path": segment})["path"] == path
    assert os.path.isfile(segment)
