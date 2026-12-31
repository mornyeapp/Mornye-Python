// Rewind, "your year in music" (js/rewind.js).
import test from 'node:test';
import assert from 'node:assert/strict';
import vm from 'node:vm';
import { page, tick } from './fake_page.mjs';
import { source } from './load.mjs';

const escape = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => `&#${c.charCodeAt(0)};`);

function rewind(globals = {}) {
  const played = [];
  const p = page(['js/rewind.js'], {
    regEscapeHtml: escape,
    statsTile: (label, value, hint) => `<tile>${escape(label)}|${escape(value)}|${escape(hint || '')}</tile>`,
    statsDuration: (ms) => `${Math.round(ms / 60000)}m`,
    profileList: (title, rows) => rows.map((r) => `<row ${r.action || ''}>${escape(r.main)} ${escape(r.sub)} ${escape(r.value)}</row>`).join(''),
    profileMonths: () => '<months></months>',
    profileShare: (a, b) => `${Math.round((a / b) * 100)}%`,
    profileDayLabel: (d) => d,
    fillHomeCovers: () => {},
    playHomeSongs: (songs, index) => played.push(index),
    ...globals,
  });
  return { ...p, played };
}

const DOC = {
  status: 'ok', year: 2026, years: [2026, 2025], current: true, empty: false,
  milliseconds: 600000, plays: 4, songs: 2, artists: 1, active_days: 2,
  change_percent: 50, months: [600000], month_artists: ['A'], biggest_month: 0,
  top_artists: [{ name: '<b>A</b>', milliseconds: 600000 }],
  top_tracks: [{ title: '<img src=x>', artist: 'A', milliseconds: 420000, plays: 3, path: '' }, { title: 'T', artist: 'A', milliseconds: 180000, plays: 5, path: '/t' }],
  top_albums: [{ album: '"Al"', artist: 'A', milliseconds: 1, plays: 1, path: '' }],
  first_day: { title: '<i>F</i>', artist: 'A', day: '2026-01-01', songs: 2, path: '' },
  new_artists: ['<s>'], new_artist_count: 1, longest_streak: 2, peak_day: '2026-01-01', peak_day_ms: 1,
  favorite_weekday: 3, loyal_artist: { name: 'A', days: 2 }, genre: { name: 'Rock', milliseconds: 300000 }, genre_ms: 600000,
};

test('every page is there with data, and pages without data are skipped', () => {
  const { ctx } = rewind();
  const names = (doc) => Array.from(ctx.rewindPagesFor(doc), (p) => p.name);
  assert.deepEqual(names(DOC), ['Minutes', 'Months', 'Top artists', 'Top songs', 'Album', 'Discoveries', 'Habits', 'Summary']);
  assert.deepEqual(names({ year: 2026, milliseconds: 0, months: [0] }), ['Summary']);
  assert.ok(!names({ ...DOC, top_albums: [], first_day: null, new_artist_count: 0 }).some((n) => n === 'Album' || n === 'Discoveries'));
});

test('names are escaped, and a song without a file cannot be played', () => {
  const { ctx, run, played } = rewind();
  const html = Array.from(ctx.rewindPagesFor(DOC), (p) => p.html).join('');
  assert.doesNotMatch(html, /<img src=x>|<b>|<i>|<s>/);
  assert.doesNotMatch(html, /rewindPlay\(0\)/);
  assert.match(html, /rewindPlay\(1\)/);
  ctx.doc = DOC;
  run('rewindDoc = doc; rewindPlay(0); rewindPlay(1)');
  assert.deepEqual(played, [0]);
});

test('top songs show the listening they are ranked by', () => {
  const { ctx } = rewind();
  const html = ctx.rewindPagesFor(DOC)[3].html;
  assert.ok(html.indexOf('7m') > 0 && html.indexOf('7m') < html.indexOf('3m'));
  assert.doesNotMatch(html, /plays/);
  assert.match(ctx.rewindPagesFor({ ...DOC, milliseconds: 60000 })[0].html, /1 minute of music/);
});

