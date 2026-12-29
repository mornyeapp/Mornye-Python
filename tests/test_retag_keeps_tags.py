"""Fix Local Files writes the match over a file without losing what the match
does not supply (core/local_processor.py)."""

from __future__ import annotations

import asyncio
import json
import shutil
import subprocess
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from mutagen.flac import FLAC
from mutagen.id3 import ID3, TXXX, WXXX
from mutagen.mp4 import MP4
from test_tag_editor_preserve import FRONT, _jpeg, _make, _native

from mornye.core import (
    db,
    edit_history,
    local_processor,
    lyrics,
    metadata_enrichment,
    tag_editor,
    tagger,
)
from mornye.core.enrichment_model import EnrichedMetadata
from mornye.core.models import TrackMetadata
from mornye.extensions import flacora

NAMES = ["v24.mp3", "v23.mp3", "song.flac", "song.m4a", "song.opus", "song.wma"]
GREEN = _jpeg("green")


@pytest.fixture(autouse=True)
def found(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """What the lookups answer; a test changes it before retagging."""
    monkeypatch.setenv("MORNYE_DATA_DIR", str(tmp_path / "data"))
    answers: dict[str, Any] = {"cover": None, "lyrics": "", "mb": {}, "paths": []}

    async def cover(*_a: Any, **_k: Any) -> bytes | None:
        return answers["cover"]

    async def words(**kwargs: Any) -> tuple[str, str]:
        answers["paths"].append(kwargs["file_path"])
        return answers["lyrics"], "test"

    async def musicbrainz(_metadata: Any, opts: Any) -> Any:
        return replace(opts, extra_tags=dict(answers["mb"]))

    monkeypatch.setattr(tagger, "_fetch_cover_async", cover)
    monkeypatch.setattr(lyrics, "fetch_lyrics_async", words)
    monkeypatch.setattr(local_processor, "_with_musicbrainz_tags", musicbrainz)
    return answers


def _match(**extra: Any) -> TrackMetadata:
    fields: dict[str, Any] = {
        "id": "1",
        "title": "Right",
        "artists": "One, Two",
        "album": "Old",
        "album_artist": "One",
        "cover_url": "https://example.com/c.jpg",
    }
    return TrackMetadata(**{**fields, **extra})


def _retag(path: Path, metadata: TrackMetadata, **opts: Any) -> Any:
    options = tagger.EmbedOptions(
        embed_lyrics=True, lyrics_providers=["lrclib"], **opts
    )
    return asyncio.run(local_processor.retag_local_file_async(path, metadata, options))


def _tags(path: Path) -> dict[str, str]:
    return tag_editor.read_file_tags(path).tags


def _audio(path: Path) -> bytes:
    if not shutil.which("ffmpeg"):
        return b""
    return subprocess.run(
        ["ffmpeg", "-loglevel", "quiet", "-i", str(path)]
        + ["-map", "0:a", "-c", "copy", "-f", "data", "-"],
        capture_output=True,
    ).stdout


def _add(path: Path, tags: dict[str, str], **kwargs: Any) -> None:
    asyncio.run(tag_editor.save_file_tags_async(path, tags, backup=False, **kwargs))


@pytest.mark.parametrize("name", NAMES)
def test_only_what_the_match_supplies_changes_and_undo_returns(
    tmp_path: Path, name: str, found: dict[str, Any]
):
    song = _make(tmp_path, name)
    _add(song, {"ISRC": "OLDOLD", "BARCODE": "111"}, lyrics="mine", cover=FRONT)
    before, audio = _native(song), _audio(song)
    snapshot = edit_history.capture(song)

    result = _retag(song, _match())

    assert result.success, result.error
    now = tag_editor.read_file_tags(song)
    assert now.tags["TITLE"] == "Right"
    assert not {"ISRC", "BARCODE", "TRACKNUMBER", "DISCNUMBER"} & set(now.tags)
    assert (now.lyrics, now.cover) == ("mine", FRONT)  # none found
    assert now.multi["GENRE"] == ["Rock", "Pop"]
    # Every entry that went is one the match, or the identifiers, replaced.
    gone = [e for e in before if e not in _native(song)]
    assert len(gone) <= 5, gone  # title, two artists, two identifiers
    assert _audio(song) == audio
    assert found["paths"] == [str(song)]  # lookups see the real file
    assert list(tmp_path.glob("*.bak*")) == []

    edit_history.undo("", edit_history.record("", song, "Fix Local Files", snapshot))
    back = tag_editor.read_file_tags(song)
    assert back.tags == snapshot["tags"] and back.multi == snapshot["multi"]
    assert (back.lyrics, back.cover) == ("mine", FRONT)
    assert len(_native(song)) == len(before)


@pytest.mark.parametrize("name", NAMES)
def test_a_found_cover_and_lyrics_replace_without_doubling(
    tmp_path: Path, name: str, found: dict[str, Any]
):
    song = _make(tmp_path, name)
    _add(song, {}, lyrics="mine", cover=FRONT)
    found.update(cover=GREEN, lyrics="theirs")
    assert _retag(song, _match()).success
    now = tag_editor.read_file_tags(song)
    assert (now.lyrics, now.cover) == ("theirs", GREEN)
    if name == "song.flac":
        assert [p.type for p in FLAC(str(song)).pictures].count(3) == 1


def test_identifiers_supplied_and_totals_on_another_album(
    tmp_path: Path, found: dict[str, Any]
):
    song = _make(tmp_path, "v24.mp3")
    _add(
        song,
        {
            "TRACKNUMBER": "3",
            "TRACKTOTAL": "12",
            "MUSICBRAINZ_ALBUMID": "old",
            "CATALOGNUMBER": "c",
            "UPC": "u",
            "ACOUSTID_ID": "a",
        },
    )
    found["mb"] = {"MUSICBRAINZ_ALBUMID": "new"}
    assert _retag(song, _match(track_number=4, isrc="NEWNEW")).success
    tags = _tags(song)
    assert (tags["TRACKNUMBER"], tags["TRACKTOTAL"]) == ("4", "12")
    assert (tags["MUSICBRAINZ_ALBUMID"], tags["ISRC"]) == ("new", "NEWNEW")
    assert not {"CATALOGNUMBER", "UPC", "ACOUSTID_ID"} & set(tags)

    assert _retag(song, _match(album="Other")).success
    tags = _tags(song)
    assert not {"TRACKNUMBER", "TRACKTOTAL"} & set(tags)


def test_comments_and_the_description_are_the_files_own(tmp_path: Path):
    song = _make(tmp_path, "v24.mp3")
    link = "https://example.com/track"
    assert _retag(song, _match(external_url=link)).success
    tags = ID3(str(song))
    assert [str(f) for f in tags.getall("COMM")] == ["a comment"]
    assert link in str(tags.getall("TXXX:DESCRIPTION")[0])
    assert tags.version[1] == 4 and tags["TCON"].text == ["Rock", "Pop"]
    tags.add(TXXX(encoding=3, desc="DESCRIPTION", text="my words"))
    tags.save(str(song))
    assert _retag(song, _match(external_url=link + "2")).success
    assert _tags(song)["DESCRIPTION"] == "my words"


def test_an_mp4_comment_is_not_replaced(tmp_path: Path):
    song = _make(tmp_path, "song.m4a")
    audio = MP4(str(song))
    audio["\xa9cmt"] = ["my comment"]
    audio.save()
    assert _retag(song, _match()).success
    assert MP4(str(song))["\xa9cmt"] == ["my comment"]


def test_the_link_comment_of_a_file_without_one_goes_on_undo(tmp_path: Path):
    song = tmp_path / "bare.mp3"
    song.write_bytes((b"\xff\xfb\x90\x00" + b"\x00" * 413) * 10)
    snapshot = edit_history.capture(song)
    link = "https://example.com/track"
    assert _retag(song, _match(external_url=link, track_number=2)).success
    tags = ID3(str(song))
    assert [str(f) for f in tags.getall("COMM")] == [link]
    assert tags.version[1] == 3 and str(tags["TRCK"]) == "2"
    assert "TPOS" not in tags
    edit_history.undo("", edit_history.record("", song, "Fix Local Files", snapshot))
    assert not ID3(str(song)).values()


@pytest.mark.parametrize("name", NAMES)
def test_a_file_without_tags_gets_the_whole_match(
    tmp_path: Path, name: str, found: dict[str, Any]
):
    song = _make(tmp_path, name)
    native = tagger.open_native_tags(song)
    if isinstance(native, ID3):
        native.delete(str(song))
    else:
        native.delete()
        getattr(native, "clear_pictures", lambda: None)()
        native.save()
    found.update(cover=GREEN, lyrics="words")
    metadata = _match(
        track_number=2, total_tracks=9, release_date="2001-02-03", isrc="X"
    )
    assert _retag(song, metadata).success
    now = tag_editor.read_file_tags(song)
    assert {"TITLE", "ARTIST", "ALBUM", "DATE", "TRACKNUMBER", "ISRC"} <= set(now.tags)
    assert (now.lyrics, now.cover) == ("words", GREEN)


def test_the_artist_separator_takes_effect(tmp_path: Path):
    song = _make(tmp_path, "song.flac")
    _add(song, {"ARTIST": "One, Two"})
    assert FLAC(str(song))["ARTIST"] == ["One", "Two"]
    assert _retag(song, _match(), artist_separator=" / ").success
    assert FLAC(str(song))["ARTIST"] == ["One / Two"]


def test_v23_dates_stay_v23(tmp_path: Path):
    song = _make(tmp_path, "v23.mp3")
    assert _retag(song, _match(release_date="2001-01-01")).success
    raw = ID3(str(song), translate=False)
    assert raw.version[1] == 3 and "TYER" in raw and "TDRC" not in raw


@pytest.mark.parametrize("step", ["merge_native_tags", "_write_tags_async"])
def test_a_failed_write_leaves_the_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, step: str
):
    song = _make(tmp_path, "song.flac")
    data = song.read_bytes()

    def fail(*_a: Any) -> None:
        raise OSError("disk full")

    module = tag_editor if step == "merge_native_tags" else tagger
    monkeypatch.setattr(module, step, fail)
    result = _retag(song, _match())
    assert not result.success and "disk full" in result.error
    assert song.read_bytes() == data


