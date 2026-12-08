"""The desktop window's HTTP server never lets the web view cache the
frontend, and a cache from an older frontend is dropped (mornye/gui_http.py)."""

from __future__ import annotations

import socket
import time
import urllib.request
from pathlib import Path

from webview import http as webview_http

from mornye.gui_http import NoStoreBottleServer, clear_stale_webview_cache


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _get(url: str):
    deadline = time.monotonic() + 5
    while True:
        try:
            return urllib.request.urlopen(url, timeout=2)
        except OSError:
            if time.monotonic() > deadline:
                raise
            time.sleep(0.05)


def test_frontend_is_sent_as_never_cached(tmp_path: Path) -> None:
    (tmp_path / "js").mkdir()
    (tmp_path / "index.html").write_text("<!doctype html>", encoding="utf-8")
    (tmp_path / "js" / "app.js").write_text("1", encoding="utf-8")
    (tmp_path / "logo.png").write_bytes(b"\x89PNG")
    original = webview_http.ThreadedAdapter

    address, _, _ = NoStoreBottleServer.start_server(
        [str(tmp_path / "index.html")], _free_port()
    )

    # The adapter swap does not outlive the call.
    assert webview_http.ThreadedAdapter is original
    for path in ("index.html", "js/app.js"):
        headers = _get(address + path).headers
        assert (
            headers["Cache-Control"] == "no-store, no-cache, must-revalidate, max-age=0"
        )
        assert headers["Pragma"] == "no-cache"
    # Images keep their usual caching.
    assert "no-store" not in (_get(address + "logo.png").headers["Cache-Control"] or "")


def test_cache_dropped_only_when_the_frontend_changes(tmp_path: Path) -> None:
    storage = tmp_path / "webview"
    html = tmp_path / "index.html"
    html.write_text("<!doctype html>", encoding="utf-8")
    cache = storage / "cache"
    cache.mkdir(parents=True)
    (cache / "entry").write_text("old", encoding="utf-8")
    (storage / "localstorage").mkdir()

    assert clear_stale_webview_cache(str(storage), str(html), "2.3.0")
    assert not cache.exists()
    assert (storage / "localstorage").is_dir()

    cache.mkdir()
    assert not clear_stale_webview_cache(str(storage), str(html), "2.3.0")
    assert cache.exists()

    # A new version clears it again.
    assert clear_stale_webview_cache(str(storage), str(html), "2.3.1")
    assert not cache.exists()
