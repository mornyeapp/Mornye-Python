// The lyrics offset kept per song, episode and book chapters, the previous
// queue and the sleep timer: the real functions in one stand-in page.
import test from 'node:test';
import assert from 'node:assert/strict';
import { appSource, source, pick } from './load.mjs';
import { page, tick, deferred } from './fake_page.mjs';

const APP = appSource();
const fn = (name) => {
  const m = new RegExp(`^(?:async )?function ${name}\\(`, 'm').exec(APP);
  if (!m) throw new Error(`no function ${name}`);
  return APP.slice(m.index, APP.indexOf('\n}\n', m.index) + 2);
};
const plain = (v) => JSON.parse(JSON.stringify(v));

const REAL = [
  'createPlayerEngine', 'playerBrowserEngine', 'playerNativeEngine',
  'playerBuildOrder', 'updatePlayerModes', 'playerToggleShuffle', 'startPlayback',
  'playerCompact', 'playerSnapshot', 'playerKeepQueue', 'playerRestorePrevious', 'playerQueueArrived',
  'loadPlayerTrack', 'playerUseEngineFor', 'playerEnded', 'playerNext', 'playerToggle', 'sideClear', 'connectPlayQueue',
  'playerUpcomingIndex', 'playerUpcomingPath', 'playerRefreshNext', 'playerOnAdvanced',
  'playerPlaySimilar', 'spokenArm', 'playSpokenStream', 'followMovedFiles',
  'spokenLoadChapters', 'bookQueueItems', 'spokenEpisodeItem',
  'npChapters', 'npChapterAt', 'npChapterRows', 'npSeekChapter', 'npRenderQueue',
  'npShowOffset', 'npOffsetKey', 'npSongOffsetKey', 'npReadOffsets', 'npSaveOffset', 'npResetSync', 'npSetSync',
];

// Enough of an <audio> element.
function fakeAudio() {
  const attrs = {}, handlers = {};
  return {
    paused: true, currentTime: 0, duration: 200, volume: 1, muted: false, playbackRate: 1,
    set src(v) { attrs.src = v; this.currentTime = 0; this.paused = true; },
    getAttribute: (k) => attrs[k] ?? null,
    removeAttribute: (k) => { delete attrs[k]; },
    addEventListener(type, f) { (handlers[type] ||= []).push(f); },
    fire(type) { for (const f of handlers[type] || []) f(); },
    play() { this.paused = false; this.fire('play'); return Promise.resolve(); },
    pause() { this.paused = true; this.fire('pause'); },
    load() {},
  };
}