test('the change is worded for a running and for a finished year', () => {
  const { ctx } = rewind();
  assert.equal(ctx.rewindChangeText(DOC), '50% more than in the same dates of 2025.');
  assert.equal(ctx.rewindChangeText({ ...DOC, current: false, change_percent: -10 }), '10% less than in 2025.');
  assert.equal(ctx.rewindChangeText({ ...DOC, change_percent: null }), '');
});

test('arrows turn the pages, stop at the ends and leave the year list alone', async () => {
  const api = { get_listening_rewind: async () => DOC };
  const { ctx, $ } = rewind({ pywebview: { api } });
  await ctx.openRewind(2026);
  assert.equal($('rewind-position').textContent, 'Page 1 of 8: Minutes');
  let kept = 0;
  const press = (key, tagName = 'BUTTON') => ctx.rewindKey({ key, target: { tagName }, preventDefault: () => kept++ });
  press('ArrowLeft');
  assert.equal($('rewind-position').textContent, 'Page 1 of 8: Minutes');
  assert.equal($('rewind-prev').getAttribute('aria-disabled'), 'true');
  press('ArrowRight');
  assert.equal($('rewind-position').textContent, 'Page 2 of 8: Months');
  press('ArrowRight', 'SELECT');
  assert.equal($('rewind-position').textContent, 'Page 2 of 8: Months');
  assert.equal(kept, 2);
});

test('an answer that comes after the dialog is closed is dropped', async () => {
  let answer;
  const api = { get_listening_rewind: () => new Promise((r) => { answer = r; }) };
  const { ctx, $ } = rewind({ pywebview: { api } });
  const opening = ctx.openRewind(2026);
  ctx.closeRewind();
  answer(DOC);
  await opening;
  assert.equal($('rewind-position').textContent, '');
});

// keynav.js gives every .api-modal its Escape and its focus: the Rewind relies on it.
test('closing gives the focus back and Escape uses the backdrop', () => {
  const src = source('keynav.js');
  const start = src.indexOf('(function () {', src.indexOf('// ── Dialogs'));
  let changed; let keydown; let clicked = 0;
  const document = { readyState: 'complete', body: {} };
  const opener = { isConnected: true, focus: () => { document.activeElement = opener; } };
  let hidden = true;
  const backdrop = { hasAttribute: () => true, click: () => clicked++ };
  const dialog = {
    id: 'rewind-modal', classList: { contains: (c) => c === 'api-modal' || (c === 'hidden' && hidden) },
    contains: () => false, getClientRects: () => [1], querySelector: () => backdrop,
  };
  Object.assign(document, {
    querySelectorAll: (q) => (q === '.api-modal' || !hidden ? [dialog] : []),
    addEventListener: (type, fn) => { keydown = fn; },
  });
  vm.runInContext(src.slice(start), vm.createContext({
    document, requestAnimationFrame: () => {},
    MutationObserver: class { constructor(fn) { changed = fn; } observe() {} },
  }));
  document.activeElement = opener;
  hidden = false; changed([{ target: dialog }]);
  document.activeElement = document.body;
  keydown({ key: 'Escape', preventDefault() {} });
  assert.equal(clicked, 1);
  hidden = true; changed([{ target: dialog }]);
  assert.equal(document.activeElement, opener);
  assert.match(source('index.html'), /id="rewind-modal" class="api-modal[\s\S]{0,300}api-modal-backdrop" data-onclick="closeRewind\(\)"/);
});

test('reduced motion turns the fade off', () => {
  assert.match(source('css/views/stats.css'), /prefers-reduced-motion: reduce\) \{\s*html:root \.st-page\.rw-page \{ animation: none; \}/);
});

