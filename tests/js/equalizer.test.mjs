// The equalizer curve is what core/native_player.py asks ffmpeg for.
import test from 'node:test';
import assert from 'node:assert/strict';
import vm from 'node:vm';
import { source } from './load.mjs';

const ctx = vm.createContext({ $: () => null, window: {} });
vm.runInContext(source('js/equalizer.js'), ctx);

const near = (got, want, by = 0.05) => assert.ok(Math.abs(got - want) <= by, `${got} is not ${want}`);
const bands = (values) => Array.from({ length: 10 }, (_, i) => values[i] || 0);
const graphic = (values, hz) => ctx.eqResponseDb({ eq_mode: 'graphic', eq_gains: bands(values) }, hz);
const parametric = (filters, hz, eq_preamp = 0) =>
  ctx.eqResponseDb({ eq_mode: 'parametric', eq_filters: filters, eq_preamp }, hz);

test('flat is flat', () => {
  near(graphic({}, 1000), 0, 0);
  near(parametric([], 1000), 0, 0);
});

test('a boosted band comes with the same headroom taken off', () => {
  near(graphic({ 5: 6 }, 1000), 0); // +6 at 1 kHz, -6 before it
  near(graphic({ 5: 6 }, 31), -6);
  near(graphic({ 5: -6 }, 1000), -6); // a cut needs no headroom
  near(graphic({ 5: -6 }, 31), 0);
  // One octave wide: half the gain, in dB, about half an octave away.
  near(graphic({ 5: -6 }, 1000 * Math.SQRT2), -3, 0.15);
});

test('a parametric peak: its gain at its frequency, half at its bandwidth', () => {
  const peak = { type: 'peak', freq: 1000, gain: 6, q: Math.SQRT2 };
  near(parametric([peak], 1000), 6);
  near(parametric([peak], 20), 0);
  near(parametric([peak], 1000, -6), 0);
});

test('shelves reach their gain at their end and half of it at their frequency', () => {
  const low = [{ type: 'lowshelf', freq: 200, gain: 8, q: 0.707 }];
  near(parametric(low, 1), 8);
  near(parametric(low, 200), 4);
  near(parametric(low, 20000), 0);
  const high = [{ type: 'highshelf', freq: 4000, gain: -5, q: 0.707 }];
  near(parametric(high, 23999), -5);
  near(parametric(high, 4000), -2.5);
  near(parametric(high, 20), 0);
});

test('a filter that is off or does nothing is not in the chain', () => {
  near(parametric([{ type: 'peak', freq: 1000, gain: 9, q: 1, enabled: false }], 1000), 0, 0);
});

test('the curve says itself in words', () => {
  assert.equal(ctx.eqCurve({ eq_mode: 'graphic', eq_gains: bands({}) }).text, 'Equalizer response: flat.');
  const cut = ctx.eqCurve({ eq_mode: 'graphic', eq_gains: bands({ 5: -12 }) });
  assert.match(cut.text, /lowest -1\d(\.\d)? dB at (1|0\.9\d*) kHz|lowest -1\d(\.\d)? dB at 9\d\d Hz/);
});

test('one table of limits, the same as Python', () => {
  const python = source('../core/native_player.py');
  const of = (name) => JSON.parse(`[${new RegExp(`^${name} = \\(?([^)\\n]+)\\)?$`, 'm').exec(python)[1]}]`);
  const limits = vm.runInContext('EQ_LIMITS', ctx);
  assert.deepEqual([...limits.freq.slice(0, 2)], of('PEQ_FREQ_HZ'));
  assert.deepEqual([...limits.q.slice(0, 2)], of('PEQ_Q'));
  assert.equal(limits.q[2], of('PEQ_DEFAULT_Q')[0]);
  assert.equal(limits.gain[1], of('PEQ_GAIN_DB')[0]);
  assert.equal(limits.preamp[1], of('PEQ_GAIN_DB')[0]);
  assert.equal(limits.band[1], of('EQ_RANGE_DB')[0]);
});

test('a value out of range or unreadable is what the engine keeps, never NaN', () => {
  const peak = (more) => ({ type: 'peak', freq: 1000, gain: 6, q: 1, ...more });
  near(parametric([peak({ gain: 99 })], 1000), 24);
  near(parametric([peak({ q: 0 })], 1000), 6);
  near(parametric([peak({ freq: '' })], 1000), 6);
  near(parametric([peak({ gain: 'x' })], 1000), 0);
  near(parametric([], 1000, 99), 24);
  for (const bad of [peak({ q: 0 }), peak({ q: -1 }), peak({ freq: 0 })]) {
    assert.ok(!ctx.eqCurve({ eq_mode: 'parametric', eq_filters: [bad] }).path.includes('NaN'));
  }
});
