// js/home.js — the personal Home and its editor.
// Part of the app script: see the note at the top of app.js.

// ── Personal Home (from Mornye mobile 5.4.5) ───────────────────────────────
// The music look's Home made from the listener's own record
// (core/personal_home.py): Quick play, Pinned, Mixes for you, Recently
// played, Finish your collection, Recommended for you and On repeat, in the
// order Edit Home saved, beside the feed (Top picks) and Recently added that
// were already here. A status line under the greeting says what arrived
// since the last visit and what is downloading.
var HOME_SESSION = Math.random().toString(36).slice(2, 10);
var HOME_SECTION_ELEMENT = { topPicks: 'explore-feed', recentlyAdded: 'm-recent-songs' };
var personalHome = null;
var personalHomeLoading = null;

// What the status line says: arrivals since the last visit, then the queue.
function homeStatusText(status, downloading) {
  const parts = [];
  const added = Number(status?.added) || 0;
  if (added) {
    const songs = added === 1 ? '1 song' : `${added} songs`;
    parts.push(status.since_yesterday ? `${songs} added since yesterday` : `${songs} added since your last visit`);
  }
  if (downloading > 0) parts.push(`${downloading} downloading`);
  return parts.join(' · ');
}

// Quick play: the tapped song first, the other eight queued after it.
function quickPlayQueue(songs, index) {
  if (!songs[index]) return [];
  return [songs[index], ...songs.filter((_, i) => i !== index)];
}

// Edit Home's up/down: `list` with the item at `index` moved by `delta`.
function moveInList(list, index, delta) {
  const to = index + delta;
  if (to < 0 || to >= list.length) return list.slice();
  const out = list.slice();
  const [item] = out.splice(index, 1);
  out.splice(to, 0, item);
  return out;
}

function homePinKey(pin) { return `${pin.kind}:${pin.id}`; }

function homeSongItem(s) {
  return { path: s.path, title: s.title || s.path.split(/[\\/]/).pop(), artist: s.artist || '', album: s.album || '' };
}

// `from` names the list in Up Next's "Playing from" (a mix's title, a shelf).
function playHomeSongs(songs, index = 0, shuffle, from = '') {
  const items = (songs || []).filter(s => s && s.path).map(homeSongItem);
  if (!items.length) { toastMgr.error('Nothing to play here.'); return; }
  const context = from ? { label: from, kind: 'view', id: 'home' } : undefined;
  startPlayback(items, Math.min(index, items.length - 1), shuffle, false, context);
}

async function renderPersonalHome({ force = false } = {}) {
  const api = window.pywebview?.api;
  if (typeof api?.get_personal_home !== 'function') return;
  if (personalHomeLoading && !force) return personalHomeLoading;
  personalHomeLoading = (async () => {
    let res = null;
    try { res = await api.get_personal_home(HOME_SESSION, false); } catch (e) { res = null; }
    if (!res || res.status !== 'ok') return;
    personalHome = res;
    drawPersonalHome();
    loadHomeRecommendations();
  })();
  try { await personalHomeLoading; } finally { personalHomeLoading = null; }
}

async function loadHomeRecommendations(refresh = false) {
  const api = window.pywebview?.api;
  if (!personalHome || !personalHome.order.includes('recommended') || typeof api?.get_home_recommendations !== 'function') return;
  let res = null;
  try { res = await api.get_home_recommendations(refresh); } catch (e) { res = null; }
  personalHome.sections.recommended = res?.tracks || [];
  drawHomeSection('recommended');
}

function homeDownloadingCount() {
  try { return queue.filter(q => q.status === 'active' || q.status === 'queued' || q.status === 'waiting').length; } catch (e) { return 0; }
}

function drawHomeHead() {
  if (!personalHome) return;
  const title = $('m-home-title');
  if (title) title.textContent = personalHome.greeting || 'Home';
  const line = $('m-home-status');
  if (line) {
    const text = homeStatusText(personalHome.arrivals, homeDownloadingCount());
    line.textContent = text;
    line.classList.toggle('hidden', !text);
  }
}

function drawPersonalHome() {
  const wrap = $('recent-wrap');
  if (!wrap || !personalHome) return;
  wrap.classList.add('m-personal');
  drawHomeHead();
  rescueRecentSongs();
  const order = personalHome.order || [];
  const all = (personalHome.layout || []).map(s => s.id);
  all.forEach((id) => {
    const el = homeSectionEl(id);
    if (!el) return;
    const at = order.indexOf(id);
    el.style.order = String(at < 0 ? 999 : at);
    el.classList.toggle('m-home-off', at < 0);
  });
  for (const id of order) drawHomeSection(id);
}

// The element of a section: the feed and Recently added are already in
// the page; the rest are made here, once.
function homeSectionEl(id) {
  if (HOME_SECTION_ELEMENT[id]) return $(HOME_SECTION_ELEMENT[id]);
  let el = $(`m-home-${id}`);
  if (!el) {
    el = document.createElement('section');
    el.id = `m-home-${id}`;
    el.className = 'm-only m-shelf m-home-sec';
    el.dataset.sec = id;
    $('recent-wrap')?.appendChild(el);
  }
  return el;
}

function homeTitleOf(id) {
  return (personalHome?.layout || []).find(s => s.id === id)?.title || id;
}

function homeShelf(id, inner, { action = '' } = {}) {
  const el = homeSectionEl(id);
  if (!el) return;
  el.innerHTML = inner
    ? `<div class="m-home-sec-head"><h3 class="explore-section-title">${escHtml(homeTitleOf(id))}</h3>${action}</div>${inner}`
    : '';
  el.classList.toggle('hidden', !inner);
}

