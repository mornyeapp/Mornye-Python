"""Mornye Link's per-device permissions (core/link_permissions.py) and where
they are asked: HTTP, Subsonic, the socket, pushes and what is under way."""

from __future__ import annotations

import ast
import contextlib
import json
import socket
import ssl
import threading
import xml.etree.ElementTree as ET
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient

from mornye import link_server, webapp
from mornye.api_mixins.link import LinkMixin
from mornye.core import link, link_permissions, replaygain, subsonic
from mornye.core.connect import link_direct, link_transfers
from mornye.core.connect.hub import get_connect_hub
from mornye.core.connect.link_library_jobs import LinkLibraryJobs
from mornye.core.connect.model import CommandError
from mornye.link_server import LinkServer
from mornye.webapi import link as webapi_link
from mornye.webapi.link import build_link_app

from tests.link_phone import pair_with_pin
from tests import test_link_file_transfers as file_transfers
from tests.test_link_file_transfers import Phone, fid, offered, row, until
from tests.test_link_library_jobs import LIBRARY

#: The live server with its library (test_link_file_transfers.py).
host = file_transfers.host
ROOT = Path(__file__).resolve().parents[1] / "mornye"
ALL_NAMES = link_permissions.PERMISSIONS
#: Each permission alone, with what it needs.
GRANTS = {
    "player": {"player"},
    "catalog": {"catalog"},
    "stream": {"catalog", "stream"},
    "transfers": {"catalog", "stream", "transfers"},
    "collections": {"catalog", "collections"},
    "settings": {"settings"},
    "files": {"catalog", "files"},
    "relay": {"player", "relay"},
}


def narrow(server: LinkServer, device_id: str, names) -> None:
    server.set_permissions(device_id, {p: p in names for p in ALL_NAMES})


# -- completeness: whatever the code handles is declared ----------------------


def _tree(path: Path) -> ast.Module:
    return ast.parse(path.read_text("utf-8"))


def _host_modules():
    """The host side's connect modules; link_peers.py is the client side."""
    for path in sorted((ROOT / "core" / "connect").glob("link_*.py")):
        if path.name != "link_peers.py":
            yield path, _tree(path)


def _strings(node: ast.AST) -> list[str]:
    if isinstance(node, (ast.Tuple, ast.List, ast.Set)):
        return [s for item in node.elts for s in _strings(item)]
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return [node.value]
    return []


def _compared(tree: ast.AST, matches) -> set[str]:
    """The strings compared with an expression that ``matches``."""
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Compare):
            sides = [node.left, *node.comparators]
            if any(matches(side) for side in sides):
                found.update(s for side in sides for s in _strings(side))
    return found


def _functions(tree: ast.AST, *names: str):
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if node.name in names:
                yield node


@pytest.fixture()
def srv(tmp_path: Path):
    """A server that is not listening."""
    server = LinkServer(tmp_path / "link", bind="127.0.0.1", advertise=False)
    yield server
    server.connect.close()


def test_every_routed_op_is_declared(srv):
    routes = srv.connect.router._routes
    assert {("state", "GET"), ("library/jobs", "POST"), ("open", "POST")} <= set(routes)
    for op, method in routes:
        assert link_permissions.for_op(op, method, body={}) is not None, op


def test_every_op_of_a_prefix_is_declared(srv):
    prefixes = {prefix for prefix, _ in srv.connect.router._prefixes}
    # A new prefix needs its ops walked below.
    assert prefixes == {"downloads", "transfers", "playlists", "phone", "preferences"}

    def op_name(value: str) -> bool:
        return value.split("/")[0] in prefixes

    found: set[str] = set()
    for _path, tree in _host_modules():
        found |= _compared(
            tree, lambda side: isinstance(side, ast.Name) and side.id == "op"
        )
        for node in ast.walk(tree):
            if isinstance(node, ast.Dict):
                for key in node.keys:
                    # OPS keys, and the (op, method) tables.
                    if isinstance(key, ast.Tuple):
                        key = key.elts[0]
                    found.update(_strings(key) if key is not None else [])
    ops = {value for value in found if op_name(value) and "/" in value}
    ops |= {value for value in found if value in ("playlists", "preferences")}
    assert {
        "transfers/offer",
        "phone/catalog",
        "phone/covers",
        "playlists/delete",
        "preferences",
        "preferences/app",
    } <= ops
    for op in ops:
        assert link_permissions.for_op(op, "POST", body={}) is not None, op

    from mornye.core.connect.link_bridge import DOWNLOAD_JOB_ACTIONS

    assert "pause" in DOWNLOAD_JOB_ACTIONS
    for action in DOWNLOAD_JOB_ACTIONS:
        assert link_permissions.for_op(f"downloads/j/{action}", "POST") is not None


def test_every_explicit_route_is_declared(srv):
    ops = {
        route.path.removeprefix("/mornye/v1/")
        for route in build_link_app(srv).routes
        if getattr(route, "path", "").startswith("/mornye/v1/")
    } - {"{op:path}"}
    assert {"info", "ws", "pair/start", "pair/wait"} <= ops
    for op in ops:
        assert link_permissions.for_op(op, "POST") is not None, op
    # What `forward` itself takes by its beginning.
    (forward,) = _functions(_tree(ROOT / "webapi" / "link.py"), "forward")
    starts = {
        s
        for node in ast.walk(forward)
        if isinstance(node, ast.Call) and getattr(node.func, "attr", "") == "startswith"
        for s in _strings(node.args[0])
    }
    assert starts == {"files/"}
    assert link_permissions.for_op("files/x", "PUT") is not None


