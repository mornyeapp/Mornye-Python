// The window's shell (js/shell.js): what the top bar's field takes as a
// link, and which section holds which page.
import test from 'node:test';
import assert from 'node:assert/strict';
import vm from 'node:vm';
import { pick, source } from './load.mjs';

const ctx = vm.createContext({});
vm.runInContext(source('js/shell.js'), ctx);
const run = (code) => vm.runInContext(code, ctx);
const html = source('index.html');
const sections = JSON.parse(run('JSON.stringify(SECTIONS)'));
const views = [...html.matchAll(/<div[^>]*\bid="view-([\w-]+)"/g)].map((m) => m[1]);

test('links are fetched, anything else is searched', () => {
  const link = (text) => run(`isLinkInput(${JSON.stringify(text)})`);
  for (const text of ['https://open.spotify.com/album/x', 'http://youtu.be/x',
    '  HTTPS://tidal.com/track/1 ', 'spotify:track:abc', 'open.spotify.com/track/x']) assert.equal(link(text), true, text);
  for (const text of ['', 'daft punk', 'http', 'httpbin song', 'spotify', 'AC/DC', 'will.i.am', 'fun. / some nights',
    'Re: https://x']) assert.equal(link(text), false, text);
});

test('every view is in exactly one section', () => {
  const listed = Object.values(sections).flat();
  assert.equal(new Set(listed).size, listed.length, 'a page is in two sections');
  // Explore is no page of its own: switchView sends it to Home.
  assert.deepEqual([...listed].sort(), views.filter((v) => v !== 'explore').sort());
});

test('every page of a section has its tab, and every section its way in', () => {
  for (const [name, pages] of Object.entries(sections)) {
    if (name === 'library') continue; // one view, with its own tabs
    if (pages.length === 1) continue; // one page: no tabs
    const group = new RegExp(`<div class="seg-tabs" data-section="${name}"[\\s\\S]*?</div>`).exec(html);
    assert.ok(group, name);
    for (const page of pages) assert.match(group[0], new RegExp(`data-view="${page}"`), page);
  }
  const primary = [...html.matchAll(/<button[^>]*\bsec-btn\b[^>]*data-section="(\w+)"/g)].map((m) => m[1]);
  assert.deepEqual(primary, ['listen', 'library', 'downloads', 'upkeep', 'settings']);
  assert.match(html, /id="nav-settings"[^>]*switchView\('settings'\)/);
});

test('a section opens the page seen last, while it is still offered', () => {
  const target = (section, last, offered = true) =>
    run(`sectionTarget('${section}', ${JSON.stringify(last)}, () => ${offered})`);
  assert.equal(target('listen', undefined), 'home');
  assert.equal(target('downloads', 'following'), 'following');
  assert.equal(target('listen', 'radio', false), 'home');
  assert.equal(target('upkeep', 'queue'), 'upkeep');
});

// A search is out when a link is pasted over its words.
function searchThenLink({ fetching, loader }) {
  const state = { hidden: 0, request: 0 };
  const list = () => ({ added: [], add(c) { this.added.push(c); } });
  const els = {
    urlInput: { value: 'https://open.spotify.com/album/x' },
    searchMode: { value: 'search' },
    fetchBtn: { style: {} },
    'track-rows': { querySelector: (s) => (loader && s === '.fetch-loader' ? {} : null) },
    'track-table-wrap': { classList: list() },
    'recent-wrap': { style: { display: 'none' }, querySelector: () => null },
  };
  const globals = {
    $: (id) => els[id] || null,
    isFetchingData: fetching,
    _lastSearchQuery: 'daft punk',
    _searchDebounceTimer: null,
    _searchSaveTimer: null,
    clearTimeout() {},
    syncSearchSourceVisibility() {},
    renderRecentSearches() {},
    nextSearchRequest: () => { state.request += 1; },
    setFetchingState: (s) => { if (s === 'hide') state.hidden += 1; },
  };
  const app = pick(['withScheme', 'isLinkInput', 'syncInputMode', 'setSearchModeTo', 'dropRunningSearch'], globals);
  app.syncInputMode();
  return { state, els };
}

test('a link pasted during a search unlocks Fetch and gives the search up', () => {
  const { state, els } = searchThenLink({ fetching: true, loader: true });
  assert.equal(els.searchMode.value, 'link');
  assert.equal(state.hidden, 1, 'Fetch stays locked');
  assert.equal(state.request, 1, 'the old answer still counts as current');
  assert.deepEqual(els['track-table-wrap'].classList.added, ['hidden']);
  assert.equal(els['recent-wrap'].style.display, '');
});

test('a link pasted over finished results leaves them on screen', () => {
  const { state, els } = searchThenLink({ fetching: false, loader: false });
  assert.equal(state.hidden, 0);
  assert.deepEqual(els['track-table-wrap'].classList.added, []);
});