function homeCard({ title, subtitle = '', cover = '', attrs = '', badge = '', menu = '' }) {
  const art = cover
    ? `<img src="${escHtml(cover)}" alt="" loading="lazy">`
    : '<div class="explore-cover-blank" aria-hidden="true">♪</div>';
  return `<div class="explore-card m-home-card" tabindex="0" role="button" data-activate ${attrs}>
    ${art}${badge}
    <div class="explore-card-title" title="${escHtml(title)}">${escHtml(title)}</div>
    <div class="explore-card-subtitle" title="${escHtml(subtitle)}">${escHtml(subtitle)}</div>${menu}
  </div>`;
}

// Covers are read from the files (get_track_thumbs), after the shelf is
// drawn, so the shelf shows at once.
async function fillHomeCovers(el) {
  const api = window.pywebview?.api;
  const slots = [...el.querySelectorAll('[data-cover-path]')];
  if (!slots.length || typeof api?.get_track_thumbs !== 'function') return;
  let covers = {};
  try { covers = (await api.get_track_thumbs([...new Set(slots.map(s => s.dataset.coverPath))], 220)) || {}; } catch (e) { covers = {}; }
  for (const slot of slots) {
    const src = covers[slot.dataset.coverPath];
    const blank = slot.querySelector('.explore-cover-blank, .m-song-blank');
    if (src && blank) {
      const img = document.createElement('img');
      img.src = src; img.alt = ''; img.className = blank.className.includes('m-song') ? 'm-song-art' : '';
      blank.replaceWith(img);
    }
  }
}

function drawHomeSection(id) {
  if (!personalHome) return;
  const data = personalHome.sections?.[id];
  let html = '';
  let action = '';
  if (id === 'shortcuts') {
    // Jump back in: wide tiles, two or four to a row, right under the
    // greeting and with no title of their own (as Spotifast's Home).
    const tiles = data || [];
    const el = homeSectionEl(id);
    if (!el) return;
    el.innerHTML = tiles.length ? `<div class="m-shortcuts" role="list" aria-label="${escHtml(homeTitleOf(id))}">${tiles.map((t, i) => `
      <div class="m-shortcut" role="listitem" tabindex="0" data-activate data-home-shortcut="${i}"${t.cover_path ? ` data-cover-path="${escHtml(t.cover_path)}"` : ''} title="${escHtml(t.title)}">
        <div class="explore-cover-blank" aria-hidden="true">${t.kind === 'playlist' ? '≡' : '♪'}</div>
        <span class="m-shortcut-title">${escHtml(t.title)}</span>
        <button type="button" class="m-shortcut-play" data-home-shortcut-play="${i}" aria-label="Play ${escHtml(t.title)}" title="Play">${LIB_PLAY_SVG}</button>
      </div>`).join('')}</div>` : '';
    el.classList.toggle('hidden', !tiles.length);
    if (tiles.length) fillHomeCovers(el);
    return;
  } else if (id === 'quickPlay') {
    const songs = data || [];
    html = songs.length ? `<div class="m-quick">${songs.map((s, i) => `
      <button type="button" class="m-quick-tile" data-home-quick="${i}" data-cover-path="${escHtml(s.path)}" title="${escHtml(`${s.title} — ${s.artist}`)}">
        <div class="explore-cover-blank" aria-hidden="true">♪</div>
        <span class="m-quick-text"><span class="m-quick-title">${escHtml(s.title)}</span><span class="m-quick-artist">${escHtml(s.artist)}</span></span>
      </button>`).join('')}</div>` : '';
  } else if (id === 'pins') {
    const pins = personalHome.pins || [];
    const KIND = { album: 'Album', playlist: 'Playlist', artist: 'Artist', genre: 'Genre', folder: 'Folder' };
    html = pins.length ? `<div class="explore-grid">${pins.map(p => homeCard({
      title: p.title,
      subtitle: p.subtitle || KIND[p.kind] || '',
      attrs: `data-home-pin="${escHtml(homePinKey(p))}"${p.cover_path ? ` data-cover-path="${escHtml(p.cover_path)}"` : ''}`,
      menu: `<button type="button" class="m-home-more" data-home-pin-menu="${escHtml(homePinKey(p))}" aria-label="More for ${escHtml(p.title)}" title="More">…</button>`,
    })).join('')}</div>` : '';
  } else if (id === 'mixes') {
    const mixes = data || [];
    html = mixes.length ? `<div class="explore-grid">${mixes.map((m, i) => homeCard({
      title: m.title,
      subtitle: m.subtitle || 'Made from your Library, updated daily',
      attrs: `data-home-mix="${i}" data-cover-path="${escHtml(m.songs?.[0]?.path || '')}"`,
      badge: `<span class="m-mix-badge">${m.songs.length} songs</span>`,
      menu: `<button type="button" class="m-home-more" data-home-mix-menu="${i}" aria-label="More for ${escHtml(m.title)}" title="More">…</button>`,
    })).join('')}</div>` : '';
  } else if (id === 'recentlyPlayed') {
    const albums = data || [];
    html = albums.length ? `<div class="explore-grid">${albums.map(a => homeCard({
      title: a.title, subtitle: a.artist,
      attrs: `data-home-album="${escHtml(a.key)}" data-album-title="${escHtml(a.title)}" data-cover-path="${escHtml(a.cover_path)}"`,
    })).join('')}</div>` : '';
  } else if (id === 'onRepeat') {
    if (data?.kind === 'songs') {
      html = data.songs.length ? `<div class="m-songs">${data.songs.map((s, i) => `
        <div class="m-song" role="button" tabindex="0" data-activate data-home-repeat="${i}" data-cover-path="${escHtml(s.path)}">
          <div class="m-song-art m-song-blank" aria-hidden="true">♪</div>
          <div class="m-song-text"><div class="m-song-title">${escHtml(s.title)}</div><div class="m-song-artist">${escHtml(s.artist)}</div></div>
          <span class="m-song-q">${s.plays}×</span>
        </div>`).join('')}</div>` : '';
    } else {
      const albums = data?.albums || [];
      html = albums.length ? `<div class="explore-grid">${albums.map(a => homeCard({
        title: a.title, subtitle: a.artist,
        attrs: `data-home-album="${escHtml(a.key)}" data-album-title="${escHtml(a.title)}" data-cover-path="${escHtml(a.cover_path)}"`,
      })).join('')}</div>` : '';
    }
  } else if (id === 'unfinished') {
    const rows = data?.rows || [];
    if ((data?.albums || []).length && window.pywebview?.api?.find_missing_album_songs) {
      action = '<button type="button" class="m-home-link" data-home-fill-albums title="Find and download the songs these albums are missing">Download missing songs</button>';
    }
    html = rows.length ? `<ul class="m-unfinished">${rows.map(r => `
      <li><button type="button" class="m-unfinished-row" data-home-unfinished="${escHtml(r.id)}">${escHtml(r.text)}<span aria-hidden="true">›</span></button></li>`).join('')}</ul>
      <div id="m-unfinished-albums" class="explore-grid hidden">${(data.albums || []).map(a => homeCard({
        title: a.title, subtitle: `${a.present} of ${a.expected} songs`,
        attrs: `data-home-album="${escHtml(a.key)}" data-album-title="${escHtml(a.title)}" data-cover-path="${escHtml(a.cover_path)}"`,
      })).join('')}</div>` : '';
  } else if (id === 'newEpisodes') {
    // The podcasts' latest episodes (js/radio.js, core/spoken.py).
    const episodes = data || [];
    action = '<button type="button" class="m-home-link" data-home-open-radio title="Open the Radio tab">See all</button>';
    html = episodes.length ? `<div class="explore-grid">${episodes.map((ep, i) => homeCard({
      title: ep.title,
      subtitle: ep.show || 'Podcast',
      cover: httpUrlOrNull(ep.image || ep.show_image) || '',
      attrs: `data-home-episode="${i}"`,
    })).join('')}</div>` : '';
  } else if (id === 'recommended') {
    const tracks = data || [];
    action = '<button type="button" class="m-home-link" data-home-refresh-reco title="Ask for new songs">Refresh</button>';
    html = tracks.length ? `<div class="m-songs">${tracks.map((t, i) => {
      const cover = httpUrlOrNull(t.cover);
      return `<div class="m-song" role="button" tabindex="0" data-activate data-home-reco="${i}" title="Search for ${escHtml(`${t.title} — ${t.artist}`)}">
          ${cover ? `<img class="m-song-art" src="${escHtml(cover)}" alt="" loading="lazy">` : '<div class="m-song-art m-song-blank" aria-hidden="true">♪</div>'}
          <div class="m-song-text"><div class="m-song-title">${escHtml(t.title)}</div><div class="m-song-artist">${escHtml(t.artist)}</div></div>
        </div>`;
    }).join('')}</div>` : '';
  } else {
    return;
  }
  homeShelf(id, html, { action });
  const el = homeSectionEl(id);
  if (el && html) fillHomeCovers(el);
}

