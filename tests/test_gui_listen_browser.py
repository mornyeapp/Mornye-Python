"""Listen, the first run and Now Playing in a real browser.

Opt-in like tests/test_gui_smoke.py (``MORNYE_TEST_BROWSER=1``, Playwright,
Google Chrome or MORNYE_CAPTURE_BROWSER). Each test starts its own
``mornye --web`` on a throw-away data folder, with a dead proxy and every
request that leaves this computer refused. ``MORNYE_TEST_PORT`` fixes the
port.
"""

from __future__ import annotations

import contextlib
import importlib.util
import json
import os
import subprocess
import sys
import urllib.request
import wave
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(
    os.environ.get("MORNYE_TEST_BROWSER") != "1"
    or importlib.util.find_spec("playwright") is None,
    reason="browser pass is opt-in: MORNYE_TEST_BROWSER=1 and Playwright",
)

ROOT = Path(__file__).resolve().parent.parent
DESKTOP, PHONE, SIDEWAYS = (1280, 800), (375, 667), (667, 375)
LRC = "".join(f"[00:{i:02d}.00]Line number {i} of the song\n" for i in range(0, 60, 3))


@pytest.fixture(scope="module")
def browser():
    sys.path.insert(0, str(ROOT / "tests" / "visual"))
    from capture_gui import launch_browser  # type: ignore[import-not-found]
    from playwright.sync_api import sync_playwright

    with sync_playwright() as pw:
        chrome = launch_browser(pw)
        yield chrome
        chrome.close()


def _songs(folder: Path) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    for name in ("a", "b"):
        with wave.open(str(folder / f"{name}.wav"), "wb") as out:
            out.setnchannels(1)
            out.setsampwidth(2)
            out.setframerate(8000)
            out.writeframes(bytes(2 * 8000 * 60))
    (folder / "a.lrc").write_text(LRC, encoding="utf-8")


