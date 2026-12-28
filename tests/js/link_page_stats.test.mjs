// The page of a pasted link (js/albums.js) and Stats (js/services.js).
import test from 'node:test';
import assert from 'node:assert/strict';
import { appSource, pick } from './load.mjs';

test('no two app scripts declare the same top-level name', () => {
  // One global scope: a second declaration silently replaces the first.
  const names = [...appSource().matchAll(/^(?:async )?(?:function\*? |const |let |var |class )([A-Za-z_$][\w$]*)/gm)]
    .map((m) => m[1]);
  assert.deepEqual(names.filter((n, i) => names.indexOf(n) !== i), []);
});

test('More offers what the kind of page has', () => {
  const labels = (type, url, concerts = []) => {
    const { albumMenuItems } = pick(['albumMenuItems'], {
      currentItemType: type, currentUrl: url, g_artistConcerts: concerts, albumJobs: new Set(), downloadAllCovers() {}, downloadAllLyrics() {}, importFetchedPlaylist() {}, savePlaylistM3u() {},
      $: (id) => (id === 'cover-download-btn' ? {} : null),
      isYouTubeLink: () => false, detectUrlType: (u) => u.split('/')[1], linkTrackItems: () => [],
    });
    return [...albumMenuItems(false)].map((i) => (i === '-' ? i : i.label));
  };
  assert.deepEqual(labels('ALBUM', 's/album'),
    ['Check quality', 'Save cover (.jpg)', 'Save all lyrics (.lrc)', '-', 'Copy as CLI command']);
  assert.deepEqual(labels('PLAYLIST', 's/playlist'), ['Check quality', 'Save cover (.jpg)', 'Save all covers (.jpg)',
    'Save all lyrics (.lrc)', 'Import into the Player', 'Save playlist file (.m3u8)', '-', 'Copy as CLI command']);
  assert.deepEqual(labels('ARTIST', 's/artist', [{}, {}]),
    ['Check quality', 'Save all covers (.jpg)', 'Save all lyrics (.lrc)', 'Concerts (2)', '-', 'Copy as CLI command']);
});

test('the facts line', () => {
  const { releaseYear, countSongs } = pick(['releaseYear', 'countSongs']);
  assert.equal(releaseYear('2024-05-17'), '2024');
  assert.equal(releaseYear('Unknown'), '');
  assert.equal(countSongs(1), '1 song');
  assert.equal(countSongs(1200), '1,200 songs');
  assert.equal(countSongs(0), '');
});

test('Stats states the listening without rounding up', () => {
  const s = pick(['profileSpoken', 'profileHeadline', 'profileHoursShort', 'statsLibraryTitle']);
  const HOUR = 3600000;
  assert.equal(s.profileHeadline(41.9 * HOUR), 'You listened for 41 hours in the last 30 days');
  assert.equal(s.profileHeadline(HOUR), 'You listened for 1 hour in the last 30 days');
  assert.equal(s.profileHeadline(0), 'Nothing played in the last 30 days');
  assert.equal(s.profileSpoken(35 * 60000), '35 minutes');
  assert.equal(s.profileSpoken(5000), 'less than a minute');
  assert.deepEqual([0, 60000, 2.5 * HOUR].map(s.profileHoursShort), ['0', '<1h', '2h']);
  assert.equal(s.statsLibraryTitle({ totals: { tracks: 1204 } }), '1,204 tracks on disk');
  assert.equal(s.statsLibraryTitle({ source: 'smb', totals: { tracks: 1 } }), '1 track in your SMB library');
  assert.equal(s.statsLibraryTitle({ totals: { tracks: 0 } }), 'Your library');
});