function openHomeAlbum(key, title) {
  if (!enterLibrary()) return;
  const open = () => {
    if (libAll().albums.some(a => a.key === key)) { openPlayerAlbum(key); return true; }
    return false;
  };
  if (open()) return;
  // The Library may still be loading from its store.
  setTimeout(() => { if (!open()) { $('player-search').value = title || ''; setPlayerTab('songs'); } }, 700);
}

async function openHomePin(key) {
  const pin = (personalHome?.pins || []).find(p => homePinKey(p) === key);
  if (!pin) return;
  if (pin.kind === 'album') return openHomeAlbum(pin.id, pin.title);
  if (pin.kind === 'playlist') return openLibraryPlaylist(pin.id);
  if (pin.kind === 'artist') {
    if (!enterLibrary()) return;
    const go = () => { const a = libAll().artists.find(x => x.key === pin.id || x.name.toLowerCase() === pin.id || x.key === libArtistKey(pin.id)); if (a) openPlayerArtist(a.key); return !!a; };
    if (!go()) setTimeout(() => { if (!go()) { $('player-search').value = pin.title; setPlayerTab('songs'); } }, 700);
    return;
  }
  // Genres and folders have no page in the Library: they play.
  const res = await apiSafe(window.pywebview?.api?.get_home_pin_songs?.(key));
  if (res?.status !== 'ok') { toastMgr.error(res?.error || 'Could not open this pin.'); return; }
  playHomeSongs(res.songs, 0, true, pin.title);
}

// A tile of the shortcut grid: a pin opens as one does; an album played
// lately opens its Library page.
function openHomeShortcut(i) {
  const t = personalHome?.sections?.shortcuts?.[i];
  if (!t) return;
  const key = homePinKey(t);
  if ((personalHome.pins || []).some(p => homePinKey(p) === key)) { openHomePin(key); return; }
  if (t.kind === 'album') openHomeAlbum(t.id, t.title);
}

