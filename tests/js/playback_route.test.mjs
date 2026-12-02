// "Playing on" in the player (connect.js playbackRouteText, browserOutputOf).
import test from 'node:test';
import assert from 'node:assert/strict';
import { pick } from './load.mjs';

const f = pick(['playbackRouteText', 'browserOutputOf']);
const plain = (v) => JSON.parse(JSON.stringify(v));

test('a cast receiver is named first', () => {
  assert.equal(f.playbackRouteText('Playing on Living Room TV', { name: 'AirPods', kind: 'bluetooth' }), 'Playing on Living Room TV');
});

test('this computer\'s output is named unless it is its own speakers', () => {
  assert.equal(f.playbackRouteText('', { name: 'AirPods Pro', kind: 'bluetooth' }), 'Playing on AirPods Pro');
  assert.equal(f.playbackRouteText('', { name: 'Kitchen', kind: 'airplay' }), 'Playing on Kitchen');
  assert.equal(f.playbackRouteText('', { name: 'MacBook Air Speakers', kind: 'builtin' }), '');
  assert.equal(f.playbackRouteText('', null), '');
});

test('a browser output label becomes a named output', () => {
  assert.deepEqual(plain(f.browserOutputOf('Default - AirPods Pro (Bluetooth)')), { name: 'AirPods Pro', kind: 'bluetooth' });
  assert.equal(plain(f.browserOutputOf('Default - MacBook Air Speakers (Built-in)')).kind, 'builtin');
  assert.equal(f.browserOutputOf(''), null);
});