class App:
    def __init__(self, url: str, music: Path):
        self.url = url
        self.music = music

    def call(self, name: str, *args):
        request = urllib.request.Request(
            f"{self.url}api/{name}",
            data=json.dumps(args).encode(),
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(request, timeout=10) as res:  # noqa: S310
            return json.loads(res.read())["result"]


@pytest.fixture
def serve(tmp_path):
    """serve(songs=…, done=…, env_folder=…, gone=…) starts the app."""
    from capture_gui import _free_port, _wait_for  # type: ignore[import-not-found]

    running: list[subprocess.Popen] = []

    def start(*, songs=True, done=True, env_folder=False, gone=""):
        home = tmp_path / "home"
        music = home / "Music" / "Mornye"
        data = tmp_path / "data"
        for folder in (home, music, data):
            folder.mkdir(parents=True, exist_ok=True)
        if songs:
            _songs(music)
        env = {k: v for k, v in os.environ.items() if not k.startswith("MORNYE_")}
        env.update(
            HOME=str(home),
            USERPROFILE=str(home),
            MORNYE_DATA_DIR=str(data),
            MORNYE_CACHE_DIR=str(data / ".cache"),
            MORNYE_EXT_AUTO_INSTALL="0",
            HTTP_PROXY="http://127.0.0.1:9",
            HTTPS_PROXY="http://127.0.0.1:9",
            NO_PROXY="localhost,127.0.0.1",
        )
        if env_folder:
            env["MORNYE_DOWNLOAD_DIR"] = str(music)
        if gone:
            seed = "from mornye.core import db; db.set_meta('download_dir', {!r})"
            value = json.dumps({"path": gone, "mount": False})
            subprocess.run(
                [sys.executable, "-c", seed.format(value)],
                cwd=ROOT,
                env=env,
                check=True,
            )
        port = int(os.environ.get("MORNYE_TEST_PORT") or _free_port())
        proc = subprocess.Popen(
            [sys.executable, "-m", "mornye", "--web", "--port", str(port)],
            cwd=ROOT,
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        running.append(proc)
        _wait_for(port, proc)
        assert proc.poll() is None, "the server did not start"
        app = App(f"http://127.0.0.1:{port}/", music)
        if done:
            app.call("finish_setup")
        return app

    yield start
    for proc in running:
        proc.terminate()
        with contextlib.suppress(subprocess.TimeoutExpired):
            proc.wait(timeout=10)


@pytest.fixture
def visit(browser):
    contexts = []
    errors: list[str] = []

    def open_page(app: App, size=DESKTOP):
        context = browser.new_context(
            viewport={"width": size[0], "height": size[1]}, reduced_motion="reduce"
        )
        contexts.append(context)
        context.route(
            "**/*",
            lambda route: (
                route.continue_()
                if route.request.url.startswith(app.url)
                else route.abort()
            ),
        )
        page = context.new_page()
        page.set_default_timeout(8000)
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto(app.url, wait_until="load")
        _until(page, "typeof switchView === 'function' && !!personalHome")
        return page

    yield open_page
    for context in contexts:
        context.close()
    assert not errors, errors


def _until(page, expression: str, arg=None) -> None:
    """page.wait_for_function evaluates in a way the page's CSP refuses."""
    for _ in range(160):
        if page.evaluate(expression, arg):
            return
        page.wait_for_timeout(50)
    raise AssertionError(f"never true: {expression}")


def _play(page, name: str) -> None:
    page.evaluate("openLibrary('songs')")
    _until(page, "lib.items.length === 2 && !lib.loading")
    page.evaluate(
        "name => { const at = lib.items.findIndex(t => t.path.endsWith(name));"
        " startPlayback(lib.items, at, false, false, null); }",
        f"{name}.wav",
    )
    _until(
        page,
        "n => playerQueue[playerIndex]?.path.endsWith(n) && playerEngine.duration > 0",
        f"{name}.wav",
    )


def _box(page, selector: str) -> dict:
    return page.eval_on_selector(selector, "el => el.getBoundingClientRect().toJSON()")


# 1 ─ the Lyrics Timing panel
def test_lyrics_timing_closes_and_covers_no_row(serve, visit):
    page = visit(serve())
    _play(page, "a")
    page.evaluate("openNowPlaying()")
    _until(page, "npLines.length > 0")
    is_open = "document.querySelector('#np-view .np-sync-controls').open"

    page.evaluate("npOpenSync()")
    panel, rows = _box(page, ".np-sync-panel"), _box(page, "#np-lyrics")
    assert panel["bottom"] <= rows["top"] or panel["right"] <= rows["left"], (
        panel,
        rows,
    )
    assert panel["bottom"] <= DESKTOP[1]

    page.click("#np-tab-queue")
    assert page.evaluate(is_open) is False
    page.evaluate("npOpenSync()")
    page.click("#np-tab-info")
    assert page.evaluate(is_open) is False

    page.evaluate("npOpenSync()")
    page.evaluate("playerNext()")  # the next song has no lyrics
    _until(page, "playerQueue[playerIndex].path.endsWith('b.wav')")
    _until(page, "npLines.length === 0")
    assert page.evaluate(is_open) is False
    page.evaluate("playerPrev(); playerPrev()")
    _until(page, "npLines.length > 0")
    assert page.evaluate(is_open) is False


# 2 ─ the folder picker from setup, by keyboard
def test_folder_picker_is_a_dialog_the_keyboard_can_leave(serve, visit):
    page = visit(serve(done=False))
    page.wait_for_selector("#setup:not(.hidden)")
    page.keyboard.press("Escape")
    assert page.is_visible("#setup")

    button = "#setup [data-onclick='setupChooseFolder()']"
    page.focus(button)
    page.keyboard.press("Enter")
    page.wait_for_selector("[role=dialog].folder-picker")
    inside = "!!document.activeElement.closest('.folder-picker')"
    _until(page, inside)
    for _ in range(12):
        page.keyboard.press("Tab")
        assert page.evaluate(inside)
    for _ in range(12):
        page.keyboard.press("Shift+Tab")
        assert page.evaluate(inside)
    page.keyboard.press("Escape")
    page.wait_for_selector(".folder-picker", state="detached")
    assert page.evaluate("s => document.activeElement.matches(s)", button)

    page.click("#setup-skip")
    page.wait_for_selector("#setup", state="hidden")
    assert page.evaluate("!!document.activeElement.closest('#view-home')")


# 3 ─ the position survives a reload
def test_a_seek_is_saved_and_so_is_a_reload(serve, visit):
    app = serve()
    page = visit(app)
    _play(page, "a")
    _until(page, "playerEngine.currentTime > 0.3")
    page.evaluate("playerEngine.pause()")
    page.wait_for_timeout(300)

    page.evaluate("playerEngine.currentTime = 20")
    page.wait_for_timeout(1800)
    assert app.call("get_resume_state")["state"]["position_s"] >= 19

    # Playing: nothing but the leaving page can tell how far it got.
    page.evaluate("playerEngine.play()")
    _until(page, "playerEngine.currentTime > 23")
    page.reload()
    # The page is gone before its last save is answered.
    for _ in range(25):
        page.wait_for_timeout(200)
        saved = app.call("get_resume_state")["state"]["position_s"]
        if saved >= 22.5:
            break
    assert saved >= 22.5


def test_leaving_sends_the_position_with_keepalive(serve, visit):
    page = visit(serve())
    _play(page, "a")
    page.evaluate(
        "() => { const real = window.fetch; window.__sent = [];"
        " window.fetch = (url, o) => { if (url.includes('save_resume'))"
        " window.__sent.push([!!o.keepalive, o.headers['Content-Type']]);"
        " return real(url, o); };"
        " window.dispatchEvent(new Event('pagehide')); }"
    )
    assert page.evaluate("window.__sent") == [[True, "application/json"]]


# 5 ─ radio first, on a phone
RADIO = (
    "({title: 'Some FM', artist: 'Radio', live: true, path: 'radio:x',"
    " stream: 'http://127.0.0.1:9/live'})"
)
FILL = "item => fillNowPlaying(item, {title: item.title, artist: item.artist})"


def test_radio_does_not_change_the_pane_a_phone_started_with(serve, visit):
    page = visit(serve(), PHONE)
    song = {"title": "s", "artist": "a", "path": "/x/s.flac"}
    page.evaluate(FILL, page.evaluate(RADIO))
    assert page.evaluate("npPane") == ""
    page.evaluate(FILL, song)
    assert page.evaluate("npPane") == ""


def test_a_pane_chosen_during_radio_is_kept(serve, visit):
    page = visit(serve())
    song = {"title": "s", "artist": "a", "path": "/x/s.flac"}
    page.evaluate(FILL, page.evaluate(RADIO))
    assert page.evaluate("npPane") == "queue"
    page.evaluate("npShow(npPane)")  # as openNowPlaying does
    page.evaluate(FILL, song)
    assert page.evaluate("npPane") == "lyrics"
    page.evaluate(FILL, page.evaluate(RADIO))
    page.evaluate("npShow('info')")
    page.evaluate(FILL, song)
    assert page.evaluate("npPane") == "info"


# 6 ─ the empty state
def test_files_never_scanned_are_offered_a_scan(serve, visit):
    page = visit(serve())
    page.wait_for_selector("#listen-empty:not(.hidden)")
    assert page.inner_text("#listen-empty h2") == "Your music is not listed yet"
    assert page.locator("#listen-empty .act-btn.primary:visible").count() == 1
    page.click("#listen-empty >> text=Scan your library")
    _until(page, "lib.items.length === 2 && !lib.loading")


def test_only_a_library_with_nothing_is_called_empty(serve, visit):
    app = serve(songs=False)
    page = visit(app)
    page.wait_for_selector("#listen-empty:not(.hidden)")
    assert page.inner_text("#listen-empty h2") == "Nothing in your library yet"
    assert not page.is_visible("#listen-empty >> text=Scan your library")
    app.call("create_player_playlist", "Mine")
    page = visit(app)
    page.wait_for_timeout(800)
    assert not page.is_visible("#listen-empty")


# 7 ─ choosing the folder that stands in
def test_the_notice_goes_when_the_stand_in_is_chosen(serve, visit, tmp_path):
    app = serve(gone=str(tmp_path / "unplugged"))
    page = visit(app)
    page.wait_for_selector("#listen-notice:not(.hidden)")
    page.wait_for_timeout(500)  # the boot's own label must not clear it
    assert page.is_visible("#listen-notice")
    app.call("set_download_dir", app.call("get_download_dir")["download_dir"])
    page.wait_for_selector("#listen-notice", state="hidden")


# 8 ─ a folder set by the server
def test_setup_shows_the_servers_folder_without_a_choice(serve, visit):
    app = serve(done=False, env_folder=True)
    page = visit(app)
    page.wait_for_selector("#setup:not(.hidden)")
    assert page.inner_text("#setup-folder") == str(app.music)
    assert not page.is_visible("#setup [data-onclick='setupChooseFolder()']")
    assert "Set by the server" in page.inner_text("#setup [data-step=folder]")


# 9 ─ a phone on its side
@pytest.mark.parametrize("size", [SIDEWAYS, (812, 375)])
def test_sideways_the_pane_has_most_of_the_height(serve, visit, size):
    page = visit(serve(), size)
    _play(page, "a")
    page.evaluate("openNowPlaying()")
    _until(page, "npLines.length > 0")
    for pane in ("lyrics", "queue"):
        page.evaluate(f"npShow('{pane}')")
        assert _box(page, f"#np-{pane}")["height"] >= 0.6 * size[1], pane
    for control in ("#np-seek", ".np-btn.np-play", "#np-tab-lyrics", "#np-more"):
        box = _box(page, control)
        assert box["bottom"] <= size[1] and box["right"] <= size[0], control
        assert box["top"] >= 0 and box["height"] >= 44, control


# 10 ─ the menu's Canvas switch and Settings' say the same
def test_hiding_canvas_moves_the_settings_switch(serve, visit):
    page = visit(serve())
    assert page.evaluate("$('np-canvas-enabled').checked")
    page.evaluate("setCanvasEnabled(false)")
    assert page.evaluate("$('np-canvas-enabled').checked") is False
    page.evaluate("setCanvasEnabled(true)")
    assert page.evaluate("$('np-canvas-enabled').checked") is True


# 11 ─ Info says only what applies
def test_info_of_radio_and_podcast_has_no_file_or_lrc_advice(serve, visit):
    page = visit(serve())
    episode = {
        "title": "Episode 1",
        "artist": "A show",
        "kind": "podcast",
        "path": "https://example.invalid/ep.mp3",
        "stream": "http://127.0.0.1:9/ep",
    }
    for item in (page.evaluate(RADIO), episode):
        page.evaluate(FILL, item)
        page.evaluate("npShow('info')")
        text = page.inner_text("#np-info")
        assert item["title"] in text
        assert "http" not in text and "File" not in text and "lrc" not in text, text
    book = {"title": "Ch 1", "kind": "book", "path": "/books/ch1.m4b"}
    page.evaluate(FILL, book)
    text = page.inner_text("#np-info")
    assert "/books/ch1.m4b" in text and "lrc" not in text


# 12 ─ Add with nothing to add
def test_an_empty_link_says_what_to_do(serve, visit):
    page = visit(serve(done=False))
    page.wait_for_selector("#setup:not(.hidden)")
    page.evaluate("setupNext()")
    page.click("#setup [data-onclick='setupAddSource()']")
    page.wait_for_selector("text=Paste a registry link first.")
    assert page.evaluate("document.activeElement.id") == "setup-source-url"


# 13 ─ a saved position past the end of the file
def test_resume_past_the_end_starts_again(serve, visit):
    app = serve()
    path = str(app.music / "a.wav")
    app.call("scan_music_library", [str(app.music)])
    app.call(
        "save_resume_state",
        {"path": path, "title": "a", "position_s": 500, "duration_s": 600},
    )
    page = visit(app)
    page.click("#listen-hero >> text=Resume")
    _until(page, "playerEngine.duration > 0 && !playerEngine.paused")
    page.wait_for_timeout(300)
    assert page.evaluate("playerEngine.currentTime") < 5


# ─ no player bar over the first run
def test_the_player_bar_is_not_shown_during_setup(serve, visit):
    for size in (DESKTOP, PHONE):
        page = visit(serve(done=False), size)
        page.wait_for_selector("#setup:not(.hidden)")
        assert not page.is_visible("#player-bar"), size
    page.click("#setup-skip")
    assert page.evaluate("getComputedStyle($('player-bar')).display") != "none"


# ─ the hero on a phone
def test_the_hero_is_compact_on_a_phone(serve, visit):
    app = serve()
    app.call("scan_music_library", [str(app.music)])
    app.call(
        "save_resume_state",
        {
            "path": str(app.music / "a.wav"),
            "title": "A very long title that will not fit on one line of a phone",
            "artist": "Somebody With A Long Name",
            "album": "Album",
            "position_s": 12,
            "duration_s": 60,
        },
    )
    page = visit(app, PHONE)
    page.wait_for_selector("#listen-hero:not(.hidden)")
    hero, cover = _box(page, "#listen-hero"), _box(page, ".lh-cover")
    parts = [
        _box(page, f".lh-{n}") for n in ("cover", "kicker", "title", "time", "actions")
    ]
    assert hero["height"] <= 200, (hero, parts)
    assert 88 <= cover["width"] <= 100, cover
    assert cover["right"] <= _box(page, ".lh-title")["left"]
    for button in page.query_selector_all(".lh-btn"):
        box = button.bounding_box()
        assert box["height"] >= 44 and box["x"] + box["width"] <= hero["right"]


# ─ the web folder picker wears the app's dialog
@pytest.mark.parametrize("size", [DESKTOP, PHONE])
def test_the_folder_picker_browses_and_says_what_it_cannot(
    serve, visit, tmp_path, size
):
    app = serve(done=False)
    home = tmp_path / "home"
    (home / "Empty").mkdir()
    locked = home / "Locked"
    locked.mkdir(mode=0o000)
    try:
        page = visit(app, size)
        page.click("#setup-folder-choose")
        card = ".folder-picker.api-modal .api-modal-card"
        row = ".folder-picker-list button"
        page.wait_for_selector(row)
        assert page.inner_text(f"{card} h2") == "Choose a folder"
        assert page.is_visible(f"{card} .act-btn.primary >> text=Use this folder")
        assert page.is_visible(f"{card} .act-btn.secondary >> text=Cancel")
        assert page.locator(f"{row} svg").count() == page.locator(row).count()
        assert _box(page, row)["height"] >= 44
        if size == PHONE:
            assert _box(page, card)["width"] == size[0]

        up = f"{card} >> text=Up one folder"
        page.click(f"{row} >> text=Locked")
        page.wait_for_selector("text=This folder cannot be opened.")
        assert page.is_disabled(f"{card} >> text=Use this folder")
        page.click(up)
        page.click(f"{row} >> text=Empty")
        page.wait_for_selector("text=No folders in here.")
        assert page.inner_text(".folder-picker-path").endswith("Empty")
        page.click(f"{card} >> text=Use this folder")
        page.wait_for_selector(".folder-picker", state="detached")
        _until(page, "$('setup-folder').textContent.endsWith('Empty')")
    finally:
        locked.chmod(0o700)


def test_settings_opens_the_same_picker(serve, visit):
    page = visit(serve())
    page.evaluate("switchView('settings'); pyWin('choose_folder')")
    page.wait_for_selector(".folder-picker.api-modal .folder-picker-list button")
    page.click(".folder-picker >> text=Cancel")
    page.wait_for_selector(".folder-picker", state="detached")
