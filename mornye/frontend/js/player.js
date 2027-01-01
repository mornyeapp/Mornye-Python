// js/player.js — the player bar and the playback engine.
// Part of the app script: see the note at the top of app.js.

// ── Player ──────────────────────────────────────────────────────────────────
// Plays the file as stored: no EQ, no normalisation, no Web Audio graph, so the
// bytes reach the output untouched. Formats the window cannot decode are played
// from a lossless FLAC copy made by the backend (see core/playback.py).
let playerQueue = [];
let playerIndex = -1;       // index into playerQueue of the track that is loaded
// Detailed logging: with Settings › General › Log Level on Verbose (DEBUG),
// the Logs view names every pause and play with what caused it, each media
// button pressed and what a cast receiver did. A cause is noted just before
// the command (playerBecause) and read when the engine reports the change.
let playerWhy = null;
function playerDetailed() { return document.getElementById('config-loglevel')?.value === 'DEBUG'; }
function playerLog(msg) { if (playerDetailed()) logMessage(`[player] ${msg}`, 'debug'); }
function playerBecause(reason) { playerWhy = { reason, at: performance.now() }; }
function playerTakeReason() {
  const why = playerWhy;
  playerWhy = null;
  return why && performance.now() - why.at < 4000 ? why.reason : '';
}

let playerOrder = [];       // indices into playerQueue, in the order they play
let playerPos = -1;         // where playerIndex sits in playerOrder
let playerShuffle = false;
// Where the queue came from ("Playing from …" in Up Next): { label, kind,
// id }, kind one of playlist, album, artist, tab (a Library page), view, or
// '' for a list with no page of its own. Null when nothing says.
let playerContext = null;
let playerRepeat = 'off';   // 'off' | 'all' | 'one'
let playerToken = 0;
let playerSeeking = false;

try {
  const saved = JSON.parse(localStorage.getItem('mornye-player-modes') || '{}');
  playerShuffle = !!saved.shuffle;
  if (['off', 'all', 'one'].includes(saved.repeat)) playerRepeat = saved.repeat;
} catch (e) { /* a per-browser convenience only */ }

// Settings › Playback: play similar songs when the queue is over.
let playerAutoplaySimilar = true;
try { playerAutoplaySimilar = localStorage.getItem('mornye-autoplay-similar') !== '0'; } catch (e) {}
{ const box = document.getElementById('player-autoplay-similar'); if (box) box.checked = playerAutoplaySimilar; }

function playerSetAutoplaySimilar() {
  playerAutoplaySimilar = document.getElementById('player-autoplay-similar').checked;
  try { localStorage.setItem('mornye-autoplay-similar', playerAutoplaySimilar ? '1' : '0'); } catch (e) {}
}

function fmtTime(sec) {
  if (!Number.isFinite(sec) || sec < 0) return '0:00';
  return `${Math.floor(sec / 60)}:${String(Math.floor(sec % 60)).padStart(2, '0')}`;
}

// The play order: the queue as it is, or — with shuffle — a random permutation
// with the chosen track first, so shuffling never skips the one you picked.
function playerBuildOrder(first) {
  const idx = playerQueue.map((_, i) => i);
  if (playerShuffle) {
    for (let i = idx.length - 1; i > 0; i--) {
      const j = Math.floor(Math.random() * (i + 1));
      [idx[i], idx[j]] = [idx[j], idx[i]];
    }
    if (first != null && first >= 0) {
      const at = idx.indexOf(first);
      [idx[0], idx[at]] = [idx[at], idx[0]];
    } else if (idx.length > 1 && idx[0] === playerIndex) {
      [idx[0], idx[1]] = [idx[1], idx[0]];       // a new round must not open with the last track
    }
  }
  playerOrder = idx;
  playerPos = first != null && first >= 0 ? idx.indexOf(first) : 0;
}

