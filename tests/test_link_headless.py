"""Mornye Link on a server with no screen: MORNYE_LINK_* (core/link_env.py),
the PIN in the log, and `mornye link ...` (tools/link_cli.py) talking to a
real server on loopback."""

from __future__ import annotations

import json
import logging
import os
import socket
import sys
import threading
from pathlib import Path

import httpx
import pytest

from mornye.core import link
from mornye.core.link_env import LinkEnv, link_env
from mornye.link_server import CONTROL_FILE, LinkServer, bind_listener
from mornye.tools import link_cli
from tests.link_phone import pair_with_pin


@pytest.fixture()
def server(tmp_path: Path):
    srv = LinkServer(
        tmp_path / "link",
        bind="127.0.0.1",
        advertise=False,
        pair_interval_s=0,
        name="NAS di casa",
    )
    status = srv.start()
    assert status["running"], status["error"]
    yield srv
    srv.stop()


def _cli(srv: LinkServer, capsys, *argv: str) -> tuple[int, str, str]:
    code = link_cli.run(list(argv), directory=srv.dir)
    out, err = capsys.readouterr()
    return code, out, err


# -- MORNYE_LINK_* -------------------------------------------------------------


def test_link_env_reads_every_key():
    env = link_env(
        {
            "MORNYE_LINK": "yes",
            "MORNYE_LINK_NAME": "  NAS  ",
            "MORNYE_LINK_PORT": "47710",
            "MORNYE_LINK_BIND": "192.168.1.5",
            "MORNYE_LINK_ACCOUNT": "bart",
            "MORNYE_LINK_PUBLIC_URL": "https://link.example.org:5443",
            "MORNYE_LINK_TRUSTED_PROXY": "127.0.0.1, 10.0.0.0/8",
            "MORNYE_LINK_PLAIN_HTTP": "1",
        }
    )
    assert env == LinkEnv(
        True,
        "NAS",
        47710,
        "192.168.1.5",
        "bart",
        "https://link.example.org:5443",
        ("127.0.0.1/32", "10.0.0.0/8"),
        True,
    )


@pytest.mark.parametrize(
    "value",
    ["link.example.org", "https://link.example.org:5443", "[2001:db8::1]:47710"],
)
def test_link_public_url_accepts_supported_forms(value):
    assert link_env({"MORNYE_LINK_PUBLIC_URL": value}).public_url.startswith("https://")


@pytest.mark.parametrize(
    "value",
    [
        "http://link.example.org",
        "https://u:p@host",
        "https://host/path",
        "https://bad host",
        "https://host:",
        "https://host?",
        "https://host#",
        "host:99999",
    ],
)
def test_link_public_url_ignores_invalid_values(value, caplog):
    with caplog.at_level(logging.WARNING):
        assert link_env({"MORNYE_LINK_PUBLIC_URL": value}).public_url == ""
    assert "MORNYE_LINK_PUBLIC_URL" in caplog.text


def test_public_tls_requires_explicit_https_url(caplog):
    with caplog.at_level(logging.WARNING):
        env = link_env(
            {
                "MORNYE_LINK_PUBLIC_URL": "link.example.org",
                "MORNYE_LINK_PUBLIC_TLS": "1",
            }
        )
    assert env.public_tls is False
    assert "explicit https:// URL" in caplog.text


def test_public_tls_accepts_an_explicit_https_url():
    env = link_env(
        {
            "MORNYE_LINK_PUBLIC_URL": "https://link.example.org:5443",
            "MORNYE_LINK_PUBLIC_TLS": "1",
        }
    )
    assert env.public_tls is True


def test_link_env_unset_leaves_the_saved_switch():
    assert link_env({}) == LinkEnv()
    assert link_env({"MORNYE_LINK": "0"}).enabled is False


def test_plain_http_requires_a_trusted_proxy(caplog):
    with caplog.at_level(logging.WARNING):
        env = link_env({"MORNYE_LINK_PLAIN_HTTP": "1"})
    assert env.plain_http is False
    assert "MORNYE_LINK_TRUSTED_PROXY is required" in caplog.text


@pytest.mark.parametrize(
    "key, value",
    [
        ("MORNYE_LINK", "maybe"),
        ("MORNYE_LINK_PORT", "0"),
        ("MORNYE_LINK_PORT", "70000"),
        ("MORNYE_LINK_PORT", "abc"),
        ("MORNYE_LINK_BIND", "nas.local"),
    ],
)
def test_link_env_ignores_bad_values(key, value, caplog):
    with caplog.at_level(logging.WARNING):
        assert link_env({key: value}) == LinkEnv()
    assert key in caplog.text


