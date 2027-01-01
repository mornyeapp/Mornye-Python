// js/now-playing.js — listening record, Discord/Last.fm now playing, media keys, speed
// and A-B repeat, player settings, equalizer, Link/services, playback stats,
// player keyboard, the Now Playing view, Canvas and lyrics.
// One file because its load-time wiring (initPlayer, initMediaSession) calls
// functions declared further down, which only hoist within a single script.
// Part of the app script: see the note at the top of app.js.

// ── Listening record ────────────────────────────────────────────────────────
// As Mornye mobile records it (core/listening.py): elapsed playing time,
// never a jump of the seek bar; a play counts once per song after 30
// seconds of it; when a song stops being the current one it was played
// through (to the end or past half) or skipped. Sent in pieces: every 30
// seconds heard, and when the song changes or the player closes.
var listenState = null;

function listenNew(item, quality) {
  return { item, quality: quality || '', duration: 0, ms: 0, sent: 0, counted: false, last: null, playing: false, ended: false, started: Date.now() / 1000 };
}

// Adds the time since the last tick while playing; a gap longer than
// `maxGap` (a sleeping machine, a stalled stream) counts only `maxGap`.
function listenAdvance(state, now, playing, maxGap = 3000) {
  if (!state) return state;
  if (state.playing && state.last != null) {
    const gap = now - state.last;
    if (gap > 0) state.ms += Math.min(gap, maxGap);
  }
  state.last = now;
  state.playing = !!playing;
  return state;
}

// What is still to be sent of `state`, or null; marks it sent. `final`
// when the song stops being the current one.
function listenPiece(state, final = false, playMs = 30000) {
  if (!state) return null;
  const ms = Math.max(0, Math.round(state.ms - state.sent));
  const play = !state.counted && state.ms >= playMs;
  let outcome = '';
  if (final && state.ms >= 1000) {
    const half = state.duration > 0 ? state.ms >= state.duration * 500 : state.ms >= playMs;
    outcome = state.ended || half ? 'listened' : 'skipped';
  }
  if (!ms && !play && !outcome) return null;
  state.sent += ms;
  if (play) state.counted = true;
  const it = state.item || {};
  const piece = { path: it.path || '', title: it.title || '', artist: it.artist || '', album: it.album || '', quality: state.quality, ms, play, outcome };
  // The final piece also carries what a Last.fm scrobble needs: the whole
  // time heard, the song's length and when it started (core/scrobbler.py).
  if (outcome) Object.assign(piece, { heard: state.ms / 1000, duration: state.duration || 0, started: state.started || 0 });
  return piece;
}

function listenSend(final = false) {
  const piece = listenPiece(listenState, final);
  if (!piece) return;
  try { window.pywebview?.api?.record_listening?.(piece); } catch (e) { /* the record is best effort */ }
}

function listenTick() {
  if (!listenState) return;
  listenAdvance(listenState, performance.now(), !playerEngine.paused);
  if (listenState.ms - listenState.sent >= 30000 || (!listenState.counted && listenState.ms >= 30000)) listenSend(false);
}

function listenFinish({ ended = false } = {}) {
  if (!listenState) return;
  listenAdvance(listenState, performance.now(), false);
  if (ended) listenState.ended = true;
  listenSend(true);
  listenState = null;
  presenceSync();
}

// ── Now playing, for Discord and Last.fm (api_mixins/integrations.py) ───────
// Told on every change of song, play/pause and seek, gathered over a moment
// and only when something changed. Desktop only: over --web the services
// would be the server's.
var presenceTimer = null, presenceSent = '';

function presenceInfo() {
  if (playerEngine.kind === 'remote') return presenceRemoteInfo();
  const it = listenState?.item;
  if (!it?.title) return null;
  const duration = Number.isFinite(playerEngine.duration) ? playerEngine.duration : (listenState.duration || 0);
  return {
    title: it.title || '', artist: it.artist || '', album: it.album || '', url: it.track_url || '',
    duration: duration || 0, position: playerEngine.currentTime || 0, playing: !playerEngine.paused,
  };
}

// Another device plays and this page remotes it: Discord still shows the
// song, as Spotify does for a Connect device (what plays there is still
// this person listening). The device's own report is the truth; the queue
// here fills what it leaves out.
function presenceRemoteInfo() {
  const state = connect.devices.find(d => d.id === connect.remoteId)?.state;
  const item = playerQueue[playerIndex];
  const track = state?.track?.title ? state.track : item;
  if (!track?.title) return null;
  const durationMs = state?.durationMs || track.durationMs || 0;
  const duration = durationMs ? durationMs / 1000 : (track.duration_s || 0);
  return {
    title: track.title || '', artist: track.artist || '', album: track.album || '',
    url: track.track_url || track.external_url || '',
    duration, position: playerEngine.currentTime || 0, playing: !playerEngine.paused,
  };
}

function presenceSync() {
  if (window.__MORNYE_WEB_MODE__) return;
  clearTimeout(presenceTimer);
  presenceTimer = setTimeout(() => {
    const info = presenceInfo();
    // The start time, rounded, so a playing song is not re-sent every
    // tick; Mornye itself skips what moved by less than a few seconds.
    const key = info
      ? [info.title, info.artist, info.album, info.url, info.playing, Math.round(Date.now() / 1000 - info.position)].join('|')
      : '';
    if (key === presenceSent) return;
    presenceSent = key;
    try { window.pywebview?.api?.set_now_playing?.(info); } catch (e) { /* best effort */ }
  }, 400);
}

// Whether the Player settings put libmpv in charge (and it is there).
function playerNativePreferred() {
  const status = playerNativeStatus;
  return !!playerNative && !!status?.available && (status?.options?.engine || 'auto') !== 'browser';
}

// libmpv plays every song, except a Dolby Atmos one the backend sends to the
// window's engine (WKWebView keeps the Atmos, libmpv drops it): it answers
// `engine: 'browser'` for those. True when libmpv plays this one.
function playerUseEngineFor(res) {
  const target = res.engine === 'browser' ? playerBrowser : playerNative;
  if (playerEngine.active !== target) {
    playerEngine.use(target);
    playerMediaSessionActive(target === playerBrowser);
  }
  return target === playerNative;
}

async function loadPlayerTrack(index, { advanced = false } = {}) {
  const item = playerQueue[index];
  if (!item || playerOff()) return;
  listenFinish();
  playerLog(`Loading "${item.title || item.path}"${advanced ? ' (the engine went on to it by itself)' : ''}`);
  if (!playerWhy) playerBecause(advanced ? 'the next song started' : 'a song was started');
  if (typeof spokenLeave === 'function') spokenLeave(advanced); // js/radio.js
  playerIndex = index;
  if (typeof spokenArm === 'function') spokenArm(item);
  if (playerOrder.length !== playerQueue.length) playerBuildOrder(index);
  else playerPos = playerOrder.indexOf(index);
  const token = ++playerToken;
  if (advanced) playerLoadedToken = token; // the engine already holds it
  // Taken now: a load that fails or is overtaken must not leave it behind.
  const start = castStartAt; castStartAt = 0;
  if (typeof spokenLoadChapters === 'function') spokenLoadChapters(item);
  if (typeof spokenLoadTranscript === 'function') spokenLoadTranscript(item);
  const audio = playerEngine;
  const remote = audio.kind === 'remote';
  const cast = audio.kind === 'cast' || remote;
  // The settings' engine: native even while the window's engine plays a
  // Dolby Atmos song for it (see playerUseEngineFor below).
  const wantNative = !cast && (audio.kind === 'native' || playerNativePreferred());
  let native = audio.kind === 'native';
  // Another device plays: a song picked here (Next, Previous, a row) is a
  // jump there, sent first; the file here, if any, only shows its cover,
  // quality and lyrics. A load that only follows what that device moved on
  // to (connect.applying) sends nothing.
  if (remote && !advanced && !connect.applying) audio.load('', undefined, { index });
  if (remote && !item.path) {
    connectShowRemoteTrack(item);
    markPlayingRow();
    return;
  }
  $('player-bar').classList.remove('hidden');
  document.body.classList.add('has-player');
  document.body.classList.remove('player-idle');
  setPlayerArtwork('');
  const artist = displayArtists(item.artist);
  $('pl-title').textContent = artist ? `${item.title} — ${artist}` : item.title;
  marqueeFit($('pl-title'));
  if (!advanced) $('pl-quality').textContent = 'Preparing…';
  markPlayingRow();
  playerAbReset();
  if (!advanced && !remote) audio.pause();
  // A radio station or a podcast episode streams from its own address
  // (js/radio.js); it is not a file to prepare.
  if (item.stream) {
    if (!(await playSpokenStream(item))) $('pl-quality').textContent = 'Plays on this device only';
    return;
  }
  // A receiver is sent the file as stored (native: no local copy is made).
  const res = await apiSafe(window.pywebview?.api?.prepare_playback?.(item.path, !window.__mornyeWeb, wantNative || cast, wantNative));
  if (token !== playerToken) return; // another track was chosen meanwhile
  if (remote && res?.status !== 'ok') { // it plays there: only the file here is out of reach
    connectShowRemoteTrack(item);
    return;
  }
  if (!res || res.status !== 'ok') {
    $('pl-quality').textContent = 'Cannot play this file';
    toastMgr.error(res?.error || 'Could not play the file.');
    return;
  }
  if (wantNative && !advanced) native = playerUseEngineFor(res);
  // The sleep timer went off while this was being prepared. Asked before the
  // load, which says "play" itself on libmpv and a receiver.
  const halted = typeof sleepStoppedThis === 'function' && sleepStoppedThis();
  if (!advanced && remote) {
    // The jump went out above: this only shows the file.
    playerRemote.silent = true;
    audio.load(res.path, undefined, { index });
    playerRemote.silent = false;
  } else if (!advanced && cast) {
    audio.load(res.path, undefined, {
      title: res.title || item.title, artist: res.artist || item.artist || '', album: res.album || item.album || '',
      duration: item.duration_s || res.info?.duration || 0, start,
    });
  } else if (!advanced) {
    audio.load(native ? res.path : (res.url || ('/api/media?path=' + encodeURIComponent(res.path))),
      native ? playerUpcomingPath() : undefined);
  } else {
    playerRefreshNext();
  }
  playerLoadedToken = token;
  playerSourceQuality = res.quality;
  playerShowQuality();
  // A listen is counted where the music plays, not on a remote.
  if (!remote) {
    listenState = listenNew({ ...item, title: res.title || item.title, artist: res.artist || item.artist, album: res.album || item.album, track_url: res.track_url || item.external_url || '' }, res.quality);
    listenAdvance(listenState, performance.now(), !audio.paused);
  }
  fillNowPlaying(item, res);
  if (halted && !remote) audio.pause(); // libmpv and receivers start on load
  else if (!advanced && !remote) {
    try { await audio.play(); } catch (e) { /* autoplay blocked: the play button works */ }
  }
  playerMediaMetadata(item, res, artist);
}

// ── Media keys and the system's "Now Playing" ───────────────────────────────
// The Media Session is what the keyboard's play/pause/next keys, the macOS
// Now Playing panel, the Windows media overlay and a Bluetooth headset talk
// to, in the desktop window (WebView2, WebKit) as in a browser tab. With the
// native engine the window plays nothing, so the system talks to mpv instead
// (its media-controls) and the page's handlers are taken off: both at once
// would answer every key twice. mpv hands each key back to the page (a
// 'media' event), since the page owns the queue. Where a key also arrives as
// a keydown (WebView2 or GTK with the window focused, some browsers), the
// same press can come twice: from the keydown and from the system, so an
// echo from another source within PLAYER_MEDIA_ECHO_MS is dropped.
// The volume keys are left to the system: on macOS they never reach the
// window, and where they do the system volume moves anyway, so moving
// Mornye's slider too would apply every press twice.
let playerMediaSessionOn = true;
const PLAYER_MEDIA_ECHO_MS = 400;
let playerMediaLast = { family: '', source: '', at: -Infinity };

function playerMediaMetadata(item, res, artist) {
  if (!('mediaSession' in navigator) || !playerMediaSessionOn) return;
  try {
    const cover = res?.cover || '';
    navigator.mediaSession.metadata = new MediaMetadata({
      title: res?.title || item.title,
      artist,
      album: res?.album || item.album || '',
      artwork: cover ? [{ src: cover, sizes: '512x512' }] : [],
    });
  } catch (e) { /* an engine without MediaMetadata artwork support */ }
}

function playerMediaPosition() {
  const audio = playerEngine;
  if (!playerMediaSessionOn) return;
  if (!('mediaSession' in navigator) || !navigator.mediaSession.setPositionState) return;
  if (!Number.isFinite(audio.duration) || audio.duration <= 0) return;
  try {
    navigator.mediaSession.setPositionState({
      duration: audio.duration,
      position: Math.min(audio.currentTime, audio.duration),
      playbackRate: audio.playbackRate || 1,
    });
  } catch (e) { /* position past the end while a track changes */ }
}

// The keydown keys that are media keys, as Media Session actions.
function playerMediaKeyAction(key) {
  switch (key) {
    case 'MediaPlayPause': return 'toggle';
    case 'MediaPlay': return 'play';
    case 'MediaPause': return 'pause';
    case 'MediaStop': return 'stop';
    case 'MediaTrackNext': return 'nexttrack';
    case 'MediaTrackPrevious': return 'previoustrack';
    default: return null;
  }
}

// Play, pause and toggle are one key: the system turns a toggle into play
// or pause.
function playerMediaFamily(action) {
  return ['toggle', 'play', 'pause'].includes(action) ? 'playpause' : action;
}

// True when `action` from `source` is the same press already handled from
// another source (a keydown and the system's command for one key).
function playerMediaIsEcho(last, action, source, now) {
  return last.family === playerMediaFamily(action) && last.source !== source
    && now - last.at < PLAYER_MEDIA_ECHO_MS;
}

// Every media key, whichever way it came: 'session' (Media Session),
// 'native' (mpv) or 'key' (a keydown).
function playerMediaAction(action, source, detail) {
  if (playerOff()) return false;
  const handler = playerMediaHandlers()[action];
  if (!handler) return false;
  const now = performance.now();
  if (playerMediaIsEcho(playerMediaLast, action, source, now)) {
    playerLog(`Media button ${action}${source ? ` from ${source}` : ''} ignored: the same press arrived twice`);
    return true;
  }
  playerMediaLast = { family: playerMediaFamily(action), source, at: now };
  playerLog(`Media button ${action}${source ? ` from ${source}` : ''}`);
  playerBecause(`media button ${action}`);
  handler(detail);
  return true;
}

function playerMediaHandlers() {
  const audio = playerEngine;
  const seekBy = (offset) => {
    if (!audio.hasSource || !Number.isFinite(audio.duration)) return;
    audio.currentTime = Math.max(0, Math.min(audio.duration, audio.currentTime + offset));
    playerMediaPosition();
  };
  return {
    toggle: () => playerToggle(),
    play: () => { if (audio.hasSource) audio.play(); },
    pause: () => audio.pause(),
    stop: () => { audio.pause(); if (audio.hasSource) audio.currentTime = 0; },
    previoustrack: () => playerPrev(),
    nexttrack: () => playerNext(),
    seekbackward: (d) => seekBy(-(d?.seekOffset || 10)),
    seekforward: (d) => seekBy(d?.seekOffset || 10),
    seekto: (d) => {
      if (!audio.hasSource || d?.seekTime == null) return;
      audio.currentTime = d.seekTime;
      playerMediaPosition();
    },
  };
}

function playerMediaSessionActive(on) {
  on = on && !playerOff();
  playerMediaSessionOn = on;
  if (!('mediaSession' in navigator)) return;
  const session = navigator.mediaSession;
  for (const action of Object.keys(playerMediaHandlers())) {
    if (action === 'toggle') continue; // not a Media Session action
    const handler = (d) => playerMediaAction(action, 'session', d);
    try { session.setActionHandler(action, on ? handler : null); } catch (e) { /* not supported here */ }
  }
  if (!on) {
    try { session.metadata = null; session.playbackState = 'none'; } catch (e) { /* read-only here */ }
  }
}

playerEngine.addEventListener('media', (d) => playerMediaAction(d?.action, 'native', d));

// Media keys that arrive as keys (with the window focused). Never typed
// text, so a focused field does not keep them from the player.
document.addEventListener('keydown', (e) => {
  const action = playerMediaKeyAction(e.key);
  if (!action || e.defaultPrevented) return;
  if (playerMediaAction(action, 'key')) e.preventDefault();
});

(function initMediaSession() {
  const audio = playerEngine;
  if (!('mediaSession' in navigator)) return;
  const session = navigator.mediaSession;
  playerMediaSessionActive(true);
  audio.addEventListener('play', () => { if (playerMediaSessionOn) session.playbackState = 'playing'; playerMediaPosition(); });
  audio.addEventListener('pause', () => { if (playerMediaSessionOn) session.playbackState = 'paused'; playerMediaPosition(); });
  audio.addEventListener('loadedmetadata', playerMediaPosition);
  audio.addEventListener('seeked', playerMediaPosition);
})();

function playerToggle() {
  const audio = playerEngine;
  if (!audio.hasSource) return;
  if (!playerWhy) playerBecause('the Play/Pause control');
  audio.paused ? audio.play() : audio.pause();
}

// `auto` is true only when a track ended by itself: then the end of the queue
// stops the music, while the Next button at the end simply does nothing.
function playerNext(auto) {
  if (!playerOrder.length) return;
  if (playerPos + 1 < playerOrder.length) return loadPlayerTrack(playerOrder[playerPos + 1]);
  if (playerRepeat === 'all') {
    if (playerShuffle) playerBuildOrder(null);
    return loadPlayerTrack(playerOrder[0]);
  }
}
function playerEnded() {
  playerLog('Song ended');
  const heard = listenState;
  listenFinish({ ended: true });
  const audio = playerEngine;
  if (typeof sleepSongEnded === 'function' && sleepSongEnded()) {
    // Played again from the bar, it is a new listen.
    if (heard) listenState = listenNew(heard.item, heard.quality);
    return;
  }
  if (playerRepeat === 'one') {
    // The same song again is a new listen.
    if (heard) listenState = listenNew(heard.item, heard.quality);
    playerBecause('Repeat One');
    audio.currentTime = 0; audio.play(); return;
  }
  if (playerRepeat === 'off' && playerPos + 1 >= playerOrder.length) return playerPlaySimilar();
  playerNext(true);
}
// The queue ran out: songs like the last one join it and the music goes on
// (Settings › Playback). Library songs only, never spoken word or radio, and
// not while this page remotes another device.
async function playerPlaySimilar() {
  const seed = playerQueue[playerIndex];
  if (!playerAutoplaySimilar || playerEngine.kind === 'remote' || !seed?.path || seed.stream || npSpokenMode(seed)) return;
  const queue = playerQueue, length = playerOrder.length, token = playerToken;
  const res = await apiSafe(window.pywebview?.api?.get_similar_songs?.(seed.path, queue.map(q => q.path).filter(Boolean)));
  // Something else was started, queued or resumed meanwhile: drop the answer.
  if (token !== playerToken || queue !== playerQueue || length !== playerOrder.length
    || playerRepeat !== 'off' || !playerAutoplaySimilar || playerEngine.kind === 'remote' || !playerEngine.paused
    || (typeof sleepStoppedThis === 'function' && sleepStoppedThis())) return;
  const items = libQueueItems(res?.songs || []);
  if (!items.length) return;
  const start = queue.length;
  queue.push(...items);
  playerOrder.push(...items.map((_, i) => start + i));
  playerBecause('similar songs after the queue');
  loadPlayerTrack(playerOrder[playerPos + 1]);
  connectSchedule(true);
  if (!$('np-queue').classList.contains('hidden')) npRenderQueue();
}
function playerPrev() {
  const audio = playerEngine;
  if (audio.currentTime > 3 || !playerOrder.length) { audio.currentTime = 0; return; }
  if (playerPos > 0) return loadPlayerTrack(playerOrder[playerPos - 1]);
  if (playerRepeat === 'all') return loadPlayerTrack(playerOrder[playerOrder.length - 1]);
  audio.currentTime = 0;
}
function closePlayer() {
  if (typeof resumeSave === 'function') resumeSave(true);
  if (typeof spokenLeave === 'function') spokenLeave(); // js/radio.js
  listenFinish();
  playerToken++;
  const audio = playerEngine;
  audio.clear();
  playerAbReset();
  playerIndex = -1;
  playerShowIdle();
  markPlayingRow();
  connectSchedule(true);
  if ('mediaSession' in navigator && playerMediaSessionOn) {
    navigator.mediaSession.metadata = null;
    navigator.mediaSession.playbackState = 'none';
  }
}

