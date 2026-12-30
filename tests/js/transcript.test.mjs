// Podcast transcripts in the lyrics panes (js/radio.js, js/now-playing.js,
// js/side-panel.js).
import test from 'node:test';
import assert from 'node:assert/strict';
import vm from 'node:vm';
import { page, deferred } from './fake_page.mjs';
import { source } from './load.mjs';

function cut(file, name) {
  const code = source(file);
  const at = new RegExp(`^(?:async )?function ${name}\\(`, 'm').exec(code).index;
  const line = code.slice(at, code.indexOf('\n', at));
  return line.endsWith('}') ? line : code.slice(at, code.indexOf('\n}\n', at) + 2);
}

const escHtml = vm.runInNewContext(`(${cut('app.js', 'escHtml')})`);

// The lyrics pane's rows, as elements made from its innerHTML.
function rows(box, cls) {
  let html = null, els = [];
  const read = () => {
    if (box.innerHTML === html) return els;
    html = box.innerHTML;
    els = [...html.matchAll(new RegExp(`class="${cls}[^"]*" data-i="(\\d+)"`, 'g'))].map(([, i]) => {
      const classes = new Set();
      const el = {
        dataset: { i }, writes: 0, style: { setProperty() { el.writes++; }, removeProperty() {} },
        classList: {
          add: (c) => classes.add(c), remove: (c) => classes.delete(c), contains: (c) => classes.has(c),
          toggle: (c, on) => { el.writes++; if (on) classes.add(c); else classes.delete(c); },
        },
        addEventListener: (type, fn) => { el[type] = fn; },
        querySelectorAll: () => [],
      };
      return el;
    });
    return els;
  };
  Object.defineProperty(box, 'children', { get: read });
  box.querySelectorAll = () => read();
}

function rig(api = {}) {
  const seeks = [];
  const engine = { currentTime: 0, play() {}, kind: 'browser' };
  const p = page([], {
    escHtml, playerEngine: engine, spoken: { transcripts: {} }, spokenApi: () => api, apiSafe: (x) => x,
    playerToken: 1, playerQueue: [], playerIndex: 0, npLines: [], npSynced: false, npWordSynced: false, npActive: -1, npPane: 'lyrics',
    npSpokenQueueShown: false, NP: { motion: new Map() }, NP_SYNC: { offset: 0, speed: 1 }, NP_BLUR: 1,
    npResetSync() {}, npClearMotion() {}, npSyncPane() {}, npLayoutLyrics() {}, npScrollToFocus() {},
    npRenderQueue() {}, npRenderInfo() {}, sleepSeeked: (t) => seeks.push(t), performance,
  });
  p.ctx.npShow = (which) => { p.ctx.npPane = which; };
  p.ctx.parseLyrics = (text) => ({ synced: false, wordSynced: false, lines: text ? [{ t: null, text, words: null, voice: 1 }] : [] });
  for (const name of ['npLyricsTime', 'npAudioTimeForLyrics', 'npSpokenMode', 'npApplySpokenMode', 'npTranscript',
    'npPaneName', 'npTranscriptLines', 'npShowTranscript', 'npFillLines', 'npFocusFor', 'npUpdate']) {
    vm.runInContext(cut('js/now-playing.js', name), p.ctx);
  }
  vm.runInContext(cut('js/radio.js', 'spokenLoadTranscript'), p.ctx);
  rows(p.$('np-lyrics'), 'np-line');
  p.engine = engine;
  p.seeks = seeks;
  p.html = () => p.$('np-lyrics').innerHTML;
  // What fillNowPlaying does for the lines.
  p.show = (item, lyrics = '') => {
    p.ctx.NP.song = { item, res: { lyrics } };
    p.ctx.npApplySpokenMode(item);
    p.ctx.npFillLines(item, { lyrics });
  };
  return p;
}

const episode = (n) => ({ kind: 'podcast', spokenKey: `podcast:s:${n}` });
const LINES = [
  { start: 5, end: 6, text: '<script>x()</script>', speaker: '<v onload=x()>' },
  { start: 9, end: 10, text: 'Same voice', speaker: '<v onload=x()>' },
];

test('a transcript takes the lyrics pane, escaped, and a click seeks', async () => {
  const p = rig({ podcast_transcript: async () => ({ status: 'ok', lines: LINES }) });
  const item = episode(1);
  p.ctx.playerQueue = [item];
  p.show(item);
  assert.equal(p.ctx.npPane, 'queue'); // none yet: as before
  await p.ctx.spokenLoadTranscript(item);
  assert.equal(p.ctx.npPane, 'lyrics');
  assert.equal(p.$('np-view').dataset.transcript, '1');
  assert.doesNotMatch(p.html(), /<script|<v /);
  assert.match(p.html(), /&lt;script&gt;/);
  assert.equal(p.html().split('np-speaker').length, 2); // named once
  assert.doesNotMatch(p.html(), /np-line gap/); // no intro dots or rests
  const els = p.$('np-lyrics').children;
  els[1].click();
  assert.equal(p.engine.currentTime, 9);
  assert.deepEqual(p.seeks, [9]);
  p.ctx.npUpdate(9.5, true);
  assert.deepEqual(els.map((e) => e.classList.contains('active')), [false, true]);
});

