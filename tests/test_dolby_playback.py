"""Dolby files in the player: found by their content, kept with their Atmos
where the window's engine decodes Dolby, and sent off libmpv for it."""

from __future__ import annotations

import asyncio
import shutil
import struct
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from mornye.core import playback
from mornye.core.dolby_file import dolby_codec, is_atmos_codec_file


def _box(kind: bytes, body: bytes = b"") -> bytes:
    return struct.pack(">I4s", 8 + len(body), kind) + body


def _mp4(entry: bytes, *, moov_last: bool = False) -> bytes:
    stsd = _box(b"stsd", b"\0" * 8 + _box(entry, b"\0" * 28))
    moov = _box(
        b"moov",
        _box(b"trak", _box(b"mdia", _box(b"minf", _box(b"stbl", stsd)))),
    )
    ftyp = _box(b"ftyp", b"M4A \0\0\0\0")
    # Media data that spells a Dolby entry: the walk must step over it.
    mdat = _box(b"mdat", b"ec-3" * 1000)
    return ftyp + (mdat + moov if moov_last else moov + mdat)


@pytest.mark.parametrize(
    ("entry", "codec"),
    [(b"ec-3", "eac3"), (b"ac-4", "ac4"), (b"ac-3", "ac3"), (b"mp4a", "")],
)
@pytest.mark.parametrize("moov_last", [False, True])
def test_mp4_codec_read_from_sample_entry(tmp_path, entry, codec, moov_last):
    path = tmp_path / "song.m4a"
    path.write_bytes(_mp4(entry, moov_last=moov_last))
    assert dolby_codec(path) == codec


def test_codec_name_in_media_data_is_not_a_match(tmp_path):
    path = tmp_path / "aac.m4a"
    path.write_bytes(_mp4(b"mp4a"))
    assert not is_atmos_codec_file(path)


@pytest.mark.parametrize(
    ("name", "data", "codec"),
    [
        ("a.ec3", b"", "eac3"),
        ("a.EAC3", b"", "eac3"),
        ("a.ac4", b"", "ac4"),
        ("a.mka", b"\x1a\x45\xdf\xa3....A_EAC3....", "eac3"),
        ("a.mka", b"\x1a\x45\xdf\xa3....A_AC4....", "ac4"),
        ("a.mka", b"\x1a\x45\xdf\xa3....A_FLAC...", ""),
        ("a.flac", b"fLaC", ""),
    ],
)
def test_codec_by_suffix_and_matroska_id(tmp_path, name, data, codec):
    path = tmp_path / name
    path.write_bytes(data)
    assert dolby_codec(path) == codec


def test_missing_or_truncated_file_is_not_dolby(tmp_path):
    assert dolby_codec(tmp_path / "gone.m4a") == ""
    bad = tmp_path / "bad.m4a"
    bad.write_bytes(struct.pack(">I4s", 999, b"moov"))
    assert dolby_codec(bad) == ""


# ── What the window's engine gets ────────────────────────────────────────────


def test_mp4_eac3_original_only_where_the_engine_has_dolby(tmp_path):
    path = tmp_path / "atmos.m4a"
    path.write_bytes(_mp4(b"ec-3"))
    assert playback.needs_lossless_copy(path, dolby=True) is False
    assert playback.needs_lossless_copy(path, dolby=False) is True


def test_mp4_ac4_and_aac_are_served_as_they_are(tmp_path):
    for entry in (b"ac-4", b"mp4a"):
        path = tmp_path / f"{entry.decode()}.mp4"
        path.write_bytes(_mp4(entry))
        assert playback.needs_lossless_copy(path, dolby=False) is False


def test_raw_eac3_is_rewrapped_only_for_a_dolby_engine(tmp_path):
    path = tmp_path / "a.ec3"
    assert playback._copy_kind(path, True) == "m4a"
    assert playback._copy_kind(path, False) == "flac"
    assert playback._copy_kind(tmp_path / "a.ac4", True) == "flac"


def test_flac_copy_of_lossy_source_is_16_bit_with_short_frames(tmp_path):
    cmd = playback._flac_copy_command(
        tmp_path / "a.ec3", tmp_path / "o.flac", 16, False, 48000
    )
    assert cmd[cmd.index("-sample_fmt") + 1] == "s16"
    assert cmd[cmd.index("-frame_size") + 1] == "4096"
    assert cmd.index("-sample_fmt") < cmd.index("-f")


def test_flac_copy_of_lossless_source_keeps_its_depth(tmp_path):
    cmd = playback._flac_copy_command(
        tmp_path / "a.ape", tmp_path / "o.flac", 24, True, 96000
    )
    assert "s16" not in cmd
    assert cmd[cmd.index("-frame_size") + 1] == "4096"


needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="no ffmpeg")


