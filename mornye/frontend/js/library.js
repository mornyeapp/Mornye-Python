// js/library.js — the Player's folder browser, library grouping, the library and
// player playlists in the sidebar.
// Part of the app script: see the note at the top of app.js.

// ── Player: browse and play a folder ────────────────────────────────────────
const lib = { items: [], view: [], scan: null, lastScan: 0, shown: 0, loading: false, scanning: false, scanSamples: [], lastLink: 0, started: false, raf: 0, thumbBusy: 0,
  tab: 'songs', album: null, artist: null, playlist: null, playlists: [], folder: '', cards: 0,
  cardHtml: [], cardsShown: 0 };
const LIB_PAGE = 150;
const LIB_FOLDERS_KEY = 'mornye-player-folders';
//: The folders the library is made of, scanned together into one library.
const LIB_LIBRARY_KEY = 'mornye-player-library';

function libReadList(key) {
  try { return JSON.parse(localStorage.getItem(key) || '[]').filter(x => typeof x === 'string' && x.trim()); }
  catch (e) { return []; }
}
function libWriteList(key, list) {
  try { localStorage.setItem(key, JSON.stringify(list)); } catch (e) {}
}
function libRecent() { return libReadList(LIB_FOLDERS_KEY); }
function libFolders() { return libReadList(LIB_LIBRARY_KEY); }
function libFolderName(f) {
  if (f === 'phone://catalog') return 'Phone library';
  const m = /^(?:smb|cifs|afp|nfs|https?):\/\/([^/]+)\/?(.*)$/i.exec(f);
  if (m) {
    const last = m[2].split('/').filter(Boolean).pop();
    if (!last) return m[1];
    try { return decodeURIComponent(last); } catch (e) { return last; }
  }
  return f.split(/[\\/]/).filter(Boolean).pop() || f;
}
// A WebDAV folder (http/https) is a network library too, read directly.
function libIsNetwork(f) { return /^(?:smb|cifs|afp|nfs|https?):\/\//i.test(f) || /^\\\\|^\/\//.test(f) || /^\/Volumes\//.test(f); }

function libRemember(folder) {
  const list = [folder, ...libRecent().filter(f => f !== folder)].slice(0, 6);
  libWriteList(LIB_FOLDERS_KEY, list);
  renderRecentFolders();
}
function setPlayerFolders(list) {
  libWriteList(LIB_LIBRARY_KEY, [...new Set(list)]);
  renderPlayerFolders();
}

// The folders in the library, each removable. An empty list says what to do.
function renderPlayerFolders() {
  const box = $('player-folder-list');
  if (!box) return;
  const list = libFolders();
  box.innerHTML = list.length ? list.map(f => {
    const net = libIsNetwork(f);
    const icon = net
      ? '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="2" y="3" width="20" height="8" rx="2"/><rect x="2" y="13" width="20" height="8" rx="2"/><line x1="6" y1="7" x2="6.01" y2="7"/><line x1="6" y1="17" x2="6.01" y2="17"/></svg>'
      : '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M3 7h6l2 2h10v10H3z"/></svg>';
    return `<li class="psrc-item ${net ? 'is-network' : ''}" data-path="${escHtml(f)}">
      <span class="psrc-icon">${icon}</span>
      <span class="psrc-text"><strong>${escHtml(libFolderName(f))}</strong><span>${escHtml(f)}</span></span>
      <button type="button" class="psrc-remove" title="Remove from the library" aria-label="Remove ${escHtml(libFolderName(f))} from the library">✕</button>
    </li>`;
  }).join('') : '<li class="psrc-empty">No folders yet — add one below.</li>';
  const remove = path => { setPlayerFolders(libFolders().filter(f => f !== path)); playerFoldersChanged(); };
  box.querySelectorAll('.psrc-remove').forEach(btn => btn.addEventListener('click', () => remove(btn.closest('.psrc-item').dataset.path)));
  // A right click on a folder: show it in the file manager, or remove it.
  box.querySelectorAll('.psrc-item').forEach(row => row.addEventListener('contextmenu', e => {
    e.preventDefault();
    const reveal = revealFolderItem(row.dataset.path);
    openActionMenu(row, [...(reveal ? [reveal, '-'] : []),
      { label: 'Remove from the Library', danger: true, action: () => remove(row.dataset.path) }], '', { x: e.clientX, y: e.clientY });
  }));
}

function renderRecentFolders() {
  const box = $('player-recent');
  const inLibrary = new Set(libFolders());
  const list = libRecent().filter(f => !inLibrary.has(f));
  box.classList.toggle('hidden', list.length === 0);
  box.innerHTML = list.length ? '<span class="share-chips-label">Recent:</span>' + list.map(f =>
    `<button type="button" class="share-chip" data-path="${escHtml(f)}" title="Add ${escHtml(f)}">${escHtml(libFolderName(f))}</button>`).join('') : '';
  box.querySelectorAll('.share-chip').forEach(b => b.addEventListener('click', () => {
    if (addPlayerFolder(b.dataset.path)) playerFoldersChanged();
  }));
}

// Network shares, one click to add to the library: the ones this computer
// has mounted, then the saved network destinations (SMB, WebDAV), which the
// Player mounts or reads directly, without Finder or a mount.
async function renderPlayerNetworkShares() {
  const box = $('player-network');
  if (!box || !window.pywebview?.api?.get_network_shares) return;
  try {
    const res = await window.pywebview.api.get_network_shares();
    const shares = res?.shares || [];
    const direct = res?.direct || [];
    const icon = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="2" y="3" width="20" height="8" rx="2"/><rect x="2" y="13" width="20" height="8" rx="2"/><line x1="6" y1="7" x2="6.01" y2="7"/><line x1="6" y1="17" x2="6.01" y2="17"/></svg>';
    const chips = [
      ...shares.map(s =>
        `<button type="button" class="share-chip" title="${escHtml(s.path)}" data-path="${escHtml(s.path)}">`
        + icon + `${escHtml(s.label)}</button>`),
      ...direct.map(d =>
        `<button type="button" class="share-chip" title="${escHtml(d.url)} — saved destination, opened without Finder" data-path="${escHtml(d.url)}">`
        + icon + `${escHtml(d.label)}</button>`),
    ];
    box.classList.toggle('hidden', chips.length === 0);
    box.innerHTML = chips.length
      ? '<span class="share-chips-label">Network:</span>' + chips.join('')
      : '';
    box.querySelectorAll('.share-chip').forEach(btn => btn.addEventListener('click', () => {
      if (addPlayerFolder(btn.dataset.path)) playerFoldersChanged();
    }));
  } catch (e) { /* a share can still be typed */ }
}

// True when the folder joined the library (false if empty or already in it).
function addPlayerFolder(path) {
  path = String(path || '').trim();
  if (!path || libFolders().includes(path)) return false;
  setPlayerFolders([...libFolders(), path]);
  renderRecentFolders();
  return true;
}
function addPlayerFolderFromInput() {
  const input = $('player-path-input');
  const path = input.value.trim();
  if (!path) { toastMgr.error('Type a folder path or pick one first.'); return; }
  input.value = '';
  if (addPlayerFolder(path)) playerFoldersChanged();
  else toastMgr.info('That folder is already in the library.');
}

function addPlayerPhoneLibrary() {
  if (addPlayerFolder('phone://catalog')) playerFoldersChanged();
}

// The folders are edited in Settings ▸ Files and saved at once. A library already open scans again, once the edits settle;
// one not opened yet scans when the Library is first shown.
let playerFoldersTimer = 0;
function playerFoldersChanged() {
  clearTimeout(playerFoldersTimer);
  if (!lib.started) return;
  playerFoldersTimer = setTimeout(() => {
    if (libFolders().length) { scanPlayerLibrary(); return; }
    clearPlayerLibrary();
  }, 600);
}

// No folders left: the Library goes back to its empty state.
function clearPlayerLibrary() {
  lib.items = []; lib.view = []; lib.shown = 0; lib.album = null; lib.artist = null;
  lib.scan = null; lib.loading = false;
  lib.filePlaylists = [];  // none outside the library's folders
  renderSidebarPlaylists();
  $('player-list').innerHTML = '';
  $('player-grid').innerHTML = '';
  $('player-toolbar').classList.add('hidden');
  setPlayerStatus('');
  syncPlayerLibbar();
  renderPlayerEmptyState();
}

// The Library's Folders button and its empty state open the folder list.
function openMusicFolderSettings() {
  openSetting('player-path-input');
}

// Called when Settings › Files opens: the list as it is now, and a share mounted
// since the page opened.
function renderPlayerFolderSettings() {
  renderPlayerFolders();
  renderRecentFolders();
  renderPlayerNetworkShares();
}

async function initPlayerView() {
  if (lib.started) { markPlayingRow(); return; }
  lib.started = true;
  await refreshPlayerPlaylists();
  refreshPlayerFavorites();
  startPlaylistSync();
  // A library saved before several folders were possible is its last folder.
  if (!libFolders().length) {
    let folder = libRecent()[0];
    if (!folder) {
      try { folder = (await window.pywebview?.api?.get_library_default_folder?.())?.path; } catch (e) {}
    }
    if (folder) libWriteList(LIB_LIBRARY_KEY, [folder]);
  }
  renderPlayerFolders();
  renderRecentFolders();
  renderPlayerNetworkShares();
  if (libFolders().length) scanPlayerLibrary();
}

function openPlayerFolderBrowser() { openFolderBrowser('player'); }

// Scans every folder of the library into one list. A path left in the field
// (typed, or chosen with the picker) joins the library first.
async function scanPlayerLibrary() {
  const typed = $('player-path-input').value.trim();
  if (typed) { addPlayerFolder(typed); $('player-path-input').value = ''; }
  const folders = libFolders();
  if (!folders.length) { toastMgr.error('Add a music folder first.'); openMusicFolderSettings(); return; }
  lib.items = []; lib.view = []; lib.shown = 0; lib.scan = null; lib.loading = true;
  lib.album = null; lib.artist = null;
  // Grey rows until the first ones arrive; the status line still says so.
  $('player-list').innerHTML = skeletonHTML(8);
  $('player-grid').innerHTML = '';
  $('player-toolbar').classList.add('hidden');
  setPlayerStatus('Scanning…');
  renderPlayerEmptyState();
  // The library bar carries the scan's progress, from the first scan on.
  $('plb-name').textContent = libFoldersLabel(folders);
  $('plb-name').title = folders.join('\n');
  $('plb-stats').textContent = '';
  setPlayerScanBusy(true);
  const res = await apiSafe(window.pywebview?.api?.scan_music_library?.(folders));
  if (!res || res.status !== 'started') {
    lib.loading = false;
    setPlayerScanBusy(false);
    setPlayerStatus(res?.error || 'Could not open that folder.');
    renderPlayerEmptyState();
    return;
  }
  lib.lastScan = Math.max(lib.lastScan, res.scan);
  if (lib.scan === null) lib.scan = res.scan;
  // Folders that could not be read were skipped; the rest is scanning.
  lib.skippedFolders = (res.skipped || []).map(s => s.folder);
  if (res.skipped?.length) {
    toastMgr.warning(res.skipped.map(s => s.error).join('\n'), {
      title: res.skipped.length === 1 ? 'Skipped a music folder' : `Skipped ${res.skipped.length} music folders`,
    });
  }
}

function setPlayerScanBusy(busy) {
  const rescan = $('plb-rescan');
  if (rescan) { rescan.disabled = busy; rescan.textContent = busy ? 'Scanning…' : 'Rescan'; }
  if (busy && !lib.scanning) lib.lastLink = Date.now();  // the first link waits for some rows
  lib.scanning = !!busy;
  setPlayerScanProgress(busy ? { phase: 'listing', done: 0, total: 0 } : null);
}

// What the scan bar shows for an app_library_scan_progress payload: a
// percentage once the total is known, null (a sliding bar) while the
// folders are still being listed — on a network share that can take long.
// `eta` (seconds left, from libScanRemaining) is added when known.
function libScanProgress(p, eta) {
  const done = Math.max(0, Number(p?.done) || 0);
  const total = Math.max(0, Number(p?.total) || 0);
  if (p?.phase !== 'reading' || !total) {
    return { pct: null, text: done ? `Looking for music… ${done.toLocaleString()} files found` : 'Looking for music…' };
  }
  const shown = Math.min(done, total);
  const left = shown < total ? libScanEtaText(eta) : '';
  return {
    pct: Math.round((shown / total) * 100),
    text: `${shown.toLocaleString()} / ${total.toLocaleString()} files scanned${left ? ` · ${left}` : ''}`,
  };
}

// Seconds left in the reading phase, from the pace of the last ~30 s
// (samples are {t: ms, done}); null until the pace is known. Files already
// stored are skipped in a blink while new ones are read over the network,
// so a recent window follows the real pace better than the average since
// the start.
function libScanRemaining(samples, done, total) {
  if (!samples?.length || !(total > done)) return null;
  const last = samples[samples.length - 1];
  const from = samples.find(s => last.t - s.t <= 30000) || samples[0];
  const secs = (last.t - from.t) / 1000;
  const files = last.done - from.done;
  if (secs < 3 || files <= 0) return null;
  return (total - done) / (files / secs);
}

function libScanEtaText(seconds) {
  const s = Math.round(Number(seconds) || 0);
  if (!(s > 0)) return '';
  if (s < 60) return 'less than a minute left';
  const m = Math.round(s / 60);
  if (m < 60) return `~${m} min left`;
  return `~${Math.floor(m / 60)} h ${String(m % 60).padStart(2, '0')} min left`;
}

// The bar under the library summary; null hides it.
function setPlayerScanProgress(p) {
  if (!$('plb-scan')) return;
  paintScanBar('plb-scan', p, lib);
  syncPlayerLibbar();
}

// Paints a scan bar (#<id>, #<id>-track, #<id>-text, styled in
// feedback.css) for a scan progress payload; null hides it. `state` keeps
// the pace samples the time left is worked out from.
function paintScanBar(id, p, state) {
  const box = $(id);
  if (!box) return;
  box.classList.toggle('hidden', !p);
  if (!p) { state.scanSamples = []; return; }
  let eta = null;
  if (p.phase === 'reading' && p.total) {
    const samples = (state.scanSamples ||= []);
    samples.push({ t: Date.now(), done: Number(p.done) || 0 });
    while (samples.length > 2 && samples[samples.length - 1].t - samples[1].t > 30000) samples.shift();
    eta = libScanRemaining(samples, Number(p.done) || 0, Number(p.total));
  } else {
    state.scanSamples = [];
  }
  const { pct, text } = libScanProgress(p, eta);
  const track = $(`${id}-track`);
  box.classList.toggle('indeterminate', pct === null);
  box.style.setProperty('--scan-pct', `${pct || 0}%`);
  if (pct === null) track.removeAttribute('aria-valuenow');
  else track.setAttribute('aria-valuenow', String(pct));
  $(`${id}-text`).textContent = text;
}

// One folder by its name; several as "Music, NAS +1".
function libFoldersLabel(folders) {
  const names = folders.map(libFolderName);
  return !names.length ? 'Library'
    : names.length <= 2 ? names.join(', ')
    : `${names.slice(0, 2).join(', ')} +${names.length - 2}`;
}

// The library bar shows once there is a library, and during any scan (its
// progress bar lives there), even the first one.
function syncPlayerLibbar() {
  $('player-libbar')?.classList.toggle('hidden', !lib.scanning && (lib.items.length === 0 || lib.loading));
}

function setPlayerStatus(text) {
  const el = $('player-status');
  if (el) el.textContent = text || '';
}

// An artist tag as the player shows it. Files tagged with an artist
// separator read "Doja Cat;SZA" (";" for Navidrome, "/" from ID3v2.3, NUL
// between multi-value frames); the player shows "Doja Cat, SZA". The tag on
// disk is left alone. A slash splits only a credit that has spaces in it,
// so "AC/DC" stays one name. Album keys and Home pins are made from this
// text, so it splits less than artistNames.
function displayArtists(value) {
  return String(value || '')
    .split(/\s*[;\u0000]\s*/)
    .flatMap(part => (/\s/.test(part) ? part.split(/\s*\/\s*/) : [part]))
    .map(part => part.trim())
    .filter(Boolean)
    .join(', ');
}

// The artists a tag's text credits, one by one: ";", NUL, "," and "feat."
// separate, "/" only with a space on both sides, "&" never. Names with a
// comma of their own are kept whole. core/subsonic.py artist_names does the
// same; both are tested against tests/fixtures/artist_names.json.
function artistNames(value) {
  // No lookbehind: Safari before 16.4 would not load the script at all.
  const whole = /(^|[\s,;/\u0000])(dave dee, dozy, beaky, mick & tich|crosby, stills, nash & young|crosby, stills & nash|emerson, lake & palmer|blood, sweat & tears|peter, paul and mary|peter, paul & mary|earth, wind & fire|tyler, the creator|now, now)(?![^\s,;/\u0000])/gi;
  const seen = new Map();
  String(value || '')
    .replace(whole, (match, before, name) => before + name.replace(/,/g, '\u0001'))
    .replace(/(\d),(?=\d)/g, '$1\u0001') // "10,000 Maniacs"
    .split(/\s*[;,\u0000]\s*|\s+\/\s+|\s+(?:featuring|feat\.?|ft\.?)\s+/i)
    .map(part => part.replace(/\u0001/g, ',').trim())
    .forEach(name => { if (name && !seen.has(name.toLowerCase())) seen.set(name.toLowerCase(), name); });
  return [...seen.values()];
}

function libAccept(p) {
  if (lib.scan === null) { if (p.scan <= lib.lastScan) return false; lib.scan = p.scan; }
  return p.scan === lib.scan;
}

// A row from the server as the library keeps it.
function libItem(t) {
  return {
    ...t,
    // The names one by one, for the now-playing links: once joined with
    // commas they cannot be told apart from "Tyler, The Creator".
    artist_names: t.artists?.length ? t.artists : artistNames(t.artist),
    album_artist_names: t.album_artists?.length ? t.album_artists : artistNames(t.album_artist),
    artist: displayArtists(t.artist),
    album_artist: displayArtists(t.album_artist),
  };
}

// While a long scan reads files (a network share can take an hour), the
// songs of the playlists are linked to what has been read so far, every
// LIB_LINK_EVERY ms, not only once the scan is over.
const LIB_LINK_EVERY = 20000;
function libLinkDue(last, now) {
  return !(now - (last || 0) < LIB_LINK_EVERY);
}
function linkPlaylistsDuringScan() {
  const now = Date.now();
  if (!lib.scanning || !libLinkDue(lib.lastLink, now)) return;
  lib.lastLink = now;
  linkPlaylistTracksToLibrary();
}

window.app_library_scan_chunk = function(p) {
  if (!libAccept(p)) return;
  lib.items.push(...p.items.map(libItem));
  setPlayerStatus(`Scanning… ${p.done} / ${p.total}`);
  if (!lib.raf) lib.raf = requestAnimationFrame(() => { lib.raf = 0; filterPlayerLibrary(true); });
  linkPlaylistsDuringScan();
};

// Stops the scan in progress (a slow network share can take very long):
// what was read so far stays in the library, and Rescan picks up from there.
async function cancelPlayerScan() {
  const stop = $('plb-scan-stop');
  if (stop) stop.disabled = true;
  const res = await apiSafe(window.pywebview?.api?.cancel_music_library_scan?.());
  if (stop) stop.disabled = false;
  if (!res || res.status !== 'ok') toastMgr.error('Could not stop the scan.');
}

window.app_library_scan_cancelled = function(p) {
  if (lib.scan === null || p?.scan !== lib.scan) return;
  lib.loading = false;
  lib.partial = true;  // files not read yet are not missing ones
  setPlayerScanBusy(false);
  setPlayerStatus(lib.items.length ? '' : 'Scan stopped.');
  if (lib.items.length) {
    lib.folder = libFolders()[0] || '';
    lib.folders = libFolders();
  }
  filterPlayerLibrary(true);
  renderPlayerEmptyState();
  linkPlaylistTracksToLibrary();  // what was read before the stop counts too
};

window.app_library_scan_progress = function(p) {
  if (!libAccept(p) || !lib.scanning) return;
  setPlayerScanProgress(p);
};

window.app_library_scan_finished = function(p) {
  if (!libAccept(p)) return;
  lib.loading = false;
  lib.partial = false;
  // A stored library is usable at once; the check for changes on disk
  // goes on behind it until app_library_scan_synced.
  setPlayerScanBusy(!!p.stored);
  setPlayerStatus('');
  if (lib.items.length) {
    libFolders().forEach(libRemember);
    lib.folder = p.folder || libFolders()[0] || '';
    lib.folders = libFolders();
  }
  filterPlayerLibrary(true);
  linkPlaylistTracksToLibrary();
  refreshFilePlaylists();
};

// After a library stored from an earlier visit is shown, the server walks
// the folders and sends only what changed: rows of new or edited files
// (replacing their old row) and the paths of files that are gone.
window.app_library_scan_delta = function(p) {
  if (!libAccept(p)) return;
  const removed = new Set(p.removed || []);
  const fresh = new Map((p.items || []).map(t => [t.path, libItem(t)]));
  if (!removed.size && !fresh.size) return;
  lib.items = lib.items.filter(t => !removed.has(t.path) && !fresh.has(t.path));
  lib.items.push(...fresh.values());
  if (!lib.raf) lib.raf = requestAnimationFrame(() => { lib.raf = 0; filterPlayerLibrary(true); });
  linkPlaylistsDuringScan();
};

window.app_library_scan_synced = function(p) {
  if (!libAccept(p)) return;
  setPlayerScanBusy(false);
  setPlayerStatus('');
  filterPlayerLibrary(true);  // counts that wait for the scan to end
  linkPlaylistTracksToLibrary();
  refreshFilePlaylists();
};

// "Edit Tags…" on a library song: the Fix Local Files editor, and the song
// redrawn from the row the save sends back, without a rescan.
function openLibraryTagEditor(path) { return openTagEditorFor(path, -1, libTagsSaved); }

function libTagsSaved(path, res, { coverChanged } = {}) {
  if (coverChanged) {
    for (const key of [...libThumbCache.keys()]) if (key.startsWith(`${path}\u0000`)) libThumbCache.delete(key);
  }
  const row = res?.row;
  const i = lib.items.findIndex(t => t.path === path);
  if (!row || i < 0) return;
  lib.items[i] = { ...lib.items[i], ...libItem(row) };
  filterPlayerLibrary(true);
  linkPlaylistTracksToLibrary();
}

window.app_library_phone_removed = function(p) {
  if (!p?.path) return;
  lib.items = lib.items.filter(t => t.path !== p.path);
  if (!lib.raf) lib.raf = requestAnimationFrame(() => { lib.raf = 0; filterPlayerLibrary(true); });
  linkPlaylistTracksToLibrary();
};

async function deletePhoneLibrarySong(track) {
  const res = await apiSafe(window.pywebview?.api?.delete_phone_song?.(track.path));
  if (!res || res.status !== 'ok') {
    toastMgr.error(res?.error || 'The phone did not confirm deletion.');
    return;
  }
  toastMgr.success('Song deleted from the phone.');
}

window.app_library_scan_error = function(p) {
  if (p && p.scan != null && !libAccept(p)) return;
  lib.loading = false;
  setPlayerScanBusy(false);
  setPlayerStatus('Scan failed: ' + (p?.error || 'unknown error'));
  renderPlayerEmptyState();
};

function libSortKey(key) {
  const text = v => (v || '').toString().toLowerCase();
  switch (key) {
    case 'title': return (a, b) => text(a.title).localeCompare(text(b.title));
    // Each album whole and in track order: grouped by its album artist, so
    // a guest on one song does not pull it out of its album.
    case 'artist': return (a, b) => text(libArtistOf(a)).localeCompare(text(libArtistOf(b))) || text(a.album).localeCompare(text(b.album)) || libTrackOrder(a, b);
    case 'album': return (a, b) => text(a.album).localeCompare(text(b.album)) || text(libArtistOf(a)).localeCompare(text(libArtistOf(b))) || libTrackOrder(a, b);
    // Newest release first, then album: each album kept together.
    case 'release': return (a, b) => String(b.year || '').localeCompare(String(a.year || '')) || text(a.album).localeCompare(text(b.album)) || text(libArtistOf(a)).localeCompare(text(libArtistOf(b))) || libTrackOrder(a, b);
    case 'duration': return (a, b) => b.duration_s - a.duration_s;
    // Newest file first.
    case 'added': return (a, b) => (b.added || 0) - (a.added || 0) || libTrackOrder(a, b);
    // Best first: lossless over lossy, then bit depth, sample rate and bitrate.
    case 'quality': return (a, b) => (!!b.lossless - !!a.lossless) || (b.bit_depth || 0) - (a.bit_depth || 0)
      || (b.sample_rate || 0) - (a.sample_rate || 0) || (b.bitrate || 0) - (a.bitrate || 0);
    default: return null;
  }
}

// ── Songs as a table ────────────────────────────────────────────────────────
// The header sorts (a second click reverses), and its ⋯ or right click picks
// the columns. Title is always shown; the choice and the sort are kept.
// The Songs table's optional columns, in their order on screen: the one
// place they are declared. The grid (--song-grid), the columns shown
// (data-song-cols) and the header row (libSongHeadHtml) all come from it;
// css/components/tracklist.css only reads them.
const LIB_SONG_COLS = [
  { id: 'artist', label: 'Artist', width: 'minmax(0, 1.3fr)', sort: 'artist' },
  { id: 'album', label: 'Album', width: 'minmax(0, 1.3fr)', sort: 'album' },
  { id: 'year', label: 'Year', width: '48px', sort: 'release' },
  { id: 'added', label: 'Date Added', width: '96px', sort: 'added' },
  { id: 'fmt', label: 'Quality', width: '118px', sort: 'quality' },
  { id: 'dur', label: 'Time', width: '50px', sort: 'duration' },
];
const LIB_COLS_SVG = '<svg viewBox="0 0 24 24" width="15" height="15" fill="currentColor" aria-hidden="true"><circle cx="5" cy="12" r="1.8"/><circle cx="12" cy="12" r="1.8"/><circle cx="19" cy="12" r="1.8"/></svg>';
// The header row: the cover's place, Title, a button per column (click to
// sort, again to reverse), and the ⋯ that picks the columns.
function libSongHeadHtml() {
  return '<span class="c-num" aria-hidden="true">#</span><span class="c-art" aria-hidden="true"></span>'
    + '<button type="button" class="c-sort c-title" data-song-sort="title">Title</button>'
    + LIB_SONG_COLS.map(c => `<button type="button" class="c-sort c-${c.id}" data-song-sort="${c.sort}">${escHtml(c.label)}</button>`).join('')
    + '<span class="c-gap" aria-hidden="true"></span>'
    + `<button type="button" class="c-cols" id="player-colpick" aria-haspopup="menu" aria-label="Columns" title="Columns">${LIB_COLS_SVG}</button>`;
}
const LIB_SONG_COLS_DEFAULT = ['artist', 'album', 'fmt', 'dur'];
const LIB_SONG_TABLE_KEY = 'mornye.songTable';
const libSongTable = (() => {
  let saved = {};
  try { saved = JSON.parse(localStorage.getItem(LIB_SONG_TABLE_KEY) || '{}') || {}; } catch (e) {}
  const known = new Set(LIB_SONG_COLS.map(c => c.id));
  const cols = Array.isArray(saved.cols) ? saved.cols.filter(c => known.has(c)) : LIB_SONG_COLS_DEFAULT.slice();
  return { cols, dir: saved.dir === -1 ? -1 : 1, sort: typeof saved.sort === 'string' ? saved.sort : '' };
})();
function libSaveSongTable() {
  try { localStorage.setItem(LIB_SONG_TABLE_KEY, JSON.stringify(libSongTable)); } catch (e) {}
}
function libSongComparator() {
  const key = $('player-sort').value;
  const cmp = libSortKey(key);
  if (!cmp) return null;
  return libSongTable.dir === -1 ? (a, b) => cmp(b, a) : cmp;
}
function applySongColumns() {
  const view = $('view-player');
  if (!view) return;
  const shown = new Set(libSongTable.cols);
  view.dataset.songCols = LIB_SONG_COLS.filter(c => shown.has(c.id)).map(c => c.id).join(' ');
  const widths = LIB_SONG_COLS.filter(c => shown.has(c.id)).map(c => c.width).join(' ');
  view.style.setProperty('--song-grid', `var(--cover-size-row) minmax(0, 2fr) ${widths} 28px 28px`);
  const key = $('player-sort').value;
  $('player-colhead')?.querySelectorAll('[data-song-sort]').forEach(b => {
    const on = b.dataset.songSort === key;
    // Release, Date Added, Quality and Time start newest, best or longest first.
    const down = on && (libSongTable.dir === -1) !== ['release', 'added', 'quality', 'duration'].includes(key);
    b.classList.toggle('is-sorted', on);
    b.classList.toggle('is-reversed', down);
    if (on) b.setAttribute('aria-sort', down ? 'descending' : 'ascending');
    else b.removeAttribute('aria-sort');
  });
}
function sortSongsBy(key) {
  const select = $('player-sort');
  if (select.value === key) libSongTable.dir = -libSongTable.dir;
  else { select.value = key; libSongTable.dir = 1; }
  libSongTable.sort = key;
  libSaveSongTable();
  applySongColumns();
  filterPlayerLibrary();
}
function openSongColumnsMenu(anchor, at = null) {
  const items = LIB_SONG_COLS.map(c => ({
    label: `${libSongTable.cols.includes(c.id) ? '✓ ' : '\u2003'}${c.label}`,
    action: () => {
      const i = libSongTable.cols.indexOf(c.id);
      if (i >= 0) libSongTable.cols.splice(i, 1); else libSongTable.cols.push(c.id);
      libSaveSongTable();
      applySongColumns();
    },
  }));
  items.push('-', { label: 'Default Columns', action: () => { libSongTable.cols = LIB_SONG_COLS_DEFAULT.slice(); libSaveSongTable(); applySongColumns(); } });
  openActionMenu(anchor, items, 'Columns', at);
}
(function initSongTable() {
  const head = $('player-colhead');
  if (!head) return;
  head.innerHTML = libSongHeadHtml();
  // The sort picked from the header last time (an option the menu has).
  const select = $('player-sort');
  if (libSongTable.sort && [...select.options].some(o => o.value === libSongTable.sort)) select.value = libSongTable.sort;
  else if (libSongTable.sort && !select.querySelector(`option[value="${libSongTable.sort}"]`)) {
    // Date Added and Quality sort from the header only.
    const extra = { added: 'Date Added', quality: 'Quality' }[libSongTable.sort];
    if (extra) { select.add(new Option(extra, libSongTable.sort)); select.value = libSongTable.sort; }
  }
  select.addEventListener('change', () => {
    libSongTable.sort = select.value;
    libSongTable.dir = 1;
    libSaveSongTable();
    applySongColumns();
  }, true);
  head.addEventListener('click', e => {
    const pick = e.target.closest('#player-colpick');
    if (pick) { openSongColumnsMenu(pick); return; }
    const b = e.target.closest('[data-song-sort]');
    if (!b) return;
    const key = b.dataset.songSort;
    if (!select.querySelector(`option[value="${key}"]`)) {
      select.add(new Option({ added: 'Date Added', quality: 'Quality' }[key] || key, key));
    }
    sortSongsBy(key);
  });
  head.addEventListener('contextmenu', e => {
    e.preventDefault();
    openSongColumnsMenu(head, { x: e.clientX, y: e.clientY });
  });
  applySongColumns();
})();

// ── Library grouping: albums and artists ────────────────────────────────────
// An album is (album artist, album title): two "Greatest Hits" by different
// artists stay apart, and a compilation tagged with one ALBUMARTIST stays one
// album however many track artists it credits.
const libTrackOrder = (a, b) => (a.disc || 0) - (b.disc || 0) || (a.track || 0) - (b.track || 0)
  || String(a.title || '').localeCompare(String(b.title || ''));
function libArtistOf(t) { return (t.album_artist || t.artist || '').trim() || 'Unknown artist'; }
// The key travels through a data- attribute, so its separator must survive
// HTML parsing (a NUL comes back as U+FFFD and the album is never found).
function libAlbumKey(t) { return `${libArtistOf(t).toLowerCase()} /// ${(t.album || '').trim().toLowerCase()}`; }

function libAlbums(items) {
  const map = new Map();
  for (const t of items) {
    const key = libAlbumKey(t);
    let a = map.get(key);
    if (!a) {
      a = { key, title: (t.album || '').trim() || 'Unknown album', artist: libArtistOf(t), year: '', tracks: [], duration: 0, formats: new Set() };
      map.set(key, a);
    }
    a.tracks.push(t);
    a.duration += t.duration_s || 0;
    if ((t.added || 0) > (a.added || 0)) a.added = t.added;
    if (!a.year && t.year) a.year = t.year;
    if (t.format) a.formats.add(t.format);
  }
  const albums = [...map.values()];
  albums.forEach(a => a.tracks.sort(libTrackOrder));
  return albums.sort((x, y) => x.artist.localeCompare(y.artist, undefined, { sensitivity: 'base' })
    || (x.year || '').localeCompare(y.year || '') || x.title.localeCompare(y.title, undefined, { sensitivity: 'base' }));
}

// Every artist a track credits, one by one, as Jellyfin lists them: the
// album artists first, then the track's own artists ("Doja Cat", "SZA").
// A shared credit ("50 Cent;Olivia") gives each of them a page, and the
// album shows on both; the album itself stays one album.
// One artist however their name is spelled across the Library's tags:
// case, accents, "&" or "and", a leading "The", punctuation and spacing
// (Mornye mobile 5.5.0, library_artist_name.dart).
function libArtistKey(name) {
  const folded = String(name || '').normalize('NFKD').replace(/[\u0300-\u036f]/g, '').toLowerCase()
    .replace(/&|\+/g, ' and ').replace(/[^\p{L}\p{N}]+/gu, ' ').trim().replace(/^the /, '');
  return folded || String(name || '').trim().toLowerCase();
}
function libCredited(t) {
  const seen = new Set();
  const out = [];
  for (const name of [...(t.album_artist_names || []), ...(t.artist_names || [])]) {
    const key = libArtistKey(name);
    if (!seen.has(key)) { seen.add(key); out.push(name); }
  }
  if (!out.length) out.push(libArtistOf(t));
  return out;
}
function libCredits(t, key) { return libCredited(t).some(n => libArtistKey(n) === key); }
// The album's own artists, lower-cased (not the guests on it).
function libAlbumOwners(album) {
  const t = album.tracks[0] || {};
  const names = t.album_artist_names && t.album_artist_names.length ? t.album_artist_names : [libArtistOf(t)];
  return names.map(libArtistKey);
}
// Whether `key` is one of the album's own artists, rather than a guest on it.
function libAlbumIsBy(album, key) {
  return libAlbumOwners(album).includes(key);
}

// The whole library grouped into albums and artists, kept until the list of
// tracks changes. Every tab switch used to group 40,000 tracks again (twice)
// before showing anything. lib.items only grows by push or is replaced,
// never edited in place, so the same array at the same length is the same
// library.
const libCache = { items: null, length: -1, albums: [], artists: [], covers: null };
function libAll() {
  if (libCache.items !== lib.items || libCache.length !== lib.items.length) {
    libCache.items = lib.items;
    libCache.length = lib.items.length;
    libCache.albums = libAlbums(lib.items);
    libCache.artists = libArtists(lib.items);
    libCache.covers = null;
  }
  return libCache;
}
// The albums of `items`: the cached ones for the whole library.
function libAlbumsFor(items) { return items === lib.items ? libAll().albums : libAlbums(items); }
function libArtistSearch(artists, query) {
  const key = libArtistKey(query);
  if (!key) return artists;
  const exact = artists.filter(a => libArtistKey(a.name) === key);
  if (exact.length) return exact;
  const partial = artists.filter(a => libArtistKey(a.name).includes(key));
  if (partial.length) return partial;
  const terms = key.split(/\s+/).filter(Boolean);
  if (!terms.some(term => term.length >= 4)) return [];
  return artists.filter(a => {
    const words = libArtistKey(a.name).split(/\s+/);
    return terms.every(term => {
      if (words.includes(term)) return true;
      if (term.length < 4) return false;
      const max = term.length >= 8 ? 2 : 1;
      return words.some(word => libTypoDistance(word, term, max) <= max);
    });
  });
}
// Each artist's first own album, in album order: the cover of their card.
// One pass, where each card used to search every album.
function libArtistCover(key) {
  const c = libAll();
  if (!c.covers) {
    c.covers = new Map();
    for (const al of c.albums) {
      for (const k of libAlbumOwners(al)) if (!c.covers.has(k)) c.covers.set(k, al);
    }
  }
  return c.covers.get(key);
}
function libAlbumsOf(allAlbums, key) {
  const own = [], guest = [];
  for (const a of allAlbums) {
    if (libAlbumIsBy(a, key)) own.push(a);
    else if (a.tracks.some(t => libCredits(t, key))) guest.push(a);
  }
  return { own, guest };
}

function libArtists(items) {
  const map = new Map();
  for (const t of items) {
    for (const name of libCredited(t)) {
      const key = libArtistKey(name);
      let a = map.get(key);
      if (!a) { a = { key, name, albums: new Set(), tracks: [], duration: 0 }; map.set(key, a); }
      a.tracks.push(t);
      a.albums.add(libAlbumKey(t));
      a.duration += t.duration_s || 0;
    }
  }
  return [...map.values()].sort((x, y) => x.name.localeCompare(y.name, undefined, { sensitivity: 'base' }));
}

function libDuration(seconds) {
  const s = Math.round(seconds || 0);
  const h = Math.floor(s / 3600), m = Math.round((s % 3600) / 60);
  if (!s) return '';
  if (h) return `${h} h ${m} min`;
  return m ? `${m} min` : `${s} s`;
}
const plural = (n, word) => `${n.toLocaleString()} ${word}${n === 1 ? '' : 's'}`;

function setPlayerTab(tab) {
  if (lib.playlist) $('player-search').value = '';
  lib.tab = tab;
  lib.album = null;
  lib.artist = null;
  lib.playlist = null;
  document.querySelectorAll('.player-tabs .seg-tab').forEach(b => {
    const on = b.dataset.tab === tab;
    b.classList.toggle('active', on);
    b.setAttribute('aria-selected', on ? 'true' : 'false');
  });
  filterPlayerLibrary();
  playerScrollTop();
}

// ── Library in the sidebar ───────────────────────────────────────────────────
// The pages of the library (Recently Added, Artists, Albums, Songs, …) are
// the tabs above the Player (.player-tabs); each playlist also has a row of
// its own in the sidebar.
const LIB_TITLES = { recent: 'Recently Added', artists: 'Artists', albums: 'Albums', songs: 'Songs', favorites: 'Favorite Songs', playlists: 'Playlists' };
const LIB_RECENT_MAX = 100;  // albums on Recently Added

// Switches to the Player first; a page with unsaved changes may keep it.
function enterLibrary() {
  switchView('player');
  return !!$('view-player')?.classList.contains('active');
}
function openLibrary(tab) {
  if (enterLibrary()) setPlayerTab(tab);
}
function openLibraryPlaylist(id) {
  if (enterLibrary()) openPlayerPlaylist(id);
}
function newLibraryPlaylist() {
  if (!enterLibrary()) return;
  setPlayerTab('playlists');
  openPlayerPlaylistEditor();
}

// Highlights the row of the page the Player shows, and names the page.
function syncLibraryNav() {
  const on = !!$('view-player')?.classList.contains('active');
  const tab = lib.tab || 'songs';
  const inPlaylist = tab === 'playlists' && !!lib.playlist;
  document.querySelectorAll('#sb-playlist-list .nav-btn').forEach(b => {
    const current = on && inPlaylist && b.dataset.id === lib.playlist;
    b.classList.toggle('active', current);
    if (current) b.setAttribute('aria-current', 'page'); else b.removeAttribute('aria-current');
  });
  const title = $('player-title');
  if (title) title.textContent = LIB_TITLES[tab] || 'Player';
  // On a phone the row of tabs is wider than the screen.
  // Not scrollIntoView: that moved the whole page sideways with it.
  const row = document.querySelector('.player-tabs');
  const active = row?.querySelector('.seg-tab.active');
  if (active) {
    const tabBox = active.getBoundingClientRect();
    const rowBox = row.getBoundingClientRect();
    if (tabBox.right > rowBox.right) row.scrollLeft += tabBox.right - rowBox.right;
    else if (tabBox.left < rowBox.left) row.scrollLeft -= rowBox.left - tabBox.left;
  }
}

// ── Edit Library ──
// The Library's sections, its tabs: each can be hidden, and the rest put in any order. Saved on this device.
const LIB_SECTIONS_KEY = 'mornye-library-sections';
const LIB_SECTIONS = [
  { id: 'recent', title: 'Recently Added', about: 'The albums added last' },
  { id: 'artists', title: 'Artists', about: 'Every artist, with their albums' },
  { id: 'albums', title: 'Albums', about: 'Every album' },
  { id: 'songs', title: 'Songs', about: 'Every song' },
  { id: 'favorites', title: 'Favorite Songs', about: 'The songs you starred' },
  { id: 'playlists', title: 'Playlists', about: 'Your playlists' },
];

// The saved sections, known ones only, each once; sections added since are
// appended, shown. At least one stays shown.
function librarySectionsLayout(saved) {
  const known = new Map(LIB_SECTIONS.map(s => [s.id, s]));
  const out = [];
  for (const s of Array.isArray(saved) ? saved : []) {
    const id = typeof s === 'string' ? s : s?.id;
    if (!known.has(id) || out.some(o => o.id === id)) continue;
    out.push({ ...known.get(id), shown: s?.shown !== false });
  }
  for (const s of LIB_SECTIONS) if (!out.some(o => o.id === s.id)) out.push({ ...s, shown: true });
  if (!out.some(s => s.shown)) out[0].shown = true;
  return out;
}

function librarySections() {
  try { return librarySectionsLayout(JSON.parse(localStorage.getItem(LIB_SECTIONS_KEY) || '[]')); }
  catch (e) { return librarySectionsLayout([]); }
}

// True when the layout is the usual one (every section shown, in order).
function librarySectionsAreDefault(layout) {
  return layout.every((s, i) => s.shown && s.id === LIB_SECTIONS[i]?.id);
}

// Puts the tabs in the saved order, hiding the ones turned off. Playlists
// turned off also leave the sidebar.
function applyLibrarySections() {
  const layout = librarySections();
  const hidden = new Set(layout.filter(s => !s.shown).map(s => s.id));
  for (const el of [document.querySelector('#sidebar .sb-lib-group'), $('sb-playlists')]) {
    el?.classList.toggle('lib-hidden', hidden.has('playlists'));
  }
  const tabs = document.querySelector('.player-tabs');
  if (!tabs) return;
  for (const s of layout) {
    const tab = tabs.querySelector(`.seg-tab[data-tab="${s.id}"]`);
    if (!tab) continue;
    tab.classList.toggle('lib-hidden', hidden.has(s.id));
    tabs.appendChild(tab);
  }
}

let libraryEditDraft = [];

function openEditLibrary() {
  libraryEditDraft = librarySections();
  renderEditLibrary();
  $('library-edit-modal')?.classList.remove('hidden');
}

function closeEditLibrary() { $('library-edit-modal')?.classList.add('hidden'); }

function renderEditLibrary() {
  const list = $('library-edit-list');
  if (!list) return;
  list.innerHTML = libraryEditDraft.map((s, i) => `
    <li class="home-edit-row" draggable="true" data-library-edit-row="${i}">
      <label class="home-edit-check"><input type="checkbox" data-library-edit-toggle="${i}" ${s.shown ? 'checked' : ''}>
        <span><span class="home-edit-name">${escHtml(s.title)}</span><span class="home-edit-about">${escHtml(s.about)}</span></span></label>
      <span class="home-edit-moves">
        <button type="button" class="btn ghost" data-library-edit-move="${i}" data-delta="-1" ${i === 0 ? 'disabled' : ''} aria-label="Move ${escHtml(s.title)} up">↑</button>
        <button type="button" class="btn ghost" data-library-edit-move="${i}" data-delta="1" ${i === libraryEditDraft.length - 1 ? 'disabled' : ''} aria-label="Move ${escHtml(s.title)} down">↓</button>
        <span class="library-edit-grip" aria-hidden="true">⠿</span>
      </span>
    </li>`).join('');
}

// Moves the section at `from` to stand where `to` is.
function moveLibrarySection(list, from, to) {
  const out = list.slice();
  if (from === to || from < 0 || to < 0 || from >= out.length || to >= out.length) return out;
  const [item] = out.splice(from, 1);
  out.splice(to, 0, item);
  return out;
}

function saveEditLibrary() {
  const layout = librarySectionsLayout(libraryEditDraft);
  try {
    if (librarySectionsAreDefault(layout)) localStorage.removeItem(LIB_SECTIONS_KEY);
    else localStorage.setItem(LIB_SECTIONS_KEY, JSON.stringify(layout.map(s => ({ id: s.id, shown: s.shown }))));
  } catch (e) {}
  closeEditLibrary();
  applyLibrarySections();
}

function resetEditLibrary() {
  libraryEditDraft = librarySectionsLayout([]);
  renderEditLibrary();
}

(function initEditLibrary() {
  const list = $('library-edit-list');
  if (list) {
    let dragFrom = -1;
    list.addEventListener('change', e => {
      const box = e.target.closest('[data-library-edit-toggle]');
      if (!box) return;
      libraryEditDraft[Number(box.dataset.libraryEditToggle)].shown = box.checked;
      if (!libraryEditDraft.some(s => s.shown)) { box.checked = true; libraryEditDraft[Number(box.dataset.libraryEditToggle)].shown = true; toastMgr.info('Keep at least one section.'); }
    });
    list.addEventListener('click', e => {
      const move = e.target.closest('[data-library-edit-move]');
      if (!move) return;
      const i = Number(move.dataset.libraryEditMove);
      libraryEditDraft = moveLibrarySection(libraryEditDraft, i, i + Number(move.dataset.delta));
      renderEditLibrary();
    });
    list.addEventListener('dragstart', e => {
      const row = e.target.closest('[data-library-edit-row]');
      if (!row) return;
      dragFrom = Number(row.dataset.libraryEditRow);
      row.classList.add('dragging');
      e.dataTransfer.effectAllowed = 'move';
      try { e.dataTransfer.setData('text/plain', String(dragFrom)); } catch (err) {}
    });
    list.addEventListener('dragover', e => {
      const row = e.target.closest('[data-library-edit-row]');
      if (!row || dragFrom < 0) return;
      e.preventDefault();
      list.querySelectorAll('.drop-before').forEach(r => r.classList.remove('drop-before'));
      row.classList.add('drop-before');
    });
    list.addEventListener('drop', e => {
      const row = e.target.closest('[data-library-edit-row]');
      if (!row || dragFrom < 0) return;
      e.preventDefault();
      libraryEditDraft = moveLibrarySection(libraryEditDraft, dragFrom, Number(row.dataset.libraryEditRow));
      dragFrom = -1;
      renderEditLibrary();
    });
    list.addEventListener('dragend', () => {
      dragFrom = -1;
      list.querySelectorAll('.dragging,.drop-before').forEach(r => r.classList.remove('dragging', 'drop-before'));
    });
  }
  applyLibrarySections();
})();

function renderSidebarPlaylists() {
  const box = $('sb-playlist-list');
  if (!box) return;
  const icon = '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M21 15V6"/><path d="M18.5 18a2.5 2.5 0 1 0 0-5 2.5 2.5 0 0 0 0 5Z"/><path d="M12 12H3"/><path d="M16 6H3"/><path d="M12 18H3"/></svg>';
  // The cover when the playlist has one, shown as a tile; the glyph stays
  // under it for a playlist without one.
  box.innerHTML = libAllPlaylists().map(p => {
    const cover = p.cover ? `<img src="${escHtml(p.cover)}" alt="" loading="lazy" draggable="false">` : '';
    return `<button type="button" class="nav-btn sb-pl-item" role="listitem" data-id="${escHtml(p.id)}" title="${escHtml(p.name)}${p.file ? ' (from a file)' : ''}"`
      + ` data-onclick="openLibraryPlaylist(this.dataset.id)"><span class="sb-pl-art">${cover}${icon}</span>`
      + `<span class="nav-label">${escHtml(p.name)}</span></button>`;
  }).join('');
  syncLibraryNav();
}

// The sidebar lists the playlists from the start, before the Player has
// been opened (which loads them again, with the library).
async function loadSidebarPlaylists() {
  try {
    const res = await window.pywebview?.api?.get_player_playlists?.();
    if (res?.status !== 'ok' || lib.started) return;
    lib.playlists = res.playlists || [];
    await loadFilePlaylists();
    renderSidebarPlaylists();
  } catch (e) { /* the rows come with the Player */ }
}

// The music scrolls in its own box (the whole page on a phone): a new page
// of the library starts at its top in both.
function playerScrollTop() {
  $('player-scroll')?.scrollTo?.({ top: 0 });
  $('player-body')?.scrollTo?.({ top: 0 });
}

function openPlayerAlbum(key) {
  // Back from an album opened on Recently Added goes back there.
  lib.tab = lib.tab === 'recent' ? 'recent' : 'albums';
  lib.album = key;
  lib.playlist = null;
  document.querySelectorAll('.player-tabs .seg-tab').forEach(b => {
    b.classList.toggle('active', b.dataset.tab === 'albums');
    b.setAttribute('aria-selected', b.dataset.tab === 'albums' ? 'true' : 'false');
  });
  filterPlayerLibrary();
  playerScrollTop();
}

function openPlayerArtist(key) {
  lib.tab = 'artists';
  lib.album = null;
  lib.artist = key;
  lib.playlist = null;
  document.querySelectorAll('.player-tabs .seg-tab').forEach(b => {
    b.classList.toggle('active', b.dataset.tab === 'artists');
    b.setAttribute('aria-selected', b.dataset.tab === 'artists' ? 'true' : 'false');
  });
  filterPlayerLibrary();
  playerScrollTop();
}

// Back from an album page goes to the artist it was opened from, if any.
function playerBack() {
  if (lib.playlist) { lib.playlist = null; $('player-search').value = ''; }
  else if (lib.album && lib.artist) { lib.album = null; lib.tab = 'artists'; }
  else if (lib.album) lib.album = null;
  else lib.artist = null;
  document.querySelectorAll('.player-tabs .seg-tab').forEach(b => {
    b.classList.toggle('active', b.dataset.tab === lib.tab);
    b.setAttribute('aria-selected', b.dataset.tab === lib.tab ? 'true' : 'false');
  });
  filterPlayerLibrary();
  playerScrollTop();
}

function clearPlayerSearch() {
  $('player-search').value = '';
  filterPlayerLibrary();
  $('player-search').focus();
}

// ── Favorite songs ───────────────────────────────────────────────────────────
// path → when it was starred (seconds), as the backend keeps them. The star
// in Now Playing and a song's menu set them; "Favorite Songs" lists them.
lib.favorites = new Map();
lib.favoritesLoaded = false;
async function refreshPlayerFavorites() {
  const res = await apiSafe(window.pywebview?.api?.get_player_favorites?.());
  if (res?.status === 'ok') applyPlayerFavorites(res.favorites);
}
function applyPlayerFavorites(list) {
  lib.favorites = new Map((list || []).map(f => [f.path, f.added_at]));
  lib.favoritesLoaded = true;
  if (lib.tab === 'favorites' && $('view-player')?.classList.contains('active')) filterPlayerLibrary(true);
  if (typeof npSyncFavorite === 'function') npSyncFavorite();
}
function isPlayerFavorite(path) {
  return !!path && lib.favorites.has(path);
}
async function setPlayerFavorite(tracks, on) {
  const paths = (tracks || []).map(t => t?.path).filter(Boolean);
  if (!paths.length) return;
  const res = await apiSafe(window.pywebview?.api?.set_player_favorite?.(paths, !!on));
  if (!res || res.status !== 'ok') {
    toastMgr.error(res?.error || 'Could not update your favorites.');
    return;
  }
  applyPlayerFavorites(res.favorites);
}

async function refreshPlayerPlaylists(selectedId) {
  const res = await apiSafe(window.pywebview?.api?.get_player_playlists?.());
  if (!res || res.status !== 'ok') {
    toastMgr.error(res?.error || 'Could not load playlists.');
    return false;
  }
  lib.playlists = res.playlists || [];
  const select = $('player-add-playlist');
  if (select) {
    const current = selectedId || select.value;
    select.innerHTML = '<option value="">Choose playlist</option>' + lib.playlists.filter(p => !p.smart).map(p =>
      `<option value="${escHtml(p.id)}">${escHtml(p.name)}</option>`).join('');
    if (lib.playlists.some(p => p.id === current)) select.value = current;
  }
  await loadFilePlaylists();
  $('ptab-count-playlists').textContent = libAllPlaylists().length.toLocaleString();
  renderSidebarPlaylists();
  filterPlayerLibrary(true);
  return true;
}

// `tracks`: songs a new playlist starts with (Add to Playlist → New, or the
// queue saved from Up Next).
// `smart`: a new playlist starts as a smart one (New smart playlist).
function openPlayerPlaylistEditor(id, tracks, { smart = false } = {}) {
  const current = id ? lib.playlists.find(p => p.id === id) : null;
  playerPlaylistEdit = {
    id: current?.id || '',
    cover: current?.cover || '',
    mode: 'edit',
    tracks: !current && Array.isArray(tracks) ? tracks : [],
  };
  $('player-playlist-import-options').classList.add('hidden');
  $('player-playlist-new-fields').classList.remove('hidden');
  $('player-playlist-modal-title').textContent = current ? 'Edit playlist' : 'New playlist';
  $('player-playlist-save').textContent = current ? 'Save changes' : 'Create playlist';
  $('player-playlist-name').value = current?.name || '';
  $('player-playlist-description').value = current?.description || '';
  // An existing playlist can follow a provider playlist: the ones imported
  // before imports remembered their link get it here.
  $('player-playlist-source-field').classList.toggle('hidden', !current);
  $('player-playlist-source').value = current?.source_url || '';
  renderPlayerPlaylistCover();
  $('player-playlist-modal').classList.remove('hidden');
  const edit = playerPlaylistEdit;
  edit.snapshot = playerPlaylistSnapshot();
  $('player-playlist-name').focus();
  // The rule editor needs the options from the backend first; the snapshot
  // is taken again once it holds the playlist's rules.
  setupSmartEditor(current, smart || !!current?.smart).then(() => {
    if (playerPlaylistEdit === edit) edit.snapshot = playerPlaylistSnapshot();
  });
}

function closePlayerPlaylistEditor() {
  $('player-playlist-modal').classList.add('hidden');
  playerPlaylistEdit = null;
}

// What the playlist editor holds now, to tell whether anything changed.
function playerPlaylistSnapshot() {
  return JSON.stringify(['player-playlist-name', 'player-playlist-description', 'player-playlist-source']
    .map(id => $(id)?.value || '').concat(playerPlaylistEdit?.cover || '', smartEditorSnapshot()));
}

// Cancel and ×: a name, description, link or cover changed and not saved
// asks before it is dropped.
async function leavePlayerPlaylistEditor() {
  if (playerPlaylistEdit?.snapshot && playerPlaylistSnapshot() !== playerPlaylistEdit.snapshot) {
    const ok = await askConfirm('The changes to this playlist are not saved yet.',
      { title: 'Discard changes?', ok: 'Discard', cancel: 'Keep Editing', danger: true });
    if (!ok) return;
  }
  closePlayerPlaylistEditor();
}

function updatePlayerPlaylistImportTarget() {
  const target = $('player-playlist-import-target').value;
  $('player-playlist-new-fields').classList.toggle('hidden', !!target);
  $('player-playlist-save').textContent = target ? 'Add tracks to playlist' : 'Create playlist';
}

function renderPlayerPlaylistCover() {
  const img = $('player-playlist-cover-preview');
  const empty = $('player-playlist-cover-placeholder');
  img.src = playerPlaylistEdit?.cover || '';
  img.classList.toggle('hidden', !playerPlaylistEdit?.cover);
  empty.classList.toggle('hidden', !!playerPlaylistEdit?.cover);
}

function openPlayerPlaylistCoverPicker() { $('player-playlist-cover-file').click(); }
function removePlayerPlaylistCover() {
  if (!playerPlaylistEdit) return;
  playerPlaylistEdit.cover = '';
  renderPlayerPlaylistCover();
}

function readFileAsDataURL(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result || ''));
    reader.onerror = () => reject(reader.error || new Error('Could not read the image.'));
    reader.readAsDataURL(file);
  });
}

