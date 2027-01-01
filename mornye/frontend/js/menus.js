// js/menus.js — action menus ("…" and "+") and local auto-fix.
// Part of the app script: see the note at the top of app.js.

// ── Action menus ("…" and "+") ──────────────────────────────────────────────
// One small popover for every "…" button (a song, an album, a playlist, an
// artist, Now Playing) and for a song's "+" (straight to the playlist list).
// Items: { label, action, disabled, danger, keep } or '-' for a rule; an
// item with `submenu` (a function returning items) swaps the menu's content
// for that list, with a Back row on top.
let actionMenu = null;

function closeActionMenu() {
  if (!actionMenu) return;
  actionMenu.el.remove();
  document.removeEventListener('pointerdown', actionMenu.onDown, true);
  document.removeEventListener('keydown', actionMenu.onKey, true);
  window.removeEventListener('resize', closeActionMenu);
  actionMenu.anchor?.setAttribute('aria-expanded', 'false');
  const anchor = actionMenu.anchor;
  actionMenu = null;
  if (anchor && document.contains(anchor)) anchor.focus({ preventScroll: true });
}

// `at` ({ x, y }) opens the menu at that point (a right click) instead of
// under the anchor.
// With the player off a menu offers nothing that plays (items marked `play`),
// and no separator is left without something on each side.
function playerMenuItems(list) {
  if (!playerOff()) return list;
  const kept = list.filter(i => !i?.play);
  return kept.filter((item, i) => item !== '-' || (i > 0 && i < kept.length - 1 && kept[i - 1] !== '-'));
}

function openActionMenu(anchor, items, title = '', at = null) {
  if (actionMenu?.anchor === anchor) { closeActionMenu(); return; }
  closeActionMenu();
  const el = document.createElement('div');
  el.className = 'action-menu';
  el.setAttribute('role', 'menu');
  // Inside Now Playing the menu takes the view's light ink.
  if (anchor.closest('#np-view')) el.classList.add('on-media');
  document.body.appendChild(el);
  const stack = [];
  const render = (list, heading) => {
    el.innerHTML = '';
    if (stack.length) {
      const back = document.createElement('button');
      back.type = 'button';
      back.className = 'am-item am-back';
      back.setAttribute('role', 'menuitem');
      back.textContent = heading || 'Back';
      back.addEventListener('click', () => { const prev = stack.pop(); render(prev.list, prev.heading); });
      el.appendChild(back);
      el.appendChild(Object.assign(document.createElement('div'), { className: 'am-sep' }));
    } else if (heading) {
      el.appendChild(Object.assign(document.createElement('div'), { className: 'am-title', textContent: heading }));
    }
    for (const item of playerMenuItems(list)) {
      if (item === '-') { el.appendChild(Object.assign(document.createElement('div'), { className: 'am-sep' })); continue; }
      if (item.note) { el.appendChild(Object.assign(document.createElement('div'), { className: 'am-note', textContent: item.note })); continue; }
      const b = document.createElement('button');
      b.type = 'button';
      b.className = 'am-item' + (item.danger ? ' danger' : '') + (item.submenu ? ' has-sub' : '');
      b.setAttribute('role', 'menuitem');
      b.textContent = item.label;
      b.disabled = !!item.disabled;
      b.addEventListener('click', async () => {
        if (item.submenu) {
          // A submenu that asks the network (Share → Copy Link) says so.
          b.disabled = true;
          b.setAttribute('aria-busy', 'true');
          const waiting = setTimeout(() => { b.textContent = `${item.label} — looking up…`; }, 250);
          let sub;
          try { sub = await item.submenu(); }
          finally { clearTimeout(waiting); b.disabled = false; b.removeAttribute('aria-busy'); b.textContent = item.label; }
          if (!actionMenu || actionMenu.el !== el) return; // closed meanwhile
          stack.push({ list, heading });
          render(sub, item.label);
          return;
        }
        if (!item.keep) closeActionMenu();
        try { await item.action?.(); } catch (e) { toastMgr.error(e?.message || 'That did not work.'); }
      });
      el.appendChild(b);
    }
    place();
    el.querySelector('.am-item:not(:disabled)')?.focus({ preventScroll: true });
  };
  const place = () => {
    // All in viewport pixels, then divided by the body's CSS zoom: the menu
    // lives in <body>, so its left/top are scaled by that zoom again.
    const z = cssPageZoom();
    const r = at ? { left: at.x, right: at.x, top: at.y, bottom: at.y } : anchor.getBoundingClientRect();
    const box = el.getBoundingClientRect();
    const w = box.width, h = box.height;
    const vw = window.innerWidth, vh = window.innerHeight;
    let left, top;
    if (at) {
      left = Math.min(vw - w - 8, Math.max(8, at.x));
      top = Math.min(vh - h - 8, Math.max(8, at.y));
    } else {
      left = Math.min(vw - w - 8, Math.max(8, r.right - w));
      top = r.bottom + 6;
      if (top + h > vh - 8) top = Math.max(8, r.top - h - 6);
    }
    el.style.left = `${Math.max(8, left) / z}px`;
    el.style.top = `${Math.max(8, top) / z}px`;
  };
  const onDown = e => { if (!el.contains(e.target) && !anchor.contains(e.target)) closeActionMenu(); };
  const onKey = e => {
    if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); closeActionMenu(); return; }
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
      e.preventDefault();
      const all = [...el.querySelectorAll('.am-item:not(:disabled)')];
      const at = all.indexOf(document.activeElement);
      const next = all[(at + (e.key === 'ArrowDown' ? 1 : -1) + all.length) % all.length];
      next?.focus();
    }
  };
  actionMenu = { el, anchor, onDown, onKey };
  anchor.setAttribute('aria-expanded', 'true');
  document.addEventListener('pointerdown', onDown, true);
  document.addEventListener('keydown', onKey, true);
  window.addEventListener('resize', closeActionMenu);
  render(items, title);
}

