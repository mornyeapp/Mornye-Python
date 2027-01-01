"""core/link.py — Mornye Link: pairing a phone with this computer.

The Mornye phone app pairs with a computer over the Link protocol (the Rust
desktop's `rust_backend/crates/link`, protocol 1). This module is the state
behind it; webapi/link.py is the HTTP side and link_server.py runs both.

- Identity: a self-signed ECDSA P-256 certificate for ``mornye.local``,
  created once under ``<data_dir>/link`` and reused. Phones pin its
  fingerprint, the lowercase hex SHA-256 of the DER certificate.
- Pairing: the computer shows a 6-digit PIN for five minutes. Both sides
  run a key exchange with it (``pair/start``, ``pair/finish``) that takes in
  the certificate each one sees, so someone relaying the connection fails
  and learns nothing to try PINs against (core/link_exchange.py). Five wrong
  confirmations close the window; one start a second per address.
- Without a PIN (``PairRequests``): the phone asks (``pair/request``,
  ``pair/reveal``), both screens show the same six digits and a person
  allows it on this computer. With "Trust this network" on
  (``trustNetwork`` in ``server.json``), a new device on the local network
  is paired at once.
- Devices: every paired phone owns one API key, in ``devices.json``. It
  opens the Subsonic API (as ``apiKey``, as the password of a salted token,
  or as a plain/``enc:`` password, with any username) and the ``/mornye/v1``
  endpoints (``Authorization: Bearer``).
- Permissions: what a device may do here (core/link_permissions.py), in
  ``permissions.json``: only the devices narrowed from everything.

Files are replaced atomically and are private to the user where the OS
allows it.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import secrets
import tempfile
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, TypeVar

from . import link_exchange, link_permissions

logger = logging.getLogger(__name__)

PROTOCOL = 1
CERT_FILE = "cert.pem"
KEY_FILE = "key.pem"
SERVER_FILE = "server.json"
DEVICES_FILE = "devices.json"
PERMISSIONS_FILE = "permissions.json"
SUBJECT_NAME = "mornye.local"
VALIDITY_DAYS = 20 * 365 + 5
MAX_ATTEMPTS = 5
#: Devices asking to connect without a PIN that can wait at once.
MAX_PENDING_REQUESTS = 5
MAX_DEVICE_ID = 200
#: Key exchanges open at once in a pairing window, one for each address.
MAX_SESSIONS = 8
#: How long after ``pair/start`` its ``pair/finish`` may come.
SESSION_TTL_S = 30.0
#: How long after ``pair/request`` its ``pair/reveal`` may come.
REVEAL_TTL_S = 30.0
#: Starts without a PIN in START_WINDOW_S, for each address and in total.
#: Every start draws a new code: unlimited ones would find two that match.
START_WINDOW_S = 600.0
MAX_STARTS_PER_ADDRESS = 10
MAX_STARTS = 20
#: On a trusted network, one address pairs at once this often at most, and
#: AUTOMATIC_MAX devices in AUTOMATIC_WINDOW_S; the others are asked about.
AUTOMATIC_INTERVAL_S = 60.0
AUTOMATIC_WINDOW_S = 600.0
AUTOMATIC_MAX = 5
# `lastSeenMs` is written to disk at most this often per device.
_TOUCH_INTERVAL_MS = 60_000

# Why a pairing window ended.
PAIRED = "paired"
EXPIRED = "expired"
ATTEMPTS = "attempts"
CANCELLED = "cancelled"

T = TypeVar("T")


def now_ms() -> int:
    return int(time.time() * 1000)


def link_dir() -> Path:
    from .paths import data_dir

    return data_dir() / "link"


# ---------------------------------------------------------------------------
# Files
# ---------------------------------------------------------------------------


def _private_dir(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(path, 0o700)
    except OSError:
        pass


def write_private(path: Path, data: bytes) -> None:
    """Atomic write, readable by the user only (where chmod means anything)."""
    _private_dir(path.parent)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _read_json(path: Path) -> Any:
    """The file's JSON, None when absent; an unreadable file is moved aside
    to ``<name>.bad`` and treated as absent."""
    try:
        return json.loads(path.read_text("utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        logger.warning("[link] %s is unreadable; starting it over", path.name)
        try:
            os.replace(path, path.with_name(path.name + ".bad"))
        except OSError:
            pass
        return None


def _write_json(path: Path, value: Any) -> None:
    write_private(path, json.dumps(value, indent=2).encode("utf-8"))


# ---------------------------------------------------------------------------
# Identity
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Identity:
    cert_path: Path
    key_path: Path
    fingerprint: str


def fingerprint_of(der: bytes) -> str:
    return hashlib.sha256(der).hexdigest()


def _load_identity(directory: Path) -> Identity | None:
    from cryptography import x509
    from cryptography.hazmat.primitives import serialization

    cert_path, key_path = directory / CERT_FILE, directory / KEY_FILE
    try:
        cert = x509.load_pem_x509_certificate(cert_path.read_bytes())
        key = serialization.load_pem_private_key(key_path.read_bytes(), password=None)
    except (OSError, ValueError, TypeError):
        return None
    # The pair must belong together, or TLS would fail on the first phone.
    pub = serialization.PublicFormat.SubjectPublicKeyInfo
    enc = serialization.Encoding.DER
    if cert.public_key().public_bytes(enc, pub) != key.public_key().public_bytes(
        enc, pub
    ):
        return None
    der = cert.public_bytes(serialization.Encoding.DER)
    return Identity(cert_path, key_path, fingerprint_of(der))


def load_or_create_identity(directory: Path) -> Identity:
    """The certificate in ``directory``, created when missing or unusable."""
    found = _load_identity(directory)
    if found:
        return found
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, SUBJECT_NAME)])
    now = datetime.now(UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        # A day of slack for phones whose clock runs behind.
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=VALIDITY_DAYS))
        .add_extension(
            x509.SubjectAlternativeName([x509.DNSName(SUBJECT_NAME)]), critical=False
        )
        .sign(key, hashes.SHA256())
    )
    # Key first: a certificate without its key is never left behind.
    write_private(
        directory / KEY_FILE,
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        ),
    )
    write_private(directory / CERT_FILE, cert.public_bytes(serialization.Encoding.PEM))
    loaded = _load_identity(directory)
    if not loaded:
        raise RuntimeError("The new Mornye Link certificate could not be loaded")
    return loaded


# ---------------------------------------------------------------------------
# Devices
# ---------------------------------------------------------------------------


@dataclass
class Device:
    deviceId: str
    name: str
    platform: str
    apiKey: str
    pairedMs: int
    lastSeenMs: int | None = None

    def public(self, connected: bool = False) -> dict[str, Any]:
        """As the settings page lists it: never the key."""
        return {
            "deviceId": self.deviceId,
            "name": self.name,
            "platform": self.platform,
            "pairedMs": self.pairedMs,
            "lastSeenMs": self.lastSeenMs,
            "connected": connected,
        }


class LinkStore:
    """``server.json`` (server ID, port, name, on/off), ``devices.json`` and
    ``permissions.json``."""

    def __init__(self, directory: Path) -> None:
        self.dir = directory
        _private_dir(directory)
        self._lock = threading.RLock()
        raw = _read_json(directory / SERVER_FILE)
        if isinstance(raw, dict) and str(raw.get("serverId") or ""):
            self._server: dict[str, Any] = {
                "serverId": str(raw["serverId"]),
                "port": int(raw.get("port") or 0),
                "name": str(raw.get("name") or ""),
                "enabled": bool(raw.get("enabled", False)),
                "trustNetwork": bool(raw.get("trustNetwork", False)),
                # On unless turned off: a server.json from before has none.
                "acceptDownloads": bool(raw.get("acceptDownloads", True)),
                "sendFormat": str(raw.get("sendFormat") or ""),
                "chosenName": str(raw.get("chosenName") or ""),
            }
            for key in ("directSource", "directServe"):
                if isinstance(raw.get(key), dict):
                    self._server[key] = raw[key]
        else:
            self._server = {
                "serverId": str(uuid.uuid4()),
                "port": 0,
                "name": "",
                "enabled": False,
                "trustNetwork": False,
            }
            self._save_server()
        self._devices: list[Device] = []
        raw = _read_json(directory / DEVICES_FILE)
        for item in raw.get("devices", []) if isinstance(raw, dict) else []:
            try:
                self._devices.append(
                    Device(
                        deviceId=str(item["deviceId"]),
                        name=str(item.get("name") or item["deviceId"]),
                        platform=str(item.get("platform") or "unknown"),
                        apiKey=str(item["apiKey"]),
                        pairedMs=int(item.get("pairedMs") or 0),
                        lastSeenMs=item.get("lastSeenMs"),
                    )
                )
            except (KeyError, TypeError, ValueError):
                continue
        self._saved_seen: dict[str, int] = {}
        #: What the narrowed devices were left; the others may do everything.
        self._narrowed = self._load_permissions()

    # -- server.json --------------------------------------------------------

    def _save_server(self) -> None:
        _write_json(self.dir / SERVER_FILE, self._server)

    @property
    def server_id(self) -> str:
        return self._server["serverId"]

    @property
    def port(self) -> int:
        return self._server["port"]

    @property
    def enabled(self) -> bool:
        return self._server["enabled"]

    def set_enabled(self, on: bool) -> None:
        with self._lock:
            if self._server["enabled"] != on:
                self._server["enabled"] = on
                self._save_server()

    @property
    def trust_network(self) -> bool:
        """Devices on the local network connect without a PIN or a click
        (``POST pair/request`` is answered at once). Off unless turned on."""
        return self._server.get("trustNetwork", False)

    def set_trust_network(self, on: bool) -> None:
        with self._lock:
            if self._server.get("trustNetwork", False) != on:
                self._server["trustNetwork"] = on
                self._save_server()

    @property
    def accept_downloads(self) -> bool:
        """Paired phones may queue downloads here (feature ``downloads``).
        On unless turned off, so an update changes nothing."""
        return bool(self._server.get("acceptDownloads", True))

    def set_accept_downloads(self, on: bool) -> None:
        with self._lock:
            if self.accept_downloads != on:
                self._server["acceptDownloads"] = on
                self._save_server()

    @property
    def send_format(self) -> str:
        """The format songs are sent in to phones and other computers
        (core/connect/link_send_format.py): "" sends them as stored."""
        return self._server.get("sendFormat", "")

    def set_send_format(self, fmt: str) -> None:
        with self._lock:
            if self._server.get("sendFormat", "") != fmt:
                self._server["sendFormat"] = fmt
                self._save_server()

    @property
    def direct_source(self):
        """Where a phone fetches songs straight from the library's server
        (core/connect/link_direct.py), or None when it is not set."""
        from .connect.link_direct import DirectSource

        return DirectSource.parse(self._server.get("directSource"))

    def set_direct_source(self, value: dict[str, str] | None) -> None:
        """Set (url, mount, secret) or, with None, turn it off."""
        with self._lock:
            if value is None:
                if self._server.pop("directSource", None) is not None:
                    self._save_server()
            elif self._server.get("directSource") != value:
                self._server["directSource"] = dict(value)
                self._save_server()

    @property
    def direct_serve(self) -> dict[str, Any]:
        """This device serving its library to phones (link_direct):
        ``enabled``, ``port`` and the ``secret`` urls are signed with."""
        raw = self._server.get("directServe")
        raw = raw if isinstance(raw, dict) else {}
        try:
            port = int(raw.get("port") or 0)
        except (TypeError, ValueError):
            port = 0
        return {
            "enabled": bool(raw.get("enabled", False)),
            "port": port if 0 < port < 65536 else 0,
            "secret": str(raw.get("secret") or ""),
        }

    def set_direct_serve(self, enabled: bool, port: int, secret: str) -> None:
        value = {"enabled": bool(enabled), "port": int(port), "secret": secret}
        with self._lock:
            if self._server.get("directServe") != value:
                self._server["directServe"] = value
                self._save_server()

    @property
    def chosen_name(self) -> str:
        """The name chosen for this computer in the desktop window (Settings
        › Mornye Connect), which the Link server goes by too; empty when
        none was chosen. ``name`` is the one last advertised."""
        return self._server.get("chosenName", "")

    def set_chosen_name(self, name: str) -> None:
        with self._lock:
            if self._server.get("chosenName", "") != name:
                self._server["chosenName"] = name
                self._save_server()

    def set_server(self, port: int, name: str) -> None:
        with self._lock:
            if (self._server["port"], self._server["name"]) != (port, name):
                self._server["port"], self._server["name"] = port, name
                self._save_server()

    # -- devices.json -------------------------------------------------------

    def _save_devices(self) -> None:
        _write_json(
            self.dir / DEVICES_FILE, {"devices": [asdict(d) for d in self._devices]}
        )

    def devices(self) -> list[Device]:
        with self._lock:
            return list(self._devices)

    def upsert(self, device_id: str, name: str, platform: str) -> Device:
        """Pairs (or re-pairs) a device; a re-pair gets a new key, so the
        old one stops working."""
        with self._lock:
            return self._upsert_locked(device_id, name, platform)

    def insert_new(self, device_id: str, name: str, platform: str) -> Device | None:
        """Pairs a device that is not paired yet; None when it is."""
        with self._lock:
            if self.contains(device_id):
                return None
            return self._upsert_locked(device_id, name, platform)

    def contains(self, device_id: str) -> bool:
        return any(d.deviceId == device_id for d in self._devices)

    def _upsert_locked(self, device_id: str, name: str, platform: str) -> Device:
        record = Device(
            deviceId=device_id,
            name=name,
            platform=platform,
            apiKey=secrets.token_urlsafe(32),
            pairedMs=now_ms(),
        )
        previous = self._devices
        self._devices = [*(d for d in previous if d.deviceId != device_id), record]
        try:
            self._save_devices()
        except OSError:
            self._devices = previous
            raise
        return record

    def revoke(self, device_id: str) -> bool:
        with self._lock:
            kept = [d for d in self._devices if d.deviceId != device_id]
            if len(kept) == len(self._devices):
                return False
            self._devices = kept
            self._save_devices()
            if self._narrowed.pop(device_id, None) is not None:
                try:
                    self._save_permissions(self._narrowed)
                except OSError:
                    # Left in the file it can only narrow the device again.
                    logger.warning("[link] permissions not saved", exc_info=True)
            return True

    # -- permissions.json ---------------------------------------------------

    def _load_permissions(self) -> dict[str, list[str]]:
        """What cannot be read narrows to nothing, never to everything: one
        entry, or every paired device when the whole file is damaged."""
        path = self.dir / PERMISSIONS_FILE
        nothing: dict[str, list[str]] = {d.deviceId: [] for d in self._devices}
        try:
            data = path.read_bytes()
        except FileNotFoundError:
            return {}
        except OSError:
            logger.warning("[link] %s cannot be read", path.name, exc_info=True)
            return nothing
        try:
            entries = json.loads(data)["devices"]
            return {
                device_id: (
                    names
                    if isinstance(names, list)
                    and all(isinstance(name, str) for name in names)
                    else []
                )
                for device_id, names in entries.items()
            }
        except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
            logger.warning(
                "[link] %s is damaged: paired devices may do nothing until "
                "their permissions are chosen again",
                path.name,
            )
        try:
            write_private(path.with_name(path.name + ".bad"), data)
            self._save_permissions(nothing)
        except OSError:
            # Still damaged next time, so still nothing.
            logger.warning("[link] permissions not saved", exc_info=True)
        return nothing

    def _save_permissions(self, narrowed: dict[str, list[str]]) -> None:
        _write_json(self.dir / PERMISSIONS_FILE, {"version": 1, "devices": narrowed})

    #: Permissions no device has for now, whatever was chosen for it; never
    #: saved. The server says which (link_server.py).
    withheld: Callable[[], tuple[str, ...]] = staticmethod(lambda: ())

    def permissions(self, device_id: str) -> dict[str, list[str]]:
        """``permissions``: those in force; ``chosen``: also those waiting
        for one they need."""
        with self._lock:
            chosen = self._narrowed.get(device_id, link_permissions.PERMISSIONS)
        withheld = self.withheld()
        return {
            "permissions": [
                p for p in link_permissions.effective(chosen) if p not in withheld
            ],
            "chosen": [p for p in link_permissions.PERMISSIONS if p in chosen],
        }

    def set_permissions(self, device_id: str, changes: dict[str, bool]) -> bool:
        """Turns the named permissions on or off; False for a device that is
        not paired. When it cannot be saved nothing changes."""
        with self._lock:
            if not self.contains(device_id):
                return False
            chosen = {
                **dict.fromkeys(self.permissions(device_id)["chosen"], True),
                **changes,
                # No switch: it must not keep a device narrowed.
                "relay": True,
            }
            names = [p for p in link_permissions.PERMISSIONS if chosen.get(p)]
            narrowed = {**self._narrowed, device_id: names}
            if len(names) == len(link_permissions.PERMISSIONS):
                del narrowed[device_id]
            self._save_permissions(narrowed)
            self._narrowed = narrowed
            return True

    def refusal(
        self,
        device_id: str,
        need: link_permissions.Need,
        *,
        own_queue: bool = False,
    ) -> str | None:
        """None when the device may do what ``need`` names now; else the
        permission its refusal names. ``own_queue``: the device's own play
        queue, which nothing withholds."""
        withheld = () if own_queue or not need else self.withheld()
        with self._lock:
            if not self.contains(device_id):
                return link_permissions.ALL
            if need and withheld:
                left = tuple(name for name in need if name not in withheld)
                if not left:
                    return need[0] if len(need) == 1 else link_permissions.ALL
                need = left
            return link_permissions.refusal(self._narrowed.get(device_id), need)

    def find(self, matches: Callable[[str], bool]) -> Device | None:
        """The device whose key ``matches``. Every key is tried, so the time
        taken says nothing about which one matched."""
        with self._lock:
            found = None
            for device in self._devices:
                if matches(device.apiKey) and found is None:
                    found = device
            return found

    def by_key(self, candidate: str) -> Device | None:
        if not candidate:
            return None
        return self.find(
            lambda key: hmac.compare_digest(key.encode(), candidate.encode())
        )

    def touch(self, device_id: str) -> None:
        """Records that the device was just seen; the file only once a
        minute, so a busy phone does not rewrite it on every request."""
        now = now_ms()
        with self._lock:
            for device in self._devices:
                if device.deviceId == device_id:
                    device.lastSeenMs = now
            if now - self._saved_seen.get(device_id, 0) >= _TOUCH_INTERVAL_MS:
                self._saved_seen[device_id] = now
                try:
                    self._save_devices()
                except OSError:
                    logger.debug("[link] lastSeen not saved", exc_info=True)


# ---------------------------------------------------------------------------
# Authentication
# ---------------------------------------------------------------------------


class LinkAuthError(Exception):
    """A Subsonic error code (10 missing, 40 wrong credentials, 44 bad key)."""

    def __init__(self, code: int, message: str) -> None:
        super().__init__(message)
        self.code = code


def authenticate_subsonic(store: LinkStore, params: dict[str, str]) -> Device:
    """The device behind a Subsonic request: its key as ``apiKey``, as the
    password of ``t`` + ``s``, or as ``p`` (plain or ``enc:`` hex). Any
    username is accepted."""
    key = params.get("apiKey", "")
    if key:
        found = store.by_key(key)
        if not found:
            raise LinkAuthError(44, "Invalid API key")
        return found
    token, salt = params.get("t", ""), params.get("s", "")
    if token and salt:
        token = token.lower()
        found = store.find(
            lambda k: hmac.compare_digest(
                hashlib.md5((k + salt).encode("utf-8")).hexdigest().encode(),
                token.encode(),
            )
        )
        if not found:
            raise LinkAuthError(40, "Wrong username or password")
        return found
    password = params.get("p", "")
    if password:
        if password.startswith("enc:"):
            try:
                password = bytes.fromhex(password[4:]).decode("utf-8")
            except ValueError:
                raise LinkAuthError(40, "Wrong username or password") from None
        found = store.by_key(password)
        if not found:
            raise LinkAuthError(40, "Wrong username or password")
        return found
    raise LinkAuthError(10, "Required parameter is missing")


def authenticate_bearer(store: LinkStore, header: str | None) -> Device | None:
    scheme, _, key = (header or "").strip().partition(" ")
    if scheme.lower() != "bearer":
        return None
    return store.by_key(key.strip())


# ---------------------------------------------------------------------------
# Pairing
# ---------------------------------------------------------------------------


def new_pin() -> str:
    return f"{secrets.randbelow(1_000_000):06d}"


class PairError(Exception):
    """A refused pairing request: ``invalid`` (400), ``pairing_closed`` /
    ``session_expired`` / ``bad_proof`` / ``bad_reveal`` (403), ``not_found``
    (404), ``rate_limited`` (429), ``internal`` (500)."""

    def __init__(self, code: str, message: str = "") -> None:
        super().__init__(message or code)
        self.code = code


@dataclass
class _Session:
    """A key exchange between its ``start`` and its ``finish``."""

    peer: str
    device_id: str
    expires_at: float
    confirmations: link_exchange.Confirmations


@dataclass
class _Window:
    pin: str
    expires_at: float
    attempts: int
    sessions: dict[str, _Session] = field(default_factory=dict)


class PairingWindow:
    def __init__(self, ttl_s: float = 300.0, interval_s: float = 1.0) -> None:
        self.ttl_s = ttl_s
        self.interval_s = interval_s
        self._lock = threading.Lock()
        self._window: _Window | None = None
        self._recent: dict[str, float] = {}
        # Why the last window ended, for the settings page.
        self.last_ended = ""

    def begin(self) -> dict[str, Any]:
        """Opens a new window with a fresh PIN, replacing any open one."""
        with self._lock:
            self._window = _Window(new_pin(), time.monotonic() + self.ttl_s, 0)
            self.last_ended = ""
            return {
                "pin": self._window.pin,
                "expiresMs": now_ms() + int(self.ttl_s * 1000),
            }

    def end(self) -> bool:
        with self._lock:
            was_open = self._window is not None
            self._window = None
            if was_open:
                self.last_ended = CANCELLED
            return was_open

    def _expire_locked(self) -> None:
        if self._window and time.monotonic() >= self._window.expires_at:
            self._window = None
            self.last_ended = EXPIRED

    def is_open(self) -> bool:
        with self._lock:
            self._expire_locked()
            return self._window is not None

    def current(self) -> dict[str, Any] | None:
        """The open window as the settings page shows it."""
        with self._lock:
            self._expire_locked()
            w = self._window
            if not w:
                return None
            left = w.expires_at - time.monotonic()
            return {"pin": w.pin, "expiresMs": now_ms() + int(left * 1000)}

    def start(
        self, peer: str, context: link_exchange.Context, message: object
    ) -> dict[str, str]:
        """Answers the message a phone starts an exchange with. It learns
        nothing about the PIN from the answer, and starting again drops the
        address's earlier exchange."""
        now = time.monotonic()
        with self._lock:
            self._recent = {
                p: at for p, at in self._recent.items() if now - at < self.interval_s
            }
            if peer in self._recent:
                raise PairError("rate_limited")
            if self.interval_s > 0:
                self._recent[peer] = now
            self._expire_locked()
            window = self._window
            if window is None:
                raise PairError("pairing_closed")
            window.sessions = {
                key: s
                for key, s in window.sessions.items()
                if now < s.expires_at and s.peer != peer
            }
            if len(window.sessions) >= MAX_SESSIONS:
                raise PairError("rate_limited")
            try:
                own, confirmations = link_exchange.answer(context, window.pin, message)
            except link_exchange.ExchangeError as exc:
                raise PairError("invalid", str(exc)) from exc
            session = secrets.token_hex(16)
            window.sessions[session] = _Session(
                peer, context.device_id, now + SESSION_TTL_S, confirmations
            )
            return {"session": session, "message": own}

    def finish(
        self, peer: str, session_id: str, confirm: object, store: Callable[[str], T]
    ) -> tuple[T, str]:
        """Checks the phone's confirmation for a session, which is gone
        afterwards. When it is right ``store`` gets the device id while the
        window is held, and the window closes only when it succeeds. Returns
        what it stored and this computer's own confirmation."""
        with self._lock:
            self._expire_locked()
            window = self._window
            if window is None:
                raise PairError("pairing_closed")
            session = window.sessions.pop(session_id, None)
            if (
                session is None
                or session.peer != peer
                or time.monotonic() >= session.expires_at
            ):
                raise PairError("session_expired")
            if not session.confirmations.is_phone(confirm):
                window.attempts += 1
                if window.attempts >= MAX_ATTEMPTS:
                    self._window = None
                    self.last_ended = ATTEMPTS
                raise PairError("bad_proof")
            try:
                value = store(session.device_id)
            except Exception as exc:
                raise PairError(
                    "internal", f"The device could not be saved: {exc}"
                ) from exc
            self._window = None
            self.last_ended = PAIRED
            return value, session.confirmations.computer


