// The rows of a file import that need a look (js/import-review.js).
import test from 'node:test';
import assert from 'node:assert/strict';
import vm from 'node:vm';
import { source } from './load.mjs';

const ctx = vm.createContext({ window: {} });
vm.runInContext(source('js/import-review.js'), ctx);
const run = (code) => JSON.parse(vm.runInContext(`JSON.stringify(${code})`, ctx));
const candidate = (url, title = 'Song') => ({ url, title, artist: 'A', album: 'B', duration_ms: 1000 });
const payload = {
  file: 'a.csv', list_id: 3, rows: 48, uncertain: [
    { row: 1, line: 3, input: 'Gone', reason: 'not_found', url: '', candidates: [] },
    { row: 2, line: 4, input: 'Song', reason: 'version_mismatch', url: 'u2', candidates: [candidate('u1'), candidate('u2', 'Song - Live')] },
    { row: 5, line: 7, input: 'Other', reason: 'low_score', url: '', candidates: [candidate('u3')] },
    { row: 8, line: 10, input: 'Net', reason: 'search_error', url: '', candidates: [] },
  ],
};
ctx.payload = payload;
const state = 'reviewState(payload)';

test('rows to choose come first and the counts add up', () => {
  const s = run(`(({ picks, ...rest }) => ({ ...rest, picks: [...picks] }))(${state})`);
  assert.deepEqual(s.entries.map((e) => e.row), [2, 5, 1, 8]);
  assert.deepEqual([s.choose, s.missing, s.failed, s.sure], [2, 1, 1, 44]);
  // The default is what would be downloaded; nothing means Skip.
  assert.deepEqual(s.picks, [[2, 1], [5, -1]]);
  assert.equal(run(`reviewTitle(${state})`), '44 of 48 songs matched');
  assert.equal(run(`reviewSummary(${state})`), '2 need your choice · 1 not found · 1 could not be searched');
});

test('choices go by row, and the sure ones alone skip the rest', () => {
  assert.deepEqual(run(`reviewChoices(${state})`), { 2: 'u2', 5: null });
  assert.deepEqual(run(`reviewChoices(${state}, true)`), { 2: null, 5: null });
});

test('the reason is said in plain words', () => {
  const why = (entry) => {
    ctx.entry = entry;
    return run('reviewWhy(entry)');
  };
  assert.equal(why(payload.uncertain[1]), 'The best match is a live version');
  assert.equal(why({ ...payload.uncertain[1], input: 'Song (Remix)', url: 'u1' }), 'The best match is not the remix version');
  assert.equal(why(payload.uncertain[0]), 'Not found');
  assert.equal(why(payload.uncertain[3]), 'The search failed');
});
