// js/nav-history.js — Back and Forward between the pages you visited.
// Part of the app script: see the note at the top of app.js.
//
// The arrows in the sidebar's brand row (and ⌘[ / ⌘], Alt+← / Alt+→, the
// mouse's own back and forward buttons) walk a history of places, as a
// browser or a desktop music app does. A place is a view and, on the
// Player, the Library page it shows: a tab, an album, an artist or a
// playlist. Every way of going somewhere ends in one of the functions
// wrapped below, so the history is recorded there, after the move, and not
// by each caller.

const NAV_MAX = 50;
const nav = { stack: [], at: -1, restoring: false, pending: false };

function navActiveView() {
  const v = document.querySelector('#content > .view.active');
  return v ? v.id.replace(/^view-/, '') : 'home';
}

// Where the window is now.
function navHere() {
  const view = navActiveView();
  if (view !== 'player') return { view };
  return {
    view,
    tab: lib.tab || 'songs',
    album: lib.album || null,
    artist: lib.artist || null,
    playlist: lib.playlist || null,
  };
}

function navSame(a, b) {
  if (!a || !b) return false;
  return a.view === b.view && a.tab === b.tab && a.album === b.album
    && a.artist === b.artist && a.playlist === b.playlist;
}

// After any move: the place joins the history, and whatever was ahead of it
// (the pages Forward would have gone to) is dropped. A move made of several
// calls (openLibraryPlaylist is a switchView and an openPlayerPlaylist) is
// recorded once, at the end, as the place it lands on.
function navRecord() {
  if (nav.restoring || nav.pending) return;
  nav.pending = true;
  queueMicrotask(() => {
    nav.pending = false;
    if (nav.restoring) return;
    const here = navHere();
    if (navSame(here, nav.stack[nav.at])) { navMarkButtons(); return; }
    nav.stack = nav.stack.slice(0, nav.at + 1);
    nav.stack.push(here);
    if (nav.stack.length > NAV_MAX) nav.stack.splice(0, nav.stack.length - NAV_MAX);
    nav.at = nav.stack.length - 1;
    navMarkButtons();
  });
}

// Puts the window back at `place`. False when the move was refused (a page
// with unsaved edits asks first, and the answer may be to stay).
function navRestore(place) {
  nav.restoring = true;
  try {
    if (navActiveView() !== place.view) switchView(place.view);
    if (navActiveView() !== place.view) return false;
    if (place.view === 'player') {
      if (place.playlist && lib.playlists.some(p => p.id === place.playlist)) {
        openPlayerPlaylist(place.playlist);
      } else if (place.album) {
        // openPlayerAlbum keeps the artist: Back from the album goes there.
        lib.tab = place.tab;
        lib.artist = place.artist;
        openPlayerAlbum(place.album);
      } else if (place.artist) {
        openPlayerArtist(place.artist);
      } else {
        setPlayerTab(place.tab);
      }
      syncLibraryNav();
    }
    return true;
  } finally {
    nav.restoring = false;
  }
}

function navGo(step) {
  const to = nav.at + step;
  if (to < 0 || to >= nav.stack.length) return false;
  // An unsaved Settings page asks before leaving: the history moves only
  // once the window has.
  if (isDirty) {
    askConfirm('You have unsaved changes. Leave this page without saving them?',
      { title: 'Unsaved changes', ok: 'Leave' }).then(leave => {
      if (!leave) return;
      isDirty = false;
      updateSaveButtonVisual();
      navGo(step);
    });
    return true;
  }
  if (!navRestore(nav.stack[to])) return false;
  nav.at = to;
  navMarkButtons();
  return true;
}

function navBack() { return navGo(-1); }
function navForward() { return navGo(1); }

// The sidebar's pair (#nav-back, #nav-forward) and the rail bar's
// (.mo-bar-back, .mo-bar-forward in #titlebar) show the same state.
function navMarkButtons() {
  const atStart = nav.at <= 0, atEnd = nav.at >= nav.stack.length - 1;
  document.querySelectorAll('#nav-back, .mo-bar-back').forEach((b) => { b.disabled = atStart; });
  document.querySelectorAll('#nav-forward, .mo-bar-forward').forEach((b) => { b.disabled = atEnd; });
}

(function initNavHistory() {
  for (const name of ['switchView', 'setPlayerTab', 'openPlayerAlbum', 'openPlayerArtist', 'openPlayerPlaylist', 'playerBack']) {
    const orig = window[name];
    if (typeof orig !== 'function') continue;
    window[name] = function (...args) {
      const out = orig.apply(this, args);
      navRecord();
      return out;
    };
  }
  // The first place is where the window opened.
  nav.stack = [navHere()];
  nav.at = 0;
  navMarkButtons();

  function typing(t) {
    return t instanceof Element
      && t.closest('input, textarea, select, [contenteditable=""], [contenteditable="true"]') !== null;
  }
  function overlayOpen() {
    return document.querySelector('.modal:not(.hidden), .api-modal:not(.hidden), #np-view:not(.hidden)') !== null;
  }
  document.addEventListener('keydown', (e) => {
    // Not from a field (the command palette's included): there the keys
    // are the field's.
    if (e.defaultPrevented || e.shiftKey || overlayOpen() || typing(e.target)) return;
    const mod = (e.metaKey || e.ctrlKey) && !e.altKey;
    let step = 0;
    if (mod && (e.key === '[' || e.code === 'BracketLeft')) step = -1;
    else if (mod && (e.key === ']' || e.code === 'BracketRight')) step = 1;
    // Alt+arrows is the browser's own Back.
    else if (e.altKey && !e.metaKey && !e.ctrlKey) {
      if (e.key === 'ArrowLeft') step = -1;
      else if (e.key === 'ArrowRight') step = 1;
    }
    if (!step) return;
    e.preventDefault();
    navGo(step);
  });
  // A mouse's side buttons (3 is back, 4 is forward). mouseup, not
  // mousedown: the browser would act on the press itself.
  document.addEventListener('mouseup', (e) => {
    if (e.button !== 3 && e.button !== 4) return;
    if (overlayOpen()) return;
    e.preventDefault();
    navGo(e.button === 3 ? -1 : 1);
  });
})();
