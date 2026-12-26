"""core/clean_edit.py — whether a file asked for as explicit is the clean edit,
judged from its audio.

Ported from MusicHoarder (MIT), https://github.com/Jeffreyyvdb/MusicHoarder
Copyright (c) 2026 Jeffrey van den Brink

core/recording_guard.py only sees a clean edit the provider admits to, by
writing back another ISRC. Here the file is compared with the free 30 s
previews iTunes and Deezer publish of the explicit and the clean edition.

Every doubt keeps the file: no ffmpeg, no preview, a slow catalogue or a
failed decode is no verdict, never a rejection. Stricter than MusicHoarder,
which only flags a file, because here a rejected one is deleted: see
has_evidence() and normalize_title().

numpy is imported inside the functions that need it, so importing this
module stays cheap.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import re
import shutil
import tempfile
import unicodedata
from collections.abc import Collection, Sequence
from typing import Any, NamedTuple

from .http import AsyncRateLimiter, NetworkManager
from .response_cache import get as get_cached_response
from .response_cache import put as put_cached_response

logger = logging.getLogger(__name__)

EXPLICIT = "explicit"
CLEAN = "clean"

# ── Spectrogram ────────────────────────────────────────────────────────────
SAMPLE_RATE = 22050
FRAME_SIZE = 1024
HOP = 220
BANDS = 24
FRAME_SECONDS = HOP / SAMPLE_RATE
_LOW_HZ = 200.0
_HIGH_HZ = 5000.0
#: Frames transformed at once, so a long track does not need one huge array.
_CHUNK_FRAMES = 2048

# ── Alignment and comparison ───────────────────────────────────────────────
#: A preview is only believed to be in the song at this correlation or better.
MINIMUM_CORRELATION = 0.6
_EDGE_FRAMES = 5
_MINIMUM_OVERLAP_FRAMES = 300
_SMOOTHING_FRAMES = 5
_MINIMUM_EDIT_DB = 4.0
_EDIT_MEDIAN_FACTOR = 4.0
_MINIMUM_EDITED_SECONDS = 0.1
#: An edit changes a few words. Previews differing over more of their overlap
#: than this are different mixes or masters.
_MAXIMUM_EDITED_SHARE = 0.25
_MUTED_MINIMUM_CORRELATION = 0.85
_VOCAL_BANDS = slice(3, 18)
_MUTED_DROP_DB = -12.0
_VOCAL_FLOOR_PERCENTILE = 30
_MINIMUM_MUTED_FRAMES = 5
_MAXIMUM_FLICKER_FRAMES = 5
_AGREEMENT_SLACK_FRAMES = 2
#: The pairwise test is believed only when the file is this much closer to
#: one edition.
DECISIVE_MARGIN = 0.4
MUTED_SPANS_FOR_VERDICT = 2

# ── Catalogues and limits ──────────────────────────────────────────────────
_ITUNES_SEARCH = "https://itunes.apple.com/search"
_DEEZER = "https://api.deezer.com"
_DURATION_TOLERANCE_S = 4.0
_PREVIEWS_PER_EDITION = 3
_MAX_PREVIEW_BYTES = 4 * 1024 * 1024
_PREVIEW_TIMEOUT_S = 10.0
_CATALOGUE_TIMEOUT_S = 10.0
_PARALLEL_PREVIEWS = 4
#: The whole check, lookup to verdict.
_DEADLINE_S = 30.0
#: An hour-long mix would decode to about 300 MB of samples.
_MAX_DECODE_S = 900
_CACHE_NS = "clean-edit"
#: Short: Deezer's preview links are signed and expire. Long enough for the
#: next provider's file of the same track.
_CACHE_TTL = 10 * 60

_itunes_limiter = AsyncRateLimiter(20, 60.0)
_deezer_limiter = AsyncRateLimiter(5, 1.0)


class Preview(NamedTuple):
    edition: str
    id: str
    url: str
    #: Deezer's row for the requested ISRC: the very recording asked for.
    exact: bool = False


class Located(NamedTuple):
    """A preview's spectrogram and where it sits inside the song."""

    edition: str
    id: str
    bands: Any
    offset: int
    correlation: float
    exact: bool = False


