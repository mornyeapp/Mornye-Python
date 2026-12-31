// js/connect.js — casting (DLNA/UPnP, FCast) and Mornye Connect.
// Part of the app script: see the note at the top of app.js.

// ── Cast: DLNA/UPnP and FCast receivers (from Mornye mobile 5.4.5) ─────────
// Casting swaps the player's engine for one that drives the receiver
// (api_mixins/cast.py, core/cast): the queue, lyrics and Now Playing stay
// here and follow the receiver's clock; when the receiver says a song has
// finished, the engine's "ended" moves the queue on as it does locally.
// Desktop only: the web player has no cast methods, so no button.
var playerCast = null;          // the cast engine, while casting
var castLocalEngine = null;     // the engine to go back to
var castDevices = [];
var castStartAt = 0;            // where the next cast load starts, once
var castPicker = null;          // the button the picker is open on

// What a receiver status says for the song loaded as `token`.
function castStateFromStatus(snap, token) {
  if (!snap || !snap.connected) return { lost: true };
  const ours = token == null || snap.token == null || snap.token === token;
  return {
    lost: false,
    ours,
    playing: snap.state === 2,
    paused: snap.state === 3 || snap.state === 1,
    buffering: snap.state === 4 || snap.state === 5,
    finished: ours && !!snap.finished,
    failed: ours && !!snap.failed,
    time: Math.max(0, (Number(snap.position) || 0) / 1000),
    duration: (Number(snap.duration) || 0) > 0 ? snap.duration / 1000 : NaN,
    volume: typeof snap.volume === 'number' ? snap.volume : null,
  };
}

function castDeviceLabel(device) {
  const kind = device.kind === 'fcast' ? 'FCast' : 'DLNA';
  return device.model && device.model !== 'FCast' ? `${device.name} · ${kind} · ${device.model}` : `${device.name} · ${kind}`;
}

function playerCastEngine(api, clock = () => performance.now()) {
  let emit = () => {};
  let src = '', paused = true, ended = false, time = 0, at = 0, duration = NaN;
  let token = null, volume = 1, muted = false, guardUntil = 0, tick = 0, volumeTimer = 0;
  let stale = null; // the meta of a file moved or failed: play loads it
  let loads = 0, loading = null; // the last cast_load, until it settles
  let loadMeta = {}, loadedBy = 0; // and what it sent, and when it is given up on
  const call = (name, ...args) => Promise.resolve(api[name](...args)).then((r) => {
    if (r && r.status && r.status !== 'ok') throw new Error(r.error || r.status);
    return r;
  });
  const fail = (e) => { emit('error', { message: e.message || String(e) }); };
  // A song the receiver refused (a failed load, or a failed status): the
  // player skips it as an unplayable file instead of stopping the queue.
  const refused = (e) => {
    paused = true; ticking(false); emit('pause');
    emit('error', { message: e.message || String(e), castRefused: true });
  };
  // The receiver does not have this song: play loads it again. Paused, it is
  // only said, since skipping to the next song would start the music.
  const broke = (e) => {
    stale = loadMeta; loads++; loading = null; // no pause left to send
    if (paused) fail(e); else refused(e);
  };
  // A load is bounded by the backend (about a minute); past this, one that
  // never answered no longer hides what the receiver says.
  const busy = () => !!loading && clock() < loadedBy;
  const position = () => {
    if (paused || !src) return time;
    const t = time + (clock() - at) / 1000;
    return Number.isFinite(duration) ? Math.min(duration, t) : t;
  };
  const settle = (t) => { time = Math.max(0, t); at = clock(); };
  const ticking = (on) => {
    clearInterval(tick);
    tick = on ? setInterval(() => emit('timeupdate'), 500) : 0;
  };
  const engine = {
    kind: 'cast',
    attach(fn) { emit = fn; },
    get hasSource() { return !!src; },
    get output() { return null; },
    load(path, _next, meta = {}) {
      src = path; ended = false; duration = Number(meta.duration) > 0 ? Number(meta.duration) : NaN;
      token = null; guardUntil = clock() + 4000; stale = null;
      settle(meta.start || 0);
      const wasPaused = paused;
      paused = false;
      const n = ++loads;
      loadMeta = meta; loadedBy = clock() + 90000;
      loading = call('cast_load', path, meta, meta.start || 0, true).then(
        (r) => { token = r.cast?.token ?? null; if (n === loads) loading = null; },
        (e) => {
          if (n !== loads) return; // another song's
          loading = null;
          if (!stale) broke(e); // the old file's: moot
        });
      ticking(true);
      if (wasPaused) emit('play');
    },
    setNext() {},
    // The file sent was moved. A load always plays, so while paused the
    // receiver is sent the new path only when the user presses play.
    moved(path, meta) {
      if (!paused) { engine.load(path, null, { ...meta, start: position() }); return; }
      src = path; stale = meta;
    },
    clear() {
      src = ''; paused = true; ended = false; stale = null; ticking(false);
      loads++; loading = null;
      call('cast_command', 'stop').catch(() => {});
    },
    play() {
      if (!src || !paused) return Promise.resolve();
      if (ended || stale) { engine.load(src, null, { ...stale, start: ended ? 0 : time }); return Promise.resolve(); }
      settle(time); paused = false; guardUntil = clock() + 4000;
      ticking(true);
      emit('play');
      // A load still on its way plays by itself.
      return busy() ? Promise.resolve() : call('cast_command', 'play').catch(fail);
    },
    pause() {
      if (paused) return;
      settle(position()); paused = true; ticking(false);
      emit('pause');
      const send = () => call('cast_command', 'pause').catch(fail);
      // A load always plays: a pause reaching the receiver before it has
      // finished would be lost.
      const n = loads;
      if (!busy()) send();
      else loading.then(() => { if (paused && n === loads) send(); });
    },
    get paused() { return paused; },
    get currentTime() { return position(); },
    set currentTime(t) {
      settle(Math.max(0, t));
      if (stale) ended = false; // Play goes there, not to the start
      if (src && !stale) call('cast_command', 'seek', time).catch(fail);
      emit('timeupdate'); emit('seeked');
    },
    get duration() { return duration; },
    get volume() { return volume; },
    set volume(v) {
      volume = Math.max(0, Math.min(1, v));
      clearTimeout(volumeTimer);
      volumeTimer = setTimeout(() => call('cast_command', 'volume', muted ? 0 : volume).catch(() => {}), 150);
    },
    get muted() { return muted; },
    set muted(m) { muted = !!m; engine.volume = volume; },
    get playbackRate() { return 1; },
    set playbackRate(_r) {},
    receive(snap) {
      const s = castStateFromStatus(snap, token);
      if (s.lost) { ticking(false); stopCasting({ lost: true }); return; }
      // While stale the receiver still has the old file, and while loading it
      // may: nothing it says of it moves the player on or undoes a pause.
      if (!s.ours || !src || stale || busy()) return;
      if (Number.isFinite(s.duration) && s.duration !== duration) { duration = s.duration; emit('loadedmetadata'); }
      if (s.failed) { broke(new Error(`${snap.deviceName || 'The device'} could not play this song`)); return; }
      if (s.finished && !ended) { ended = true; paused = true; settle(duration || s.time); ticking(false); emit('pause'); emit('ended'); return; }
      if (s.playing) {
        castRefusedRun = 0;
        settle(s.time);
        if (paused) { paused = false; ticking(true); emit('play'); }
      } else if (s.paused && !paused && clock() > guardUntil) {
        // Paused on the receiver itself (its remote, its own buttons).
        playerBecause(`${snap.deviceName || 'the receiver'} paused on its own`);
        settle(s.time); paused = true; ticking(false); emit('pause');
      } else if (!s.buffering && paused) {
        settle(s.time);
      }
      emit('timeupdate');
    },
    dispose() { ticking(false); clearTimeout(volumeTimer); },
  };
  return engine;
}