function updatePlayerModes() {
  document.querySelectorAll('#pl-shuffle, #np-shuffle').forEach(b => {
    b.classList.toggle('on', playerShuffle);
    b.setAttribute('aria-pressed', String(playerShuffle));
  });
  document.querySelectorAll('#pl-repeat, #np-repeat').forEach(b => {
    b.dataset.mode = playerRepeat;
    b.classList.toggle('on', playerRepeat !== 'off');
    b.setAttribute('aria-pressed', String(playerRepeat !== 'off'));
    b.title = { off: 'Repeat: off', all: 'Repeat all', one: 'Repeat this track' }[playerRepeat];
  });
  // A remote shows the playing device's modes; they are not this browser's.
  if (playerEngine.kind !== 'remote') {
    try { localStorage.setItem('mornye-player-modes', JSON.stringify({ shuffle: playerShuffle, repeat: playerRepeat })); } catch (e) {}
  }
  playerRefreshNext();
  connectSchedule();
}

function playerToggleShuffle() {
  if (playerEngine.kind === 'remote') { connectSendRemote('shuffle', { enabled: !playerShuffle }); return; }
  playerShuffle = !playerShuffle;
  if (playerQueue.length) playerBuildOrder(playerIndex >= 0 ? playerIndex : null);
  updatePlayerModes();
  if (!$('np-queue').classList.contains('hidden')) npRenderQueue();
}

function playerCycleRepeat() {
  if (playerEngine.kind === 'remote') {
    connectSendRemote('repeat', { mode: connectRepeatOut({ off: 'all', all: 'one', one: 'off' }[playerRepeat]) });
    return;
  }
  playerRepeat = { off: 'all', all: 'one', one: 'off' }[playerRepeat];
  updatePlayerModes();
}

// ── "Turn off the player" (Settings › App) ──────────────────────────────────
// For using Mornye only to download: nothing plays on this computer. Markup
// that is only for playing carries data-player, which css/layout.css hides
// under html.player-off; boot-head.js sets that class from this key before the
// first paint.
const PLAYER_OFF_KEY = 'mornye-player-off';

function playerOff() {
  return document.documentElement.classList.contains('player-off');
}

// The page's side, at once: it does not wait for the save.
function setPlayerOff(on) {
  try {
    if (on) localStorage.setItem(PLAYER_OFF_KEY, '1');
    else localStorage.removeItem(PLAYER_OFF_KEY);
  } catch (e) {}
  if (on === playerOff()) return;
  document.documentElement.classList.toggle('player-off', on);
  if (on) playerStop();
  playerShowIdle();
  playerMediaSessionActive(playerEngine.kind !== 'native');
}

// Stops what plays on this computer, keeping where it was. Casting and remote
// control are left first; closePlayer() saves the rest.
function playerStop() {
  // While this computer's engine still holds the song.
  resumeSave(true);
  listenFinish();
  if (playerEngine.kind === 'cast') stopCasting();
  if (playerEngine.kind === 'remote') connectLeaveRemote({ keep: false });
  if (playerIndex >= 0) closePlayer();
  sleepCancel();
  closeNowPlaying();
  closePlayerStats();
  closeConnectPanel();
  sideHide();
}

// Once the setting is stored: the backend answers by the file.
let playerOffSavedAs = null;
function playerOffSaved(on) {
  if (on === playerOffSavedAs) return;
  playerOffSavedAs = on;
  if (!on) playerSetupEngine();
  connectReregister();
  renderPersonalHome({ force: true });
  if (lib.items.length) filterPlayerLibrary(true);
}

// Changed by another page of this account, or by the save of this one.
window.app_player_off = (on) => {
  const box = $('config-player-off');
  if (box) box.checked = on;
  storedSettings.player_off = on;
  setPlayerOff(on);
  playerOffSaved(on);
};

