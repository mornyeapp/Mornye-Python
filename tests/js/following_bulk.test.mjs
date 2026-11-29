// Issue #303: Following's Download all.
import test from 'node:test';
import assert from 'node:assert/strict';
import { pick } from './load.mjs';

test('the Following button says what it will download', () => {
  const { subscriptionDownloadLabel } = pick(['subscriptionDownloadLabel']);
  assert.equal(subscriptionDownloadLabel(0, 5), 'Download all');
  assert.equal(subscriptionDownloadLabel(2, 5), 'Download 2 selected');
  assert.equal(subscriptionDownloadLabel(5, 5), 'Download all');
});
