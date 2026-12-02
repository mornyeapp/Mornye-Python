// Share on album and playlist pages (menus.js).
import test from 'node:test';
import assert from 'node:assert/strict';
import { pick } from './load.mjs';

const f = pick(['playlistShareText', 'playlistShareItems'], {
  copyText: async () => true, toastMgr: { success() {}, error() {} }, exportPlayerPlaylist() {},
});
const labels = (items) => JSON.parse(JSON.stringify(items)).map((i) => (i === '-' ? '-' : i.label));

test('a playlist as text: its name, then one line per song', () => {
  const text = f.playlistShareText({ name: 'Road', tracks: [{ title: 'A', artist: 'X' }, { title: 'B' }] });
  assert.equal(text, 'Road\nA — X\nB');
});

test('a followed playlist can also share its original link', () => {
  const own = { id: '1', name: 'Mine', tracks: [{ title: 'A' }] };
  assert.deepEqual(labels(f.playlistShareItems(own)), ['Copy Name', 'Copy Song List', '-', 'Export M3U8…']);
  const followed = { ...own, source_url: 'https://open.spotify.com/playlist/x' };
  assert.ok(labels(f.playlistShareItems(followed)).includes('Copy Original Link'));
  assert.ok(!labels(f.playlistShareItems({ ...own, source_url: 'javascript:x' })).includes('Copy Original Link'));
});