def test_every_subsonic_method_is_declared():
    tree = _tree(ROOT / "webapi" / "subsonic.py")
    handlers = ("_system", "_browse", "_lists", "_annotate", "_lyrics", "_media")
    methods: set[str] = set()
    for function in _functions(tree, *handlers, "rest"):
        methods |= _compared(
            function, lambda side: isinstance(side, ast.Name) and side.id == "name"
        )
    for node in ast.walk(tree):
        if isinstance(node, ast.AnnAssign) and getattr(node.target, "id", "") == (
            "_EMPTY"
        ):
            methods.update(s for key in node.value.keys for s in _strings(key))
    assert {"ping", "stream", "search2", "setRating", "getShares"} <= methods
    assert len(methods) > 40
    assert methods - set(link_permissions.SUBSONIC) == set()


def test_every_incoming_frame_is_declared():
    def is_type(side: ast.AST) -> bool:
        if isinstance(side, ast.Name):
            return side.id == "kind"
        return isinstance(side, ast.Call) and ast.unparse(side) == (
            "message.get('type')"
        )

    frames: set[str] = set()
    for _path, tree in _host_modules():
        for function in _functions(tree, "phone_message", "on_message"):
            frames |= _compared(function, is_type)
    assert {
        "player.state",
        "downloads.subscribe",
        "library.jobs",
        "files.sending",
        "files.deleted",
        "transfers.cancel",
        "lyrics.translation.request",
    } <= frames
    assert frames - set(link_permissions.FRAMES) == set()


#: ``"type"`` values that are not constants, and the frames they stand for.
COMPUTED_PUSHES = {
    "f'{prefix}.changed'": ("downloads.changed", "downloads.jobs.changed"),
    "f'{prefix}.delta'": ("downloads.delta", "downloads.jobs.delta"),
    "event": ("collections.changed",),
}


def test_every_pushed_frame_is_declared():
    modules = list(_host_modules())
    for path in (ROOT / "link_server.py", ROOT / "webapi" / "link.py"):
        modules.append((path, _tree(path)))
    frames: set[str] = set()
    computed: set[str] = set()
    for _path, tree in modules:
        constants = {
            target.id: node.value.value
            for node in tree.body
            if isinstance(node, ast.Assign) and isinstance(node.value, ast.Constant)
            for target in node.targets
            if isinstance(target, ast.Name)
        }
        for node in ast.walk(tree):
            if not isinstance(node, ast.Dict):
                continue
            for key, value in zip(node.keys, node.values, strict=True):
                if key is None or _strings(key) != ["type"]:
                    continue
                if _strings(value):
                    frames.update(_strings(value))
                elif isinstance(value, ast.Name) and value.id in constants:
                    frames.add(constants[value.id])
                else:
                    computed.add(ast.unparse(value))
    frames -= {"websocket.close"}  # ASGI's own message, not a frame
    assert {
        "welcome",
        "player.state",
        "devices",
        "preferences.changed",
        "transfers.offer",
        "library.job",
        "refused",
        "permissions",
    } <= frames
    assert computed == set(COMPUTED_PUSHES)
    frames.update(name for names in COMPUTED_PUSHES.values() for name in names)
    assert frames - set(link_permissions.PUSHES) == set()


# -- the model ----------------------------------------------------------------


def test_the_wire_names_in_order():
    assert ALL_NAMES == (
        "player",
        "catalog",
        "stream",
        "transfers",
        "collections",
        "settings",
        "files",
        "relay",
    )


@pytest.mark.parametrize(
    "chosen,in_force",
    [
        ([], []),
        (ALL_NAMES, list(ALL_NAMES)),
        (["relay", "player"], ["player", "relay"]),
        (["relay", "stream", "transfers", "collections", "files"], []),
        (["transfers", "catalog"], ["catalog"]),
        (["transfers", "stream"], []),
        (["files", "stream", "catalog"], ["catalog", "stream", "files"]),
    ],
)
def test_effective(chosen, in_force):
    assert link_permissions.effective(chosen) == in_force


def test_refusal():
    refusal = link_permissions.refusal
    for need in (None, ("files",), ()):
        assert refusal(None, need) is None  # never narrowed
    assert refusal([], ()) is None
    assert refusal(ALL_NAMES, None) == "all"
    assert refusal(["catalog"], ("files",)) == "files"
    assert refusal(["files"], ("files",)) == "files"  # catalog is off
    assert refusal(["catalog", "files"], ("files",)) is None
    either = link_permissions.PLAYER_OR_COPY
    assert refusal(["player"], either) is None
    assert refusal([], either) == "all"