function player(extra = {}) {
  const clock = { now: 1_000_000 };
  const intervals = new Map();
  const store = new Map();
  const calls = [];
  const toasts = [];
  const noop = () => {};
  let ids = 0;
  const p = page([], {
    Date: { now: () => clock.now },
    performance: { now: () => clock.now },
    setInterval: (f) => { intervals.set(++ids, f); return ids; },
    clearInterval: (id) => { intervals.delete(id); },
    localStorage: { getItem: (k) => store.get(k) ?? null, setItem: (k, v) => store.set(k, v) },
    toastMgr: {
      info: (message, options) => { toasts.push({ message, options }); return 'toast'; },
      dismiss: noop, error: noop, success: noop, warning: noop,
    },
    PLAYER_ENGINE_EVENTS: ['play', 'pause', 'timeupdate', 'ended', 'loadedmetadata', 'seeked', 'error'],
    NP_OFFSETS_KEY: 'mornye-lyrics-offsets', NP_OFFSETS_MAX: 500, NP_SYNC: { offset: 0, speed: 1 }, NP: {},
    playerQueue: [], playerOrder: [], playerIndex: -1, playerPos: -1, playerToken: 0,
    playerShuffle: false, playerRepeat: 'off', playerContext: null, playerWhy: null,
    playerPrevious: null, playerQueueSeek: null, playerLoadedToken: -1, playerSourceQuality: '', listenState: null,
    playerRemote: null, castStartAt: 0, connect: { applying: false }, lib: { items: [] },
    spoken: { chapters: {} },
    plural: (n, word) => `${n} ${word}${n === 1 ? '' : 's'}`,
    fmtTime: (s) => `${Math.floor(s / 60)}:${String(Math.floor(s % 60)).padStart(2, '0')}`,
    displayArtists: (a) => a || '', npArtistLinks: (_n, a) => a || '', npSpokenMode: () => '',
    listenNew: (item) => ({ item }), listenAdvance: noop,
    listenFinish: () => { p.ctx.listenState = null; },
    playerLog: noop, playerBecause: noop, markPlayingRow: noop, setPlayerArtwork: noop, marqueeFit: noop,
    playerAbReset: noop, playerShowQuality: noop, fillNowPlaying: noop, playerMediaMetadata: noop,
    playerNativePreferred: () => false, playerMediaSessionActive: noop, playerBrowser: null, playerNative: null, playerGuessContext: () => null, connectSchedule: noop,
    sideRenderQueue: noop, openNowPlaying: noop, npUpdate: noop, npLyricsTime: (t) => t, npCloseSync: noop,
    plays: calls,
    ...extra,
  });
  const { ctx } = p;
  ctx.window.pywebview = { api: { prepare_playback: async (path) => ({ status: 'ok', path, url: path }) } };
  p.run(REAL.map(fn).join('\n'));
  const audio = fakeAudio();
  ctx.playerEngine = ctx.createPlayerEngine(ctx.playerBrowserEngine(audio));
  p.run(source('js/sleep-timer.js'));
  ctx.playerEngine.addEventListener('ended', () => ctx.playerEnded());
  ctx.playerEngine.addEventListener('loadedmetadata', () => ctx.playerQueueArrived());
  p.$('np-queue').classList.add('hidden');
  // Time passes: every live interval runs once.
  const advance = (ms) => { clock.now += ms; for (const f of [...intervals.values()]) f(); };
  return { ...p, audio, clock, advance, store, toasts };
}

const songs = (...names) => names.map((n) => ({ path: `/m/${n}`, title: n, artist: 'A' }));
const paths = (ctx) => plain(ctx.playerOrder.map((i) => ctx.playerQueue[i].path.slice(3)));
const current = (ctx) => ctx.playerQueue[ctx.playerIndex].path.slice(3);

async function start(p, items, index = 0) {
  p.ctx.startPlayback(items, index, false, false, null);
  await tick();
}

// ── Lyrics offset ───────────────────────────────────────────────────────────
test('the lyrics offset comes back with its song; 0 forgets it and speed is not kept', () => {
  const p = player();
  const { ctx } = p;
  const key = ctx.npOffsetKey('Song', 'Band');
  ctx.NP.song = { item: { title: 'song.flac' }, res: { title: 'Song', artist: 'Band' } };
  ctx.npSetSync('offset', '1.5');
  ctx.npSetSync('speed', '1.05');
  ctx.npResetSync(ctx.npOffsetKey('Other', 'Band'));
  assert.equal(ctx.NP_SYNC.offset, 0);
  ctx.npResetSync(key);
  assert.equal(ctx.NP_SYNC.offset, 1.5);
  assert.equal(ctx.NP_SYNC.speed, 1);
  assert.equal(p.$('np-sync-offset').value, '1.5');
  assert.equal(p.$('np-sync-offset-value').textContent, '+1.5 s');
  assert.equal(key, ctx.npOffsetKey('SONG', 'band'));
  ctx.npSetSync('offset', '0');
  assert.deepEqual(JSON.parse(p.store.get('mornye-lyrics-offsets')), {});
});

test('at 500 songs the oldest edit is dropped', () => {
  const p = player();
  for (let i = 0; i < 500; i++) { p.clock.now++; p.ctx.npSaveOffset(`k${i}`, 100); }
  p.clock.now++;
  p.ctx.npSaveOffset('k0', 200); // edited again: no longer the oldest
  p.clock.now++;
  p.ctx.npSaveOffset('new', 100);
  const all = JSON.parse(p.store.get('mornye-lyrics-offsets'));
  assert.equal(Object.keys(all).length, 500);
  assert.ok(all.new && all.k0 && !all.k1);
});

