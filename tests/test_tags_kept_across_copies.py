"""A converted, received or re-tagged file keeps the tags it had
(tagger.transfer_tags_async, link_transfers, local_processor)."""

from __future__ import annotations

import asyncio
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from mutagen.apev2 import APEv2
from mutagen.flac import FLAC, Picture
from mutagen.id3 import COMM, ID3, POPM, TENC, TIT2, TPE1, TXXX, USLT, WXXX
from mutagen.mp4 import MP4
from mutagen.oggopus import OggOpus
from mutagen.wave import WAVE

from mornye.core import edit_history, local_processor, tag_editor, tagger
from mornye.core.connect.link_transfers import LinkTransfers
from mornye.core.models import TrackMetadata

pytestmark = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg")

LINK = "https://example.com/t"


@pytest.fixture(autouse=True)
def _data(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MORNYE_DATA_DIR", str(tmp_path / "data"))


def _audio(path: Path, duration: float = 0.2) -> Path:
    subprocess.run(
        ["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi"]
        + ["-i", f"sine=duration={duration}", str(path)],
        check=True,
    )
    return path


def _picture(data: bytes, kind: int) -> Picture:
    picture = Picture()
    picture.data, picture.type, picture.mime = data, kind, "image/jpeg"
    return picture


def _flac(path: Path) -> Path:
    audio = FLAC(str(_audio(path)))
    audio.delete()
    audio["TITLE"] = "Song"
    audio["ARTIST"] = ["Tyler, The Creator", "Other"]
    audio["GENRE"] = ["Rock", "Pop"]
    audio["COMMENT"] = ["one", "two"]
    audio["DESCRIPTION"] = "about"
    audio["RATING"] = "5"
    audio["ENCODER"] = "old"
    audio["ISRC"] = "USAAA0000001"
    audio["MUSICBRAINZ_TRACKID"] = "mb-1"
    audio["BARCODE"] = "123"
    audio["UPC"] = "456"
    audio["CATALOGNUMBER"] = "CAT"
    audio["REPLAYGAIN_TRACK_GAIN"] = "-3 dB"
    audio.add_picture(_picture(b"\xff\xd8front", 3))
    audio.add_picture(_picture(b"\xff\xd8back", 4))
    audio.save()
    return path


def _transfer(source: Path, dest: Path) -> Path:
    _audio(dest)
    assert asyncio.run(tagger.transfer_tags_async(source, dest))
    return dest


def test_vorbis_to_vorbis_keeps_every_entry_and_picture(tmp_path: Path):
    source = _flac(tmp_path / "a.flac")
    opus = _transfer(source, tmp_path / "b.opus")
    back = _transfer(opus, tmp_path / "c.flac")
    expected = sorted(
        (k.upper(), v) for k, v in FLAC(str(source)).tags if k.upper() != "ENCODER"
    )
    tags = OggOpus(str(opus)).tags
    assert (
        sorted((k.upper(), v) for k, v in tags if k.upper() != "METADATA_BLOCK_PICTURE")
        == expected
    )
    assert sorted((k.upper(), v) for k, v in FLAC(str(back)).tags) == expected
    assert [(p.type, p.data) for p in FLAC(str(back)).pictures] == [
        (p.type, p.data) for p in FLAC(str(source)).pictures
    ]


def test_id3_to_id3_keeps_frames_as_they_are(tmp_path: Path):
    source = _audio(tmp_path / "a.mp3")
    tags = ID3()
    tags.add(TIT2(encoding=3, text="Song"))
    tags.add(TPE1(encoding=3, text=["One", "Two"]))
    tags.add(COMM(encoding=3, lang="ita", desc="", text="ciao"))
    tags.add(COMM(encoding=3, lang="eng", desc="iTunSMPB", text="0000"))
    tags.add(POPM(email="a@b.c", rating=200, count=3))
    tags.add(TENC(encoding=3, text="old"))
    tags.add(USLT(encoding=3, lang="eng", desc="", text="words"))
    tags.add(USLT(encoding=3, lang="ita", desc="", text="parole"))
    tags.save(str(source), v2_version=3, v23_sep=None)

    dest = _transfer(source, tmp_path / "b.wav")

    got = WAVE(str(dest)).tags
    assert got is not None
    assert got["TPE1"].text == ["One", "Two"]
    assert got["COMM::ita"].text == ["ciao"]
    assert got["POPM:a@b.c"].rating == 200
    assert {f.text for f in got.getall("USLT")} == {"words", "parole"}
    assert not got.getall("TENC") and not got.getall("COMM:iTunSMPB")


def _values(path: Path) -> tuple[Any, Any, Any]:
    """(artists, genres, comments) as the format stores them."""
    if path.suffix in (".mp3", ".wav"):
        tags = ID3(str(path)) if path.suffix == ".mp3" else WAVE(str(path)).tags
        return tags["TPE1"].text, tags["TCON"].text, tags.getall("COMM:")[0].text
    if path.suffix == ".m4a":
        mp4 = MP4(str(path))
        return mp4["\xa9ART"], mp4["\xa9gen"], mp4["\xa9cmt"]
    ape = APEv2(str(path))
    return tuple(str(ape[k]).split("\0") for k in ("Artist", "Genre", "Comment"))


@pytest.mark.parametrize("name", ["b.mp3", "b.wav", "b.m4a", "b.wv"])
def test_across_families_every_value_and_the_comment_arrive(tmp_path: Path, name: str):
    dest = _transfer(_flac(tmp_path / "a.flac"), tmp_path / name)

    assert [list(v) for v in _values(dest)] == [
        ["Tyler, The Creator, Other"],
        ["Rock", "Pop"],
        ["one", "two"],
    ]
    read = tagger.read_embedded_tags(dest)
    assert read.tags["ARTIST"] == JOINED
    assert read.tags["COMMENT"] == "one" and read.multi["COMMENT"] == ["one", "two"]
    assert read.tags["REPLAYGAIN_TRACK_GAIN"] == "-3 dB"
    assert "ENCODER" not in read.tags
    assert read.cover_data == b"\xff\xd8front"
    assert read.tags["DESCRIPTION"] == "about"


def test_mornyes_description_is_not_taken_for_a_comment(tmp_path: Path):
    source = tmp_path / "a.m4a"
    _audio(source)
    description = f"Downloaded from: {tagger.SOURCE_TAG}"
    tagger._embed_m4a(
        source, {"TITLE": "Song", "DESCRIPTION": description}, None, None, ""
    )
    flac = _transfer(source, tmp_path / "b.flac")
    assert FLAC(str(flac))["DESCRIPTION"] == [description]
    assert "COMMENT" not in FLAC(str(flac))

    mp3 = _audio(tmp_path / "c.mp3")
    tags = ID3()
    tags.add(WXXX(encoding=3, desc="", url=LINK))
    tags.add(COMM(encoding=3, lang="eng", desc="", text=[LINK]))
    tags.save(str(mp3))
    assert tagger._plain_comments(mp3) == []


def _lyrics_file(path: Path) -> Path:
    _audio(path)
    tags = ID3()
    tags.add(USLT(encoding=3, lang="deu", desc="translation", text="Worte"))
    tags.add(USLT(encoding=3, lang="ita", desc="", text="parole"))
    tags.save(str(path), v2_version=3)
    return path


def _uslt(path: Path) -> set[tuple[str, str, str]]:
    return {(f.lang, f.desc, f.text) for f in ID3(str(path)).getall("USLT")}


@pytest.mark.parametrize("new", ["x", "a much longer line " * 20, ""])
def test_editing_lyrics_leaves_the_other_languages(tmp_path: Path, new: str):
    song = _lyrics_file(tmp_path / "a.mp3")
    before = _uslt(song)
    assert tag_editor.read_file_tags(song).lyrics == "parole"

    asyncio.run(tag_editor.save_file_tags_async(song, {}, lyrics=new))

    edited = {f for f in _uslt(song) if f[0] == "ita"}
    assert _uslt(song) - edited == {("deu", "translation", "Worte")}
    [(_, desc, text)] = edited
    assert text == new and desc.startswith("" if new else "mornye:removed:")
    assert bool(desc) != bool(new)
    assert tag_editor.read_file_tags(song).lyrics == new
    asyncio.run(tag_editor.restore_file_tags_async(song, {}, "parole", None))
    assert _uslt(song) == before


def _match() -> TrackMetadata:
    return TrackMetadata(
        id="1", title="Right", artists="One", album="Old", album_artist="One"
    )


@pytest.mark.parametrize(
    "damage", ["garbage", "other audio", "deleted", "truncated", "none"]
)
def test_an_extension_that_damages_the_file_is_undone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, damage: str
):
    song = _flac(tmp_path / "a.flac")
    other = _audio(tmp_path / "other.flac", 0.3)

    async def extension(path: Path, *_args: Any) -> None:
        if damage == "garbage":
            path.write_bytes(b"not audio")
        elif damage == "other audio":
            shutil.copyfile(other, path)
        elif damage == "truncated":
            path.write_bytes(path.read_bytes()[:-200])
        elif damage == "deleted":
            path.unlink()
        else:
            audio = FLAC(str(path))
            audio["MOOD"] = "calm"
            audio.save()

    async def musicbrainz(_metadata: Any, opts: Any) -> Any:
        return opts

    monkeypatch.setattr(local_processor, "_run_flacora_metadata", extension)
    monkeypatch.setattr(local_processor, "_with_musicbrainz_tags", musicbrainz)
    monkeypatch.setattr(
        "mornye.core.metadata_enrichment.enrich_metadata_async", _no_enrichment
    )

    result = asyncio.run(
        local_processor.retag_local_file_async(
            song,
            _match(),
            tagger.EmbedOptions(enrich=True, enrich_providers=["flacora:x"]),
        )
    )

    assert result.success, result.error
    audio = FLAC(str(song))
    assert audio["TITLE"] == ["Right"] and audio["COMMENT"] == ["one", "two"]
    assert audio.info.total_samples == 8820
    assert ("MOOD" in audio) == (damage == "none")