// `shuffle`: true/false sets the mode (the Play all / Shuffle buttons); leave
// it undefined to keep whatever the player is set to (clicking a row).
// `context` names where the songs come from; without it, the page in view.
function startPlayback(items, index, shuffle, openView, context) {
  if (!items.length || playerOff()) return;
  playerKeepQueue(items);
  playerContext = context === undefined ? playerGuessContext() : context;
  if (playerEngine.kind === 'remote') {
    // Spotify Connect: a song picked on a remote plays where the music is.
    connectStartRemote(items, index, shuffle);
    if (openView) openNowPlaying();
    return;
  }
  playerQueue = items;
  if (shuffle === true || shuffle === false) playerShuffle = shuffle;
  updatePlayerModes();
  const first = shuffle === true ? Math.floor(Math.random() * items.length) : index;
  playerIndex = -1;
  playerBuildOrder(first);
  if (openView) openNowPlaying();
  loadPlayerTrack(first);
}

// ── Previous queue ──────────────────────────────────────────────────────────
// The one queue a play or Clear replaced, kept until the app restarts.
let playerPrevious = null; // {queue, order, index, position, shuffle, repeat, context}
let playerQueueSeek = null; // {position, token}: a restored queue still loading
let playerLoadedToken = -1; // the load whose file the engine holds

// The queue holding only the songs of `order`, as they stood in `queue`, and
// that order renumbered: what was cleared cannot come back with a new order.
function playerCompact(queue, order) {
  const kept = [...order].sort((a, b) => a - b);
  const at = new Map(kept.map((i, n) => [i, n]));
  return { queue: kept.map(i => queue[i]), order: order.map(i => at.get(i)), at };
}

// The queue as it is now, or null when it is not one to go back to: another
// device's, a radio station's, or a single song.
function playerSnapshot() {
  if (playerEngine.kind === 'remote' || playerIndex < 0 || playerOrder.length < 2) return null;
  if (playerQueue.some(q => q?.live)) return null;
  const { queue, order, at } = playerCompact(playerQueue, playerOrder);
  if (!at.has(playerIndex)) return null;
  // Until this song's file is open the engine's time is the last one's.
  const loaded = playerLoadedToken === playerToken && playerEngine.hasSource;
  const start = [playerQueueSeek, typeof resumeSeek !== 'undefined' ? resumeSeek : null]
    .find(s => s?.token === playerToken);
  // A receiver is loaded at its start: from then on its own time counts.
  const position = start && !(loaded && playerEngine.kind === 'cast') ? start.position
    : loaded ? playerEngine.currentTime || 0 : 0;
  return {
    queue, order, index: at.get(playerIndex), position,
    shuffle: playerShuffle, repeat: playerRepeat, context: playerContext,
  };
}

// Before `items` replace the queue. The same songs started again keep the
// snapshot there was.
function playerKeepQueue(items) {
  const songs = list => list.map(q => q?.path || q?.url || q?.title).sort().join('\n');
  if (songs(items) === songs(playerOrder.map(i => playerQueue[i]))) return;
  playerPrevious = playerSnapshot() || playerPrevious;
}

// Swaps the queue with the previous one, so one can go back again.
function playerRestorePrevious() {
  const prev = playerPrevious;
  if (!prev || playerEngine.kind === 'remote') return;
  // Undo of a Clear: the same song is loaded, so it plays on.
  const same = playerIndex >= 0 && playerEngine.hasSource && playerQueue[playerIndex] === prev.queue[prev.index];
  playerPrevious = playerSnapshot();
  playerQueue = [...prev.queue];
  playerOrder = [...prev.order];
  playerShuffle = prev.shuffle;
  playerRepeat = prev.repeat;
  playerContext = prev.context;
  playerIndex = same ? prev.index : -1;
  playerPos = playerOrder.indexOf(prev.index);
  updatePlayerModes();
  if (same) {
    if (!$('np-queue').classList.contains('hidden')) npRenderQueue();
    return;
  }
  // Spoken word goes where its saved progress says (spokenArm, js/radio.js).
  const position = playerQueue[prev.index].spokenKey ? 0 : prev.position;
  if (playerEngine.kind === 'cast') castStartAt = position;
  loadPlayerTrack(prev.index);
  playerQueueSeek = position > 0 ? { position, token: playerToken } : null;
}