def test_a_requirement_off_keeps_the_choice_but_not_in_force(srv):
    srv.store.upsert("a", "A", "android")
    narrow(srv, "a", {"files", "stream"})
    assert srv.store.permissions("a") == {
        "permissions": [],
        "chosen": ["stream", "files", "relay"],  # relay has no switch
    }
    srv.set_permissions("a", {"catalog": True, "relay": False})
    assert srv.store.permissions("a") == {
        "permissions": ["catalog", "stream", "files"],
        "chosen": ["catalog", "stream", "files", "relay"],
    }
    (device,) = srv.status()["devices"]
    assert device["permissions"] == ["catalog", "stream", "files"]
    assert device["chosen"] == ["catalog", "stream", "files", "relay"]


def test_everything_on_has_no_entry(srv):
    path = srv.dir / link.PERMISSIONS_FILE
    srv.store.upsert("a", "A", "android")
    assert srv.store.permissions("a")["permissions"] == list(ALL_NAMES)
    assert not path.exists()
    srv.set_permissions("a", {"files": False})
    names = [p for p in ALL_NAMES if p != "files"]
    assert json.loads(path.read_text()) == {"version": 1, "devices": {"a": names}}
    srv.set_permissions("a", {"files": True})
    assert json.loads(path.read_text()) == {"version": 1, "devices": {}}
    assert srv.store.refusal("a", None) is None
    assert srv.store.refusal("nobody", ()) == "all"


# -- HTTP ---------------------------------------------------------------------


@pytest.fixture()
def web(srv, monkeypatch):
    """The routes over a paired device, nothing behind them run."""

    async def received(_server, _request, _name):
        return webapi_link.JSONResponse({})

    monkeypatch.setattr(srv.connect, "op", lambda *_args: {})
    monkeypatch.setattr(webapi_link, "_receive_file", received)
    monkeypatch.setattr(subsonic, "start_scan", lambda *_args, **_kwargs: None)
    key = srv.store.upsert("phone-1", "Pixel", "android").apiKey
    client = TestClient(build_link_app(srv), client=("127.0.0.1", 45000))
    client.headers["Authorization"] = f"Bearer {key}"
    return SimpleNamespace(server=srv, client=client, key=key)


#: method, op, the permission it takes.
HTTP = [
    ("GET", "state", "player"),
    ("POST", "command", "player"),
    ("GET", "devices", "player"),
    ("POST", "together/start", "player"),
    ("GET", "subsonic/getPlayQueue", "player"),
    ("PUT", "files/x?for=player", "player"),
    ("POST", "resolve", "catalog"),
    ("GET", "downloads", "transfers"),
    ("POST", "downloads/j1/pause", "transfers"),
    ("POST", "open", "transfers"),
    ("POST", "transfers/offer", "transfers"),
    ("POST", "phone/catalog", "transfers"),
    ("POST", "phone/covers", "transfers"),
    ("PUT", "files/x?for=transfers", "transfers"),
    ("GET", "collections", "collections"),
    ("POST", "history", "collections"),
    ("GET", "playlists/get", "collections"),
    ("POST", "subsonic/star", "collections"),
    ("POST", "preferences", "settings"),
    ("POST", "preferences/profile", "settings"),
    ("POST", "library/jobs", "files"),
]


def _call(web, method: str, path: str, body: dict | None = None):
    content = None if method == "GET" else json.dumps(body or {})
    return web.client.request(method, f"/mornye/v1/{path}", content=content)


def _expect(response, permission: str | None, path: str):
    if permission is None:
        assert response.status_code == 200, (path, response.text)
        return
    assert response.status_code == 403, (path, response.text)
    body = response.json()
    assert (body["error"], body["permission"]) == ("forbidden", permission), path
    assert isinstance(body["message"], str) and body["message"]


@pytest.mark.parametrize("name", GRANTS)
def test_each_permission_alone_over_http(web, name):
    granted = GRANTS[name]
    narrow(web.server, "phone-1", granted)
    for method, path, needed in HTTP:
        _expect(_call(web, method, path), None if needed in granted else needed, path)
    either = None if granted & {"player", "transfers"} else "all"
    for path in ("files/x", "files/x?for=other"):
        _expect(_call(web, "PUT", path), either, path)
    for method in ("GET", "POST", "PUT"):
        _expect(_call(web, method, "made/up"), "all", "made/up")
    assert web.client.get("/mornye/v1/info").status_code == 200
    _expect(_call(web, "GET", "library/jobs"), None, "library/jobs")
    _expect(_call(web, "POST", "library/jobs", {"cancel": True}), None, "cancel")


def test_a_never_narrowed_device_is_refused_nothing(web):
    for method, path, _needed in [*HTTP, ("GET", "made/up", None)]:
        _expect(_call(web, method, path), None, path)


# -- Subsonic -----------------------------------------------------------------

#: method, query, the permission it takes.
REST = [
    ("ping", {}, None),
    ("getArtists", {}, "catalog"),
    ("getAlbumList2", {"type": "newest"}, "catalog"),
    ("getCoverArt", {"id": "x"}, "catalog"),
    ("search3", {"query": "a"}, "catalog"),
    ("getPodcasts", {}, "catalog"),
    ("stream", {"id": "x"}, "stream"),
    ("download", {"id": "x"}, "stream"),
    ("getAlbumList", {"type": "starred"}, "collections"),
    ("getAlbumList2", {"type": "starred"}, "collections"),
    ("getPlaylists", {}, "collections"),
    ("star", {}, "collections"),
    ("setRating", {}, "collections"),
    ("scrobble", {}, "collections"),
    ("getPlayQueue", {}, "player"),
    ("savePlayQueue", {}, "player"),
]
FILE_METHODS = ("stream", "download", "getCoverArt")


