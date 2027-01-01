"""N4: the GUI zoom (the "density" setting), 80% to 120% in even steps."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

import mornye.app as app_module
from mornye.app import MornyeAPI
from mornye.webapp import ALLOWED_METHODS

FRONT = Path(__file__).resolve().parents[1] / "mornye" / "frontend"


@pytest.fixture
def api(tmp_path, monkeypatch):
    settings_file = tmp_path / "gui-settings.json"
    monkeypatch.setattr(app_module, "cache_path", lambda *parts: settings_file)
    instance = MornyeAPI.__new__(MornyeAPI)
    instance.log = lambda *a, **k: None
    instance.settings_file = settings_file
    return instance


def test_save_density_merges_and_refuses_unknown_values(api):
    api.settings_file.write_text(json.dumps({"theme": "dark"}), encoding="utf-8")
    assert api.save_density("compact")["ok"]
    assert json.loads(api.settings_file.read_text()) == {
        "theme": "dark",
        "density": "compact",
    }
    assert not api.save_density("tiny")["ok"]


def test_reachable_from_the_web_ui():
    assert "save_density" in ALLOWED_METHODS
    assert "'save_density'" in (FRONT / "web-shim.js").read_text(encoding="utf-8")


def _zoom_table(text: str) -> dict[str, float]:
    match = re.search(r"\{ 'extra-compact': [^}]*\}", text)
    assert match, "zoom table not found"
    pairs = re.findall(r"'?([\w-]+)'?: ([\d.]+)", match.group(0))
    return {key: float(value) for key, value in pairs}


def test_applied_before_the_first_paint_and_on_change():
    head = (FRONT / "boot-head.js").read_text(encoding="utf-8")
    assert "mornye-density" in head
    assert "data-zoom" in head and "--page-zoom" in head
    html = (FRONT / "index.html").read_text(encoding="utf-8")
    assert 'id="config-density" data-onchange="changeDensity()"' in html


def test_zoom_levels_are_even_and_agree_everywhere():
    """The setting was "too random": uneven steps, and the compact levels
    also swapped in smaller row/spacing tokens on top of their zoom."""
    app_js = (FRONT / "app.js").read_text(encoding="utf-8")
    levels = _zoom_table(app_js)
    # The pre-paint copy in boot-head.js must match app.js exactly.
    assert _zoom_table((FRONT / "boot-head.js").read_text(encoding="utf-8")) == levels
    assert list(levels) == list(MornyeAPI.DENSITIES)
    factors = list(levels.values())
    assert levels["comfortable"] == 1
    steps = {round(b - a, 4) for a, b in zip(factors, factors[1:], strict=False)}
    assert steps == {0.1}
    # Each option says the zoom it applies.
    html = (FRONT / "index.html").read_text(encoding="utf-8")
    for key, factor in levels.items():
        assert re.search(
            rf'<option value="{key}"[^>]*>[^<]*\({round(factor * 100)}%\)<', html
        )
    # The zoom is the only thing a level changes: no density tokens on top.
    assert ':root[data-density="compact"]' not in (
        FRONT / "css" / "layout.css"
    ).read_text(encoding="utf-8")
    assert "data-density" not in app_js


def test_zoom_is_applied_absolutely_and_latest_call_wins():
    app_js = (FRONT / "app.js").read_text(encoding="utf-8")
    body = app_js[app_js.index("function applyPageZoom(") :]
    body = body[: body.index("\n}\n")]
    assert "call !== pageZoomCall" in body
    assert "*=" not in body  # never compounds on the previous zoom


def test_shortcuts_step_through_the_same_levels():
    app_js = (FRONT / "app.js").read_text(encoding="utf-8")
    block = app_js[app_js.index("function currentDensity()") :]
    block = block[: block.index("\n});\n")]
    assert "e.metaKey || e.ctrlKey" in block
    for key in ("'='", "'+'", "'-'", "'0'"):
        assert key in block
    assert "DENSITIES.indexOf(" in block and "setDensity(" in block


def test_large_density_is_offered_saved_and_zooms(api):
    assert api.save_density("large")["ok"]
    assert json.loads(api.settings_file.read_text())["density"] == "large"
    html = (FRONT / "index.html").read_text(encoding="utf-8")
    assert '<option value="large">' in html
    # The CSS fallback when the window can't zoom natively.
    assert ':root[data-zoom="css"] body { zoom:' in (
        FRONT / "css" / "layout.css"
    ).read_text(encoding="utf-8")


def test_set_page_zoom_rejects_junk_and_needs_a_window(api):
    api._window = None
    assert not api.set_page_zoom("big")["ok"]
    assert not api.set_page_zoom(1.15)["ok"]


def test_the_zoomed_body_has_no_viewport_height():
    """<body> is zoomed, and a viewport unit on it is scaled as well: on a
    phone at 110% the page ended under the bottom bar."""
    css = (FRONT / "css" / "layout.css").read_text(encoding="utf-8")
    assert "html { height: 100dvh; }" in css
    for selectors in re.findall(r"([^{};]+)\{[^{}]*height:\s*100[dsl]?vh", css):
        assert "body" not in selectors.split("*/")[-1]