// The player bar stays on screen with nothing playing, as Spotify's does:
// idle it says so, and ✕ (which stops the music) brings it back here.
function playerShowIdle() {
  $('player-bar').classList.remove('hidden');
  document.body.classList.add('player-idle');
  document.body.classList.toggle('has-player', !playerOff());
  $('pl-title').textContent = 'Not playing';
  marqueeFit($('pl-title'));
  $('pl-quality').textContent = '';
  setPlayerArtwork('');
  $('pl-play-icon').innerHTML = '<path d="M8 5v14l11-7z"/>';
  $('pl-cur').textContent = '0:00';
  $('pl-dur').textContent = '0:00';
  const seek = $('pl-seek');
  seek.value = 0;
  amPaint(seek);
  if (typeof renderListenHome === 'function') renderListenHome();
}

(function playerStartIdle() {
  const start = () => { if (playerIndex < 0 && playerEngine.kind !== 'remote') playerShowIdle(); };
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', start, { once: true });
  else start();
})();

// ── Speed and A-B repeat (both engines) ─────────────────────────────────────
// Speed keeps the pitch (the browser's default; mpv's audio-pitch-correction
// unless turned off in Settings → Player). A-B: the first press marks A, the
// second B and starts the loop, the third clears it. mpv loops by itself; the
// window's engine is sent back to A from timeupdate.
const PLAYER_SPEED_MIN = 0.5, PLAYER_SPEED_MAX = 2;
let playerAb = { a: null, b: null };

function playerSpeedStep(current, delta) {
  if (delta === 0) return 1;
  const next = Math.round((current + delta) * 100) / 100;
  return Math.min(PLAYER_SPEED_MAX, Math.max(PLAYER_SPEED_MIN, next));
}

function playerSetSpeed(delta) {
  if (!playerEngine.hasSource) return;
  const speed = playerSpeedStep(playerEngine.playbackRate || 1, delta);
  playerEngine.playbackRate = speed;
  toastMgr.info(`Speed ${speed.toFixed(2)}×`);
}

function playerAbNext(ab, time) {
  if (ab.a == null) return { a: time, b: null };
  if (ab.b == null) return time > ab.a + 0.2 ? { a: ab.a, b: time } : { a: null, b: null };
  return { a: null, b: null };
}

function playerAbCycle() {
  if (!playerEngine.hasSource) return;
  playerAb = playerAbNext(playerAb, playerEngine.currentTime);
  const { a, b } = playerAb;
  playerEngine.setAbLoop(a, b);
  // B is set where playback is now, so it would never be crossed: start the
  // loop from A at once, as mpv's own ab-loop command does.
  if (a != null && b != null) playerEngine.currentTime = a;
  toastMgr.info(a == null ? 'A-B repeat off'
    : b == null ? `A-B repeat: A at ${fmtTime(a)}, press again for B`
      : `A-B repeat ${fmtTime(a)} – ${fmtTime(b)}`);
}

function playerAbReset() {
  if (playerAb.a == null && playerAb.b == null) return;
  playerAb = { a: null, b: null };
  playerEngine.setAbLoop(null, null);
}

playerEngine.addEventListener('timeupdate', () => {
  const { a, b } = playerAb;
  if (playerEngine.kind !== 'browser' || a == null || b == null) return;
  if (playerEngine.currentTime >= b) playerEngine.currentTime = a;
});
playerEngine.addEventListener('advanced', (d) => playerOnAdvanced(d?.path));
playerEngine.addEventListener('timeupdate', () => npSyncChapter());
playerEngine.addEventListener('output', playerShowQuality);
// The Canvas moves only while the music does, as in Spotify.
playerEngine.addEventListener('play', () => npCanvasSync());
playerEngine.addEventListener('pause', () => npCanvasSync());
playerEngine.addEventListener('warning', (d) => { if (d?.message) toastMgr.warning(d.message); });

(function initPlayer() {
  const audio = playerEngine;
  const seek = $('pl-seek');
  audio.addEventListener('timeupdate', () => {
    $('pl-cur').textContent = fmtTime(audio.currentTime);
    if (!playerSeeking && audio.duration) {
      seek.value = Math.round(audio.currentTime / audio.duration * 1000);
      amPaint(seek);
    }
  });
  audio.addEventListener('loadedmetadata', () => {
    $('pl-dur').textContent = fmtTime(audio.duration);
    if (listenState) listenState.duration = audio.duration || 0;
  });
  audio.addEventListener('ended', playerEnded);
  // The listening record follows the clock while the song plays.
  audio.addEventListener('timeupdate', listenTick);
  audio.addEventListener('play', listenTick);
  audio.addEventListener('pause', listenTick);
  window.addEventListener('pagehide', () => { listenTick(); listenSend(false); });
  for (const type of ['play', 'pause', 'seeked', 'loadedmetadata', 'ended']) audio.addEventListener(type, presenceSync);
  for (const type of ['play', 'pause', 'ended']) audio.addEventListener(type, () => renderConnectPanel());
  const icon = $('pl-play-icon');
  const PLAY = '<path d="M8 5v14l11-7z"/>', PAUSE = '<path d="M6 5h4v14H6zM14 5h4v14h-4z"/>';
  // Now Playing's cover steps back while the music is paused (css/views/player.css).
  audio.addEventListener('play', () => { icon.innerHTML = PAUSE; $('np-view').classList.remove('is-paused'); });
  audio.addEventListener('pause', () => { icon.innerHTML = PLAY; $('np-view').classList.add('is-paused'); });
  // A change no command of Mornye's asked for came from the system, the
  // output device or the engine itself: that is the automatic one.
  for (const type of ['play', 'pause']) audio.addEventListener(type, () => {
    if (!playerDetailed()) { playerWhy = null; return; }
    const why = playerTakeReason();
    const title = playerQueue[playerIndex]?.title || '';
    playerLog(`${type === 'play' ? 'Playing' : 'Paused'}${title ? ` "${title}"` : ''}: ${why || 'automatically, not asked for by a control in Mornye'}`);
  });
  audio.addEventListener('error', (d) => {
    if (d?.castRefused && playerCast && castSkipRefused()) {
      toastMgr.warning(`${d.message}. Playing the next song.`);
      return;
    }
    if (!audio.hasSource && !d?.message) return;
    $('pl-quality').textContent = d?.message ? 'Cannot play this file' : 'This window cannot decode the file';
    if (d?.message) toastMgr.error(d.message);
  });
  seek.addEventListener('input', () => {
    playerSeeking = true;
    seek.classList.add('dragging');
    amPaint(seek);
    if (audio.duration) $('pl-cur').textContent = fmtTime(seek.value / 1000 * audio.duration);
  });
  seek.addEventListener('change', () => {
    if (audio.duration) audio.currentTime = seek.value / 1000 * audio.duration;
    playerSeeking = false;
    seek.classList.remove('dragging');
  });
  const setVolume = value => {
    audio.volume = value / 100;
    $('pl-vol').value = value; $('np-vol').value = value;
    amPaint($('pl-vol')); amPaint($('np-vol'));
  };
  $('pl-vol').addEventListener('input', e => setVolume(e.target.value));
  updatePlayerModes();
  $('np-vol').addEventListener('input', e => setVolume(e.target.value));
  setVolume($('pl-vol').value);
  amPaint(seek);

  // Full-screen view: same audio element, its own controls.
  const npSeek = $('np-seek');
  const npIcon = $('np-play-icon');
  audio.addEventListener('timeupdate', () => {
    $('np-cur').textContent = fmtTime(audio.currentTime);
    $('np-rem').textContent = '-' + fmtTime((audio.duration || 0) - audio.currentTime);
    if (!playerSeeking && audio.duration) {
      npSeek.value = Math.round(audio.currentTime / audio.duration * 1000);
      npPaintSeek();
    }
    npSyncLyrics(audio.currentTime);
  });
  audio.addEventListener('play', () => { npIcon.innerHTML = PAUSE; npStartTick(); });
  audio.addEventListener('pause', () => { npIcon.innerHTML = PLAY; });
  npSeek.addEventListener('input', () => {
    playerSeeking = true;
    npSeek.classList.add('dragging');
    npPaintSeek();
    // While dragging, the times follow the bar, as in Apple Music.
    if (audio.duration) {
      const at = npSeek.value / 1000 * audio.duration;
      $('np-cur').textContent = fmtTime(at);
      $('np-rem').textContent = '-' + fmtTime(audio.duration - at);
    }
  });
  npSeek.addEventListener('change', () => {
    if (audio.duration) audio.currentTime = npSeek.value / 1000 * audio.duration;
    playerSeeking = false;
    npSeek.classList.remove('dragging');
  });
  npSeek.addEventListener('blur', () => npSeek.classList.remove('dragging'));
  document.addEventListener('keydown', e => {
    if (e.key === 'Escape' && !$('np-view').classList.contains('hidden')) closeNowPlaying();
  });
})();

// ── Settings → Player (the native engine's options) ─────────────────────────
// Stored by the backend in player-audio.json and applied to mpv the moment
// they change, by their own backend call.
const NP_OPT_UNITS = { replaygain_preamp: ' dB', audio_delay_ms: ' ms' };
let npOptSaveTimer = 0;
let npOptPending = {};

function npOptValue(el) {
  if (el.type === 'checkbox') return el.checked;
  if (el.type === 'range') return Number(el.value);
  return el.value;
}

function npOptShowValue(name, value) {
  const out = document.querySelector(`[data-np-value="${name}"]`);
  if (out) out.textContent = `${value > 0 && name === 'replaygain_preamp' ? '+' : ''}${value}${NP_OPT_UNITS[name] || ''}`;
}

// Dolby Atmos through Windows is a Windows setting.
{ const row = $('np-opt-windows-dolby-row'); if (row && /Windows/.test(navigator.userAgent || '')) row.classList.remove('hidden'); }

function npOptFill(options) {
  if (!options) return;
  document.querySelectorAll('#tc-sound [data-np-opt]').forEach(el => {
    const name = el.dataset.npOpt;
    if (!(name in options)) return;
    if (el.type === 'checkbox') el.checked = !!options[name];
    else el.value = String(options[name]);
    if (el.type === 'range') { amPaint(el); npOptShowValue(name, options[name]); }
  });
  document.querySelectorAll('#tc-sound [data-np-spdif]').forEach(el => {
    el.checked = (options.spdif || []).includes(el.dataset.npSpdif);
  });
  document.querySelectorAll('#np-eq .np-eq-slider').forEach(el => {
    el.value = String(options.eq_gains?.[Number(el.dataset.band)] ?? 0);
    amPaint(el);
  });
  npPeqShowMode(options.eq_mode);
  npPeqRender(options.eq_filters || []);
  npOptState(options);
  npEqRefresh();
}

// ── Parametric equalizer ────────────────────────────────────────────────────
// Up to 20 peak/shelf filters with exact values, and the AutoEQ / Equalizer
// APO text list in and out (core/native_player.py parse_filter_list).
const NP_PEQ_MAX = 20;
const NP_PEQ_TYPES = [['peak', 'Peak'], ['lowshelf', 'Low shelf'], ['highshelf', 'High shelf']];

function npPeqShowMode(mode) {
  const parametric = mode === 'parametric';
  document.querySelectorAll('#tc-sound .np-eq-graphic').forEach(el => el.classList.toggle('hidden', parametric));
  document.querySelectorAll('#tc-sound .np-eq-parametric').forEach(el => el.classList.toggle('hidden', !parametric));
  const hint = $('np-eq-mode-hint');
  if (hint) hint.textContent = parametric
    ? 'Parametric: up to 20 filters, 20 Hz to 20 kHz, ±24 dB, Q 0.1 to 20.'
    : 'Graphic: ten bands, lowered by the highest point of the curve so they cannot clip.';
  npEqRefresh();
}

function npPeqRow(f, i) {
  const types = NP_PEQ_TYPES.map(([v, label]) => `<option value="${v}"${f.type === v ? ' selected' : ''}>${label}</option>`).join('');
  return `<div class="np-peq-row" data-index="${i}">
    <input type="checkbox" class="np-peq-on" ${f.enabled === false ? '' : 'checked'} aria-label="Filter ${i + 1} on">
    <select class="np-peq-type" aria-label="Filter ${i + 1} type">${types}</select>
    <input type="number" class="np-peq-freq" min="20" max="20000" step="1" value="${Number(f.freq) || 1000}" aria-label="Filter ${i + 1} frequency, Hz">
    <input type="number" class="np-peq-gain" min="-24" max="24" step="0.1" value="${Number(f.gain) || 0}" aria-label="Filter ${i + 1} gain, dB">
    <input type="number" class="np-peq-q" min="0.1" max="20" step="0.01" value="${Number(f.q) || 0.707}" aria-label="Filter ${i + 1} Q">
    <button type="button" class="np-peq-remove" data-onclick="npPeqRemove(this)" aria-label="Remove filter ${i + 1}" title="Remove">×</button>
  </div>`;
}

function npPeqRender(filters) {
  const list = $('np-peq-list');
  if (!list) return;
  list.innerHTML = filters.length
    ? filters.map(npPeqRow).join('')
    : '<div class="np-peq-empty">No filters yet. Add one, or load an AutoEQ list.</div>';
  const add = $('np-peq-add');
  if (add) add.disabled = filters.length >= NP_PEQ_MAX;
  npEqRefresh();
  if (playerNativeStatus && !playerNativeStatus.available) npOptState(playerNativeStatus.options);
}

function npPeqCollect() {
  return [...document.querySelectorAll('#np-peq-list .np-peq-row')].map(row => ({
    type: row.querySelector('.np-peq-type').value,
    freq: eqValue('freq', row.querySelector('.np-peq-freq').value),
    gain: eqValue('gain', row.querySelector('.np-peq-gain').value),
    q: eqValue('q', row.querySelector('.np-peq-q').value),
    enabled: row.querySelector('.np-peq-on').checked,
  }));
}

function npPeqAdd() {
  const filters = npPeqCollect();
  if (filters.length >= NP_PEQ_MAX) return;
  filters.push({ type: 'peak', freq: 1000, gain: 0, q: 0.707, enabled: true });
  npPeqRender(filters);
  npOptQueue({ eq_filters: filters }, 0);
}

function npPeqRemove(btn) {
  const filters = npPeqCollect();
  filters.splice(Number(btn.closest('.np-peq-row')?.dataset.index), 1);
  npPeqRender(filters);
  npOptQueue({ eq_filters: filters }, 0);
}

async function npPeqImport(text) {
  const api = window.pywebview?.api;
  if (!api?.native_player_eq_import) return;
  let res;
  try { res = await api.native_player_eq_import(String(text || '')); } catch (e) { res = { status: 'error', error: String(e) }; }
  if (res?.status !== 'ok') { toastMgr.error(res?.error || 'Could not read the filter list.'); return; }
  if (playerNativeStatus) playerNativeStatus.options = res.options;
  npOptFill(res.options);
  showToast(`${res.imported} filter${res.imported === 1 ? '' : 's'} loaded.`, 'success');
}

function npPeqApplyText() { npPeqImport($('np-peq-text').value); }

function npPeqPickFile() { $('np-peq-file').click(); }

function npPeqLoadFile(input) {
  const file = input.files?.[0];
  input.value = '';
  if (!file) return;
  if (file.size > 64000) { toastMgr.error('That file is too large to be a filter list.'); return; }
  const reader = new FileReader();
  reader.onload = () => npPeqImport(reader.result);
  reader.onerror = () => toastMgr.error('Could not read the file.');
  reader.readAsText(file);
}

async function npPeqExport() {
  const wrap = $('np-peq-text-wrap');
  if (!wrap.classList.contains('hidden')) { wrap.classList.add('hidden'); return; }
  // Unsaved edits first, so the list shows what the rows show.
  clearTimeout(npOptSaveTimer);
  await npOptFlush();
  const api = window.pywebview?.api;
  let res = null;
  try { res = await api?.native_player_eq_export?.(); } catch (e) { res = null; }
  $('np-peq-text').value = res?.text || '';
  wrap.classList.remove('hidden');
}

async function npPeqCopy() {
  const text = $('np-peq-text').value;
  if (await copyText(text)) showToast('Filter list copied.', 'success');
  else { $('np-peq-text').select(); toastMgr.error('Could not copy: select the text and copy it by hand.'); }
}

// What can be set right now: without libmpv (or with the window's engine
// chosen) the native-only sections are greyed out and say why.
function npOptState(options) {
  const st = playerNativeStatus;
  const note = $('np-engine-note');
  let message = '';
  if (window.__mornyeWeb) message = 'In the web interface the browser plays the music on your device; these settings apply to the desktop app.';
  else if (!st?.available) message = `Native engine unavailable: ${st?.reason || 'libmpv not found'}. Install libmpv to use the settings below (see the guide, "Player").`;
  else if ((options?.engine || st.options?.engine) === 'browser') message = 'The window\'s own engine is selected: the settings below apply when the native engine plays.';
  if (note) { note.textContent = message; note.classList.toggle('hidden', !message); }
  const off = !!window.__mornyeWeb || !st?.available;
  document.querySelectorAll('#tc-sound .np-native-only').forEach(sec => {
    sec.classList.toggle('np-disabled', off);
    sec.querySelectorAll('input, select, button, textarea').forEach(el => { el.disabled = off; });
  });
  $('np-opt-engine').disabled = !!window.__mornyeWeb;
}

// A device's name in the menu. macOS lists each device under two drivers
// (coreaudio/…, avfoundation/…) with the same description, Windows under
// wasapi/… only: when a description repeats, the driver tells them apart.
function npDeviceLabel(device, devices) {
  if (device.name === 'auto') return 'System default';
  const same = devices.filter(d => d.description === device.description).length;
  return same > 1 ? `${device.description} (${device.name.split('/')[0]})` : device.description;
}

async function loadPlayerSettings() {
  const api = window.pywebview?.api;
  if (window.__mornyeWeb || !api?.native_player_status) { npOptState(null); return; }
  try { playerNativeStatus = await api.native_player_status(); } catch (e) { playerNativeStatus = null; }
  npOptFill(playerNativeStatus?.options);
  if (!playerNativeStatus?.available) return;
  npHeadphonesRefresh();
  try {
    const res = await api.native_player_devices();
    const select = $('np-opt-audio_device');
    const current = playerNativeStatus.options.audio_device || 'auto';
    const devices = res?.devices || [];
    if (!devices.some(d => d.name === current)) devices.push({ name: current, description: `${current} (not connected)` });
    select.innerHTML = devices.map(d => `<option value="${escHtml(d.name)}">${escHtml(npDeviceLabel(d, devices))}</option>`).join('');
    select.value = current;
  } catch (e) { /* the list stays at "System default" */ }
}

// ── Mornye Link (api_mixins/link.py) ─────────────────────────────────────
// Every call answers with the same status, so one renderer draws the
// section. While the Player tab is open it is re-read every 2 s: a phone
// pairing, connecting or the PIN running out shows up without a click.
let g_linkPoll = null;
let g_linkPinShown = '';

function stopLinkPolling() { clearInterval(g_linkPoll); g_linkPoll = null; stopIntegrationPolling(); }

// ── Services: Discord and Last.fm (api_mixins/integrations.py) ────────────
// Desktop only. A connection is made in the background, so the status is
// asked again every few seconds while Settings › App is open.
var g_integrationPoll = null;

function stopIntegrationPolling() { clearInterval(g_integrationPoll); g_integrationPoll = null; }

function openServiceUrl(url) {
  if (window.pywebview?.api?.open_url) window.pywebview.api.open_url(url);
  else window.open(url, '_blank', 'noopener');
}

function renderServiceStatus(id, connected, enabled, text) {
  const el = $(id);
  if (!el) return;
  el.classList.toggle('on', !!connected);
  el.classList.toggle('waiting', !connected && !!enabled);
  const label = el.querySelector('.svc-text');
  if (label) label.textContent = text || 'Off';
}

