"""Settings in a real browser: what is asked, saved, kept inert and polled.

Opt-in like test_gui_smoke (``MORNYE_TEST_BROWSER=1``): one ``mornye --web``
on a throw-away HOME, with the installed sources stubbed.
"""

from __future__ import annotations

import importlib.util
import json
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

_OPTIONS = [{"id": x, "label": x, "description": ""} for x in ("A", "B")]
SERVICES = {
    "services": [
        {
            "id": s,
            "label": s.title(),
            "extensions": [s],
            "primary": s,
            "quality_options": _OPTIONS,
        }
        for s in ("tidal", "qobuz", "zzz")
    ]
}

#: load_settings answers only after window.__release().
HOLD_LOAD = """
const realFetch = window.fetch;
const held = new Promise(resolve => { window.__release = resolve; });
window.fetch = async (url, ...rest) => {
  if (String(url).includes('load_settings')) await held;
  return realFetch(url, ...rest);
};
"""

#: The services that only the desktop window has.
DESKTOP = """
Object.defineProperty(window, '__MORNYE_WEB_MODE__', { get: () => false, set() {} });
"""


@pytest.fixture(scope="module")
def server():
    sys.path.insert(0, str(Path(__file__).with_name("visual")))
    from capture_gui import _server, launch_browser  # type: ignore[import-not-found]
    from playwright.sync_api import sync_playwright

    with (
        tempfile.TemporaryDirectory() as tmp,
        _server(Path(tmp)) as url,
        sync_playwright() as pw,
    ):
        browser = launch_browser(pw)
        yield browser, url, Path(tmp) / ".mornye" / ".cache" / "gui-settings.json"
        browser.close()


class Page:
    def __init__(self, server, stored=None, *, locked=None, init="", ready=True):
        browser, url, self.file = server
        self.file.parent.mkdir(parents=True, exist_ok=True)
        self.file.write_text(json.dumps(stored or {}), encoding="utf-8")
        self.context = browser.new_context(
            viewport={"width": 1280, "height": 800}, service_workers="block"
        )
        self.context.set_default_timeout(8000)
        self.page = self.context.new_page()
        self.errors: list[str] = []
        self.calls: list[str] = []
        self.page.on("pageerror", lambda e: self.errors.append(str(e)))
        self.page.on(
            "request",
            lambda r: (
                self.calls.append(r.url.split("/api/")[1]) if "/api/" in r.url else None
            ),
        )
        self.page.route(
            "**/api/get_download_services",
            lambda r: r.fulfill(json={"result": SERVICES}),
        )
        if locked:
            self.page.route(
                "**/api/get_locked_settings",
                lambda r: r.fulfill(
                    json={"result": {"status": "ok", "locked": locked}}
                ),
            )
        if init:
            self.page.add_init_script(init)
        self.page.goto(url)
        self.until("typeof switchView === 'function'")
        if ready:
            self.until("Object.keys(storedSettings).length > 0")
            self.wait(200)
        self.js("switchView('settings')")

    def js(self, code, arg=None):
        return self.page.evaluate(code, arg)

    def until(self, code):
        # Not wait_for_function: the page's CSP has no unsafe-eval.
        for _ in range(100):
            try:
                if self.js(code):
                    return
            except Exception:  # noqa: BLE001 - not there yet
                pass
            self.wait(80)
        raise AssertionError(f"never true: {code}")

    def wait(self, ms=400):
        self.page.wait_for_timeout(ms)

    def stored(self):
        return json.loads(self.file.read_text(encoding="utf-8"))

    def set(self, control, value):
        self.js(
            """([id, value]) => {
              const el = document.getElementById(id);
              if (el.type === 'checkbox') { if (el.checked !== value) el.click(); return; }
              el.value = value;
              el.dispatchEvent(new Event('input', { bubbles: true }));
              el.dispatchEvent(new Event('change', { bubbles: true }));
            }""",
            [control, value],
        )
        self.wait()

    def value(self, control):
        return self.js(
            "id => { const e = document.getElementById(id);"
            " return e.type === 'checkbox' ? e.checked : e.value; }",
            control,
        )

    def used(self, key):
        return self.js("key => buildConfig()[key]", key)

    def dialog(self):
        return self.js(
            "() => $('confirm-modal').classList.contains('hidden') ? null :"
            " [...$('confirm-modal').querySelectorAll('button')]"
            ".filter(b => b.offsetParent).map(b => b.textContent)"
        )

    def answer(self, label):
        self.page.click(f"#confirm-modal button:has-text('{label}')")
        self.wait()

    def close(self):
        assert self.errors == []
        self.context.close()


