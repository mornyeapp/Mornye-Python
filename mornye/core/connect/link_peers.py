"""core/connect/link_peers.py — other computers running Mornye, over Link.

This computer pairs with another one the way the phone app does (its PIN in
Settings → Mornye Link there), then stays connected to it as a Link client:

- the other computer is a Connect device here (``mornye:<serverId>``, kind
  ``mornye``): "Play on" hands it the queue (``handoff/play``, after sending
  the songs it lacks), and every command reaches it (``command``);
- this computer is a device there in turn (it said ``kind: mornye`` in its
  ``hello``), so the other one can hand playback back: those arrive as
  ``command`` frames and play here.

The other computer's certificate is pinned at pairing: its PEM is the only
trust anchor of every later connection, so the key is never sent to anyone
else. ``computers.json`` (next to ``devices.json``, private) keeps the
paired computers and their keys.
"""

from __future__ import annotations

import base64
import concurrent.futures
import contextlib
import hashlib
import json
import logging
import socket
import ssl
import threading
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Any

from .. import link, link_exchange
from . import link_send_format
from .model import CommandError, PlayerState, TrackRef, now_ms, state_changed

logger = logging.getLogger(__name__)

PEERS_FILE = "computers.json"
PEER_PREFIX = "mornye:"
SERVICE_TYPE = "_mornye._tcp.local."
#: Songs sent along with a hand-off: the one playing and the next ones.
UPLOAD_AHEAD = 10
#: A state report waits this long for more changes; while something plays
#: it is sent again this often (as the phone app does).
REPORT_DEBOUNCE_S = 0.25
REPORT_HEARTBEAT_S = 15.0
RETRY_MIN_S = 3.0
RETRY_MAX_S = 60.0
#: A paired computer that cannot be reached is looked for on the network
#: (mDNS, by its serverId) at most this often: it may have a new address.
REDISCOVER_S = 30.0
#: How long one such look lasts, at most.
REDISCOVER_TIMEOUT_S = 3.0
#: Kinds that play on this computer (not a phone, not another computer).
LOCAL_KINDS = ("window", "browser", "server", "cast")


def peer_device_id(server_id: str) -> str:
    return PEER_PREFIX + server_id


class PeerError(Exception):
    """Pairing or reaching another computer failed; the message says why."""


class _Unauthorized(Exception):
    """The other computer no longer knows this one's key (unpaired there)."""


@dataclass
class Peer:
    serverId: str
    name: str
    host: str
    port: int
    fingerprint: str
    apiKey: str
    cert: str
    platform: str = ""
    pairedMs: int = 0

    def public(self, state: str) -> dict[str, Any]:
        return {
            "serverId": self.serverId,
            "name": self.name,
            "address": f"{self.host}:{self.port}",
            "platform": self.platform,
            "pairedMs": self.pairedMs,
            "shortFingerprint": f"{self.fingerprint[:4]} {self.fingerprint[4:8]}",
            "state": state,
        }


# ── TLS ──────────────────────────────────────────────────────────────────


def _fetch_certificate(host: str, port: int) -> tuple[str, str]:
    """(PEM, fingerprint) of the certificate ``host:port`` presents."""
    try:
        pem = ssl.get_server_certificate((host, port), timeout=10)
    except (OSError, ssl.SSLError) as exc:
        raise PeerError(f"Could not reach {host}:{port}") from exc
    der = ssl.PEM_cert_to_DER_cert(pem)
    return pem, hashlib.sha256(der).hexdigest()


def pinned_context(pem: str) -> ssl.SSLContext:
    """TLS that trusts this one certificate and nothing else."""
    ctx = ssl.create_default_context(cadata=pem)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.check_hostname = False
    return ctx


def _url_host(host: str) -> str:
    return f"[{host}]" if ":" in host and not host.startswith("[") else host


def _answers(host: str, port: int, pem: str, timeout_s: float = 3.0) -> bool:
    """Whether ``host:port`` answers with the pinned certificate ``pem``."""
    try:
        with (
            socket.create_connection((host, port), timeout=timeout_s) as raw,
            pinned_context(pem).wrap_socket(raw),
        ):
            return True
    except (OSError, ValueError):
        return False


# ── discovery and pairing ────────────────────────────────────────────────


def _browse(
    timeout_s: float, exclude: str = "", want: str = ""
) -> dict[str, dict[str, Any]]:
    """The computers announcing Mornye Link on this network (mDNS), by
    serverId; with ``want``, done as soon as that one is found."""
    try:
        from zeroconf import ServiceBrowser, ServiceStateChange, Zeroconf
    except ImportError:
        return {}
    found: dict[str, dict[str, Any]] = {}
    done = threading.Event()
    zc = Zeroconf()

    def on_change(zeroconf, service_type, name, state_change) -> None:
        if state_change is not ServiceStateChange.Added:
            return
        info = zeroconf.get_service_info(service_type, name, timeout=1500)
        if info is None:
            return
        props = {
            (k.decode() if isinstance(k, bytes) else str(k)): (
                v.decode() if isinstance(v, bytes) else str(v or "")
            )
            for k, v in (info.properties or {}).items()
        }
        server_id = props.get("id", "")
        addresses = info.parsed_addresses()
        if not server_id or server_id == exclude or not addresses:
            return
        found[server_id] = {
            "serverId": server_id,
            "name": name.removesuffix("." + service_type),
            "host": addresses[0],
            "addresses": addresses,
            "port": int(info.port or 0),
            "fingerprint": props.get("fp", ""),
            "platform": props.get("pf", ""),
        }
        if want and server_id == want:
            done.set()

    try:
        ServiceBrowser(zc, SERVICE_TYPE, handlers=[on_change])
        done.wait(timeout_s)
    finally:
        zc.close()
    return found