// Seeks once the restored file has opened.
function playerQueueArrived() {
  if (!playerQueueSeek) return;
  const { position, token } = playerQueueSeek;
  // Late from the song replaced, while the restored one is still prepared.
  if (token === playerToken && playerLoadedToken !== token) return;
  playerQueueSeek = null;
  if (token !== playerToken || playerEngine.kind === 'cast') return;
  playerEngine.currentTime = position >= playerEngine.duration ? 0 : position;
}

// The page in view when a song was picked there: the Library page it shows,
// or the view itself.
function playerGuessContext() {
  const view = document.querySelector('#content > .view.active')?.id.replace(/^view-/, '') || '';
  if (view === 'player' && typeof lib !== 'undefined') {
    if (lib.playlist) {
      const p = libPlaylistById(lib.playlist);
      if (p) return { label: p.name, kind: 'playlist', id: p.id };
    }
    if (lib.album) {
      const a = libAll().albums.find(x => x.key === lib.album);
      if (a) return { label: a.title, kind: 'album', id: a.key };
    }
    if (lib.artist) {
      const a = libAll().artists.find(x => x.key === lib.artist);
      if (a) return { label: a.name, kind: 'artist', id: a.key };
    }
    return { label: LIB_TITLES[lib.tab] || 'Library', kind: 'tab', id: lib.tab };
  }
  const NAMES = { home: 'Home', radio: 'Radio', local: 'Fix Local Files', explore: 'Explore', following: 'Following' };
  return NAMES[view] ? { label: NAMES[view], kind: 'view', id: view } : null;
}

// Opens the page the queue came from.
function openPlayerContext(ctx = playerContext) {
  if (!ctx) return;
  if (ctx.kind === 'playlist') openLibraryPlaylist(ctx.id);
  else if (ctx.kind === 'album') { if (enterLibrary()) openPlayerAlbum(ctx.id); }
  else if (ctx.kind === 'artist') { if (enterLibrary()) openPlayerArtist(ctx.id); }
  else if (ctx.kind === 'tab') openLibrary(ctx.id);
  else if (ctx.kind === 'view') switchView(ctx.id);
}

function playLocal(index) {
  const items = localScanData.map(e => ({
    path: e.file_path,
    title: e.old_title || e.guessed_title || e.file_path.split(/[\\/]/).pop(),
    artist: e.old_artist || e.guessed_artist || '',
  }));
  startPlayback(items, index, undefined, true, { label: 'Fix Local Files', kind: 'view', id: 'local' });
}

// ── Playback engine ─────────────────────────────────────────────────────────
// Everything the player asks of the audio goes through `playerEngine`: the
// queue, the bars, the Now Playing view, the synced lyrics and the Media
// Session never touch the <audio> element directly. The adapter keeps the
// listeners itself and re-emits the events of whichever engine is active, so
// the engine can be swapped without registering them again: the window's own
// <audio>, or libmpv in the desktop app (docs/native-player-plan.md). The
// surface is the part of HTMLMediaElement the player uses, plus `advanced`
// (a gapless change to the queued track) and `output` (what reaches the
// device), which only the native engine sends.
const PLAYER_ENGINE_EVENTS = ['play', 'pause', 'timeupdate', 'ended', 'loadedmetadata', 'seeked', 'error'];