// ── Right click in a text field: Cut, Copy, Paste, Select All ──────────────
// The desktop window (pywebview) removes the web view's own context menu
// outside debug mode, so a right click in a field did nothing and pasting a
// link meant knowing Cmd/Ctrl+V. Text fields get this small menu instead.
// Paste asks Python for the clipboard (read_clipboard in app.py); a browser
// over --web keeps its own menu, which already does all of this.
const TEXT_INPUT_TYPES = new Set(['text', 'search', 'url', 'email', 'tel', 'password', 'number', '']);

function isTextField(el) {
  if (!el || el.disabled) return false;
  if (el.tagName === 'TEXTAREA') return true;
  return el.tagName === 'INPUT' && TEXT_INPUT_TYPES.has((el.getAttribute('type') || '').toLowerCase());
}

// Inserts through execCommand so the field's undo stack and its input
// listeners (the bulk-follow count, live search) see it as typing.
function insertIntoField(field, text) {
  field.focus({ preventScroll: true });
  if (!document.execCommand('insertText', false, text)) {
    const start = field.selectionStart ?? field.value.length;
    const end = field.selectionEnd ?? start;
    field.setRangeText(text, start, end, 'end');
    field.dispatchEvent(new Event('input', { bubbles: true }));
  }
}

async function readClipboardText() {
  const api = window.pywebview?.api;
  if (api?.read_clipboard) {
    const res = await api.read_clipboard();
    if (res?.ok) return res.text || '';
  }
  return navigator.clipboard.readText();
}

function openTextFieldMenu(field, x, y) {
  const start = field.selectionStart, end = field.selectionEnd;
  // type="number" and others have no selection API; treat as nothing selected.
  const hasSelection = typeof start === 'number' && end > start;
  const selected = hasSelection ? field.value.slice(start, end) : '';
  const editable = !field.readOnly;
  const isPassword = field.type === 'password';
  const restore = () => {
    field.focus({ preventScroll: true });
    if (typeof start === 'number') field.setSelectionRange(start, end);
  };
  openActionMenu(field, [
    { label: 'Cut', disabled: !hasSelection || !editable || isPassword, action: async () => {
      await navigator.clipboard.writeText(selected);
      restore();
      insertIntoField(field, '');
    } },
    { label: 'Copy', disabled: !hasSelection || isPassword, action: async () => {
      await navigator.clipboard.writeText(selected);
      restore();
    } },
    { label: 'Paste', disabled: !editable, action: async () => {
      const text = await readClipboardText();
      restore();
      if (text) insertIntoField(field, text);
    } },
    '-',
    { label: 'Select All', disabled: !field.value, action: () => {
      field.focus({ preventScroll: true });
      field.select();
    } },
  ], '', { x, y });
}

if (!window.__MORNYE_WEB_MODE__) {
  document.addEventListener('contextmenu', e => {
    const field = e.target;
    if (!isTextField(field)) return;
    e.preventDefault();
    openTextFieldMenu(field, e.clientX, e.clientY);
  });
}

// Play Next / Add to Queue: the songs go into the running queue, right after
// the song playing or at its end; with nothing playing they start it.
function queueLibraryTracks(tracks, next) {
  if (playerOff()) return;
  const items = libQueueItems(tracks.filter(t => !libTrackMissing(t)));
  if (!items.length) { toastMgr.info('None of these songs is downloaded yet.'); return; }
  if (playerEngine.kind === 'remote') {
    // The queue is the playing device's: the songs go there.
    connectSendRemote('queue_add', { items: items.map(q => ({ path: q.path, title: q.title || '', artist: q.artist || '', album: q.album || '', duration_s: q.duration_s || 0 })), next: !!next });
    const what = items.length === 1 ? `"${items[0].title}"` : plural(items.length, 'song');
    toastMgr.success(next ? `${what} plays next.` : `${what} added to the queue.`);
    return;
  }
  if (!playerQueue.length || playerIndex < 0) { startPlayback(items, 0, false, false); return; }
  const start = playerQueue.length;
  playerQueue.push(...items);
  const added = items.map((_, i) => start + i);
  if (next) playerOrder.splice(playerPos + 1, 0, ...added);
  else playerOrder.push(...added);
  playerRefreshNext();
  connectSchedule();
  if (!$('np-queue')?.classList.contains('hidden')) npRenderQueue();
  const what = items.length === 1 ? `"${items[0].title}"` : plural(items.length, 'song');
  toastMgr.success(next ? `${what} plays next.` : `${what} added to the queue.`);
}

// Up Next → a new or existing playlist: every song of the queue, in the
// order it plays (the backend drops repeats and files that are gone).
function playerQueueTracks() {
  return playerOrder.map(i => playerQueue[i]).filter(Boolean).map(q => {
    const t = libTrackFor(q) || {};
    return { path: q.path, title: q.title || t.title || '', artist: q.artist || t.artist || '',
      album: t.album || q.album || '', duration_s: t.duration_s || q.duration_s || 0, isrc: t.isrc || '' };
  }).filter(t => t.path);
}

async function npSaveQueueAsPlaylist(btn) {
  const tracks = playerQueueTracks();
  if (!tracks.length) { toastMgr.info('The queue is empty.'); return; }
  openActionMenu(btn, await playlistPickerItems(tracks), 'Save Queue to Playlist');
}

