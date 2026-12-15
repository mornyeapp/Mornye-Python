// app.js — core: helpers ($, escHtml, apiSafe), the toast manager, confirmation
// dialog, view switching, sidebar, settings search, appearance (ACCENTS),
// density, interface style and backend-call errors.
//
// The app script is split into classic scripts that share one global scope
// (no modules, no bundler): top-level functions, `let` and `const` of one file
// are visible to the others. boot-tail.js loads them in APP_SCRIPTS order,
// this file first; a file may use, while it loads, only what earlier files
// declare. The markup's data-on* handlers name functions on that scope.

let isDirty = false;
let initialSettings = {};

// ── Detect OS and apply system-specific styles ──────────────────────────────
function detectAndApplyOSStyles() {
  // Detect OS from the user agent
  const userAgent = navigator.userAgent.toLowerCase();
  let detectedOS = 'mac'; // Default to macOS (colorful dots)

  if (userAgent.includes('win')) {
    detectedOS = 'windows';
  } else if (userAgent.includes('linux')) {
    detectedOS = 'linux';
  } else if (userAgent.includes('x11')) {
    detectedOS = 'linux';
  }

  // If this is Windows, apply the CSS class for Windows-style buttons
  if (detectedOS === 'windows') {
    document.body.classList.add('windows-style');
  }

  console.log(`[OS Detection] Detected OS: ${detectedOS}`);
}

// Run detection on page load
if (document.readyState === 'loading') {
  document.addEventListener('DOMContentLoaded', detectAndApplyOSStyles);
} else {
  detectAndApplyOSStyles();
}

// While a link is fetched or a search runs, the track table shows a small
// equalizer of bouncing bars and what is happening, in place of the old
// grey placeholder rows. The name stays for its callers; `count` is unused.
function showSkeletonTracks(count = 5, label = 'Fetching metadata…') {
  const container = $('track-rows');
  if (!container) return;
  clearArtistPageParts();
  container.innerHTML = `
    <div class="fetch-loader" role="status" aria-live="polite">
      <div class="fl-bars" aria-hidden="true"><i></i><i></i><i></i><i></i><i></i></div>
      <div class="fl-label">${escHtml(label)}</div>
    </div>`;

  $('track-table-wrap').classList.remove('hidden');
  
  // Hide the recents
  if ($('recent-wrap')) $('recent-wrap').style.display = 'none'; 
  
  // Hide the table header until the real data arrives
  const header = document.querySelector('.track-table-header');
  if (header) header.style.display = 'none';

  // ...and the previous result's page bar: it stayed under the placeholders
  // ("Page 1 of 39" from a playlist while an artist loads), and its Next
  // button put the old playlist back on screen. renderTracks() shows it
  // again when the new result has more than one page.
  updatePaginationControls(0);
}

// Initialize state after loaded settings
function initSettingsTracking() {
    initialSettings = buildConfig();
    isDirty = false;
    updateSaveButtonVisual();
}

function updateSaveButtonVisual() {
    // By id: `.s-actions .act-btn.primary` matched the Local Auto-Tagger's
    // scan button first, so the Settings button never showed the edits.
    const btn = $('settings-save-btn');
    if (!btn) return;
    if (isDirty) {
        btn.style.opacity = "1";
        btn.textContent = "Save Changes (Unsaved)";
        btn.dataset.dirty = "true"; // red border: css/legacy.css
    } else {
        btn.textContent = "Save Changes";
        btn.dataset.dirty = "false";
    }
}

function clearSearchUI() {
    const container = $('text-search-results');
    if (container) container.innerHTML = ''; // Clear the message
    $('text-search-container')?.classList.add('hidden'); // Hide the container
}
// ── Helpers ─────────────────────────────────────────────────────────────────
const $ = id => document.getElementById(id);
// A top-level const is not a window property; the markup's data-on*
// handlers (inline-handlers.js) name it, so it is registered there.
window.MornyeHandlers?.expose({ $ });
const ts = () => new Date().toLocaleTimeString('en-GB', { hour12: false });
// ── Global Initialization ──────────────────────────────────────────────────
const toastMgr = new ToastManager();
// A top-level `const` is not a property of `window`, and the settings code
// reaches the manager as `window.toastMgr`: without this line every
// "Notification sounds" change and every saved setting was dropped, and the
// sound followed only the browser's own localStorage (issue #254).
window.toastMgr = toastMgr;

// ── Keyboard reach for clickable non-buttons (F7) ───────────────────────────
// Rows and cards that act on a click are <div>s (a <button> cannot hold
// their block layout or nested buttons). Each carries tabindex="0" and
// data-activate, and Enter or Space on it is its click. Only the element
// itself: a key typed in a field or on a button inside it is left alone.
function makeActivatable(el, role = 'button') {
  el.tabIndex = 0;
  el.dataset.activate = '';
  if (role && !el.hasAttribute('role')) el.setAttribute('role', role);
  return el;
}
document.addEventListener('keydown', (e) => {
  if (e.key !== 'Enter' && e.key !== ' ') return;
  const el = e.target;
  if (!(el instanceof Element) || !el.hasAttribute('data-activate')) return;
  if (e.repeat) return;
  e.preventDefault();
  el.click();
});