def discover(timeout_s: float = 2.5, exclude: str = "") -> list[dict[str, Any]]:
    """The computers announcing Mornye Link on this network (mDNS)."""
    found = _browse(timeout_s, exclude=exclude)
    return sorted(found.values(), key=lambda p: p["name"].casefold())


def find_peer(
    server_id: str, fingerprint: str, timeout_s: float = REDISCOVER_TIMEOUT_S
) -> list[tuple[str, int]]:
    """Where the paired computer ``server_id`` announces itself now: each
    address it gives, with its port. Only when it shows the certificate it
    had at pairing (``fp``): another one under its id is ignored."""
    entry = _browse(timeout_s, want=server_id).get(server_id)
    if entry is None or not fingerprint:
        return []
    if str(entry.get("fingerprint") or "").lower() != fingerprint.lower():
        logger.info("[link] %s is announced with another certificate", server_id)
        return []
    port = int(entry.get("port") or 0)
    if not port:
        return []
    return [(str(host), port) for host in entry.get("addresses") or []]


def _read_info(http: Any, base: str, device_id: str, fingerprint: str) -> dict:
    """That computer's ``info``, once it proved to be the one it claims."""
    info = _body(http.get(f"{base}/info"))
    if info.get("serverId") == device_id:
        raise PeerError("That is this computer.")
    if info.get("fingerprint") != fingerprint or not info.get("serverId"):
        raise PeerError("That computer presented another certificate.")
    return info


def _body(answer: Any) -> dict[str, Any]:
    try:
        body = answer.json()
    except ValueError:
        return {}
    return body if isinstance(body, dict) else {}


def _checked(answer: Any) -> dict[str, Any]:
    """The body of a pairing request that went well."""
    body = _body(answer)
    if answer.status_code in (200, 202):
        return body
    code = str(body.get("error") or "")
    raise PeerError(
        {
            "pairing_closed": "Show a PIN on the other computer first.",
            "bad_proof": "Wrong PIN.",
            "bad_reveal": "That computer presented another certificate.",
            "session_expired": "Pairing took too long: try again.",
            "rate_limited": "Too many tries: wait a moment.",
        }.get(code, f"Pairing failed ({code or answer.status_code}).")
    )


def _new_peer(
    body: dict[str, Any],
    info: dict[str, Any],
    host: str,
    port: int,
    fingerprint: str,
    pem: str,
) -> Peer:
    """The computer an approved answer pairs with. It must be the one whose
    ``info`` was read, and give a key."""
    key = body.get("apiKey")
    if (
        not isinstance(key, str)
        or not key
        or body.get("serverId") != info["serverId"]
        or body.get("fingerprint", fingerprint) != fingerprint
    ):
        raise PeerError("Pairing failed: that computer gave no valid answer.")
    return Peer(
        serverId=str(info["serverId"]),
        name=str(body.get("name") or info.get("name") or host),
        host=host,
        port=int(port),
        fingerprint=fingerprint,
        apiKey=key,
        cert=pem,
        platform=str(info.get("platform") or ""),
        pairedMs=now_ms(),
    )


def pair(
    host: str,
    port: int,
    pin: str,
    *,
    device_id: str,
    name: str,
    platform: str,
    expected_fingerprint: str = "",
) -> Peer:
    """Pairs with the computer at ``host:port`` showing ``pin``, through a
    key exchange: that computer proves it knows the PIN too."""
    import httpx

    pin = "".join(c for c in str(pin or "") if c.isdigit())
    if len(pin) != 6:
        raise PeerError("Type the 6-digit PIN shown on the other computer.")
    pem, fingerprint = _fetch_certificate(host, port)
    if expected_fingerprint and expected_fingerprint.lower() != fingerprint:
        raise PeerError("That computer presented another certificate.")
    base = f"https://{_url_host(host)}:{port}/mornye/v1"
    try:
        with httpx.Client(verify=pinned_context(pem), timeout=15) as http:
            info = _read_info(http, base, device_id, fingerprint)
            # No falling back to the old way: it gives the PIN away.
            if "pair.pake" not in (info.get("features") or []):
                raise PeerError("Update Mornye on that computer to pair with it.")
            exchange = link_exchange.Phone(
                link_exchange.Context(device_id, str(info["serverId"]), fingerprint),
                pin,
            )
            started = _checked(
                http.post(
                    f"{base}/pair/start",
                    json={
                        "deviceId": device_id,
                        "method": link_exchange.METHOD_PIN,
                        "message": exchange.message,
                    },
                )
            )
            try:
                confirmations = exchange.finish(started.get("message"))
            except link_exchange.ExchangeError as exc:
                raise PeerError("Pairing failed: no valid answer.") from exc
            body = _checked(
                http.post(
                    f"{base}/pair/finish",
                    json={
                        "session": started.get("session"),
                        "name": name,
                        "platform": platform,
                        "confirm": confirmations.phone,
                    },
                )
            )
    except httpx.HTTPError as exc:
        raise PeerError(f"Could not reach {host}:{port}") from exc
    # Nothing in the answer counts before this: anyone can answer 200.
    if not confirmations.is_computer(body.get("confirm")):
        raise PeerError("That computer did not prove it knows the PIN.")
    return _new_peer(body, info, host, port, fingerprint, pem)


