import test from 'node:test';
import assert from 'node:assert/strict';
import { pick } from './load.mjs';

const songs = [
  { title: 'Bohemian Rhapsody', artist: 'Queen', album: 'A Night at the Opera' },
  { title: 'Hey Jude', artist: 'The Beatles', album: 'Hey Jude' },
  { title: 'Clair de lune', artist: 'Claude Debussy', album: 'Suite bergamasque' },
];

test('library search finds the text first, then songs despite typos', () => {
  const { libSearch } = pick(['libTypoDistance', 'libSearch']);
  assert.deepEqual(libSearch(songs, 'queen').map(s => s.title), ['Bohemian Rhapsody']);
  assert.deepEqual(libSearch(songs, 'beatels').map(s => s.title), ['Hey Jude']);
  assert.deepEqual(libSearch(songs, 'rhapsdoy queen').map(s => s.title), ['Bohemian Rhapsody']);
  assert.deepEqual(libSearch(songs, 'debusy').map(s => s.title), ['Clair de lune']);
  // Swapped letters are one typo; short words are matched exactly.
  assert.deepEqual(libSearch(songs, 'jdue').map(s => s.title), ['Hey Jude']);
  assert.deepEqual(libSearch(songs, 'jdu'), []);
  assert.deepEqual(libSearch(songs, 'zzzzzz'), []);
});

test('equivalent artist names share one key', () => {
  const { libArtistKey } = pick(['libArtistKey']);
  assert.equal(libArtistKey('The Beatles'), libArtistKey('beatles'));
  assert.equal(libArtistKey('Simon & Garfunkel'), libArtistKey('Simon and Garfunkel'));
  assert.equal(libArtistKey('Beyoncé'), libArtistKey('Beyonce'));
  assert.equal(libArtistKey('AC/DC'), libArtistKey('AC DC'));
  assert.notEqual(libArtistKey('Queen'), libArtistKey('Queens'));
  assert.equal(libArtistKey('!!!'), '!!!');
});