// ── Confirmation dialog (F7) ─────────────────────────────────────────────────
// askConfirm(question, {title, ok, danger}) → Promise<boolean>. Opens
// #confirm-modal in place of the native confirm(), which pywebview draws in
// the OS's own style and outside the window. Escape, the backdrop and Cancel
// answer false. A destructive question (danger) starts on Cancel, so a
// stray Enter does not delete anything; otherwise on the confirm button.
let confirmSettle = null;
// A question replaced by another one before it was answered resolves to null
// (falsy like a "no", but not one).
function askConfirm(question, { title = 'Are you sure?', ok = 'OK', cancel = 'Cancel', danger = false } = {}) {
  const modal = $('confirm-modal');
  if (confirmSettle) confirmSettle(null);
  $('confirm-title').textContent = title;
  $('confirm-message').textContent = question;
  const cancelBtn = $('confirm-cancel');
  if (cancelBtn) cancelBtn.textContent = cancel;
  const okBtn = $('confirm-ok');
  okBtn.textContent = ok;
  okBtn.classList.toggle('danger', danger);
  okBtn.classList.toggle('primary', !danger);
  const opener = document.activeElement;
  modal.classList.remove('hidden');
  (danger ? $('confirm-cancel') : okBtn).focus();
  return new Promise(resolve => {
    confirmSettle = (answer) => {
      confirmSettle = null;
      modal.classList.add('hidden');
      if (opener && typeof opener.focus === 'function' && document.contains(opener)) opener.focus();
      resolve(answer);
    };
  });
}
(function initConfirmDialog() {
  const modal = $('confirm-modal');
  if (!modal) return;
  modal.addEventListener('click', (e) => {
    const b = e.target.closest('[data-confirm]');
    if (b && confirmSettle) confirmSettle(b.dataset.confirm === 'ok');
  });
  modal.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') {
      e.preventDefault(); e.stopPropagation();
      if (confirmSettle) confirmSettle(false);
    } else if (e.key === 'Tab') {
      // Two buttons: keep the focus inside the dialog while it is open.
      const first = $('confirm-cancel'), last = $('confirm-ok');
      if (e.shiftKey && document.activeElement === first) { e.preventDefault(); last.focus(); }
      else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first.focus(); }
    }
  });
})();

// ── View switching ───────────────────────────────────────────────────────────
function switchView(name) {
  if (isDirty) {
    // Ask in the app's own dialog; on "Leave" drop the edits and switch.
    askConfirm('You have unsaved changes. Leave this page without saving them?',
      { title: 'Unsaved changes', ok: 'Leave' }).then(leave => {
      if (!leave) return;
      isDirty = false; // Force reset when the user chooses to leave
      updateSaveButtonVisual();
      switchView(name);
    });
    return;
  }
  document.querySelectorAll('.view').forEach(v => v.classList.remove('active'));
  document.querySelectorAll('.nav-btn[id^="nav-"]').forEach(b => b.classList.remove('active'));
  $('view-' + name)?.classList.add('active');
  $('nav-' + name)?.classList.add('active');
  if (name === 'local') { loadNetworkShares(); loadLocalAutofix(); }
  if (name === 'queue') { loadStaged(); window.dismissDownloadToast?.(); }
  if (name === 'history') loadHistory();
  if (name === 'settings' && $('tc-system')?.classList.contains('active')) loadStorageUsage();
  // Here, not only on the sidebar buttons: every other way in (the command
  // palette, the mobile nav) left these pages on "Loading…".
  if (name === 'following') { loadWeeklyReleases(false); loadSubscriptions(); }
  if (name === 'stats') loadStats();
  if (name === 'explore') loadExploreData();
  if (name === 'player') initPlayerView();
  if (name === 'radio' && typeof initRadioView === 'function') initRadioView();
  if (name === 'home') { ensureHomeFeed(); renderMusicRecentSongs(); }
  if (name === 'home') renderPersonalHome();
  placeQueueDock(name === 'home' && isMusicStyle());
  syncLibraryNav();
}

// Mounted network shares as one-click picks under the library path field:
// smb://nas/Music works typed in too, but only once the OS has mounted it,
// and these are exactly the ones that will open.
async function loadNetworkShares() {
  const box = $('local-network-shares');
  if (!box || !window.pywebview?.api?.get_network_shares) return;
  try {
    const res = await window.pywebview.api.get_network_shares();
    const shares = res?.shares || [];
    box.classList.toggle('hidden', shares.length === 0);
    box.innerHTML = shares.length
      ? '<span class="share-chips-label">Network:</span>' + shares.map(s =>
          `<button type="button" class="share-chip" title="${escHtml(s.path)}" data-path="${escHtml(s.path)}">`
          + '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="2" y="3" width="20" height="8" rx="2"/><rect x="2" y="13" width="20" height="8" rx="2"/><line x1="6" y1="7" x2="6.01" y2="7"/><line x1="6" y1="17" x2="6.01" y2="17"/></svg>'
          + `${escHtml(s.label)}</button>`).join('')
      : '';
    box.querySelectorAll('.share-chip').forEach(btn => btn.addEventListener('click', () => {
      const input = $('local-path-input');
      if (input) { input.value = btn.dataset.path; input.focus(); }
    }));
  } catch (e) { /* the field still accepts a typed path */ }
}