ANSWERS = ["Cancel", "Delete originals after converting", "Keep the originals"]


# 1. Converting while originals are not kept asks first.
@pytest.mark.parametrize(
    "control, key, keep, off, on",
    [
        (
            "config-transcode",
            "transcode_to",
            "transcode_keep_original",
            "none",
            "mp3",
        ),
        (
            "config-dolby-ac3",
            "dolby_to_ac3",
            "dolby_ac3_keep_original",
            False,
            True,
        ),
    ],
)
def test_starting_a_conversion_asks_about_the_originals(
    server, control, key, keep, off, on
):
    page = Page(server, {key: off, keep: False})
    page.set(control, on)
    assert page.dialog() == ANSWERS
    assert page.used(key) == off, "not used until answered"
    assert page.stored()[key] == off

    page.answer("Cancel")
    assert page.value(control) == off and page.stored()[key] == off

    page.set(control, on)
    page.calls.clear()
    page.answer("Keep the originals")
    assert (page.stored()[key], page.stored()[keep]) == (on, True)
    assert page.calls.count("patch_settings") == 1, "one patch for both"

    page.file.write_text(json.dumps({key: off, keep: False}), encoding="utf-8")
    page.js("switchView('home'); switchView('settings')")
    page.wait()
    page.set(control, on)
    page.answer("Delete originals after converting")
    assert (page.stored()[key], page.stored()[keep]) == (on, False)
    page.close()


def test_changing_between_two_formats_does_not_ask_again(server):
    page = Page(server, {"transcode_to": "mp3", "transcode_keep_original": False})
    page.set("config-transcode", "flac")
    assert page.dialog() is None
    assert page.stored()["transcode_to"] == "flac"
    page.close()


# 2. Nothing can be changed, or used, before the settings have arrived.
FILE = {
    "max_concurrent_downloads": 5,
    "verify_hires": True,
    "redownload_fake_hires": True,
    "quality": "HI_RES_LOSSLESS",
}


def test_controls_are_inert_until_the_settings_have_loaded(server):
    page = Page(server, FILE, init=HOLD_LOAD, ready=False)
    for control in ("config-concurrent", "config-verify-hires", "config-quality"):
        assert page.js(
            "id => $(id).disabled && $(id).getAttribute('aria-busy') === 'true'",
            control,
        ), control
    page.set("config-verify-hires", True)
    page.set("config-verify-hires", False)
    # A download started now waits, and then uses what is stored.
    page.js(
        "() => { window.__used = null; chooseProviderForBatch(buildConfig())"
        ".then(c => { window.__used = c; }); }"
    )
    page.wait()
    assert page.js("window.__used") is None
    page.js("window.__release()")
    page.wait(1200)
    assert page.js("window.__used.max_concurrent_downloads") == 5
    assert page.js("!$('config-concurrent').disabled")
    assert page.js("!$('config-concurrent').hasAttribute('aria-busy')")
    assert {k: page.stored()[k] for k in FILE} == FILE
    page.close()


def test_a_failed_load_offers_retry_and_writes_nothing(server):
    init = """
    const realFetch = window.fetch; window.__down = true;
    window.fetch = async (url, ...rest) => {
      if (window.__down && String(url).includes('load_settings')) throw new Error('down');
      return realFetch(url, ...rest);
    };
    """
    page = Page(server, FILE, init=init, ready=False)
    page.wait(1500)
    assert page.page.is_visible("#settings-load-error")
    assert page.js("$('config-concurrent').disabled")
    assert page.js("chooseProviderForBatch(buildConfig())") is None
    page.js("resetSettings()")
    page.wait()
    assert page.stored() == FILE
    page.js("window.__down = false")
    page.page.click("#settings-load-error button")
    page.wait(1200)
    assert not page.page.is_visible("#settings-load-error")
    assert page.value("config-concurrent") == "5"
    assert page.js("!$('config-concurrent').disabled")
    page.close()


# 3. What patch_settings says it saved is what is used.
def test_a_good_save_after_a_failed_one_is_what_downloads_use(server):
    page = Page(server, {"services": ["tidal", "qobuz"], "preferred_service": "tidal"})
    page.js("""() => {
          const real = pywebview.api.patch_settings;
          let n = 0;
          pywebview.api.patch_settings = changes => n++ ? real(changes)
            : new Promise(done => setTimeout(() => done({ status: 'error', error: 'x', fields: {} }), 300));
          const box = id => [...document.querySelectorAll('#services-list .sort-item')]
            .find(el => el.dataset.value === id).querySelector('input');
          box('tidal').click();
          box('zzz').click();
        }""")
    page.wait(1200)
    assert page.used("services") == page.stored()["services"]
    assert page.used("preferred_service") == page.stored()["preferred_service"]
    page.close()