function renderDiscordPresence(s) {
  if (!s || s.status !== 'ok') return;
  const box = $('discord-enabled'), id = $('discord-app-id'), art = $('discord-artwork');
  if (box) box.checked = !!s.enabled;
  if (id && document.activeElement !== id) id.value = s.application_id || '';
  if (art) art.checked = !!s.show_artwork;
  if (id) id.disabled = !s.enabled;
  if (art) art.disabled = !s.enabled;
  renderServiceStatus('discord-status', s.connected, s.enabled, s.status_text);
}

async function loadIntegrationSettings() {
  const api = window.pywebview?.api;
  const available = !window.__MORNYE_WEB_MODE__ && !!api?.get_discord_presence;
  $('listening-services')?.classList.toggle('hidden', !available);
  $('discord-section')?.classList.toggle('hidden', !available);
  $('lastfm-section')?.classList.toggle('hidden', !available || !api?.get_lastfm);
  $('librefm-section')?.classList.toggle('hidden', !available || !api?.get_librefm);
  $('listenbrainz-section')?.classList.toggle('hidden', !available || !api?.get_listenbrainz);
  if (!available) return;
  renderDiscordPresence(await linkCall('get_discord_presence'));
  renderLastFm(await linkCall('get_lastfm'));
  if (api.get_librefm) renderLibreFm(await linkCall('get_librefm'));
  if (api.get_listenbrainz) renderListenBrainz(await linkCall('get_listenbrainz'));
  if (!g_integrationPoll && settingsGroupShown('app')) {
    g_integrationPoll = setInterval(
      () => (settingsGroupShown('app') ? loadIntegrationSettings() : stopIntegrationPolling()), 4000);
  }
}

// ── Services: Last.fm (core/scrobbler.py) ──────────────────────────────────
function renderLastFm(s) {
  if (!s || s.status !== 'ok') return;
  const box = $('lastfm-enabled'), key = $('lastfm-key'), secret = $('lastfm-secret');
  if (box) box.checked = !!s.enabled;
  if (key && document.activeElement !== key) key.value = s.api_key || '';
  if (secret && document.activeElement !== secret) {
    secret.value = '';
    secret.placeholder = s.has_secret ? 'Saved — type to replace' : 'Not set';
  }
  for (const el of [key, secret]) if (el) el.disabled = !s.enabled;
  // With the Mornye app's key in the build, the user's is optional: Connect
  // works with nothing pasted, and clearing the key field goes back to it.
  const label = $('lastfm-key-label'), hint = $('lastfm-key-hint');
  if (label) label.textContent = s.built_in ? 'Your own API key' : 'API key';
  if (hint && s.built_in) {
    hint.textContent = 'Optional: Mornye connects with its own. Paste a key and shared secret from your own Last.fm API account to use it instead; clear the key to go back.';
  }
  if (key) key.placeholder = s.built_in ? 'Mornye\'s own' : '';
  const connect = $('lastfm-connect');
  if (connect) {
    connect.classList.toggle('hidden', !!s.connected);
    connect.disabled = !s.enabled || !(s.can_connect ?? (s.api_key && s.has_secret)) || !!s.authorising;
    connect.textContent = s.authorising ? 'Waiting…' : 'Connect…';
  }
  $('lastfm-disconnect')?.classList.toggle('hidden', !s.connected);
  $('lastfm-retry')?.classList.toggle('hidden', !s.connected || !s.pending);
  const pending = $('lastfm-pending');
  if (pending) {
    pending.classList.toggle('hidden', !s.pending);
    pending.textContent = s.pending ? `${s.pending} scrobble${s.pending === 1 ? '' : 's'} waiting to be sent` : '';
  }
  renderServiceStatus('lastfm-status', s.connected, s.enabled, s.status_text);
}

async function lastFmCall(name, ...args) {
  let res = null;
  try { res = await window.pywebview?.api?.[name]?.(...args); } catch (e) { res = { error: String(e) }; }
  if (res?.status !== 'ok') { toastMgr.error(res?.error || 'Last.fm did not answer.'); return null; }
  renderLastFm(res);
  return res;
}

function saveLastFm(setting, value) {
  const changes = { enabled: null, api_key: null, secret: null, [setting]: value };
  // An emptied secret field means "keep it": the stored one is never shown.
  if (setting === 'secret' && !String(value || '').trim()) return;
  return lastFmCall('save_lastfm', changes.enabled, changes.api_key, changes.secret);
}

async function connectLastFm() {
  const res = await lastFmCall('connect_lastfm');
  if (res) toastMgr.info?.('Approve Mornye on the Last.fm page that just opened.');
}

function disconnectLastFm() { return lastFmCall('disconnect_lastfm'); }
function retryLastFm() { return lastFmCall('retry_lastfm'); }

// "3 scrobbles waiting to be sent", under a service's Account row.
function renderServicePending(id, count, noun) {
  const el = $(id);
  if (!el) return;
  el.classList.toggle('hidden', !count);
  el.textContent = count ? `${count} ${noun}${count === 1 ? '' : 's'} waiting to be sent` : '';
}

async function serviceCall(name, render, fallback, ...args) {
  let res = null;
  try { res = await window.pywebview?.api?.[name]?.(...args); } catch (e) { res = { error: String(e) }; }
  if (res?.status !== 'ok') { toastMgr.error(res?.error || fallback); return null; }
  render(res);
  return res;
}

// ── Services: Libre.fm (core/scrobbler.py, the Last.fm API on libre.fm) ────
function renderLibreFm(s) {
  if (!s || s.status !== 'ok') return;
  const box = $('librefm-enabled');
  if (box) box.checked = !!s.enabled;
  const connect = $('librefm-connect');
  if (connect) {
    connect.classList.toggle('hidden', !!s.connected);
    connect.disabled = !s.enabled || !!s.authorising;
    connect.textContent = s.authorising ? 'Waiting…' : 'Connect…';
  }
  $('librefm-disconnect')?.classList.toggle('hidden', !s.connected);
  $('librefm-retry')?.classList.toggle('hidden', !s.connected || !s.pending);
  renderServicePending('librefm-pending', s.pending, 'scrobble');
  renderServiceStatus('librefm-status', s.connected, s.enabled, s.status_text);
}
const libreFmCall = (name, ...args) => serviceCall(name, renderLibreFm, 'Libre.fm did not answer.', ...args);
function saveLibreFm(enabled) { return libreFmCall('save_librefm', enabled); }
async function connectLibreFm() {
  const res = await libreFmCall('connect_librefm');
  if (res) toastMgr.info?.('Approve Mornye on the Libre.fm page that just opened.');
}
function disconnectLibreFm() { return libreFmCall('disconnect_librefm'); }
function retryLibreFm() { return libreFmCall('retry_librefm'); }

// ── Services: ListenBrainz (core/listenbrainz.py) ──────────────────────────
function renderListenBrainz(s) {
  if (!s || s.status !== 'ok') return;
  const box = $('listenbrainz-enabled'), token = $('listenbrainz-token'), server = $('listenbrainz-server');
  if (box) box.checked = !!s.enabled;
  if (token && document.activeElement !== token) {
    token.value = '';
    token.placeholder = s.has_token ? 'Saved — type to replace' : 'Not set';
  }
  if (server && document.activeElement !== server) server.value = s.server || '';
  for (const el of [token, server]) if (el) el.disabled = !s.enabled;
  $('listenbrainz-disconnect')?.classList.toggle('hidden', !s.connected);
  $('listenbrainz-retry')?.classList.toggle('hidden', !s.connected || !s.pending);
  renderServicePending('listenbrainz-pending', s.pending, 'listen');
  renderServiceStatus('listenbrainz-status', s.connected, s.enabled, s.status_text);
}
const listenBrainzCall = (name, ...args) => serviceCall(name, renderListenBrainz, 'ListenBrainz did not answer.', ...args);
function saveListenBrainz(setting, value) {
  const changes = { enabled: null, token: null, server: null, [setting]: value };
  // An emptied token field means "keep it": the saved one is never shown.
  if (setting === 'token' && !String(value || '').trim()) return;
  return listenBrainzCall('save_listenbrainz', changes.enabled, changes.token, changes.server);
}
function disconnectListenBrainz() { return listenBrainzCall('disconnect_listenbrainz'); }
function retryListenBrainz() { return listenBrainzCall('retry_listenbrainz'); }

async function saveDiscordPresence(setting, value) {
  const changes = { enabled: null, application_id: null, show_artwork: null, [setting]: value };
  let res = null;
  try { res = await window.pywebview?.api?.save_discord_presence?.(changes.enabled, changes.application_id, changes.show_artwork); } catch (e) { res = { error: String(e) }; }
  if (res?.status !== 'ok') { toastMgr.error(res?.error || 'Could not save the Discord settings.'); return; }
  renderDiscordPresence(res);
}

async function linkCall(name, ...args) {
  const api = window.pywebview?.api;
  if (!api?.[name]) return null;
  try {
    const res = await api[name](...args);
    // --web multi-user answers non-admins "Not found": no section for them.
    return res && !res.error ? res : null;
  } catch (e) { return null; }
}

// Settings → Mornye Connect: this device's name, and (--web) the server
// speaker switch, which only admins get an answer for.
async function loadConnectSettings() {
  const section = $('connect-section');
  if (!section) return;
  section.classList.toggle('hidden', !connect.ready);
  if (!connect.ready) { $('connect-more')?.classList.add('hidden'); return; }
  const input = $('connect-name');
  if (document.activeElement !== input) input.value = connect.name || '';
  const status = await linkCall('connect_speaker_status');
  const row = $('connect-speaker-row');
  $('connect-more')?.classList.toggle('hidden', !status?.supported);
  row.classList.toggle('hidden', !status?.supported);
  $('connect-web-players-row')?.classList.toggle('hidden', !status?.supported);
  if (!status?.supported) return;
  const web = $('connect-web-players');
  if (web) {
    web.checked = !!status.webPlayers;
    web.disabled = !!status.webPlayersForced;
    $('connect-web-players-hint').textContent = status.webPlayersForced
      ? 'Off through MORNYE_CONNECT_WEB_PLAYERS.'
      : 'Pages of this server show up in "Play on" on your phones and other devices. Turn off for a server nobody listens at, such as a NAS. Admins only.';
  }
  const box = $('connect-speaker');
  box.checked = !!status.enabled;
  box.disabled = !!status.forced || (!status.available && !status.enabled);
  $('connect-speaker-hint').textContent = status.forced
    ? 'On through MORNYE_CONNECT_SERVER_SPEAKER.'
    : status.available
      ? 'The server plays out loud through its own audio output when picked in "Play on". Admins only.'
      : `Unavailable: ${status.reason || 'libmpv was not found on the server'}.`;
}

async function connectSaveName(value) {
  const name = String(value || '').trim();
  if (!name || !connect.ready) return;
  try { localStorage.setItem(CONNECT_NAME_KEY, name); } catch (e) {}
  const res = await connectApi()?.connect_rename(connect.id, name);
  // The desktop window's name is this computer's Link name too; with
  // MORNYE_LINK_NAME set that one stays, and the field shows it.
  const saved = res?.devices?.find(d => d.id === connect.id)?.name || name;
  if (res?.status === 'ok') {
    connect.name = saved; connectDevices(res);
    if ($('connect-name')) $('connect-name').value = saved;
    toastMgr.success('Name saved.');
  }
}

async function connectToggleSpeaker(on) {
  const res = await linkCall('connect_speaker_set', !!on);
  if (!res || res.status !== 'ok') toastMgr.error(res?.error || 'Only an admin can change this.');
  loadConnectSettings();
}

async function connectToggleWebPlayers(on) {
  const res = await linkCall('connect_web_players_set', !!on);
  if (!res || res.status !== 'ok') toastMgr.error(res?.error || 'Only an admin can change this.');
  loadConnectSettings();
}

// ── Settings → Mornye Link → Sync profile / Sync settings ──
// core/connect/link_preferences.py: the phone's profile and app settings,
// exchanged while each switch is on (both off until turned on).
let linkSync = null;

async function loadLinkSync() {
  const status = await linkCall('link_sync_status');
  if (status) renderLinkSync(status);
  return status;
}

function renderLinkSync(s) {
  linkSync = s;
  const box = $('link-sync-profile');
  if (!box) return;
  box.checked = !!s.syncProfile;
  $('link-sync-settings').checked = !!s.syncSettings;
  $('link-profile-row').classList.toggle('hidden', !s.syncProfile);
  const name = $('link-profile-name');
  if (document.activeElement !== name) name.value = s.profile?.name || '';
  const photo = $('link-profile-photo');
  const url = /^data:image\/png;base64,/.test(s.profile?.photo || '') ? s.profile.photo : '';
  photo.style.backgroundImage = url ? `url("${url}")` : '';
  photo.textContent = url ? '' : (s.profile?.name || '?').trim().charAt(0).toUpperCase();
  $('link-profile-remove').classList.toggle('hidden', !url);
  applyLinkSyncedSettings(s);
}

// The synced settings this app has a place for: the lyrics translation
// language preselects the tag editor's "Translate to".
function applyLinkSyncedSettings(s) {
  if (!s?.syncSettings) return;
  const lang = s.settings?.lyricsTranslationLanguage;
  const sel = $('tagedit-lang');
  if (lang && sel && [...sel.options].some(o => o.value === lang)) sel.value = lang;
}

async function toggleLinkSync(group, on) {
  const status = await linkCall('link_set_sync', group, !!on);
  if (status) renderLinkSync(status);
  else loadLinkSync();
}

async function saveLinkProfileName(value) {
  const status = await linkCall('link_set_profile', String(value || '').trim(), '', false);
  if (status) { renderLinkSync(status); toastMgr.success('Profile saved.'); }
}

function pickLinkProfilePhoto() { $('link-profile-file')?.click(); }

// A chosen picture, cropped square and saved as a 512-pixel PNG.
async function setLinkProfilePhoto(input) {
  const file = input.files?.[0];
  input.value = '';
  if (!file) return;
  try {
    const bitmap = await createImageBitmap(file);
    const side = Math.min(bitmap.width, bitmap.height);
    const canvas = document.createElement('canvas');
    canvas.width = canvas.height = Math.min(512, side);
    canvas.getContext('2d').drawImage(bitmap, (bitmap.width - side) / 2, (bitmap.height - side) / 2, side, side, 0, 0, canvas.width, canvas.height);
    const status = await linkCall('link_set_profile', null, canvas.toDataURL('image/png'), false);
    if (status) renderLinkSync(status);
    else toastMgr.error('Could not save the picture.');
  } catch (e) { toastMgr.error('That picture could not be read.'); }
}

async function removeLinkProfilePhoto() {
  const status = await linkCall('link_set_profile', null, '', true);
  if (status) renderLinkSync(status);
}

// A phone's profile or settings arrived (link_preferences.py PAGE_EVENT).
window.app_link_preferences_changed = () => { loadLinkSync(); };

async function loadLinkSettings() {
  const status = await linkCall('link_status');
  $('link-section')?.classList.toggle('hidden', !status);
  $('link-more')?.classList.toggle('hidden', !status);
  if (!status) return;
  renderLink(status);
  loadLinkSync();
  loadLinkComputers();
  if (!g_linkPoll && settingsGroupShown('devices')) {
    g_linkPoll = setInterval(async () => {
      if (!settingsGroupShown('devices')) {
        stopLinkPolling();
        return;
      }
      const next = await linkCall('link_status');
      if (next) renderLink(next);
      loadLinkComputers();
    }, 2000);
  }
}

function linkAgo(ms) {
  if (!ms) return 'never';
  const s = Math.max(0, Math.round((Date.now() - ms) / 1000));
  if (s < 60) return 'just now';
  if (s < 3600) return `${Math.round(s / 60)} min ago`;
  if (s < 86400) return `${Math.round(s / 3600)} h ago`;
  return new Date(ms).toLocaleDateString();
}

const LINK_ENDED = {
  paired: 'Paired.',
  expired: 'The PIN expired.',
  attempts: 'Too many wrong PINs: show a new one.',
};

// The six digits both devices show when one connects without a PIN.
function linkCode(code) {
  return String(code || '').replace(/^(\d{3})(\d{3})$/, '$1\u00a0$2');
}

function renderLink(s) {
  const on = !!s.enabled;
  $('link-enabled').checked = on;
  const running = on && s.running;
  $('link-address-row').classList.toggle('hidden', !running);
  $('link-pair-row').classList.toggle('hidden', !running);
  $('link-devices').classList.toggle('hidden', !(s.devices || []).length);

  const err = $('link-error');
  const missing = (s.missingVolumes || []).join(', ');
  const message = on && !s.running
    ? (s.error || 'Starting…')
    : missing
      ? `${missing} is not mounted, so phones cannot play the songs on it. In Finder use Go ▸ Connect to Server (⌘K).`
      : '';
  err.textContent = message;
  err.classList.toggle('hidden', !message);

  if (running) {
    $('link-address').innerHTML = (s.addresses || []).map(a => `<code>${escHtml(a)}</code>`).join('')
      || `<code>port ${escHtml(String(s.port))}</code>`;
    if (s.publicAddress) {
      $('link-address').innerHTML += `<br><span>Public passthrough: </span><code>${escHtml(s.publicAddress)}</code>`;
    }
    $('link-address-hint').textContent = s.discovery
      ? 'The phone finds it on the same Wi-Fi; or add it by address'
      : s.discoveryError
        ? 'The phone cannot find it by itself here: add it by address'
        : 'Announcing it on the Wi-Fi…';
  }

  // The PIN, its countdown and the certificate code the phone shows too.
  const pin = $('link-pin');
  const btn = $('link-pair-btn');
  if (s.pairing) {
    const left = Math.max(0, Math.round((s.pairing.expiresMs - Date.now()) / 1000));
    const mmss = `${Math.floor(left / 60)}:${String(left % 60).padStart(2, '0')}`;
    pin.innerHTML = `<span class="link-pin-code">${escHtml(s.pairing.pin.replace(/(\d{3})(\d{3})/, '$1 $2'))}</span>`
      + `<span class="link-pin-meta">Code ${escHtml(s.shortFingerprint)} · ${mmss}</span>`;
    pin.classList.remove('hidden');
    btn.textContent = 'Cancel';
    g_linkPinShown = s.pairing.pin;
  } else {
    pin.classList.add('hidden');
    btn.textContent = 'Show PIN';
    if (g_linkPinShown) {
      g_linkPinShown = '';
      const said = LINK_ENDED[s.pairingEnded];
      if (said) showToast(said, s.pairingEnded === 'paired' ? 'success' : 'info');
    }
  }

  // Devices asking to connect without a PIN (also asked in a dialog).
  const requests = running ? (s.requests || []) : [];
  $('link-requests').classList.toggle('hidden', !requests.length);
  $('link-requests').innerHTML = requests.map(r => `
    <div class="link-device">
      <span class="link-device-dot on" aria-hidden="true"></span>
      <span class="link-device-name">${escHtml(r.name)} wants to connect<small>${escHtml(r.platform)} · ${escHtml(r.address)} · code ${escHtml(linkCode(r.code))}</small></span>
      <span class="link-device-actions">
        <button class="act-btn secondary" type="button" data-request="${escHtml(r.id)}" data-onclick="answerLinkRequest(this, false)">Deny</button>
        <button class="act-btn" type="button" data-request="${escHtml(r.id)}" data-onclick="answerLinkRequest(this, true)">Allow</button>
      </span>
    </div>`).join('');
  $('link-trust-row').classList.toggle('hidden', !on);
  $('link-trust').checked = !!s.trustNetwork;
  renderLinkDownloads(s, on);
  $('link-send-format-row').classList.toggle('hidden', !on);
  $('link-send-format').value = s.sendFormat || '';
  renderLinkDirect(s);

  renderLinkDevices(s.devices || []);
  loadLinkTransferStatus();
  loadLinkLibraryJobs();
}

// What a paired device may do here (core/link_permissions.py): the groups
// of the page, and what each switch needs on first.
const LINK_PERMISSIONS = [
  { group: 'Playback', name: 'player', title: 'Control the player', needs: [],
    hint: 'See what plays here, play, pause, skip, change the queue and play together' },
  { group: 'Library', name: 'catalog', title: 'Browse the Library', needs: [],
    hint: 'Browse and search the songs here, with their covers and lyrics' },
  { group: 'Library', name: 'stream', title: 'Play songs', needs: ['catalog'],
    hint: 'Play and download the songs here' },
  { group: 'Library', name: 'transfers', title: 'Copy songs', needs: ['catalog', 'stream'],
    hint: 'Copy songs between the devices, show its own songs here and send links here to download or open' },
  { group: 'Sync', name: 'collections', title: 'Playlists, Loved songs and history', needs: ['catalog'],
    hint: 'Keep playlists, Loved songs, favorite artists and listening history the same on both' },
  { group: 'Sync', name: 'settings', title: 'Profile and settings', needs: [],
    hint: 'Keep the name, picture, sound and app settings the same on both' },
  { group: 'Files', name: 'files', title: 'Change and delete files', needs: ['catalog'],
    hint: 'Edit tags, convert, rename and delete the song files here' },
];
const linkPermissionsOpen = new Set();
let linkDevices = [];
let linkDevicesHtml = '';
let linkPlayerOff = false; // of the account that owns Link (link_server.py)