function playerBrowserEngine(element) {
  return {
    kind: 'browser',
    attach(emit) {
      for (const type of PLAYER_ENGINE_EVENTS) element.addEventListener(type, () => emit(type));
    },
    get hasSource() { return !!element.getAttribute('src'); },
    load(url) { element.src = url; },
    clear() {
      element.pause();
      element.removeAttribute('src');
      element.load();
    },
    play() { return element.play(); },
    pause() { element.pause(); },
    get paused() { return element.paused; },
    get currentTime() { return element.currentTime; },
    set currentTime(t) { element.currentTime = t; },
    get duration() { return element.duration; },
    get volume() { return element.volume; },
    set volume(v) { element.volume = v; },
    get muted() { return element.muted; },
    set muted(v) { element.muted = v; },
    get playbackRate() { return element.playbackRate; },
    set playbackRate(r) { element.playbackRate = r; },
  };
}

// The native engine: libmpv in the backend (core/native_player.py), driven
// through the `native_player_*` API and heard back through
// window.app_native_player_event, which hands each event to receive().
// Calls are chained so they reach the backend in the order they were made
// (pywebview runs each call on a thread of its own). The position arrives
// about four times a second; between two updates it is extrapolated, since
// the synced lyrics read it on every frame. An update reaches the page a
// little after mpv took it (more so on a network share, where mpv also runs
// in uneven steps), so it is often behind the extrapolated position: a small
// step back like that is not shown; the position holds until mpv catches up.
// Only a real gap (over a second) moves it back.
function playerNativeEngine(api, clock = () => performance.now()) {
  let emit = () => {};
  let chain = Promise.resolve();
  let src = '', paused = true, ended = false, time = 0, at = 0, duration = NaN;
  let sentVolume = 1;
  let volume = 1, muted = false, rate = 1, seekUntil = 0, output = null, loadGuardUntil = 0, staleAt = NaN;
  let floor = 0; // the position never shows less than this until the next settle
  const DRIFT_MAX_S = 1;
  const call = (name, ...args) => {
    const run = chain.then(() => api[name](...args));
    chain = run.catch(() => {});
    return run.then(r => {
      if (r && r.status && r.status !== 'ok') throw new Error(r.error || r.status);
      return r;
    });
  };
  const command = (name, value = null) => call('native_player_command', name, value)
    .catch(e => emit('error', { message: e.message }));
  const now = () => clock();
  const position = () => {
    if (paused || !src) return time;
    const t = Math.max(floor, time + (now() - at) / 1000 * rate);
    return Number.isFinite(duration) ? Math.min(duration, t) : t;
  };
  const settle = (t) => { if (typeof t === 'number' && Number.isFinite(t)) time = t; at = now(); floor = 0; };
  const engine = {
    kind: 'native',
    attach(fn) { emit = fn; },
    get output() { return output; },
    get hasSource() { return !!src; },
    // mpv starts playing as soon as it opens the file, so a load is a play.
    load(path, next) {
      const wasPaused = paused;
      // Where the last file was: a late update from it says about this.
      staleAt = src ? position() : NaN;
      src = path; paused = false; ended = false; duration = NaN; output = null;
      settle(0);
      loadGuardUntil = now() + 1500;
      call('native_player_load', path, next || null)
        .catch(e => { paused = true; emit('pause'); emit('error', { message: e.message }); });
      // Set while nothing was loaded (mpv starts only on the first file).
      if (volume !== 1 || sentVolume !== 1) command('volume', sentVolume = volume);
      if (muted) command('mute', true);
      if (rate !== 1) command('speed', rate);
      if (wasPaused) emit('play');
    },
    // Files were moved (old path to new): the one open plays on; opening it
    // again must use its new path.
    moved(paths) { if (Object.hasOwn(paths, src)) src = paths[src]; },
    setNext(path) {
      if (src) call('native_player_set_next', path || null).catch(() => {});
    },
    clear() {
      src = ''; paused = true; ended = false; duration = NaN; output = null;
      settle(0);
      command('stop');
    },
    play() {
      if (!src || !paused) return Promise.resolve();
      if (ended) { // mpv is idle after the end: open the file again
        const from = time >= (duration || Infinity) - 0.05 ? 0 : time;
        engine.load(src, null);
        if (from > 0) engine.currentTime = from;
        return Promise.resolve();
      }
      settle(time);
      paused = false;
      command('play');
      emit('play');
      return Promise.resolve();
    },
    pause() {
      if (paused) return;
      settle(position());
      paused = true;
      if (src) command('pause');
      emit('pause');
    },
    get paused() { return paused; },
    get currentTime() { return position(); },
    set currentTime(t) {
      settle(Math.max(0, t));
      if (!src) return;
      if (ended) { ended = false; paused = true; engine.load(src, null); }
      seekUntil = now() + 1500; // older positions still on their way are dropped
      command('seek', time);
    },
    get duration() { return duration; },
    get volume() { return volume; },
    set volume(v) { volume = v; if (src) command('volume', sentVolume = v); },
    get muted() { return muted; },
    set muted(v) { muted = !!v; if (src) command('mute', muted); },
    get playbackRate() { return rate; },
    set playbackRate(r) { settle(position()); rate = r; if (src) command('speed', r); },
    // mpv's volume is cubic: the cube root fades the sound as <audio> does.
    fadeGain: g => Math.cbrt(g),
    setAbLoop(a, b) { command('ab_loop', a == null || b == null ? null : [a, b]); },
    receive(evt) {
      switch (evt?.type) {
        case 'timeupdate':
          if (now() < seekUntil || paused) return;
          // A position the last file sent just before the change can arrive
          // after the new one was opened; it would put the new track (and
          // its lyrics) at the old track's minute.
          if (now() < loadGuardUntil && Math.abs(evt.time - staleAt) < 1.5) return;
          {
            const shown = position();
            settle(evt.time);
            if (shown > time && shown - time < DRIFT_MAX_S) floor = shown;
          }
          emit('timeupdate'); return;
        case 'play':
          if (paused && !ended) { paused = false; settle(evt.time); emit('play'); }
          return;
        case 'pause':
          if (!paused) { paused = true; settle(evt.time); emit('pause'); }
          return;
        case 'loadedmetadata':
          if (Number.isFinite(evt.duration)) duration = evt.duration;
          emit('loadedmetadata'); return;
        case 'seeked':
          seekUntil = 0; settle(evt.time); emit('seeked'); emit('timeupdate'); return;
        case 'ended': // as <audio>: pause, then ended
          settle(Number.isFinite(duration) ? duration : time);
          ended = true;
          if (!paused) { paused = true; emit('pause'); }
          emit('ended'); return;
        case 'advanced':
          // The duration comes with the change (core/native_player.py): a
          // track that repeats never reports it again on its own.
          src = evt.path; ended = false; paused = false; output = null;
          duration = Number.isFinite(evt.duration) ? evt.duration : NaN;
          settle(0);
          emit('advanced', { path: evt.path });
          if (Number.isFinite(duration)) emit('loadedmetadata');
          return;
        case 'output':
          output = evt; emit('output', evt); return;
        case 'error':
          emit('error', { message: evt.message }); return;
        case 'warning':
          emit('warning', { message: evt.message }); return;
        case 'media': // a media key or Now Playing command that reached mpv
          emit('media', { action: evt.action, seekTime: evt.seekTime }); return;
      }
    },
  };
  return engine;
}