// ── Sidebar ──────────────────────────────────────────────────────────────────
// Labelled by default; collapsed it folds back to the icon rail. The choice is
// a per-browser convenience, so localStorage is enough — the <body> script in
// index.html applies it before the first paint.
function toggleSidebar(force) {
  const collapsed = typeof force === 'boolean'
    ? force
    : !document.body.classList.contains('sidebar-collapsed');
  document.body.classList.toggle('sidebar-collapsed', collapsed);
  const btn = document.querySelector('.sb-collapse');
  if (btn) {
    btn.setAttribute('aria-pressed', String(collapsed));
    btn.title = collapsed ? 'Expand sidebar' : 'Collapse sidebar';
    const label = btn.querySelector('.nav-label');
    if (label) label.textContent = collapsed ? 'Expand' : 'Collapse';
  }
  try { localStorage.setItem('mornye-sidebar', collapsed ? 'collapsed' : 'expanded'); } catch (e) {}
}

// ── Settings search ──────────────────────────────────────────────────────────
// Typing searches every page at once: all pages are shown, rows whose label
// does not match are hidden, and a section with nothing left goes too. An
// empty query puts the single active page back.
function filterSettings(query) {
  const q = (query || '').trim().toLowerCase();
  const body = document.querySelector('#view-settings .s-body');
  if (!body) return;
  body.classList.toggle('searching', !!q);
  let anyVisible = false;
  body.querySelectorAll('.tc').forEach(tc => {
    let pageHits = 0;
    tc.querySelectorAll('.s-section').forEach(section => {
      const title = (section.querySelector('.s-title')?.textContent || '').toLowerCase();
      const titleHit = !!q && title.includes(q);
      let hits = 0;
      section.querySelectorAll('.s-row').forEach(row => {
        const hit = !q || titleHit || row.textContent.toLowerCase().includes(q);
        row.classList.toggle('s-filtered', !hit);
        if (hit) hits++;
      });
      const rows = section.querySelectorAll('.s-row').length;
      // Sections built from something other than .s-row (lists, grids) match
      // on their whole text instead.
      const sectionHit = !q || titleHit || hits > 0
        || (rows === 0 && section.textContent.toLowerCase().includes(q));
      section.classList.toggle('s-filtered', !sectionHit);
      if (sectionHit) pageHits++;
    });
    tc.classList.toggle('search-hit', !!q && pageHits > 0);
    if (pageHits > 0) anyVisible = true;
  });
  $('settings-no-match')?.classList.toggle('hidden', !q || anyVisible);
}

function switchTab(name, btn) {
  const search = $('settings-search');
  if (search && search.value) { search.value = ''; filterSettings(''); }
  // A caller outside the tab strip may not have the button: find it, and stop
  // before clearing the active tab if there is nothing to switch to.
  btn = btn || document.querySelector(`.stab[data-onclick*="'${name}'"]`);
  const panel = $('tc-' + name);
  if (!btn || !panel) return;
  document.querySelectorAll('.stab').forEach(t => t.classList.remove('active'));
  document.querySelectorAll('.tc').forEach(c => c.classList.remove('active'));
  btn.classList.add('active');
  panel.classList.add('active');
  if (name === 'system') {
    // Lists the installed extensions' checks without running them; Check
    // runs them. Re-read each time: an extension may have been installed.
    if (!extensionStatusChecking) loadExtensionStatusList();
    loadStorageUsage();
  }
  if (name === 'playback') { renderPlayerFolderSettings(); loadPlayerSettings(); }
  if (name === 'connections') { loadLinkSettings(); loadConnectSettings(); loadIntegrationSettings(); }
  else stopLinkPolling();
  if (name === 'extensions') {
    loadFlacoraExtensions();
    loadRegistries();
    loadDirectories();
    loadTrustedKeys();
    loadExtensionSettings();
    loadExtensionHealth();
    loadSignedSessions();
  }
}

// ── Appearance ───────────────────────────────────────────────────────────────
// The theme class goes on BOTH <html> and <body>. The tokens are declared on
// :root and overridden per theme, and `html { background: var(--bg) }` reads
// them from <html> — with the class only on <body>, <html> kept resolving
// --bg to the light default, so the page's outermost background (what shows
// through on overscroll and around the content) stayed light grey in dark
// mode. Keeping both in sync also means the pre-paint script in index.html
// and this function can't disagree about which element carries the state.
function setThemeClass(dark) {
  for (const el of [document.documentElement, document.body]) {
    if (!el) continue;
    el.classList.toggle('dark-theme', dark);
    el.classList.toggle('light-theme', !dark);
  }
  // The browser chrome around the page follows the theme too — on a phone
  // that is Chrome's address bar, and the status/gesture bars of an
  // installed PWA. index.html's pre-paint script sets the same tag for the
  // first frame; this keeps it honest when the theme is switched later, or
  // when the OS flips under an 'auto' choice.
  try {
    const tc = document.querySelector('meta[name="theme-color"]');
    if (tc) tc.setAttribute('content', dark ? '#0d0d0d' : '#f2f2f0');
  } catch (e) { /* no <head> access is not worth failing the theme over */ }
}