# 4. The App group's status polling ends with the group and the view.
def test_service_polling_stops_and_search_does_not_start_it(server):
    page = Page(server, init=DESKTOP)
    page.js("""() => {
          window.__polls = 0;
          const api = pywebview.api;
          api.get_discord_presence = async () => { window.__polls++; return {}; };
          api.get_lastfm = api.get_librefm = api.get_listenbrainz = async () => ({});
          // No phone link: its own timer would otherwise end this one by chance.
          api.link_status = async () => null;
          const every = window.setInterval;
          window.setInterval = (f, ms) => every(f, ms > 1000 ? 100 : ms);
        }""")

    def polling():
        page.wait(300)
        page.js("window.__polls = 0")
        page.wait(500)
        return page.js("window.__polls") > 0

    page.set("settings-search", "discord")
    assert not polling(), "searching"
    page.set("settings-search", "")
    page.js("switchTab('app')")
    assert polling(), "shown"
    page.js("switchTab('sources')")
    assert not polling(), "another group"
    page.js("switchTab('app')")
    page.wait()
    page.js("switchView('home')")
    assert not polling(), "another view"
    page.close()


# 5. What the server fixes: every key of a control counts.
def test_locks_cover_every_key_of_a_control(server):
    stored = {
        "metadata_delay_min_s": 1,
        "metadata_delay_max_s": 5,
        "verify_hires": False,
        "redownload_fake_hires": True,
        "quality": "LOSSLESS",
    }
    locked = ["metadata_delay_max_s", "redownload_fake_hires", "quality"]
    page = Page(server, stored, locked=locked)
    assert page.js("$('config-metadata-delay-max').disabled")
    assert page.js("!$('config-metadata-delay-min').disabled")
    assert page.value("config-verify-hires") is True
    assert page.used("verify_hires") is True
    assert page.js("$('config-verify-hires').disabled")

    page.set("config-metadata-delay-min", "9")
    assert page.value("config-metadata-delay-max") == "5"
    assert page.used("metadata_delay_max_s") == 5

    page.js(
        "() => { pywebview.api.load_profile_data = async () => ({ quality: 'HI_RES_LOSSLESS' });"
        " const s = $('profile-select'); s.add(new Option('p', 'p')); s.value = 'p';"
        " return loadProfile(); }"
    )
    page.wait()
    assert page.value("config-quality") == "LOSSLESS"
    page.close()


# 6. A profile applies what it can, and says what happened.
def load_profile(page, data):
    page.js(
        """data => {
          window.__log = [];
          const real = window.logMessage;
          window.logMessage = (m, k) => { window.__log.push(m); real(m, k); };
          pywebview.api.load_profile_data = async () => data;
          const s = $('profile-select'); s.add(new Option('p', 'p')); s.value = 'p';
          return loadProfile();
        }""",
        data,
    )
    page.wait()
    return page.js("window.__log.filter(m => /Profile/.test(m))")


def test_a_profile_applies_what_is_valid_and_names_the_rest(server):
    stored = {"quality": "LOSSLESS", "lyrics": False, "use_track_numbers": True}
    page = Page(server, stored)
    log = load_profile(
        page,
        {
            "quality": "NOPE",
            "filename_format": "{title}",
            "animated_artwork_api_url": "ftp://nope",
        },
    )
    assert page.value("config-quality") == "LOSSLESS"
    assert page.stored()["filename_format"] == "{title}"
    assert page.value("config-lyrics") is False, "missing keys stay"
    assert page.value("config-track-numbers") is True
    assert (
        len(log) == 1 and "quality" in log[0] and "animated_artwork_api_url" in log[0]
    )
    page.close()


def test_a_profile_that_could_not_be_saved_is_not_called_loaded(server):
    page = Page(server, {"filename_format": "{isrc}"})
    page.page.route("**/api/patch_settings", lambda r: r.abort())
    log = load_profile(page, {"filename_format": "{title}"})
    assert len(log) == 1 and "not loaded" in log[0]
    assert page.value("config-filename") == "{isrc}"
    page.close()


# 8. The smaller ones.
def test_a_list_is_not_redrawn_from_before_a_save_on_its_way(server):
    page = Page(server, {"services": ["tidal"], "preferred_service": "tidal"})
    page.js("""() => {
          const real = pywebview.api.patch_settings;
          pywebview.api.patch_settings = async c => {
            await new Promise(r => setTimeout(r, 700)); return real(c);
          };
          [...document.querySelectorAll('#services-list .sort-item')]
            .find(el => el.dataset.value === 'zzz').querySelector('input').click();
          app_extensions_changed();
        }""")
    page.wait(1500)
    assert page.js("getChecked('services-list')") == page.stored()["services"]
    assert "zzz" in page.stored()["services"]
    page.close()