test('Home offers the year from 1 December to 31 January', async () => {
  const cards = [];
  const api = { get_listening_rewind: async (year) => ({ status: 'ok', empty: false, year }) };
  const { ctx, element, $ } = rewind({ pywebview: { api } });
  const at = (y, m, d) => new ctx.Date(y, m - 1, d, 12);
  ctx.Date = Date;
  assert.equal(ctx.rewindSeason(at(2026, 11, 30)), null);
  assert.equal(ctx.rewindSeason(at(2026, 12, 1)), 2026);
  assert.equal(ctx.rewindSeason(at(2027, 1, 31)), 2026);
  assert.equal(ctx.rewindSeason(at(2027, 2, 1)), null);
  assert.equal(ctx.rewindYear(at(2027, 2, 1)), 2027);
  let made = null;
  const get = ctx.document.getElementById;
  ctx.$ = (id) => (id === 'm-home-rewind' ? made : get(id));
  ctx.document.createElement = () => ({ ...element(), remove() { made = null; } });
  $('recent-wrap').appendChild = (el) => { made = el; cards.push(el); };
  await ctx.renderRewindHomeCard(at(2027, 1, 5));
  await tick();
  assert.match(made.innerHTML, /openRewind\(2026\)/);
  await ctx.renderRewindHomeCard(at(2027, 2, 5));
  assert.equal(made, null);
});

test('the first day says only what is known', () => {
  const { ctx } = rewind();
  const text = (songs) => Array.from(ctx.rewindPagesFor({ ...DOC, first_day: { title: 'F', artist: '', day: 'D', songs, path: '' } }), (p) => p.html).join('');
  assert.match(text(2), /Your first day of music was D\. You played F the most\./);
  assert.match(text(1), /You played only F\./);
});

test('of two quick year changes, the late answer is dropped', async () => {
  const answers = {};
  const api = { get_listening_rewind: (year) => new Promise((r) => { answers[year] = r; }) };
  const { ctx, $ } = rewind({ pywebview: { api } });
  const older = ctx.openRewind(2025);
  const newer = ctx.openRewind(2026);
  answers[2026](DOC);
  await newer;
  answers[2025]({ ...DOC, year: 2025 });
  await older;
  assert.equal($('rewind-year').value, '2026');
  assert.match($('rewind-page').innerHTML, /minutes of music in 2026/);
});

test('a page swap or a click that drops the focus gives it to the page', async () => {
  const api = { get_listening_rewind: async () => DOC };
  const { ctx, $, document } = rewind({ pywebview: { api } });
  const inside = $('rewind-next');
  $('rewind-modal').contains = (el) => el === inside || el === $('rewind-page');
  await ctx.openRewind(2026);
  assert.equal(document.activeElement, $('rewind-page'));
  inside.focus();
  ctx.rewindStep(1);
  assert.equal(document.activeElement, inside);
  document.activeElement = document.body;
  ctx.rewindStep(1);
  assert.equal(document.activeElement, $('rewind-page'));
  document.activeElement = document.body;
  ctx.rewindStep(100);
  assert.equal(document.activeElement, $('rewind-page'));
});

test('the Player keys are silent behind the dialog and work after it closes', () => {
  const src = source('js/now-playing.js');
  const start = src.indexOf("document.addEventListener('keydown', (e) => {\n  if (!playerEngine.hasSource");
  let keydown; let open = true; let toggled = 0;
  vm.runInContext(src.slice(start, src.indexOf('\n});', start) + 4), vm.createContext({
    Element: class {},
    playerOff: () => false,
    playerEngine: { hasSource: true },
    playerShortcutAction: () => 'toggle',
    playerToggle: () => toggled++,
    document: {
      addEventListener: (type, fn) => { keydown = fn; },
      querySelector: (q) => (open && q.includes('.api-modal:not(.hidden)') ? {} : null),
    },
  }));
  const press = () => keydown({ key: ' ', target: {}, preventDefault() {} });
  press();
  assert.equal(toggled, 0);
  open = false;
  press();
  assert.equal(toggled, 1);
});
