"""A song without its own cover shows its album's: a picture in its folder,
else another song of the same album there (core/library_scan.py)."""

from __future__ import annotations

import io
from pathlib import Path

import pytest
from PIL import Image

from mornye.core import library_scan
from mornye.core.tagger import EmbeddedTags


def _jpeg(color: str) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (8, 8), color).save(out, format="JPEG")
    return out.getvalue()


RED, BLUE = _jpeg("red"), _jpeg("blue")


@pytest.fixture
def album(tmp_path, monkeypatch):
    """A folder of songs; `tags[name]` is (album, cover) for each."""
    tags: dict[str, tuple[str, bytes | None]] = {}
    reads: list[str] = []

    def fake_read(path, *, include_cover=True):
        reads.append(Path(path).name)
        name_album, cover = tags[Path(path).name]
        return EmbeddedTags(tags={"ALBUM": name_album}, cover_data=cover)

    monkeypatch.setattr(library_scan, "read_embedded_tags", fake_read)
    library_scan._album_cover_sources.clear()

    def add(name: str, album_name: str, cover: bytes | None) -> Path:
        tags[name] = (album_name, cover)
        path = tmp_path / name
        path.write_bytes(b"audio")
        return path

    add.reads = reads  # type: ignore[attr-defined]
    return add


def _color(jpeg: bytes | None) -> tuple[int, int, int]:
    assert jpeg is not None
    with Image.open(io.BytesIO(jpeg)) as img:
        r, g, b = img.convert("RGB").getpixel((4, 4))
    return (r > 128, g > 128, b > 128)


def test_own_cover_first(album) -> None:
    song = album("a.m4a", "Chi more pe'mme", BLUE)
    album("b.m4a", "Chi more pe'mme", RED)
    assert _color(library_scan.thumbnail_jpeg(song)) == (False, False, True)


def test_another_song_of_the_album(album) -> None:
    song = album("a.m4a", "Chi more pe'mme", None)
    album("b.m4a", "Other album", BLUE)
    album("c.m4a", "chi more  PE'MME", RED)
    assert _color(library_scan.thumbnail_jpeg(song)) == (True, False, False)


def test_folder_picture_wins_over_other_songs(album, tmp_path) -> None:
    song = album("a.m4a", "X", None)
    album("b.m4a", "X", RED)
    (tmp_path / "Cover.JPG").write_bytes(BLUE)
    assert _color(library_scan.thumbnail_jpeg(song)) == (False, False, True)


def test_no_cover_anywhere(album) -> None:
    song = album("a.m4a", "X", None)
    album("b.m4a", "Y", RED)
    assert library_scan.thumbnail_jpeg(song) is None


def test_the_album_is_looked_up_once(album) -> None:
    songs = [album(f"{n}.m4a", "X", None) for n in "abc"]
    album("d.m4a", "X", RED)
    for song in songs:
        assert library_scan.thumbnail_jpeg(song) is not None
    # Each song reads itself; the siblings are searched only for the first.
    searched = album.reads.count("b.m4a") + album.reads.count("c.m4a")
    assert searched <= 4


def test_album_cover_says_its_type(album, tmp_path) -> None:
    song = album("a.m4a", "X", None)
    album("b.m4a", "X", RED)
    assert library_scan.album_cover(song, "X") == (RED, "image/jpeg")
    png = io.BytesIO()
    Image.new("RGB", (8, 8), "blue").save(png, format="PNG")
    (tmp_path / "cover.png").write_bytes(png.getvalue())
    library_scan._album_cover_sources.clear()
    assert library_scan.album_cover(song, "X") == (png.getvalue(), "image/png")
    assert library_scan.album_cover(song, "Nothing") is not None  # the folder's
    (tmp_path / "cover.png").unlink()
    library_scan._album_cover_sources.clear()
    assert library_scan.album_cover(song, "Nothing") is None


def test_the_player_shows_the_album_cover(album, monkeypatch) -> None:
    import base64
    from types import SimpleNamespace

    from mornye.api_mixins.library_tools import LibraryToolsMixin
    from mornye.core import tag_editor

    song = album("a.m4a", "X", None)
    album("b.m4a", "X", RED)
    monkeypatch.setattr(
        tag_editor,
        "read_file_tags",
        lambda path: SimpleNamespace(
            tags={"TITLE": "A", "ALBUM": "X"}, lyrics="", cover=None, cover_mime=""
        ),
    )
    out = LibraryToolsMixin._now_playing(object(), str(song), {})
    assert out["cover"] == "data:image/jpeg;base64," + base64.b64encode(RED).decode()
