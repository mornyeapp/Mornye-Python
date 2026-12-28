"""The regrouped Settings page lost no control.

``settings_controls.json`` lists the 232 inputs, selects, buttons and
textareas the page had when it was eight tabs behind "Save Changes": by id,
else by handler, else by the data attribute that tells it apart.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from html.parser import HTMLParser
from pathlib import Path

HERE = Path(__file__).parent
FRONT = HERE.parent / "mornye" / "frontend"

#: Removed on purpose: Save Changes (settings save themselves), the eight tabs
#: (six groups now) and the button that only jumped to the next tab.
REMOVED = {
    "#settings-save-btn",
    "openExtensionsSettings()",
    *(
        f"switchTab('{tab}',this)"
        for tab in ("appearance", "playback", "metadata", "connections")
    ),
    "switchTab('extensions',this)",
    "switchTab('system',this)",
}
#: Same control, new handler.
CHANGED = {"switchTab('files')": "openSetting('network-destination-profile')"}


class _Controls(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.keys: list[str] = []

    def handle_starttag(self, tag: str, attrs: list) -> None:
        a = dict(attrs)
        key = f"#{a['id']}" if a.get("id") else None
        for name in ("data-onclick", "data-onchange", "data-onkeydown"):
            key = key or a.get(name)
        if not a.get("id"):
            for name in ("data-a", "data-band", "data-np-spdif"):
                if name in a:
                    key = f"[{name}={a[name]}]"
        if key and tag in ("input", "select", "button", "textarea"):
            self.keys.append(key)


def _page_controls() -> Counter:
    html = (FRONT / "index.html").read_text(encoding="utf-8")
    # Settings and, after it, the Extensions page its extension controls
    # moved to.
    start = html.index('id="view-settings"')
    end = html.index('id="view-queue"', start)
    assert start < html.index('id="view-extensions"') < end
    parser = _Controls()
    parser.feed(html[start:end])
    return Counter(parser.keys)


def test_every_setting_control_is_still_in_the_page_once() -> None:
    before = json.loads((HERE / "settings_controls.json").read_text("utf-8"))
    assert len(before) == 232
    now = _page_controls()
    expected = [CHANGED.get(key, key) for key in before if key not in REMOVED]
    assert [key for key in expected if now[key] != 1] == []
    assert [key for key in REMOVED if now[key]] == []


def test_the_groups_each_have_a_show_more() -> None:
    html = (FRONT / "index.html").read_text(encoding="utf-8")
    groups = re.findall(r'<div class="tc(?: active)?" id="tc-(\w+)"', html)
    assert groups == ["sources", "downloads", "files", "sound", "devices", "app"]
    for group in groups:
        assert html.count(f'aria-controls="more-{group}"') == 1
        assert f'id="more-{group}"' in html