// The playlists a song can go into, for "+" and "Add to Playlist".
async function playlistPickerItems(tracks) {
  if (!lib.playlists.length) await refreshPlayerPlaylists();
  // Smart playlists choose their own songs.
  const others = lib.playlists.filter(p => !p.smart && !(lib.tab === 'playlists' && p.id === lib.playlist));
  const items = others.map(p => ({
    label: p.name,
    action: () => addTracksToPlayerPlaylist(p.id, tracks),
  }));
  if (!items.length) items.push({ note: 'No playlists yet.' });
  items.push('-', { label: 'New Playlist…', action: () => openPlayerPlaylistEditor('', tracks) });
  return items;
}

async function addTracksToPlayerPlaylist(id, tracks) {
  const playlist = lib.playlists.find(p => p.id === id);
  const res = await apiSafe(window.pywebview?.api?.add_player_playlist_tracks?.(id, tracks));
  if (!res || res.status !== 'ok') { toastMgr.error(res?.error || 'Could not add to the playlist.'); return; }
  await refreshPlayerPlaylists(lib.playlist || id);
  const what = tracks.length === 1 ? `"${tracks[0].title}"` : plural(tracks.length, 'song');
  toastMgr.success(`${what} added to ${playlist ? `"${playlist.name}"` : 'the playlist'}.`);
}

// A song as the library knows it (album, credits), from a queue entry.
function libTrackFor(item) {
  return lib.items.find(t => t.path === item?.path) || item || null;
}

function goToLibraryAlbum(track) {
  const t = libTrackFor(track);
  if (!t) return;
  const key = libAlbumKey(t);
  closeNowPlaying();
  switchView('player');
  if (libAll().albums.some(a => a.key === key)) openPlayerAlbum(key);
  else { $('player-search').value = t.album || t.title || ''; setPlayerTab('songs'); }
}

// A song file whose tags can be written: not a phone's, not a CUE sheet's
// track (its tags are the sheet's lines, not the file's).
function libTagsEditable(path) {
  const p = String(path || '');
  return !!p && !p.startsWith('phone://') && !/\.cue#track-\d+$/i.test(p);
}

function revealLabel() {
  const os = navigator.userAgent || '';
  return /Mac/.test(os) ? 'Show in Finder' : /Win/.test(os) ? 'Show in Explorer' : 'Show in Folder';
}

async function revealLibraryFile(path) {
  const res = await apiSafe(window.pywebview?.api?.reveal_in_folder?.(path));
  if (!res?.ok) toastMgr.error(res?.error || 'Could not show the file.');
}