async def _no_enrichment(**_kwargs: Any) -> Any:
    raise RuntimeError("offline")


def test_a_received_song_keeps_its_tags(tmp_path: Path):
    received = tmp_path / "received"
    received.mkdir()
    source = _flac(received / ("ab" * 16 + ".flac"))
    api = SimpleNamespace(
        download_dir=str(tmp_path / "account"),
        load_settings=lambda: {
            "use_artist_subfolders": False,
            "use_album_subfolders": False,
            "create_playlist_subfolders": False,
        },
    )
    transfers = LinkTransfers(
        send=lambda *_args: None,
        connected=lambda: ["phone"],
        received_dir=lambda: received,
        owner=lambda: "alice",
        api_for=lambda _owner: api,
        catalog=lambda: None,
        scan=lambda: None,
    )
    song = {
        "fileId": "ab" * 16,
        "suffix": "flac",
        "title": "Alpha",
        "artist": "Ann",
        "album": "Album",
        "albumArtist": "Ann",
        "coverUrl": "",
        "genre": "",
        "isrc": "",
        "explicit": False,
    }

    assert transfers._save_song("phone", source, song) == "saved"

    audio = FLAC(str(tmp_path / "account" / "Alpha - Ann.flac"))
    assert audio["TITLE"] == ["Alpha"] and audio["ARTIST"] == ["Ann"]
    assert audio["COMMENT"] == ["one", "two"] and audio["RATING"] == ["5"]
    assert audio["GENRE"] == ["Rock", "Pop"]
    assert len(audio.pictures) == 2
    assert [
        audio[k]
        for k in ("ISRC", "MUSICBRAINZ_TRACKID", "BARCODE", "UPC", "CATALOGNUMBER")
    ] == [["USAAA0000001"], ["mb-1"], ["123"], ["456"], ["CAT"]]
    assert not source.exists()


