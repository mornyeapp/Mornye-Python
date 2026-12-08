"""Let a phone fetch a song straight from the server the library is on.

The library here is often a network share mounted on this computer (the NAS
at ``/Volumes/musica``). Sent through Link, each song then crosses the
network twice: server → this computer → phone. With a direct source set
(``directSource`` in ``server.json``), a song offered to a phone as stored
also carries a ``url`` on that server, which the phone downloads instead;
it falls back to the Subsonic ``download`` through this computer when the
url cannot be reached (away from home) or fails.

The server side is any Mornye with "Serve this library to phones" on
(``directServe`` in ``server.json``, DirectFileServer here): a read-only
HTTP server for its library folder that answers only urls signed with the
shared key and not yet expired. No share password ever reaches the phone.
A song sent in a smaller format (link_send_format) has no url: the copy is
made on the computer that sends it. Without a desktop, the same server runs
with ``python -m mornye.core.connect.link_direct <folder>``.

A url is ``<base>/<quoted path under the mount>?e=<expires>&s=<signature>``,
the signature an HMAC-SHA256 of ``<path>\\n<expires>`` (the path unquoted,
``/``-separated, without a leading ``/``).
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import mimetypes
import os
import re
import secrets
import sys
import threading
import time
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path, PurePath, PurePosixPath, PureWindowsPath
from typing import Any
from urllib.parse import parse_qs, quote, unquote, urlsplit

logger = logging.getLogger(__name__)

#: How long a url stays good: long enough for a large transfer to reach
#: its last song (the phone fetches them one after another).
URL_TTL_S = 24 * 3600


@dataclass(frozen=True)
class DirectSource:
    """The server a phone fetches songs from: ``url`` at home, and
    ``external_url`` (optional) from outside, e.g. a domain behind HTTPS or
    a VPN address. A signature covers the path, not the host, so one url's
    signature is good on both."""

    url: str
    mount: str
    secret: str
    external_url: str = ""

    @classmethod
    def parse(cls, raw: Any) -> DirectSource | None:
        """The saved ``directSource``, or None when it is missing or unusable."""
        if not isinstance(raw, dict):
            return None
        url = normalize_url(raw.get("url"))
        mount = normalize_mount(raw.get("mount"))
        secret = str(raw.get("secret") or "")
        if not url or not mount or len(secret) < 32:
            return None
        external = normalize_url(raw.get("externalUrl"))
        return cls(url, mount, secret, external if external != url else "")

    def public(self) -> dict[str, Any]:
        """As the settings show it: never the secret."""
        return {
            "url": self.url,
            "mount": self.mount,
            **({"externalUrl": self.external_url} if self.external_url else {}),
        }

    def bases(self) -> list[str]:
        """The server's addresses, in the order a phone tries them."""
        return [self.url, *([self.external_url] if self.external_url else [])]

    def urls_for(self, path: Path | str, now: float | None = None) -> list[str]:
        """The signed urls of `path` on each address (home first); none
        when it is not under the mount."""
        relative = relative_path(path, self.mount)
        if relative is None:
            return []
        expires = int(now if now is not None else time.time()) + URL_TTL_S
        signature = sign(self.secret, relative, expires)
        tail = f"/{quote(relative, safe='/')}?e={expires}&s={signature}"
        return [base + tail for base in self.bases()]

    def url_for(self, path: Path | str, now: float | None = None) -> str | None:
        """The signed url of `path` at home, or None when it is not under
        the mount."""
        urls = self.urls_for(path, now)
        return urls[0] if urls else None


def normalize_url(value: Any) -> str:
    """An http(s) base url without a trailing ``/``, else ""."""
    text = str(value or "").strip().rstrip("/")
    try:
        parts = urlsplit(text)
    except ValueError:
        return ""
    if parts.scheme not in {"http", "https"} or not parts.hostname:
        return ""
    if parts.query or parts.fragment or parts.username or parts.password:
        return ""
    return text


def _pure(mount: str) -> PurePath:
    """`mount` as the kind of path it is: ``/``-rooted on Linux and macOS,
    ``C:\\`` or ``\\\\nas\\share`` on Windows."""
    return PurePosixPath(mount) if mount.startswith("/") else PureWindowsPath(mount)


def normalize_mount(value: Any) -> str:
    """An absolute folder path without a trailing separator, else ""."""
    text = str(value or "").strip()
    if not text:
        return ""
    pure = _pure(text)
    return str(pure) if pure.is_absolute() else ""


def relative_path(path: Path | str, mount: str) -> str | None:
    """`path` under `mount`, ``/``-separated; None outside it or when it
    climbs out with ``..``."""
    pure = type(_pure(mount))(str(path))
    try:
        relative = pure.relative_to(mount)
    except ValueError:
        return None
    parts = relative.parts
    if not parts or any(part in {"", ".", ".."} for part in parts):
        return None
    return "/".join(parts)


