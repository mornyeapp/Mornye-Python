"""Put censored words back into lyrics from other copies of the same song.

A word is only ever taken from another source, never guessed from a list: it
has to fit the letters the mask leaves visible and stand between the same
neighbouring words. When in doubt the mask stays.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass

from .text_match import _DIFFERENT_RECORDING_RE

#: Clean-edition spellings _DIFFERENT_RECORDING_RE does not cover.
_CLEAN_EDITION_RE = re.compile(
    r"\bradio[- ]clean\b"
    r"|[(\[]\s*clean(?:\s+(?:album|radio edit))?\s*[)\]]"
    r"|\s-\s+clean\s*$",
    re.IGNORECASE,
)

_TAG = re.compile(
    r"\[\d{1,3}:\d{1,2}(?:[.:]\d{1,3})?\]"
    r"|<\d{1,3}:\d{1,2}(?:[.:]\d{1,3})?>"
    r"|(?<![^\s\]>])v[1-9]\d?:"  # Apple's voice prefix
)
#: ID tags, and Mornye's translation rows (core/lyric_tags.py): not lyrics.
_HEADER_LINE = re.compile(
    r"^\s*\[(?:ti|ar|al|au|by|re|ve|offset|length|x-[a-z0-9_-]+):.*\]\s*$", re.I
)
#: "*laughs*", "**chorus**": asterisks around words, not in place of letters.
_EMPHASIS = re.compile(r"(?<![\w*])(\*{1,2})(?=\w)[^*\n]*?(?<=\w)\1(?![\w*])")
#: "wait--what", "uh--huh", "I--I": words and a dash. Hyphens hide letters
#: only after a word's single first letter ("f--k").
_WORD_DASH = re.compile(
    r"(?<=[^\W\d_])(?<!(?<![\w-])[a-hj-np-z])-{2,}(?=[^\W\d_])", re.IGNORECASE
)
#: Accents written apart from their letter (NFD text) are part of the word.
_ACCENTS = "\u0300-\u036f"
_TOKEN = re.compile(
    rf"(?:[^\W_]|[{_ACCENTS}*'’]|(?<=[^\W_])(?:-{{2,}}|_{{2,}})(?=[^\W_]))+"
)
_BEFORE = rf"(?<=[^\W\d_]|[{_ACCENTS}])"
_MASK = re.compile(
    r"\*{2,}" rf"|{_BEFORE}\*(?=[^\W\d_])" rf"|{_BEFORE}(?:-{{2,}}|_{{2,}})(?=[^\W\d_])"
)
_HIDDEN = re.compile(r"\*+|-{2,}|_{2,}")
_APOSTROPHES = str.maketrans("", "", "'’")
#: Neighbouring words compared on each side of a mask.
_CONTEXT = 4
#: Places a mask is compared with at most. No song comes near it; text that
#: repeats one phrase thousands of times keeps its masks instead of costing
#: every mask times every word.
_MAX_SPOTS = 500


@dataclass(slots=True)
class _Word:
    start: int  # offsets in the original text; -1 when a tag splits the word
    end: int
    raw: str
    key: str  # what neighbours are compared by
    masked: bool


def _plain(word: str) -> str:
    """`word` as it is compared: one form of each accent, no apostrophes."""
    return unicodedata.normalize("NFC", word.lower()).translate(_APOSTROPHES)


def is_clean_edition(*names: str | None) -> bool:
    """A title or album whose words are censored on purpose."""
    for name in names:
        marks = (m.lower() for m in _DIFFERENT_RECORDING_RE.findall(name or ""))
        if _CLEAN_EDITION_RE.search(name or "") or any(
            "clean" in mark or mark == "censored" for mark in marks
        ):
            return True
    return False


def _lines(text: str) -> list[list[_Word]]:
    """The words of each line, stamps and word tags left out."""
    out: list[list[_Word]] = []
    offset = 0
    for line in text.split("\n"):
        start, offset = offset, offset + len(line) + 1
        if _HEADER_LINE.match(line):
            continue
        kept: list[str] = []
        where: list[int] = []  # position in `text` of each kept character
        last = 0
        for tag in [*_TAG.finditer(line), None]:
            stop = tag.start() if tag else len(line)
            kept.append(line[last:stop])
            where.extend(range(start + last, start + stop))
            last = tag.end() if tag else stop
        clean = "".join(kept)
        for pattern in (_EMPHASIS, _WORD_DASH):
            # Same length, so `where` still lines up.
            clean = pattern.sub(
                lambda m: m[0].replace("*", " ").replace("-", " "), clean
            )
        words: list[_Word] = []
        for match in _TOKEN.finditer(clean):
            begin, end = match.span()
            raw = match[0]
            # Quotes, and single asterisks around a masked word, stay put.
            while raw and raw[0] in "'’":
                raw, begin = raw[1:], begin + 1
            while raw and raw[-1] in "'’":
                raw, end = raw[:-1], end - 1
            if (
                len(raw) > 4
                and raw[0] == raw[-1] == "*"
                and "*" not in raw[1] + raw[-2]
            ):
                raw, begin, end = raw[1:-1], begin + 1, end - 1
            masked = bool(_MASK.search(raw))
            key = "" if masked else _plain(raw).strip("*")
            if not masked and not key:
                continue
            first, final = where[begin], where[end - 1] + 1
            if final - first != end - begin:
                first = final = -1
            words.append(_Word(first, final, raw, key, masked))
        # A line that is nothing but asterisks is a separator, not a word.
        if all(w.masked and not any(map(str.isalpha, w.raw)) for w in words):
            words = []
        if words:
            out.append(words)
    return out


def count_masks(text: str) -> int:
    """How many censored words `text` has."""
    if not any(mark in text for mark in ("*", "--", "__")):
        return 0
    return sum(word.masked for line in _lines(text) for word in line)


def _parts(mask: str) -> list[str]:
    """The visible letters around each hidden run of a mask."""
    return [_plain(p) for p in _HIDDEN.split(mask)]


def _fits(parts: list[str], word: str) -> bool:
    """Whether `word` has the visible letters, with at least one more letter
    for every hidden run (how many asterisks there are says nothing)."""
    first, *middle, last = parts
    if not word.startswith(first) or not word.endswith(last):
        return False
    position = len(first)
    for part in middle:
        found = word.find(part, position + 1)
        if found < 0:
            return False
        position = found + len(part)
    return len(word) - len(last) > position


def _agreeing(mine: list[_Word], theirs: list[_Word]) -> int:
    """How many neighbours match, counting outwards from the mask."""
    count = 0
    for word, other in zip(mine, theirs, strict=False):
        if other.masked:
            break
        if word.masked:
            if not _fits(_parts(word.raw), other.key):
                break
        elif word.key != other.key:
            break
        count += 1
    return count


def _enough(left: int, right: int, has_left: int, has_right: int, seen: int) -> bool:
    """Whether the neighbours that agree (`left`, `right`, out of `has_left`
    and `has_right` on the mask's line) vouch for a mask showing `seen`
    letters."""
    if has_left and has_right:
        if not seen:
            return (
                left >= min(2, has_left)
                and right >= min(2, has_right)
                and left + right >= 3
            )
        return bool(left and right) and left + right >= min(3, has_left + has_right)
    # At the edge of a line: the rest of the line has to carry it.
    agreed, available = left + right, has_left + has_right
    if not seen:
        return agreed == available >= 3
    return agreed >= min(2, available) and (agreed >= 2 or seen >= 2)


def _cased(word: str, mask: str, first_in_line: bool, line_upper: bool) -> str:
    seen = "".join(c for c in mask if c.isalpha())
    if line_upper or (len(seen) >= 2 and seen.isupper()):
        return word.upper()
    if seen or (len(word) > 1 and word.isupper()):
        word = word.lower()
    if mask[0].isupper() or (not seen and first_in_line):
        word = word[:1].upper() + word[1:]
    return word


def restore(
    text: str, sources: Sequence[str], used: set[int] | None = None
) -> tuple[str, int]:
    """(`text` with the censored words the sources agree on, masks left).

    Only the masked words change. A word only one source has must also be as
    long as its mask, which has to show a letter, and have four letters or two
    of them visible: a mask showing none needs two sources. `used`,
    when given, collects the indexes of the sources a word was taken from.
    """
    streams = [
        [w for line in _lines(unicodedata.normalize("NFC", s)) for w in line]
        for s in sources
    ]
    # Where each word stands next to another: (source, position) by neighbour.
    after: dict[str, list[tuple[int, int]]] = {}
    before: dict[str, list[tuple[int, int]]] = {}
    for number, stream in enumerate(streams):
        for position, word in enumerate(stream):
            if not word.masked:
                after.setdefault(word.key, []).append((number, position + 1))
                before.setdefault(word.key, []).append((number, position - 1))

    def find(mask: str, left: list[_Word], right: list[_Word]) -> tuple[str, int]:
        """The one word the best-matching places agree on, and its source."""
        parts = _parts(mask)
        seen = sum(map(len, parts))
        anchors = []
        if left and not left[0].masked:
            anchors.append(set(after.get(left[0].key, ())))
        if right and not right[0].masked:
            anchors.append(set(before.get(right[0].key, ())))
        # With words on both sides, both have to match (see _enough).
        spots = set.intersection(*anchors) if anchors else set()
        if len(spots) > _MAX_SPOTS:
            return "", -1
        best = 0
        found: dict[str, tuple[str, int]] = {}
        backers: dict[str, set[int]] = {}
        for number, position in sorted(spots):
            stream = streams[number]
            if not 0 <= position < len(stream):
                continue
            word = stream[position]
            if word.masked or not _fits(parts, word.key):
                continue
            a = _agreeing(left, stream[max(0, position - _CONTEXT) : position][::-1])
            b = _agreeing(right, stream[position + 1 : position + 1 + _CONTEXT])
            if not _enough(a, b, len(left), len(right), seen):
                continue
            backers.setdefault(word.key, set()).add(number)
            if a + b < best:
                continue
            if a + b > best:
                best, found = a + b, {}
            found.setdefault(word.key, (word.raw, number))
        if len(found) != 1:
            return "", -1
        [(key, answer)] = found.items()
        alone = len(backers[key]) < 2
        sure = (
            seen > 0 and len(key) == len(_plain(mask)) and (len(key) >= 4 or seen >= 2)
        )
        return ("", -1) if alone and not sure else answer

    remaining = 0
    changes: list[tuple[int, int, str]] = []
    memo: dict[tuple, tuple[str, int]] = {}
    for line in _lines(text):
        letters = "".join(c for w in line if not w.masked for c in w.raw if c.isalpha())
        line_upper = len(letters) >= 2 and letters.isupper()
        for index, word in enumerate(line):
            if not word.masked:
                continue
            left = line[max(0, index - _CONTEXT) : index][::-1]
            right = line[index + 1 : index + 1 + _CONTEXT]
            key = (
                word.raw,
                tuple(w.raw.lower() for w in left),
                tuple(w.raw.lower() for w in right),
            )
            if key not in memo:
                memo[key] = find(word.raw, left, right)
            replacement, number = memo[key]
            if not replacement or word.start < 0:
                remaining += 1
                continue
            replacement = _cased(replacement, word.raw, index == 0, line_upper)
            changes.append((word.start, word.end, replacement))
            if used is not None:
                used.add(number)

    pieces: list[str] = []
    last = 0
    for start, end, replacement in changes:
        pieces += [text[last:start], replacement]
        last = end
    return "".join([*pieces, text[last:]]), remaining
