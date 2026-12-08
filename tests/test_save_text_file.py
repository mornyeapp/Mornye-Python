"""save_text_file: the desktop window's way to save an export.

The window's WebKit opened an `<a download>` blob link in place of the app,
with no way back, so exports go through the native Save dialog instead.
"""

from __future__ import annotations

from pathlib import Path

from mornye.app import MornyeAPI
from mornye.webapp import ALLOWED_METHODS


class _Window:
    def __init__(self, result):
        self.result = result
        self.calls: list[dict] = []

    def create_file_dialog(self, dialog_type, **kwargs):
        self.calls.append({"type": dialog_type, **kwargs})
        return self.result


def _api(window) -> MornyeAPI:
    api = MornyeAPI.__new__(MornyeAPI)
    api._window = window
    return api


def test_writes_where_the_dialog_says(tmp_path: Path) -> None:
    target = tmp_path / "backup.json"
    window = _Window((str(target),))
    res = _api(window).save_text_file("Mornye backup.json", '{"a": "è"}')
    assert res == {"status": "ok", "path": str(target)}
    assert target.read_text(encoding="utf-8") == '{"a": "è"}'
    assert window.calls[0]["save_filename"] == "Mornye backup.json"


def test_suggested_name_cannot_carry_a_path(tmp_path: Path) -> None:
    window = _Window(None)
    _api(window).save_text_file("../../etc/passwd", "x")
    assert window.calls[0]["save_filename"] == "passwd"


def test_cancel_writes_nothing() -> None:
    assert _api(_Window(None)).save_text_file("a.txt", "x") == {"status": "cancelled"}
    assert _api(_Window(())).save_text_file("a.txt", "x") == {"status": "cancelled"}


def test_without_a_window_the_page_downloads_itself() -> None:
    assert _api(None).save_text_file("a.txt", "x") == {"status": "unsupported"}


def test_write_error_is_reported(tmp_path: Path) -> None:
    window = _Window(str(tmp_path / "missing" / "a.txt"))
    res = _api(window).save_text_file("a.txt", "x")
    assert res["status"] == "error"


def test_not_reachable_over_web() -> None:
    assert "save_text_file" not in ALLOWED_METHODS


def test_no_export_builds_its_own_blob_link() -> None:
    front = Path(__file__).resolve().parents[1] / "mornye" / "frontend"
    for js in [*front.glob("*.js"), *(front / "js").glob("*.js")]:
        if js.name in {"app.js", "sw.js"}:
            continue
        assert "createObjectURL" not in js.read_text(encoding="utf-8"), js.name
