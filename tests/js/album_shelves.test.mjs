// Under an album page: More by, Featured on your playlists, You might also
// like (library.js libAlbumRelated).
import test from 'node:test';
import assert from 'node:assert/strict';
import { pick } from './load.mjs';

const f = pick(['libAlbumGenre', 'libAlbumRelated', 'libAlbumOwners', 'libAlbumIsBy', 'libArtistKey'], {
  libArtistOf: (t) => t.artist || '',
});
const plain = (v) => JSON.parse(JSON.stringify(v));
const album = (key, artist, year, genre, paths) => ({
  key, artist, year, tracks: paths.map((p) => ({ path: p, artist, genre })),
});

const a1 = album('a1', 'Alpha', '2021', 'Rock', ['/a/1', '/a/2']);
const a2 = album('a2', 'Alpha', '2023', 'Rock; Pop', ['/a/3']);
const a3 = album('a3', 'Alpha', '2019', 'Jazz', ['/a/4']);
const b1 = album('b1', 'Beta', '2020', 'rock', ['/b/1']);
const g1 = album('g1', 'Gamma', '2020', 'Jazz', ['/g/1']);
const all = [a1, a2, a3, b1, g1];

test('the most common genre, case folded', () => {
  assert.equal(f.libAlbumGenre(album('x', 'X', '', 'Rock', ['1', '2'])), 'rock');
  assert.equal(f.libAlbumGenre(album('x', 'X', '', '', ['1'])), '');
});

test('More by: the artist\'s other albums, newest first', () => {
  assert.deepEqual(plain(f.libAlbumRelated(a1, all, []).moreBy).map((a) => a.key), ['a2', 'a3']);
});

test('Featured on: the playlists holding one of the album\'s songs', () => {
  const lists = [{ id: 'p1', tracks: [{ path: '/b/1' }] }, { id: 'p2', tracks: [{ path: '/a/2' }] }];
  assert.deepEqual(plain(f.libAlbumRelated(a1, all, lists).featured).map((p) => p.id), ['p2']);
});

test('You might also like: other artists\' albums in its genre', () => {
  assert.deepEqual(plain(f.libAlbumRelated(a1, all, []).similar).map((a) => a.key), ['b1']);
  assert.deepEqual(plain(f.libAlbumRelated(album('n', 'N', '', '', ['/n']), all, []).similar), []);
});
