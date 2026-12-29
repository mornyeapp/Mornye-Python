// app.js — core: helpers ($, escHtml, apiSafe), the toast manager, confirmation
// dialog, view switching, sidebar, settings search, appearance (ACCENTS),
// density and backend-call errors.
//
// The app script is split into classic scripts that share one global scope
// (no modules, no bundler): top-level functions, `let` and `const` of one file
// are visible to the others. boot-tail.js loads them in APP_SCRIPTS order,
// this file first; a file may use, while it loads, only what earlier files
// declare. The markup's data-on* handlers name functions on that scope.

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
  clearLinkPage();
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
// `alt` adds a third answer, returned as 'alt'.
function askConfirm(question, { title = 'Are you sure?', ok = 'OK', cancel = 'Cancel', danger = false, alt = '' } = {}) {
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
  const altBtn = $('confirm-alt');
  if (altBtn) {
    altBtn.textContent = alt;
    altBtn.classList.toggle('hidden', !alt);
  }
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
    if (b && confirmSettle) confirmSettle(b.dataset.confirm === 'alt' ? 'alt' : b.dataset.confirm === 'ok');
  });
  modal.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') {
      e.preventDefault(); e.stopPropagation();
      if (confirmSettle) confirmSettle(false);
    } else if (e.key === 'Tab') {
      // Keep the focus inside the dialog while it is open.
      const first = $('confirm-cancel'), last = $('confirm-ok');
      if (e.shiftKey && document.activeElement === first) { e.preventDefault(); last.focus(); }
      else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first.focus(); }
    }
  });
})();

// ── View switching ───────────────────────────────────────────────────────────
// Kept per browser for "Open Mornye on: Last page". Read before anything moves.
const LAST_PAGE_KEY = 'mornye-last-page';
let lastPage = null;
try { lastPage = localStorage.getItem(LAST_PAGE_KEY); } catch (e) { /* private mode */ }

function rememberPage(name) {
  try { localStorage.setItem(LAST_PAGE_KEY, name); } catch (e) { /* private mode */ }
}

