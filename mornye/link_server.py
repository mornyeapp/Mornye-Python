"""link_server.py — the Mornye Link server a phone pairs with.

The phone app's Link protocol (version 1), as the Rust desktop serves it
(`rust_backend/crates/link`):

- one TLS port on every interface — the persisted one, else the first free
  one of 47710..47729, else any — with the pinned certificate from
  core/link.py;
- ``GET /mornye/v1/info``, ``POST pair/start`` and ``pair/finish``,
  unauthenticated: pairing with the PIN (feature ``pair.pake``); ``POST
  pair``, how older versions pair, only tells them to update;
- ``POST pair/request``, ``pair/reveal`` and ``pair/wait``, unauthenticated
  too: pairing without a PIN, allowed with a click here after comparing a
  code, or at once for a new device on the local network when "trust this
  network" is on (feature ``pair.compare``);
- ``GET /mornye/v1/ws``, the push socket: ``hello`` → ``welcome``;
- ``/rest/*``, the OpenSubsonic API of webapi/subsonic.py, opened by the
  paired devices' keys instead of MORNYE_SUBSONIC_*;
- the desktop player's ops — ``state``, ``command``, ``handoff/*``,
  ``queue/add``, ``player/details``, ``resolve`` and ``PUT files/<id>.<ext>``
  — and ``player.state`` / ``command`` frames on the socket, answered by
  Mornye Connect (core/connect/link_bridge.py): the phone controls whatever
  plays on this account, hands its queue over, and shows up in "Play on";
- ``devices`` and ``transfer``, and ``target`` on the player ops: "Play on"
  from the phone (feature ``connect.devices``);
- a ``hello`` with ``"kind": "mornye"``: another computer running Mornye,
  paired as a client (core/connect/link_peers.py), listed as a computer;
- ``playlists`` and ``playlists/*``: the Player's playlists, read and edited
  from the phone, with a ``playlists.changed`` frame on every change
  (feature ``playlists``, core/connect/link_playlists.py);
- ``preferences/profile`` and ``preferences/app``: the profile and the app
  settings synced with the phone, while their switches on the Link page are
  on (core/connect/link_preferences.py);
- ``together/time``, ``together/start``, ``together/align`` and
  ``together/stop``: the computer follows or leads a phone's playback session
  (core/connect/link_together.py);
- any other ``/mornye/v1/<op>``: ``404 not_found``. ``features`` in ``info``
  and ``welcome`` lists what came after protocol 1 (FEATURES); downloads,
  downloads.jobs, open and library jobs are advertised when their handlers
  are ready.
- ``_mornye._tcp`` over mDNS (``zeroconf``) with TXT ``v``, ``id``, ``fp``
  and ``pf``, so the phone finds the computer on the same Wi-Fi; where
  multicast is blocked the phone adds it by its address.

One server per process (`get_link_server()`): the desktop window and every
--web account share it.
"""

from __future__ import annotations

import asyncio
import contextlib
import errno
import ipaddress
import logging
import platform as _platform
import socket
import sys
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .core import link, link_permissions
from .core.player_off import player_off

logger = logging.getLogger(__name__)

PORT_RANGE = range(47710, 47730)
SERVICE_TYPE = "_mornye._tcp.local."
#: How often the LAN addresses are checked, to announce new ones (mDNS).
NETWORK_CHECK_S = 10.0
MAX_BODY = 8 << 20
CLOSE_UNAUTHORIZED = 4401
CLOSE_REPLACED = 4409
#: What this server offers changed (``features``): the app reconnects at
#: once and reads them again from ``welcome``, the one place it reads them.
CLOSE_FEATURES_CHANGED = 1012


#: What this server answers beyond Link protocol 1, in ``info`` and
#: ``welcome``. docs/architecture/link-protocol.md describes each one.
FEATURES: tuple[str, ...] = (
    "connect.devices",
    "playlists",
    "pair.pake",
    "pair.compare",
    link_permissions.FEATURE,
)

#: How `mornye link ...` reaches the running server (tools/link_cli.py):
#: the port, the certificate's fingerprint and a token that changes on every
#: start, readable by this user only. Removed when the server stops.
CONTROL_FILE = "control.json"
#: The header that carries the token on ``/mornye/local/*``.
CONTROL_HEADER = "x-mornye-control"


def host_platform() -> str:
    if sys.platform == "darwin":
        return "macos"
    if sys.platform.startswith("win"):
        return "windows"
    return "linux"


def computer_name() -> str:
    """The name the phone lists: macOS's Computer Name (as AirDrop shows
    it), else the host name. A host name that is only an address (a Mac
    whose DHCP lease named it) says nothing, so it gives way to a generic
    one."""
    if sys.platform == "darwin":
        import subprocess

        with contextlib.suppress(OSError, subprocess.SubprocessError):
            done = subprocess.run(
                ["scutil", "--get", "ComputerName"],
                capture_output=True,
                text=True,
                timeout=2,
            )
            if done.returncode == 0 and done.stdout.strip():
                return done.stdout.strip()
    name = _platform.node() or socket.gethostname() or ""
    for suffix in (".local", ".lan", ".home"):
        if name.lower().endswith(suffix):
            name = name[: -len(suffix)]
    name = name.replace("-", " ").strip()
    if not name or all(c.isdigit() or c in ".:" for c in name):
        return f"Mornye on {host_platform().capitalize().replace('Macos', 'macOS')}"
    return name


