// js/boot.js — multi-user sign-in, the pywebviewready boot, live search, the
// ffmpeg/Node.js banners, folder drag & drop.
// Part of the app script: see the note at the top of app.js.

// ── Multi-user auth (--web-multiuser; web mode only) ─────────────────────────
// Desktop/pywebview mode has no concept of accounts, so all of this is a
// no-op there — gated on __MORNYE_WEB_MODE__, set only by webapp.py's
// index() route (see web-shim.js / sw.js for the same gate elsewhere).
async function checkAuthStatus() {
  if (!window.__MORNYE_WEB_MODE__) return;
  try {
    const res = await fetch('/api/auth/status');
    const status = await res.json();
    $('account-signout-row')?.classList.toggle('hidden', !status.multiuser);
    if (status.multiuser && !status.logged_in) {
      $('login-modal')?.classList.remove('hidden');
    }
  } catch (e) {
    // Can't reach the server at all — the rest of the app will surface
    // its own connection errors; nothing useful to add here.
  }
}

async function doLogin() {
  const username = ($('login-username')?.value || '').trim();
  const password = $('login-password')?.value || '';
  const errorEl = $('login-error');
  if (errorEl) errorEl.textContent = '';
  if (!username || !password) {
    if (errorEl) errorEl.textContent = 'Enter a username and password.';
    return;
  }
  const btn = $('login-submit-btn');
  if (btn) { btn.disabled = true; btn.textContent = 'Signing in…'; }
  try {
    const res = await fetch('/api/auth/login', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ username, password }),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      if (errorEl) errorEl.textContent = data.error || 'Invalid username or password.';
      return;
    }
    // Start over as this account: what is on the page was not loaded for it.
    window.forgetBrowserSettings?.();
    location.reload();
  } catch (e) {
    if (errorEl) errorEl.textContent = 'Could not reach the server.';
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = 'Sign in'; }
  }
}

async function doLogout() {
  try {
    await fetch('/api/auth/logout', { method: 'POST' });
  } catch (e) {
    // Best-effort — reload regardless so the login screen reappears.
  }
  location.reload();
}

// --- EXPLORE LOGIC ---
// Explore's feed comes from Spotify or from any installed extension with a
// home feed (core/extension_home_feed.py) — Jellyfin's "Recently added" and
// "Most played" from the user's own server among them. The choice is a
// per-browser convenience, so localStorage is enough. Until one is picked
// the feed is Apple Music's (the apple-music extension's getHomeFeed), the
// one a music app's Home would show; without that extension, Spotify's.
const EXPLORE_SOURCE_KEY = 'mornye-explore-source';
const DEFAULT_EXPLORE_SOURCE = 'ext:apple-music';

function savedExploreSource() {
  try { return localStorage.getItem(EXPLORE_SOURCE_KEY) || DEFAULT_EXPLORE_SOURCE; } catch (e) { return DEFAULT_EXPLORE_SOURCE; }
}

function setExploreSource(value) {
  try { localStorage.setItem(EXPLORE_SOURCE_KEY, value); } catch (e) { /* private mode */ }
  loadExploreData();
}

/** Fills the source picker; returns the source to load (falls back to
 *  Spotify when the saved one is no longer installed). */
async function refreshExploreSources() {
  const select = $('explore-source');
  let wanted = savedExploreSource();
  const api = window.pywebview?.api;
  if (!select || typeof api?.get_home_feed_sources !== 'function') {
    return wanted.startsWith('ext:') ? 'spotify' : wanted;
  }
  // Picked by hand on Home, or else the first source of Settings › Metadata
  // Priority that has a feed (js/search.js), or else the default.
  let picked = null;
  try { picked = localStorage.getItem(EXPLORE_SOURCE_KEY); } catch (e) { /* private mode */ }
  try {
    let sources = (await api.get_home_feed_sources())?.sources || [];
    if (sources.length) {
      sources = byMetadataPriority(sources, (s) => s.id.replace(/^ext:/, ''));
      select.innerHTML = sources.map((s) =>
        `<option value="${escHtml(s.id)}">${escHtml(s.label)}</option>`).join('');
      if (!picked && metadataPriority().length) wanted = sources[0].id;
    }
  } catch (e) { /* keep what is there */ }
  if (![...select.options].some((o) => o.value === wanted)) wanted = 'spotify';
  select.value = wanted;
  return wanted;
}

