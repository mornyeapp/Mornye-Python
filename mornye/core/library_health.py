"""What is wrong with a file already in the library, from its own tags.

The local scan (Fix Local Files) has always said how sure a *match* is:
"Ready" or "Check". It never said whether the file needed fixing at all —
a track downloaded during a bulk run with no cover, "Unknown Artist", no
lyrics, or synced lyrics whose timing belongs to another recording looked
exactly like a healthy one. These checks answer that, from what is
already embedded, with no network:

* metadata: no title, no artist (or a placeholder such as "Unknown"), no
  album, no cover;
* lyrics: none, plain text only, "synced" with every stamp at 00:00, timed
  for a different length than the file, piled onto one timestamp, starting
  only past half of the file, or mostly in another script than
  the tags (Chinese lyrics on an English song, a common wrong match), or
  with censored words another copy may have (core/local_uncensor.py).

``lyrics_fit_duration`` and ``stamps_collapsed`` are also what the lyrics
fetch uses to turn down a broken synced answer (core/lyrics.py).
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable

from .lyrics_uncensor import count_masks, is_clean_edition

#: Values that stand for "no artist / no title" rather than a real one.
PLACEHOLDER_NAMES = frozenset(
    {
        "",
        "unknown",
        "unknown artist",
        "unknown title",
        "unknown album",
        "various",
        "various artists",
        "none",
        "untitled",
    }
)

_STAMP = re.compile(r"\[(\d{1,3}):(\d{2}(?:[.:]\d{1,3})?)\]")
#: Han, kana, hangul, Cyrillic and Thai. Devanagari, Gurmukhi and Arabic are
#: left out on purpose: Hindi, Punjabi and Urdu lyrics on a song whose tags
#: are romanised are right, not a wrong match.
_FOREIGN = re.compile("[Ѐ-ӿ฀-๿぀-ヿ㐀-䶿一-鿿가-힯]")
FOREIGN_RATIO_LIMIT = 0.10
#: Slack past the file's end for the last stamp (outros, fade-outs).
END_SLACK_S = 5.0
#: The last stamp must reach this share of the file: lyrics that stop at a
#: third of the song were timed for a shorter edit, or another track.
MIN_COVERAGE = 0.4

#: Issue codes, in the order the UI lists them.
ISSUES = (
    "missing_title",
    "missing_artist",
    "missing_album",
    "missing_cover",
    "lyrics_missing",
    "lyrics_unsynced",
    "lyrics_zero_stamps",
    "lyrics_timing",
    "lyrics_wrong_script",
    "lyrics_censored",
)


def is_placeholder(value: str | None) -> bool:
    return str(value or "").strip().lower() in PLACEHOLDER_NAMES


def stamp_seconds(text: str | None) -> list[float]:
    out: list[float] = []
    for minutes, seconds in _STAMP.findall(text or ""):
        try:
            out.append(int(minutes) * 60 + float(seconds.replace(":", ".")))
        except ValueError:
            continue
    return out


def foreign_ratio(text: str | None) -> float:
    letters = [c for c in text or "" if c.isalpha()]
    if not letters:
        return 0.0
    return sum(1 for c in letters if _FOREIGN.match(c)) / len(letters)


def has_foreign_script(values: Iterable[str | None]) -> bool:
    return any(_FOREIGN.search(str(v or "")) for v in values)


#: Lines needed before "stops well short of the end" means anything: a
#: short fragment, or a song that is mostly instrumental, legitimately ends
#: its lyrics early.
MIN_LINES_FOR_COVERAGE = 8


def lyrics_fit_duration(
    text: str | None, duration_s: float, *, require_coverage: bool = True
) -> bool:
    """Whether synced lyrics are timed for a file `duration_s` long.

    True for plain lyrics and when the length is unknown: there is nothing
    to compare. False for stamps that run past the end — and, with
    `require_coverage`, for full lyrics that stop well short of it.
    """
    if not duration_s or duration_s <= 0:
        return True
    stamps = stamp_seconds(text)
    if not stamps:
        return True
    last = max(stamps)
    if last > duration_s + END_SLACK_S:
        return False
    if require_coverage and len(stamps) >= MIN_LINES_FOR_COVERAGE:
        return last >= MIN_COVERAGE * duration_s
    return True


def zero_stamped(text: str | None) -> bool:
    """Synced in form only: every line at 00:00 (or all but one)."""
    stamps = stamp_seconds(text)
    return len(stamps) >= 3 and sum(1 for s in stamps if s > 0) < 2


def stamps_collapsed(text: str | None) -> bool:
    """Broken timing: most lines piled onto one timestamp.

    Three lines at least: a bilingual LRC puts two on every stamp.
    """
    stamps = stamp_seconds(text)
    if len(stamps) < 4:
        return False
    most = Counter(round(s, 1) for s in stamps).most_common(1)[0][1]
    return most >= 3 and most > 0.4 * len(stamps)


def lyrics_issue(
    text: str | None,
    duration_s: float = 0,
    tag_values: Iterable[str | None] = (),
) -> str | None:
    """The one thing wrong with a file's lyrics, or None."""
    body = (text or "").strip()
    tag_values = tuple(tag_values)
    if not body:
        return "lyrics_missing"
    if foreign_ratio(body) > FOREIGN_RATIO_LIMIT and not has_foreign_script(tag_values):
        return "lyrics_wrong_script"
    if not stamp_seconds(body):
        return "lyrics_unsynced"
    if zero_stamped(body):
        return "lyrics_zero_stamps"
    if not lyrics_fit_duration(body, duration_s) or stamps_collapsed(body):
        return "lyrics_timing"
    # Intros are long sometimes, not half the song. Not part of
    # lyrics_fit_duration: the fetch must not turn an answer down for this.
    if duration_s and duration_s > 0 and min(stamp_seconds(body)) > duration_s / 2:
        return "lyrics_timing"
    if not is_clean_edition(*tag_values) and count_masks(body):
        return "lyrics_censored"
    return None


def file_issues(
    *,
    title: str | None,
    artist: str | None,
    album: str | None,
    has_cover: bool,
    lyrics: str | None,
    duration_ms: int = 0,
    sidecar_lyrics: Iterable[str] = (),
    clean_advisory: bool = False,
) -> list[str]:
    """Every issue code for one file, in ISSUES order."""
    found: list[str] = []
    if is_placeholder(title):
        found.append("missing_title")
    if is_placeholder(artist):
        found.append("missing_artist")
    if is_placeholder(album):
        found.append("missing_album")
    if not has_cover:
        found.append("missing_cover")
    issue = lyrics_issue(lyrics, (duration_ms or 0) / 1000, (title, artist, album))
    if issue:
        found.append(issue)
    # Censored words can be put back next to any other lyrics problem (plain,
    # unsynced text included), except lyrics that are another song's.
    if (
        issue not in ("lyrics_censored", "lyrics_wrong_script")
        and not is_clean_edition(title, album)
        and any(count_masks(t) for t in (lyrics or "", *sidecar_lyrics))
    ):
        found.append("lyrics_censored")
    # Tagged as the clean version: censored on purpose.
    if clean_advisory and "lyrics_censored" in found:
        found.remove("lyrics_censored")
    return found
