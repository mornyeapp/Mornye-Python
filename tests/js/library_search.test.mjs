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

test('artist search prefers an exact name over co-credited or similarly named artists', () => {
  const { libArtistSearch, libArtists } = pick([
    'libArtistKey', 'libTypoDistance', 'libArtistSearch',
    'libArtistOf', 'libAlbumKey', 'libCredited', 'libArtists',
  ]);
  const artists = libArtists([
    {
      title: 'How Much (feat. Usher)',
      artist: 'Alicia Keys',
      artist_names: ['Alicia Keys', 'Usher'],
      album_artist_names: ['Alicia Keys'],
      album: 'The Diary of Alicia Keys',
    },
    { title: 'Queen Latifah', artist: 'Queen Latifah', album: 'Album' },
    { title: 'Queens of the Stone Age', artist: 'Queens of the Stone Age', album: 'Album' },
    { title: 'Hey Jude', artist: 'The Beatles', album: 'Album' },
  ]);
  const names = results => [...results].map(a => a.name);

  assert.deepEqual(names(libArtistSearch(artists, 'usher')), ['Usher']);
  assert.deepEqual(names(libArtistSearch(artists, 'queen latifah')), ['Queen Latifah']);
  assert.deepEqual(names(libArtistSearch(artists, 'que')), ['Queen Latifah', 'Queens of the Stone Age']);
  assert.deepEqual(names(libArtistSearch(artists, 'beatels')), ['The Beatles']);
});

test('the Quality cell names the codec and how good the audio is', () => {
  const { libQuality } = pick(['libQuality']);
  const alac = libQuality({ format: 'M4A', codec: 'ALAC', lossless: true, bit_depth: 24, sample_rate: 96000, bitrate: 2900 });
  assert.equal(alac.codec, 'ALAC');
  assert.equal(alac.detail, '24/96');
  assert.equal(alac.title, 'ALAC · 24-bit · 96 kHz · 2900 kbps');
  assert.equal(libQuality({ codec: 'FLAC', lossless: true, bit_depth: 16, sample_rate: 44100 }).detail, '16/44.1');
  assert.equal(libQuality({ codec: 'AAC', lossless: false, sample_rate: 44100, bitrate: 256 }).detail, '256 kbps');
  // A row stored before quality was read shows its format alone.
  const old = libQuality({ format: 'M4A' });
  assert.deepEqual([old.codec, old.detail, old.title], ['M4A', '', 'M4A']);
  assert.equal(libQuality({}).codec, '');
});

test('a playlist song links to the library file however its title is spelled', () => {
  const { playlistMatchTitle: k } = pick(['playlistMatchTitle']);
  assert.equal(k('Halo - 2011 Remaster'), k('Halo (Remastered 2011)'));
  assert.equal(k('Halo'), k('Halo - 2011 Remaster'));
  assert.equal(k('Song (feat. Guest)'), k('Song'));
  assert.equal(k('Song - feat. Guest'), k('Song'));
  assert.equal(k('Song feat Guest'), k('Song'));
  assert.equal(k('Café'), k('Cafe'));
  assert.notEqual(k('Song (Live)'), k('Song'));
  assert.notEqual(k('Song - Remix'), k('Song'));
  assert.equal(k('Featuring Love'), 'featuring love');
});