def test_a_failed_sound_save_restores_sound(server):
    page = Page(server, {"sound_enabled": True})
    page.page.route("**/api/patch_settings", lambda r: r.abort())
    page.set("config-sound-enabled", False)
    assert page.value("config-sound-enabled") is True
    assert page.js("toastMgr.soundEnabled") is True
    assert page.js("localStorage.getItem('mornye-sound-enabled')") == "true"
    page.close()


def test_a_failed_reset_puts_everything_back_with_one_message(server):
    stored = {
        "filename_format": "{isrc}",
        "max_concurrent_downloads": 6,
        "preview_volume": 40,
        "accent": "teal",
        "brand": 3,
    }
    page = Page(server, stored)
    page.page.route("**/api/patch_settings", lambda r: r.abort())
    page.js("() => { resetSettings(); }")
    page.wait()
    page.answer("Reset")
    assert page.value("config-filename") == "{isrc}"
    assert page.value("config-concurrent") == "6"
    assert page.value("config-preview-volume") == "40"
    assert page.value("config-accent") == "teal"
    assert page.js("document.querySelectorAll('#view-settings .set-note').length") == 0
    page.close()


def test_a_group_opens_at_its_top(server):
    page = Page(server)
    page.js(
        "() => { setSettingsMore($('more-downloads'), true); switchTab('downloads');"
        " document.querySelector('#view-settings .s-body').scrollTop = 600;"
        " setSettingsMore($('more-files'), true); switchTab('files'); }"
    )
    assert page.js("document.querySelector('#view-settings .s-body').scrollTop") == 0
    page.close()


def test_a_stale_page_reads_the_file_again_unless_being_edited(server):
    page = Page(server, {"quality": "LOSSLESS", "theme": "light"})
    page.file.write_text(json.dumps({"quality": "HI_RES_LOSSLESS"}), encoding="utf-8")
    page.js("switchView('home'); switchView('settings')")
    page.wait()
    assert page.value("config-quality") == "HI_RES_LOSSLESS"

    page.js("switchTab('files')")
    page.page.fill("#config-filename", "{artist}")
    page.file.write_text(json.dumps({"quality": "LOSSLESS"}), encoding="utf-8")
    page.js("document.dispatchEvent(new Event('visibilitychange'))")
    page.wait()
    assert page.value("config-filename") == "{artist}"
    assert page.value("config-quality") == "HI_RES_LOSSLESS"
    page.close()


def test_every_field_has_a_name(server):
    page = Page(server, {"services": ["tidal"]})
    page.wait(800)
    unnamed = page.js(
        """() => [...document.querySelectorAll('#view-settings input, #view-settings select, #view-settings textarea')]
          .filter(e => !['hidden', 'file'].includes(e.type) && !e.labels?.length
            && !e.getAttribute('aria-label') && !e.getAttribute('aria-labelledby'))
          .map(e => e.id || e.outerHTML.slice(0, 120))"""
    )
    assert unnamed == []
    page.close()


def test_the_groups_are_tabs_with_arrow_keys(server):
    page = Page(server)
    assert page.js(
        "[...document.querySelectorAll('#view-settings .stab')]"
        ".map(t => t.getAttribute('aria-controls'))"
    ) == [
        f"tc-{g}" for g in ("sources", "downloads", "files", "sound", "devices", "app")
    ]
    page.page.focus("#view-settings .stab.active")
    for key, group in (
        ("ArrowRight", "downloads"),
        ("ArrowLeft", "sources"),
        ("ArrowLeft", "app"),
        ("Home", "sources"),
        ("End", "app"),
    ):
        page.page.keyboard.press(key)
        assert page.js("currentSettingsGroup()") == group, key
        assert page.js("document.activeElement.getAttribute('aria-controls')") == (
            f"tc-{group}"
        )
        assert (
            page.js(
                "[...document.querySelectorAll('#view-settings .stab')]"
                ".filter(t => t.tabIndex === 0).length"
            )
            == 1
        )
    page.close()


# The Extensions page: a tab of its own, read only when open.
EXTENSION_READS = ("list_extension_settings", "get_signed_sessions", "get_registries")


def test_extensions_are_read_and_managed_on_their_own_page(server):
    page = Page(server)
    page.wait(600)
    assert not [c for c in page.calls if c in EXTENSION_READS], "not from Sources"
    page.page.click("#ext-manage")
    page.wait(800)
    assert page.js("$('view-extensions').classList.contains('active')")
    assert set(EXTENSION_READS) <= set(page.calls)
    assert page.js("$('ext-page-title').textContent") == "No extensions yet"
    page.close()