ARTISTS = ["Tyler, The Creator", "Other"]
JOINED = "Tyler, The Creator, Other"


@pytest.mark.parametrize("name", ["a.mp3", "a.m4a"])
def test_several_artists_of_one_file_all_reach_another_family(
    tmp_path: Path, name: str
):
    source = _audio(tmp_path / name)
    if name == "a.mp3":
        tags = ID3()
        tags.add(TPE1(encoding=3, text=["A", "B"]))
        tags.save(str(source))
    else:
        mp4 = MP4(str(source))
        mp4["\xa9ART"] = ["A", "B"]
        mp4.save()
    assert tagger.read_embedded_tags(source).tags["ARTIST"] == "A"

    other = _transfer(source, tmp_path / ("b.m4a" if name == "a.mp3" else "b.mp3"))
    flac = _transfer(source, tmp_path / "b.flac")

    assert tagger.read_embedded_tags(other).tags["ARTIST"] == "A, B"
    assert FLAC(str(flac))["ARTIST"] == ["A", "B"]


@pytest.mark.parametrize("name", ["a.mp3", "a.m4a", "a.wma", "a.wv", "a.flac"])
def test_a_comment_the_editor_wrote_survives_conversions(tmp_path: Path, name: str):
    source = _audio(tmp_path / name)
    asyncio.run(
        tag_editor.save_file_tags_async(source, {"COMMENT": "my note"}, backup=False)
    )
    for other in ("b.flac", "b.mp3", "b.m4a", "b.wv", "b.wav"):
        if other[2:] == name[2:]:
            continue
        dest = _transfer(source, tmp_path / other)
        assert tagger.read_embedded_tags(dest).tags["COMMENT"] == "my note", other


