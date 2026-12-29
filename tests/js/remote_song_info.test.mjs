// A song another computer plays and this library lacks: its details are
// asked of that computer (connect.js connectShowRemoteInfo).
import test from 'node:test';
import assert from 'node:assert/strict';
import { pick } from './load.mjs';

function page({ answer, during = () => {} }) {
  const filled = [];
  const item = { title: 'Zed', artist: 'Zoe', ref: { songId: 'so-1' } };
  const state = { NP: { song: { item } }, playerEngine: { kind: 'remote' } };
  const asked = [];
  const f = pick(['connectShowRemoteInfo'], {
    ...state,
    connect: { remoteId: 'mornye:b' },
    connectApi: () => ({
      connect_song_info: async (...args) => { asked.push(args); during(state); return answer; },
    }),
    playerSourceQuality: '',
    playerShowQuality: () => {},
    fillNowPlaying: (it, res) => filled.push([it.title, res.album]),
    playerMediaMetadata: () => {},
  });
  return { run: () => f.connectShowRemoteInfo(item, 'Zoe'), filled, asked };
}

test('the other computer\'s answer fills the player', async () => {
  const p = page({ answer: { status: 'ok', album: 'Z', quality: 'FLAC' } });
  await p.run();
  assert.equal(p.asked[0][0], 'mornye:b');
  assert.deepEqual(p.filled, [['Zed', 'Z']]);
});

test('an answer for a song no longer shown, or none, changes nothing', async () => {
  const ok = { status: 'ok', album: 'Z' };
  for (const p of [
    page({ answer: { status: 'error' } }),
    page({ answer: ok, during: (s) => { s.NP.song = { item: {} }; } }),
    page({ answer: ok, during: (s) => { s.playerEngine.kind = 'native'; } }),
  ]) {
    await p.run();
    assert.deepEqual(p.filled, []);
  }
});

test('a file out of reach here is no error while another computer plays it', async () => {
  const shown = [];
  const errors = [];
  const load = async (kind) => {
    const item = { title: 'Zed', artist: 'Zoe', path: '/Volumes/gone/z.flac' };
    const el = { classList: { add() {}, remove() {} }, textContent: '' };
    await pick(['loadPlayerTrack'], {
      playerQueue: [item], playerOrder: [0], playerIndex: 0, playerPos: 0, playerToken: 0, playerWhy: 'x', castStartAt: 0,
      playerEngine: { kind, load() {}, pause() {} },
      connect: { applying: true },
      connectShowRemoteTrack: (it) => shown.push(it.title),
      apiSafe: async () => ({ status: 'error', error: 'gone' }),
      toastMgr: { error: (text) => errors.push(text) },
      window: {}, document: { body: el }, $: () => el,
      displayArtists: (a) => a, playerNativePreferred: () => false,
      ...Object.fromEntries(['listenFinish', 'playerLog', 'playerBecause', 'setPlayerArtwork', 'marqueeFit',
        'markPlayingRow', 'playerAbReset'].map((name) => [name, () => {}])),
    }).loadPlayerTrack(0);
  };
  await load('remote');
  assert.deepEqual([shown, errors], [['Zed'], []]);
  await load('browser');
  assert.deepEqual([shown, errors], [['Zed'], ['gone']]);
});
