"""core/scrobbler.py — telling Last.fm (and Libre.fm) what the Player played.

Libre.fm speaks the same Last.fm 2.0 API on its own server, with its own
accounts: the same class serves it (`Server`, `librefm_service`), with its
own settings and waiting list, as in the Mornye app. Libre.fm registers no
clients: it takes any 32-character key, which only names the client, and
the app's own is used.

Ported from the Mornye macOS app (Scrobbler.swift). A song is scrobbled
once half of it, or four minutes, has been heard, and never one under
thirty seconds: Last.fm's own rule. The page measures the time heard
(core/listening.py) and says so when a song stops being the current one;
`listened` decides from that. While a song plays Last.fm also shows it as
"Scrobbling now" (`now_playing`), which it does not keep.

Signing in: Last.fm has no device flow. A request token is approved on
last.fm in the browser while Mornye asks every few seconds, and is then
exchanged for a session key, which does not expire.

The API key and shared secret are those of the Mornye app (mornyeapp/Mornye):
one Last.fm application for every Mornye. A release build gets them from the
same repository secrets the app's builds read, LASTFM_API_KEY and
LASTFM_API_SECRET; packaging/write_lastfm_keys.py writes them into
``mornye/_lastfm_build.py``, never committed. Connect then opens the
approval page at once. A user may still paste their own
(last.fm/api/account/create), which then wins; a source checkout without the
generated module needs them, or ``MORNYE_LASTFM_API_KEY`` and
``MORNYE_LASTFM_SECRET`` in the environment (Docker). The user's own key and
secret and the session key are kept in their own 0600 file, never in
gui-settings.json.

Anything that fails to send waits in ``scrobble-queue.json`` and is tried
again: a flat network should not lose an evening of listening.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import threading
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass
from typing import Any
from urllib.parse import urlencode

from .atomic_io import write_json_atomic
from .paths import cache_path
from .text_match import tag_artists

logger = logging.getLogger(__name__)

API_URL = "https://ws.audioscrobbler.com/2.0/"
AUTH_URL = "https://www.last.fm/api/auth/"

#: Last.fm's rule: at least this long a song, and heard for half of it or
#: for four minutes, whichever comes first.
MIN_TRACK_SECONDS = 30
ALWAYS_AFTER_SECONDS = 240

#: Asking whether the browser page was approved: every few seconds, for
#: two minutes.
AUTH_POLL_SECONDS = 3.0
AUTH_POLL_TRIES = 40

#: When nothing could be sent, how long until the next try.
RETRY_SECONDS = 300.0

#: Waiting scrobbles kept at most; the oldest go first.
QUEUE_LIMIT = 2000

#: Last.fm error codes worth trying again later (service offline,
#: temporarily unavailable, rate limited). 9 is a session that is no longer
#: valid. Any other answer will not change.
TEMPORARY_ERRORS = {11, 16, 29}
INVALID_SESSION = 9


# ── Settings ────────────────────────────────────────────────────────────────


@dataclass
class LastFmConfig:
    enabled: bool = False
    api_key: str = ""
    secret: str = ""
    session: str = ""
    user: str = ""


@dataclass(frozen=True)
class Server:
    """A server speaking the Last.fm 2.0 API, with its browser approval
    page, its files, and where its client key comes from."""

    name: str
    api_url: str
    auth_url: str
    config_name: str
    queue_name: str
    credentials: Callable[[], tuple[str, str]]
    #: Whether users may paste a key of their own (Libre.fm needs none).
    own_key: bool = True


LASTFM = Server(
    name="Last.fm",
    api_url=API_URL,
    auth_url=AUTH_URL,
    config_name="lastfm.json",
    queue_name="scrobble-queue.json",
    credentials=lambda: built_in_credentials(),
)

#: The Mornye app's Libre.fm client (lib/services/lastfm/lastfm_api.dart):
#: Libre.fm checks neither, and neither grants access to an account.
LIBREFM_API_KEY = "mornyemusicplayerlibrefmclient01"
LIBREFM_SECRET = "mornye"

LIBREFM = Server(
    name="Libre.fm",
    api_url="https://libre.fm/2.0/",
    auth_url="https://libre.fm/api/auth/",
    config_name="librefm.json",
    queue_name="librefm-queue.json",
    credentials=lambda: (LIBREFM_API_KEY, LIBREFM_SECRET),
    own_key=False,
)


def _config_file(server: Server = LASTFM):
    return cache_path(server.config_name)


def _queue_file(server: Server = LASTFM):
    return cache_path(server.queue_name)


def load_config(server: Server = LASTFM) -> LastFmConfig:
    try:
        raw = json.loads(_config_file(server).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return LastFmConfig()
    if not isinstance(raw, dict):
        return LastFmConfig()
    return LastFmConfig(
        enabled=bool(raw.get("enabled")),
        api_key=str(raw.get("api_key") or ""),
        secret=str(raw.get("secret") or ""),
        session=str(raw.get("session") or ""),
        user=str(raw.get("user") or ""),
    )


def save_config(cfg: LastFmConfig, server: Server = LASTFM) -> None:
    write_json_atomic(_config_file(server), asdict(cfg), private=True)


def built_in_credentials() -> tuple[str, str]:
    """The Mornye app's (API key, shared secret): from the environment, else
    from the module a release build generates. ("", "") when neither is
    there, and the user's own are needed."""
    key = os.environ.get("MORNYE_LASTFM_API_KEY", "").strip()
    secret = os.environ.get("MORNYE_LASTFM_SECRET", "").strip()
    if key and secret:
        return key, secret
    try:
        from .. import _lastfm_build  # type: ignore[attr-defined]
    except ImportError:
        return "", ""
    key = str(getattr(_lastfm_build, "API_KEY", "") or "").strip()
    secret = str(getattr(_lastfm_build, "SECRET", "") or "").strip()
    return (key, secret) if key and secret else ("", "")