function applyTheme(mode) {
  if (mode === 'light' || mode === 'dark') {
    setThemeClass(mode === 'dark');
  } else {
    setThemeClass(window.matchMedia('(prefers-color-scheme: dark)').matches);
  }
}

function changeTheme() {
  const val = $('config-theme').value;
  applyTheme(val);
  try {
    localStorage.setItem('mornye-theme-mode', val);
    // Mirror the choice into the settings blob as well. saveSettings() only
    // writes it when the user presses Save, so without this the blob kept
    // saying 'auto' while mornye-theme-mode said 'dark' — and the blob is
    // what applySettings() reads at boot, which is how a picked dark theme
    // came back light on the next launch.
    const stored = JSON.parse(localStorage.getItem(SETTINGS_STORAGE_KEY) || '{}');
    stored.theme = val;
    localStorage.setItem(SETTINGS_STORAGE_KEY, JSON.stringify(stored));
  } catch (e) {}
  // …and into gui-settings.json, which is the copy that actually survives.
  // Both localStorage writes above live in the web view's per-origin storage,
  // and the desktop window has not historically kept that across launches
  // (see run_gui() in app.py), so on its own the picker never stuck. This is
  // a theme-only merge, so it cannot clobber unsaved edits elsewhere in the
  // Settings form.
  try {
    window.pywebview?.api?.save_theme?.(val);
  } catch (e) {}
}

function syncSystemTheme(e) {
  const val = $('config-theme')?.value || 'auto';
  if (val === 'auto') applyTheme('auto');
}

//: Must match MornyeAPI.ACCENTS in app.py and the blocks in css/accents.css.
//: 'amber' (the console look's signal) is the default and has no block of
//: its own: it is what tokens.css already says, so it is applied by removing
//: the attribute. An accent changes the signal tokens and nothing else.
const ACCENTS = ['amber', 'teal', 'green', 'blue', 'purple', 'pink', 'orange', 'red', 'cyan'];
//: Bumped by a rebrand that changes the default accent. Stored both in
//: localStorage ('mornye-brand') and in gui-settings.json ('brand', written by
//: save_accent()) so the one-off migration below happens once per install.
const BRAND_VERSION = 3;

// The default was 'green' before the 2026 warm rebrand and 'teal' until the
// console redesign; a stored one is nearly always that untouched default
// rather than a choice. Move it to amber once; anyone who picks teal or
// green again afterwards keeps it.
function migrateAccent(accent, cfgBrand) {
  let done = Number(cfgBrand) >= BRAND_VERSION;
  try { done = done || localStorage.getItem('mornye-brand') === String(BRAND_VERSION); } catch (e) {}
  try { localStorage.setItem('mornye-brand', String(BRAND_VERSION)); } catch (e) {}
  return (!done && (accent === 'green' || accent === 'teal')) ? 'amber' : accent;
}

// data-accent goes on <html> *and* <body>, the same pair the theme classes
// use (see setThemeClass) — css/accents.css keys the blocks off both, so
// that the token values are in scope no matter which element a rule resolves
// against.
function applyAccent(accent) {
  const val = ACCENTS.includes(accent) ? accent : 'amber';
  for (const el of [document.documentElement, document.body]) {
    if (!el) continue;
    if (val === 'amber') el.removeAttribute('data-accent');
    else el.setAttribute('data-accent', val);
  }
  // The music look's swatches (.m-swatches) mirror the select.
  document.querySelectorAll('.m-swatches [data-a]').forEach((b) => {
    b.classList.toggle('on', b.dataset.a === val);
    b.setAttribute('aria-checked', String(b.dataset.a === val));
  });
}

// A swatch in the music look: the same choice as the Accent select.
function pickAccent(accent) {
  const select = $('config-accent');
  if (!select || !ACCENTS.includes(accent)) return;
  select.value = accent;
  changeAccent();
}

function changeAccent() {
  const val = $('config-accent')?.value || 'amber';
  applyAccent(val);
  // Three copies for the same reason changeTheme() keeps three: the two
  // localStorage writes are per-origin and can vanish, gui-settings.json is
  // the one that survives a restart.
  try {
    localStorage.setItem('mornye-accent', val);
    const stored = JSON.parse(localStorage.getItem(SETTINGS_STORAGE_KEY) || '{}');
    stored.accent = val;
    localStorage.setItem(SETTINGS_STORAGE_KEY, JSON.stringify(stored));
  } catch (e) {}
  try {
    window.pywebview?.api?.save_accent?.(val);
  } catch (e) {}
}

// ── Zoom (N4, the "Density" setting) ───────────────────────────────────────
// Each density is one plain zoom of the whole interface, 10% apart, and
// nothing else: the same factor in Settings, on Cmd/Ctrl +/−/0 and after a
// restart. Stored like the accent: localStorage for the next first paint
// (boot-head.js, which keeps its own copy of DENSITY_ZOOM — keep the two in
// step), the settings blob, and gui-settings.json (save_density), the copy
// that survives.
const DENSITIES = ['extra-compact', 'compact', 'comfortable', 'large', 'extra-large'];
// The desktop window zooms natively (set_page_zoom, WKWebView pageZoom —
// like Cmd-+ in Safari); where that isn't available (browser tab, other
// platforms) css/layout.css applies CSS zoom under data-zoom="css", by
// --page-zoom. Only ever one of the two, never both.
const DENSITY_ZOOM = { 'extra-compact': 0.8, compact: 0.9, comfortable: 1, large: 1.1, 'extra-large': 1.2 };

