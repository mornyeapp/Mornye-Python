// After the organizer moves files (local-tools.js applyReorganize), the
// playlists, favorites and library already loaded are read again.
import test from 'node:test';
import assert from 'node:assert/strict';
import { pick } from './load.mjs';

async function apply(result) {
  const calls = [];
  const note = (name) => (...args) => calls.push([name, ...args]);
  const { applyReorganize } = pick(['applyReorganize'], {
    reorgPlan: [], reorgRoot: '/m', localScanData: [], lib: { playlist: 'p1' },
    $: () => ({}),
    apiSafe: async () => ({ status: 'ok', ...result }),
    toastMgr: { success: () => {}, error: () => {}, warning: note('warning') },
    closeReorganize: () => {}, renderLocalTracks: () => {}, updateLocalSelection: () => {},
    refreshPlayerPlaylists: note('playlists'),
    refreshPlayerFavorites: note('favorites'),
    playerFoldersChanged: note('library'),
  });
  await applyReorganize();
  return calls;
}

test('moved files reload playlists, favorites and the library', async () => {
  const calls = await apply({ results: [{ src: '/m/a', dest: '/m/b', success: true }] });
  assert.deepEqual(calls, [['playlists', 'p1'], ['favorites'], ['library']]);
});

test('a warning is shown', async () => {
  const calls = await apply({ results: [], warning: 'not updated' });
  assert.deepEqual(calls, [['warning', 'not updated']]);
});
