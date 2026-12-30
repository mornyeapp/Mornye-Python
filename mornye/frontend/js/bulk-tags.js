// ── Tags for several songs (api_mixins/bulk_tags.py) ────────────────────────
// bulk_tags.MAX_WRITTEN: what one run writes.
const BULK_TAGS_MAX = 500;
// The fields, and what a library row holds of each. Composer and copyright
// are not in the rows, and reading hundreds of files for them would be slow.
// Of the date they hold the year only: a hint, not the value.
const BULK_TAG_FIELDS = [
  ['ARTIST', 'artist'], ['ALBUM', 'album'], ['ALBUMARTIST', 'album_artist'],
  ['DATE', ''], ['GENRE', 'genre'], ['COMPOSER', ''], ['COPYRIGHT', ''],
];
let bulkTagState = null;
// run -> its progress toast.
const bulkTagToasts = new Map();

// What a field of the dialog starts with, for the rows of the ticked songs.
function bulkTagShared(rows, prop) {
  if (!prop || !rows.length || rows.some(r => !r)) return { value: '', placeholder: 'Leave unchanged' };
  const values = new Set(rows.map(r => String(r[prop] || '')));
  return values.size > 1 ? { value: '', placeholder: 'Mixed' }
    : { value: [...values][0], placeholder: 'Leave unchanged' };
}

// Only what the user changed is sent: null removes a field, and an empty or
// untouched box says nothing about it.
function bulkTagEdits(fields) {
  const edits = {};
  for (const { key, value, was, clear } of fields) {
    const text = String(value || '').trim();
    if (clear) edits[key] = null;
    else if (text && text !== was) edits[key] = text;
  }
  return edits;
}

function bulkTagFieldsHtml() {
  return BULK_TAG_FIELDS.map(([key]) => `
    <div>
      <label class="u-fs-12 u-c-muted" for="bulktag-${key}">${escHtml(TAG_LABELS[key] || key)}</label>
      <input class="u-w-100pct u-mt-3" type="text" id="bulktag-${key}" data-tag="${key}">
      <label class="u-fs-12 u-c-muted"><input type="checkbox" data-clear="${key}" data-onchange="updateBulkTags()"> Clear</label>
    </div>`).join('');
}

function bulkTagSongsHtml(songs) {
  return songs.map((s, i) => `<div><label class="u-fs-12"><input type="checkbox" data-song="${i}" checked data-onchange="updateBulkTags()"> ${escHtml(s.title)} <span class="u-c-muted">${escHtml(s.path.split(/[\\/]/).pop())}</span></label></div>`).join('');
}

function openBulkTags(tracks) {
  const writable = new Set(bulkLyricsPaths(tracks.map(t => t.path)));
  const rows = new Map(lib.items.map(t => [t.path, t]));
  const songs = [...writable].map(path => {
    const row = rows.get(path);
    return { path, row, title: row?.title || tracks.find(t => t.path === path)?.title || path };
  });
  if (!songs.length) { toastMgr.info('None of these songs can have its tags edited.'); return; }
  bulkTagState = { songs, cover: '' };
  $('bulktag-fields').innerHTML = bulkTagFieldsHtml();
  $('bulktag-songs').innerHTML = bulkTagSongsHtml(songs);
  clearBulkTagCover();
  updateBulkTags();
  $('bulktag-modal').classList.remove('hidden');
}

function closeBulkTags() { $('bulktag-modal').classList.add('hidden'); bulkTagState = null; }

function bulkTagTicked() {
  return [...document.querySelectorAll('#bulktag-songs [data-song]')]
    .filter(box => box.checked).map(box => bulkTagState.songs[Number(box.dataset.song)]);
}

// After a tick or a Clear: the boxes the user has not typed in follow the
// ticked songs. One that differs from what was filled in was typed in, and
// is the user's from then on.
function updateBulkTags() {
  if (!bulkTagState) return;
  const ticked = bulkTagTicked();
  for (const [key, prop] of BULK_TAG_FIELDS) {
    const input = $(`bulktag-${key}`);
    const rows = ticked.map(s => s.row);
    const { value, placeholder } = bulkTagShared(rows, prop);
    const year = key === 'DATE' ? bulkTagShared(rows, 'year').value : '';
    if (input.value !== (input.dataset.filled || '')) input.dataset.typed = '1';
    if (!input.dataset.typed) input.value = input.dataset.filled = value;
    input.dataset.was = value;
    input.placeholder = year ? `${placeholder} (${year})` : placeholder;
    input.disabled = document.querySelector(`#bulktag-fields [data-clear="${key}"]`).checked;
  }
  const btn = $('bulktag-save-btn');
  btn.textContent = `Edit ${upkeepSongs(ticked.length)}`;
  btn.disabled = !ticked.length;
  $('bulktag-note').textContent = ticked.length > BULK_TAGS_MAX
    ? `One run changes ${BULK_TAGS_MAX} songs at most; run it again for the rest.` : '';
}

