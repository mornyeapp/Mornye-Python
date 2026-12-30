// The bulk tag dialog and what follows a run (js/bulk-tags.js).
import test from 'node:test';
import assert from 'node:assert/strict';
import vm from 'node:vm';
import { source } from './load.mjs';

function page(globals = {}) {
  const els = {};
  const $ = (id) => (els[id] ??= { value: '', dataset: {}, placeholder: '' });
  const ctx = vm.createContext({ window: {}, $, upkeepSongs: String, upkeepNumber: String, ...globals });
  vm.runInContext(source('js/bulk-tags.js'), ctx);
  return { $, ctx, run: (code) => vm.runInContext(code, ctx) };
}

function dialog() {
  const songs = [{ path: 'a', row: { album: 'X', year: '2001' } }, { path: 'b', row: { album: 'Y', year: '2001' } }];
  const boxes = songs.map((s, i) => ({ checked: true, dataset: { song: String(i) } }));
  const clears = {};
  const p = page({ document: { querySelectorAll: () => boxes, querySelector: (q) => (clears[q] ??= { checked: false }) } });
  p.ctx.songs = songs;
  p.run('bulkTagState = { songs, cover: "" }; updateBulkTags()');
  return { ...p, boxes };
}

test('a typed value survives ticking and unticking songs', () => {
  const { $, boxes, run } = dialog();
  $('bulktag-ALBUM').value = 'X';
  boxes[1].checked = false;
  run('updateBulkTags()');
  boxes[1].checked = true;
  run('updateBulkTags()');
  assert.equal($('bulktag-ALBUM').value, 'X');
});

test('the year is only a hint: a full date may differ, so any typed one is sent', () => {
  const { $ } = dialog();
  assert.equal($('bulktag-DATE').value, '');
  assert.equal($('bulktag-DATE').dataset.was, '');
  assert.equal($('bulktag-DATE').placeholder, 'Leave unchanged (2001)');
});

test('the end of one run leaves the toast of another alone', () => {
  const dismissed = [];
  let made = 0;
  const p = page({
    document: { getElementById: () => null },
    toastMgr: { loading: () => `t${++made}`, dismiss: (id) => dismissed.push(id), info: () => 'i' },
  });
  p.run('window.app_bulk_tags_progress({ running: true, run: 1 })');
  p.run('window.app_bulk_tags_progress({ running: true, run: 2 })');
  p.run('window.app_bulk_tags_progress({ running: false, run: 1 })');
  assert.deepEqual(dismissed, ['t1']);
});

test('the open album page follows its new name', () => {
  const lib = { album: 'old', items: [{ path: 'a', album: 'old' }, { path: 'b', album: 'old' }] };
  const p = page({
    lib, libThumbCache: new Map(), libItem: (t) => t, libAlbumKey: (t) => t.album,
    filterPlayerLibrary: () => {}, linkPlaylistTracksToLibrary: () => {},
  });
  p.run('bulkTagRows([{ path: "a", album: "new" }])');
  assert.equal(lib.album, 'old'); // one song stayed: so does the page
  p.run('bulkTagRows([{ path: "a", album: "old" }])');
  p.run('bulkTagRows([{ path: "a", album: "new" }, { path: "b", album: "new" }])');
  assert.equal(lib.album, 'new');
});