class Pairwise(NamedTuple):
    edited_seconds: float
    closer: str | None
    margin: float
    contested: bool = False


# ── Analysis (pure) ────────────────────────────────────────────────────────


def spectrogram(pcm: Any) -> Any:
    """(frames, BANDS) dB of mono SAMPLE_RATE audio, 200-5000 Hz, log-spaced."""
    import numpy as np

    frames = max(0, (len(pcm) - FRAME_SIZE) // HOP)
    out = np.empty((frames, BANDS))
    edges = _LOW_HZ * (_HIGH_HZ / _LOW_HZ) ** (np.arange(BANDS + 1) / BANDS)
    edges[-1] = _HIGH_HZ
    hz = np.arange(FRAME_SIZE // 2 + 1) * SAMPLE_RATE / FRAME_SIZE
    of_bin = [
        (hz >= low) & (hz < high)
        for low, high in zip(edges[:-1], edges[1:], strict=True)
    ]
    window = np.hanning(FRAME_SIZE)
    for first in range(0, frames, _CHUNK_FRAMES):
        count = min(_CHUNK_FRAMES, frames - first)
        starts = (first + np.arange(count)) * HOP
        chunk = pcm[starts[:, None] + np.arange(FRAME_SIZE)] * window
        power = np.abs(np.fft.rfft(chunk, axis=1)) ** 2
        for band, bins in enumerate(of_bin):
            out[first : first + count, band] = 10 * np.log10(
                power[:, bins].sum(axis=1) + 1e-9
            )
    return out


def _zscored(bands: Any) -> Any:
    return (bands - bands.mean(axis=0)) / (bands.std(axis=0) + 1e-9)


def locate(test: Any, reference: Any) -> tuple[int, float] | None:
    """(offset in frames, correlation) of the best place for `reference` in
    `test`, by normalized cross-correlation of the z-scored bands. The ends of
    the preview are left out because it fades in and out.
    """
    import numpy as np

    window = len(reference) - 2 * _EDGE_FRAMES
    positions = len(test) - window + 1
    if window < 1 or positions < 1:
        return None
    t = _zscored(test)
    r = _zscored(reference)[_EDGE_FRAMES:-_EDGE_FRAMES]
    r = r - r.mean(axis=0)

    size = 1 << (len(t) + window - 1).bit_length()
    product = np.fft.rfft(t, size, axis=0) * np.conj(np.fft.rfft(r, size, axis=0))
    correlation = np.fft.irfft(product.sum(axis=1), size)[:positions]

    squares = np.concatenate(([0.0], np.cumsum((t * t).sum(axis=1))))
    sums = np.concatenate(([0.0], np.cumsum(t.sum(axis=1))))
    cells = window * BANDS
    energy = squares[window:] - squares[:-window]
    total = sums[window:] - sums[:-window]
    variance = energy - total * total / cells
    score = correlation / np.sqrt(np.maximum(variance, 1e-9) * cells)
    best = int(np.argmax(score))
    return best - _EDGE_FRAMES, float(score[best])


def _cut(reference: Located, start: int, end: int, test: Any) -> Any:
    """The preview's frames under `test[start:end]`, lifted band by band by
    the median level gap, so a volume or master difference is not an edit.
    """
    import numpy as np

    bands = reference.bands[start - reference.offset : end - reference.offset]
    return bands + np.median(test[start:end] - bands, axis=0)


def _gap(a: Any, b: Any) -> Any:
    """Per frame, how far apart two spectrograms are, smoothed, in dB."""
    import numpy as np

    smoothing = np.full(_SMOOTHING_FRAMES, 1 / _SMOOTHING_FRAMES)
    return np.convolve(np.abs(a - b).mean(axis=1), smoothing, mode="same")


def _edited(gap: Any) -> Any:
    """The frames where two previews differ enough to be an edit."""
    import numpy as np

    return gap > max(_MINIMUM_EDIT_DB, _EDIT_MEDIAN_FACTOR * float(np.median(gap)))


def _compare_pair(test: Any, explicit: Located, clean: Located) -> Pairwise | None:
    start = max(explicit.offset, clean.offset, 0)
    end = min(
        explicit.offset + len(explicit.bands),
        clean.offset + len(clean.bands),
        len(test),
    )
    if end - start < _MINIMUM_OVERLAP_FRAMES:
        return None
    t = test[start:end]
    e = _cut(explicit, start, end, test)
    c = _cut(clean, start, end, test)

    editions = _gap(e, c)
    edited = _edited(editions)
    count = int(edited.sum())
    if count > _MAXIMUM_EDITED_SHARE * len(editions):
        return None

    seconds = count * FRAME_SECONDS
    if seconds < _MINIMUM_EDITED_SECONDS:
        return Pairwise(round(seconds, 2), None, 0.0)

    to_explicit = float(_gap(t, e)[edited].mean())
    to_clean = float(_gap(t, c)[edited].mean())
    margin = abs(to_explicit - to_clean) / max(to_explicit, to_clean)
    return Pairwise(
        round(seconds, 2),
        CLEAN if to_clean < to_explicit else EXPLICIT,
        round(margin, 2),
    )


def pairwise(test: Any, references: Sequence[Located]) -> Pairwise | None:
    """Which edition the file follows where an explicit and a clean preview
    differ. The pair with the most edited audio decides, unless decisive pairs
    disagree (another mix of the explicit edition can make it look clean).
    """
    results = [
        result
        for explicit in references
        if explicit.edition == EXPLICIT
        for clean in references
        if clean.edition == CLEAN
        if (result := _compare_pair(test, explicit, clean)) is not None
    ]
    if not results:
        return None
    best = max(results, key=lambda r: r.edited_seconds)
    decisive = {r.closer for r in results if r.closer and r.margin >= DECISIVE_MARGIN}
    return best._replace(contested=len(decisive) > 1)


class _Quiet(NamedTuple):
    """Where, in the file's frames from `start`, it is quiet against one
    explicit preview."""

    start: int
    quiet: list[bool]

    def runs(self) -> list[tuple[int, int]]:
        """Runs of quiet frames, joined across a short loud flicker, that are
        long enough and mostly quiet."""
        runs: list[tuple[int, int, int]] = []  # first, past last, quiet count
        for frame, quiet in enumerate(self.quiet):
            if not quiet:
                continue
            if runs and frame - runs[-1][1] <= _MAXIMUM_FLICKER_FRAMES:
                first, _, count = runs[-1]
                runs[-1] = (first, frame + 1, count + 1)
            else:
                runs.append((frame, frame + 1, 1))
        return [
            (self.start + first, self.start + last)
            for first, last, count in runs
            if count >= _MINIMUM_MUTED_FRAMES and 2 * count >= last - first
        ]

    def agrees(self, start: int, end: int) -> bool:
        """True when this preview does not cover the run, or hears at least
        half of it quiet too, under one small shift."""
        if start < self.start or end > self.start + len(self.quiet):
            return True
        for shift in range(-_AGREEMENT_SLACK_FRAMES, _AGREEMENT_SLACK_FRAMES + 1):
            first = max(start + shift, self.start) - self.start
            last = max(end + shift - self.start, 0)
            if 2 * sum(self.quiet[first:last]) >= end - start:
                return True
        return False


def _quiet_against(test: Any, reference: Located) -> _Quiet | None:
    import numpy as np

    start = max(reference.offset, 0)
    end = min(reference.offset + len(reference.bands), len(test))
    if end - start < _MINIMUM_OVERLAP_FRAMES:
        return None
    vocals = test[start:end][:, _VOCAL_BANDS].mean(axis=1)
    sung = _cut(reference, start, end, test)[:, _VOCAL_BANDS].mean(axis=1)
    floor = np.percentile(sung, _VOCAL_FLOOR_PERCENTILE)
    quiet = (vocals - sung < _MUTED_DROP_DB) & (sung > floor)
    return _Quiet(start, quiet.tolist())


def muted_words(test: Any, references: Sequence[Located]) -> list[float]:
    """Seconds at which the file is silent while an explicit preview sings.
    A run counts only when every other tightly aligned explicit preview
    covering it hears it too; the preview with the most runs wins.
    """
    heard = [
        quiet
        for reference in references
        if reference.edition == EXPLICIT
        and reference.correlation >= _MUTED_MINIMUM_CORRELATION
        if (quiet := _quiet_against(test, reference)) is not None
    ]
    best: list[float] = []
    for index, candidate in enumerate(heard):
        others = heard[:index] + heard[index + 1 :]
        starts = [
            round(start * FRAME_SECONDS, 1)
            for start, end in candidate.runs()
            if all(other.agrees(start, end) for other in others)
        ]
        if len(starts) > len(best):
            best = starts
    return best


def decide(
    test: Any, references: Sequence[Located], listed: Collection[str] = ()
) -> str:
    """The verdict, by an ordered table: the first rule that fits wins.

    `listed` is what the catalogues name, aligned or not: a listed edition
    whose preview did not align leaves the question open.
    """
    has_explicit = any(r.edition == EXPLICIT for r in references)
    has_clean = any(r.edition == CLEAN for r in references)
    pair = pairwise(test, references) if has_explicit and has_clean else None
    muted = len(muted_words(test, references)) if has_explicit else 0
    closer = pair.closer if pair and pair.margin >= DECISIVE_MARGIN else None
    lists_explicit = has_explicit or EXPLICIT in listed
    lists_clean = has_clean or CLEAN in listed
    rules = (
        (muted >= MUTED_SPANS_FOR_VERDICT, "muted_words"),
        (pair is not None and pair.contested, "inconclusive"),
        (closer == CLEAN, "clean_master"),
        (closer == EXPLICIT, "explicit"),
        (not lists_explicit, "no_reference"),
        (has_explicit and not lists_clean, "no_clean_edition"),
    )
    return next((verdict for applies, verdict in rules if applies), "inconclusive")


def _same_audio(a: Located, b: Located) -> bool:
    """Whether two previews may be one piece of audio listed twice: nothing
    differs between them where they overlap, or they overlap too little to
    tell."""
    import numpy as np

    start = max(a.offset, b.offset)
    end = min(a.offset + len(a.bands), b.offset + len(b.bands))
    if end - start < _MINIMUM_OVERLAP_FRAMES:
        return True
    first = a.bands[start - a.offset : end - a.offset]
    second = b.bands[start - b.offset : end - b.offset]
    second = second + np.median(first - second, axis=0)
    edited = int(_edited(_gap(first, second)).sum())
    return edited * FRAME_SECONDS < _MINIMUM_EDITED_SECONDS


def has_evidence(test: Any, references: Sequence[Located], verdict: str) -> bool:
    """Whether a rejecting verdict rests on enough to delete a file: the
    preview of the requested ISRC agrees or, without one, two different
    explicit previews do. One preview of another mix can make a right file look censored.
    """
    cleans = [r for r in references if r.edition == CLEAN]

    def supports(explicit: Located) -> bool:
        if verdict == "muted_words":
            return len(muted_words(test, [explicit])) >= MUTED_SPANS_FOR_VERDICT
        pair = pairwise(test, [explicit, *cleans])
        return (
            pair is not None
            and not pair.contested
            and pair.closer == CLEAN
            and pair.margin >= DECISIVE_MARGIN
        )

    explicits = [r for r in references if r.edition == EXPLICIT]
    exact = [r for r in explicits if r.exact]
    if exact:
        return all(supports(r) for r in exact)
    different: list[Located] = []
    for reference in explicits:
        if not supports(reference):
            continue
        if not any(_same_audio(reference, other) for other in different):
            different.append(reference)
    return len(different) >= 2


# ── Catalogue titles ───────────────────────────────────────────────────────
# Stricter than core/text_match.py on purpose: that one strips "(Live)" and
# accepts "Jackson" for "Michael Jackson", and a wrong reference here deletes
# a right file.

# Stricter than MusicHoarder too, which also drops any bracket saying "edit",
# "version" or "with": "(Radio Edit)" and "(Taylor's Version)" are other
# recordings. Only a censorship label or a feature credit is dropped.
_EDITION_LABEL_RE = re.compile(
    r"[\(\[]\s*(?:"
    r"(?:clean|explicit|edited|censored|uncensored)(?:\s+(?:version|edit))?"
    r"|(?:feat|ft|featuring)\b(?![^\)\]]*\b(?:live|remix|mix|version|edit)\b)"
    r"[^\)\]]*"
    r")\s*[\)\]]"
)
_BRACKETS_RE = re.compile(r"[\(\[].*?[\)\]]")


def _fold(text: str) -> str:
    """Lowercased, without the accents of Latin, Greek and Cyrillic letters;
    in other scripts a mark is part of the word."""
    folded: list[str] = []
    accentable = False
    for char in unicodedata.normalize("NFKD", text):
        if unicodedata.category(char) == "Mn":
            if not accentable:
                folded.append(char)
            continue
        accentable = ord(char) < 0x0530
        folded.append(char.lower())
    return "".join(folded)


def _words(text: str) -> str:
    words: list[str] = []
    in_word = False
    for char in text:
        wordy = char.isalnum() or (in_word and unicodedata.category(char)[0] == "M")
        if wordy:
            if not in_word and words:
                words.append(" ")
            words.append(char)
        in_word = wordy
    return "".join(words)


def normalize_title(title: str) -> str:
    return _words(_EDITION_LABEL_RE.sub(" ", _fold(title)))


def same_artist(lead: str, credit: str) -> bool:
    """Whether a catalogue's credit names the lead artist as whole words."""
    wanted = _words(_fold(lead))
    return bool(wanted) and f" {wanted} " in f" {_words(_fold(credit))} "


# ── Catalogue lookup ───────────────────────────────────────────────────────


async def _get_json(url: str, limiter: AsyncRateLimiter, **params: Any) -> dict:
    await limiter.wait_for_slot()
    client = await NetworkManager.get_async_client_safe()
    response = await client.get(url, params=params or None, timeout=5.0)
    response.raise_for_status()
    data = response.json()
    if not isinstance(data, dict):
        raise ValueError("not a JSON object")
    return data


class _Catalogue:
    """The editions one catalogue names for the wanted song, and their previews."""

    def __init__(self, title: str, artist: str, duration_s: float) -> None:
        self.title = normalize_title(title)
        self.artist = artist
        self.duration_s = duration_s
        self.previews: list[Preview] = []
        self.listed: set[str] = set()

    def add(
        self,
        edition: str | None,
        title: str,
        artist: str,
        seconds: float,
        ident: str,
        url: str,
        exact: bool = False,
    ) -> None:
        if (
            edition is None
            or normalize_title(title) != self.title
            or not same_artist(self.artist, artist)
            or abs(seconds - self.duration_s) > _DURATION_TOLERANCE_S
            or any(p.id == ident for p in self.previews)
        ):
            return
        self.listed.add(edition)
        kept = sum(p.edition == edition for p in self.previews)
        if url.startswith("https://") and kept < _PREVIEWS_PER_EDITION:
            self.previews.append(Preview(edition, ident, url, exact))


async def _search_itunes(found: _Catalogue, term: str) -> None:
    data = await _get_json(
        _ITUNES_SEARCH,
        _itunes_limiter,
        term=term,
        entity="song",
        limit=50,
        country="US",
    )
    for track in data.get("results") or []:
        found.add(
            {"explicit": EXPLICIT, "cleaned": CLEAN}.get(
                track.get("trackExplicitness")
            ),
            str(track.get("trackName") or ""),
            str(track.get("artistName") or ""),
            (track.get("trackTimeMillis") or 0) / 1000,
            f"itunes:{track.get('trackId')}",
            str(track.get("previewUrl") or ""),
        )


async def _search_deezer(found: _Catalogue, artist: str, title: str, isrc: str) -> None:
    tracks: list[dict] = []
    exact = None
    if isrc:
        by_isrc = await _get_json(f"{_DEEZER}/track/isrc:{isrc}", _deezer_limiter)
        if by_isrc.get("id"):
            tracks.append(by_isrc)
            exact = by_isrc["id"]
        elif (by_isrc.get("error") or {}).get("code") != 800:  # not "no data"
            raise ValueError(f"Deezer: {by_isrc.get('error')}")
    query = f'artist:"{artist}" track:"{title}"'
    search = await _get_json(f"{_DEEZER}/search", _deezer_limiter, q=query)
    # A quota error comes as a 200 with an "error" object.
    if "data" not in search:
        raise ValueError(f"Deezer: {search.get('error')}")
    for track in tracks + search["data"]:
        found.add(
            {1: EXPLICIT, 3: CLEAN}.get(track.get("explicit_content_lyrics")),
            str(track.get("title") or ""),
            str((track.get("artist") or {}).get("name") or ""),
            track.get("duration") or 0,
            f"deezer:{track.get('id')}",
            str(track.get("preview") or ""),
            exact=track.get("id") == exact,
        )


async def find_previews(
    title: str, artist: str, isrc: str, duration_ms: int
) -> tuple[list[Preview], set[str], bool]:
    """(previews, editions listed, whether every catalogue answered) for the
    song. `artist` is the lead one.
    """
    if not normalize_title(title) or not artist or not duration_ms:
        return [], set(), True
    key = f"{title}\n{artist}\n{isrc}\n{duration_ms}"
    cached = get_cached_response(_CACHE_NS, key, _CACHE_TTL)
    if isinstance(cached, dict):
        previews = [Preview(*p) for p in cached["previews"]]
        return previews, set(cached["listed"]), True

    seconds = duration_ms / 1000
    bare = _BRACKETS_RE.sub("", title).replace('"', "").strip()
    itunes = _Catalogue(title, artist, seconds)
    deezer = _Catalogue(title, artist, seconds)
    errors = await asyncio.gather(
        asyncio.wait_for(
            _search_itunes(itunes, f"{artist} {bare}"), _CATALOGUE_TIMEOUT_S
        ),
        asyncio.wait_for(
            _search_deezer(deezer, artist.replace('"', ""), bare, isrc),
            _CATALOGUE_TIMEOUT_S,
        ),
        return_exceptions=True,
    )
    for error in errors:
        if error is not None:
            logger.debug("[clean-edit] catalogue lookup failed: %r", error)
    previews = itunes.previews + deezer.previews
    listed = itunes.listed | deezer.listed
    complete = not any(errors)
    if complete:
        put_cached_response(
            _CACHE_NS,
            key,
            {"previews": [list(p) for p in previews], "listed": sorted(listed)},
        )
    return previews, listed, complete


# ── Audio ──────────────────────────────────────────────────────────────────


async def decode_mono_async(path: str) -> Any | None:
    """Mono SAMPLE_RATE float samples, or None when ffmpeg cannot decode."""
    import numpy as np

    process = await asyncio.create_subprocess_exec(
        "ffmpeg",
        "-nostdin",
        "-v",
        "error",
        # A downloaded "preview" must not make ffmpeg open anything else.
        "-protocol_whitelist",
        "file",
        "-i",
        path,
        "-map",
        "0:a:0",
        "-t",
        str(_MAX_DECODE_S),
        "-ac",
        "1",
        "-ar",
        str(SAMPLE_RATE),
        "-f",
        "f32le",
        "-",
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        raw, _ = await process.communicate()
    finally:
        if process.returncode is None:
            # Waited for, so it has let go of a temp file before it is removed.
            with contextlib.suppress(Exception):
                process.kill()
                await asyncio.wait_for(process.wait(), 5)
    if process.returncode or len(raw) < 4:
        return None
    return np.frombuffer(raw, dtype="<f4", count=len(raw) // 4)


async def _download_preview(url: str, limit: asyncio.Semaphore) -> bytes | None:
    async def fetch() -> bytes | None:
        client = await NetworkManager.get_async_client_safe()
        async with client.stream("GET", url, follow_redirects=False) as response:
            if response.status_code != 200:
                return None
            body = bytearray()
            async for chunk in response.aiter_bytes():
                body += chunk
                if len(body) > _MAX_PREVIEW_BYTES:
                    return None
            return bytes(body)

    async with limit:
        try:
            return await asyncio.wait_for(fetch(), _PREVIEW_TIMEOUT_S)
        except Exception as exc:
            logger.debug("[clean-edit] preview download failed: %r", exc)
            return None


async def _preview_bands(data: bytes) -> Any | None:
    # ffmpeg needs a seekable file: an m4a can keep its index at the end.
    handle, path = tempfile.mkstemp(prefix="mornye-preview-")
    try:
        with os.fdopen(handle, "wb") as out:
            out.write(data)
        pcm = await decode_mono_async(path)
    finally:
        with contextlib.suppress(OSError):
            os.unlink(path)
    if pcm is None:
        return None
    bands = await asyncio.to_thread(spectrogram, pcm)
    return bands if len(bands) else None


async def _verdict(
    path: str, title: str, artist: str, isrc: str, duration_ms: int
) -> str:
    previews, listed, complete = await find_previews(title, artist, isrc, duration_ms)
    # A missing catalogue or preview could be the one that clears the file.
    if not complete:
        return "incomplete"
    # Both tests need an explicit preview: without one, leave the audio alone.
    if not any(p.edition == EXPLICIT for p in previews):
        return "no_reference"
    limit = asyncio.Semaphore(_PARALLEL_PREVIEWS)
    payloads = await asyncio.gather(
        *(_download_preview(p.url, limit) for p in previews)
    )
    if not all(payloads):
        return "incomplete"

    pcm = await decode_mono_async(path)
    if pcm is None:
        return "unreadable"
    test = await asyncio.to_thread(spectrogram, pcm)
    if not len(test):
        return "unreadable"

    located: list[Located] = []
    for preview, data in zip(previews, payloads, strict=True):
        bands = await _preview_bands(data) if data else None
        if bands is None:
            return "incomplete"
        place = await asyncio.to_thread(locate, test, bands)
        if place and place[1] >= MINIMUM_CORRELATION:
            located.append(
                Located(preview.edition, preview.id, bands, *place, preview.exact)
            )
    verdict = await asyncio.to_thread(decide, test, located, listed)
    if verdict in ("clean_master", "muted_words") and not await asyncio.to_thread(
        has_evidence, test, located, verdict
    ):
        return "weak_evidence"
    return verdict


async def clean_edit_reason_async(
    *, file_path: str, title: str, artist: str, isrc: str, duration_ms: int
) -> str:
    """Why the file is a censored version of the explicit track, or "".

    "" covers every kind of doubt as well as a file that passes.
    """
    if shutil.which("ffmpeg") is None:
        logger.debug("[clean-edit] skipped: ffmpeg not found")
        return ""
    try:
        verdict = await asyncio.wait_for(
            _verdict(file_path, title, artist, isrc, duration_ms), _DEADLINE_S
        )
    except Exception as exc:  # noqa: BLE001 - a check must never fail a download
        logger.debug("[clean-edit] no verdict for '%s': %r", file_path, exc)
        return ""
    logger.debug("[clean-edit] %s -> %s", file_path, verdict)
    if verdict == "clean_master":
        return "censored version of an explicit track"
    if verdict == "muted_words":
        return "censored version of an explicit track (words muted)"
    return ""