function pickBulkTagCover(input) {
  const file = input.files && input.files[0];
  if (!file || !bulkTagState) return;
  const reader = new FileReader();
  reader.onload = () => {
    if (!bulkTagState) return;
    bulkTagState.cover = reader.result;
    $('bulktag-cover').src = reader.result;
    $('bulktag-cover').style.visibility = 'visible';
  };
  reader.readAsDataURL(file);
  input.value = '';
}

function clearBulkTagCover() {
  if (bulkTagState) bulkTagState.cover = '';
  $('bulktag-cover').removeAttribute('src');
  $('bulktag-cover').style.visibility = 'hidden';
}

// The song loaded in this page's player, whose file is not written.
function bulkTagPlaying() {
  return (playerEngine.hasSource && playerQueue[playerIndex]?.path) || '';
}

async function saveBulkTags() {
  if (!bulkTagState) return;
  const paths = bulkTagTicked().map(s => s.path);
  const edits = bulkTagEdits(BULK_TAG_FIELDS.map(([key]) => ({
    key, value: $(`bulktag-${key}`).value, was: $(`bulktag-${key}`).dataset.was,
    clear: document.querySelector(`#bulktag-fields [data-clear="${key}"]`).checked,
  })));
  if (!paths.length || (!Object.keys(edits).length && !bulkTagState.cover)) { toastMgr.info('Nothing to change.'); return; }
  const res = await apiSafe(window.pywebview?.api?.start_bulk_tag_edit?.(paths, edits, bulkTagState.cover, bulkTagPlaying()));
  if (res?.status !== 'ok') toastMgr.error(res?.error || 'The tags could not be edited.');
  else if (!res.started) toastMgr.info('Tags are already being edited.');
  else closeBulkTags();
}

async function undoBulkTags(ids) {
  const res = await apiSafe(window.pywebview?.api?.start_bulk_tag_undo?.(ids, bulkTagPlaying()));
  if (res?.status !== 'ok') toastMgr.error(res?.error || 'The changes could not be undone.');
  else if (!res.started) toastMgr.info('Tags are already being edited.');
  return !!res?.started;
}

function bulkTagSummary({ written = 0, unchanged = 0, skipped = 0, failed = 0, failed_names: names = [], left = 0, cancelled, undo, playing_skipped: playing }) {
  const head = `${undo ? 'Undo' : 'Tag edit'} ${cancelled ? 'stopped' : 'done'}: ${upkeepNumber(written)} ${undo ? 'restored' : 'changed'}`;
  const counts = [head,
    unchanged ? `${upkeepNumber(unchanged)} unchanged` : '', skipped ? `${upkeepNumber(skipped)} skipped` : '',
    failed ? `${upkeepNumber(failed)} failed (${names.slice(0, 3).join(', ')}${names.length > 3 ? ', …' : ''})` : '',
    left ? `${upkeepNumber(left)} not reached` : ''].filter(Boolean).join(', ') + '.';
  return playing ? `${counts} The song playing now was left alone.` : counts;
}

// The library shows the rows the run read again, without a rescan.
function bulkTagRows(rows) {
  if (!rows.length) return;
  const fresh = new Map(rows.map(r => [r.path, r]));
  const open = lib.album ? lib.items.filter(t => libAlbumKey(t) === lib.album).map(t => t.path) : [];
  for (const key of [...libThumbCache.keys()]) if (fresh.has(key.split('\u0000')[0])) libThumbCache.delete(key);
  lib.items = lib.items.map(t => fresh.has(t.path) ? { ...t, ...libItem(fresh.get(t.path)) } : t);
  // The open album page follows when all its songs went the same way.
  const keys = new Set(lib.items.filter(t => open.includes(t.path)).map(libAlbumKey));
  if (keys.size === 1) lib.album = [...keys][0];
  filterPlayerLibrary(true);
  linkPlaylistTracksToLibrary();
}

window.app_bulk_tags_progress = function (p) {
  if (p?.running) {
    const text = `${p.undo ? 'Undoing' : 'Editing tags'}: ${upkeepNumber(p.done)} of ${upkeepNumber(p.total)}`;
    const shown = document.getElementById(bulkTagToasts.get(p.run))?.querySelector('.toast-message');
    if (shown) shown.textContent = text;
    else bulkTagToasts.set(p.run, toastMgr.loading(text, {
      action: { label: 'Cancel', onClick: () => apiSafe(window.pywebview?.api?.cancel_bulk_tag_edit?.()) },
    }));
    return;
  }
  toastMgr.dismiss(bulkTagToasts.get(p?.run));
  bulkTagToasts.delete(p?.run);
  bulkTagRows(p?.rows || []);
  const ids = p?.ids || [];
  if (!ids.length) { toastMgr.info(bulkTagSummary(p || {})); return; }
  const done = toastMgr.info(bulkTagSummary(p), {
    duration: 0,
    // It stays when the undo could not start: nothing else holds the ids.
    action: { label: 'Undo all', onClick: async () => { if (await undoBulkTags(ids)) toastMgr.dismiss(done); } },
  });
};
