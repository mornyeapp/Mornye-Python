"""core/transcripts.py — podcast transcripts (Podcasting 2.0).

An episode's ``<podcast:transcript>`` files (SRT, WebVTT, JSON segments,
LRC, HTML or plain text) read into ``{start, end, text, speaker}`` rows of
plain text, `start` being None when the publisher gave no times. What was
read is kept on disk per account, so a downloaded episode has it offline.
"""

from __future__ import annotations

import hashlib
import html
import itertools
import json
import logging
import math
import re
import shutil
import threading
import time
from collections.abc import Iterator
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

from . import spoken
from .atomic_io import write_json_atomic
from .paths import data_path

logger = logging.getLogger(__name__)

MAX_BYTES = 8 << 20
#: HTML and plain text are read only this far: they cost the most to parse.
MAX_PROSE_CHARS = 2 << 20
#: Cues collected before they are joined into at most MAX_LINES lines.
MAX_CUES = 100_000
#: A JSON file with more values than this is not parsed at all.
MAX_JSON_VALUES = 1_000_000
MAX_LINES = 20_000
MAX_LINE_CHARS = 2000
MAX_TOTAL_CHARS = 2_000_000
MAX_CANDIDATES = 5
#: For all of an episode's files together.
TOTAL_TIMEOUT_S = 30.0
#: Cues are joined into a line no longer than this, over pauses this short.
JOIN_CHARS = 200
JOIN_GAP_S = 2.0

_CLOCK = r"(?:\d{1,4}:)?\d{1,2}:\d{2}(?:[.,]\d{1,3})?"
_TIMING = re.compile(rf"^\s*({_CLOCK})\s*-->\s*({_CLOCK})")
_ANY_TIMING = re.compile(rf"^[ \t]*{_CLOCK}[ \t]*-->[ \t]*{_CLOCK}", re.M)
#: An LRC time: m:s, or h:m:s; only "." starts a fraction.
_STAMP = re.compile(r"\[(\d{1,3}:\d{2}(?::\d{2})?(?:\.\d{1,3})?)\]")
_LRC_ID = re.compile(r"^\s*\[[a-z]+:[^\]]*\]\s*$", re.I)
_TAG = re.compile(r"</?[A-Za-z0-9!?][^<>]*>")
_VOICE = re.compile(r"<v(?:\.[^\s<>]*)?\s([^<>]*)>")
_HTML = re.compile(
    r"<(?:!doctype|html|head|body|p|div|br|span|h[1-6]|ul|ol|li|table|article"
    r"|section|cite|time)\b[^<>]*>",
    re.I,
)
#: Scripts and styles go first: their code is not HTML, and a quote in it
#: would make the tags that follow look like one attribute's value.
_CODE = re.compile(r"<(script|style)\b.*?(?:</\1\s*>|\Z)", re.I | re.S)
#: A tag with attributes, closed or not. Quoted values may hold ">".
_ATTRS = re.compile(
    r"""<(/?[A-Za-z][^\s/<>]*+)(?=[\s/])(?:[^<>"']++|"[^"]*+"|'[^']*+'|["'])*+(>|(?=<)|\Z)"""
)
_LABEL = re.compile(r"^(?:>>\s*)?([\w'’.\-]+(?: [\w'’.\-]+){0,3}):\s+(?=\S)")
_SENTENCE_END = re.compile(r"[.!?…。！？؟۔][\"'”’)\]]*$")
#: Chinese and Japanese, written without spaces between words.
_WIDE = re.compile(r"[\u3000-\u30ff\u3400-\u9fff\uf900-\ufaff\uff00-\uff9f]")
#: Words before a colon that never name a speaker.
_NOT_NAMES = frozenset(
    "note warning update tip example disclaimer edit correction summary "
    "important remember ps chapter part step".split()
)

Row = dict[str, Any]


