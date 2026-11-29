"""The app script's files, in the order boot-tail.js loads them.

The app script was one file, app.js; it is now app.js plus js/*.js, classic
scripts that share one global scope. Tests that look for something in "the
app script" read all of them through app_source(), so moving a function
from one file to another never breaks a test that does not care where it is.
"""

from __future__ import annotations

import re
from pathlib import Path

FRONTEND = Path(__file__).resolve().parents[1] / "mornye" / "frontend"


def app_scripts() -> list[str]:
    """APP_SCRIPTS from boot-tail.js: paths relative to the frontend folder."""
    boot_tail = (FRONTEND / "boot-tail.js").read_text(encoding="utf-8")
    block = re.search(r"var APP_SCRIPTS = \[(.*?)\];", boot_tail, re.S)
    assert block, "boot-tail.js has no APP_SCRIPTS list"
    return re.findall(r"'([^']+\.js)'", block.group(1))


def app_source() -> str:
    """Every app script file's text, joined in load order."""
    return "\n".join(
        (FRONTEND / name).read_text(encoding="utf-8") for name in app_scripts()
    )


def app_source_over(client) -> str:
    """The same, fetched through a web app TestClient."""
    return "\n".join(client.get(f"/{name}").text for name in app_scripts())
