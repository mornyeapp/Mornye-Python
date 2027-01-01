"""webapi/link.py — the Mornye Link routes (see link_server.py).

Answers as the Rust desktop's `crates/link/src/api.rs` does, so the phone
app cannot tell the two apart: the same paths, status codes and error
bodies (`{"error": "<code>"}`), and the same WebSocket close codes.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import time
from functools import partial
from typing import TYPE_CHECKING, Any

from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse

from ..core import link, link_exchange, link_permissions
from ..core import subsonic as sub
from .body import BodyTooLarge, read_body
from .subsonic import build_subsonic_router

if TYPE_CHECKING:
    from ..link_server import LinkServer

logger = logging.getLogger(__name__)

HELLO_TIMEOUT_S = 60.0
#: How long ``POST pair/wait`` holds the request open for an answer.
PAIR_WAIT_S = 25.0
#: ``pair/wait`` requests held open at once. Each holds a worker thread for
#: up to PAIR_WAIT_S, and anyone can send them: past this, 429.
MAX_PAIR_WAITS = 2 * link.MAX_PENDING_REQUESTS
#: Link error codes as HTTP statuses (rust_backend/crates/link api.rs).
_STATUS = {
    "invalid": 400,
    "not_found": 404,
    "conflict": 409,
    "unavailable": 503,
    "timeout": 504,
}
CLOSE_UNAUTHORIZED = 4401
CLOSE_REPLACED = 4409
MAX_BODY = 8 << 20
#: The pairing routes answer before any key is checked, and their JSON is a
#: few short strings.
MAX_PAIR_BODY = 64 << 10


def _error(status: int, code: str, message: str = "") -> JSONResponse:
    body: dict[str, Any] = {"error": code}
    if message:
        body["message"] = message
    return JSONResponse(body, status_code=status)


def _peer(request: Request) -> str:
    return request.client.host if request.client else ""


def _socket_peer(request: Request) -> str:
    """The actual TCP peer, kept separately from a trusted forwarded client."""
    return str(request.scope.get("mornye.socket_peer") or _peer(request))


def _forwarded_ip(value: str) -> str | None:
    import ipaddress

    value = value.strip().strip('"')
    if value.lower().startswith("for="):
        value = value[4:].strip().strip('"')
    if value.startswith("[") and "]" in value:
        value = value[1 : value.index("]")]
    elif value.count(":") == 1 and value.rsplit(":", 1)[1].isdigit():
        value = value.rsplit(":", 1)[0]
    try:
        return str(ipaddress.ip_address(value.split("%", 1)[0]))
    except ValueError:
        return None


def _forwarded_parameters(headers: Any) -> dict[str, str]:
    forwarded = headers.get("forwarded", "")
    if forwarded:
        result: dict[str, str] = {}
        for item in forwarded.split(",", 1)[0].split(";"):
            key, sep, value = item.strip().partition("=")
            if sep:
                result[key.lower()] = value.strip().strip('"')
        return result
    result = {}
    for key in ("for", "proto", "host"):
        value = headers.get(f"x-forwarded-{key}", "")
        if value:
            result[key] = value.split(",", 1)[0].strip()
    return result


class _TrustedProxyMiddleware:
    """Resolve client metadata only when the immediate socket peer is trusted."""

    def __init__(self, app: Any, *, server: LinkServer) -> None:
        self.app = app
        self.server = server

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] not in {"http", "websocket"}:
            await self.app(scope, receive, send)
            return
        from starlette.datastructures import Headers

        client = scope.get("client")
        socket_peer = client[0] if client else ""
        scope["mornye.socket_peer"] = socket_peer
        trusted = self.server.proxy_trusts(socket_peer)
        if self.server.plain_http and not trusted:
            if scope["type"] == "websocket":
                await send({"type": "websocket.close", "code": 1008})
            else:
                response = _error(403, "proxy_required")
                await response(scope, receive, send)
            return
        if trusted:
            headers = Headers(scope=scope)
            forwarded = _forwarded_parameters(headers)
            import ipaddress

            chain = [
                parsed
                for part in headers.get("x-forwarded-for", "").split(",")
                if (parsed := _forwarded_ip(part))
            ]
            if not chain and forwarded.get("for"):
                parsed = _forwarded_ip(forwarded["for"])
                if parsed:
                    chain = [parsed]
            peer = socket_peer
            for candidate in reversed(chain):
                if self.server.proxy_trusts(peer):
                    peer = candidate
                else:
                    break
            try:
                ip = ipaddress.ip_address(peer.split("%", 1)[0])
                scope["client"] = (str(ip), client[1] if client else 0)
            except ValueError:
                pass
            proto = forwarded.get("proto", "").lower()
            if proto in {"http", "https", "ws", "wss"}:
                scope["scheme"] = proto
            host = forwarded.get("host", "")
            if host and "\r" not in host and "\n" not in host:
                scope["headers"] = [
                    (key, value)
                    for key, value in scope.get("headers", [])
                    if key.lower() != b"host"
                ] + [(b"host", host.encode("latin-1", errors="ignore"))]
        await self.app(scope, receive, send)


def _open_incoming(path: Any) -> tuple[int, str]:
    """(fd, path) of a new file at ``path``, the known place a song being
    received is read from while it grows (a hand-off plays it from there:
    LinkConnect.growing_file); (-1, "") when another upload of the same song
    is writing it. One left behind by a crash is replaced."""
    import os

    for _ in range(2):
        try:
            return os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644), str(path)
        except FileExistsError:
            try:
                if time.time() - os.stat(path).st_mtime < 60:
                    return -1, ""
                os.unlink(path)
            except OSError:
                return -1, ""
        except OSError:
            return -1, ""
    return -1, ""


async def _receive_file(
    server: LinkServer, request: Request, name: str
) -> JSONResponse:
    """``PUT files/<32 hex>.<ext>``: a song the phone sends, asked for
    (``files.request``) or for a hand-off, kept in ``received/`` where it is
    found by its file id. Disk work runs off the event loop."""
    import os
    import tempfile

    from ..core.connect.link_file_requests import MAX_UPLOAD, is_no_space

    target = server.connect.upload_path(name)
    declared = request.headers.get("content-length", "")
    if declared.isdigit() and int(declared) > MAX_UPLOAD:
        return _error(413, "too_large")

    def sender() -> Any:
        header = request.headers.get("authorization")
        return link.authenticate_bearer(server.store, header)

    def narrowed(device_id: str) -> JSONResponse | None:
        need = link_permissions.for_op(
            f"files/{name}", "PUT", request.query_params.get("for", "")
        )
        refused = server.store.refusal(device_id, need)
        if refused is None:
            return None
        return JSONResponse(link_permissions.forbidden(refused), status_code=403)

    tmp = ""
    growing = whole = False
    out: Any = None
    size = 0
    last_reported, reported_at = 0, 0.0
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = _open_incoming(server.connect.incoming_path(name))
        growing = fd >= 0
        if not growing:
            fd, tmp = tempfile.mkstemp(dir=target.parent, prefix=".upload-")
        out = os.fdopen(fd, "wb")
        async for chunk in request.stream():
            size += len(chunk)
            if size > MAX_UPLOAD:
                return _error(413, "too_large")
            # Unpaired while it was sending: nothing of it stays.
            device = sender()
            if device is None:
                return _error(401, "unauthorized")
            if refusal := narrowed(device.deviceId):
                return refusal
            await run_in_threadpool(out.write, chunk)
            # By time too: a slow phone is not a silent one.
            now = time.monotonic()
            if size - last_reported >= 1 << 20 or now - reported_at >= 0.25:
                await run_in_threadpool(
                    partial(
                        server.connect.file_progress,
                        name,
                        size,
                        device_id=device.deviceId,
                    )
                )
                last_reported, reported_at = size, now
        await run_in_threadpool(out.close)
        device = sender()
        if device is None:
            return _error(401, "unauthorized")
        if refusal := narrowed(device.deviceId):
            return refusal
        # A file here already stays unless this device was asked for it: it
        # may be another device's song under the same name.
        if target.is_file() and not server.connect.files.asked(device.deviceId, name):
            return JSONResponse({"name": target.name, "size": size})
        os.replace(tmp, target)
        whole = True
        await run_in_threadpool(
            partial(
                server.connect.file_progress,
                name,
                size,
                final=True,
                device_id=device.deviceId,
            )
        )
    except OSError as exc:
        if not is_no_space(exc):
            raise
        server.connect.upload_full(target.name)
        return _error(507, "no_space", "The computer has no room for the file")
    finally:
        if not whole:
            if out is not None:
                with contextlib.suppress(OSError):
                    out.close()
            with contextlib.suppress(OSError):
                os.unlink(tmp)
            if growing:
                server.connect.upload_aborted(name)
    await run_in_threadpool(server.connect.prune_received, target.name)
    return JSONResponse({"name": target.name, "size": size})


def build_link_app(server: LinkServer) -> FastAPI:
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(_TrustedProxyMiddleware, server=server)

    # -- Subsonic, opened by the paired devices' keys ------------------------

    def authenticate(params: dict[str, str]) -> str:
        try:
            device = link.authenticate_subsonic(server.store, params)
        except link.LinkAuthError as exc:
            raise sub.AuthError(exc.code, str(exc)) from None
        server.store.touch(device.deviceId)
        # The phone shows this computer's library, so it sees the same
        # stars and plays as the person using it.
        return sub.username()

    def refuse(method: str, params: dict[str, str]) -> str | None:
        try:
            device = link.authenticate_subsonic(server.store, params)
        except link.LinkAuthError:  # unpaired since `authenticate`
            return link_permissions.ALL
        need = link_permissions.for_subsonic(method, params)
        own = method in link_permissions.OWN_QUEUE
        return server.store.refusal(device.deviceId, need, own_queue=own)

    def _download_copy(song_id: str) -> Any:
        transfers = getattr(server.connect, "transfers", None)
        return transfers.download_copy(song_id) if transfers is not None else None

    app.include_router(
        build_subsonic_router(
            lambda: server.roots(),
            authenticate,
            favorite_owner=lambda: server.connect_owner() or "",
            download_copy=_download_copy,
            refuse=refuse,
        )
    )

    # -- /mornye/v1 ------------------------------------------------------------

    @app.get("/mornye/v1/info")
    async def info() -> JSONResponse:
        return JSONResponse(server.info())

    def _pair_refused(exc: link.PairError) -> JSONResponse:
        if exc.code == "rate_limited":
            wait = max(1, int(server.pairing.interval_s))
            return JSONResponse(
                {"error": exc.code}, status_code=429, headers={"Retry-After": str(wait)}
            )
        if exc.code == "internal":
            # Unexpected: the detail goes to the log, not to the client.
            logger.warning("[link] pairing failed: %s", exc)
            return _error(500, exc.code, "Pairing failed on this computer")
        if exc.code == "invalid":
            return _error(400, exc.code, "The message is not a pairing message")
        return _error(404 if exc.code == "not_found" else 403, exc.code)

    def _device_id(body: dict[str, Any]) -> str | None:
        """The id as sent (it goes into the exchange), or None."""
        value = body.get("deviceId")
        if not isinstance(value, str) or not value.strip():
            return None
        try:
            size = len(value.encode("utf-8"))
        except UnicodeEncodeError:  # a lone surrogate
            return None
        return value if size <= link.MAX_DEVICE_ID else None

    def _introduction(body: dict[str, Any], device_id: str) -> tuple[str, str]:
        """The name and platform a pairing device gives itself, shortened."""

        def text(key: str, limit: int) -> str:
            value = body.get(key)
            value = value.strip() if isinstance(value, str) else ""
            return value.encode("utf-8", "ignore").decode("utf-8")[:limit]

        return text("name", 80) or device_id, text("platform", 40) or "unknown"

    @app.post("/mornye/v1/pair")
    async def pair(request: Request) -> JSONResponse:
        """How versions before pair.pake pair: their proof lets anyone in
        between find the PIN, so nothing checks it any more."""
        try:
            body = json.loads(await read_body(request, MAX_PAIR_BODY) or b"null")
        except BodyTooLarge:
            return _error(413, "too_large")
        except ValueError:
            body = None
        message = "Pairing needs the current version of Mornye"
        platform = body.get("platform") if isinstance(body, dict) else None
        if platform in ("macos", "windows", "linux"):
            # Mornye Python up to 2.3.7 takes any 200 for a paired computer.
            return _error(403, "update_required", message)
        # A phone says "Update Mornye on both devices" only for a reply that
        # names another server; every error reads as "Pairing failed".
        return JSONResponse(
            {
                "error": "update_required",
                "message": message,
                "apiKey": "update_required",
                "serverId": "update_required",
            }
        )

    @app.post("/mornye/v1/pair/start")
    async def pair_start(request: Request) -> JSONResponse:
        """The first half of pairing with the PIN: swaps the two messages
        of the key exchange (core/link_exchange.py)."""
        client = _peer(request)
        retry_after = server.pin_rate_limit(client)
        if retry_after is not None:
            return JSONResponse(
                {"error": "rate_limited"},
                status_code=429,
                headers={"Retry-After": str(retry_after)},
            )
        body = await _json_body(request)
        if body is None:
            return _error(400, "invalid", "The body must be a JSON object")
        device_id = _device_id(body)
        if device_id is None:
            return _error(400, "invalid", "deviceId is required")
        if body.get("method") != link_exchange.METHOD_PIN:
            return _error(400, "invalid", "Unknown method")
        context = link_exchange.Context(
            device_id, server.store.server_id, server.fingerprint
        )
        try:
            started = await run_in_threadpool(
                server.pairing.start, client, context, body.get("message")
            )
        except link.PairError as exc:
            return _pair_refused(exc)
        return JSONResponse(started)

    @app.post("/mornye/v1/pair/finish")
    async def pair_finish(request: Request) -> JSONResponse:
        """Checks the phone's confirmation, stores the device and answers
        this computer's own confirmation with the key."""
        client = _peer(request)
        body = await _json_body(request)
        if body is None:
            return _error(400, "invalid", "The body must be a JSON object")

        def store(device_id: str) -> link.Device:
            return server.pair_device(device_id, *_introduction(body, device_id))

        try:
            record, confirm = await run_in_threadpool(
                server.pairing.finish,
                client,
                str(body.get("session") or ""),
                body.get("confirm"),
                store,
            )
        except link.PairError as exc:
            if exc.code == "bad_proof":
                server.record_pin_failure(client)
                logger.warning("[link] incorrect pairing PIN from %s", client)
            return _pair_refused(exc)
        logger.info(
            "[link] paired %s (%s) from %s", record.name, record.platform, client
        )
        return JSONResponse(
            {
                "confirm": confirm,
                "apiKey": record.apiKey,
                "serverId": server.store.server_id,
                "name": server.name,
                "fingerprint": server.fingerprint,
            }
        )

    async def _json_body(
        request: Request, limit: int = MAX_PAIR_BODY
    ) -> dict[str, Any] | None:
        try:
            body = json.loads(await read_body(request, limit) or b"null")
        except (BodyTooLarge, ValueError):
            return None
        return body if isinstance(body, dict) else None

    #: ``pair/wait`` requests being held open (one event loop: no lock).
    waits = {"open": 0}

    def _paired(record: link.Device, compared: bool) -> dict[str, Any]:
        """``compared``: a person here was shown the code and allowed it."""
        return {
            "status": "approved",
            "compared": compared,
            "apiKey": record.apiKey,
            "serverId": server.store.server_id,
            "name": server.name,
            "fingerprint": server.fingerprint,
        }

    def _address(request: Request) -> str:
        return _peer(request).removeprefix("::ffff:")

    @app.post("/mornye/v1/pair/request")
    async def pair_request(request: Request) -> JSONResponse:
        """The start of pairing without a PIN: takes the device's commitment
        and answers this computer's random value. Nobody is asked yet."""
        body = await _json_body(request)
        if body is None:
            return _error(400, "invalid", "The body must be a JSON object")
        device_id = _device_id(body)
        if device_id is None:
            return _error(400, "invalid", "deviceId is required")
        commitment = link_exchange.decode_block(body.get("commitment"))
        if commitment is None:
            return _error(400, "invalid", "commitment is required")
        try:
            request_id, value = server.pair_requests.start(
                device_id, commitment, _address(request)
            )
        except link.PairError as exc:
            return _pair_refused(exc)
        return JSONResponse(
            {"requestId": request_id, "value": link_exchange.encode(value)}
        )

    @app.post("/mornye/v1/pair/reveal")
    async def pair_reveal(request: Request) -> JSONResponse:
        """The value the device committed to. A new device on a network this
        computer trusts is paired at once; else a person who compares the
        code allows it here."""
        body = await _json_body(request)
        if body is None:
            return _error(400, "invalid", "The body must be a JSON object")
        device_id = _device_id(body)
        if device_id is None:
            return _error(400, "invalid", "deviceId is required")
        address = _address(request)
        request_id = str(body.get("requestId") or "")
        name, platform = _introduction(body, device_id)
        try:
            code = server.pair_requests.reveal(
                request_id, device_id, address, server.fingerprint, body.get("value")
            )
            # A device already paired is always asked about: pairing it again
            # replaces its key.
            if (
                server.network_trusted()
                and link.is_local_address(address)
                and not server.store.contains(device_id)
                and server.pair_requests.take_automatic(address)
            ):
                record = await run_in_threadpool(
                    server.store.insert_new, device_id, name, platform
                )
                if record is not None:
                    logger.info(
                        "[link] paired %s (%s): trusted network", name, platform
                    )
                    return JSONResponse(_paired(record, False))
            req = server.pair_requests.open(
                device_id, name, platform, address, request_id=request_id, code=code
            )
        except link.PairError as exc:
            return _pair_refused(exc)
        await run_in_threadpool(server.request_received, req)
        return JSONResponse(
            {
                "status": "pending",
                "requestId": req.id,
                "expiresMs": link.now_ms()
                + int(max(0.0, req.expires_at - time.monotonic()) * 1000),
            },
            status_code=202,
        )

    @app.post("/mornye/v1/pair/wait")
    async def pair_wait(request: Request) -> JSONResponse:
        """Waits up to 25 s for the answer to a ``pair/reveal``."""
        body = await _json_body(request)
        if body is None:
            return _error(400, "invalid", "The body must be a JSON object")
        request_id = str(body.get("requestId") or "")
        device_id = str(body.get("deviceId") or "")
        if waits["open"] >= MAX_PAIR_WAITS:
            return JSONResponse(
                {"error": "rate_limited"}, status_code=429, headers={"Retry-After": "5"}
            )
        waits["open"] += 1
        try:
            req = await run_in_threadpool(
                server.pair_requests.wait, request_id, device_id, PAIR_WAIT_S
            )
        except link.PairError:
            return _error(404, "not_found")
        finally:
            waits["open"] -= 1
        if req.status == "approved" and req.record is not None:
            return JSONResponse(_paired(req.record, True))
        return JSONResponse({"status": req.status})

    @app.websocket("/mornye/v1/ws")
    async def socket(ws: WebSocket) -> None:
        device = link.authenticate_bearer(server.store, ws.headers.get("authorization"))
        if device is None:
            # Refused before the upgrade, as the Rust server does (401).
            try:
                await ws.send_denial_response(_error(401, "unauthorized"))
            except Exception:
                with contextlib.suppress(Exception):
                    await ws.close(code=CLOSE_UNAUTHORIZED)
            return
        await ws.accept()
        try:
            hello = json.loads(
                await asyncio.wait_for(ws.receive_text(), HELLO_TIMEOUT_S)
            )
        except (TimeoutError, ValueError, WebSocketDisconnect, RuntimeError):
            hello = None
        if (
            not isinstance(hello, dict)
            or hello.get("type") != "hello"
            or hello.get("deviceId") != device.deviceId
        ):
            with contextlib.suppress(Exception):
                await ws.close(code=CLOSE_UNAUTHORIZED, reason="hello required")
            return
        client = {
            "deviceId": device.deviceId,
            "name": str(hello.get("name") or device.name),
            "platform": str(hello.get("platform") or device.platform),
            "appVersion": str(hello.get("appVersion") or ""),
            "connectedMs": link.now_ms(),
        }
        features = hello.get("features")
        if isinstance(features, list) and link_permissions.FEATURE in features:
            client["knowsPermissions"] = True
        # One connection per device: the newer one takes over.
        try:
            replaced = server.register_client(
                device.deviceId, ws, client, device.apiKey
            )
        except LookupError:  # unpaired, or paired again, before its hello
            with contextlib.suppress(Exception):
                await ws.close(code=CLOSE_UNAUTHORIZED, reason="revoked")
            return
        if replaced is not None:
            with contextlib.suppress(Exception):
                await replaced.close(code=CLOSE_REPLACED, reason="replaced")
        server.store.touch(device.deviceId)
        try:
            welcome = {
                "type": "welcome",
                "serverId": server.store.server_id,
                "name": server.name,
                "protocol": link.PROTOCOL,
            }
            if client.get("knowsPermissions"):
                granted = server.store.permissions(device.deviceId)
                welcome["permissions"] = granted["permissions"]
            await ws.send_text(json.dumps(server.announce(welcome)))
            # The phone is a Connect device from here on, and is sent the
            # player's state at once (link_desktop_host.dart).
            # Another computer running Mornye says so (link_peers.py).
            kind = "mornye" if hello.get("kind") == "mornye" else "phone"
            await run_in_threadpool(
                server.connect.phone_connected,
                device.deviceId,
                str(client["name"]),
                kind,
            )
            while True:
                text = await ws.receive_text()
                server.store.touch(device.deviceId)
                try:
                    message = json.loads(text)
                except ValueError:
                    continue
                if not isinstance(message, dict):
                    continue
                kind = str(message.get("type") or "")
                refused = server.store.refusal(
                    device.deviceId, link_permissions.FRAMES.get(kind)
                )
                if refused:
                    server.tell(
                        device.deviceId,
                        {"type": "refused", "about": kind, "permission": refused},
                    )
                    continue
                await run_in_threadpool(
                    server.connect.phone_message, device.deviceId, message
                )
        except (WebSocketDisconnect, RuntimeError):
            pass
        finally:
            server.unregister_client(device.deviceId, ws)
            if device.deviceId not in server.clients:
                await run_in_threadpool(
                    server.connect.phone_disconnected, device.deviceId
                )

    @app.api_route("/mornye/v1/{op:path}", methods=["GET", "POST", "PUT"])
    async def forward(request: Request, op: str) -> JSONResponse:
        device = link.authenticate_bearer(
            server.store, request.headers.get("authorization")
        )
        if device is None:
            return _error(401, "unauthorized")
        if op in ("info", "pair", "ws"):
            return _error(405, "method_not_allowed")
        server.store.touch(device.deviceId)
        from ..core.connect.model import CommandError

        method = request.method

        def forbidden(body: dict[str, Any] | None = None) -> JSONResponse | None:
            need = link_permissions.for_op(
                op, method, request.query_params.get("for", ""), body
            )
            own = op in link_permissions.OWN_QUEUE
            refused = server.store.refusal(device.deviceId, need, own_queue=own)
            if refused is None:
                return None
            return JSONResponse(link_permissions.forbidden(refused), status_code=403)

        # Before the body is read; again after it, which may decide.
        if refusal := forbidden():
            return refusal
        try:
            if method == "PUT" and op.startswith("files/"):
                return await _receive_file(server, request, op.removeprefix("files/"))
            if method == "GET":
                args: dict[str, Any] = dict(request.query_params)
            else:
                try:
                    raw = await read_body(request, MAX_BODY)
                except BodyTooLarge:
                    return _error(413, "too_large")
                try:
                    args = json.loads(raw) if raw.strip() else {}
                except ValueError:
                    return _error(400, "invalid", "The body must be a JSON object")
                if not isinstance(args, dict):
                    return _error(400, "invalid", "The body must be a JSON object")
                if refusal := forbidden(args):
                    return refusal
            args["_method"] = method
            result = await run_in_threadpool(
                server.connect.op, op, method, args, device.deviceId
            )
            return JSONResponse(result)
        except CommandError as exc:
            return _error(_STATUS.get(exc.code, 500), exc.code, exc.message)
        except Exception:
            logger.warning("[link] %s %s failed", method, op, exc_info=True)
            return _error(503, "unavailable", "Something went wrong on this computer")

    # -- `mornye link ...` from a terminal on this machine ---------------------
    # Not part of the phone's protocol: the token is in control.json, which
    # only this user can read (link_server.CONTROL_FILE).

    @app.api_route("/mornye/local/{action:path}", methods=["GET", "POST"])
    async def local(request: Request, action: str) -> JSONResponse:
        from ..link_server import CONTROL_HEADER

        if not server.control_allowed(
            request.headers.get(CONTROL_HEADER), _socket_peer(request)
        ):
            return _error(401, "unauthorized")
        body = await _json_body(request) if request.method == "POST" else {}
        if body is None:
            return _error(400, "invalid", "The body must be a JSON object")
        if (request.method, action) == ("GET", "status"):
            return JSONResponse(server.status())
        if (request.method, action) == ("POST", "pair"):
            return JSONResponse(await run_in_threadpool(server.begin_pairing))
        if (request.method, action) == ("POST", "pair/end"):
            return JSONResponse(server.end_pairing())
        if (request.method, action) == ("POST", "revoke"):
            device_id = str(body.get("deviceId") or "")
            if not any(d.deviceId == device_id for d in server.store.devices()):
                return _error(404, "not_found", "No paired device has that id")
            return JSONResponse(await run_in_threadpool(server.revoke, device_id))
        if (request.method, action) == ("POST", "answer"):
            request_id = str(body.get("requestId") or "")
            waiting = server.pair_requests.pending()
            if not any(r.get("id") == request_id for r in waiting):
                return _error(404, "not_found", "No device is waiting with that id")
            return JSONResponse(
                await run_in_threadpool(
                    server.answer_request, request_id, bool(body.get("allow"))
                )
            )
        return _error(404, "not_found")

    @app.api_route("/{path:path}", methods=["GET", "POST", "PUT", "DELETE"])
    async def not_found(path: str) -> JSONResponse:
        return _error(404, "not_found")

    return app


__all__ = ["build_link_app"]