// Songs refused in a row while casting; one the receiver plays resets it.
var castRefusedRun = 0;
const CAST_REFUSED_LIMIT = 10;

// While casting, a song the receiver refuses is skipped like an unplayable
// file (Mornye mobile's CastSongRefused): the next one plays, at most ten in
// a row and once over the queue, so a receiver that refuses everything does
// not skip around forever with Repeat all.
function castSkipRefused() {
  castRefusedRun += 1;
  const limit = Math.min(CAST_REFUSED_LIMIT, Math.max(1, playerOrder.length));
  if (castRefusedRun >= limit) { castRefusedRun = 0; return false; }
  if (playerPos + 1 >= playerOrder.length && playerRepeat !== 'all') return false;
  setTimeout(() => playerNext(true), 0);
  return true;
}

// What a cast receiver reports, each change once, for Detailed logging.
let castLastReport = '';
function castLogStatus(snap) {
  if (!playerDetailed() || !snap) return;
  const state = !snap.connected ? 'disconnected'
    : snap.failed ? 'could not play the song'
    : snap.finished ? 'finished the song'
    : ({ 1: 'idle', 2: 'playing', 3: 'paused', 4: 'buffering', 5: 'loading' })[snap.state] || `state ${snap.state}`;
  if (state === castLastReport) return;
  castLastReport = state;
  playerLog(`${snap.deviceName || 'Cast receiver'}: ${state}`);
}
window.app_cast_status = (snap) => { castLogStatus(snap); playerCast?.receive(snap); };
window.app_cast_devices = (list) => {
  castDevices = Array.isArray(list) ? list : [];
  // Redrawn only while the picker is still the open menu.
  renderConnectPanel();
};

function castAvailable() {
  return !window.__mornyeWeb && typeof window.pywebview?.api?.cast_devices === 'function';
}

// Connect, as in Spotify: a panel on the right with where the music plays on
// top (this device, another Connect device, a receiver), in the signal
// colour, and below it the account's other devices and (desktop) the DLNA and
// FCast receivers this computer can cast to. A click moves playback there;
// the panel stays open and follows what changes.
var connectPanelOpen = false;

async function openCastPicker(button, refresh = false) {
  if (playerOff()) return;
  if (!refresh && connectPanelOpen) { closeConnectPanel(); return; }
  const api = window.pywebview?.api;
  const cast = castAvailable();
  // --web: asking for the list also has the server look for receivers.
  if (window.__mornyeWeb && !refresh && connect.ready) {
    try { const snap = await connectApi()?.connect_devices(); if (snap?.status === 'ok') connectDevices(snap); } catch (e) {}
  }
  if (!cast && !connectOthers().length) return;
  castPicker = button;
  connectPanelOpen = true;
  document.querySelectorAll('.cast-btn').forEach(b => b.setAttribute('aria-expanded', 'true'));
  $('connect-panel').classList.remove('hidden');
  renderConnectPanel();
  if (cast && !refresh) {
    try { castDevices = (await api.cast_devices())?.devices || castDevices; } catch (e) { /* keep the last list */ }
    renderConnectPanel();
  }
}

function closeConnectPanel() {
  if (!connectPanelOpen) return;
  connectPanelOpen = false;
  castPicker = null;
  $('connect-panel').classList.add('hidden');
  document.querySelectorAll('.cast-btn').forEach(b => b.setAttribute('aria-expanded', 'false'));
}

// Now Playing's "Output": this computer's sound devices, the list and the
// setting of Settings (desktop, libmpv playing), and from there the Connect
// panel. Anywhere else the panel at once.
async function npOpenOutput(button) {
  const api = window.pywebview?.api;
  let devices = [];
  if (!window.__mornyeWeb && playerEngine.kind === 'native' && api?.native_player_devices) {
    devices = (await apiSafe(api.native_player_devices()))?.devices || [];
  }
  if (!devices.length) return openCastPicker(button);
  const current = playerNativeStatus?.options?.audio_device || 'auto';
  openActionMenu(button, [
    ...devices.map(d => ({
      label: `${d.name === current ? '✓ ' : ''}${npDeviceLabel(d, devices)}`,
      action: () => npOptQueue({ audio_device: d.name }, 0),
    })),
    '-',
    { label: 'Other devices…', action: () => openCastPicker(button) },
  ], 'Output');
}

var CONNECT_ICONS = {
  computer: '<rect x="3" y="4" width="18" height="12" rx="1.5"/><path d="M1.5 20h21"/>',
  browser: '<circle cx="12" cy="12" r="9"/><path d="M3 12h18M12 3a14 14 0 0 1 0 18M12 3a14 14 0 0 0 0 18"/>',
  phone: '<rect x="6.5" y="2.5" width="11" height="19" rx="2"/><path d="M11 18.5h2"/>',
  speaker: '<rect x="5.5" y="2.5" width="13" height="19" rx="2"/><circle cx="12" cy="14" r="3.5"/><circle cx="12" cy="6.5" r="1"/>',
};

function connectIcon(kind) {
  return `<svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${CONNECT_ICONS[kind] || CONNECT_ICONS.speaker}</svg>`;
}

// Every place the music can play, as the panel lists it: `id` '' is here.
function connectPanelEntries() {
  const web = !!window.__mornyeWeb;
  const browser = web && connect.kind !== 'window';
  const entries = [{
    id: '', name: browser ? 'This browser' : 'This computer', icon: browser ? 'browser' : 'computer',
    note: '', run: () => connectPlayHere(),
  }];
  const icons = { window: 'computer', mornye: 'computer', browser: 'browser', phone: 'phone' };
  const notes = { window: 'Mornye', mornye: 'Mornye', browser: 'Browser', phone: 'Phone', server: 'Server', cast: 'Receiver' };
  for (const d of connectOthers()) {
    entries.push({
      id: d.id, name: d.name, icon: icons[d.kind] || 'speaker', note: notes[d.kind] || '',
      run: () => connectTransferTo(d),
      sendQueue: d.kind === 'phone'
        && typeof window.pywebview?.api?.link_send_tracks === 'function'
        ? () => connectSendQueueToPhone(d) : null,
    });
  }
  if (castAvailable()) {
    for (const d of castDevices) {
      entries.push({ id: d.id, name: d.name, icon: 'speaker', note: d.kind === 'fcast' ? 'FCast' : 'DLNA', run: () => startCasting(d) });
    }
  }
  return entries;
}