def _rest(web, verb: str, method: str, params: dict, fmt: str):
    """The answer and its Subsonic error, None when there is none."""
    sent = {**params, "apiKey": web.key, "f": fmt}
    kwargs = {"params": sent} if verb == "GET" else {"data": sent}
    response = web.client.request(verb, f"/rest/{method}", **kwargs)
    kind = response.headers.get("content-type", "")
    if "json" in kind:
        return response, response.json()["subsonic-response"].get("error")
    if "xml" not in kind or "subsonic-response" not in response.text:
        return response, None
    error = ET.fromstring(response.content).find("{http://subsonic.org/restapi}error")
    if error is None:
        return response, None
    return response, {**error.attrib, "code": int(error.attrib["code"])}


@pytest.mark.parametrize("fmt", ["json", "xml"])
@pytest.mark.parametrize("name", GRANTS)
def test_each_permission_alone_over_subsonic(web, name, fmt):
    granted = GRANTS[name]
    narrow(web.server, "phone-1", granted)
    for method, params, needed in [*REST, ("madeUp", {}, "all")]:
        for verb, path in (("GET", method), ("POST", f"{method}.view")):
            response, error = _rest(web, verb, path, params, fmt)
            where = (verb, path, params, error)
            if needed is None or needed in granted:
                assert not error or error["code"] != 50, where
                assert response.status_code != 403, where
                continue
            assert error and (error["code"], error["permission"]) == (50, needed), where
            status = 403 if method in FILE_METHODS else 200
            assert response.status_code == status, where


def test_subsonic_refuses_a_never_narrowed_device_nothing(web):
    for method, params, _needed in [*REST, ("madeUp", {}, None)]:
        response, error = _rest(web, "GET", method, params, "json")
        assert not error or error["code"] != 50, method
        assert response.status_code != 403, method


# -- the socket ---------------------------------------------------------------


class SocketPhone(Phone):
    """One whose ``hello`` names the permissions feature, and that keeps the
    welcome."""

    hello: dict = {"features": ["permissions"]}

    def connect(self) -> None:
        self.ws = _open(self.server, self.bearer)
        self.ws.send(
            json.dumps(
                {
                    "type": "hello",
                    "deviceId": self.device_id,
                    "name": "Pixel",
                    **self.hello,
                }
            )
        )
        self.welcome = json.loads(self.ws.recv(timeout=5))
        threading.Thread(target=self._read, args=(self.ws,), daemon=True).start()
        until(lambda: get_connect_hub(None).device(f"phone:{self.device_id}"))

    def of(self, kind: str) -> list[dict]:
        return [f for f in list(self.frames) if f["type"] == kind]


class OldPhone(SocketPhone):
    hello: dict = {}


def _open(server: LinkServer, bearer: dict):
    from websockets.sync.client import connect

    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    url = f"wss://127.0.0.1:{server.port}/mornye/v1/ws"
    # As in Phone.connect, a loopback handshake can hang; at times twice.
    for _ in range(3):
        with contextlib.suppress(TimeoutError):
            return connect(url, ssl=ctx, additional_headers=bearer, open_timeout=3)
    return connect(url, ssl=ctx, additional_headers=bearer, open_timeout=3)


@pytest.fixture()
def phones(host):
    made: list[SocketPhone] = []

    def make(kind=SocketPhone, device_id: str = "phone-1") -> SocketPhone:
        made.append(kind(host.server, device_id))
        return made[-1]

    yield make
    for phone in made:
        phone.close()
        phone.http.close()


#: A frame from the device, the permission it takes.
FRAMES = {
    "player.state": None,
    "files.sending": None,
    "transfers.cancel": None,
    "together.state": "player",
    "together.action": "player",
    "lyrics.translation.request": "catalog",
    "downloads.subscribe": "transfers",
    "collections.changed": "collections",
    "preferences.changed": "settings",
    "library.jobs": "files",
    "made.up": "all",
}

#: A frame to the device, the permission it takes.
PUSHES = {
    "command": None,
    "files.request": None,
    "transfers.offer": None,
    "library.job": None,
    "player.state": "player",
    "devices": "player",
    "together.state": "player",
    "catalog.changed": "catalog",
    "downloads.changed": "transfers",
    "downloads.jobs.delta": "transfers",
    "collections.changed": "collections",
    "playlists.changed": "collections",
    "preferences.changed": "settings",
    "made.up": "all",
}


def _dispatched(host, monkeypatch) -> list[str]:
    got: list[str] = []
    monkeypatch.setattr(
        host.connect,
        "phone_message",
        lambda _device, message: got.append(message["type"]),
    )
    return got


def _send_all(phone, got: list[str]) -> None:
    for kind in FRAMES:
        phone.say({"type": kind})
    phone.say({"type": "command.result"})  # nothing is needed: the last one
    until(lambda: "command.result" in got)


