// Lyrics blur changes at once: animating it dropped frames on weak GPUs.
import test from 'node:test';
import assert from 'node:assert/strict';
import { source } from './load.mjs';

test('no lyrics row animates its blur', () => {
  const css = source('css/views/player.css') + source('css/components/player.css');
  const rules = [...css.matchAll(/([^{}]*\.np-line[^{}]*)\{([^}]*)\}/g)].map((m) => m[2]);
  assert.ok(rules.some((body) => /transition:/.test(body)));
  for (const body of rules) assert.doesNotMatch(body, /transition:[^;]*(filter|all)/);
});