function linkPermissionRows(d) {
  let group = '';
  return LINK_PERMISSIONS.map(p => {
    const missing = LINK_PERMISSIONS.find(o => p.needs.includes(o.name) && !d.chosen.includes(o.name));
    const heading = p.group === group ? '' : `<div class="link-permission-group">${p.group}</div>`;
    group = p.group;
    const off = linkPlayerOff && p.name === 'player';
    const hint = off ? 'Off because the player is turned off (Settings › App)'
      : missing ? `Turn on ${missing.title} first` : p.hint;
    return `${heading}<label class="s-row">
        <span class="s-label">${p.title}<small>${hint}</small></span>
        <span class="toggle">
          <input type="checkbox" data-key="${escHtml(d.deviceId)} ${p.name}" data-device="${escHtml(d.deviceId)}" data-permission="${p.name}" data-onchange="setLinkPermission(this)"${d.permissions.includes(p.name) ? ' checked' : ''}${missing || off ? ' disabled' : ''}>
          <span class="toggle-sl"></span>
        </span>
      </label>`;
  }).join('');
}

function linkDeviceRow(d) {
  const id = escHtml(d.deviceId);
  const name = escHtml(d.name);
  const open = linkPermissionsOpen.has(d.deviceId);
  const limited = LINK_PERMISSIONS.some(p => !d.permissions.includes(p.name)
    && !(linkPlayerOff && p.name === 'player'));
  return `
    <div class="link-device">
      <span class="link-device-dot${d.connected ? ' on' : ''}" aria-hidden="true"></span>
      <span class="link-device-name">${name}<small>${escHtml(d.platform)} · ${d.connected ? 'connected' : `seen ${escHtml(linkAgo(d.lastSeenMs))}`}${limited ? ' · Limited access' : ''}</small></span>
      <span class="link-device-actions">
        <button class="act-btn secondary" type="button" aria-expanded="${open}" aria-label="Permissions of ${name}" data-key="${id} permissions" data-device="${id}" data-onclick="toggleLinkPermissions(this)">Permissions</button>
        <button class="act-btn secondary" type="button" data-key="${id} unpair" data-device="${id}" data-name="${name}" data-onclick="revokeLinkDevice(this)">Unpair</button>
      </span>
    </div>${open ? `
    <div class="link-permissions" role="group" aria-label="Permissions of ${name}">
      <p>What ${name} may do here. A change applies at once, also while it is connected.</p>
      ${linkPermissionRows(d)}
    </div>` : ''}`;
}

// Drawn again only when something changed, with the focus where it was: the
// status comes every two seconds.
function renderLinkDevices(devices) {
  linkDevices = devices;
  const html = devices.map(linkDeviceRow).join('');
  const box = $('link-devices');
  if (html === linkDevicesHtml) return;
  linkDevicesHtml = html;
  const key = box.contains(document.activeElement) ? document.activeElement.dataset.key : '';
  box.innerHTML = html;
  if (key) [...box.querySelectorAll('[data-key]')].find(el => el.dataset.key === key)?.focus();
}

function toggleLinkPermissions(btn) {
  const id = btn.dataset.device;
  if (!linkPermissionsOpen.delete(id)) linkPermissionsOpen.add(id);
  renderLinkDevices(linkDevices);
}

async function setLinkPermission(input) {
  const status = await linkCall('link_set_permissions', input.dataset.device, { [input.dataset.permission]: input.checked });
  if (status) { renderLink(status); return; }
  toastMgr.error('The permission was not changed.');
  linkDevicesHtml = ''; // The switch moved: draw what is in force.
  renderLinkDevices(linkDevices);
}

const LINK_TRANSFER_REASONS = {
  disconnected: 'the phone disconnected', timeout: 'the phone stopped answering',
  no_space: 'no space left', no_folder: 'no download folder', forbidden: 'the phone does not allow it',
  host_forbidden: 'this computer does not allow that phone to copy songs',
  unpaired: 'the phone was unpaired', busy: 'the phone is busy',
};
const LINK_TRANSFER_STATES = {
  queued: 'Waiting its turn', running: 'Copying', done: 'Done', cancelled: 'Stopped', failed: 'Failed',
};

// What one row says: every text as plain text, and which buttons it has.
function linkTransferView(t) {
  const active = t.state === 'queued' || t.state === 'running';
  const total = t.total || 0;
  const index = t.index || 0;
  const part = active && t.size > 0 ? Math.min(1, (t.received || 0) / t.size) : 0;
  const reason = t.reason ? LINK_TRANSFER_REASONS[t.reason] || 'something went wrong' : '';
  const state = active && t.waiting ? 'Waiting for the phone' : LINK_TRANSFER_STATES[t.state] || 'Waiting its turn';
  const counts = [t.skipped?.length ? `${t.skipped.length} already there` : '',
    t.failed?.length ? `${t.failed.length} failed` : ''].filter(Boolean);
  const position = total ? `song ${Math.min(index + (active ? 1 : 0), total)} of ${total}` : '';
  return {
    active,
    title: `${t.direction === 'outgoing' ? 'To' : 'From'} ${t.deviceName || 'phone'} · ${t.title || ''}`,
    detail: [reason ? `${state}: ${reason}` : state, position, ...counts].filter(Boolean).join(' · '),
    value: t.state === 'done' || !total ? 1 : Math.min(1, (index + part) / total),
    button: active ? 'Stop' : t.retry?.length ? 'Retry' : '',
  };
}

function linkTransferButton(id, label) {
  if (!label) return '';
  const run = label === 'Stop' ? 'stopLinkTransfer' : 'retryLinkTransfer';
  return `<button class="act-btn secondary" type="button" data-transfer="${escHtml(id)}" data-onclick="${run}(this)">${label}</button>`;
}

function linkTransferRow(t) {
  const v = linkTransferView(t);
  return `<div class="link-device link-transfer" data-row="${escHtml(t.transferId)}">`
    + `<span class="link-device-dot${v.active ? ' on' : ''}" aria-hidden="true"></span>`
    + `<span class="link-device-name"><span data-part="title">${escHtml(v.title)}</span>`
    + `<small data-part="detail">${escHtml(v.detail)}</small>`
    + `<progress max="1" value="${v.value}" aria-label="Transfer progress"></progress></span>`
    + `<span class="link-device-actions" data-part="button" data-button="${v.button}">${linkTransferButton(t.transferId, v.button)}</span></div>`;
}

async function loadLinkTransferStatus() {
  const box = $('link-transfer-status');
  if (!box) return;
  const result = await linkCall('link_transfer_status');
  const transfers = result?.transfers || [];
  box.classList.toggle('hidden', !transfers.length);
  box.innerHTML = transfers.slice().reverse().map(linkTransferRow).join('');
}

// One row changes in place, so a button under the pointer stays put.
function updateLinkTransfer(t) {
  const box = $('link-transfer-status');
  if (!box) return;
  const row = t && [...box.querySelectorAll('[data-row]')].find(r => r.dataset.row === t.transferId);
  if (!row) return loadLinkTransferStatus();
  const v = linkTransferView(t);
  row.querySelector('.link-device-dot').classList.toggle('on', v.active);
  row.querySelector('[data-part="title"]').textContent = v.title;
  row.querySelector('[data-part="detail"]').textContent = v.detail;
  row.querySelector('progress').value = v.value;
  const actions = row.querySelector('[data-part="button"]');
  if (actions.dataset.button !== v.button) {
    actions.dataset.button = v.button;
    actions.innerHTML = linkTransferButton(t.transferId, v.button);
  }
}

async function linkTransferAction(name, ...args) {
  const res = await apiSafe(window.pywebview?.api?.[name]?.(...args));
  if (res?.error) toastMgr.error(res.message || 'That did not work.');
  loadLinkTransferStatus();
}
function stopLinkTransfer(btn) { return linkTransferAction('link_transfer_cancel', btn.dataset.transfer); }
function retryLinkTransfer(btn) { return linkTransferAction('link_transfer_retry', btn.dataset.transfer); }
function clearLinkTransfers() { return linkTransferAction('link_transfers_clear'); }

async function toggleLink(on) {
  $('link-error').textContent = on ? 'Starting…' : '';
  const status = await linkCall('link_set_enabled', !!on);
  if (status) renderLink(status);
}
window.app_link_transfer_changed = (t) => { updateLinkTransfer(t); };

async function loadLinkLibraryJobs() {
  const box = $('link-library-jobs');
  if (!box) return;
  const result = await linkCall('link_library_jobs');
  const jobs = result?.jobs || [];
  box.classList.toggle('hidden', !jobs.length);
  box.innerHTML = jobs.slice().reverse().map(job => {
    const finished = `${job.finished || 0}/${job.total || 0} songs`;
    const failed = (job.results || []).filter(item => item.error).length;
    const detail = `${job.action || 'File work'} · ${finished} · ${job.status || 'queued'}${failed ? ` · ${failed} failed` : ''}`;
    const active = ['queued', 'running'].includes(job.status);
    return `<div class="link-device"><span class="link-device-dot${active ? ' on' : ''}" aria-hidden="true"></span><span class="link-device-name">${escHtml(job.currentTitle || job.deviceId || 'Phone request')}<small>${escHtml(detail)}</small></span></div>`;
  }).join('');
}
window.app_link_library_job_changed = () => { loadLinkLibraryJobs(); };

async function toggleLinkPairing() {
  const status = await linkCall(g_linkPinShown ? 'link_end_pairing' : 'link_begin_pairing');
  if (status) {
    // A cancel is the person's own doing: no toast for it.
    if (g_linkPinShown && !status.pairing) g_linkPinShown = '';
    renderLink(status);
  }
}

async function revokeLinkDevice(btn) {
  const name = btn?.dataset.name || 'this device';
  const ok = await askConfirm(`${name} will no longer reach this library until it pairs again.`,
    { title: `Unpair ${name}?`, ok: 'Unpair', danger: true });
  if (!ok) return;
  const status = await linkCall('link_revoke_device', btn.dataset.device);
  if (status) renderLink(status);
}

// A phone or computer asks to connect without a PIN (link_server.py): every
// page of the account asks; the first answer counts. One dialog at a time.
const linkAsked = new Set();
let linkAsking = Promise.resolve();
window.app_link_pair_request = (req) => {
  if (!req?.id || linkAsked.has(req.id)) return;
  linkAsked.add(req.id);
  linkAsking = linkAsking.then(async () => {
    const ok = await askConfirm(
      `${req.name} (${req.platform}, ${req.address}) asks to connect to this computer. Allow it only if it is yours and shows the same code: ${linkCode(req.code)}. It will browse and play this library, and control what plays here.`,
      { title: `Allow ${req.name}?`, ok: 'Allow', cancel: 'Deny' });
    // Another question took the dialog: still waiting, in Settings → Mornye Link.
    if (ok === null) return;
    const status = await linkCall('link_answer_pair_request', req.id, !!ok);
    if (status && $('link-section') && !$('link-section').classList.contains('hidden')) renderLink(status);
    if (!ok || !status) return;
    if (status.answered) toastMgr.success(`${req.name} is allowed. Finish on that device.`);
    else toastMgr.error(`That request from ${req.name} is over. If it asked again, answer the newer one.`);
  });
};

async function answerLinkRequest(btn, allow) {
  const status = await linkCall('link_answer_pair_request', btn.dataset.request, !!allow);
  if (status) renderLink(status);
}

async function toggleLinkTrust(on) {
  if (on) {
    const ok = await askConfirm('New phones and computers on this network will connect without a PIN and without asking you. Anyone on it could then browse, download and play this library, with full access until you limit it with its Permissions button.',
      { title: 'Trust this network?', ok: 'Trust it', danger: true });
    if (!ok) { $('link-trust').checked = false; return; }
  }
  const status = await linkCall('link_set_trust_network', !!on);
  if (status) renderLink(status);
}

// "Accept downloads from phones" (link_server.py, set_accept_downloads). Only
// `--web` has the queue phones download into; MORNYE_LINK_DOWNLOADS fixes it.
function renderLinkDownloads(s, on) {
  const box = $('link-downloads');
  const available = !!s.downloadsAvailable;
  const fixed = !!s.acceptDownloadsFixed;
  $('link-downloads-row').classList.toggle('hidden', !on);
  box.checked = available && !!s.acceptDownloads;
  box.disabled = !available || fixed;
  let hint = 'Paired phones can start downloads on this computer and follow them. Only in --web mode.';
  if (!available) hint = 'Paired phones can start downloads on this computer and follow them. Only in --web mode: not available here.';
  else if (fixed) hint = 'Paired phones can start downloads on this computer and follow them. Set by MORNYE_LINK_DOWNLOADS.';
  $('link-downloads-hint').textContent = hint;
}

async function toggleLinkDownloads(on) {
  const status = await linkCall('link_set_accept_downloads', !!on);
  if (status) renderLink(status);
}

// Lossless unless a smaller format is chosen (core/connect/link_send_format.py).
async function setLinkSendFormat(fmt) {
  const status = await linkCall('link_set_send_format', fmt || '');
  if (status) renderLink(status);
}

// Direct downloads (core/connect/link_direct.py). "Serve this library to
// phones" makes this device a server for its library folder; "Phones download
// from a server" points the songs this computer sends at one.
function renderLinkDirect(s) {
  const serve = s.directServe || {};
  $('link-serve').checked = !!serve.enabled;
  $('link-serve-info-row').classList.toggle('hidden', !serve.enabled);
  const port = $('link-serve-port');
  if (document.activeElement !== port) port.value = serve.port || 8765;
  $('link-serve-address').innerHTML = (serve.addresses || [])
    .map(a => `<code>${escHtml(a)}</code>`).join('');
  $('link-serve-hint').textContent = serve.error
    ? serve.error
    : serve.running
      ? `${serve.folder} — type an address and the key on the computer that sends songs to the phone`
      : 'Starting…';
  if (s.directServeError) showToast(s.directServeError, 'error');

  const on = !!s.enabled;
  const source = s.directSource;
  $('link-source-row').classList.toggle('hidden', !on);
  $('link-source-on-row').classList.toggle('hidden', !on || !source);
  const url = $('link-source-url');
  const external = $('link-source-external-url');
  const mount = $('link-source-mount');
  const editing = [url, external, mount].includes(document.activeElement);
  if (source && !editing) {
    url.value = source.url;
    external.value = source.externalUrl || '';
    mount.value = source.mount;
  }
  $('link-source-key').placeholder = source ? 'Key (unchanged)' : 'Key';
  if (source && !$('link-source-status').dataset.checked) {
    const from = source.externalUrl ? `${source.url}, or ${source.externalUrl} from outside` : source.url;
    $('link-source-status').textContent = `Songs under ${source.mount} go from ${from}`;
  }
  if (s.directSourceError) showToast(s.directSourceError, 'error');
}

async function toggleLinkServe(on) {
  const status = await linkCall('link_set_direct_serve', !!on, 0);
  if (status) renderLink(status);
}

async function setLinkServePort(value) {
  const status = await linkCall('link_set_direct_serve', true, parseInt(value, 10) || 0);
  if (status) renderLink(status);
}

async function copyLinkServeKey() {
  const key = await linkCall('link_direct_serve_secret');
  if (!key) { showToast('Turn on "Serve this library to phones" first', 'info'); return; }
  const copied = await copyText(key);
  showToast(copied ? 'Key copied' : 'Could not copy the key', copied ? 'success' : 'error');
}

async function saveLinkSource() {
  const url = $('link-source-url').value.trim();
  const mount = $('link-source-mount').value.trim();
  if (!url || !mount) { showToast('Type the server address and the library folder', 'info'); return; }
  const external = $('link-source-external-url').value.trim();
  const status = await linkCall('link_set_direct_source', url, mount, $('link-source-key').value.trim(), external);
  if (!status) return;
  if (!status.directSourceError) {
    $('link-source-key').value = '';
    delete $('link-source-status').dataset.checked;
  }
  renderLink(status);
  if (!status.directSourceError) checkLinkSource();
}

async function checkLinkSource() {
  const btn = $('link-source-check-btn');
  const out = $('link-source-status');
  btn.disabled = true;
  out.textContent = 'Checking…';
  const result = await linkCall('link_check_direct_source');
  btn.disabled = false;
  out.dataset.checked = '1';
  if (!result) { out.textContent = '✗ Could not check'; return; }
  const home = `${result.ok ? '✓' : '✗'} ${result.message}`;
  // From home, the outside address may fail where a phone away would not.
  out.textContent = result.outside
    ? `At home: ${home} · From outside: ${result.outside.ok ? '✓' : '✗'} ${result.outside.message}${result.outside.ok ? '' : ' (from here: a phone away from home may still reach it)'}`
    : home;
}

async function clearLinkSource() {
  const status = await linkCall('link_set_direct_source', '', '', '');
  if (!status) return;
  $('link-source-url').value = '';
  $('link-source-external-url').value = '';
  $('link-source-mount').value = '';
  delete $('link-source-status').dataset.checked;
  renderLink(status);
}

// Settings → Mornye Link → Other computers (core/connect/link_peers.py).
const LINK_COMPUTER_STATE = {
  connected: 'connected',
  connecting: 'connecting…',
  offline: 'not reachable now',
  unauthorized: 'unpaired there: pair again',
  waiting: 'waiting for someone to allow it there…',
  confirm: 'allowed there',
  refused: 'refused there',
  failed: 'could not connect',
};
let g_linkPairFingerprint = '';

async function loadLinkComputers() {
  const res = await linkCall('link_computers');
  if (res) renderLinkComputers(res.computers || []);
}

function renderLinkComputers(list) {
  const box = $('link-computers');
  if (!box) return;
  box.classList.toggle('hidden', !list.length);
  // Without a PIN: the person here agrees too, having compared the code.
  const agree = c => !c.agreed && (c.code || c.state === 'confirm');
  const said = c => {
    if (c.state === 'failed' && c.message) return c.message;
    const state = LINK_COMPUTER_STATE[c.state] || c.state;
    if (!agree(c)) return state;
    return c.code
      ? `${state} · compare the code shown there: ${linkCode(c.code)}`
      : 'it trusts its network and showed no code. Pair only if this is your computer';
  };
  box.innerHTML = list.map(c => `
    <div class="link-device">
      <span class="link-device-dot${c.state === 'connected' ? ' on' : ''}" aria-hidden="true"></span>
      <span class="link-device-name">${escHtml(c.name)}<small>${escHtml(c.address)} · ${escHtml(said(c))}</small></span>
      ${agree(c) ? `<button class="act-btn" type="button" data-server="${escHtml(c.serverId)}" data-onclick="agreeLinkComputer(this)">${c.code ? 'Codes match' : 'Pair'}</button>` : ''}
      <button class="act-btn secondary" type="button" data-server="${escHtml(c.serverId)}" data-name="${escHtml(c.name)}" data-asking="${c.serverId.startsWith('request:') ? '1' : ''}" data-onclick="removeLinkComputer(this)">${c.state === 'waiting' || c.state === 'confirm' ? 'Cancel' : c.serverId.startsWith('request:') ? 'Dismiss' : 'Remove'}</button>
    </div>`).join('');
}