async function playHomeShortcut(i) {
  const t = personalHome?.sections?.shortcuts?.[i];
  if (!t) return;
  const key = homePinKey(t);
  if ((personalHome.pins || []).some(p => homePinKey(p) === key)) {
    const res = await apiSafe(window.pywebview?.api?.get_home_pin_songs?.(key));
    if (res?.status !== 'ok') { toastMgr.error(res?.error || 'Could not play this.'); return; }
    const context = t.kind === 'album' || t.kind === 'artist' || t.kind === 'playlist'
      ? { label: t.title, kind: t.kind, id: t.id } : { label: t.title, kind: 'view', id: 'home' };
    const items = (res.songs || []).filter(s => s && s.path).map(homeSongItem);
    if (items.length) startPlayback(items, 0, false, false, context);
    else toastMgr.info('None of these songs is downloaded yet.');
    return;
  }
  // An album played lately is in the Library, which loads the first time
  // the Player opens: then its page opens and it plays once it is there.
  if (t.kind !== 'album') return;
  const has = () => libAll().albums.some(a => a.key === t.id);
  if (has()) { playLibraryGroup('album', t.id, false); return; }
  openHomeShortcut(i);
  for (let waited = 0; waited < 5000 && !has(); waited += 250) await new Promise(r => setTimeout(r, 250));
  if (has()) playLibraryGroup('album', t.id, false);
}

async function pinToHome(pin) {
  const res = await apiSafe(window.pywebview?.api?.pin_to_home?.(pin));
  if (res?.status !== 'ok') { toastMgr.error(res?.error || 'Could not pin to Home.'); return; }
  if (personalHome) { personalHome.pins = res.pins; drawHomeSection('pins'); }
  toastMgr.success(`Pinned ${pin.title} to Home`);
}

async function unpinFromHome(key) {
  const res = await apiSafe(window.pywebview?.api?.unpin_from_home?.(key));
  if (res?.status === 'ok' && personalHome) { personalHome.pins = res.pins; drawHomeSection('pins'); }
}

async function moveHomePinToFront(key) {
  const res = await apiSafe(window.pywebview?.api?.move_home_pin?.(key, 0));
  if (res?.status === 'ok' && personalHome) { personalHome.pins = res.pins; drawHomeSection('pins'); }
}

function homePinned(kind, id) {
  return (personalHome?.pins || []).some(p => p.kind === kind && p.id === id);
}

// "Pin to Home" / "Unpin from Home" for a Library context menu.
function homePinMenuItem(pin) {
  if (!pin?.id) return null;
  const pinned = homePinned(pin.kind, pin.id);
  return pinned
    ? { label: 'Unpin from Home', action: () => unpinFromHome(homePinKey(pin)) }
    : { label: 'Pin to Home', action: () => pinToHome(pin) };
}

// A pin's "…" and right click; a folder pin also shows the folder.
function homePinMenuItems(key) {
  const pin = (personalHome?.pins || []).find(p => homePinKey(p) === key);
  const reveal = pin?.kind === 'folder' ? revealFolderItem(pin.id) : null;
  return [
    { label: 'Open', action: () => openHomePin(key) },
    { label: 'Move to Front', action: () => moveHomePinToFront(key) },
    ...(reveal ? [reveal] : []),
    '-',
    { label: 'Unpin from Home', danger: true, action: () => unpinFromHome(key) },
  ];
}

// The parent folder of a file, in its own spelling.
function homeFolderOf(path) {
  const cut = Math.max(String(path || '').lastIndexOf('/'), String(path || '').lastIndexOf('\\'));
  return cut > 0 ? path.slice(0, cut) : '';
}

function homeGenreKey(genre) {
  return String(genre || '').normalize('NFKD').replace(/[̀-ͯ]/g, '').toLowerCase()
    .replace(/[^\p{L}\p{N}_]+/gu, ' ').trim().replace(/\s+/g, ' ');
}

// ── Edit Home ──
let homeEditDraft = [];

function openEditHome() {
  homeEditDraft = (personalHome?.layout || []).map(s => ({ ...s }));
  if (!homeEditDraft.length) { toastMgr.error('Home is still loading.'); return; }
  renderEditHome();
  $('home-edit-modal')?.classList.remove('hidden');
}

function closeEditHome() { $('home-edit-modal')?.classList.add('hidden'); }

function renderEditHome() {
  const list = $('home-edit-list');
  if (!list) return;
  list.innerHTML = homeEditDraft.map((s, i) => `
    <li class="home-edit-row">
      <label class="home-edit-check"><input type="checkbox" data-home-edit-toggle="${i}" ${s.shown ? 'checked' : ''}>
        <span><span class="home-edit-name">${escHtml(s.title)}</span><span class="home-edit-about">${escHtml(s.about)}</span></span></label>
      <span class="home-edit-moves">
        <button type="button" class="btn ghost" data-home-edit-move="${i}" data-delta="-1" ${i === 0 ? 'disabled' : ''} aria-label="Move ${escHtml(s.title)} up">↑</button>
        <button type="button" class="btn ghost" data-home-edit-move="${i}" data-delta="1" ${i === homeEditDraft.length - 1 ? 'disabled' : ''} aria-label="Move ${escHtml(s.title)} down">↓</button>
      </span>
    </li>`).join('');
}

async function saveEditHome() {
  const api = window.pywebview?.api;
  const visible = Object.fromEntries(homeEditDraft.map(s => [s.id, !!s.shown]));
  const res = await apiSafe(api?.save_home_layout?.(homeEditDraft.map(s => s.id), visible));
  if (res?.status !== 'ok') { toastMgr.error(res?.error || 'Could not save Home.'); return; }
  closeEditHome();
  renderPersonalHome({ force: true });
}

async function resetEditHome() {
  const res = await apiSafe(window.pywebview?.api?.reset_home_layout?.());
  if (res?.status === 'ok') { homeEditDraft = res.layout; renderEditHome(); }
}

