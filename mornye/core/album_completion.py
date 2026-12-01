"""The songs every incomplete album is missing (Mornye mobile 5.5.0).

Home's "Finish your collection" lists the albums whose track numbers leave
gaps (personal_home.incomplete_albums). This looks each one up in the
catalogue, three at a time, and says which of its songs the Library does
not hold, so they can be queued in one go.

An album is filled only when the catalogue has it under the same name, by
the same artist where the result names one, with the song count the tags
give (in all, or disc by disc), and when the catalogue album holds every
place the Library holds. The missing songs are the places the Library does
not hold. Another edition (a deluxe with bonus tracks, a single disc of a
box) therefore counts as not found and adds nothing.
"""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from .personal_home import album_key, incomplete_albums

logger = logging.getLogger(__name__)

#: Albums looked up at once.
CONCURRENCY = 3
#: Search results of one album that are opened to compare their songs.
CANDIDATES = 3

_NON_WORD_RE = re.compile(r"[^\w]+", re.UNICODE)

Search = Callable[[str], Awaitable[list[dict]]]
Fetch = Callable[[str], Awaitable[list[Any]]]


def _fold(value: str) -> str:
    return _NON_WORD_RE.sub(" ", (value or "").casefold()).strip()


@dataclass
class AlbumPlan:
    """One incomplete album and what the catalogue adds to it."""

    key: str
    title: str
    artist: str
    #: The catalogue songs the Library does not hold, in disc and track order.
    missing: list[Any] = field(default_factory=list)
    found: bool = False


def _places(songs: list[dict]) -> dict[int, set[int]]:
    """{disc: {track numbers}} the Library holds."""
    out: dict[int, set[int]] = {}
    for s in songs:
        track = int(s.get("track") or 0)
        if track > 0:
            out.setdefault(int(s.get("disc") or 1), set()).add(track)
    return out


def _tag_total(songs: list[dict]) -> int:
    """The album's song count as its tags give it (TRACKTOTAL), 0 if none."""
    totals = [int(s.get("track_total") or 0) for s in songs]
    totals = [t for t in totals if t > 0]
    return max(totals) if totals else 0


def _same_artist(result: dict, artist: str) -> bool:
    named = _fold(str(result.get("artists") or result.get("artist") or ""))
    if not named:
        return True
    wanted = _fold(artist)
    return not wanted or wanted in named or named in wanted


def missing_from(songs: list[dict], catalogue: list[Any]) -> list[Any] | None:
    """The catalogue songs `songs` lacks, or None when `catalogue` is not
    the album `songs` come from (see the module docstring)."""
    held = _places(songs)
    if not held or not catalogue:
        return None
    offered: dict[int, dict[int, Any]] = {}
    for t in catalogue:
        number = int(getattr(t, "track_number", 0) or 0)
        if number > 0:
            disc = int(getattr(t, "disc_number", 1) or 1)
            offered.setdefault(disc, {}).setdefault(number, t)
    if not offered:
        return None
    # Every place the Library holds is on the catalogue album.
    for disc, numbers in held.items():
        if not numbers <= offered.get(disc, {}).keys():
            return None
    count = sum(len(n) for n in offered.values())
    total = _tag_total(songs)
    if total and count != total:
        # The tags of a multi-disc album may count each disc on its own.
        per_disc = len(offered) > 1 and all(len(offered[d]) == total for d in held)
        if not per_disc:
            return None
    elif not total:
        # No count in the tags: the catalogue album must reach the Library's
        # highest track on every disc it holds.
        for disc, numbers in held.items():
            if max(offered.get(disc, {}).keys(), default=0) < max(numbers):
                return None
    return [
        offered[disc][number]
        for disc in sorted(offered)
        for number in sorted(offered[disc])
        if number not in held.get(disc, set())
    ]


async def _plan_album(
    album: dict, songs: list[dict], search: Search, fetch: Fetch
) -> AlbumPlan:
    plan = AlbumPlan(key=album["key"], title=album["title"], artist=album["artist"])
    try:
        results = await search(f"{plan.artist} {plan.title}".strip())
    except Exception as exc:
        logger.debug("[home] album search failed for %s: %s", plan.title, exc)
        return plan
    wanted = _fold(plan.title)
    candidates = [
        r
        for r in results or []
        if _fold(str(r.get("name") or r.get("title") or "")) == wanted
        and _same_artist(r, plan.artist)
        and (r.get("external_url") or r.get("url"))
    ][:CANDIDATES]
    for result in candidates:
        url = str(result.get("external_url") or result.get("url"))
        try:
            tracks = await fetch(url)
        except Exception as exc:
            logger.debug("[home] could not open %s: %s", url, exc)
            continue
        missing = missing_from(songs, tracks)
        if missing is not None:
            plan.missing, plan.found = missing, True
            return plan
    return plan


async def plan_missing_songs_async(
    library: list[dict], search: Search, fetch: Fetch
) -> list[AlbumPlan]:
    """One plan per incomplete album of `library`, in Home's order."""
    albums = incomplete_albums(library)
    by_key: dict[str, list[dict]] = {}
    for s in library:
        by_key.setdefault(album_key(s), []).append(s)
    gate = asyncio.Semaphore(CONCURRENCY)

    async def one(album: dict) -> AlbumPlan:
        async with gate:
            return await _plan_album(album, by_key.get(album["key"], []), search, fetch)

    return list(await asyncio.gather(*(one(a) for a in albums)))


def summary(plans: list[AlbumPlan]) -> dict:
    """What the sheet says before anything is queued."""
    filled = [p for p in plans if p.found and p.missing]
    return {
        "songs": sum(len(p.missing) for p in filled),
        "albums": len(filled),
        "not_found": [
            {"title": p.title, "artist": p.artist} for p in plans if not p.found
        ],
    }
