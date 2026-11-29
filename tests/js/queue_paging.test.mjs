// Issue #302: a long queue is drawn a page at a time.
import test from 'node:test';
import assert from 'node:assert/strict';
import { pick } from './load.mjs';

test('a long queue draws a page, downloads in progress first', () => {
  const { queueVisibleSlice } = pick(['queueVisibleSlice']);
  const items = Array.from({ length: 500 }, (_, i) => [{ status: i === 450 ? 'active' : 'waiting' }, i]);
  const { shown, total } = queueVisibleSlice(items, 200);
  assert.equal(total, 500);
  assert.equal(shown.length, 200);
  assert.equal(shown[0][1], 450);
});