def test_a_logical_and_a_native_comment_both_survive(tmp_path: Path):
    source = _audio(tmp_path / "a.mp3")
    tags = ID3()
    tags.add(TXXX(encoding=3, desc="COMMENT", text="logical"))
    tags.add(COMM(encoding=3, lang="eng", desc="", text="native"))
    tags.save(str(source))

    flac = _transfer(source, tmp_path / "b.flac")
    m4a = _transfer(source, tmp_path / "b.m4a")

    assert FLAC(str(flac))["COMMENT"] == ["logical", "native"]
    assert MP4(str(m4a))["\xa9cmt"] == ["logical", "native"]
    assert tagger.read_embedded_tags(m4a).tags["COMMENT"] == "logical"


def test_description_and_comment_survive_the_way_back(tmp_path: Path):
    m4a = _transfer(_flac(tmp_path / "a.flac"), tmp_path / "b.m4a")
    assert MP4(str(m4a))["\xa9cmt"] == ["one", "two"]
    assert tagger.read_embedded_tags(m4a).tags["DESCRIPTION"] == "about"

    back = FLAC(str(_transfer(m4a, tmp_path / "c.flac")))

    assert back["DESCRIPTION"] == ["about"] and back["COMMENT"] == ["one", "two"]
    asyncio.run(tag_editor.save_file_tags_async(m4a, {"COMMENT": "new"}, backup=False))
    read = tagger.read_embedded_tags(m4a)
    assert (read.tags["COMMENT"], read.tags["DESCRIPTION"]) == ("new", "about")


@pytest.mark.parametrize("source_name", ["a.flac", "a.mp3"])
def test_the_destination_keeps_its_channel_mask(tmp_path: Path, source_name: str):
    source = _audio(tmp_path / source_name)
    asyncio.run(
        tag_editor.save_file_tags_async(
            source, {"TITLE": "Song", "CUESHEET": "TRACK 01"}, backup=False
        )
    )
    if source_name == "a.flac":
        audio = FLAC(str(source))
        audio["WAVEFORMATEXTENSIBLE_CHANNEL_MASK"] = "0x0007"
        audio.save()
    dest = _audio(tmp_path / "b.flac")
    audio = FLAC(str(dest))
    audio["WAVEFORMATEXTENSIBLE_CHANNEL_MASK"] = "0x000B"
    audio.save()

    assert asyncio.run(tagger.transfer_tags_async(source, dest))

    assert FLAC(str(dest))["WAVEFORMATEXTENSIBLE_CHANNEL_MASK"] == ["0x000B"]
    assert tagger.read_embedded_tags(dest).tags["CUESHEET"] == "TRACK 01"


def test_a_foreign_blank_frame_does_not_hide_the_lyrics(tmp_path: Path):
    song = _audio(tmp_path / "a.mp3")
    tags = ID3()
    tags.add(USLT(encoding=3, lang="XXX", desc="", text=""))
    tags.add(USLT(encoding=3, lang="eng", desc="", text="words"))
    tags.save(str(song))
    assert tag_editor.read_file_tags(song).lyrics == "words"

    asyncio.run(tag_editor.save_file_tags_async(song, {}, lyrics="", backup=False))
    assert tag_editor.read_file_tags(song).lyrics == ""
    asyncio.run(tag_editor.restore_file_tags_async(song, {}, "words", None))
    assert _uslt(song) == {("XXX", "", ""), ("eng", "", "words")}
    assert tag_editor.read_file_tags(song).lyrics == "words"