function applyDensity(density) {
  const val = DENSITIES.includes(density) ? density : 'comfortable';
  applyPageZoom(DENSITY_ZOOM[val]);
}

// Every call is absolute (a factor, never "one step more"), and only the
// latest call decides between native and CSS zoom: an older native answer
// arriving late must not switch CSS zoom back on under a native one.
let pageZoomCall = 0;
function applyPageZoom(factor) {
  const call = ++pageZoomCall;
  document.documentElement.style.setProperty('--page-zoom', String(factor));
  const setCss = (on) => {
    if (call !== pageZoomCall) return;
    if (on) document.documentElement.setAttribute('data-zoom', 'css');
    else document.documentElement.removeAttribute('data-zoom');
  };
  const native = window.pywebview?.api?.set_page_zoom;
  if (typeof native !== 'function') { setCss(factor !== 1); return; }
  // Until the window answers, CSS zoom holds the size (boot-head.js already
  // put it there), so nothing jumps; the native zoom then replaces it.
  Promise.resolve(native(factor))
    .then(res => setCss(!(res && res.ok) && factor !== 1))
    .catch(() => setCss(factor !== 1));
}

// The CSS zoom on <body> (data-zoom="css"), 1 when the window zooms
// natively. Coordinates from the viewport (clientX, getBoundingClientRect,
// innerWidth) must be divided by it before they go into a fixed element's
// left/top inside <body>, or the zoom scales them a second time.
function cssPageZoom() {
  if (!document.documentElement.hasAttribute('data-zoom')) return 1;
  return parseFloat(getComputedStyle(document.body).zoom) || 1;
}

function setDensity(val) {
  if (!DENSITIES.includes(val)) val = 'comfortable';
  const select = $('config-density');
  if (select) select.value = val;
  applyDensity(val);
  try {
    localStorage.setItem('mornye-density', val);
    const stored = JSON.parse(localStorage.getItem(SETTINGS_STORAGE_KEY) || '{}');
    stored.density = val;
    localStorage.setItem(SETTINGS_STORAGE_KEY, JSON.stringify(stored));
  } catch (e) {}
  try {
    window.pywebview?.api?.save_density?.(val);
  } catch (e) {}
}

function changeDensity() {
  setDensity($('config-density')?.value || 'comfortable');
}

// Cmd/Ctrl + and − step through the same levels as the setting, Cmd/Ctrl 0
// goes back to 100%; each step is saved exactly like a pick in Settings.
function currentDensity() {
  let val = $('config-density')?.value;
  if (!DENSITIES.includes(val)) {
    try { val = localStorage.getItem('mornye-density'); } catch (e) {}
  }
  return DENSITIES.includes(val) ? val : 'comfortable';
}
document.addEventListener('keydown', (e) => {
  if (!(e.metaKey || e.ctrlKey) || e.altKey) return;
  let next;
  if (e.key === '=' || e.key === '+') next = DENSITIES.indexOf(currentDensity()) + 1;
  else if (e.key === '-' || e.key === '_') next = DENSITIES.indexOf(currentDensity()) - 1;
  else if (e.key === '0') next = DENSITIES.indexOf('comfortable');
  else return;
  e.preventDefault();
  if (e.repeat && (next < 0 || next >= DENSITIES.length)) return;
  next = Math.min(Math.max(next, 0), DENSITIES.length - 1);
  if (DENSITIES[next] !== currentDensity()) setDensity(DENSITIES[next]);
});

// ── Interface style ────────────────────────────────────────────────────────
// 'console' is the monospace console look; 'modern' the SpotiFLAC-style
// look (css/modern.css, js/modern.js); 'music' the music-app look
// (css/music-tokens.css + css/music.css, keyed off data-style="music" on
// <html> and <body>). Stored like the density: localStorage for the next
// first paint (boot-head.js), the settings blob, and gui-settings.json
// (save_style). Must match MornyeAPI.STYLES in app.py.
const STYLES = ['music', 'console', 'modern'];

function isMusicStyle() {
  return document.documentElement.getAttribute('data-style') === 'music';
}

function applyStyle(style) {
  const val = STYLES.includes(style) ? style : STYLES[0];
  for (const el of [document.documentElement, document.body]) {
    if (!el) continue;
    if (val === 'console') el.removeAttribute('data-style');
    else el.setAttribute('data-style', val);
  }
  // Music has a labelled sidebar and deliberately hides the collapse
  // control. Remove a stale Console preference at runtime too, so a style
  // switch cannot leave it compressed for the rest of the session.
  if (val !== 'console') {
    document.body.classList.remove('sidebar-collapsed');
    try { localStorage.setItem('mornye-sidebar', 'expanded'); } catch (e) {}
  }
  mountHomeFeed(val === 'music');
  if (typeof applyModernLayout === 'function') applyModernLayout(val === 'modern');
  // History's rows carry the covers only in the music look: redrawn on a
  // switch either way.
  if ($('view-history')?.classList.contains('active')) loadHistory();
}