def _row(start: float | None, end: float | None, text: str, speaker: str = "") -> Row:
    return {"start": start, "end": end, "text": text, "speaker": speaker}


class _Full(Exception):
    """Enough has been collected."""


class _Rows(list[Row]):
    """The cues of a file, no more of them than can be shown."""

    chars = 0

    def add(
        self, start: float | None, end: float | None, text: str, speaker: str = ""
    ) -> None:
        if not text:
            return
        if len(self) >= MAX_CUES or self.chars >= MAX_TOTAL_CHARS:
            raise _Full
        self.chars += len(text)
        self.append(_row(start, end, text, speaker))


def _plain(text: str) -> str:
    text = html.unescape(_TAG.sub("", text[: MAX_TOTAL_CHARS + MAX_LINE_CHARS]))
    # A lone surrogate (JSON can spell one) cannot be written to disk.
    return " ".join(text.encode("utf-8", "ignore").decode().split())


def _lines(text: str) -> Iterator[str]:
    """The lines of `text` (newlines already "\n"), one at a time."""
    at = 0
    while at <= len(text):
        end = text.find("\n", at)
        end = len(text) if end < 0 else end
        yield text[at:end]
        at = end + 1


def _seconds(clock: str) -> float:
    total = 0.0
    for part in clock.replace(",", ".").split(":"):
        total = total * 60 + float(part)
    return total


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if math.isfinite(value) and value >= 0 else None


# ── Formats ──────────────────────────────────────────────────────────────────


def _cues(text: str, rows: _Rows) -> None:
    """SRT and WebVTT. A VTT ``<v Name>`` names the speaker."""
    timing: re.Match[str] | None = None
    body: list[str] = []

    def emit() -> None:
        if not timing:
            return
        start, end = _seconds(timing[1]), _seconds(timing[2])
        said = "\n".join(body)
        name, at = "", 0
        for voice in _VOICE.finditer(said):
            rows.add(start, end, _plain(said[at : voice.start()]), name)
            name, at = _plain(voice[1]), voice.end()
        rows.add(start, end, _plain(said[at:]), name)

    for line in _lines(text):
        found = _TIMING.match(line)
        if found or not line.strip():
            # No blank line before this cue: its number is not text.
            if found and body and body[-1].strip().isdigit():
                body.pop()
            emit()
            timing, body = found, []
        elif timing and len(body) < 1000:
            body.append(line)
    emit()


def _segments(data: Any, rows: _Rows) -> None:
    """Podcasting 2.0 JSON."""
    segments = data.get("segments") if isinstance(data, dict) else None
    for s in segments if isinstance(segments, list) else []:
        if not isinstance(s, dict):
            continue
        start = _number(s.get("startTime", s.get("start")))
        body = s.get("body", s.get("text"))
        if start is None or not isinstance(body, str):
            continue
        speaker = s.get("speaker")
        rows.add(
            start,
            _number(s.get("endTime", s.get("end"))),
            _plain(body),
            _plain(speaker) if isinstance(speaker, str) else "",
        )


def _stamps_end(line: str) -> int:
    """Where the LRC times at the start of `line` end; 0 when it has none."""
    at = len(line) - len(line.lstrip())
    end = 0
    while found := _STAMP.match(line, at):
        at = end = found.end()
    return end


def _lrc(text: str, rows: _Rows) -> None:
    for line in _lines(text):
        end = _stamps_end(line)
        if not end:
            continue
        said = _plain(re.sub(r"<\d+:\d{2}(?:[.:]\d+)*>", "", line[end:]))
        if said:
            for stamp in _STAMP.finditer(line, 0, end):
                rows.add(_seconds(stamp[1]), None, said)


