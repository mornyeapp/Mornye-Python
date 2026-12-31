// After the organizer moves files (local-tools.js applyReorganize), the
// playlists, favorites and library already loaded are read again.
import test from 'node:test';
import assert from 'node:assert/strict';
import { pick } from './load.mjs';

async function apply(result) {
  const calls = [];
  const note = (name) => (...args) => calls.push([name, ...args]);
  const { applyReorganize } = pick(['applyReorganize'], {
    reorgPlan: [], reorgRoot: '/m', localScanData: [], lib: { playlist: 'p1' },
    $: () => ({}),
    apiSafe: async () => ({ status: 'ok', ...result }),
    toastMgr: { success: () => {}, error: () => {}, warning: note('warning') },
    closeReorganize: () => {}, renderLocalTracks: () => {}, updateLocalSelection: () => {},
    refreshPlayerPlaylists: note('playlists'),
    refreshPlayerFavorites: note('favorites'),
    playerFoldersChanged: note('library'),
    followMovedFiles: () => calls.push(['follow']),
  });
  await applyReorganize();
  return calls;
}

test('moved files reload playlists, favorites and the library', async () => {
  const calls = await apply({ results: [{ src: '/m/a', dest: '/m/b', success: true }] });
  assert.deepEqual(calls, [['follow'], ['playlists', 'p1'], ['favorites'], ['library']]);
});

test('a warning is shown', async () => {
  const calls = await apply({ results: [], warning: 'not updated' });
  assert.deepEqual(calls, [['follow'], ['warning', 'not updated']]);
});

test('a sidecar left behind is shown', async () => {
  const calls = await apply({ results: [{ src: '/m/a.flac', success: true, warning: 'Left behind: a.lrc' }] });
  assert.deepEqual(calls[1], ['warning', 'a.flac: Left behind: a.lrc']);
});

function page(kind, { index = 0 } = {}) {
  const calls = [];
  const note = (name, value) => (...args) => { calls.push([name, ...args]); return value; };
  const shared = { path: '/m/a' };
  const stored = new Map([['recent', JSON.stringify([{ path: '/m/a' }, { path: '/m/x' }])]]);
  const globals = {
    localScanData: [{ file_path: '/m/a' }, { file_path: '/m/x' }],
    localList: { picked: new Map([['/m/a', false]]), applied: new Set(['/m/a']) },
    // a moved to b, and b to c: each entry is followed once.
    playerQueue: [shared, { path: '/m/b' }, { path: 'remote:1' }], playerIndex: index,
    lib: { items: [shared] },
    listenState: { item: { path: '/m/a' } }, resumeSaved: { path: '/m/a' },
    resumeSeek: null, resumeOffered: null, recentPlays: { path: '/m/a' },
    recentRead: () => JSON.parse(stored.get('recent')), RECENT_KEY: 'recent',
    localStorage: { setItem: (k, v) => stored.set(k, v) },
    playerNative: { moved: note('native') },
    playerRefreshNext: note('next'), connectSchedule: note('connect'),
    personalHome: {}, renderPersonalHome: note('home'),
    playerToken: 1,
    playerEngine: {
      kind, hasSource: true, currentTime: 42, paused: false, rate: 1.5,
      get playbackRate() { return this.rate; },
      set playbackRate(r) { this.rate = r; },
      load(...a) { calls.push(['load', ...a]); this.rate = 1; }, // as <audio> does
      play: note('play'),
    },
    window: { __mornyeWeb: true, pywebview: { api: { prepare_playback: () => ({ status: 'ok', path: '/m/b' }) } } },
    apiSafe: async (x) => x,
  };
  const { followMovedFiles } = pick(['followMovedFiles', 'playerReopenMoved'], globals);
  return { followMovedFiles, globals, calls, stored };
}

const MOVES = { '/m/a': '/m/b', '/m/b': '/m/c' };
const settle = () => new Promise((done) => setTimeout(done, 0));