(function initPersonalHome() {
  document.addEventListener('contextmenu', (e) => {
    const pin = e.target instanceof Element ? e.target.closest('#recent-wrap [data-home-pin]') : null;
    if (!pin) return;
    e.preventDefault();
    openActionMenu(pin, homePinMenuItems(pin.dataset.homePin), '', { x: e.clientX, y: e.clientY });
  });
  document.addEventListener('click', (e) => {
    const t = e.target instanceof Element ? e.target : null;
    if (!t) return;
    const edit = t.closest('[data-home-edit-toggle],[data-home-edit-move]');
    if (edit) {
      if (edit.dataset.homeEditToggle != null) homeEditDraft[Number(edit.dataset.homeEditToggle)].shown = edit.checked;
      else { homeEditDraft = moveInList(homeEditDraft, Number(edit.dataset.homeEditMove), Number(edit.dataset.delta)); renderEditHome(); }
      return;
    }
    if (!t.closest('#recent-wrap')) return;
    const pinMenu = t.closest('[data-home-pin-menu]');
    if (pinMenu) {
      e.stopPropagation();
      openActionMenu(pinMenu, homePinMenuItems(pinMenu.dataset.homePinMenu));
      return;
    }
    const mixMenu = t.closest('[data-home-mix-menu]');
    if (mixMenu) {
      e.stopPropagation();
      const mix = personalHome?.sections?.mixes?.[Number(mixMenu.dataset.homeMixMenu)];
      if (!mix) return;
      openActionMenu(mixMenu, [
        { label: 'Play', action: () => playHomeSongs(mix.songs, 0, false, mix.title) },
        { label: 'Shuffle', action: () => playHomeSongs(mix.songs, 0, true, mix.title) },
        { label: 'Save as Playlist', submenu: () => playlistPickerItems(mix.songs.map(homeSongItem)) },
      ], mix.title);
      return;
    }
    const episode = t.closest('[data-home-episode]');
    if (episode) {
      const list = (personalHome?.sections?.newEpisodes || []).map(ep => spokenEpisodeItem(ep, null));
      const i = Number(episode.dataset.homeEpisode);
      if (list[i]) startPlayback(list, i, false, false);
      return;
    }
    if (t.closest('[data-home-open-radio]')) { openRadio('podcasts'); return; }
    const shortcutPlay = t.closest('[data-home-shortcut-play]');
    if (shortcutPlay) { e.stopPropagation(); playHomeShortcut(Number(shortcutPlay.dataset.homeShortcutPlay)); return; }
    const shortcut = t.closest('[data-home-shortcut]');
    if (shortcut) { openHomeShortcut(Number(shortcut.dataset.homeShortcut)); return; }
    const quick = t.closest('[data-home-quick]');
    if (quick) { playHomeSongs(quickPlayQueue(personalHome.sections.quickPlay, Number(quick.dataset.homeQuick)), 0, false, homeTitleOf('quickPlay')); return; }
    const pin = t.closest('[data-home-pin]');
    if (pin) { openHomePin(pin.dataset.homePin); return; }
    const mix = t.closest('[data-home-mix]');
    if (mix) { const m = personalHome.sections.mixes[Number(mix.dataset.homeMix)]; playHomeSongs(m?.songs, 0, false, m?.title); return; }
    const album = t.closest('[data-home-album]');
    if (album) { openHomeAlbum(album.dataset.homeAlbum, album.dataset.albumTitle); return; }
    const repeat = t.closest('[data-home-repeat]');
    if (repeat) { playHomeSongs(personalHome.sections.onRepeat.songs, Number(repeat.dataset.homeRepeat), false, homeTitleOf('onRepeat')); return; }
    const reco = t.closest('[data-home-reco]');
    if (reco) {
      const track = personalHome.sections.recommended?.[Number(reco.dataset.homeReco)];
      if (!track) return;
      setSearchModeTo('search');
      $('urlInput').value = `${track.artist} ${track.title}`.trim();
      onFetch();
      return;
    }
    if (t.closest('[data-home-refresh-reco]')) { loadHomeRecommendations(true); return; }
    const fill = t.closest('[data-home-fill-albums]');
    if (fill) { downloadMissingAlbumSongs(fill); return; }
    const row = t.closest('[data-home-unfinished]');
    if (row) {
      const which = row.dataset.homeUnfinished;
      if (which === 'incompleteAlbums') $('m-unfinished-albums')?.classList.toggle('hidden');
      else if (which === 'wishlist') openLibrary('playlists');
      else if (which === 'failedDownloads') switchView('queue');
    }
  });
})();

// What the lookup of the incomplete albums found, in words.
function missingSongsSummary(res) {
  const songs = Number(res?.songs) || 0, albums = Number(res?.albums) || 0;
  const lost = (res?.not_found || []).length;
  const parts = [];
  if (songs) parts.push(`Found ${songs} missing ${songs === 1 ? 'song' : 'songs'} in ${albums} ${albums === 1 ? 'album' : 'albums'}.`);
  else parts.push('No missing songs were found.');
  if (lost) parts.push(`${lost} ${lost === 1 ? 'album was' : 'albums were'} not found in the catalogue, or only as another edition.`);
  return parts.join(' ');
}