def test_settings_search_opens_a_control_on_the_extensions_page(server):
    page = Page(server)
    page.page.fill("#settings-search", "trusted signing")
    page.wait(1200)
    page.page.click("#settings-search-ext button:has-text('Trusted signing keys')")
    page.wait(600)
    assert page.js("$('view-extensions').classList.contains('active')")
    assert page.js("$('ext-advanced').open")
    assert page.js("document.activeElement.id") == "trust-key-name-input"
    page.close()


# The equalizer, as the desktop window has it (the engine is stubbed).
NATIVE = (
    DESKTOP
    + "Object.defineProperty(window, '__mornyeWeb', { get: () => false, set() {} });"
)

NATIVE_API = """() => {
  window.__sent = [];
  const options = { engine: 'native', audio_device: 'auto', spdif: [], eq_enabled: false,
    eq_mode: 'graphic', eq_preset: 'flat', eq_gains: Array(10).fill(0), eq_preamp: 0, eq_filters: [] };
  const api = pywebview.api;
  api.native_player_status = async () => ({ available: true, options: { ...options } });
  api.native_player_devices = async () => ({ devices: [] });
  api.native_player_set_options = async patch => {
    window.__sent.push(patch);
    Object.assign(options, patch);
    if (patch.eq_preset === 'flat') options.eq_gains = Array(10).fill(0);
    return { status: 'ok', options: { ...options } };
  };
}"""


def test_the_equalizer_is_folded_when_off_and_draws_what_is_set(server):
    page = Page(server, init=NATIVE)
    page.js(NATIVE_API)
    page.js("switchTab('sound')")
    page.wait()
    assert not page.page.is_visible("#np-eq-curve")
    page.set("np-opt-eq_enabled", True)
    assert page.page.is_visible("#np-eq-curve")
    band = "#np-eq .np-eq-slider[data-band='5']"
    page.page.focus(band)
    page.page.keyboard.press("ArrowUp")
    page.page.keyboard.press("ArrowUp")
    page.wait()
    assert page.js(f'document.querySelector("{band}").value') == "1"
    assert page.js("document.querySelectorAll('#np-eq output')[5].textContent") == "+1"
    assert "highest" in page.js("$('np-eq-curve').getAttribute('aria-label')") or (
        "lowest" in page.js("$('np-eq-curve').getAttribute('aria-label')")
    )
    page.page.click("#np-eq-reset")
    page.wait()
    assert page.js("window.__sent.at(-1)") == {"eq_preset": "flat"}
    assert page.js(f'document.querySelector("{band}").value') == "0"
    assert page.js("$('np-eq-curve').getAttribute('aria-label')").endswith("flat.")
    assert page.js("npPlaybackItems().some(i => i.label === 'Equalizer…')")
    page.close()


def test_the_web_page_folds_the_desktop_sound_settings(server):
    page = Page(server)
    page.js("switchTab('sound')")
    assert page.page.is_visible("#np-engine-note")
    assert not page.page.is_visible("#np-eq-section")
    page.page.click(".np-web-details > summary")
    assert page.page.is_visible("#np-eq-section")
    assert page.js("!npPlaybackItems().some(i => i.label === 'Equalizer…')")
    page.close()


def test_a_newer_flacora_package_shows_on_the_list_at_first_open(server):
    page = Page(server)
    page.js("""() => {
          const api = pywebview.api;
          api.get_flacora_extensions = async () => ({ extensions: [
            { id: 'x', name: 'X pack', version: '1', kind: 'lyrics', services: [], options: [] } ] });
          api.check_flacora_extension_updates = async () => {
            await new Promise(r => setTimeout(r, 400));
            return { ok: true, updates: { x: '2' } };
          };
        }""")
    page.js("switchView('extensions')")
    page.wait(1500)
    row = "#ext-settings-list details[data-ext='x']"
    assert "Update available" in page.page.inner_text(row)
    assert page.js("$('ext-page-title').textContent") == "1 extension needs an update"
    page.close()