function createPlayerEngine(initial) {
  const listeners = new Map();
  const attached = new Set();
  let active = null;
  // The sleep timer's fade: a gain over the user's volume, which `volume`
  // keeps returning.
  let gain = 1, userVolume = 1;
  const faded = (target) => userVolume * (target.fadeGain ? target.fadeGain(gain) : gain);
  const engine = {
    get kind() { return active.kind; },
    get active() { return active; },
    addEventListener(type, fn) {
      if (!listeners.has(type)) listeners.set(type, new Set());
      listeners.get(type).add(fn);
    },
    removeEventListener(type, fn) { listeners.get(type)?.delete(fn); },
    // Makes `next` the engine that plays. The old one is stopped and
    // emptied; its late events are dropped. Volume, mute and speed carry over.
    use(next) {
      if (next === active) return;
      if (active) {
        const { muted, playbackRate } = active;
        const volume = engine.volume;
        if (active.hasSource) active.clear();
        if (next.kind === 'cast' || next.kind === 'remote') gain = 1;
        userVolume = volume;
        next.volume = faded(next);
        next.muted = muted;
        next.playbackRate = playbackRate;
      }
      active = next;
      if (!attached.has(next)) {
        attached.add(next);
        next.attach((type, detail) => {
          if (active !== next) return;
          for (const fn of [...(listeners.get(type) || [])]) {
            try { fn(detail); } catch (e) { console.error(e); }
          }
        });
      }
    },
    get hasSource() { return active.hasSource; },
    load(url, next, meta) { active.load(url, next, meta); },
    setNext(path) { active.setNext?.(path); },
    setAbLoop(a, b) { active.setAbLoop?.(a, b); },
    get output() { return active.output || null; },
    clear() { active.clear(); },
    play() {
      // After "End of song" stopped, Play goes on to the next one.
      if (typeof sleepResumeNext === 'function' && sleepResumeNext()) return Promise.resolve();
      return active.play();
    },
    pause() { active.pause(); },
    get paused() { return active.paused; },
    get currentTime() { return active.currentTime; },
    set currentTime(t) { active.currentTime = t; },
    get duration() { return active.duration; },
    get volume() { return gain === 1 ? active.volume : userVolume; },
    set volume(v) { userVolume = v; active.volume = faded(active); },
    get fade() { return gain; },
    setFade(g) {
      const next = Math.max(0, Math.min(1, g));
      if (next === gain) return;
      if (gain === 1) userVolume = active.volume;
      gain = next;
      active.volume = faded(active);
    },
    get muted() { return active.muted; },
    set muted(v) { active.muted = v; },
    get playbackRate() { return active.playbackRate; },
    set playbackRate(r) { active.playbackRate = r; },
  };
  engine.use(initial);
  return engine;
}