function renderConnectPanel() {
  const body = $('connect-panel-body');
  if (!connectPanelOpen || !body) return;
  // Above the player bar, wherever the look puts it (the music look floats it).
  const bar = $('player-bar');
  const top = bar && !bar.classList.contains('hidden') ? bar.getBoundingClientRect().top : innerHeight;
  $('connect-panel').style.bottom = `${Math.max(12, innerHeight - top + 10) / cssPageZoom()}px`;
  const current = playerCast && playerEngine.active === playerCast ? playerCastDeviceId
    : (playerEngine.kind === 'remote' ? connect.remoteId : '');
  const entries = connectPanelEntries();
  const active = entries.find(e => e.id === current) || entries[0];
  const others = entries.filter(e => e !== active);
  const playing = !playerEngine.paused && (playerEngine.kind === 'remote' || (playerIndex >= 0 && playerEngine.hasSource));
  const status = playing ? 'Playing' : (active.id ? 'Paused' : '');
  const row = (e, i) => `<div class="cp-device-row"><button type="button" class="cp-device" data-i="${i}">${connectIcon(e.icon)}<span class="cp-name">${escHtml(e.name)}${e.note ? `<small>${escHtml(e.note)}</small>` : ''}</span></button>${e.sendQueue ? `<button type="button" class="cp-send" data-i="${i}" title="Send this queue to ${escHtml(e.name)}">Send queue</button>` : ''}</div>`;
  body.innerHTML = `
    <div class="cp-current">${connectIcon(active.icon)}<span class="cp-name">${escHtml(active.name)}${status ? `<small>${status}</small>` : ''}</span>${playing ? '<span class="cp-bars" aria-hidden="true"><i></i><i></i><i></i></span>' : ''}</div>
    ${others.length ? `<h3 class="cp-sub">Select a device</h3><div class="cp-list">${others.map(e => row(e, entries.indexOf(e))).join('')}</div>` : ''}
    ${castAvailable() ? `<p class="cp-hint">${castDevices.length ? 'Looking for more devices…' : 'Looking for DLNA and FCast devices…'}</p>` : ''}`;
  body.querySelectorAll('.cp-device').forEach((b) => {
    b.addEventListener('click', async () => {
      b.disabled = true;
      try { await entries[Number(b.dataset.i)]?.run(); } finally { renderConnectPanel(); }
    });
  });
  body.querySelectorAll('.cp-send').forEach((b) => {
    b.addEventListener('click', async () => {
      b.disabled = true;
      try { await entries[Number(b.dataset.i)]?.sendQueue?.(); } finally { renderConnectPanel(); }
    });
  });
}

(function initConnectPanel() {
  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape' && connectPanelOpen) { e.stopPropagation(); closeConnectPanel(); }
  }, true);
  document.addEventListener('pointerdown', (e) => {
    if (!connectPanelOpen) return;
    if (e.target.closest?.('#connect-panel, .cast-btn')) return;
    closeConnectPanel();
  }, true);
})();

var playerCastDeviceId = '';

async function startCasting(device) {
  const api = window.pywebview?.api;
  castPicker = null;
  if (playerCast && playerCastDeviceId === device.id) return;
  if (playerEngine.kind === 'remote') { toastMgr.info('Move playback to this computer first, then cast it.'); return; }
  const at = playerEngine.hasSource ? playerEngine.currentTime : 0;
  const wasPlaying = playerEngine.hasSource && !playerEngine.paused;
  const res = await apiSafe(api.cast_connect(device.id));
  if (res?.status !== 'ok') { toastMgr.error(res?.error || `Could not connect to ${device.name}`); return; }
  if (!playerCast) castLocalEngine = playerEngine.active;
  playerCast ||= playerCastEngine(api);
  playerCastDeviceId = device.id;
  playerEngine.use(playerCast);
  playerMediaSessionActive(true);
  document.body.classList.add('is-casting');
  castButtonsShow(true, `Playing on ${device.name}`);
  toastMgr.success(`Playing on ${device.name}`);
  if (playerIndex >= 0) {
    castStartAt = at;
    await loadPlayerTrack(playerIndex);
    if (!wasPlaying) { playerBecause('casting started while the music was paused'); playerEngine.pause(); }
  }
}

async function stopCasting({ lost = false } = {}) {
  castPicker = null;
  if (!playerCast || playerEngine.active !== playerCast) {
    if (!lost) window.pywebview?.api?.cast_disconnect?.();
    return;
  }
  const at = playerCast.currentTime;
  const wasPlaying = !playerCast.paused;
  const name = castDevices.find(d => d.id === playerCastDeviceId)?.name || 'the device';
  playerCastDeviceId = '';
  playerEngine.use(castLocalEngine || playerBrowser);
  playerCast.dispose();
  playerCast = null;
  playerMediaSessionActive(playerEngine.kind !== 'native');
  if (!lost) window.pywebview?.api?.cast_disconnect?.();
  document.body.classList.remove('is-casting');
  castButtonsShow(false, 'Play on another device');
  if (lost) toastMgr.warning(`Stopped playing on ${name}`);
  if (playerIndex >= 0 && !playerOff()) {
    await loadPlayerTrack(playerIndex);
    if (at > 1) playerEngine.currentTime = at;
    if (!wasPlaying) { playerBecause(`casting to ${name} stopped while the music was paused`); playerEngine.pause(); }
  }
}

// ── Mornye Connect ─────────────────────────────────────────────────────────
// Every page is a device of its account (api_mixins/connect.py, core/connect):
// the desktop window, each browser tab on --web, and through the backend the
// paired phones. One device plays; the others are remotes. This page reports
// its own player as it changes (play order window, position, modes) and runs
// the commands addressed to it. When another device plays, the player swaps
// its engine for `playerRemoteEngine`, as casting does: the bar, Now Playing
// and the Media Session then follow that device, and the buttons send it
// commands. "Play on" moves playback between devices (and to cast receivers).
var CONNECT_ID_KEY = 'mornye-connect-id';       // sessionStorage: one device per tab
var CONNECT_NAME_KEY = 'mornye-connect-name';   // localStorage: the name chosen here
var CONNECT_REPORT_MS = 250;
var CONNECT_HEARTBEAT_MS = 15000;
var CONNECT_HANDOFF_MAX = 1000;                 // queue entries sent on a transfer
var connect = {
  id: '', name: '', kind: 'browser', ready: false, starting: false, again: false,
  devices: [], activeId: null, remoteId: '', localEngine: null, applying: false,
  timer: 0, beat: 0, last: null, lastSig: '', lastAt: 0,
};
var playerRemote = null;        // the remote engine, while another device plays