// "Show in Finder" for a folder on this computer (not a share's URL), or
// nothing where the file manager cannot be reached (the web interface).
function revealFolderItem(folder) {
  if (!folder || /^[a-z][a-z0-9+.-]*:\/\//i.test(folder) || !window.pywebview?.api?.reveal_in_folder) return null;
  return { label: revealLabel(), action: () => revealLibraryFile(folder) };
}

async function copyTrackText(t) {
  const text = [t.title, t.artist].filter(Boolean).join(' — ');
  try { await navigator.clipboard.writeText(text); toastMgr.success('Copied.'); }
  catch (e) { toastMgr.error('Could not copy.'); }
}

// Share: the song's name, or its link on a service it is on (looked up by
// ISRC, else by title and artist: api track_share_links).
const SHARE_PLATFORMS = { spotify: 'Spotify', appleMusic: 'Apple Music', tidal: 'TIDAL', qobuz: 'Qobuz',
  deezer: 'Deezer', amazonMusic: 'Amazon Music', youtubeMusic: 'YouTube Music', youtube: 'YouTube', soundcloud: 'SoundCloud' };

function shareMenuItems(t) {
  return [
    { label: 'Copy Name', action: () => copyTrackText(t) },
    { label: 'Copy Link', submenu: () => shareLinkItems(t) },
  ];
}

async function shareLinkItems(t) {
  const api = window.pywebview?.api;
  let res = null;
  try { res = await api?.track_share_links?.(t.title || '', t.artist || '', t.isrc || ''); } catch (e) { res = null; }
  const links = res?.status === 'ok' ? res.links : {};
  const items = Object.keys(SHARE_PLATFORMS).filter(k => links[k]).map(k => ({
    label: SHARE_PLATFORMS[k],
    action: async () => { if (await copyText(links[k])) toastMgr.success(`${SHARE_PLATFORMS[k]} link copied.`); else toastMgr.error('Could not copy.'); },
  }));
  return items.length ? items : [{ note: res?.error || 'This song was not found on any service.' }];
}

// Share on an album page: its name, or its link on a service it is on
// (api album_share_links: found by title and artist).
function albumShareItems(album) {
  const name = [album.title, album.artist].filter(Boolean).join(' — ');
  return [
    { label: 'Copy Name', action: async () => { if (await copyText(name)) toastMgr.success('Copied.'); else toastMgr.error('Could not copy.'); } },
    { label: 'Copy Link', submenu: () => albumShareLinkItems(album) },
  ];
}

async function albumShareLinkItems(album) {
  let res = null;
  try { res = await window.pywebview?.api?.album_share_links?.(album.title || '', album.artist || ''); } catch (e) { res = null; }
  const links = res?.status === 'ok' ? res.links : {};
  const items = Object.keys(SHARE_PLATFORMS).filter(k => links[k]).map(k => ({
    label: SHARE_PLATFORMS[k],
    action: async () => { if (await copyText(links[k])) toastMgr.success(`${SHARE_PLATFORMS[k]} link copied.`); else toastMgr.error('Could not copy.'); },
  }));
  return items.length ? items : [{ note: res?.error || 'This album was not found on any service.' }];
}

// A playlist as text: its name, then one "Title — Artist" line per song.
function playlistShareText(playlist) {
  const lines = (playlist?.tracks || []).map(t => [t.title, t.artist].filter(Boolean).join(' — ')).filter(Boolean);
  return [playlist?.name || 'Playlist', ...lines].join('\n');
}

// Share on a playlist page: its name, its songs as text, the link of the
// playlist it follows, an M3U8 file.
function playlistShareItems(playlist) {
  const copy = (text, done) => async () => { if (await copyText(text)) toastMgr.success(done); else toastMgr.error('Could not copy.'); };
  const items = [
    { label: 'Copy Name', action: copy(playlist.name || '', 'Copied.') },
    { label: 'Copy Song List', disabled: !playlist.tracks?.length, action: copy(playlistShareText(playlist), 'Song list copied.') },
  ];
  if (/^https:\/\//.test(playlist.source_url || '')) items.push({ label: 'Copy Original Link', action: copy(playlist.source_url, 'Link copied.') });
  items.push('-', { label: 'Export M3U8…', action: () => exportPlayerPlaylist(playlist.id) });
  return items;
}

// The Share button of an album or a playlist page.
function groupShareItems(kind, key) {
  if (kind === 'album') {
    const album = libAll().albums.find(a => a.key === key);
    return album ? albumShareItems(album) : [];
  }
  const playlist = lib.playlists.find(p => p.id === key);
  return playlist ? playlistShareItems(playlist) : [];
}

// What a song's "…" offers. ctx: { playlistIndex } for a row of the open
// playlist, { nowPlaying: true } in Now Playing.
function trackMenuItems(track, ctx = {}) {
  const t = libTrackFor(track);
  const playable = !libTrackMissing(t);
  const items = [
    { label: 'Play Next', disabled: !playable, play: true, action: () => queueLibraryTracks([t], true) },
    { label: 'Add to Queue', disabled: !playable, play: true, action: () => queueLibraryTracks([t], false) },
    { label: 'Add to Playlist', submenu: () => playlistPickerItems([t]) },
  ];
  if (playable) {
    const fav = isPlayerFavorite(t.path);
    items.push({ label: fav ? 'Remove from Favorites' : 'Add to Favorites', action: () => setPlayerFavorite([t], !fav) });
  }
  items.push('-');
  if (t.album) items.push({ label: 'Go to Album', action: () => goToLibraryAlbum(t) });
  const names = (t.artist_names && t.artist_names.length ? t.artist_names : artistNames(t.artist || '')).slice(0, 3);
  for (const name of names) items.push({ label: names.length > 1 ? `Go to ${name}` : 'Go to Artist', action: () => npGoArtist(name) });
  if (ctx.playlistIndex != null) {
    const i = Number(ctx.playlistIndex);
    if (!playable && lib.playlist) items.push('-', { label: 'Download', action: () => downloadPlayerPlaylistTracks(lib.playlist, [track]) });
    // A smart playlist's songs follow its rules, not a hand-made order.
    if (!libOpenPlaylistIsSmart()) items.push('-',
      { label: 'Move Up', disabled: i === 0 || lib.playlistFiltered, action: () => reorderPlayerPlaylistTrack(i, -1) },
      { label: 'Move Down', disabled: i >= lib.view.length - 1 || lib.playlistFiltered, action: () => reorderPlayerPlaylistTrack(i, 1) },
      { label: 'Remove from Playlist', danger: true, action: () => removePlayerPlaylistTrack(i) });
  }
  items.push('-');
  if (playable && libTagsEditable(t.path) && window.pywebview?.api?.save_file_tags) {
    items.push({ label: 'Edit Tags…', action: () => openLibraryTagEditor(t.path) });
  }
  if (playable && window.pywebview?.api?.reveal_in_folder) items.push({ label: revealLabel(), action: () => revealLibraryFile(t.path) });
  if (String(t.path || '').startsWith('phone://') && window.pywebview?.api?.delete_phone_song) {
    items.push({ label: 'Delete from Phone…', danger: true, action: () => deletePhoneLibrarySong(t) });
  }
  items.push(...linkSendItems([t]), ...deviceCopyItems([t]));
  items.push({ label: 'Share', submenu: () => shareMenuItems(t) });
  // Pin to Home: the song's genre and folder (they have no page of their
  // own to pin from).
  const pinItems = [];
  const genre = String(t.genre || '').split(/[;,/]/)[0].trim();
  const folder = playable ? homeFolderOf(t.path) : '';
  const pinChoice = (pin, what) => {
    const item = homePinMenuItem(pin);
    return { ...item, label: `${item.label.startsWith('Unpin') ? 'Unpin ' : ''}${what}: ${pin.title}` };
  };
  if (genre) pinItems.push(pinChoice({ kind: 'genre', id: homeGenreKey(genre), title: genre, subtitle: 'Genre', cover_path: t.path }, 'Genre'));
  if (folder) pinItems.push(pinChoice({ kind: 'folder', id: folder, title: folder.split(/[\\/]/).pop() || folder, subtitle: folder, cover_path: t.path }, 'Folder'));
  // With the player off a genre or folder pin opens nothing: only Unpin.
  const pins = playerOff() ? pinItems.filter(i => i.label.startsWith('Unpin')) : pinItems;
  if (pins.length) items.push({ label: 'Pin to Home', submenu: () => pins });
  if (ctx.nowPlaying) items.push({ label: 'Playback Statistics', action: () => openPlayerStats() });
  return items;
}

// A group's "…": the album page, a playlist page, an artist page.
function groupMenuItems(kind, key) {
  if (kind === 'album') {
    const album = libAll().albums.find(a => a.key === key);
    const tracks = album?.tracks || [];
    const owners = album ? libAlbumArtistNames(album) : [];
    const items = [
      { label: 'Play Next', play: true, action: () => queueLibraryTracks(tracks, true) },
      { label: 'Add to Queue', play: true, action: () => queueLibraryTracks(tracks, false) },
      { label: 'Add to Playlist', submenu: () => playlistPickerItems(tracks) },
      '-',
    ];
    const playable = tracks.filter(t => !libTrackMissing(t));
    if (playable.length) {
      const allFav = playable.every(t => isPlayerFavorite(t.path));
      items.splice(3, 0, { label: allFav ? 'Remove from Favorites' : 'Add to Favorites', action: () => setPlayerFavorite(playable, !allFav) });
    }
    if (playable.length && window.pywebview?.api?.start_find_lyrics) {
      items.push({ label: 'Find Lyrics', action: () => findLyricsFor(playable.map(t => t.path)) });
    }
    if (playable.length && window.pywebview?.api?.start_bulk_tag_edit) {
      items.push({ label: 'Edit Tags…', action: () => openBulkTags(playable) });
    }
    items.push(...linkSendItems(tracks), ...deviceCopyItems(tracks));
    owners.slice(0, 3).forEach(name => items.push({ label: owners.length > 1 ? `Go to ${name}` : 'Go to Artist', action: () => npGoArtist(name) }));
    if (libAlbumMissing(tracks) && window.pywebview?.api?.find_missing_album_songs) {
      items.push({ label: 'Download Missing Songs', action: () => downloadMissingAlbumSongs(null, tracks[0].path) });
    }
    if (tracks[0] && window.pywebview?.api?.reveal_in_folder) items.push({ label: revealLabel(), action: () => revealLibraryFile(tracks[0].path) });
    if (album) items.push({ label: 'Share', submenu: () => albumShareItems(album) });
    if (album) items.push('-', homePinMenuItem({ kind: 'album', id: album.key, title: album.title, subtitle: album.artist, cover_path: tracks[0]?.path || '' }));
    return items;
  }
  if (kind === 'playlist') {
    const playlist = libPlaylistById(key);
    const tracks = playlist?.tracks || [];
    // Read from an M3U file: nothing that would change it.
    if (playlist?.file) return [
      { label: 'Play Next', play: true, action: () => queueLibraryTracks(tracks, true) },
      { label: 'Add to Queue', play: true, action: () => queueLibraryTracks(tracks, false) },
      { label: 'Add to Another Playlist', submenu: () => playlistPickerItems(tracks) },
      { label: 'Save as Playlist', action: () => saveFilePlaylist(key) },
    ];
    return [
      { label: 'Play Next', play: true, action: () => queueLibraryTracks(tracks, true) },
      { label: 'Add to Queue', play: true, action: () => queueLibraryTracks(tracks, false) },
      { label: 'Add to Another Playlist', submenu: () => playlistPickerItems(tracks.filter(t => !libTrackMissing(t))) },
      '-',
      { label: 'Edit Playlist…', action: () => openPlayerPlaylistEditor(key) },
      ...(tracks.some(t => !libTrackMissing(t)) && window.pywebview?.api?.start_find_lyrics
        ? [{ label: 'Find Lyrics', action: () => findLyricsFor(tracks.filter(t => !libTrackMissing(t)).map(t => t.path)) }] : []),
      ...(tracks.some(t => !libTrackMissing(t)) && window.pywebview?.api?.start_bulk_tag_edit
        ? [{ label: 'Edit Tags…', action: () => openBulkTags(tracks.filter(t => !libTrackMissing(t))) }] : []),
      ...(playlist ? [homePinMenuItem({ kind: 'playlist', id: key, title: playlist.name, subtitle: 'Playlist', cover_path: tracks.find(t => !libTrackMissing(t))?.path || '' })] : []),
      ...(playlist ? [{ label: 'Share', submenu: () => playlistShareItems(playlist) }] : []),
      { label: 'Export M3U8…', action: () => exportPlayerPlaylist(key) },
      ...linkSendItems(tracks), ...deviceCopyItems(tracks, key),
      ...(tracks.some(libTrackMissing) && window.pywebview?.api?.download_player_playlist_tracks ? [{ label: 'Download Missing Songs', action: () => downloadPlayerPlaylistTracks(key) }] : []),
      ...(playlist?.source_url ? [{ label: 'Check for New Songs', action: () => syncFollowedPlaylists([key]) }] : []),
      '-',
      { label: 'Delete Playlist…', danger: true, action: () => deletePlayerPlaylist(key) },
    ];
  }
  const tracks = libArtistTracks(key);
  const artist = libAll().artists.find(a => a.key === key);
  return [
    { label: 'Play Next', play: true, action: () => queueLibraryTracks(tracks, true) },
    { label: 'Add to Queue', play: true, action: () => queueLibraryTracks(tracks, false) },
    { label: 'Add to Playlist', submenu: () => playlistPickerItems(tracks) },
    '-',
    { label: 'All Songs', action: () => { $('player-search').value = artist?.name || ''; setPlayerTab('songs'); } },
    ...(tracks.length && window.pywebview?.api?.start_find_lyrics
      ? [{ label: 'Find Lyrics', action: () => findLyricsFor(tracks.map(t => t.path)) }] : []),
    ...(tracks.length && window.pywebview?.api?.start_bulk_tag_edit
      ? [{ label: 'Edit Tags…', action: () => openBulkTags(tracks) }] : []),
    ...deviceCopyItems(tracks),
    ...(artist ? [homePinMenuItem({ kind: 'artist', id: artist.name.toLowerCase(), title: artist.name, subtitle: 'Artist', cover_path: tracks[0]?.path || '' })] : []),
  ];
}

function markPlayingRow() {
  const list = $('player-list');
  if (!list) return;
  list.querySelectorAll('.pl-row.playing').forEach(r => r.classList.remove('playing'));
  const cur = playerQueue[playerIndex];
  if (!cur) return;
  list.querySelectorAll('.pl-row').forEach(r => { if (r.dataset.p === cur.path) r.classList.add('playing'); });
  $('player-detail')?.querySelectorAll('.pl-disco-song').forEach(r => r.classList.toggle('playing', r.dataset.p === cur.path));
}

// A click (or Enter) on a song row plays it; with the player off it opens the
// song's menu, where the pointer is.
function libRowClick(e, row) {
  const i = Number(row.dataset.i);
  if (!playerOff()) { playFromLibrary(i); return; }
  e.stopPropagation();
  const track = lib.view[i];
  if (!track) return;
  const inPlaylist = lib.tab === 'playlists' && !!lib.playlist;
  openActionMenu(row, trackMenuItems(track, inPlaylist ? { playlistIndex: i } : {}), '',
    e.clientX || e.clientY ? { x: e.clientX, y: e.clientY } : null);
}

(function initPlayerList() {
  const list = $('player-list');
  if (!list) return;
  list.addEventListener('click', e => {
    const move = e.target.closest('[data-move-player-track]');
    if (move) {
      e.preventDefault();
      e.stopPropagation();
      const [index, delta] = move.dataset.movePlayerTrack.split(',');
      reorderPlayerPlaylistTrack(index, delta);
      return;
    }
    const add = e.target.closest('[data-add-player-track]');
    if (add) {
      e.preventDefault();
      e.stopPropagation();
      const track = lib.view[Number(add.dataset.addPlayerTrack)];
      if (track) playlistPickerItems([track]).then(items => openActionMenu(add, items, 'Add to Playlist'));
      return;
    }
    const menu = e.target.closest('[data-track-menu]');
    if (menu) {
      e.preventDefault();
      e.stopPropagation();
      const i = Number(menu.dataset.trackMenu);
      const track = lib.view[i];
      const inPlaylist = lib.tab === 'playlists' && !!lib.playlist;
      if (track) openActionMenu(menu, trackMenuItems(track, inPlaylist ? { playlistIndex: i } : {}));
      return;
    }
    const download = e.target.closest('[data-download-player-track]');
    if (download) {
      e.preventDefault();
      e.stopPropagation();
      const track = lib.view[Number(download.dataset.downloadPlayerTrack)];
      if (track && lib.playlist) downloadPlayerPlaylistTracks(lib.playlist, [track]);
      return;
    }
    const remove = e.target.closest('[data-remove-player-track]');
    if (remove) {
      e.preventDefault();
      e.stopPropagation();
      removePlayerPlaylistTrack(remove.dataset.removePlayerTrack);
      return;
    }
    const row = e.target.closest('.pl-row');
    if (row) libRowClick(e, row);
  });
  // A right click on a song opens its menu where the pointer is.
  list.addEventListener('contextmenu', e => {
    const row = e.target.closest('.pl-row');
    const track = row ? lib.view[Number(row.dataset.i)] : null;
    if (!track || isTextField(e.target)) return;
    e.preventDefault();
    const inPlaylist = lib.tab === 'playlists' && !!lib.playlist;
    openActionMenu(row, trackMenuItems(track, inPlaylist ? { playlistIndex: Number(row.dataset.i) } : {}), '', { x: e.clientX, y: e.clientY });
  });
  const onGroupClick = e => {
    const songs = e.target.closest('[data-artist-songs]');
    if (songs) { $('player-search').value = songs.dataset.artistSongs; setPlayerTab('songs'); return; }
    const share = e.target.closest('[data-group-share]');
    if (share) {
      e.preventDefault();
      e.stopPropagation();
      openActionMenu(share, groupShareItems(share.dataset.groupShare, share.dataset.groupKey), 'Share');
      return;
    }
    const discoMenu = e.target.closest('[data-disco-menu]');
    if (discoMenu) {
      e.preventDefault();
      e.stopPropagation();
      const t = libAll().albums.find(a => a.key === discoMenu.dataset.discoMenu)?.tracks[Number(discoMenu.dataset.n)];
      if (t) openActionMenu(discoMenu, trackMenuItems(t));
      return;
    }
    const discoSong = e.target.closest('[data-disco-song]');
    if (discoSong) {
      const tracks = libAll().albums.find(a => a.key === discoSong.dataset.discoSong)?.tracks || [];
      const album = libAll().albums.find(a => a.key === discoSong.dataset.discoSong);
      if (playerOff()) {
        const t = tracks[Number(discoSong.dataset.n) || 0];
        e.stopPropagation();
        if (t) openActionMenu(discoSong, trackMenuItems(t));
        return;
      }
      if (tracks.length) startPlayback(libQueueItems(tracks), Number(discoSong.dataset.n) || 0, false, false, { label: album.title, kind: 'album', id: album.key });
      return;
    }
    const menu = e.target.closest('[data-group-menu],[data-top-menu]');
    if (menu) {
      e.preventDefault();
      e.stopPropagation();
      if (menu.dataset.topMenu != null) {
        const t = (lib.artistTop || [])[Number(menu.dataset.topMenu)];
        if (t) openActionMenu(menu, trackMenuItems(t));
      } else {
        openActionMenu(menu, groupMenuItems(menu.dataset.groupMenu, menu.dataset.groupKey));
      }
      return;
    }
    const t = e.target.closest('[data-artist-top],[data-play-album],[data-play-artist],[data-shuffle-album],[data-shuffle-artist],[data-artist-link],[data-player-playlist],[data-play-player-playlist],[data-shuffle-player-playlist],[data-edit-player-playlist],[data-delete-player-playlist],[data-export-player-playlist],[data-sync-player-playlist],[data-download-player-playlist],[data-save-file-playlist],.pl-card,.pl-latest');
    if (!t) return;
    const d = t.dataset;
    if (d.saveFilePlaylist != null) { e.stopPropagation(); saveFilePlaylist(d.saveFilePlaylist); return; }
    if (d.editPlayerPlaylist != null) { e.stopPropagation(); openPlayerPlaylistEditor(d.editPlayerPlaylist); return; }
    if (d.deletePlayerPlaylist != null) { e.stopPropagation(); deletePlayerPlaylist(d.deletePlayerPlaylist); return; }
    if (d.exportPlayerPlaylist != null) { e.stopPropagation(); exportPlayerPlaylist(d.exportPlayerPlaylist); return; }
    if (d.syncPlayerPlaylist != null) { e.stopPropagation(); syncFollowedPlaylists([d.syncPlayerPlaylist]); return; }
    if (d.downloadPlayerPlaylist != null) { e.stopPropagation(); downloadPlayerPlaylistTracks(d.downloadPlayerPlaylist); return; }
    if (d.playPlayerPlaylist != null) {
      e.stopPropagation();
      const playlist = libPlaylistById(d.playPlayerPlaylist);
      const playable = (playlist?.tracks || []).filter(t => !libTrackMissing(t));
      if (playable.length) startPlayback(libQueueItems(playable), 0, false, false, { label: playlist.name, kind: 'playlist', id: playlist.id });
      else if (playlist) toastMgr.info('None of these songs is downloaded yet.');
      return;
    }
    if (d.shufflePlayerPlaylist != null) {
      e.stopPropagation();
      const playlist = libPlaylistById(d.shufflePlayerPlaylist);
      const playable = (playlist?.tracks || []).filter(t => !libTrackMissing(t));
      if (playable.length) startPlayback(libQueueItems(playable), 0, true, false, { label: playlist.name, kind: 'playlist', id: playlist.id });
      else if (playlist) toastMgr.info('None of these songs is downloaded yet.');
      return;
    }
    if (d.artistTop != null) {
      const top = lib.artistTop || [];
      if (playerOff()) {
        e.stopPropagation();
        if (top[Number(d.artistTop)]) openActionMenu(t, trackMenuItems(top[Number(d.artistTop)]));
        return;
      }
      if (top.length) startPlayback(libQueueItems(top), Number(d.artistTop) || 0, false, false);
      return;
    }
    if (d.playerPlaylist != null) { openPlayerPlaylist(d.playerPlaylist); return; }
    if (d.playAlbum != null) { e.stopPropagation(); playLibraryGroup('album', d.playAlbum, false); return; }
    if (d.playArtist != null) { e.stopPropagation(); playLibraryGroup('artist', d.playArtist, false); return; }
    if (d.shuffleAlbum != null) { playLibraryGroup('album', d.shuffleAlbum, true); return; }
    if (d.shuffleArtist != null) { playLibraryGroup('artist', d.shuffleArtist, true); return; }
    if (d.artistLink != null) { openPlayerArtist(d.artistLink); return; }
    if (d.album != null) { openPlayerAlbum(d.album); return; }
    if (d.artist != null) openPlayerArtist(d.artist);
  };
  $('player-grid')?.addEventListener('click', onGroupClick);
  $('player-detail')?.addEventListener('click', onGroupClick);
  // A right click on a song of an artist's album opens its menu.
  $('player-detail')?.addEventListener('contextmenu', e => {
    const row = e.target.closest('[data-disco-song]');
    const t = row && libAll().albums.find(a => a.key === row.dataset.discoSong)?.tracks[Number(row.dataset.n)];
    if (!t) return;
    e.preventDefault();
    openActionMenu(row, trackMenuItems(t), '', { x: e.clientX, y: e.clientY });
  });
  $('player-after')?.addEventListener('click', onGroupClick);
  // Scrolling the music folds the page title's subtitle and the library bar
  // away, so the list gets their room; back at the top they return. Only
  // when there is enough to scroll: a list that barely overflows would
  // un-fold itself as soon as the extra room let it fit.
  $('player-scroll')?.addEventListener('scroll', e => {
    const box = e.currentTarget;
    const view = $('view-player');
    const top = box.scrollTop;
    if (top > 40 && box.scrollHeight - box.clientHeight > 160) view.classList.add('player-compact');
    else if (top < 8) view.classList.remove('player-compact');
  }, { passive: true });
  const audio = playerEngine;
  audio.addEventListener('play', () => $('player-list').classList.remove('paused'));
  audio.addEventListener('pause', () => $('player-list').classList.add('paused'));
})();

// Every file with a match, rows on screen or not.
function toggleAllLocal(cb) {
    for (const item of localScanData) {
        if (localHasMatch(item)) localList.picked.set(item.file_path, cb.checked);
    }
    for (const row of localList.rows.values()) {
        const box = row.querySelector('.local-cb');
        if (box && !box.disabled) box.checked = cb.checked;
    }
    updateLocalSelection();
}

// Counted from the results, since only the files near the top have a row.
function updateLocalSelection() {
    let checked = 0;
    let total = 0;
    for (const item of localScanData) {
        if (!localHasMatch(item) || localList.applied.has(item.file_path)) continue;
        total += 1;
        if (localIsPicked(item)) checked += 1;
    }

    const checkAll = $('check-all-local');
    if (checkAll) {
        checkAll.checked = total > 0 && checked === total;
        checkAll.indeterminate = checked > 0 && checked < total;
    }
    
    $('local-selected-count').textContent = `${checked} file(s) selected`;
    $('btn-apply-local').disabled = checked === 0;
    const convertBtn = $('btn-convert-local');
    if (convertBtn) convertBtn.disabled = checked === 0;
    updateCensoredButton();
}

function applyLocalTags() {
    const selectedIdx = localPickedIndices();
    if (!selectedIdx.length) return;
    
    const itemsToApply = selectedIdx.map(i => {
        const entry = localScanData[i];
        return {
            file_path: entry.file_path,
            metadata: entry.candidates[0].metadata,
            backup: true // Always create .bak for safety
        };
    });
    
    setTaBtnState($('btn-apply-local'), 'loading');
    $('btn-apply-local').innerHTML = `Applying 0/${itemsToApply.length}...`;
    
    if (window.pywebview?.api) {
        window.pywebview.api.apply_local_tags(itemsToApply);
    } else {
        setTimeout(() => window.app_local_apply_finished({results: itemsToApply.map(i => ({success: true}))}), 2000);
    }
}

// Called per file during apply
window.app_local_apply_progress = function(payload) {
    const { done, total, last } = payload;
    $('btn-apply-local').innerHTML = `Applying ${done}/${total}...`;
    
    if (!last.success) {
        const name = last.file_path.split(/[\\/]/).pop();
        toastMgr.error(`Failed to tag ${name}: ${last.error}`);
    }
};

// ── Auto-fix (core/local_autofix.py) ─────────────────────────────────────
function localAutofixFolderText(state) {
  const last = Number(state?.last_run) || 0;
  const folder = state?.folder ? `${state.folder}. ` : '';
  return last
    ? `${folder}Last checked ${new Date(last * 1000).toLocaleString()}.`
    : `${folder}Scans it in the background and fixes the sure matches it finds.`;
}

function paintLocalAutofix(state) {
  const box = $('local-autofix-enabled');
  const interval = $('local-autofix-interval');
  if (!box || !interval || !state || state.status !== 'ok') return;
  box.checked = !!state.enabled;
  interval.value = String(state.interval_hours || 0);
  interval.disabled = !state.enabled;
  $('local-autofix-schedule-row')?.classList.toggle('is-off', !state.enabled);
  const folder = $('local-autofix-folder');
  if (folder) folder.textContent = localAutofixFolderText(state);
}

async function loadLocalAutofix() {
  const api = window.pywebview?.api;
  if (!api?.get_local_autofix) { $('local-autofix')?.classList.add('hidden'); return; }
  paintLocalAutofix(await apiSafe(api.get_local_autofix()));
}

async function saveLocalAutofix() {
  const api = window.pywebview?.api;
  if (!api?.set_local_autofix) return;
  const enabled = !!$('local-autofix-enabled')?.checked;
  const hours = Number($('local-autofix-interval')?.value) || 0;
  const res = await apiSafe(api.set_local_autofix(enabled, hours));
  if (res?.status !== 'ok') { toastMgr.error(res?.error || 'Could not save auto-fix.'); loadLocalAutofix(); return; }
  paintLocalAutofix(res);
}

// A scan finished with auto-fix on: its sure matches are being retagged, and
// the usual apply events (below) report the progress.
window.app_local_autofix_started = function(payload) {
  const n = Number(payload?.count) || 0;
  if (!n) return;
  toastMgr.info(`Auto-fix: retagging ${n} sure match${n === 1 ? '' : 'es'}…`);
  setTaBtnState($('btn-apply-local'), 'loading');
};

// Called when all applies are done
window.app_local_apply_finished = function(payload) {
    setTaBtnState($('btn-apply-local'), 'success');
    setTimeout(() => {
        setTaBtnState($('btn-apply-local'), 'default');
        $('btn-apply-local').innerHTML = `
          <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round"><polyline points="20 6 9 17 4 12"></polyline></svg>
          Apply Selected Tags`;
    }, 2000);
    
    const successes = payload.results.filter(r => r.success).length;
    const errors = payload.results.length - successes;
    
    if (errors === 0) {
        toastMgr.success(`Done! ${successes} files successfully tagged and backed up.`);
    } else {
        toastMgr.warning(`Finished: ${successes} tagged, ${errors} failed.`);
    }
    
    // Automatically deselect checkboxes for successful ones so the user knows they are done
    payload.results.forEach((res) => {
        if (res.success && res.file_path) localList.applied.add(res.file_path);
    });
    for (const row of localList.rows.values()) {
        const cb = row.querySelector('.local-cb');
        if (cb && localList.applied.has(cb.dataset.filePath)) {
            cb.checked = false;
            cb.disabled = true;
        }
    }
    updateLocalSelection();
};

// Helper function to update artist separator field and row state
function updateArtistSeparatorState(firstArtistOnly) {
    const sepField = $('config-artist-separator');
    const row = $('config-artist-sep-row');
    const disabled = firstArtistOnly;

    if (sepField) {
        sepField.disabled = disabled;
    }
    if (row) {
        row.style.opacity = disabled ? '0.4' : '1';
        row.style.pointerEvents = disabled ? 'none' : 'auto';
    }
}

if ($('config-first-artist')) {
    $('config-first-artist').addEventListener('change', function() {
        updateArtistSeparatorState(this.checked);
    });
}
