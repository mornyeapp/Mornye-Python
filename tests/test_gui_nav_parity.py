"""Navigation parity between the interface styles (Fase 0, voce 3 of
``docs/design-system-plan.md``).

Every page reachable from the navigation in one style (Music, Modern) must
be reachable in the other, at the desktop size and on a phone: the sidebar
or the rail (on a phone, the bottom bar) and the bar at the top are read for
the entries a user can see, and each entry counts by what it opens (its
``data-onclick``). A rule in one style's sheet that hides an entry, or a
rail that has no room for it, shows up as a difference.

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

STYLES = ("music", "modern")
SIZES = {"desktop": (1280, 800), "phone": (375, 812)}

#: The entries on screen in the navigation: what each one opens. An entry
#: pushed out of a rail that cannot scroll is not reachable, so only what
#: lies inside the window counts.
VISIBLE_ENTRIES = """() => [...document.querySelectorAll(
    '#sidebar [data-onclick], #titlebar [data-onclick], nav [data-onclick]'
  )].filter(el => {
    const r = el.getBoundingClientRect();
    const cs = getComputedStyle(el);
    return r.width > 0 && r.height > 0 && cs.visibility !== 'hidden'
      && r.bottom > 0 && r.top < innerHeight && r.right > 0 && r.left < innerWidth;
  }).map(el => el.getAttribute('data-onclick').replace(/\\s+/g, ' ').trim())"""


def _entries(url: str, browser, style: str, size: tuple[int, int]) -> set[str]:
    page = browser.new_page(viewport={"width": size[0], "height": size[1]})
    page.add_init_script(
        f"try {{ localStorage.setItem('mornye-style', '{style}'); }} catch (e) {{}}"
    )
    page.goto(url, wait_until="networkidle")
    page.wait_for_function("typeof switchView === 'function'")
    page.wait_for_timeout(400)
    found = set(page.evaluate(VISIBLE_ENTRIES))
    page.close()
    return found


@pytest.mark.xfail(
    strict=True,
    reason="the styles still build their own navigation: design-system-plan "
    "voce 13 makes it one list (remove this mark there)",
)
def test_every_page_is_reachable_in_both_styles():
    sys.path.insert(0, str(Path(__file__).with_name("visual")))
    from capture_gui import _server  # type: ignore[import-not-found]
    from playwright.sync_api import sync_playwright

    gaps: list[str] = []
    with (
        tempfile.TemporaryDirectory() as tmp,
        _server(Path(tmp)) as url,
        sync_playwright() as pw,
    ):
        browser = pw.chromium.launch(channel="chrome", headless=True)
        try:
            for size_name, size in SIZES.items():
                seen = {style: _entries(url, browser, style, size) for style in STYLES}
                for style in STYLES:
                    other = next(s for s in STYLES if s != style)
                    for entry in sorted(seen[style] - seen[other]):
                        gaps.append(f"{size_name}: only in {style}: {entry}")
        finally:
            browser.close()
    assert not gaps, "\n".join(gaps)
