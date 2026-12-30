"""The tag editor changes only what was edited: every other native entry of
the file stays as it was, and Undo brings back all the values."""

from __future__ import annotations

import asyncio
import base64
import io
import json
import os
import shutil
import stat
import struct
import subprocess
from dataclasses import fields
from pathlib import Path
from typing import Any

import pytest
from mutagen.apev2 import APEBinaryValue
from mutagen.asf import ASF, ASFByteArrayAttribute
from mutagen.flac import FLAC, Picture
from mutagen.id3 import (
    APIC,
    COMM,
    ID3,
    POPM,
    PRIV,
    TALB,
    TCON,
    TDOR,
    TDRC,
    TIT2,
    TORY,
    TPE1,
    TSIZ,
    TXXX,
    TYER,
    WXXX,
)
from mutagen.mp4 import MP4, MP4Cover
from mutagen.wavpack import WavPack
from PIL import Image

from mornye.core import db, edit_history, tag_editor, tagger
from mornye.core.connect.link_library_jobs import TAG_FIELDS
from mornye.core.enrichment_model import EnrichedMetadata
from mornye.core.errors import MornyeError
from mornye.core.models import TrackMetadata
from mornye.core.musicbrainz import mb_result_to_tags
from mornye.core.replaygain import ReplayGainResult
from mornye.core.tagger import open_native_tags


@pytest.fixture(autouse=True)
def _data(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MORNYE_DATA_DIR", str(tmp_path / "data"))


def _jpeg(color: str) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (8, 8), color).save(out, format="JPEG")
    return out.getvalue()


FRONT, BACK = _jpeg("red"), _jpeg("blue")


def _picture(data: bytes, kind: int) -> Picture:
    pic = Picture()
    pic.data, pic.type, pic.mime = data, kind, "image/jpeg"
    return pic


def _empty_flac(path: Path) -> None:
    info = struct.pack(">HH", 4096, 4096) + b"\x00" * 6
    packed = (44100 << 44) | (1 << 41) | (15 << 36)
    info += packed.to_bytes(8, "big") + b"\x00" * 16
    path.write_bytes(b"fLaC" + bytes([0x80]) + len(info).to_bytes(3, "big") + info)


def _flac(path: Path) -> None:
    _empty_flac(path)
    audio = FLAC(str(path))
    audio["title"] = "Song"
    audio["ARTIST"] = ["Tyler, The Creator", "Other"]
    audio["ALBUM"] = "Old"
    audio["GENRE"] = ["Rock", "Pop"]
    audio["COMMENT"] = ["one", "two"]
    audio.add_picture(_picture(FRONT, 3))
    audio.add_picture(_picture(BACK, 4))
    audio.save()


def _mp3(path: Path, version: int = 4) -> None:
    path.write_bytes((b"\xff\xfb\x90\x00" + b"\x00" * 413) * 10)
    tags = ID3()
    tags.add(TIT2(encoding=1, text="Song"))
    tags.add(TPE1(encoding=1, text=["One", "Two"]))
    tags.add(TALB(encoding=1, text="Old"))
    tags.add(TCON(encoding=1, text=["Rock", "Pop"]))
    tags.add(TDRC(encoding=1, text="1999-03-02"))
    tags.add(COMM(encoding=1, lang="eng", desc="", text="a comment"))
    tags.add(POPM(email="a@b.c", rating=200, count=3))
    tags.add(PRIV(owner="x", data=b"y"))
    tags.add(TXXX(encoding=1, desc="Mood", text=["calm", "slow"]))
    tags.add(APIC(encoding=1, mime="image/jpeg", type=3, desc="Cover", data=FRONT))
    tags.add(APIC(encoding=1, mime="image/jpeg", type=4, desc="Back", data=BACK))
    if version == 3:
        tags.update_to_v23()
    tags.save(str(path), v2_version=version, v23_sep=None)


def _mp3_v23(path: Path) -> None:
    _mp3(path, 3)


