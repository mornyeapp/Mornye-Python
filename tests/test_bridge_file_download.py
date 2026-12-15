"""`file.download` stages its bytes in a `.part` sibling.

Written straight to the output path, a download in progress sat in the
music folder under its final name: the library sync read it as a track
("[tagger] could not read tags from Prelude - Dou Wei.m4a: not a MP4
file"), and a request that then failed (HTTP 503) had already left an empty
file there for it to find. These drive the real _bridge.js under Node
against a local server.
"""

from __future__ import annotations

import http.server
import shutil
import threading
from pathlib import Path

import pytest

from mornye.extensions.runtime import JSRuntime

pytestmark = pytest.mark.skipif(
    shutil.which("node") is None, reason="needs Node to exercise the real bridge"
)

BODY = b"ftypM4A " + b"x" * 300_000
release = threading.Event()
halfway = threading.Event()


class _Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802
        if self.path == "/busy":
            self.send_response(503)
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("Content-Length", str(len(BODY)))
        self.end_headers()
        if self.path == "/short":
            self.wfile.write(BODY[:1000])
            self.wfile.flush()
            self.close_connection = True
            return
        if self.path == "/slow":
            self.wfile.write(BODY[:200_000])
            self.wfile.flush()
            halfway.set()
            release.wait(10)
            self.wfile.write(BODY[200_000:])
            return
        self.wfile.write(BODY)

    def log_message(self, *args: object) -> None:
        pass


@pytest.fixture
def server():
    release.clear()
    halfway.clear()
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_port}"
    release.set()
    srv.shutdown()


EXTENSION = """
registerExtension({
  initialize: function () {},
  fetchTo: function (url, outputPath) {
    return file.download(url, outputPath, {});
  }
});
"""


@pytest.fixture
def runtime(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("MORNYE_EXT_ALLOW_PRIVATE_NETWORK", "1")
    monkeypatch.setenv("MORNYE_EXT_WRITABLE_DIRS", str(tmp_path))
    ext = tmp_path / "probe.js"
    ext.write_text(EXTENSION)
    rt = JSRuntime(ext)
    rt.start()
    yield rt
    rt.stop()


def test_a_finished_download_takes_its_name_and_leaves_no_part(
    runtime, server, tmp_path
):
    out = tmp_path / "Track.m4a"
    result = runtime.call("fetchTo", f"{server}/ok", str(out))
    assert result["success"] is True, result
    assert out.read_bytes() == BODY
    assert not (tmp_path / "Track.m4a.part").exists()


def test_a_refused_download_leaves_nothing(runtime, server, tmp_path):
    out = tmp_path / "Track.m4a"
    result = runtime.call("fetchTo", f"{server}/busy", str(out))
    assert result["success"] is False and result["error"] == "HTTP 503", result
    assert list(tmp_path.glob("Track.m4a*")) == []


def test_a_cut_short_download_leaves_nothing(runtime, server, tmp_path):
    out = tmp_path / "Track.m4a"
    result = runtime.call("fetchTo", f"{server}/short", str(out))
    assert result["success"] is False, result
    assert list(tmp_path.glob("Track.m4a*")) == []


def test_the_final_name_appears_only_when_the_bytes_are_all_there(
    runtime, server, tmp_path
):
    out = tmp_path / "Track.m4a"
    results: list[dict] = []
    worker = threading.Thread(
        target=lambda: results.append(
            runtime.call("fetchTo", f"{server}/slow", str(out))
        )
    )
    worker.start()
    assert halfway.wait(10)
    part = tmp_path / "Track.m4a.part"
    for _ in range(100):
        if part.exists():
            break
        threading.Event().wait(0.05)
    assert part.exists() and not out.exists(), "mid-download: only the .part"
    release.set()
    worker.join(15)
    assert results and results[0]["success"] is True, results
    assert out.read_bytes() == BODY and not part.exists()