async function findLinkComputers() {
  const btn = $('link-find-btn');
  const box = $('link-found');
  btn.disabled = true;
  btn.textContent = 'Searching…';
  try {
    const res = await linkCall('link_find_computers');
    const found = res?.found || [];
    box.classList.remove('hidden');
    box.innerHTML = found.length
      ? found.map(c => `
        <div class="link-device">
          <span class="link-device-name">${escHtml(c.name)}<small>${escHtml(c.host)}:${escHtml(String(c.port))}${c.paired ? ' · paired' : ''}</small></span>
          <span class="link-device-actions">
            <button class="act-btn secondary" type="button" data-host="${escHtml(c.host)}" data-port="${escHtml(String(c.port))}" data-fp="${escHtml(c.fingerprint || '')}" data-name="${escHtml(c.name)}" data-onclick="startLinkComputerPair(this)">Use a PIN</button>
            <button class="act-btn" type="button" data-host="${escHtml(c.host)}" data-port="${escHtml(String(c.port))}" data-fp="${escHtml(c.fingerprint || '')}" data-name="${escHtml(c.name)}" data-onclick="connectLinkComputer(this)">${c.paired ? 'Connect again' : 'Connect'}</button>
          </span>
        </div>`).join('')
      : '<div class="link-error">No other computer found. Turn Mornye Link on there, or add it by address.</div>';
  } finally {
    btn.disabled = false;
    btn.textContent = 'Find computers';
  }
}

function startLinkComputerPair(btn) {
  const host = btn?.dataset?.host || '';
  const port = btn?.dataset?.port || '';
  g_linkPairFingerprint = btn?.dataset?.fp || '';
  $('link-computer-pair-name').textContent = btn?.dataset?.name || 'a computer';
  const address = $('link-computer-address');
  address.value = host ? `${host.includes(':') ? `[${host}]` : host}:${port}` : '';
  $('link-computer-pin').value = '';
  $('link-computer-pair-row').classList.remove('hidden');
  (host ? $('link-computer-pin') : address).focus();
}

function parseLinkAddress(text) {
  const value = String(text || '').trim();
  const v6 = /^\[([^\]]+)\]:(\d+)$/.exec(value);
  if (v6) return { host: v6[1], port: Number(v6[2]) };
  const v4 = /^([^:\s]+):(\d+)$/.exec(value);
  return v4 ? { host: v4[1], port: Number(v4[2]) } : null;
}

// Without a PIN: the other computer asks someone there to allow this one
// (or, trusting this network, lets it in at once). The list shows the wait.
async function connectLinkComputer(btn) {
  const res = await linkCall('link_connect_computer', btn.dataset.host, Number(btn.dataset.port),
    btn.dataset.fp || '', btn.dataset.name || '');
  if (!res?.ok) { toastMgr.error(res?.message || 'Could not connect.'); return; }
  $('link-found').classList.add('hidden');
  toastMgr.info(`Asked ${btn.dataset.name || 'the computer'}: compare the code on both, then allow this computer there.`);
  renderLinkComputers(res.computers || []);
}

async function pairLinkComputer() {
  const address = parseLinkAddress($('link-computer-address').value);
  if (!address) { toastMgr.error('Type the address as host:port, as Mornye Link shows it there.'); return; }
  const pin = $('link-computer-pin').value.replace(/\D/g, '');
  if (!pin) {
    const name = $('link-computer-pair-name').textContent;
    await connectLinkComputer({ dataset: { host: address.host, port: String(address.port), fp: g_linkPairFingerprint, name: name === 'a computer' ? '' : name } });
    $('link-computer-pair-row').classList.add('hidden');
    return;
  }
  if (pin.length !== 6) { toastMgr.error('The PIN has 6 digits, or leave it empty to ask there.'); return; }
  const btn = $('link-computer-pair-btn');
  btn.disabled = true;
  btn.textContent = 'Pairing…';
  try {
    const res = await linkCall('link_pair_computer', address.host, address.port, pin, g_linkPairFingerprint);
    if (!res?.ok) { toastMgr.error(res?.message || 'Pairing failed.'); return; }
    toastMgr.success(`Paired with ${res.computer?.name || 'the computer'}. It shows in "Play on".`);
    $('link-computer-pair-row').classList.add('hidden');
    $('link-found').classList.add('hidden');
    g_linkPairFingerprint = '';
    renderLinkComputers(res.computers || []);
  } finally {
    btn.disabled = false;
    btn.textContent = 'Pair';
  }
}

async function agreeLinkComputer(btn) {
  const res = await linkCall('link_agree_computer', btn.dataset.server);
  if (res) renderLinkComputers(res.computers || []);
}

async function removeLinkComputer(btn) {
  if (btn?.dataset.asking) {
    const res = await linkCall('link_remove_computer', btn.dataset.server);
    if (res) renderLinkComputers(res.computers || []);
    return;
  }
  const name = btn?.dataset.name || 'this computer';
  const ok = await askConfirm(`${name} leaves "Play on" here. To stop it reaching this computer too, unpair it in Mornye Link there.`,
    { title: `Remove ${name}?`, ok: 'Remove', danger: true });
  if (!ok) return;
  const res = await linkCall('link_remove_computer', btn.dataset.server);
  if (res) renderLinkComputers(res.computers || []);
}

function npOptQueue(patch, delay) {
  // A preset or a reset replaces band moves that are still waiting.
  if (patch.eq_preset && patch.eq_preset !== 'custom') delete npOptPending.eq_gains;
  Object.assign(npOptPending, patch);
  clearTimeout(npOptSaveTimer);
  npOptSaveTimer = setTimeout(npOptFlush, delay);
}

async function npOptFlush() {
  const patch = npOptPending;
  npOptPending = {};
  const api = window.pywebview?.api;
  if (!api?.native_player_set_options || !Object.keys(patch).length) return;
  let res;
  try { res = await api.native_player_set_options(patch); } catch (e) { res = { status: 'error', error: String(e) }; }
  if (res?.status !== 'ok') { toastMgr.error(res?.error || 'Could not save the player settings.'); return; }
  if (playerNativeStatus) playerNativeStatus.options = res.options;
  // A preset fills the sliders; a slider makes the preset "Custom".
  if ('eq_preset' in patch || 'eq_gains' in patch) npOptFill(res.options);
  if ('eq_mode' in patch) npPeqShowMode(res.options.eq_mode);
  // Values out of range come back clamped; redraw unless a row is being typed in.
  if ('eq_filters' in patch && !$('np-peq-list')?.contains(document.activeElement)) npPeqRender(res.options.eq_filters || []);
  if ('engine' in patch) { npOptState(res.options); playerSetupEngine(); }
  if ('audio_device' in patch) npHeadphonesRefresh();
}

(function initPlayerSettings() {
  const pane = $('tc-sound');
  if (!pane) return;
  const onChange = (e, live) => {
    const el = e.target;
    // A finished equalizer number shows what will be stored.
    const eq = el.dataset.npOpt === 'eq_preamp' ? 'preamp' : /np-peq-(freq|gain|q)\b/.exec(el.className)?.[1];
    if (!live && eq) el.value = String(eqValue(eq, el.value));
    if (el.dataset.npOpt) {
      const name = el.dataset.npOpt;
      const value = npOptValue(el);
      if (el.type === 'range') { amPaint(el); npOptShowValue(name, value); }
      if (live && el.type !== 'range') return; // selects and toggles report on change
      npOptQueue({ [name]: value }, el.type === 'range' ? 200 : 0);
    } else if (el.dataset.npSpdif != null) {
      if (live) return;
      const spdif = [...pane.querySelectorAll('[data-np-spdif]')].filter(c => c.checked).map(c => c.dataset.npSpdif);
      npOptQueue({ spdif }, 0);
    } else if (el.closest('.np-peq-row')) {
      // Typing waits for a pause; a type, a switch or leaving a field saves now.
      npOptQueue({ eq_filters: npPeqCollect() }, live ? 400 : 0);
    } else if (el.classList.contains('np-eq-slider')) {
      amPaint(el);
      const eq_gains = [...pane.querySelectorAll('.np-eq-slider')].map(s => Number(s.value));
      $('np-opt-eq_preset').value = 'custom';
      npOptQueue({ eq_gains, eq_preset: 'custom' }, 200);
    }
  };
  pane.addEventListener('input', e => onChange(e, true));
  pane.addEventListener('change', e => onChange(e, false));
})();

// ── Playback statistics (I) ─────────────────────────────────────────────────
function playerStatsRows(stats, engine) {
  const rows = [['Engine', engine === 'native' ? 'Native (libmpv)' : 'Window (built-in)']];
  if (!stats) return rows;
  const p = stats.params || {}, o = stats.out_params || {};
  const fmt = (v, unit = '') => (v == null || v === '' ? '—' : `${v}${unit}`);
  rows.push(
    ['File', stats.path ? stats.path.split(/[\\/]/).pop() : '—'],
    ['Codec', stats.codec_desc ? `${stats.codec} (${stats.codec_desc})` : fmt(stats.codec)],
    ['Source', [p.format, p.samplerate && `${p.samplerate / 1000} kHz`, p['hr-channels'] || p.channels].filter(Boolean).join(' · ') || '—'],
    ['Bitrate', stats.bitrate ? `${Math.round(stats.bitrate / 1000)} kbps` : '—'],
    ['Output', stats.output || '—'],
    ['Output format', [o.format, o.samplerate && `${o.samplerate / 1000} kHz`, o['hr-channels'] || o.channels].filter(Boolean).join(' · ') || '—'],
    ['Bitstream', stats.bitstream ? 'Yes' : 'No'],
    ['Audio output', `${fmt(stats.ao)} · ${fmt(stats.device)}`],
    ['Buffer', stats.cache_s != null ? `${Number(stats.cache_s).toFixed(1)} s${stats.cache_bytes ? ` · ${Math.round(stats.cache_bytes / 1024)} KB` : ''}` : '—'],
    ['Speed', stats.speed != null ? `${Number(stats.speed).toFixed(2)}×` : '—'],
    ['Audio delay', `${stats.delay_ms || 0} ms`],
    ['A-B repeat', (stats.ab_loop || []).every(v => typeof v === 'number') ? stats.ab_loop.map(fmtTime).join(' – ') : 'Off'],
    ['ReplayGain', stats.replaygain === 'no' ? 'Off' : stats.replaygain],
    ['Filters', stats.filters?.length ? `${stats.filters.length} active` : 'None'],
  );
  return rows;
}

let playerStatsTimer = 0;

async function renderPlayerStats() {
  const list = $('player-stats-list');
  if (!list) return;
  let stats = null;
  const engine = playerEngine.kind;
  if (engine === 'native') {
    try { stats = (await window.pywebview.api.native_player_stats())?.stats || null; } catch (e) { stats = null; }
  } else if (playerEngine.hasSource) {
    stats = {
      path: playerQueue[playerIndex]?.path || '',
      codec: playerSourceQuality,
      output: 'PCM to the system mixer',
      speed: playerEngine.playbackRate,
      ab_loop: [playerAb.a, playerAb.b],
      replaygain: 'no',
    };
  }
  list.innerHTML = playerStatsRows(stats, engine)
    .map(([k, v]) => `<dt>${escHtml(k)}</dt><dd>${escHtml(String(v))}</dd>`).join('');
}

function openPlayerStats() {
  if (playerOff()) return;
  $('player-stats-modal').classList.remove('hidden');
  renderPlayerStats();
  clearInterval(playerStatsTimer);
  playerStatsTimer = setInterval(renderPlayerStats, 1000);
}

function closePlayerStats() {
  $('player-stats-modal').classList.add('hidden');
  clearInterval(playerStatsTimer);
}

// ── Keyboard, as in MPC-HC ──────────────────────────────────────────────────
// Only while something is loaded, and never while typing in a field or
// with a dialog other than the full-screen player open.
function playerShortcutAction(e) {
  if (e.metaKey || e.ctrlKey || e.altKey) return null;
  const k = e.key;
  if (k === ' ') return 'toggle';
  if (k === 'ArrowRight') return e.shiftKey ? 'fwd30' : 'fwd5';
  if (k === 'ArrowLeft') return e.shiftKey ? 'back30' : 'back5';
  if (k === '+' || k === '=') return 'volup';
  if (k === '-' || k === '_') return 'voldown';
  if (k === 'm' || k === 'M') return 'mute';
  if (k === ']') return 'faster';
  if (k === '[') return 'slower';
  if (k === 'Backspace') return 'speed1';
  if (k === 'l' || k === 'L') return 'ab';
  if (k === 'i' || k === 'I') return 'stats';
  return null;
}

function playerSetVolumePercent(value) {
  const v = Math.max(0, Math.min(100, Math.round(value)));
  playerEngine.volume = v / 100;
  ['pl-vol', 'np-vol'].forEach(id => { const el = $(id); if (el) { el.value = v; amPaint(el); } });
  connectSchedule();
}

document.addEventListener('keydown', (e) => {
  if (!playerEngine.hasSource || e.defaultPrevented || playerOff()) return;
  const t = e.target;
  if (t instanceof Element && (t.closest('input, textarea, select, [contenteditable=""], [contenteditable="true"]')
    || (t.closest('button, [data-activate]') && (e.key === ' ' || e.key === 'Enter')))) return;
  if (document.querySelector('.modal:not(.hidden):not(#player-stats-modal), .api-modal:not(.hidden)')) return;
  const action = playerShortcutAction(e);
  if (!action) return;
  e.preventDefault();
  const audio = playerEngine;
  const seekBy = s => {
    if (!Number.isFinite(audio.duration)) return;
    audio.currentTime = Math.max(0, Math.min(audio.duration - 0.5, audio.currentTime + s));
  };
  switch (action) {
    case 'toggle': playerToggle(); break;
    case 'fwd5': seekBy(5); break;
    case 'back5': seekBy(-5); break;
    case 'fwd30': seekBy(30); break;
    case 'back30': seekBy(-30); break;
    case 'volup': playerSetVolumePercent(audio.volume * 100 + 5); break;
    case 'voldown': playerSetVolumePercent(audio.volume * 100 - 5); break;
    case 'mute': audio.muted = !audio.muted; toastMgr.info(audio.muted ? 'Muted' : 'Sound on'); break;
    case 'faster': playerSetSpeed(0.1); break;
    case 'slower': playerSetSpeed(-0.1); break;
    case 'speed1': playerSetSpeed(0); break;
    case 'ab': playerAbCycle(); break;
    case 'stats': $('player-stats-modal').classList.contains('hidden') ? openPlayerStats() : closePlayerStats(); break;
  }
});
document.addEventListener('keydown', (e) => {
  if (e.key === 'Escape' && !$('player-stats-modal')?.classList.contains('hidden')) closePlayerStats();
});

// The filled share of an Apple Music slider (.am-range), drawn from --p.
function amPaint(el) {
  if (!el) return;
  const min = Number(el.min) || 0, max = Number(el.max) || 100;
  const p = max > min ? (Number(el.value) - min) / (max - min) * 100 : 0;
  el.style.setProperty('--p', p.toFixed(2) + '%');
}

// The played share of the seek bar, which its CSS draws from --p.
function npPaintSeek() {
  const seek = $('np-seek');
  if (seek) seek.style.setProperty('--p', (seek.value / 10).toFixed(1) + '%');
}

// ── Now playing: cover, synced lyrics, queue ────────────────────────────────
let npLines = [];       // [{t: seconds|null, text}]
let npSynced = false;
let npWordSynced = false;
let npActive = -1;
const NP_SYNC = { offset: 0, speed: 1 };

function npLyricsTime(audioTime) {
  return Math.max(0, audioTime * NP_SYNC.speed + NP_SYNC.offset);
}

function npAudioTimeForLyrics(lyricsTime) {
  return Math.max(0, (lyricsTime - NP_SYNC.offset) / NP_SYNC.speed);
}

function npSetSync(kind, rawValue) {
  const value = Number(rawValue);
  if (!Number.isFinite(value)) return;
  if (kind === 'offset') {
    npShowOffset(value);
    npSaveOffset(npSongOffsetKey(), Math.round(NP_SYNC.offset * 1000));
  } else if (kind === 'speed') {
    NP_SYNC.speed = Math.max(0.9, Math.min(1.1, value));
    $('np-sync-speed-value').textContent = `${NP_SYNC.speed.toFixed(2)}×`;
  } else {
    return;
  }
  NP.focus = -2;
  npUpdate(npLyricsTime(playerEngine.currentTime), true);
}

function npShowOffset(seconds) {
  NP_SYNC.offset = Math.max(-5, Math.min(5, seconds));
  $('np-sync-offset-value').textContent = `${NP_SYNC.offset > 0 ? '+' : ''}${NP_SYNC.offset.toFixed(1)} s`;
}

// The offset set for each song, kept in this browser: {key: [ms, editedAt]}.
const NP_OFFSETS_KEY = 'mornye-lyrics-offsets';
const NP_OFFSETS_MAX = 500;

function npOffsetKey(title, artist) {
  return title ? `${title}\u0000${artist || ''}`.toLowerCase() : '';
}

function npSongOffsetKey() {
  const { item, res } = NP.song || {};
  return item ? npOffsetKey(res.title || item.title, res.artist || item.artist) : '';
}

function npReadOffsets() {
  try {
    const all = JSON.parse(localStorage.getItem(NP_OFFSETS_KEY) || '{}');
    return Object.fromEntries(Object.entries(all || {})
      .filter(([, v]) => Array.isArray(v) && v.every(Number.isFinite)));
  } catch (e) { return {}; }
}

function npSaveOffset(key, ms) {
  if (!key) return;
  const all = npReadOffsets();
  if (ms) all[key] = [ms, Date.now()];
  else delete all[key];
  const keys = Object.keys(all);
  if (keys.length > NP_OFFSETS_MAX) {
    keys.sort((a, b) => all[a][1] - all[b][1]).slice(0, keys.length - NP_OFFSETS_MAX).forEach(k => delete all[k]);
  }
  try { localStorage.setItem(NP_OFFSETS_KEY, JSON.stringify(all)); } catch (e) {}
}

// The offset goes back to the one saved for `key`; speed is never kept.
function npResetSync(key = '') {
  NP_SYNC.speed = 1;
  npShowOffset((npReadOffsets()[key]?.[0] || 0) / 1000);
  $('np-sync-offset').value = String(NP_SYNC.offset);
  $('np-sync-speed').value = '1';
  $('np-sync-speed-value').textContent = '1.00×';
  npCloseSync();
}

// Lyrics Timing belongs to the song and the pane it was opened for.
function npCloseSync() {
  const panel = document.querySelector('#np-view .np-sync-controls');
  if (panel) panel.open = false;
}

function openNowPlaying() {
  if (playerOff() || document.body.classList.contains('player-idle')) return;
  $('np-view').classList.remove('hidden');
  if (typeof refreshPlaybackOutput === 'function') refreshPlaybackOutput();
  npStartTick();
  npCanvasSync();
  npShow(npPane);
}
function closeNowPlaying() { closeActionMenu(); $('np-view').classList.add('hidden'); npCanvasSync(); }

// Now Playing's "More": how the song plays, then the song itself.
function npOpenMenu(button) {
  const cur = playerQueue[playerIndex];
  if (cur) openActionMenu(button, [...npPlaybackItems(), '-', ...trackMenuItems(cur, { nowPlaying: true })]);
}

function npPlaybackItems() {
  const speed = playerEngine.playbackRate || 1;
  const items = [
    { label: `Speed (${speed.toFixed(2)}×)`, submenu: () => [
      { label: 'Slower', action: () => playerSetSpeed(-0.1) },
      { label: 'Faster', action: () => playerSetSpeed(0.1) },
      { label: 'Normal Speed', action: () => playerSetSpeed(0) },
    ] },
    { label: playerAb.a == null ? 'A-B Repeat: Set A' : playerAb.b == null ? 'A-B Repeat: Set B' : 'A-B Repeat: Clear', action: playerAbCycle },
    { label: 'Lyrics Timing…', disabled: !npSynced || !npLines.length || !!$('np-view').dataset.spoken, action: npOpenSync },
  ];
  if (!window.__mornyeWeb) items.push({ label: 'Equalizer…', action: () => { closeNowPlaying(); openSetting('np-opt-eq_enabled'); } });
  // Not while another device plays: the timer stops this one's player.
  if (playerEngine.kind !== 'remote') items.push(sleepMenuItem());
  if (npCanvasUrl(npCanvasRes)) items.push({ label: canvasEnabled() ? 'Hide Canvas' : 'Show Canvas', action: () => setCanvasEnabled(!canvasEnabled()) });
  return items;
}

function npOpenSync() {
  npShow('lyrics');
  const panel = document.querySelector('#np-view .np-sync-controls');
  panel.open = true;
  panel.querySelector('summary').focus();
}

// What stands beside the cover: 'lyrics', 'queue', 'info' or '' (the cover
// alone, as a phone starts).
var npPane = window.matchMedia?.('(max-width: 700px)').matches ? '' : 'lyrics';