class _Page(HTMLParser):
    """The paragraphs of an HTML transcript; ``<cite>`` names the speaker and
    ``<time>`` says when, as Podcasting 2.0 writes them."""

    # Not "head": a page that never closes it would lose everything.
    SKIP = {"script", "style", "nav", "header", "footer", "title"}
    BLOCK = {"p", "div", "br", "li", "ul", "ol", "tr", "table", "section", "article"}
    BLOCK |= {"body", "blockquote", "h1", "h2", "h3", "h4", "h5", "h6"}

    def __init__(self, rows: _Rows) -> None:
        super().__init__(convert_charrefs=True)
        self.rows = rows
        self._text: list[str] = []
        self._held: list[str] = []  # inside <cite> or <time>
        self._skip = 0
        self._inside = ""
        self._speaker = ""
        self._start: float | None = None

    def flush(self) -> None:
        text = " ".join("".join(self._text).split())
        self._text = []
        self.rows.add(self._start, None, text, self._speaker)

    def handle_starttag(self, tag: str, attrs: Any) -> None:
        if tag in self.SKIP:
            self._skip += 1
        elif tag in ("cite", "time"):
            self.flush()
            self._inside, self._held = tag, []
        elif tag in self.BLOCK:
            self.flush()

    def handle_endtag(self, tag: str) -> None:
        if tag in self.SKIP:
            self._skip = max(0, self._skip - 1)
        elif tag == self._inside:
            held = " ".join("".join(self._held).split())
            if tag == "cite":
                self._speaker = held.rstrip(": ")
            elif re.fullmatch(_CLOCK, held):
                self._start = _seconds(held)
            self._inside = ""
        elif tag in self.BLOCK:
            self.flush()

    def handle_data(self, data: str) -> None:
        if not self._skip:
            (self._held if self._inside else self._text).append(data)


_NUMBERED = ("speaker", "host", "guest", "interviewer")
#: How speech recognition names the voices it tells apart.
_DIARIZED = re.compile(r"speaker_\d+", re.I)


def _labels(rows: list[Row]) -> None:
    """Takes "Name:" off the front of rows into their speaker, only for names
    written that way more than once. The speaker holds until the next one."""
    found = []
    counts: dict[str, int] = {}
    for row in rows:
        m = _LABEL.match(row["text"])
        name = m[1] if m else ""
        words = name.split()
        if not _DIARIZED.fullmatch(name) and (
            not all(w[0].isupper() or w[0].isdigit() for w in words)
            or _NOT_NAMES & {w.lower().rstrip(".") for w in words}
            # "Room 12:" is no one, "Speaker 1:" is.
            or (words and words[-1][-1].isdigit() and words[0].lower() not in _NUMBERED)
        ):
            name = ""
        found.append((name, m.end() if m and name else 0))
        if name:
            counts[name] = counts.get(name, 0) + 1
    current = ""
    for row, (name, cut) in zip(rows, found, strict=True):
        # A row whose speaker is another keeps the words.
        if name and counts[name] > 1 and row["speaker"] in ("", name):
            current = name
            row["text"] = row["text"][cut:]
        if not row["speaker"]:
            row["speaker"] = current


def _join(rows: list[Row]) -> list[Row]:
    """Short cues made into sentences, never across a change of speaker."""
    out: list[Row] = []
    for row in rows:
        last = out[-1] if out else None
        if (
            last
            and last["speaker"] == row["speaker"]
            and not _SENTENCE_END.search(last["text"])
            and len(last["text"]) + len(row["text"]) < JOIN_CHARS
            and row["start"] - (last["end"] or last["start"]) <= JOIN_GAP_S
        ):
            first = row["text"][0]
            wide = _WIDE.match(first) or _WIDE.match(last["text"][-1])
            glue = "" if wide or first in ",.;:!?…" else " "
            last["text"] += glue + row["text"]
            last["end"] = row["end"]
        else:
            out.append(dict(row))
    return out


