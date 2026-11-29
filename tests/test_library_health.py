"""core/library_health.py — what needs fixing in a file already downloaded."""

from __future__ import annotations

from mornye.core import library_health as H

SYNCED = "\n".join(
    f"[{m:02d}:{s:02d}.00]line {i}"
    for i, (m, s) in enumerate(
        [
            (0, 10),
            (0, 30),
            (0, 50),
            (1, 10),
            (1, 30),
            (1, 50),
            (2, 10),
            (2, 30),
            (2, 50),
        ]
    )
)


def test_a_complete_file_has_no_issues() -> None:
    assert (
        H.file_issues(
            title="Song",
            artist="Artist",
            album="Album",
            has_cover=True,
            lyrics=SYNCED,
            duration_ms=180_000,
        )
        == []
    )


def test_placeholders_and_a_missing_cover_are_issues() -> None:
    assert H.file_issues(
        title="Unknown",
        artist="Various Artists",
        album="",
        has_cover=False,
        lyrics=SYNCED,
        duration_ms=180_000,
    ) == ["missing_title", "missing_artist", "missing_album", "missing_cover"]


def test_lyrics_problems_are_told_apart() -> None:
    assert H.lyrics_issue("", 180) == "lyrics_missing"
    assert H.lyrics_issue("just words\nno timing", 180) == "lyrics_unsynced"
    zero = "[00:00.00]a\n[00:00.00]b\n[00:00.00]c\n[00:00.00]d"
    assert H.lyrics_issue(zero, 180) == "lyrics_zero_stamps"
    assert H.lyrics_issue(SYNCED, 120) == "lyrics_timing"  # runs past the end
    assert H.lyrics_issue(SYNCED, 600) == "lyrics_timing"  # stops far short
    assert H.lyrics_issue(SYNCED, 180) is None


def test_another_script_is_wrong_only_when_the_tags_are_not_in_it() -> None:
    chinese = "[00:10.00]作词 我爱你\n[00:20.00]你好世界"
    assert H.lyrics_issue(chinese, 30, ("Love Song", "Artist")) == "lyrics_wrong_script"
    assert H.lyrics_issue(chinese, 30, ("我爱你", "歌手")) is None


def test_hindi_lyrics_on_romanised_tags_are_fine() -> None:
    hindi = "[00:10.00]तुम ही हो\n[00:20.00]अब तुम ही हो"
    assert H.lyrics_issue(hindi, 30, ("Tum Hi Ho", "Arijit Singh")) is None


def test_a_short_fragment_is_not_called_badly_timed() -> None:
    # Two lines at the start of a long song: too little to judge coverage.
    assert H.lyrics_fit_duration("[00:02.00]a\n[00:05.00]b", 278)
    # Past the end is wrong whatever the length.
    assert not H.lyrics_fit_duration("[05:00.00]a", 278)
    # The fetch only turns down what runs past the end.
    assert H.lyrics_fit_duration(SYNCED, 600, require_coverage=False)
