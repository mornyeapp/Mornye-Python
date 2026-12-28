// The library's next page of rows or cards is added before the scroll
// reaches the end of the ones shown (library.js libLoadAhead).
import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { pick } from './load.mjs';

function scrollWith(id, top, { hidden = false } = {}) {
  const added = [];
  const el = { id, offsetParent: hidden ? null : {}, getBoundingClientRect: () => ({ top }) };
  pick(['libLoadAhead'], {
    LIB_AHEAD: 6000,
    innerHeight: 800,
    $: (name) => (name === id ? el : null),
    libAppendRows: () => added.push('rows'),
    libAppendCards: () => added.push('cards'),
  }).libLoadAhead();
  return added;
}

test('the next page is added while its place is still below the screen', () => {
  assert.deepEqual(scrollWith('player-sentinel', 5000), ['rows']);
  assert.deepEqual(scrollWith('player-grid-sentinel', 5000), ['cards']);
});

test('nothing is added far from the end, on a hidden page, or when all is shown', () => {
  assert.deepEqual(scrollWith('player-sentinel', 7000), []);
  assert.deepEqual(scrollWith('player-sentinel', 0, { hidden: true }), []);
  assert.deepEqual(scrollWith('no-sentinel', 0), []);
});

test('the song list is not a flex container, which WebKit lays out whole for every cover', () => {
  const css = readFileSync(new URL('../../mornye/frontend/css/views/player.css', import.meta.url), 'utf8');
  const rules = [...css.matchAll(/^\.player-list \{([^}]*)\}/gm)].map((m) => m[1]);
  assert.ok(rules.length);
  assert.ok(rules.every((rule) => !/display:\s*flex/.test(rule)));
});