// ── Chapters ────────────────────────────────────────────────────────────────
test('an episode carries its chapters file and a book part its own chapters', () => {
  const p = player({ episodeProgress: () => ({}) });
  assert.equal(p.ctx.spokenEpisodeItem({ url: 'u', chapters_url: 'c.json' }, null).chapters_url, 'c.json');
  const items = p.ctx.bookQueueItems({
    id: 'b', parts: [{ path: '/1' }, { path: '/2' }],
    chapters: [{ title: 'One', part: 0, start: 0 }, { title: 'Two', part: 1, start: 0 }, { title: 'Three', part: 1, start: 60 }],
  });
  assert.deepEqual(items.map((i) => i.chapters.map((c) => c.title)), [['One'], ['Two', 'Three']]);
});

test('chapters are read once per episode, and a late answer is dropped', async () => {
  const answers = [];
  const p = player();
  p.ctx.spokenApi = () => ({ podcast_chapters: (url) => { const d = deferred(); answers.push({ url, ...d }); return d.promise; } });
  const episode = (n) => ({ path: `/m/${n}`, title: n, chapters_url: `${n}.json` });
  await start(p, [episode('a'), episode('b')]);
  p.ctx.loadPlayerTrack(1);
  await tick();
  answers[0].resolve({ status: 'ok', chapters: [{ start: 0, title: 'late' }] });
  answers[1].resolve({ status: 'ok', chapters: [{ start: 0, title: 'Intro' }, { start: 90, title: 'Talk' }] });
  await tick();
  assert.deepEqual(Object.keys(p.ctx.spoken.chapters), ['b.json']);
  p.ctx.loadPlayerTrack(1);
  await tick();
  assert.equal(answers.length, 2);
});