def test_fixed_port_is_the_only_port():
    busy = socket.socket()
    busy.bind(("127.0.0.1", 0))
    busy.listen(1)
    try:
        port = busy.getsockname()[1]
        with pytest.raises(OSError):
            bind_listener(0, "127.0.0.1", fixed=port)
    finally:
        busy.close()
    sock = bind_listener(0, "127.0.0.1", fixed=port)
    try:
        assert sock.getsockname()[1] == port
    finally:
        sock.close()


def test_name_from_the_environment_is_announced(server):
    with httpx.Client(verify=False, timeout=10) as http:
        info = http.get(f"https://127.0.0.1:{server.port}/mornye/v1/info").json()
    assert info["name"] == "NAS di casa"


def test_public_address_is_in_link_status_and_cli(server, capsys):
    server.public_url = "https://link.example.org:47710"
    code, output, _ = _cli(server, capsys, "--json", "status")
    assert code == 0
    assert json.loads(output)["publicAddress"] == server.public_url
    code, output, _ = _cli(server, capsys, "status")
    assert code == 0
    assert f"Public address: {server.public_url}" in output


def test_autostart_follows_mornye_link(tmp_path, monkeypatch):
    from mornye.api_mixins.link import LinkMixin

    srv = LinkServer(tmp_path / "link", bind="127.0.0.1", advertise=False)

    class Peers:
        def start(self) -> None:
            pass

    class Api(LinkMixin):
        def _link(self):
            return srv

        def _link_peers(self):
            return Peers()

        def log(self, *_a) -> None:
            pass

    def autostart() -> None:
        Api()._link_autostart()
        for thread in threading.enumerate():
            if thread.name == "mornye-link-start":
                thread.join(15)

    try:
        monkeypatch.setenv("MORNYE_LINK", "0")
        srv.store.set_enabled(True)
        autostart()
        assert not srv.running()

        monkeypatch.setenv("MORNYE_LINK", "1")
        srv.store.set_enabled(False)
        autostart()
        assert srv.running()
        assert srv.store.enabled
    finally:
        srv.stop()


# -- the PIN in the log ----------------------------------------------------------


def test_pairing_pin_is_logged(server, caplog):
    with caplog.at_level(logging.INFO, logger="mornye.link_server"):
        status = server.begin_pairing()
    pin = status["pairing"]["pin"]
    assert f"PIN {pin}" in caplog.text
    assert status["shortFingerprint"] in caplog.text


# -- control.json --------------------------------------------------------------


def test_control_file_is_private_and_goes_with_the_server(server):
    path = server.dir / CONTROL_FILE
    data = json.loads(path.read_text())
    assert data["port"] == server.port
    assert data["fingerprint"] == server.fingerprint
    assert data["host"] == "127.0.0.1"
    assert len(data["token"]) >= 32
    if sys.platform != "win32":
        assert (os.stat(path).st_mode & 0o777) == 0o600
    server.stop()
    assert not path.exists()


def test_local_routes_need_the_token(server):
    base = f"https://127.0.0.1:{server.port}/mornye/local"
    with httpx.Client(verify=False, timeout=10) as http:
        assert http.get(f"{base}/status").status_code == 401
        wrong = {"x-mornye-control": "nope"}
        assert http.post(f"{base}/pair", headers=wrong).status_code == 401
        # A paired phone's key opens nothing here either.
        phone = server.store.upsert("phone-1", "Pixel", "android")
        bearer = {"authorization": f"Bearer {phone.apiKey}"}
        assert http.get(f"{base}/status", headers=bearer).status_code == 401
    assert not server.pairing.is_open()


def test_token_changes_on_every_start(server):
    first = server.control_token
    server.stop()
    server.start()
    assert server.control_token and server.control_token != first


# -- mornye link ... -------------------------------------------------------------


def test_cli_pair_prints_a_pin_that_pairs(server, capsys):
    code, out, _ = _cli(server, capsys, "pair")
    assert code == 0
    pin = server.pairing.current()["pin"]
    assert f"PIN: {pin}" in out
    assert "NAS di casa" in out

    with httpx.Client(verify=False, timeout=10) as http:
        base = f"https://127.0.0.1:{server.port}"
        answer = pair_with_pin(
            lambda path, body: http.post(f"{base}/mornye/v1/{path}", json=body),
            pin,
            server.store.server_id,
            server.fingerprint,
        )
    assert answer.status_code == 200

    code, out, _ = _cli(server, capsys, "devices")
    assert code == 0 and "Pixel" in out and "phone-1" in out


def test_cli_pair_cancel(server, capsys):
    server.begin_pairing()
    code, out, _ = _cli(server, capsys, "pair", "--cancel")
    assert code == 0 and "closed" in out
    assert not server.pairing.is_open()