// quiet: the load Home starts on its own in the music look. A missing feed
// (no extension that provides one) is then said once, in the feed's own
// error state on Home, not also as an error toast at every launch.
async function loadExploreData({ quiet = false } = {}) {
  const sectionsContainer = $('explore-sections');
  const greetingEl = $('explore-greeting');
  
  if (!sectionsContainer) return;
  
  rescueRecentSongs();
  sectionsContainer.innerHTML = '<div class="u-ta-center u-p-40 u-c-muted">Loading feed...</div>';
  const source = await refreshExploreSources();
  if (window.pywebview?.api?.get_spotify_home_feed) {
    try {
      const homeData = source === 'spotify' || !window.pywebview.api.get_extension_home_feed
        ? await window.pywebview.api.get_spotify_home_feed()
        : await window.pywebview.api.get_extension_home_feed(source);
      
      if (homeData && homeData.success) {
        if (greetingEl) greetingEl.textContent = homeData.greeting || 'Explore';
        showFeedResult(null);
        renderHomeSections(homeData.sections);
      } else {
        const error = homeData?.error || '';
        if (error && !quiet) logMessage('Failed to load explore feed: ' + error, 'error');
        showFeedResult(error);
      }
    } catch (e) {
      if (!quiet) logMessage('Failed to load explore feed: ' + e, 'error');
      showFeedResult(String(e));
    }
  } else {
    // Demo Mode
    if (greetingEl) greetingEl.textContent = 'Explore (Demo)';
    sectionsContainer.innerHTML = '<div class="u-c-muted">Python backend not connected. Unable to load recommendations.</div>';
  }
}

