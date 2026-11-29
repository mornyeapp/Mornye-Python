// Backend calls that reject.
import test from 'node:test';
import assert from 'node:assert/strict';
import { pick } from './load.mjs';

test('a rejected backend call reads as an error answer', async () => {
  const { apiSafe } = pick(['apiSafe', 'apiErrorText'], { console: { error() {} } });
  const res = await apiSafe(Promise.reject(new Error('boom')));
  assert.equal(res.status, 'error');
  assert.equal(res.error, 'boom');
  assert.deepEqual(await apiSafe(Promise.resolve({ status: 'ok' })), { status: 'ok' });
});