def sign(secret: str, relative: str, expires: int) -> str:
    message = f"{relative}\n{expires}".encode()
    return hmac.new(secret.encode(), message, hashlib.sha256).hexdigest()


def verify(
    secret: str, relative: str, expires: Any, signature: Any, now: float
) -> bool:
    """Whether a url's signature is right and it has not expired."""
    try:
        when = int(str(expires))
    except ValueError:
        return False
    if when < now or when > now + URL_TTL_S + 60:
        return False
    return hmac.compare_digest(sign(secret, relative, when), str(signature or ""))


def new_secret() -> str:
    return secrets.token_hex(32)


#: The port a library is served on unless another is chosen.
DEFAULT_PORT = 8765
_RANGE = re.compile(r"^bytes=(\d*)-(\d*)$")
_CHUNK = 1 << 20


def resolve(root: Path, relative: str) -> Path | None:
    """The file `relative` names under `root`, or None outside it."""
    parts = relative.split("/")
    if not relative or any(part in {"", ".", ".."} for part in parts):
        return None
    target = (root / relative).resolve()
    if not target.is_relative_to(root) or not target.is_file():
        return None
    return target


def make_handler(root: Path, secret: str) -> type[BaseHTTPRequestHandler]:
    """Answers GET/HEAD of a signed url under `root`, with byte ranges."""

    class Handler(BaseHTTPRequestHandler):
        server_version = "MornyeDirect/1"

        def do_HEAD(self) -> None:  # noqa: N802
            self._answer(body=False)

        def do_GET(self) -> None:  # noqa: N802
            self._answer(body=True)

        def _answer(self, body: bool) -> None:
            parts = urlsplit(self.path)
            relative = unquote(parts.path.lstrip("/"))
            query = parse_qs(parts.query)
            expires = (query.get("e") or [""])[0]
            signature = (query.get("s") or [""])[0]
            if not verify(secret, relative, expires, signature, time.time()):
                self.send_error(403)
                return
            target = resolve(root, relative)
            if target is None:
                self.send_error(404)
                return
            size = target.stat().st_size
            start, end, status = 0, size - 1, 200
            header = self.headers.get("Range")
            if header:
                match = _RANGE.match(header.strip())
                if not match or match.groups() == ("", ""):
                    self._unsatisfiable(size)
                    return
                first, last = match.groups()
                if first:
                    start = int(first)
                    end = min(int(last), size - 1) if last else size - 1
                else:
                    start = max(0, size - int(last))
                if start > end or start >= size:
                    self._unsatisfiable(size)
                    return
                status = 206
            length = end - start + 1
            self.send_response(status)
            kind = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(length))
            self.send_header("Accept-Ranges", "bytes")
            if status == 206:
                self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            self.end_headers()
            if not body:
                return
            with target.open("rb") as handle:
                handle.seek(start)
                left = length
                while left > 0:
                    chunk = handle.read(min(_CHUNK, left))
                    if not chunk:
                        break
                    try:
                        self.wfile.write(chunk)
                    except (BrokenPipeError, ConnectionResetError):
                        return
                    left -= len(chunk)

        def _unsatisfiable(self, size: int) -> None:
            self.send_response(416)
            self.send_header("Content-Range", f"bytes */{size}")
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, fmt: str, *args: Any) -> None:
            # Never the query: it holds the signature.
            logger.debug(
                "[direct] %s %s %s",
                self.command,
                urlsplit(self.path).path,
                args[1] if len(args) > 1 else "",
            )

    return Handler