// The part of a list of `length` sent around `index` (core/connect/model.py
// queue_window): at most `max` entries, the current one in the middle.
function connectWindow(length, index, max = 200) {
  if (length <= max) return [0, length];
  const start = Math.min(Math.max(Math.max(index, 0) - Math.floor(max / 2), 0), length - max);
  return [start, start + max];
}

function connectRepeatOut(mode) { return mode === 'off' ? 'none' : (mode === 'all' || mode === 'one' ? mode : 'none'); }
function connectRepeatIn(mode) { return mode === 'all' || mode === 'one' ? mode : 'off'; }

// Where a handed-over queue starts (link_desktop_ops.dart): the requested
// entry if this library has it, else the next one it has, else the last.
function connectStartIndex(slots, index) {
  if (slots[index]) return index;
  for (let i = index + 1; i < slots.length; i++) if (slots[i]) return i;
  for (let i = Math.min(index, slots.length) - 1; i >= 0; i--) if (slots[i]) return i;
  return -1;
}

// A remote state's position now: it was read when it arrived.
function connectPositionAt(state, receivedAt, now) {
  if (!state) return 0;
  const p = (Number(state.positionMs) || 0) + (state.playing ? now - receivedAt : 0);
  const d = Number(state.durationMs) || 0;
  return Math.max(0, d ? Math.min(d, p) : p);
}

function connectDefaultName(ua) {
  ua = String(ua || '');
  const browser = /Edg\//.test(ua) ? 'Edge' : /Firefox\//.test(ua) ? 'Firefox'
    : /Chrome\//.test(ua) ? 'Chrome' : /Safari\//.test(ua) ? 'Safari' : 'Browser';
  const os = /iPhone/.test(ua) ? 'iPhone' : /iPad/.test(ua) ? 'iPad' : /Android/.test(ua) ? 'Android'
    : /Mac OS X|Macintosh/.test(ua) ? 'Mac' : /Windows/.test(ua) ? 'Windows' : /Linux/.test(ua) ? 'Linux' : '';
  return os ? `${browser} on ${os}` : browser;
}

function connectDeviceLabel(d) {
  const kind = { window: 'Mornye app', browser: 'Browser', phone: 'Phone', server: 'Server', cast: 'Receiver', mornye: 'Computer' }[d.kind] || '';
  const playing = d.state?.playing ? ' · playing' : '';
  return kind ? `${d.name} · ${kind}${playing}` : `${d.name}${playing}`;
}

// The engine of a page that remotes another device: it plays nothing, shows
// the device's state (extrapolated between updates, like the cast engine)
// and turns every transport call into a command. `send(action, args)`.
function playerRemoteEngine(send, clock = () => performance.now()) {
  let emit = () => {};
  let state = null, at = 0, paused = true, tick = 0, volume = 1, muted = false, volumeTimer = 0;
  const position = () => connectPositionAt(state, at, clock()) / 1000;
  const ticking = (on) => {
    clearInterval(tick);
    tick = on ? setInterval(() => emit('timeupdate'), 500) : 0;
  };
  const engine = {
    kind: 'remote',
    silent: false,             // while set, setters change nothing remotely
    attach(fn) { emit = fn; },
    get hasSource() { return !!state?.track; },
    get output() { return null; },
    load(_path, _next, meta = {}) {
      if (!engine.silent && Number.isInteger(meta.index)) send('jump', { index: meta.index });
    },
    setNext() {},
    clear() { ticking(false); },
    play() { if (paused && !engine.silent) send('play', {}); return Promise.resolve(); },
    pause() { if (!paused && !engine.silent) send('pause', {}); },
    get paused() { return paused; },
    get currentTime() { return position(); },
    set currentTime(t) {
      const ms = Math.max(0, Math.round((Number(t) || 0) * 1000));
      if (state) { state = { ...state, positionMs: ms }; at = clock(); }
      if (!engine.silent) send('seek', { positionMs: ms });
      emit('timeupdate'); emit('seeked');
    },
    get duration() { return state?.durationMs ? state.durationMs / 1000 : NaN; },
    get volume() { return volume; },
    set volume(v) {
      volume = Math.max(0, Math.min(1, Number(v) || 0));
      if (engine.silent) return;
      clearTimeout(volumeTimer);
      volumeTimer = setTimeout(() => { volumeTimer = 0; send('volume', { value: muted ? 0 : volume }); }, 150);
    },
    get muted() { return muted; },
    set muted(m) { muted = !!m; engine.volume = volume; },
    get playbackRate() { return 1; },
    set playbackRate(_r) {},
    receive(next, receivedAt = clock()) {
      if (!next) return;
      const wasPaused = paused, oldDuration = state?.durationMs;
      state = next; at = receivedAt; paused = !next.playing;
      if (typeof next.volume === 'number' && !volumeTimer) volume = next.volume;
      if (next.durationMs !== oldDuration) emit('loadedmetadata');
      if (wasPaused !== paused) emit(paused ? 'pause' : 'play');
      ticking(!paused);
      emit('timeupdate');
    },
    dispose() { ticking(false); clearTimeout(volumeTimer); },
  };
  return engine;
}

function connectApi() {
  const api = window.pywebview?.api;
  return typeof api?.connect_register === 'function' ? api : null;
}

async function connectInit() {
  const api = connectApi();
  if (!api || connect.ready || connect.starting) return;
  connect.starting = true;
  try {
    let id = '';
    try { id = sessionStorage.getItem(CONNECT_ID_KEY) || ''; } catch (e) {}
    if (!id) {
      id = (crypto.randomUUID?.() || `${Date.now().toString(36)}-${Math.random().toString(36).slice(2)}`);
      try { sessionStorage.setItem(CONNECT_ID_KEY, id); } catch (e) {}
    }
    let name = '';
    try { name = localStorage.getItem(CONNECT_NAME_KEY) || ''; } catch (e) {}
    const desktop = !window.__mornyeWeb;
    const res = await api.connect_register(id, name || (desktop ? '' : connectDefaultName(navigator.userAgent)), desktop ? 'window' : 'browser');
    if (res?.status !== 'ok') return;
    Object.assign(connect, { id, name: res.device.name, kind: res.device.kind, ready: true });
    clearInterval(connect.beat);
    connect.beat = setInterval(connectBeat, CONNECT_HEARTBEAT_MS);
    connectDevices(res);
    if (playerIndex >= 0) connectSchedule(true);
  } catch (e) {
    console.warn('Connect unavailable', e);
  } finally {
    connect.starting = false;
    if (connect.again) { connect.again = false; connectReregister(); }
  }
}

// The backend says what a page may do when it registers: register again.
async function connectReregister() {
  const api = connectApi();
  // A registration on its way may carry the old answer: once more after it.
  if (connect.starting) { connect.again = true; return; }
  if (!api || !connect.ready) return;
  connect.ready = false;
  clearTimeout(connect.timer);
  connect.last = null;
  try { await api.connect_unregister(connect.id); } catch (e) { /* registering renews it */ }
  await connectInit();
}

