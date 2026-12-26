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


def test_lines_piled_on_one_timestamp_are_bad_timing() -> None:
    piled = "[00:10.00]a\n[00:40.00]b\n[00:40.02]c\n[00:40.00]d\n[01:40.00]e"
    assert H.lyrics_issue(piled, 120) == "lyrics_timing"
    assert H.lyrics_issue(piled) == "lyrics_timing"  # no length needed


def test_a_bilingual_lrc_is_not_piled() -> None:
    for pairs in (2, 3):
        both = "\n".join(
            f"[00:{10 * i:02d}.00]line\n[00:{10 * i:02d}.00]riga"
            for i in range(1, pairs + 1)
        )
        assert H.lyrics_issue(both, 20 * pairs) is None


def test_a_first_line_past_half_the_file_is_bad_timing() -> None:
    late = "[01:40.00]a\n[02:00.00]b"
    assert H.lyrics_issue(late, 180) == "lyrics_timing"
    assert H.lyrics_issue(late, 240) is None
    # The fetch does not turn an answer down for a long intro.
    assert H.lyrics_fit_duration(late, 180, require_coverage=False)