// "Finish your collection": looks every incomplete album up, says what it
// found, and queues the missing songs only once the listener agrees — as
// an album page's Download All would (Mornye mobile 5.5.0).
async function downloadMissingAlbumSongs(btn) {
  if (btn?.disabled) return;
  const label = btn?.textContent;
  if (btn) { btn.disabled = true; btn.textContent = 'Looking up albums…'; }
  let res = null;
  try { res = await window.pywebview.api.find_missing_album_songs(); } catch (e) { res = { status: 'error', error: String(e) }; }
  if (btn) { btn.disabled = false; btn.textContent = label; }
  if (!res || res.status !== 'ok') { toastMgr.error(res?.error || 'Could not look the albums up.'); return; }
  const tracks = res.tracks || [];
  if (!tracks.length || res.list_id == null) { toastMgr.info(missingSongsSummary(res)); return; }
  const ok = await askConfirm(missingSongsSummary(res), { title: 'Download missing songs', ok: `Download ${tracks.length}` });
  if (!ok) return;
  let added = 0;
  tracks.forEach((tr, index) => {
    const id = tr.id || tr.url || `${res.list_id}:${index}`;
    if (queue.some(q => q.spotify_id === id && !['error', 'skipped'].includes(q.status))) return;
    queue.push({
      id, spotify_id: id, source: tr.url || '', list: res.list_id, index,
      title: tr.title, artist: tr.artist, album: tr.album || '',
      status: 'waiting', progress: 0, file_path: '', file_size_mb: 0,
    });
    added++;
  });
  if (!added) { showToast('Those songs are already in the Queue', 'info'); return; }
  renderQueue();
  const emptyMsg = $('queue-empty');
  if (emptyMsg) emptyMsg.style.display = 'none';
  startDownloadQueue();
  $('queue-drawer')?.classList.add('open');
}

function loadAccentFromStorage() {
  const stored = (() => {
    try { return localStorage.getItem('mornye-accent'); } catch (e) { return null; }
  })() || 'amber';
  const accent = migrateAccent(stored);
  try { localStorage.setItem('mornye-accent', accent); } catch (e) {}
  if ($('config-accent')) $('config-accent').value = accent;
  applyAccent(accent);
}

function loadThemeFromStorage() {
  const stored = (() => {
    try { return localStorage.getItem('mornye-theme-mode'); } catch (e) { return null; }
  })() || 'auto';
  if ($('config-theme')) $('config-theme').value = stored;
  applyTheme(stored);
}

// Applies the slider to the audio element (if one exists yet) and to the
// label beside it. Called live while dragging, so a preview that is playing
// changes volume under your hand instead of on the next clip.
function changePreviewVolume() {
  const el = $('config-preview-volume');
  if (el) previewVolume = Math.max(0, Math.min(100, Number(el.value) || 0));
  const out = $('preview-volume-value');
  if (out) out.textContent = `${previewVolume}%`;
  if (previewAudio) previewAudio.volume = previewVolume / 100;
  try {
    const stored = JSON.parse(localStorage.getItem(SETTINGS_STORAGE_KEY) || '{}');
    stored.preview_volume = previewVolume;
    localStorage.setItem(SETTINGS_STORAGE_KEY, JSON.stringify(stored));
  } catch (e) {}
}

function changeFont() {
  // One typeface (redesign §2: JetBrains Mono for everything, from
  // css/tokens.css). A font saved by an older version, or chosen in the old
  // picker, no longer applies: whatever is inline is removed. #config-font
  // stays in the page, hidden, so settings that still carry the key load.
  document.documentElement.style.removeProperty('--app-font');
  document.documentElement.style.removeProperty('--font-display');
}

function onNotificationSoundChange() {
  const enabled = $('config-sound-enabled')?.checked ?? true;
  try {
    localStorage.setItem('mornye-sound-enabled', String(enabled));
    const stored = JSON.parse(localStorage.getItem(SETTINGS_STORAGE_KEY) || '{}');
    stored.sound_enabled = enabled;
    stored.notification_sound = enabled;
    localStorage.setItem(SETTINGS_STORAGE_KEY, JSON.stringify(stored));
  } catch (e) {}
  if (window.toastMgr) window.toastMgr.setSoundEnabled(enabled);
  isDirty = true;
  updateSaveButtonVisual();
}

function qualityFallbackChain(q) {
  const n = (q || '').toString().toUpperCase();
  // Dolby Atmos is Tidal-exclusive (see core/quality.py's
  // quality_for_provider()): on Tidal it falls back through hi-res to
  // plain lossless like shown here; on every other provider it's treated
  // as HI_RES_LOSSLESS from the start, which is still a fair chain to
  // show since this tooltip isn't provider-specific.
  const chains = {
      'DOLBY_ATMOS': ['DOLBY_ATMOS', 'HI_RES_LOSSLESS', 'LOSSLESS'],
      'HI_RES_LOSSLESS': ['HI_RES_LOSSLESS', 'LOSSLESS'],
      'LOSSLESS': ['LOSSLESS'],
  };
  return chains[n] || [n || 'LOSSLESS'];
}

