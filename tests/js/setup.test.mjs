import { test } from 'node:test';
import assert from 'node:assert/strict';
import { pick } from './load.mjs';

const { setupSteps } = pick(['setupSteps']);
const steps = (state) => [...setupSteps(state)];
const all = { needed: true, can_choose_folder: true, can_add_source: true };

test('a first run asks for the folder and the source, then is done', () => {
  assert.deepEqual(steps(all), ['folder', 'source', 'done']);
});

test('what may not be done is left out; with nothing to ask there is no setup', () => {
  assert.deepEqual(steps({ ...all, can_choose_folder: false }), ['source', 'done']);
  assert.deepEqual(steps({ ...all, can_add_source: false }), ['folder', 'done']);
  assert.deepEqual(steps({ ...all, can_choose_folder: false, can_add_source: false }), []);
});

test('not shown when not needed', () => {
  assert.deepEqual(steps({ ...all, needed: false }), []);
  assert.deepEqual(steps(undefined), []);
});
