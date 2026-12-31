"""core/spoken.py — Live Radio, Podcasts and Audiobooks.

The upstream app's Radio tab (lib/screens/radio_tab.dart), for Python:

- **Live radio** from the open station directory (radio-browser.info, a
  community pool of mirrors; ``RadioDirectory`` picks one at random, keeps
  it and moves to another when it fails), with saved stations.
- **Podcasts**: feeds followed by their RSS/Atom address, found through the
  iTunes podcast search, refreshed on demand; their new episodes show on
  Home (``new_episodes``).
- **Audiobooks** from the folders the person names: each folder of audio
  files is a book, each file a part; a single ``.m4b`` (or other file) with
  chapters inside is read with ffprobe. Bookmarks and the place reached are
  kept per book.

Off until turned on in Settings > Podcasts and audiobooks. Everything is
kept in one JSON file per account in the data folder.
"""

from __future__ import annotations

import hashlib
import ipaddress
import json
import logging
import math
import random
import re
import shutil
import socket
import subprocess
import threading
import time
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlencode, urljoin, urlparse

from .atomic_io import write_json_atomic
from .paths import data_path
from .safe_xml import fromstring

logger = logging.getLogger(__name__)

USER_AGENT = "Mornye/1.0 (+https://github.com/mornyeapp/Mornye-Python)"
TIMEOUT_S = 12
MAX_FEED_BYTES = 12 << 20
MAX_EPISODES = 300
NEW_EPISODE_DAYS = 14
AUDIO_SUFFIXES = frozenset(
    {".mp3", ".m4a", ".m4b", ".aac", ".flac", ".ogg", ".opus", ".wav", ".wma"}
)

_lock = threading.RLock()


class SpokenError(Exception):
    """Something the page says in words."""


class GoneError(SpokenError):
    """The server says the file is not there (404, 410)."""


# ── Storage ──────────────────────────────────────────────────────────────────


def _store_file(owner: str = "") -> Path:
    if not owner:
        return data_path("spoken.json")
    digest = hashlib.sha1(owner.encode()).hexdigest()[:16]  # noqa: S324
    return data_path(f"spoken-{digest}.json")


def _empty() -> dict[str, Any]:
    return {
        "enabled": False,
        "stations": [],
        # The country of the Radio tab's popular stations: "auto" follows the
        # page's language, "" is the whole world, else a two-letter code.
        "radio_country": "auto",
        "podcasts": {},
        "progress": {},
        "audiobook_folders": [],
        "books": [],
        "bookmarks": {},
        # Podcast episodes downloaded on their own (core/podcast_downloads.py).
        "auto_download": {},
        "downloads": {},
    }