function changeStyle() {
  const val = $('config-style')?.value || 'console';
  applyStyle(val);
  try {
    localStorage.setItem('mornye-style', val);
    const stored = JSON.parse(localStorage.getItem(SETTINGS_STORAGE_KEY) || '{}');
    stored.style = val;
    localStorage.setItem(SETTINGS_STORAGE_KEY, JSON.stringify(stored));
  } catch (e) {}
  try {
    window.pywebview?.api?.save_style?.(val);
  } catch (e) {}
}

// In the music look Home is also where the recommendations are, the way a
// music app's Home is: Explore's feed (picker and sections, #explore-feed)
// moves into #recent-wrap, which Home already hides while an album is open
// and shows again when it closes, and the Explore entry leaves the sidebar.
// Back in the console look the feed returns to its own page. Moving the
// nodes keeps their ids and handlers, so loadExploreData() works in both.
let exploreFeedHome = null;
let exploreSourceHome = null;
let homeFeedLoaded = false;

function mountHomeFeed(music) {
  const feed = $('explore-feed');
  const slot = $('recent-wrap');
  if (!feed || !slot) return;
  if (!exploreFeedHome) exploreFeedHome = feed.parentElement;
  if (music) {
    if (feed.parentElement !== slot) slot.prepend(feed);
  } else if (exploreFeedHome && feed.parentElement !== exploreFeedHome) {
    exploreFeedHome.appendChild(feed);
  }
  // The source picker sits beside Home's title in the music look
  // ("Recommendations from …"), in the feed's own header otherwise.
  const picker = $('explore-source');
  const pickSlot = $('m-feed-slot');
  if (picker && pickSlot) {
    if (!exploreSourceHome) exploreSourceHome = picker.parentElement;
    if (music) pickSlot.appendChild(picker);
    else if (exploreSourceHome && picker.parentElement !== exploreSourceHome) exploreSourceHome.appendChild(picker);
  }
  $('nav-explore')?.classList.toggle('hidden', music);
  placeVersion(music);
  if (music && $('view-explore')?.classList.contains('active')) switchView('home');
  const onHome = $('view-home')?.classList.contains('active');
  placeQueueDock(music && onHome);
  if (music && onHome) { ensureHomeFeed(); renderMusicRecentSongs(); renderPersonalHome(); }
}

// The version sits under Settings, at the foot of the sidebar, in the music
// look; beside the brand in the console look.
let versionHome = null;

function placeVersion(music) {
  const ver = $('sb-version');
  const settings = $('nav-settings');
  if (!ver || !settings) return;
  if (!versionHome) versionHome = ver.parentElement;
  if (music) { if (settings.nextElementSibling !== ver) settings.after(ver); }
  else if (versionHome && ver.parentElement !== versionHome) versionHome.appendChild(ver);
}

// The sidebar's Search in the music look: Home, in search mode, focused.
function musicSearch() {
  switchView('home');
  setSearchModeTo('search');
  $('urlInput')?.focus();
}

// The Link / Search / CSV control drives the same mode the console look's
// toggle does; this only says which one to be in.
function setSearchModeTo(mode) {
  if ($('searchMode') && $('searchMode').value !== mode) toggleSearchMode();
  syncModeSeg();
}

function syncModeSeg() {
  const mode = $('searchMode')?.value || 'link';
  document.querySelectorAll('.m-seg [data-mode]').forEach((b) => {
    b.classList.toggle('on', b.dataset.mode === mode);
    b.setAttribute('aria-pressed', String(b.dataset.mode === mode));
  });
}

// The download dock is a floating pill in the music look, except on Home,
// where it sits under the fetch bar as the "Downloading …" line. Only the
// node moves: renderQueueNow() keeps filling it by id wherever it is, and
// it goes back to <body> on every other page, so it never disappears with
// a view (the reason it lives at body level, see index.html).
let queueDockHome = null;

// ── Backend call errors ──────────────────────────────────────────────────
// A Python exception (or a dropped connection in --web) rejects the call's
// promise. Most handlers read the answer as `{status, error}` and had no
// catch: a rejection left their button disabled on "Saving…"/"Moving…"
// with nothing said. apiSafe turns the rejection into that same shape.
function apiErrorText(e) {
  const text = String(e?.message || e || '').trim();
  return text && text !== '[object Object]' ? text : 'The app did not answer.';
}