def request_pair(
    host: str,
    port: int,
    *,
    device_id: str,
    name: str,
    platform: str,
    expected_fingerprint: str = "",
    give_up: threading.Event | None = None,
    deadline_s: float = 150.0,
    on_code: Callable[[str], None] | None = None,
) -> Peer:
    """Pairs without a PIN: at once when that computer trusts this network,
    else once someone allows it there. Blocks until then (at most
    ``deadline_s``, or until ``give_up`` is set).

    ``on_code`` gets the six digits both screens show. The result is only
    what that computer says: the person here has to agree too before it is
    kept, or someone in between could have answered."""
    import httpx

    pem, fingerprint = _fetch_certificate(host, port)
    if expected_fingerprint and expected_fingerprint.lower() != fingerprint:
        raise PeerError("That computer presented another certificate.")
    base = f"https://{_url_host(host)}:{port}/mornye/v1"
    end = time.monotonic() + deadline_s
    own = link_exchange.new_value()
    commitment = link_exchange.commitment(device_id, fingerprint, own)
    try:
        with httpx.Client(verify=pinned_context(pem), timeout=40) as http:
            info = _read_info(http, base, device_id, fingerprint)
            features = info.get("features") or []
            if "pair.compare" not in features:
                raise PeerError(
                    "That computer needs a PIN."
                    if "pair.pake" in features
                    else "Update Mornye on that computer to pair with it."
                )
            started = _checked(
                http.post(
                    f"{base}/pair/request",
                    json={
                        "deviceId": device_id,
                        "commitment": link_exchange.encode(commitment),
                    },
                )
            )
            request_id = str(started.get("requestId") or "")
            theirs = link_exchange.decode_block(started.get("value"))
            if not request_id or theirs is None:
                raise PeerError("Pairing failed: no valid answer.")
            code = link_exchange.compare_code(device_id, fingerprint, own, theirs)
            body = _checked(
                http.post(
                    f"{base}/pair/reveal",
                    json={
                        "requestId": request_id,
                        "deviceId": device_id,
                        "name": name,
                        "platform": platform,
                        "value": link_exchange.encode(own),
                    },
                )
            )
            if body.get("status") == "pending" and on_code is not None:
                on_code(code)
            while body.get("status") == "pending":
                if time.monotonic() > end or (give_up and give_up.is_set()):
                    raise PeerError("No answer there.")
                asked = time.monotonic()
                answer = http.post(
                    f"{base}/pair/wait",
                    json={"requestId": request_id, "deviceId": device_id},
                )
                if answer.status_code != 429:  # 429: too many wait there now
                    body = _body(answer)
                # A computer may answer "pending" at once instead of holding
                # the request.
                if body.get("status") == "pending":
                    time.sleep(max(0.0, 1.0 - (time.monotonic() - asked)))
    except httpx.HTTPError as exc:
        raise PeerError(f"Could not reach {host}:{port}") from exc
    status = body.get("status")
    if status == "denied":
        raise PeerError("Refused there.")
    if status != "approved":
        raise PeerError("No answer there.")
    return _new_peer(body, info, host, port, fingerprint, pem)


# ── one connected computer ───────────────────────────────────────────────


@dataclass
class Local:
    """What a connection to another computer needs from this one."""

    device_id: str
    name: str
    platform: str
    app_version: str
    hub: Callable[[], Any]
    catalog: Callable[[], Any]


def local_target(hub: Any) -> str | None:
    """What plays on this computer: the active device when it is one of
    this computer's own, else the desktop window, else any page."""
    snap = hub.snapshot()
    devices = [d for d in snap["devices"] if d["kind"] in LOCAL_KINDS and d["canPlay"]]
    active = next((d for d in devices if d["id"] == snap["activeId"]), None)
    if active is not None:
        return str(active["id"])
    ranked = sorted(devices, key=lambda d: (d["kind"] != "window", "state" not in d))
    return str(ranked[0]["id"]) if ranked else None