def load(owner: str = "") -> dict[str, Any]:
    with _lock:
        try:
            raw = json.loads(_store_file(owner).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raw = {}
        state = _empty()
        if isinstance(raw, dict):
            for key, default in state.items():
                value = raw.get(key, default)
                if isinstance(value, type(default)):
                    state[key] = value
        return state


def save(owner: str, state: dict[str, Any]) -> None:
    with _lock:
        path = _store_file(owner)
        path.parent.mkdir(parents=True, exist_ok=True)
        write_json_atomic(path, state)


def now_ms() -> int:
    return int(time.time() * 1000)


# ── Fetching ─────────────────────────────────────────────────────────────────


def _public_host(host: str) -> bool:
    try:
        infos = socket.getaddrinfo(host, None)
    except OSError:
        return False
    for info in infos:
        try:
            ip = ipaddress.ip_address(info[4][0])
        except ValueError:
            return False
        if not ip.is_global:
            return False
    return True


def fetch(
    url: str,
    *,
    allow_private: bool = True,
    limit: int = MAX_FEED_BYTES,
    deadline: float | None = None,
) -> bytes:
    """The body at `url` (http/https only), following up to five redirects.
    With `allow_private` off (a shared --web server) only public hosts are
    reached, redirects included. Past `deadline` (time.monotonic) it gives
    up."""
    import requests

    for _ in range(6):
        parts = urlparse(url)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise SpokenError("Only http and https addresses can be read.")
        if not allow_private and not _public_host(parts.hostname):
            raise SpokenError("That address is not on the internet.")
        try:
            resp = requests.get(
                url,
                headers={"User-Agent": USER_AGENT},
                timeout=TIMEOUT_S,
                stream=True,
                allow_redirects=False,
            )
        except requests.RequestException as exc:
            raise SpokenError(f"Could not reach {parts.hostname}.") from exc
        with resp:
            if resp.status_code in (301, 302, 303, 307, 308):
                url = urljoin(url, resp.headers.get("location", ""))
                continue
            if resp.status_code >= 400:
                error = GoneError if resp.status_code in (404, 410) else SpokenError
                raise error(f"{parts.hostname} answered {resp.status_code}.")
            body = bytearray()
            try:
                for chunk in resp.iter_content(65536 if deadline is None else 4096):
                    body.extend(chunk)
                    if len(body) > limit:
                        raise SpokenError("The answer is too large.")
                    if deadline is not None and time.monotonic() > deadline:
                        raise SpokenError(f"{parts.hostname} took too long.")
            except requests.RequestException as exc:
                raise SpokenError(
                    f"The connection to {parts.hostname} was cut."
                ) from exc
            return bytes(body)
    raise SpokenError("Too many redirects.")


def _json(url: str, **kw: Any) -> Any:
    try:
        return json.loads(fetch(url, **kw))
    except ValueError as exc:
        raise SpokenError("The answer could not be read.") from exc


# ── Live radio ───────────────────────────────────────────────────────────────

RADIO_POOL = "all.api.radio-browser.info"


def _stream_key(url: str) -> str:
    p = urlparse(url.strip())
    return (
        f"{p.scheme.lower()}://{(p.netloc or '').lower()}{p.path.rstrip('/')}?{p.query}"
    )


def _split_tags(raw: Any) -> list[str]:
    out: list[str] = []
    for part in str(raw or "").split(","):
        tag = part.strip().lower()
        if tag and tag not in out:
            out.append(tag)
    return out[:8]


def _int(value: Any) -> int:
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return 0


def parse_stations(answer: Any, dedupe: bool = True) -> list[dict[str, Any]]:
    """Stations from a directory answer: entries without a name or an http
    stream are dropped; with `dedupe` only the first of a stream is kept."""
    if not isinstance(answer, list):
        raise SpokenError("The station directory sent something unexpected.")
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for entry in answer:
        if not isinstance(entry, dict):
            continue
        name = str(entry.get("name") or "").strip()
        url = str(entry.get("url_resolved") or entry.get("url") or "").strip()
        if not name or not url.startswith(("http://", "https://")):
            continue
        key = _stream_key(url)
        if dedupe and key in seen:
            continue
        seen.add(key)
        favicon = str(entry.get("favicon") or "").strip()
        out.append(
            {
                "uuid": str(entry.get("stationuuid") or ""),
                "name": name[:200],
                "url": url,
                "favicon": favicon if favicon.startswith("https://") else "",
                "homepage": str(entry.get("homepage") or ""),
                "tags": _split_tags(entry.get("tags")),
                "country": str(entry.get("country") or ""),
                "countrycode": str(entry.get("countrycode") or "").upper()[:2],
                "codec": str(entry.get("codec") or ""),
                "bitrate": _int(entry.get("bitrate")),
            }
        )
    return out


#: How long the directory's list of countries is kept.
COUNTRIES_TTL_S = 86400


def clean_country(code: Any) -> str:
    """`code` as an upper-case two-letter country code, or "" if it is not one."""
    text = str(code or "").strip().upper()
    return text if re.fullmatch(r"[A-Z]{2}", text) else ""


class RadioDirectory:
    """Client of the open station directory's pool of mirrors."""

    MAX_ATTEMPTS = 3

    def __init__(self, get_json: Any = None, rng: random.Random | None = None) -> None:
        self._get = get_json or (lambda url: _json(url, allow_private=False))
        self._rng = rng or random.Random()  # noqa: S311
        self._mirrors: list[str] | None = None
        self._mirror: str | None = None
        self._failed: set[str] = set()
        self._countries: tuple[float, list[dict]] | None = None

    def _discover(self) -> list[str]:
        try:
            answer = self._get(f"https://{RADIO_POOL}/json/servers")
        except SpokenError:
            return []
        parent = RADIO_POOL[RADIO_POOL.index(".") :]
        names: list[str] = []
        for entry in answer if isinstance(answer, list) else []:
            name = str((entry or {}).get("name") or "").strip().lower()
            if (
                name.endswith(parent)
                and len(name) > len(parent)
                and re.fullmatch(r"[a-z0-9.-]+", name)
                and name not in names
            ):
                names.append(name)
        return names

    def _pick(self, tried: set[str]) -> str | None:
        if self._mirror and self._mirror not in tried:
            return self._mirror
        if self._mirrors is None:
            found = self._discover()
            if found:
                self._mirrors = found
        mirrors = self._mirrors or []
        open_ = [m for m in mirrors if m not in tried and m not in self._failed]
        if not open_:
            self._failed -= {m for m in mirrors if m not in tried}
            open_ = [m for m in mirrors if m not in tried]
        if open_:
            return self._rng.choice(open_)
        return None if RADIO_POOL in tried else RADIO_POOL

    def get(self, path: str, params: dict[str, str] | None = None) -> Any:
        tried: set[str] = set()
        last: SpokenError | None = None
        for _ in range(self.MAX_ATTEMPTS):
            host = self._pick(tried)
            if host is None:
                break
            tried.add(host)
            query = f"?{urlencode(params)}" if params else ""
            try:
                answer = self._get(f"https://{host}{path}{query}")
            except SpokenError as exc:
                last = exc
                self._failed.add(host)
                if self._mirror == host:
                    self._mirror = None
                continue
            self._mirror = host
            return answer
        raise last or SpokenError("The station directory cannot be reached.")

    def search(
        self, name: str = "", tag: str = "", country: str = "", limit: int = 60
    ) -> list[dict]:
        params = {
            "hidebroken": "true",
            "order": "clickcount",
            "reverse": "true",
            "limit": str(max(1, min(200, limit))),
        }
        if name.strip():
            params["name"] = name.strip()[:100]
        if tag.strip():
            params["tag"] = tag.strip().lower()[:60]
        if clean_country(country):
            params["countrycode"] = clean_country(country)
        return parse_stations(self.get("/json/stations/search", params))

    def top(self, limit: int = 60, country: str = "") -> list[dict]:
        """The most played stations, of the world or of `country`."""
        n = max(1, min(200, limit))
        if clean_country(country):
            return self.search(country=country, limit=n)
        return parse_stations(
            self.get(f"/json/stations/topclick/{n}", {"hidebroken": "true"})
        )

    def countries(self) -> list[dict]:
        """The countries with stations, the most stations first; kept for a
        day, as they barely change."""
        cached = self._countries
        if cached and time.monotonic() - cached[0] < COUNTRIES_TTL_S:
            return cached[1]
        answer = self.get(
            "/json/countries",
            {"order": "stationcount", "reverse": "true", "hidebroken": "true"},
        )
        if not isinstance(answer, list):
            raise SpokenError("The station directory sent something unexpected.")
        out: list[dict[str, Any]] = []
        seen: set[str] = set()
        for entry in answer:
            if not isinstance(entry, dict):
                continue
            code = clean_country(str(entry.get("iso_3166_1") or ""))
            name = str(entry.get("name") or "").strip()[:100]
            if not code or not name or code in seen:
                continue
            seen.add(code)
            out.append(
                {
                    "code": code,
                    "name": name,
                    "stations": _int(entry.get("stationcount")),
                }
            )
        self._countries = (time.monotonic(), out)
        return out

    def click(self, uuid: str) -> None:
        """Tells the directory a listener started the station (its
        popularity count, once per start, as it asks)."""
        if re.fullmatch(r"[0-9a-fA-F-]{8,64}", uuid or ""):
            try:
                self.get(f"/json/url/{uuid}")
            except SpokenError:
                pass


_directory: RadioDirectory | None = None


def directory() -> RadioDirectory:
    global _directory
    if _directory is None:
        _directory = RadioDirectory()
    return _directory


def clean_station(raw: Any) -> dict[str, Any] | None:
    """A station the page asks to save, checked as the directory's are."""
    if not isinstance(raw, dict):
        return None
    tags = raw.get("tags")
    entry = {
        "stationuuid": raw.get("uuid"),
        "name": raw.get("name"),
        "url_resolved": raw.get("url"),
        "favicon": raw.get("favicon"),
        "homepage": raw.get("homepage"),
        "tags": ",".join(str(t) for t in tags) if isinstance(tags, list) else "",
        "country": raw.get("country"),
        "countrycode": raw.get("countrycode"),
        "codec": raw.get("codec"),
        "bitrate": raw.get("bitrate"),
    }
    stations = parse_stations([entry])
    return stations[0] if stations else None


# ── Podcasts ─────────────────────────────────────────────────────────────────

_ITUNES = "http://www.itunes.com/dtds/podcast-1.0.dtd"
_PODCAST = "https://podcastindex.org/namespace/1.0"
_ATOM = "http://www.w3.org/2005/Atom"
_CONTENT = "http://purl.org/rss/1.0/modules/content/"
_TAG = re.compile(r"<[^>]+>")


def podcast_id(feed_url: str) -> str:
    return hashlib.sha1(feed_url.strip().encode()).hexdigest()[:16]  # noqa: S324


def episode_key(show_id: str, guid: str) -> str:
    digest = hashlib.sha1(guid.encode()).hexdigest()[:16]  # noqa: S324
    return f"podcast:{show_id}:{digest}"


def parse_duration(text: Any) -> float:
    """``HH:MM:SS``, ``MM:SS`` or plain seconds → seconds (0 when unknown)."""
    value = str(text or "").strip()
    if not value:
        return 0.0
    try:
        parts = [float(p) for p in value.split(":")]
    except ValueError:
        return 0.0
    if len(parts) > 3 or any(not math.isfinite(p) or p < 0 for p in parts):
        return 0.0
    seconds = 0.0
    for p in parts:
        seconds = seconds * 60 + p
    return seconds


def _date_ms(text: Any) -> int:
    value = str(text or "").strip()
    if not value:
        return 0
    try:
        return int(parsedate_to_datetime(value).timestamp() * 1000)
    except (TypeError, ValueError, IndexError):
        pass
    from datetime import datetime

    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return 0
    return int(parsed.timestamp() * 1000)


def _plain(text: Any, limit: int = 600) -> str:
    return re.sub(r"\s+", " ", _TAG.sub(" ", str(text or ""))).strip()[:limit]


def _is_audio(url: str, kind: str) -> bool:
    kind = (kind or "").lower()
    if kind.startswith("audio/"):
        return True
    if kind and kind not in ("application/octet-stream", "video/mp4"):
        return False
    return Path(urlparse(url).path).suffix.lower() in AUDIO_SUFFIXES | {".mp4"}


def _text(node: Any, name: str) -> str:
    child = node.find(name)
    return "".join(child.itertext()).strip() if child is not None else ""


#: How many transcript files of an episode are kept.
MAX_TRANSCRIPTS = 5


def _transcripts(item: Any, feed_url: str) -> list[dict[str, str]]:
    """An episode's Podcasting 2.0 transcript files."""
    out: list[dict[str, str]] = []
    for node in item.findall(f"{{{_PODCAST}}}transcript"):
        href = (node.get("url") or "").strip()
        try:
            url = urljoin(feed_url, href) if href else ""
        except ValueError:
            continue
        if not url.startswith(("http://", "https://")):
            continue
        out.append(
            {
                "url": url,
                "type": (node.get("type") or "").strip().lower(),
                "language": (node.get("language") or "").strip(),
            }
        )
    return out[:MAX_TRANSCRIPTS]


def parse_feed(data: bytes, feed_url: str) -> dict[str, Any]:
    """An RSS 2.0 or Atom podcast feed: the show and its audio episodes,
    newest first. Items without an audio enclosure are left out; of items
    sharing a guid the first is kept."""
    try:
        root = fromstring(data)
    except Exception as exc:
        raise SpokenError("That address is not a podcast feed.") from exc
    show_id = podcast_id(feed_url)
    atom = root.tag == f"{{{_ATOM}}}feed"
    channel = root if atom else root.find("channel")
    if channel is None:
        raise SpokenError("That address is not a podcast feed.")
    a = f"{{{_ATOM}}}"
    if atom:
        title = _text(channel, f"{a}title")
        author = _text(channel, f"{a}author/{a}name")
        image = _text(channel, f"{a}logo") or _text(channel, f"{a}icon")
        description = _text(channel, f"{a}subtitle")
        items = channel.findall(f"{a}entry")
    else:
        title = _text(channel, "title")
        author = _text(channel, f"{{{_ITUNES}}}author") or _text(
            channel, "managingEditor"
        )
        cover = channel.find(f"{{{_ITUNES}}}image")
        image = (cover.get("href") if cover is not None else "") or _text(
            channel, "image/url"
        )
        description = _text(channel, "description") or _text(
            channel, f"{{{_ITUNES}}}summary"
        )
        items = channel.findall("item")

    episodes: list[dict[str, Any]] = []
    guids: set[str] = set()
    for item in items:
        if atom:
            enclosure = next(
                (x for x in item.findall(f"{a}link") if x.get("rel") == "enclosure"),
                None,
            )
            href = enclosure.get("href", "") if enclosure is not None else ""
            kind = enclosure.get("type", "") if enclosure is not None else ""
            guid_text = _text(item, f"{a}id")
            ep_title = _text(item, f"{a}title")
            published = _date_ms(
                _text(item, f"{a}published") or _text(item, f"{a}updated")
            )
            summary = _text(item, f"{a}summary") or _text(item, f"{a}content")
        else:
            enclosure = item.find("enclosure")
            href = enclosure.get("url", "") if enclosure is not None else ""
            kind = enclosure.get("type", "") if enclosure is not None else ""
            guid_text = _text(item, "guid")
            ep_title = _text(item, "title")
            published = _date_ms(_text(item, "pubDate"))
            summary = (
                _text(item, f"{{{_ITUNES}}}summary")
                or _text(item, "description")
                or _text(item, f"{{{_CONTENT}}}encoded")
            )
        url = urljoin(feed_url, href) if href else ""
        if not url.startswith(("http://", "https://")) or not _is_audio(url, kind):
            continue
        guid = guid_text or url
        if guid in guids:
            continue
        guids.add(guid)
        ep_image = item.find(f"{{{_ITUNES}}}image")
        chapters = item.find(f"{{{_PODCAST}}}chapters")
        chapters_url = chapters.get("url", "") if chapters is not None else ""
        episodes.append(
            {
                "key": episode_key(show_id, guid),
                "guid": guid,
                "title": ep_title or "Episode",
                "published_ms": published,
                "duration_s": parse_duration(_text(item, f"{{{_ITUNES}}}duration")),
                "url": url,
                "type": kind,
                "description": _plain(summary),
                "image": ep_image.get("href", "") if ep_image is not None else "",
                "chapters_url": urljoin(feed_url, chapters_url) if chapters_url else "",
                "transcripts": _transcripts(item, feed_url),
            }
        )
    episodes.sort(key=lambda e: e["published_ms"], reverse=True)
    return {
        "id": show_id,
        "feed_url": feed_url,
        "title": title or urlparse(feed_url).hostname or "Podcast",
        "author": author,
        "image": urljoin(feed_url, image) if image else "",
        "description": _plain(description),
        "language": (
            channel.get("{http://www.w3.org/XML/1998/namespace}lang", "")
            if atom
            else _text(channel, "language")
        ),
        "episodes": episodes[:MAX_EPISODES],
    }


def search_podcasts(
    term: str, limit: int = 25, get_json: Any = None
) -> list[dict[str, Any]]:
    """Shows matching `term`, from the iTunes podcast directory."""
    q = term.strip()[:100]
    if not q:
        return []
    url = "https://itunes.apple.com/search?" + urlencode(
        {"media": "podcast", "entity": "podcast", "term": q, "limit": str(limit)}
    )
    answer = (get_json or (lambda u: _json(u, allow_private=False)))(url)
    out = []
    for r in (answer or {}).get("results") or []:
        feed = str(r.get("feedUrl") or "")
        if not feed.startswith(("http://", "https://")):
            continue
        out.append(
            {
                "id": podcast_id(feed),
                "feed_url": feed,
                "title": str(r.get("collectionName") or r.get("trackName") or ""),
                "author": str(r.get("artistName") or ""),
                "image": str(r.get("artworkUrl600") or r.get("artworkUrl100") or ""),
                "genre": str(r.get("primaryGenreName") or ""),
            }
        )
    return out


def parse_podcast_chapters(answer: Any) -> list[dict[str, Any]]:
    """An episode's Podcasting 2.0 chapters (JSON) as [{start, title}]."""
    out = []
    for c in (answer or {}).get("chapters") or [] if isinstance(answer, dict) else []:
        if not isinstance(c, dict) or c.get("toc") is False:
            continue
        raw_start = c.get("startTime")
        if raw_start is None or isinstance(raw_start, bool):
            continue
        try:
            start = float(raw_start)
        except (TypeError, ValueError):
            continue
        if not math.isfinite(start):
            continue
        out.append({"start": max(0.0, start), "title": str(c.get("title") or "")})
    return sorted(out, key=lambda c: c["start"])


def new_episodes(
    state: dict[str, Any], now: int | None = None, limit: int = 12
) -> list[dict[str, Any]]:
    """The episodes of the followed shows from the last two weeks, not yet
    played through, newest first, each with its show."""
    since = (now or now_ms()) - NEW_EPISODE_DAYS * 86_400_000
    progress = state.get("progress") or {}
    out = []
    for show in (state.get("podcasts") or {}).values():
        for ep in show.get("episodes") or []:
            if ep.get("published_ms", 0) < since:
                continue
            if (progress.get(ep["key"]) or {}).get("played"):
                continue
            out.append(
                {
                    **ep,
                    "show_id": show["id"],
                    "show": show.get("title", ""),
                    "show_image": show.get("image", ""),
                }
            )
    out.sort(key=lambda e: e["published_ms"], reverse=True)
    return out[:limit]


# ── Audiobooks ───────────────────────────────────────────────────────────────


def book_id(path: str | Path) -> str:
    return hashlib.sha1(str(path).encode()).hexdigest()[:16]  # noqa: S324


def probe_chapters(path: Path) -> list[dict[str, Any]]:
    """The chapters inside one file (ffprobe), [] when it has none."""
    ffprobe = shutil.which("ffprobe")
    if not ffprobe:
        return []
    try:
        out = subprocess.run(
            [
                ffprobe,
                "-v",
                "error",
                "-print_format",
                "json",
                "-show_chapters",
                str(path),
            ],
            capture_output=True,
            timeout=30,
            check=False,
        ).stdout
        data = json.loads(out or b"{}")
    except (OSError, subprocess.SubprocessError, ValueError):
        return []
    chapters = []
    for i, c in enumerate(data.get("chapters") or []):
        try:
            start = float(c.get("start_time"))
            end = float(c.get("end_time"))
        except (TypeError, ValueError):
            continue
        title = str((c.get("tags") or {}).get("title") or f"Chapter {i + 1}")
        chapters.append({"title": title, "start": start, "end": end})
    return chapters


def _read_part(path: Path) -> dict[str, Any]:
    from .library_scan import read_track_row

    row = read_track_row(path)
    return {
        "path": str(path),
        "title": row.get("title") or path.stem,
        "author": row.get("album_artist") or row.get("artist") or "",
        "book": row.get("album") or "",
        "duration_s": float(row.get("duration_s") or 0),
        "track": int(row.get("track") or 0),
        "disc": int(row.get("disc") or 0),
    }


def _natural(name: str) -> list[Any]:
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", name)]


def scan_audiobooks(folders: list[str]) -> list[dict[str, Any]]:
    """The books in `folders`: a folder holding audio files is a book of
    parts in disc/track (else name) order; a file directly in a named
    folder is a book of its own. A one-part book's chapters are the file's
    own (an .m4b's); otherwise each part is a chapter."""
    books: list[dict[str, Any]] = []
    seen: set[str] = set()
    for root in folders:
        base = Path(root).expanduser()
        if not base.is_dir():
            continue
        groups: dict[Path, list[Path]] = {}
        for path in sorted(base.rglob("*")):
            if path.suffix.lower() not in AUDIO_SUFFIXES or not path.is_file():
                continue
            if any(p.startswith(".") for p in path.relative_to(base).parts):
                continue
            key = path if path.parent == base else path.parent
            groups.setdefault(key, []).append(path)
        for key, files in groups.items():
            if str(key) in seen:
                continue
            seen.add(str(key))
            parts = [_read_part(f) for f in files]
            parts.sort(
                key=lambda p: (p["disc"], p["track"], _natural(Path(p["path"]).name))
            )
            first = parts[0]
            single = len(parts) == 1
            chapters = probe_chapters(Path(first["path"])) if single else []
            if chapters:
                for c in chapters:
                    c.update(part=0, book_start=c["start"])
            else:
                start = 0.0
                for i, p in enumerate(parts):
                    chapters.append(
                        {
                            "title": p["title"],
                            "part": i,
                            "start": 0.0,
                            "book_start": start,
                        }
                    )
                    start += p["duration_s"]
            if single:
                title = first["book"] or first["title"]
            else:
                title = first["book"] or key.name
            books.append(
                {
                    "id": book_id(key),
                    "path": str(key),
                    "title": title,
                    "author": first["author"],
                    "cover_path": first["path"],
                    "duration_s": round(sum(p["duration_s"] for p in parts), 1),
                    "parts": [
                        {
                            "path": p["path"],
                            "title": p["title"],
                            "duration_s": p["duration_s"],
                        }
                        for p in parts
                    ],
                    "chapters": chapters,
                }
            )
    books.sort(key=lambda b: (b["author"].lower(), b["title"].lower()))
    return books