function npShow(which) {
  // Spoken word has no lyrics: the queue stays (the lyrics button is hidden
  // for it too, but a key or the bar's lyrics shortcut can still ask).
  const spokenNow = !!$('np-view')?.dataset.spoken && !$('np-view').dataset.transcript;
  if (which === 'lyrics' && spokenNow) which = 'queue';
  // A pane chosen by hand stays when the next song starts.
  if (which !== npPane) npSpokenQueueShown = false;
  npPane = which;
  npCloseSync();
  for (const name of ['lyrics', 'queue', 'info']) $(`np-${name}`).classList.toggle('hidden', which !== name);
  npSyncPane();
  if (which === 'queue') npRenderQueue();
  if (which === 'info') npRenderInfo();
  if (which === 'lyrics' && npLines.length && !$('np-view').classList.contains('hidden')) {
    npLayoutLyrics(); NP.focus = -2; NP.first = true; npUpdate(npLyricsTime(playerEngine.currentTime), true);
  }
}

// A toggle pressed again closes its pane.
function npToggle(which) {
  const open = npPane === which && !$('np-view').classList.contains('np-solo');
  npShow(open ? '' : which);
}

// With no pane, or lyrics that are not there, the cover stands alone, centred.
function npSyncPane() {
  const bare = !npPane || (npPane === 'lyrics' && !npLines.length);
  $('np-view').classList.toggle('np-solo', bare);
  for (const name of ['lyrics', 'queue', 'info']) {
    const tab = $(`np-tab-${name}`);
    const on = !bare && npPane === name;
    tab.classList.toggle('active', on);
    tab.setAttribute('aria-pressed', String(on));
  }
  const lyrics = $('np-tab-lyrics');
  lyrics.disabled = !npLines.length;
  lyrics.title = npLines.length ? npPaneName() : 'No lyrics for this song';
}

function npRenderInfo() {
  const { item, res } = NP.song || {};
  if (!item) { $('np-info').innerHTML = ''; return; }
  // Radio, spoken word and another device's song have no .lrc to add here,
  // and a stream's address is not a file.
  const spoken = npSpokenMode(item);
  const remote = playerEngine.kind === 'remote';
  const file = !remote && !item.stream && item.path && !item.path.includes('://') ? item.path : '';
  const lyrics = spoken ? '' : npLines.length ? (npSynced ? 'Synced' : 'Not synced')
    : file ? 'None. Save a .lrc next to the file, or add them with Edit Tags.' : 'None';
  const rows = [
    ['Title', res.title || item.title],
    ['Artist', displayArtists(res.artist || item.artist)],
    ['Album', res.album || item.album],
    ['Quality', [NP_TIERS[res.tier]?.label, npTechLabel(res)].filter(Boolean).join(' · ')],
    ['Lyrics', lyrics],
    ['File', file],
  ];
  $('np-info').innerHTML = `<dl>${rows.filter(([, v]) => v).map(([k, v]) => `<dt>${escHtml(k)}</dt><dd>${escHtml(String(v))}</dd>`).join('')}</dl>`;
}

// Lyrics in any LRC flavour:
//   [mm:ss.xx]text                      line-synced
//   [mm:ss.xx]v1:<t>Word <t_end><t>Next  enhanced (word-by-word), "v1:/v2:" is
//                                         the singer, as written by Apple/lrc.red
//   [bg:(backing vocals)]               attached to the line before it
//   [x-translated:K:...] [x-romanized:K:...]  translation / pronunciation of
//                                         the line at K ms (index K without
//                                         timing), as the Mornye app writes
//                                         them in .mlrc; the older
//                                         [x-translation:K:base64] still read
// A tag between two words is both the end of the first and the start of the
// second; when there are two (end, then start) the pair can differ by a gap.
function parseLyrics(text) {
  const WORD_SPLIT = /(<\d{1,3}:\d{1,2}(?:[.:]\d{1,3})?>)/;
  const WORD_TS = /<(\d{1,3}):(\d{1,2})(?:[.:](\d{1,3}))?>/;
  const LEAD_TS = /^((?:\[\d{1,3}:\d{1,2}(?:[.:]\d{1,3})?\]\s*)+)/;
  const ONE_TS = /\[(\d{1,3}):(\d{1,2})(?:[.:](\d{1,3}))?\]/g;
  const VOICE = /^((?:\s*<[^>]*>)*)\s*(v[1-9]\d*):[ \t]*/i;
  const ID_TAG = /^\[(ti|ar|al|by|offset|length|re|ve|tool|au|la|encoder|instrumental|x-[a-z0-9_-]+):.*\]$/i;
  const SUPP = /^\[x-(romanized-words|romanized|translated-words|translated|romaji-words|romaji|translation-words|translation):(\d+):(.*)\]$/i;
  const BG = /^\[bg:(.*)\]$/i;
  const sec = m => Number(m[1]) * 60 + Number(m[2]) + (m[3] ? Number('0.' + m[3]) : 0);
  const stripWordTags = t => t.replace(/<\d{1,3}:\d{1,2}(?:[.:]\d{1,3})?>/g, '').replace(/\s+/g, ' ').trim();

  // The words of a piece of text with their own times (<mm:ss.xx> tags), or
  // null: a line's body, or the backing vocals of a [bg:…] tag.
  const timedWords = (body, fallback) => {
    if (!WORD_TS.test(body)) return null;
    const words = [];
    let run = [];
    let prev = null;
    for (const part of body.split(WORD_SPLIT)) {
      const tag = WORD_TS.exec(part);
      if (tag && part.startsWith('<')) { run.push(sec(tag)); continue; }
      if (!part) continue;
      if (!part.trim()) { if (prev) prev.text += part; continue; }
      const start = run.length ? run[run.length - 1] : (prev ? (prev.e ?? prev.s) : fallback);
      if (prev && prev.e == null) prev.e = run.length ? run[0] : start;
      prev = { s: start, e: null, text: words.length ? part : part.replace(/^\s+/, '') };
      words.push(prev);
      run = [];
    }
    if (prev && prev.e == null) {
      if (run.length) prev.e = run[0];
      // No closing stamp: a guess, which fillNowPlaying() refines once
      // it knows when the next line starts.
      else { prev.e = prev.s + 0.6; prev.open = true; }
    }
    return words.length ? words : null;
  };

  const synced = [], plain = [];
  let last = null;
  const supplements = [];
  // U+2800 is the blank written between words for Jellyfin (core/lyrics.py
  // JELLYFIN_WORD_GAP, and other taggers such as SpotiFLAC): trim() keeps it
  // inside the word, where it draws as a space wider than a space.
  for (const raw of String(text || '').replace(/\r/g, '').replace(/⠀/g, ' ').split('\n')) {
    const line = raw.trim();
    if (!line) continue;
    let m = SUPP.exec(line);
    if (m) { const sup = lyricSupplement(m); if (sup) supplements.push(sup); continue; }
    if (ID_TAG.test(line)) continue;
    m = BG.exec(line);
    // Backing vocals keep their word times when they have them, so they
    // light up word by word under their line like the line itself.
    if (m) { if (last) { last.bg = stripWordTags(m[1]); last.bgWords = timedWords(m[1], last.t); } continue; }

    const lead = LEAD_TS.exec(line);
    if (!lead) { plain.push({ t: null, text: stripWordTags(line), words: null, voice: 1 }); continue; }
    const stamps = [...lead[1].matchAll(ONE_TS)].map(sec);
    let body = line.slice(lead[0].length);
    let voice = 1;
    const v = VOICE.exec(body);
    if (v) {
      voice = Number(v[2].slice(1)) || 1;
      body = v[1].replace(/\s+/g, '') + body.slice(v[0].length);
    }

    // Words with their own times, if the line carries any.
    const words = timedWords(body, stamps[0]);
    const lineText = words ? words.map(w => w.text).join('').trim() : stripWordTags(body);
    for (const t of stamps) {
      const entry = { t, text: lineText, words, voice, bg: '', tr: '', rom: '' };
      synced.push(entry);
      last = entry;
    }
  }
  // `[t]<t>Whole line<t_end>` on every line is line-synced lyrics written in
  // the enhanced form: with no line split into two timed pieces there is no
  // word timing to show, so it is shown line by line.
  if (synced.length && !synced.some(l => l.words && l.words.length > 1)) {
    synced.forEach(l => { l.words = null; });
  }
  const attach = (target, sup) => {
    if (!target) return;
    if (sup.kind === 'translation') target.tr = sup.text;
    else if (sup.kind === 'romaji') target.rom = sup.text;
  };
  if (synced.length) {
    // The key is the line's time in ms; a key no line starts at is an index.
    const byMs = new Map(synced.map(l => [Math.round(l.t * 1000), l]));
    supplements.forEach(sup => attach(byMs.get(sup.key) ?? synced[sup.key], sup));
    return { lines: synced.sort((a, b) => a.t - b.t), synced: true, wordSynced: synced.some(l => l.words) };
  }
  supplements.forEach(sup => attach(plain[sup.key], sup));
  while (plain.length && !plain[0].text) plain.shift();
  return { lines: plain, synced: false, wordSynced: false };
}

// One [x-…:key:value] row as { kind, key, text }, or null for word timing
// and damaged values (lib: core/lyric_tags.py). The readable form escapes
// "\n" and "\\"; the older x-translation / x-romaji rows are base64.
function lyricSupplement(m) {
  const written = m[1].toLowerCase();
  const KINDS = { romanized: 'romaji', translated: 'translation' };
  const legacy = written === 'romaji' || written === 'translation';
  const kind = KINDS[written] || (legacy ? written : null);
  if (!kind) return null; // -words: word timing is not drawn for these
  let text;
  if (legacy) {
    try { text = new TextDecoder().decode(Uint8Array.from(atob(m[3]), c => c.charCodeAt(0))); }
    catch (e) { return null; }
  } else {
    text = m[3].replace(/\\(.)/g, (_, c) => (c === 'n' ? '\n' : c === '\\' || c === '<' ? c : '\\' + c));
  }
  text = text.trim();
  return text ? { key: Number(m[2]), kind, text } : null;
}

// A timed piece can hold several words: a provider that times phrases, or a
// line with a single stamp (`[00:51.00]<00:51.00>I don't know how … stay`).
// The lit copy of a piece is laid over it on one row and cannot wrap with
// it, so a phrase longer than the row ran off the right edge ("…you to trea")
// while the dim copy underneath wrapped and stayed grey. Each word becomes a
// piece of its own, the phrase's time shared out by length, so the lit copy
// wraps word by word with the text it covers.
function npSplitTimedPhrases(words) {
  const out = [];
  for (const w of words) {
    const tokens = w.text.match(/\S+\s*/g);
    if (!tokens || tokens.length < 2) { out.push(w); continue; }
    const lead = w.text.match(/^\s*/)[0];
    const total = tokens.reduce((n, t) => n + t.trim().length, 0) || 1;
    const span = Math.max(0, (w.e ?? w.s) - w.s);
    let at = w.s;
    tokens.forEach((t, k) => {
      const share = span * t.trim().length / total;
      const last = k === tokens.length - 1;
      out.push({ s: at, e: last ? w.e : at + share, text: (k === 0 ? lead : '') + t });
      at += share;
    });
  }
  return out;
}

function npTechLabel(res) {
  const i = res.info || {};
  // Lossy (no badge tier, no bit depth: core/audio_analysis.is_lossy): its
  // codec and bitrate, "AAC · 128 kbps". Its 44.1 kHz read as CD quality.
  // A Dolby stream by its codec, not its container, with its channel
  // layout: "AC-3 · 5.1 · 640 kbps" is not mistaken for a stereo M4A.
  if (!res.tier && !i.bit_depth) {
    const codec = String(i.codec_name || '').toLowerCase();
    const name = /^(mp4a|aac)/.test(codec) ? 'AAC'
      : /^(eac3|ec-3)/.test(codec) ? 'E-AC-3'
      : /^(ac3|ac-3)/.test(codec) ? 'AC-3'
      : /^(ac4|ac-4)/.test(codec) ? 'AC-4'
      : (i.format || codec).toUpperCase();
    const ch = Number(i.channels) || 0;
    const layout = ch > 2 ? ({ 6: '5.1', 8: '7.1' }[ch] || `${ch} ch`) : '';
    return [name, layout, i.bitrate ? `${Math.round(i.bitrate / 1000)} kbps` : ''].filter(Boolean).join(' · ');
  }
  const parts = [(i.format || '').toUpperCase()];
  if (i.bit_depth) parts.push(`${i.bit_depth}-bit`);
  if (i.sample_rate) parts.push(`${i.sample_rate / 1000} kHz`);
  if (!i.bit_depth && i.bitrate) parts.push(`${Math.round(i.bitrate / 1000)} kbps`);
  let label = parts.filter(Boolean).join(' · ');
  if (res.mode === 'flac-copy') label += ' · lossless copy';
  return label;
}

// Under the seek bar, as a music app badges a song: "Hi-Res Lossless" or
// "Lossless" with the wave ribbon, "Dolby Atmos" with the double D. The
// format and its numbers are in the tooltip; a lossy file keeps its plain
// format label.
//
// The Lossless mark: three strands woven together, each rising from a round
// end into an arch, falling in a long stroke that swells on its lower side,
// turning at the bottom and rising again. Each fall passes over the strands
// it crosses, with a thin gap cut around it. The first strand's last rise
// and the third's first one stay hidden under the falls, as in the mark.
// Drawn from its centre line and widths at load rather than spelled out,
// since the outlines are a few hundred points.
const NP_LOSSLESS_SVG = (() => {
  const SEGS = [  // one strand's centre line, as cubic Béziers
    [[23, 136], [23, 76], [48, 31], [78, 31]],
    [[78, 31], [96, 31], [110, 42], [120, 58]],
    [[120, 58], [146, 100], [176, 150], [200, 190]],
    [[200, 190], [206, 203], [214, 212], [226, 212]],
    [[226, 212], [248, 212], [265, 165], [270, 104]],
  ];
  const SHIFT = 85, GAP = 6, FALL = [1.35, 3];  // the fall, in segment units
  const half = u => { const b = Math.exp(-(((u - 2.5) / 0.6) ** 2)); return [9.5 + 13 * b, 9.5 + b]; };
  const bez = (s, t, d) => [0, 1].map(i => {
    const m = 1 - t;
    return d ? 3 * m * m * (s[1][i] - s[0][i]) + 6 * m * t * (s[2][i] - s[1][i]) + 3 * t * t * (s[3][i] - s[2][i])
      : m * m * m * s[0][i] + 3 * m * m * t * s[1][i] + 3 * m * t * t * s[2][i] + t * t * t * s[3][i];
  });
  const P = q => `${q[0].toFixed(1)} ${q[1].toFixed(1)}`;
  // The outline of the strand between `from` and `to`, widened by `grow`;
  // `caps` rounds the start and/or the end.
  const outline = (from, to, grow = 0, caps = [false, false]) => {
    const left = [], right = [], radii = [];
    const n = Math.max(6, Math.round((to - from) * 24));
    for (let j = 0; j <= n; j++) {
      const u = from + (to - from) * j / n;
      const k = Math.min(Math.floor(u), SEGS.length - 1), t = Math.min(1, u - k);
      const p = bez(SEGS[k], t), d = bez(SEGS[k], t, true), len = Math.hypot(d[0], d[1]) || 1;
      const nx = -d[1] / len, ny = d[0] / len;
      const [hl, hr] = half(u).map(h => h + grow);
      left.push([p[0] + nx * hl, p[1] + ny * hl]);
      right.push([p[0] - nx * hr, p[1] - ny * hr]);
      radii.push((hl + hr) / 2);
    }
    const r0 = radii[0].toFixed(1), r1 = radii[n].toFixed(1);
    return 'M' + left.map(P).join('L')
      + (caps[1] ? `A${r1} ${r1} 0 0 0 ` : 'L') + P(right[n])
      + 'L' + right.reverse().map(P).join('L')
      + (caps[0] ? `A${r0} ${r0} 0 0 0 ${P(left[0])}` : '') + 'Z';
  };
  let under = '', over = '', cut = '';
  [[0, 4.45], [0, 5], [0.6, 5]].forEach(([start, end], i) => {
    const at = `transform="translate(${i * SHIFT} 0)"`;
    under += `<path ${at} d="${outline(start, FALL[0], 0, [true, false])}"/><path ${at} d="${outline(FALL[1], end, 0, [false, true])}"/>`;
    over += `<path ${at} d="${outline(FALL[0], FALL[1])}"/>`;
    cut += `<path ${at} d="${outline(FALL[0] + 0.1, FALL[1] - 0.05, GAP)}"/>`;
  });
  return '<svg class="np-mark np-mark-lossless" viewBox="12 19 436 205" fill="currentColor" aria-hidden="true">'
    + '<mask id="np-lossless-gap" maskUnits="userSpaceOnUse" x="0" y="0" width="460" height="240">'
    + `<rect width="460" height="240" fill="#fff"/><g fill="#000">${cut}</g></mask>`
    + `<g mask="url(#np-lossless-gap)">${under}</g>${over}</svg>`;
})();
// Two D's back to back, each a thick outline.
const NP_ATMOS_SVG = '<svg class="np-mark np-mark-atmos" viewBox="0 0 24 16" fill="currentColor" fill-rule="evenodd" aria-hidden="true">'
  + '<path d="M11 1H7a7 7 0 0 0 0 14h4ZM9.4 3.6H7a4.4 4.4 0 0 0 0 8.8h2.4Z"/>'
  + '<path d="M13 1h4a7 7 0 0 1 0 14h-4ZM14.6 3.6H17a4.4 4.4 0 0 1 0 8.8h-2.4Z"/></svg>';
const NP_TIERS = {
  hires: { mark: NP_LOSSLESS_SVG, label: 'Hi-Res Lossless' },
  lossless: { mark: NP_LOSSLESS_SVG, label: 'Lossless' },
  atmos: { mark: NP_ATMOS_SVG, label: 'Dolby Atmos' },
};
function npShowTech(res) {
  const el = $('np-tech');
  const detail = npTechLabel(res);
  const tier = NP_TIERS[res?.tier];
  el.classList.toggle('is-lossless', !!tier);
  el.dataset.tier = res?.tier || '';
  el.title = tier ? detail : 'Played exactly as stored. Formats the window cannot decode are played as a lossless FLAC copy.';
  if (tier) el.innerHTML = `${tier.mark}<span>${escHtml(tier.label)}</span>`;
  else el.textContent = detail;
}

// The star beside the title: the song playing is in Favorite Songs or not.
function npSyncFavorite() {
  const btn = $('np-fav');
  if (!btn) return;
  const path = playerQueue[playerIndex]?.path || '';
  if (path && !lib.favoritesLoaded) { refreshPlayerFavorites(); return; }
  const on = isPlayerFavorite(path);
  btn.disabled = !path;
  btn.classList.toggle('on', on);
  btn.setAttribute('aria-pressed', on ? 'true' : 'false');
  const label = on ? 'Remove from Favorites' : 'Add to Favorites';
  btn.setAttribute('aria-label', label);
  btn.title = label;
}
function npToggleFavorite() {
  const item = playerQueue[playerIndex];
  if (!item?.path) return;
  setPlayerFavorite([item], !isPlayerFavorite(item.path));
}

function npApplyColors(src) {
  const bg = $('np-bg');
  // The music look paints the cover itself, blurred, behind the view.
  if (src) bg.style.setProperty('--np-art', `url("${String(src).replace(/["\\\n]/g, c => encodeURIComponent(c))}")`);
  else bg.style.removeProperty('--np-art');
  if (!src) { bg.style.setProperty('--np-bg', 'linear-gradient(135deg, #5a3a3a, #2c1f1f)'); return; }
  const img = new Image();
  img.onload = () => {
    try {
      const c = document.createElement('canvas');
      c.width = c.height = 8;
      const ctx = c.getContext('2d');
      ctx.drawImage(img, 0, 0, 8, 8);
      const d = ctx.getImageData(0, 0, 8, 8).data;
      let r = 0, g = 0, b = 0;
      for (let k = 0; k < d.length; k += 4) { r += d[k]; g += d[k + 1]; b += d[k + 2]; }
      const n = d.length / 4;
      const tone = (f) => `rgb(${Math.round(r / n * f)}, ${Math.round(g / n * f)}, ${Math.round(b / n * f)})`;
      bg.style.setProperty('--np-bg', `linear-gradient(135deg, ${tone(0.62)}, ${tone(0.32)})`);
      const [c1, c2, c3, c4] = npCoverPalette(d, 8);
      bg.style.setProperty('--np-c1', c1);
      bg.style.setProperty('--np-c2', c2);
      bg.style.setProperty('--np-c3', c3);
      bg.style.setProperty('--np-c4', c4);
    } catch (e) { /* the default tint stays */ }
  };
  img.src = src;
}

