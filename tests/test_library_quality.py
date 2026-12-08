"""The Player's Quality column: what is inside a file and how good it is.

Read from the stream info mutagen already parses with the tags, so the
library scan costs no extra read per file.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from mutagen.flac import FLAC

from mornye.core.library_scan import quality_fields, read_track_row


def _info(**fields) -> SimpleNamespace:
    return SimpleNamespace(**fields)


def test_an_m4a_names_its_codec_alac_or_aac() -> None:
    alac = quality_fields(
        _info(codec="alac", bits_per_sample=24, sample_rate=96000, bitrate=2_900_000),
        ".m4a",
    )
    assert alac == {
        "codec": "ALAC",
        "lossless": True,
        "bit_depth": 24,
        "sample_rate": 96000,
        "bitrate": 2900,
    }
    aac = quality_fields(
        _info(
            codec="mp4a.40.2", bits_per_sample=16, sample_rate=44100, bitrate=256_000
        ),
        ".m4a",
    )
    # mutagen's 16 bits for AAC is the decoder's output: not shown.
    assert aac == {
        "codec": "AAC",
        "lossless": False,
        "bit_depth": 0,
        "sample_rate": 44100,
        "bitrate": 256,
    }


def test_other_containers_are_named_by_their_extension() -> None:
    assert (
        quality_fields(_info(sample_rate=48000, bitrate=320_000), ".mp3")["codec"]
        == "MP3"
    )
    flac = quality_fields(_info(bits_per_sample=24, sample_rate=192000), "flac")
    assert (flac["codec"], flac["lossless"], flac["bit_depth"]) == ("FLAC", True, 24)


def test_an_unreadable_stream_still_gets_the_fields() -> None:
    assert quality_fields(None, ".opus") == {
        "codec": "OPUS",
        "lossless": False,
        "bit_depth": 0,
        "sample_rate": 0,
        "bitrate": 0,
    }


def test_a_scanned_row_carries_its_quality(tmp_path: Path) -> None:
    path = tmp_path / "song.flac"
    rate, channels, bits, total = 96000, 2, 24, 96000 * 3
    packed = (rate << 44) | ((channels - 1) << 41) | ((bits - 1) << 36) | total
    info = (4096).to_bytes(2, "big") * 2 + b"\0" * 6 + packed.to_bytes(8, "big")
    path.write_bytes(b"fLaC" + bytes([0x80, 0, 0, 34]) + info + b"\0" * 16)
    audio = FLAC(path)
    audio.add_tags()
    audio["title"] = "Song"
    audio.save()

    row = read_track_row(path)

    assert (row["title"], row["format"], row["duration_s"]) == ("Song", "FLAC", 3.0)
    assert (row["codec"], row["lossless"]) == ("FLAC", True)
    assert (row["bit_depth"], row["sample_rate"]) == (24, 96000)


def test_a_scanned_row_carries_the_link_it_was_downloaded_from(
    tmp_path: Path,
) -> None:
    # A playlist song is matched to its file by this link when the
    # playlist lists it without an ISRC (api_mixins/player_playlists.py).
    path = tmp_path / "song.flac"
    info = (
        (4096).to_bytes(2, "big") * 2
        + b"\0" * 6
        + ((44100 << 44) | (1 << 41) | (15 << 36)).to_bytes(8, "big")
    )
    path.write_bytes(b"fLaC" + bytes([0x80, 0, 0, 34]) + info + b"\0" * 16)
    audio = FLAC(path)
    audio.add_tags()
    audio["url"] = "https://open.spotify.com/track/6cj01yz96YqEgsMX15H6FN"
    audio.save()

    assert read_track_row(path)["source_url"] == (
        "https://open.spotify.com/track/6cj01yz96YqEgsMX15H6FN"
    )
    audio["url"] = "not a link"
    audio.save()
    assert read_track_row(path)["source_url"] == ""
