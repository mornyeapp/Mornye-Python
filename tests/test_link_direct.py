"""A phone fetches a song straight from a device serving the library
(core/connect/link_direct.py)."""

from __future__ import annotations

import http.client
import socket
import time
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest

from mornye.core.connect import link_direct, link_send_format

SECRET = "ab" * 32


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _song(path: Path, song_id: str = "s1") -> SimpleNamespace:
    return SimpleNamespace(
        id=song_id,
        path=str(path),
        suffix=path.suffix.lstrip("."),
        title="Alpha",
        artist="Ann",
        album="",
        album_artists=[],
        track=0,
        disc=0,
        year=0,
        genre="",
        genre_tag="",
        duration=0,
        isrc="",
    )


def test_a_url_is_signed_for_a_song_under_the_mount():
    source = link_direct.DirectSource.parse(
        {"url": "http://nas:8765/", "mount": "/Volumes/musica/", "secret": SECRET}
    )
    assert source is not None and source.url == "http://nas:8765"
    name = "Ann/Best Of/01 Ä.flac"
    url = source.url_for(f"/Volumes/musica/{name}", now=1000)
    parts = urlsplit(url)
    assert parts.path == "/Ann/Best%20Of/01%20%C3%84.flac"
    expires = 1000 + link_direct.URL_TTL_S
    signature = link_direct.sign(SECRET, name, expires)
    assert parts.query == f"e={expires}&s={signature}"
    assert link_direct.verify(SECRET, name, expires, signature, 1001)
    # Expired, for another file or another secret: refused.
    assert not link_direct.verify(SECRET, name, expires, signature, expires + 1)
    assert not link_direct.verify(SECRET, "Ann/other.flac", expires, signature, 1001)
    assert not link_direct.verify("cd" * 32, name, expires, signature, 1001)
    # Outside the mount, or climbing out of it: no url.
    assert source.url_for("/Users/me/Music/a.flac") is None
    assert source.url_for("/Volumes/musica/../secret.flac") is None
    assert source.url_for("/Volumes/musica") is None


@pytest.mark.parametrize(
    "raw",
    [
        None,
        {"url": "ftp://nas", "mount": "/m", "secret": SECRET},
        {"url": "http://nas", "mount": "relative", "secret": SECRET},
        {"url": "http://nas", "mount": "/m", "secret": "short"},
        {"url": "http://u:p@nas", "mount": "/m", "secret": SECRET},
    ],
)
def test_an_unusable_direct_source_is_off(raw):
    assert link_direct.DirectSource.parse(raw) is None


def test_the_direct_source_is_saved_and_its_secret_never_shown(tmp_path):
    from mornye.core import link

    store = link.LinkStore(tmp_path)
    assert store.direct_source is None
    store.set_direct_source(
        {"url": "http://nas:8765", "mount": "/Volumes/musica", "secret": SECRET}
    )
    again = link.LinkStore(tmp_path).direct_source
    assert again.public() == {"url": "http://nas:8765", "mount": "/Volumes/musica"}
    assert again.secret == SECRET
    store.set_direct_source(None)
    assert link.LinkStore(tmp_path).direct_source is None


def test_only_a_song_sent_as_stored_is_offered_with_a_url(tmp_path, monkeypatch):
    from mornye.core.connect.link_transfers import LinkTransfers

    mount = tmp_path / "musica"
    (mount / "Ann").mkdir(parents=True)
    stored = mount / "Ann" / "a.mp3"
    stored.write_bytes(b"ID3" * 10)
    elsewhere = tmp_path / "b.mp3"
    elsewhere.write_bytes(b"ID3")
    songs = {"s1": _song(stored, "s1"), "s2": _song(elsewhere, "s2")}
    catalog = SimpleNamespace(
        index=SimpleNamespace(songs=songs), song_for_path=lambda p: None
    )
    frames: list = []
    transfers = LinkTransfers(
        lambda device, message: frames.append(message),
        lambda: ["p1"],
        lambda: tmp_path / "received",
        lambda: None,
        lambda owner: None,
        lambda: catalog,
        lambda: None,
    )
    source = link_direct.DirectSource("http://nas:8765", str(mount), SECRET)
    monkeypatch.setattr(link_direct, "current", lambda: source)
    monkeypatch.setattr(link_send_format, "current", lambda: "")
    try:
        transfers.send_to_phone("p1", ["l:s1", "l:s2"])
        first, second = frames[-1]["songs"]
        assert first["url"].startswith("http://nas:8765/Ann/a.mp3?e=")
        assert "url" not in second  # not on the server: through this computer
        # A smaller copy is made here: no url for it.
        monkeypatch.setattr(link_send_format, "current", lambda: "aac")
        monkeypatch.setattr(link_send_format, "converts", lambda path, fmt: True)
        transfers.send_to_phone("p1", ["l:s1"])
        (converted,) = frames[-1]["songs"]
        assert "url" not in converted and converted["suffix"] == "m4a"
        # Turned off: no url at all.
        monkeypatch.setattr(link_direct, "current", lambda: None)
        monkeypatch.setattr(link_send_format, "converts", lambda path, fmt: False)
        transfers.send_to_phone("p1", ["l:s1"])
        assert "url" not in frames[-1]["songs"][0]
    finally:
        transfers.close()


