// The end of the queue: similar songs join it and play on.
import test from 'node:test';
import assert from 'node:assert/strict';
import { pick } from './load.mjs';

const SONGS = [{ path: '/m/b.flac', title: 'B', artist: 'Ada', album: 'One' }];

// `during` runs while the request is in flight, with the script's globals.
function player({ item = {}, during, songs = SONGS, ...globals } = {}) {
  const asked = [], loaded = [];
  const f = pick(['playerEnded', 'playerNext', 'playerPlaySimilar', 'npSpokenMode', 'libQueueItems'], {
    playerQueue: [{ path: '/m/a.flac', title: 'A', ...item }],
    playerOrder: [0], playerPos: 0, playerIndex: 0, playerRepeat: 'off', playerToken: 1,
    playerAutoplaySimilar: true, playerShuffle: false, listenState: null,
    playerEngine: { kind: 'browser', paused: true, currentTime: 0, play() {} },
    playerLog() {}, listenFinish() {}, playerBecause() {}, connectSchedule() {}, npRenderQueue() {},
    loadPlayerTrack: (i) => loaded.push(i),
    $: () => ({ classList: { contains: () => true } }),
    apiSafe: (p) => p,
    ...globals,
  });
  const g = f.playerEnded.constructor('return globalThis')();
  g.window.pywebview = {
    api: {
      get_similar_songs: async (path, exclude) => {
        asked.push([path, [...exclude]]);
        during?.(g);
        return { status: 'ok', songs };
      },
    },
  };
  return { g, asked, loaded, end: () => f.playerEnded() };
}

test('similar songs follow the last song of the queue', async () => {
  const p = player();
  await p.end();
  assert.deepEqual(p.asked, [['/m/a.flac', ['/m/a.flac']]]);
  assert.deepEqual(p.loaded, [1]);
  assert.deepEqual([...p.g.playerOrder], [0, 1]);
  assert.equal(p.g.playerQueue[1].path, '/m/b.flac');
});

test('nothing is asked for spoken word, radio, a remote, repeat or the switch off', async () => {
  for (const options of [
    { item: { kind: 'podcast' } }, { item: { kind: 'book' } },
    { item: { stream: 'http://x', live: true } },
    { playerEngine: { kind: 'remote', paused: true } },
    { playerAutoplaySimilar: false },
    { playerRepeat: 'all' },
  ]) {
    const p = player(options);
    await p.end();
    assert.deepEqual(p.asked, [], JSON.stringify(options));
  }
});

test('an answer that comes after the listener moved on is dropped', async () => {
  for (const during of [
    (g) => { g.playerToken++; },
    (g) => { g.playerQueue = [...g.playerQueue]; },
    (g) => { g.playerOrder.push(0); },
    (g) => { g.playerEngine.paused = false; },
  ]) {
    const p = player({ during });
    await p.end();
    assert.deepEqual(p.loaded, []);
    assert.equal(p.g.playerQueue.length, 1);
  }
});

test('nothing similar stops the music, and Next at the end does nothing', async () => {
  const p = player({ songs: [] });
  await p.end();
  assert.deepEqual(p.loaded, []);
  p.g.playerNext();
  assert.equal(p.asked.length, 1);
  assert.deepEqual(p.loaded, []);
});