def test_no_copy_is_made_without_a_metadata_extension(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(local_processor.shutil, "copy2", pytest.fail)
    asyncio.run(
        local_processor._run_extensions_safely(
            tmp_path / "a.flac", _match(), tagger.EmbedOptions()
        )
    )


@pytest.mark.parametrize("suffix", ["flac", "opus"])
def test_a_received_song_keeps_its_artists_when_they_spell_the_same(
    tmp_path: Path, suffix: str
):
    artists = "Tyler, The Creator"
    source = _audio(tmp_path / ("ab" * 16 + f".{suffix}"))
    asyncio.run(
        tagger._write_tags_async(
            source,
            {"TITLE": "Old", "ARTIST": artists, "ALBUMARTIST": artists},
            None,
            None,
            "",
            False,
            f".{suffix}",
        )
    )
    asyncio.run(
        local_processor.retag_keeping_async(
            source,
            TrackMetadata(
                id="1",
                title="Alpha",
                artists=artists,
                album="Al",
                album_artist=artists,
            ),
            tagger.EmbedOptions(),
            same_recording=True,
        )
    )
    read = tagger.read_embedded_tags(source)
    assert read.tags["TITLE"] == "Alpha"
    assert read.tags["ARTIST"] == read.tags["ALBUMARTIST"] == artists
    assert "ARTIST" not in read.multi and "ALBUMARTIST" not in read.multi


def test_fix_local_files_joins_artists_with_the_chosen_separator(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    song = _transfer(_flac(tmp_path / "s.flac"), tmp_path / "a.mp3")

    async def musicbrainz(_metadata: Any, opts: Any) -> Any:
        return opts

    monkeypatch.setattr(local_processor, "_with_musicbrainz_tags", musicbrainz)
    metadata = TrackMetadata(
        id="1", title="Right", artists="A, B", album="Old", album_artist="A"
    )
    result = asyncio.run(
        local_processor.retag_local_file_async(
            song, metadata, tagger.EmbedOptions(artist_separator=" / ")
        )
    )
    assert result.success, result.error
    assert ID3(str(song))["TPE1"].text == ["A / B"]


def _add_lyrics(path: Path, lang: str, text: str) -> None:
    tags = ID3(str(path))
    tags.add(USLT(encoding=3, lang=lang, desc="", text=text))
    tags.save(str(path))


@pytest.mark.parametrize("lang", ["eng", "ita"])
def test_lyrics_added_by_another_program_after_a_removal_show(
    tmp_path: Path, lang: str
):
    song = _audio(tmp_path / "a.mp3")
    _add_lyrics(song, lang, "old")
    asyncio.run(tag_editor.save_file_tags_async(song, {}, lyrics="", backup=False))
    if lang == "eng":
        assert _uslt(song) == set()  # nothing to remember
    _add_lyrics(song, "deu", "brand new")

    assert tag_editor.read_file_tags(song).lyrics == "brand new"
    for dest in ("b.flac", "b.wav"):
        converted = _transfer(song, tmp_path / dest)
        assert tagger.read_embedded_tags(converted).lyrics == "brand new"
    assert {f[2] for f in _uslt_of(WAVE(str(tmp_path / "b.wav")).tags)} == {"brand new"}

    asyncio.run(tag_editor.save_file_tags_async(song, {}, lyrics="typed"))
    assert tag_editor.read_file_tags(song).lyrics == "typed"
    assert _uslt(song) == {("deu", "", "typed")}


def _uslt_of(tags: Any) -> set[tuple[str, str, str]]:
    return {(f.lang, f.desc, f.text) for f in tags.getall("USLT")}


def _atoms(path: Path) -> dict[str, list[str]]:
    return {
        key.rsplit(":", 1)[-1]: [
            bytes(v).decode() if key.startswith("----") else v for v in value
        ]
        for key, value in MP4(str(path)).items()
        if key == "\xa9cmt" or key.startswith("----")
    }


def _converted_comment(tmp_path: Path, description: str = "") -> Path:
    source = _audio(tmp_path / "s.flac")
    audio = FLAC(str(source))
    audio["COMMENT"] = "c"
    if description:
        audio["DESCRIPTION"] = description
    audio.save()
    return _transfer(source, tmp_path / "a.m4a")


@pytest.mark.parametrize("description", ["", "about"])
@pytest.mark.parametrize("edit", ["new", "", "retag"])
def test_an_mp4_comment_stays_in_step_and_undoes_exactly(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    edit: str,
    description: str,
):
    song = _converted_comment(tmp_path, description)
    before = _atoms(song)
    assert before["\xa9cmt"] == before["COMMENT"] == ["c"]
    snapshot = edit_history.capture(song)
    if edit == "retag":

        async def musicbrainz(_metadata: Any, opts: Any) -> Any:
            return opts

        monkeypatch.setattr(local_processor, "_with_musicbrainz_tags", musicbrainz)
        asyncio.run(
            local_processor.retag_local_file_async(
                song, _match(), tagger.EmbedOptions()
            )
        )
        assert _atoms(song)["\xa9cmt"] == ["c"]
        assert tagger.read_embedded_tags(song).tags["COMMENT"] == "c"
    else:
        asyncio.run(tag_editor.save_file_tags_async(song, {"COMMENT": edit}))
        now = _atoms(song)
        assert now["\xa9cmt"] == [edit]
        assert now.get("COMMENT", [""]) == [edit]

    edit_id = edit_history.record("", song, "edit", snapshot)
    assert edit_id
    edit_history.undo("", edit_id)

    assert _atoms(song) == before


def test_editing_the_description_leaves_a_converted_comment(tmp_path: Path):
    source = _audio(tmp_path / "s.mp3")
    tags = ID3()
    tags.add(COMM(encoding=3, lang="eng", desc="", text="mine"))
    tags.save(str(source))
    song = _transfer(source, tmp_path / "a.m4a")
    assert tagger.read_embedded_tags(song).tags["COMMENT"] == "mine"

    asyncio.run(
        tag_editor.save_file_tags_async(song, {"DESCRIPTION": "z"}, backup=False)
    )

    assert _atoms(song)["\xa9cmt"] == ["mine"]
    read = tagger.read_embedded_tags(song).tags
    assert (read["COMMENT"], read["DESCRIPTION"]) == ("mine", "z")


@pytest.mark.parametrize("name", ["a.mp3", "a.m4a", "a.flac"])
def test_a_received_first_artist_keeps_all_of_them(tmp_path: Path, name: str):
    song = _audio(tmp_path / name)
    if name == "a.mp3":
        tags = ID3()
        tags.add(TPE1(encoding=3, text=ARTISTS))
        tags.save(str(song))
    else:
        audio = MP4(str(song)) if name == "a.m4a" else FLAC(str(song))
        audio["\xa9ART" if name == "a.m4a" else "ARTIST"] = ARTISTS
        audio.save()
    first = TrackMetadata(
        id="1", title="T", artists=ARTISTS[0], album="", album_artist=ARTISTS[0]
    )
    asyncio.run(
        local_processor.retag_keeping_async(
            song, first, tagger.EmbedOptions(), same_recording=True
        )
    )
    assert tag_editor.read_file_tags(song).multi["ARTIST"] == ARTISTS


@pytest.mark.parametrize("suffix", ["flac", "opus"])
def test_a_missing_album_artist_like_the_artist_is_not_split(
    tmp_path: Path, suffix: str
):
    song = _audio(tmp_path / f"a.{suffix}")
    artist = "Tyler, The Creator"
    asyncio.run(
        tagger._write_tags_async(
            song, {"ARTIST": artist}, None, None, "", False, f".{suffix}"
        )
    )
    asyncio.run(
        local_processor.retag_keeping_async(
            song,
            TrackMetadata(
                id="1", title="T", artists=artist, album="", album_artist=artist
            ),
            tagger.EmbedOptions(),
            same_recording=True,
        )
    )
    read = tagger.read_embedded_tags(song)
    assert read.tags["ALBUMARTIST"] == artist and "ALBUMARTIST" not in read.multi