def _lrc(lyrics: dict[str, Any]) -> str:
    """OpenSubsonic ``structuredLyrics`` as the LRC text the player reads,
    with its words' times when it has them (``cueLine``)."""

    def stamp(ms: int) -> str:
        return f"{ms // 60000:02d}:{ms % 60000 / 1000:06.3f}"

    words = {cue["index"]: cue for cue in lyrics.get("cueLine") or []}
    out = []
    for i, line in enumerate(lyrics.get("line") or []):
        text = line.get("value") or ""
        if not lyrics.get("synced"):
            out.append(text)
            continue
        if i in words:
            # Each word runs up to the next one's first byte, spaces included;
            # what comes before the first one ("v2:") is kept too.
            raw, cues = text.encode(), words[i]["cue"]
            text = raw[: cues[0]["byteStart"]].decode()
            for cue, after in zip(cues, [*cues[1:], None], strict=True):
                stop = after["byteStart"] if after else len(raw)
                text += f"<{stamp(cue['start'])}>"
                text += raw[cue["byteStart"] : stop].decode()
                end = cue.get("end")
                if end is not None and (after is None or end != after["start"]):
                    text += f"<{stamp(end)}>"
        out.append(f"[{stamp(line.get('start') or 0)}]{text}")
    return "\n".join(out)


