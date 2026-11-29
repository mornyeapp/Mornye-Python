// Fix Local Files: "Needs fixing".
import test from 'node:test';
import assert from 'node:assert/strict';
import { pick } from './load.mjs';

test('"Needs fixing" filters across the match states', () => {
  const { localPassesFilter } = pick(['localPassesFilter', 'localRowState']);
  const sick = { issues: ['lyrics_missing'], candidates: [{ is_safe: true }] };
  const well = { issues: [], candidates: [{ is_safe: true }] };
  assert.ok(localPassesFilter(sick, 'issues'));
  assert.ok(!localPassesFilter(well, 'issues'));
  assert.ok(localPassesFilter(sick, 'matched'));
  assert.ok(localPassesFilter(well, ''));
});
