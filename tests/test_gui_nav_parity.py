"""Every page is reachable from the navigation, at the desktop size and on a
phone: a primary destination or Settings (the gear on a phone), then the tabs above the page.

Opt-in like tests/test_gui_smoke.py (``MORNYE_TEST_BROWSER=1``, Playwright
and Google Chrome).
"""

from __future__ import annotations

import importlib.util
import os
import sys
import tempfile
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(
    os.environ.get("MORNYE_TEST_BROWSER") != "1"
    or importlib.util.find_spec("playwright") is None,
    reason="browser pass is opt-in: MORNYE_TEST_BROWSER=1 and Playwright",
)

SIZES = {"desktop": (1280, 800), "phone": (375, 812)}
#: Radio is left out: it has a tab only once turned on in Settings.
PAGES = {
    "home",
    "following",
    "player",
    "queue",
    "local",
    "stats",
    "settings",
    "logs",
}
ACTIVE = "() => document.querySelector('.view.active').id.slice(5)"


def _reached(url: str, browser, size: tuple[int, int]) -> set[str]:
    page = browser.new_page(viewport={"width": size[0], "height": size[1]})
    page.goto(url, wait_until="networkidle")
    page.wait_for_function("typeof openSection === 'function'")
    found = set()
    for entry in (
        "#sidebar [data-section=listen]",
        "#sidebar [data-section=library]",
        "#sidebar [data-section=downloads]",
        "#sidebar [data-section=upkeep]",
        "#sidebar [data-section=settings]:visible, #nav-settings:visible",
    ):
        page.click(entry)
        found.add(page.evaluate(ACTIVE))
        for tab in page.locator("#section-tabs [data-view]:visible").all():
            tab.click()
            found.add(page.evaluate(ACTIVE))
    page.close()
    return found


def test_every_page_is_reachable():
    sys.path.insert(0, str(Path(__file__).with_name("visual")))
    from capture_gui import _server, launch_browser  # type: ignore[import-not-found]
    from playwright.sync_api import sync_playwright

    with (
        tempfile.TemporaryDirectory() as tmp,
        _server(Path(tmp)) as url,
        sync_playwright() as pw,
    ):
        browser = launch_browser(pw)
        try:
            for name, size in SIZES.items():
                missing = PAGES - _reached(url, browser, size)
                assert not missing, f"{name}: {sorted(missing)}"
        finally:
            browser.close()