# A second page that read the file before the first changed it.
def test_the_server_stops_a_stale_page_from_starting_to_delete(server):
    stored = {"transcode_to": "none", "transcode_keep_original": True}
    page = Page(server, stored)
    changed = {"transcode_to": "none", "transcode_keep_original": False}
    page.file.write_text(json.dumps(changed), encoding="utf-8")
    page.set("config-transcode", "mp3")
    assert page.dialog() == ANSWERS
    assert page.stored() == changed
    page.answer("Cancel")
    assert page.value("config-transcode") == "none"
    assert page.value("config-transcode-keep") is False, "as stored"
    assert page.stored() == changed
    page.set("config-transcode-keep", True)
    page.file.write_text(json.dumps(changed), encoding="utf-8")
    page.set("config-transcode", "mp3")
    page.answer("Keep the originals")
    assert page.stored()["transcode_to"] == "mp3"
    assert page.stored()["transcode_keep_original"] is True
    page.close()


def test_reset_does_not_turn_ac3_on_over_a_locked_delete(server):
    stored = {"dolby_to_ac3": False, "dolby_ac3_keep_original": False}
    page = Page(server, stored, locked=["dolby_ac3_keep_original"])
    page.js("() => { resetSettings(); }")
    page.wait()
    page.answer("Reset")
    assert "AC-3" in page.js("$('confirm-title').textContent")
    page.answer("Cancel")
    assert page.value("config-dolby-ac3") is False
    assert page.stored()["dolby_to_ac3"] is False
    assert page.stored()["quality"], "the rest of the reset was saved"
    page.close()


def test_a_profile_and_a_command_wait_for_the_settings(server):
    page = Page(server, {"quality": "HI_RES_LOSSLESS"}, init=HOLD_LOAD, ready=False)
    page.js("""() => { window.__got = [];
          pywebview.api.save_profile_data = async (n, c) => { __got.push(c.quality); };
          pywebview.api.get_cli_command = async (u, c) => { __got.push(c.quality); return {}; };
          $('profile-name').value = 'early';
          currentUrl = 'https://example.com/x';
          saveProfile(); copyCliCommand(); }""")
    page.wait()
    assert page.js("window.__got") == []
    page.js("window.__release()")
    page.wait(1200)
    assert page.js("window.__got") == ["HI_RES_LOSSLESS", "HI_RES_LOSSLESS"]
    page.close()


#: Two installed extensions, one of them without settings, and a lapsed session.
EXTENSIONS = """() => {
  const api = pywebview.api;
  const row = (name, more) => ({ provider: 'ext:' + name, installed: true, display_name: name,
    version: '1', attempts: 0, successes: 0, avg_duration_s: 0, success_rate: null,
    last_error: '', types: [], ...more });
  window.__health = [row('alpha', { types: ['download_provider'] }),
    row('beta', { types: ['metadata_provider', 'lyrics_provider'] })];
  window.__region = 'us';
  window.__cleared = [];
  api.get_extension_health = async () => ({ providers: window.__health });
  api.list_extension_settings = async () => ({ extensions: [ { name: 'alpha', version: '1',
    values: { region: window.__region }, secrets_set: [], settings: [
      { key: 'region', type: 'string', label: 'Region' },
      { key: 'token', type: 'string', secret: true, label: 'Token' } ] } ] });
  api.get_signed_sessions = async () => ({ sessions: [ { key: 'k', label: 'K', state: 'expired',
    extensions: ['alpha', 'beta'], capabilities: [], expires_in_s: -5 } ] });
  api.clear_signed_session = async key => { __cleared.push(key);
    return { ok: false, error: 'Only an admin can clear signed sessions.' }; };
  api.save_extension_settings = async (n, v) => { window.__region = v.region; return { ok: true }; };
}"""

ALPHA = "#ext-settings-list details[data-ext='alpha']"


def extensions_page(server):
    page = Page(server)
    page.js(EXTENSIONS)
    page.js("switchView('extensions')")
    page.until("!!document.querySelector('#ext-settings-list details')")
    page.wait()
    return page


def test_a_list_refresh_keeps_what_is_being_typed(server):
    page = extensions_page(server)
    page.page.click(ALPHA + " .ext-main")
    page.page.fill(ALPHA + " [data-key=token]", "half")
    page.page.fill(ALPHA + " [data-key=region]", "eu")
    page.page.focus(ALPHA + " [data-key=region]")
    page.js("window.__health[0].version = '2'")
    page.js("() => loadExtensionSettings()")
    page.wait()
    assert page.page.input_value(ALPHA + " [data-key=token]") == "half"
    assert page.page.input_value(ALPHA + " [data-key=region]") == "eu"
    assert page.js("document.activeElement.dataset.key") == "region"
    assert "v2" in page.page.inner_text(ALPHA + " summary"), "the row's facts are new"
    # Saved, the form is drawn from the store again.
    page.page.click(ALPHA + " .ext-form-actions .primary")
    page.wait(900)
    assert page.page.input_value(ALPHA + " [data-key=token]") == ""
    assert page.page.input_value(ALPHA + " [data-key=region]") == "eu"
    page.close()


