// js/listen.js — Listen's page: "Continue listening" (where the Player
// stopped, saved here and offered again), the empty Library state and what
// the feed shows when it cannot load.
// Part of the app script: see the note at the top of app.js.

const RESUME_EVERY_MS = 15000;
// A song heard past this share is finished: it is not offered again.
const RESUME_DONE = 0.95;
var resumeSaved = { path: '', at: -Infinity };
var resumeSeek = null; // {path, position, token}: a Resume still loading
var resumeOffered = null;

// What to save for the song loaded now, or null when it is not one to
// resume: only a song file played here (not a cast, another device, radio, a
// podcast or an audiobook).
function resumeRecord(item, engine, position, duration) {
  if (!item?.path || item.stream || item.live || item.kind === 'podcast' || item.kind === 'book') return null;
  if (item.path.includes('://') || (engine !== 'browser' && engine !== 'native')) return null;
  return {
    path: item.path, title: item.title || '', artist: item.artist || '', album: item.album || '',
    position_s: position || 0, duration_s: duration || 0,
  };
}

// A new song is saved at once, the same one every RESUME_EVERY_MS.
function resumeDue(saved, path, now, every = 15000) {
  return path !== saved.path || now - saved.at >= every;
}

function resumeOffer(state, done = 0.95) {
  if (!state?.path) return null;
  return state.duration_s > 0 && state.position_s / state.duration_s > done ? null : state;
}

function resumeSave(force = false) {
  if (resumeSeek) return; // the position is not there yet
  const item = listenState?.item;
  const duration = Number.isFinite(playerEngine.duration) ? playerEngine.duration : listenState?.duration;
  const record = resumeRecord(item, playerEngine.kind, playerEngine.currentTime, duration);
  if (!record) return;
  const now = performance.now();
  if (!force && !resumeDue(resumeSaved, record.path, now, RESUME_EVERY_MS)) return;
  resumeSaved = { path: record.path, at: now };
  apiSafe(window.pywebview?.api?.save_resume_state?.(record));
}

// Seeks once the file that Resume asked for has opened.
function resumeArrived() {
  if (!resumeSeek) return;
  const { path, position, token } = resumeSeek;
  resumeSeek = null;
  if (token !== playerToken || listenState?.item?.path !== path) return;
  // The file may have been replaced by a shorter one since.
  playerEngine.currentTime = position >= playerEngine.duration ? 0 : position;
}

function resumePlay() {
  const state = resumeOffered;
  if (!state || playerOff()) return;
  const item = { path: state.path, title: state.title || state.path.split(/[\\/]/).pop(), artist: state.artist, album: state.album };
  startPlayback([item], 0, false, false, { label: 'Home', kind: 'view', id: 'home' });
  resumeSeek = { path: state.path, position: state.position_s, token: playerToken };
}

function resumeOpenAlbum() {
  const state = resumeOffered;
  if (!state || !enterLibrary()) return;
  const open = () => {
    const album = libAll().albums.find(a => a.tracks.some(t => t.path === state.path));
    if (album) openPlayerAlbum(album.key);
    return !!album;
  };
  // The Library may still be loading from its store.
  if (!open()) setTimeout(() => { if (!open()) { $('player-search').value = state.album; setPlayerTab('songs'); } }, 700);
}

// Nothing is offered while the Player holds a song: never two of them.
function listenIdle() {
  return playerIndex < 0 && playerEngine.kind !== 'remote';
}

async function renderListenHome() {
  const box = $('listen-hero');
  const api = window.pywebview?.api;
  if (!box) return;
  renderListenEmpty();
  let state = null;
  if (listenIdle() && api?.get_resume_state) state = resumeOffer((await apiSafe(api.get_resume_state()))?.state, RESUME_DONE);
  if (!listenIdle()) state = null;
  resumeOffered = state;
  box.classList.toggle('hidden', !state);
  if (!state) { box.innerHTML = ''; return; }
  box.innerHTML = `
    <div class="lh-cover" aria-hidden="true">♪</div>
    <div class="lh-text">
      <p class="lh-kicker">Continue listening</p>
      <h2 class="lh-title">${escHtml(state.title || state.path.split(/[\\/]/).pop())}</h2>
      <p class="lh-artist">${escHtml(displayArtists(state.artist))}</p>
      <p class="lh-time">${fmtTime(state.position_s)}${state.duration_s ? ` of ${fmtTime(state.duration_s)}` : ''}</p>
      <div class="lh-actions">
        <button type="button" class="lh-btn lh-resume" data-onclick="resumePlay()">Resume</button>
        ${state.album ? '<button type="button" class="lh-btn" data-onclick="resumeOpenAlbum()">Open album</button>' : ''}
      </div>
    </div>`;
  if (!api.get_track_thumbs) return;
  const covers = await apiSafe(api.get_track_thumbs([state.path], 440));
  const slot = box.querySelector('.lh-cover');
  if (slot && resumeOffered === state && covers?.[state.path]) slot.innerHTML = `<img src="${escHtml(covers[state.path])}" alt="">`;
}

// "Nothing yet" only with nothing anywhere: no scanned song, no file in the
// folder, no playlist, no history. Files never scanned are offered a scan.
async function renderListenEmpty() {
  const box = $('listen-empty');
  const api = window.pywebview?.api;
  let found = null;
  if (personalHome?.library_size === 0 && api?.get_library_presence) found = await apiSafe(api.get_library_presence());
  const known = found?.status === 'ok';
  const scan = known && found.has_files;
  box.classList.toggle('hidden', !known || (!scan && (found.has_playlists || found.has_history)));
  $('listen-empty-title').textContent = scan ? 'Your music is not listed yet' : 'Nothing in your library yet';
  $('listen-empty-text').textContent = scan
    ? 'There are songs in your folder. Scan it to see them here and in your Library.'
    : 'Paste a link at the top to download music, or choose the folder where you keep yours.';
  $('listen-empty-scan').classList.toggle('hidden', !scan);
  // One accent button: the scan when there is one.
  const paste = box.querySelector('.le-paste');
  paste.classList.toggle('primary', !scan);
  paste.classList.toggle('secondary', scan);
}

function listenScan() {
  // Opening the Library scans it the first time only.
  const started = lib.started;
  openLibrary('songs');
  if (started) scanPlayerLibrary();
}

// The feed that could not load. With no provider there is nothing to fix on
// this page: one quiet line, and the shelves of the Library stand alone.
// Anything else (no network) is said in a compact card.
function showFeedResult(error) {
  const info = error == null ? null : describeError(error, 'The Explore feed');
  const setup = info?.kind === 'setup';
  if (info) $('explore-sections').innerHTML = setup ? '' : errorStateHTML(info, 'loadExploreData()');
  $('feed-note')?.classList.toggle('hidden', !setup);
  document.querySelector('#view-home .m-feed-pick')?.classList.toggle('hidden', setup && $('explore-source').options.length < 2);
}

(function initListen() {
  playerEngine.addEventListener('timeupdate', () => resumeSave());
  playerEngine.addEventListener('pause', () => resumeSave(true));
  playerEngine.addEventListener('loadedmetadata', resumeArrived);
  // Once the seeking has settled, not on every step of a drag.
  let seeking = 0;
  playerEngine.addEventListener('seeked', () => { clearTimeout(seeking); seeking = setTimeout(() => resumeSave(true), 500); });
  playerEngine.addEventListener('play', () => $('listen-hero')?.classList.add('hidden'));
  window.addEventListener('pagehide', () => resumeSave(true));
  document.addEventListener('visibilitychange', () => { if (document.hidden) resumeSave(true); });
})();