def _pushed(host, phone) -> set[str]:
    for kind in PUSHES:
        host.server._send_frame(
            phone.device_id, {"type": kind, "probe": 1, "name": "n"}
        )
    last = {"type": "transfers.cancel", "probe": "end"}
    host.server._send_frame(phone.device_id, last)
    until(lambda: any(f.get("probe") == "end" for f in list(phone.frames)))
    return {f["type"] for f in list(phone.frames) if f.get("probe") == 1}


@pytest.mark.parametrize("name", GRANTS)
def test_each_permission_alone_on_the_socket(host, phones, monkeypatch, name):
    phone = phones()
    granted = GRANTS[name]
    narrow(host.server, "phone-1", granted)
    got = _dispatched(host, monkeypatch)
    _send_all(phone, got)
    allowed = {k for k, need in FRAMES.items() if need is None or need in granted}
    assert set(got) == allowed | {"command.result"}
    refused = {k: need for k, need in FRAMES.items() if k not in allowed}
    until(lambda: len(phone.of("refused")) == len(refused))
    assert {f["about"]: f["permission"] for f in phone.of("refused")} == refused
    assert _pushed(host, phone) == {
        k for k, need in PUSHES.items() if need is None or need in granted
    }


def test_the_socket_refuses_a_never_narrowed_device_nothing(host, phones, monkeypatch):
    phone = phones()
    got = _dispatched(host, monkeypatch)
    _send_all(phone, got)
    assert set(got) == set(FRAMES) | {"command.result"}
    assert _pushed(host, phone) == set(PUSHES)
    assert not phone.of("refused")


def test_a_knowing_app_is_told_its_permissions(host, phones):
    phone = phones()
    assert phone.welcome["permissions"] == list(ALL_NAMES)
    narrow(host.server, "phone-1", {"catalog", "stream"})
    until(lambda: phone.of("permissions"))
    assert phone.of("permissions")[0]["permissions"] == ["catalog", "stream"]
    host.server.set_permissions("phone-1", {"player": True})
    until(lambda: len(phone.of("permissions")) == 2)
    now = ["player", "catalog", "stream", "relay"]
    assert phone.of("permissions")[1]["permissions"] == now


def test_an_older_app_hears_none_of_the_three(host, phones, monkeypatch):
    phone = phones(OldPhone)
    assert "permissions" not in phone.welcome
    narrow(host.server, "phone-1", set())
    got = _dispatched(host, monkeypatch)
    _send_all(phone, got)
    assert set(got) == {k for k, need in FRAMES.items() if need is None} | {
        "command.result"
    }
    _pushed(host, phone)
    assert not phone.of("refused") and not phone.of("permissions")


# -- refused before the body is read ------------------------------------------


def _head(
    server: LinkServer, key: str, method: str, path: str, timeout: float
) -> bytes:
    """The status line of a request whose body never comes."""
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    raw = socket.create_connection(("127.0.0.1", server.port), timeout=timeout)
    with ctx.wrap_socket(raw) as tls:
        tls.sendall(
            f"{method} /mornye/v1/{path} HTTP/1.1\r\nHost: x\r\n"
            f"Authorization: Bearer {key}\r\nContent-Type: application/json\r\n"
            "Content-Length: 1000000\r\n\r\n".encode()
        )
        return tls.recv(4096).split(b"\r\n", 1)[0]


@pytest.mark.parametrize(
    "method,path",
    [
        ("POST", "command"),
        ("POST", "preferences"),
        ("POST", "made/up"),
        ("PUT", f"files/{'0' * 32}.webm"),
        ("PUT", f"files/{'0' * 32}.webm?for=transfers"),
    ],
)
def test_refused_before_the_body_is_read(host, method, path):
    record = host.server.store.upsert("phone-1", "Pixel", "android")
    narrow(host.server, "phone-1", set())
    status = _head(host.server, record.apiKey, method, path, 3)
    assert status.split()[1] == b"403", status


def test_an_allowed_request_waits_for_its_body(host):
    """The control for the test above."""
    record = host.server.store.upsert("phone-1", "Pixel", "android")
    with pytest.raises(TimeoutError):
        _head(host.server, record.apiKey, "POST", "command", 0.3)


# -- what is saved ------------------------------------------------------------


def test_a_device_paired_before_keeps_full_access(tmp_path):
    device = {
        "deviceId": "old",
        "name": "Pixel",
        "platform": "android",
        "apiKey": "k" * 43,
        "pairedMs": 1,
        "lastSeenMs": None,
    }
    (tmp_path / link.DEVICES_FILE).write_text(json.dumps({"devices": [device]}))
    store = link.LinkStore(tmp_path)
    assert store.permissions("old")["permissions"] == list(ALL_NAMES)
    assert store.refusal("old", None) is None
    assert not (tmp_path / link.PERMISSIONS_FILE).exists()


def _two_devices(directory: Path) -> Path:
    store = link.LinkStore(directory)
    for device_id in ("a", "b", "c"):
        store.upsert(device_id, device_id, "android")
    return directory / link.PERMISSIONS_FILE


def _chosen(directory: Path) -> dict[str, list[str]]:
    store = link.LinkStore(directory)
    return {d: store.permissions(d)["chosen"] for d in ("a", "b", "c")}