def test_an_overtaken_answer_does_not_replace_a_newer_one(server):
    page = extensions_page(server)
    page.js("""() => { const real = pywebview.api.list_extension_settings; let n = 0;
      pywebview.api.list_extension_settings = async () => {
        const answer = await real();
        if (++n === 1) await new Promise(r => setTimeout(r, 900));
        return answer;
      }; loadExtensionSettings(); }""")
    page.wait(200)
    page.js("() => { window.__region = 'new'; loadExtensionSettings(); }")
    page.wait(1500)
    assert page.page.input_value(ALPHA + " [data-key=region]") == "new"
    page.close()


def test_rows_say_what_the_types_say(server):
    page = extensions_page(server)
    words = page.page.locator(".ext-main small").all_inner_texts()
    assert words == ["Downloads", "Lyrics · Song details"]
    page.js(
        "() => { pywebview.api.get_signed_sessions = async () =>"
        " ({ sessions: [], error: \"'a.b.c' requires 'utilities.sflx'\" });"
        " return loadExtensionSettings(); }"
    )
    page.wait()
    text = page.page.inner_text("#ext-settings-list")
    assert text.count("Signed sessions could not be read") == 1
    assert "sflx" not in text
    page.close()


def test_verify_again_asks_names_who_shares_and_says_when_refused(server):
    page = extensions_page(server)
    page.page.click(ALPHA + " button:has-text('Verify again')")
    page.wait()
    assert page.dialog() == ["Cancel", "Clear"]
    assert "alpha, beta" in page.js("$('confirm-message').textContent")
    assert page.js("window.__cleared") == []
    page.answer("Clear")
    assert page.js("window.__cleared") == ["k"]
    toasts = " ".join(page.page.locator(".toast").all_inner_texts())
    assert "Only an admin" in toasts and "was cleared" not in toasts
    page.close()


def test_health_details_and_stats_reset_work_from_the_row_menu(server):
    page = extensions_page(server)
    page.page.click(ALPHA + " .ext-more")
    page.js("() => loadExtensionSettings()")
    page.wait()
    page.page.click(".action-menu .am-item >> nth=0")
    assert page.js(f'document.querySelector("{ALPHA}").open')
    page.page.click(ALPHA + " .ext-more")
    page.page.click(".action-menu .am-item:has-text('Reset All')")
    page.wait()
    page.answer("Clear")
    assert page.dialog() is None, "one question"
    page.close()


def test_one_accent_button_and_a_marked_advanced(server):
    page = extensions_page(server)
    add = "[data-onclick='addRegistryLink()']"
    accent = f"document.querySelector(\"{add}\").classList.contains('primary')"
    assert page.js(accent)
    page.page.click(ALPHA + " .ext-main")
    page.wait()
    assert not page.js(accent)
    marker = "getComputedStyle(document.querySelector('.ext-advanced > summary'), '::before')"
    assert page.js(f"{marker}.borderRightWidth") == "2px"
    page.close()


def test_the_session_countdown_runs_on_this_page(server):
    page = Page(server)
    page.js(EXTENSIONS)
    page.js("() => { switchTab('sound'); switchView('extensions'); }")
    page.wait(2500)
    assert page.js("signedSessionsTimer !== null")
    page.close()


def test_open_extensions_lands_on_the_registry_after_the_list(server):
    page = Page(server)
    page.js(EXTENSIONS)
    page.js("""() => {
      window.__health = Array.from({ length: 30 }, (_, i) => ({ ...window.__health[0],
        provider: 'ext:m' + i, display_name: 'm' + i }));
      const real = pywebview.api.get_extension_health;
      pywebview.api.get_extension_health = async () => {
        await new Promise(r => setTimeout(r, 600));
        return real();
      };
      openExtensionsSettings();
    }""")
    page.wait(2000)
    assert page.js("document.activeElement.id") == "registry-url-input"
    assert page.page.is_visible("#registry-url-input")
    assert page.js(
        "(() => { const r = $('registry-url-input').getBoundingClientRect(),"
        " v = document.querySelector('#view-extensions .s-body').getBoundingClientRect();"
        " return r.top >= v.top && r.bottom <= v.bottom; })()"
    )
    page.close()