function applySettings(settings = {}) {
  const cfg = { ...DEFAULT_SETTINGS, ...settings };
  if ($('config-quality')) {
      $('config-quality').value = cfg.quality;
      // show fallback chain as tooltip
      $('config-quality').title = qualityFallbackChain(cfg.quality).join(' → ');
      // update tooltip when user changes selection (use onchange to avoid duplicate listeners)
      $('config-quality').onchange = function() {
          const val = $('config-quality').value;
          $('config-quality').title = qualityFallbackChain(val).join(' → ');
          isDirty = true; updateSaveButtonVisual();
      };
  }
  if ($('config-fallback')) $('config-fallback').checked = cfg.allow_fallback;
  if ($('config-provider-fallback')) {
    $('config-provider-fallback').checked = cfg.fallback_services !== false;
  }
  if ($('config-ask-provider')) {
    $('config-ask-provider').checked = cfg.ask_provider_before_download === true;
  }
  // The dedicated key wins over the blob's copy: it is what the pre-paint
  // script in index.html already acted on, and a stale cfg.theme here would
  // otherwise flip the UI back a moment after load. When the key is absent —
  // the normal state in the desktop window, whose storage does not always
  // survive a restart — cfg.theme (from gui-settings.json, written by
  // save_theme()) is the surviving copy, so seed the key back from it and
  // the *next* launch gets the right colour before the first paint.
  let themeMode = cfg.theme;
  try {
    themeMode = localStorage.getItem('mornye-theme-mode') || cfg.theme;
    localStorage.setItem('mornye-theme-mode', themeMode);
  } catch (e) {}
  if ($('config-theme')) $('config-theme').value = themeMode;
  // Same dedicated-key-wins-over-blob dance as the theme above, for the
  // same reason: gui-settings.json is what survives, localStorage is what
  // the next launch reads first.
  let accent = cfg.accent || 'amber';
  try { accent = localStorage.getItem('mornye-accent') || accent; } catch (e) {}
  accent = migrateAccent(accent, cfg.brand);
  try { localStorage.setItem('mornye-accent', accent); } catch (e) {}
  if ($('config-accent')) $('config-accent').value = accent;
  let density = cfg.density || 'comfortable';
  try { density = localStorage.getItem('mornye-density') || density; } catch (e) {}
  if (!DENSITIES.includes(density)) density = 'comfortable';
  try { localStorage.setItem('mornye-density', density); } catch (e) {}
  if ($('config-density')) $('config-density').value = density;
  applyDensity(density);
  let style = cfg.style || STYLES[0];
  try { style = localStorage.getItem('mornye-style') || style; } catch (e) {}
  if (!STYLES.includes(style)) style = STYLES[0];
  try { localStorage.setItem('mornye-style', style); } catch (e) {}
  if ($('config-style')) $('config-style').value = style;
  applyStyle(style);
  const soundEnabled = cfg.sound_enabled !== false && cfg.notification_sound !== false;
  if ($('config-sound-enabled')) $('config-sound-enabled').checked = soundEnabled;
  if (window.toastMgr) window.toastMgr.setSoundEnabled(soundEnabled);
  if ($('config-font')) $('config-font').value = cfg.font;
  previewVolume = Number.isFinite(Number(cfg.preview_volume)) ? Number(cfg.preview_volume) : 100;
  if ($('config-preview-volume')) $('config-preview-volume').value = previewVolume;
  changeFont();
  changeTheme();
  changeAccent();
  changePreviewVolume();
  if ($('config-lyrics')) { $('config-lyrics').checked = cfg.lyrics; onLyricsChange(); }
  if ($('config-apple-wbw')) $('config-apple-wbw').checked = cfg.apple_lyrics_word_by_word !== false;
  if ($('config-enrich')) { $('config-enrich').checked = cfg.enrich_metadata; onEnrichChange(); }
  if ($('config-animated-artwork')) {
    $('config-animated-artwork').checked = cfg.save_animated_artwork === true;
  }
  if ($('config-animated-artwork-api-url')) {
    $('config-animated-artwork-api-url').value = cfg.animated_artwork_api_url || '';
  }
  updateApiConfigDisplay('animated');
  if ($('config-filename')) $('config-filename').value = cfg.filename_format;
  if ($('config-track-numbers')) { $('config-track-numbers').checked = cfg.use_track_numbers; onTNChange(); }
  if ($('config-album-track-numbers')) $('config-album-track-numbers').checked = cfg.use_album_track_numbers;
  if ($('config-artist-sub')) $('config-artist-sub').checked = cfg.use_artist_subfolders;
  if ($('config-album-sub')) $('config-album-sub').checked = cfg.use_album_subfolders;
  if ($('config-album-year')) $('config-album-year').checked = cfg.album_folder_year === true;
  if ($('config-playlist-sub')) $('config-playlist-sub').checked = cfg.create_playlist_subfolders !== false;
  if ($('config-library-scan-dirs')) {
    const dirs = cfg.library_scan_dirs;
    $('config-library-scan-dirs').value = Array.isArray(dirs) ? dirs.join('; ') : (dirs || '');
  }
  if ($('config-first-artist')) $('config-first-artist').checked = cfg.first_artist_only;
  if ($('config-artist-separator')) $('config-artist-separator').value = cfg.artist_separator || '';
  updateArtistSeparatorState(cfg.first_artist_only);
  if ($('config-transcode')) { $('config-transcode').value = cfg.transcode_to || 'none'; onTranscodeChange(); }
  if ($('config-transcode-bitrate')) $('config-transcode-bitrate').value = cfg.transcode_bitrate || '320k';
  if ($('config-transcode-keep')) $('config-transcode-keep').checked = cfg.transcode_keep_original;
  if ($('config-dolby-ac3')) $('config-dolby-ac3').checked = cfg.dolby_to_ac3 !== false;
  if ($('config-dolby-ac3-keep')) $('config-dolby-ac3-keep').checked = cfg.dolby_ac3_keep_original !== false;
  onDolbyAc3Change();
  if ($('config-verify-hires')) $('config-verify-hires').checked = !!cfg.verify_hires || !!cfg.redownload_fake_hires;
  if ($('config-redownload-fake-hires')) $('config-redownload-fake-hires').checked = !!cfg.redownload_fake_hires;
  onVerifyHiresChange();
  if ($('config-check-clean-edits')) $('config-check-clean-edits').checked = !!cfg.check_clean_edits;
  if ($('config-retries')) $('config-retries').value = cfg.track_max_retries;
  if ($('config-post-action')) { $('config-post-action').value = cfg.post_download_action; onPostChange(); }
  if ($('config-post-cmd')) $('config-post-cmd').value = cfg.post_download_command;
  extensionQualityChoices = { ...(cfg.extension_quality || {}) };
  renderExtensionQualityRows();
  if ($('config-animated-artwork-api-url')) $('config-animated-artwork-api-url').value = cfg.animated_artwork_api_url || '';
  if ($('config-acoustid-key')) $('config-acoustid-key').value = cfg.acoustid_api_key || '';
  if ($('config-loop')) $('config-loop').value = cfg.loop;
  if ($('config-loglevel')) $('config-loglevel').value = cfg.log_level;
  if ($('config-concurrent')) $('config-concurrent').value = cfg.max_concurrent_downloads || 2;
  if ($('config-metadata-delay-min')) $('config-metadata-delay-min').value = cfg.metadata_delay_min_s ?? 0;
  if ($('config-metadata-delay-max')) $('config-metadata-delay-max').value = cfg.metadata_delay_max_s ?? 0;
  if ($('config-provider-delay-min')) $('config-provider-delay-min').value = cfg.provider_delay_min_s ?? 0;
  if ($('config-provider-delay-max')) $('config-provider-delay-max').value = cfg.provider_delay_max_s ?? 0;
  if ($('config-auto-rate-limit-cooldown')) {
    $('config-auto-rate-limit-cooldown').checked = cfg.auto_rate_limit_cooldown !== false;
  }
  if ($('config-network-destination')) {
    $('config-network-destination').value = cfg.network_destination_id || '';
  }
  lastAppliedServices = Array.isArray(cfg.services) ? cfg.services : lastAppliedServices;
  applyListState('services-list', cfg.services);
  if (Array.isArray(cfg.lyrics_providers)) lastAppliedLyrics = cfg.lyrics_providers;
  applyListState('lyrics-list', cfg.lyrics_providers);
  if (Array.isArray(cfg.enrich_providers)) lastAppliedEnrich = cfg.enrich_providers;
  applyListState('enrich-list', cfg.enrich_providers);
  updateAllApiConfigDisplays();
}

