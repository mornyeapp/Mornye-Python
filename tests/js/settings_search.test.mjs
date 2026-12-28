// Settings search (app.js filterSettings): it looks into every group and into
// what "Show more" hides, and puts the page back when cleared.
import test from 'node:test';
import assert from 'node:assert/strict';
import { pick } from './load.mjs';

const classList = () => {
  const set = new Set();
  return { set, contains: (c) => set.has(c), toggle: (c, on) => { if (on) set.add(c); else set.delete(c); } };
};
const row = (textContent) => ({ textContent, classList: classList(), querySelectorAll: () => [] });
const section = (title, rows, { hidden = false } = {}) => {
  const self = {
    rows,
    textContent: [title, ...rows.map((r) => r.textContent)].join(' '),
    classList: classList(),
    querySelector: () => ({ textContent: title }),
    querySelectorAll: (sel) => (sel === '.s-row, .source-routing-option' ? rows : []),
    cloneNode: () => self,
    closest: () => (hidden ? {} : null),
  };
  return self;
};
const group = (sections) => ({ sections, classList: classList(), querySelectorAll: () => sections });

test('a match in another group, collapsed or not, is shown; clearing restores', () => {
  const gapless = row('Gapless');
  const quality = section('Quality', [row('Audio quality')]);
  // What "Show more" hides is in the page all the same, only not displayed.
  const collapsed = section('Levels', [gapless, row('Audio delay')]);
  const webOnly = section('Last.fm', [row('Scrobble gapless')], { hidden: true });
  const groups = [group([quality]), group([collapsed]), group([webOnly])];
  const body = { scrollTop: 120, classList: classList(), querySelectorAll: () => groups };
  const noMatch = { classList: classList() };
  const { filterSettings } = pick(['filterSettings'], {
    document: { querySelector: () => body },
    $: (id) => (id === 'settings-no-match' ? noMatch : null),
    SETTINGS_GROUPS: {},
    loadedSettingsGroups: new Set(),
    settingsSearchScroll: 0,
    stopLinkPolling: () => {},
  });

  filterSettings('gapless');
  assert.deepEqual(groups.map((g) => g.classList.contains('search-hit')), [false, true, false]);
  assert.equal(gapless.classList.contains('s-filtered'), false);
  assert.equal(collapsed.rows[1].classList.contains('s-filtered'), true);
  assert.equal(noMatch.classList.contains('hidden'), true);

  body.scrollTop = 0;
  filterSettings('');
  assert.equal(body.classList.contains('searching'), false);
  assert.equal(body.scrollTop, 120);
  for (const s of [quality, collapsed]) {
    assert.equal(s.classList.contains('s-filtered'), false);
    for (const r of s.rows) assert.equal(r.classList.contains('s-filtered'), false);
  }
});
