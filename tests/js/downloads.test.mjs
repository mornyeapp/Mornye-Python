// The Downloads page's pure parts (js/queue.js): what the title says, which
// section a live row is in, a failure listed once, and the search field.
import test from 'node:test';
import assert from 'node:assert/strict';
import { pick } from './load.mjs';

const app = pick(['dlHeader', 'dlSplit', 'dlMatches', 'dlSameTrack', 'dlFailures']);
const plain = (value) => JSON.parse(JSON.stringify(value));

test('the title states the situation and the line under it only real values', () => {
  assert.deepEqual(plain(app.dlHeader({})), { title: 'Downloads', sub: '' });
  assert.deepEqual(plain(app.dlHeader({ ready: 3, downloaded: '12.00 MB' })), { title: '3 ready to start', sub: '' });
  assert.equal(app.dlHeader({ songs: 1, ready: 3 }).title, '1 song downloading');
  assert.equal(app.dlHeader({ songs: 2, speed: '0.0 MB/s', eta: '', downloaded: '0.00 MB' }).sub, '');
  assert.equal(
    app.dlHeader({ songs: 2, speed: '6.4 MB/s', eta: '~2m05s', downloaded: '148.20 MB', elapsed: 192.7 }).sub,
    '6.4 MB/s · ~2m05s left · 148.20 MB downloaded · 3m 12s elapsed',
  );
});

test('live rows split into their sections', () => {
  const rows = ['waiting', 'active', 'done', 'skipped', 'skipped', 'error'].map((status) => ({ status }));
  const split = app.dlSplit(rows);
  assert.deepEqual(plain(split.now.map(([, i]) => i)), [0, 1]);
  assert.deepEqual(plain(split.failed.map(([, i]) => i)), [5]);
  assert.equal(split.skipped, 2);
  assert.equal(split.done, 1);
});

test('a failure is listed once, and a live one the backend does not know stays', () => {
  const backend = [
    { key: 'id:a|https://x/playlist/1', title: 'A', artists: 'One', error: 'Region locked', attempts: 2 },
    { key: 'name:b|two', title: 'B', artists: 'Two', error: '', attempts: 1 },
  ];
  const live = [
    { id: 'l1', spotify_id: 'a', title: 'A', artist: 'One' },
    { id: 'l2', spotify_id: 'other', title: ' b', artist: 'TWO' },
    { id: 'l3', spotify_id: 'c', title: 'C', artist: 'Three' },
    { id: 'l4', spotify_id: 'd', title: 'D', artist: 'Four', job: 'j1' },
  ];
  const staged = [{ id: 's1', title: 'Album', subtitle: 'Five', error: 'No source' }];
  const out = app.dlFailures(backend, live, staged);
  assert.deepEqual(plain(out.map((f) => f.id)),
    ['track:id:a|https://x/playlist/1', 'track:name:b|two', 'live:l3', 'live:l4', 'staged:s1']);
  assert.deepEqual(plain(out.map((f) => f.canRetry)), [true, true, true, false, true]);
  assert.equal(out[1].error, 'No error message');
  assert.equal(out[4].error, 'No source');
});

test('the search field matches any part, whatever the case', () => {
  assert.equal(app.dlMatches('', 'x'), true);
  assert.equal(app.dlMatches(' VELEZ ', 'Glass River', 'Nadia Velez'), true);
  assert.equal(app.dlMatches('velez', 'Glass River', undefined), false);
});