test('the chapter list stands above Up Next, marks the current one and seeks', async () => {
  const p = player();
  const item = { path: '/m/e', title: 'e', chapters: [{ start: 0, title: 'Intro' }, { start: 90, title: '' }] };
  await start(p, [item]);
  p.audio.currentTime = 100;
  p.ctx.npRenderQueue();
  const html = p.$('np-queue').innerHTML;
  assert.ok(html.indexOf('Chapters') < html.indexOf('Up Next'));
  assert.match(html, /active" aria-current="true"[^>]*data-chapter="1"/);
  assert.match(html, /Chapter 2/);
  p.ctx.npSeekChapter(0);
  assert.equal(p.audio.currentTime, 0);
});

// ── Previous queue ──────────────────────────────────────────────────────────
test('Undo after Clear brings the songs back without reloading; going back swaps again', async () => {
  const p = player();
  const { ctx } = p;
  await start(p, songs('a', 'b', 'c', 'd'), 1);
  p.audio.currentTime = 42;
  const token = ctx.playerToken;
  ctx.sideClear();
  assert.deepEqual(paths(ctx), ['a', 'b']);
  p.toasts.at(-1).options.action.onClick();
  assert.deepEqual(paths(ctx), ['a', 'b', 'c', 'd']);
  assert.equal(current(ctx), 'b');
  assert.equal(ctx.playerToken, token);
  assert.equal(p.audio.currentTime, 42);
  ctx.playerRestorePrevious();
  assert.deepEqual(paths(ctx), ['a', 'b']);
});

test('cleared songs do not come back when shuffle is turned on', async () => {
  const p = player();
  await start(p, songs('a', 'b', 'c', 'd', 'e'), 1);
  p.ctx.sideClear();
  p.ctx.playerToggleShuffle();
  assert.deepEqual(paths(p.ctx).sort(), ['a', 'b']);
});

test('a replaced queue comes back in its saved order, at its position after loadedmetadata', async () => {
  const p = player();
  const { ctx } = p;
  await start(p, songs('a', 'b', 'c'));
  ctx.playerOrder = [2, 0, 1];
  ctx.playerPos = 1;
  p.audio.currentTime = 30;
  await start(p, songs('x', 'y'));
  ctx.playerToggleShuffle();
  ctx.playerRestorePrevious();
  await tick();
  assert.deepEqual(paths(ctx), ['c', 'a', 'b']);
  assert.equal(current(ctx), 'a');
  assert.equal(ctx.playerShuffle, false);
  assert.equal(p.audio.currentTime, 0, 'not before the file has opened');
  p.audio.fire('loadedmetadata');
  assert.equal(p.audio.currentTime, 30);
  ctx.playerRestorePrevious();
  await tick();
  assert.deepEqual(paths(ctx).sort(), ['x', 'y']);
});

test('single songs, stations, remote queues and the same songs again are not kept', async () => {
  const p = player();
  const { ctx } = p;
  await start(p, songs('a', 'b'));
  await start(p, songs('b', 'a'));
  assert.equal(ctx.playerPrevious, null, 'the same songs');
  await start(p, songs('one'));
  assert.equal(ctx.playerPrevious.queue.length, 2);
  await start(p, songs('x', 'y'));
  assert.equal(ctx.playerPrevious.queue.length, 2, 'a single song does not take its place');
  ctx.playerPrevious = null;
  ctx.playerQueue[0].live = true;
  assert.equal(ctx.playerSnapshot(), null);
  delete ctx.playerQueue[0].live;
  ctx.playerEngine.use({ kind: 'remote', attach() {} });
  assert.equal(ctx.playerSnapshot(), null);
});

test('a queue handed over by another device keeps the one it replaces', async () => {
  const p = player({
    connectApi: () => ({ connect_resolve: async (queue) => ({ status: 'ok', items: queue }) }),
    connectStartIndex: (_slots, i) => i, connectRepeatIn: (m) => m, connectAutoplayBlocked() {},
  });
  await start(p, songs('a', 'b'));
  await p.ctx.connectPlayQueue({ queue: songs('x', 'y'), index: 0 });
  assert.deepEqual(plain(p.ctx.playerPrevious.queue.map((q) => q.title)), ['a', 'b']);
});

// ── Sleep timer ─────────────────────────────────────────────────────────────
test('the last minute fades by the square of what is left; the volume stays the user’s', async () => {
  const p = player();
  const { ctx } = p;
  await start(p, songs('a', 'b'));
  ctx.playerEngine.volume = 0.8;
  ctx.sleepStart(15);
  p.advance(13 * 60000);
  assert.equal(p.audio.volume, 0.8);
  p.advance(90000); // 30 s left
  assert.ok(Math.abs(p.audio.volume - 0.8 * 0.25) < 1e-9);
  assert.equal(ctx.playerEngine.volume, 0.8);
  ctx.playerEngine.volume = 0.4;
  assert.ok(Math.abs(p.audio.volume - 0.1) < 1e-9);
  p.advance(30000);
  assert.equal(p.audio.paused, true);
  assert.equal(p.audio.volume, 0.4);
  assert.equal(p.run('sleepTimer'), null);
});

test('a timer shorter than a minute fades all along; cancelled, the volume returns over 2 s', async () => {
  const p = player();
  await start(p, songs('a', 'b'));
  p.ctx.sleepStart(0.5);
  p.advance(15000);
  assert.equal(p.audio.volume, 0.25);
  p.ctx.sleepCancel();
  p.advance(1000);
  assert.equal(p.audio.volume, 0.625);
  p.advance(1000);
  assert.equal(p.audio.volume, 1);
  assert.equal(p.audio.paused, false);
});

test('an engine change carries the user’s volume; a receiver is only paused', async () => {
  const p = player();
  const { ctx } = p;
  await start(p, songs('a', 'b'));
  ctx.playerEngine.volume = 0.5;
  ctx.sleepStart(1);
  p.advance(30000);
  const cast = { kind: 'cast', volume: 0, muted: false, playbackRate: 1, paused: false, hasSource: true, attach() {}, clear() {}, pause() { this.paused = true; } };
  ctx.playerEngine.use(cast);
  assert.equal(cast.volume, 0.5);
  p.advance(20000);
  assert.equal(cast.volume, 0.5);
  p.advance(10000);
  assert.equal(cast.paused, true);
});

test('End of song stops before Repeat One, and Play goes on to the next song', async () => {
  const p = player();
  const { ctx } = p;
  await start(p, songs('a', 'b'));
  ctx.playerRepeat = 'one';
  ctx.sleepAtEndOfSong();
  p.audio.currentTime = 200;
  p.audio.paused = true;
  p.audio.fire('ended');
  assert.equal(p.audio.paused, true);
  assert.equal(current(ctx), 'a');
  ctx.playerToggle();
  await tick();
  assert.equal(current(ctx), 'b');
  assert.equal(p.audio.paused, false);
});

test('End of song keeps the native engine from going on by itself', async () => {
  const p = player();
  const { ctx } = p;
  const sent = [];
  const native = ctx.playerNativeEngine(new Proxy({}, { get: (_t, name) => async (...args) => { sent.push([name, ...args]); return { status: 'ok' }; } }), () => 0);
  ctx.playerNative = native;
  ctx.playerEngine.use(native);
  await start(p, songs('a', 'b'));
  await tick();
  assert.deepEqual(sent.find((c) => c[0] === 'native_player_load'), ['native_player_load', '/m/a', '/m/b']);
  sent.length = 0;
  ctx.sleepAtEndOfSong();
  await tick();
  assert.deepEqual(sent, [['native_player_set_next', null]]);
  ctx.sleepCancel();
  await tick();
  assert.deepEqual(sent.at(-1), ['native_player_set_next', '/m/b']);
  ctx.sleepAtEndOfSong();
  native.receive({ type: 'ended' });
  assert.equal(current(ctx), 'a');
  assert.equal(native.paused, true);
  ctx.playerToggle();
  await tick();
  assert.equal(current(ctx), 'b');
});

test('End of chapter stops at the next chapter; another item cancels it', async () => {
  const p = player();
  const { ctx } = p;
  const chapters = [{ start: 0, title: '1' }, { start: 60, title: '2' }, { start: 120, title: '3' }];
  await start(p, [{ path: '/m/e', title: 'e', chapters }, { path: '/m/f', title: 'f' }]);
  const at = (t) => { p.audio.currentTime = t; p.audio.fire('timeupdate'); };
  at(10);
  ctx.sleepAtEndOfChapter();
  at(59);
  assert.equal(p.audio.paused, false);
  at(60.1);
  assert.equal(p.audio.paused, true);
  ctx.playerToggle();
  ctx.sleepAtEndOfChapter();
  ctx.npSeekChapter(2);
  at(121);
  assert.equal(p.audio.paused, false, 'the chapter jumped to');
  ctx.loadPlayerTrack(1);
  await tick();
  p.advance(250);
  assert.equal(p.run('sleepTimer'), null);
});

test('the menu shows what is left, and chapters only where there are some', async () => {
  const p = player();
  await start(p, songs('a', 'b'));
  p.ctx.sleepStart(30);
  p.advance(60000);
  const item = p.ctx.sleepMenuItem();
  assert.equal(item.label, 'Sleep Timer (29:00 left)');
  assert.deepEqual(plain(item.submenu().map((i) => i.label)),
    ['15 minutes', '30 minutes', '45 minutes', '60 minutes', 'Custom…', 'End of Song', 'Off']);
});

// ── What can happen while a file is still being prepared ────────────────────
// prepare_playback for `path` answers only when let.
function hold(p, path, answer = { status: 'ok', path, url: path }) {
  const d = deferred();
  const api = p.ctx.window.pywebview.api;
  const usual = api.prepare_playback;
  api.prepare_playback = (asked) => (asked === path ? d.promise : usual(asked));
  return async () => { d.resolve(answer); await tick(); };
}

function fakeEngine(kind, loads = []) {
  return {
    kind, volume: 1, muted: false, playbackRate: 1, paused: true, hasSource: false, currentTime: 0, sent: [],
    attach() {}, clear() {},
    load(url, _next, meta) { this.hasSource = true; this.paused = false; loads.push([url, meta?.start]); },
    play() { this.paused = false; return Promise.resolve(); },
    pause() { this.paused = true; },
  };
}

test('an episode restored before it opened keeps its saved place', async () => {
  const p = player({ spokenProgress: () => ({ position: 2400 }) });
  const { ctx } = p;
  const episodes = ['1', '2'].map((n) => ({ path: `/m/${n}`, title: n, kind: 'podcast', spokenKey: n }));
  await start(p, episodes);
  await start(p, songs('x', 'y'));
  ctx.playerRestorePrevious();
  await tick();
  assert.deepEqual(plain(ctx.spoken.pendingSeek), { path: '/m/1', position: 2400 });
});

for (const [name, kind] of [['the window’s engine', 'browser'], ['a receiver', 'cast'], ['libmpv', 'native']]) {
  test(`a file that was still being prepared does not start after the timer stopped (${name})`, async () => {
    const p = player();
    const { ctx } = p;
    const engine = kind === 'browser' ? null : fakeEngine(kind);
    if (kind === 'native') ctx.playerNative = engine;
    if (engine) ctx.playerEngine.use(engine);
    await start(p, songs('a', 'b'));
    const release = hold(p, '/m/b');
    ctx.sleepStart(1);
    ctx.loadPlayerTrack(1);
    p.advance(60000);
    await release();
    assert.equal(ctx.playerEngine.paused, true);
    await ctx.playerEngine.play();
    assert.equal(ctx.playerEngine.paused, false, 'Play still works');
  });
}

test('Play pressed while it is still being prepared is honoured', async () => {
  const p = player();
  await start(p, songs('a', 'b'));
  const release = hold(p, '/m/b');
  p.ctx.sleepStart(1);
  p.ctx.loadPlayerTrack(1);
  p.advance(60000);
  p.ctx.playerToggle();
  await release();
  assert.equal(p.audio.paused, false);
});

test('a stream loaded on a stopped token is left paused', async () => {
  const p = player();
  await start(p, songs('a', 'b'));
  p.ctx.sleepStart(1);
  p.advance(60000);
  await p.ctx.playSpokenStream({ path: 'u', stream: 'u', title: 's' });
  assert.equal(p.audio.paused, true);
});

test('similar songs found after the timer stopped are not played', async () => {
  const answer = deferred();
  const p = player({ playerAutoplaySimilar: true, libQueueItems: (x) => x });
  p.ctx.window.pywebview.api.get_similar_songs = () => answer.promise;
  await start(p, songs('a'));
  p.ctx.sleepStart(1);
  p.audio.paused = true;
  p.audio.fire('ended');
  p.advance(60000);
  answer.resolve({ songs: songs('s') });
  await tick();
  assert.equal(current(p.ctx), 'a');
  assert.equal(p.audio.paused, true);
});

test('libmpv’s cubic volume gets the cube root of the fade', async () => {
  const p = player();
  const { ctx } = p;
  const native = ctx.playerNativeEngine({ native_player_command: async () => ({ status: 'ok' }) }, () => 0);
  ctx.playerEngine.volume = 0.8;
  ctx.playerEngine.use(native);
  ctx.playerEngine.setFade(0.25);
  assert.ok(Math.abs((native.volume / 0.8) ** 3 - 0.25) < 1e-9);
  assert.equal(ctx.playerEngine.volume, 0.8);
  ctx.playerEngine.volume = 0.4;
  assert.ok(Math.abs((native.volume / 0.4) ** 3 - 0.25) < 1e-9);
});

test('a song still being prepared is not kept at the last song’s time', async () => {
  const p = player();
  const { ctx } = p;
  await start(p, songs('a', 'b', 'c'));
  p.audio.currentTime = 150;
  hold(p, '/m/b');
  ctx.loadPlayerTrack(1);
  await tick();
  assert.equal(ctx.playerSnapshot().position, 0);
  ctx.resumeSeek = { path: '/m/b', position: 33, token: ctx.playerToken };
  assert.equal(ctx.playerSnapshot().position, 33);
});

test('late metadata of the song replaced does not use up the restored position', async () => {
  const p = player();
  const { ctx } = p;
  await start(p, songs('a', 'b'));
  p.audio.currentTime = 90;
  await start(p, songs('x', 'y'));
  const release = hold(p, '/m/a');
  ctx.playerRestorePrevious();
  p.audio.fire('loadedmetadata');
  assert.equal(ctx.playerSnapshot().position, 90);
  await release();
  p.audio.fire('loadedmetadata');
  assert.equal(p.audio.currentTime, 90);
});

test('the volume stops coming back once a receiver or another device takes over', async () => {
  for (const kind of ['cast', 'remote']) {
    const p = player();
    await start(p, songs('a', 'b'));
    p.ctx.sleepStart(1);
    p.advance(40000);
    p.ctx.sleepCancel();
    const device = fakeEngine(kind);
    p.ctx.playerEngine.use(device);
    let writes = 0;
    Object.defineProperty(device, 'volume', { get: () => 0.3, set: () => { writes++; } });
    for (let i = 0; i < 5; i++) p.advance(400);
    assert.equal(writes, 0, kind);
  }
});

test('any chapter timer keeps the engine from going on by itself', async () => {
  const p = player();
  const chapters = [{ start: 0, title: '1' }, { start: 500, title: 'past the end' }];
  await start(p, [{ path: '/m/e', title: 'e', chapters }, { path: '/m/f', title: 'f' }]);
  assert.equal(p.ctx.playerUpcomingPath(), '/m/f');
  p.ctx.sleepAtEndOfChapter();
  assert.equal(p.ctx.playerUpcomingPath(), null);
});

test('the Clear toast’s Undo does nothing once another queue has started', async () => {
  const p = player();
  const { ctx } = p;
  await start(p, songs('a', 'b', 'c'));
  ctx.sideClear();
  const undo = p.toasts.at(-1).options.action.onClick;
  await start(p, songs('x', 'y'));
  undo();
  await tick();
  assert.deepEqual(paths(ctx), ['x', 'y']);
});

test('a restore that fails on a receiver leaves no start for the next song', async () => {
  const p = player();
  const { ctx } = p;
  const loads = [];
  await start(p, songs('gone', 'b'));
  p.audio.currentTime = 90;
  await start(p, songs('x', 'y'));
  ctx.playerEngine.use(fakeEngine('cast', loads));
  const api = ctx.window.pywebview.api;
  api.prepare_playback = async (path) => (path === '/m/gone' ? { status: 'error' } : { status: 'ok', path });
  ctx.playerRestorePrevious();
  await tick();
  await ctx.playerNext();
  assert.deepEqual(loads, [['/m/b', 0]]);
});

test('moved files are followed in the previous queue too', async () => {
  const p = player({
    localScanData: [], localList: { picked: new Map(), applied: new Set() }, resumeSaved: {}, resumeSeek: null,
    resumeOffered: null, recentPlays: {}, recentRead: () => [], personalHome: null,
  });
  await start(p, songs('a', 'b'));
  await start(p, songs('x', 'y'));
  p.ctx.followMovedFiles({ '/m/a': '/n/a' });
  assert.deepEqual(plain(p.ctx.playerPrevious.queue.map((q) => q.path)), ['/n/a', '/m/b']);
});

test('no End of song on live radio; a damaged stored offset is ignored', async () => {
  const p = player();
  await start(p, [{ path: '/r', title: 'r', live: true }]);
  assert.ok(!p.ctx.sleepMenuItem().submenu().some((i) => i.label === 'End of Song'));
  p.store.set('mornye-lyrics-offsets', JSON.stringify({ 'a\u0000': 'abc', 'b\u0000': ['x', 1] }));
  for (const title of ['a', 'b']) {
    p.ctx.npResetSync(p.ctx.npOffsetKey(title, ''));
    assert.equal(p.ctx.NP_SYNC.offset, 0);
  }
});

// ── A receiver still loading (the real cast engine) ─────────────────────────
function caster() {
  const sent = [], loads = [], errors = [], clock = { now: 0 };
  const { playerCastEngine } = pick(['playerCastEngine', 'castStateFromStatus'], {
    castRefusedRun: 0, playerBecause() {},
    setInterval: () => 1, clearInterval: () => {}, setTimeout, clearTimeout,
  });
  const engine = playerCastEngine({
    cast_load: (path) => { const d = deferred(); loads.push(d); sent.push(`load ${path}`); return d.promise; },
    cast_command: (name) => { sent.push(name); return { status: 'ok' }; },
  }, () => clock.now);
  engine.attach((type, detail) => { if (type === 'error') errors.push(detail); });
  const report = (more) => engine.receive({ connected: true, state: 2, position: 1000, ...more });
  const done = async (i, status = 'ok') => { loads[i].resolve({ status }); await tick(); };
  return { engine, sent, errors, done, report, clock };
}

test('a pause right after a load is sent once the load has finished', async () => {
  const { engine, sent, done } = caster();
  engine.load('a');
  engine.pause();
  await tick();
  assert.equal(engine.paused, true);
  assert.deepEqual(sent, ['load a']);
  await done(0);
  assert.deepEqual(sent, ['load a', 'pause']);
  await engine.play();
  engine.pause();
  assert.deepEqual(sent, ['load a', 'pause', 'play', 'pause'], 'loaded: sent at once');
});

test('Play before the load finishes wins over the pause', async () => {
  const { engine, sent, done } = caster();
  engine.load('a');
  engine.pause();
  await engine.play();
  await done(0);
  assert.equal(engine.paused, false);
  assert.deepEqual(sent, ['load a']);
});

test('a pause is dropped when another load or a clear follows', async () => {
  const { engine, sent, done } = caster();
  engine.load('a');
  engine.pause();
  engine.load('b');
  await done(0);
  await done(1);
  assert.deepEqual(sent, ['load a', 'load b']);
  engine.load('c');
  engine.pause();
  engine.clear();
  await done(2);
  assert.deepEqual(sent.slice(2), ['load c', 'stop']);
});

test('a load that fails while paused is said, not skipped', async () => {
  const { engine, errors, done } = caster();
  engine.load('a');
  engine.pause();
  await done(0, 'error');
  assert.equal(engine.paused, true);
  assert.equal(errors.length, 1);
  assert.ok(!errors[0].castRefused);
});

test('after a load failed while paused, Play loads the song again', async () => {
  const { engine, sent, done } = caster();
  engine.load('a');
  engine.pause();
  await done(0, 'error');
  await engine.play();
  assert.deepEqual(sent, ['load a', 'load a']);
});

test('while a load is pending only a lost connection is heard, unless it never answers', async () => {
  const { engine, sent, done, report, clock } = caster();
  engine.load('a');
  engine.pause();
  report();
  assert.equal(engine.paused, true);
  await done(0);
  assert.deepEqual(sent, ['load a', 'pause']);
  engine.load('b');
  engine.pause();
  clock.now = 90000;
  report();
  assert.equal(engine.paused, false);
});

test('a failure reported while paused is said once, not skipped', async () => {
  const { engine, errors, done, report } = caster();
  engine.load('a');
  await done(0);
  engine.pause();
  report({ state: 1, failed: true });
  report({ state: 1, failed: true });
  assert.equal(errors.length, 1);
  assert.ok(!errors[0].castRefused);
});

test('a gapless advance counts as loaded at once', async () => {
  const p = player();
  const { ctx } = p;
  await start(p, songs('a', 'b'));
  hold(p, '/m/b');
  p.audio.currentTime = 7;
  ctx.loadPlayerTrack(1, { advanced: true });
  assert.equal(ctx.playerSnapshot().position, 7);
});