def test_installing_a_flacora_package_updates_the_main_list(server):
    page = Page(server)
    page.js("""() => {
      const api = pywebview.api;
      const x = { id: 'x', name: 'X pack', version: '1', kind: 'lyrics', services: [], options: [] };
      window.__packs = [x];
      api.get_flacora_extensions = async () => ({ extensions: window.__packs });
      api.check_flacora_extension_updates = async () => ({ ok: true, updates: { x: '2' } });
      api.install_flacora_extension = async () => {
        window.__packs = [{ ...x, version: '2' }];
        return { ok: true, extension: window.__packs[0], extensions: window.__packs };
      };
    }""")
    page.js("switchView('extensions')")
    page.wait(1500)
    page.page.set_input_files(
        "#flacora-file-input",
        {"name": "x.fext", "mimeType": "application/zip", "buffer": b"x"},
    )
    page.wait(1500)
    row = page.page.inner_text("#ext-settings-list details[data-ext='x']")
    assert "v2" in row and "Update available" not in row
    page.close()


def eq_page(server):
    page = Page(server, init=NATIVE)
    page.js(NATIVE_API)
    page.js("switchTab('sound')")
    page.wait()
    page.set("np-opt-eq_enabled", True)
    return page


def test_equalizer_numbers_show_what_will_be_stored(server):
    page = eq_page(server)
    page.set("np-opt-eq_mode", "parametric")
    page.page.click("#np-peq-add")
    page.wait()
    for field, typed, kept in (
        ("gain", "99", "24"),
        ("q", "0", "0.1"),
        ("freq", "", "1000"),
    ):
        page.page.fill(f".np-peq-{field}", typed)
        page.page.press(f".np-peq-{field}", "Tab")
        page.wait()
        assert page.page.input_value(f".np-peq-{field}") == kept
    page.page.fill("#np-opt-eq_preamp", "99")
    page.page.press("#np-opt-eq_preamp", "Tab")
    page.wait()
    assert page.page.input_value("#np-opt-eq_preamp") == "24"
    assert page.js("window.__sent.at(-1)") == {"eq_preamp": "24"}
    assert "NaN" not in page.js(
        "$('np-eq-curve').querySelector('path').getAttribute('d')"
    )
    page.close()


def test_reset_right_after_a_slider_move_stays_flat(server):
    page = eq_page(server)
    page.js("window.__sent = []")
    page.page.focus("#np-eq .np-eq-slider[data-band='5']")
    page.page.keyboard.press("ArrowUp")
    page.page.click("#np-eq-reset")
    page.wait(700)
    assert page.js("window.__sent") == [{"eq_preset": "flat"}]
    page.close()


def test_a_list_refresh_keeps_a_typed_endpoint_and_key(server):
    page = extensions_page(server)
    page.js(
        """() => { pywebview.api.get_extension_settings = async () => ({ version: '1',
        values: { customEndpoint: 'http://stored' }, secrets_set: [],
        settings: [{ key: 'customEndpoint' }, { key: 'customEndpointApiKey' }] });
      $('ext-advanced').open = true; return loadExtensionSettings(); }"""
    )
    page.until("$('ce-qobuz').value === 'http://stored'")
    page.page.fill("#ce-qobuz", "http://typed")
    page.page.fill("#ce-qobuz-key", "secret")
    page.js("() => loadExtensionSettings()")
    page.wait()
    assert page.value("ce-qobuz") == "http://typed"
    assert page.value("ce-qobuz-key") == "secret"
    assert page.value("ce-tidal") == "http://stored"
    page.close()


def test_headphones_are_picked_from_the_list_above_the_equalizer(server):
    page = Page(server, init=NATIVE)
    page.js(NATIVE_API)
    page.js("""() => {
      const api = pywebview.api;
      let correction = null;
      api.native_player_headphones = async () => ({ status: 'ok', key: 'k',
        output: { name: 'WH-1000XM4', kind: 'bluetooth' }, correction, query: 'WH-1000XM4' });
      api.native_player_headphones_search = async () => ({ status: 'ok',
        results: [{ name: 'Sony <b>WH</b>', source: 'oratory1990', rig: '', path: 'p' }] });
      api.native_player_headphones_apply = async (path, key) => {
        correction = { model: 'Sony WH', source: 'oratory1990', enabled: true, filters: [] };
        return { status: 'ok' };
      };
    }""")
    page.js("switchTab('sound')")
    page.wait()
    page.page.click("#np-headphones-row button")
    page.wait()
    assert page.page.input_value("#headphones-search") == "WH-1000XM4"
    assert "Sony <b>WH</b>" in page.page.inner_text("#headphones-results")
    page.page.click("#headphones-results button")
    page.wait()
    assert page.page.is_visible("#headphones-chosen")
    assert page.js("$('headphones-on').checked")
    assert "Sony WH" in page.page.inner_text("#np-headphones-state")
    page.page.keyboard.press("Escape")
    page.wait()
    assert not page.page.is_visible("#headphones-modal")
    page.close()