async function connectBeat() {
  const api = connectApi();
  if (!api || !connect.ready) return;
  if (playerEngine.kind !== 'remote' && playerIndex >= 0 && !playerEngine.paused) { connectReport(true); return; }
  try {
    const res = await api.connect_heartbeat(connect.id);
    if (res?.status === 'ok' && res.known === false) { connect.ready = false; connectInit(); }
  } catch (e) { /* the next beat tries again */ }
}

// This page's player as connect_report_state takes it: the play order's
// window around the current entry, in the page's own queue entries.
function connectLocalState() {
  const audio = playerEngine;
  const order = playerOrder.map(i => playerQueue[i]);
  const [start, end] = connectWindow(order.length, playerPos);
  const has = playerIndex >= 0 && audio.hasSource;
  return {
    playing: has && !audio.paused,
    positionMs: has ? Math.round((audio.currentTime || 0) * 1000) : 0,
    durationMs: has && Number.isFinite(audio.duration) ? Math.round(audio.duration * 1000) : 0,
    items: order.slice(start, end).map(q => (q ? {
      path: q.path, title: q.title || '', artist: q.artist || '', album: q.album || '', duration_s: q.duration_s || 0,
    } : null)),
    index: playerIndex >= 0 ? playerPos - start : -1,
    shuffle: playerShuffle,
    repeat: connectRepeatOut(playerRepeat),
    volume: audio.muted ? 0 : audio.volume,
  };
}

function connectSchedule(force = false) {
  if (!connect.ready || playerEngine.kind === 'remote') return;
  clearTimeout(connect.timer);
  connect.timer = setTimeout(() => connectReport(force), CONNECT_REPORT_MS);
}

// Sends the state unless only the position moved, and moved as playback
// alone explains (the backend applies the same rule for the phones).
async function connectReport(force = false) {
  connect.timer = 0;
  const api = connectApi();
  if (!api || !connect.ready || playerEngine.kind === 'remote') return;
  if (playerIndex < 0 && !connect.last) return;
  const s = connectLocalState();
  const now = performance.now();
  const sig = JSON.stringify([s.playing, s.index, s.shuffle, s.repeat, Math.round(s.volume * 200), s.durationMs,
    s.items.map(i => i?.path || '')]);
  const expected = connect.last ? connectPositionAt(connect.last, connect.lastAt, now) : -1;
  if (!force && sig === connect.lastSig && Math.abs(expected - s.positionMs) <= 2000) return;
  connect.last = s; connect.lastSig = sig; connect.lastAt = now;
  try { await api.connect_report_state(connect.id, s); } catch (e) { /* the heartbeat sends it again */ }
}

function connectOthers() {
  return connect.devices.filter(d => d.id !== connect.id && d.canPlay);
}

function connectButtonsShow() {
  const visible = castAvailable() || connectOthers().length > 0;
  document.querySelectorAll('.cast-btn').forEach(b => b.classList.toggle('hidden', !visible));
  if (playerCast) return;
  const remote = playerEngine.kind === 'remote' ? connect.devices.find(d => d.id === connect.remoteId) : null;
  castButtonsShow(!!remote, remote ? `Playing on ${remote.name}` : 'Play on another device');
}

// app_connect_devices: the account's devices and which one plays.
function connectDevices(snap) {
  if (!snap || !Array.isArray(snap.devices)) return;
  connect.devices = snap.devices;
  connect.activeId = snap.activeId || null;
  const active = connect.devices.find(d => d.id === connect.activeId);
  if (active && active.id !== connect.id && active.state) connectFollow(active.id, active.state, active.extra);
  else if (playerEngine.kind === 'remote') connectLeaveRemote({ lost: !active });
  connectButtonsShow();
  renderConnectPanel();
}

// app_connect_state: the active device's player changed.
function connectRemoteState(msg) {
  if (!msg || msg.deviceId === connect.id || !msg.state) return;
  connect.activeId = msg.deviceId;
  const device = connect.devices.find(d => d.id === msg.deviceId);
  if (device) { device.state = msg.state; device.extra = msg.extra; }
  connectFollow(msg.deviceId, msg.state, msg.extra);
}

function connectEnterRemote() {
  // A receiver this window casts to is the user's own choice: leave it be.
  if (playerCast && playerEngine.active === playerCast) return false;
  listenFinish();
  const local = connect.ready && playerIndex >= 0 ? connectLocalState() : null;
  connect.localEngine = playerEngine.active;
  playerRemote ||= playerRemoteEngine((action, args) => connectSendRemote(action, args));
  playerRemote.silent = true;
  playerEngine.use(playerRemote);
  playerRemote.silent = false;
  playerMediaSessionActive(true);
  document.body.classList.add('is-remote');
  // This page stopped playing: say so once, since a remote page reports
  // nothing. Left "playing", it would be sent to another computer as what
  // plays here, and take that one's controls away once it paused.
  if (local?.playing) connectReportStopped(local);
  return true;
}

async function connectReportStopped(local) {
  clearTimeout(connect.timer);
  connect.timer = 0;
  const s = { ...local, playing: false };
  connect.last = s; connect.lastSig = ''; connect.lastAt = performance.now();
  try { await connectApi()?.connect_report_state(connect.id, s); } catch (e) { /* nothing else to do */ }
}

async function connectLeaveRemote({ lost = false, keep = true } = {}) {
  if (playerEngine.kind !== 'remote') return;
  const at = playerRemote?.currentTime || 0;
  const back = connect.localEngine || playerBrowser;
  connect.remoteId = '';
  playerEngine.use(back);
  playerRemote?.dispose();
  playerRemote = null;
  playerMediaSessionActive(back.kind !== 'native');
  document.body.classList.remove('is-remote');
  connectButtonsShow();
  presenceSync();
  if (lost) toastMgr.warning('The device that was playing is gone.');
  if (keep && playerIndex >= 0 && playerQueue[playerIndex]?.path) {
    await loadPlayerTrack(playerIndex);
    if (at > 1) playerEngine.currentTime = at;
    playerBecause(lost ? 'the device that was playing is gone' : 'playback came back to this computer');
    playerEngine.pause();
  } else if (keep) {
    playerIndex = -1;
    playerShowIdle();
    markPlayingRow();
  }
}

