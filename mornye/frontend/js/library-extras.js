// js/library-extras.js — the Library's playlists read from M3U files, and the
// search of the lyrics' words.
// Part of the app script: see the note at the top of app.js.

// ── Playlists from M3U files (api_mixins/file_playlists.py) ─────────────────
// Read-only and kept apart from lib.playlists, so nothing that changes a
// playlist (pickers, pins, sync, the editor) ever sees them.
lib.filePlaylists = [];

async function loadFilePlaylists() {
  const res = await apiSafe(window.pywebview?.api?.get_file_playlists?.(libFolders()));
  if (res?.status === 'ok') lib.filePlaylists = res.playlists || [];
}

async function refreshFilePlaylists() {
  await loadFilePlaylists();
  renderSidebarPlaylists();
  filterPlayerLibrary(true);
}

// As playlists the pages can show: their songs as the library knows them.
function libFilePlaylists() {
  if (!lib.filePlaylists?.length) return [];
  const known = new Map(lib.items.map(t => [t.path, t]));
  return lib.filePlaylists.map(p => ({
    ...p, file: true, cover: '', description: '',
    tracks: p.paths.map(path => known.get(path)
      || { path, title: path.split(/[\\/]/).pop().replace(/\.[^.]+$/, ''), artist: '', album: '' }),
  }));
}

function libAllPlaylists() { return [...lib.playlists, ...libFilePlaylists()]; }

function libPlaylistById(id) {
  return lib.playlists.find(p => p.id === id) || libFilePlaylists().find(p => p.id === id);
}

async function saveFilePlaylist(id) {
  const playlist = libPlaylistById(id);
  if (!playlist?.file) return;
  const res = await apiSafe(window.pywebview?.api?.create_player_playlist?.(playlist.name, '', '', playlist.tracks));
  if (!res || res.status !== 'ok') {
    toastMgr.error(res?.error || 'Could not save the playlist.');
    return;
  }
  await refreshPlayerPlaylists(res.playlist.id);
  openPlayerPlaylist(res.playlist.id);
  toastMgr.success(`Playlist created with ${plural(res.playlist.tracks.length, 'song')}.`);
}

// ── Found in the lyrics (api_mixins/upkeep.py search_library_lyrics) ────────
const libLyrics = { q: '', seq: 0, timer: 0, res: null, shown: null, tracks: [] };

// `shown`: the songs the search already matched, or null on a page without
// the group. Only the database is searched: typing never reads the files.
function libSyncLyrics(q, shown) {
  if (!shown) q = '';
  libLyrics.shown = shown;
  if (q !== libLyrics.q) {
    clearTimeout(libLyrics.timer);
    libLyrics.q = q;
    libLyrics.res = null;
    const seq = ++libLyrics.seq;
    if (q.replace(/\s+/g, '').length >= 3) libLyrics.timer = setTimeout(() => libFetchLyrics(q, seq), 300);
  }
  libDrawLyrics();
}

async function libFetchLyrics(q, seq) {
  const res = await apiSafe(window.pywebview?.api?.search_library_lyrics?.(q));
  if (seq !== libLyrics.seq || res?.status !== 'ok') return;  // an older search's answer
  libLyrics.res = res;
  libDrawLyrics();
  renderPlayerEmptyState();
}

// Searches again, after a check read more songs.
function libLyricsReset() {
  if (!libLyrics.q) return;
  libLyrics.q = '';
  filterPlayerLibrary(true);
}

// Enough songs not read yet to be worth saying.
function libLyricsUnread(res) {
  const unread = res?.unread || 0;
  return unread >= 20 || unread * 10 > (res?.total || 0) ? unread : 0;
}

function libLyricsShown() {
  return !!(libLyrics.tracks.length || libLyricsUnread(libLyrics.res));
}

function libLyricsHtml(tracks, lines, unread) {
  const rows = tracks.map((t, i) => `<button type="button" class="pl-lyric" data-lyric="${i}">
      <span class="pl-lyric-t">${escHtml([t.title, t.artist].filter(Boolean).join(' — '))}</span>
      <span class="pl-lyric-line">${escHtml(lines[i])}</span>
    </button>`).join('');
  const note = unread ? `<div class="pl-lyrics-unread">
      <span>The lyrics of ${escHtml(plural(unread, 'song'))} have not been read yet.</span>
      <button type="button" class="act-btn secondary" data-lyrics-read>Read them</button>
    </div>` : '';
  return (rows || note) ? `<h3 class="pl-sec-title">Found in the lyrics</h3>${rows}${note}` : '';
}

function libDrawLyrics() {
  const box = $('player-lyrics');
  if (!box) return;
  const known = new Map(libLyrics.res ? lib.items.map(t => [t.path, t]) : []);
  const skip = new Set(libLyrics.res ? (libLyrics.shown || []).map(t => t.path) : []);
  const found = (libLyrics.res?.matches || []).filter(m => known.has(m.path) && !skip.has(m.path));
  libLyrics.tracks = found.map(m => known.get(m.path));
  const html = libLyricsHtml(libLyrics.tracks, found.map(m => m.line), libLyricsUnread(libLyrics.res));
  box.innerHTML = html;
  box.classList.toggle('hidden', !html);
}

async function libReadLyrics() {
  const res = await apiSafe(window.pywebview?.api?.start_upkeep_check?.());
  if (res?.status === 'ok') toastMgr.info('Reading your songs. Upkeep shows the progress.');
  else toastMgr.error(res?.error || 'The check could not be started.');
}

$('player-lyrics')?.addEventListener('click', e => {
  if (e.target.closest('[data-lyrics-read]')) { libReadLyrics(); return; }
  const row = e.target.closest('[data-lyric]');
  if (!row) return;
  if (!playerOff()) { startPlayback(libQueueItems(libLyrics.tracks), Number(row.dataset.lyric), false, false); return; }
  e.stopPropagation();
  const track = libLyrics.tracks[Number(row.dataset.lyric)];
  if (track) openActionMenu(row, trackMenuItems(track));
});
