// Which library files hold a playlist's "Not downloaded" songs
// (search.js playlistLibraryLinks). A Spotify playlist lists its songs
// without ISRCs; these were all left "not downloaded" though their files
// were in the library.
import test from 'node:test';
import assert from 'node:assert/strict';
import { pick } from './load.mjs';

const { playlistLibraryLinks } = pick(['playlistMatchTitle', 'playlistTrackLink', 'playlistArtistNames', 'playlistLibraryLinks']);

const song = (path, title, artist, extra = {}) => ({ path, title, artist, album: '', duration_s: 180, isrc: '', ...extra });
const remote = (title, artist, extra = {}) => ({ path: `remote:${title}`, title, artist, duration_s: 0, isrc: '', source_url: '', downloaded: false, ...extra });
const linked = (links) => Object.fromEntries(links.map(l => [l.key, l.track.path]));

test('a file is found by the link it was downloaded from, whatever its length', () => {
  const items = [song('/m/Rockstar/20 Collane - Sfera Ebbasta.m4a', '20 Collane', 'Sfera Ebbasta', {
    duration_s: 160, source_url: 'https://open.spotify.com/track/6cj01yz96YqEgsMX15H6FN',
  })];
  const wanted = remote('20 Collane', 'Sfera Ebbasta', {
    duration_s: 128.9, source_url: 'https://open.spotify.com/track/6cj01yz96YqEgsMX15H6FN?si=abc',
  });
  assert.deepEqual(linked(playlistLibraryLinks([wanted], items)), { 'remote:20 Collane': items[0].path });
});

test('"Unknown Artist" is no artist, and a title of "Unknown" is no song', () => {
  const items = [song('/m/Patatrac - MadMan.m4a', 'Patatrac', 'MadMan'), song('/m/Unknown.m4a', 'Unknown', 'Someone')];
  const links = playlistLibraryLinks([remote('Patatrac', 'Unknown Artist'), remote('Unknown', 'Various Artists')], items);
  assert.deepEqual(linked(links), { 'remote:Patatrac': items[0].path });
});

test('artists credited "A x B" are each an artist', () => {
  const items = [song('/m/24H Freestyle.m4a', '24H Freestyle', 'STALLIONS;Chakra;Zano;Blur')];
  const links = playlistLibraryLinks([remote('24H Freestyle', 'STALLIONS x Chakra x Zano x Blur')], items);
  assert.equal(links.length, 1);
});

test('an untagged file is known by its name, "Title - Artist"', () => {
  const items = [song('/m/La Sabrosura/Cuando Aparezca el Amor - La Sabrosura.m4a', 'Cuando Aparezca el Amor - La Sabrosura', '', { duration_s: 285.4 })];
  const links = playlistLibraryLinks([remote('Cuando Aparezca el Amor', 'La Sabrosura', { duration_s: 285.373 })], items);
  assert.equal(links.length, 1);
  // A tagged title with a dash stays whole.
  const tagged = [song('/m/x.m4a', 'Mi Todo - Por Una Noche', '')];
  assert.equal(playlistLibraryLinks([remote('Mi Todo', 'Por Una Noche')], tagged).length, 0);
});

test('another version with the same title is still not taken for the song', () => {
  const items = [song('/m/Fantasy (Live).m4a', 'Fantasy', 'Mariah Carey', { duration_s: 420 })];
  assert.equal(playlistLibraryLinks([remote('Fantasy', 'Mariah Carey', { duration_s: 244 })], items).length, 0);
});