def _app_version() -> str:
    try:
        from . import __version__

        return str(__version__)
    except Exception:
        return "unknown"


def _listen(family: int, address: str, port: int, dual_stack: bool) -> socket.socket:
    sock = socket.socket(family, socket.SOCK_STREAM)
    try:
        if dual_stack:
            sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
        # Windows lets SO_REUSEADDR take over a busy port; elsewhere it only
        # allows rebinding while old connections linger in TIME_WAIT.
        if sys.platform != "win32":
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind((address, port))
        sock.listen(128)
        sock.setblocking(False)
        return sock
    except BaseException:
        sock.close()
        raise


def _bind(port: int, only: str | None) -> socket.socket:
    if only:
        family = socket.AF_INET6 if ":" in only else socket.AF_INET
        return _listen(family, only, port, False)
    try:
        return _listen(socket.AF_INET6, "::", port, True)
    except OSError as exc:
        if exc.errno == errno.EADDRINUSE:
            raise
    # No IPv6 here: every IPv4 interface.
    return _listen(socket.AF_INET, "0.0.0.0", port, False)


def bind_listener(
    persisted: int, only: str | None = None, fixed: int = 0
) -> socket.socket:
    """The port policy: persisted, 47710..47729, then any free port; only
    ``fixed`` when one is set (MORNYE_LINK_PORT), since a container publishes
    that one and any other would be unreachable."""
    if fixed:
        candidates = [fixed]
    else:
        candidates = [*dict.fromkeys(p for p in (persisted, *PORT_RANGE) if p), 0]
    last: OSError | None = None
    for port in candidates:
        try:
            return _bind(port, only)
        except OSError as exc:
            last = exc
    raise OSError(f"Mornye Link could not listen: {last}")


def lan_addresses() -> list[str]:
    """IPv4 addresses a phone on the same network can reach."""
    found: list[str] = []
    with contextlib.suppress(OSError):
        # No packet is sent: connect() on UDP only picks the outgoing route.
        probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            probe.connect(("192.0.2.1", 9))
            found.append(probe.getsockname()[0])
        finally:
            probe.close()
    with contextlib.suppress(OSError):
        found.extend(socket.gethostbyname_ex(socket.gethostname())[2])
    return [
        ip
        for ip in dict.fromkeys(found)
        if not ip.startswith(("127.", "169.254.", "0."))
    ]


async def _close_quietly(ws: Any, code: int, reason: str) -> None:
    with contextlib.suppress(Exception):
        await ws.close(code=code, reason=reason)