def _link_server(tmp_path, roots=lambda: []):
    from mornye.core import link
    from mornye.link_server import LinkServer
    from mornye.core.connect.link_direct import DirectFileServer

    server = LinkServer.__new__(LinkServer)
    server.store = link.LinkStore(tmp_path / "link")
    server.roots = roots
    server.bind = "127.0.0.1"
    server.direct_server = DirectFileServer()
    return server


def test_the_source_needs_the_serving_devices_key(tmp_path, monkeypatch):
    from mornye.link_server import LinkServer

    server = _link_server(tmp_path)
    monkeypatch.setattr(LinkServer, "status", lambda self: {})
    with pytest.raises(ValueError):
        server.set_direct_source("http://nas:8765", "/Volumes/musica")
    with pytest.raises(ValueError):
        server.set_direct_source("http://nas:8765", "/Volumes/musica", "short")
    server.set_direct_source("http://nas:8765/", "/Volumes/musica/", SECRET)
    # Without a new key, the saved one is kept.
    server.set_direct_source("http://nas:9000", "/Volumes/musica")
    saved = server.store.direct_source
    assert (saved.url, saved.secret) == ("http://nas:9000", SECRET)
    with pytest.raises(ValueError):
        server.set_direct_source("nas", "/Volumes/musica")
    with pytest.raises(ValueError):
        server.set_direct_source("http://nas", "musica")
    server.set_direct_source("", "")
    assert server.store.direct_source is None


def _library(tmp_path) -> Path:
    root = tmp_path / "srv"
    (root / "Ann").mkdir(parents=True)
    (root / "Ann" / "01 a.flac").write_bytes(bytes(range(256)) * 4)
    (tmp_path / "outside.flac").write_bytes(b"secret")
    return root


def test_this_device_serves_its_library_when_turned_on(tmp_path, monkeypatch):
    from mornye.link_server import LinkServer

    root = _library(tmp_path)
    server = _link_server(tmp_path, lambda: [str(root)])
    monkeypatch.setattr(LinkServer, "status", lambda self: {})
    monkeypatch.setattr(LinkServer, "_reachable_addresses", lambda self: ["10.0.0.2"])
    port = _free_port()
    try:
        with pytest.raises(ValueError):
            server.set_direct_serve(True, 80)
        server.set_direct_serve(True, port)
        key = server.direct_serve_secret()
        assert len(key) == 64
        status = server.direct_serve_status()
        assert status["running"] and status["port"] == port
        assert status["folder"] == str(root.resolve())
        assert status["addresses"] == [f"http://10.0.0.2:{port}"]
        # A computer that mounts this folder fetches from it with the key.
        source = link_direct.DirectSource(f"http://127.0.0.1:{port}", "/m", key)
        target = source.url_for("/m/Ann/01 a.flac").split(str(port), 1)[1]
        assert _get(port, target)[0].status == 200
        # Off: stopped, and the key stays for next time.
        server.set_direct_serve(False)
        assert not server.direct_server.running()
        assert server.direct_serve_secret() == key
        # As saved, at the next start (api_mixins/link.py _link_autostart).
        server.store.set_direct_serve(True, port, key)
        server.apply_direct_serve()
        assert server.direct_server.running() and server.direct_server.port == port
    finally:
        server.direct_server.stop()