def test_tags_that_cannot_be_read_are_refused(tmp_path: Path):
    song = tmp_path / "broken.flac"
    song.write_bytes(b"not a flac")
    assert not _retag(song, _match()).success
    assert song.read_bytes() == b"not a flac"


def _extension(monkeypatch: pytest.MonkeyPatch, act: Any) -> None:
    async def run(_ids: Any, flac: Path, _url: str) -> list[str]:
        act(flac)
        return []

    async def enrich(**_k: Any) -> Any:
        return EnrichedMetadata()

    monkeypatch.setattr(metadata_enrichment, "enrich_metadata_async", enrich)
    monkeypatch.setattr(flacora, "lookup_ids", lambda _p: ["x"])
    monkeypatch.setattr(flacora, "run_metadata", run)


def test_a_metadata_extension_works_on_the_file_itself(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    song = _make(tmp_path, "song.flac")
    words, art = song.with_suffix(".lrc"), tmp_path / "cover.jpg"
    words.write_text("my own lyrics")
    art.write_text("mine")

    def only_if_missing(flac: Path) -> None:
        assert flac == song and FLAC(str(flac))["TITLE"] == ["Right"]
        for target in (flac.with_suffix(".lrc"), flac.parent / "cover.jpg"):
            if not target.exists():
                target.write_text("theirs")
        audio = FLAC(str(flac))
        audio["MOOD"] = "from the extension"
        audio.save()

    _extension(monkeypatch, only_if_missing)
    assert _retag(song, _match(), enrich=True).success
    assert _tags(song)["MOOD"] == "from the extension"
    assert (words.read_text(), art.read_text()) == ("my own lyrics", "mine")


def test_a_failed_merge_touches_nothing_beside_the_song(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    song = _make(tmp_path, "song.flac")
    _extension(monkeypatch, lambda flac: flac.with_suffix(".lrc").write_text("x"))

    def fail(*_a: Any) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(tag_editor, "merge_native_tags", fail)
    assert not _retag(song, _match(), enrich=True).success
    # The .bak of a failed retag stays, as before.
    left = sorted(p.name for p in tmp_path.iterdir() if p.is_file())
    assert left == ["song.flac", "song.flac.bak"]


def test_described_links_are_not_the_url(tmp_path: Path):
    song = _make(tmp_path, "v24.mp3")
    tags = ID3(str(song))
    tags.add(WXXX(encoding=3, desc="Artist page", url="http://artist"))
    tags.save(str(song))
    assert "URL" not in _tags(song)
    snapshot = edit_history.capture(song)

    def links() -> dict[str, str]:
        return {f.desc: f.url for f in ID3(str(song)).getall("WXXX")}

    assert _retag(song, _match(external_url="http://new")).success
    assert links() == {"Artist page": "http://artist", "": "http://new"}
    edit_history.undo("", edit_history.record("", song, "Fix", snapshot))
    assert links() == {"Artist page": "http://artist"}


@pytest.mark.parametrize("name", ["v24.mp3", "song.flac", "song.m4a"])
def test_another_album_takes_the_old_numbers(
    tmp_path: Path, name: str, found: dict[str, Any]
):
    song = _make(tmp_path, name)
    _add(song, {"TRACKNUMBER": "7", "TRACKTOTAL": "12", "DISCNUMBER": "2"})
    assert _retag(song, _match(album="New")).success
    assert not {"TRACKNUMBER", "TRACKTOTAL", "DISCNUMBER"} & set(_tags(song))
    # 1 from MusicBrainz is supplied, not a stand-in.
    found["mb"] = {"TRACKNUMBER": "1", "DISCNUMBER": "1", "TRACKTOTAL": "10"}
    assert _retag(song, _match(album="Third", track_number=0)).success
    tags = _tags(song)
    assert (tags["TRACKNUMBER"], tags["TRACKTOTAL"]) == ("1", "10")
    assert tags["DISCNUMBER"] == "1"


def test_a_total_inside_the_number_goes_with_it(tmp_path: Path):
    song = _make(tmp_path, "song.flac")
    _add(song, {"TRACKNUMBER": "7/12"})
    assert _retag(song, _match(album="New")).success
    assert "TRACKNUMBER" not in _tags(song)


def test_an_m4a_disc_total_is_not_invented(tmp_path: Path):
    song = _make(tmp_path, "song.m4a")
    audio = MP4(str(song))
    audio["disk"] = [(1, 3)]
    audio.save()
    assert _retag(song, _match(disc_number=2)).success
    assert MP4(str(song))["disk"] == [(2, 3)]
    _add(song, {"DISCTOTAL": ""})
    _add(song, {"DISCNUMBER": "3"})
    assert MP4(str(song))["disk"] == [(3, 0)]


def test_a_wavpack_disc_without_a_total_stays(tmp_path: Path):
    song = _make(tmp_path, "song.wv")
    assert _retag(song, _match(disc_number=2)).success
    assert _tags(song)["DISCNUMBER"] == "2"
    _add(song, {"DISCNUMBER": "3"})
    assert _tags(song)["DISCNUMBER"] == "3"


@pytest.mark.parametrize("name", NAMES)
def test_a_year_does_not_shorten_the_date(
    tmp_path: Path, name: str, found: dict[str, Any]
):
    song = _make(tmp_path, name)
    _add(song, {"DATE": "1999-03-02"})
    assert _retag(song, _match(release_date="1999-03-02")).success
    assert _tags(song)["DATE"] == "1999-03-02"
    assert _retag(song, _match(release_date="2001-02-03")).success
    assert _tags(song)["DATE"] == "2001"


def test_a_year_does_not_shorten_the_original_date(
    tmp_path: Path, found: dict[str, Any]
):
    song = _make(tmp_path, "song.flac")
    _add(song, {"ORIGINALDATE": "1987-06-05"})
    found["mb"] = {"ORIGINALDATE": "1987"}
    assert _retag(song, _match()).success
    assert _tags(song)["ORIGINALDATE"] == "1987-06-05"


@pytest.mark.parametrize("name", ["v24.mp3", "song.flac", "song.m4a", "song.wv"])
def test_the_companions_of_a_changed_name_go_and_come_back(tmp_path: Path, name: str):
    song = _make(tmp_path, name)
    companions = {
        "TITLESORT": "a",
        "ALBUMSORT": "b",
        "ARTISTS": "c",
        "ALBUMARTISTS": "d",
        "ALBUM ARTIST": "e",
    }
    companions |= {"ARTISTSORT": "f", "ALBUMARTISTSORT": "g"}
    if name == "song.wv":
        del companions["ALBUM ARTIST"]  # that item is the album artist there
    _add(song, companions)
    had = _tags(song)
    assert companions.items() <= had.items()
    snapshot = edit_history.capture(song)
    assert _retag(song, _match(album="New")).success
    assert not set(companions) & set(_tags(song))
    edit_history.undo("", edit_history.record("", song, "Fix", snapshot))
    assert _tags(song) == had


@pytest.mark.parametrize("name", ["v24.mp3", "song.m4a"])
def test_undoing_an_older_row_leaves_what_it_could_not_see(tmp_path: Path, name: str):
    song = _make(tmp_path, name)
    _add(song, {"TITLESORT": "sort"})
    if name == "v24.mp3":
        tags = ID3(str(song))
        tags.add(WXXX(encoding=3, desc="Artist", url="http://artist"))
        tags.save(str(song))
    before = _native(song)
    snapshot = edit_history.capture(song)
    _add(song, {"TITLE": "New"})
    edit_id = edit_history.record("", song, "Tag editor", snapshot)
    # As the version before stored it: no sort names, a described link as URL.
    with db.transaction() as conn:
        for column in ("before", "after"):
            row = conn.execute(f"SELECT {column} FROM library_edits").fetchone()
            data = json.loads(row[column])
            data["tags"].pop("TITLESORT")
            if name == "v24.mp3":
                data["tags"]["URL"] = "http://artist"
            del data["multi"]
            conn.execute(f"UPDATE library_edits SET {column} = ?", (json.dumps(data),))
    edit_history.undo("", edit_id)
    assert len(_native(song)) == len(before)
    assert _tags(song)["TITLESORT"] == "sort" and "URL" not in _tags(song)
    assert _tags(song)["TITLE"] == "Song"


def test_a_fix_with_an_extension_and_chained_edits_all_undo(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    song = _make(tmp_path, "song.flac")
    first = tag_editor.read_file_tags(song)
    snapshot = edit_history.capture(song)

    def act(flac: Path) -> None:
        audio = FLAC(str(flac))
        audio["MOOD"] = "from the extension"
        audio["GENRE"] = ["x", "y"]
        audio.save()

    _extension(monkeypatch, act)
    assert _retag(song, _match(), enrich=True).success
    fix = edit_history.record("", song, "Fix", snapshot)
    second = tag_editor.read_file_tags(song)
    snapshot = edit_history.capture(song)
    _add(song, {"TITLE": "Mine", "MOOD": ""})
    edit = edit_history.record("", song, "Tag editor", snapshot)

    edit_history.undo("", edit)
    back = tag_editor.read_file_tags(song)
    assert (back.tags, back.multi) == (second.tags, second.multi)
    edit_history.undo("", fix)
    back = tag_editor.read_file_tags(song)
    assert (back.tags, back.multi) == (first.tags, first.multi)


@pytest.mark.parametrize("name", ["v24.mp3", "song.flac", "song.m4a", "song.wv"])
def test_a_total_without_a_number_is_ignored(
    tmp_path: Path, name: str, found: dict[str, Any]
):
    song = _make(tmp_path, name)
    _add(song, {"TRACKNUMBER": "7"})
    found["mb"] = {"TRACKTOTAL": "10", "DISCTOTAL": "2"}
    assert _retag(song, _match(album="New")).success
    assert not {"TRACKNUMBER", "TRACKTOTAL", "DISCNUMBER", "DISCTOTAL"} & set(
        _tags(song)
    )


def test_itunes_artist_sort_atoms_go_and_come_back(tmp_path: Path):
    song = _make(tmp_path, "song.m4a")
    audio = MP4(str(song))
    audio["soar"], audio["soaa"] = ["Old, X"], ["Old, Y"]
    audio.save()
    snapshot = edit_history.capture(song)
    assert _retag(song, _match()).success
    assert not {"soar", "soaa"} & set(MP4(str(song)).keys())
    edit_history.undo("", edit_history.record("", song, "Fix", snapshot))
    audio = MP4(str(song))
    assert (audio["soar"], audio["soaa"]) == (["Old, X"], ["Old, Y"])
