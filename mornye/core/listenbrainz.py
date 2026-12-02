"""core/listenbrainz.py — telling ListenBrainz what the Player played.

Ported from the Mornye app (lib/services/listenbrainz/). ListenBrainz has no
client key and no browser approval: the user pastes the token from their
ListenBrainz settings page, which `validate-token` turns into a user name.
A listen counts by the same rule as a Last.fm scrobble
(scrobbler.should_scrobble); a song is shown as "playing now" while it plays.

Another server of the same API may be named (a self-hosted one). The token
goes only in the Authorization header, never in a URL, a log or an error,
and only to an https:// server or a plain http:// one on this computer or
the local network: it never crosses the internet unencrypted.

Listens that cannot be sent wait in ``listenbrainz-queue.json`` and are sent
again later; the token and the account sit in their own 0600 file.
"""

from __future__ import annotations

import ipaddress
import json
import logging
import threading
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from .atomic_io import write_json_atomic
from .paths import cache_path
from .scrobbler import lastfm_artist, should_scrobble

logger = logging.getLogger(__name__)

DEFAULT_SERVER = "https://api.listenbrainz.org"

#: Listens sent in one request at most (the API's limit is larger).
BATCH = 100
#: Waiting listens kept at most; the oldest go first.
QUEUE_LIMIT = 2000
#: When nothing could be sent, how long until the next try.
RETRY_SECONDS = 300.0


# ── Settings ────────────────────────────────────────────────────────────────


@dataclass
class ListenBrainzConfig:
    enabled: bool = False
    token: str = ""
    user: str = ""
    server: str = DEFAULT_SERVER


def _config_file():
    return cache_path("listenbrainz.json")


def _queue_file():
    return cache_path("listenbrainz-queue.json")