// Shows the remote device's queue and song here, without playing anything.
async function connectFollow(id, state, extra) {
  const receivedAt = performance.now();
  if (playerOff() || (playerEngine.kind !== 'remote' && !connectEnterRemote())) return;
  const changedDevice = connect.remoteId !== id;
  connect.remoteId = id;
  let paths = Array.isArray(extra?.paths) ? extra.paths : [];
  if (!paths.length && (state.queue || []).length) paths = await connectLocalPaths(state.queue);
  const items = (state.queue || []).map((r, i) => ({
    path: paths[i] || '', title: r.title || '', artist: r.artist || '', album: r.album || '',
    duration_s: r.durationMs ? r.durationMs / 1000 : 0, ref: r,
  }));
  const same = !changedDevice && items.length === playerQueue.length
    && items.every((q, i) => q.path === playerQueue[i]?.path && q.title === playerQueue[i]?.title);
  if (!same) { playerQueue = items; playerOrder = items.map((_, i) => i); }
  playerShuffle = !!state.shuffle;
  playerRepeat = connectRepeatIn(state.repeat);
  updatePlayerModes();
  playerRemote.receive(state, receivedAt);
  const v = Math.round((typeof state.volume === 'number' ? state.volume : 1) * 100);
  ['pl-vol', 'np-vol'].forEach(n => { const el = $(n); if (el) { el.value = v; amPaint(el); } });
  const index = Number.isInteger(state.index) ? state.index : -1;
  if (index >= 0 && (index !== playerIndex || !same)) {
    connect.applying = true;
    try { await loadPlayerTrack(index); } finally { connect.applying = false; }
  } else if (index < 0 && state.track) {
    connectShowRemoteTrack({ title: state.track.title || '', artist: state.track.artist || '', path: '' });
  }
  presenceSync();
  connectButtonsShow();
  if (!$('np-queue').classList.contains('hidden')) npRenderQueue();
}

// Another computer or a phone sends no paths: its queue's songs are looked
// up in this library, so the ones it has show their cover, quality and
// lyrics from the file here. Looked up once per queue.
let connectLocalLookup = { key: '', paths: [] };
async function connectLocalPaths(queue) {
  const key = queue.map(r => `${r.songId || ''}\u0001${r.title || ''}\u0001${r.artist || ''}`).join('\u0002');
  if (key === connectLocalLookup.key) return connectLocalLookup.paths;
  let paths = [];
  try {
    const res = await connectApi()?.connect_resolve(queue);
    if (res?.status === 'ok') paths = (res.items || []).map(item => item?.path || '');
  } catch (e) {}
  connectLocalLookup = { key, paths };
  return paths;
}

// A remote song this library has no file for: its name, then what the
// computer playing it answers about it.
function connectShowRemoteTrack(item) {
  $('player-bar').classList.remove('hidden');
  document.body.classList.add('has-player');
  document.body.classList.remove('player-idle');
  const artist = displayArtists(item.artist);
  $('pl-title').textContent = artist ? `${item.title} — ${artist}` : item.title;
  marqueeFit($('pl-title'));
  $('pl-quality').textContent = '';
  playerSourceQuality = '';
  setPlayerArtwork('');
  fillNowPlaying(item, {});
  if (item.ref?.songId) connectShowRemoteInfo(item, artist);
}

async function connectShowRemoteInfo(item, artist) {
  let res = null;
  try { res = await connectApi()?.connect_song_info?.(connect.remoteId, item.ref); } catch (e) { /* its name stays */ }
  if (res?.status !== 'ok' || playerEngine.kind !== 'remote' || NP.song?.item !== item) return; // another song by now
  playerSourceQuality = res.quality;
  playerShowQuality();
  fillNowPlaying(item, res);
  playerMediaMetadata(item, res, artist);
}

async function connectSendRemote(action, args) {
  const api = connectApi();
  if (!api || !connect.remoteId) return;
  try {
    const res = await api.connect_command(action, args, connect.remoteId);
    if (res?.status !== 'ok') toastMgr.error(res?.error || 'The device did not answer.');
  } catch (e) {
    toastMgr.error('The device did not answer.');
  }
}

// app_connect_command: a remote's command for this page's player.
async function connectRun(action, args = {}) {
  const audio = playerEngine;
  if (playerOff() || (audio.kind === 'remote' && action !== 'play_queue')) return;
  playerLog(`Connect: another device asked for ${action}`);
  playerBecause(`Connect: another device asked for ${action}`);
  switch (action) {
    case 'play':
      if (audio.hasSource) { try { await audio.play(); } catch (e) { connectAutoplayBlocked(); } }
      else if (playerIndex >= 0) await loadPlayerTrack(playerIndex);
      break;
    case 'pause': audio.pause(); break;
    case 'toggle': playerToggle(); break;
    case 'next': await playerNext(); break;
    case 'previous': await playerPrev(); break;
    case 'seek': if (audio.hasSource) audio.currentTime = (Number(args.positionMs) || 0) / 1000; break;
    case 'volume': playerSetVolumePercent((typeof args.value === 'number' ? args.value : 1) * 100); break;
    case 'shuffle': if (playerShuffle !== !!args.enabled) playerToggleShuffle(); break;
    case 'repeat': playerRepeat = connectRepeatIn(args.mode); updatePlayerModes(); break;
    case 'jump': { const p = connectOrderPos(args.index); if (p >= 0) await loadPlayerTrack(playerOrder[p]); break; }
    case 'move': connectMove(connectOrderPos(args.from), connectOrderPos(args.to)); break;
    case 'remove': connectRemove(connectOrderPos(args.index)); break;
    case 'play_queue': await connectPlayQueue(args); break;
    case 'queue_add': await connectQueueAdd(args); break;
    default: return;
  }
  connectSchedule();
}

// An index into the window this page last reported, as a play-order position.
function connectOrderPos(index) {
  const [start, end] = connectWindow(playerOrder.length, playerPos);
  const p = start + Number(index);
  return Number.isInteger(p) && p >= start && p < end ? p : -1;
}

function connectMove(from, to) {
  if (from < 0 || to < 0 || from === to) return;
  const [moved] = playerOrder.splice(from, 1);
  playerOrder.splice(to, 0, moved);
  playerPos = playerOrder.indexOf(playerIndex);
  playerRefreshNext();
  if (!$('np-queue').classList.contains('hidden')) npRenderQueue();
}

function connectRemove(pos) {
  if (pos < 0 || pos === playerPos) return;
  playerOrder.splice(pos, 1);
  playerPos = playerOrder.indexOf(playerIndex);
  playerRefreshNext();
  if (!$('np-queue').classList.contains('hidden')) npRenderQueue();
}

// queue_add: songs a remote (or the phone's queue/add) puts in this queue.
async function connectQueueAdd(args) {
  const res = await connectApi()?.connect_resolve(Array.isArray(args.queue) ? args.queue : []);
  const items = (res?.items || []).filter(Boolean);
  if (!items.length) return;
  if (!playerQueue.length || playerIndex < 0) { startPlayback(items, 0, false, false); return; }
  const start = playerQueue.length;
  playerQueue.push(...items);
  const added = items.map((_, i) => start + i);
  if (args.next) playerOrder.splice(playerPos + 1, 0, ...added);
  else playerOrder.push(...added);
  playerRefreshNext();
  if (!$('np-queue').classList.contains('hidden')) npRenderQueue();
}

function connectAutoplayBlocked() {
  toastMgr.info('Press play to start playback on this device.');
}

