"""The Subsonic ``stream`` transcode (core/stream_transcode.py): when it
converts, and what a player gets while and after the copy is written."""

from __future__ import annotations

import hashlib
import shutil
import subprocess
import threading
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from mornye import webapp
from mornye.core import player_library
from mornye.core import stream_transcode as st
from mornye.core import subsonic as sub

PASSWORD = "sesame"

# ── the decision ─────────────────────────────────────────────────────────


def test_raw_and_no_request_send_the_file():
    assert st.plan("flac", 900, "raw", 128) is None
    assert st.plan("flac", 900, None, None) is None
    assert st.plan("flac", 900, "", 0) is None


def test_a_lossy_song_within_the_limit_is_not_converted_again():
    assert st.plan("mp3", 192, "aac", 256) is None
    assert st.plan("m4a", 256, "opus", None) is None
    assert st.plan("opus", 128, "mp3", 128) is None


def test_a_lossy_song_over_the_limit_is_converted():
    plan = st.plan("mp3", 320, "aac", 128)
    assert plan is not None
    assert (plan.codec.name, plan.kbps) == ("aac", 128)


def test_a_lossless_song_goes_to_the_codec_asked_for():
    plan = st.plan("flac", 900, "opus", None)
    assert plan is not None
    assert (plan.codec.name, plan.kbps) == ("opus", 160)


def test_a_limit_alone_converts_to_mp3_at_the_limit():
    plan = st.plan("flac", 900, None, 192)
    assert plan is not None
    assert (plan.codec.name, plan.kbps) == ("mp3", 192)


def test_a_lossless_song_under_a_high_limit_goes_as_it_is():
    assert st.plan("flac", 900, None, 1411) is None


def test_the_rate_stays_within_the_codec():
    assert st.plan("flac", 900, "opus", 320).kbps == 160
    assert st.plan("flac", 900, "mp3", 8).kbps == st.MIN_KBPS


def test_an_unknown_rate_is_over_any_limit_for_lossless_only():
    assert st.plan("flac", 0, None, 320) is not None
    assert st.plan("mp3", 0, None, 128) is None


def test_ogg_and_m4a_name_opus_and_aac():
    assert st.plan("flac", 900, "ogg", None).codec.name == "opus"
    assert st.plan("flac", 900, "m4a", None).codec.name == "aac"


def test_time_offset_starts_there():
    plan = st.plan("flac", 900, "mp3", 128, 61.5)
    assert plan.offset == 61.5
    args = st.ffmpeg_args(Path("song.flac"), plan, "pipe:1")
    assert args[args.index("-ss") + 1] == "61.500"
    assert args.index("-ss") < args.index("-i")
    assert st.plan("flac", 900, "mp3", 128, float("nan")).offset == 0


def test_the_estimate_is_over_the_constant_rate():
    plan = st.plan("flac", 900, "mp3", 128)
    assert st.estimated_size(200, plan) > 200 * 128 * 125
    assert st.estimated_size(0, plan) == 0


# ── reading a copy still being written ───────────────────────────────────


def _job(tmp_path: Path, data: bytes, *, ok: bool = True) -> st.Job:
    plan = st.plan("flac", 900, "mp3", 128)
    dest = tmp_path / "copy.mp3"
    dest.write_bytes(data)
    job = st.Job(tmp_path / "song.flac", plan, dest)
    job.ok = ok
    job.finished.set()
    return job


def test_a_short_copy_is_padded_to_the_announced_length(tmp_path):
    job = _job(tmp_path, b"abc")
    assert b"".join(st.read_growing(job, 1, 5)) == b"bc\0\0\0"


def test_a_long_copy_is_cut_to_the_announced_length(tmp_path):
    job = _job(tmp_path, b"abcdef")
    assert b"".join(st.read_growing(job, 0, 2)) == b"abc"


