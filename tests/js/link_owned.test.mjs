// A fetched list against the library (js/link-owned.js).
import test from 'node:test';
import assert from 'node:assert/strict';
import { pick } from './load.mjs';

const { ownedPlan } = pick(['ownedPlan']);
const answer = (owned, total = 12, scanned = true) => ({
  status: 'ok', scanned, total, owned,
  missing: [...Array(total).keys()].filter((i) => !owned.includes(i)),
});

test('nothing changes without a scanned library or a song of the list', () => {
  assert.equal(ownedPlan(answer([1], 12, false)), null);
  assert.equal(ownedPlan(answer([])), null);
  assert.equal(ownedPlan({ status: 'error' }), null);
});

test('the missing songs are offered first, all of them second', () => {
  const plan = ownedPlan(answer([0, 1, 2, 3, 4, 5, 6, 7, 8]));
  assert.equal(plan.note, 'You already have 9 of 12');
  assert.equal(plan.missingLabel, 'Download 3 missing');
  assert.equal(plan.allLabel, 'Download all 12');
  assert.deepEqual([...plan.missing], [9, 10, 11]);
});

test('songs downloaded since the last scan count as yours', () => {
  const plan = ownedPlan(answer([0], 3), [1, 2, 7]);
  assert.equal(plan.note, 'You already have all 3');
  assert.equal(plan.missingLabel, '');
  assert.equal(ownedPlan(answer([], 3), [2]).missingLabel, 'Download 2 missing');
});
