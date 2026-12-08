"""The library id a Link host announces, the same for a shared library."""

from __future__ import annotations

import unicodedata

from mornye.core.connect.resolver import library_id


def test_same_files_mounted_elsewhere_give_the_same_id():
    mac = [
        ("/Volumes/Music/Drake/Views/12 Passionfruit.flac", 31_000_000),
        ("/Volumes/Music/Lil Peep/Belgium/01 Belgium.flac", 25_000_000),
    ]
    linux = [
        ("/mnt/nas/Music/Lil Peep/Belgium/01 Belgium.flac", 25_000_000),
        ("/mnt/nas/Music/Drake/Views/12 Passionfruit.flac", 31_000_000),
    ]
    assert library_id(mac) == library_id(linux) != ""


def test_decomposed_names_match_composed_ones():
    name = "Café/Été.flac"
    decomposed = unicodedata.normalize("NFD", name)
    assert library_id([(f"/a/{name}", 1)]) == library_id([(f"/b/{decomposed}", 1)])


def test_a_different_file_or_size_changes_the_id():
    base = [("/m/A/one.flac", 10), ("/m/A/two.flac", 20)]
    assert library_id(base) != library_id(base[:1])
    assert library_id(base) != library_id([("/m/A/one.flac", 11), base[1]])


def test_an_empty_library_has_no_id():
    assert library_id([]) == ""
