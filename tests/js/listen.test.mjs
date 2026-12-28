import { test } from 'node:test';
import assert from 'node:assert/strict';
import { pick } from './load.mjs';

const { resumeRecord, resumeDue, resumeOffer } = pick(['resumeRecord', 'resumeDue', 'resumeOffer']);
const song = { path: '/m/a.flac', title: 'A', artist: 'B', album: 'C' };

test('a library song is saved with its position', () => {
  for (const engine of ['browser', 'native']) {
    assert.deepEqual({ ...resumeRecord(song, engine, 72, 243) },
      { path: '/m/a.flac', title: 'A', artist: 'B', album: 'C', position_s: 72, duration_s: 243 });
  }
});

test('casting, another device, radio, podcasts, audiobooks and remote files are never saved', () => {
  for (const engine of ['cast', 'remote']) assert.equal(resumeRecord(song, engine, 1, 2), null);
  for (const item of [null, {}, { path: 'phone://x/1' }, { ...song, stream: 'https://r' },
    { ...song, live: true }, { ...song, kind: 'podcast' }, { ...song, kind: 'book' }]) {
    assert.equal(resumeRecord(item, 'browser', 1, 2), null, JSON.stringify(item));
  }
});

test('the same song is saved at most every 15 s, a new one at once', () => {
  const saved = { path: '/m/a.flac', at: 1000 };
  assert.equal(resumeDue(saved, '/m/a.flac', 15999), false);
  assert.equal(resumeDue(saved, '/m/a.flac', 16000), true);
  assert.equal(resumeDue(saved, '/m/b.flac', 1001), true);
});

test('a finished song is not offered; no state, no hero', () => {
  const at = (position_s) => ({ path: '/m/a.flac', position_s, duration_s: 100 });
  assert.ok(resumeOffer(at(95)));
  assert.equal(resumeOffer(at(96)), null);
  assert.equal(resumeOffer(at(100)), null);
  assert.ok(resumeOffer({ path: '/m/a.flac', position_s: 5, duration_s: 0 }));
  assert.equal(resumeOffer(null), null);
});

test('nothing is offered while the Player holds a song or another device plays', () => {
  const idle = (playerIndex, kind) => pick(['listenIdle'], { playerIndex, playerEngine: { kind } }).listenIdle();
  assert.equal(idle(-1, 'browser'), true);
  assert.equal(idle(0, 'browser'), false);
  assert.equal(idle(-1, 'remote'), false);
});
