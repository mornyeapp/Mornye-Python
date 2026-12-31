// How many songs an album lacks (library.js libAlbumMissing), against the
// cases core/personal_home.py incomplete_albums is tested with.
import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import { pick } from './load.mjs';

const f = pick(['libAlbumMissing']);
const cases = JSON.parse(fs.readFileSync(new URL('../fixtures/album_missing.json', import.meta.url), 'utf8'));

test('the same counts as Home', () => {
  for (const [name, places, missing] of cases) {
    const tracks = places.map(([disc, track, total]) => ({ album: 'A', disc, track, track_total: total }));
    assert.equal(f.libAlbumMissing(tracks), missing, name);
  }
});
