"""`mornye link ...`: Mornye Link on a server with no screen.

Talks to the Link server of the Mornye already running on this machine
(`mornye --web`, the desktop app, a container: run it with ``docker exec``),
through ``/mornye/local/*`` on the Link port. The address, the certificate's
fingerprint and a token that changes on every start are in
``<data dir>/link/control.json``, readable by the user that runs Mornye
only, so the command must run as that user with the same MORNYE_DATA_DIR.

Usage:
    mornye link status               is it on, where, PIN, waiting devices
    mornye link pair                 open pairing: prints a PIN for 5 minutes
    mornye link pair --cancel        close it
    mornye link devices              the paired devices
    mornye link revoke DEVICE        unpair one (its id, or its name)
    mornye link allow REQUEST        let a device that asked connect, no PIN
    mornye link deny REQUEST         refuse it

Add ``--json`` (before the command) for the server's answer as it is.
"""

from __future__ import annotations

import argparse
import hashlib
import http.client
import json
import ssl
import sys
import time
from pathlib import Path
from typing import Any

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_NOT_RUNNING = 2
EXIT_NOT_FOUND = 3


class LinkCliError(Exception):
    def __init__(self, message: str, code: int = EXIT_FAILED) -> None:
        super().__init__(message)
        self.code = code


def _link_dir() -> Path:
    from mornye.core.link import link_dir

    return link_dir()


def _control(directory: Path) -> dict[str, Any]:
    from mornye.link_server import CONTROL_FILE

    path = directory / CONTROL_FILE
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise LinkCliError(
            "Mornye Link is not running here. Start Mornye with MORNYE_LINK=1 "
            "(or turn Link on from the web page), and run this command as the "
            "same user, with the same MORNYE_DATA_DIR.",
            EXIT_NOT_RUNNING,
        ) from None
    except PermissionError:
        raise LinkCliError(
            f"Cannot read {path}: run this command as the user that runs Mornye."
        ) from None
    except (OSError, ValueError) as exc:
        raise LinkCliError(f"Cannot read {path}: {exc}") from None
    if not isinstance(data, dict) or not data.get("token") or not data.get("port"):
        raise LinkCliError(f"{path} is incomplete; restart Mornye.")
    return data


def call(
    method: str,
    action: str,
    body: dict[str, Any] | None = None,
    directory: Path | None = None,
    timeout: float = 15.0,
) -> dict[str, Any]:
    """One request to the running server. The certificate must be the one
    control.json names before the token is sent over it."""
    control = _control(directory or _link_dir())
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    # Pinned by fingerprint below, as the phone pins it: no CA signs it.
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    conn = http.client.HTTPSConnection(
        str(control.get("host") or "127.0.0.1"),
        int(control["port"]),
        timeout=timeout,
        context=context,
    )
    try:
        try:
            conn.connect()
        except OSError as exc:
            raise LinkCliError(
                f"Mornye Link is not answering on port {control['port']} ({exc}). "
                "Is Mornye still running?",
                EXIT_NOT_RUNNING,
            ) from None
        der = conn.sock.getpeercert(binary_form=True) if conn.sock else None
        expected = str(control.get("fingerprint") or "")
        if not der or hashlib.sha256(der).hexdigest() != expected:
            raise LinkCliError(
                "The server on the Link port is not this Mornye (its certificate "
                "differs); nothing was sent."
            )
        from mornye.link_server import CONTROL_HEADER

        payload = json.dumps(body or {}).encode() if method == "POST" else None
        headers = {CONTROL_HEADER: str(control["token"])}
        if payload is not None:
            headers["content-type"] = "application/json"
        conn.request(method, f"/mornye/local/{action}", body=payload, headers=headers)
        response = conn.getresponse()
        raw = response.read()
    finally:
        conn.close()
    try:
        answer = json.loads(raw or b"{}")
    except ValueError:
        answer = {}
    if response.status == 404 and isinstance(answer, dict):
        raise LinkCliError(str(answer.get("message") or "Not found"), EXIT_NOT_FOUND)
    if response.status == 401:
        raise LinkCliError(
            "The running server refused the token: it was restarted while this "
            "command ran, or control.json belongs to another Mornye. Try again."
        )
    if response.status >= 400 or not isinstance(answer, dict):
        message = answer.get("message") if isinstance(answer, dict) else ""
        raise LinkCliError(message or f"The server answered {response.status}")
    return answer


