// The artists of a tag's text (library.js artistNames), against the cases
// core/subsonic.py artist_names is tested with, and what libItem keeps.
import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import { appSource, pick } from './load.mjs';

const f = pick(['artistNames', 'displayArtists', 'libItem']);
const plain = (v) => JSON.parse(JSON.stringify(v));
const cases = JSON.parse(fs.readFileSync(new URL('../fixtures/artist_names.json', import.meta.url), 'utf8'));

test('the same names as the Python side', () => {
  for (const [value, names] of cases) assert.deepEqual(plain(f.artistNames(value)), names, value);
});

test('the file\'s own list wins over its text, which stays as it was', () => {
  const item = f.libItem({ artist: 'A feat. B;C', album_artist: 'Tyler, The Creator', artists: ['X, Y', 'Z'], album_artists: [] });
  assert.deepEqual(plain(item.artist_names), ['X, Y', 'Z']);
  assert.deepEqual(plain(item.album_artist_names), ['Tyler, The Creator']);
  assert.equal(item.artist, 'A feat. B, C');
});

// Safari before 16.4 does not load a script holding one.
test('no regular expression in the app looks behind', () => {
  assert.doesNotMatch(appSource(), /\(\?<[=!]/);
});