def test_a_read_waits_for_bytes_still_to_come(tmp_path):
    plan = st.plan("flac", 900, "mp3", 128)
    dest = tmp_path / "copy.mp3"
    dest.write_bytes(b"ab")
    job = st.Job(tmp_path / "song.flac", plan, dest)

    def finish() -> None:
        with dest.open("ab") as handle:
            handle.write(b"cd")
        job.ok = True
        job.finished.set()

    threading.Timer(0.2, finish).start()
    assert b"".join(st.read_growing(job, 0, None)) == b"abcd"


def test_a_failed_copy_is_not_padded(tmp_path):
    job = _job(tmp_path, b"ab", ok=False)
    assert b"".join(st.read_growing(job, 0, 9)) == b"ab"


# ── through the Subsonic API, with a real ffmpeg ─────────────────────────

needs_ffmpeg = pytest.mark.skipif(
    shutil.which("ffmpeg") is None, reason="ffmpeg is not installed"
)


def _auth(**params) -> dict:
    salt = "c19b2d"
    token = hashlib.md5((PASSWORD + salt).encode()).hexdigest()  # noqa: S324
    return {"u": "me", "t": token, "s": salt, "c": "test", "v": "1.16.1", **params}


def _mkdir(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    return path


@pytest.fixture()
def song(tmp_path: Path, monkeypatch) -> str:
    monkeypatch.setattr(st, "_cache_dir", lambda: _mkdir(tmp_path / "cache"))
    path = tmp_path / "Music" / "tone.flac"
    path.parent.mkdir()
    subprocess.run(
        [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=6:sample_rate=44100",
            "-ac",
            "2",
            str(path),
        ],
        check=True,
    )
    row = {
        "path": str(path),
        "title": "Tone",
        "artist": "Mornye",
        "album": "Tests",
        "album_artist": "",
        "track": 1,
        "disc": 1,
        "year": "2026",
        "genre": "Test",
        "duration_s": 6.0,
        "format": "FLAC",
    }
    player_library.store([(str(path), 1, path.stat().st_size, row)])
    return next(iter(sub.index().songs))


@pytest.fixture()
def client(monkeypatch) -> TestClient:
    monkeypatch.setenv(sub.PASSWORD_ENV, PASSWORD)
    monkeypatch.setenv(sub.USER_ENV, "me")
    return TestClient(webapp.create_app(token=None))


@needs_ffmpeg
def test_stream_converts_and_then_serves_the_cached_copy(client, song):
    params = _auth(id=song, format="mp3", maxBitRate="128")
    first = client.get("/rest/stream", params=params)
    assert first.status_code == 200
    assert first.headers["content-type"] == "audio/mpeg"
    assert first.content.startswith(b"ID3")
    for job in list(st._jobs.values()):
        job.finished.wait(30)
    again = client.get("/rest/stream", params=params, headers={"Range": "bytes=10-19"})
    assert again.status_code == 206
    assert len(again.content) == 10
    whole = client.get("/rest/stream", params=params)
    assert int(whole.headers["content-length"]) == len(whole.content)
    assert whole.content[10:20] == again.content


@needs_ffmpeg
def test_raw_still_sends_the_flac(client, song):
    response = client.get("/rest/stream", params=_auth(id=song, format="raw"))
    assert response.content[:4] == b"fLaC"


@needs_ffmpeg
def test_time_offset_streams_from_there(client, song):
    whole = client.get("/rest/stream", params=_auth(id=song, format="opus"))
    later = client.get(
        "/rest/stream", params=_auth(id=song, format="opus", timeOffset="4")
    )
    assert later.status_code == 200
    assert later.headers["accept-ranges"] == "none"
    assert later.content[:4] == b"OggS"
    assert 0 < len(later.content) < len(whole.content)


def test_the_extension_is_announced(client):
    response = client.get(
        "/rest/getOpenSubsonicExtensions", params={"f": "json"}
    ).json()["subsonic-response"]
    names = {e["name"] for e in response["openSubsonicExtensions"]}
    assert "transcodeOffset" in names