def test_serving_without_a_library_folder_says_so(tmp_path, monkeypatch):
    from mornye.link_server import LinkServer

    server = _link_server(tmp_path)
    monkeypatch.setattr(LinkServer, "status", lambda self: {})
    server.set_direct_serve(True, _free_port())
    status = server.direct_serve_status()
    assert not status["running"] and status["error"]


@pytest.fixture
def nas(tmp_path):
    root = _library(tmp_path)
    files = link_direct.DirectFileServer()
    files.start(str(root), SECRET, 0, "127.0.0.1")
    try:
        yield root, files.port
    finally:
        files.stop()


def _get(port: int, target: str, headers: dict | None = None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    conn.request("GET", target, headers=headers or {})
    response = conn.getresponse()
    body = response.read()
    conn.close()
    return response, body


def test_the_server_answers_a_signed_url_and_nothing_else(nas):
    _root, port = nas
    base = f"http://127.0.0.1:{port}"
    source = link_direct.DirectSource(base, "/Volumes/musica", SECRET)
    target = source.url_for("/Volumes/musica/Ann/01 a.flac").removeprefix(base)
    response, body = _get(port, target)
    assert response.status == 200 and body == bytes(range(256)) * 4
    response, body = _get(port, target, {"Range": "bytes=10-19"})
    assert response.status == 206 and body == bytes(range(10, 20))
    assert response.getheader("Content-Range") == "bytes 10-19/1024"
    response, body = _get(port, target, {"Range": "bytes=-4"})
    assert response.status == 206 and body == bytes(range(252, 256))
    assert _get(port, target, {"Range": "bytes=5000-"})[0].status == 416
    # Unsigned, tampered or expired: refused.
    assert _get(port, "/Ann/01%20a.flac")[0].status == 403
    tampered = target[:-1] + ("0" if target[-1] != "0" else "1")
    assert _get(port, tampered)[0].status == 403
    past = int(time.time()) - 10
    old = (
        f"/Ann/01%20a.flac?e={past}&s={link_direct.sign(SECRET, 'Ann/01 a.flac', past)}"
    )
    assert _get(port, old)[0].status == 403
    # Signed, but outside the folder or missing: not found.
    expires = int(time.time()) + 60

    def signed(relative: str, path: str) -> str:
        return f"{path}?e={expires}&s={link_direct.sign(SECRET, relative, expires)}"

    assert _get(port, signed("../outside.flac", "/../outside.flac"))[0].status == 404
    assert _get(port, signed("Ann/none.flac", "/Ann/none.flac"))[0].status == 404


def test_check_tells_what_is_wrong(nas, tmp_path):
    root, port = nas
    base = f"http://127.0.0.1:{port}"
    # This computer mounts the same folder: the song is found and served.
    ok = link_direct.check(link_direct.DirectSource(base, str(root), SECRET))
    assert ok["ok"], ok
    wrong_key = link_direct.check(link_direct.DirectSource(base, str(root), "cd" * 32))
    assert not wrong_key["ok"] and "key" in wrong_key["message"]
    # A folder here whose songs the server does not have.
    other = tmp_path / "other" / "Bob"
    other.mkdir(parents=True)
    (other / "x.flac").write_bytes(b"x")
    missing = link_direct.check(
        link_direct.DirectSource(base, str(other.parent), SECRET)
    )
    assert not missing["ok"] and "folder" in missing["message"]
    empty = tmp_path / "empty"
    empty.mkdir()
    nothing = link_direct.check(link_direct.DirectSource(base, str(empty), SECRET))
    assert not nothing["ok"] and "No songs" in nothing["message"]
    unreachable = link_direct.check(
        link_direct.DirectSource(f"http://127.0.0.1:{_free_port()}", str(root), SECRET),
        timeout=2,
    )
    assert not unreachable["ok"] and "reach" in unreachable["message"]


def test_one_signature_is_good_at_home_and_from_outside():
    source = link_direct.DirectSource.parse(
        {
            "url": "http://192.168.1.3:8765",
            "externalUrl": "https://music.example.com/",
            "mount": "/Volumes/musica",
            "secret": SECRET,
        }
    )
    assert source.public()["externalUrl"] == "https://music.example.com"
    home, outside = source.urls_for("/Volumes/musica/Ann/a.flac", now=1000)
    assert home.startswith("http://192.168.1.3:8765/Ann/a.flac?")
    assert outside.startswith("https://music.example.com/Ann/a.flac?")
    assert home.split("?")[1] == outside.split("?")[1]
    assert source.url_for("/Volumes/musica/Ann/a.flac", now=1000) == home
    # The same address twice, or a bad one, is no second address.
    for bad in ("http://192.168.1.3:8765", "ftp://x"):
        again = link_direct.DirectSource.parse(
            {
                "url": "http://192.168.1.3:8765",
                "externalUrl": bad,
                "mount": "/m",
                "secret": SECRET,
            }
        )
        assert again.bases() == ["http://192.168.1.3:8765"]
        assert "externalUrl" not in again.public()


def test_the_outside_address_is_saved_and_offered(tmp_path, monkeypatch):
    from mornye.core.connect.link_transfers import LinkTransfers
    from mornye.link_server import LinkServer

    server = _link_server(tmp_path)
    monkeypatch.setattr(LinkServer, "status", lambda self: {})
    with pytest.raises(ValueError):
        server.set_direct_source("http://nas:8765", "/m", SECRET, "music.example.com")
    server.set_direct_source(
        "http://nas:8765", str(tmp_path / "m"), SECRET, "https://music.example.com"
    )
    source = server.store.direct_source
    assert source.external_url == "https://music.example.com"
    # Saved again without it: home only.
    server.set_direct_source("http://nas:8765", str(tmp_path / "m"))
    assert server.store.direct_source.external_url == ""

    (tmp_path / "m").mkdir()
    song_file = tmp_path / "m" / "a.mp3"
    song_file.write_bytes(b"ID3")
    catalog = SimpleNamespace(
        index=SimpleNamespace(songs={"s1": _song(song_file)}),
        song_for_path=lambda p: None,
    )
    frames: list = []
    transfers = LinkTransfers(
        lambda device, message: frames.append(message),
        lambda: ["p1"],
        lambda: tmp_path / "received",
        lambda: None,
        lambda owner: None,
        lambda: catalog,
        lambda: None,
    )
    monkeypatch.setattr(link_direct, "current", lambda: source)
    monkeypatch.setattr(link_send_format, "current", lambda: "")
    try:
        transfers.send_to_phone("p1", ["l:s1"])
        (offered,) = frames[-1]["songs"]
        home, outside = offered["urls"]
        assert offered["url"] == home and home.startswith("http://nas:8765/a.mp3?")
        assert outside.startswith("https://music.example.com/a.mp3?")
    finally:
        transfers.close()


def test_check_tries_the_outside_address_too(nas):
    root, port = nas
    base = f"http://127.0.0.1:{port}"
    both = link_direct.check(
        link_direct.DirectSource(base, str(root), SECRET, f"http://localhost:{port}")
    )
    assert both["ok"] and both["outside"]["ok"]
    unreachable = f"http://127.0.0.1:{_free_port()}"
    away = link_direct.check(
        link_direct.DirectSource(base, str(root), SECRET, unreachable), timeout=2
    )
    assert away["ok"] and not away["outside"]["ok"]
    assert "reach" in away["outside"]["message"]
    home_only = link_direct.check(link_direct.DirectSource(base, str(root), SECRET))
    assert "outside" not in home_only


@pytest.mark.parametrize(
    ("mount", "path", "relative"),
    [
        ("/mnt/musica", "/mnt/musica/Ann/a.mp3", "Ann/a.mp3"),
        ("/mnt/musica/", "/mnt/other/a.mp3", None),
        ("Z:\\musica\\", "Z:\\musica\\Ann\\a.mp3", "Ann/a.mp3"),
        ("Z:\\Musica", "z:\\musica\\Ann\\a.mp3", "Ann/a.mp3"),
        ("\\\\nas\\musica", "\\\\nas\\musica\\Ann\\a.mp3", "Ann/a.mp3"),
        ("Z:\\musica", "Z:\\other\\a.mp3", None),
    ],
)
def test_a_library_folder_may_be_a_windows_path(mount, path, relative):
    clean = link_direct.normalize_mount(mount)
    assert clean
    assert link_direct.relative_path(path, clean) == relative


@pytest.mark.parametrize("mount", ["", "musica", "C:musica", "./musica"])
def test_a_relative_library_folder_is_refused(mount):
    assert link_direct.normalize_mount(mount) == ""