// play_queue: a queue handed to this page (another device's, a phone's).
// The songs this library lacks are skipped, as the desktop app does.
async function connectPlayQueue(args) {
  const api = connectApi();
  if (!api) return;
  const res = await apiSafe(api.connect_resolve(Array.isArray(args.queue) ? args.queue : []));
  if (res?.status !== 'ok') { toastMgr.error(res?.error || 'Could not play that queue here.'); return; }
  const slots = res.items || [];
  const wanted = Math.max(0, Number(args.index) || 0);
  const startAt = connectStartIndex(slots, wanted);
  if (startAt < 0) { toastMgr.error('None of those songs is in this library.'); return; }
  const remote = playerEngine.kind === 'remote'; // its queue is not this page's
  if (remote) await connectLeaveRemote({ keep: false });
  if (res.missing?.length) toastMgr.info(`${plural(res.missing.length, 'song')} not in this library ${res.missing.length === 1 ? 'was' : 'were'} skipped.`);
  const items = slots.filter(Boolean);
  if (!remote) playerKeepQueue(items);
  playerQueue = items;
  playerOrder = items.map((_, i) => i);
  const first = slots.slice(0, startAt).filter(Boolean).length;
  playerPos = first;
  if (typeof args.shuffle === 'boolean') playerShuffle = args.shuffle;
  if (args.repeat) playerRepeat = connectRepeatIn(args.repeat);
  updatePlayerModes();
  playerIndex = -1;
  await loadPlayerTrack(first);
  const position = startAt === wanted ? (Number(args.positionMs) || 0) / 1000 : 0;
  if (position > 0) playerEngine.currentTime = position;
  if (args.playing === false) { playerBecause('another device sent its queue, paused'); playerEngine.pause(); }
  else if (playerEngine.paused) connectAutoplayBlocked();
  connectSchedule(true);
}

// The whole play order (up to CONNECT_HANDOFF_MAX around the current song)
// for another device to continue from here.
function connectHandoff() {
  const order = playerOrder.map(i => playerQueue[i]);
  const [start, end] = connectWindow(order.length, playerPos, CONNECT_HANDOFF_MAX);
  return {
    items: order.slice(start, end).map(q => (q ? { path: q.path, title: q.title || '', artist: q.artist || '', album: q.album || '', duration_s: q.duration_s || 0 } : null)),
    index: playerPos - start,
    positionMs: Math.round((playerEngine.currentTime || 0) * 1000),
    playing: !playerEngine.paused,
    shuffle: playerShuffle,
    repeat: connectRepeatOut(playerRepeat),
  };
}

async function connectTransferTo(device) {
  const api = connectApi();
  castPicker = null;
  if (!api) return;
  if (playerCast && playerEngine.active === playerCast) await stopCasting();
  let res;
  if (playerEngine.kind === 'remote') {
    res = await apiSafe(api.connect_transfer(device.id));
  } else if (playerIndex >= 0 && playerEngine.hasSource) {
    res = await apiSafe(api.connect_transfer(device.id, connectHandoff()));
  } else {
    toastMgr.info('Nothing is playing yet.');
    return;
  }
  if (res?.status !== 'ok') toastMgr.error(res?.error || `Could not play on ${device.name}`);
  else connectDevices(res);
}

async function connectSendQueueToPhone(device) {
  const songs = playerOrder.map(i => playerQueue[i]).filter(q => q?.path);
  if (!songs.length) { toastMgr.info('There are no local songs in this queue.'); return; }
  await linkSendPaths(device, songs.map(q => q.path));
}

async function linkSendPaths(device, paths) {
  const api = window.pywebview?.api;
  if (!api?.link_send_tracks) return;
  const result = await apiSafe(api.link_send_tracks(device.id, paths));
  if (!result || result.error) { toastMgr.error(result?.message || 'Could not send those songs.'); return; }
  toastMgr.success(`Sending ${result.offered} song${result.offered === 1 ? '' : 's'} to ${device.name}.`);
}

// "Send to <phone>" for songs of this computer, "Save to this computer" for
// songs of a phone's library; both only while a phone is connected.
function linkSendItems(tracks) {
  const api = window.pywebview?.api;
  const phones = connect.devices.filter(d => d.kind === 'phone');
  if (!phones.length || !api?.link_send_tracks) return [];
  const paths = tracks.map(t => t.path).filter(Boolean);
  const theirs = paths.filter(p => p.startsWith('phone://'));
  const ours = paths.filter(p => !p.startsWith('phone://'));
  const items = ours.length
    ? phones.map(d => ({ label: `Send to ${d.name}`, action: () => linkSendPaths(d, ours) })) : [];
  if (theirs.length && api.link_save_phone_songs) {
    items.push({ label: 'Save to this computer', action: async () => {
      const res = await apiSafe(api.link_save_phone_songs(theirs));
      if (!res || res.error) toastMgr.error(res?.message || 'Could not save those songs.');
      else toastMgr.success(`Saving ${res.saving} song${res.saving === 1 ? '' : 's'} to this computer.`
        + (res.left ? ` ${res.left} left out: too large, not allowed, or no longer on a connected phone.` : ''));
    } });
  }
  return items;
}

async function connectPlayHere() {
  castPicker = null;
  if (playerCast && playerEngine.active === playerCast) { await stopCasting(); return; }
  if (playerEngine.kind !== 'remote') return;
  const api = connectApi();
  const res = await apiSafe(api?.connect_transfer(connect.id));
  if (res?.status !== 'ok') toastMgr.error(res?.error || 'Could not move playback here.');
}

// Plays `items` on the device this page remotes, as Spotify Connect does when
// a song is picked on a remote. `shuffle` true sends them already shuffled.
function connectStartRemote(items, index, shuffle) {
  let list = items.map(q => ({ path: q.path, title: q.title || '', artist: q.artist || '', album: q.album || '', duration_s: q.duration_s || 0 }));
  let first = index;
  if (shuffle === true) {
    for (let i = list.length - 1; i > 0; i--) {
      const j = Math.floor(Math.random() * (i + 1));
      [list[i], list[j]] = [list[j], list[i]];
    }
    first = 0;
  }
  const [start, end] = connectWindow(list.length, first, CONNECT_HANDOFF_MAX);
  list = list.slice(start, end);
  connectSendRemote('play_queue', {
    items: list, index: first - start, positionMs: 0, playing: true,
    ...(typeof shuffle === 'boolean' ? { shuffle } : {}),
  });
}


window.app_connect_devices = (snap) => connectDevices(snap);
window.app_connect_state = (msg) => connectRemoteState(msg);
window.app_connect_command = (msg) => { if (msg && msg.target === connect.id) connectRun(msg.action, msg.args || {}); };

