"""Create and manage playlists made from files in the Player's library."""

from __future__ import annotations

import base64
import binascii
import ipaddress
import io
import logging
import math
import os
import re
import socket
from collections.abc import Callable, Iterable
from pathlib import Path, PureWindowsPath
from typing import TYPE_CHECKING, Any
from urllib.parse import unquote, urljoin, urlsplit, urlunsplit

import httpx

from ..core import player_playlists, smart_playlists, vanished
from ..core.errors import MornyeError
from ..core.library_scan import source_link
from ..core.m3u_source import read_m3u_text
from ..core.owner_scope import owner_filter
from ..core.playlist_sync import bare_title
from ..core.tagger import SUPPORTED_SUFFIXES

_MAX_COVER_BYTES = 5_000_000
_MAX_IMPORT_BYTES = player_playlists.MAX_IMPORT_BYTES
_MAX_PLAYLIST_REDIRECTS = 3
_SMART_EDIT = (
    "This is a smart playlist: its songs follow its rules. Edit the rules, "
    "or turn it into an ordinary playlist to change its songs by hand."
)
logger = logging.getLogger(__name__)


def _validated_playlist_url(url: str) -> tuple[str, str, str]:
    """`(url, pinned_url, host)` for a public HTTP(S) playlist link.

    `pinned_url` targets the address that was just checked. Requesting the
    hostname instead would let the HTTP client resolve it a second time,
    and a DNS answer that changes in between (DNS rebinding) would reach a
    private address the check never saw.
    """
    if not isinstance(url, str) or not url.strip() or len(url) > 4096:
        raise ValueError("Enter a valid M3U/M3U8 link.")
    try:
        parsed = urlsplit(url.strip())
        port = parsed.port
    except ValueError as exc:
        raise ValueError("Enter a valid M3U/M3U8 link.") from exc
    host = parsed.hostname
    if (
        parsed.scheme.lower() not in {"http", "https"}
        or not host
        or parsed.username is not None
        or parsed.password is not None
        or (port is not None and port not in {80, 443})
    ):
        raise ValueError("Use a public HTTP or HTTPS M3U/M3U8 link.")
    request_port = port or (443 if parsed.scheme.lower() == "https" else 80)
    try:
        addresses = {
            ipaddress.ip_address(info[4][0])
            for info in socket.getaddrinfo(host, request_port, type=socket.SOCK_STREAM)
        }
    except (OSError, ValueError) as exc:
        raise ValueError("The playlist link host could not be resolved.") from exc
    if not addresses or any(not address.is_global for address in addresses):
        raise ValueError("Only publicly reachable playlist links are supported.")
    scheme = parsed.scheme.lower()
    path = parsed.path or "/"
    pinned = min(addresses, key=lambda address: (address.version, int(address)))
    pinned_host = f"[{pinned}]" if pinned.version == 6 else str(pinned)
    if port is not None:
        pinned_host = f"{pinned_host}:{port}"
    return (
        urlunsplit((scheme, parsed.netloc, path, parsed.query, "")),
        urlunsplit((scheme, pinned_host, path, parsed.query, "")),
        host,
    )


def _fetch_public(url: str, accept: str, max_bytes: int) -> tuple[bytes, str]:
    """`(body, final_url)` of a GET to a public HTTP(S) address.

    Each hop of a redirect is validated and pinned again (see
    `_validated_playlist_url`), and the body is cut off past `max_bytes`.
    """
    current_url = url
    try:
        with httpx.Client(
            timeout=httpx.Timeout(15.0, connect=5.0),
            follow_redirects=False,
            trust_env=False,
        ) as client:
            for redirect_count in range(_MAX_PLAYLIST_REDIRECTS + 1):
                current_url, pinned_url, host = _validated_playlist_url(current_url)
                with client.stream(
                    "GET",
                    pinned_url,
                    headers={"Accept": accept, "Host": urlsplit(current_url).netloc},
                    # TLS still names, and verifies the certificate for,
                    # the original host rather than the pinned address.
                    extensions={"sni_hostname": host},
                ) as response:
                    if response.status_code in {301, 302, 303, 307, 308}:
                        location = response.headers.get("location")
                        if not location or redirect_count == _MAX_PLAYLIST_REDIRECTS:
                            raise ValueError("The link redirected too many times.")
                        current_url = urljoin(current_url, location)
                        continue
                    response.raise_for_status()
                    too_big = f"The download must be smaller than {max_bytes // 1_000_000} MB."
                    declared_size = response.headers.get("content-length")
                    if declared_size:
                        try:
                            declared_size_bytes = int(declared_size)
                        except ValueError as exc:
                            raise ValueError(
                                "The link returned an invalid size."
                            ) from exc
                        if declared_size_bytes > max_bytes:
                            raise ValueError(too_big)
                    content = bytearray()
                    for chunk in response.iter_bytes():
                        content.extend(chunk)
                        if len(content) > max_bytes:
                            raise ValueError(too_big)
                    return bytes(content), current_url
    except httpx.TimeoutException as exc:
        raise ValueError("The link request timed out.") from exc
    except httpx.HTTPStatusError as exc:
        raise ValueError(f"The link returned HTTP {exc.response.status_code}.") from exc
    except httpx.HTTPError as exc:
        raise ValueError("Could not download the link.") from exc
    raise ValueError("Could not download the link.")


def _download_playlist_url(url: str) -> tuple[str, str]:
    content, final_url = _fetch_public(
        url,
        "audio/x-mpegurl, application/vnd.apple.mpegurl, text/plain, */*",
        _MAX_IMPORT_BYTES,
    )
    try:
        text = content.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ValueError("Playlist link must return UTF-8 text.") from exc
    filename = Path(unquote(urlsplit(final_url).path)).name
    if not filename.lower().endswith((".m3u", ".m3u8")):
        filename = "playlist.m3u8"
    read_m3u_text(text, name=filename)
    return text, filename


def _download_cover(url: str) -> str:
    """A remote cover image as a data URL, for `_playlist_cover` to check."""
    content, _ = _fetch_public(url, "image/*", _MAX_COVER_BYTES)
    return "data:image/unknown;base64," + base64.b64encode(content).decode("ascii")