# -- what is printed ---------------------------------------------------------


def _ago(ms: int | None) -> str:
    if not ms:
        return "never"
    seconds = max(0, int(time.time() - ms / 1000))
    if seconds < 90:
        return "just now"
    if seconds < 90 * 60:
        return f"{seconds // 60} min ago"
    if seconds < 36 * 3600:
        return f"{seconds // 3600} h ago"
    return time.strftime("%Y-%m-%d", time.localtime(ms / 1000))


def _left(expires_ms: int) -> str:
    seconds = max(0, int(expires_ms / 1000 - time.time()))
    return f"{seconds // 60}:{seconds % 60:02d}"


def _print_pairing(status: dict[str, Any]) -> None:
    window = status.get("pairing")
    if not window:
        print("Pairing: closed")
        return
    print(f"PIN: {window['pin']}   (closes in {_left(int(window['expiresMs']))})")
    print(f"Certificate: {status.get('shortFingerprint') or '-'}")
    for address in status.get("addresses") or []:
        print(f"Address: {address}")
    if status.get("publicAddress") and not status.get("pairing"):
        print(f"Public address: {status['publicAddress']}")
    print(
        f"On the phone, pick {status.get('name')!r} (or add one of the addresses), "
        "check the certificate and type the PIN."
    )


def _print_requests(status: dict[str, Any]) -> None:
    for req in status.get("requests") or []:
        print(
            f"Waiting: {req['name']} ({req['platform']}) at {req['address']}"
            f", code {req.get('code') or '-'} — if it shows the same code: "
            f"mornye link allow {req['id']}"
        )


def _print_devices(devices: list[dict[str, Any]]) -> None:
    if not devices:
        print("No paired devices.")
        return
    rows = [
        (
            str(d.get("name") or ""),
            str(d.get("platform") or ""),
            "connected" if d.get("connected") else _ago(d.get("lastSeenMs")),
            str(d.get("deviceId") or ""),
        )
        for d in devices
    ]
    header = ("NAME", "PLATFORM", "LAST SEEN", "ID")
    widths = [max(len(r[i]) for r in [header, *rows]) for i in range(3)]
    for row in [header, *rows]:
        cells = "  ".join(cell.ljust(widths[i]) for i, cell in enumerate(row[:3]))
        print(f"{cells}  {row[3]}")


def _print_status(status: dict[str, Any]) -> None:
    print(f"Mornye Link: {status.get('name')}")
    print(f"Port: {status.get('port')}")
    if status.get("publicAddress"):
        print(f"Public address: {status['publicAddress']}")
    if not status.get("discovery"):
        reason = status.get("discoveryError") or "off"
        print(f"Found on the network (mDNS): no ({reason}); add the address by hand")
    trust = "on" if status.get("trustNetwork") else "off"
    if status.get("trustNetworkIgnored"):
        trust += " (ignored: a public address is set)"
    print(f"Trust this network: {trust}")
    if status.get("downloadsAvailable") is False:
        downloads = "not available (only with --web)"
    else:
        downloads = "on" if status.get("acceptDownloads", True) else "off"
        if status.get("acceptDownloadsFixed"):
            downloads += " (set by MORNYE_LINK_DOWNLOADS)"
    print(f"Accept downloads from phones: {downloads}")
    _print_pairing(status)
    if not status.get("pairing"):
        for address in status.get("addresses") or []:
            print(f"Address: {address}")
    _print_requests(status)
    print(f"Paired devices: {len(status.get('devices') or [])}")