// A playlist changed somewhere else (a phone over Mornye Link, or the
// server following its provider playlist): the list, and the playlist open,
// are read again. Several changes in a row are read once.
let playlistsChangedTimer = null;
window.app_player_playlists_changed = () => {
  clearTimeout(playlistsChangedTimer);
  playlistsChangedTimer = setTimeout(() => {
    playlistsChangedTimer = null;
    refreshPlayerPlaylists(lib.playlist || undefined);
  }, 300);
};

(function initConnect() {
  for (const type of ['play', 'pause', 'seeked', 'loadedmetadata', 'ended']) {
    playerEngine.addEventListener(type, () => connectSchedule());
  }
  window.addEventListener('pywebviewready', connectInit);
  window.addEventListener('pagehide', () => {
    const api = connectApi();
    if (api && connect.ready) { try { api.connect_unregister(connect.id); } catch (e) {} }
    connect.ready = false;
  });
  window.addEventListener('pageshow', (e) => { if (e.persisted) connectInit(); });
  if (connectApi()) setTimeout(connectInit, 0);
})();

// Every cast button (the player bar's, Now Playing's) lights in the signal
// colour while the music plays elsewhere (a receiver, another Connect
// device), as Spotify's does; its tooltip says where.
// ── "Playing on" ──
// The player names where the music plays: the cast receiver or Mornye Link
// device it was sent to, else this computer's own output when it is not the
// computer's speakers (Bluetooth headphones, an AirPlay speaker, a USB DAC,
// a TV). The desktop asks the system (api playback_output); a browser names
// its default output when it is allowed to read device labels.
const playbackRoute = { cast: '', output: null, asked: 0 };

function playbackRouteText(castTitle, output) {
  if (castTitle) return castTitle;
  const name = String(output?.name || '').trim();
  if (!name || output?.kind === 'builtin' || output?.kind === 'virtual') return '';
  return `Playing on ${name}`;
}

// A browser output label ("Default - AirPods Pro (Bluetooth)") as an output.
function browserOutputOf(label) {
  const name = String(label || '').replace(/^(Default|Communications)\s*-\s*/i, '').trim();
  if (!name) return null;
  const l = name.toLowerCase();
  const kind = /bluetooth|airpods|buds|headset/.test(l) ? 'bluetooth'
    : /airplay/.test(l) ? 'airplay'
      : /hdmi|displayport/.test(l) ? 'hdmi'
        : /usb/.test(l) ? 'usb'
          : /built-in|internal|speakers? \(.*(realtek|high definition)|macbook|altoparlanti/.test(l) ? 'builtin' : 'other';
  return { name: name.replace(/\s*\((bluetooth|built-in)\)$/i, ''), kind };
}

async function refreshPlaybackOutput() {
  const now = Date.now();
  if (now - playbackRoute.asked < 3000) return;
  playbackRoute.asked = now;
  let output = null;
  const api = window.pywebview?.api;
  try {
    if (api?.playback_output) {
      const res = await api.playback_output(playerEngine.kind || '');
      output = res?.status === 'ok' ? res.output : null;
    } else if (navigator.mediaDevices?.enumerateDevices) {
      const outs = (await navigator.mediaDevices.enumerateDevices()).filter(d => d.kind === 'audiooutput');
      const def = outs.find(d => d.deviceId === 'default') || outs[0];
      output = browserOutputOf(def?.label);
    }
  } catch (e) { output = null; }
  playbackRoute.output = output;
  renderPlaybackRoute();
}

function renderPlaybackRoute() {
  const text = playbackRouteText(playbackRoute.cast, playbackRoute.output);
  const box = $('np-route');
  if (!box) return;
  box.classList.toggle('hidden', !text);
  const name = $('np-route-name');
  if (name) name.textContent = text;
  box.title = text;
}

(function initPlaybackRoute() {
  playerEngine.addEventListener('play', () => refreshPlaybackOutput());
  navigator.mediaDevices?.addEventListener?.('devicechange', () => { playbackRoute.asked = 0; refreshPlaybackOutput(); });
  // Headphones connect and disconnect while a song plays.
  setInterval(() => {
    if (!document.hidden && playerEngine.hasSource && !$('np-view')?.classList.contains('hidden')) refreshPlaybackOutput();
  }, 15000);
})();

function castButtonsShow(on, title) {
  playbackRoute.cast = on && /^Playing on /.test(title || '') ? title : '';
  renderPlaybackRoute();
  document.body.classList.toggle('plays-elsewhere', !!on);
  renderConnectPanel();
  document.querySelectorAll('.cast-btn').forEach((b) => {
    b.classList.toggle('on', on);
    b.setAttribute('title', title);
  });
}

(function initCastButtons() {
  const buttons = [...document.querySelectorAll('.cast-btn')];
  const show = () => buttons.forEach(b => b.classList.toggle('hidden', !(castAvailable() || connectOthers().length)));
  show();
  window.addEventListener('pywebviewready', show);
  buttons.forEach(btn => btn.addEventListener('click', (e) => {
    e.stopPropagation();
    if (btn.id === 'np-cast-btn') npOpenOutput(btn); else openCastPicker(btn);
  }));
})();

// The track that plays after the current one, or -1: what the native
// engine opens in advance for a gapless change. Repeat-one queues the same
// track; the wrap of a shuffled repeat-all reshuffles, so it is not queued.
function playerUpcomingIndex() {
  if (!playerOrder.length || playerIndex < 0) return -1;
  if (playerRepeat === 'one') return playerIndex;
  if (playerPos + 1 < playerOrder.length) return playerOrder[playerPos + 1];
  if (playerRepeat === 'all' && !playerShuffle) return playerOrder[0];
  return -1;
}

function playerUpcomingPath() {
  // The sleep timer stops at the end: the engine must not go on by itself.
  if (typeof sleepHoldsNext === 'function' && sleepHoldsNext()) return null;
  const next = playerUpcomingIndex();
  return next >= 0 ? (playerQueue[next]?.path || null) : null;
}

// Tells the native engine which file comes next, after anything that
// changes the order (shuffle, repeat, a new queue).
function playerRefreshNext() {
  if (playerEngine.kind === 'native' && playerEngine.hasSource) playerEngine.setNext(playerUpcomingPath());
}

// The native engine went on to the queued file by itself: the page follows
// without loading anything.
function playerOnAdvanced(path) {
  const expected = playerUpcomingIndex();
  const index = expected >= 0 && playerQueue[expected]?.path === path
    ? expected : playerQueue.findIndex(q => q.path === path);
  if (index >= 0) loadPlayerTrack(index, { advanced: true });
}

function playerQualityText() {
  const out = playerEngine.output;
  if (out?.bitstream) return out.label;
  return playerSourceQuality;
}

function playerShowQuality() {
  const el = $('pl-quality');
  if (!el || playerIndex < 0) return;
  el.textContent = playerQualityText();
  const out = playerEngine.output;
  el.title = out?.label
    ? `Output: ${out.label}${out.ao ? ` (${out.ao})` : ''}`
    : 'Played exactly as stored. Formats the window cannot decode are played as a lossless FLAC copy. The operating system may still resample to your output device\'s rate.';
}