@pytest.mark.parametrize(
    "damaged",
    [
        b"not json",
        b"\xff\xfe\x00",
        b"[]",
        b'"x"',
        b'{"version":1}',
        b'{"version":1,"devices":[]}',
        b'{"version":1,"devices":null}',
        b"[" * 100_000,
    ],
)
def test_a_damaged_file_narrows_everyone_to_nothing(tmp_path, damaged):
    path = _two_devices(tmp_path)
    path.write_bytes(damaged)
    nothing = {"a": [], "b": [], "c": []}
    assert _chosen(tmp_path) == nothing
    assert path.with_name(path.name + ".bad").read_bytes() == damaged
    assert _chosen(tmp_path) == nothing


def test_one_bad_entry_narrows_only_its_device(tmp_path):
    path = _two_devices(tmp_path)
    path.write_text('{"version":1,"devices":{"a":"player","b":["player",1]}}')
    assert _chosen(tmp_path) == {"a": [], "b": [], "c": list(ALL_NAMES)}


def test_an_unreadable_file_narrows_too(tmp_path):
    _two_devices(tmp_path).mkdir()
    assert _chosen(tmp_path) == {"a": [], "b": [], "c": []}


def _api(monkeypatch, server: LinkServer) -> LinkMixin:
    monkeypatch.setattr(link_server, "get_link_server", lambda *_args: server)
    api = LinkMixin()
    api.log = lambda *_args: None
    return api


def test_a_failed_save_changes_nothing(srv, monkeypatch):
    srv.store.upsert("a", "A", "android")
    srv.set_permissions("a", {"files": False})
    before = srv.store.permissions("a")

    def fail(*_args):
        raise OSError("disk full")

    monkeypatch.setattr(link, "write_private", fail)
    with pytest.raises(OSError):
        srv.set_permissions("a", {"player": False})
    result = _api(monkeypatch, srv).link_set_permissions("a", {"player": False})
    assert result["error"]
    assert srv.store.permissions("a") == before


def test_pairing_again_keeps_the_narrowing_and_unpairing_drops_it(srv):
    path = srv.dir / link.PERMISSIONS_FILE
    first = srv.pair_device("a", "A", "android")
    srv.set_permissions("a", {"files": False})
    chosen = srv.store.permissions("a")
    assert srv.pair_device("a", "A2", "android").apiKey != first.apiKey
    assert srv.store.permissions("a") == chosen
    srv.revoke("a")
    assert json.loads(path.read_text())["devices"] == {}
    srv.pair_device("a", "A", "android")
    assert srv.store.permissions("a")["chosen"] == list(ALL_NAMES)


# -- the settings page --------------------------------------------------------


def test_the_method_is_an_admin_only_web_method():
    assert "link_set_permissions" in webapp.ALLOWED_METHODS
    assert "link_set_permissions" in webapp.LINK_ADMIN_METHODS
    shim = (ROOT / "frontend" / "web-shim.js").read_text("utf-8")
    assert "'link_set_permissions'" in shim


def test_only_an_admin_may_set_permissions(srv, tmp_path, monkeypatch):
    from mornye.core import web_users

    monkeypatch.setattr(web_users, "USERS_FILE", tmp_path / "web_users.json")
    web_users.create_user("alice", "alice-password", role="admin")
    web_users.create_user("bob", "bob-password")
    monkeypatch.setattr(link_server, "get_link_server", lambda *_args: srv)
    srv.store.upsert("a", "A", "android")
    app = webapp.create_app(multiuser=True)
    statuses = {}
    for name in ("bob", "alice"):
        client = TestClient(app)
        login = {"username": name, "password": f"{name}-password"}
        assert client.post("/api/auth/login", json=login).status_code == 200
        reply = client.post("/api/link_set_permissions", json=["a", {"files": False}])
        statuses[name] = reply.status_code
        chosen = srv.store.permissions("a")["chosen"]
        assert ("files" in chosen) == (name == "bob")
    assert statuses == {"bob": 404, "alice": 200}


@pytest.mark.parametrize(
    "changes",
    [
        {"nope": True},
        {"player": False, "nope": True},
        {"files": 0},
        {"files": "false"},
        {"files": None},
        [],
        None,
        "files",
    ],
)
def test_unknown_names_and_values_change_nothing(srv, monkeypatch, changes):
    srv.store.upsert("a", "A", "android")
    result = _api(monkeypatch, srv).link_set_permissions("a", changes)
    assert result["error"]
    assert srv.store.permissions("a")["chosen"] == list(ALL_NAMES)
    assert not (srv.dir / link.PERMISSIONS_FILE).exists()


def test_the_method_answers_the_status(srv, monkeypatch):
    srv.store.upsert("a", "A", "android")
    result = _api(monkeypatch, srv).link_set_permissions("a", {"files": False})
    (device,) = result["devices"]
    assert "files" not in device["chosen"] and "files" not in device["permissions"]


# -- at once, also for what is under way ---------------------------------------