function renumberList(el) {
  // The priority number is the row's position, so it has to be rewritten
  // whenever the rows move — after a drag, and after applyListState()
  // reorders them to match the saved settings. It was only ever written at
  // build time, so a saved order showed its rows numbered 8, 6, 3, 1…
  if (!el) return;
  el.querySelectorAll('.sort-item').forEach((item, i) => {
    const num = item.querySelector('.priority-num');
    if (num) num.textContent = i + 1;
  });
}

function applyListState(id, values = []) {
  const el = $(id);
  if (!el) return;
  const items = Array.from(el.querySelectorAll('.sort-item'));
  items.forEach(item => {
    const cb = item.querySelector('input[type="checkbox"]');
    if (cb) cb.checked = values.includes(item.dataset.value);
    // The row was drawn with the default's on/off look; it follows the tick.
    item.classList.toggle('inactive', !(cb && cb.checked));
  });
  if (values.length) {
    values.forEach(value => {
      const item = el.querySelector(`.sort-item[data-value="${value}"]`);
      if (item) el.appendChild(item);
    });
    items.filter(i => !values.includes(i.dataset.value)).forEach(item => el.appendChild(item));
  }
  renumberList(el);
  if (id === 'services-list') refreshServicePriorityIndicators();
}

async function loadSettingsFromStorage() {
  try {
    let stored = null;
    if (window.pywebview?.api) {
      stored = await window.pywebview.api.load_settings();
    }
    if (!stored || !Object.keys(stored).length) {
      stored = JSON.parse(localStorage.getItem(SETTINGS_STORAGE_KEY) || 'null');
    }
    if (stored) applySettings(stored);
    else { loadThemeFromStorage(); loadAccentFromStorage(); }
  } catch(e) {
    loadThemeFromStorage();
    loadAccentFromStorage();
  }
}

// Track any changes in the settings fields. On #view-settings itself: the
// first `.s-body` in the page is the Player's, so the listener used to sit
// there and never saw a settings edit. `change` as well as `input`, for the
// controls that only report a committed value.
function refreshSettingsDirty() {
    const current = JSON.stringify(buildConfig());
    const initial = JSON.stringify(initialSettings);
    isDirty = (current !== initial);
    updateSaveButtonVisual();
}
['input', 'change'].forEach(type =>
    $('view-settings')?.addEventListener(type, refreshSettingsDirty));

function showToast(message, type = 'success') {
  toastMgr[type](message);
}

async function saveSettings() {
  try {
    const cfg = buildConfig();
    cfg.theme  = $('config-theme')?.value  || DEFAULT_SETTINGS.theme;
    cfg.accent = $('config-accent')?.value || DEFAULT_SETTINGS.accent;
    cfg.density = $('config-density')?.value || DEFAULT_SETTINGS.density;
    cfg.font   = $('config-font')?.value   || DEFAULT_SETTINGS.font;
    cfg.preview_volume = previewVolume;
    if (window.pywebview?.api) {
      await window.pywebview.api.save_settings(cfg);
    }
    localStorage.setItem(SETTINGS_STORAGE_KEY, JSON.stringify(cfg));
    isDirty = false;
    // buildConfig(), not cfg: cfg carries theme/accent/density on top, so
    // comparing against it made every later edit look unsaved forever.
    initialSettings = buildConfig();
    updateSaveButtonVisual();
    logMessage('Settings saved.', 'ok');
  } catch(e) {
    showToast('Unable to save settings.');
  }
}

function resetSettings() {
  try {
    localStorage.removeItem(SETTINGS_STORAGE_KEY);
    localStorage.removeItem('mornye-theme-mode');
    applySettings(DEFAULT_SETTINGS);
    isDirty = false; // Reset state
    initialSettings = buildConfig(); // Update the baseline to default
    updateSaveButtonVisual();
    logMessage('Settings reset to defaults.', 'ok');
  } catch (e) {
    logMessage('Unable to reset settings.', 'error');
  }
}

function openConfigFolder() {
  if (window.pywebview?.api?.open_config_folder) {
    window.pywebview.api.open_config_folder();
  } else {
    logMessage('Open config folder action is unavailable.', 'warn');
  }
}