def is_local_address(address: str) -> bool:
    """A private, loopback or link-local address: the local network."""
    import ipaddress

    try:
        ip = ipaddress.ip_address(address.split("%", 1)[0])
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return ip.is_private or ip.is_loopback or ip.is_link_local


@dataclass
class PairRequest:
    """A device asking to connect without a PIN, waiting for a click."""

    id: str
    deviceId: str
    name: str
    platform: str
    address: str
    expires_at: float
    #: The six digits the device shows too.
    code: str = ""
    status: str = "pending"  # approved, denied, expired
    record: Device | None = None
    done: threading.Event = field(default_factory=threading.Event)

    def public(self) -> dict[str, Any]:
        """As the settings page shows it (never the key)."""
        return {
            "id": self.id,
            "deviceId": self.deviceId,
            "name": self.name,
            "platform": self.platform,
            "address": self.address,
            "code": self.code,
        }


@dataclass
class _Start:
    """A device that committed to its value and did not reveal it yet."""

    device_id: str
    address: str
    commitment: bytes
    value: bytes
    expires_at: float


class PairRequests:
    """Pairing without a PIN. A device commits to a random value
    (``start``), reveals it (``reveal``), and then a person who compared the
    code on both screens allows it or not (``open``, ``answer``). At most
    MAX_PENDING_REQUESTS wait at once, one per address; an unanswered one
    expires after ``ttl_s``."""

    def __init__(self, ttl_s: float = 120.0) -> None:
        self.ttl_s = ttl_s
        self._lock = threading.Lock()
        self._requests: dict[str, PairRequest] = {}
        self._starts: dict[str, _Start] = {}
        #: Addresses and times of the last starts, and of the devices paired
        #: without asking, oldest first.
        self._recent_starts: list[tuple[str, float]] = []
        self._automatic: list[tuple[str, float]] = []

    def start(
        self, device_id: str, commitment: bytes, address: str
    ) -> tuple[str, bytes]:
        """Takes a device's commitment; answers the request's id and this
        computer's own value. Nobody is asked yet. An address has one start
        open: a new one replaces it."""
        now = time.monotonic()
        with self._lock:
            self._recent_starts = [
                (a, at) for a, at in self._recent_starts if now - at < START_WINDOW_S
            ]
            own = sum(1 for a, _ in self._recent_starts if a == address)
            if own >= MAX_STARTS_PER_ADDRESS or len(self._recent_starts) >= MAX_STARTS:
                raise PairError("rate_limited")
            self._recent_starts.append((address, now))
            self._starts = {
                key: s
                for key, s in self._starts.items()
                if now < s.expires_at and s.address != address
            }
            # Hex: typed after `mornye link allow`, where a leading "-"
            # would read as an option.
            request_id = secrets.token_hex(12)
            value = link_exchange.new_value()
            self._starts[request_id] = _Start(
                device_id, address, commitment, value, now + REVEAL_TTL_S
            )
            return request_id, value

    def reveal(
        self,
        request_id: str,
        device_id: str,
        address: str,
        fingerprint: str,
        value: object,
    ) -> str:
        """Checks the value a device reveals against its commitment, once;
        returns the code to compare. ``fingerprint`` is this computer's own
        certificate, so a commitment made for another one fails."""
        with self._lock:
            start = self._starts.pop(request_id, None)
        if (
            start is None
            or start.device_id != device_id
            or start.address != address
            or time.monotonic() >= start.expires_at
        ):
            raise PairError("not_found")
        revealed = link_exchange.decode_block(value)
        if (
            revealed is None
            or link_exchange.commitment(device_id, fingerprint, revealed)
            != start.commitment
        ):
            raise PairError("bad_reveal")
        return link_exchange.compare_code(device_id, fingerprint, revealed, start.value)

    def take_automatic(self, address: str) -> bool:
        """Whether a new device on a trusted network may pair without asking
        now, and if so counts it. Not while the address has a request
        waiting, nor past the limits: then a person is asked."""
        now = time.monotonic()
        with self._lock:
            self._expire_locked()
            if any(
                r.status == "pending" and r.address == address
                for r in self._requests.values()
            ):
                return False
            self._automatic = [
                (a, at) for a, at in self._automatic if now - at < AUTOMATIC_WINDOW_S
            ]
            if len(self._automatic) >= AUTOMATIC_MAX or any(
                a == address and now - at < AUTOMATIC_INTERVAL_S
                for a, at in self._automatic
            ):
                return False
            self._automatic.append((address, now))
            return True

    def _expire_locked(self) -> None:
        now = time.monotonic()
        for request_id, req in list(self._requests.items()):
            if req.status == "pending" and now >= req.expires_at:
                req.status = "expired"
                req.done.set()
            # An answered request is kept a little, for the device's wait.
            if req.status != "pending" and now >= req.expires_at + 60:
                del self._requests[request_id]

    def open(
        self,
        device_id: str,
        name: str,
        platform: str,
        address: str,
        *,
        request_id: str = "",
        code: str = "",
    ) -> PairRequest:
        """Opens a request for a person to answer. It replaces the one the
        same device has from that address, whose code it no longer shows."""
        with self._lock:
            self._expire_locked()
            pending = [r for r in self._requests.values() if r.status == "pending"]
            for req in pending:
                if req.deviceId == device_id and req.address == address:
                    req.status = "expired"
                    req.done.set()
                    del self._requests[req.id]
            pending = [r for r in pending if r.status == "pending"]
            if any(r.address == address for r in pending):
                raise PairError("rate_limited")
            if len(pending) >= MAX_PENDING_REQUESTS:
                raise PairError("rate_limited")
            req = PairRequest(
                id=request_id or secrets.token_hex(12),
                deviceId=device_id,
                name=name,
                platform=platform,
                address=address,
                expires_at=time.monotonic() + self.ttl_s,
                code=code,
            )
            self._requests[req.id] = req
            return req

    def pending(self) -> list[dict[str, Any]]:
        with self._lock:
            self._expire_locked()
            return [
                r.public() for r in self._requests.values() if r.status == "pending"
            ]

    def answer(
        self, request_id: str, allow: bool, store: Callable[[PairRequest], Device]
    ) -> bool:
        """Allows (``store`` pairs the device) or denies a waiting request."""
        with self._lock:
            self._expire_locked()
            req = self._requests.get(request_id)
            if req is None or req.status != "pending":
                return False
            if allow:
                req.record = store(req)
                req.status = "approved"
            else:
                req.status = "denied"
            req.done.set()
            return True

    def wait(self, request_id: str, device_id: str, timeout: float) -> PairRequest:
        """The request once answered, or as it is after ``timeout``."""
        with self._lock:
            self._expire_locked()
            req = self._requests.get(request_id)
            if req is None or req.deviceId != device_id:
                raise PairError("not_found")
            deadline = min(req.expires_at, time.monotonic() + max(0.0, timeout))
        while True:
            remaining = deadline - time.monotonic()
            if remaining > 0:
                req.done.wait(remaining)
            with self._lock:
                self._expire_locked()
                if req.status != "pending" or time.monotonic() >= deadline:
                    return req

    def clear(self) -> None:
        with self._lock:
            self._starts.clear()
            for req in self._requests.values():
                if req.status == "pending":
                    req.status = "expired"
                    req.done.set()
            self._requests.clear()


__all__ = [
    "ATTEMPTS",
    "CANCELLED",
    "EXPIRED",
    "MAX_DEVICE_ID",
    "PAIRED",
    "PROTOCOL",
    "Device",
    "Identity",
    "LinkAuthError",
    "LinkStore",
    "PairError",
    "PairRequest",
    "PairRequests",
    "PairingWindow",
    "authenticate_bearer",
    "authenticate_subsonic",
    "fingerprint_of",
    "is_local_address",
    "link_dir",
    "load_or_create_identity",
]