// The four colours of the moving background: the average of each quarter of
// the cover (rgba pixels, size × size), brightened a little when very dark so
// a black cover still drifts in something visible.
function npCoverPalette(data, size) {
  const half = size / 2;
  const out = [];
  for (const [qx, qy] of [[0, 0], [1, 0], [1, 1], [0, 1]]) {
    let r = 0, g = 0, b = 0, n = 0;
    for (let y = qy * half; y < (qy + 1) * half; y++) {
      for (let x = qx * half; x < (qx + 1) * half; x++) {
        const k = (y * size + x) * 4;
        r += data[k]; g += data[k + 1]; b += data[k + 2]; n++;
      }
    }
    r /= n; g /= n; b /= n;
    const lift = Math.max(r, g, b) < 48 ? 48 - Math.max(r, g, b) : 0;
    out.push(`rgb(${Math.round(r + lift)}, ${Math.round(g + lift)}, ${Math.round(b + lift)})`);
  }
  return out;
}

// Moving background: the cover's colours drift slowly behind the player.
// Off by default; Settings ▸ Player ▸ Now Playing, saved on this device.
const NP_MOVING_BG_KEY = 'mornye-np-moving-bg';
function movingBackgroundEnabled() {
  try { return localStorage.getItem(NP_MOVING_BG_KEY) === 'on'; } catch (e) { return false; }
}
function setMovingBackground(on) {
  try { localStorage.setItem(NP_MOVING_BG_KEY, on ? 'on' : 'off'); } catch (e) {}
  applyMovingBackground();
}
function applyMovingBackground() {
  const on = movingBackgroundEnabled();
  $('np-view')?.classList.toggle('np-moving-bg', on);
  const box = $('np-moving-bg-enabled');
  if (box) box.checked = on;
}
// After NP_MOVING_BG_KEY: called with the player's other start-up calls,
// before the key existed, it read the saved choice as off.
applyMovingBackground();

// Cover size (Settings › Player): Now Playing's cover from 60% to 100% of
// the room it has, kept on this device.
const NP_COVER_SIZE_KEY = 'mornye-np-cover-size';
function coverSizePercent() {
  let v = 100;
  try { v = Number(localStorage.getItem(NP_COVER_SIZE_KEY)) || 100; } catch (e) {}
  return Math.min(100, Math.max(60, Math.round(v / 5) * 5));
}
function setCoverSize(value) {
  try { localStorage.setItem(NP_COVER_SIZE_KEY, String(value)); } catch (e) {}
  applyCoverSize();
}
function applyCoverSize() {
  const v = coverSizePercent();
  document.documentElement.style.setProperty('--np-cover-scale', String(v / 100));
  const input = $('np-cover-size');
  if (input) { input.value = v; amPaint(input); }
  const label = $('np-cover-size-value');
  if (label) label.textContent = `${v}%`;
}
applyCoverSize();

// A line in the player too long for its box scrolls slowly to its end and
// back instead of being cut off with "…". The text is moved into an inner
// span (the delegated data-onclick links keep working), and a ResizeObserver
// measures again whenever the box changes size — including when the Now
// Playing view, filled while hidden, is opened.
const marqueeObserver = typeof ResizeObserver === 'function'
  ? new ResizeObserver(entries => entries.forEach(e => marqueeMeasure(e.target)))
  : null;

function marqueeFit(el) {
  if (!el) return;
  let inner = el.firstElementChild;
  if (!(inner && inner.classList.contains('marquee-inner') && el.childNodes.length === 1)) {
    inner = document.createElement('span');
    inner.className = 'marquee-inner';
    while (el.firstChild) inner.appendChild(el.firstChild);
    el.appendChild(inner);
  }
  if (marqueeObserver && !el.dataset.marquee) {
    el.dataset.marquee = '1';
    marqueeObserver.observe(el);
  }
  marqueeMeasure(el);
}

function marqueeMeasure(el) {
  const inner = el.firstElementChild;
  if (!inner || !inner.classList.contains('marquee-inner')) return;
  el.classList.remove('marquee');
  const overflow = el.scrollWidth - el.clientWidth;
  if (el.clientWidth > 0 && overflow > 2) {
    el.style.setProperty('--marquee-shift', `${-overflow}px`);
    // About 30px a second, never so short the text flickers past.
    el.style.setProperty('--marquee-dur', `${Math.max(6, overflow / 30 + 4).toFixed(1)}s`);
    el.classList.add('marquee');
  }
}

// The artist and album under the title, as links into the library: an
// artist with a page of their own opens it, anyone else (a featured artist
// is rarely an album artist) opens the songs that name them; the album
// opens its page.
// Inline spans, not <button>s: a button is one unbreakable box, so a line
// cut short with "…" (Reduce Motion, where it does not scroll) lost the whole
// album and showed "Drake — …". A span is cut letter by letter.
function npArtistLinks(names, fallback) {
  const list = names && names.length ? names : artistNames(fallback);
  return list.map(name => `<span class="np-link" role="button" tabindex="0" data-activate data-artist-name="${escHtml(name)}"
    data-onclick="event.stopPropagation(); npGoArtist(this.dataset.artistName)">${escHtml(name)}</span>`).join(', ');
}

// The line under a station, an episode or a book (country and genres, the
// show, the author) as plain text: none of it is an artist or an album of
// the Library, and a comma in it is not a list of names.
function npSpokenCredits(item, res) {
  const text = [res.artist || item.artist, res.album || item.album]
    .map(s => String(s || '').trim()).filter(Boolean)
    .filter((s, i, all) => all.indexOf(s) === i);
  return text.map(s => `<span class="np-plain">${escHtml(s)}</span>`).join('<span class="np-sep" aria-hidden="true"></span>');
}

function npFillCredits(item, res) {
  if (npSpokenMode(item)) {
    NP.albumKey = ''; NP.albumName = '';
    $('np-artist').innerHTML = npSpokenCredits(item, res);
    marqueeFit($('np-artist'));
    return;
  }
  const libItem = lib.items.find(t => t.path === item.path);
  const names = libItem?.artist_names?.length ? libItem.artist_names : artistNames(res.artist);
  const album = (res.album || item.album || '').trim();
  NP.albumKey = libItem ? libAlbumKey(libItem) : '';
  NP.albumName = album;
  const parts = [];
  const artists = npArtistLinks(names, item.artist);
  if (artists) parts.push(artists);
  if (album) parts.push(`<span class="np-link" role="button" tabindex="0" data-activate data-onclick="npGoAlbum()">${escHtml(album)}</span>`);
  // The separator is drawn by CSS (css/components/player.css).
  $('np-artist').innerHTML = parts.join('<span class="np-sep" aria-hidden="true"></span>');
  marqueeFit($('np-artist'));
}

function npShowInLibrary() {
  closeNowPlaying();
  switchView('player');
}

function npGoArtist(name) {
  const key = String(name || '').trim() ? libArtistKey(name) : '';
  if (!key) return;
  npShowInLibrary();
  if (libAll().artists.some(a => a.key === key)) {
    $('player-search').value = '';
    openPlayerArtist(key);
  } else {
    $('player-search').value = name;
    setPlayerTab('songs');
  }
}

function npGoAlbum() {
  npShowInLibrary();
  if (NP.albumKey && libAll().albums.some(a => a.key === NP.albumKey)) {
    $('player-search').value = '';
    openPlayerAlbum(NP.albumKey);
  } else if (NP.albumName) {
    $('player-search').value = NP.albumName;
    setPlayerTab('albums');
  }
}

// Where the animated artwork is served from: the desktop window gets a
// media-server URL, the web UI streams the file through /api/media like the
// audio. None with Reduce Motion on, where the still cover stays.
function npMotionUrl(res) {
  if (!res?.motion_path && !res?.motion_url) return '';
  if (window.matchMedia?.('(prefers-reduced-motion: reduce)').matches) return '';
  return res.motion_url || ('/api/media?path=' + encodeURIComponent(res.motion_path));
}

// ── Canvas ──────────────────────────────────────────────────────────────────
// The short looping video Spotify shows with a track, saved beside the file
// by "Save Spotify Canvas", plays in the cover's square of the full-screen
// player, as in Spotify's Now Playing panel. On by
// default and switched off in Settings → App → Canvas; the choice is per
// device, like the sidebar's.
const NP_CANVAS_KEY = 'mornye-np-canvas';
let npCanvasRes = null;
function canvasEnabled() {
  try { return localStorage.getItem(NP_CANVAS_KEY) !== 'off'; } catch (e) { return true; }
}
function setCanvasEnabled(on) {
  try { localStorage.setItem(NP_CANVAS_KEY, on ? 'on' : 'off'); } catch (e) {}
  const box = $('np-canvas-enabled');
  if (box) box.checked = on;
  npShowCanvas(npCanvasRes);
}
// After NP_CANVAS_KEY: read before it, the switch always showed on.
{ const box = $('np-canvas-enabled'); if (box) box.checked = canvasEnabled(); }
function npCanvasUrl(res) {
  if (!res?.canvas_path && !res?.canvas_url) return '';
  return res.canvas_url || ('/api/media?path=' + encodeURIComponent(res.canvas_path));
}
function npShowCanvas(res) {
  npCanvasRes = res;
  const video = $('np-canvas'), view = $('np-view');
  if (!video || !view) return;
  const url = canvasEnabled() ? npCanvasUrl(res) : '';
  if (!url) {
    view.classList.remove('has-canvas');
    video.pause();
    if (video.dataset.src) { delete video.dataset.src; video.removeAttribute('src'); video.load(); }
    return;
  }
  if (video.dataset.src !== url) {
    // The last track's frame fades out; this one fades in once it can show.
    view.classList.remove('has-canvas');
    video.onloadeddata = () => view.classList.add('has-canvas');
    video.onerror = () => view.classList.remove('has-canvas');
    video.dataset.src = url;
    video.src = url;
  } else if (video.readyState >= 2) {
    view.classList.add('has-canvas');
  }
  npCanvasSync();
}
// Plays only while the view is open and the music is playing.
function npCanvasSync() {
  const video = $('np-canvas');
  if (!video?.dataset.src) return;
  const open = !$('np-view').classList.contains('hidden');
  if (open && !playerEngine.paused) video.play().catch(() => {});
  else video.pause();
}

// The transcript of a podcast episode (spokenLoadTranscript in js/radio.js)
// takes the lyrics' place in Now Playing and the side panel.
function npTranscript(item) {
  return (item?.kind === 'podcast' && spoken.transcripts[item.spokenKey]) || null;
}

function npPaneName() { return $('np-view').dataset.transcript ? 'Transcript' : 'Lyrics'; }

// The transcript's rows as npLines; a speaker is named where it changes.
function npTranscriptLines(rows) {
  const synced = rows[0].start != null;
  let speaker = '';
  const lines = rows.map(r => {
    const name = r.speaker && r.speaker !== speaker ? r.speaker : '';
    speaker = r.speaker || speaker;
    return { t: synced ? r.start : null, text: r.text, name, words: null, voice: 1, bg: '', tr: '', rom: '' };
  });
  return { synced, wordSynced: false, lines };
}

// A transcript that arrives while its episode is already shown.
function npShowTranscript(item) {
  npApplySpokenMode(item);
  npFillLines(item, NP.song.res);
  if (npSynced) npUpdate(npLyricsTime(playerEngine.currentTime), true);
  if (typeof sideShowTranscript === 'function') sideShowTranscript();
}

// What kind of listening this is: "live" (a radio station), "podcast", "book"
// (an audiobook) or "" (a song). Spoken word and radio have no lyrics: the
// lyrics pane, its button and the favourite star go away and the right side
// shows the queue; a live station has no position either, so the seek bar
// and the times go too (css/views/player.css, [data-spoken]).
function npSpokenMode(item) {
  if (item?.live) return 'live';
  if (item?.kind === 'podcast') return 'podcast';
  if (item?.kind === 'book') return 'book';
  return '';
}

let npSpokenQueueShown = false; // the queue took the lyrics' place for spoken word

function npApplySpokenMode(item) {
  const mode = npSpokenMode(item);
  const transcript = !!npTranscript(item);
  for (const el of [$('np-view'), $('player-bar')]) {
    if (!el) continue;
    if (mode) el.dataset.spoken = mode;
    else delete el.dataset.spoken;
    if (transcript) el.dataset.transcript = '1';
    else delete el.dataset.transcript;
  }
  const name = npPaneName();
  const label = $('np-tab-lyrics')?.querySelector('span');
  if (label) label.textContent = name;
  if ($('sp-tab-lyrics')) $('sp-tab-lyrics').textContent = name;
  $('pl-lyrics-btn')?.setAttribute('title', name);
  $('pl-lyrics-btn')?.setAttribute('aria-label', name);
  if (mode && !transcript && npPane === 'lyrics') {
    npShow('queue');
    npSpokenQueueShown = true;
  } else if ((!mode || transcript) && npSpokenQueueShown) {
    npShow('lyrics');
    npSpokenQueueShown = false;
  }
}

function fillNowPlaying(item, res) {
  npApplySpokenMode(item);
  setPlayerArtwork(res.cover || '');
  npResetSync(npOffsetKey(res.title || item.title, res.artist || item.artist));
  $('np-title').textContent = res.title || item.title;
  marqueeFit($('np-title'));
  npFillCredits(item, res);
  $('np-explicit').classList.toggle('hidden', !res.explicit);
  const cover = $('np-cover');
  // The album's animated artwork (cover.webp beside the track) plays in
  // place of the still cover; the colours still come from the still one.
  const motion = npMotionUrl(res);
  cover.parentElement.classList.toggle('empty', !res.cover && !motion);
  cover.parentElement.classList.toggle('animated', !!motion);
  cover.onerror = motion ? () => {
    cover.onerror = null;
    cover.parentElement.classList.remove('animated');
    cover.parentElement.classList.toggle('empty', !res.cover);
    cover.src = res.cover || '';
  } : null;
  cover.src = motion || res.cover || '';
  npApplyColors(res.cover);
  npShowCanvas(res);
  npShowTech(res);
  npSyncFavorite();
  $('np-seek').value = 0;
  npPaintSeek();
  $('np-cur').textContent = '0:00';
  $('np-rem').textContent = '-0:00';
  npFillLines(item, res);
  if (!$('np-queue').classList.contains('hidden')) npRenderQueue();
  if (npPane === 'info') npRenderInfo();
  if (npSynced) npUpdate(npLyricsTime(playerEngine.currentTime), true);
}

// The lyrics pane: the song's lyrics, or the episode's transcript.
function npFillLines(item, res) {
  const transcript = npTranscript(item);
  if (transcript) npResetSync(); // no offset: it is timed to this audio
  const parsed = transcript ? npTranscriptLines(transcript) : parseLyrics(res.lyrics);
  // Before the first line there is an intro: three dots stand in for it and
  // fill up until the words start, like in the mobile app.
  if (!transcript && parsed.synced && parsed.lines.length && parsed.lines[0].t > 3) {
    parsed.lines.unshift({ t: 0, text: '', words: null, voice: 1, bg: '', tr: '', rom: '' });
  }
  npLines = parsed.lines;
  npSynced = parsed.synced;
  npWordSynced = parsed.wordSynced;
  npActive = -1;
  NP.set = new Set(); NP.focus = -2; NP.first = true; NP.lastTime = 0;
  npClearMotion();
  NP.song = { item, res };
  npSyncPane(); // before the rows are measured: the pane may come back
  const box = $('np-lyrics');
  box.classList.toggle('plain', !npSynced);
  box.scrollTop = 0;
  if (!npLines.length) {
    box.style.paddingBottom = '';
    box.innerHTML = '<div class="np-empty">No lyrics for this track.<br><small>Save a .lrc next to the file, or add them with Edit.</small></div>';
  } else {
    // A line ends when its last word does, else when the next one starts.
    npLines.forEach((l, i) => {
      const next = npLines[i + 1];
      if (l.words) {
        // A last piece with no end of its own — one stamp for a whole line,
        // say — lasts about a third of a second a word, never past the
        // next line, before it is shared out word by word.
        const last = l.words[l.words.length - 1];
        if (last.open) {
          const count = (last.text.match(/\S+/g) || []).length;
          const until = next && next.t != null && next.t > last.s ? next.t : Infinity;
          last.e = Math.min(until, last.s + Math.max(0.6, 0.32 * count));
        }
        l.words = npSplitTimedPhrases(l.words);
      }
      l.end = l.words ? l.words[l.words.length - 1].e : (next && next.t != null ? next.t : (l.t ?? 0) + 4);
      if (l.words && next && next.t != null && l.end > next.t + 8) l.end = next.t;
      if (l.bgWords) {
        const last = l.bgWords[l.bgWords.length - 1];
        if (last.open) last.e = Math.max(last.s + 0.6, Math.min(l.end, last.s + 2));
        l.bgWords = npSplitTimedPhrases(l.bgWords);
        // The line stays lit while its backing vocals are still sung.
        l.end = Math.max(l.end, l.bgWords[l.bgWords.length - 1].e);
      }
    });
    if (npSynced && !transcript) npLines = npAddRests(npLines);
    box.innerHTML = npLines.map((l, i) => {
      if (npSynced && !l.text) {
        return `<div class="np-line gap" data-i="${i}"><span class="gd"></span><span class="gd"></span><span class="gd"></span></div>`;
      }
      // Spaces stay outside a word: inside, they would be part of what the
      // lit copy draws and of the box the line wraps around.
      const wordSpans = words => words.map(w => {
        const lead = w.text.match(/^\s*/)[0];
        const core = w.text.trim();
        const tail = w.text.slice(lead.length + core.length);
        return `${escHtml(lead)}<span class="w" data-s="${w.s}" data-e="${w.e}" data-t="${escHtml(core)}">${escHtml(core)}</span>${escHtml(tail)}`;
      }).join('');
      const speaker = l.name ? `<div class="np-speaker">${escHtml(l.name)}</div>` : '';
      const body = speaker + (l.words ? wordSpans(l.words) : escHtml(l.text));
      const extra = (l.rom ? `<div class="np-sub">${escHtml(l.rom)}</div>` : '')
        + (l.tr ? `<div class="np-sub">${escHtml(l.tr)}</div>` : '')
        + (l.bgWords ? `<div class="np-sub bg">${wordSpans(l.bgWords)}</div>` : l.bg ? `<div class="np-sub bg">${escHtml(l.bg)}</div>` : '');
      return `<div class="np-line${l.words || l.bgWords ? ' wsync' : ''}${l.voice === 2 ? ' v2' : ''}" data-i="${i}">${body}${extra}</div>`;
    }).join('');
    box.querySelectorAll('.np-line').forEach(el => el.addEventListener('click', () => {
      const l = npLines[parseInt(el.dataset.i)];
      if (npSynced && l && l.t != null) {
        if (transcript && typeof sleepSeeked === 'function') sleepSeeked(l.t);
        playerEngine.currentTime = npAudioTimeForLyrics(l.t);
        playerEngine.play();
      }
    }));
    npLayoutLyrics();
  }
}

// How long a pause between two lines has to be before the intro's three
// dots stand in for it, as Apple Music does for an instrumental break.
const NP_REST_MIN_S = 5;

// Synced lyrics with a blank row for every long pause between two sung lines.
// A word-synced line knows when its last word ends; a line-synced one only
// knows when it starts, so how long it is sung for is estimated from its
// word count (about 0.45 s a word plus a second, between 2.5 s and 8 s),
// and the line then ends there instead of lasting up to the next one.
// Blank rows already in the file are left as they are.
function npAddRests(lines) {
  const out = [];
  lines.forEach((l, i) => {
    out.push(l);
    const next = lines[i + 1];
    if (!l.text || !next || !next.text || l.t == null || next.t == null) return;
    let sungUntil = l.end;
    if (!l.words) {
      const count = (l.text.match(/\S+/g) || []).length;
      sungUntil = l.t + Math.min(8, Math.max(2.5, 0.45 * count + 1));
    }
    if (next.t - sungUntil < NP_REST_MIN_S) return;
    l.end = Math.min(l.end, sungUntil);
    out.push({ t: sungUntil, end: next.t, text: '', words: null, voice: 1, bg: '', tr: '', rom: '' });
  });
  return out;
}