@dataclass
class PeerLink:
    """The connection to one paired computer, kept open (reconnecting with
    a growing pause) until stopped or unpaired there."""

    peer: Peer
    local: Local
    on_unauthorized: Callable[[str], None] = lambda server_id: None
    #: Called when the other computer was found at a new address (``peer``
    #: already has it): computers.json keeps it.
    on_moved: Callable[[Peer], None] = lambda peer: None
    state: str = "connecting"
    #: When it was last looked for on the network (time.monotonic()).
    _looked_up: float | None = None
    _stop: threading.Event = field(default_factory=threading.Event)
    _thread: threading.Thread | None = None
    _ws: Any = None
    _work: concurrent.futures.ThreadPoolExecutor | None = None
    _unlisten: Callable[[], None] | None = None
    _report_timer: threading.Timer | None = None
    _last_report: PlayerState | None = None
    _report_lock: threading.Lock = field(default_factory=threading.Lock)
    #: Counts hand-offs: songs still being sent for an older one stop.
    _handoff_run: int = 0

    @property
    def device_id(self) -> str:
        return peer_device_id(self.peer.serverId)

    @property
    def base(self) -> str:
        return f"https://{_url_host(self.peer.host)}:{self.peer.port}/mornye/v1"

    # ── lifecycle ──
    def start(self) -> None:
        # One worker: commands reach the other computer in the order given.
        self._work = concurrent.futures.ThreadPoolExecutor(
            1, thread_name_prefix="mornye-peer-op"
        )
        self._thread = threading.Thread(
            target=self._run, name="mornye-peer", daemon=True
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        ws = self._ws
        if ws is not None:
            with contextlib.suppress(Exception):
                ws.close()
        if self._work is not None:
            self._work.shutdown(wait=False, cancel_futures=True)
        self._drop_device()

    def _run(self) -> None:
        delay = RETRY_MIN_S
        while not self._stop.is_set():
            started = time.monotonic()
            try:
                self._session()
            except _Unauthorized:
                self.state = "unauthorized"
                self._drop_device()
                self.on_unauthorized(self.peer.serverId)
                return
            except Exception as exc:
                logger.debug("[link] %s: %s", self.peer.name, exc)
            self._drop_device()
            if self._stop.is_set():
                return
            self.state = "offline"
            if time.monotonic() - started > RETRY_MAX_S:
                delay = RETRY_MIN_S
            if self._relocate():
                delay = RETRY_MIN_S
                continue  # At its new address: connect again now.
            self._stop.wait(delay)
            delay = min(delay * 2, RETRY_MAX_S)

    def _relocate(self) -> bool:
        """Looks for the other computer on the network by its serverId (it
        may have a new address, or listen on another port since a restart):
        True when it answers somewhere else, with the certificate pinned at
        pairing. Done at most every REDISCOVER_S."""
        now = time.monotonic()
        if self._looked_up is not None and now - self._looked_up < REDISCOVER_S:
            return False
        self._looked_up = now
        try:
            found = find_peer(self.peer.serverId, self.peer.fingerprint)
        except Exception as exc:
            logger.debug("[link] looking for %s: %s", self.peer.name, exc)
            return False
        current = (self.peer.host, self.peer.port)
        for host, port in found:
            if self._stop.is_set():
                return False
            if (host, port) == current or not _answers(host, port, self.peer.cert):
                continue
            logger.info(
                "[link] %s moved from %s:%d to %s:%d",
                self.peer.name,
                *current,
                host,
                port,
            )
            self.peer.host, self.peer.port = host, port
            self.on_moved(self.peer)
            return True
        return False

    def _session(self) -> None:
        from websockets.exceptions import ConnectionClosed, InvalidStatus
        from websockets.sync.client import connect

        url = f"wss://{_url_host(self.peer.host)}:{self.peer.port}/mornye/v1/ws"
        try:
            ws = connect(
                url,
                ssl=pinned_context(self.peer.cert),
                additional_headers={"Authorization": f"Bearer {self.peer.apiKey}"},
                open_timeout=10,
                max_size=8 << 20,
            )
        except InvalidStatus as exc:
            if exc.response.status_code == 401:
                raise _Unauthorized from None
            raise
        self._ws = ws
        try:
            ws.send(
                json.dumps(
                    {
                        "type": "hello",
                        "deviceId": self.local.device_id,
                        "name": self.local.name,
                        "platform": self.local.platform,
                        "appVersion": self.local.app_version,
                        "kind": "mornye",
                    }
                )
            )
            welcome = json.loads(ws.recv(timeout=15))
            if welcome.get("type") != "welcome":
                raise PeerError("no welcome")
            if welcome.get("name"):
                self.peer.name = str(welcome["name"])
            self.state = "connected"
            self._register()
            self._start_reporting()
            for text in ws:
                try:
                    message = json.loads(text)
                except ValueError:
                    continue
                if isinstance(message, dict):
                    self._on_frame(message)
        except ConnectionClosed as exc:
            if exc.rcvd is not None and exc.rcvd.code == 4401:
                raise _Unauthorized from None
            raise
        finally:
            self._stop_reporting()
            self._ws = None
            with contextlib.suppress(Exception):
                ws.close()

    # ── the hub ──
    def _register(self) -> None:
        from .link_bridge import phone_device_id

        hub = self.local.hub()
        # Paired both ways: the other computer may be connected here as a
        # client too; one entry for it is enough.
        hub.unregister(phone_device_id(self.peer.serverId))
        hub.register(self.device_id, self.peer.name, "mornye", sender=self._sender)

    # ── what plays here, told to the other computer ──
    def _start_reporting(self) -> None:
        """Sends what plays on this computer as its ``player.state``, as a
        phone does: the other one lists it as playing, and a page opened
        there while nothing else plays shows it."""
        self._last_report = None
        self._unlisten = self.local.hub().add_listener(
            lambda event, payload: self._report_soon()
        )
        self._report_soon()

    def _stop_reporting(self) -> None:
        with self._report_lock:
            if self._unlisten is not None:
                self._unlisten()
                self._unlisten = None
            if self._report_timer is not None:
                self._report_timer.cancel()
                self._report_timer = None

    def _report_soon(
        self, delay: float = REPORT_DEBOUNCE_S, force: bool = False
    ) -> None:
        with self._report_lock:
            if self._unlisten is None:
                return
            if self._report_timer is not None:
                self._report_timer.cancel()
            self._report_timer = threading.Timer(delay, self._report, (force,))
            self._report_timer.daemon = True
            self._report_timer.start()

    def _report(self, force: bool = False) -> None:
        ws = self._ws
        if ws is None:
            return
        hub = self.local.hub()
        target = local_target(hub)
        device = hub.device(target) if target else None
        state = (
            device.state.at()
            if device is not None and device.state is not None
            else PlayerState(updatedMs=now_ms())
        )
        if state.playing and target != hub.active_id:
            # What plays is elsewhere (the other computer, a phone): nothing
            # plays here, whatever a page here last said. Reported playing,
            # it would take the controls away from the one that plays as
            # soon as that one paused.
            state = replace(state, playing=False)
        if force or state_changed(self._last_report, state):
            self._last_report = state
            try:
                ws.send(json.dumps({"type": "player.state", "state": state.to_json()}))
            except Exception:
                return
        if state.playing:
            self._report_soon(REPORT_HEARTBEAT_S, force=True)

    def _drop_device(self) -> None:
        with contextlib.suppress(Exception):
            self.local.hub().unregister(self.device_id)

    def _on_frame(self, message: dict[str, Any]) -> None:
        kind = message.get("type")
        if kind == "player.state":
            with contextlib.suppress(CommandError):
                self.local.hub().report_state(
                    self.device_id, message.get("state"), claim=False
                )
        elif kind == "command":
            args = message.get("args")
            self.run_here(
                str(message.get("action") or ""), args if isinstance(args, dict) else {}
            )

    def run_here(self, action: str, args: dict[str, Any]) -> None:
        """A command the other computer sent this one: it plays here."""
        hub = self.local.hub()
        target = local_target(hub)
        if target is None:
            return
        try:
            if action == "play_queue":
                hub.transfer(target, handoff=args)
            else:
                hub.command(action, args, target=target)
        except CommandError as exc:
            logger.info("[link] %s → here: %s", self.peer.name, exc.message)

    # ── reaching the other computer ──
    def _sender(self, action: str, args: dict[str, Any]) -> None:
        if self._work is not None:
            self._work.submit(self._send_safely, action, dict(args))

    def _send_safely(self, action: str, args: dict[str, Any]) -> None:
        try:
            if action == "play_queue":
                self.hand_off(args)
            else:
                self.op("command", {"action": action, "args": args})
        except Exception as exc:
            logger.warning("[link] could not reach %s: %s", self.peer.name, exc)

    def _client(self, **extra: Any) -> Any:
        import httpx

        return httpx.Client(
            verify=pinned_context(self.peer.cert),
            headers={"Authorization": f"Bearer {self.peer.apiKey}"},
            **{"timeout": 15, **extra},
        )

    def op(self, op: str, body: dict[str, Any] | None = None) -> Any:
        with self._client() as http:
            answer = http.post(f"{self.base}/{op}", json=body or {})
        if answer.status_code == 401:
            raise _Unauthorized
        try:
            out = answer.json() if answer.content else {}
        except ValueError:
            out = {}
        if answer.status_code >= 400:
            raise CommandError(
                str(out.get("error") or "unavailable"), str(out.get("message") or "")
            )
        return out

    def song_info(self, song_id: str) -> dict[str, Any]:
        """What the player shows of a song in the other computer's library
        (as prepare_playback answers for one here): tags, cover, quality and
        lyrics, from its Subsonic API, which every version has."""
        import httpx

        from ..playback import quality_label

        root = self.base.removesuffix("/mornye/v1")

        def ask(http: Any, method: str, **params: str) -> Any:
            # In the body: a key in the address would end up in logs.
            sent = {"apiKey": self.peer.apiKey, "v": "1.16.1", "c": "mornye"}
            sent |= {"f": "json", "id": song_id, **params}
            answer = http.post(f"{root}/rest/{method}", data=sent)
            answer.raise_for_status()
            return answer

        with self._client() as http:
            body = ask(http, "getSong").json()["subsonic-response"]
            song = body.get("song")
            if not song:
                raise CommandError("unavailable", "That song is not in its library")
            # Either can be slow or fail there: the rest still shows.
            cover = ""
            lyrics: dict[str, Any] = {}
            with contextlib.suppress(httpx.HTTPError):
                picture = ask(http, "getCoverArt", size="600")
                mime = picture.headers.get("content-type", "")
                if mime.startswith("image/"):
                    data = base64.b64encode(picture.content).decode()
                    cover = f"data:{mime};base64,{data}"
            with contextlib.suppress(httpx.HTTPError):
                answer = ask(http, "getLyricsBySongId", enhanced="true").json()
                found = answer["subsonic-response"].get("lyricsList", {})
                lyrics = next(iter(found.get("structuredLyrics") or []), {})
        suffix = song.get("suffix") or ""
        bitrate = (song.get("bitRate") or 0) * 1000
        return {
            "title": song.get("title") or "",
            "artist": song.get("artist") or "",
            "album": song.get("album") or "",
            "cover": cover,
            "quality": quality_label({"bitrate": bitrate}, "original", suffix),
            "info": {"format": suffix, "bitrate": bitrate},
            "lyrics": _lrc(lyrics),
        }

    def hand_off(self, args: dict[str, Any]) -> None:
        """``play_queue`` for the other computer: the songs it lacks near
        the current one are sent first, then the queue plays there."""
        queue = list(args.get("queue") or [])
        raw_index = args.get("index")
        index = raw_index if isinstance(raw_index, int) else 0
        self._handoff_run += 1
        run = self._handoff_run
        check = self.op("handoff/play", {**args, "check": True})
        missing = set(check.get("missing") or [])
        ahead = [
            i
            for i in range(index + 1, min(len(queue), index + UPLOAD_AHEAD + 1))
            if i in missing
        ]
        if index in missing:
            file_id = self.upload(queue[index])
            if file_id:
                queue[index] = {**queue[index], "fileId": file_id}
            else:
                ahead = []  # It cannot start there: send what it has, whole.
        # It plays as soon as the current song is there: the queue up to the
        # next song it lacks goes now, the rest once those songs are sent.
        cut = ahead[0] if ahead else len(queue)
        answer = self.op("handoff/play", {**args, "queue": queue[:cut]})
        handoff_id = answer.get("handoffId") if isinstance(answer, dict) else None
        if cut < len(queue) and isinstance(handoff_id, str):
            threading.Thread(
                target=self._send_later,
                args=(run, handoff_id, queue, cut, set(ahead)),
                name="mornye-peer-handoff",
                daemon=True,
            ).start()

    def _send_later(
        self,
        run: int,
        handoff_id: str,
        queue: list[Any],
        start: int,
        upload: set[int],
    ) -> None:
        """Sends the songs the other computer lacks after the current one,
        in order, each followed by the queue up to the next one it lacks
        (``handoff/append``). A later hand-off ends it."""
        try:
            while start < len(queue) and run == self._handoff_run:
                file_id = self.upload(queue[start]) if start in upload else ""
                if file_id:
                    queue[start] = {**queue[start], "fileId": file_id}
                end = next((i for i in sorted(upload) if i > start), len(queue))
                if run != self._handoff_run:
                    return
                self.op(
                    "handoff/append",
                    {"handoffId": handoff_id, "queue": queue[start:end]},
                )
                start = end
        except Exception as exc:
            logger.info("[link] %s: the rest of the queue: %s", self.peer.name, exc)

    def upload(self, raw: Any) -> str:
        """Sends the file of a queue entry this library has; its file id,
        or "" when there is nothing to send."""
        import httpx

        from .link_bridge import AUDIO_EXTENSIONS, MAX_UPLOAD

        ref = TrackRef.from_json(raw)
        catalog = self.local.catalog()
        song = catalog.song_for_ref(ref) if ref and catalog is not None else None
        if song is None:
            return ""
        path = Path(song.path)
        ext = path.suffix.lstrip(".").lower()
        try:
            stat = path.stat()
        except OSError:
            return ""
        if ext not in AUDIO_EXTENSIONS or stat.st_size > MAX_UPLOAD:
            return ""
        identity = f"{path}:{stat.st_size}:{stat.st_mtime_ns}"
        # Settings › Mornye Link may send a smaller copy (lossless otherwise).
        fmt = link_send_format.current()
        if link_send_format.converts(path, fmt):
            try:
                path = link_send_format.send_copy(path, fmt)
                ext = link_send_format.extension(fmt)
                identity += f":{fmt}"
            except OSError as exc:
                logger.info("[link] %s: sending it as it is: %s", self.peer.name, exc)
        file_id = hashlib.md5(identity.encode(), usedforsecurity=False).hexdigest()
        with (
            path.open("rb") as handle,
            self._client(timeout=httpx.Timeout(30, write=600)) as http,
        ):
            answer = http.put(f"{self.base}/files/{file_id}.{ext}", content=handle)
        return file_id if answer.status_code == 200 else ""


# ── every paired computer ────────────────────────────────────────────────


class LinkPeers:
    """The paired computers and their connections (one per process)."""

    def __init__(
        self,
        directory: Path,
        local: Callable[[], Local],
        off: Callable[[], bool] = lambda: False,
    ) -> None:
        #: "Turn off the player": stay paired, connect to none.
        self._off = off
        self.dir = directory
        self._local = local
        self._lock = threading.Lock()
        self._links: dict[str, PeerLink] = {}
        self._unauthorized: set[str] = set()
        #: Connections without a PIN waiting for an answer there, by address.
        self._asking: dict[str, dict[str, Any]] = {}
        self._peers: dict[str, Peer] = self._load()

    # ── the file ──
    def _load(self) -> dict[str, Peer]:
        try:
            raw = json.loads((self.dir / PEERS_FILE).read_text("utf-8"))
        except (OSError, ValueError):
            return {}
        peers: dict[str, Peer] = {}
        names = set(Peer.__dataclass_fields__)
        for item in raw if isinstance(raw, list) else []:
            if not isinstance(item, dict):
                continue
            try:
                peer = Peer(**{k: v for k, v in item.items() if k in names})
            except TypeError:
                continue
            peers[peer.serverId] = peer
        return peers

    def _save(self) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        data = json.dumps([asdict(p) for p in self._peers.values()], indent=2)
        link.write_private(self.dir / PEERS_FILE, data.encode("utf-8"))

    # ── what the settings page calls ──
    def status(self) -> list[dict[str, Any]]:
        with self._lock:
            out = []
            for peer in self._peers.values():
                if peer.serverId in self._unauthorized:
                    state = "unauthorized"
                else:
                    running = self._links.get(peer.serverId)
                    state = running.state if running else "offline"
                out.append(peer.public(state))
            for key, asking in self._asking.items():
                out.append(
                    {
                        "serverId": key,
                        "name": asking["name"],
                        "address": key.removeprefix("request:"),
                        "platform": "",
                        "pairedMs": 0,
                        "shortFingerprint": "",
                        "state": asking["state"],
                        "message": asking.get("message", ""),
                        "code": asking.get("code", ""),
                        "agreed": bool(asking.get("agreed")),
                    }
                )
        return sorted(out, key=lambda p: p["name"].casefold())

    def ask(
        self, host: str, port: int, fingerprint: str = "", name: str = ""
    ) -> dict[str, Any]:
        """Asks the computer at ``host:port`` to connect without a PIN, in
        the background: ``status()`` lists it as ``waiting``, with the code
        to compare, until someone answers there (or ``refused``/``failed``).
        It is paired once the person here agreed too (``agree``); allowed
        there but not agreed to yet, it is ``confirm``."""
        key = f"request:{_url_host(host)}:{port}"
        give_up = threading.Event()
        with self._lock:
            current = self._asking.get(key)
            if current is not None and current["state"] == "waiting":
                return {"name": current["name"], "state": "waiting"}
            asking: dict[str, Any] = {
                "name": name or host,
                "state": "waiting",
                "give_up": give_up,
            }
            self._asking[key] = asking

        def show_code(code: str) -> None:
            with self._lock:
                asking["code"] = code

        def run() -> None:
            local = self._local()
            try:
                peer = request_pair(
                    host,
                    port,
                    device_id=local.device_id,
                    name=local.name,
                    platform=local.platform,
                    expected_fingerprint=fingerprint,
                    give_up=give_up,
                    on_code=show_code,
                )
            except PeerError as exc:
                self._asked(
                    key,
                    asking,
                    "refused" if "Refused" in str(exc) else "failed",
                    str(exc),
                )
                return
            except Exception as exc:
                logger.warning("[link] asking %s failed: %s", host, exc)
                self._asked(key, asking, "failed", "Connecting failed.")
                return
            with self._lock:
                if self._asking.get(key) is not asking:
                    return  # cancelled here meanwhile
                if not asking.get("agreed"):
                    asking.update(state="confirm", peer=peer)
                    return
                del self._asking[key]
                old = self._keep(peer)
            self._reconnect(peer, old)

        threading.Thread(target=run, name="mornye-peer-ask", daemon=True).start()
        return {"name": name or host, "state": "waiting"}

    def _asked(
        self, key: str, asking: dict[str, Any], state: str, message: str
    ) -> None:
        with self._lock:
            if self._asking.get(key) is asking:
                asking.update(state=state, message=message, code="")

    def agree(self, key: str) -> bool:
        """The person here saw the same code there, or, without one, wants
        this computer anyway. Pairs now when it was already allowed there."""
        with self._lock:
            asking = self._asking.get(key)
            if asking is None or not (asking.get("code") or asking.get("peer")):
                return False
            asking["agreed"] = True
            peer = asking.get("peer")
            if peer is None:
                return True
            del self._asking[key]
            old = self._keep(peer)
        self._reconnect(peer, old)
        return True

    def discover(self) -> list[dict[str, Any]]:
        own = self._local().device_id
        with self._lock:
            paired = set(self._peers)
        return [
            {**found, "paired": found["serverId"] in paired}
            for found in discover(exclude=own)
        ]

    def pair(
        self, host: str, port: int, pin: str, fingerprint: str = ""
    ) -> dict[str, Any]:
        local = self._local()
        peer = pair(
            host,
            port,
            pin,
            device_id=local.device_id,
            name=local.name,
            platform=local.platform,
            expected_fingerprint=fingerprint,
        )
        self._paired(peer)
        return peer.public("connecting")

    def _paired(self, peer: Peer) -> None:
        with self._lock:
            old = self._keep(peer)
        self._reconnect(peer, old)

    def _keep(self, peer: Peer) -> PeerLink | None:
        """Saves a paired computer and returns the link it replaces.

        Call it with the lock held: a request is dropped in the same step, so
        that ``status()`` always lists the computer, as one or the other."""
        old = self._links.pop(peer.serverId, None)
        self._peers[peer.serverId] = peer
        self._unauthorized.discard(peer.serverId)
        self._save()
        return old

    def _reconnect(self, peer: Peer, old: PeerLink | None) -> None:
        if old is not None:
            old.stop()
        self._connect(peer)

    def remove(self, server_id: str) -> bool:
        with self._lock:
            asking = self._asking.pop(server_id, None)
            if asking is not None:
                asking["give_up"].set()
                return True
            peer = self._peers.pop(server_id, None)
            running = self._links.pop(server_id, None)
            self._unauthorized.discard(server_id)
            if peer is not None:
                self._save()
        if running is not None:
            running.stop()
        return peer is not None

    # ── connections ──
    def start(self) -> None:
        """Connects to every paired computer (again after a restart)."""
        with self._lock:
            peers = [
                p
                for p in self._peers.values()
                if p.serverId not in self._links
                and p.serverId not in self._unauthorized
            ]
        for peer in peers:
            self._connect(peer)

    def stop(self) -> None:
        with self._lock:
            running = list(self._links.values())
            self._links.clear()
        for item in running:
            item.stop()

    def connection(self, server_id: str) -> PeerLink | None:
        with self._lock:
            return self._links.get(server_id)

    def _connect(self, peer: Peer) -> None:
        if self._off():
            return
        running = PeerLink(
            peer,
            self._local(),
            on_unauthorized=self._lost_key,
            on_moved=self._moved,
        )
        with self._lock:
            if peer.serverId in self._links:
                return
            self._links[peer.serverId] = running
        running.start()

    def _moved(self, peer: Peer) -> None:
        """Keeps the new address of a paired computer found elsewhere."""
        with self._lock:
            if self._peers.get(peer.serverId) is peer:
                self._save()

    def _lost_key(self, server_id: str) -> None:
        with self._lock:
            self._links.pop(server_id, None)
            self._unauthorized.add(server_id)


_peers: LinkPeers | None = None
_peers_lock = threading.Lock()


def get_link_peers() -> LinkPeers:
    """The process's paired computers, kept with the Link server's files."""
    global _peers
    with _peers_lock:
        if _peers is None:
            from ...link_server import get_link_server
            from ..player_off import player_off
            from .hub import get_connect_hub
            from .resolver import catalog

            server = get_link_server()

            def local() -> Local:
                return Local(
                    device_id=server.store.server_id,
                    name=server.name,
                    platform=server.platform,
                    app_version=server.app_version,
                    hub=lambda: get_connect_hub(server.connect_owner()),
                    catalog=catalog,
                )

            _peers = LinkPeers(
                server.dir,
                local,
                off=lambda: player_off(server.connect_owner() or ""),
            )
        return _peers