def _m4a(path: Path) -> None:
    def atom(name: bytes, body: bytes) -> bytes:
        return struct.pack(">I", 8 + len(body)) + name + body

    ftyp = atom(b"ftyp", b"M4A \x00\x00\x00\x00M4A mp42isom")
    mvhd = atom(b"mvhd", b"\x00" * 12 + struct.pack(">II", 1000, 9000) + b"\x00" * 80)
    path.write_bytes(ftyp + atom(b"moov", mvhd) + atom(b"mdat", b"\x00" * 64))
    audio = MP4(str(path))
    audio.add_tags()
    audio["\xa9nam"] = ["Song"]
    audio["\xa9alb"] = ["Old"]
    audio["\xa9gen"] = ["Rock", "Pop"]
    audio["\xa9too"] = ["encoder"]
    audio["rtng"] = [1]
    audio["covr"] = [MP4Cover(FRONT), MP4Cover(BACK)]
    audio.save()


def _wma(path: Path) -> None:
    if not shutil.which("ffmpeg"):
        pytest.skip("needs ffmpeg")
    subprocess.run(
        ["ffmpeg", "-f", "lavfi", "-i", "sine=duration=0.2", "-loglevel", "error"]
        + [str(path)],
        check=True,
    )
    audio = ASF(str(path))
    audio.tags.clear()
    audio["Title"] = "Song"
    audio["WM/AlbumTitle"] = "Old"
    audio["WM/Genre"] = ["Rock", "Pop"]
    audio["WM/SharedUserRating"] = "99"
    audio["WM/Picture"] = [ASFByteArrayAttribute(b"\x04" + b"\x00" * 8 + b"x")]
    audio.save()


def _wavpack(path: Path) -> None:
    if not shutil.which("ffmpeg"):
        pytest.skip("needs ffmpeg")
    subprocess.run(
        ["ffmpeg", "-f", "lavfi", "-i", "sine=duration=0.2", "-loglevel", "error"]
        + ["-c:a", "wavpack", str(path)],
        check=True,
    )
    audio = WavPack(str(path))
    if audio.tags is None:
        audio.add_tags()
    audio.tags.clear()
    audio.tags["Title"] = "Song"
    audio.tags["Album"] = "Old"
    audio.tags["Genre"] = ["Rock", "Pop"]
    audio.tags["My Note"] = "keep"
    audio.tags["Cover Art (Back)"] = APEBinaryValue(b"b.jpg\x00" + BACK)
    audio.save()