@needs_ffmpeg
def test_raw_eac3_plays_from_an_m4a_with_its_audio_copied(tmp_path, monkeypatch):
    cache = tmp_path / "cache"
    cache.mkdir()
    monkeypatch.setattr(playback, "_cache_dir", lambda: cache)
    src = tmp_path / "song.ec3"
    subprocess.run(
        ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=d=1", "-ac", "6",
         "-c:a", "eac3", "-f", "eac3", str(src)],
        check=True,
    )  # fmt: skip
    served, mode = asyncio.run(playback.playable_file_async(src, dolby=True))
    assert (mode, served.suffix) == ("m4a-copy", ".m4a")
    assert dolby_codec(served) == "eac3"

    served, mode = asyncio.run(playback.playable_file_async(src, dolby=False))
    assert (mode, served.suffix) == ("flac-copy", ".flac")


# ── Which engine plays it ────────────────────────────────────────────────────


def _options(**kw):
    base = {"engine": "auto", "exclusive": False, "audio_device": "auto", "spdif": []}
    return SimpleNamespace(**{**base, **kw})


@pytest.fixture
def atmos(tmp_path, monkeypatch) -> Path:
    monkeypatch.setattr(playback, "system_engine_has_dolby", lambda: True)
    path = tmp_path / "atmos.m4a"
    path.write_bytes(_mp4(b"ec-3"))
    return path


def test_atmos_song_leaves_libmpv_on_auto(atmos):
    assert playback.plays_on_system_engine(atmos, _options())


@pytest.mark.parametrize(
    "options",
    [
        {"engine": "native"},
        {"exclusive": True},
        {"audio_device": "coreaudio/BuiltIn"},
        {"spdif": ["ac3", "eac3"]},
    ],
)
def test_atmos_song_stays_on_libmpv_when_it_does_what_the_window_cannot(atmos, options):
    assert not playback.plays_on_system_engine(atmos, _options(**options))


def test_ac4_leaves_libmpv_even_with_eac3_bitstream(tmp_path, monkeypatch):
    monkeypatch.setattr(playback, "system_engine_has_dolby", lambda: True)
    path = tmp_path / "amazon.mp4"
    path.write_bytes(_mp4(b"ac-4"))
    assert playback.plays_on_system_engine(path, _options(spdif=["eac3"]))


def test_plain_songs_and_other_systems_stay_on_libmpv(atmos, tmp_path, monkeypatch):
    ac3 = tmp_path / "dd.m4a"
    ac3.write_bytes(_mp4(b"ac-3"))
    assert not playback.plays_on_system_engine(ac3, _options())
    monkeypatch.setattr(playback, "system_engine_has_dolby", lambda: False)
    assert not playback.plays_on_system_engine(atmos, _options())


def test_prepare_playback_sends_atmos_to_the_window_engine(atmos, monkeypatch):
    from mornye.app import MornyeAPI

    api = MornyeAPI()
    monkeypatch.setattr(api, "_is_approved_path", lambda p: True)
    monkeypatch.setattr("mornye.core.native_player.load_options", lambda: _options())
    res = api.prepare_playback(str(atmos), True, True, True)
    assert res["status"] == "ok"
    assert (res["engine"], res["mode"]) == ("browser", "original")
    assert res["url"]

    # A cast receiver (no system_dolby) is sent the file as stored.
    res = api.prepare_playback(str(atmos), True, True)
    assert (res["engine"], res["url"]) == ("native", "")


def test_libmpv_does_not_queue_an_atmos_song(atmos, monkeypatch):
    from mornye.app import MornyeAPI

    api = MornyeAPI()
    monkeypatch.setattr(api, "_is_approved_path", lambda p: True)
    monkeypatch.setattr(
        "mornye.api_mixins.native_player.load_options", lambda: _options()
    )
    assert api._native_next(str(atmos)) is None
    assert api._native_next("/music/a.flac") == "/music/a.flac"


@pytest.mark.parametrize(
    ("codec", "label"),
    [("ac-3", "AC-3"), ("ac3", "AC-3"), ("ec-3", "E-AC-3"), ("ac-4", "AC-4")],
)
def test_dolby_codecs_are_lossy_by_either_spelling(codec, label):
    # mutagen spells them "ac-3" / "ec-3" / "ac-4". A Dolby Digital 5.1 copy
    # read as lossless showed "M4A · 16-bit · 48 kHz", like a CD rip.
    from mornye.core.audio_analysis import is_lossy, lossy_codec_label
    from mornye.core.playback import quality_tier

    info = {"format": "M4A", "codec_name": codec, "bit_depth": 16, "sample_rate": 48000}
    assert is_lossy(info)
    assert lossy_codec_label(info) == label
    # Plain AC-3 cannot carry Atmos: no badge.
    assert (quality_tier(info, ".m4a") == "atmos") is (
        codec != "ac-3" and codec != "ac3"
    )