def _provider_track_dict(track: Any) -> dict[str, Any]:
    """The fields of a provider track the import needs, as plain data."""

    def field(*names: str) -> Any:
        for name in names:
            value = (
                track.get(name)
                if isinstance(track, dict)
                else getattr(track, name, None)
            )
            if value:
                return value
        return ""

    return {
        "title": str(field("title", "name")),
        "artists": str(field("artists", "artist")),
        "album": str(field("album", "album_name")),
        "duration_ms": field("duration_ms") or 0,
        "isrc": str(field("isrc")),
        "external_url": str(field("external_url", "externalUrl", "link", "url")),
    }


def _source_url(url: Any) -> str:
    """The provider playlist link an import follows, or "" when it is not
    one a later sync could fetch again."""
    url = str(url or "").strip() if isinstance(url, str) else ""
    if not url.startswith(("http://", "https://")) or len(url) > 2048:
        return ""
    return url


def _remote_track(item: dict[str, Any]) -> dict[str, Any] | None:
    """A not-downloaded playlist entry for a provider track."""
    title = str(item.get("title") or item.get("name") or "").strip()[:500]
    if not title:
        return None
    artist = str(item.get("artists") or item.get("artist") or "").strip()[:500]
    album = str(item.get("album") or item.get("album_name") or "").strip()[:500]
    try:
        duration = float(item.get("duration_ms") or 0) / 1000 or float(
            item.get("duration_s") or 0
        )
    except (TypeError, ValueError):
        duration = 0.0
    if not math.isfinite(duration) or duration < 0:
        duration = 0.0
    url = str(item.get("external_url") or item.get("source_url") or "").strip()
    if not url.startswith(("http://", "https://", "spotify:")) or len(url) > 2048:
        url = ""
    track = {
        "title": title,
        "artist": artist,
        "album": album,
        "duration_s": duration,
        "isrc": str(item.get("isrc") or "").strip().upper()[:32],
        "source_url": url,
    }
    track["path"] = player_playlists.remote_key(track)
    return track


_ARTIST_SPLIT = re.compile(
    r"\s*(?:,|&|;|/|\bfeat\.?|\bft\.?|\bx\b|\band\b)\s*", re.IGNORECASE
)


def _norm_title(text: str) -> str:
    # Accents, a guest credit in or out of brackets and a remaster suffix
    # all leave the song the same: "Halo - 2011 Remaster" on disk is the
    # "Halo" a playlist lists (core/playlist_sync.bare_title).
    return bare_title(text)


#: What a list writes for an artist it does not know: no artist at all.
_PLACEHOLDER_NAMES = frozenset(
    {"unknown", "unknown artist", "various", "various artists"}
)


def _artist_names(text: str) -> set[str]:
    names = {_norm_title(name) for name in _ARTIST_SPLIT.split(text or "")}
    return names - _PLACEHOLDER_NAMES - {""}


def _title_and_artist(track: dict[str, Any]) -> tuple[str, str]:
    """The title and artist a library file is known by. A file with no
    tags shows its file name, "Title - Artist" in Mornye's naming, so that
    name stands in for them."""
    title = str(track.get("title") or "")
    artist = str(track.get("artist") or "")
    if not artist and title == Path(str(track.get("path") or "")).stem:
        head, separator, tail = title.rpartition(" - ")
        if separator and head:
            return head, tail
    return title, artist


class _LibraryIndex:
    """Finds the library file for a provider track: the file downloaded
    from its link (the URL tag), the same ISRC, else the same title with at
    least one artist in common (the closest duration when several files
    qualify)."""

    def __init__(self, tracks: list[dict[str, Any]]) -> None:
        self.by_link: dict[str, list[dict[str, Any]]] = {}
        self.by_isrc: dict[str, list[dict[str, Any]]] = {}
        self.by_title: dict[str, list[tuple[dict[str, Any], set[str]]]] = {}
        for track in tracks:
            link = _track_link(track.get("source_url") or "")
            if link:
                self.by_link.setdefault(link, []).append(track)
            if track.get("isrc"):
                self.by_isrc.setdefault(track["isrc"], []).append(track)
            title, artist = _title_and_artist(track)
            self.by_title.setdefault(_norm_title(title), []).append(
                (track, _artist_names(artist))
            )

    def match(
        self,
        remote: dict[str, Any],
        present: Callable[[dict[str, Any]], bool] = lambda track: True,
    ) -> dict[str, Any] | None:
        """`present` passes over a row whose file has gone, so that another
        copy of the song can answer."""
        link = _track_link(remote["source_url"])
        for rows in (self.by_link.get(link), self.by_isrc.get(remote["isrc"])):
            found = next(filter(present, rows or []), None)
            if found:
                return self._local(found, remote)
        title = _norm_title(remote["title"])
        if not title or title in _PLACEHOLDER_NAMES:
            return None
        artists = _artist_names(remote["artist"])
        candidates = [
            track
            for track, names in self.by_title.get(title, [])
            if not artists or artists & names
        ]
        wanted = remote["duration_s"]
        if wanted:
            candidates.sort(key=lambda t: abs((t["duration_s"] or 0) - wanted))
        for track in candidates:
            seconds = track.get("duration_s")
            if wanted and seconds and abs(seconds - wanted) > 10:
                continue  # another version (live, extended…), not this one
            if present(track):
                return self._local(track, remote)
        return None

    @staticmethod
    def _local(track: dict[str, Any], remote: dict[str, Any]) -> dict[str, Any]:
        return {
            **track,
            "isrc": track.get("isrc") or remote["isrc"],
            "source_url": remote["source_url"],
        }


def _track_link(url: str) -> str:
    """A track link without the share junk (``?si=…``) two copies differ by."""
    parts = urlsplit(str(url or "").strip())
    if not parts.scheme or not parts.netloc:
        return ""
    return f"{parts.netloc.casefold()}{parts.path.rstrip('/')}"


