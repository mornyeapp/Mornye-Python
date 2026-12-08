"""The desktop window's local HTTP server, kept from serving a stale frontend.

``webview.start(http_server=True)`` serves ``frontend/`` through pywebview's
Bottle server. Its asset route sets ``Cache-Control: no-store`` and then
returns ``bottle.static_file()``, whose own response replaces those headers,
so the files go out with only ``Last-Modified``. The web view then keeps them
in its HTTP cache and, after an update, may run the previous version's
HTML, JS and CSS against the new backend.

:class:`NoStoreBottleServer` sends the same no-store headers the web mode
does (``_no_cache_frontend`` in ``webapp.py``) for HTML, JS and CSS.
:func:`clear_stale_webview_cache` drops the HTTP cache the web view already
holds when the frontend changed since the last launch: files cached by an
older version, before this header existed, would otherwise still be reused.
"""

from __future__ import annotations

import logging
import os
import shutil
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

from webview import http as webview_http

_log = logging.getLogger(__name__)

_NO_STORE_SUFFIXES = (".js", ".css", ".html", "/")
_NO_STORE_HEADERS = (
    ("Cache-Control", "no-store, no-cache, must-revalidate, max-age=0"),
    ("Pragma", "no-cache"),
    ("Expires", "0"),
)
_REPLACED = {name.lower() for name, _ in _NO_STORE_HEADERS}

#: The web view's HTTP cache under ``storage_path``. WebKitGTK keeps it in
#: ``cache``; other engines keep theirs elsewhere and are covered by the
#: headers alone.
_HTTP_CACHE_DIRS = ("cache",)
_MARKER = "frontend-stamp"


def no_store_frontend(
    app: Callable[..., Iterable[bytes]],
) -> Callable[..., Iterable[bytes]]:
    """WSGI middleware: HTML, JS and CSS responses are never cached."""

    def wrapped(
        environ: dict[str, Any], start_response: Callable[..., Any]
    ) -> Iterable[bytes]:
        path = environ.get("PATH_INFO") or "/"
        if not path.endswith(_NO_STORE_SUFFIXES):
            return app(environ, start_response)

        def start(
            status: str, headers: list[tuple[str, str]], exc_info: Any = None
        ) -> Any:
            kept = [(k, v) for k, v in headers if k.lower() not in _REPLACED]
            return start_response(status, kept + list(_NO_STORE_HEADERS), exc_info)

        return app(environ, start)

    return wrapped


class _NoStoreAdapter(webview_http.ThreadedAdapter):
    def run(self, handler: Any) -> None:
        super().run(no_store_frontend(handler))


class NoStoreBottleServer(webview_http.BottleServer):
    """pywebview's server, with the frontend sent as never cached."""

    @classmethod
    def start_server(cls, *args: Any, **kwargs: Any) -> Any:
        # start_server picks its adapter from the module at call time and
        # binds it before returning, so it is swapped only for this call.
        original = webview_http.ThreadedAdapter
        setattr(webview_http, "ThreadedAdapter", _NoStoreAdapter)
        try:
            return super().start_server(*args, **kwargs)
        finally:
            setattr(webview_http, "ThreadedAdapter", original)


def _frontend_stamp(html_path: str, version: str) -> str:
    try:
        mtime = int(os.path.getmtime(html_path))
    except OSError:
        mtime = 0
    return f"{version} {mtime}"


def clear_stale_webview_cache(storage_path: str, html_path: str, version: str) -> bool:
    """Empty the web view's HTTP cache when the frontend changed since last
    launch: a new version, or the same one installed again. Settings and
    localStorage are kept. Returns whether the cache was cleared."""
    root = Path(storage_path)
    marker = root / _MARKER
    stamp = _frontend_stamp(html_path, version)
    try:
        previous = marker.read_text(encoding="utf-8").strip()
    except OSError:
        previous = None
    if previous == stamp:
        return False
    for name in _HTTP_CACHE_DIRS:
        shutil.rmtree(root / name, ignore_errors=True)
    try:
        root.mkdir(parents=True, exist_ok=True)
        marker.write_text(stamp + "\n", encoding="utf-8")
    except OSError:
        _log.debug("could not record the frontend stamp", exc_info=True)
    return True
