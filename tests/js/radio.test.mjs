// The Radio tab (js/radio.js): queue items for stations and episodes, and
// what an episode row says.
import test from 'node:test';
import assert from 'node:assert/strict';
import { pick } from './load.mjs';

const plain = (v) => JSON.parse(JSON.stringify(v));
const f = pick(['spokenProgress', 'episodeProgress', 'spokenDuration', 'spokenLeft', 'spokenDate', 'episodeStarted', 'episodeMeta', 'spokenStationItem', 'spokenEpisodeItem', 'bookQueueItems'], { spoken: { live: {} } });

test('durations read as clock times', () => {
  assert.equal(f.spokenDuration(59), '0:59');
  assert.equal(f.spokenDuration(3723), '1:02:03');
  assert.equal(f.spokenDuration(-4), '0:00');
});

test('a station streams from its address, live', () => {
  const item = plain(f.spokenStationItem({ url: 'https://s/live', name: 'Jazz FM', country: 'Italy', tags: ['jazz', 'smooth', 'x'], favicon: 'https://s/i.png' }));
  assert.equal(item.stream, 'https://s/live');
  assert.equal(item.path, item.stream);
  assert.equal(item.live, true);
  assert.equal(item.artist, 'Italy · jazz, smooth');
});

test('an episode resumes where it was left unless played', () => {
  const ep = { key: 'podcast:s:1', url: 'https://e/1.mp3', title: 'One', duration_s: 600, progress: { position: 120 } };
  assert.equal(plain(f.spokenEpisodeItem(ep, { title: 'Show' })).resume, 120);
  assert.equal(plain(f.spokenEpisodeItem({ ...ep, progress: { position: 120, played: true } }, null)).resume, 0);
  assert.equal(plain(f.spokenEpisodeItem({ ...ep, progress: { position: 2 } }, null)).resume, 0);
});

test('an episode row says how much is left, or Played', () => {
  assert.match(f.episodeMeta({ show: 'S', duration_s: 600, progress: { position: 120 } }), /S · 8 min left$/);
  assert.match(f.episodeMeta({ duration_s: 600, progress: { played: true } }), /Played$/);
});

test('a book queues its parts with the book and part they are', () => {
  const items = plain(f.bookQueueItems({ id: 'b', title: 'Book', author: 'A', parts: [{ path: '/1.mp3', title: '1', duration_s: 5 }, { path: '/2.mp3', title: '2', duration_s: 6 }] }));
  assert.deepEqual(items.map((i) => [i.path, i.part, i.spokenKey, i.bookId]), [['/1.mp3', 0, 'book:b', 'b'], ['/2.mp3', 1, 'book:b', 'b']]);
});