def load_config() -> ListenBrainzConfig:
    try:
        raw = json.loads(_config_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ListenBrainzConfig()
    if not isinstance(raw, dict):
        return ListenBrainzConfig()
    return ListenBrainzConfig(
        enabled=bool(raw.get("enabled")),
        token=str(raw.get("token") or ""),
        user=str(raw.get("user") or ""),
        server=normalize_server(str(raw.get("server") or "")) or DEFAULT_SERVER,
    )


def save_config(cfg: ListenBrainzConfig) -> None:
    write_json_atomic(_config_file(), asdict(cfg), private=True)


# ── Servers ─────────────────────────────────────────────────────────────────


def normalize_server(value: str) -> str | None:
    """The API root for `value`, or None when it is not an http(s) address.
    Empty is ListenBrainz itself; a pasted "/1" or trailing slash goes."""
    text = (value or "").strip()
    if not text:
        return DEFAULT_SERVER
    try:
        parts = urlsplit(text)
    except ValueError:
        return None
    if (
        parts.scheme not in ("http", "https")
        or not parts.hostname
        or parts.username
        or parts.password
        or parts.query
        or parts.fragment
    ):
        return None
    path = parts.path.rstrip("/")
    if path.endswith("/1"):
        path = path[:-2]
    return urlunsplit((parts.scheme, parts.netloc, path, "", ""))


def is_local_host(host: str) -> bool:
    """This computer or the local network: loopback, private IPv4,
    link-local, IPv6 unique local, ``localhost`` and ``.local`` names.
    Nothing is resolved: a public name stays public."""
    name = (host or "").lower().rstrip(".")
    if name == "localhost" or name.endswith(".local"):
        return True
    try:
        address = ipaddress.ip_address(name.split("%")[0])
    except ValueError:
        return False
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped:
        address = address.ipv4_mapped
    return bool(
        address.is_loopback
        or address.is_link_local
        or (address.is_private and not address.is_global)
    )


def server_is_secure(server: str) -> bool:
    """Whether the token may go to `server`: any https:// one, plain http://
    only on this computer or the local network."""
    parts = urlsplit(server or "")
    if parts.scheme == "https":
        return True
    return parts.scheme == "http" and is_local_host(parts.hostname or "")


class InsecureServer(Exception):
    """The token would cross the internet unencrypted: nothing was sent."""


def metadata(item: dict) -> dict:
    """ListenBrainz `track_metadata` for a listen; unknown fields left out."""
    from .. import __version__

    info: dict[str, Any] = {
        "media_player": "Mornye",
        "submission_client": "Mornye",
        "submission_client_version": __version__,
    }
    if item.get("duration"):
        info["duration_ms"] = int(item["duration"]) * 1000
    if item.get("isrc"):
        info["isrc"] = item["isrc"]
    out: dict[str, Any] = {
        "artist_name": item["artist"],
        "track_name": item["track"],
        "additional_info": info,
    }
    if item.get("album"):
        out["release_name"] = item["album"]
    return out


def _number(value: Any) -> float:
    try:
        number = float(value or 0)
    except (TypeError, ValueError):
        return 0.0
    return number if 0 < number < 10**10 else 0.0


# ── The service ─────────────────────────────────────────────────────────────


class ListenBrainz:
    """Submitting listens to ListenBrainz. One per process.

    `http(method, url, headers, body)` returns (status code, decoded JSON or
    None); it stands in for the network in tests."""

    def __init__(self, http: Callable[..., tuple[int, Any]] | None = None):
        self._http = http
        self._lock = threading.RLock()
        self._config = load_config()
        self._pending: list[dict] = self._load_queue()
        self._error = ""
        self._sending = False
        self._retry: threading.Timer | None = None
        self._now_playing_sent = ""

    # HTTP

    def _call(
        self, method: str, server: str, path: str, token: str, body: Any = None
    ) -> tuple[int, Any]:
        """One request; (status, answer). Status 0 when the server could not
        be reached. Raises InsecureServer before sending anything when the
        token would travel in the clear (checked on every call, so an
        address saved by an older version cannot either)."""
        if not server_is_secure(server):
            raise InsecureServer
        url = f"{server}/1/{path}"
        headers = {"Authorization": f"Token {token}"}
        if body is not None:
            headers["Content-Type"] = "application/json"
        try:
            if self._http is not None:
                return self._http(method, url, headers, body)
            import httpx

            resp = httpx.request(
                method,
                url,
                headers=headers,
                content=json.dumps(body) if body is not None else None,
                timeout=15.0,
            )
            try:
                answer = resp.json()
            except ValueError:
                answer = None
            return resp.status_code, answer
        except Exception as e:  # never the token: it is not in the message
            logger.debug("[listenbrainz] call failed: %s", type(e).__name__)
            return 0, None

    # What the API sees

    @property
    def connected(self) -> bool:
        with self._lock:
            cfg = self._config
            return bool(cfg.enabled and cfg.token and cfg.user)

    def status(self) -> dict:
        with self._lock:
            cfg = self._config
            if not cfg.enabled:
                text = "Off"
            elif cfg.token and cfg.user:
                text = f"Connected as {cfg.user}"
            elif self._error:
                text = self._error
            else:
                text = "Paste your user token"
            return {
                "enabled": cfg.enabled,
                "has_token": bool(cfg.token),
                "server": "" if cfg.server == DEFAULT_SERVER else cfg.server,
                "connected": self.connected,
                "user": cfg.user if cfg.token else "",
                "status_text": text,
                "pending": len(self._pending),
            }

    def configure(self, *, enabled=None, token=None, server=None) -> None:
        """Changes what is given; None leaves a setting as it is. A token
        (or another server) is checked with the server before it is kept;
        an empty token keeps the saved one."""
        with self._lock:
            cfg = self._config
            if enabled is not None:
                cfg.enabled = bool(enabled)
            self._error = ""
            new_server = cfg.server
            if server is not None:
                address = normalize_server(str(server))
                if address is None or not server_is_secure(address):
                    self._error = (
                        "That is not a server address"
                        if address is None
                        else "The server must use HTTPS"
                    )
                    save_config(cfg)
                    return
                new_server = address
            new_token = str(token or "").strip() or cfg.token
            changed = new_server != cfg.server or new_token != cfg.token
            save_config(cfg)
        if changed and new_token:
            self._sign_in(new_token, new_server)
        elif changed:
            with self._lock:
                cfg.server = new_server
                save_config(cfg)
        if self.connected:
            self.flush()

    def _sign_in(self, token: str, server: str) -> None:
        code, answer = self._call("GET", server, "validate-token", token)
        with self._lock:
            cfg = self._config
            name = answer.get("user_name") if isinstance(answer, dict) else None
            if code == 200 and answer.get("valid") is True and name:
                cfg.token, cfg.user, cfg.server = token, str(name), server
                self._error = ""
            elif code in (200, 400, 401, 403):
                self._error = "ListenBrainz did not accept that token"
            else:
                self._error = "Could not reach ListenBrainz"
            save_config(cfg)

    def disconnect(self) -> None:
        with self._lock:
            self._config.token = ""
            self._config.user = ""
            self._error = ""
            save_config(self._config)

    # Listening

    def now_playing(self, track: dict | None) -> None:
        """Shows the song as playing now while it plays."""
        if not isinstance(track, dict) or not track.get("playing"):
            return
        title = str(track.get("title") or "").strip()
        artist = lastfm_artist(track.get("artist"))
        if not title or not artist or not self.connected:
            return
        key = f"{title}|{artist}"
        with self._lock:
            if key == self._now_playing_sent:
                return
            self._now_playing_sent = key
            token, server = self._config.token, self._config.server
        item = {
            "artist": artist,
            "track": title,
            "album": str(track.get("album") or "").strip(),
            "duration": int(_number(track.get("duration"))),
        }
        body = {
            "listen_type": "playing_now",
            "payload": [{"track_metadata": metadata(item)}],
        }

        def send() -> None:
            try:
                self._call("POST", server, "submit-listens", token, body)
            except InsecureServer:
                pass

        threading.Thread(target=send, name="mornye-lb-now", daemon=True).start()

    def listened(self, entry: dict, *, at: float | None = None) -> bool:
        """A song stopped being the current one. Queues a listen when enough
        of it was heard; True if so."""
        if not isinstance(entry, dict):
            return False
        with self._lock:
            if not self._config.enabled:
                return False
            self._now_playing_sent = ""
        title = str(entry.get("title") or "").strip()
        artist = lastfm_artist(entry.get("artist"))
        if not title or not artist:
            return False
        heard = _number(entry.get("heard"))
        duration = _number(entry.get("duration"))
        if not should_scrobble(heard, duration):
            return False
        now = float(at if at is not None else time.time())
        started = _number(entry.get("started")) or (now - heard)
        item = {
            "artist": artist,
            "track": title,
            "album": str(entry.get("album") or "").strip(),
            "duration": int(duration) if duration else 0,
            "isrc": str(entry.get("isrc") or "").strip().upper(),
            "timestamp": int(min(started, now)),
        }
        with self._lock:
            self._pending.append(item)
            del self._pending[:-QUEUE_LIMIT]
            self._save_queue()
        self.flush()
        return True

    # Sending

    def flush(self, *, wait: bool = False) -> None:
        """Sends what waits, oldest first, in a thread; `wait` for tests."""
        with self._lock:
            if self._sending or not self._pending or not self.connected:
                return
            self._sending = True
            if self._retry is not None:
                self._retry.cancel()
                self._retry = None
        thread = threading.Thread(
            target=self._send_all, name="mornye-lb-send", daemon=True
        )
        thread.start()
        if wait:
            thread.join()

    def _send_all(self) -> None:
        more = blocked = False
        try:
            while True:
                with self._lock:
                    batch = self._pending[:BATCH]
                    token, server = self._config.token, self._config.server
                if not batch or not token:
                    break
                if self._send(batch, token, server) == "keep":
                    blocked = True
                    break
                with self._lock:  # sent, or refused for good
                    for item in batch:
                        if item in self._pending:
                            self._pending.remove(item)
                    self._save_queue()
            with self._lock:
                more = bool(self._pending)
        finally:
            with self._lock:
                self._sending = False
        if more and blocked and self.connected:
            with self._lock:
                self._retry = threading.Timer(RETRY_SECONDS, self.flush)
                self._retry.daemon = True
                self._retry.start()

    def _send(self, batch: list[dict], token: str, server: str) -> str:
        """'sent', 'drop' (refused for good) or 'keep' (try again later)."""
        body = {
            "listen_type": "single" if len(batch) == 1 else "import",
            "payload": [
                {"listened_at": item["timestamp"], "track_metadata": metadata(item)}
                for item in batch
            ],
        }
        try:
            code, _ = self._call("POST", server, "submit-listens", token, body)
        except InsecureServer:
            code = 401
        if code == 200:
            return "sent"
        if code == 401:
            # A token no longer valid (or one that would go in the clear) is
            # forgotten; the listens wait for the next sign-in.
            with self._lock:
                self._config.token = ""
                self._config.user = ""
                self._error = "Paste your ListenBrainz token again"
                save_config(self._config)
            return "keep"
        if code in (400, 413):
            logger.info("[listenbrainz] listens refused (HTTP %s)", code)
            return "drop"
        return "keep"

    # The waiting list

    @staticmethod
    def _load_queue() -> list[dict]:
        try:
            raw = json.loads(_queue_file().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []
        if not isinstance(raw, list):
            return []
        return [
            item
            for item in raw
            if isinstance(item, dict)
            and item.get("artist")
            and item.get("track")
            and item.get("timestamp")
        ][-QUEUE_LIMIT:]

    def _save_queue(self) -> None:
        try:
            if self._pending:
                write_json_atomic(_queue_file(), self._pending)
            else:
                _queue_file().unlink(missing_ok=True)
        except OSError:
            logger.debug("[listenbrainz] could not save the queue", exc_info=True)


_service: ListenBrainz | None = None
_service_lock = threading.Lock()


def service() -> ListenBrainz:
    global _service
    with _service_lock:
        if _service is None:
            _service = ListenBrainz()
        return _service