const playerBrowser = playerBrowserEngine($('player-audio'));
const playerEngine = createPlayerEngine(playerBrowser);
let playerNative = null;          // the native engine, once the backend has one
let playerNativeStatus = null;    // native_player_status(): availability and options
let playerSourceQuality = '';     // the file's own quality label, from prepare_playback

window.app_native_player_event = (evt) => playerNative?.receive(evt);
playerEngine.addEventListener('loadedmetadata', playerQueueArrived);

// Desktop window only: the native engine when the setting asks for it (or
// "auto") and libmpv is there; otherwise the window's own engine. A track
// that is playing restarts on the new engine.
async function playerSetupEngine() {
  const api = window.pywebview?.api;
  if (window.__mornyeWeb || !api?.native_player_status) return;
  // While casting the receiver plays; the local engine is chosen again
  // when casting stops.
  if (playerEngine.kind === 'cast') return;
  let status = null;
  try { status = await api.native_player_status(); } catch (e) { status = null; }
  playerNativeStatus = status;
  const want = status?.options?.engine || 'auto';
  const native = !!status?.available && want !== 'browser';
  const target = native ? (playerNative ||= playerNativeEngine(api)) : playerBrowser;
  if (want === 'native' && !status?.available) {
    toastMgr.warning(`Native player unavailable: ${status?.reason || 'libmpv not found'}. Using the window's engine.`);
  }
  if (playerEngine.active === target) return;
  const playing = playerIndex >= 0 && playerEngine.hasSource;
  playerEngine.use(target);
  playerMediaSessionActive(!native);
  if (playing) loadPlayerTrack(playerIndex);
}
