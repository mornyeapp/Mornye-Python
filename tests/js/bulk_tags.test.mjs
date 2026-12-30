// The dialog that edits the tags of several songs (js/bulk-tags.js).
import test from 'node:test';
import assert from 'node:assert/strict';
import { pick } from './load.mjs';

const escHtml = (s) => String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/"/g, '&quot;');
const { bulkTagShared, bulkTagEdits, bulkTagSongsHtml, bulkTagSummary } = pick(
  ['bulkTagShared', 'bulkTagEdits', 'bulkTagSongsHtml', 'bulkTagSummary'],
  { escHtml, upkeepNumber: String });
const plain = (v) => JSON.parse(JSON.stringify(v));

test('a shared value is filled in, differing ones are Mixed, unknown ones are left', () => {
  const rows = [{ album: 'A', genre: 'Rock' }, { album: 'A', genre: 'Pop' }];
  assert.deepEqual(plain(bulkTagShared(rows, 'album')), { value: 'A', placeholder: 'Leave unchanged' });
  assert.deepEqual(plain(bulkTagShared(rows, 'genre')), { value: '', placeholder: 'Mixed' });
  assert.equal(bulkTagShared(rows, '').placeholder, 'Leave unchanged');
  assert.equal(bulkTagShared([rows[0], undefined], 'album').value, '');
});

test('only changed fields are sent, and only Clear removes one', () => {
  const edits = bulkTagEdits([
    { key: 'ARTIST', value: 'New', was: '' },
    { key: 'ALBUM', value: 'A', was: 'A' },
    { key: 'GENRE', value: '  ', was: 'Rock' },
    { key: 'DATE', value: '1999', was: '1999', clear: true },
  ]);
  assert.deepEqual(plain(edits), { ARTIST: 'New', DATE: null });
});

test('song titles and file names are escaped', () => {
  const html = bulkTagSongsHtml([{ title: '<img onerror=x>', path: 'C:\\m\\"a".mp3' }]);
  assert.doesNotMatch(html, /<img/);
  assert.match(html, /&quot;a&quot;\.mp3/);
});

test('the summary names the failed songs and the one left alone', () => {
  const text = bulkTagSummary({ written: 2, failed: 1, failed_names: ['a.mp3'], playing_skipped: true });
  assert.equal(text, 'Tag edit done: 2 changed, 1 failed (a.mp3). The song playing now was left alone.');
});
