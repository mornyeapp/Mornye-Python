"""The page of a pasted link and Stats, driven in a real browser.

Opt-in like the smoke pass (``MORNYE_TEST_BROWSER=1``). The backend's answers
are made up in the page; nothing is fetched.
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

ALBUM = "https://open.spotify.com/album/a"
PLAYLIST = "https://open.spotify.com/playlist/p"
ARTIST = "https://open.spotify.com/artist/r"

HELPERS = """
window.t = {
  tracks: (n) => Array.from({length: n}, (_, i) => ({id: 's' + i, title: 'Song ' + (i + 1),
    artists: 'Ivory', album: 'Album ' + (i % 3), duration_ms: 1000 + i})),
  open: (url, n, source = '') => {
    currentUrl = url;
    setAlbumCard('Title', 'Ivory', '', '', '', null, '', '', source);
    showTracklist(t.tracks(n));
  },
  calls: [],
};
"""


@pytest.fixture(scope="module")
def browser():
    sys.path.insert(0, str(Path(__file__).with_name("visual")))
    from capture_gui import _server, launch_browser  # type: ignore[import-not-found]
    from playwright.sync_api import sync_playwright

    with (
        tempfile.TemporaryDirectory() as tmp,
        _server(Path(tmp)) as url,
        sync_playwright() as pw,
    ):
        chromium = launch_browser(pw)
        yield chromium, url
        chromium.close()


@pytest.fixture
def page(browser):
    chromium, url = browser
    context = chromium.new_context(
        viewport={"width": 1280, "height": 800},
        locale="it-IT",
        service_workers="block",
    )
    pg = context.new_page()
    pg.set_default_timeout(4000)
    errors: list[str] = []
    pg.on("pageerror", lambda e: errors.append(str(e)))
    pg.goto(url, wait_until="networkidle", timeout=30000)
    pg.wait_for_function("typeof switchView === 'function'")
    pg.evaluate(HELPERS)
    pg.evaluate("switchView('home')")
    yield pg
    context.close()
    assert errors == []


def open_link(page, url, n=12, source=""):
    page.evaluate("([u, n, s]) => t.open(u, n, s)", [url, n, source])
    page.wait_for_timeout(300)


def open_artist(page, n=60):
    page.evaluate(
        "() => { pywebview.api.get_artist_overview = async () => ({status: 'ok',"
        " top_tracks: [], discography: [], related_artists: [{name: 'X', url: ''}]}); }"
    )
    open_link(page, ARTIST, n)


def overview(page) -> bool:
    return page.evaluate(
        "document.querySelector('.list-container').classList.contains('artist-overview-mode')"
    )


def selected(page) -> str:
    return (
        page.inner_text("#selection-count") if page.is_visible("#selection-bar") else ""
    )


def test_artist_sort_and_page_change_keep_the_songs_list(page):
    open_artist(page)
    page.click(".artist-tabs-bar button:has-text('Songs')")
    page.select_option("#sort-select", "title_desc")
    page.wait_for_timeout(300)
    assert not overview(page)
    page.click("#page-next")
    page.wait_for_timeout(300)
    assert not overview(page)
    assert page.is_visible("#track-table-wrap")


def test_artist_switch_and_leaving_selection(page):
    open_artist(page)
    assert overview(page)
    bar = page.locator(".artist-tabs-bar button:visible")
    assert [b.split(" ·")[0] for b in bar.all_inner_texts()] == [
        "Overview",
        "Songs",
        "Albums",
    ]
    # The switch stays on top of whatever it switches.
    assert (
        page.locator(".artist-tabs-bar").bounding_box()["y"]
        < page.locator("#artist-overview").bounding_box()["y"]
    )
    page.click("#select-songs-btn")
    assert page.is_visible("#track-table-wrap")
    page.click("#select-songs-btn")
    assert overview(page)
    page.click(".artist-tabs-bar button:has-text('Albums')")
    page.click("#select-songs-btn")
    page.click("#track-row-0 .tr-title-cell")
    page.click("#selection-clear")
    assert page.is_visible("#artist-panel-albums")


@pytest.mark.parametrize("how", ["loading", "failed"])
def test_a_new_fetch_drops_the_old_list_and_selection(page, how):
    open_link(page, ALBUM)
    page.click("#select-songs-btn")
    page.click("#track-row-0 .tr-title-cell")
    page.evaluate(
        "() => { pywebview.api.fetch_metadata = () => new Promise(() => {});"
        " $('searchMode').value = 'fetch';"
        " $('urlInput').value = 'https://open.spotify.com/album/new'; onFetch(); }"
    )
    if how == "failed":
        page.evaluate("app_handle_fetch_error('boom')")
    assert not page.is_visible("#selection-bar")
    assert not page.is_visible("#album-actions")
    assert page.evaluate("currentTracks.length") == 0


@pytest.mark.parametrize(
    "url,source",
    [
        ("https://www.youtube.com/watch?list=PL1", ""),
        ("https://www.youtube.com/playlist?list=PL1", ""),
        ("spotify:playlist:abc", ""),
        ("https://soundcloud.com/someone/sets/mix", ""),
        (ALBUM, "CSV"),
    ],
)
def test_every_kind_of_playlist_is_drawn_as_one(page, url, source):
    if "watch" in url:
        url = "https://music.youtube.com/browse?list=PL1"
    open_link(page, url, source=source)
    assert page.inner_text("#album-type-badge").upper() == "PLAYLIST"
    assert page.is_visible("#track-row-0 .tr-playcount")
    assert page.inner_text("#track-row-0 .tr-playcount").startswith("Album")


def test_jobs_show_beside_more_which_stays_usable(page):
    page.evaluate(
        "() => { pywebview.api.download_all_lyrics = () => new Promise(r => t.lyrics = r);"
        " pywebview.api.download_all_covers = () => new Promise(r => t.covers = r); }"
    )
    open_link(page, PLAYLIST)
    for label in ("Save all lyrics (.lrc)", "Save all covers (.jpg)"):
        page.click("#album-more-btn")
        page.click(f".action-menu .am-item:has-text('{label}')")
    assert page.inner_text("#album-more-btn") == "More"
    assert page.is_enabled("#album-more-btn")
    assert page.locator("#album-jobs > *").all_inner_texts() == [
        "Saving lyrics…",
        "Saving covers…",
    ]
    page.click("#album-more-btn")
    assert page.is_disabled(".am-item:has-text('Save all lyrics')")
    page.keyboard.press("Escape")
    page.evaluate("t.lyrics()")
    page.wait_for_timeout(100)
    assert page.locator("#album-jobs > *").all_inner_texts() == ["Saving covers…"]


def test_select_all_ticks_what_the_filter_shows(page):
    open_link(page, PLAYLIST, 130)
    page.click("#select-songs-btn")
    page.evaluate("$('trackSearch').value = 'Song 11'; filterTracks()")
    page.click("#check-all")
    assert selected(page) == "1 selected"  # page 1 holds only "Song 11"
    page.select_option("#sort-select", "title_desc")
    page.wait_for_timeout(300)
    shown = page.eval_on_selector_all(
        "#track-rows .track-row", "r => r.filter(x => x.offsetParent).length"
    )
    assert shown == page.eval_on_selector_all(
        "#track-rows .tr-name",
        "n => n.filter(x => x.textContent.includes('Song 11')).length",
    )


def test_ticks_survive_pages_and_select_all_takes_the_list(page):
    open_link(page, PLAYLIST, 130)
    page.evaluate(
        "() => { window.addToQueue = (i) => t.calls.push(...i);"
        " window.startDownloadQueue = () => {}; }"
    )
    page.click("#select-songs-btn")
    page.click("#track-row-0 .tr-title-cell")
    page.click("#page-next")
    page.wait_for_timeout(300)
    assert selected(page) == "1 selected"
    page.click("#track-row-50 .tr-title-cell")
    page.click("#dl-selected-btn")
    assert sorted(page.evaluate("t.calls.splice(0)")) == [0, 50]
    page.click("#page-prev")
    page.wait_for_timeout(300)
    assert page.is_checked("#track-row-0 .track-cb")
    page.click("#selection-all:has-text('Select all 130')")
    assert selected(page) == "130 selected"
    page.click("#dl-selected-btn")
    assert len(page.evaluate("t.calls")) == 130


def test_a_new_link_clears_the_filter(page):
    open_link(page, PLAYLIST)
    page.evaluate("$('trackSearch').value = 'Song 11'; filterTracks()")
    open_link(page, ALBUM)
    assert page.input_value("#trackSearch") == ""


def test_a_late_stats_answer_does_not_replace_a_newer_one(page):
    page.evaluate(
        "() => { t.stats = [];"
        " pywebview.api.get_stats = () => new Promise(r => t.stats.push(r));"
        " statsTab = 'library'; loadStats(); loadStats(); }"
    )
    page.wait_for_timeout(100)
    page.evaluate(
        "() => { const d = n => ({totals: {tracks: n, artists: 1, albums: 1, bytes: 1}});"
        " t.stats[1](d(2)); setTimeout(() => t.stats[0](d(9)), 50); }"
    )
    page.wait_for_timeout(300)
    assert page.evaluate("$('stats-title').textContent") == "2 tracks on disk"


def stats(page, **doc):
    base = {"status": "ok", "empty": False, "since": "2026-01-04"}
    page.evaluate(
        "(doc) => { pywebview.api.get_listener_profile = async () => doc;"
        " switchView('stats'); }",
        {**base, **doc},
    )
    page.wait_for_timeout(300)


LIBRARY = """() => {
  window.initPlayerView = () => {};
  // As after a fresh load: the songs arrive after the view has opened.
  lib.items = [];
  lib.loading = true;
  setTimeout(() => {
    lib.items = [{path: '/m/1.flac', title: 'One', artist: 'Guest', album: 'Mix',
      album_artist: 'Various Artists', artist_names: ['Tyler, The Creator'],
      album_artist_names: ['Various Artists']}];
    lib.loading = false;
  }, 1500);
  window.openPlayerAlbum = (k) => t.calls.push(k);
  window.openPlayerArtist = (k) => t.calls.push(k);
}"""


def test_top_album_and_split_artist_open_the_right_page(page):
    stats(
        page,
        top_albums=[
            {"album": "Mix", "artist": "Guest", "path": "/m/1.flac", "milliseconds": 1}
        ],
        top_artists=[{"name": "Tyler", "milliseconds": 1}],
    )
    page.evaluate(LIBRARY)
    page.click(".st-row:has-text('Mix')")
    page.wait_for_timeout(2500)
    assert page.evaluate("t.calls.splice(0)") == ["various artists /// mix"]
    page.evaluate("switchView('stats')")
    page.wait_for_timeout(300)
    page.click(".st-row:has-text('Tyler')")
    assert page.evaluate("t.calls") == [
        page.evaluate("libArtistKey('Tyler, The Creator')")
    ]


def test_dates_are_written_in_english(page):
    stats(page)
    assert "since 4 Jan 2026" in page.inner_text("#profile-body .st-title")


def test_play_something_waits_for_the_library(page):
    stats(page, empty=True)
    page.evaluate(
        "() => { window.initPlayerView = () => {}; lib.items = []; lib.loading = true;"
        " window.startPlayback = (q) => t.calls.push(q.length);"
        " window.libQueueItems = (x) => x; }"
    )
    page.click("button:has-text('Play something')")
    page.wait_for_timeout(500)
    assert page.evaluate("t.calls") == []
    page.evaluate(
        "() => { lib.items = [{path: '/m/1.flac', title: 'One'}]; lib.loading = false;"
        " lib.view = lib.items; }"
    )
    page.wait_for_timeout(600)
    assert page.evaluate("t.calls") == [1]


def test_play_something_says_why_it_cannot(page):
    stats(page, empty=True)
    page.evaluate(
        "() => { window.initPlayerView = () => {}; lib.items = []; lib.loading = false;"
        " localStorage.removeItem(LIB_LIBRARY_KEY); }"
    )
    page.click("button:has-text('Play something')")
    page.wait_for_selector("text=Add a music folder", timeout=8000)


def test_quality_run_label_and_focus_after_stop_and_close(page):
    page.evaluate(
        "() => { pywebview.api.check_track_quality = () => new Promise(() => {}); }"
    )
    open_link(page, ALBUM)
    page.evaluate("void checkSelectedQuality()")
    assert page.inner_text("#check-quality-btn") == "Stop checking quality (0/12)"
    page.focus("#check-quality-btn")
    page.keyboard.press("Enter")
    assert page.evaluate("document.activeElement.id") == "album-more-btn"
    page.click("#album-close")
    assert page.evaluate("document.activeElement.id") == "urlInput"


def test_an_open_menu_closes_when_a_new_list_arrives(page):
    open_link(page, ALBUM)
    page.click("#album-more-btn")
    open_link(page, PLAYLIST)
    assert page.locator(".action-menu:visible").count() == 0


def test_a_loaded_list_is_announced_without_a_toast(page):
    page.evaluate("setFetchingState('success')")
    page.wait_for_timeout(100)
    assert page.inner_text("#app-announcer") == "Tracklist loaded."
    assert page.locator(".toast:has-text('Tracklist loaded')").count() == 0