def test_a_change_applies_at_once_over_http(host, phones):
    phone = phones()

    def state() -> int:
        return phone.http.get(f"{phone.base}/state", headers=phone.bearer).status_code

    assert state() == 200
    host.server.set_permissions("phone-1", {"player": False})
    assert state() == 403
    host.server.set_permissions("phone-1", {"player": True})
    assert state() == 200


def test_the_player_is_withheld_and_sent_whole_again(host, phones):
    phone = phones()
    until(lambda: phone.of("player.state"))
    host.server.set_permissions("phone-1", {"player": False})
    until(lambda: phone.of("permissions"))
    phone.frames.clear()
    host.connect.push(force=True)
    host.connect.push_devices()
    host.server._send_frame("phone-1", {"type": "command", "probe": 1})
    until(lambda: phone.of("command"))
    assert not phone.of("player.state") and not phone.of("devices")
    host.server.set_permissions("phone-1", {"player": True})
    until(lambda: phone.of("player.state") and phone.of("devices"))
    assert "playing" in phone.of("player.state")[0]["state"]


def test_downloads_come_whole_again_after_a_gap(host, phones, monkeypatch):
    flat = [{"id": "1", "n": 0}]
    jobs = [{"id": "j", "n": 0}]
    monkeypatch.setattr(host.connect, "accept_downloads", lambda: True)
    monkeypatch.setattr(
        host.connect, "_download_snapshot", lambda _owner: {"items": list(flat)}
    )
    monkeypatch.setattr(
        host.connect, "_download_jobs_snapshot", lambda _owner: {"jobs": list(jobs)}
    )
    plain = phones()
    whole = phones(device_id="phone-2")
    plain.say({"type": "downloads.subscribe"})
    whole.say({"type": "downloads.subscribe", "jobs": 1})
    until(lambda: plain.of("downloads.changed"))
    until(lambda: whole.of("downloads.jobs.changed"))
    for phone in (plain, whole):
        narrow(host.server, phone.device_id, set())
        until(lambda p=phone: p.of("permissions"))
        phone.frames.clear()
    flat.append({"id": "2", "n": 0})
    jobs.append({"id": "k", "n": 0})
    host.connect._send_download_snapshot()
    for phone in (plain, whole):
        narrow(host.server, phone.device_id, set(ALL_NAMES))
    until(lambda: plain.of("downloads.changed"))
    until(lambda: whole.of("downloads.jobs.changed"))
    assert plain.of("downloads.changed")[0]["items"] == flat
    assert whole.of("downloads.jobs.changed")[0]["jobs"] == jobs
    assert not plain.of("downloads.delta") and not whole.of("downloads.jobs.delta")


def test_losing_player_ends_play_together(host, phones):
    phones()
    together = host.connect.together
    together._session, together._device_id, together._role = "s", "phone-1", "follower"
    host.server.set_permissions("phone-1", {"files": False})
    assert together.device_id == "phone-1"
    host.server.set_permissions("phone-1", {"player": False})
    assert together.device_id is None


def test_losing_transfers_stops_that_device_only(host, phones, monkeypatch):
    monkeypatch.setattr(link_transfers, "CANCEL_S", 0.1)
    mine, other = phones(), phones(device_id="phone-2")
    tids = {}
    for number, phone in ((1, mine), (2, other)):
        phone.answers[f"{fid(number)}.webm"] = "silent"
        incoming = f"{number:02x}" * 16
        phone.offer([offered(number)], tid=incoming)
        (outgoing,) = host.connect.send_tracks_to_phone(
            phone.device_id, [subsonic._id("so-", "/m/a.flac")]
        )["transferIds"]
        tids[phone.device_id] = (incoming, outgoing)
    host.server.set_permissions("phone-1", {"transfers": False})
    for tid in tids["phone-1"]:
        until(lambda t=tid: row(host, t)["state"] == "cancelled")
    for tid in tids["phone-2"]:
        assert row(host, tid)["state"] in ("queued", "running")
    assert not other.of("transfers.cancel")


def test_a_transfer_cleared_meanwhile_does_not_stop_the_change(
    host, phones, monkeypatch
):
    phone = phones()
    transfers = host.connect.transfers
    phone.answers[f"{fid(1)}.webm"] = "silent"
    phone.offer([offered(1)], tid="01" * 16)

    def cleared(_transfer_id):
        raise CommandError("not_found", "No such transfer")

    with monkeypatch.context() as patch:
        patch.setattr(transfers, "cancel", cleared)
        host.server.set_permissions("phone-1", {"transfers": False})


@pytest.mark.parametrize("streams", [True, False])
def test_only_a_device_that_may_stream_gets_a_direct_url(
    host, phones, monkeypatch, streams
):
    source = link_direct.DirectSource("http://nas:8765", str(Path("/m")), "s" * 43)
    monkeypatch.setattr(link_direct, "current", lambda: source)
    phone = phones()
    if not streams:
        host.server.set_permissions("phone-1", {"stream": False})
    host.connect.send_tracks_to_phone("phone-1", [subsonic._id("so-", "/m/a.flac")])
    (song,) = until(lambda: phone.of("transfers.offer"))[0]["songs"]
    assert bool(song.get("url") or song.get("urls")) is streams


# -- sockets of keys that no longer open anything ------------------------------