function setPlayerArtwork(src) {
  const wrap = $('pl-artwork');
  const image = $('pl-cover');
  if (!wrap || !image) return;
  wrap.classList.remove('has-artwork');
  image.onload = () => wrap.classList.add('has-artwork');
  image.onerror = () => wrap.classList.remove('has-artwork');
  image.removeAttribute('src');
  if (src) image.src = src;
}

// ── Lyrics engine ───────────────────────────────────────────────────────────
// The view logic of the mobile app's lyrics screen, ported:
//  * the sung line sits near the TOP of the pane (6% of the height, 16–48 px),
//    not in the middle, so what comes next is what you see;
//  * moving to a new line is a critically damped spring (550 ms, no overshoot);
//    the rows after it follow a softer spring one after another (35 ms apart),
//    so the list ripples instead of sliding as a block;
//  * lines other than the sung one are defocused by distance (2.4 / 3.6 / 4.8);
//  * a line stays in focus while the previous one is still being sung (duets);
//  * words fill with a soft edge, rise a little, and a held word glows;
//  * a blank stretch shows three dots that fill with the gap;
//  * scrolling by hand pauses the follow for 4 s.
const NP = { set: new Set(), focus: -2, first: true, lastTime: 0, userScrolling: false, userTimer: 0,
  motion: new Map(), motionRaf: 0 };

// Lyrics blur and text size (Settings › Player), as in the mobile app: the
// blur is a strength from off to 150% of the mobile defocus (2.4 / 3.6 /
// 4.8 px by distance from the sung line), the size 80% to 140%. Both kept
// on this device.
const NP_LYRICS_BLUR_KEY = 'mornye-np-lyrics-blur';
const NP_LYRICS_SIZE_KEY = 'mornye-np-lyrics-size';
function npStoredPercent(key, min, max, step) {
  let v = 100;
  try { const s = localStorage.getItem(key); if (s !== null && s !== '' && Number.isFinite(Number(s))) v = Number(s); } catch (e) {}
  return Math.min(max, Math.max(min, Math.round(v / step) * step));
}
let NP_BLUR = npStoredPercent(NP_LYRICS_BLUR_KEY, 0, 150, 10) / 100;
function npShowPercent(id, v, off) {
  const input = $(id);
  if (input) { input.value = v; if (typeof amPaint === 'function') amPaint(input); }
  const label = $(id + '-value');
  if (label) label.textContent = off && v === 0 ? off : `${v}%`;
}
function setLyricsBlur(value) {
  try { localStorage.setItem(NP_LYRICS_BLUR_KEY, String(value)); } catch (e) {}
  applyLyricsBlur();
  npUpdate(NP.lastTime, true);
}
function applyLyricsBlur() {
  const v = npStoredPercent(NP_LYRICS_BLUR_KEY, 0, 150, 10);
  NP_BLUR = v / 100;
  npShowPercent('np-lyrics-blur', v, 'Off');
}
function setLyricsSize(value) {
  try { localStorage.setItem(NP_LYRICS_SIZE_KEY, String(value)); } catch (e) {}
  applyLyricsSize();
  // Rows change height: the sung one goes back to its place.
  if (NP.focus >= 0 && !NP.userScrolling) npScrollToFocus(NP.focus, 'instant');
}
function applyLyricsSize() {
  const v = npStoredPercent(NP_LYRICS_SIZE_KEY, 80, 140, 5);
  document.documentElement.style.setProperty('--np-lyrics-size', String(v / 100));
  npShowPercent('np-lyrics-size', v);
}
applyLyricsBlur();
applyLyricsSize();
const NP_SCROLL_S = 0.55, NP_TOTAL_S = 0.8;
// The list scroll to a new line, as in the mobile app: two critically damped
// springs in a row, so speed and acceleration both start at zero. A single
// spring accelerates hardest on its first frame, which read as a jerk.
const npSoftSpring = s => { const x = 20 * s; return 1 - Math.exp(-x) * (1 + x + x * x / 2); };
const npScrollCurve = u => npSoftSpring(u * NP_SCROLL_S) / npSoftSpring(NP_SCROLL_S);
const npSoft = s => {                                                  // stiffness 121, ratio .85
  if (s <= 0) return 0;
  const w = 11, z = 0.85, wd = w * Math.sqrt(1 - z * z);
  return 1 - Math.exp(-z * w * s) * (Math.cos(wd * s) + (z * w / wd) * Math.sin(wd * s));
};
const npEase = v => { const t = Math.min(1, Math.max(0, v)); return t * t * (3 - 2 * t); };

// Where the sung line sits, from the top of the pane. Never less than 34px:
// the pane's mask fades the first 22px out (player.css), and a smaller inset
// put the first and the sung line half inside that fade on short windows.
function npInset() { return Math.min(56, Math.max(34, window.innerHeight * 0.06)); }

function npLayoutLyrics() {
  const box = $('np-lyrics');
  const inset = npInset();
  box.style.paddingTop = inset + 'px';
  // The old padding would hold the pane at its old height.
  box.style.paddingBottom = '0px';
  const last = box.lastElementChild;
  // Enough room under the last line for it to reach the same focus position.
  box.style.paddingBottom = Math.max(inset, box.clientHeight - (last ? last.offsetHeight : 0) - inset) + 'px';
}
window.addEventListener('resize', () => { if (!$('np-view').classList.contains('hidden')) npLayoutLyrics(); });
document.querySelector('#np-view .np-sync-controls')?.addEventListener('toggle', () => {
  if ($('np-view').classList.contains('hidden') || !npLines.length) return;
  npLayoutLyrics();
  if (NP.focus >= 0) npScrollToFocus(NP.focus, 'instant');
});

function npClearMotion() {
  cancelAnimationFrame(NP.motionRaf); NP.motionRaf = 0;
  NP.motion.forEach((m, el) => { el.style.transform = ''; });
  NP.motion.clear();
}

function npOffsetNow(m, now) {
  const elapsed = (now - m.t0) / 1000;
  if (m.kind === 'seek') {
    const u = Math.min(1, elapsed / 0.22);
    return (m.init + m.D) * Math.pow(1 - u, 3);                        // ease-out cubic
  }
  if (elapsed >= NP_TOTAL_S) return 0;
  const s = npScrollCurve(Math.min(1, elapsed / NP_SCROLL_S));
  const inherited = m.init * (1 - s);
  let off = inherited + m.D * (1 - s);
  if (m.k > 0) {
    const d = Math.max(-96, Math.min(96, m.D));
    const delay = Math.min(6, m.k) * 0.035;
    const f = elapsed <= delay ? 0 : npSoft(elapsed - delay);
    off = inherited + m.D * (1 - s) + d * (s - f);
  }
  return off;
}

function npMotionTick(now) {
  NP.motionRaf = 0;
  let live = false;
  NP.motion.forEach((m, el) => {
    const done = (now - m.t0) / 1000 >= (m.kind === 'seek' ? 0.22 : NP_TOTAL_S);
    if (done) { el.style.transform = ''; NP.motion.delete(el); return; }
    el.style.transform = `translateY(${npOffsetNow(m, now).toFixed(2)}px)`;
    live = true;
  });
  if (live) NP.motionRaf = requestAnimationFrame(npMotionTick);
}

function npScrollToFocus(focus, mode) {
  const box = $('np-lyrics');
  const el = box.children[focus];
  if (!el || !box.clientHeight) return;
  const target = Math.max(0, Math.min(el.offsetTop - npInset(), box.scrollHeight - box.clientHeight));
  const D = target - box.scrollTop;
  if (mode === 'instant' || Math.abs(D) < 0.5) { box.scrollTop = target; npClearMotion(); return; }
  const now = performance.now();
  const rows = [...box.children].slice(Math.max(0, focus - 6), focus + 24);
  rows.forEach((row, n) => {
    const idx = Math.max(0, focus - 6) + n;
    const prev = NP.motion.get(row);
    row.style.transform = '';
    NP.motion.set(row, { t0: now, D, k: idx - focus, init: prev ? npOffsetNow(prev, now) : 0, kind: mode });
  });
  box.scrollTop = target;
  rows.forEach(row => {
    const m = NP.motion.get(row);
    row.style.transform = `translateY(${npOffsetNow(m, now).toFixed(2)}px)`;
  });
  if (!NP.motionRaf) NP.motionRaf = requestAnimationFrame(npMotionTick);
}

// The line the view follows. A line still being sung keeps the focus only
// when another voice has started over it (a duet); for one singer, a held
// last word running into the next line used to keep the view a line behind.
// The line the view centres on: the earliest one still being sung. In
// word-synced lyrics the next line often starts before the last word of the
// current one ends; moving on at its start scrolled away from a line still
// being sung. That used to be held only for a duet's other voice. The newer
// line is lit meanwhile all the same (it is in `set`).
function npFocusFor(active, set, time) {
  let focus = active;
  for (let i = active - 1; i >= 0; i--) {
    if (!set.has(i)) continue;
    const line = npLines[i];
    if (!line.text) break;
    if (line.end > time && line.t < npLines[active].t) focus = i;
  }
  return focus;
}

// Lift and glow envelopes of a timed word, as in the mobile app.
function npLift(elapsed, duration) {
  const normal = npEase((elapsed + 180) / 720);
  const held = Math.min(1, Math.max(0, (duration - 1000) / 1500));
  if (held === 0) return normal;
  const rise = npEase((elapsed - 400) / Math.min(1200, (duration - 400) * 0.6));
  const settle = npEase((duration - elapsed) / 600);
  return normal + 1.3 * held * rise * settle;
}
function npGlow(elapsed, duration) {
  const strength = Math.min(1, Math.max(0, (duration - 900) / 1100));
  if (strength === 0) return 0;
  return strength * npEase((elapsed - 250) / Math.min(900, duration * 0.5)) * npEase((duration + 500 - elapsed) / 500);
}

function npUpdate(time, force) {
  if (!npSynced || !npLines.length) return;
  const box = $('np-lyrics');
  const els = box.children;
  if (els.length !== npLines.length) return;

  let idx = -1;
  for (let i = 0; i < npLines.length; i++) { if (npLines[i].t <= time) idx = i; else break; }
  const set = new Set();
  if (idx >= 0) {
    set.add(idx);
    for (let i = idx - 1; i >= 0 && i > idx - 4; i--) if (npLines[i].text && npLines[i].end > time) set.add(i);
  }
  const focus = idx < 0 ? -1 : npFocusFor(idx, set, time);
  const sig = [...set].join(',');
  if (force || focus !== NP.focus || sig !== NP.sig) {
    const leaving = [...(NP.set || [])].filter(i => !set.has(i));
    NP.set = set; NP.sig = sig;
    // A transcript has thousands of rows and no blur: only those that
    // change are touched.
    const few = !!$('np-view')?.dataset.transcript;
    if (few) {
      leaving.forEach(i => els[i]?.classList.remove('active'));
      set.forEach(i => els[i].classList.add('active'));
    }
    for (let i = 0; !few && i < els.length; i++) {
      const active = set.has(i);
      els[i].classList.toggle('active', active);
      const dist = focus < 0 ? 9 : Math.abs(i - focus);
      const blur = active || i === focus ? 0 : NP_BLUR * (focus < 0 ? 4.8 : dist === 1 ? 2.4 : dist === 2 ? 3.6 : 4.8);
      els[i].style.setProperty('--b', blur.toFixed(2) + 'px');
    }
    leaving.forEach(i => els[i] && els[i].querySelectorAll('.w').forEach(w => {
      w.style.removeProperty('--p'); w.style.removeProperty('--l'); w.style.removeProperty('--g');
    }));
    leaving.forEach(i => els[i] && els[i].querySelectorAll('.gd').forEach(d => { d.style.opacity = ''; d.style.transform = ''; }));
    if (focus !== NP.focus && focus >= 0 && !NP.userScrolling) {
      const jumped = Math.abs(time - NP.lastTime) > 0.75;
      npScrollToFocus(focus, NP.first ? 'instant' : (jumped ? 'seek' : 'spring'));
      NP.first = false;
    } else if (focus < 0 && NP.focus >= 0 && !NP.userScrolling) {
      // Back before the first line (a seek to the start, or a new track
      // whose first line comes within its first seconds): the view goes
      // back to the top instead of staying where the last line left it.
      npClearMotion();
      box.scrollTop = 0;
    }
    NP.focus = focus;
  }
  NP.lastTime = time;

  // Per-word fill, lift and glow, and the dots of a blank stretch.
  set.forEach(i => {
    const l = npLines[i], el = els[i];
    if (!l.text) {
      const span = Math.max(l.end - l.t, 0.001);
      const p = Math.min(1, Math.max(0, (time - l.t) / span));
      const breath = Math.sin(Math.PI * ((performance.now() % 3600) / 3600));
      [...el.children].forEach((dot, n) => {
        dot.style.opacity = (0.25 + 0.75 * Math.min(1, Math.max(0, p * 3 - n))).toFixed(3);
        dot.style.transform = `scale(${(1 + 0.24 * breath * breath).toFixed(3)})`;
      });
      return;
    }
    if (!l.words && !l.bgWords) return;
    el.querySelectorAll('.w').forEach(w => {
      const s = Number(w.dataset.s), e = Number(w.dataset.e);
      const dur = Math.max((e - s) * 1000, 1), elapsed = (time - s) * 1000;
      const p = time <= s ? 0 : (time >= e ? 1 : (time - s) / Math.max(e - s, 0.05));
      const lift = npLift(elapsed, dur), glow = npGlow(elapsed, dur);
      w.style.setProperty('--p', p.toFixed(3));
      w.style.setProperty('--l', (lift * 1.7).toFixed(2));
      w.style.setProperty('--g', glow.toFixed(2));
    });
  });
}

(function initLyricScrollGuard() {
  const box = $('np-lyrics');
  if (!box) return;
  const hold = () => {
    NP.userScrolling = true;
    npClearMotion();
    clearTimeout(NP.userTimer);
    NP.userTimer = setTimeout(() => {
      NP.userScrolling = false;
      NP.focus = -2;                       // follow again, with the spring
      npUpdate(npLyricsTime(playerEngine.currentTime), true);
    }, 4000);
  };
  box.addEventListener('wheel', hold, { passive: true });
  box.addEventListener('touchmove', hold, { passive: true });
})();

// The lyric clock, as in the mobile app. The reported position lands a few
// tens of milliseconds either side of the real one; read as it is, a report
// just behind the end of a line lit that line again and scrolled back and
// forward. While playing the clock runs on its own and closes the gap to the
// report by running a little slow or fast over NP_CATCHUP_S, so it only
// moves forward; a gap of NP_SEEK_S or more is a seek and applies at once.
// It also runs two frames ahead, the time a frame takes to reach the screen.
const NP_SEEK_S = 0.75, NP_CATCHUP_S = 2;
const NP_CLOCK = { pos: 0, at: 0, rate: 1, frame: 1000 / 60, lastFrame: 0 };
function npClockTime() {
  const audio = playerEngine;
  const reported = audio.currentTime;
  if (audio.paused || (typeof playerSeeking !== 'undefined' && playerSeeking)) {
    NP_CLOCK.at = 0;
    return reported;
  }
  const now = performance.now();
  const r = Number(audio.playbackRate);
  const speed = Number.isFinite(r) && r > 0 ? r : 1;
  if (!NP_CLOCK.at) {
    NP_CLOCK.pos = reported; NP_CLOCK.rate = 1;
  } else {
    const predicted = NP_CLOCK.pos + (now - NP_CLOCK.at) / 1000 * speed * NP_CLOCK.rate;
    const drift = reported - predicted;
    if (Math.abs(drift) >= NP_SEEK_S) {
      NP_CLOCK.pos = reported; NP_CLOCK.rate = 1;
    } else {
      NP_CLOCK.pos = predicted;
      NP_CLOCK.rate = Math.min(1.5, Math.max(0.5, 1 + drift / NP_CATCHUP_S));
    }
  }
  NP_CLOCK.at = now;
  const lead = Math.min(0.04, Math.max(0.008, 2 * NP_CLOCK.frame / 1000));
  return NP_CLOCK.pos + lead * speed;
}

// Once per frame while playing.
let npRaf = 0;
function npTick(now) {
  npRaf = 0;
  const audio = playerEngine;
  if (audio.paused || $('np-view').classList.contains('hidden')) { NP_CLOCK.at = 0; NP_CLOCK.lastFrame = 0; return; }
  // The display's frame time, for the clock's lead.
  const dt = NP_CLOCK.lastFrame ? now - NP_CLOCK.lastFrame : 0;
  if (dt > 4 && dt < 50) NP_CLOCK.frame += (dt - NP_CLOCK.frame) * 0.05;
  NP_CLOCK.lastFrame = now;
  npUpdate(npLyricsTime(npClockTime()));
  npRaf = requestAnimationFrame(npTick);
}
function npStartTick() { if (!npRaf) { NP_CLOCK.at = 0; NP_CLOCK.lastFrame = 0; npRaf = requestAnimationFrame(npTick); } }
function npSyncLyrics(time) { npUpdate(npLyricsTime(playerEngine.paused ? time : npClockTime())); }

// ── Chapters of an episode or a book ────────────────────────────────────────
// A book's come with each part; an episode's are read by spokenLoadChapters.
function npChapters(item) {
  return item?.chapters || (item?.chapters_url && spoken.chapters[item.chapters_url]) || [];
}

// The chapter `time` falls in, -1 before the first.
function npChapterAt(chapters, time) {
  let at = -1;
  while (at + 1 < chapters.length && chapters[at + 1].start <= time + 0.05) at++;
  return at;
}

function npSeekChapter(i) {
  const c = npChapters(playerQueue[playerIndex])[i];
  if (!c) return;
  if (typeof sleepSeeked === 'function') sleepSeeked(c.start);
  playerEngine.currentTime = c.start;
}

function npSyncChapter() {
  if ($('np-queue').classList.contains('hidden')) return;
  const chapters = npChapters(playerQueue[playerIndex]);
  if (!chapters.length) return;
  const at = npChapterAt(chapters, playerEngine.currentTime || 0);
  $('np-queue').querySelectorAll('[data-chapter]').forEach(el => {
    const on = Number(el.dataset.chapter) === at;
    el.classList.toggle('active', on);
    if (on) el.setAttribute('aria-current', 'true');
    else el.removeAttribute('aria-current');
  });
}

function npChapterRows() {
  const chapters = npChapters(playerQueue[playerIndex]);
  if (!chapters.length) return [];
  const at = npChapterAt(chapters, playerEngine.currentTime || 0);
  return ['<div class="np-queue-head"><span>Chapters</span></div>', ...chapters.map((c, i) => `<div class="np-queue-row${i === at ? ' active' : ''}"${i === at ? ' aria-current="true"' : ''} role="button" tabindex="0" data-activate data-chapter="${i}" data-onclick="npSeekChapter(${i})">
       <span class="t">${escHtml(c.title || `Chapter ${i + 1}`)}</span><span class="a">${fmtTime(c.start)}</span></div>`)];
}

function npRenderQueue() {
  const previous = playerPrevious && playerEngine.kind !== 'remote'
    ? '<button type="button" class="np-queue-save" data-onclick="playerRestorePrevious()">Previous queue</button>' : '';
  const rows = playerQueue.length ? [...npChapterRows(), `<div class="np-queue-head"><span>Up Next</span>
    <span class="np-queue-actions">${previous}<button type="button" class="np-queue-save" id="np-queue-save" data-onclick="npSaveQueueAsPlaylist(this)" aria-haspopup="menu" title="Save the whole queue, in its order, to a playlist">Save as Playlist</button></span></div>`] : [];
  for (let n = Math.max(0, playerPos); n < Math.min(playerOrder.length, Math.max(0, playerPos) + 200); n++) {
    const i = playerOrder[n], q = playerQueue[i];
    if (!q) continue;
    rows.push(`<div class="np-queue-row${n === playerPos ? ' active' : ''}" role="button" tabindex="0" data-activate data-onclick="loadPlayerTrack(${i})">
       <span class="t">${escHtml(q.title)}</span><span class="a">${npSpokenMode(q) ? escHtml(q.artist || '') : npArtistLinks(lib.items.find(t => t.path === q.path)?.artist_names, q.artist)}</span></div>`);
  }
  $('np-queue').innerHTML = rows.join('');
}