# ── The protocol ────────────────────────────────────────────────────────────


def sign(params: dict[str, str], secret: str) -> str:
    """Last.fm signs a call with an MD5 of its parameters in name order,
    each name followed by its value, then the shared secret. MD5 is the
    protocol's, not a choice."""
    text = "".join(
        f"{k}{params[k]}" for k in sorted(params) if k not in ("format", "callback")
    )
    return hashlib.md5(
        (text + secret).encode("utf-8"), usedforsecurity=False
    ).hexdigest()


def should_scrobble(heard_seconds: float, duration_seconds: float) -> bool:
    """Last.fm's rule, from the time actually heard (never a seek)."""
    if duration_seconds > 0:
        if duration_seconds < MIN_TRACK_SECONDS:
            return False
        return heard_seconds >= min(duration_seconds / 2, ALWAYS_AFTER_SECONDS)
    # Without a length, only what was certainly long enough.
    return heard_seconds >= ALWAYS_AFTER_SECONDS


def lastfm_artist(value: Any) -> str:
    """The artist as Last.fm knows it: the first of a multi-value tag.

    Last.fm takes "Drake;Lil Durk" as one unknown artist and finds no
    track; it credits the main artist alone (the featured ones are already
    in the title), so only the first one is sent.
    """
    return next(iter(tag_artists(value)), "")


def _number(value: Any) -> float:
    try:
        number = float(value or 0)
    except (TypeError, ValueError):
        return 0.0
    return number if 0 < number < 10**10 else 0.0


# ── The service ─────────────────────────────────────────────────────────────


