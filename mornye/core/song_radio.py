"""core/song_radio.py — which Library songs follow one, for when the queue
runs out and for Subsonic's getSimilarSongs.

Ranking ported from MusicHoarder (MIT), https://github.com/Jeffreyyvdb/MusicHoarder
Copyright (c) 2026 Jeffrey van den Brink

Pure: it reads Library rows and what the caller passes about the listener.
Library rows carry no MusicBrainz ids or label, so those signals are gone.
"""

from __future__ import annotations

import heapq
import math
import re
from collections import deque
from collections.abc import Collection, Iterable, Mapping
from datetime import datetime
from functools import lru_cache

from .listening import normalize, track_key
from .personal_home import _year, album_key, genres_of, stable_hash

SAME_LEAD_ARTIST = 50
SHARED_ARTIST = 34
SAME_ALBUM = 20
GENRE_OVERLAP = 26
YEAR_NEAR = 15
YEAR_SPAN = 15
FAVORITE_BONUS = 12
PLAY_BONUS_MAX = 8
JUST_PLAYED_PENALTY = 30
JUST_PLAYED_S = 6 * 3600
RECENT_PENALTY = 10
RECENT_S = 2 * 86400
SHORT_PENALTY = 22
SHORT_S = 60
JITTER = 6
MAX_PER_ARTIST = 3
MAX_IN_A_ROW = 2

# As listening.track_key separates the first artist from the others.
_CREDITS_RE = re.compile(r"\s*[;,/&]\s*|\s+feat\.?\s+|\s+ft\.?\s+")


@lru_cache(maxsize=8192)
def _credits(value: str) -> tuple[str, ...]:
    """The artists a tag credits, folded, the lead one first."""
    names = (normalize(n) for n in _CREDITS_RE.split(value))
    return tuple(n for n in names if n and n != "various artists")


def _lead(row: dict) -> str:
    found = _credits(str(row.get("album_artist") or "")) or _credits(
        str(row.get("artist") or "")
    )
    return found[0] if found else ""


def _all_credits(row: dict) -> set[str]:
    return {
        *_credits(str(row.get("artist") or "")),
        *_credits(str(row.get("album_artist") or "")),
    }


def _genres(row: dict) -> set[str]:
    return {normalize(g) for g in genres_of(row)} - {""}


def rank(
    seed: dict,
    candidates: Iterable[dict],
    exclude: Collection[str],
    limit: int,
    now: datetime,
    *,
    favorites: Collection[str] = (),
    plays: Mapping[str, tuple[float, float]] | None = None,
) -> list[dict]:
    """Up to `limit` rows of `candidates` that best follow `seed`, in the
    order they should play.

    `exclude` holds the paths already queued, `favorites` the starred paths,
    `plays` (times played, last played timestamp) by `listening.track_key`.
    One copy of a recording is picked, never the seed's or a queued one's.
    """
    if limit <= 0:
        return []
    plays = plays or {}
    skip = {seed.get("path"), *exclude}
    rows = list(candidates)
    keys = [track_key(r.get("title"), r.get("artist")) for r in rows]
    taken = {k for r, k in zip(rows, keys, strict=True) if r.get("path") in skip}
    taken.add(track_key(seed.get("title"), seed.get("artist")))
    taken.discard("")

    lead = _lead(seed)
    credited = _all_credits(seed)
    album = album_key(seed) if (seed.get("album") or "").strip() else ""
    genres = _genres(seed)
    year = _year(seed)
    at = now.timestamp()

    scored = []
    for row, key in zip(rows, keys, strict=True):
        path = row.get("path") or ""
        if not path or path in skip or key in taken:
            continue
        artist = _lead(row)
        score = stable_hash(f"{seed.get('path')}\n{path}") / 2**32 * JITTER
        if lead and artist == lead:
            score += SAME_LEAD_ARTIST
        elif not credited.isdisjoint(_all_credits(row)):
            score += SHARED_ARTIST
        if album and album_key(row) == album:
            score += SAME_ALBUM
        if genres:
            own = _genres(row)
            score += len(genres & own) / len(genres | own) * GENRE_OVERLAP
        if year and (other := _year(row)):
            score += YEAR_NEAR * max(0.0, 1 - abs(year - other) / YEAR_SPAN)
        if path in favorites:
            score += FAVORITE_BONUS
        count, last = plays.get(key, (0, 0.0))
        if count > 0:
            score += min(PLAY_BONUS_MAX, math.log2(1 + count) * 3)
        if last:
            if at - last < JUST_PLAYED_S:
                score -= JUST_PLAYED_PENALTY
            elif at - last < RECENT_S:
                score -= RECENT_PENALTY
        if 0 < float(row.get("duration_s") or 0) < SHORT_S:
            score -= SHORT_PENALTY
        scored.append((-score, path, artist, key, row))

    scored.sort(key=lambda s: s[:2])
    by_artist: dict[str, deque] = {}
    for entry in scored:
        key = entry[3]
        if key in taken:
            continue
        if key:
            taken.add(key)
        by_artist.setdefault(entry[2], deque()).append(entry)
    return _spread(by_artist, limit)


def _spread(by_artist: dict[str, deque], limit: int) -> list[dict]:
    """The best songs first, at most MAX_PER_ARTIST per artist and
    MAX_IN_A_ROW back to back. When nothing else is left the caps give way:
    a repetitive continuation beats silence."""

    def head(artist: str) -> tuple:
        return (*by_artist[artist][0][:2], artist)

    eligible = [head(a) for a in by_artist]
    heapq.heapify(eligible)
    capped: list[tuple] = []
    held: str | None = None
    used: dict[str, int] = {}
    last, run = None, 0
    picked: list[dict] = []
    while len(picked) < limit:
        if eligible:
            artist = heapq.heappop(eligible)[2]
        elif capped:
            artist = heapq.heappop(capped)[2]
        elif held is not None:
            artist, held = held, None
        else:
            break
        picked.append(by_artist[artist].popleft()[4])
        used[artist] = used.get(artist, 0) + 1
        run = run + 1 if artist == last else 1
        last = artist
        if held is not None:
            heap = eligible if used[held] < MAX_PER_ARTIST else capped
            heapq.heappush(heap, head(held))
            held = None
        if by_artist[artist]:
            if run >= MAX_IN_A_ROW:
                held = artist
            else:
                heap = eligible if used[artist] < MAX_PER_ARTIST else capped
                heapq.heappush(heap, head(artist))
    return picked