def _bounded(rows: list[Row]) -> list[Row]:
    out: list[Row] = []
    room = MAX_TOTAL_CHARS
    for row in rows:
        text = row["text"]
        for at in range(0, len(text), MAX_LINE_CHARS):
            piece = text[at : at + MAX_LINE_CHARS]
            room -= len(piece)
            if room < 0 or len(out) >= MAX_LINES:
                return out
            out.append({**row, "text": piece, "speaker": row["speaker"][:80]})
    return out


def _bare_tag(tag: re.Match[str]) -> str:
    """The tag without its attributes, which are never read and which make
    HTMLParser take hundreds of MB. A short unclosed one is left as it is."""
    if not tag[2] and len(tag[0]) < 1000:
        return tag[0]
    return f"<{tag[1]}{'/' if tag[0].endswith('/>') else ''}>"


#: A character beyond ASCII written in UTF-8.
_UTF8 = re.compile(
    rb"[\xc2-\xdf][\x80-\xbf]|\xe0[\xa0-\xbf][\x80-\xbf]|[\xe1-\xec\xee\xef][\x80-\xbf]{2}"
    rb"|\xed[\x80-\x9f][\x80-\xbf]|\xf0[\x90-\xbf][\x80-\xbf]{2}"
    rb"|[\xf1-\xf3][\x80-\xbf]{3}|\xf4[\x80-\x8f][\x80-\xbf]{2}"
)


def _decode(data: bytes) -> str:
    encoding = "utf-16" if data[:2] in (b"\xff\xfe", b"\xfe\xff") else "utf-8-sig"
    try:
        return data.decode(encoding)
    except UnicodeDecodeError:
        # UTF-8 with a bad byte in it stays UTF-8.
        fallback = "utf-8-sig" if _UTF8.search(data) else "cp1252"
        return data.decode(fallback, errors="replace")


def parse(data: bytes, kind: str = "") -> list[Row]:
    """The rows of a transcript file; [] when there is nothing readable. What
    the file looks like decides its format: feeds often name the wrong type."""
    text = _decode(data).replace("\r\n", "\n").replace("\r", "\n").strip()
    if not text or "\x00" in text:
        return []
    parsed: Any = None
    if text[0] in "{[":
        if sum(map(text.count, ",[{")) <= MAX_JSON_VALUES:
            try:
                parsed = json.loads(text)
            except (ValueError, RecursionError):
                pass
        elif text[0] == "{":
            return []
    # Enough of the file to tell LRC by.
    said = list(
        itertools.islice(
            (x for x in _lines(text) if x.strip() and not _LRC_ID.match(x)), 2000
        )
    )
    rows = _Rows()
    join = labels = False
    try:
        if isinstance(parsed, (dict, list)):
            join = True
            _segments(parsed, rows)
        elif text.startswith("WEBVTT") or _ANY_TIMING.search(text):
            join = labels = True
            _cues(text, rows)
        elif said and sum(bool(_stamps_end(x)) for x in said) * 2 >= len(said):
            _lrc(text, rows)
        elif text.startswith(("<?xml", "<tt")):
            return []
        else:
            labels = True
            text = text[:MAX_PROSE_CHARS]
            if _HTML.search(text) or ("html" in kind.lower() and _TAG.search(text)):
                page = _Page(rows)
                page.feed(_ATTRS.sub(_bare_tag, _CODE.sub(" ", text)))
                page.close()
                page.flush()
            else:
                for line in _lines(text):
                    rows.add(None, None, _plain(line))
    except _Full:
        pass
    found: list[Row] = rows
    if labels:
        _labels(found)
        found = [r for r in found if r["text"]]
    if any(r["start"] is not None for r in found):
        clock = 0.0
        for r in found:
            clock = r["start"] = r["start"] if r["start"] is not None else clock
        found.sort(key=lambda r: r["start"])
    if join:
        found = _join(found)
    return _bounded(found)


# ── Fetching and keeping ─────────────────────────────────────────────────────