def test_cli_status_json(server, capsys):
    code, out, _ = _cli(server, capsys, "--json", "status")
    assert code == 0
    status = json.loads(out)
    assert status["running"] and status["name"] == "NAS di casa"


def test_cli_revoke_by_name_and_by_id(server, capsys):
    server.store.upsert("phone-1", "Pixel", "android")
    server.store.upsert("phone-2", "iPhone", "ios")
    code, out, _ = _cli(server, capsys, "revoke", "pixel")
    assert code == 0 and "Unpaired" in out
    code, _, _ = _cli(server, capsys, "revoke", "phone-2")
    assert code == 0
    assert server.store.devices() == []
    code, _, err = _cli(server, capsys, "revoke", "phone-2")
    assert code == link_cli.EXIT_NOT_FOUND and "No paired device" in err


def test_cli_revoke_refuses_an_ambiguous_name(server, capsys):
    server.store.upsert("phone-1", "Pixel", "android")
    server.store.upsert("phone-2", "Pixel", "android")
    code, _, err = _cli(server, capsys, "revoke", "Pixel")
    assert code == link_cli.EXIT_NOT_FOUND and "2 devices" in err
    assert len(server.store.devices()) == 2


def test_cli_allows_a_device_that_asked(server, capsys):
    req = server.pair_requests.open(
        "phone-9", "Tablet", "android", "192.168.1.20", code="123456"
    )
    code, out, _ = _cli(server, capsys, "status")
    assert "123456" in out
    assert f"mornye link allow {req.id}" in out
    code, out, _ = _cli(server, capsys, "allow", req.id)
    assert code == 0 and "Allowed" in out
    assert req.status == "approved"
    assert [d.deviceId for d in server.store.devices()] == ["phone-9"]
    code, _, _ = _cli(server, capsys, "deny", req.id)
    assert code == link_cli.EXIT_NOT_FOUND


def test_cli_denies_a_device_that_asked(server, capsys):
    req = server.pair_requests.open("phone-9", "Tablet", "android", "192.168.1.20")
    code, out, _ = _cli(server, capsys, "deny", req.id)
    assert code == 0 and "Refused" in out
    assert req.status == "denied"
    assert server.store.devices() == []


def test_cli_when_link_is_not_running(tmp_path, capsys):
    directory = tmp_path / "link"
    code = link_cli.run(["pair"], directory=directory)
    _, err = capsys.readouterr()
    assert code == link_cli.EXIT_NOT_RUNNING and "MORNYE_LINK=1" in err

    # The paired devices are still listed, as last saved, never their keys.
    store = link.LinkStore(directory)
    store.upsert("phone-1", "Pixel", "android")
    code = link_cli.run(["--json", "devices"], directory=directory)
    out, err = capsys.readouterr()
    assert code == 0 and "not running" in err
    devices = json.loads(out)
    assert devices[0]["name"] == "Pixel" and "apiKey" not in devices[0]


def test_cli_refuses_a_server_with_another_certificate(server, capsys, tmp_path):
    other = LinkServer(tmp_path / "other", bind="127.0.0.1", advertise=False)
    other.start()
    try:
        # control.json pointing at a server whose certificate is not its own.
        control = json.loads((server.dir / CONTROL_FILE).read_text())
        control["port"] = other.port
        (server.dir / CONTROL_FILE).write_text(json.dumps(control))
        code, _, err = _cli(server, capsys, "status")
        assert code == link_cli.EXIT_FAILED and "certificate" in err
    finally:
        other.stop()


def test_launcher_routes_mornye_link(monkeypatch, tmp_path):
    from mornye import launcher

    monkeypatch.setenv("MORNYE_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(sys, "argv", ["mornye", "link", "pair"])

    def no_amain():
        raise AssertionError("amain must not run for `mornye link`")

    monkeypatch.setattr(launcher, "amain", no_amain)
    with pytest.raises(SystemExit) as done:
        launcher.main()
    assert done.value.code == link_cli.EXIT_NOT_RUNNING


def test_a_bound_address_is_the_only_one_shown(server):
    # Bound to loopback (MORNYE_LINK_BIND), the LAN addresses would not answer.
    assert server.status()["addresses"] == [f"127.0.0.1:{server.port}"]


def test_status_names_the_share_that_is_not_mounted(server, monkeypatch):
    from mornye.core import subsonic

    assert server.status()["missingVolumes"] == []
    monkeypatch.setattr(subsonic, "missing_volumes", lambda _paths: ["/Volumes/nas"])
    assert server.status()["missingVolumes"] == ["/Volumes/nas"]