class DirectFileServer:
    """This device serving its library folder on signed urls (the switch
    "Serve this library to phones" in Settings › Mornye Link)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self.root = ""
        self.error = ""

    @property
    def port(self) -> int:
        server = self._server
        return int(server.server_address[1]) if server is not None else 0

    def running(self) -> bool:
        return self._server is not None

    def start(self, root: str, secret: str, port: int, host: str = "") -> None:
        """Serve `root` (restarting when it, the key or the port changed);
        a failure is kept in `error`, not raised."""
        with self._lock:
            folder = Path(root).expanduser().resolve() if root else None
            server = self._server
            if (
                server is not None
                and str(folder) == self.root
                and getattr(server, "mornye_secret", "") == secret
                and self.port == port
            ):
                return
            self._stop()
            self.error = ""
            if folder is None or not folder.is_dir():
                self.error = "There is no library folder to serve"
                return
            try:
                server = ThreadingHTTPServer(
                    (host or "0.0.0.0", port),  # noqa: S104
                    make_handler(folder, secret),
                )
            except OSError as exc:
                self.error = f"Port {port} is not free: {exc.strerror or exc}"
                logger.warning("[direct] not started: %s", exc)
                return
            server.daemon_threads = True
            server.mornye_secret = secret  # type: ignore[attr-defined]
            self._server, self.root = server, str(folder)
            self._thread = threading.Thread(
                target=server.serve_forever, name="mornye-direct", daemon=True
            )
            self._thread.start()
            logger.info("[direct] serving %s on port %s", folder, self.port)

    def stop(self) -> None:
        with self._lock:
            self._stop()
            self.error = ""

    def _stop(self) -> None:
        server, self._server = self._server, None
        if server is not None:
            server.shutdown()
            server.server_close()
        if self._thread is not None:
            self._thread.join(5)
        self._thread, self.root = None, ""


def _first_song(folder: str, limit: int = 2000) -> Path | None:
    """A song file under `folder`, to try a url with (bounded: a share can
    be large and slow to list)."""
    seen = 0
    for base, dirs, files in os.walk(folder):
        dirs[:] = sorted(d for d in dirs if not d.startswith("."))
        for name in sorted(files):
            seen += 1
            if seen > limit:
                return None
            if not name.startswith(".") and Path(name).suffix.lower() in {
                ".flac",
                ".mp3",
                ".m4a",
                ".ogg",
                ".opus",
                ".wav",
                ".aiff",
                ".aif",
            }:
                return Path(base) / name
    return None


def _head(url: str, timeout: float) -> tuple[bool, str]:
    """Whether a signed HEAD of `url` is answered with the song, and why not."""
    import urllib.error
    import urllib.request

    request = urllib.request.Request(url, method="HEAD")  # noqa: S310
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310
            ok = response.status in {200, 206}
    except urllib.error.HTTPError as exc:
        if exc.code == 403:
            return False, "the server refused the key"
        if exc.code == 404:
            return False, "the server does not have that song: check the folder"
        return False, f"the server answered {exc.code}"
    except (OSError, ValueError) as exc:
        reason = getattr(exc, "reason", exc)
        return False, f"could not reach the server: {reason}"
    if not ok:
        return False, "the server did not send the song"
    return True, "reached"


def check(source: DirectSource, timeout: float = 5.0) -> dict[str, Any]:
    """Whether a phone could fetch a song from `source` now: a signed HEAD
    of a song under the mount on each address, as this computer sees it.
    ``ok`` is the home address's answer; ``outside`` the other one's, which
    from home may fail where a phone outside would not (a router that does
    not loop its own public address back)."""
    song = _first_song(source.mount)
    if song is None:
        return {"ok": False, "message": f"No songs found in {source.mount}"}
    urls = source.urls_for(song)
    if not urls:
        return {"ok": False, "message": "That song is not in the library folder"}
    ok, why = _head(urls[0], timeout)
    result: dict[str, Any] = {
        "ok": ok,
        "message": f"Reached: {song.name} is served" if ok else why.capitalize(),
    }
    if len(urls) > 1:
        outside_ok, outside_why = _head(urls[1], timeout)
        result["outside"] = {
            "ok": outside_ok,
            "message": "Reached" if outside_ok else outside_why.capitalize(),
        }
    return result


def current() -> DirectSource | None:
    """The direct source set in the settings, if any."""
    try:
        from ...link_server import get_link_server

        return get_link_server().store.direct_source
    except Exception:
        return None


def main(argv: list[str] | None = None) -> int:
    """Serve a folder without a desktop: the key from MORNYE_DIRECT_SECRET
    (the one Settings › Mornye Link shows on the computer that sends)."""
    import argparse

    parser = argparse.ArgumentParser(
        prog="python -m mornye.core.connect.link_direct",
        description="Serve a music folder to Mornye phones on signed urls.",
    )
    parser.add_argument("root", help="the music folder")
    parser.add_argument("--host", default="0.0.0.0")  # noqa: S104
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    args = parser.parse_args(argv)
    secret = os.environ.get("MORNYE_DIRECT_SECRET", "")
    if len(secret) < 32:
        parser.error("set MORNYE_DIRECT_SECRET (at least 32 characters)")
    root = Path(args.root).resolve()
    if not root.is_dir():
        parser.error(f"{root} is not a folder")
    server = ThreadingHTTPServer((args.host, args.port), make_handler(root, secret))
    print(f"Serving {root} on {args.host}:{args.port}", file=sys.stderr)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


__all__ = [
    "DEFAULT_PORT",
    "DirectFileServer",
    "DirectSource",
    "URL_TTL_S",
    "check",
    "current",
    "make_handler",
    "new_secret",
    "normalize_mount",
    "normalize_url",
    "relative_path",
    "resolve",
    "sign",
    "verify",
]


if __name__ == "__main__":
    sys.exit(main())