class _SongIndex:
    """Tells whether a song is already in a playlist, however it is listed.

    The same song can carry an ISRC in one entry (read from the file it was
    linked to) and none in another (a provider that does not send it), so
    no single key works: the same ISRC, the same track link, or the same
    title with an artist in common and a duration within 10 s all count.
    """

    def __init__(self, tracks: Iterable[dict[str, Any]] = ()) -> None:
        self.isrcs: set[str] = set()
        self.links: set[str] = set()
        self.titles: dict[str, list[tuple[set[str], float]]] = {}
        for track in tracks:
            self.add(track)

    def add(self, track: dict[str, Any]) -> None:
        isrc = str(track.get("isrc") or "").strip().upper()
        if isrc:
            self.isrcs.add(isrc)
        link = _track_link(track.get("source_url") or "")
        if link:
            self.links.add(link)
        title = _norm_title(track.get("title") or "")
        if title:
            self.titles.setdefault(title, []).append(
                (
                    _artist_names(track.get("artist") or ""),
                    float(track.get("duration_s") or 0),
                )
            )

    def __contains__(self, track: dict[str, Any]) -> bool:
        isrc = str(track.get("isrc") or "").strip().upper()
        if isrc and isrc in self.isrcs:
            return True
        link = _track_link(track.get("source_url") or "")
        if link and link in self.links:
            return True
        artists = _artist_names(track.get("artist") or "")
        duration = float(track.get("duration_s") or 0)
        for names, seconds in self.titles.get(
            _norm_title(track.get("title") or ""), []
        ):
            if artists and names and not artists & names:
                continue
            if duration and seconds and abs(duration - seconds) > 10:
                continue
            return True
        return False


def _download_track(track: dict[str, Any]) -> dict[str, Any]:
    """A playlist entry as the track a download job takes.

    Only the link has to be right: the downloader looks the song up again
    from it (title, album, cover, track number), so what the playlist kept
    is only a stand-in until then.
    """
    return {
        "id": "",
        "title": track.get("title") or "",
        "artists": track.get("artist") or "",
        "album": track.get("album") or "",
        "album_artist": track.get("artist") or "",
        "isrc": track.get("isrc") or "",
        "duration_ms": int(float(track.get("duration_s") or 0) * 1000),
        "external_url": track.get("source_url") or "",
    }