def _resolve_device(token: str, devices: list[dict[str, Any]]) -> str:
    """A device id, or a name that only one device has."""
    for device in devices:
        if device.get("deviceId") == token:
            return token
    named = [d for d in devices if str(d.get("name") or "").lower() == token.lower()]
    if len(named) == 1:
        return str(named[0]["deviceId"])
    if named:
        raise LinkCliError(
            f"{len(named)} devices are called {token!r}; use the id "
            "(mornye link devices).",
            EXIT_NOT_FOUND,
        )
    raise LinkCliError(f"No paired device is called {token!r}.", EXIT_NOT_FOUND)


def _offline_devices(directory: Path) -> list[dict[str, Any]] | None:
    """devices.json read as it is, without starting anything; never the keys."""
    from mornye.core.link import DEVICES_FILE

    if not directory.is_dir():
        return None
    try:
        raw = json.loads((directory / DEVICES_FILE).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []  # nothing paired yet
    except (OSError, ValueError):
        return None
    items = raw.get("devices") if isinstance(raw, dict) else None
    return [
        {
            "deviceId": d.get("deviceId"),
            "name": d.get("name"),
            "platform": d.get("platform"),
            "lastSeenMs": d.get("lastSeenMs"),
            "connected": False,
        }
        for d in items or []
        if isinstance(d, dict)
    ]


# -- commands -----------------------------------------------------------------


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="mornye link",
        description="Pair phones with, and manage, the Mornye Link server that "
        "is running on this machine.",
    )
    parser.add_argument("--json", action="store_true", help="print raw JSON")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("status", help="is Link on, its addresses, the open PIN")
    pair = commands.add_parser("pair", help="open pairing and print the PIN")
    pair.add_argument("--cancel", action="store_true", help="close pairing")
    commands.add_parser("devices", help="list the paired devices")
    revoke = commands.add_parser("revoke", help="unpair a device")
    revoke.add_argument("device", help="the device's id or name")
    for verb in ("allow", "deny"):
        answer = commands.add_parser(
            verb, help=f"{verb} a device that asked to connect without a PIN"
        )
        answer.add_argument("request", help="the request id (mornye link status)")
    return parser


def run(argv: list[str], directory: Path | None = None) -> int:
    args = _parser().parse_args(argv)
    directory = directory or _link_dir()
    as_json = bool(args.json)

    def emit(data: Any, show: Any) -> None:
        if as_json:
            print(json.dumps(data, indent=2))
        else:
            show(data)

    try:
        if args.command == "status":
            emit(call("GET", "status", directory=directory), _print_status)
        elif args.command == "pair":
            action = "pair/end" if args.cancel else "pair"
            status = call("POST", action, directory=directory)
            if not args.cancel and not status.get("pairing"):
                raise LinkCliError(status.get("error") or "Pairing did not open.")
            emit(status, _print_pairing)
        elif args.command == "devices":
            try:
                devices = call("GET", "status", directory=directory)["devices"]
            except LinkCliError as exc:
                if exc.code != EXIT_NOT_RUNNING:
                    raise
                offline = _offline_devices(directory)
                if offline is None:
                    raise
                devices = offline
                print("(Mornye Link is not running: as last saved)", file=sys.stderr)
            emit(devices, _print_devices)
        elif args.command == "revoke":
            devices = call("GET", "status", directory=directory)["devices"]
            device_id = _resolve_device(args.device, devices)
            status = call(
                "POST", "revoke", {"deviceId": device_id}, directory=directory
            )
            emit(status, lambda _: print(f"Unpaired {args.device}."))
        else:
            allow = args.command == "allow"
            status = call(
                "POST",
                "answer",
                {"requestId": args.request, "allow": allow},
                directory=directory,
            )
            emit(status, lambda _: print("Allowed." if allow else "Refused."))
    except LinkCliError as exc:
        print(f"mornye link: {exc}", file=sys.stderr)
        return exc.code
    return EXIT_OK


def main(argv: list[str] | None = None) -> None:
    sys.exit(run(sys.argv[1:] if argv is None else argv))


if __name__ == "__main__":
    main()
