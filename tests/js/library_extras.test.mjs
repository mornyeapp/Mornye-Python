import test from 'node:test';
import assert from 'node:assert/strict';
import { pick, source } from './load.mjs';

const escHtml = s => String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/"/g, '&quot;');

test('a lyrics line is escaped, and unread songs are offered a read', () => {
  const { libLyricsHtml } = pick(['libLyricsHtml'], { escHtml, plural: (n, w) => `${n} ${w}s` });
  const html = libLyricsHtml([{ title: '<b>', artist: 'A' }], ['<img src=x onerror=alert(1)>'], 30);
  assert.ok(!html.includes('<img') && !html.includes('<b>'));
  assert.match(html, /data-lyrics-read/);
  assert.equal(libLyricsHtml([], [], 0), '');
});

test('a file playlist is read-only and apart from the ordinary ones', () => {
  const lib = {
    playlist: 'file:1', items: [{ path: '/m/a.flac', title: 'A' }], playlists: [],
    filePlaylists: [{ id: 'file:1', name: 'Mix', paths: ['/m/a.flac'], missing: 1 }],
  };
  const { libOpenPlaylistIsSmart, libPlaylistById } = pick(
    ['libFilePlaylists', 'libPlaylistById', 'libOpenPlaylistIsSmart'], { lib });
  assert.equal(libOpenPlaylistIsSmart(), true);
  assert.equal(libPlaylistById('file:1').tracks[0].title, 'A');
  assert.equal(lib.playlists.length, 0);
});

test('the menu of a file playlist offers nothing that would change it', () => {
  const playlist = { id: 'file:1', file: true, tracks: [] };
  const { groupMenuItems } = pick(['groupMenuItems'], { libPlaylistById: () => playlist });
  assert.deepEqual([...groupMenuItems('playlist', 'file:1')].map(i => i.label),
    ['Play Next', 'Add to Queue', 'Add to Another Playlist', 'Save as Playlist']);
});

test('pickers, pins and the editor only see ordinary playlists', () => {
  const menus = source('js/menus.js');
  assert.match(menus, /const others = lib\.playlists\.filter/);
  assert.ok(!source('js/home.js').includes('filePlaylists'));
  assert.ok(!source('js/search.js').includes('libAllPlaylists'));
});

test('the answer to an older lyrics search is dropped', async () => {
  const answers = [];
  const libLyrics = { seq: 2, res: null };
  const { libFetchLyrics } = pick(['libFetchLyrics'], {
    libLyrics, apiSafe: x => x, libDrawLyrics: () => answers.push(libLyrics.res), renderPlayerEmptyState: () => {},
    window: { pywebview: { api: { search_library_lyrics: async q => ({ status: 'ok', q }) } } },
  });
  await libFetchLyrics('old', 1);
  await libFetchLyrics('new', 2);
  assert.equal(libLyrics.res.q, 'new');
  assert.equal(answers.length, 1);
});

test('asking whether the open playlist is read-only does not walk the library', () => {
  const lib = { playlist: 'file:1', playlists: [], filePlaylists: [{ id: 'file:1', paths: [] }] };
  Object.defineProperty(lib, 'items', { get: () => { throw new Error('built a map per row'); } });
  const { libOpenPlaylistIsSmart } = pick(['libOpenPlaylistIsSmart'], { lib });
  assert.equal(libOpenPlaylistIsSmart(), true);
});

test('the server is told the library folders', async () => {
  const asked = [];
  const { loadFilePlaylists } = pick(['loadFilePlaylists'], {
    lib: {}, apiSafe: x => x, libFolders: () => ['/music'],
    window: { pywebview: { api: { get_file_playlists: async f => { asked.push(f); return { status: 'ok' }; } } } },
  });
  await loadFilePlaylists();
  assert.deepEqual(asked, [['/music']]);
});