def _key(server: LinkServer, device_id: str = "phone-1") -> dict:
    """Pairs over HTTP; the headers that carry the key."""
    base = f"https://127.0.0.1:{server.port}/mornye/v1"
    with httpx.Client(verify=False, timeout=10) as http:
        reply = pair_with_pin(
            lambda path, body: http.post(f"{base}/{path}", json=body),
            server.begin_pairing()["pairing"]["pin"],
            server.store.server_id,
            server.fingerprint,
            device_id,
        )
    return {"Authorization": f"Bearer {reply.json()['apiKey']}"}


HELLO = json.dumps({"type": "hello", "deviceId": "phone-1"})


def _close_code(ws) -> int:
    from websockets.exceptions import ConnectionClosed

    try:
        while True:
            ws.recv(timeout=5)
    except ConnectionClosed:
        return ws.close_code


def test_unpaired_before_its_hello(host):
    ws = _open(host.server, _key(host.server))
    host.server.revoke("phone-1")
    ws.send(HELLO)
    assert _close_code(ws) == 4401
    assert "phone-1" not in host.server.clients


def test_an_old_key_before_its_hello_displaces_nobody(host):
    old = _open(host.server, _key(host.server))
    new = _open(host.server, _key(host.server))
    new.send(HELLO)
    assert json.loads(new.recv(timeout=5))["type"] == "welcome"
    entry = host.server.clients["phone-1"]
    old.send(HELLO)
    assert _close_code(old) == 4401
    assert host.server.clients["phone-1"] is entry
    new.close()


def test_pairing_again_closes_the_old_socket(host):
    ws = _open(host.server, _key(host.server))
    ws.send(HELLO)
    assert json.loads(ws.recv(timeout=5))["type"] == "welcome"
    _key(host.server)
    assert _close_code(ws) == 4409


# -- file jobs ----------------------------------------------------------------


class _Measuring:
    """ReplayGain measuring that waits for ``go``."""

    def __init__(self, monkeypatch) -> None:
        self.read: list[str] = []
        self.reading, self.go = threading.Event(), threading.Event()

        async def measure(path):
            self.read.append(Path(path).name)
            self.reading.set()
            assert self.go.wait(5)
            return {}

        monkeypatch.setattr(replaygain, "replaygain_tags_async", measure)
        self.api = SimpleNamespace(_is_approved_path=lambda _path: True)


def _two_songs() -> SimpleNamespace:
    songs = {
        n: SimpleNamespace(id=n, path=str(LIBRARY / f"{n}.flac"), title=n)
        for n in ("one", "two")
    }
    return SimpleNamespace(index=SimpleNamespace(songs=songs))


def _job(job_id: str) -> dict:
    return {"id": job_id, "action": "replayGain", "songIds": ["l:one", "l:two"]}


def test_a_file_frame_without_files_changes_nothing(host, phones, monkeypatch):
    api = _Measuring(monkeypatch)
    api.go.set()
    monkeypatch.setattr(host.connect, "accept_downloads", lambda: False)
    host.connect._catalog = _two_songs
    host.connect.configure_download_queue(SimpleNamespace(), lambda _owner: api.api)
    phone = phones()
    host.server.set_permissions("phone-1", {"files": False})
    phone.say({"type": "library.jobs", "args": _job("job-00001")})
    until(lambda: phone.of("refused"))
    assert host.connect.library_jobs.jobs == {} and api.read == []
    # The same frame is a job once it may.
    host.server.set_permissions("phone-1", {"files": True})
    phone.say({"type": "library.jobs", "args": _job("job-00001")})
    until(lambda: api.read == ["one.flac", "two.flac"])


def test_losing_files_stops_a_job_after_the_current_song(host, phones, monkeypatch):
    api = _Measuring(monkeypatch)
    monkeypatch.setattr(host.connect, "accept_downloads", lambda: False)
    host.connect._catalog = _two_songs
    host.connect.configure_download_queue(SimpleNamespace(), lambda _owner: api.api)
    phone = phones()
    phone.say({"type": "library.jobs", "args": _job("job-00001")})
    assert api.reading.wait(5)
    host.server.set_permissions("phone-1", {"files": False})
    api.go.set()
    done = until(
        lambda: next(
            (
                f["job"]
                for f in phone.of("library.job")
                if f["job"]["status"] == "cancelled"
            ),
            None,
        )
    )
    assert done["finished"] == 1 and api.read == ["one.flac"]


def test_unpairing_cancels_running_and_queued_jobs(srv, monkeypatch):
    api = _Measuring(monkeypatch)
    jobs = LinkLibraryJobs(
        lambda *_args: None,
        lambda: ["a"],
        lambda: "alice",
        lambda _owner: api.api,
        _two_songs,
        lambda: None,
    )
    srv.connect.library_jobs = jobs
    srv.store.upsert("a", "A", "android")
    jobs.op("POST", _job("job-00001"), "a")
    jobs.op("POST", _job("job-00002"), "a")
    assert api.reading.wait(5)
    srv.revoke("a")
    api.go.set()
    until(lambda: not jobs._running)
    assert [(j["status"], j["finished"]) for j in jobs.jobs.values()] == [
        ("cancelled", 1),
        ("cancelled", 0),
    ]
    assert api.read == ["one.flac"]
