// Upkeep's Overview (js/upkeep.js): what the title may claim, and which jobs
// are listed, fine or unknown.
import test from 'node:test';
import assert from 'node:assert/strict';
import vm from 'node:vm';
import { source } from './load.mjs';

const ctx = vm.createContext({ window: {} });
vm.runInContext(source('js/upkeep.js'), ctx);
const call = (fn, arg) => JSON.parse(vm.runInContext(`JSON.stringify(${fn}(${JSON.stringify(arg)}))`, ctx));
const jobs = (counts) => Object.entries(counts).map(([id, count]) => ({ id, count }));

test('only checked songs are said to be in good shape', () => {
  assert.equal(call('upkeepHeadline', { total: 2000, checked: 2000, good: 1840 }).title,
    '1,840 of 2,000 songs are in good shape');
  const part = call('upkeepHeadline', { total: 2000, checked: 1200, good: 1100 });
  assert.equal(part.title, '1,100 of 1,200 checked songs are in good shape');
  assert.equal(part.note, '800 not checked yet');
  assert.equal(part.check, 'Check my library');
  assert.doesNotMatch(call('upkeepHeadline', { total: 5, checked: 0, good: 0 }).title, /good shape/);
  assert.equal(call('upkeepHeadline', { total: 0 }).check, '');
});

test('an unchecked cover or lyrics count of zero is not "all good"', () => {
  const counts = jobs({ missing_artist_album: 0, low_quality: 3, missing_cover: 0, missing_lyrics: 0, duplicates: null });
  const none = call('upkeepJobList', { total: 10, checked: 0, jobs: counts });
  assert.deepEqual(none.rows, [{ id: 'low_quality', count: 3 }, { id: 'duplicates', count: null }]);
  assert.deepEqual(none.good, ['artists and albums']);
  assert.deepEqual(none.unknown, ['covers', 'lyrics']);
  assert.deepEqual(call('upkeepJobList', { total: 10, checked: 4, jobs: counts }).soFar, ['covers', 'lyrics']);
  assert.deepEqual(call('upkeepJobList', { total: 10, checked: 10, jobs: counts }).good,
    ['artists and albums', 'covers', 'lyrics']);
});
