// The on-demand Qobuz / TIDAL quality check in the track list.
import test from 'node:test';
import assert from 'node:assert/strict';
import { pick, appSource } from './load.mjs';

const NAMES = [
  'escHtml', 'trackQualityKey', 'trackQualityChipsHtml', 'requestTrackQuality', 'apiSafe', 'apiErrorText',
  'stopQualityRun', 'checkSelectedQuality',
];

function setup({ tracks, answer }) {
  const asked = [];
  const errors = [];
  const ctx = {
    QUALITY_MAX_FAILURES: 3,
    trackQualities: new Map(),
    qualityRun: null,
    currentTracks: tracks,
    document: {
      querySelectorAll: () => tracks.map((_, i) => ({ value: String(i) })),
    },
    window: { pywebview: { api: { check_track_quality: async (t) => {
      asked.push(t.id);
      return answer(t, ctx);
    } } } },
    paintTrackQuality() {},
    paintQualityRunButton() {},
    onCheckChange() {},
    setStatus() {},
    logMessage() {},
    toastMgr: { error: (message) => errors.push(message) },
  };
  // pick() runs the functions in a context made of these globals; reading
  // them back through that context is what the functions themselves see.
  const fns = pick(NAMES, ctx);
  return { fns, asked, errors, ctx };
}

const tracks = (n) => Array.from({ length: n }, (_, i) => ({ id: `t${i}`, title: `Song ${i}` }));
const ok = (state) => ({ status: 'ok', results: [{ service: 'qobuz', state, label: 'Qobuz', detail: '' }] });

test('chips escape what a service said', () => {
  const { fns } = setup({ tracks: [], answer: () => ok('hires') });
  const html = fns.trackQualityChipsHtml([
    { state: 'error', label: 'Qobuz <b>', detail: '"quoted" & <img>' },
  ]);
  assert.ok(html.includes('data-state="error"'));
  assert.ok(html.includes('Qobuz &lt;b&gt;'));
  assert.ok(html.includes('title="&quot;quoted&quot; &amp; &lt;img&gt;"'));
  assert.equal(fns.trackQualityChipsHtml(undefined), '');
});

test('hi-res results show a badge and retain the reported format', () => {
  const { fns } = setup({ tracks: [], answer: () => ok('hires') });
  const html = fns.trackQualityChipsHtml([
    { service: 'qobuz', state: 'hires', label: 'Qobuz 24-bit/44.1 kHz', detail: '' },
  ]);
  assert.ok(html.includes('tr-quality-hires'));
  assert.ok(html.includes('alt="Hi-Res Audio"'));
  assert.ok(html.includes('24-bit/44.1 kHz'));
});

test('CD-quality lossless shows the disc; lossy tiers stay plain chips', () => {
  const { fns } = setup({ tracks: [], answer: () => ok('hires') });
  const cd = fns.trackQualityChipsHtml([
    { service: 'qobuz', state: 'standard', label: 'Qobuz 16-bit/44.1 kHz', detail: '' },
  ]);
  assert.ok(cd.includes('tr-quality-lossless'));
  assert.ok(cd.includes('aria-label="Lossless, CD quality"'));
  assert.ok(!cd.includes('hi-res-audio.png'));
  const tidal = fns.trackQualityChipsHtml([
    { service: 'tidal', state: 'standard', label: 'TIDAL Lossless', detail: '' },
  ]);
  assert.ok(tidal.includes('tr-quality-lossless'));
  const lossy = fns.trackQualityChipsHtml([
    { service: 'tidal', state: 'standard', label: 'TIDAL High', detail: '' },
  ]);
  assert.ok(!lossy.includes('tr-quality-lossless'));
  assert.ok(lossy.includes('TIDAL High'));
});

test('a track keeps its key wherever it is in the list', () => {
  const { fns } = setup({ tracks: [], answer: () => ok('hires') });
  assert.equal(fns.trackQualityKey({ isrc: 'ISRC1', id: 'a' }), 'ISRC1');
  assert.equal(fns.trackQualityKey({ id: 'a' }), 'a');
  assert.notEqual(
    fns.trackQualityKey({ title: 'One', artists: 'X', duration_ms: 1 }),
    fns.trackQualityKey({ title: 'Two', artists: 'X', duration_ms: 1 }),
  );
});

test('the selected tracks are asked about one at a time, in order', async () => {
  let open = 0;
  const { fns, asked, errors } = setup({ tracks: tracks(4), answer: async () => {
    assert.equal(++open, 1);
    await null;
    open -= 1;
    return ok('hires');
  } });
  await fns.checkSelectedQuality();
  assert.deepEqual(asked, ['t0', 't1', 't2', 't3']);
  assert.deepEqual(errors, []);
});

test('a run stops when the services keep failing', async () => {
  const { fns, asked, errors } = setup({ tracks: tracks(10), answer: () => ok('error') });
  await fns.checkSelectedQuality();
  assert.equal(asked.length, 3);
  assert.equal(errors.length, 1);
});

test('a run stops at once when there is nothing to ask', async () => {
  const { fns, asked, errors } = setup({
    tracks: tracks(5),
    answer: () => ({ status: 'error', error: 'Install the Qobuz or TIDAL extension to check qualities.' }),
  });
  await fns.checkSelectedQuality();
  assert.equal(asked.length, 1);
  assert.deepEqual(errors, ['Install the Qobuz or TIDAL extension to check qualities.']);
});

test('a run stops when another list takes its place', async () => {
  const list = tracks(5);
  const { fns, asked } = setup({ tracks: list, answer: () => {
    list.splice(0, list.length, { id: 'new', title: 'New' });
    return ok('hires');
  } });
  await fns.checkSelectedQuality();
  assert.deepEqual(asked, ['t0']);
});

test('every row, the card and the toolbar reach the check', () => {
  const app = appSource();
  // A row and the single song's card: the button that shows the progress,
  // and the "…" entry that starts the check.
  assert.ok(app.includes('data-onclick="checkTrackQuality(${i})"'));
  assert.ok(app.includes('trackStateButtonsHtml(globalIndex,'));
  assert.ok(app.includes('trackStateButtonsHtml(0,'));
  assert.ok(app.includes('action: () => checkTrackQuality(i)'));
  // The list: More on the page, and the button that stops a run.
  assert.ok(app.includes('action: () => checkSelectedQuality()'));
  assert.ok(app.includes('data-onclick="checkSelectedQuality()"'));
});
