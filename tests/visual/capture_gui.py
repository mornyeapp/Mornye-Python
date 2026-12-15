"""Screenshot every GUI view in both interface styles: the visual baseline.

Fase 0, voce 1 of ``docs/design-system-plan.md`` (first written for
``docs/redesign-plan.md``). Starts ``mornye --web`` against an empty,
throw-away data folder (nothing from this machine reaches a picture), opens
it in Chrome through Playwright, and saves the ten views in the dark and the
light theme at three widths (a desktop window, 768 and 375) for each
interface style, Music and Modern: one folder per style.

Needs ``pip install playwright`` and Google Chrome (``channel="chrome"``, so
Playwright downloads no browser of its own). Not part of the test suite:
the pictures are compared by eye, or by name with ``--compare``, which only
reports which files differ — pixels move with fonts and anti-aliasing.

    python tests/visual/capture_gui.py                 # → tests/visual/out/gui
    python tests/visual/capture_gui.py --views home settings --widths 375
    python tests/visual/capture_gui.py --style modern \
        --compare tests/visual/baseline/gui
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import os
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]

VIEWS: tuple[str, ...] = (
    "home",
    "explore",
    "player",
    "queue",
    "history",
    "local",
    "following",
    "stats",
    "logs",
    "settings",
)
#: js/scenes.js: the page in a fixed, made-up state (``/?scene=<name>``),
#: photographed as ``scene-<name>_<width>_<theme>.png``.
SCENES: tuple[str, ...] = (
    "library-long",
    "scanning",
    "queue-errors",
    "empty",
    "long-names",
    "no-covers",
    "history",
)
#: name → (width, height). "desktop" is the default pywebview window.
WIDTHS: dict[str, tuple[int, int]] = {
    "desktop": (1280, 800),
    "768": (768, 1024),
    "375": (375, 812),
}
THEMES: tuple[str, ...] = ("dark", "light")
#: The interface styles (Settings → General → Interface Style), stored as
#: ``mornye-style`` the way boot-head.js reads it before the first paint.
STYLES: tuple[str, ...] = ("music", "modern")


#: What Date.now() says during a capture (local time).
FIXED_TIME = "2026-01-15T15:00:00"
#: Run before every picture: what the server picks by the hour or at
#: random (Home's greeting) is pinned, so two runs give the same pixels.
PIN_VOLATILE = """() => {
  const title = document.getElementById('m-home-title');
  if (title && title.textContent.trim()) title.textContent = 'Good afternoon';
  document.querySelectorAll('.log-ts').forEach(el => { el.textContent = '15:00:00'; });
}"""


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _wait_for(port: int, proc: subprocess.Popen, timeout: float = 60.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise SystemExit(f"mornye --web exited early ({proc.returncode})")
        with (
            contextlib.suppress(OSError),
            socket.create_connection(("127.0.0.1", port), timeout=1),
        ):
            return
        time.sleep(0.3)
    raise SystemExit("mornye --web did not start in time")


@contextlib.contextmanager
def _server(home: Path):
    port = _free_port()
    env = {
        **os.environ,
        "HOME": str(home),
        "USERPROFILE": str(home),
        "MORNYE_DATA_DIR": str(home / ".mornye"),
        "MORNYE_CACHE_DIR": str(home / ".mornye" / ".cache"),
        "MORNYE_DOWNLOAD_DIR": "/Music/Mornye",
        "MORNYE_EXT_AUTO_INSTALL": "0",
    }
    proc = subprocess.Popen(
        [sys.executable, "-m", "mornye", "--web", "--port", str(port)],
        cwd=ROOT,
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        _wait_for(port, proc)
        yield f"http://127.0.0.1:{port}/"
    finally:
        proc.terminate()
        with contextlib.suppress(subprocess.TimeoutExpired):
            proc.wait(timeout=10)


def _page(browser, width_name: str, theme: str, style: str):
    width, height = WIDTHS[width_name]
    page = browser.new_page(
        viewport={"width": width, "height": height},
        color_scheme=theme,  # type: ignore[arg-type]
        reduced_motion="reduce",
    )
    # The same afternoon every run: Logs prints the time of each line (the
    # greeting, from the server, is pinned by PIN_VOLATILE).
    page.clock.set_fixed_time(FIXED_TIME)
    page.add_init_script(
        f"try {{ localStorage.setItem('mornye-theme-mode', '{theme}');"
        f" localStorage.setItem('mornye-style', '{style}'); }}"
        " catch (e) {}"
    )
    return page


def _freeze_typewriter(page) -> None:
    # The URL box types its example links out one character at a time;
    # freeze it, or every Home picture differs.
    page.evaluate(
        "() => { clearTimeout(phTimeout); runTypewriter = () => {};"
        " $('urlInput').placeholder = 'open.spotify.com/track/…'; }"
    )


def launch_browser(pw):
    """The installed Google Chrome, or the Chromium at the path in
    MORNYE_CAPTURE_BROWSER. Baselines are only comparable when taken with
    the same browser: text renders a little differently in each."""
    path = os.environ.get("MORNYE_CAPTURE_BROWSER")
    if path:
        return pw.chromium.launch(executable_path=path, headless=True)
    return pw.chromium.launch(channel="chrome", headless=True)


def _capture(
    url: str, out: Path, views, widths, themes, styles, scenes=()
) -> list[Path]:
    from playwright.sync_api import sync_playwright

    written: list[Path] = []
    with sync_playwright() as pw:
        browser = launch_browser(pw)
        try:
            for style, width_name, theme in (
                (s, w, t) for s in styles for w in widths for t in themes
            ):
                (out / style).mkdir(parents=True, exist_ok=True)
                page = _page(browser, width_name, theme, style)
                page.goto(url, wait_until="networkidle")
                page.wait_for_function("typeof switchView === 'function'")
                _freeze_typewriter(page)
                for view in views:
                    page.evaluate(
                        "([v, t]) => { switchView(v); applyTheme(t); }",
                        [view, theme],
                    )
                    page.wait_for_timeout(600)
                    page.evaluate(PIN_VOLATILE)
                    path = out / style / f"{view}_{width_name}_{theme}.png"
                    page.screenshot(path=str(path), full_page=False)
                    written.append(path)
                page.close()
            # The scenes at the desktop size and the phone's.
            for style, width_name, theme, scene in (
                (s, w, t, sc)
                for s in styles
                for w in widths
                if w in ("desktop", "375")
                for t in themes
                for sc in scenes
            ):
                page = _page(browser, width_name, theme, style)
                page.goto(f"{url}?scene={scene}", wait_until="networkidle")
                page.wait_for_selector("html[data-scene-ready]", state="attached")
                _freeze_typewriter(page)
                page.evaluate("t => applyTheme(t)", theme)
                page.wait_for_timeout(600)
                page.evaluate(PIN_VOLATILE)
                path = out / style / f"scene-{scene}_{width_name}_{theme}.png"
                page.screenshot(path=str(path), full_page=False)
                written.append(path)
                page.close()
        finally:
            browser.close()
    return written


#: Per-channel difference below which a pixel counts as unchanged. Two runs
#: of the same page differ by a pixel or two of anti-aliasing (measured: at
#: most 16 of 255); a real change of colour or layout is far above it.
_NOISE = 16
#: How many pixels may exceed it before a picture counts as changed.
_NOISY_PIXELS = 20


def _differs(a: Path, b: Path) -> bool:
    if a.read_bytes() == b.read_bytes():
        return False
    try:
        from PIL import Image, ImageChops
    except ImportError:
        return (
            hashlib.sha256(a.read_bytes()).digest()
            != hashlib.sha256(b.read_bytes()).digest()
        )
    with Image.open(a) as left, Image.open(b) as right:
        if left.size != right.size:
            return True
        diff = ImageChops.difference(left.convert("RGB"), right.convert("RGB"))
        red, green, blue = diff.split()
        # Per pixel, the largest of its three channel differences.
        worst = ImageChops.lighter(ImageChops.lighter(red, green), blue)
        # A stray anti-aliased pixel or two is noise; a change moves many.
        return sum(worst.histogram()[_NOISE + 1 :]) > _NOISY_PIXELS


def _compare(out: Path, baseline: Path, wanted: set[str]) -> int:
    """Lists the pictures that differ from `baseline`. `wanted` is every
    picture this run was asked for ("music/home_375_dark.png"): a baseline
    picture outside it was not taken, not missing."""
    changed = []
    for path in sorted(out.rglob("*.png")):
        name = path.relative_to(out)
        ref = baseline / name
        if not ref.exists():
            changed.append(f"new      {name}")
        elif _differs(ref, path):
            changed.append(f"changed  {name}")
    for name in sorted(wanted):
        if (baseline / name).exists() and not (out / name).exists():
            changed.append(f"missing  {name}")
    print("\n".join(changed) or "identical to the baseline")
    return 1 if changed else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("--out", type=Path, default=HERE / "out" / "gui")
    parser.add_argument("--views", nargs="+", choices=VIEWS, default=list(VIEWS))
    parser.add_argument(
        "--widths", nargs="+", choices=list(WIDTHS), default=list(WIDTHS)
    )
    parser.add_argument("--themes", nargs="+", choices=THEMES, default=list(THEMES))
    parser.add_argument(
        "--style",
        "--styles",
        dest="styles",
        nargs="+",
        choices=STYLES,
        default=list(STYLES),
        help="interface style(s) to capture (default: both)",
    )
    parser.add_argument(
        "--scenes",
        nargs="*",
        choices=SCENES,
        default=list(SCENES),
        help="scenes to capture (default: all; none with a bare --scenes)",
    )
    parser.add_argument("--compare", type=Path, help="baseline folder to diff against")
    args = parser.parse_args(argv)

    args.out.mkdir(parents=True, exist_ok=True)
    for old in args.out.rglob("*.png"):
        old.unlink()
    with tempfile.TemporaryDirectory(prefix="mornye-visual-") as tmp:
        with _server(Path(tmp)) as url:
            written = _capture(
                url,
                args.out,
                args.views,
                args.widths,
                args.themes,
                args.styles,
                args.scenes,
            )
    print(f"{len(written)} screenshots in {args.out}")
    if not args.compare:
        return 0
    wanted = {
        f"{style}/{view}_{width}_{theme}.png"
        for style in args.styles
        for view in args.views
        for width in args.widths
        for theme in args.themes
    } | {
        f"{style}/scene-{scene}_{width}_{theme}.png"
        for style in args.styles
        for scene in args.scenes
        for width in args.widths
        if width in ("desktop", "375")
        for theme in args.themes
    }
    return _compare(args.out, args.compare, wanted)


if __name__ == "__main__":
    raise SystemExit(main())
