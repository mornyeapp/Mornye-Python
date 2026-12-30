// "Copy to a player…" (js/device-copy.js).
import test from 'node:test';
import assert from 'node:assert/strict';
import { pick, source } from './load.mjs';

const names = ['deviceCopyItems', 'deviceCopySkipped', 'deviceCopySummary'];
const load = (window) => pick(names, { window, openDeviceCopy() {} });
const desktop = { pywebview: { api: { start_device_copy() {} } } };

test('the menu entry is in the desktop window only', () => {
  const songs = [{ path: '/a.flac' }];
  assert.equal(load(desktop).deviceCopyItems(songs)[0].label, 'Copy to a player…');
  assert.equal(load({ ...desktop, __MORNYE_WEB_MODE__: true }).deviceCopyItems(songs).length, 0);
  assert.equal(load({ pywebview: { api: {} } }).deviceCopyItems(songs).length, 0);
});

test('the summary says why songs were left out', () => {
  const text = load(desktop).deviceCopySummary({ copied: 2, different: 1, skipped: { phone: 3 }, cancelled: true });
  assert.equal(text, 'Copy to a player: 2 copied, 1 already there but different (left as they were), left out: 3 on a phone. Cancelled.');
});

test('names reach the page as text, never as HTML', () => {
  const script = source('js/device-copy.js');
  assert.ok(!/innerHTML|insertAdjacentHTML/.test(script));
});