test('a late answer for another episode is dropped', async () => {
  const answer = deferred();
  const p = rig({ podcast_transcript: () => answer.promise });
  const loading = p.ctx.spokenLoadTranscript(episode(1));
  p.ctx.playerQueue = [episode(2)];
  p.show(episode(2));
  const before = p.html();
  answer.resolve({ status: 'ok', lines: LINES });
  await loading;
  assert.equal(p.html(), before);
  assert.equal(p.$('np-view').dataset.transcript, undefined);
});

test('an episode opened again while the answer is pending still shows it', async () => {
  const answers = [deferred(), deferred()];
  let asked = 0;
  const p = rig({ podcast_transcript: () => answers[asked++].promise });
  const first = episode(1), second = episode(1);
  const loads = [p.ctx.spokenLoadTranscript(first)];
  p.ctx.playerToken = 2;
  p.ctx.playerQueue = [second];
  loads.push(p.ctx.spokenLoadTranscript(second));
  p.show(second);
  answers[0].resolve({ status: 'ok', lines: LINES });
  answers[1].resolve({ status: 'ok', lines: [] });
  await Promise.all(loads);
  assert.match(p.html(), /Same voice/);
});

test('a second answer for the same episode does not redraw it', async () => {
  const p = rig({ podcast_transcript: async () => ({ status: 'ok', lines: LINES }) });
  const item = episode(1);
  p.ctx.playerQueue = [item];
  p.show(item);
  let drawn = 0;
  p.ctx.npShowTranscript = () => { drawn++; };
  await Promise.all([p.ctx.spokenLoadTranscript(item), p.ctx.spokenLoadTranscript(item)]);
  assert.equal(drawn, 1);
});

test('the side panel follows fillNowPlaying to the transcript and back', () => {
  const p = rig();
  const code = source('js/side-panel.js');
  const from = code.indexOf('  const after = (name, fn)');
  const hook = code.slice(from, code.indexOf("  after('playerRefreshNext'", from));
  let rendered = 0;
  p.ctx.side = { open: true, tab: 'lyrics', moved: false };
  p.ctx.sideRender = () => { rendered++; };
  p.ctx.window = p.ctx;
  p.ctx.fillNowPlaying = () => {};
  for (const name of ['sideSpoken', 'sideShowTranscript']) vm.runInContext(cut('js/side-panel.js', name), p.ctx);
  vm.runInContext(`{${hook}}`, p.ctx);
  p.$('np-view').dataset.spoken = 'podcast';
  p.ctx.fillNowPlaying();
  assert.deepEqual([p.ctx.side.tab, rendered], ['queue', 1]);
  p.$('np-view').dataset.transcript = '1';
  p.ctx.fillNowPlaying();
  assert.deepEqual([p.ctx.side.tab, rendered], ['lyrics', 2]);
});

test('untimed text is read, not highlighted or seeked', () => {
  const p = rig();
  p.ctx.spoken.transcripts['podcast:s:1'] = [{ start: null, end: null, text: 'Words', speaker: '' }];
  p.show(episode(1));
  assert.equal(p.ctx.npSynced, false);
  assert.ok(p.$('np-lyrics').classList.contains('plain'));
  p.$('np-lyrics').children[0].click();
  assert.equal(p.engine.currentTime, 0);
  assert.deepEqual(p.seeks, []);
});

test('a song keeps its lyrics, and a podcast without a transcript stays as before', () => {
  const p = rig();
  p.show({ path: '/a.flac' }, 'la la');
  assert.match(p.html(), /la la/);
  assert.equal(p.$('np-view').dataset.transcript, undefined);
  assert.equal(p.ctx.npPaneName(), 'Lyrics');
  p.show(episode(1));
  assert.equal(p.ctx.npPane, 'queue');
  assert.equal(p.$('np-view').dataset.spoken, 'podcast');
  assert.equal(p.$('np-view').dataset.transcript, undefined);
});

test('the side panel shows it too, escaped', () => {
  const p = rig();
  p.ctx.side = { open: true, tab: 'queue', moved: true };
  p.ctx.sideUpdateLyrics = () => {};
  p.ctx.playerIndex = 0;
  p.ctx.playerQueue = [episode(1)];
  p.ctx.sideRender = () => p.ctx.sideRenderLyrics();
  for (const name of ['sideSpoken', 'sideShowTranscript', 'sideRenderLyrics']) {
    vm.runInContext(cut('js/side-panel.js', name), p.ctx);
  }
  p.ctx.spoken.transcripts['podcast:s:1'] = LINES;
  p.show(episode(1));
  assert.equal(p.ctx.sideSpoken(), false);
  p.ctx.sideShowTranscript();
  assert.equal(p.ctx.side.tab, 'lyrics');
  const html = p.$('sp-lyrics').innerHTML;
  assert.doesNotMatch(html, /<script|<v /);
  assert.match(html, /sp-speaker">&lt;v onload/);
});

test('5,000 lines: a new current line touches only the rows that change', () => {
  const p = rig();
  p.ctx.spoken.transcripts['podcast:s:1'] = Array.from({ length: 5000 }, (_, i) => ({ start: i, end: i + 1, text: `line ${i}`, speaker: '' }));
  p.show(episode(1));
  p.ctx.npUpdate(4000, true);
  const els = p.$('np-lyrics').children;
  p.ctx.npUpdate(4001);
  assert.equal(els.reduce((n, el) => n + el.writes, 0), 0);
  assert.ok(els[4001].classList.contains('active') && !els[4000].classList.contains('active'));
});