class LinkServer:
    """The state the routes share, and the thread that serves them."""

    def __init__(
        self,
        directory: Path | None = None,
        roots: Callable[[], list[str]] | None = None,
        *,
        ttl_s: float = 300.0,
        pair_interval_s: float = 1.0,
        bind: str | None = None,
        advertise: bool = True,
        name: str | None = None,
        port: int = 0,
        public_url: str = "",
        trusted_proxy: tuple[str, ...] = (),
        plain_http: bool = False,
        public_tls: bool = False,
        accept_downloads: bool | None = None,
    ) -> None:
        self.dir = directory or link.link_dir()
        self.store = link.LinkStore(self.dir)
        self.pairing = link.PairingWindow(ttl_s, pair_interval_s)
        #: Devices asking to connect without a PIN (``POST pair/request``,
        #: ``pair/reveal``).
        self.pair_requests = link.PairRequests()
        self.roots: Callable[[], list[str]] = roots or (lambda: [])
        self.bind = bind
        self.advertise = advertise
        #: MORNYE_LINK_PORT: this port or none (see bind_listener).
        self.fixed_port = port
        #: MORNYE_LINK_NAME, which no name chosen in the window overrides.
        self.fixed_name = name or ""
        self.name = self.fixed_name or self.store.chosen_name or computer_name()
        self.public_url = public_url
        self.public_tls = bool(public_tls and public_url.startswith("https://"))
        self.trusted_proxy = tuple(
            ipaddress.ip_network(value, strict=False) for value in trusted_proxy
        )
        self.plain_http = bool(plain_http and self.trusted_proxy)
        #: MORNYE_LINK_DOWNLOADS: accept downloads from phones or not,
        #: whatever the page saved; None lets the page's switch decide.
        self.fixed_accept_downloads = accept_downloads
        self._pin_failures: dict[str, list[float]] = {}
        #: This device serving its library to phones on signed urls
        #: ("Serve this library to phones", core/connect/link_direct.py).
        from .core.connect.link_direct import DirectFileServer

        self.direct_server = DirectFileServer()
        self._pin_failures_lock = threading.Lock()
        self.platform = host_platform()
        self.app_version = _app_version()
        self.identity: link.Identity | None = None
        self.port = 0
        self.error = ""
        self.mdns_error = ""
        self.loop: asyncio.AbstractEventLoop | None = None
        # device id → (websocket, client info from `hello`)
        self.clients: dict[str, tuple[Any, dict[str, Any]]] = {}
        self._clients_lock = threading.Lock()
        self._permissions_lock = threading.Lock()
        self._life = threading.Lock()
        self._thread: threading.Thread | None = None
        self._server: Any = None
        self._zeroconf: Any = None
        #: Set when the server stops: the network watch (_watch_network) ends.
        self._network_watch: threading.Event | None = None
        self._started = threading.Event()
        self.control_token = ""
        #: The account whose Connect devices a phone sees: the desktop app's
        #: (None); webapp.py points it at an admin in multi-user mode.
        self.connect_owner: Callable[[], str | None] = lambda: None
        # "Turn off the player" of that account: no device may control it.
        self.store.withheld = lambda: (
            ("player",) if player_off(self.connect_owner() or "") else ()
        )
        from .core.connect.link_bridge import LinkConnect

        self.connect = LinkConnect(
            self._send_frame,
            self._connected_devices,
            received_dir=lambda: self.dir / "received",
            catalog=self._connect_catalog,
            owner=lambda: self.connect_owner(),
            loop=lambda: self.loop,
        )
        from .core.connect.link_preferences import PAGE_EVENT, LinkPreferences

        self.preferences = LinkPreferences(
            self.dir,
            self._send_frame,
            self._connected_devices,
            notify_pages=lambda group: self._emit_pages(PAGE_EVENT, {"group": group}),
        )
        self.connect.preferences = self.preferences
        self.connect.accept_downloads = self.accepts_downloads
        self.connect.allows = self._allows
        self._library_watcher: Any = None

    # -- Mornye Connect -------------------------------------------------------

    def _emit_pages(self, event: str, payload: dict[str, Any]) -> None:
        from .core.connect.hub import get_connect_hub

        try:
            get_connect_hub(self.connect_owner()).emit(event, payload)
        except Exception:
            logger.debug("Link: could not tell the pages", exc_info=True)

    def _connect_catalog(self) -> Any:
        from .core.connect.resolver import catalog

        try:
            return catalog(self.store.server_id)
        except Exception:
            logger.warning("Link: the library index is not ready", exc_info=True)
            return None

    def _connected_devices(self) -> list[str]:
        with self._clients_lock:
            return list(self.clients)

    def _send_frame(self, device_id: str, message: dict[str, Any]) -> None:
        """Writes a frame to a phone's socket, from any thread; nothing when
        the phone may not have it."""
        import json

        need = link_permissions.PUSHES.get(str(message.get("type")))
        if self.store.refusal(device_id, need):
            return
        with self._clients_lock:
            entry = self.clients.get(device_id)
        loop = self.loop
        if entry is None or loop is None or not loop.is_running():
            return

        async def send() -> None:
            with contextlib.suppress(Exception):
                await entry[0].send_text(json.dumps(message))

        asyncio.run_coroutine_threadsafe(send(), loop)

    # -- permissions (core/link_permissions.py) -----------------------------

    def _allows(self, device_id: str, permission: str) -> bool:
        return self.store.refusal(device_id, (permission,)) is None

    def tell(self, device_id: str, message: dict[str, Any]) -> None:
        """A ``permissions`` or ``refused`` frame, for an app that said in
        its ``hello`` that it knows them."""
        with self._clients_lock:
            entry = self.clients.get(device_id)
        if entry is not None and entry[1].get("knowsPermissions"):
            self._send_frame(device_id, message)

    def set_permissions(
        self, device_id: str, changes: dict[str, bool]
    ) -> dict[str, Any]:
        """Turns permissions of a paired device on or off, at once also for
        what it has under way."""
        # One at a time, so the last frame a phone gets is the last choice.
        with self._permissions_lock:
            before = self.store.permissions(device_id)["permissions"]
            if not self.store.set_permissions(device_id, changes):
                return self.status()
            now = self.store.permissions(device_id)["permissions"]
            self.tell(device_id, {"type": "permissions", "permissions": now})
        self.connect.permissions_changed(device_id, set(before) - set(now))
        return self.status()

    def player_off_changed(self) -> None:
        """The player of the account that owns Link was turned off or on:
        every device hears what it may do now, and what it lost ends."""
        lost = set(self.store.withheld())
        devices = [d.deviceId for d in self.store.devices()]
        with self._permissions_lock:
            for device_id in devices:
                now = self.store.permissions(device_id)["permissions"]
                self.tell(device_id, {"type": "permissions", "permissions": now})
        for device_id in devices:
            self.connect.permissions_changed(device_id, lost)

    # -- what the routes and the settings page read -----------------------

    @property
    def fingerprint(self) -> str:
        return self.identity.fingerprint if self.identity else ""

    def announce(self, body: dict[str, Any]) -> dict[str, Any]:
        body["platform"] = self.platform
        # None of the phone's LinkHostFeatures (downloads, open, library.jobs);
        # the player ops (Mornye Connect) need no flag. What came after them
        # does, so an app knows this computer answers it (see FEATURES).
        features = list(FEATURES)
        if self.connect.download_queue is not None:
            # "Accept downloads from phones" off: the app hides its download
            # actions; opening a link in the browser is still offered.
            if self.accepts_downloads():
                features.append("downloads")
            features.append("open")
            # Whole jobs with their progress, and pause/resume/cancel/retry
            # (core/connect/link_bridge.py, docs/architecture/link-protocol.md).
            # Only on a queue that has those controls.
            if self.accepts_downloads() and callable(
                getattr(self.connect.download_queue, "retry", None)
            ):
                features.append("downloads.jobs")
        if self.connect.library_jobs is not None:
            features.append("library.jobs")
        if self.connect.transfers is not None:
            # A phone's transfer waits through a drop and goes on.
            features.append("transfers.wait")
        body["features"] = features
        if self.public_tls:
            body["public"] = {"url": self.public_url, "tls": "public"}
        # Another computer sharing this library (the same NAS folder) says
        # the same: a phone paired with both scans it once.
        catalog = self._connect_catalog()
        library_id = getattr(catalog, "library_id", "") if catalog else ""
        if library_id:
            body["libraryId"] = library_id
        return body

    def info(self) -> dict[str, Any]:
        return self.announce(
            {
                "serverId": self.store.server_id,
                "name": self.name,
                "protocol": link.PROTOCOL,
                "appVersion": self.app_version,
                "fingerprint": self.fingerprint,
                "pairing": self.pairing.is_open(),
            }
        )

    def _reachable_addresses(self) -> list[str]:
        """Where a phone can reach the server: only the bound address when
        there is one (MORNYE_LINK_BIND), else every LAN address."""
        if self.bind and self.bind not in ("0.0.0.0", "::"):
            return [f"[{self.bind}]" if ":" in self.bind else self.bind]
        return lan_addresses()

    def running(self) -> bool:
        return bool(self._thread and self._thread.is_alive() and self.port)

    @staticmethod
    def _missing_volumes() -> list[str]:
        from .core import subsonic

        return subsonic.missing_volumes(
            song.path for song in subsonic.index().songs.values()
        )

    def status(self) -> dict[str, Any]:
        with self._clients_lock:
            connected = set(self.clients)
        fp = self.fingerprint
        running = self.running()
        return {
            "enabled": self.store.enabled,
            "running": running,
            "error": self.error,
            "missingVolumes": self._missing_volumes() if running else [],
            "name": self.name,
            "port": self.port,
            "addresses": (
                [f"{ip}:{self.port}" for ip in self._reachable_addresses()]
                if running
                else []
            ),
            "publicAddress": self.public_url,
            "fingerprint": fp,
            # As the phone shows it next to the PIN.
            "shortFingerprint": f"{fp[:4]} {fp[4:8]}" if fp else "",
            "discovery": bool(self._zeroconf),
            "discoveryError": self.mdns_error,
            "pairing": self.pairing.current() if running else None,
            "requests": self.pair_requests.pending() if running else [],
            "trustNetwork": self.store.trust_network,
            # On, but not applied: see network_trusted.
            "trustNetworkIgnored": self.store.trust_network
            and not self.network_trusted(),
            "acceptDownloads": self.accepts_downloads(),
            # Set by MORNYE_LINK_DOWNLOADS: the switch cannot change it.
            "acceptDownloadsFixed": self.fixed_accept_downloads is not None,
            # Only `--web` has the download queue phones queue into.
            "downloadsAvailable": self.connect.download_queue is not None,
            "sendFormat": self.store.send_format,
            "directSource": (
                direct.public() if (direct := self.store.direct_source) else None
            ),
            "directServe": self.direct_serve_status(),
            "pairingEnded": self.pairing.last_ended,
            # "Control the player" is off for every device while this is.
            "playerOff": "player" in self.store.withheld(),
            "devices": [
                {
                    **d.public(d.deviceId in connected),
                    **self.store.permissions(d.deviceId),
                }
                for d in self.store.devices()
            ],
        }

    # -- lifecycle ----------------------------------------------------------

    def start(self) -> dict[str, Any]:
        with self._life:
            if self.running():
                return self.status()
            self.error = ""
            try:
                self.identity = link.load_or_create_identity(self.dir)
                sock = bind_listener(self.store.port, self.bind, self.fixed_port)
            except Exception as exc:
                self.error = str(exc)
                logger.warning("[link] not started: %s", exc)
                return self.status()
            self.port = sock.getsockname()[1]
            self.store.set_server(self.port, self.name)
            self._started.clear()
            self._thread = threading.Thread(
                target=self._serve, args=(sock,), name="mornye-link", daemon=True
            )
            self._thread.start()
            self._started.wait(10)
            if not self.running():
                self.port = 0
                return self.status()
            self._write_control()
            self._start_library_watcher()
            logger.info(
                "[link] %s is listening on port %d (%s %s)%s",
                self.name,
                self.port,
                (
                    "plain HTTP behind trusted proxy"
                    if self.plain_http
                    else "TLS certificate"
                ),
                self.status()["shortFingerprint"],
                f"; public address {self.public_url}" if self.public_url else "",
            )
            if self.advertise:
                # mDNS probes the name for a couple of seconds first; the
                # settings page polls, so the switch need not wait for it.
                threading.Thread(
                    target=self._advertise, name="mornye-link-mdns", daemon=True
                ).start()
                self._network_watch = threading.Event()
                threading.Thread(
                    target=self._watch_network,
                    args=(self._network_watch,),
                    name="mornye-link-network",
                    daemon=True,
                ).start()
            return self.status()

    def set_name(self, name: str) -> bool:
        """Goes by ``name`` from now on: the name chosen for this computer in
        the desktop window. The window and the server had a name each (the
        chosen one, and the host name), and the phone listed the computer
        once under each. Kept across launches and advertised again at once;
        MORNYE_LINK_NAME still wins. Returns whether the name changed."""
        name = " ".join((name or "").split())[:80]
        if not name or self.fixed_name:
            return False
        with self._life:
            self.store.set_chosen_name(name)
            if name == self.name:
                return False
            self.name = name
            if self.running():
                self.store.set_server(self.port, self.name)
                if self._zeroconf:
                    self._unadvertise()
                    threading.Thread(
                        target=self._advertise, name="mornye-link-mdns", daemon=True
                    ).start()
        logger.info("[link] this computer is now called %s", name)
        return True

    def _serve(self, sock: socket.socket) -> None:
        import uvicorn

        from .webapi.link import build_link_app

        assert self.identity is not None
        from uvicorn.config import WS_PROTOCOLS

        # The sans-I/O backend (uvicorn >= 0.35) avoids websockets' legacy API.
        ws = "websockets-sansio" if "websockets-sansio" in WS_PROTOCOLS else "auto"
        config = uvicorn.Config(
            build_link_app(self),
            ws=ws,
            ssl_certfile=None if self.plain_http else str(self.identity.cert_path),
            ssl_keyfile=None if self.plain_http else str(self.identity.key_path),
            log_level="warning",
            access_log=False,
            # Protocol-level pings; a client silent past the timeout is dropped.
            ws_ping_interval=20.0,
            ws_ping_timeout=40.0,
            ws_max_size=MAX_BODY,
            timeout_keep_alive=30,
            lifespan="off",
        )
        server = uvicorn.Server(config)
        self._server = server
        loop = asyncio.new_event_loop()
        self.loop = loop
        asyncio.set_event_loop(loop)

        async def ready() -> None:
            # `serve()` sets `started` once the socket accepts connections.
            # uvicorn exposes it as a plain flag, with no event to await.
            while not server.started and not server.should_exit:  # noqa: ASYNC110
                await asyncio.sleep(0.02)
            self._started.set()

        async def run() -> None:
            watcher = asyncio.ensure_future(ready())
            try:
                # Signal handlers are only installed from the main thread,
                # so this leaves the app's own Ctrl+C handling alone.
                await server.serve(sockets=[sock])
            finally:
                watcher.cancel()

        try:
            loop.run_until_complete(run())
        except BaseException as exc:
            self.error = str(exc) or type(exc).__name__
            logger.exception("[link] server stopped")
        finally:
            self._started.set()
            with contextlib.suppress(OSError):
                sock.close()
            self.loop = None
            loop.close()

    def stop(self) -> None:
        with self._life:
            self.pairing.end()
            self.pair_requests.clear()
            if self._network_watch is not None:
                self._network_watch.set()
                self._network_watch = None
            self._unadvertise()
            if self._library_watcher is not None:
                self._library_watcher.close()
                self._library_watcher = None
            if self._server is not None:
                self._server.should_exit = True
            if self._thread is not None:
                self._thread.join(5)
            self._thread = None
            self._server = None
            self.port = 0
            self._remove_control()
            with self._clients_lock:
                self.clients.clear()

    def _start_library_watcher(self) -> None:
        if self._library_watcher is not None:
            return
        try:
            from .core.connect.library_watch import LinkLibraryWatcher

            watcher = LinkLibraryWatcher(self.roots, self._request_library_scan)
            watcher.start()
            self._library_watcher = watcher
        except Exception:
            logger.warning("[link] library file watching is unavailable", exc_info=True)

    def _request_library_scan(self) -> bool:
        from .core import subsonic

        return subsonic.start_scan(self.roots(), self._catalog_changed)

    def _catalog_changed(self) -> None:
        for device in self._connected_devices():
            self._send_frame(device, {"type": "catalog.changed"})

    def set_enabled(self, on: bool) -> dict[str, Any]:
        self.store.set_enabled(bool(on))
        if on:
            return self.start()
        self.stop()
        return self.status()

    def begin_pairing(self) -> dict[str, Any]:
        if not self.running():
            self.start()
        if self.running():
            window = self.pairing.begin()
            # A server with no screen shows it in its log (docker logs,
            # journalctl): the PIN alone pairs nothing without the network.
            minutes = max(1, round(self.pairing.ttl_s / 60))
            logger.info(
                "[link] Pairing open for %d min: PIN %s, certificate %s",
                minutes,
                window["pin"],
                self.status()["shortFingerprint"],
            )
        return self.status()

    def end_pairing(self) -> dict[str, Any]:
        self.pairing.end()
        return self.status()

    # -- connecting without a PIN -------------------------------------------

    def request_received(self, req: link.PairRequest) -> None:
        """A device asks to connect: every page of the account that owns the
        Connect devices is asked to allow it (``app_link_pair_request``), and
        the log says how to from a terminal."""
        from .core.connect.hub import get_connect_hub

        logger.info(
            "[link] %s (%s) at %s asks to connect. If it shows the code %s: "
            "mornye link allow %s",
            req.name,
            req.platform,
            req.address,
            req.code,
            req.id,
        )
        try:
            get_connect_hub(self.connect_owner()).emit(
                "app_link_pair_request", req.public()
            )
        except Exception:
            logger.debug("Link: could not show the request", exc_info=True)

    def answer_request(self, request_id: str, allow: bool) -> dict[str, Any]:
        """The status, with ``answered``: false when the request was over."""

        def store(req: link.PairRequest) -> link.Device:
            return self.pair_device(req.deviceId, req.name, req.platform)

        answered = self.pair_requests.answer(str(request_id or ""), bool(allow), store)
        if answered:
            logger.info("[link] request %s", "allowed" if allow else "denied")
        return {**self.status(), "answered": answered}

    def set_trust_network(self, on: bool) -> dict[str, Any]:
        self.store.set_trust_network(bool(on))
        if on and not self.network_trusted():
            logger.warning(
                "[link] Trust this network is ignored: a public address is set"
            )
        return self.status()

    def accepts_downloads(self) -> bool:
        """Whether paired phones may start downloads here: the
        MORNYE_LINK_DOWNLOADS value when set, else the saved switch."""
        if self.fixed_accept_downloads is not None:
            return self.fixed_accept_downloads
        return self.store.accept_downloads

    def set_accept_downloads(self, on: bool) -> dict[str, Any]:
        """ "Accept downloads from phones". Connected phones are told by
        reconnecting: the app reads ``features`` from ``welcome`` only."""
        before = self.accepts_downloads()
        self.store.set_accept_downloads(bool(on))
        if self.fixed_accept_downloads is not None and bool(on) != before:
            logger.warning(
                "[link] Accept downloads from phones is set by "
                "MORNYE_LINK_DOWNLOADS; the switch is saved but not applied"
            )
        if self.accepts_downloads() != before:
            logger.info(
                "[link] downloads from phones %s",
                "accepted" if self.accepts_downloads() else "refused",
            )
            if self.connect.download_queue is not None:
                for device_id in self._connected_devices():
                    self.disconnect(
                        device_id, CLOSE_FEATURES_CHANGED, "features changed"
                    )
        return self.status()

    def network_trusted(self) -> bool:
        """Whether a device on the local network pairs without a PIN.

        Never with a public address (MORNYE_LINK_PUBLIC_URL): what forwards
        the internet to this server (a NAT port forward, Docker's port
        proxy, Tailscale Funnel, a tunnel) often connects from a private
        address of its own, so a stranger would look local and pair at once.
        """
        return self.store.trust_network and not self.public_url

    def set_send_format(self, fmt: str) -> dict[str, Any]:
        from .core.connect.link_send_format import normalize

        self.store.set_send_format(normalize(fmt))
        return self.status()

    def set_direct_source(
        self, url: str, mount: str, secret: str = "", external_url: str = ""
    ) -> dict[str, Any]:
        """Let phones fetch songs under `mount` from `url`: a device with
        "Serve this library to phones" on, whose key is `secret`, and away
        from home from `external_url` (optional). An empty url turns it
        off; without a secret, the one saved is kept."""
        from .core.connect import link_direct

        if not str(url or "").strip():
            self.store.set_direct_source(None)
            return self.status()
        clean_url = link_direct.normalize_url(url)
        clean_mount = link_direct.normalize_mount(mount)
        if not clean_url:
            raise ValueError("The address must be an http(s) url")
        if not clean_mount:
            raise ValueError("The library folder must be an absolute path")
        clean_external = ""
        if str(external_url or "").strip():
            clean_external = link_direct.normalize_url(external_url)
            if not clean_external:
                raise ValueError("The address from outside must be an http(s) url")
        secret = str(secret or "").strip()
        if secret and len(secret) < 32:
            raise ValueError("The key must be at least 32 characters")
        saved = self.store.direct_source
        secret = secret or (saved.secret if saved else "")
        if not secret:
            raise ValueError("Paste the key shown on the device that serves it")
        self.store.set_direct_source(
            {
                "url": clean_url,
                "mount": clean_mount,
                "secret": secret,
                **({"externalUrl": clean_external} if clean_external else {}),
            }
        )
        return self.status()

    def check_direct_source(self) -> dict[str, Any]:
        """Whether a phone could fetch a song from the server set now."""
        from .core.connect import link_direct

        source = self.store.direct_source
        if source is None:
            return {"ok": False, "message": "No server is set"}
        return link_direct.check(source)

    # -- this device as a library server (core/connect/link_direct.py) ------

    def _served_folder(self) -> str:
        roots = self.roots()
        return roots[0] if roots else ""

    def direct_serve_status(self) -> dict[str, Any]:
        saved = self.store.direct_serve
        server = self.direct_server
        port = server.port or saved["port"] or 0
        running = server.running()
        return {
            "enabled": saved["enabled"],
            "running": running,
            "port": port,
            "folder": server.root or self._served_folder(),
            "error": server.error,
            "addresses": (
                [f"http://{ip}:{port}" for ip in self._reachable_addresses()]
                if running
                else []
            ),
        }

    def set_direct_serve(self, on: bool, port: int = 0) -> dict[str, Any]:
        """Serve (or stop serving) this device's library folder to phones,
        on `port` (the saved one, else DEFAULT_PORT, when 0)."""
        from .core.connect import link_direct

        saved = self.store.direct_serve
        try:
            port = int(port or 0)
        except (TypeError, ValueError):
            port = 0
        if port and not 1024 <= port < 65536:
            raise ValueError("Choose a port from 1024 to 65535")
        port = port or saved["port"] or link_direct.DEFAULT_PORT
        secret = saved["secret"] or link_direct.new_secret()
        self.store.set_direct_serve(bool(on), port, secret)
        self.apply_direct_serve()
        return self.status()

    def apply_direct_serve(self) -> None:
        """Start or stop the library server as the saved switch says."""
        saved = self.store.direct_serve
        if saved["enabled"] and saved["secret"]:
            self.direct_server.start(
                self._served_folder(), saved["secret"], saved["port"], self.bind or ""
            )
        else:
            self.direct_server.stop()

    def direct_serve_secret(self) -> str:
        """The key a computer sending to phones needs to use this server."""
        return self.store.direct_serve["secret"]

    def pair_device(self, device_id: str, name: str, platform: str) -> link.Device:
        """Pairs a device, maybe again: a socket opened with its old key ends.
        Not as unauthorized: a computer would drop the key it just got."""
        record = self.store.upsert(device_id, name, platform)
        self.disconnect(device_id, CLOSE_REPLACED, "paired again")
        return record

    def revoke(self, device_id: str) -> dict[str, Any]:
        if self.store.revoke(device_id):
            self.connect.forget_device(device_id)
            self.disconnect(device_id, CLOSE_UNAUTHORIZED, "revoked")
        return self.status()

    # -- `mornye link ...` from a terminal (tools/link_cli.py) ---------------

    def control_host(self) -> str:
        """Where a terminal on this machine reaches the server."""
        if self.bind and self.bind not in ("0.0.0.0", "::"):
            return self.bind
        return "127.0.0.1"

    def _write_control(self) -> None:
        import json
        import secrets

        self.control_token = secrets.token_urlsafe(32)
        body = {
            "host": self.control_host(),
            "port": self.port,
            "fingerprint": self.fingerprint,
            "token": self.control_token,
        }
        try:
            link.write_private(self.dir / CONTROL_FILE, json.dumps(body).encode())
        except OSError as exc:
            logger.warning("[link] `mornye link` will not reach this server: %s", exc)

    def _remove_control(self) -> None:
        self.control_token = ""
        with contextlib.suppress(OSError):
            (self.dir / CONTROL_FILE).unlink()

    def control_allowed(self, token: str | None, peer: str) -> bool:
        """A request from this machine with the token of this run."""
        import hmac
        import ipaddress

        # A local reverse proxy makes every forwarded request appear to come
        # from loopback. Keep the token control API off this public listener.
        if self.trusted_proxy or not self.control_token or not token:
            return False
        address = peer.removeprefix("::ffff:")
        try:
            local = ipaddress.ip_address(address).is_loopback
        except ValueError:
            local = False
        if not local and address != self.control_host():
            return False
        return hmac.compare_digest(token.encode(), self.control_token.encode())

    def proxy_trusts(self, address: str) -> bool:
        try:
            ip = ipaddress.ip_address(address.split("%", 1)[0])
            if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
                ip = ip.ipv4_mapped
            return any(ip in network for network in self.trusted_proxy)
        except ValueError:
            return False

    def pin_rate_limit(self, client: str) -> int | None:
        """Return Retry-After seconds once this client failed five PINs in 10m."""
        now = __import__("time").monotonic()
        with self._pin_failures_lock:
            recent = [at for at in self._pin_failures.get(client, []) if now - at < 600]
            self._pin_failures[client] = recent
            return max(1, int(600 - (now - recent[0]))) if len(recent) >= 5 else None

    def record_pin_failure(self, client: str) -> None:
        now = __import__("time").monotonic()
        with self._pin_failures_lock:
            self._pin_failures = {
                address: [at for at in attempts if now - at < 600]
                for address, attempts in self._pin_failures.items()
                if any(now - at < 600 for at in attempts)
            }
            self._pin_failures.setdefault(client, []).append(now)

    # -- WebSocket clients --------------------------------------------------

    def register_client(
        self, device_id: str, ws: Any, info: dict[str, Any], key: str
    ) -> Any:
        """Records the device's socket; returns the one it replaces. Raises
        LookupError when ``key`` opens nothing any more: checked under the
        lock ``disconnect`` takes, so unpairing meanwhile misses no socket."""
        with self._clients_lock:
            if self.store.by_key(key) is None:
                raise LookupError("The key is no longer valid")
            old = self.clients.get(device_id)
            self.clients[device_id] = (ws, info)
        return old[0] if old else None

    def unregister_client(self, device_id: str, ws: Any) -> None:
        with self._clients_lock:
            current = self.clients.get(device_id)
            if current and current[0] is ws:
                del self.clients[device_id]

    def disconnect(self, device_id: str, code: int, reason: str) -> None:
        with self._clients_lock:
            entry = self.clients.pop(device_id, None)
        loop = self.loop
        if entry and loop and loop.is_running():
            asyncio.run_coroutine_threadsafe(
                _close_quietly(entry[0], code, reason), loop
            )

    # -- mDNS ---------------------------------------------------------------

    def _advertise(self) -> None:
        try:
            from zeroconf import ServiceInfo, Zeroconf
        except ImportError:
            self.mdns_error = "zeroconf is not installed"
            return
        try:
            short = "".join(c for c in self.store.server_id if c.isalnum())[:8]
            info = ServiceInfo(
                SERVICE_TYPE,
                f"{self.name}.{SERVICE_TYPE}",
                addresses=[socket.inet_aton(ip) for ip in lan_addresses()],
                port=self.port,
                properties={
                    "v": "1",
                    "id": self.store.server_id,
                    "fp": self.fingerprint,
                    "pf": self.platform,
                },
                server=f"mornye-{short}.local.",
            )
            zc = Zeroconf()
            zc.register_service(info, allow_name_change=True)
            self._zeroconf = (zc, info)
            self.mdns_error = ""
            # Switched off while the name was being probed: take it back.
            if not self.running():
                self._unadvertise()
        except Exception as exc:
            self.mdns_error = f"mDNS advertising failed: {exc}"
            logger.warning("[link] %s", self.mdns_error)

    def _watch_network(self, stop: threading.Event) -> None:
        """Announces this computer again when its LAN addresses change (another
        Wi-Fi, a new lease): its serverId and certificate stay, so the phone
        and the paired computers find it at the new address. The mDNS socket
        is opened anew too, so the new network hears it."""
        while not stop.wait(NETWORK_CHECK_S):
            now = lan_addresses()
            with self._life:
                if stop.is_set() or not self.running():
                    return
                advertised = self._zeroconf
                if advertised:
                    before = sorted(advertised[1].parsed_addresses())
                    if not now or before == sorted(now):
                        continue
                elif not self.mdns_error or not now:
                    continue  # Still being announced, or nowhere to announce.
                logger.info("[link] the network changed: announcing %s", ", ".join(now))
                self._unadvertise()
            self._advertise()

    def _unadvertise(self) -> None:
        if not self._zeroconf:
            return
        zc, info = self._zeroconf
        self._zeroconf = None
        with contextlib.suppress(Exception):
            zc.unregister_service(info)
            zc.close()


_SERVER: LinkServer | None = None
_SERVER_LOCK = threading.Lock()


def close_link_transfers() -> None:
    """At exit: ends what the Link server, if there is one, still does."""
    with _SERVER_LOCK:
        server = _SERVER
    if server is not None:
        server.connect.close()


def get_link_server(roots: Callable[[], list[str]] | None = None) -> LinkServer:
    """The process's Link server; `roots` (the library folders) is taken
    from the first caller that gives one. MORNYE_LINK_NAME, _PORT, _BIND and
    _DOWNLOADS (core/link_env.py) apply to it."""
    global _SERVER
    with _SERVER_LOCK:
        if _SERVER is None:
            from .core.link_env import link_env

            env = link_env()
            _SERVER = LinkServer(
                roots=roots,
                bind=env.bind or None,
                name=env.name or None,
                port=env.port,
                public_url=env.public_url,
                trusted_proxy=env.trusted_proxy,
                plain_http=env.plain_http,
                public_tls=env.public_tls,
                accept_downloads=env.downloads,
            )
        elif roots is not None:
            _SERVER.roots = roots
        return _SERVER


__all__ = ["LinkServer", "bind_listener", "get_link_server", "lan_addresses"]
