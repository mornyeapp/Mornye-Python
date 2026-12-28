// Edit Library: the saved sections (library.js librarySectionsLayout) and
// the drag that moves one (moveLibrarySection).
import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import { pick, FRONT } from './load.mjs';

const LIB_SECTIONS = [
  { id: 'recent', title: 'Recently Added' }, { id: 'artists', title: 'Artists' },
  { id: 'albums', title: 'Albums' }, { id: 'songs', title: 'Songs' },
  { id: 'favorites', title: 'Favorite Songs' }, { id: 'playlists', title: 'Playlists' },
];
const f = pick(['librarySectionsLayout', 'moveLibrarySection', 'librarySectionsAreDefault'], { LIB_SECTIONS });
const plain = (v) => JSON.parse(JSON.stringify(v));
const ids = (l) => plain(l).map((s) => s.id + (s.shown ? '' : '-'));

test('nothing saved: every section, shown, in the usual order', () => {
  assert.deepEqual(ids(f.librarySectionsLayout(null)), ['recent', 'artists', 'albums', 'songs', 'favorites', 'playlists']);
});

test('the saved order and hidden sections are kept; unknown and repeated ids dropped, new ones appended', () => {
  const saved = [{ id: 'songs' }, { id: 'nope' }, { id: 'albums', shown: false }, 'songs', { id: 'recent' }];
  assert.deepEqual(ids(f.librarySectionsLayout(saved)), ['songs', 'albums-', 'recent', 'artists', 'favorites', 'playlists']);
});

test('at least one section stays shown', () => {
  const saved = LIB_SECTIONS.map((s) => ({ id: s.id, shown: false }));
  assert.equal(plain(f.librarySectionsLayout(saved)).filter((s) => s.shown).length, 1);
});

test('a dragged section lands where it was dropped', () => {
  const l = ['a', 'b', 'c', 'd'];
  assert.deepEqual(plain(f.moveLibrarySection(l, 0, 2)), ['b', 'c', 'a', 'd']);
  assert.deepEqual(plain(f.moveLibrarySection(l, 3, 0)), ['d', 'a', 'b', 'c']);
  assert.deepEqual(plain(f.moveLibrarySection(l, 1, 9)), l);
});

test('every section has its tab', () => {
  const html = fs.readFileSync(`${FRONT}/index.html`, 'utf8');
  const tabs = /<div class="seg-tabs player-tabs"[\s\S]*?<\/div>/.exec(html)[0];
  for (const s of LIB_SECTIONS) assert.match(tabs, new RegExp(`data-tab="${s.id}"`));
});


test('only a changed layout counts as custom', () => {
  assert.equal(f.librarySectionsAreDefault(f.librarySectionsLayout([])), true);
  assert.equal(f.librarySectionsAreDefault(f.librarySectionsLayout([{ id: 'songs' }])), false);
  assert.equal(f.librarySectionsAreDefault(f.librarySectionsLayout([{ id: 'recent', shown: false }])), false);
});