async function onPlayerPlaylistCoverChosen(input) {
  const file = input?.files?.[0];
  input.value = '';
  if (!file || !playerPlaylistEdit) return;
  if (file.size > 5_000_000) {
    toastMgr.error('Cover image must be smaller than 5 MB.');
    return;
  }
  try {
    playerPlaylistEdit.cover = await readFileAsDataURL(file);
    renderPlayerPlaylistCover();
  } catch (e) {
    toastMgr.error(e?.message || 'Could not read the cover image.');
  }
}

async function savePlayerPlaylist() {
  if (!playerPlaylistEdit) return;
  const name = $('player-playlist-name').value.trim();
  const description = $('player-playlist-description').value.trim();
  if (!name) {
    toastMgr.error('Enter a playlist name.');
    $('player-playlist-name').focus();
    return;
  }
  const button = $('player-playlist-save');
  const mode = playerPlaylistEdit.mode;
  const editing = !!playerPlaylistEdit.id;
  let sourceAdded = 0;
  if (mode === 'import' && !playerPlaylistEdit.preview.matched) {
    toastMgr.error('No tracks from this file matched your local library.');
    return;
  }
  const smartOn = mode !== 'import' && smartEditorOn();
  const smartSpec = smartOn ? readSmartSpec() : null;
  const wasSmart = !!lib.playlists.find(p => p.id === playerPlaylistEdit.id)?.smart;
  button.disabled = true;
  try {
    const api = window.pywebview?.api;
    if (smartOn) {
      // Rules that cannot be saved are said before anything is created.
      const check = await apiSafe(api?.preview_smart_playlist?.(smartSpec));
      if (!check || check.status !== 'ok') {
        toastMgr.error(check?.error || 'Check the smart playlist rules.');
        return;
      }
    }
    let res;
    if (mode === 'import') {
      res = await api?.import_player_playlist?.(
        playerPlaylistEdit.text,
        playerPlaylistEdit.filename,
        name,
        description,
        playerPlaylistEdit.cover,
        playerPlaylistEdit.candidates,
        $('player-playlist-import-target').value
      );
    } else if (playerPlaylistEdit.id) {
      res = await api?.update_player_playlist?.(
        playerPlaylistEdit.id, name, description, playerPlaylistEdit.cover
      );
      const source = $('player-playlist-source').value.trim();
      const before = lib.playlists.find(p => p.id === playerPlaylistEdit.id)?.source_url || '';
      if (res?.status === 'ok' && source !== before) {
        const linked = await api?.set_player_playlist_source?.(playerPlaylistEdit.id, source);
        if (!linked || linked.status !== 'ok') {
          toastMgr.error(linked?.error || 'Could not follow that playlist link.');
          $('player-playlist-source').focus();
          return;
        }
        sourceAdded = linked.added || 0;
      }
    } else {
      res = await api?.create_player_playlist?.(
        name, description, playerPlaylistEdit.cover, playerPlaylistEdit.tracks || []
      );
    }
    if (!res || res.status !== 'ok') {
      toastMgr.error(res?.error || 'Could not save the playlist.');
      return;
    }
    if (smartOn || wasSmart) {
      const rules = await apiSafe(api?.set_player_playlist_smart?.(res.playlist.id, smartSpec));
      if (!rules || rules.status !== 'ok') {
        toastMgr.error(rules?.error || 'Could not save the smart playlist rules.');
        await refreshPlayerPlaylists(res.playlist.id);
        return;
      }
      res.playlist = rules.playlist;
    }
    const id = res.playlist.id;
    closePlayerPlaylistEditor();
    await refreshPlayerPlaylists(id);
    openPlayerPlaylist(id);
    if (mode === 'import') {
      toastMgr.success(res.imported
        ? `Imported ${res.imported} tracks.`
        : 'No new tracks were added; they were already in the playlist.');
    } else {
      const songs = res.playlist.tracks?.length || 0;
      toastMgr.success(editing ? 'Playlist updated.' : songs ? `Playlist created with ${plural(songs, 'song')}.` : 'Playlist created.');
      if (sourceAdded) {
        linkPlaylistTracksToLibrary();
        toastMgr.success(`${plural(sourceAdded, 'new song')} added from the original playlist.`);
      }
    }
  } catch (e) {
    toastMgr.error(e?.message || 'Could not save the playlist.');
  } finally {
    button.disabled = false;
  }
}