// `then` runs once the window is there.
function switchView(name, then) {
  if (name === 'explore') { switchView('home', then); return; }
  if (name === 'radio' && typeof radioOff === 'function' && radioOff()) return;
  // History is the "Done" tab of Downloads.
  if (name === 'history') {
    setDlTab('done');
    switchView('queue', then);
    return;
  }
  // Leaving Downloads makes the removals still waiting for Undo.
  if (name !== 'queue' && $('view-queue')?.classList.contains('active')) {
    dlSelected.clear();
    dlCommitRemovals();
  }
  document.querySelectorAll('.view').forEach(v => v.classList.remove('active'));
  $('view-' + name)?.classList.add('active');
  rememberPage(name);
  syncSectionNav(name);
  if (name === 'local') { loadNetworkShares(); loadLocalAutofix(); }
  if (name === 'queue') window.dismissDownloadToast?.();
  if (name === 'settings') { loadSettingsGroup(currentSettingsGroup()); reloadStoredSettings(); }
  else stopLinkPolling();
  // The signed sessions' countdown only runs while their page is on screen.
  if (name !== 'extensions' && typeof signedSessionsTimer !== 'undefined') clearInterval(signedSessionsTimer);
  // Here, not only on the sidebar buttons: every other way in (the command
  // palette, the mobile nav) left these pages on "Loading…".
  if (name === 'extensions') loadExtensionsPage().then(() => then?.());
  if (name === 'following') { loadWeeklyReleases(false); loadSubscriptions(); }
  if (name === 'stats') loadStats();
  if (name === 'upkeep') loadUpkeep();
  if (name === 'player') initPlayerView();
  if (name === 'radio' && typeof initRadioView === 'function') initRadioView();
  if (name === 'home') { ensureHomeFeed(); renderMusicRecentSongs(); }
  if (name === 'home') renderPersonalHome();
  // Home with nothing in the field lists the recent fetches again.
  if (name === 'home' && !$('urlInput')?.value.trim()) setSearchModeTo('link');
  placeQueueDock(name === 'home');
  renderQueue(); // the dock is hidden on Downloads
  syncLibraryNav();
  then?.();
  if (name === 'queue') loadDownloadsPage();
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

// ── Settings groups and search ───────────────────────────────────────────────
//: What each group reads when it opens.
const SETTINGS_GROUPS = {
  sources: () => [loadExtensionCount()],
  downloads: () => [loadPodcastDownloads()],
  files: () => [renderPlayerFolderSettings()],
  sound: () => [loadPlayerSettings()],
  devices: () => [loadLinkSettings(), loadConnectSettings()],
  // The status list only names the installed extensions' checks; Check runs
  // them.
  app: () => [extensionStatusChecking || loadExtensionStatusList(), loadStorageUsage(), loadIntegrationSettings(), loadAutoBackups()],
};
const loadedSettingsGroups = new Set();
let settingsSearchScroll = 0;

function currentSettingsGroup() {
  return document.querySelector('#view-settings .tc.active')?.id.slice(3) || 'sources';
}

// What keeps asking the server only does so while its group is on screen.
function settingsGroupShown(name) {
  return !!$('view-settings')?.classList.contains('active')
    && !!$('tc-' + name)?.classList.contains('active') && !$('settings-search')?.value.trim();
}

function loadSettingsGroup(name) {
  stopLinkPolling();
  loadedSettingsGroups.add(name);
  return Promise.allSettled(SETTINGS_GROUPS[name]());
}

// Typing searches every group at once, collapsed parts too: rows whose text
// does not match are hidden, and a section with nothing left goes too. An
// empty query puts the page back as it was.
function filterSettings(query) {
  const q = (query || '').trim().toLowerCase();
  const body = document.querySelector('#view-settings .s-body');
  if (!body) return;
  const searching = body.classList.contains('searching');
  if (q) stopLinkPolling();
  if (q && !searching) {
    settingsSearchScroll = body.scrollTop;
    // A group never opened still says "Loading…".
    const unread = Object.keys(SETTINGS_GROUPS).filter(name => !loadedSettingsGroups.has(name));
    const page = typeof loadExtensionSettings === 'function' ? [loadExtensionSettings()] : [];
    if (unread.length || page.length) {
      Promise.allSettled([...unread.map(loadSettingsGroup), ...page]).then(() => {
        const field = $('settings-search');
        if (field?.value) filterSettings(field.value);
      });
    }
  }
  body.classList.toggle('searching', !!q);
  // --web keeps the desktop app's sound settings folded: a search opens them.
  body.querySelectorAll('details.np-web-details').forEach((d) => { d.open = !!q; });
  const text = el => [el.textContent, ...[...el.querySelectorAll('[placeholder], [aria-label]')]
    .map(x => x.getAttribute('placeholder') || x.getAttribute('aria-label'))].join(' ').toLowerCase();
  let anyVisible = typeof renderExtensionSearch === 'function' && renderExtensionSearch(q) > 0;
  body.querySelectorAll('.tc').forEach(tc => {
    let pageHits = 0;
    tc.querySelectorAll('.s-section').forEach(section => {
      const titleHit = !!q && (section.querySelector('.s-title')?.textContent || '').toLowerCase().includes(q);
      section.querySelectorAll('.s-row, .source-routing-option').forEach(row => {
        row.classList.toggle('s-filtered', !!q && !titleHit && !text(row).includes(q));
      });
      // Not what a row that does not apply now says (a bitrate, say).
      const shown = section.cloneNode(true);
      shown.querySelectorAll('.s-row[style*="none"]').forEach(row => row.remove());
      const hit = !q || text(shown).includes(q);
      section.classList.toggle('s-filtered', !hit);
      // One hidden for this platform or account is not a match.
      if (hit && !section.closest('.hidden')) pageHits++;
    });
    tc.classList.toggle('search-hit', !!q && pageHits > 0);
    if (pageHits > 0) anyVisible = true;
  });
  $('settings-no-match')?.classList.toggle('hidden', !q || anyVisible);
  if (!q && searching) {
    body.scrollTop = settingsSearchScroll;
    if ($('view-settings')?.classList.contains('active')) loadSettingsGroup(currentSettingsGroup());
  }
}

function switchTab(name, btn) {
  const search = $('settings-search');
  if (search && search.value) { search.value = ''; filterSettings(''); }
  // A caller outside the group list may not have the button: find it, and stop
  // before clearing the active group if there is nothing to switch to.
  btn = btn || document.querySelector(`.stab[data-onclick*="'${name}'"]`);
  const panel = $('tc-' + name);
  if (!btn || !panel) return;
  const changed = !panel.classList.contains('active');
  document.querySelectorAll('.stab').forEach(t => {
    t.classList.toggle('active', t === btn);
    t.setAttribute('aria-selected', String(t === btn));
    t.tabIndex = t === btn ? 0 : -1;
  });
  document.querySelectorAll('.tc').forEach(c => c.classList.toggle('active', c === panel));
  const body = document.querySelector('#view-settings .s-body');
  if (changed && body) body.scrollTop = 0;
  if ($('view-settings')?.classList.contains('active')) loadSettingsGroup(name);
}

document.querySelector('#view-settings .tab-bar')?.addEventListener('keydown', (e) => {
  const tabs = [...e.currentTarget.querySelectorAll('.stab')];
  const at = tabs.indexOf(e.target);
  const to = { ArrowRight: at + 1, ArrowDown: at + 1, ArrowLeft: at - 1, ArrowUp: at - 1,
    Home: 0, End: tabs.length - 1 }[e.key];
  if (at < 0 || to === undefined) return;
  e.preventDefault();
  e.stopPropagation();
  const tab = tabs[(to + tabs.length) % tabs.length];
  tab.focus();
  tab.click();
});

function setSettingsMore(extra, open) {
  extra.classList.toggle('open', open);
  const button = document.querySelector(`.s-more[aria-controls="${extra.id}"]`);
  button.setAttribute('aria-expanded', String(open));
  button.textContent = open ? 'Show less' : 'Show more';
}

function toggleSettingsMore(button) {
  const extra = $(button.getAttribute('aria-controls'));
  setSettingsMore(extra, !extra.classList.contains('open'));
}

// Settings at one control: its group, "Show more" if it is in there, scrolled
// to and focused.
function openSetting(id) {
  const el = $(id);
  if (el?.closest('#view-extensions')) { openOnExtensions(el); return; }
  const panel = el?.closest('.tc');
  if (!panel) return;
  switchTab(panel.id.slice(3));
  if (!$('view-settings').classList.contains('active')) switchView('settings');
  const extra = el.closest('.s-extra');
  if (extra) setSettingsMore(extra, true);
  for (let d = el.closest('details'); d; d = d.parentElement.closest('details')) d.open = true;
  // By hand: scrollIntoView also scrolls the boxes around the page.
  const body = document.querySelector('#view-settings .s-body');
  body.scrollTop += el.getBoundingClientRect().top - body.getBoundingClientRect().top - body.clientHeight / 3;
  el.focus({ preventScroll: true });
}

function openOnExtensions(el) {
  if ($('view-extensions').classList.contains('active')) { showOnExtensions(el); return; }
  // After the page's lists have loaded, or they push the target away again.
  let from = null;
  switchView('extensions', () => {
    const now = document.activeElement;
    if ($('view-extensions').classList.contains('active') && (now === from || now === document.body)) {
      showOnExtensions(el);
    }
  });
  from = document.activeElement;
}

function showOnExtensions(el) {
  for (let d = el.closest('details'); d; d = d.parentElement.closest('details')) d.open = true;
  const body = document.querySelector('#view-extensions .s-body');
  body.scrollTop += el.getBoundingClientRect().top - body.getBoundingClientRect().top - body.clientHeight / 3;
  el.focus({ preventScroll: true });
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
    // Mirror the choice into the settings blob as well: without this the
    // blob kept saying 'auto' while mornye-theme-mode said 'dark' — and it is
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
//: 'amber' (the first swatch) is the default and has no block of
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
  // Applied by the select's own handler, saved by js/settings-save.js.
  select.dispatchEvent(new Event('change', { bubbles: true }));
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

// Home is also where the recommendations are, the way a music app's Home
// is: Explore's feed has its place in #recent-wrap (index.html) and Explore
// has no entry of its own.
let homeFeedLoaded = false;

function mountHomeFeed() {
  // The sidebar no longer folds: the key the old collapse control kept
  // is dropped.
  try { localStorage.removeItem('mornye-sidebar'); } catch (e) {}
  if ($('view-explore')?.classList.contains('active')) switchView('home');
  const onHome = $('view-home')?.classList.contains('active');
  placeQueueDock(onHome);
  if (onHome) { ensureHomeFeed(); renderMusicRecentSongs(); renderPersonalHome(); }
}

// Search, from anywhere: the top bar's field.
function musicSearch() {
  const bar = $('urlInput');
  if (bar && !bar.disabled) { bar.focus(); bar.select(); }
}

// Whether the field holds a link to fetch or words to search for
// (syncInputMode in js/shell.js). A search has its source picker and lists
// the recent searches, and runs as you type; a link has the Fetch button and
// the recent fetches.
function setSearchModeTo(mode) {
  const field = $('searchMode');
  if (!field || field.value === mode) return;
  field.value = mode;
  clearTimeout(_searchDebounceTimer);
  clearTimeout(_searchSaveTimer);
  if (mode !== 'search') dropRunningSearch();
  $('fetchBtn').style.display = mode === 'search' ? 'none' : '';
  syncSearchSourceVisibility();
  if (mode === 'search') { renderRecentSearches(); return; }
  const label = $('recent-wrap')?.querySelector('.recent-label');
  if (label) label.textContent = 'RECENT FETCHES';
  window.pywebview?.api?.get_history().then(renderRecent);
}

// The download dock is a floating pill in the music look, except on Home,
// where it sits under the greeting as the "Downloading …" line. Only the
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
  const head = document.querySelector('#view-home .m-home-head');
  if (!dock || !head) return;
  if (!queueDockHome) queueDockHome = dock.parentElement;
  if (onMusicHome) {
    if (dock.previousElementSibling !== head) head.after(dock);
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
  if (!shelf || !grid || typeof api?.get_download_history !== 'function') return;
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
  if (shelf && first && first.nextElementSibling !== shelf) first.after(shelf);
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

// The feed is fetched once per launch when Home first shows it; the picker
// and the error state's retry reload it on demand, as on Explore.
function ensureHomeFeed() {
  if (homeFeedLoaded) return;
  if (!window.pywebview?.api) return; // the boot handler asks again once the backend is up
  homeFeedLoaded = true;
  loadExploreData({ quiet: true });
}

// ── Escape HTML ───────────────────────────────────────────────────────────────
// How a script scrolls: smoothly, unless the system asks for reduced
// motion (css/feedback.css stops the rest of the motion then).
function scrollBehavior() {
  return window.matchMedia?.('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth';
}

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