function renderHomeSections(sections) {
  const container = $('explore-sections');
  rescueRecentSongs();
  container.innerHTML = '';

  let shelfIndex = 0;
  sections.forEach(section => {
    if (!section.items || section.items.length === 0) return;
    const isFirstShelf = shelfIndex++ === 0;

    const sectionEl = document.createElement('div');
    const titleEl = document.createElement('h3');
    titleEl.className = 'explore-section-title m-shelf-link';
    titleEl.textContent = section.title;
    // The title's chevron opens the shelf: the sideways row becomes a grid
    // of every card (the feed gives no "see all" page to go to), and a
    // second click folds it back.
    titleEl.setAttribute('aria-expanded', 'false');
    titleEl.title = 'Show all';
    makeActivatable(titleEl);
    titleEl.onclick = () => {
      const open = sectionEl.classList.toggle('show-all');
      titleEl.setAttribute('aria-expanded', String(open));
      titleEl.title = open ? 'Show less' : 'Show all';
      if (!open) sectionEl.scrollIntoView({ block: 'nearest' });
    };
    sectionEl.appendChild(titleEl);

    const gridEl = document.createElement('div');
    gridEl.className = 'explore-grid';

    section.items.forEach(item => {
      const card = document.createElement('div');
      card.className = 'explore-card';
      makeActivatable(card);
      
      // No cover, or one that fails to load: a neutral square (css/views/
      // explore.css), not another service's logo — the feed may be Apple's
      // or a Jellyfin server's.
      const blank = '<div class="explore-cover-blank" aria-hidden="true">♪</div>';
      // Apple Music supplies a separate wide image for its featured shelf.
      // Prefer it there: the square thumbnail crops the title baked into
      // playlist artwork such as Today's Hits and Carols Covered.
      const featuredCover = isFirstShelf ? item.featured_cover_url : '';
      const cover = artSized(featuredCover || item.cover_url, isFirstShelf ? 260 : 220);
      const subText = item.description || item.artists || item.type;

      card.innerHTML = `
        ${cover
          ? `<img${featuredCover ? ' class="m-featured-cover"' : ''} src="${escHtml(cover)}" alt="" loading="lazy" data-onerror="this.outerHTML='${blank.replace(/"/g, '&quot;')}'">`
          : blank}
        <div class="explore-card-title" title="${escHtml(item.name)}">${escHtml(item.name)}</div>
        <div class="explore-card-subtitle" title="${escHtml(subText)}">${escHtml(subText)}</div>
      `;

      card.onclick = () => {
        // Return to the home page
        switchView('home');
        
        // Insert the URI
        const input = $('urlInput');
        if (input) {
          // open_url: a link the URL box can open, built by the backend for
          // extension feeds (a Jellyfin item becomes <server>/web/#/details?id=…).
          input.value = item.open_url || item.uri || `spotify:${item.type}:${item.id}`;
          // Scatena la ricerca
          onFetch(); 
        }
      };

      gridEl.appendChild(card);
    });

    sectionEl.appendChild(gridEl);
    container.appendChild(sectionEl);
  });
  placeRecentSongs();
}

// ── Boot ──────────────────────────────────────────────────────────────────────
// Pure, for tests: the page to open Mornye on, null to stay where it opened.
// Anything the person or the address already asked for wins.
function startView({ setting, last, exists, radioOff, navigated, typed, setup, elsewhere }) {
  if (navigated || typed || setup || elsewhere) return null;
  const name = setting === 'downloads' ? 'queue' : setting === 'last' ? last : null;
  if (!name || name === 'home' || !exists(name) || (name === 'radio' && radioOff)) return null;
  return name;
}

let startTyped = false;
$('urlInput').addEventListener('input', () => { startTyped = true; });

async function openStartPage() {
  const setting = $('config-start-page')?.value;
  // Whether Radio is on is only known once its status is in.
  if (setting === 'last' && lastPage === 'radio') await loadSpokenStatus();
  await (typeof setupLoading !== 'undefined' ? setupLoading : null);
  const name = startView({
    setting,
    last: lastPage,
    exists: (view) => !!$('view-' + view),
    radioOff: radioOff(),
    navigated: nav.stack.length > 1,
    // A link opened by code (a Recent card) counts as typed.
    typed: startTyped || isFetchingData || !!currentUrl,
    setup: $('setup')?.classList.contains('hidden') === false,
    elsewhere: location.hash.length > 1 || /[?&]scene=/.test(location.search),
  });
  if (!name) return;
  switchView(name);
  navStartHere();
}

window.addEventListener('pywebviewready', async () => {
  // No "backend connected" line here: the backend logs its own as soon as it
  // is ready (_on_loaded() in app.py, and webapp.py in --web mode), so
  // announcing it from this side too printed the same event twice, in two
  // different capitalisations.
  loadHistoryAndProfiles();
  loadStaged();  // the sidebar's waiting-count badge
  loadSidebarPlaylists();
  playerSetupEngine();  // the native engine in the desktop app, when libmpv is there
  checkAuthStatus();
  // The real download folder (MORNYE_DOWNLOAD_DIR in a container, the
  // account's own folder in multi-user mode), not the placeholder in the HTML.
  window.pywebview.api.get_download_dir?.()
    .then((res) => { if (res?.download_dir) window.updateFolderLabel(res.download_dir); })
    .catch(() => {});

  const loaded = await loadStoredSettings();
  if (loaded) await openStartPage();
  initPasteButton();
  loadSearchSources();
  // The music look's Home carries the recommendations; now the backend is
  // there to ask (applySettings may have run before it was).
  if ($('view-home')?.classList.contains('active')) ensureHomeFeed();
});

window.matchMedia('(prefers-color-scheme: dark)').addEventListener?.('change', syncSystemTheme);

// ── Real-time search on keystroke ────────────────────────────────────────────
let _searchDebounceTimer = null;
let _searchSaveTimer = null;
let _lastSearchQuery = '';

// Every provider search gets a number, and only the newest one's answer is
// shown. Searches overlap all the time — a debounced keystroke, a source
// switch re-running the query — and whichever backend call finished last used
// to win, so a slow Spotify answer could replace the Melon results asked for
// after it.
let _searchRequestSeq = 0;
let _activeSearchRequest = 0;

function nextSearchRequest() {
  _searchRequestSeq += 1;
  _activeSearchRequest = _searchRequestSeq;
  return _activeSearchRequest;
}

// The field holds a link now: a search still out is given up. Its answer is
// dropped as stale, so what waits for it (the lock on Fetch, the notice, the
// "Searching…" rows) is taken down here.
function dropRunningSearch() {
  nextSearchRequest();
  _lastSearchQuery = '';
  if (isFetchingData) setFetchingState('hide');
  if ($('track-rows')?.querySelector('.fetch-loader')) {
    $('track-table-wrap')?.classList.add('hidden');
    if ($('recent-wrap')) $('recent-wrap').style.display = '';
  }
}

function isCurrentSearchRequest(payload) {
  const id = payload && typeof payload === 'object' ? payload.request_id : undefined;
  // No id: a backend that does not send one — nothing to compare, keep it.
  return id === undefined || id === null || id === _activeSearchRequest;
}

$('urlInput').addEventListener('input', function() {
  syncInputMode();
  const mode = $('searchMode').value;
  if (mode !== 'search') return;

  const query = this.value.trim();

  // Clear results if query is empty
  if (!query) {
    clearTimeout(_searchDebounceTimer);
    clearTimeout(_searchSaveTimer);
    // No search had run: whatever Home shows is not the field's to clear.
    if (!_lastSearchQuery && !isFetchingData) return;
    clearSearchUI();
    _lastSearchQuery = '';
    nextSearchRequest(); // whatever is still out answers a box that is now empty
    // ...and is dropped as stale, so nothing else would take down a
    // "fetching" notice a Fetch press left up for it.
    if (isFetchingData) setFetchingState('hide');
    const container = $('text-search-results');
    if (container) container.innerHTML = '';
    $('text-search-container')?.classList.add('hidden');
    // Was .remove('hidden') — unhid the track table without ever clearing
    // #track-rows, so backspacing a search query back to empty didn't show
    // "no query" at all: it showed whatever track/album was still sitting
    // in the table from before search mode was even entered (e.g. the
    // track you'd just fetched), looking like a stale result for a search
    // that was never run.
    $('track-table-wrap')?.classList.add('hidden');
    $('track-controls')?.classList.add('hidden');
    if ($('recent-wrap')) $('recent-wrap').style.display = ''; // showSkeletonTracks() hides this once a real query starts
    renderRecentSearches();
    return;
  }

  clearTimeout(_searchDebounceTimer);
  clearTimeout(_searchSaveTimer);
  // Skip if same query
  if (query === _lastSearchQuery) return;

  // Away from Home nothing runs until Enter: typing never moves the window.
  if (!onHomePage()) return;
  // Kept in the recent searches once typing has settled on it.
  _searchSaveTimer = setTimeout(() => saveRecentSearch(query), 1500);
  _searchDebounceTimer = setTimeout(() => {
    if (!onHomePage()) return;
    _lastSearchQuery = query;
    showSearchSkeletons();

    if (window.pywebview?.api) {
      window.pywebview.api.search_provider_async(query, 50, currentSearchSource(), nextSearchRequest()).catch(e => {
        logMessage('Real-time search error: ' + e, 'error');
      });
    }
  }, 350);
});

setTimeout(() => {
  if (!window.pywebview) {
    renderRecent([
      { title:'ICEMAN', label:'ICEMAN', url:'https://open.spotify.com/album/0OAv7DCME2AV4q1KPO95HY' },
      { title:'Certified Lover Boy', label:'CLB', url:'https://open.spotify.com/album/3SpBlxme9WbeUDTbAcVsBN' },
    ]);
  }
}, 500);

// ── ffmpeg warning banner ─────────────────────────────────────────────────
// Informational only — Mornye will still try to install ffmpeg itself
// the first time MP3 transcoding is actually used (see
// core/ffmpeg_check.py's ensure_ffmpeg_installed()); this banner just means
// that hasn't happened/worked yet, not that nothing will be attempted. Tidal
// FLAC muxing and Amazon decryption have no such auto-install and will keep
// failing until ffmpeg is available one way or another.
window.showFfmpegWarning = function(result) {
  // Avoid duplicate banners
  if ($('ffmpeg-warning-banner')) return;

  const banner = document.createElement('div');
  banner.id = 'ffmpeg-warning-banner';
  banner.className = 'ffmpeg-banner';
  banner.innerHTML = `
    <span class="ffmpeg-banner-icon">⚠</span>
    <div class="ffmpeg-banner-body">
      <strong>ffmpeg not found</strong>
      <span>Tidal FLAC muxing and Amazon decryption will be unavailable. MP3 transcoding will try to install ffmpeg automatically the first time you use it.</span>
      <a href="#" class="ffmpeg-banner-link"
        data-onclick="event.preventDefault(); pyWin('open_url', 'https://ffmpeg.org/download.html')">
        Download ffmpeg
      </a>
    </div>
    <button class="ffmpeg-banner-close" data-onclick="this.closest('.ffmpeg-banner').remove()" title="Dismiss">✕</button>
  `;

  // Under Home's title row
  const searchBar = document.querySelector('#view-home .m-home-head');
  if (searchBar && searchBar.parentNode) {
    searchBar.parentNode.insertBefore(banner, searchBar.nextSibling);
  }
};

// ── Node.js warning banner ───────────────────────────────────────────────────
// Informational only, like the ffmpeg one above — Mornye still tries to
// install Node itself the first time a JS extension actually runs (see
// core/node_check.py); this banner just means that hasn't happened/worked
// yet, not that nothing will be attempted.
window.showNodeWarning = function(result) {
  if ($('node-warning-banner')) return;

  const banner = document.createElement('div');
  banner.id = 'node-warning-banner';
  banner.className = 'ffmpeg-banner';
  banner.innerHTML = `
    <span class="ffmpeg-banner-icon">⚠</span>
    <div class="ffmpeg-banner-body">
      <strong>Node.js not found</strong>
      <span>JavaScript extensions won't work until it's installed — Mornye will try to install it automatically the first time you use one.</span>
      <a href="#" class="ffmpeg-banner-link"
        data-onclick="event.preventDefault(); pyWin('open_url', 'https://nodejs.org/en/download')">
        Download Node.js
      </a>
    </div>
    <button class="ffmpeg-banner-close" data-onclick="this.closest('.ffmpeg-banner').remove()" title="Dismiss">✕</button>
  `;

  const searchBar = document.querySelector('#view-home .m-home-head');
  if (searchBar && searchBar.parentNode) {
    searchBar.parentNode.insertBefore(banner, searchBar.nextSibling);
  }
};
// Sets the two version-label DOM elements. Called from Python via the
// generic _push() bridge (desktop: evaluate_js, web: WebSocket dispatch) —
// see mornye/app.py's _push() and frontend/web-shim.js.
// Playcounts that arrived after the table was drawn — a CSV import shows its
// tracklist immediately and fills this column in behind it (see
// _start_csv_playcounts() in api_mixins/csv_import.py), because an arbitrary
// list of tracks costs one Spotify lookup each and there is no album-wide
// query to read them all from at once. Patches the cells in place rather than
// re-rendering, so the user's checkboxes, scroll position and page stay put.
window.app_update_playcounts = function (byId) {
  if (!byId || typeof byId !== 'object') return;
  let patched = 0;
  currentTracks.forEach((t, i) => {
    const count = byId[t.id];
    if (!count) return;
    t.playcount = count;
    patched++;
    // Only the rows on the current page exist in the DOM; the rest pick the
    // value up from currentTracks the next time they are rendered.
    const cb = document.querySelector(`.track-cb[value="${i}"]`);
    const cell = cb && cb.closest('.track-row')?.querySelector('.tr-playcount');
    // A playlist view puts the album name in this column instead — leave it be.
    if (cell && cell.textContent.trim() === '—') {
      cell.textContent = String(count).replace(/\B(?=(\d{3})+(?!\d))/g, ',');
    }
  });
  if (patched) logMessage(`Playcount filled in for ${patched} track(s).`, 'debug');
};

window.__set_version_label = function (version) {
  const tb = document.getElementById('tb-version');
  if (tb) tb.innerText = version;
  const hero = document.getElementById('hero-version');
  if (hero) hero.innerText = 'v' + version;
};
// ══════════ LOCAL AUTO-TAGGER LOGIC ══════════

let localScanData = [];

// ── Drag & drop for the "Fix Local Files" target directory ─────────────────
//
// A dropped item only carries a real, absolute filesystem path when the app
// is running as a native pywebview window (pywebview's embedded webview
// exposes File.path for dropped files/folders, unlike a normal browser
// sandbox). In plain browser/web mode there is no way for JS to learn the
// server-side path of something dragged from the user's OS file manager, so
// we fall back to asking the user to type/paste it instead.
function onLocalDragOver(e) {
    e.preventDefault();
    e.stopPropagation();
    $('local-drop-zone').classList.add('drag-over');
}

function onLocalDragLeave(e) {
    e.preventDefault();
    e.stopPropagation();
    $('local-drop-zone').classList.remove('drag-over');
}

function onLocalDrop(e) {
    e.preventDefault();
    e.stopPropagation();
    $('local-drop-zone').classList.remove('drag-over');

    const files = e.dataTransfer?.files;
    if (!files || !files.length) return;

    const dropped = files[0];
    const realPath = dropped.path; // populated by pywebview's desktop webview

    if (realPath) {
        $('local-path-input').value = realPath;
        if (files.length > 1) {
            toastMgr.info(`Using "${realPath.split(/[\\/]/).pop()}" — drop one folder/file at a time.`);
        }
        startLocalScan();
        return;
    }

    toastMgr.warning(
        "Browsers can't reveal the real folder path of a dropped item — "
        + "paste the absolute path into the field above instead."
    );
}
