// Amazon Music links from the home feed.
import test from 'node:test';
import assert from 'node:assert/strict';
import { pick } from './load.mjs';

test('Amazon Music links are typed like the others', () => {
  const { detectUrlType } = pick(['detectUrlType', 'isSongUrl']);
  assert.equal(detectUrlType('https://music.amazon.com/artists/B00RWOWEY2'), 'artist');
  assert.equal(detectUrlType('https://music.amazon.com/playlists/B073PJ6QC4'), 'playlist');
  assert.equal(detectUrlType('https://music.amazon.com/albums/B009IO2QLU'), 'album');
  assert.equal(detectUrlType('https://music.amazon.com/albums/B009295M44?trackAsin=B009295MJ4'), 'track');
  assert.equal(detectUrlType('https://music.amazon.com/tracks/B009295MJ4'), 'track');
});
