"""webapi/subsonic_on_demand.py — Spotify tracks in Subsonic search,
downloaded when played.

With `MORNYE_SUBSONIC_ON_DEMAND=1`, a search from a Subsonic app also lists
the Spotify tracks the library does not have yet. Their ids start with
`sp-`. Playing one downloads it into the library with the saved Settings —
the same download a POST /api/v1/downloads runs — and streams the file once
it is there; the next scan lists it as an ordinary library song.

The app waits for that download on the first play: a few seconds to half a
minute, depending on the extension. A second play of a track in flight
waits for the same download rather than starting another.

Search results are remembered (the last `_REMEMBER` of them) so that
getSong, getCoverArt and stream can answer for an id the app got from a
search. An id the server has forgotten — after a restart — is "not found";
searching again brings it back.
"""

from __future__ import annotations

import asyncio
import logging
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

import httpx

from ..core.env import env_value

logger = logging.getLogger(__name__)

ENV = "MORNYE_SUBSONIC_ON_DEMAND"
ID_PREFIX = "sp-"
_REMEMBER = 2000
_COVER_TIMEOUT_S = 10.0

#: (query, limit) → the shaped search results (api_mixins/search.py).
SearchFn = Callable[[str, int], Awaitable[dict[str, list]]]
#: Spotify track id → the downloaded file, or None when nothing could.
DownloadFn = Callable[[str], Awaitable[str | None]]


def enabled() -> bool:
    value = (env_value(ENV, "") or "").strip().lower()
    return value in ("1", "true", "yes", "on")


def is_remote(song_id: str) -> bool:
    return song_id.startswith(ID_PREFIX)


@dataclass(frozen=True)
class RemoteTrack:
    spotify_id: str
    title: str
    artist: str
    album: str
    duration: int
    cover: str
    isrc: str

    @property
    def id(self) -> str:
        return ID_PREFIX + self.spotify_id

    def song(self) -> dict[str, Any]:
        """The Subsonic song entry. No album or artist id: the track has no
        album or artist page on this server until it is downloaded."""
        return {
            "id": self.id,
            "isDir": False,
            "title": self.title,
            "album": self.album or None,
            "artist": self.artist or None,
            "displayArtist": self.artist or None,
            "coverArt": self.id if self.cover else None,
            "duration": self.duration,
            # What it will most likely be; the stream answers with the type
            # of the file the download actually produced.
            "suffix": "flac",
            "contentType": "audio/flac",
            "path": f"Spotify/{self.artist}/{self.title}",
            "type": "music",
            "mediaType": "song",
            "isVideo": False,
            "isrc": [self.isrc] if self.isrc else [],
        }


def _text(value: Any) -> str:
    if isinstance(value, list):
        return ", ".join(str(v) for v in value if v)
    return str(value or "").strip()


def _track(row: dict[str, Any]) -> RemoteTrack | None:
    spotify_id = _text(row.get("id"))
    title = _text(row.get("title") or row.get("name"))
    if not spotify_id or not title:
        return None
    try:
        duration = int(row.get("duration_ms") or 0) // 1000
    except (TypeError, ValueError):
        duration = 0
    return RemoteTrack(
        spotify_id=spotify_id,
        title=title,
        artist=_text(row.get("artist") or row.get("artists")),
        album=_text(row.get("album") or row.get("album_name")),
        duration=duration,
        cover=_text(row.get("cover") or row.get("images")),
        isrc=_text(row.get("isrc")).upper(),
    )


class OnDemand:
    def __init__(self, search: SearchFn, download: DownloadFn) -> None:
        self._search = search
        self._download = download
        self._known: OrderedDict[str, RemoteTrack] = OrderedDict()
        self._files: dict[str, str] = {}
        self._inflight: dict[str, asyncio.Task[str | None]] = {}

    async def search(
        self,
        query: str,
        count: int,
        skip_isrcs: set[str] | frozenset[str] = frozenset(),
    ) -> list[RemoteTrack]:
        """Up to `count` tracks for `query` the library does not have: none
        with an ISRC in `skip_isrcs`, none already downloaded from here.
        A search that fails returns nothing; the library results still go
        out."""
        if not query or count <= 0:
            return []
        try:
            results = await self._search(query, count)
        except Exception as exc:
            logger.warning("[subsonic] on-demand search failed: %s", exc)
            return []
        found: list[RemoteTrack] = []
        for row in results.get("tracks") or []:
            track = _track(row) if isinstance(row, dict) else None
            if track is None or track.spotify_id in self._files:
                continue
            if track.isrc and track.isrc in skip_isrcs:
                continue
            self._remember(track)
            found.append(track)
            if len(found) >= count:
                break
        return found

    def _remember(self, track: RemoteTrack) -> None:
        self._known[track.id] = track
        self._known.move_to_end(track.id)
        while len(self._known) > _REMEMBER:
            self._known.popitem(last=False)

    def get(self, song_id: str) -> RemoteTrack | None:
        return self._known.get(song_id)

    async def fetch(self, song_id: str) -> str:
        """The downloaded file for `song_id`, downloading it first if needed.
        Raises LookupError when the id is unknown or nothing could download
        it."""
        track = self._known.get(song_id)
        if track is None:
            raise LookupError("Song not found")
        done = self._files.get(track.spotify_id)
        if done:
            return done
        key = track.spotify_id
        task = self._inflight.get(key)
        if task is None:
            task = asyncio.ensure_future(self._download(key))
            self._inflight[key] = task
            task.add_done_callback(lambda _t: self._inflight.pop(key, None))
        # Shielded: an app that gives up and closes the connection must not
        # cancel the download — its retry is served from the finished file.
        try:
            path = await asyncio.shield(task)
        except Exception as exc:
            logger.warning("[subsonic] on-demand download failed: %s", exc)
            path = None
        if not path:
            raise LookupError(f"Could not download '{track.title}'")
        self._files[key] = path
        logger.info(
            "[subsonic] on-demand: %s — %s → %s", track.artist, track.title, path
        )
        return path

    async def cover(self, song_id: str) -> bytes | None:
        track = self._known.get(song_id)
        if track is None or not track.cover:
            return None
        try:
            async with httpx.AsyncClient(
                timeout=_COVER_TIMEOUT_S, follow_redirects=True
            ) as client:
                resp = await client.get(track.cover)
        except httpx.HTTPError:
            return None
        return resp.content if resp.status_code == 200 and resp.content else None


__all__ = ["ENV", "ID_PREFIX", "OnDemand", "RemoteTrack", "enabled", "is_remote"]
