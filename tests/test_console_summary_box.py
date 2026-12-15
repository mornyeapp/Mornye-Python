"""The SESSION SUMMARY box: a straight right border and the whole reason.

Its FAILURES row was a column short, every failure was preceded by a blank
line with no border, and the reason was cut at 18 characters ("No enabled
provide", "HTTP 503 Service U").
"""

from __future__ import annotations

from mornye.core import console


def _box(failed) -> list[str]:
    lines: list[str] = []
    real = console._write
    console._write = lambda text: lines.extend(text.strip("\n").split("\n"))
    try:
        console.print_summary(len(failed), 0, 0, failed, 70.0)
    finally:
        console._write = real
    return lines


def test_every_row_has_the_same_width_and_a_border():
    rows = _box(
        [
            ("Prelude", "Dou Wei", "HTTP 503"),
            ("前奏", "窦唯", "Track not available"),
            ("A" * 90, "B" * 40, "x"),
        ]
    )
    widths = {console._display_width(row) for row in rows}
    assert widths == {console._BANNER_WIDTH + 2}
    assert all(row[0] in "╔╠║╚" and row[-1] in "╗╣║╝" for row in rows)


def test_the_reason_is_not_cut_short():
    reason = "No enabled provider offers Hi-Res Lossless (quality fallback is off)"
    text = " ".join(row.strip("║ ") for row in _box([("Prelude", "Dou Wei", reason)]))
    assert "(quality fallback is off)" in text
    assert "HTTP 503 Service Unavailable" in " ".join(
        _box([("Prelude", "Dou Wei", "HTTP 503")])
    )
