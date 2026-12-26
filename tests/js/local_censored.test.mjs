// Fix Local Files: "Restore censored words".
import test from 'node:test';
import assert from 'node:assert/strict';
import { pick, source } from './load.mjs';

test('it works on the ticked files that have them, else all listed', () => {
  const { localCensoredPaths } = pick(['localCensoredPaths']);
  const items = [
    { file_path: 'a', issues: ['lyrics_censored'] },
    { file_path: 'b', issues: ['lyrics_censored'], candidates: [] },
    { file_path: 'c', issues: ['missing_cover'] },
  ];
  const view = [0, 1, 2];
  assert.deepEqual([...localCensoredPaths(items, view, new Map())], ['a', 'b']);
  assert.deepEqual([...localCensoredPaths(items, view, new Map([['b', true], ['c', true]]))], ['b']);
  assert.deepEqual([...localCensoredPaths(items, [1], new Map([['a', true]]))], ['b']);
});

test('the flag has its label and the button its action', () => {
  assert.match(source('js/local-tools.js'), /lyrics_censored: 'Censored words in lyrics'/);
  assert.match(source('index.html'), /data-onclick="restoreCensoredLyrics\(\)" id="btn-uncensor-local"/);
});