function openPlayerPlaylistImport() {
  if (!lib.items.length) {
    toastMgr.error('Scan your music library before importing a playlist.');
    return;
  }
  $('player-playlist-file').click();
}

function playerPlaylistImportCandidates(text) {
  const basenames = new Set();
  const metadata = new Set();
  for (const raw of text.split(/\r?\n/)) {
    const line = raw.trim();
    if (!line) continue;
    if (/^#EXTINF:/i.test(line)) {
      const display = line.slice(line.indexOf(',') + 1).trim();
      const split = display.indexOf(' - ');
      if (split > 0) metadata.add(`${display.slice(0, split).trim().toLowerCase()}\u0000${display.slice(split + 3).trim().toLowerCase()}`);
      else if (display) metadata.add(`\u0000${display.toLowerCase()}`);
      continue;
    }
    if (line.startsWith('#') || /^(https?:|spotify:)/i.test(line)) continue;
    let path = line.replace(/^file:\/\//i, '').split(/[?#]/, 1)[0];
    try { path = decodeURIComponent(path); } catch {}
    basenames.add(path.split(/[\\/]/).pop().toLowerCase());
  }
  return lib.items.filter(track => {
    const basename = String(track.path || '').split(/[\\/]/).pop().toLowerCase();
    const artist = String(track.artist || '').toLowerCase();
    const title = String(track.title || '').toLowerCase();
    return basenames.has(basename) || metadata.has(`${artist}\u0000${title}`) || metadata.has(`\u0000${title}`);
  });
}

async function preparePlayerPlaylistImport(text, filename, name = '') {
  if (!lib.items.length) {
    toastMgr.error('Scan your music library before importing a playlist.');
    return false;
  }
  const playlistName = name.trim() ||
    filename.replace(/\.(m3u8?)$/i, '').trim() || 'Imported playlist';
  const candidates = playerPlaylistImportCandidates(text);
  const preview = await apiSafe(window.pywebview?.api?.preview_player_playlist_import?.(
    text, filename, candidates
  ));
  if (!preview || preview.status !== 'ok') {
    toastMgr.error(preview?.error || 'Could not preview the playlist.');
    return false;
  }
  await refreshPlayerPlaylists();
  playerPlaylistEdit = {
    id: '',
    mode: 'import',
    text,
    filename,
    name: playlistName,
    description: '',
    cover: '',
    candidates,
    preview,
  };
  $('player-playlist-modal-title').textContent = 'Import playlist';
  $('player-playlist-save').textContent = 'Create playlist';
  $('player-playlist-name').value = playlistName;
  $('player-playlist-description').value = '';
  $('player-playlist-import-target').innerHTML = '<option value="">Create a new playlist</option>' +
    lib.playlists.filter(p => !p.smart).map(p => `<option value="${escHtml(p.id)}">${escHtml(p.name)}</option>`).join('');
  $('player-playlist-import-preview').textContent =
    `${preview.matched} tracks found; ${preview.skipped} not found; ${preview.ambiguous} ambiguous.` +
    (preview.missing_tracks?.length ? ` Missing: ${preview.missing_tracks.join(', ')}.` : '') +
    (preview.ambiguous_tracks?.length ? ` Ambiguous: ${preview.ambiguous_tracks.join(', ')}.` : '');
  $('player-playlist-import-options').classList.remove('hidden');
  $('player-playlist-new-fields').classList.remove('hidden');
  $('player-playlist-import-target').value = '';
  renderPlayerPlaylistCover();
  $('player-playlist-modal').classList.remove('hidden');
  playerPlaylistEdit.snapshot = playerPlaylistSnapshot();
  $('player-playlist-name').focus();
  return true;
}

async function onPlayerPlaylistFileChosen(input) {
  const file = input?.files?.[0];
  input.value = '';
  if (!file) return;
  try {
    const text = await readFileAsText(file);
    await preparePlayerPlaylistImport(text, file.name);
  } catch (e) {
    toastMgr.error(e?.message || 'Could not read the playlist file.');
  }
}

async function importPlayerPlaylistFromUrl() {
  const input = $('player-playlist-url');
  const url = input.value.trim();
  if (!url) {
    toastMgr.error('Paste a direct M3U/M3U8 link first.');
    input.focus();
    return;
  }
  if (!lib.items.length) {
    toastMgr.error('Scan your music library before importing a playlist.');
    return;
  }
  const button = $('player-playlist-url-import');
  button.disabled = true;
  try {
    const result = await window.pywebview?.api?.fetch_player_playlist_import?.(url);
    if (!result || result.status !== 'ok') {
      toastMgr.error(result?.error || 'Could not download the playlist link.');
      return;
    }
    await preparePlayerPlaylistImport(result.text, result.filename);
  } catch (e) {
    toastMgr.error(e?.message || 'Could not download the playlist link.');
  } finally {
    button.disabled = false;
  }
}

function openPlayerPlaylist(id) {
  const playlist = libPlaylistById(id);
  if (!playlist) return;
  lib.tab = 'playlists';
  lib.album = null;
  lib.artist = null;
  if (lib.playlist !== playlist.id) $('player-search').value = '';
  lib.playlist = playlist.id;
  document.querySelectorAll('.player-tabs .seg-tab').forEach(b => {
    const on = b.dataset.tab === 'playlists';
    b.classList.toggle('active', on);
    b.setAttribute('aria-selected', on ? 'true' : 'false');
  });
  filterPlayerLibrary();
  playerScrollTop();
}

async function removePlayerPlaylistTrack(index) {
  const playlist = lib.playlists.find(p => p.id === lib.playlist);
  const track = lib.view[Number(index)];
  if (!playlist || !track) return;
  try {
    const res = await window.pywebview?.api?.remove_player_playlist_track?.(playlist.id, track.path);
    if (!res || res.status !== 'ok') {
      toastMgr.error(res?.error || 'Could not remove the track.');
      return;
    }
    await refreshPlayerPlaylists(playlist.id);
    openPlayerPlaylist(playlist.id);
  } catch (e) {
    toastMgr.error(e?.message || 'Could not remove the track.');
  }
}

// Downloads a playlist's songs that are not in the library: the ones in
// `tracks`, or all of them. Each comes from its own link (the playlist
// kept the Spotify one when it was imported); the next library scan then
// points the entries at their new files.
async function downloadPlayerPlaylistTracks(playlistId, tracks = null) {
  const api = window.pywebview?.api;
  if (!api?.download_player_playlist_tracks) return;
  const playlist = lib.playlists.find(p => p.id === playlistId);
  if (!playlist) return;
  const chosen = (tracks || playlist.tracks).filter(libTrackMissing);
  if (!chosen.length) { toastMgr.info('Every song here is already downloaded.'); return; }
  const config = await chooseProviderForBatch(buildConfig());
  if (!config) return;
  try {
    const res = await api.download_player_playlist_tracks(playlist.id, chosen.map(t => t.path), config, libFolders());
    if (!res || res.status !== 'ok') {
      toastMgr.error(res?.error || 'Could not start the download.');
      return;
    }
    const what = chosen.length === 1 ? `“${chosen[0].title}”` : plural(res.queued, 'song');
    const skipped = res.skipped ? ` ${plural(res.skipped, 'song')} had no link to download from.` : '';
    const offline = res.offline ? ` ${plural(res.offline, 'song')} left out: the music folder is offline or empty.` : '';
    toastMgr.info(`Downloading ${what}.${skipped}${offline}`);
  } catch (e) {
    toastMgr.error(e?.message || 'Could not start the download.');
  }
}

async function deletePlayerPlaylist(id) {
  const playlist = lib.playlists.find(p => p.id === id);
  if (!playlist) return;
  if (!(await askConfirm(`The songs stay in your library; only the playlist is deleted. This cannot be undone.`,
    { title: `Delete “${playlist.name}”?`, ok: 'Delete', danger: true }))) return;
  try {
    const res = await window.pywebview?.api?.delete_player_playlist?.(id);
    if (!res || res.status !== 'ok') {
      toastMgr.error(res?.error || 'Could not delete the playlist.');
      return;
    }
    lib.playlist = null;
    await refreshPlayerPlaylists();
    toastMgr.success('Playlist deleted.');
  } catch (e) {
    toastMgr.error(e?.message || 'Could not delete the playlist.');
  }
}

async function reorderPlayerPlaylistTrack(index, delta) {
  const playlist = lib.playlists.find(p => p.id === lib.playlist);
  if (!playlist || lib.playlistFiltered) return;
  const ordered = playlist.tracks.map(track => track.path);
  const from = Number(index);
  const to = from + Number(delta);
  if (!Number.isInteger(from) || to < 0 || to >= ordered.length) return;
  [ordered[from], ordered[to]] = [ordered[to], ordered[from]];
  try {
    const res = await window.pywebview?.api?.reorder_player_playlist_tracks?.(playlist.id, ordered);
    if (!res || res.status !== 'ok') {
      toastMgr.error(res?.error || 'Could not reorder playlist tracks.');
      return;
    }
    await refreshPlayerPlaylists(playlist.id);
    openPlayerPlaylist(playlist.id);
  } catch (e) {
    toastMgr.error(e?.message || 'Could not reorder playlist tracks.');
  }
}

async function exportPlayerPlaylist(id) {
  try {
    const res = await window.pywebview?.api?.export_player_playlist?.(id);
    if (!res || res.status !== 'ok') {
      toastMgr.error(res?.error || 'Could not export the playlist.');
      return;
    }
    if (await saveTextFile(`${res.name}.m3u8`, res.text, 'audio/x-mpegurl')) toastMgr.success('Playlist exported as M3U8.');
  } catch (e) {
    toastMgr.error(e?.message || 'Could not export the playlist.');
  }
}

// Edit distance of two words, two swapped letters counting as one typo,
// or max + 1 once it is past `max`.
function libTypoDistance(a, b, max) {
  if (Math.abs(a.length - b.length) > max) return max + 1;
  let before = null;
  let prev = Array.from({ length: b.length + 1 }, (_, j) => j);
  for (let i = 1; i <= a.length; i++) {
    const row = [i];
    let best = i;
    for (let j = 1; j <= b.length; j++) {
      row[j] = Math.min(prev[j] + 1, row[j - 1] + 1, prev[j - 1] + (a[i - 1] === b[j - 1] ? 0 : 1));
      if (before && i > 1 && j > 1 && a[i - 1] === b[j - 2] && a[i - 2] === b[j - 1]) {
        row[j] = Math.min(row[j], before[j - 2] + 1);
      }
      if (row[j] < best) best = row[j];
    }
    if (best > max) return max + 1;
    before = prev;
    prev = row;
  }
  return prev[b.length];
}

// The Library's songs a search finds. What contains the text comes first;
// only when nothing does are songs and artists found despite typos: each
// word of the search within one edit of a word of the song (two for a word
// of eight letters or more), a word under four letters exactly
// (Mornye mobile 5.5.0, library_search_typos.dart).
function libSearch(items, q) {
  const hay = t => `${t.title} ${t.artist} ${t.album} ${t.album_artist || ''}`.toLowerCase();
  const exact = items.filter(t => hay(t).includes(q));
  if (exact.length) return exact;
  const terms = q.split(/\s+/).filter(Boolean);
  if (!terms.some(w => w.length >= 4)) return exact;
  return items.filter(t => {
    const text = hay(t);
    const words = text.split(/[^\p{L}\p{N}]+/u).filter(Boolean);
    return terms.every(term => {
      if (text.includes(term)) return true;
      if (term.length < 4) return false;
      const max = term.length >= 8 ? 2 : 1;
      return words.some(w => libTypoDistance(w, term, max) <= max);
    });
  });
}

function filterPlayerLibrary(keepScroll) {
  const q = ($('player-search').value || '').trim().toLowerCase();
  $('player-search-clear').classList.toggle('hidden', !q);
  const { albums: allAlbums, artists: allArtists } = libAll();
  const tab = lib.tab || 'songs';
  const matches = q && tab !== 'artists' ? libSearch(lib.items, q) : lib.items;

  // Library bar and tab counts describe the whole library, not the search.
  const total = lib.items.reduce((s, t) => s + (t.duration_s || 0), 0);
  const folders = (lib.folders && lib.folders.length) ? lib.folders : [lib.folder].filter(Boolean);
  $('plb-name').textContent = libFoldersLabel(folders);
  $('plb-name').title = folders.join('\n');
  $('plb-stats').textContent = [plural(lib.items.length, 'track'), plural(allAlbums.length, 'album'),
    plural(allArtists.length, 'artist'), libDuration(total)].filter(Boolean).join(' · ');
  syncPlayerLibbar();
  $('ptab-count-songs').textContent = lib.items.length.toLocaleString();
  $('ptab-count-albums').textContent = allAlbums.length.toLocaleString();
  $('ptab-count-artists').textContent = allArtists.length.toLocaleString();
  $('ptab-count-playlists').textContent = libAllPlaylists().length.toLocaleString();
  $('player-toolbar').classList.toggle('hidden', lib.items.length === 0 && tab !== 'playlists');
  const addSelect = $('player-add-select-wrap');
  // A song's "+" opens the list of playlists itself (openActionMenu).
  addSelect.classList.add('hidden');
  $('player-play-controls').classList.toggle('hidden', tab === 'playlists' && !lib.playlist);
  // Inside a playlist the search looks through its songs only.
  const inPlaylistDetail = tab === 'playlists' && !!lib.playlist;
  $('player-search-wrap').classList.toggle('hidden', tab === 'playlists' && !inPlaylistDetail);
  $('player-search').placeholder = tab === 'artists'
    ? 'Search artists'
    : inPlaylistDetail ? 'Search in this playlist' : 'Search title, artist or album';
  lib.playlistFiltered = false;
  // New playlist / Import belong to the list of playlists, not every page.
  $('player-playlist-tools')?.classList.toggle('hidden', !(tab === 'playlists' && !lib.playlist));

  const list = $('player-list'), grid = $('player-grid'), detail = $('player-detail'), after = $('player-after');
  let footer = '';
  let rows = null, cards = null, header = '', count = '', recent = null, shownAlbums = null, shownArtists = null;

  if (tab === 'playlists' && lib.playlist) {
    const playlist = libPlaylistById(lib.playlist);
    if (!playlist) { lib.playlist = null; return filterPlayerLibrary(keepScroll); }
    header = libPlaylistHeaderHtml(playlist);
    const missingOnly = lib.missingOnly === playlist.id;
    if (q || missingOnly) {
      // The songs keep their number in the playlist; moving one is off
      // while the list is filtered, since its neighbours are hidden.
      lib.playlistPos = new Map(playlist.tracks.map((t, n) => [t.path, n]));
      lib.playlistFiltered = true;
      rows = playlist.tracks.filter(t => (!missingOnly || libTrackMissing(t))
        && (!q || `${t.title} ${t.artist} ${t.album}`.toLowerCase().includes(q)));
      count = `${rows.length.toLocaleString()} of ${plural(playlist.tracks.length, 'track')}`
        + (missingOnly ? ' · not downloaded' : '');
    } else {
      rows = playlist.tracks;
      count = plural(rows.length, 'track');
    }
  } else if (tab === 'playlists') {
    const playlists = libAllPlaylists();
    cards = playlists.length
      ? playlists.map(libPlaylistCardHtml)
      : ['<div class="pl-playlist-empty">No playlists yet. Create one or import an M3U/M3U8 file.</div>'];
    count = plural(playlists.length, 'playlist');
  } else if ((tab === 'albums' || tab === 'recent') && lib.album) {
    const album = allAlbums.find(a => a.key === lib.album);
    if (!album) { lib.album = null; return filterPlayerLibrary(keepScroll); }
    rows = album.tracks;
    header = libAlbumHeaderHtml(album);
    footer = libAlbumShelvesHtml(album, allAlbums);
    count = '';
  } else if (tab === 'artists' && lib.artist) {
    const artist = allArtists.find(a => a.key === lib.artist);
    if (!artist) { lib.artist = null; return filterPlayerLibrary(keepScroll); }
    const { own, guest } = libAlbumsOf(allAlbums, artist.key);
    // As a music app's artist page: shelves under the hero, newest first —
    // Albums, Singles & EPs, Appears On, Similar Artists.
    const newest = list => list.slice().sort((x, y) => String(y.year || '').localeCompare(String(x.year || '')));
    const singles = own.filter(libIsSingle);
    const full = own.filter(al => !libIsSingle(al));
    cards = [];
    // On a computer every album and single follows with its songs; a narrow
    // window keeps the two shelves of covers instead (css/views/player.css).
    header = libArtistHeaderHtml(artist, [...own, ...guest])
      + libShelfHtml('Albums', newest(full).map(libAlbumCardHtml), 'pl-shelf-compact')
      + libShelfHtml('Singles & EPs', newest(singles).map(libAlbumCardHtml), 'pl-shelf-compact')
      + libDiscographyHtml(newest(full), newest(singles))
      + libShelfHtml('Appears On', newest(guest).map(libAlbumCardHtml))
      + libShelfHtml('Similar Artists', libSimilarArtists(artist.key, allArtists).map(libArtistCardHtml), 'artists');
  } else if (tab === 'recent') {
    // The albums whose newest file arrived last, newest first.
    recent = libAlbumsFor(matches)
      .filter(a => a.added)
      .sort((x, y) => y.added - x.added)
      .slice(0, LIB_RECENT_MAX);
    // Grouped by the month they arrived in, under its name.
    cards = [];
    let month = '';
    for (const a of recent) {
      const label = libMonthLabel(a.added);
      if (label !== month) { month = label; cards.push(`<h3 class="pl-sec-title pl-grid-head">${escHtml(label)}</h3>`); }
      cards.push(libAlbumCardHtml(a));
    }
    count = plural(recent.length, 'album');
  } else if (tab === 'favorites') {
    // The songs starred last come first, as a music app lists them.
    rows = matches.filter(t => lib.favorites.has(t.path))
      .sort((x, y) => lib.favorites.get(y.path) - lib.favorites.get(x.path));
    const dur = rows.reduce((s, t) => s + (t.duration_s || 0), 0);
    count = [plural(rows.length, 'track'), libDuration(dur)].filter(Boolean).join(' · ');
  } else if (tab === 'albums') {
    const albums = libAlbumsFor(matches);
    shownAlbums = albums;
    cards = albums.map(libAlbumCardHtml);
    count = plural(albums.length, 'album');
  } else if (tab === 'artists') {
    const artists = libArtistSearch(allArtists, q);
    shownArtists = artists;
    cards = artists.map(libArtistCardHtml);
    count = plural(artists.length, 'artist');
  } else {
    rows = matches.slice();
    const cmp = libSongComparator();
    if (cmp) rows.sort(cmp);
    const dur = rows.reduce((s, t) => s + (t.duration_s || 0), 0);
    count = [plural(rows.length, 'track'), libDuration(dur)].filter(Boolean).join(' · ');
  }

  const inDetail = !!header;
  // Lyrics matches follow the songs matched by their own text.
  libSyncLyrics(q, !inDetail && ['songs', 'albums', 'recent'].includes(tab) ? matches : null);
  $('player-sort-wrap').classList.toggle('hidden', tab !== 'songs');
  $('player-colhead').classList.toggle('hidden', tab !== 'songs');
  // The music look lays the Songs page out as a table with its own head
  // (docs/mocks/music-style/): the count and length under the title.
  $('view-player').classList.toggle('is-songs', tab === 'songs' && !inDetail);
  $('player-msub').textContent = [plural(lib.items.length, 'song'), libDuration(total)].filter(Boolean).join(', ');
  $('player-count').textContent = count;
  detail.innerHTML = header;
  detail.classList.toggle('hidden', !inDetail);
  // The music look lets an artist's photo run to the top of the page.
  $('view-player').classList.toggle('is-artist-page', tab === 'artists' && !!lib.artist);
  if (header) { libObserve(detail); if (detail.querySelector('.pl-disco-song')) markPlayingRow(); }
  if (after) {
    after.innerHTML = footer;
    after.classList.toggle('hidden', !footer);
    if (footer) libObserve(after);
  }

  if (cards) {
    lib.view = [];
    lib.shown = 0;
    list.innerHTML = '';
    // A page of cards at a time, like the rows: thousands of cards built
    // (and torn down again on the next tab) at once froze the window.
    lib.cardHtml = cards;
    lib.cardsShown = Math.min(cards.length, Math.max(LIB_CARD_PAGE, keepScroll === true ? lib.cardsShown : 0));
    grid.innerHTML = cards.slice(0, lib.cardsShown).join('') + libCardSentinel();
    grid.classList.remove('hidden');
    libObserve(grid);
  } else {
    lib.cardHtml = [];
    lib.cardsShown = 0;
    grid.innerHTML = '';
    grid.classList.add('hidden');
    lib.view = rows || [];
    list.classList.toggle('album-tracks', !!lib.album);
    // Under the column header the rows start at once; elsewhere the page gap stays.
    list.classList.toggle('flush', tab === 'songs');
    lib.shown = Math.min(lib.view.length, Math.max(LIB_PAGE, keepScroll === true ? lib.shown : 0));
    renderPlayerRows();
  }
  lib.cards = cards ? cards.length : 0;
  // What "Play all" / "Shuffle" in the toolbar play on the current page: the
  // rows when there are rows, otherwise every album shown, in grid order.
  // Worked out when one of them is pressed (libPlayAll), not on every render.
  if (cards) {
    if (tab === 'artists' && lib.artist) {
      const key = lib.artist;
      lib.playAll = () => libArtistTracks(key);
    } else if (tab === 'artists') {
      const shown = new Set((shownArtists || []).map(a => a.key));
      lib.playAll = () => allAlbums.flatMap(a => a.tracks).filter(t => libCredited(t).some(n => shown.has(n.toLowerCase())));
    } else if (tab === 'playlists') {
      lib.playAll = null;
    } else if (recent) {
      lib.playAll = recent.flatMap(a => a.tracks);
    } else {
      const shown = new Set((shownAlbums || []).map(a => a.key));
      lib.playAll = () => allAlbums.filter(a => shown.has(a.key)).flatMap(a => a.tracks);
    }
  } else {
    lib.playAll = null;
  }
  renderPlayerEmptyState();
  syncLibraryNav();
}

const LIB_PLAY_SVG = '<svg viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><path d="M8 5v14l11-7z"/></svg>';
const LIB_SHUFFLE_SVG = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="16 3 21 3 21 8"/><line x1="4" y1="20" x2="21" y2="3"/><polyline points="21 16 21 21 16 21"/><line x1="15" y1="15" x2="21" y2="21"/><line x1="4" y1="4" x2="9" y2="9"/></svg>';
const LIB_BACK_SVG = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="15 18 9 12 15 6"/></svg>';
const LIB_MORE_SVG = '<svg viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><circle cx="5" cy="12" r="1.8"/><circle cx="12" cy="12" r="1.8"/><circle cx="19" cy="12" r="1.8"/></svg>';
const LIB_NOTE_SVG = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M9 18V5l12-2v13"/><circle cx="6" cy="18" r="3"/><circle cx="18" cy="16" r="3"/></svg>';
const LIB_DOWNLOAD_SVG = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 4v11"/><polyline points="7 10 12 15 17 10"/><path d="M5 20h14"/></svg>';
let playerPlaylistEdit = null;

// `photo` is an artist's name: their own photo replaces the album cover
// once it arrives (see libLoadPhoto), and the cover stays if none is found.
function libCoverHtml(path, size, extraClass = '', photo = '') {
  const photoAttr = photo ? ` data-photo="${escHtml(photo)}"` : '';
  return `<div class="pl-cover ${extraClass}" data-p="${escHtml(path || '')}" data-size="${size}"${photoAttr}>
    <img alt="" draggable="false"><span class="pl-cover-ph">${LIB_NOTE_SVG}</span></div>`;
}

function libAlbumCardHtml(a) {
  const meta = [a.artist, a.year].filter(Boolean).join(' · ');
  return `<div class="pl-card" role="listitem" tabindex="0" data-activate data-album="${escHtml(a.key)}" title="${escHtml(a.title)} — ${escHtml(a.artist)}">
    <div class="pl-card-art">${libCoverHtml(a.tracks[0]?.path, 320)}
      <button type="button" data-player class="pl-card-play" data-play-album="${escHtml(a.key)}" aria-label="Play ${escHtml(a.title)}">${LIB_PLAY_SVG}</button></div>
    <div class="pl-card-t">${escHtml(a.title)}</div>
    <div class="pl-card-a">${escHtml(meta)}</div>
  </div>`;
}

function libArtistCardHtml(a) {
  const first = libArtistCover(a.key);
  const meta = `${plural(a.albums.size, 'album')} · ${plural(a.tracks.length, 'track')}`;
  return `<div class="pl-card artist" role="listitem" tabindex="0" data-activate data-artist="${escHtml(a.key)}" title="${escHtml(a.name)}">
    <div class="pl-card-art">${libCoverHtml((first?.tracks[0] || a.tracks[0])?.path, 320, '', a.name)}
      <button type="button" data-player class="pl-card-play" data-play-artist="${escHtml(a.key)}" aria-label="Play ${escHtml(a.name)}">${LIB_PLAY_SVG}</button></div>
    <div class="pl-card-t">${escHtml(a.name)}</div>
    <div class="pl-card-a">${escHtml(meta)}</div>
  </div>`;
}

function libPlaylistCardHtml(playlist) {
  const cover = playlist.cover
    ? `<img src="${escHtml(playlist.cover)}" alt="" draggable="false">`
    : `<span class="pl-cover-ph">${LIB_NOTE_SVG}</span>`;
  const summary = playlist.description
    || (playlist.file ? `From a file · ${plural(playlist.tracks.length, 'track')}` : '')
    || (playlist.smart ? `Smart · ${plural(playlist.tracks.length, 'track')}` : plural(playlist.tracks.length, 'track'));
  return `<div class="pl-card pl-playlist-card" role="listitem" tabindex="0" data-activate data-player-playlist="${escHtml(playlist.id)}" title="${escHtml(playlist.name)}">
    <div class="pl-card-art"><div class="pl-cover ${playlist.cover ? 'has-cover' : ''}">${cover}</div></div>
    <div class="pl-card-t">${escHtml(playlist.name)}</div>
    <div class="pl-card-a">${escHtml(summary)}</div>
    ${playlist.file ? '' : `<div class="pl-playlist-card-actions">
      <button type="button" class="act-btn secondary" data-edit-player-playlist="${escHtml(playlist.id)}">Edit</button>
      <button type="button" class="act-btn secondary" data-delete-player-playlist="${escHtml(playlist.id)}">Delete</button>
    </div>`}
  </div>`;
}

// A playlist song is "not downloaded" when it was never linked to a file
// (its key is remote:…) or, once a scan is over, when its file sits in a
// library folder but the scan did not find it there (deleted or moved).
// So Rescan moves the count both ways: new files are linked by
// linkPlaylistTracksToLibrary, missing ones are counted here.
let libPathCache = { items: null, len: -1, set: new Set() };
function libPathSet() {
  if (libPathCache.items !== lib.items || libPathCache.len !== lib.items.length) {
    libPathCache = { items: lib.items, len: lib.items.length, set: new Set(lib.items.map(t => t.path)) };
  }
  return libPathCache.set;
}
function libPathUnder(path, folder) {
  const root = String(folder || '').replace(/[\\/]+$/, '');
  return !!root && (path.startsWith(root + '/') || path.startsWith(root + '\\'));
}
function libTrackMissing(t) {
  if (t.downloaded === false) return true;
  if (lib.scanning || lib.loading || lib.partial || !lib.items.length) return false;
  const path = String(t.path || '');
  if (!libFolders().some(f => libPathUnder(path, f))) return false;
  // A folder the scan skipped (unplugged, offline) did not lose its songs.
  if ((lib.skippedFolders || []).some(f => libPathUnder(path, f))) return false;
  return !libPathSet().has(path);
}

function libPlaylistHeaderHtml(playlist) {
  const cover = playlist.cover
    ? `<img src="${escHtml(playlist.cover)}" alt="" draggable="false">`
    : `<span class="pl-cover-ph">${LIB_NOTE_SVG}</span>`;
  const duration = playlist.tracks.reduce((sum, track) => sum + (track.duration_s || 0), 0);
  const missing = playlist.tracks.filter(libTrackMissing).length;
  const missingOnly = lib.missingOnly === playlist.id;
  // "48 not downloaded" lists those songs; pressed again, the whole playlist.
  const missingBtn = missing || missingOnly
    ? `<button type="button" class="pl-missing-btn" data-onclick="togglePlaylistMissing()" aria-pressed="${missingOnly}" title="${missingOnly ? 'Show every song' : 'Show only these songs'}">${escHtml(missingOnly ? `${missing} not downloaded — show all` : `${missing} not downloaded`)}</button>`
    : '';
  const meta = [escHtml(plural(playlist.tracks.length, 'track')), missingBtn, escHtml(libDuration(duration))].filter(Boolean);
  return `<button type="button" class="pl-back" data-onclick="playerBack()">${LIB_BACK_SVG}Playlists</button>
    <div class="pl-detail-head">
      <div class="pl-cover ${playlist.cover ? 'has-cover' : ''} pl-detail-cover">${cover}</div>
      <div class="pl-detail-info">
        <span class="pl-detail-kind">${playlist.smart ? 'Smart playlist' : playlist.file ? 'Playlist from a file' : 'Playlist'}</span>
        <h2 class="pl-detail-title">${escHtml(playlist.name)}</h2>
        ${playlist.description ? `<div class="pl-playlist-description">${escHtml(playlist.description)}</div>` : ''}
        ${playlist.smart ? `<div class="pl-playlist-description pl-smart-rules" title="Kept up to date from your library and what you play">${escHtml(playlist.smart_summary || '')}</div>` : ''}
        ${playlist.file ? `<div class="pl-playlist-description">${escHtml(playlist.path)}${playlist.missing ? ` · ${escHtml(plural(playlist.missing, 'song'))} not found` : ''}</div>` : ''}
        <div class="pl-detail-meta">${meta.join('<span aria-hidden="true"> · </span>')}</div>
        <div class="pl-detail-actions">
          <button data-player class="pt-btn primary" type="button" data-play-player-playlist="${escHtml(playlist.id)}">${LIB_PLAY_SVG}Play</button>
          <button data-player class="pt-btn" type="button" data-shuffle-player-playlist="${escHtml(playlist.id)}">${LIB_SHUFFLE_SVG}Shuffle</button>
          ${missing ? `<button class="pt-btn" type="button" data-download-player-playlist="${escHtml(playlist.id)}" title="Download the songs that are not in your library">${LIB_DOWNLOAD_SVG}Download missing</button>` : ''}
          ${playlist.file ? `<button class="pt-btn" type="button" data-save-file-playlist="${escHtml(playlist.id)}">Save as playlist</button>` : libShareButton('playlist', playlist.id)}
          <button class="pt-btn pl-more-btn" type="button" data-group-menu="playlist" data-group-key="${escHtml(playlist.id)}" aria-haspopup="menu" aria-label="More" title="${playlist.file ? 'More' : "More: edit, export and the playlist's other actions"}">${LIB_MORE_SVG}</button>
        </div>
      </div>
    </div>`;
}

// Shows only the open playlist's songs that are not downloaded, or all of
// them again. Kept per playlist: opening another one shows it whole.
function togglePlaylistMissing() {
  lib.missingOnly = lib.missingOnly === lib.playlist ? null : lib.playlist;
  filterPlayerLibrary();
}

// Share on an album or a playlist page (menus.js groupShareItems).
const LIB_SHARE_SVG = '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M4 12v8a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-8"/><polyline points="16 6 12 2 8 6"/><line x1="12" y1="2" x2="12" y2="15"/></svg>';
function libShareButton(kind, key) {
  return `<button class="pt-btn pl-share-btn" type="button" data-group-share="${kind}" data-group-key="${escHtml(key)}" aria-haspopup="menu" aria-label="Share" title="Share">${LIB_SHARE_SVG}Share</button>`;
}

function libDetailActions(kind, key) {
  return `<div class="pl-detail-actions">
    <button data-player class="pt-btn primary" type="button" data-play-${kind}="${escHtml(key)}">${LIB_PLAY_SVG}Play</button>
    <button data-player class="pt-btn" type="button" data-shuffle-${kind}="${escHtml(key)}">${LIB_SHUFFLE_SVG}Shuffle</button>
    ${kind === 'album' ? libShareButton(kind, key) : ''}
    <button class="pt-btn pl-more-btn" type="button" data-group-menu="${kind}" data-group-key="${escHtml(key)}" aria-haspopup="menu" aria-label="More" title="More">${LIB_MORE_SVG}</button>
  </div>`;
}

function libAlbumArtistNames(a) {
  const t = a.tracks[0] || {};
  return t.album_artist_names && t.album_artist_names.length ? t.album_artist_names : [a.artist];
}

// How many songs an album lacks, by its track numbers and, for a single-disc
// album, the song count its tags give: Home's rule (core/personal_home.py
// incomplete_albums).
function libAlbumMissing(tracks) {
  if (!(tracks[0]?.album || '').trim()) return 0;
  const discs = new Map();
  let total = 0;
  for (const t of tracks) {
    if (!t.track) continue;
    const disc = t.disc || 1;
    if (!discs.has(disc)) discs.set(disc, new Set());
    discs.get(disc).add(t.track);
    total = Math.max(total, t.track_total || 0);
  }
  const all = [...discs.values()];
  const present = all.reduce((n, numbers) => n + numbers.size, 0);
  let expected = all.reduce((n, numbers) => n + Math.max(...numbers), 0);
  if (discs.size === 1 && discs.has(1)) expected = Math.max(expected, total);
  return present >= 2 && expected > present ? expected - present : 0;
}

// The line under an album's buttons when songs of it are missing.
function libAlbumMissingHtml(a) {
  const n = window.pywebview?.api?.find_missing_album_songs ? libAlbumMissing(a.tracks) : 0;
  if (!n) return '';
  return `<div class="pl-detail-missing"><span>${plural(n, 'song')} missing</span>
    <button class="pt-btn" type="button" data-path="${escHtml(a.tracks[0].path)}" data-onclick="downloadMissingAlbumSongs(this, this.dataset.path)">Download</button></div>`;
}

function libAlbumHeaderHtml(a) {
  const back = lib.artist ? 'Artist' : 'Albums';
  const meta = [a.year, plural(a.tracks.length, 'track'), libDuration(a.duration), [...a.formats].join(' / ')].filter(Boolean);
  return `<button type="button" class="pl-back" data-onclick="playerBack()">${LIB_BACK_SVG}${back}</button>
    <div class="pl-detail-head">
      ${libCoverHtml(a.tracks[0]?.path, 400, 'pl-detail-cover')}
      <div class="pl-detail-info">
        <span class="pl-detail-kind">Album</span>
        <h2 class="pl-detail-title">${escHtml(a.title)}</h2>
        <div class="pl-detail-artists">${libAlbumArtistNames(a).map(n =>
          `<button type="button" class="pl-detail-artist" data-artist-link="${escHtml(libArtistKey(n))}">${escHtml(n)}</button>`).join(', ')}</div>
        <div class="pl-detail-meta">${meta.map(escHtml).join('<span aria-hidden="true"> · </span>')}</div>
        ${libDetailActions('album', a.key)}
        ${libAlbumMissingHtml(a)}
      </div>
    </div>`;
}

const LIB_PLAYS = t => parseInt(t.plays ?? t.playcount ?? t.playCount ?? t.plays_count ?? '0', 10) || 0;

// The artist's newest release: their own albums first, a guest spot only
// when they have none.
function libLatestAlbum(albums) {
  const newest = list => list.slice().sort((x, y) => String(y.year || '').localeCompare(String(x.year || '')))[0];
  return newest(albums.filter(al => libAlbumIsBy(al, lib.artist))) || newest(albums);
}

// A single or an EP: three songs or fewer, or named so.
function libIsSingle(album) {
  return album.tracks.length <= 3 || /(?:^|[\s(\[-])(single|ep)(?:$|[\s)\]])/i.test(album.title || '');
}

// The artists most often credited next to this one in the library.
function libSimilarArtists(key, allArtists) {
  const score = new Map();
  for (const t of libArtistTracks(key)) {
    for (const name of libCredited(t)) {
      const k = name.toLowerCase();
      if (k !== key) score.set(k, (score.get(k) || 0) + 1);
    }
  }
  return allArtists.filter(a => score.has(a.key)).sort((x, y) => score.get(y.key) - score.get(x.key)).slice(0, 12);
}

// The most common genre of an album's songs ('' when none is tagged).
function libAlbumGenre(album) {
  const count = new Map();
  for (const t of album.tracks) {
    for (const g of String(t.genre || '').split(/[;,/]/)) {
      const k = g.trim().toLowerCase();
      if (k) count.set(k, (count.get(k) || 0) + 1);
    }
  }
  let best = '', n = 0;
  for (const [k, c] of count) if (c > n) { best = k; n = c; }
  return best;
}

// What shows under an album's songs, all from the Library: the artist's
// other albums (newest first), the playlists holding any of its songs, and
// other artists' albums in its genre.
function libAlbumRelated(album, allAlbums, playlists, max = 12) {
  const owners = libAlbumOwners(album);
  const newest = list => list.slice().sort((x, y) => String(y.year || '').localeCompare(String(x.year || '')));
  const moreBy = newest(allAlbums.filter(a => a.key !== album.key && owners.some(k => libAlbumIsBy(a, k)))).slice(0, max);
  const paths = new Set(album.tracks.map(t => t.path).filter(Boolean));
  const featured = (playlists || []).filter(p => (p.tracks || []).some(t => paths.has(t.path))).slice(0, max);
  const genre = libAlbumGenre(album);
  const similar = !genre ? [] : allAlbums.filter(a => a.key !== album.key
    && !libAlbumOwners(a).some(k => owners.includes(k))
    && libAlbumGenre(a) === genre).slice(0, max);
  return { moreBy, featured, similar };
}

function libAlbumShelvesHtml(album, allAlbums) {
  const { moreBy, featured, similar } = libAlbumRelated(album, allAlbums, lib.playlists);
  const artist = libAlbumArtistNames(album)[0] || album.artist || '';
  return libShelfHtml(`More by ${artist}`, moreBy.map(libAlbumCardHtml))
    + libShelfHtml('Featured on your playlists', featured.map(libPlaylistCardHtml))
    + libShelfHtml('You might also like', similar.map(libAlbumCardHtml));
}

// A titled row of cards that scrolls sideways.
// An artist's albums, each with its cover beside its songs: a click on a
// song plays the album from there (js/menus.js, data-disco-song).
function libDiscographyHtml(albums, singles) {
  const block = (heading, list) => list.length ? `<section class="pl-disco">
      <h3 class="pl-sec-title">${escHtml(heading)}</h3>
      ${list.map(al => `<article class="pl-disco-album">
        <div class="pl-disco-side">
          <button type="button" class="pl-disco-cover" data-album="${escHtml(al.key)}" aria-label="Open ${escHtml(al.title)}">${libCoverHtml(al.tracks[0]?.path, 320)}</button>
        </div>
        <div class="pl-disco-main">
          <div class="pl-disco-head">
            <div class="pl-disco-titles">
              <button type="button" class="pl-disco-title" data-album="${escHtml(al.key)}">${escHtml(al.title)}</button>
              <span class="pl-disco-meta">${escHtml([al.year && String(al.year).slice(0, 4), plural(al.tracks.length, 'song'), libDuration(al.duration)].filter(Boolean).join(' · '))}</span>
            </div>
            <button type="button" data-player class="pl-round" data-shuffle-album="${escHtml(al.key)}" aria-label="Shuffle ${escHtml(al.title)}" title="Shuffle">${LIB_SHUFFLE_SVG}</button>
            <button type="button" data-player class="pl-round primary" data-play-album="${escHtml(al.key)}" aria-label="Play ${escHtml(al.title)}" title="Play">${LIB_PLAY_SVG}</button>
            <button type="button" class="pl-round" data-group-menu="album" data-group-key="${escHtml(al.key)}" aria-haspopup="menu" aria-label="More for ${escHtml(al.title)}" title="More">${LIB_MORE_SVG}</button>
          </div>
          <div class="pl-disco-songs" role="list">${al.tracks.map((t, i) => `
            <div class="pl-disco-song" role="listitem" tabindex="0" data-activate data-disco-song="${escHtml(al.key)}" data-n="${i}" data-p="${escHtml(t.path)}" title="${playerOff() ? '' : 'Play '}${escHtml(t.title)}">
              <span class="pl-disco-n">${t.track || i + 1}</span>
              <span class="pl-disco-t">${escHtml(t.title)}${t.artist && t.artist !== al.artist ? `<span class="pl-disco-a"> · ${escHtml(t.artist)}</span>` : ''}</span>
              <span class="pl-disco-d">${t.duration_s ? fmtTime(t.duration_s) : ''}</span>
              <button type="button" class="pl-top-more" data-disco-menu="${escHtml(al.key)}" data-n="${i}" aria-haspopup="menu" aria-label="More for ${escHtml(t.title)}" title="More">${LIB_MORE_SVG}</button>
            </div>`).join('')}
          </div>
        </div>
      </article>`).join('')}
    </section>` : '';
  return `<div class="pl-discography">${block('Albums', albums)}${block('Singles & EPs', singles)}</div>`;
}

function libShelfHtml(title, cards, extra = '') {
  if (!cards.length) return '';
  return `<section class="pl-shelf ${extra}">
      <h3 class="pl-sec-title">${escHtml(title)}</h3>
      <div class="pl-shelf-row" role="list">${cards.join('')}</div>
    </section>`;
}

// Top songs by play count when the files carry one; otherwise the newest
// release's tracks lead, in album order.
function libArtistTopSongs(key, albums) {
  const tracks = libArtistTracks(key).filter(t => t.downloaded !== false);
  if (tracks.some(t => LIB_PLAYS(t) > 0)) {
    return { ranked: true, tracks: tracks.slice().sort((x, y) => LIB_PLAYS(y) - LIB_PLAYS(x)).slice(0, 9) };
  }
  const order = albums.slice().sort((x, y) => String(y.year || '').localeCompare(String(x.year || '')));
  const rank = new Map(order.map((al, i) => [al.key, i]));
  const sorted = tracks.slice().sort((x, y) => (rank.get(libAlbumKey(x)) ?? 99) - (rank.get(libAlbumKey(y)) ?? 99));
  return { ranked: false, tracks: sorted.slice(0, 9) };
}

function libArtistHeaderHtml(a, albums) {
  const meta = [plural(albums.length, 'album'), plural(a.tracks.length, 'track'), libDuration(a.duration)].filter(Boolean);
  const heroPath = (albums[0]?.tracks[0] || a.tracks[0])?.path;
  const latest = libLatestAlbum(albums);
  const top = libArtistTopSongs(a.key, albums);
  lib.artistTop = top.tracks;
  const latestHtml = latest ? `<section class="pl-artist-sec">
      <h3 class="pl-sec-title">Latest Release</h3>
      <div class="pl-latest" role="button" tabindex="0" data-activate data-album="${escHtml(latest.key)}" title="${escHtml(latest.title)}">
        ${libCoverHtml(latest.tracks[0]?.path, 400, 'pl-latest-cover')}
        <div class="pl-latest-info">
          ${latest.year ? `<span class="pl-latest-date">${escHtml(String(latest.year))}</span>` : ''}
          <span class="pl-latest-title">${escHtml(latest.title)}</span>
          <span class="pl-latest-meta">${escHtml(plural(latest.tracks.length, 'track'))}</span>
        </div>
      </div>
    </section>` : '';
  const topHtml = top.tracks.length ? `<section class="pl-artist-sec">
      <h3 class="pl-sec-title"><button type="button" class="pl-sec-link" data-artist-songs="${escHtml(a.name)}" title="All songs">${top.ranked ? 'Top Songs' : 'Songs'}<span aria-hidden="true"> ›</span></button></h3>
      <div class="pl-top-list" role="list">${top.tracks.map((t, i) => `
        <div class="pl-top-row" role="listitem" tabindex="0" data-activate data-artist-top="${i}" title="${playerOff() ? '' : 'Play '}${escHtml(t.title)}">
          ${libCoverHtml(t.path, 120, 'pl-top-cover')}
          <div class="pl-top-info"><span class="pl-top-t">${escHtml(t.title)}</span><span class="pl-top-a">${escHtml([t.album, t.year].filter(Boolean).join(' · '))}</span></div>
          <span class="pl-top-dur">${t.duration_s ? fmtTime(t.duration_s) : ''}</span>
          <button type="button" class="pl-top-more" data-top-menu="${i}" aria-haspopup="menu" aria-label="More for ${escHtml(t.title)}" title="More">${LIB_MORE_SVG}</button>
        </div>`).join('')}
      </div>
    </section>` : '';
  return `<div class="pl-artist-hero">
      ${libCoverHtml(heroPath, 400, 'pl-artist-hero-bg', a.name)}
      <button type="button" class="pl-hero-back" data-onclick="playerBack()" aria-label="Back to artists" title="Artists">${LIB_BACK_SVG}</button>
      <div class="pl-artist-hero-body">
        <h2 class="pl-artist-name">${escHtml(a.name)}</h2>
        <div class="pl-artist-meta">${meta.map(escHtml).join('<span aria-hidden="true"> · </span>')}</div>
        <div class="pl-artist-actions">
          <button type="button" data-player class="pl-round" data-shuffle-artist="${escHtml(a.key)}" aria-label="Shuffle ${escHtml(a.name)}" title="Shuffle">${LIB_SHUFFLE_SVG}</button>
          <button type="button" data-player class="pl-round primary" data-play-artist="${escHtml(a.key)}" aria-label="Play ${escHtml(a.name)}" title="Play">${LIB_PLAY_SVG}</button>
          <button type="button" class="pl-round" data-group-menu="artist" data-group-key="${escHtml(a.key)}" aria-haspopup="menu" aria-label="More for ${escHtml(a.name)}" title="More">${LIB_MORE_SVG}</button>
        </div>
      </div>
    </div>
    ${latestHtml || topHtml ? `<div class="pl-artist-cols">${latestHtml}${topHtml}</div>` : ''}`;
}

// A row's Quality cell: what is inside the file (ALAC, not M4A) and how
// good it is — bit depth/sample rate for lossless audio ("24/96"), the
// bitrate for lossy ("256 kbps"). Rows read before quality was kept, and
// songs not downloaded, show the format alone.
function libQuality(t) {
  const codec = t.codec || t.format || '';
  const khz = t.sample_rate ? +(t.sample_rate / 1000).toFixed(1) : 0;
  let detail = '';
  if (t.lossless && khz) detail = t.bit_depth ? `${t.bit_depth}/${khz}` : `${khz} kHz`;
  else if (!t.lossless && t.bitrate) detail = `${t.bitrate} kbps`;
  const parts = [codec];
  if (t.lossless && t.bit_depth) parts.push(`${t.bit_depth}-bit`);
  if (khz) parts.push(`${khz} kHz`);
  if (t.bitrate) parts.push(`${t.bitrate} kbps`);
  return { codec, detail, title: codec ? parts.join(' · ') : '' };
}

function libQualityHtml(t) {
  const q = libQuality(t);
  if (!q.codec) return '';
  return `<span class="pl-codec">${escHtml(q.codec)}</span>`
    + (q.detail ? `<span class="pl-q">${escHtml(q.detail)}</span>` : '');
}

function libRowHtml(t, i) {
  const inAlbum = !!lib.album;
  const art = inAlbum ? (t.artist && t.artist !== libArtistOf(t) ? t.artist : '') : [t.artist, t.album].filter(Boolean).join(' — ');
  const num = inAlbum && t.track ? t.track
    : lib.playlistFiltered ? (lib.playlistPos?.get(t.path) ?? i) + 1 : i + 1;
  // A smart playlist's songs follow its rules: no moving or removing them.
  const smartOpen = lib.tab === 'playlists' && !!lib.playlist && libOpenPlaylistIsSmart();
  const rowAction = lib.tab === 'playlists' && lib.playlist && !smartOpen
    ? `<span class="pl-row-actions${lib.playlistFiltered ? ' is-filtered' : ''}">
        <button type="button" class="pl-row-action" data-move-player-track="${i},-1" ${i === 0 || lib.playlistFiltered ? 'disabled' : ''} aria-label="Move ${escHtml(t.title)} up" title="Move up">↑</button>
        <button type="button" class="pl-row-action" data-move-player-track="${i},1" ${i === lib.view.length - 1 || lib.playlistFiltered ? 'disabled' : ''} aria-label="Move ${escHtml(t.title)} down" title="Move down">↓</button>
        <button type="button" class="pl-row-action" data-remove-player-track="${i}" aria-label="Remove ${escHtml(t.title)} from playlist" title="Remove from playlist">−</button>
      </span>`
    : `<button type="button" class="pl-row-action" data-add-player-track="${i}" aria-haspopup="menu" aria-label="Add ${escHtml(t.title)} to a playlist" title="Add to a playlist">+</button>`;
  const more = `<button type="button" class="pl-row-action pl-row-more" data-track-menu="${i}" aria-haspopup="menu" aria-label="More for ${escHtml(t.title)}" title="More">${LIB_MORE_SVG}</button>`;
  const remote = libTrackMissing(t);
  const badge = remote ? '<span class="pl-not-downloaded" title="Not in your library yet: download it and it plays from here">Not downloaded</span>' : '';
  const download = remote && lib.tab === 'playlists' && lib.playlist
    ? `<button type="button" class="pl-row-action pl-row-download" data-download-player-track="${i}" aria-label="Download ${escHtml(t.title)}" title="Download">${LIB_DOWNLOAD_SVG}</button>`
    : '';
  return `<div class="pl-row ${remote ? 'is-remote' : ''}" role="listitem" tabindex="0" data-activate data-i="${i}" data-p="${remote ? '' : escHtml(t.path)}" data-size="0">
    <div class="pl-num"><span class="n">${num}</span><span class="pi" data-player aria-hidden="true">${LIB_PLAY_SVG}</span><span class="eq" aria-hidden="true"><i></i><i></i><i></i></span></div>
    <div class="pl-thumb"><img alt="" draggable="false"></div>
    <div class="pl-main"><div class="pl-main-info"><div class="pl-t">${escHtml(t.title)}${badge}</div>${art ? `<div class="pl-a">${escHtml(art)}</div>` : ''}</div>${download}${rowAction}${more}</div>
    <div class="pl-dur">${t.duration_s ? fmtTime(t.duration_s) : ''}</div>
    <div class="pl-fmt" title="${escHtml(libQuality(t).title)}">${libQualityHtml(t)}</div>
    <div class="pl-c-artist m-only">${escHtml(t.artist || '')}</div>
    <div class="pl-c-album m-only">${escHtml(t.album || '')}</div>
    <div class="pl-c-year m-only">${escHtml(String(t.year || '').slice(0, 4))}</div>
    <div class="pl-c-added m-only">${t.added ? escHtml(libAddedDate(t.added)) : ''}</div>
  </div>`;
}

const libMonthFmt = new Intl.DateTimeFormat(undefined, { month: 'long', year: 'numeric' });
// "This Month", "Last Month", then the month's name and year.
function libMonthLabel(seconds) {
  const d = new Date(seconds * 1000), now = new Date();
  const ago = (now.getFullYear() - d.getFullYear()) * 12 + now.getMonth() - d.getMonth();
  if (ago <= 0) return 'This Month';
  if (ago === 1) return 'Last Month';
  const s = libMonthFmt.format(d);
  return s.charAt(0).toUpperCase() + s.slice(1);
}
const libAddedFmt = new Intl.DateTimeFormat(undefined, { day: 'numeric', month: 'short', year: 'numeric' });
function libAddedDate(seconds) {
  try { return libAddedFmt.format(new Date(seconds * 1000)); } catch (e) { return ''; }
}

function renderPlayerRows() {
  const list = $('player-list');
  list.innerHTML = lib.view.slice(0, lib.shown).map(libRowHtml).join('')
    + (lib.shown < lib.view.length ? '<div id="player-sentinel" class="pl-more">Loading more…</div>' : '');
  libObserve(list);
  markPlayingRow();
}

function renderPlayerEmptyState() {
  const empty = $('player-empty');
  if (!empty) return;
  const show = !lib.loading && lib.view.length === 0 && !lib.cards && !lib.album && !lib.artist && !libLyricsShown();
  empty.classList.toggle('hidden', !show);
  if (!show) return;
  // A scan that ended with nothing (or never started) leaves no grey rows.
  $('player-list').querySelector('.skel-rows')?.remove();

  const title = empty.querySelector('.player-empty-title');
  const copy = empty.querySelector('.player-empty-copy');
  const action = empty.querySelector('.player-empty-action');
  action?.classList.add('hidden');
  if (lib.tab === 'playlists' && lib.playlist) {
    title.textContent = 'This playlist is empty';
    copy.textContent = 'Add tracks from Songs, Albums or Artists.';
    return;
  }
  if (lib.tab === 'playlists') {
    title.textContent = 'No playlists yet';
    copy.textContent = 'Create a playlist or import an M3U/M3U8 file above.';
    return;
  }
  if (lib.tab === 'favorites' && lib.items.length && !($('player-search')?.value || '').trim()) {
    title.textContent = 'No favorite songs yet';
    copy.textContent = 'Tap the star while a song plays, or choose Add to Favorites from a song’s menu.';
    return;
  }
  const query = ($('player-search')?.value || '').trim();
  if (query && lib.items.length) {
    title.textContent = 'Nothing matches';
    copy.textContent = 'Try a different title, artist, or album search.';
  } else if (lib.scan !== null && !lib.items.length) {
    title.textContent = 'No audio files found';
    copy.textContent = 'Choose a folder that contains music; the library is scanned again when you add it.';
    action?.classList.remove('hidden');
  } else {
    title.textContent = 'Choose a music folder';
    copy.textContent = 'Your tracks will appear here after the library is scanned.';
    action?.classList.remove('hidden');
  }
}

const LIB_CARD_PAGE = 120;
function libCardSentinel() {
  return lib.cardsShown < lib.cardHtml.length ? '<div id="player-grid-sentinel" class="pl-more">Loading more…</div>' : '';
}
function libAppendCards() {
  const grid = $('player-grid');
  grid.querySelector('#player-grid-sentinel')?.remove();
  const from = lib.cardsShown;
  lib.cardsShown = Math.min(lib.cardHtml.length, from + LIB_CARD_PAGE);
  grid.insertAdjacentHTML('beforeend', lib.cardHtml.slice(from, lib.cardsShown).join('') + libCardSentinel());
  libObserve(grid);
}

// "Play all" on a page of cards is worked out when pressed.
function libPlayAll() {
  if (typeof lib.playAll === 'function') lib.playAll = lib.playAll();
  return lib.playAll || [];
}

function libAppendRows() {
  const list = $('player-list');
  const from = list.querySelectorAll('.pl-row').length;
  const to = Math.min(lib.view.length, from + LIB_PAGE);
  list.querySelector('#player-sentinel')?.remove();
  list.querySelector('.skel-rows')?.remove();
  list.insertAdjacentHTML('beforeend', lib.view.slice(from, to).map((t, k) => libRowHtml(t, from + k)).join('')
    + (to < lib.view.length ? '<div id="player-sentinel" class="pl-more">Loading more…</div>' : ''));
  lib.shown = to;
  libObserve(list);
  markPlayingRow();
}

// Thumbnails and "load more" are driven by what scrolls into view.
const libIO = typeof IntersectionObserver === 'function' ? new IntersectionObserver(entries => {
  entries.forEach(en => {
    if (!en.isIntersecting) return;
    const el = en.target;
    if (el.id === 'player-sentinel') { libIO.unobserve(el); libAppendRows(); return; }
    if (el.id === 'player-grid-sentinel') { libIO.unobserve(el); libAppendCards(); return; }
    libIO.unobserve(el);
    libLoadThumb(el);
  });
}, { rootMargin: '300px' }) : null;

// The observer's margin does not reach past the box the list scrolls in, so
// a fast scroll ran into a false end at every page of rows: the next page is
// added while its place is still well below the screen.
const LIB_AHEAD = 6000;
function libLoadAhead() {
  const s = $('player-sentinel') || $('player-grid-sentinel');
  if (!s?.offsetParent || s.getBoundingClientRect().top > innerHeight + LIB_AHEAD) return;
  if (s.id === 'player-sentinel') libAppendRows(); else libAppendCards();
}
document.addEventListener('scroll', libLoadAhead, { capture: true, passive: true });

function libObserve(root) {
  const targets = root.querySelectorAll('.pl-row:not([data-th]), .pl-cover:not([data-th])');
  if (!libIO) { targets.forEach(libLoadThumb); return; }
  targets.forEach(r => libIO.observe(r));
  const s = root.querySelector('#player-sentinel, #player-grid-sentinel');
  if (s) libIO.observe(s);
}

// Re-rendering a grid (search, tab switch) must not ask the backend again
// for covers it has already sent.
const libThumbCache = new Map();
const libThumbQueue = [];
let libThumbPumpQueued = false;
function libLoadThumb(el) {
  el.dataset.th = '1';
  if (el.dataset.photo) libLoadPhoto(el);
  if (!el.dataset.p) return;
  const key = `${el.dataset.p}\u0000${el.dataset.size || 0}`;
  if (libThumbCache.has(key)) { libShowThumb(el, libThumbCache.get(key)); return; }
  libThumbQueue.push(el);
  if (!libThumbPumpQueued) {
    libThumbPumpQueued = true;
    setTimeout(() => { libThumbPumpQueued = false; libPumpThumbs(); }, 0);
  }
}
function libShowThumb(el, url) {
  const img = el.querySelector('img');
  if (!url || !img) return;
  el._libCover = url; // the fallback if an artist photo fails to load
  if (el.classList.contains('has-photo')) return; // the artist's photo is already up
  img.src = url;
  el.classList.add('has-cover');
}

// Artists' own photos — the ones the text search shows — asked for only
// for the cards in view, a dozen names a call and one call at a time: the
// backend searches the ones it has not stored, and a library can have
// thousands of artists.
const libPhotoCache = new Map(); // name → URL, '' = none found
const libPhotoQueue = [];
let libPhotoBusy = false;
function libLoadPhoto(el) {
  const name = el.dataset.photo;
  if (libPhotoCache.has(name)) { libShowPhoto(el, libPhotoCache.get(name)); return; }
  libPhotoQueue.push(el);
  libPumpPhotos();
}
function libShowPhoto(el, url) {
  const img = el.querySelector('img');
  if (!url || !img) return;
  el.classList.add('has-cover', 'has-photo');
  img.onerror = () => { // an image that no longer loads: back to the album cover
    img.onerror = null;
    el.classList.remove('has-photo');
    if (el._libCover) img.src = el._libCover;
    else { img.removeAttribute('src'); el.classList.remove('has-cover'); }
  };
  img.src = url;
}
async function libPumpPhotos() {
  const api = window.pywebview?.api;
  if (libPhotoBusy || !api?.get_artist_photos) return;
  const batch = [];
  const names = new Set();
  while (names.size < 12 && libPhotoQueue.length) {
    const el = libPhotoQueue.pop();
    if (!el.isConnected) continue;
    const name = el.dataset.photo;
    if (libPhotoCache.has(name)) { libShowPhoto(el, libPhotoCache.get(name)); continue; }
    if (!libThumbNear(el)) { delete el.dataset.th; libIO?.observe(el); continue; } // ask again when it comes back
    batch.push(el);
    names.add(name);
  }
  if (!batch.length) return;
  libPhotoBusy = true;
  try {
    const urls = (await api.get_artist_photos([...names])) || {};
    names.forEach(n => libPhotoCache.set(n, urls[n] || ''));
    batch.forEach(el => { if (el.isConnected) libShowPhoto(el, libPhotoCache.get(el.dataset.photo)); });
  } catch (e) { /* the album cover stays */ }
  libPhotoBusy = false;
  libPumpPhotos();
}
// Covers are asked for in batches the backend reads side by side, the rows
// seen last first: scrolling fast through a long list should not leave the
// screen waiting on covers for rows already scrolled past.
function libThumbNear(el) {
  if (!el.isConnected) return false;
  const r = el.getBoundingClientRect();
  return r.bottom > -600 && r.top < innerHeight + 600;
}
async function libPumpThumbs() {
  const api = window.pywebview?.api;
  while (lib.thumbBusy < 2 && libThumbQueue.length) {
    const batch = [];
    while (batch.length < 24 && libThumbQueue.length) {
      const el = libThumbQueue.pop();
      if (libThumbNear(el)) batch.push(el);
      else if (el.isConnected) { delete el.dataset.th; libIO?.observe(el); } // ask again when it comes back
    }
    if (!batch.length) break;
    lib.thumbBusy++;
    (async () => {
      const size = Number(batch[0].dataset.size) || 0;
      const sameSize = batch.every(el => (Number(el.dataset.size) || 0) === size);
      try {
        let urls = {};
        if (sameSize && api?.get_track_thumbs) {
          urls = (await api.get_track_thumbs([...new Set(batch.map(el => el.dataset.p))], size)) || {};
        } else {
          await Promise.all(batch.map(async el => {
            urls[el.dataset.p] = await api?.get_track_thumb?.(el.dataset.p, Number(el.dataset.size) || 0);
          }));
        }
        batch.forEach(el => {
          const url = urls[el.dataset.p] || '';
          libThumbCache.set(`${el.dataset.p}\u0000${el.dataset.size || 0}`, url);
          if (el.isConnected) libShowThumb(el, url);
        });
      } catch (e) { /* a missing cover is fine */ }
      lib.thumbBusy--;
      libPumpThumbs();
    })();
  }
}

function libQueueItems(tracks) {
  return tracks.map(t => ({ path: t.path, title: t.title, artist: t.artist, album: t.album }));
}

function playFromLibrary(index, shuffle) {
  const tracks = lib.view.length ? lib.view : libPlayAll();
  const chosen = tracks[index];
  if (chosen && libTrackMissing(chosen)) {
    toastMgr.info('This song is not downloaded yet.');
    return;
  }
  // A playlist can list songs that are not downloaded: the queue skips
  // them, so the clicked song's place is counted among the playable ones.
  const playable = tracks.filter(t => !libTrackMissing(t));
  const at = Math.max(0, playable.indexOf(chosen));
  if (playable.length) startPlayback(libQueueItems(playable), at, shuffle, false);
}

// The toolbar's "Play all" / "Shuffle": every playable song on the page,
// skipping the ones not downloaded wherever they sit in the list.
function playAllFromLibrary(shuffle) {
  const tracks = lib.view.length ? lib.view : libPlayAll();
  const playable = tracks.filter(t => !libTrackMissing(t));
  if (playable.length) startPlayback(libQueueItems(playable), 0, !!shuffle, false);
  else if (tracks.length) toastMgr.info('None of these songs is downloaded yet.');
}

// An artist plays album by album, each in track order: their own albums
// whole, then the tracks they appear on elsewhere.
function libArtistTracks(key) {
  const { own, guest } = libAlbumsOf(libAll().albums, key);
  return [...own.flatMap(a => a.tracks), ...guest.flatMap(a => a.tracks.filter(t => libCredits(t, key)))];
}

function playLibraryGroup(kind, key, shuffle) {
  let tracks = [];
  let context = null;
  if (kind === 'album') {
    const album = libAll().albums.find(a => a.key === key);
    tracks = album?.tracks || [];
    if (album) context = { label: album.title, kind: 'album', id: album.key };
  } else {
    tracks = libArtistTracks(key);
    const artist = libAll().artists.find(a => a.key === key);
    if (artist) context = { label: artist.name, kind: 'artist', id: artist.key };
  }
  if (tracks.length) startPlayback(libQueueItems(tracks), 0, !!shuffle, false, context);
}

// ── Smart playlists (api_mixins/player_playlists.py, core/smart_playlists.py) ─
// The playlist editor's rule section: a smart playlist's songs are chosen by
// rules on the library and what you have played, and kept up to date.
let smartOptions = null;
let smartPreviewTimer = 0;
let smartPreviewSeq = 0;

// True when the open playlist's songs cannot be moved or removed: a smart
// one, or one read from an M3U file.
// Asked for every row drawn: it does not build the file playlists' songs.
function libOpenPlaylistIsSmart() {
  return !!(lib.playlists.find(p => p.id === lib.playlist)?.smart
    || lib.filePlaylists?.some(p => p.id === lib.playlist));
}

function newSmartPlaylist() {
  if (!enterLibrary()) return;
  setPlayerTab('playlists');
  openPlayerPlaylistEditor(undefined, undefined, { smart: true });
}

async function loadSmartOptions() {
  if (smartOptions) return smartOptions;
  const res = await apiSafe(window.pywebview?.api?.get_smart_playlist_options?.());
  if (res && res.status === 'ok') smartOptions = res;
  return smartOptions;
}

function smartFieldOf(id) {
  return smartOptions?.fields.find(f => f.id === id) || smartOptions?.fields[0];
}

function smartRuleHtml(rule) {
  const field = smartFieldOf(rule.field);
  const ops = smartOptions.operators[field.kind] || [];
  const fieldSelect = `<select data-smart="field" aria-label="Rule">${smartOptions.fields.map(f =>
    `<option value="${escHtml(f.id)}"${f.id === field.id ? ' selected' : ''}>${escHtml(f.label)}</option>`).join('')}</select>`;
  const opSelect = `<select data-smart="op" aria-label="Condition">${ops.map(o =>
    `<option value="${escHtml(o.id)}"${o.id === rule.op ? ' selected' : ''}>${escHtml(o.label)}</option>`).join('')}</select>`;
  let value;
  if (field.kind === 'bool') {
    const on = rule.value !== false;
    value = `<select data-smart="value" aria-label="Value"><option value="true"${on ? ' selected' : ''}>yes</option><option value="false"${on ? '' : ' selected'}>no</option></select>`;
  } else if (field.kind === 'text') {
    value = `<input type="text" data-smart="value" aria-label="Value" maxlength="200" value="${escHtml(rule.value ?? '')}">`;
  } else {
    const unit = field.kind === 'days' ? 'days' : 'Value';
    value = `<input type="number" data-smart="value" aria-label="${unit}" min="0" step="1" value="${escHtml(String(rule.value ?? 0))}" placeholder="${unit}">`;
  }
  return `<div class="smart-rule">${fieldSelect}${opSelect}${value}<button type="button" class="smart-rule-remove" data-smart-remove aria-label="Remove this rule" title="Remove rule">×</button></div>`;
}

function renderSmartRules(spec) {
  $('smart-match').value = spec.match === 'any' ? 'any' : 'all';
  $('smart-sort').value = spec.sort || 'plays';
  $('smart-limit').value = spec.limit || 50;
  $('smart-rules').innerHTML = (spec.rules || []).map(smartRuleHtml).join('');
  updateSmartAddButton();
  smartRulesChanged();
}

function readSmartSpec() {
  const rules = [...document.querySelectorAll('#smart-rules .smart-rule')].map(row => {
    const field = row.querySelector('[data-smart="field"]').value;
    const kind = smartFieldOf(field)?.kind;
    const raw = row.querySelector('[data-smart="value"]').value;
    const value = kind === 'bool' ? raw === 'true' : kind === 'text' ? raw : Number(raw);
    return { field, op: row.querySelector('[data-smart="op"]').value, value };
  });
  return {
    match: $('smart-match').value,
    rules,
    sort: $('smart-sort').value,
    limit: Number($('smart-limit').value) || 50,
  };
}

function smartEditorOn() {
  return !$('player-playlist-smart-field').classList.contains('hidden') && $('player-playlist-smart-on').checked;
}

function smartEditorSnapshot() {
  if (!smartOptions || !$('player-playlist-smart-field') || $('player-playlist-smart-field').classList.contains('hidden')) return '';
  return smartEditorOn() ? JSON.stringify(readSmartSpec()) : 'off';
}

function updateSmartAddButton() {
  const count = document.querySelectorAll('#smart-rules .smart-rule').length;
  $('smart-add-rule').disabled = count >= (smartOptions?.max_rules || 12);
}

async function setupSmartEditor(current, smart) {
  const field = $('player-playlist-smart-field');
  field.classList.add('hidden');
  if (playerPlaylistEdit?.mode === 'import' || !(await loadSmartOptions())) return;
  $('smart-template').innerHTML = '<option value="">Your own rules</option>' + smartOptions.templates.map(t =>
    `<option value="${escHtml(t.id)}">${escHtml(t.name)}</option>`).join('');
  $('smart-sort').innerHTML = smartOptions.sorts.map(s =>
    `<option value="${escHtml(s.id)}">${escHtml(s.label)}</option>`).join('');
  $('smart-template-line').classList.toggle('hidden', !!current?.smart);
  $('smart-preview').textContent = '';
  const start = current?.smart || smartOptions.templates[0].spec;
  renderSmartRules(start);
  if (!current?.smart && smart) $('smart-template').value = smartOptions.templates[0].id;
  $('player-playlist-smart-on').checked = !!smart;
  $('player-playlist-smart').classList.toggle('hidden', !smart);
  field.classList.remove('hidden');
  if (smart && !current) {
    const first = smartOptions.templates[0];
    if (!$('player-playlist-name').value) $('player-playlist-name').value = first.name;
    if (!$('player-playlist-description').value) $('player-playlist-description').value = first.description;
  }
}

function toggleSmartPlaylistRules(on) {
  $('player-playlist-smart').classList.toggle('hidden', !on);
  if (on) smartRulesChanged();
}

function applySmartTemplate(id) {
  const template = smartOptions?.templates.find(t => t.id === id);
  if (!template) return;
  const names = new Set(smartOptions.templates.map(t => t.name));
  const descriptions = new Set(smartOptions.templates.map(t => t.description));
  // A name or description the user typed stays; a template's is replaced.
  const name = $('player-playlist-name').value.trim();
  if (!name || names.has(name)) $('player-playlist-name').value = template.name;
  const description = $('player-playlist-description').value.trim();
  if (!description || descriptions.has(description)) $('player-playlist-description').value = template.description;
  renderSmartRules(template.spec);
}

function addSmartRule() {
  const rules = $('smart-rules');
  if (rules.querySelectorAll('.smart-rule').length >= (smartOptions?.max_rules || 12)) return;
  rules.insertAdjacentHTML('beforeend', smartRuleHtml({ field: 'plays', op: 'at_least', value: 1 }));
  $('smart-template').value = '';
  updateSmartAddButton();
  smartRulesChanged();
}

function smartRulesChanged() {
  clearTimeout(smartPreviewTimer);
  smartPreviewTimer = setTimeout(previewSmartRules, 300);
}

async function previewSmartRules() {
  if (!smartEditorOn()) return;
  const seq = ++smartPreviewSeq;
  const res = await apiSafe(window.pywebview?.api?.preview_smart_playlist?.(readSmartSpec()));
  if (seq !== smartPreviewSeq) return;  // rules changed while it was asked
  const line = $('smart-preview');
  if (!res || res.status !== 'ok') {
    line.textContent = res?.error || '';
    return;
  }
  const sample = (res.tracks || []).slice(0, 3).map(t => [t.artist, t.title].filter(Boolean).join(' – '));
  line.textContent = res.count
    ? `${plural(res.count, 'song')} match now${sample.length ? `: ${sample.join(', ')}${res.count > sample.length ? '…' : ''}` : ''}`
    : 'No songs match these rules yet.';
}

(function initSmartRules() {
  const rules = $('smart-rules');
  if (!rules) return;
  rules.addEventListener('change', e => {
    const row = e.target.closest('.smart-rule');
    if (!row) return;
    $('smart-template').value = '';
    if (e.target.dataset.smart === 'field') {
      // Another field may take other conditions and another kind of value.
      const field = smartFieldOf(e.target.value);
      const op = smartOptions.operators[field.kind][0].id;
      const value = field.kind === 'bool' ? true : field.kind === 'text' ? '' : field.kind === 'days' ? 30 : 1;
      row.outerHTML = smartRuleHtml({ field: field.id, op, value });
    }
    smartRulesChanged();
  });
  rules.addEventListener('input', e => {
    if (e.target.closest('.smart-rule')) {
      $('smart-template').value = '';
      smartRulesChanged();
    }
  });
  rules.addEventListener('click', e => {
    const remove = e.target.closest('[data-smart-remove]');
    if (!remove) return;
    remove.closest('.smart-rule').remove();
    $('smart-template').value = '';
    updateSmartAddButton();
    smartRulesChanged();
  });
})();