class LastFm:
    """Scrobbling to Last.fm, or another server of its API. One per server
    per process."""

    def __init__(
        self, http: Callable[[dict], Any] | None = None, server: Server = LASTFM
    ):
        self._http = http
        self._server = server
        self._lock = threading.RLock()
        self._config = load_config(server)
        self._pending: list[dict] = self._load_queue()
        self._authorising = False
        self._auth_error = ""
        self._auth_token = ""
        self._sending = False
        self._retry: threading.Timer | None = None
        self._now_playing_sent = ""
        self._built_in = server.credentials()

    def _credentials(self) -> tuple[str, str]:
        """The (API key, secret) calls are made with: the user's own when
        both are set, else the Mornye app's. Called under the lock."""
        cfg = self._config
        if self._server.own_key and cfg.api_key and cfg.secret:
            return cfg.api_key, cfg.secret
        return self._built_in

    # HTTP

    def _post(self, params: dict[str, str]) -> dict | None:
        """One signed call; the decoded answer, or None when Last.fm could
        not be reached."""
        with self._lock:
            secret = self._credentials()[1]
        body = {k: v for k, v in params.items() if v != ""}
        body["api_sig"] = sign(body, secret)
        body["format"] = "json"
        try:
            if self._http is not None:
                answer = self._http(body)
            else:
                import httpx

                resp = httpx.post(
                    self._server.api_url,
                    content=urlencode(body),
                    headers={"Content-Type": "application/x-www-form-urlencoded"},
                    timeout=15.0,
                )
                answer = resp.json()
        except Exception as e:
            logger.debug("[%s] call failed: %s", self._server.name, e)
            return None
        return answer if isinstance(answer, dict) else None

    def _signed(self, params: dict[str, str]) -> dict | None:
        """A call made on behalf of the signed-in user."""
        with self._lock:
            cfg = self._config
            key, secret = self._credentials()
            if not (key and secret and cfg.session):
                return None
            params = {**params, "api_key": key, "sk": cfg.session}
        return self._post(params)

    # What the API sees

    @property
    def connected(self) -> bool:
        with self._lock:
            cfg = self._config
            key, secret = self._credentials()
            return bool(cfg.enabled and cfg.session and key and secret)

    def status(self) -> dict:
        with self._lock:
            cfg = self._config
            if not cfg.enabled:
                text = "Off"
            elif cfg.session:
                text = f"Connected as {cfg.user or self._server.name}"
            elif self._authorising:
                text = "Waiting for approval in your browser…"
            elif self._auth_error:
                text = self._auth_error
            elif not all(self._credentials()):
                text = "Needs an API key and shared secret"
            else:
                text = "Not connected"
            return {
                "enabled": cfg.enabled,
                "api_key": cfg.api_key,
                "has_secret": bool(cfg.secret),
                # The Mornye app's key is there: the user's is optional.
                "built_in": all(self._built_in),
                "can_connect": all(self._credentials()),
                "connected": self.connected,
                "user": cfg.user if cfg.session else "",
                "authorising": self._authorising,
                "status_text": text,
                "pending": len(self._pending),
            }

    def configure(self, *, enabled=None, api_key=None, secret=None) -> None:
        """Changes what is given; None leaves a setting as it is. A new API
        key or secret signs out: a session belongs to the key it was made
        with."""
        with self._lock:
            cfg = self._config
            if enabled is not None:
                cfg.enabled = bool(enabled)
            for name, value in (("api_key", api_key), ("secret", secret)):
                if value is None:
                    continue
                value = str(value).strip()
                if value != getattr(cfg, name):
                    setattr(cfg, name, value)
                    cfg.session = ""
                    cfg.user = ""
            self._auth_error = ""
            save_config(cfg, self._server)
        if self.connected:
            self.flush()

    def disconnect(self) -> None:
        with self._lock:
            self._config.session = ""
            self._config.user = ""
            self._auth_token = ""
            self._authorising = False
            save_config(self._config, self._server)

    # Signing in

    def begin_auth(self) -> str:
        """Asks Last.fm for a request token and returns the page where the
        user approves it; a thread then waits for the approval. Raises
        ValueError with a message for the user when it cannot start."""
        with self._lock:
            key, secret = self._credentials()
            if not (key and secret):
                raise ValueError("Needs an API key and shared secret")
        answer = self._post({"method": "auth.getToken", "api_key": key})
        token = str((answer or {}).get("token") or "")
        if not token:
            if answer is None:
                raise ValueError(f"Could not reach {self._server.name}")
            raise ValueError(
                str(
                    answer.get("message")
                    or f"{self._server.name} refused the API key or shared secret"
                )
            )
        with self._lock:
            self._auth_token = token
            self._authorising = True
            self._auth_error = ""
        threading.Thread(
            target=self._wait_for_approval,
            args=(key, token),
            name="mornye-lastfm-auth",
            daemon=True,
        ).start()
        query = urlencode({"api_key": key, "token": token})
        return f"{self._server.auth_url}?{query}"

    def _wait_for_approval(self, key: str, token: str) -> None:
        try:
            for _ in range(AUTH_POLL_TRIES):
                time.sleep(AUTH_POLL_SECONDS)
                with self._lock:
                    if self._auth_token != token:
                        return  # cancelled, or another attempt began
                answer = self._post(
                    {"method": "auth.getSession", "api_key": key, "token": token}
                )
                session = (answer or {}).get("session") or {}
                if isinstance(session, dict) and session.get("key"):
                    with self._lock:
                        if self._auth_token != token:
                            return
                        self._config.session = str(session["key"])
                        self._config.user = str(session.get("name") or "")
                        self._auth_token = ""
                        self._authorising = False
                        save_config(self._config, self._server)
                    self.flush()
                    return
            with self._lock:
                if self._auth_token == token:
                    self._auth_token = ""
                    self._auth_error = "The request was not approved in time"
        finally:
            with self._lock:
                if self._auth_token == "":
                    self._authorising = False

    # Listening

    def now_playing(self, track: dict | None) -> None:
        """Shows the song as "Scrobbling now" while it plays."""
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
        duration = int(_number(track.get("duration")))
        params = {
            "method": "track.updateNowPlaying",
            "artist": artist,
            "track": title,
            "album": str(track.get("album") or "").strip(),
            "duration": str(duration) if duration else "",
        }
        threading.Thread(
            target=self._signed, args=(params,), name="mornye-lastfm-now", daemon=True
        ).start()

    def listened(self, entry: dict, *, at: float | None = None) -> bool:
        """A song stopped being the current one (the page's final listening
        piece). Queues a scrobble when enough of it was heard; True if so."""
        if not isinstance(entry, dict):
            return False
        with self._lock:
            if not self._config.enabled:
                return False
            # The next play of the same song is "now playing" again.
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
            target=self._send_all, name="mornye-lastfm-send", daemon=True
        )
        thread.start()
        if wait:
            thread.join()

    def _send_all(self) -> None:
        more = blocked = False
        try:
            with self._lock:
                batch = list(self._pending)
            done: list[dict] = []
            for item in batch:
                if self._send_one(item) == "keep":
                    blocked = True
                    break
                done.append(item)  # sent, or refused for good
            with self._lock:
                for item in done:
                    if item in self._pending:
                        self._pending.remove(item)
                self._save_queue()
                more = bool(self._pending)
        finally:
            with self._lock:
                self._sending = False
        if more and not blocked:
            self.flush()  # scrobbled while this batch was going
        elif more and self.connected:
            with self._lock:
                self._retry = threading.Timer(RETRY_SECONDS, self.flush)
                self._retry.daemon = True
                self._retry.start()

    def _send_one(self, item: dict) -> str:
        """'sent', 'drop' (refused for good) or 'keep' (try again later)."""
        answer = self._signed(
            {
                "method": "track.scrobble",
                "artist": lastfm_artist(item["artist"]),
                "track": item["track"],
                "album": item.get("album") or "",
                "duration": str(item["duration"]) if item.get("duration") else "",
                "timestamp": str(item["timestamp"]),
            }
        )
        if answer is None:
            return "keep"
        code = answer.get("error")
        if code is None:
            return "sent"
        if code == INVALID_SESSION:
            with self._lock:
                self._config.session = ""
                self._config.user = ""
                self._auth_error = f"Connect {self._server.name} again"
                save_config(self._config, self._server)
            return "keep"
        if code in TEMPORARY_ERRORS:
            return "keep"
        logger.info(
            "[%s] scrobble refused (%s): %s",
            self._server.name,
            code,
            answer.get("message"),
        )
        return "drop"

    # The waiting list

    def _load_queue(self) -> list[dict]:
        try:
            raw = json.loads(_queue_file(self._server).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []
        if not isinstance(raw, list):
            return []
        return [
            item
            for item in raw
            if isinstance(item, dict) and item.get("artist") and item.get("track")
        ][-QUEUE_LIMIT:]

    def _save_queue(self) -> None:
        try:
            if self._pending:
                write_json_atomic(_queue_file(self._server), self._pending)
            else:
                _queue_file(self._server).unlink(missing_ok=True)
        except OSError:
            logger.debug(
                "[%s] could not save the queue", self._server.name, exc_info=True
            )


_services: dict[str, LastFm] = {}
_service_lock = threading.Lock()


def service(server: Server = LASTFM) -> LastFm:
    with _service_lock:
        if server.name not in _services:
            _services[server.name] = LastFm(server=server)
        return _services[server.name]


def librefm_service() -> LastFm:
    return service(LIBREFM)