// Saves text as a file. In the desktop window an <a download> blob link is
// not downloaded: WebKit opened the file in place of the app, with no way
// back. There it goes through the native Save dialog (save_text_file in
// app.py); in a browser it is an ordinary download.
// Resolves to true when saved, false when cancelled; throws on an error.
async function saveTextFile(name, text, type = 'text/plain') {
  const native = !window.__mornyeWeb && window.pywebview?.api?.save_text_file;
  if (native) {
    const res = await window.pywebview.api.save_text_file(name, text);
    if (res?.status === 'ok') return true;
    if (res?.status === 'cancelled') return false;
    if (res?.status !== 'unsupported') throw new Error(res?.error || `Could not save ${name}.`);
  }
  const url = URL.createObjectURL(new Blob([text], { type: `${type};charset=utf-8` }));
  const link = document.createElement('a');
  link.href = url;
  link.download = name;
  document.body.appendChild(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
  return true;
}

function apiSafe(call) {
  return Promise.resolve(call).catch((e) => {
    console.error('[api]', e);
    return { status: 'error', ok: false, error: apiErrorText(e) };
  });
}

// Whatever still rejects unhandled is said once, not swallowed. Media
// promises (play() interrupted by the next track) are expected and stay quiet.
let lastUnhandledToast = { text: '', at: 0 };
window.addEventListener('unhandledrejection', (event) => {
  const reason = event.reason;
  const name = reason?.name || '';
  if (name === 'AbortError' || name === 'NotAllowedError' || name === 'NotSupportedError') return;
  const text = apiErrorText(reason);
  console.error('[unhandled]', reason);
  const now = Date.now();
  if (text === lastUnhandledToast.text && now - lastUnhandledToast.at < 5000) return;
  lastUnhandledToast = { text, at: now };
  if (typeof toastMgr !== 'undefined' && toastMgr?.error) toastMgr.error(text);
});

function placeQueueDock(onMusicHome) {
  const dock = $('queue-dock');
  const bar = $('search-bar');
  if (!dock || !bar) return;
  if (!queueDockHome) queueDockHome = dock.parentElement;
  if (onMusicHome) {
    if (dock.previousElementSibling !== bar) bar.after(dock);
  } else if (queueDockHome && dock.parentElement !== queueDockHome) {
    queueDockHome.appendChild(dock);
  }
}

// "Recently Added" on the music look's Home: the newest downloaded songs,
// three columns of three, with the cover read from each file.
async function renderMusicRecentSongs() {
  const shelf = $('m-recent-songs');
  const grid = $('m-recent-songs-grid');
  const api = window.pywebview?.api;
  if (!shelf || !grid || !isMusicStyle() || typeof api?.get_download_history !== 'function') return;
  let items = [];
  try {
    const res = await api.get_download_history('', 'newest', 30);
    items = (res?.items || []).filter((r) => r.success).slice(0, 9);
  } catch (e) { items = []; }
  shelf.classList.toggle('hidden', !items.length);
  if (!items.length) { grid.innerHTML = ''; return; }
  let covers = {};
  try {
    const paths = items.map((r) => r.file_path).filter(Boolean);
    if (paths.length && typeof api.get_track_thumbs === 'function') covers = (await api.get_track_thumbs(paths, 96)) || {};
  } catch (e) { covers = {}; }
  grid.innerHTML = items.map((r) => {
    const cover = covers[r.file_path];
    const art = cover
      ? `<img class="m-song-art" src="${escHtml(cover)}" alt="" loading="lazy">`
      : '<div class="m-song-art m-song-blank" aria-hidden="true">♪</div>';
    const fmt = (r.format || '').toUpperCase();
    return `<div class="m-song" title="${escHtml(r.file_path || '')}">
      ${art}
      <div class="m-song-text"><div class="m-song-title">${escHtml(r.title || 'Untitled')}</div>
        <div class="m-song-artist">${escHtml(r.artist || '')}</div></div>
      ${fmt ? `<span class="m-song-q">${escHtml(fmt)}</span>` : ''}
    </div>`;
  }).join('');
  placeRecentSongs();
}

// The feed's container is emptied on every load (innerHTML), which would
// take the shelf with it once placeRecentSongs() has put it in there: it
// steps back out to #recent-wrap first.
function rescueRecentSongs() {
  const shelf = $('m-recent-songs');
  const wrap = $('recent-wrap');
  if (shelf && wrap && $('explore-sections')?.contains(shelf)) {
    wrap.insertBefore(shelf, wrap.querySelector('.recent-container'));
  }
}

// After the feed's first shelf (Top Picks), as on a music app's Home.
function placeRecentSongs() {
  // The personal Home orders its sections itself (Edit Home).
  if (personalHome) return;
  const shelf = $('m-recent-songs');
  const first = $('explore-sections')?.firstElementChild;
  if (shelf && first && isMusicStyle() && first.nextElementSibling !== shelf) first.after(shelf);
}

// Top Picks: the panel under each card takes the colour of its artwork, the
// album page's own averaging (applyAlbumGlow) on a second, CORS-enabled
// copy of the image. A host without CORS leaves the neutral panel.
function tintPickCard(card, url) {
  if (!url) return;
  const img = new Image();
  img.crossOrigin = 'anonymous';
  img.onload = () => {
    try {
      const SIZE = 16;
      const canvas = document.createElement('canvas');
      canvas.width = SIZE; canvas.height = SIZE;
      const ctx = canvas.getContext('2d');
      ctx.drawImage(img, 0, 0, SIZE, SIZE);
      const { data } = ctx.getImageData(0, 0, SIZE, SIZE);
      let r = 0, g = 0, b = 0, n = 0;
      for (let i = 0; i < data.length; i += 4) { r += data[i]; g += data[i + 1]; b += data[i + 2]; n++; }
      // Darkened so the white text on it stays readable.
      const k = 0.55;
      card.style.setProperty('--pick-bg', `rgb(${Math.round(r / n * k)}, ${Math.round(g / n * k)}, ${Math.round(b / n * k)})`);
      card.classList.add('m-tinted');
    } catch (e) { /* tainted canvas: keep the neutral panel */ }
  };
  img.src = url;
}

// Following, music look: "Follow several artists at once" is folded behind
// a button under the follow field, as in the mockup.
function toggleBulkFollow() {
  const box = $('m-bulk-follow');
  if (!box) return;
  const open = !box.classList.contains('m-open');
  box.classList.toggle('m-open', open);
  document.querySelector('.m-bulk-toggle')?.setAttribute('aria-expanded', String(open));
  if (open) $('subscription-bulk-input')?.focus();
}

// Queue, music look: "9 items · 3 downloading" under the title, from the
// staged queue and the live downloads.
function updateMusicQueueSub() {
  const el = $('m-queue-sub');
  if (!el) return;
  const items = (stagedState.items || []).length;
  const active = queue.filter((q) => q.status === 'active').length;
  el.textContent = [`${items} item${items === 1 ? '' : 's'}`, active ? `${active} downloading` : '']
    .filter(Boolean).join(' · ');
}

// The feed is fetched once per launch when Home first shows it; the picker
// and the error state's retry reload it on demand, as on Explore.
function ensureHomeFeed() {
  if (homeFeedLoaded || !isMusicStyle()) return;
  if (!window.pywebview?.api) return; // the boot handler asks again once the backend is up
  homeFeedLoaded = true;
  loadExploreData({ quiet: true });
}

// ── Escape HTML ───────────────────────────────────────────────────────────────
function escHtml(s) {
  return String(s || '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}

// Returns the URL only if it's an ordinary http(s) one, otherwise null.
// Cover/avatar URLs arrive from whichever metadata provider answered, and
// they end up in src attributes and in fetches — neither should ever be
// handed a javascript:, data: or file: URL.
// Apple's artwork comes as …/3000x3000bb.jpg, about 2.5 MB each: the size
// a downloaded file's tag wants, not a 170px card. An artist page draws a
// hundred and more of them, which made it slow to fill and left WebKit
// giving up on some (the broken-image "?"). The same image server makes
// any size, so what is only shown asks for `px` (times the screen's
// density). Other hosts' URLs pass through unchanged.
const MZ_ART_RE = /^(https:\/\/[^/]*mzstatic\.com\/image\/thumb\/.+\/)(\d+)x(\d+)([a-z]*)\.(jpg|jpeg|png|webp)$/i;
function artSized(url, px) {
  const u = String(url || '');
  const m = MZ_ART_RE.exec(u);
  if (!m) return u;
  const want = Math.round(px * Math.min(window.devicePixelRatio || 1, 2));
  const w = Number(m[2]), h = Number(m[3]);
  if (!w || !h || Math.max(w, h) <= want) return u;
  const scale = want / Math.max(w, h);
  return `${m[1]}${Math.round(w * scale)}x${Math.round(h * scale)}${m[4]}.${m[5]}`;
}

function httpUrlOrNull(u) {
  if (!u) return null;
  try {
    const parsed = new URL(String(u), window.location.href);
    return (parsed.protocol === 'http:' || parsed.protocol === 'https:')
      ? parsed.href
      : null;
  } catch {
    return null;
  }
}

function formatDuration(ms) {
  if (!ms) return '—';
  const s = Math.floor(ms / 1000);
  const m = Math.floor(s / 60); const sec = s % 60;
  return `${m}:${sec.toString().padStart(2, '0')}`;
}

// "1 hr 14 min" / "38 min" — for a whole album's runtime, where mm:ss would
// just be a big number.
function formatLongDuration(ms) {
  const total = Math.round((Number(ms) || 0) / 1000);
  if (!total) return '';
  const h = Math.floor(total / 3600);
  const m = Math.round((total % 3600) / 60);
  return h ? `${h} hr ${m} min` : `${m} min`;
}

// "2026-05-15 · 3 months ago" — the date on its own answers "when", but not
// the question actually being asked of a release date in a downloader ("is
// this new?"), which otherwise needs mental arithmetic against today. Coarse
// on purpose: one unit, and nothing at all under a day ("today"), because a
// release date has no time-of-day to be precise about.
function withRelativeAge(dateStr) {
  const raw = String(dateStr || '').trim();
  if (!raw) return '';
  // A year-only release ("1998") has no month or day to measure from.
  if (!/^\d{4}-\d{2}-\d{2}/.test(raw)) return raw;

  const then = new Date(raw + 'T00:00:00');
  if (Number.isNaN(then.getTime())) return raw;

  const days = Math.floor((Date.now() - then.getTime()) / 86400000);
  if (days < 0) return `${raw} · upcoming`;
  if (days === 0) return `${raw} · today`;

  const units = [
    [365, 'year'],
    [30, 'month'],
    [7, 'week'],
    [1, 'day'],
  ];
  for (const [size, label] of units) {
    const n = Math.floor(days / size);
    if (n >= 1) return `${raw} · ${n} ${label}${n === 1 ? '' : 's'} ago`;
  }
  return raw;
}

// Escapes for attribute values too (quotes), used by the extension pages.
function regEscapeHtml(str) {
  const d = document.createElement('div');
  d.textContent = str ?? '';
  return d.innerHTML
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}
