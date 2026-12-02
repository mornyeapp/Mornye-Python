// Moving background: the cover's colours (now-playing.js npCoverPalette) and
// the setting that is off until turned on.
import test from 'node:test';
import assert from 'node:assert/strict';
import { pick } from './load.mjs';

// An 8×8 cover: red top-left, green top-right, blue bottom-right, black bottom-left.
function cover() {
  const d = new Array(8 * 8 * 4).fill(0);
  for (let y = 0; y < 8; y++) for (let x = 0; x < 8; x++) {
    const k = (y * 8 + x) * 4;
    if (y < 4 && x < 4) d[k] = 200;
    else if (y < 4) d[k + 1] = 200;
    else if (x >= 4) d[k + 2] = 200;
    d[k + 3] = 255;
  }
  return d;
}

test('each quarter of the cover gives one colour, a black one lifted', () => {
  const f = pick(['npCoverPalette']);
  assert.deepEqual([...f.npCoverPalette(cover(), 8)],
    ['rgb(200, 0, 0)', 'rgb(0, 200, 0)', 'rgb(0, 0, 200)', 'rgb(48, 48, 48)']);
});

test('the moving background is off until turned on', () => {
  const store = {};
  const localStorage = { getItem: (k) => store[k] ?? null, setItem: (k, v) => { store[k] = String(v); } };
  const cls = new Set();
  const view = { classList: { toggle: (c, on) => (on ? cls.add(c) : cls.delete(c)) } };
  const box = { checked: false };
  const f = pick(['movingBackgroundEnabled', 'setMovingBackground', 'applyMovingBackground'], {
    localStorage, NP_MOVING_BG_KEY: 'mornye-np-moving-bg',
    $: (id) => (id === 'np-view' ? view : id === 'np-moving-bg-enabled' ? box : null),
  });
  assert.equal(f.movingBackgroundEnabled(), false);
  f.setMovingBackground(true);
  assert.equal(f.movingBackgroundEnabled(), true);
  assert.ok(cls.has('np-moving-bg'));
  assert.equal(box.checked, true);
  f.setMovingBackground(false);
  assert.ok(!cls.has('np-moving-bg'));
});