test('what the page holds follows the moved files', async () => {
  const { followMovedFiles, globals: g, stored } = page('native');
  followMovedFiles(MOVES);
  assert.deepEqual(g.playerQueue.map(q => q.path), ['/m/b', '/m/c', 'remote:1']);
  assert.equal(g.lib.items[0].path, '/m/b');
  assert.deepEqual(g.localScanData.map(e => e.file_path), ['/m/b', '/m/x']);
  assert.deepEqual([...g.localList.picked], [['/m/b', false]]);
  assert.deepEqual([...g.localList.applied], ['/m/b']);
  for (const x of [g.listenState.item, g.resumeSaved, g.recentPlays]) assert.equal(x.path, '/m/b');
  assert.deepEqual(JSON.parse(stored.get('recent')).map(r => r.path), ['/m/b', '/m/x']);
});

test('the native engine plays on, and learns the new paths', async () => {
  const { followMovedFiles, calls } = page('native');
  followMovedFiles(MOVES);
  await settle();
  assert.deepEqual(calls.map(c => c[0]), ['native', 'next', 'connect', 'home']);
});

test('the window engine opens the moved song again where it was', async () => {
  const { followMovedFiles, calls, globals } = page('browser');
  followMovedFiles(MOVES);
  await settle();
  assert.deepEqual(calls.filter(c => c[0] === 'load' || c[0] === 'play'),
    [['load', '/api/media?path=%2Fm%2Fb'], ['play']]);
  assert.equal(globals.playerEngine.currentTime, 42);
  assert.equal(globals.playerEngine.playbackRate, 1.5);
});

test('the library is replaced, not edited, so what is cached of it is rebuilt', () => {
  const { followMovedFiles, globals: g } = page('native');
  const before = g.lib.items;
  followMovedFiles(MOVES);
  assert.notEqual(g.lib.items, before);
  const same = g.lib.items;
  followMovedFiles({ '/m/nowhere': '/m/elsewhere' });
  assert.equal(g.lib.items, same);
});

// The real cast engine against a receiver that records what it is told.
async function castPage(paused) {
  const sent = [];
  const api = {
    prepare_playback: () => ({ status: 'ok', path: '/m/b' }),
    cast_load: async (path, _meta, start) => { sent.push(['load', path, Math.round(start)]); return { status: 'ok' }; },
    cast_command: async (name) => { sent.push([name]); return { status: 'ok' }; },
  };
  // Every status is taken as being of the song loaded last that had a token.
  const globals = { castStateFromStatus: (snap) => snap, setInterval: () => 0, clearInterval: () => {}, setTimeout, clearTimeout };
  const { playerCastEngine } = pick(['playerCastEngine'], globals);
  const engine = playerCastEngine(api, () => 0);
  const events = [];
  engine.attach((e) => events.push(e));
  engine.load('/m/a', null, { start: 30 });
  if (paused) engine.pause();
  await settle();
  sent.length = 0;
  const { playerReopenMoved } = pick(['playerReopenMoved'], {
    playerEngine: { kind: 'cast', hasSource: true, active: engine }, playerToken: 1,
    window: { pywebview: { api } }, apiSafe: async (x) => x,
  });
  await playerReopenMoved({ path: '/m/b' });
  await settle();
  return { engine, sent, events, globals };
}

test('a paused cast stays silent until play, then loads the new path', async () => {
  const { engine, sent } = await castPage(true);
  assert.equal(engine.paused, true);
  engine.currentTime = 50;
  assert.deepEqual(sent, []);
  await engine.play();
  await settle();
  assert.deepEqual(sent, [['load', '/m/b', 50]]);
});

test('a playing cast is sent the new path at once, where it was', async () => {
  const { engine, sent } = await castPage(false);
  assert.equal(engine.paused, false);
  assert.deepEqual(sent, [['load', '/m/b', 30]]);
});

test('a paused cast keeps a seek and hears nothing of the old file', async () => {
  const { engine, sent, events } = await castPage(true);
  engine.currentTime = 50;
  events.length = 0;
  engine.receive({ ours: true, failed: true, time: 5 });
  engine.receive({ ours: true, finished: true, time: 5 });
  engine.receive({ ours: true, playing: true, time: 5 });
  assert.deepEqual(events, []);
  await engine.play();
  await settle();
  assert.deepEqual(sent, [['load', '/m/b', 50]]);
});