def _wav(path: Path) -> None:
    import wave

    from mutagen.wave import WAVE

    with wave.open(str(path), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(8000)
        out.writeframes(b"\x00" * 800)
    audio = WAVE(str(path))
    audio.add_tags()
    audio.tags.add(TIT2(encoding=3, text="Song"))
    audio.tags.add(TALB(encoding=3, text="Old"))
    audio.tags.add(TCON(encoding=3, text=["Rock", "Pop"]))
    audio.tags.add(POPM(email="a@b.c", rating=1, count=1))
    audio.save()


def _opus_or_ogg(path: Path) -> None:
    if not shutil.which("ffmpeg"):
        pytest.skip("needs ffmpeg")
    subprocess.run(
        ["ffmpeg", "-f", "lavfi", "-i", "sine=duration=0.2", "-loglevel", "error"]
        + ["-c:a", "libopus", str(path)],
        check=True,
    )
    from mutagen.oggopus import OggOpus

    audio = OggOpus(str(path))
    audio.delete()
    audio["TITLE"] = "Song"
    audio["ALBUM"] = "Old"
    audio["GENRE"] = ["Rock", "Pop"]
    audio["RATING"] = "5"
    audio.save()


FILES = {
    "v24.mp3": _mp3,
    "v23.mp3": _mp3_v23,
    "song.flac": _flac,
    "song.m4a": _m4a,
    "song.opus": _opus_or_ogg,
    "song.wma": _wma,
    "song.wv": _wavpack,
    "song.wav": _wav,
}


def _native(path: Path) -> list[str]:
    """Every native entry and picture, comparable."""
    audio = open_native_tags(path)
    if isinstance(audio, ID3):
        return sorted(repr(f) for f in audio.values()) + [str(audio.version[1])]
    out = [repr((p.type, p.data)) for p in getattr(audio, "pictures", [])]
    if isinstance(audio.tags, ID3):
        return sorted(repr(f) for f in audio.tags.values())
    if path.suffix in (".m4a", ".wv"):
        entries: Any = audio.tags.items()
    else:
        entries = audio.tags
    for key, value in entries:
        key = key.lower() if path.suffix in (".flac", ".opus") else key
        out.append(repr((key, getattr(value, "value", value))))
    return sorted(out)


def _save(path: Path, edits: dict[str, str], **kwargs: Any) -> None:
    asyncio.run(tag_editor.save_file_tags_async(path, edits, **kwargs))


def _make(tmp_path: Path, name: str) -> Path:
    path = tmp_path / name
    FILES[name](path)
    return path


@pytest.mark.parametrize("name", FILES)
def test_one_edit_leaves_every_other_entry(tmp_path: Path, name: str):
    song = _make(tmp_path, name)
    before = _native(song)
    _save(song, {"ALBUM": "New"})
    after = _native(song)
    gone = [e for e in before if e not in after]
    came = [e for e in after if e not in before]
    assert len(gone) == len(came) == 1, (gone, came)
    assert "Old" in gone[0] and "New" in came[0]
    assert tag_editor.read_file_tags(song).tags["ALBUM"] == "New"


@pytest.mark.parametrize("name", FILES)
def test_a_field_is_removed_and_nothing_else(tmp_path: Path, name: str):
    song = _make(tmp_path, name)
    before = _native(song)
    _save(song, {"ALBUM": ""})
    after = _native(song)
    assert [e for e in after if e not in before] == []
    assert len([e for e in before if e not in after]) == 1
    assert "ALBUM" not in tag_editor.read_file_tags(song).tags


@pytest.mark.parametrize("name", FILES)
def test_undo_brings_back_both_genres(tmp_path: Path, name: str):
    song = _make(tmp_path, name)
    before = _native(song)
    snapshot = edit_history.capture(song)
    assert snapshot and snapshot["multi"]["GENRE"] == ["Rock", "Pop"]
    _save(song, {"GENRE": "Jazz"})
    edit_id = edit_history.record("", song, "Tag editor", snapshot)
    assert edit_id
    edit_history.undo("", edit_id)
    assert tag_editor.read_file_tags(song).multi == snapshot["multi"]
    # Text encodings aside, the file has what it had.
    assert len(_native(song)) == len(before)


def test_a_change_in_the_further_values_only_is_noticed(tmp_path: Path):
    song = _make(tmp_path, "song.flac")
    snapshot = edit_history.capture(song)
    audio = FLAC(str(song))
    audio["GENRE"] = "Rock"
    audio.save()
    edit_id = edit_history.record("", song, "Fix Local Files", snapshot)
    [edit] = edit_history.entries()
    assert edit["changes"] == [
        {"field": "Genre", "before": "Rock; Pop", "after": "Rock"}
    ]
    edit_history.undo("", edit_id)
    assert FLAC(str(song))["GENRE"] == ["Rock", "Pop"]
    assert FLAC(str(song))["ARTIST"] == ["Tyler, The Creator", "Other"]


def test_an_edit_kept_without_the_value_lists_still_undoes(tmp_path: Path):
    song = _make(tmp_path, "v24.mp3")
    snapshot = edit_history.capture(song)
    _save(song, {"ALBUM": "New"})
    edit_id = edit_history.record("", song, "Tag editor", snapshot)
    with db.transaction() as conn:
        for column in ("before", "after"):
            row = conn.execute(f"SELECT {column} FROM library_edits").fetchone()
            data = json.loads(row[column])
            del data["multi"]
            conn.execute(f"UPDATE library_edits SET {column} = ?", (json.dumps(data),))
    edit_history.undo("", edit_id)
    tags = ID3(str(song))
    assert tags["TALB"].text == ["Old"]
    assert tags["TCON"].text == ["Rock", "Pop"]
    assert tags["TPE1"].text == ["One", "Two"]
    assert "TRCK" not in tags and "TPOS" not in tags


def test_sending_back_what_is_there_leaves_the_file_alone(tmp_path: Path):
    song = _make(tmp_path, "v24.mp3")
    data = song.read_bytes()
    _save(song, tag_editor.read_file_tags(song).tags)
    assert song.read_bytes() == data


@pytest.mark.parametrize("name", ["v24.mp3", "v23.mp3", "song.flac", "song.m4a"])
def test_the_track_number_keeps_its_total(tmp_path: Path, name: str):
    song = _make(tmp_path, name)
    _save(song, {"TRACKNUMBER": "3", "TRACKTOTAL": "12"})
    _save(song, {"TRACKNUMBER": "4"})
    tags = tag_editor.read_file_tags(song).tags
    assert (tags["TRACKNUMBER"], tags["TRACKTOTAL"]) == ("4", "12")
    assert "DISCNUMBER" not in tags


@pytest.mark.parametrize("name", ["v24.mp3", "song.flac", "song.m4a"])
def test_a_new_cover_keeps_the_tags_and_the_other_pictures(tmp_path: Path, name: str):
    song = _make(tmp_path, name)
    before = _native(song)
    green = _jpeg("green")
    _save(song, {}, cover=green)
    after = _native(song)
    assert len([e for e in before if e not in after]) == 1
    assert len([e for e in after if e not in before]) == 1
    assert tag_editor.read_file_tags(song).cover == green


def test_a_failed_merge_puts_the_file_back(tmp_path: Path, monkeypatch):
    song = _make(tmp_path, "song.flac")
    data = song.read_bytes()

    def fail(*_args: Any) -> None:
        raise OSError("disk")

    monkeypatch.setattr(tag_editor, "merge_native_tags", fail)
    with pytest.raises(MornyeError):
        _save(song, {"ALBUM": "New"})
    assert song.read_bytes() == data
    assert list(tmp_path.glob("*.bak*")) == []


def test_tags_that_cannot_be_read_are_not_overwritten(tmp_path: Path):
    song = tmp_path / "broken.flac"
    song.write_bytes(b"not a flac")
    with pytest.raises(MornyeError):
        _save(song, {"ALBUM": "New"})
    assert song.read_bytes() == b"not a flac"


def test_a_file_without_tags_gets_only_the_edit(tmp_path: Path):
    song = tmp_path / "bare.mp3"
    song.write_bytes((b"\xff\xfb\x90\x00" + b"\x00" * 413) * 10)
    _save(song, {"TITLE": "New"})
    tags = ID3(str(song))
    assert [f.FrameID for f in tags.values()] == ["TIT2"]
    assert tags.version[1] == 3


@pytest.mark.parametrize("name", FILES)
def test_lyrics_and_cover_are_added_removed_and_undone(tmp_path: Path, name: str):
    song = _make(tmp_path, name)
    green = _jpeg("green")
    _save(song, {}, lyrics="la la", cover=green)
    assert tag_editor.read_file_tags(song).lyrics == "la la"
    assert tag_editor.read_file_tags(song).cover == green
    had = _native(song)
    snapshot = edit_history.capture(song)
    _save(song, {}, lyrics="", remove_cover=True)
    now = tag_editor.read_file_tags(song)
    assert now.lyrics == "" and now.cover is None  # every picture goes
    edit_id = edit_history.record("", song, "Tag editor", snapshot)
    edit_history.undo("", edit_id)
    back = tag_editor.read_file_tags(song)
    assert (back.lyrics, back.cover) == ("la la", green)
    # Undo brings back the cover, not the back and booklet pictures.
    assert 0 <= len(had) - len(_native(song)) <= 1


def test_a_v23_file_keeps_its_year_frames(tmp_path: Path):
    song = _make(tmp_path, "v23.mp3")
    assert b"TYER" in song.read_bytes()
    _save(song, {"ALBUM": "New"})
    data = song.read_bytes()
    assert data[3] == 3 and b"TYER" in data and b"TDRC" not in data


def test_undoing_a_new_link_takes_its_comment_away_too(tmp_path: Path):
    song = _make(tmp_path, "v24.mp3")
    snapshot = edit_history.capture(song)
    tags = ID3(str(song))
    tags.add(WXXX(encoding=3, desc="", url="https://example.com/1"))
    tags.add(COMM(encoding=3, lang="deu", desc="", text="https://example.com/1"))
    tags.save(str(song))
    edit_id = edit_history.record("", song, "Fix Local Files", snapshot)
    edit_history.undo("", edit_id)
    tags = ID3(str(song))
    assert not tags.getall("WXXX")
    assert [str(f) for f in tags.getall("COMM")] == ["a comment"]


def _write_as_mornye(path: Path, tags: dict[str, str]) -> None:
    asyncio.run(
        tagger._write_tags_async(
            path, tags, None, None, "", True, path.suffix.lower(), None
        )
    )


def _raw(path: Path) -> dict[str, str]:
    return {k: str(v) for k, v in ID3(str(path), translate=False).items()}


def test_mornyes_own_mp3_dates_are_not_cut(tmp_path: Path):
    song = tmp_path / "own.mp3"
    song.write_bytes((b"\xff\xfb\x90\x00" + b"\x00" * 413) * 10)
    _write_as_mornye(
        song, {"TITLE": "T", "DATE": "1999-03", "ORIGINALDATE": "1987-06-05"}
    )
    snapshot = edit_history.capture(song)
    _save(song, {"TITLE": "New"})
    raw = _raw(song)
    assert (raw["TDRC"], raw["TDOR"]) == ("1999-03", "1987-06-05")
    edit_history.undo("", edit_history.record("", song, "Tag editor", snapshot))
    tags = tag_editor.read_file_tags(song).tags
    assert (tags["DATE"], tags["ORIGINALDATE"]) == ("1999-03", "1987-06-05")


def test_v23_frames_and_the_id3v1_trailer_stay(tmp_path: Path):
    song = tmp_path / "old.mp3"
    song.write_bytes((b"\xff\xfb\x90\x00" + b"\x00" * 413) * 10)
    tags = ID3()
    tags.add(TIT2(encoding=1, text="Song"))
    tags.add(TYER(encoding=0, text="unknown"))
    tags.add(TSIZ(encoding=0, text="123"))
    tags.save(str(song), v2_version=3)
    with song.open("ab") as handle:
        handle.write(b"TAG" + b"Song".ljust(30, b"\0") + b"\0" * 95)
    _save(song, {"TITLE": "New"})
    assert _raw(song)["TYER"] == "unknown" and _raw(song)["TSIZ"] == "123"
    assert song.read_bytes()[-128:-122] == b"TAGNew"
    _save(song, {"DATE": "2001-02-03"})
    assert (_raw(song)["TYER"], _raw(song)["TDAT"]) == ("2001", "0302")
    assert "TDRC" not in _raw(song)


NAMED = {
    "BARCODE": "999",
    "MUSICBRAINZ_ALBUMID": "wrong-id",
    "REPLAYGAIN_TRACK_GAIN": "-3 dB",
}


@pytest.mark.parametrize("name", ["song.wma", "song.wv", "song.m4a"])
def test_names_with_underscores_are_written_and_removed(tmp_path: Path, name: str):
    song = _make(tmp_path, name)
    _save(song, NAMED)
    assert NAMED.items() <= tag_editor.read_file_tags(song).tags.items()
    _save(song, {"REPLAYGAIN_TRACK_GAIN": "-4 dB"})
    assert tag_editor.read_file_tags(song).tags["REPLAYGAIN_TRACK_GAIN"] == "-4 dB"
    _save(song, dict.fromkeys(NAMED, ""))
    assert not set(NAMED) & set(tag_editor.read_file_tags(song).tags)


def test_undo_takes_away_the_ids_a_fix_added_to_a_wma(tmp_path: Path):
    song = _make(tmp_path, "song.wma")
    audio = ASF(str(song))
    audio["Someone/Else"] = "keep"
    audio.save()
    snapshot = edit_history.capture(song)
    _write_as_mornye(song, {"TITLE": "Wrong", **NAMED})
    edit_history.undo("", edit_history.record("", song, "Fix Local Files", snapshot))
    assert not set(NAMED) & set(tag_editor.read_file_tags(song).tags)
    assert not any("Musicbrainz" in k or "Barcode" in k for k in ASF(str(song)).keys())


@pytest.mark.parametrize("name", ["v24.mp3", "song.flac", "song.m4a", "song.wv"])
def test_removing_the_cover_removes_every_picture(tmp_path: Path, name: str):
    song = _make(tmp_path, name)
    _save(song, {}, cover=_jpeg("green"))
    _save(song, {}, remove_cover=True)
    assert tag_editor.read_file_tags(song).cover is None


@pytest.mark.parametrize("name", ["v24.mp3", "song.flac"])
def test_undoing_a_cover_does_not_double_the_back_picture(tmp_path: Path, name: str):
    song = _make(tmp_path, name)
    _save(song, {}, remove_cover=True)
    if name == "song.flac":
        audio = FLAC(str(song))
        audio.add_picture(_picture(BACK, 4))
        audio.save()
    else:
        tags = ID3(str(song))
        tags.add(APIC(encoding=3, mime="image/jpeg", type=4, data=BACK))
        tags.save(str(song))
    before = _native(song)
    snapshot = edit_history.capture(song)
    _save(song, {}, cover=_jpeg("green"))
    edit_history.undo("", edit_history.record("", song, "Tag editor", snapshot))
    assert _native(song) == before


def test_a_corrupt_ogg_picture_does_not_hide_the_good_one(tmp_path: Path):
    from mutagen.oggopus import OggOpus

    song = _make(tmp_path, "song.opus")
    audio = OggOpus(str(song))
    good = base64.b64encode(_picture(FRONT, 3).write()).decode()
    audio["METADATA_BLOCK_PICTURE"] = [good, "!!bad"]
    audio.save()
    assert tag_editor.read_file_tags(song).cover == FRONT


def test_a_cancelled_save_leaves_the_file_whole(tmp_path: Path, monkeypatch):
    song = _make(tmp_path, "song.flac")
    data = song.read_bytes()
    write = tag_editor._write_tags_async
    copies: list[Path] = []

    async def stopped(path: Path, *args: Any) -> None:
        await write(path, *args)
        copies.append(path)
        raise asyncio.CancelledError

    monkeypatch.setattr(tag_editor, "_write_tags_async", stopped)
    with pytest.raises(asyncio.CancelledError):
        _save(song, {"ALBUM": "New"})
    assert song.read_bytes() == data
    assert list(tmp_path.glob("*.bak*")) == []
    assert copies[0] != song and not copies[0].exists()


BOTH_DATES = {
    "TDRC+TYER": [TDRC(encoding=0, text="1999-03-02"), TYER(encoding=0, text="1998")],
    "TDOR+TORY": [TDOR(encoding=0, text="1987"), TORY(encoding=0, text="1986")],
    "TDRC+v1": [TDRC(encoding=0, text="1999")],
}


@pytest.mark.parametrize("case", BOTH_DATES)
def test_a_v23_file_with_both_date_frames(tmp_path: Path, case: str):
    song = tmp_path / "both.mp3"
    song.write_bytes((b"\xff\xfb\x90\x00" + b"\x00" * 413) * 10)
    tags = ID3()
    tags.add(TIT2(encoding=1, text="Song"))
    for frame in BOTH_DATES[case]:
        tags.add(frame)
    tags.save(str(song), v2_version=3)
    if case == "TDRC+v1":
        with song.open("ab") as handle:
            handle.write(
                b"TAG" + b"Song".ljust(90, b"\0") + b"1988" + b"\0" * 30 + b"\xff"
            )

    def dates() -> dict[str, str]:
        raw = ID3(str(song), translate=False, load_v1=False)
        return {k: str(v) for k, v in raw.items() if k != "TIT2"}

    had = dates()
    _save(song, {"TITLE": "New"})
    assert dates() == had

    key, frame_ids = "DATE", {"TDRC", "TYER", "TDAT"}
    if case == "TDOR+TORY":
        key, frame_ids = "ORIGINALDATE", {"TDOR", "TORY"}
    snapshot = edit_history.capture(song)
    _save(song, {key: "2005"})
    assert [v for k, v in dates().items() if k in frame_ids] == ["2005"]
    assert tag_editor.read_file_tags(song).tags[key] == "2005"
    if case == "TDRC+v1":
        assert song.read_bytes()[-35:-31] == b"2005"
    edit_history.undo("", edit_history.record("", song, "Tag editor", snapshot))
    assert tag_editor.read_file_tags(song).tags[key] == snapshot["tags"][key]
    assert not {"TDRC", "TYER"} <= dates().keys()
    assert not {"TDOR", "TORY"} <= dates().keys()


def test_wma_knows_every_name_mornye_writes():
    class Everything(dict):
        def get(self, key: str, default: Any = None) -> str:
            return "2000-01-01"

        __getitem__ = get

    enriched = EnrichedMetadata(isrc="USABC1234567", explicit=True)
    for item in fields(enriched):
        if item.type == "str" and item.name != "isrc":
            setattr(enriched, item.name, "1")
        elif item.type == "int":
            setattr(enriched, item.name, 1)
    track = TrackMetadata(
        id="1",
        title="t",
        artists="a",
        album="l",
        album_artist="a",
        isrc="i",
        copyright="c",
        composer="c",
        publisher="p",
        external_url="u",
        is_explicit=True,
    )
    names = {
        *enriched.as_tags(),
        *mb_result_to_tags(Everything(original_date="2000-01-01")),
        *track.as_flac_tags(),
        *ReplayGainResult(1.0, 1.0, 1.0).as_tags(),
        *TAG_FIELDS.values(),
        "ACOUSTID_ID",
        "ORIGINALDATE",
        "ORIGINALYEAR",
    }
    # Numbers have their own attributes; the rest the WMA writer leaves out.
    names -= {"TRACKNUMBER", "TRACKTOTAL", "DISCNUMBER", "DISCTOTAL"}
    names -= {"URL", "DESCRIPTION", "LYRICS"}
    assert {"MIXER", "ENGINEER", "COMMENT", "BARCODE"} <= names
    assert [n for n in names if tagger._asf_key(n) not in tagger._ASF_NAMES] == []


@pytest.mark.skipif(
    hasattr(os, "geteuid") and os.geteuid() == 0, reason="root writes read-only files"
)
def test_a_read_only_file_is_left_alone_without_a_backup(tmp_path: Path):
    song = _make(tmp_path, "v24.mp3")
    before = song.read_bytes()
    song.chmod(stat.S_IREAD)
    try:
        with pytest.raises(MornyeError) as error:
            _save(song, {"ALBUM": "New"})
        assert "put back" not in str(error.value)
        assert song.read_bytes() == before
        assert sorted(p.name for p in tmp_path.glob("v24.mp3*")) == ["v24.mp3"]
    finally:
        song.chmod(stat.S_IREAD | stat.S_IWRITE)


def test_a_backup_that_cannot_be_put_back_is_kept(tmp_path: Path, monkeypatch):
    song = _make(tmp_path, "v24.mp3")
    before = song.read_bytes()

    def half_written(original, written, path, *args):
        path.write_bytes(b"half")
        monkeypatch.setattr(shutil, "copy2", refuse)
        raise OSError("disk gone")

    def refuse(*args, **kwargs):
        raise OSError("still gone")

    monkeypatch.setattr(tag_editor, "merge_native_tags", half_written)
    with pytest.raises(MornyeError, match="kept as v24.mp3.bak"):
        _save(song, {"ALBUM": "New"})
    assert (tmp_path / "v24.mp3.bak").read_bytes() == before