class PlayerPlaylistsMixin:
    owner: str
    if TYPE_CHECKING:
        _is_approved_path: Any
        _start_download_job: Any
        log: Any
        download_dir: str
        _tracklists: Any

    def _playlist_cover(self, data_url: str) -> str:
        if not data_url:
            return ""
        if not isinstance(data_url, str) or len(data_url) > _MAX_COVER_BYTES * 2:
            raise ValueError("Cover image is too large.")
        header, separator, encoded = data_url.partition(",")
        if not separator or not header.lower().startswith("data:image/"):
            raise ValueError("Choose a supported image file.")
        try:
            raw = base64.b64decode(encoded, validate=True)
        except (binascii.Error, ValueError) as exc:
            raise ValueError("The cover image could not be read.") from exc
        if not raw or len(raw) > _MAX_COVER_BYTES:
            raise ValueError("Cover image must be smaller than 5 MB.")
        try:
            from PIL import Image

            with Image.open(io.BytesIO(raw)) as source:
                if source.format not in {"JPEG", "PNG", "WEBP", "GIF"}:
                    raise ValueError("Choose a JPEG, PNG, WebP or GIF image.")
                if source.width * source.height > 25_000_000:
                    raise ValueError("Cover image dimensions are too large.")
                image = source.convert("RGB")
                image.thumbnail((512, 512))
                output = io.BytesIO()
                image.save(output, format="JPEG", quality=86, optimize=True)
        except ValueError:
            raise
        except Exception as exc:
            raise ValueError(
                "The cover image is invalid or could not be decoded."
            ) from exc
        return "data:image/jpeg;base64," + base64.b64encode(output.getvalue()).decode(
            "ascii"
        )

    def _playlist_tracks(self, tracks: Any) -> list[dict[str, Any]]:
        if not isinstance(tracks, list):
            raise ValueError("Tracks must be a list.")
        if len(tracks) > player_playlists.MAX_TRACKS:
            raise ValueError("The playlist contains too many tracks.")
        out: list[dict[str, Any]] = []
        seen: set[str] = set()
        for item in tracks:
            if not isinstance(item, dict):
                raise ValueError("A playlist track has an invalid shape.")
            path = item.get("path")
            if not isinstance(path, str) or not path:
                raise ValueError("A playlist track is missing its file path.")
            try:
                resolved = Path(path).expanduser().resolve(strict=True)
                if (
                    not resolved.is_file()
                    or resolved.suffix.lower() not in SUPPORTED_SUFFIXES
                    or not self._is_approved_path(str(resolved))
                ):
                    continue
            except (OSError, RuntimeError, ValueError):
                continue
            local_path = str(resolved)
            if local_path in seen:
                continue
            seen.add(local_path)
            try:
                duration = float(item.get("duration_s") or 0)
            except (TypeError, ValueError):
                duration = 0.0
            if not math.isfinite(duration) or duration < 0:
                duration = 0.0
            out.append(
                {
                    "path": local_path,
                    "title": str(item.get("title") or resolved.stem)[:500],
                    "artist": str(item.get("artist") or "")[:500],
                    "album": str(item.get("album") or "")[:500],
                    "duration_s": duration,
                    "isrc": str(item.get("isrc") or "").strip().upper()[:32],
                    "source_url": source_link(str(item.get("source_url") or "")),
                }
            )
        return out

    # ── A fetched list against the library ─────────────────────────────

    def _library_match_index(self) -> tuple[bool, _LibraryIndex]:
        """(library has songs, index of the ones the caller may see), kept
        until the stored library changes."""
        from ..core import player_library

        key = (player_library.version(), self.owner, self.download_dir)
        cached = getattr(self, "_library_match_cache", None)
        if cached is None or cached[0] != key:
            allowed = owner_filter(
                self.owner, self.download_dir, getattr(self, "account_roots", None)
            )
            rows = [
                {"title": "", "artist": "", "duration_s": 0, **row, "path": path}
                for path, _size, row in player_library.all_rows()
                if allowed(path)
            ]
            cached = (key, bool(rows), _LibraryIndex(rows))
            self._library_match_cache = cached
        return cached[1], cached[2]

    @staticmethod
    def _library_file(library: _LibraryIndex, track: Any) -> str:
        """The file on disk that is `track`, or ""."""
        remote = _remote_track(_provider_track_dict(track))
        # Only the candidates for this song are looked at on disk.
        found = (
            library.match(remote, lambda row: os.path.isfile(row["path"]))
            if remote
            else None
        )
        return found["path"] if found else ""

    def _owned_paths(self, tracks: list) -> dict[str, str]:
        """{track id: its library file, or ""}, by match_list_library's
        match."""
        try:
            _, library = self._library_match_index()
            return {t.id: self._library_file(library, t) for t in tracks}
        except Exception as e:
            self.log(f"[player] could not compare with the library: {e}", "warn")
            return {t.id: "" for t in tracks}

    def match_list_library(self, list_id: int) -> dict:
        """Which tracks of a list shown on Home are already in the library,
        as the positions `download_tracks` takes."""
        try:
            context = self._tracklists.get(int(list_id))
        except (TypeError, ValueError, OverflowError):
            context = None
        if context is None:
            return {"status": "error", "error": "That list is no longer loaded."}
        try:
            scanned, library = self._library_match_index()
            owned: list[int] = []
            missing: list[int] = []
            for index, track in enumerate(context[0]):
                have = self._library_file(library, track)
                (owned if have else missing).append(index)
        except Exception as e:
            self.log(f"[player] could not compare with the library: {e}", "error")
            return {"status": "error", "error": str(e)}
        return {
            "status": "ok",
            "scanned": scanned,
            "total": len(context[0]),
            "owned": owned,
            "missing": missing,
        }

    # ── Favorite songs (core/player_favorites.py) ──────────────────────

    def get_player_favorites(self) -> dict:
        from ..core import player_favorites

        return {
            "status": "ok",
            "favorites": player_favorites.list_favorites(self.owner),
        }

    def set_player_favorite(self, paths: Any, on: bool = True) -> dict:
        """Star or unstar library files. Only files the library may play
        are accepted; unstarring takes any path, so a favorite whose file
        has gone can still be removed."""
        from ..core import player_favorites

        if isinstance(paths, str):
            paths = [paths]
        if not isinstance(paths, list) or not paths:
            return {"status": "error", "error": "Choose a song first."}
        wanted = [p for p in paths if isinstance(p, str) and p]
        if on:
            wanted = [
                p
                for p in wanted
                if not player_playlists.is_remote(p) and self._is_approved_path(p)
            ]
            if not wanted:
                return {
                    "status": "error",
                    "error": "Only songs in your library can be favorites.",
                }
        try:
            favorites = player_favorites.set_favorite(self.owner, wanted, bool(on))
        except (ValueError, OSError) as exc:
            return {"status": "error", "error": str(exc)}
        return {"status": "ok", "favorites": favorites}

    def get_player_playlists(self) -> dict:
        try:
            smart_playlists.refresh(
                self.owner, roots=getattr(self, "account_roots", None)
            )
        except Exception:
            # A list a little out of date is better than no playlists.
            logger.warning("refreshing the smart playlists failed", exc_info=True)
        return {
            "status": "ok",
            "playlists": player_playlists.list_playlists(self.owner),
        }

    def create_player_playlist(
        self,
        name: str,
        description: str = "",
        cover_data_url: str = "",
        tracks: Any = None,
    ) -> dict:
        try:
            playlist = player_playlists.create_playlist(
                name,
                description,
                self._playlist_cover(cover_data_url),
                self._playlist_tracks([] if tracks is None else tracks),
                self.owner,
            )
        except (MornyeError, ValueError, TypeError, OSError) as exc:
            return {"status": "error", "error": str(exc)}
        return {"status": "ok", "playlist": playlist}

    def update_player_playlist(
        self,
        playlist_id: str,
        name: str,
        description: str,
        cover_data_url: str = "",
    ) -> dict:
        try:
            stored = next(
                (
                    item
                    for item in player_playlists.list_playlists(self.owner)
                    if item["id"] == playlist_id
                ),
                None,
            )
            # The editor sends the saved cover back unchanged on every save;
            # re-encoding it would cost JPEG quality each time.
            cover = (
                cover_data_url
                if stored is not None and cover_data_url == stored["cover"]
                else self._playlist_cover(cover_data_url)
            )
            playlist = player_playlists.update_playlist(
                playlist_id,
                self.owner,
                name=name,
                description=description,
                cover=cover,
            )
        except (MornyeError, ValueError, TypeError, OSError) as exc:
            return {"status": "error", "error": str(exc)}
        if playlist is None:
            return {"status": "error", "error": "Playlist not found."}
        return {"status": "ok", "playlist": playlist}

    def delete_player_playlist(self, playlist_id: str) -> dict:
        if not player_playlists.delete_playlist(playlist_id, self.owner):
            return {"status": "error", "error": "Playlist not found."}
        return {"status": "ok"}

    def add_player_playlist_tracks(self, playlist_id: str, tracks: Any) -> dict:
        if smart_playlists.is_smart(playlist_id, self.owner):
            return {"status": "error", "error": _SMART_EDIT}
        try:
            playlist = player_playlists.add_tracks(
                playlist_id, self.owner, self._playlist_tracks(tracks)
            )
        except (ValueError, TypeError, OSError) as exc:
            return {"status": "error", "error": str(exc)}
        if playlist is None:
            return {"status": "error", "error": "Playlist not found."}
        return {"status": "ok", "playlist": playlist}

    def remove_player_playlist_track(self, playlist_id: str, path: str) -> dict:
        if smart_playlists.is_smart(playlist_id, self.owner):
            return {"status": "error", "error": _SMART_EDIT}
        try:
            resolved = (
                path
                if player_playlists.is_remote(path)
                else str(Path(path).expanduser().resolve(strict=False))
            )
            playlist = player_playlists.remove_track(playlist_id, self.owner, resolved)
        except (ValueError, TypeError, OSError) as exc:
            return {"status": "error", "error": str(exc)}
        if playlist is None:
            return {"status": "error", "error": "Playlist not found."}
        return {"status": "ok", "playlist": playlist}

    def reorder_player_playlist_tracks(self, playlist_id: str, paths: Any) -> dict:
        if not isinstance(paths, list) or not all(
            isinstance(path, str) for path in paths
        ):
            return {"status": "error", "error": "The playlist order is invalid."}
        if smart_playlists.is_smart(playlist_id, self.owner):
            return {"status": "error", "error": _SMART_EDIT}
        try:
            playlist = player_playlists.reorder_tracks(playlist_id, self.owner, paths)
        except (ValueError, TypeError, OSError) as exc:
            return {"status": "error", "error": str(exc)}
        if playlist is None:
            return {"status": "error", "error": "Playlist not found."}
        return {"status": "ok", "playlist": playlist}

    # ── Smart playlists (core/smart_playlists.py) ─────────────────────────────

    def get_smart_playlist_options(self) -> dict:
        """The fields, operators, sorts and templates the rule editor offers."""
        return {"status": "ok", **smart_playlists.options()}

    def preview_smart_playlist(self, spec: Any) -> dict:
        """How many songs `spec` would choose now, and the first of them."""
        try:
            cleaned = smart_playlists.clean_spec(spec)
            tracks = smart_playlists.evaluate(
                cleaned, self.owner, roots=getattr(self, "account_roots", None)
            )
        except ValueError as exc:
            return {"status": "error", "error": str(exc)}
        return {
            "status": "ok",
            "count": len(tracks),
            "tracks": tracks[:8],
            "summary": smart_playlists.describe(cleaned),
        }

    def set_player_playlist_smart(self, playlist_id: str, spec: Any = None) -> dict:
        """Makes the playlist smart with the rules in `spec` and fills it, or
        an ordinary playlist again (keeping its songs) when `spec` is empty."""
        try:
            playlist = smart_playlists.set_rules(
                playlist_id,
                self.owner,
                spec if spec else None,
                roots=getattr(self, "account_roots", None),
            )
        except (ValueError, TypeError) as exc:
            return {"status": "error", "error": str(exc)}
        if playlist is None:
            return {"status": "error", "error": "Playlist not found."}
        return {"status": "ok", "playlist": playlist}

    def refresh_smart_playlist(self, playlist_id: str) -> dict:
        """Works out a smart playlist's songs again now."""
        spec = smart_playlists.smart_specs(self.owner).get(playlist_id)
        if spec is None:
            return {"status": "error", "error": "This is not a smart playlist."}
        playlist = smart_playlists.refresh_one(
            playlist_id, self.owner, spec, roots=getattr(self, "account_roots", None)
        )
        if playlist is None:
            return {"status": "error", "error": "Playlist not found."}
        return {"status": "ok", "playlist": playlist}

    def export_player_playlist(self, playlist_id: str) -> dict:
        playlist = next(
            (
                item
                for item in player_playlists.list_playlists(self.owner)
                if item["id"] == playlist_id
            ),
            None,
        )
        if playlist is None:
            return {"status": "error", "error": "Playlist not found."}
        lines = ["#EXTM3U"]
        for track in playlist["tracks"]:
            duration = max(0, round(track["duration_s"]))
            display = " - ".join(
                part for part in (track["artist"], track["title"]) if part
            )
            display = display.replace("\r", " ").replace("\n", " ")
            if track["downloaded"]:
                location = Path(track["path"]).as_uri()
            elif track["source_url"].startswith(("http://", "https://")):
                location = track["source_url"]
            else:
                continue  # not downloaded, and nothing to point at
            lines.extend((f"#EXTINF:{duration},{display}", location))
        safe_name = "".join(
            char if char.isalnum() or char in " -_." else "_"
            for char in playlist["name"]
        ).strip(" .")
        return {
            "status": "ok",
            "name": safe_name or "Playlist",
            "text": "\n".join(lines) + "\n",
        }

    def _resolve_player_playlist_import(
        self, text: str, filename: str, library_tracks: Any
    ) -> dict[str, Any]:
        if not isinstance(text, str) or len(text.encode("utf-8")) > _MAX_IMPORT_BYTES:
            raise ValueError("Playlist file must be smaller than 5 MB.")
        safe_filename = Path(filename).name or "playlist.m3u8"
        document = read_m3u_text(text, name=safe_filename)
        candidates = self._playlist_tracks(
            [] if library_tracks is None else library_tracks
        )
        by_path = {track["path"]: track for track in candidates}
        by_name: dict[str, list[dict[str, Any]]] = {}
        for track in candidates:
            by_name.setdefault(Path(track["path"]).name.casefold(), []).append(track)

        row_by_line = {row.line: row for row in document.rows}
        imported: list[dict[str, Any]] = []
        missing: list[str] = []
        ambiguous: list[str] = []
        for number, raw in enumerate(text.lstrip("\ufeff").splitlines(), start=1):
            location = raw.strip()
            row = row_by_line.get(number)
            if not location or location.startswith("#") or row is None:
                continue
            direct = ""
            if location.lower().startswith("file://"):
                direct = unquote(urlsplit(location).path)
            elif not location.lower().startswith(("http://", "https://", "spotify:")):
                direct = location
            match = None
            is_ambiguous = False
            if direct:
                direct_path = Path(direct).expanduser()
                try:
                    match = by_path.get(str(direct_path.resolve(strict=True)))
                except (OSError, RuntimeError, ValueError):
                    pass
                if match is None:
                    path_type = PureWindowsPath if "\\" in direct else Path
                    same_name = by_name.get(path_type(direct).name.casefold(), [])
                    if len(same_name) == 1:
                        match = same_name[0]
                    elif len(same_name) > 1:
                        narrowed = [
                            track
                            for track in same_name
                            if (
                                not row.title
                                or track["title"].casefold() == row.title.casefold()
                            )
                            and (
                                not row.artist
                                or track["artist"].casefold() == row.artist.casefold()
                            )
                        ]
                        if len(narrowed) == 1:
                            match = narrowed[0]
                        else:
                            is_ambiguous = True
            if match is None and row.title:
                narrowed = [
                    track
                    for track in candidates
                    if track["title"].casefold() == row.title.casefold()
                    and (
                        not row.artist
                        or track["artist"].casefold() == row.artist.casefold()
                    )
                ]
                if len(narrowed) == 1:
                    match = narrowed[0]
                elif len(narrowed) > 1:
                    is_ambiguous = True
            if match is None:
                label = " - ".join(part for part in (row.artist, row.title) if part)
                if is_ambiguous:
                    ambiguous.append(label or location)
                else:
                    missing.append(label or location)
            else:
                imported.append(match)
        return {
            "tracks": imported,
            "missing": missing,
            "ambiguous": ambiguous,
        }

    def preview_player_playlist_import(
        self, text: str, filename: str, library_tracks: Any = None
    ) -> dict:
        try:
            result = self._resolve_player_playlist_import(
                text, filename, library_tracks
            )
        except (MornyeError, ValueError, TypeError, OSError) as exc:
            return {"status": "error", "error": str(exc)}
        return {
            "status": "ok",
            "matched": len(result["tracks"]),
            "skipped": len(result["missing"]),
            "ambiguous": len(result["ambiguous"]),
            "missing_tracks": result["missing"][:20],
            "ambiguous_tracks": result["ambiguous"][:20],
        }

    def fetch_player_playlist_import(self, url: str) -> dict:
        try:
            text, filename = _download_playlist_url(url)
        except (MornyeError, ValueError, TypeError, OSError) as exc:
            return {"status": "error", "error": str(exc)}
        return {"status": "ok", "text": text, "filename": filename}

    def fetch_player_playlist_search_import(self, url: str) -> dict:
        """A playlist found through a provider, ready for
        `import_player_playlist_collection`: name, description, cover and
        every track."""
        from ..core.loop_runner import run_sync
        from ..core.tracklist import resolve_tracklist

        try:
            tracklist = run_sync(resolve_tracklist(url))
        except Exception as exc:
            logger.warning("Could not fetch playlist search result: %s", exc)
            return {
                "status": "error",
                "error": str(exc) or "Could not fetch the playlist.",
            }
        if not tracklist.tracks:
            return {
                "status": "error",
                "error": "The playlist provider returned no tracks.",
            }
        if len(tracklist.tracks) > player_playlists.MAX_TRACKS:
            return {
                "status": "error",
                "error": f"A playlist can contain at most {player_playlists.MAX_TRACKS} tracks.",
            }
        meta = getattr(tracklist, "meta", None)
        meta = meta if isinstance(meta, dict) else {}
        return {
            "status": "ok",
            "name": tracklist.name or "Imported playlist",
            "description": str(meta.get("description") or ""),
            "cover": str(getattr(tracklist, "cover", "") or ""),
            "tracks": [_provider_track_dict(track) for track in tracklist.tracks],
        }

    def import_player_playlist_collection(
        self,
        name: str,
        description: str = "",
        cover_url: str = "",
        tracks: Any = None,
        library_tracks: Any = None,
        playlist_id: str = "",
        source_url: str = "",
    ) -> dict:
        """Import a whole playlist found through a provider.

        Every song is kept, in order. Songs already in the library (same
        ISRC, else same title and artist) point at their file; the others
        are kept as not downloaded, and `link_player_playlist_tracks`
        points them at their file once they are. The cover is fetched and
        re-encoded like an uploaded one; a cover that cannot be fetched
        does not stop the import. A new playlist given the provider link it
        came from as `source_url` follows it: `sync_player_playlist` adds
        the songs added there later.
        """
        try:
            if not isinstance(tracks, list) or not tracks:
                raise ValueError("The playlist has no tracks.")
            if len(tracks) > player_playlists.MAX_TRACKS:
                raise ValueError(
                    f"A playlist can contain at most {player_playlists.MAX_TRACKS} tracks."
                )
            library = _LibraryIndex(
                self._playlist_tracks([] if library_tracks is None else library_tracks)
            )
            entries: list[dict[str, Any]] = []
            source_keys: list[str] = []
            for item in tracks:
                if not isinstance(item, dict):
                    raise ValueError("A playlist track has an invalid shape.")
                remote = _remote_track(item)
                if remote is None:
                    continue
                source_keys.append(remote["path"])
                entries.append(library.match(remote) or remote)
            if not entries:
                raise ValueError("The playlist has no usable tracks.")

            if playlist_id:
                before = player_playlists.get_playlist(playlist_id, self.owner)
                if before is None:
                    return {"status": "error", "error": "Playlist not found."}
                playlist = player_playlists.add_tracks(playlist_id, self.owner, entries)
            else:
                cover = ""
                if isinstance(cover_url, str) and cover_url.startswith(
                    ("http://", "https://")
                ):
                    try:
                        cover = self._playlist_cover(_download_cover(cover_url))
                    except ValueError as exc:
                        logger.info("Playlist cover not imported: %s", exc)
                playlist = player_playlists.create_playlist(
                    str(name or "").strip()[: player_playlists.MAX_NAME_LENGTH]
                    or "Imported playlist",
                    str(description or "")[: player_playlists.MAX_DESCRIPTION_LENGTH],
                    cover,
                    entries,
                    self.owner,
                    source_url=_source_url(source_url),
                    source_keys=source_keys,
                )
        except (MornyeError, ValueError, TypeError, OSError) as exc:
            return {"status": "error", "error": str(exc)}
        if playlist is None:
            return {"status": "error", "error": "Playlist not found."}
        imported = [
            t for t in playlist["tracks"] if t["path"] in {e["path"] for e in entries}
        ]
        downloaded = sum(1 for t in imported if t["downloaded"])
        return {
            "status": "ok",
            "playlist": playlist,
            "imported": len(imported),
            "downloaded": downloaded,
            "not_downloaded": len(imported) - downloaded,
        }

    def set_player_playlist_source(self, playlist_id: str, url: str = "") -> dict:
        """Make a playlist follow a provider playlist link, then sync it.

        For playlists imported before they could follow their source: the
        songs listed now count as seen, so the first sync adds only what
        the source has beyond them. An empty `url` stops following. A link
        that cannot be fetched is not kept.
        """
        url = str(url or "").strip() if isinstance(url, str) else ""
        followed = _source_url(url)
        if url and not followed:
            return {
                "status": "error",
                "error": "Paste the link of a playlist (https://…).",
            }
        playlist = player_playlists.get_playlist(playlist_id, self.owner)
        if playlist is None:
            return {"status": "error", "error": "Playlist not found."}
        previous = player_playlists.playlist_source(playlist_id, self.owner)
        seen = {player_playlists.remote_key(t) for t in playlist["tracks"]}
        player_playlists.set_playlist_source(playlist_id, self.owner, followed, seen)
        if not followed:
            return {
                "status": "ok",
                "playlist": player_playlists.get_playlist(playlist_id, self.owner),
                "added": 0,
            }
        result = self.sync_player_playlist(playlist_id)
        if result.get("status") != "ok" and previous is not None:
            old_url, old_keys = previous
            player_playlists.set_playlist_source(
                playlist_id, self.owner, old_url, old_keys
            )
        return result

    def sync_player_playlist(self, playlist_id: str) -> dict:
        """Add the songs added to the provider playlist this one follows.

        Only additions travel: a song the source dropped stays here, and
        one the user removed here is not brought back, since the source
        listed it before. New songs are appended as not downloaded; the
        Player points them at their file when the library has one.
        """
        source = player_playlists.playlist_source(playlist_id, self.owner)
        if source is None:
            return {"status": "error", "error": "Playlist not found."}
        url, known = source
        if not url:
            return {
                "status": "error",
                "error": "This playlist does not follow a provider playlist.",
            }
        fetched = self.fetch_player_playlist_search_import(url)
        if fetched.get("status") != "ok":
            return fetched
        playlist = player_playlists.get_playlist(playlist_id, self.owner)
        if playlist is None:
            return {"status": "error", "error": "Playlist not found."}
        # Not-downloaded entries that repeat a song already listed (a file,
        # or an earlier entry) go: they are what an earlier sync that
        # missed the match left behind. Files are never removed.
        present = _SongIndex([t for t in playlist["tracks"] if t["downloaded"]])
        drop: list[str] = []
        for track in playlist["tracks"]:
            if track["downloaded"]:
                continue
            if track in present:
                drop.append(track["path"])
            else:
                present.add(track)
        keys: list[str] = []
        added: list[dict[str, Any]] = []
        for item in fetched["tracks"]:
            remote = _remote_track(item)
            if remote is None:
                continue
            keys.append(remote["path"])
            if remote["path"] in known or remote in present:
                continue
            present.add(remote)
            added.append(remote)
        try:
            playlist = player_playlists.record_source_sync(
                playlist_id, self.owner, keys, added, drop
            )
        except (ValueError, TypeError, OSError) as exc:
            return {"status": "error", "error": str(exc)}
        if playlist is None:
            return {"status": "error", "error": "Playlist not found."}
        return {
            "status": "ok",
            "playlist": playlist,
            "added": len(added),
            "removed": len(drop),
        }

    def link_player_playlist_tracks(self, links: Any, folders: Any = None) -> dict:
        """Point not-downloaded playlist entries at files now in the library.

        `links` is a list of `{"key": <remote key>, "track": <library
        track>}`; each track is checked like any other playlist file. A key
        may also be the path of an entry whose file is gone (`folders` are
        the library's): its file is then looked for here, by link or ISRC.
        """
        if not isinstance(links, list):
            return {"status": "error", "error": "Links must be a list."}
        mapping: dict[str, dict[str, Any]] = {}
        local: set[str] = set()
        for link in links[: player_playlists.MAX_TRACKS]:
            if not isinstance(link, dict):
                continue
            key = link.get("key")
            if not isinstance(key, str):
                continue
            if not player_playlists.is_remote(key):
                local.add(key)
                continue
            checked = (
                self._playlist_tracks([link.get("track")])
                if isinstance(link.get("track"), dict)
                else []
            )
            if checked:
                mapping[key] = checked[0]
        try:
            found = self._find_vanished(local, folders) if local else {}
            mapping.update(found)
            changed = player_playlists.link_tracks(self.owner, mapping, found)
        except (ValueError, TypeError, OSError) as exc:
            return {"status": "error", "error": str(exc)}
        return {
            "status": "ok",
            "linked": changed,
            "playlists": (
                player_playlists.list_playlists(self.owner) if changed else None
            ),
        }

    # ── Songs whose file is gone (core/vanished.py) ────────────────────

    def _file_state(self, path: str, folders: Any) -> str:
        return vanished.state(path, folders, self._is_approved_path)

    def _find_vanished(
        self, paths: set[str], folders: Any
    ) -> dict[str, dict[str, Any]]:
        """{old path: library track} for the entries among `paths` whose file
        is gone and that another file of the library now holds. Matched by
        the link or ISRC the entry (or its download) had, never by title."""
        from ..core import player_library

        gone: dict[str, dict[str, Any]] = {}
        for playlist in player_playlists.list_playlists(self.owner):
            for track in playlist["tracks"]:
                path = track["path"]
                if path in paths and self._file_state(path, folders) == "gone":
                    gone[path] = track
        wanted: dict[str, tuple[str, str]] = {}
        for path, (link, isrc) in self._entry_references(gone.values()).items():
            wanted[path] = (_track_link(link), isrc)
        if not wanted:
            return {}
        allowed = owner_filter(
            self.owner, self.download_dir, getattr(self, "account_roots", None)
        )
        # The rows by link and by ISRC, read once however many are looked for.
        by_link: dict[str, list] = {}
        by_isrc: dict[str, list] = {}
        for path, _size, row in player_library.all_rows():
            if not allowed(path):
                continue
            other = str(row.get("isrc") or "").strip().upper()
            link = _track_link(row.get("source_url") or "")
            if link:
                by_link.setdefault(link, []).append((path, row, other))
            if other:
                by_isrc.setdefault(other, []).append((path, row))
        found = {}
        for old, (link, isrc) in wanted.items():
            # Same link first; never one whose ISRC differs.
            matches = [
                (False, path, row)
                for path, row, other in by_link.get(link, ())
                if not (isrc and other and other != isrc)
            ]
            matches += [(True, path, row) for path, row in by_isrc.get(isrc, ())]
            for _rank, path, row in sorted(matches, key=lambda m: m[:2]):
                checked = self._playlist_tracks([{**row, "path": path}])
                if checked and checked[0]["path"] != old:
                    found[old] = checked[0]
                    break
        return found

    def _entry_references(
        self, tracks: Iterable[dict[str, Any]]
    ) -> dict[str, tuple[str, str]]:
        """{path: (link, ISRC)} of local entries: their own, else what the
        download history has for that exact path."""
        from ..core import download_log

        tracks = list(tracks)
        history = download_log.references_for(
            self.owner, [t["path"] for t in tracks if not t["source_url"]]
        )
        out = {}
        for track in tracks:
            link, isrc = track["source_url"], track["isrc"]
            if not link:
                spotify_id, known = history.get(track["path"], ("", ""))
                if re.fullmatch(r"[A-Za-z0-9]{22}", spotify_id):
                    link = f"https://open.spotify.com/track/{spotify_id}"
                isrc = isrc or known
            out[track["path"]] = (link, isrc.strip().upper())
        return out

    def download_player_playlist_tracks(
        self,
        playlist_id: str,
        paths: Any = None,
        config: dict | None = None,
        folders: Any = None,
    ) -> dict:
        """Download a playlist's songs that are not in the library.

        An entry with a file is downloaded again only when that file is gone
        from a library folder (`folders`) that can be read.

        `paths` picks the entries (a missing file's path counts too); none
        means every not-downloaded one. Each is downloaded from its own
        track link. An entry saved without one gets it from the playlist
        this one follows, matched like a sync matches. Once downloaded,
        the Player's next scan points the entries at their files.
        """
        playlist = player_playlists.get_playlist(playlist_id, self.owner)
        if playlist is None:
            return {"status": "error", "error": "Playlist not found."}
        if paths is None:
            chosen = [t for t in playlist["tracks"] if not t["downloaded"]]
        elif isinstance(paths, list):
            wanted = {str(p) for p in paths}
            chosen = [t for t in playlist["tracks"] if t["path"] in wanted]
        else:
            return {"status": "error", "error": "Paths must be a list."}
        states = {
            t["path"]: self._file_state(t["path"], folders)
            for t in chosen
            if t["downloaded"]
        }
        offline = sum(1 for t in chosen if states.get(t["path"]) == "offline")
        chosen = [
            t for t in chosen if not t["downloaded"] or states[t["path"]] == "gone"
        ]
        if not chosen and offline:
            return {
                "status": "error",
                "error": "A music folder of these songs is offline or empty, so "
                "they cannot be told apart from deleted ones. Check the drive or "
                "share, then try again.",
            }
        if not chosen:
            return {"status": "error", "error": "Nothing here to download."}
        references = self._entry_references(t for t in chosen if t["downloaded"])
        for track in chosen:
            if track["downloaded"]:
                track["source_url"], track["isrc"] = references[track["path"]]

        unlinked = [t for t in chosen if not t["source_url"] and not t["downloaded"]]
        if unlinked and playlist.get("source_url"):
            fetched = self.fetch_player_playlist_search_import(playlist["source_url"])
            candidates = [
                remote
                for remote in map(_remote_track, fetched.get("tracks") or [])
                if remote and remote["source_url"]
            ]
            for track in unlinked:
                hit = next((c for c in candidates if track in _SongIndex([c])), None)
                if hit:
                    track["source_url"] = hit["source_url"]
                    track["isrc"] = track["isrc"] or hit["isrc"]

        tracks = [_download_track(t) for t in chosen if t["source_url"]]
        skipped = len(chosen) - len(tracks)
        if not tracks:
            return {
                "status": "error",
                "error": "No link to download these songs from.",
            }
        self._start_download_job(
            {
                "indices": list(range(len(tracks))),
                "tracks": tracks,
                # No collection: these are loose songs, each fetched from
                # its own link, not a slice of the provider playlist.
                "source_url": "",
                "whole": False,
                "config": dict(config or {}),
                # Not the tracklist on screen: finishes as a background
                # download, like a staged one.
                "session": "",
            }
        )
        self.log(
            f"Downloading {len(tracks)} song(s) from '{playlist['name']}'…", "debug"
        )
        answer = {"status": "ok", "queued": len(tracks), "skipped": skipped}
        if offline:
            answer["offline"] = offline
        return answer

    def import_player_playlist(
        self,
        text: str,
        filename: str,
        name: str,
        description: str = "",
        cover_data_url: str = "",
        library_tracks: Any = None,
        playlist_id: str = "",
    ) -> dict:
        try:
            if playlist_id and smart_playlists.is_smart(playlist_id, self.owner):
                return {"status": "error", "error": _SMART_EDIT}
            result = self._resolve_player_playlist_import(
                text, filename, library_tracks
            )
            if playlist_id:
                before = next(
                    (
                        item
                        for item in player_playlists.list_playlists(self.owner)
                        if item["id"] == playlist_id
                    ),
                    None,
                )
                if before is None:
                    return {"status": "error", "error": "Playlist not found."}
                playlist = player_playlists.add_tracks(
                    playlist_id, self.owner, result["tracks"]
                )
                if playlist is None:
                    return {"status": "error", "error": "Playlist not found."}
                imported_count = len(playlist["tracks"]) - len(before["tracks"])
            else:
                playlist = player_playlists.create_playlist(
                    name,
                    description,
                    self._playlist_cover(cover_data_url),
                    result["tracks"],
                    self.owner,
                )
                imported_count = len(playlist["tracks"])
        except (MornyeError, ValueError, TypeError, OSError) as exc:
            return {"status": "error", "error": str(exc)}
        return {
            "status": "ok",
            "playlist": playlist,
            "imported": imported_count,
            "skipped": len(result["missing"]),
            "ambiguous": len(result["ambiguous"]),
        }