def candidates(episode: dict[str, Any], language: str = "") -> list[dict[str, str]]:
    """The episode's files in the order to try them: timed formats first, then
    the feed's language, then as the feed lists them."""
    wanted = language.split("-")[0].lower()

    def rank(t: dict[str, str]) -> tuple[bool, bool]:
        timed = re.search("vtt|srt|subrip|lrc|json", t.get("type", "").lower())
        same = t.get("language", "").split("-")[0].lower() == wanted
        return (not timed, not (wanted and same))

    found = [t for t in episode.get("transcripts") or [] if t.get("url")]
    return sorted(found, key=rank)[:MAX_CANDIDATES]


def _folder(owner: str, show_id: str) -> Path:
    def name(text: str) -> str:
        return hashlib.sha1(text.encode()).hexdigest()[:16]  # noqa: S324

    return data_path("transcripts", name(owner), name(show_id))


def _file(owner: str, show_id: str, key: str) -> Path:
    digest = hashlib.sha1(key.encode()).hexdigest()[:16]  # noqa: S324
    return _folder(owner, show_id) / f"{digest}.json"


def _cached(path: Path) -> dict[str, Any]:
    try:
        saved = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return saved if isinstance(saved, dict) and saved.get("lines") else {}


def forget(owner: str, show_id: str) -> None:
    shutil.rmtree(_folder(owner, show_id), ignore_errors=True)


def _fetch_within(url: str, allow_private: bool, deadline: float) -> bytes:
    """spoken.fetch that the caller never waits for past `deadline`: a server
    sending a byte at a time keeps each read within its own timeout."""
    box: list[Any] = []

    def work() -> None:
        try:
            box.append(
                spoken.fetch(
                    url,
                    allow_private=allow_private,
                    limit=MAX_BYTES,
                    deadline=deadline,
                )
            )
        except Exception as exc:  # handed to the caller
            box.append(exc)

    worker = threading.Thread(target=work, name="transcript", daemon=True)
    worker.start()
    worker.join(max(0.0, deadline - time.monotonic()))
    if not box:
        raise spoken.SpokenError("The transcript took too long to arrive.")
    if isinstance(box[0], spoken.SpokenError):
        raise box[0]
    if isinstance(box[0], Exception):
        raise spoken.SpokenError(str(box[0])) from box[0]
    return box[0]


def load(
    owner: str,
    show_id: str,
    episode: dict[str, Any],
    language: str = "",
    *,
    allow_private: bool = True,
) -> list[Row]:
    """The episode's transcript, from disk or from the publisher; [] when it
    has none. Raises SpokenError when nothing could be fetched."""
    path = _file(owner, show_id, episode["key"])
    saved = _cached(path)
    # "partial": a file preferred to this one did not answer; try it again.
    if saved and not saved.get("partial"):
        return saved["lines"]
    deadline = time.monotonic() + TOTAL_TIMEOUT_S
    failed: spoken.SpokenError | None = None
    again = False  # a preferred file may answer another time
    found = candidates(episode, language)
    for n, entry in enumerate(found):
        # Its share of the time left, so that one slow file is not the end.
        now = time.monotonic()
        try:
            data = _fetch_within(
                entry["url"], allow_private, now + (deadline - now) / (len(found) - n)
            )
        except spoken.SpokenError as exc:
            failed = exc
            again = again or not isinstance(exc, spoken.GoneError)
            continue
        try:
            rows = parse(data, entry.get("type", ""))
        except Exception:
            logger.debug("Unreadable transcript %s", entry["url"], exc_info=True)
            continue
        if not rows:
            continue
        with spoken._lock:
            # Unfollowed while it was fetched: nothing is left behind.
            if show_id in spoken.load(owner)["podcasts"]:
                try:
                    path.parent.mkdir(parents=True, exist_ok=True)
                    write_json_atomic(path, {"lines": rows, "partial": again})
                except OSError:
                    logger.debug("Could not keep a transcript", exc_info=True)
        return rows
    if saved:
        return saved["lines"]
    if failed:
        raise failed
    return []
