// js/queue.js — recent fetches, the download queue, staged items, "copy as CLI",
// history, the Downloads page, downloads and the main fetch action.
// Part of the app script: see the note at the top of app.js.

// ── Recent fetches ────────────────────────────────────────────────────────────
function detectUrlType(url) {
  if (!url) return '';
  const u = url.toLowerCase();
  if (isSongUrl(u)) return 'track';
  if (u.includes('spotify:album:') || u.includes('/album/') || u.includes('/albums/') || (u.includes('playlist') && u.includes('olak5uy_'))) return 'album';
  if (/^(?:https?:\/\/)?(?:[\w-]+\.)*soundcloud\.com\/.*\/sets\//.test(u) || u.includes('spotify:playlist:') || u.includes('/playlist/') || u.includes('/playlists/') || (u.includes('list=') && !u.includes('olak5uy_'))) return 'playlist';
  if (u.includes('spotify:artist:') || u.includes('/artist/') || u.includes('/artists/') || u.includes('/browse/artist')) return 'artist';
  return '';
}

// Convert legacy Spotify URIs (spotify:track:ID) and similar short URIs into web links
function normalizeHistoryUrl(url) {
  if (!url) return '';
  const u = String(url).trim();
  try {
    if (u.startsWith('spotify:')) {
      const parts = u.split(':');
      if (parts.length >= 3) {
        const type = parts[1];
        const id = parts.slice(2).join(':');
        return `https://open.spotify.com/${type}/${id}`;
      }
    }
    // If it already looks like an http(s) link, return as-is
    if (u.startsWith('http://') || u.startsWith('https://')) return u;
    // Support bare open.spotify.com/... without protocol. Match the host
    // exactly (end of string, or followed by '/', ':' or '?') so a hostile
    // value like "open.spotify.com.evil.com" isn't mistaken for the real
    // domain by a plain prefix check.
    const bareHostMatch = /^(open|play)\.spotify\.com(?:[/:?]|$)/.exec(u);
    if (bareHostMatch) return `https://${u}`;
    return u;
  } catch (e) {
    return url;
  }
}

//: The three screens that can open on nothing say so the same way.
const EMPTY_ICONS = {
  disc: '<circle cx="12" cy="12" r="9"/><circle cx="12" cy="12" r="2.5"/>',
  user: '<path d="M20 21v-2a4 4 0 0 0-4-4H8a4 4 0 0 0-4 4v2"/><circle cx="12" cy="7" r="4"/>',
  chart: '<line x1="18" y1="20" x2="18" y2="10"/><line x1="12" y1="20" x2="12" y2="4"/><line x1="6" y1="20" x2="6" y2="14"/>',
};

function emptyState(icon, title, hint) {
  return `<div class="empty-state">
    <div class="es-icon"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor"
      stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round">${EMPTY_ICONS[icon] || EMPTY_ICONS.disc}</svg></div>
    <div class="es-title">${escHtml(title)}</div>
    <div class="es-hint">${escHtml(hint)}</div>
  </div>`;
}

// What is still loading, drawn as grey rows in the place of the real ones
// (css/components/feedback.css): `rows` rows, with a cover at the start
// unless `cover` is false. Screen readers hear "Loading".
function skeletonHTML(rows = 6, cover = true) {
  const row = `<div class="skel-row">${cover ? '<span class="skel skel-cover"></span>' : ''}<span class="skel-lines"><span class="skel skel-line"></span><span class="skel skel-line short"></span></span></div>`;
  return `<div class="skel-rows" role="status" aria-label="Loading">${row.repeat(rows)}</div>`;
}

function renderRecent(hist) {
  const grid = $('recent-grid'); grid.innerHTML = '';
  // Artwork tiles, not the one-line rows renderRecentSearches() builds.
  grid.classList.remove('searches');
  if (!hist || !hist.length) {
    grid.innerHTML = `<div class="u-grid-column-1-n1">${emptyState(
      'disc',
      'No recent fetches yet',
      'Paste a Spotify track, album or playlist link above — what you fetch shows up here.',
    )}</div>`;
    return;
  }
  const BADGE_CFG = {
    playlist: { label:'Playlist', icon:'☰' },
    artist:   { label:'Artist',  icon:'♪' },
    album:    { label:'Album',   icon:'◎' },
    track:    { label:'Track',   icon:'♩' },
  };
  hist.slice(0, 16).forEach(item => {
    const card = document.createElement('div');
    card.className = 'recent-card';
    makeActivatable(card);
  const rawUrl = item.url || '';
  const link = normalizeHistoryUrl(rawUrl);
  card.onclick = () => {
    if (!link) return;
    $('urlInput').value = link;
    highlightRecentCard(link);
    onFetch();
  };
 
    const coverUrl = artSized(item.cover || item.cover_url || item.image || '', 240);
    const coverBg  = coverUrl ? `background-image:url('${encodeURI(coverUrl)}');` : '';
 
    const urlType = item.url_type || detectUrlType(item.url || '');
    const badge   = BADGE_CFG[urlType] || null;
 
    // Subtitle: artist name for tracks, count for everything else
    let subtitle = '';
    if (urlType === 'track') {
      subtitle = escHtml(item.artist || '');
    } else if (item.track_count > 0) {
      subtitle = `${item.track_count} tracks`;
    } else if (item.album_count > 0) {
      subtitle = `${item.album_count} albums`;
    }
 
    const badgeHtml = badge
      ? `<span class="rc-badge ${urlType}">${badge.icon} ${badge.label}</span>`
      : '';
    const subHtml = subtitle ? `<div class="rc-sub">${subtitle}</div>` : '';
 
    card.innerHTML = `
      <div class="rc-cover" style="${coverBg}">${coverUrl ? '' : '🎵'}
        <button class="rc-remove" title="Remove from history"
          data-onclick="event.stopPropagation();removeRecent(this.closest('.recent-card').dataset.url)">✕</button>
      </div>
      <div class="rc-info">
        <div class="rc-title">${escHtml(item.label || item.title || item.url || '—')}</div>
        ${subHtml}
        ${badgeHtml}
      </div>
    `;
    card.dataset.url = link || item.url || '';
    grid.appendChild(card);
  });
}

function highlightRecentCard(url) {
  document.querySelectorAll('.recent-card').forEach(card => {
    card.classList.toggle('active', card.dataset.url === url);
  });
}

async function removeRecent(url) {
  if (!url || !window.pywebview?.api) return;
  try {
    await window.pywebview.api.remove_history_item(url);
    const hist = await window.pywebview.api.get_history();
    renderRecent(hist);
  } catch (e) {
    logMessage('Could not remove history item: ' + e, 'error');
  }
}

// ── Download queue ────────────────────────────────────────────────────────────
function addToQueue(indices, { requeueFinished = false } = {}) {
  let added = false;
  const skipped = [];
  // Indexed once: a find() over the whole queue per added track was
  // quadratic, and a 2,000-track list froze the window while it ran (#302).
  const sameListItems = new Map();
  const sameListByPos = new Map();
  for (const q of queue) {
    if ((q.source || '') !== (currentUrl || '')) continue;
    if (q.spotify_id && !sameListItems.has(q.spotify_id)) sameListItems.set(q.spotify_id, q);
    const posKey = `${q.index}\u0000${q.title}`;
    if (!sameListByPos.has(posKey)) sameListByPos.set(posKey, q);
  }
  indices.forEach(i => {
      const t = currentTracks[i];
      if (!t) {
        console.warn('Skipped invalid track index', i);
        return;
      }

      // Usa l'indice originale per evitare che Python scarichi la track sbagliata
      const realIndex = t._originalIndex !== undefined ? t._originalIndex : i;

      const itemId = t.id || t.external_url || `queue-${realIndex}-${Math.random().toString(16).slice(2)}`;
      const spotifyId = t.id || t.external_url || itemId;

      // Deduped on the track's own identity, never on its position: a
      // second fetch puts a *different* track at index 0, and matching on
      // the index there silently refused to download it.
      //
      // And only within the list it came from. A track a different playlist
      // already queued must not be dropped here: the backend downloads the
      // list as a playlist (own folder + M3U) only when every one of its
      // tracks is selected, so a playlist sharing songs with an earlier one
      // lost them and fell back to loose files in the download folder.
      const duplicate = spotifyId
        ? sameListItems.get(spotifyId)
        : sameListByPos.get(`${realIndex}\u0000${t.title}`);
      if (duplicate) {
        if (requeueFinished && ['done', 'skipped', 'error'].includes(duplicate.status)) {
          // A playlist rerun also repairs its M3U; the downloader skips audio
          // already in the library and fetches only tracks that are missing.
          // This page's row again, not a background job's.
          delete duplicate.job;
          delete duplicate.batch;
          delete duplicate.paused;
          delete duplicate.config;
          delete duplicate.keepFolder;
          duplicate.list = t.list_id ?? null;
          duplicate.index = realIndex;
          duplicate.title = t.title;
          duplicate.artist = t.artist || t.artists || '';
          duplicate.album = t.album || '';
          duplicate.status = 'waiting';
          duplicate.progress = 0;
          duplicate.file_path = '';
          duplicate.file_size_mb = 0;
          added = true;
          return;
        }
        console.warn('Track already in queue', spotifyId || realIndex);
        skipped.push(duplicate);
        return;
      }
      const entry = {
        id: itemId,
        spotify_id: spotifyId,
        source: currentUrl || '',
        // The tracklist `index` points into (Python numbers each one it
        // shows): the queue can hold several lists by the time it starts.
        list: t.list_id ?? null,
        index: realIndex,
        title: t.title,
        artist: t.artist || t.artists || '',
        album: t.album || '',
        status: 'waiting',
        progress: 0,
        file_path: '',
        file_size_mb: 0,
      };
      queue.push(entry);
      sameListItems.set(spotifyId, entry);
      sameListByPos.set(`${realIndex}\u0000${t.title}`, entry);
    added = true;
  });
  renderQueue();

  // Nothing was added and something was recognised: say so. Refusing in
  // silence is what made a re-queued track look like a dead button.
  if (!added && skipped.length) {
    const one = skipped[0];
    const done = skipped.every(q => q.status === 'done');
    toastMgr.info(
      skipped.length === 1
        ? `${one.title} is already ${done ? 'downloaded' : 'in the queue'}.`
        : `Those ${skipped.length} tracks are already ${done ? 'downloaded' : 'in the queue'}.`,
    );
  }
  return added;
}

// The elapsed time is part of the line under the page's title.
function updateQueueDuration() {
  updateDownloadsHeader();
}

function resetQueueDuration() {
  queueStartTime = null;
  if (queueDurationInterval) {
    clearInterval(queueDurationInterval);
    queueDurationInterval = null;
  }
  updateQueueDuration();
}

// Mirrors each queue item's status/progress onto its row in the (still
// visible) track table — a queue-drawer-only view meant scrolling away to
// check on a download in progress. Matched by data-spotifyId first (stable
// across a re-sort, which reshuffles which #track-row-N id a track holds);
// falls back to the original pre-sort index for tracks with neither an id
// nor an external_url (the same fallback addToQueue() already accepts for
// its own dedup lookup, so this isn't a new class of mismatch).
function syncTrackRowsWithQueue() {
  const rows = document.getElementById('track-rows');
  if (!rows || !rows.children.length) return;
  // The rows are indexed once per call instead of running a document query
  // per queue item: with a few hundred tracks queued those N queries were
  // the bulk of a render, and a render happens four times a second while a
  // download is running.
  const byId = new Map();
  for (const row of rows.children) {
    const sid = row.dataset && row.dataset.spotifyId;
    if (sid) byId.set(sid, row);
  }
  queue.forEach(item => {
    let row = (item.spotify_id && byId.get(item.spotify_id)) || null;
    if (!row && item.index != null) {
      row = document.getElementById(`track-row-${item.index}`);
    }
    if (!row) return;
    const running = item.status === 'active' && !item.held;
    row.classList.toggle('dl-active', running);
    row.classList.toggle('done', item.status === 'done');
    row.classList.toggle('failed', item.status === 'error');
    row.classList.toggle('skipped', item.status === 'skipped');
    const pct = running ? item.progress : (item.status === 'done' ? 100 : 0);
    // Writing the custom property unconditionally invalidates the row's
    // style on every render even when the number has not moved.
    if (row._rowProgress !== pct) {
      row._rowProgress = pct;
      row.style.setProperty('--row-progress', pct + '%');
    }
  });
}

// Rendering the queue used to mean `list.innerHTML = ''` followed by one
// innerHTML parse per item, on every single state change. "Download All"
// fired one full rebuild per track (startDownloadQueue marks each waiting
// item active one at a time) and Python pushes download stats four times a
// second on top of that, so a long tracklist locked the window solid.
// Item nodes are now built once, reused, and only the fields that actually
// changed are written; renders are coalesced into at most one per frame.
const queueNodes = new Map();
//: Rows are drawn and picked by a key of their own: the same song in two lists
//: has one id.
const dlKeys = new WeakMap();
const dlTakenKeys = new Set();
function dlKey(q) {
  if (!dlKeys.has(q)) {
    let key = String(q.id);
    for (let n = 2; dlTakenKeys.has(key); n++) key = `${q.id}#${n}`;
    dlTakenKeys.add(key);
    dlKeys.set(q, key);
  }
  return dlKeys.get(q);
}
let queueRenderScheduled = false;
// Rows drawn at once. Every row is a live node repainted on each progress
// tick, and a queue of 2,389 tracks made the page unusable (#302): the rest
// arrive QUEUE_RENDER_STEP at a time from "Show more". Downloads in progress
// are always drawn first, so the rows that change are the ones on screen.
const QUEUE_RENDER_STEP = 200;
let queueRenderLimit = QUEUE_RENDER_STEP;

function showMoreQueueItems() {
  queueRenderLimit += QUEUE_RENDER_STEP;
  renderQueue();
}

// Pure, for tests: the [item, index] pairs to draw, active ones first, and
// how many matched in all.
function queueVisibleSlice(matches, limit) {
  const active = [];
  const rest = [];
  for (const pair of matches) (pair[0].status === 'active' && !pair[0].held ? active : rest).push(pair);
  return { shown: active.concat(rest).slice(0, Math.max(0, limit)), total: matches.length };
}

function renderQueue() {
  if (queueRenderScheduled) return;
  queueRenderScheduled = true;
  const run = () => {
    if (!queueRenderScheduled) return;
    queueRenderScheduled = false;
    renderQueueNow();
  };
  // The frame callback is the fast path, but it never fires while the window
  // is hidden or minimised — which would leave the queue frozen mid-download
  // until it came back — so a timer races it and whichever arrives first
  // renders.
  if (typeof requestAnimationFrame === 'function') requestAnimationFrame(run);
  setTimeout(run, 120);
}

function queueItemNode(item) {
  let el = queueNodes.get(dlKey(item));
  if (el) return el;
  el = document.createElement('div');
  el.className = 'queue-item';
  el.innerHTML = `
      <label class="dl-ck"><input type="checkbox" class="dl-sel" data-onchange="toggleDlSelect(this.dataset.sel, this.checked)"></label>
      <div class="qi-body">
        <div class="qi-top">
          <div class="qi-meta">
            <div class="qi-title"></div>
            <div class="qi-artist"></div>
          </div>
          <div class="qi-pill"></div>
        </div>
        <div class="qi-bar" role="progressbar" aria-valuemin="0" aria-valuemax="100"><i></i></div>
      </div>
    `;
  el._parts = {
    check:  el.querySelector('.dl-sel'),
    title:  el.querySelector('.qi-title'),
    artist: el.querySelector('.qi-artist'),
    pill:   el.querySelector('.qi-pill'),
    bar:    el.querySelector('.qi-bar'),
    fill:   el.querySelector('.qi-bar > i'),
  };
  queueNodes.set(dlKey(item), el);
  return el;
}

// A row of "Now and next": downloading (with its bar) or waiting.
function paintQueueItem(el, item, qi) {
  const id = `qi-${qi}`;
  if (el.id !== id) el.id = id;

  const artistAlbum = item.album
    ? `${item.artist || ''} • ${item.album}`
    : (item.artist || '');
  // Nothing below depends on anything outside this signature, so an item
  // whose signature is unchanged needs no DOM write at all.
  const removable = dlRemovable(item);
  const active = dlRunning(item);
  const paused = dlReadsPaused(item);
  const sig = [item.status, active, paused, item.progress, item.title, artistAlbum, removable].join('\u0000');
  if (el._sig === sig) return;
  el._sig = sig;

  const p = el._parts;
  const pct = Math.round(Math.max(0, Math.min(100, Number(item.progress) || 0)));

  // Kept, unseen, on a row that cannot be picked: the rows stay aligned.
  p.check.disabled = !removable;
  p.check.dataset.sel = `live:${dlKey(item)}`;
  p.check.setAttribute('aria-label', `Select ${item.title || ''}`);
  p.title.textContent  = item.title || '';
  p.artist.textContent = artistAlbum;
  p.pill.className = `qi-pill ${active ? 'active' : 'waiting'}`;
  p.pill.textContent = active ? `${pct}%` : paused ? 'Paused' : 'Waiting';
  p.bar.classList.toggle('hidden', !active);
  if (active) {
    p.fill.style.width = `${pct}%`;
    p.bar.setAttribute('aria-valuenow', String(pct));
    p.bar.setAttribute('aria-label', `Downloading ${item.title || ''}`);
  }
}

// The ring beside Queue in the sidebar: how far the batch has got while
// something downloads (finished, skipped and failed tracks count as done).
function updateQueueRing() {
  const ring = $('nav-queue-ring');
  if (!ring) return;
  const downloading = queue.some(q => q.status === 'active' || (q.status === 'waiting' && !q.paused));
  ring.classList.toggle('hidden', !downloading);
  if (!downloading) return;
  const sum = queue.reduce((n, q) =>
    n + (q.status === 'active' ? (q.progress || 0) : q.status === 'waiting' ? 0 : 100), 0);
  const pct = Math.round(sum / queue.length);
  ring.querySelector('.nav-ring-fill')?.setAttribute('stroke-dasharray', `${pct} 100`);
  ring.setAttribute('aria-label', `Download progress ${pct}%`);
}

function renderQueueNow() {
  updateQueueRing();
  const list = $('queue-list');
  if (!list) return;

  // Which staged items are listed depends on which jobs have rows.
  const jobRows = [...new Set(queue.map(q => q.job).filter(Boolean))].join();
  if (jobRows !== dlJobRows) {
    dlJobRows = jobRows;
    renderStaged();
  }

  // A track that just finished, one way or another, is now in the history
  // (and, if it failed, in the backend's list): read both again.
  const finished = queue.reduce((n, q) =>
    n + (q.status === 'done' || q.status === 'error' || q.status === 'skipped' ? 1 : 0), 0);
  if (finished > dlFinishedSeen) scheduleDownloadsReload();
  dlFinishedSeen = finished;

  const dock = $('queue-dock');
  if (queue.length === 0) {
    queueDockDismissed = false;
    queueStats = { downloaded:'0.00 MB', speed:'0.0 MB/s', eta:'' };
    if (dock) dock.classList.remove('visible');
    document.body.classList.remove('has-dock');

    list.replaceChildren();
    queueNodes.clear();
    const downloaded = $('qd-downloaded');
    const speed = $('qd-speed');
    if (downloaded) downloaded.textContent = queueStats.downloaded;
    if (speed) speed.textContent = 'Idle';
    const bar = $('qd-bar-fill');
    if (bar) bar.style.width = '0px';
    dock?.classList.remove('done');
    resetQueueDuration();
    // Queue just went empty (cleared, or its last item removed) — nothing
    // left for syncTrackRowsWithQueue() to match, so any row still carrying
    // dl-active/done/failed/skipped from before would otherwise be stuck.
    document.querySelectorAll('#track-rows .track-row').forEach(row => {
      row.classList.remove('dl-active', 'done', 'failed', 'skipped');
      row.style.removeProperty('--row-progress');
    });
    renderDecide();
    syncDownloadsPage();
    return;
  }

  // Closed with its ×: out of sight until the next download starts.
  // Not on the Downloads page, which says the same.
  const showDock = !queueDockDismissed && !$('view-queue')?.classList.contains('active');
  if (dock) dock.classList.toggle('visible', showDock);
  // Drives the bottom padding of #content (css/layout.css) under the bar.
  document.body.classList.toggle('has-dock', showDock);

  // Only what is still to do is listed here: failures are under "Needs a
  // decision", finished tracks under "Done".
  const visible = dlShownNow(dlSplit(queue));

  // Reconcile in place: existing nodes are moved at most once and dropped
  // only when they leave the list, so a filter keystroke or a progress tick
  // no longer rebuilds every row from scratch.
  const focused = document.activeElement;
  const refocus = focused && list.contains(focused) ? focused : null;
  let cursor = 0;
  const place = (node) => {
    if (list.children[cursor] !== node) list.insertBefore(node, list.children[cursor] || null);
    cursor++;
  };

  const { shown } = queueVisibleSlice(visible, queueRenderLimit);
  shown.forEach(([item, qi]) => {
    const el = queueItemNode(item);
    paintQueueItem(el, item, qi);
    place(el);
  });
  if (visible.length > shown.length) {
    let more = list.querySelector('.queue-show-more');
    if (!more) {
      more = document.createElement('button');
      more.type = 'button';
      more.className = 'queue-show-more act-btn secondary';
      more.addEventListener('click', showMoreQueueItems);
    }
    const left = visible.length - shown.length;
    more.textContent = `Show ${Math.min(left, QUEUE_RENDER_STEP)} more (${left} not shown)`;
    place(more);
  }

  while (list.children.length > cursor) list.removeChild(list.lastChild);
  if (refocus?.isConnected && document.activeElement !== refocus) refocus.focus({ preventScroll: true });

  // Drop the cached nodes of items that are no longer in the queue (removed
  // or cleared), otherwise the map would grow for the life of the session.
  if (queueNodes.size > queue.length) {
    const live = new Set(queue.map(dlKey));
    for (const key of [...queueNodes.keys()]) if (!live.has(key)) queueNodes.delete(key);
  }

  const done = queue.filter(q => q.status === 'done').length;

  // Sync the Dock indicators
  const downloaded = $('qd-downloaded');
  const speed = $('qd-speed');
  if (downloaded) downloaded.textContent = queueStats.downloaded;
  if (speed) {
    // A live rate only exists while a provider is reporting one. Printing
    // "0.00 MB/s" the rest of the time made a working download look stalled;
    // what is actually known then is how far through the queue we are.
    const rate = parseFloat(queueStats.speed);
    const active = queue.some(q => q.status === 'active');
    speed.textContent = rate > 0
      ? queueStats.speed + (queueStats.eta ? ` · ${queueStats.eta} left` : '')
      : active
        ? `Downloading ${done + 1} of ${queue.length}…`
        : dlPauseState() === 'resume' ? 'Paused'
        : `${done} of ${queue.length} done`;
  }
  const bar = $('qd-bar-fill');
  // The dock's meter has 24 LED steps of 8px (css/layout.css): whole steps
  // only, so a step is either lit or not.
  if (bar) bar.style.width = `${queue.length ? Math.round((done / queue.length) * 24) * 8 : 0}px`;
  dock?.classList.toggle('done', queue.length > 0 && done === queue.length);

  renderDecide();
  syncDownloadsPage();
  syncTrackRowsWithQueue();
}

// The bottom bar's ×. It only hides the bar: the queue, and what is still
// downloading, carry on and stay on the Queue page. The next download
// brings the bar back (startDownloadQueue).
let queueDockDismissed = false;

function dismissQueueDock() {
  queueDockDismissed = true;
  renderQueue();
}

// The bottom bar and the palette open the Downloads page.
function toggleQueueDrawer() {
  switchView('queue');
}

// ── Downloads page: what it says ────────────────────────────────────────────
// Pure, for tests. The title states the situation; the line under it carries
// only values that are real right now.
function dlHeader({ songs = 0, ready = 0, speed = '', eta = '', downloaded = '', elapsed = 0, paused = 0, pausing = false, waiting = 0 }) {
  const finishing = pausing ? 'Pausing… the current songs finish first' : '';
  const title = songs ? `${songs} song${songs === 1 ? '' : 's'} downloading`
    : waiting ? 'Waiting to start'
    : paused ? `${paused} song${paused === 1 ? '' : 's'} paused`
    : ready ? `${ready} ready to start`
      : 'Downloads';
  if (!songs && !waiting) return { title, sub: finishing };
  const seconds = Math.floor(elapsed);
  const clock = seconds >= 60 ? `${Math.floor(seconds / 60)}m ${seconds % 60}s` : `${seconds}s`;
  const sub = [
    finishing,
    waiting ? `${waiting} waiting` : '',
    paused ? `${paused} paused` : '',
    parseFloat(speed) > 0 ? speed : '',
    eta ? `${eta} left` : '',
    parseFloat(downloaded) > 0 ? `${downloaded} downloaded` : '',
    seconds > 0 ? `${clock} elapsed` : '',
  ].filter(Boolean).join(' · ');
  return { title, sub };
}

// Pure, for tests: the live queue by section. `now` and `failed` are
// [item, index] pairs.
function dlSplit(items) {
  const out = { now: [], failed: [], skipped: 0, done: 0 };
  items.forEach((item, i) => {
    if (item.status === 'error') out.failed.push([item, i]);
    else if (item.status === 'skipped') out.skipped++;
    else if (item.status === 'done') out.done++;
    else out.now.push([item, i]);
  });
  return out;
}

// Pure, for tests: whether any of `parts` holds what was typed.
function dlMatches(query, ...parts) {
  const q = String(query || '').trim().toLowerCase();
  return !q || parts.filter(Boolean).join(' ').toLowerCase().includes(q);
}

// The id a live row shares with the backend's key, "" when it has none: a
// link stands in for one (addToQueue), and so do made-up row ids.
function dlLiveId(item) {
  const id = String(item.spotify_id || '');
  return /:\/\/|^spotify:|^(queue|job)-/.test(id) ? '' : id;
}

// Pure, for tests: finds the backend's failed entry a live row stands for
// (core/failed_tracks.py track_key, then failure_key). Two ids that differ are
// two songs; title and artist decide only when one side has no id. Indexed
// once: a list of thousands is matched in one pass.
function dlMatcher(backend) {
  const norm = (s) => String(s || '').trim().toLowerCase();
  const name = (title, artist) => `${norm(title)}\u0000${norm(artist)}`;
  const byId = new Map(), byName = new Map(), unidentified = new Map();
  for (const t of backend) {
    const key = String(t.key).split('|')[0];
    const id = key.startsWith('id:') ? key.slice(3) : '';
    const n = name(t.title, t.artists);
    if (id && !byId.has(id)) byId.set(id, t);
    if (!id && !unidentified.has(n)) unidentified.set(n, t);
    if (!byName.has(n)) byName.set(n, t);
  }
  return (item) => byId.get(item.spotify_id)
    || (dlLiveId(item) ? unidentified : byName).get(name(item.title, item.artist))
    || null;
}

// The key that names this entry alone: without a collection, the bare track
// key would name the track in every one (core/failed_tracks.py).
function dlExactKey(failed) {
  return failed.source_url ? failed.key : `${failed.key}|`;
}

// Pure, for tests: everything waiting for a decision. A failed live row the
// backend also lists appears once, as the backend's entry; one it does not
// list (yet, or ever) stays.
function dlFailures(backend, liveFailed, stagedFailed) {
  const out = backend.map(t => ({
    id: `track:${t.key}`, kind: 'track', key: t.key, title: t.title || t.key,
    artist: t.artists || '', error: t.error || 'No error message',
    attempts: t.attempts || 1, canRetry: true,
  }));
  const listed = dlMatcher(backend);
  for (const item of liveFailed) {
    if (listed(item)) continue;
    out.push({
      id: `live:${dlKey(item)}`, kind: 'live', key: dlKey(item), title: item.title || '',
      artist: item.artist || '', error: 'The download failed. Logs has the details.',
      attempts: 0,
      // A restored background row has no tracklist here to download from.
      canRetry: !item.job || item.list != null,
    });
  }
  for (const item of stagedFailed) {
    out.push({
      id: `staged:${item.id}`, kind: 'staged', key: item.id, title: item.title || '',
      artist: item.subtitle || '', error: item.error || 'The download failed.',
      attempts: 0, canRetry: true,
    });
  }
  return out;
}

// ── Downloads page: state ───────────────────────────────────────────────────
const DL_DECIDE_STEP = 3;
//: The status tab shown: all, downloading, waiting, failed or done.
let dlTab = 'all';
let dlFailLimit = QUEUE_RENDER_STEP;
//: The ids of the rows ticked (`track:`, `live:`, `staged:`, `history:`).
//: Explicit, so a row that arrives later is never picked unseen.
const dlSelected = new Set();
//: A removal is made only when its Undo toast ends; its rows are hidden until then.
const DL_UNDO_MS = 8000;
let dlPending = null;
let dlSending = Promise.resolve(true);
const dlHidden = new Set();
let dlHiddenRev = 0;
let dlFinishedSeen = 0;
let dlReloadTimer = null;
let dlSkippedOpen = false;
//: startDownloadQueue is choosing its source; a second call asked meanwhile;
//: Stop all or Finish current is being asked.
let dlStarting = false;
let dlAgain = false;
let dlStopping = false;
//: Failed tracks a retry was asked for, with the attempts they had: they read
//: "Retrying" until the backend lists them as tried again, or not at all.
const dlRetrying = new Map();
let dlFailCache = null;
//: The server takes songs out of a download already sent, pauses and reorders
//: (get_download_queue's `controls`); without it none of that is offered.
let dlControls = false;
//: Its jobs by id, as last read, and those of them paused or pausing.
let dlJobs = new Map();
let dlHeldJobs = new Set();
const dlSeenJobs = new Set();
//: Counts songs put back after a removal: a queue read before is out of date.
let dlPutBacks = 0;
//: One read of the queue at a time: the calls made so far, whether one is out,
//: who awaits an answer, and whether a call came after a lost connection.
let dlCalls = 0;
let dlReading = false;
let dlWaiters = [];
let dlLost = false;
//: A read with no answer by then is given up.
const DL_READ_MS = 15000;
//: A song missing from its job is removed here, or has just finished and its
//: news is on the way: it goes only if it stays missing this long.
const DL_MISSING_MS = 2000;
let dlRecheck = null;
//: The batches sent while paused: one that runs after all frees the lists.
const dlPausedBatches = new Set();
//: The "downloading" number of the title, kept through the gap between songs.
const DL_STEADY_MS = 3000;
let dlSteady = { n: 0, at: 0 };
//: The batches this page sent: their rows are its own, never added again.
const dlSentBatches = new Set();
//: Rows of sent downloads being removed: not listed, the server may still say so.
const dlAway = new Set();
//: The background jobs that had rows when the staged list was last drawn.
let dlJobRows = '';
// What the live region has already said: null until the page has loaded.
let dlSaid = null;

const downloadsPageOpen = () => !!$('view-queue')?.classList.contains('active');

function loadDownloadsPage() {
  dlSaid = null;
  renderQueue();
  Promise.all([loadStaged(), loadFailedTracks(), loadHistory()]).then(() => {
    dlSaid = { failures: dlAllFailures().length, busy: dlBusy() };
    // On a phone the tab may be off the side of its strip.
    document.querySelector('#dl-tabs [aria-pressed="true"]')?.scrollIntoView({ block: 'nearest', inline: 'nearest' });
  });
}

// At most one read of the history and the failures per second, however fast
// the tracks finish.
function scheduleDownloadsReload() {
  if (dlReloadTimer) return;
  dlReloadTimer = setTimeout(() => {
    dlReloadTimer = null;
    if (!downloadsPageOpen()) return;
    loadHistory();
    loadFailedTracks();
  }, 1000);
}

// The staged items, without those being removed.
function dlItems() {
  const items = stagedState.items || [];
  return dlHidden.size ? items.filter(i => !dlHidden.has(`staged:${i.id}`)) : items;
}

// Built again only when one of its sources changed.
function dlAllFailures() {
  const items = stagedState.items;
  // A failed staged item stands for the failed rows of its job.
  const staged = new Set((items || []).filter(i => i.status === 'failed' && i.job_id).map(i => i.job_id));
  const errors = queue.filter(q => q.status === 'error' && !staged.has(q.job));
  const c = dlFailCache;
  if (c && c.backend === failedTracks && c.items === items && c.rev === dlHiddenRev && c.errors.length === errors.length
    && errors.every((e, i) => e === c.errors[i])) return c.out;
  const out = dlFailures(failedTracks, errors, (items || []).filter(i => i.status === 'failed'))
    .filter(f => !dlHidden.has(f.id));
  dlFailCache = { backend: failedTracks, items, errors, rev: dlHiddenRev, out };
  return out;
}

// What the filters leave of them: the Type select narrows staged items only.
function dlShownFailures() {
  const kinds = new Map((stagedState.items || []).map(i => [i.id, i.kind]));
  return dlAllFailures().filter(f =>
    dlMatches(queueSearch, f.title, f.artist)
    && (f.kind !== 'staged' || !stagedKind || kinds.get(f.key) === stagedKind));
}

// The failed entries a background job has a row still to do for.
function dlRowKeys() {
  const keys = new Set();
  const rows = queue.filter(q => q.job && (q.status === 'waiting' || q.status === 'active'));
  if (rows.length && failedTracks.length) {
    const listed = dlMatcher(failedTracks);
    for (const row of rows) {
      const entry = listed(row);
      if (entry) keys.add(entry.key);
    }
  }
  return keys;
}

// The failed entries being tried again: asked for here, or with such a row
// (after a reload only those are left).
function dlRetryingKeys() {
  return new Set([...dlRetrying.keys(), ...dlRowKeys()]);
}

// The staged items submitted and not listed as rows: once a job has rows on the
// page, they are what stands for its item.
function dlStagedRunning(items) {
  const jobs = new Set(queue.map(q => q.job).filter(Boolean));
  return (items || []).filter(i => i.status === 'running' && !jobs.has(i.job_id));
}

function dlInTab(status) {
  return dlTab === 'all' || dlTab === status;
}

// A sent row is 'active' with its batch, but `held` until the server says it
// started: until then it is waiting.
function dlRunning(q) {
  return q.status === 'active' && !q.held;
}

function dlWaiting(q) {
  return q.status === 'waiting' || (q.status === 'active' && !!q.held);
}

// Paused, or waiting in a job that is pausing and will not start it.
function dlReadsPaused(q) {
  return !!(q.paused || (q.pausing && dlWaiting(q)));
}

// Rows never sent can be taken out; sent ones only with `controls`, and only
// while they have not started.
function dlRemovable(q) {
  if (!q.job && !q.batch) return q.status === 'waiting';
  return dlControls && dlWaiting(q) && !q.progress;
}

// What the Pause button does now: 'pause', 'resume', or '' for no button.
function dlPauseState() {
  if (!dlControls) return '';
  if ([...dlJobs.values()].some(j => j.status !== 'paused' && !j.pausing)) return 'pause';
  return dlJobs.size || queue.some(q => q.status === 'waiting' && q.paused) ? 'resume' : '';
}

// Everything sent is paused: what is sent now waits too (until Resume or Stop).
function dlAllPaused() {
  return dlJobs.size > 0 && dlPauseState() === 'resume';
}

// The lists not sent yet, those hidden for Undo included.
function dlUnsent() {
  return queue.concat((dlPending?.rows || []).map(([q]) => q)).filter(q => q.status === 'waiting' && !q.job);
}

function dlHoldUnsent() {
  for (const q of dlUnsent()) q.paused = true;
}

function dlReleaseUnsent() {
  const held = dlUnsent().filter(q => q.paused);
  if (!held.length) return;
  for (const q of held) delete q.paused;
  renderQueue();
  startDownloadQueue();
}

// The live rows the tab and the search field leave.
function dlShownNow(split) {
  return split.now.filter(([i]) => dlInTab(dlRunning(i) ? 'downloading' : 'waiting')
    && dlMatches(queueSearch, i.title, i.artist, i.album));
}

// The same for the staged items still to do, running ones first.
function dlShownStaged() {
  const shown = visibleStaged();
  return dlStagedRunning(shown).concat(shown.filter(i => i.status === 'pending'))
    .filter(i => dlInTab(i.status === 'pending' || i.waiting ? 'waiting' : 'downloading'));
}

function dlHistory() {
  return dlHidden.size ? historyItems.filter(r => !dlHidden.has(`history:${r.id}`)) : historyItems;
}

// What the whole history holds, however much of it is loaded.
function dlDoneTotals() {
  let { tracks = 0, bytes = 0 } = historyTotals || {};
  if (dlHidden.size) {
    for (const r of historyItems) {
      if (r.success && dlHidden.has(`history:${r.id}`)) { tracks--; bytes -= r.bytes || 0; }
    }
  }
  return { tracks, bytes };
}

// The number on each tab, in songs, whatever the filters.
function dlCounts() {
  const c = { downloading: 0, waiting: 0, failed: 0, done: dlDoneTotals().tracks };
  for (const q of queue) {
    if (dlRunning(q)) c.downloading++;
    else if (dlWaiting(q)) c.waiting++;
  }
  const items = dlItems();
  for (const i of dlStagedRunning(items)) c[i.waiting ? 'waiting' : 'downloading'] += i.track_count || 1;
  for (const i of items) if (i.status === 'pending') c.waiting += i.track_count || 1;
  // A failure a job is running again is already counted by its row.
  const running = dlRowKeys();
  c.failed = dlAllFailures().filter(f => !(f.kind === 'track' && running.has(f.key))).length;
  c.all = c.downloading + c.waiting + c.failed + c.done;
  return c;
}

function renderDlTabs() {
  const counts = dlCounts();
  for (const [status, n] of Object.entries(counts)) {
    const el = $(`dl-count-${status}`);
    const text = n.toLocaleString('en-US');
    if (el.textContent !== text) el.textContent = text;
  }
  $('dl-count-failed').classList.toggle('failed', counts.failed > 0);
}

function setDlTab(tab) {
  dlTab = tab;
  dlSelected.clear();
  queueRenderLimit = QUEUE_RENDER_STEP;
  dlFailLimit = QUEUE_RENDER_STEP;
  document.querySelectorAll('#dl-tabs .dl-tab').forEach(btn => {
    btn.setAttribute('aria-pressed', String(btn.dataset.status === tab));
  });
  renderStaged();
  renderQueue();
}

// Something is downloading: a live row (a background job's included), a
// staged item, or a retry that shows no row of its own (the desktop window).
function dlJobPaused(id) {
  return dlJobs.get(id)?.status === 'paused';
}

// The retries asked for that no job row stands for (the desktop window).
function dlRetryingAlone() {
  if (!dlRetrying.size) return 0;
  const rows = dlRowKeys();
  return [...dlRetrying.keys()].filter(key => !rows.has(key)).length;
}

function dlBusy() {
  return queue.some(q => (q.status === 'waiting' && !q.paused) || q.status === 'active')
    || (stagedState.items || []).some(i => i.status === 'running' && !dlJobPaused(i.job_id))
    || dlRetryingAlone() > 0;
}

function dlAnnounce(text) {
  const region = $('dl-live');
  if (region) region.textContent = text;
}

// Only what changed in a way worth hearing: not the progress.
function announceDownloads() {
  if (!dlSaid) return;
  const failures = dlAllFailures().length;
  const busy = dlBusy();
  const fresh = failures - dlSaid.failures;
  const said = [
    fresh > 0 ? `${fresh} new ${fresh === 1 ? 'failure needs' : 'failures need'} a decision.` : '',
    dlSaid.busy && !busy ? (dlPauseState() === 'resume' ? 'Downloads paused.' : 'Downloads finished.') : '',
  ].filter(Boolean).join(' ');
  dlSaid = { failures, busy };
  if (said) dlAnnounce(said);
}

// How much of the tab the filters leave.
function dlSearchCount() {
  return dlShownNow(dlSplit(queue)).length
    + dlShownStaged().length
    + (dlInTab('failed') ? dlShownFailures().length : 0)
    + (dlInTab('done') ? visibleStaged().filter(i => i.status === 'done').length
      + dlHistory().length
      + linkHistory.filter(h => dlMatches(queueSearch, h.label, h.artist, h.url)).length : 0);
}

function announceSearch() {
  if (!queueSearch.trim()) return;
  const n = dlSearchCount();
  dlAnnounce(n ? `${n} ${n === 1 ? 'result' : 'results'}.` : 'Nothing matches.');
}

// innerHTML that leaves unchanged content alone, and keeps the keyboard focus
// on the same row and button (rows carry data-key). True when it redrew.
function dlSetHTML(el, html) {
  if (el._html === html) return false;
  const active = document.activeElement;
  let keep = null;
  if (active && el.contains(active)) {
    const row = active.closest('[data-key]');
    if (row) {
      keep = {
        key: row.dataset.key,
        at: [...el.querySelectorAll('[data-key]')].indexOf(row),
        button: [...row.querySelectorAll('button, input')].indexOf(active),
      };
    }
  }
  el.innerHTML = html;
  el._html = html;
  if (keep) {
    const rows = [...el.querySelectorAll('[data-key]')];
    // The row itself may be gone (skipped, removed): the one in its place.
    const row = rows.find(r => r.dataset.key === keep.key) || rows[Math.min(keep.at, rows.length - 1)];
    const target = (keep.button >= 0 && row?.querySelectorAll('button, input')[keep.button]) || row;
    target?.focus?.({ preventScroll: true });
  }
  return true;
}

// A drop between two songs is not said at once, or the title would flicker.
function dlSteadyCount(n, more) {
  const now = Date.now();
  if (n >= dlSteady.n || !more || now - dlSteady.at >= DL_STEADY_MS) dlSteady = { n, at: now };
  return dlSteady.n;
}

function updateDownloadsHeader() {
  const title = $('dl-title');
  if (!title) return;
  const items = dlItems();
  const running = dlStagedRunning(items);
  const now = dlSplit(queue).now.map(([item]) => item);
  const live = now.filter(item => !dlReadsPaused(item));
  const count = (list) => list.reduce((n, i) => n + (i.track_count || 1), 0);
  // As the tabs have it: downloading, and apart from it what is waiting. A
  // retry on desktop may show neither a row nor an item.
  let songs, waiting = 0, paused = 0;
  if (dlControls) {
    const idle = running.filter(i => dlJobPaused(i.job_id));
    songs = dlSteadyCount(live.filter(dlRunning).length
      + count(running.filter(i => !i.waiting)) + dlRetryingAlone(),
    live.some(dlWaiting) || running.some(i => i.waiting && !dlJobPaused(i.job_id)));
    waiting = live.filter(dlWaiting).length + count(running.filter(i => i.waiting && !dlJobPaused(i.job_id)));
    paused = now.length - live.length + count(idle);
  } else {
    songs = live.length + count(running) || dlRetrying.size;
  }
  const head = dlHeader({
    songs, waiting, paused,
    pausing: [...dlJobs.values()].some(j => j.pausing),
    ready: items.filter(i => i.status === 'pending').length,
    ...(live.length ? queueStats : {}),
    elapsed: live.length && queueStartTime ? (Date.now() - queueStartTime) / 1000 : 0,
  });
  if (title.textContent !== head.title) title.textContent = head.title;
  const sub = $('dl-sub');
  sub.textContent = head.sub;
  sub.classList.toggle('hidden', !head.sub);
}

// Which parts of the page there are. Nothing to do while another is open.
function syncDownloadsPage() {
  if (!$('dl-title') || !downloadsPageOpen()) return;
  updateDownloadsHeader();
  const split = dlSplit(queue);
  const items = dlItems();
  const pending = items.filter(i => i.status === 'pending');
  const downloading = dlBusy();
  $('sq-start-all').classList.toggle('hidden', !pending.length);
  $('dl-finish').classList.toggle('hidden', !downloading);
  const pause = dlPauseState();
  $('dl-stop').classList.toggle('hidden', !downloading && !pause);
  const button = $('dl-pause');
  button.classList.toggle('hidden', !pause);
  const label = pause === 'resume' ? 'Resume' : 'Pause';
  if (button.textContent !== label) {
    button.textContent = label;
    button.title = pause === 'resume' ? 'Start the paused downloads again'
      : 'Let the songs downloading now finish; no more start';
  }

  const finished = items.filter(i => i.status === 'done');
  const removing = dlHistory().length !== historyItems.length;
  const songs = removing ? dlHistory().length > 0 || dlDoneTotals().tracks > 0 : historyAny;
  const hasNow = split.now.length > 0 || pending.length > 0 || downloading;
  const hasDone = songs || linkHistory.length > 0 || split.skipped > 0
    || finished.length > 0 || !!historyError;
  const failures = dlAllFailures().length;
  const nothing = !hasNow && !hasDone && !failures;

  // Whether the tab has anything at all, then whether the filters leave some.
  const running = dlStagedRunning(items);
  const has = {
    all: true,
    downloading: split.now.some(([i]) => dlRunning(i)) || running.some(i => !i.waiting),
    waiting: split.now.some(([i]) => dlWaiting(i)) || pending.length > 0 || running.some(i => i.waiting),
    failed: failures > 0,
    done: hasDone,
  };
  const empty = !nothing && historyLoaded && !has[dlTab];
  const unmatched = !nothing && !empty && historyLoaded
    && !!(queueSearch.trim() || stagedKind) && !dlSearchCount();
  const note = $('dl-nomatch');
  const said = empty ? 'Nothing here.' : 'Nothing matches.';
  if (note.textContent !== said) note.textContent = said;
  note.classList.toggle('hidden', !empty && !unmatched);
  $('dl-tabs').classList.toggle('hidden', nothing);
  $('dl-toolbar').classList.toggle('hidden', nothing);
  $('dl-more').classList.toggle('hidden', nothing);
  $('dl-empty').classList.toggle('hidden', !(nothing && historyLoaded));

  const shownStaged = dlShownStaged();
  const shownPending = shownStaged.filter(i => i.status === 'pending').length;
  $('dl-start-shown').classList.toggle('hidden', !shownPending || shownPending === pending.length);
  $('dl-now').classList.toggle('hidden', !dlShownNow(split).length && !shownStaged.length);
  $('dl-done').classList.toggle('hidden', !dlInTab('done') || !hasDone || unmatched);
  renderSkipped(split.skipped);
  renderDlTabs();
  syncDlSelection();
  announceDownloads();
}

// "N skipped", and which ones on request.
function renderSkipped(count) {
  const hidden = !count || historyTab !== 'downloads';
  $('dl-skipped').classList.toggle('hidden', hidden);
  const text = count ? `${count} skipped, already in your library` : '';
  if ($('dl-skipped-text').textContent !== text) $('dl-skipped-text').textContent = text;
  const toggle = $('dl-skipped-show');
  toggle.textContent = dlSkippedOpen ? 'Hide' : 'Show';
  toggle.setAttribute('aria-expanded', String(dlSkippedOpen));
  const list = $('dl-skipped-list');
  list.classList.toggle('hidden', hidden || !dlSkippedOpen);
  if (hidden || !dlSkippedOpen) return;
  dlSetHTML(list, queue.filter(q => q.status === 'skipped').map(q =>
    `<li>${escHtml([q.title, q.artist].filter(Boolean).join(' — '))}</li>`).join(''));
}

function toggleSkipped() {
  dlSkippedOpen = !dlSkippedOpen;
  syncDownloadsPage();
}

// A row's checkbox; without an id, the room it would take.
function dlCheck(id, name = '') {
  return id ? `<label class="dl-ck"><input type="checkbox" class="dl-sel" data-sel="${escHtml(id)}" data-onchange="toggleDlSelect(this.dataset.sel, this.checked)" aria-label="Select ${escHtml(name)}"></label>`
    : '<span class="dl-ck"></span>';
}

function dlRowHTML(item, actions, note = '') {
  const kind = KIND_META[item.kind] || KIND_META.album;
  const cover = item.cover
    ? `<img src="${escHtml(item.cover)}" alt="" loading="lazy">`
    : `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">${kind.icon}</svg>`;
  const tracks = `${item.track_count} track${item.track_count === 1 ? '' : 's'}`;
  const meta = [kind.label, tracks, `added ${timeAgo(item.added_at)}`, note].filter(Boolean).join(' · ');
  return `<div class="dl-row" data-key="${escHtml(item.id)}">
      ${dlCheck(item.status === 'running' ? '' : `staged:${item.id}`, item.title)}
      <div class="pr-cover">${cover}</div>
      <div class="pr-main">
        <div class="pr-title">${escHtml(item.title)}</div>
        <div class="pr-sub">${escHtml(item.subtitle || (item.preview || []).join(', '))}</div>
        <div class="pr-meta">${escHtml(meta)}</div>
      </div>
      <div class="dl-row-actions">${actions}</div>
    </div>`;
}

function dlButton(label, call, id) {
  return `<button type="button" class="act-btn secondary" data-id="${escHtml(id)}" data-onclick="${call}">${label}</button>`;
}

// "Needs a decision". Rebuilt only when what it shows changes: progress ticks
// pass through here several times a second.
function renderDecide() {
  const section = $('dl-decide');
  if (!section || !downloadsPageOpen()) return;
  const failures = dlAllFailures();
  const retrying = dlRetryingKeys();
  const sig = [failures, queueSearch, stagedKind, dlTab, dlFailLimit, [...retrying].join('\n')];
  if (section._sig && sig.every((v, i) => v === section._sig[i])) return;
  section._sig = sig;

  const all = dlShownFailures();
  // All previews a few; the Failed tab lists them, a step at a time.
  const shown = all.slice(0, dlTab === 'failed' ? dlFailLimit : DL_DECIDE_STEP);
  section.classList.toggle('hidden', !all.length || !dlInTab('failed'));
  $('dl-decide-all').classList.toggle('hidden', all.length < 2);
  const retryable = all.filter(f => f.canRetry && !(f.kind === 'track' && retrying.has(f.key))).length;
  $('dl-retry-all').textContent = `Retry all ${retryable}`;
  $('dl-retry-all').classList.toggle('hidden', !retryable);
  $('dl-skip-all').textContent = `Skip all ${all.length}`;
  dlSetHTML($('dl-decide-list'), shown.map(f => {
    const tries = f.attempts ? `${f.attempts} ${f.attempts === 1 ? 'try' : 'tries'}` : '';
    const busy = f.kind === 'track' && retrying.has(f.key);
    return `<div class="dl-row dl-failure" data-key="${escHtml(f.id)}">
      ${dlCheck(f.id, f.title)}
      <div class="pr-main">
        <div class="pr-title">${escHtml(f.title)}</div>
        <div class="pr-sub">${escHtml(f.artist)}</div>
        <div class="dl-error">${escHtml(f.error)}${tries ? ` <span class="dl-tries">· ${tries}</span>` : ''}</div>
      </div>
      <div class="dl-row-actions">
        ${busy ? '<span class="dl-totals">Retrying…</span>'
          : f.canRetry ? dlButton('Retry', 'retryFailures([this.dataset.id])', f.id) : ''}
        ${dlButton('Skip', 'skipFailures([this.dataset.id])', f.id)}
      </div>
    </div>`;
  }).join(''));
  const more = $('dl-decide-more');
  more.classList.toggle('hidden', all.length <= shown.length);
  const left = all.length - shown.length;
  more.textContent = dlTab === 'failed'
    ? `Show ${Math.min(left, QUEUE_RENDER_STEP)} more (${left} not shown)` : `Show all ${all.length}`;
  dlCheckRows();
}

function showAllFailures() {
  if (dlTab !== 'failed') { setDlTab('failed'); return; }
  dlFailLimit += QUEUE_RENDER_STEP;
  renderDecide();
}

// "Retry all" and "Skip all" act on what the filters leave.
function retryShownFailures() {
  const retrying = dlRetryingKeys();
  return retryFailures(dlShownFailures()
    .filter(f => f.canRetry && !(f.kind === 'track' && retrying.has(f.key)))
    .map(f => f.id));
}

async function skipShownFailures() {
  const all = dlShownFailures();
  // More than the rows on screen: ask first.
  if (all.length > (dlTab === 'failed' ? dlFailLimit : DL_DECIDE_STEP)
    && !(await askConfirm(`Skip all ${all.length} failures? They are removed from the list.`,
      { title: 'Skip failures', ok: 'Skip all', danger: true }))) return;
  await skipFailures(all.map(f => f.id));
}

// The live rows these backend entries stand for go with them, or they would
// come back as failures of their own once the backend forgets the track.
function dropLiveFailures(entries) {
  const listed = dlMatcher(failedTracks);
  const keys = new Set(entries.filter(f => f.kind === 'track').map(f => f.key));
  const gone = new Set(entries.filter(f => f.kind === 'live').map(f => f.key));
  queue = queue.filter(item => item.status !== 'error'
    || !(gone.has(dlKey(item)) || keys.has(listed(item)?.key)));
}

// A row about to run again: the batch it failed in must not close it.
function dlForgetFailure(item) {
  delete item.batch;
  delete item.paused;
  // Kept by a restored row: it has no tracklist to be sent from.
  if (item.list != null) delete item.job;
}

// False when nothing was asked for.
async function retryFailures(ids) {
  if (!await dlCommitRemovals()) return false;
  const wanted = new Set(ids);
  const picked = dlAllFailures().filter(f => wanted.has(f.id) && f.canRetry);
  if (!picked.length) return false;
  // Asked once, before anything changes: cancelling leaves it all as it was.
  const config = await chooseProviderForBatch(buildConfig());
  if (!config) return false;
  const chosen = new Set(picked.map(f => f.id));
  const tracks = picked.filter(f => f.kind === 'track');
  const staged = picked.filter(f => f.kind === 'staged').map(f => f.key);
  const live = new Set(picked.filter(f => f.kind === 'live').map(f => f.key));
  if (tracks.length) {
    const byKey = new Map(failedTracks.map(t => [`track:${t.key}`, dlExactKey(t)]));
    const keys = [...chosen].map(id => byKey.get(id)).filter(Boolean);
    if (!await retryFailedTracks(keys, config)) return false;
  }
  if (staged.length) {
    await window.pywebview?.api?.retry_staged_items?.(staged);
    const res = await apiSafe(window.pywebview?.api?.start_staged_items?.(staged, config));
    if (res && !res.ok) showToast(res.error || 'Could not start it.', 'error');
    loadStaged();
  }
  if (live.size) {
    for (const item of queue) {
      if (!live.has(dlKey(item)) || (item.job && item.list == null)) continue;
      dlForgetFailure(item);
      // Kept on the row: a later batch of the same retry must not ask again.
      Object.assign(item, { status: 'waiting', progress: 0, config });
    }
    await startDownloadQueue();
  }
  renderQueue();
  return true;
}

function skipFailures(ids) {
  return dlRemove(ids);
}

// ── Downloads page: removing, with Undo ─────────────────────────────────────
function dlRedraw() {
  dlHiddenRev++;
  renderStaged();
  renderHistory();
  renderQueue();
}

// The rows go from the page at once; the backend is told when the toast ends.
async function dlRemove(ids) {
  // One Undo at a time: the removal before is made first.
  while (dlPending) await dlCommitRemovals();
  const wanted = new Set(ids);
  const failures = dlAllFailures().filter(f => wanted.has(f.id));
  const items = dlItems().filter(i => i.status !== 'running' && wanted.has(`staged:${i.id}`));
  const staged = items.map(i => i.id);
  const tracks = failedTracks.filter(t => wanted.has(`track:${t.key}`) && !dlHidden.has(`track:${t.key}`));
  const history = dlHistory().filter(r => wanted.has(`history:${r.id}`)).map(r => r.id);
  // Live rows are only this page's: they leave the queue now, and come back on
  // Undo. A failed staged item takes the failed rows of its job with it.
  const failed = new Set(failures.filter(f => f.kind === 'live').map(f => f.key));
  const jobs = new Set(items.filter(i => i.status === 'failed' && i.job_id).map(i => i.job_id));
  const rows = [];
  let live = 0;
  queue = queue.filter((q, at) => {
    const own = wanted.has(`live:${dlKey(q)}`) && (dlRemovable(q) || (q.status === 'error' && failed.has(dlKey(q))));
    if (!own && !(q.status === 'error' && jobs.has(q.job))) return true;
    if (own) live++;
    rows.push([q, at]);
    return false;
  });
  const n = tracks.length + staged.length + history.length + live;
  if (!n) return;
  const hidden = [
    ...tracks.map(t => `track:${t.key}`), ...staged.map(id => `staged:${id}`), ...history.map(id => `history:${id}`),
  ];
  hidden.forEach(id => dlHidden.add(id));
  // Songs of a download already sent: the server is told at once, or they
  // could start while the toast is up.
  const isSent = ([q]) => q.status !== 'error' && !!(q.job || q.batch);
  const removal = {
    hidden, failures, tracks, staged, history,
    rows: rows.filter(p => !isSent(p)), sent: rows.filter(isSent), kept: new Set(queue),
  };
  dlPending = removal;
  removal.toast = toastMgr.info(
    `${n.toLocaleString('en-US')} removed from the list${history.length ? '. The files stay where they are.' : ''}`,
    { duration: 0, action: { label: 'Undo', onClick: dlUndo } });
  removal.timer = setTimeout(dlCommitRemovals, DL_UNDO_MS);
  if (removal.sent.length) {
    for (const [q] of removal.sent) dlAway.add(q);
    removal.dropping = dlDropSent(removal);
  }
  dlRedraw();
}

// Asks the server to take songs out of their downloads, or with `drop` false
// to put them back. `pairs` are [row, place], sorted into what it did (`done`),
// what it was too late for, and, when the call failed, all of them.
async function dlDrop(pairs, drop) {
  const items = pairs.map(([q]) => ({ batch: q.batch || null, job: q.job || null, id: q.spotify_id }));
  const keyOf = (i) => [i.job, i.batch, i.id].join('\u0000');
  try {
    const res = await window.pywebview.api.drop_download_tracks(items, drop);
    if (!res?.ok) throw new Error(res?.error || 'The request was refused.');
    const changed = new Set((res.changed || []).map(keyOf));
    const done = [], late = [];
    pairs.forEach((pair, n) => (changed.has(keyOf(items[n])) ? done : late).push(pair));
    return { done, late, failed: [] };
  } catch (e) {
    showToast(`Could not ${drop ? 'remove' : 'bring back'}: ${e.message || e}`, 'error');
    logMessage('Could not change a download: ' + e, 'error-quiet');
    return { done: [], late: [], failed: pairs };
  }
}

// What the server would not drop goes back on the list at once.
async function dlDropSent(removal) {
  const { late, failed } = await dlDrop(removal.sent, true);
  if (!late.length && !failed.length) return;
  const back = late.concat(failed).sort((a, b) => a[1] - b[1]);
  const set = new Set(back);
  removal.sent = removal.sent.filter(p => !set.has(p));
  for (const [q] of back) dlAway.delete(q);
  // Without a job yet the server had not queued the batch: not started.
  const started = late.filter(([q]) => q.job);
  for (const [q] of started) {
    if (dlWaiting(q)) q.status = 'active';
    delete q.held;
  }
  dlPutBack(dlPlaces(back, removal.rows.concat(removal.sent)));
  const early = late.length - started.length;
  if (started.length) showToast(`${started.length.toLocaleString('en-US')} had already started.`, 'info');
  if (early) showToast(`${early.toLocaleString('en-US')} could not be removed yet. Try again in a moment.`, 'info');
  // Nothing left to undo.
  if (dlPending === removal && !removal.sent.length && !removal.rows.length && !removal.hidden.length) dlTakePending();
  dlRedraw();
  await restoreDownloadQueue();
}

// Undo of songs of a sent download: back only if the server takes them back.
async function dlTakeBack(removal) {
  await removal.dropping;
  if (!removal.sent.length) return;
  const { done, late } = await dlDrop(removal.sent, false);
  for (const [q] of removal.sent) dlAway.delete(q);
  const back = new Set(done);
  dlPutBack(dlPlaces(done, removal.sent.filter(p => !back.has(p))));
  if (late.length) showToast(`${late.length.toLocaleString('en-US')} could not come back.`, 'info');
  dlRedraw();
  await restoreDownloadQueue();
}

// Places in the list as it was, made places in one still without `missing`.
function dlPlaces(pairs, missing) {
  const gaps = missing.map(p => p[1]).sort((a, b) => a - b);
  let n = 0;
  return pairs.map(([row, at]) => {
    while (n < gaps.length && gaps[n] < at) n++;
    return [row, at - n];
  });
}

// [row, place] pairs, in order of place, back where they were.
function dlPutBack(pairs) {
  dlPutBacks++;
  const out = [];
  let next = 0;
  for (const [row, at] of pairs) {
    while (out.length < at && next < queue.length) out.push(queue[next++]);
    out.push(row);
  }
  queue = out.concat(queue.slice(next));
}

function dlBringBack(removal) {
  removal.hidden.forEach(id => dlHidden.delete(id));
  // A job that came meanwhile may be running a failed row's song again: that
  // new row stands for it. A row that was here all along is another one.
  const again = new Set(queue.filter(q => q.job && !removal.kept.has(q)).map(q => q.spotify_id));
  dlPutBack(removal.rows.filter(([row]) => !(row.status === 'error' && again.has(row.spotify_id))));
}

function dlTakePending() {
  const removal = dlPending;
  if (!removal) return null;
  dlPending = null;
  clearTimeout(removal.timer);
  toastMgr.dismiss(removal.toast);
  return removal;
}

function dlUndo() {
  const removal = dlTakePending();
  if (!removal) return;
  dlBringBack(removal);
  dlRedraw();
  // An unsent row only exists once its download was asked for (whatever adds
  // one starts it), so on an idle page one brought back would wait for ever.
  if (!dlStopping && !queue.some(q => q.status === 'active')
    && removal.rows.some(([q]) => q.status === 'waiting' && !q.job && !q.batch && !q.paused)) {
    startDownloadQueue();
  }
  if (removal.sent?.length) dlTakeBack(removal);
}

// Makes the removal that is waiting. Awaited by whatever must not run into its
// rows; false when the backend refused, and they are back.
function dlCommitRemovals() {
  const removal = dlTakePending();
  if (!removal) return dlSending;
  const sent = dlSendRemoval(removal);
  const all = Promise.all([dlSending, sent]).then(([before, now]) => before && now);
  dlSending = all;
  all.then(() => { if (dlSending === all) dlSending = Promise.resolve(true); });
  return all;
}

async function dlSendRemoval(removal) {
  const api = window.pywebview?.api;
  const { tracks, staged, history } = removal;
  // Songs of sent downloads are dropped already; the commit ends their Undo.
  const dropped = Promise.resolve(removal.dropping).then(() => {
    for (const [q] of removal.sent || []) dlAway.delete(q);
  });
  try {
    // All asked at once: on pagehide nothing after the first wait would run.
    const answers = await Promise.all([
      staged.length ? api?.remove_staged_items?.(staged) : null,
      tracks.length ? api?.clear_failed_tracks?.(tracks.map(dlExactKey)) : null,
      history.length ? api?.remove_download_history?.(history) : null,
      dropped,
    ]);
    const refused = answers.find(a => a?.ok === false);
    if (refused) throw new Error(refused.error || 'The request was refused.');
  } catch (e) {
    showToast(`Could not remove: ${e.message || e}`, 'error');
    logMessage('Could not remove from the Downloads list: ' + e, 'error-quiet');
    dlBringBack(removal);
    dlRedraw();
    await Promise.all([loadFailedTracks(), loadStaged(), loadHistory()]);
    return false;
  }
  dropLiveFailures(removal.failures);
  for (const t of tracks) dlRetrying.delete(t.key);
  // Out of this page's copies before they are shown again, then read afresh.
  const gone = new Set(removal.hidden);
  historyTotals = dlDoneTotals();
  failedTracks = failedTracks.filter(t => !gone.has(`track:${t.key}`));
  stagedState = { ...stagedState, items: (stagedState.items || []).filter(i => !gone.has(`staged:${i.id}`)) };
  historyItems = historyItems.filter(r => !gone.has(`history:${r.id}`));
  if (history.length) historyAny = historyItems.length > 0 || historyTotals.tracks > 0;
  removal.hidden.forEach(id => dlHidden.delete(id));
  dlRedraw();
  await Promise.all([loadFailedTracks(), loadStaged(), history.length ? loadHistory() : null]);
  return true;
}

// Best effort: a page closing may not let the calls through.
window.addEventListener?.('pagehide', () => { dlCommitRemovals(); });

// ── Downloads page: picking rows ────────────────────────────────────────────
// Every row of the tab and filters that can be acted on, drawn or not.
function dlSelectable() {
  const out = [];
  if (dlInTab('failed')) {
    const retrying = dlRetryingKeys();
    for (const f of dlShownFailures()) {
      out.push({ id: f.id, retry: f.canRetry && !(f.kind === 'track' && retrying.has(f.key)) });
    }
  }
  // `job` and `staged`: what "Move to top" can move; a running job cannot.
  for (const [q] of dlShownNow(dlSplit(queue))) {
    if (!dlRemovable(q)) continue;
    const status = dlControls && dlJobs.get(q.job)?.status;
    out.push({ id: `live:${dlKey(q)}`, job: status === 'queued' || status === 'paused' ? q.job : '' });
  }
  for (const i of dlShownStaged()) {
    if (i.status === 'pending') out.push({ id: `staged:${i.id}`, start: i.id, staged: dlControls ? i.id : '' });
  }
  if (dlInTab('done') && historyTab === 'downloads') {
    for (const i of visibleStaged()) if (i.status === 'done') out.push({ id: `staged:${i.id}` });
    if (!historyError) for (const r of dlHistory()) out.push({ id: `history:${r.id}` });
  }
  return out;
}

function dlCheckRows() {
  for (const box of $('view-queue')?.querySelectorAll?.('.dl-sel') || []) {
    const on = dlSelected.has(box.dataset.sel);
    if (box.checked !== on) box.checked = on;
  }
}

// The toolbar's filters give way to what can be done with the rows picked.
function syncDlSelection() {
  const can = dlSelectable();
  const ids = new Set(can.map(c => c.id));
  for (const id of dlSelected) if (!ids.has(id)) dlSelected.delete(id);
  const picked = can.filter(c => dlSelected.has(c.id));
  const n = picked.length;
  const all = $('dl-select-all');
  all.checked = n > 0 && n === can.length;
  all.indeterminate = n > 0 && n < can.length;
  all.disabled = !can.length;
  $('dl-fields').classList.toggle('hidden', n > 0);
  $('dl-selection').classList.toggle('hidden', !n);
  const say = (id, text) => { if ($(id).textContent !== text) $(id).textContent = text; };
  say('dl-picked', n ? `${n.toLocaleString('en-US')} selected` : '');
  for (const [id, verb, count] of [
    ['dl-sel-retry', 'Retry', picked.filter(c => c.retry).length],
    ['dl-sel-start', 'Start', picked.filter(c => c.start).length],
    ['dl-sel-remove', 'Remove', n],
  ]) {
    say(id, `${verb} ${count.toLocaleString('en-US')}`);
    $(id).classList.toggle('hidden', !count);
  }
  $('dl-sel-top').classList.toggle('hidden', !picked.some(c => c.job || c.staged));
  dlCheckRows();
}

function toggleDlSelect(id, on) {
  if (on) dlSelected.add(id);
  else dlSelected.delete(id);
  syncDlSelection();
}

function toggleDlSelectAll(on) {
  dlSelected.clear();
  if (on) for (const c of dlSelectable()) dlSelected.add(c.id);
  syncDlSelection();
}

function clearDlSelection() {
  // The bar goes with the selection: the focus would go with it.
  const held = $('dl-selection').contains(document.activeElement);
  dlSelected.clear();
  syncDlSelection();
  if (held) $('dl-select-all').focus();
}

async function retrySelected() {
  if (await retryFailures([...dlSelected])) clearDlSelection();
}

async function startSelected() {
  if (!await dlCommitRemovals()) return;
  const ids = dlSelectable().filter(c => c.start && dlSelected.has(c.id)).map(c => c.start);
  if (!ids.length) return;
  const config = await chooseProviderForBatch(buildConfig());
  if (!config) return;
  const res = await apiSafe(window.pywebview?.api?.start_staged_items?.(ids, config));
  if (!res?.ok) showToast(res?.error || 'Nothing to start.', 'info');
  else if (!dlAllPaused()) showToast(`Starting ${res.started} item${res.started === 1 ? '' : 's'}.`);
  clearDlSelection();
  loadStaged();
}

function removeSelected() {
  const ids = [...dlSelected];
  clearDlSelection();
  return dlRemove(ids);
}

// Whole downloads and pending items go first; a picked song takes its
// download with it.
async function moveSelected() {
  if (!await dlCommitRemovals()) return;
  const picked = dlSelectable().filter(c => dlSelected.has(c.id));
  const jobs = new Set(picked.map(c => c.job).filter(Boolean));
  const staged = picked.map(c => c.staged).filter(Boolean);
  if (!jobs.size && !staged.length) return;
  const ids = new Set(picked.map(c => c.id));
  const partly = queue.some(q => jobs.has(q.job) && dlWaiting(q) && !ids.has(`live:${dlKey(q)}`));
  const res = await apiSafe(window.pywebview?.api?.move_downloads_first?.([...jobs], staged));
  if (!res?.ok) {
    showToast(res?.error || 'Could not move them.', 'error');
    return;
  }
  clearDlSelection();
  showToast(partly ? 'Moved to the top. The whole download moved with the songs picked.' : 'Moved to the top.');
  await Promise.all([loadStaged(), restoreDownloadQueue()]);
}

async function toggleDlPause() {
  const resume = dlPauseState() === 'resume';
  const call = window.pywebview?.api?.[resume ? 'resume_downloads' : 'pause_downloads'];
  if (!call) return;
  // Before the call: a batch ending meanwhile must not start the next list.
  if (!resume) dlHoldUnsent();
  const res = await apiSafe(call());
  if (!res?.ok) {
    showToast(res?.error || `Could not ${resume ? 'resume' : 'pause'} the downloads.`, 'error');
    if (!resume) dlReleaseUnsent();
    return;
  }
  if (resume) dlReleaseUnsent();
  await restoreDownloadQueue();
}

// What "Clear finished" and "Remove everything queued" would take away.
function dlClearable() {
  const items = dlItems();
  return {
    finished: queue.filter(q => q.status === 'done' || q.status === 'skipped').length
      + items.filter(i => i.status === 'done').length,
    // Running songs stay.
    queued: queue.filter(dlRemovable).length
      + items.filter(i => i.status === 'pending').length,
  };
}

// The rare actions.
function openDownloadsMenu(anchor) {
  const failures = dlAllFailures().length;
  const { finished, queued } = dlClearable();
  const links = historyTab === 'fetches';
  openActionMenu(anchor, [
    { label: 'Export failed list', disabled: !failures, action: exportFailures },
    { label: 'Clear finished', disabled: !finished, action: clearFinished },
    '-',
    { label: 'Remove everything queued', danger: true, disabled: !queued, action: removeQueued },
    { label: links ? 'Clear opened links' : 'Clear history', danger: true,
      disabled: links ? !linkHistory.length : !historyAny, action: clearHistory },
  ]);
}

// What "Done" shows, never a failure.
async function clearFinished() {
  await dlCommitRemovals();
  queue = queue.filter(q => q.status !== 'done' && q.status !== 'skipped');
  renderQueue();
  await window.pywebview?.api?.clear_staged_queue?.('done');
  loadStaged();
}

async function removeQueued() {
  if (!(await askConfirm('Remove everything waiting in the queue? Downloads in progress keep going.', { title: 'Clear the queue', ok: 'Remove all', danger: true }))) return;
  await dlRemove([
    ...queue.filter(dlRemovable).map(q => `live:${dlKey(q)}`),
    ...dlItems().filter(i => i.status === 'pending').map(i => `staged:${i.id}`),
  ]);
}

// ── Downloads page: staged items ────────────────────────────────────────────
let stagedState = { items: [], counts: {}, running: false };
let stagedKind = '';

const KIND_META = {
  track:    { label: 'Track',    icon: '<path d="M9 18V5l12-2v13"/><circle cx="6" cy="18" r="3"/><circle cx="18" cy="16" r="3"/>' },
  album:    { label: 'Album',    icon: '<circle cx="12" cy="12" r="10"/><circle cx="12" cy="12" r="3"/>' },
  playlist: { label: 'Playlist', icon: '<path d="M21 15V6"/><path d="M18.5 18a2.5 2.5 0 1 0 0-5 2.5 2.5 0 0 0 0 5Z"/><path d="M12 12H3"/><path d="M16 6H3"/><path d="M12 18H3"/>' },
  artist:   { label: 'Artist',   icon: '<circle cx="12" cy="8" r="4"/><path d="M4 21v-1a6 6 0 0 1 6-6h4a6 6 0 0 1 6 6v1"/>' },
};

// "~42s" / "~3m05s" — the same format as core/progress.format_eta and
// Mornye's queue labels. Empty when there is no estimate.
function formatEta(seconds) {
  const s = Math.round(Number(seconds) || 0);
  if (s <= 0) return '';
  if (s < 60) return `~${s}s`;
  return `~${Math.floor(s / 60)}m${String(s % 60).padStart(2, '0')}s`;
}

function timeAgo(seconds) {
  const t = Number(seconds) || 0;
  if (!t) return '';
  const diff = Math.max(0, Date.now() / 1000 - t);
  if (diff < 60) return 'just now';
  if (diff < 3600) return `${Math.floor(diff / 60)} min ago`;
  if (diff < 86400) return `${Math.floor(diff / 3600)} h ago`;
  if (diff < 86400 * 7) return `${Math.floor(diff / 86400)} d ago`;
  return new Date(t * 1000).toLocaleDateString();
}

function formatSize(bytes) {
  const b = Number(bytes) || 0;
  if (!b) return '';
  const units = ['B', 'KB', 'MB', 'GB'];
  let v = b, u = 0;
  while (v >= 1024 && u < units.length - 1) { v /= 1024; u++; }
  return `${v.toFixed(v >= 100 || u === 0 ? 0 : 1)} ${units[u]}`;
}

async function loadStaged() {
  if (!window.pywebview?.api?.get_staged_queue) return;
  try {
    stagedState = await window.pywebview.api.get_staged_queue() || stagedState;
  } catch (e) { /* keep what is shown */ }
  renderStaged();
}

window.app_staged_queue_changed = function (state) {
  if (state && Array.isArray(state.items)) stagedState = state;
  renderStaged();
};

function setStagedKind(kind) {
  stagedKind = kind || '';
  dlSelected.clear();
  renderStaged();
  renderDecide();
}

function visibleStaged() {
  return dlItems().filter(item =>
    (!stagedKind || item.kind === stagedKind)
    && dlMatches(queueSearch, item.title, item.subtitle));
}

// Staged items: running then waiting under "Now and next", finished ones
// under "Done"; the failed ones are renderDecide's.
function renderStaged() {
  const pending = dlItems().filter(i => i.status === 'pending').length;
  const badge = $('nav-queue-badge');
  if (badge) { badge.textContent = pending; badge.classList.toggle('hidden', !pending); }

  const list = $('sq-list');
  if (!list) return;
  const shown = visibleStaged();
  dlSetHTML(list, dlShownStaged().map(item =>
    dlRowHTML(item, item.status === 'running'
      ? `<span class="dl-totals">${item.waiting ? 'Waiting' : 'Downloading'}</span>`
      : dlButton('Start', 'startStagedOne(this.dataset.id)', item.id)
        + dlButton('Remove', 'removeStaged(this.dataset.id)', item.id))).join(''));
  dlSetHTML($('dl-finished'), shown.filter(i => i.status === 'done').map(item =>
    dlRowHTML(item, dlButton('Queue again', 'retryStaged(this.dataset.id)', item.id)
      + dlButton('Remove', 'removeStaged(this.dataset.id)', item.id), 'finished')).join(''));
  renderDecide();
  syncDownloadsPage();
}

// ── Copy as CLI command (N2) ────────────────────────────────────────────────
// The TUI has a Command panel; here the album card copies the same thing:
// the `mornye …` line that downloads this link with the current settings
// (core/cli_preview.py gui_command, the same rendering the TUI uses).
async function copyText(text) {
  try {
    await navigator.clipboard.writeText(text);
    return true;
  } catch {
    // No async clipboard (an insecure origin, an old web view): the
    // selection route, which every engine still supports.
    const area = document.createElement('textarea');
    area.value = text;
    area.setAttribute('readonly', '');
    area.style.cssText = 'position:fixed;top:0;left:0;opacity:0;pointer-events:none;';
    document.body.appendChild(area);
    area.select();
    let ok = false;
    try { ok = document.execCommand('copy'); } catch { ok = false; }
    area.remove();
    return ok;
  }
}

async function copyCliCommand() {
  const api = window.pywebview?.api;
  const url = String(currentUrl || '').trim();
  if (!/^(https?:|spotify:)/i.test(url)) {
    toastMgr.error('Open a link first: a search has no command line.', { title: 'Nothing to copy' });
    return;
  }
  if (typeof api?.get_cli_command !== 'function') {
    toastMgr.error('This build cannot build the command.', { title: 'Copy as CLI command' });
    return;
  }
  if (!(await settingsReady())) return;
  const res = await apiSafe(api.get_cli_command(url, buildConfig()));
  if (!res || res.status !== 'ok') {
    toastMgr.error(res?.error || 'Could not build the command.', { title: 'Copy as CLI command' });
    return;
  }
  if (await copyText(res.command)) {
    toastMgr.success('Paste it in a terminal to run the same download.', { title: 'Command copied', duration: 3000 });
  } else {
    logMessage(res.command, 'info');
    toastMgr.info('The clipboard is not available; the command is in Logs.', { title: 'Copy as CLI command' });
  }
}

async function addToStagedQueue() {
  if (!window.pywebview?.api?.add_to_staged_queue) return;
  const checked = [...document.querySelectorAll('.track-cb:checked')].map(cb => parseInt(cb.value));
  const shown = checked.length ? checked : currentTracks.map((_, i) => i);
  if (!shown.length) { setStatus('No tracks loaded.'); return; }
  // Rows can be sorted: the server is told each song's place in its list.
  // Ticks over several pages arrive with the current page first.
  const indices = shown.map(i => currentTracks[i]?._originalIndex ?? i).sort((a, b) => a - b);
  const listId = currentTracks[0]?.list_id ?? null;
  const coverImg = document.querySelector('#album-cover img');
  const bg = $('album-cover')?.style.backgroundImage || '';
  const info = {
    kind: detectUrlType(currentUrl) || (indices.length === 1 ? 'track' : 'album'),
    title: ($('album-title')?.textContent || '').trim(),
    subtitle: ($('album-artist')?.textContent || '').trim().replace(/^—$/, ''),
    cover: coverImg?.src || (bg.match(/url\(["']?(.*?)["']?\)/) || [])[1] || '',
    source_url: currentUrl || '',
  };
  try {
    const res = await window.pywebview.api.add_to_staged_queue(indices, info, listId);
    if (res?.ok) {
      showToast(`Added "${res.item.title}" to the queue (${res.item.track_count} track${res.item.track_count === 1 ? '' : 's'}).`);
      // Into the Logs panel only: the toast above already says it, and an
      // 'ok' line would raise a second one with the same news.
      logMessage(`Queued for later: ${res.item.title}`);
    } else {
      showToast(res?.error || 'Could not add to the queue.', 'error');
    }
  } catch (e) {
    showToast('Could not add to the queue: ' + e, 'error');
  }
}

async function startStaged(onlyShown) {
  if (!window.pywebview?.api?.start_staged_items) return;
  if (!await dlCommitRemovals()) return;
  const ids = onlyShown ? visibleStaged().filter(i => i.status === 'pending').map(i => i.id) : [];
  if (onlyShown && !ids.length) { showToast('Nothing waiting among the items shown.', 'info'); return; }
  const config = await chooseProviderForBatch(buildConfig());
  if (!config) return;
  const res = await apiSafe(window.pywebview.api.start_staged_items(ids, config));
  if (!res?.ok) showToast(res?.error || 'Nothing to start.', 'info');
  else if (!dlAllPaused()) showToast(`Starting ${res.started} item${res.started === 1 ? '' : 's'}.`);
  loadStaged();
}

async function stopAllDownloads() {
  const stop = window.pywebview?.api?.stop_all_downloads;
  if (typeof stop !== 'function') {
    showToast('Stop all is unavailable in this client.', 'error');
    return;
  }
  dlStopping = true;
  try {
    const result = await stop();
    if (!result?.ok) throw new Error(result?.error || 'The stop request failed.');
    showToast(
      `Stopping ${result.stopped} active download(s); cancelled ${result.cancelled_pending} queued download(s).`,
      'info',
    );
    logMessage('Stop-all requested.', 'warning');
    await dlAfterStop();
  } catch (error) {
    showToast(`Could not stop downloads: ${error}`, 'error');
  }
  dlStopping = false;
}

async function finishCurrentDownloads() {
  const finish = window.pywebview?.api?.finish_current_downloads;
  if (typeof finish !== 'function') {
    showToast('Finish current is unavailable in this client.', 'error');
    return;
  }
  dlStopping = true;
  try {
    const result = await finish();
    if (!result?.ok) throw new Error(result?.error || 'The request failed.');
    showToast(
      result.finishing
        ? `Finishing the tracks in progress, then stopping. Cancelled ${result.cancelled_pending} queued download(s).`
        : `Nothing is downloading. Cancelled ${result.cancelled_pending} queued download(s).`,
      'info',
    );
    logMessage('Finish-current requested: no further tracks will start.', 'warning');
    await dlAfterStop();
  } catch (error) {
    showToast(`Could not finish downloads: ${error}`, 'error');
  }
  dlStopping = false;
}

// Retries are cancelled with everything else, and what was never sent will
// not be. What was sent is reported batch by batch (app_download_batch_ended).
async function dlAfterStop() {
  dlRetrying.clear();
  // Undo must not bring back rows the stop would have dropped.
  await dlCommitRemovals();
  queue = queue.filter(q => !(q.status === 'waiting' && !q.job));
  await restoreDownloadQueue();
  renderQueue();
}

async function startStagedOne(id) {
  if (!await dlCommitRemovals()) return;
  const config = await chooseProviderForBatch(buildConfig());
  if (!config) return;
  const res = await apiSafe(window.pywebview?.api?.start_staged_items?.([id], config));
  if (res && !res.ok) showToast(res.error || 'Could not start it.', 'error');
  loadStaged();
}

function removeStaged(id) {
  return dlRemove([`staged:${id}`]);
}

async function retryStaged(id) {
  if (!await dlCommitRemovals()) return;
  await window.pywebview?.api?.retry_staged_items?.([id]);
  loadStaged();
}

// ── Downloads page: Done ────────────────────────────────────────────────────
// What was downloaded (download_log), or the links that were opened.
const HISTORY_FIRST = 20;
const HISTORY_STEP = 100;
let historyTab = 'downloads';
let historySearchTimer = null;
let historyLimit = HISTORY_FIRST;
let historyRead = 0;
let historyLoaded = false;
let historyError = '';
let linkError = '';
let historyAny = false;
let historyItems = [];
let historyTotals = {};
let linkHistory = [];
const historyThumbs = new Map();

function setHistoryTab(tab) {
  historyTab = tab;
  historyLimit = HISTORY_FIRST;
  dlSelected.clear();
  document.querySelectorAll('#dl-done .seg-tab').forEach(btn => {
    const on = btn.dataset.tab === tab;
    btn.classList.toggle('active', on);
    btn.setAttribute('aria-selected', String(on));
  });
  $('hist-sort-wrap')?.classList.toggle('hidden', tab !== 'downloads');
  // Finished queue items and skipped tracks are songs, not links.
  $('dl-finished')?.classList.toggle('hidden', tab !== 'downloads');
  syncDownloadsPage();
  renderHistory();
}

function onDownloadsSearch(value) {
  queueSearch = value || '';
  dlSelected.clear();
  queueRenderLimit = QUEUE_RENDER_STEP;
  dlFailLimit = QUEUE_RENDER_STEP;
  historyLimit = HISTORY_FIRST;
  renderQueue();
  renderStaged();
  clearTimeout(historySearchTimer);
  historySearchTimer = setTimeout(() => loadHistory().then(announceSearch), 180);
}

function onHistorySort() {
  historyLimit = HISTORY_FIRST;
  loadHistory();
}

function showMoreHistory() {
  historyLimit += HISTORY_STEP;
  renderHistory();
}

// The two lists are read side by side: one failing leaves the other.
async function loadHistory() {
  if (!$('hist-list') || !window.pywebview?.api) return;
  const read = ++historyRead;
  const q = queueSearch.trim();
  const api = window.pywebview.api;
  const [songs, links] = await Promise.allSettled([
    (async () => api.get_download_history(q, $('hist-sort')?.value || 'newest', 500))(),
    (async () => api.get_history())(),
  ]);
  if (read !== historyRead) return;
  if (songs.status === 'fulfilled') {
    historyItems = songs.value?.items || [];
    historyTotals = songs.value?.totals || {};
    historyAny = historyItems.length > 0 || historyTotals.tracks > 0 || (!!q && historyAny);
    historyError = '';
  } else {
    historyError = String(songs.reason);
  }
  if (links.status === 'fulfilled') {
    linkHistory = links.value || [];
    linkError = '';
  } else {
    linkError = String(links.reason);
  }
  historyLoaded = true;
  renderHistory();
  syncDownloadsPage();
}

function renderHistory() {
  const list = $('hist-list');
  if (!list) return;
  const more = $('hist-more');
  const error = historyTab === 'downloads' ? historyError : linkError;
  if (error) {
    dlSetHTML(list, errorStateHTML(describeError(error, 'History'), 'loadHistory()'));
    $('hist-totals').textContent = '';
    more.classList.add('hidden');
    return;
  }
  const q = queueSearch.trim();
  let total;
  if (historyTab === 'downloads') {
    const items = dlHistory();
    total = items.length;
    renderDownloadHistory(items.slice(0, historyLimit), dlDoneTotals(), q);
  } else {
    const found = linkHistory.filter(h => dlMatches(q, h.label, h.artist, h.url));
    total = found.length;
    renderFetchHistory(found.slice(0, historyLimit), q, total);
  }
  more.classList.toggle('hidden', total <= historyLimit);
  dlCheckRows();
}

function renderDownloadHistory(items, totals, q) {
  const list = $('hist-list');
  const tot = $('hist-totals');
  if (tot) tot.textContent = totals.tracks ? `${totals.tracks} tracks · ${formatSize(totals.bytes)}` : '';
  if (!items.length) {
    dlSetHTML(list, q
      ? '<p class="dl-note">No downloads match.</p>'
      : '<p class="dl-note">No downloads yet.</p>');
    return;
  }
  // The rows group by day (Today, Yesterday…) when they are in date order,
  // and read as columns: the .m-only cells below
  // (css/components/tracklist.css shows them).
  const byDate = ['newest', 'oldest'].includes($('hist-sort')?.value || 'newest');
  let lastGroup = '';
  const drawn = dlSetHTML(list, items.map(r => {
    const meta = [r.provider, r.format ? r.format.toUpperCase() : '', formatSize(r.bytes), timeAgo(r.downloaded_at)]
      .filter(Boolean).join(' · ');
    const day = historyDay(r.downloaded_at);
    const head = byDate && day.group !== lastGroup ? `<div class="m-only m-group-label">${escHtml(day.group)}</div>` : '';
    lastGroup = day.group;
    return `${head}<div class="page-row${r.success ? '' : ' status-failed'}" data-key="${Number(r.id)}">
      ${dlCheck(`history:${r.id}`, r.title || 'Untitled')}
      <div class="pr-cover" data-thumb="${escHtml(r.success ? r.file_path || '' : '')}">${historyThumbs.has(r.file_path) && r.success
        ? `<img src="${escHtml(historyThumbs.get(r.file_path))}" alt="">`
        : `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">${KIND_META.track.icon}</svg>`}</div>
      <div class="pr-main" title="${escHtml(r.file_path || '')}">
        <div class="pr-title">${escHtml(r.title || 'Untitled')}</div>
        <div class="pr-sub">${escHtml([r.artist, r.album].filter(Boolean).join(' · '))}</div>
        <div class="pr-meta" title="${escHtml(r.file_path || '')}">${escHtml(meta)}</div>
        <div class="m-only m-h-artist">${escHtml(r.artist || '')}</div>
      </div>
      <span class="m-only m-h-album">${escHtml(r.album || '')}</span>
      <span class="m-only m-h-q">${r.format ? `<span class="m-q">${escHtml(r.format.toUpperCase())}</span>` : ''}</span>
      <span class="m-only m-h-size${r.success ? '' : ' failed'}">${r.success ? escHtml(formatSize(r.bytes)) : 'Failed'}</span>
      <span class="m-only m-h-when" title="${escHtml(new Date((r.downloaded_at || 0) * 1000).toLocaleString())}">${escHtml(day.when)}</span>
      ${r.success ? '' : '<span class="status-pill failed">Failed</span>'}
      <div class="pr-actions">
        <button type="button" class="row-btn" title="Remove from history" data-onclick="removeDownloadHistory(${Number(r.id)})"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/></svg></button>
      </div>
    </div>`;
  }).join(''));
  if (drawn) fillHistoryCovers(list);
}

// The day a download belongs to, for the music look's History: its group
// (Today, Yesterday, This Week, then the month) and the time shown in the
// row (the clock today and yesterday, the weekday this week, else the date).
function historyDay(seconds) {
  const d = new Date((Number(seconds) || 0) * 1000);
  const start = new Date(); start.setHours(0, 0, 0, 0);
  const days = Math.floor((start - new Date(d.getFullYear(), d.getMonth(), d.getDate())) / 86400000);
  const clock = d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
  if (days <= 0) return { group: 'Today', when: clock };
  if (days === 1) return { group: 'Yesterday', when: clock };
  if (days < 7) return { group: 'Earlier This Week', when: d.toLocaleDateString('en-GB', { weekday: 'short' }) };
  return {
    group: d.toLocaleDateString('en-GB', { month: 'long', year: 'numeric' }),
    when: d.toLocaleDateString('en-GB', { day: 'numeric', month: 'short' }),
  };
}

// History shows each file's own cover, read from the file
// (get_track_thumbs, as the Library does).
// Only the first rows ask, the ones that are on screen.
async function fillHistoryCovers(list) {
  const api = window.pywebview?.api;
  if (typeof api?.get_track_thumbs !== 'function') return;
  const cells = [...list.querySelectorAll('.pr-cover[data-thumb]')].filter((c) => c.dataset.thumb).slice(0, 120);
  if (!cells.length) return;
  let thumbs = {};
  try { thumbs = (await api.get_track_thumbs([...new Set(cells.map((c) => c.dataset.thumb))], 96)) || {}; } catch (e) { return; }
  for (const cell of cells) {
    const src = thumbs[cell.dataset.thumb];
    if (src) historyThumbs.set(cell.dataset.thumb, src);
    if (src && cell.isConnected) cell.innerHTML = `<img src="${escHtml(src)}" alt="" loading="lazy">`;
  }
}

function renderFetchHistory(items, q, total) {
  const list = $('hist-list');
  const tot = $('hist-totals');
  if (tot) tot.textContent = total ? `${total} link${total === 1 ? '' : 's'}` : '';
  if (!items.length) {
    dlSetHTML(list, q
      ? '<p class="dl-note">No links match.</p>'
      : '<p class="dl-note">Links you open on Home show up here.</p>');
    return;
  }
  const drawn = dlSetHTML(list, items.map((h, idx) => {
    const kind = h.url_type || detectUrlType(h.url || '');
    const km = KIND_META[kind] || KIND_META.album;
    const cover = h.cover
      ? `<img src="${escHtml(h.cover)}" alt="" loading="lazy">`
      : `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">${km.icon}</svg>`;
    const meta = [km.label, h.track_count ? `${h.track_count} tracks` : '', timeAgo(h.at)].filter(Boolean).join(' · ');
    return `<div class="page-row clickable" role="button" tabindex="0" data-activate data-idx="${idx}" data-key="${escHtml(h.url || '')}" title="Open this link again">
      <div class="pr-cover">${cover}</div>
      <div class="pr-main">
        <div class="pr-title">${escHtml(h.label || h.url || '—')}</div>
        <div class="pr-sub">${escHtml(h.artist || '')}</div>
        <div class="pr-meta">${escHtml(meta)}</div>
      </div>
      <div class="pr-actions">
        <button type="button" class="row-btn" title="Remove from history" data-remove="${idx}"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/></svg></button>
      </div>
    </div>`;
  }).join(''));
  if (!drawn) return;
  list.querySelectorAll('.page-row.clickable').forEach(row => {
    const h = items[Number(row.dataset.idx)];
    row.addEventListener('click', (ev) => {
      if (ev.target.closest('[data-remove]')) {
        ev.stopPropagation();
        window.pywebview?.api?.remove_history_item?.(h.url);
        setTimeout(() => { loadHistory(); window.pywebview?.api?.get_history?.().then(renderRecent); }, 150);
        return;
      }
      switchView('home');
      $('urlInput').value = normalizeHistoryUrl(h.url || '');
      onFetch();
    });
  });
}

function removeDownloadHistory(id) {
  return dlRemove([`history:${id}`]);
}

async function clearHistory() {
  const what = historyTab === 'downloads' ? 'the download history (your files stay where they are)' : 'the list of fetched links';
  if (!(await askConfirm(`Clear ${what}?`, { title: 'Clear history', ok: 'Clear', danger: true }))) return;
  await dlCommitRemovals();
  if (historyTab === 'downloads') await window.pywebview?.api?.clear_download_history?.();
  else {
    await window.pywebview?.api?.clear_fetch_history?.();
    window.pywebview?.api?.get_history?.().then(renderRecent);
  }
  loadHistory();
}

// ── Tracks still missing ─────────────────────────────────────────────────
// The backend's list (core/failed_tracks.py): every track that failed and has
// not downloaded since, across runs and restarts. Unlike `queue`, it is not
// this page's memory, so it is re-read rather than kept in step by hand.
let failedTracks = [];

async function loadFailedTracks() {
  if (!window.pywebview?.api?.get_failed_tracks) return;
  try {
    const doc = await window.pywebview.api.get_failed_tracks();
    failedTracks = Array.isArray(doc?.tracks) ? doc.tracks : [];
    // Tried again, or gone: no longer "Retrying".
    const attempts = new Map(failedTracks.map(t => [t.key, t.attempts]));
    for (const [key, before] of dlRetrying) {
      if (!attempts.has(key) || attempts.get(key) > before) dlRetrying.delete(key);
    }
  } catch (e) {
    console.warn('[failed-tracks] could not load the list:', e);
    return;
  }
  renderFailedTracks();
}

function renderFailedTracks() {
  renderDecide();
  syncDownloadsPage();
}

// Rebuilds the rows of downloads the backend is still working through: in
// --web mode a reload starts the page with an empty queue while the
// persisted job queue keeps running (issue #309). Rows carry their job id;
// a row whose job is no longer queued or running is closed here, as
// app_background_download_finished cannot tell which rows were its own.
// The connection was down, and what was said meanwhile is gone: apply the ends
// the server kept. A row it knows nothing about any more is a failure to look
// at, never one that stays downloading or just disappears.
function dlSettleLost(jobs, open, ended) {
  const unfinished = (q) => (q.status === 'waiting' || q.status === 'active') && !!(q.batch || q.job);
  const of = (news) => (q) => (news.batch && q.batch === news.batch) || (news.job && q.job === news.job);
  const listed = (q) => jobs.some(j => j.id === q.job || (q.batch && j.batch === q.batch));
  const known = new Set();
  for (const news of ended) {
    const rows = queue.filter(q => unfinished(q) && of(news)(q));
    if (!rows.length) continue;
    rows.forEach(q => known.add(q));
    // A job still listed (paused, or queued again) has not ended for good.
    window.app_download_batch_ended(rows.some(listed) ? { ...news, rest: 'running' } : news);
  }
  for (const q of queue) {
    if (unfinished(q) && !known.has(q) && !listed(q) && !open.includes(q.batch)) q.status = 'error';
  }
  if (!queue.some(q => q.status === 'active')) isDownloading = false;
}

// The rows of the jobs take the order the server runs them in, in the places
// job rows hold; the others stay where they are.
function dlOrderRows(jobs) {
  const order = new Map(jobs.map((j, i) => [j.id, i]));
  const sorted = queue.filter(q => order.has(q.job)).sort((a, b) => order.get(a.job) - order.get(b.job));
  let next = 0;
  queue = queue.map(q => (order.has(q.job) ? sorted[next++] : q));
}

// Never two reads at once, so an older answer cannot follow a newer one. A call
// made while one is out is answered by the next. The promise is kept by the
// first answer applied; reading goes on without it.
function restoreDownloadQueue(lost = false) {
  dlCalls++;
  dlLost = dlLost || lost;
  const applied = new Promise(resolve => dlWaiters.push(resolve));
  if (!dlReading) {
    dlReading = true;
    dlReadQueue().catch(e => console.warn('[queue] could not show the download queue:', e));
  }
  return applied;
}

function dlSettleReads() {
  for (const resolve of dlWaiters.splice(0)) resolve();
}

// The answer, or an error when none comes in time: a late one is not heard.
function dlAskQueue(api) {
  let timer;
  const late = new Promise((_, reject) => { timer = setTimeout(() => reject(new Error('No answer')), DL_READ_MS); });
  return Promise.race([api.get_download_queue(), late]).finally(() => clearTimeout(timer));
}

async function dlReadQueue() {
  let passed = 0;
  try {
    for (;;) {
      const api = window.pywebview?.api;
      if (!api?.get_download_queue) return;
      const call = dlCalls, putBacks = dlPutBacks;
      let answer;
      try {
        answer = (await dlAskQueue(api)) || {};
      } catch (e) {
        console.warn('[queue] could not restore the download queue:', e);
        if (call === dlCalls) return;
        continue;
      }
      // Songs came back meanwhile: this answer may not have them yet. Or it was
      // asked again: but not for ever, a song can finish faster than a read.
      if (putBacks !== dlPutBacks || (call !== dlCalls && ++passed < 3)) continue;
      const lost = dlLost;
      dlLost = false;
      passed = 0;
      if (Array.isArray(answer.jobs)) dlApplyQueue(answer, lost);
      dlSettleReads();
      if (call === dlCalls) return;
    }
  } finally {
    dlReading = false;
    dlSettleReads();
  }
}

function dlApplyQueue({ jobs, open = [], ended = [], controls }, lost) {
  const wasPaused = dlAllPaused();
  dlControls = controls === true;
  dlJobs = new Map(dlControls ? jobs.map(j => [j.id, { status: j.status, pausing: !!j.pausing }]) : []);
  if (lost) dlSettleLost(jobs, open, ended);
  // A download asked for while paused: say so, or the click looks ignored.
  if (wasPaused && jobs.some(j => j.status === 'paused' && !dlSeenJobs.has(j.id))) {
    showToast('Downloads are paused. Press Resume to start.', 'info');
  }
  for (const j of jobs) dlSeenJobs.add(j.id);
  const live = new Map(jobs.map(j => [j.id, j]));
  const batches = new Map(jobs.filter(j => j.batch).map(j => [j.batch, j.id]));
  const gone = new Set();
  // The songs each job still lists.
  const listed = new Map(dlControls ? jobs.map(j => [j.id, new Set(j.tracks.map(t => t.id))]) : []);
  let missing = false;
  for (const q of queue) {
    // A row this page sent turns out to be a job's.
    if (!q.job && q.batch && batches.has(q.batch) && (q.status === 'waiting' || q.status === 'active')) {
      q.job = batches.get(q.batch);
    }
    if (!q.job) continue;
    const job = live.get(q.job);
    if (job) {
      q.paused = job.status === 'paused';
      q.pausing = dlControls && !!job.pausing;
      if (q.paused && q.status === 'active') Object.assign(q, { status: 'waiting', progress: 0 });
      // Not started and not listed: removed somewhere else.
      // A made-up id cannot be looked for.
      if (dlWaiting(q) && !q.progress && !/^(job|queue)-/.test(q.spotify_id)
        && listed.has(q.job) && !listed.get(q.job).has(q.spotify_id)) {
        q.missingAt = q.missingAt || Date.now();
        if (Date.now() - q.missingAt >= DL_MISSING_MS) gone.add(q);
        else missing = true;
      } else {
        delete q.missingAt;
      }
    } else if (q.status === 'waiting' || q.status === 'active') {
      // Gone without a word about this track: not downloaded.
      gone.add(q);
    }
  }
  if (gone.size) queue = queue.filter(q => !gone.has(q));
  // A track already on its way, or already a row of this job, is not added.
  // A finished or failed row of it gives way to the job that runs it again.
  const byTrack = new Map();
  for (const q of queue) {
    if (!q.spotify_id) continue;
    if (!byTrack.has(q.spotify_id)) byTrack.set(q.spotify_id, []);
    byTrack.get(q.spotify_id).push(q);
  }
  const stale = new Set();
  const added = [];
  // Songs being removed here, under the job or batch the server knows them by.
  const away = new Set([...dlAway].flatMap(q => [q.job, q.batch].filter(Boolean).map(s => `${s}\u0000${q.spotify_id}`)));
  for (const job of jobs) {
    // A batch of this page already has its rows: what is missing was removed.
    if (dlControls && dlSentBatches.has(job.batch)) continue;
    job.tracks.forEach((t, n) => {
      // `n` is the track's place in the whole job, finished songs included.
      const id = t.id || `job-${job.id}-${t.n ?? n}`;
      if (away.has(`${job.id}\u0000${id}`) || away.has(`${job.batch}\u0000${id}`)) return;
      const rows = byTrack.get(id) || [];
      // With `controls` only this job's own row stands for it (the same song
      // can be in two lists); a failed or skipped one gives way to the run.
      if (rows.some(q => q.job === job.id)) return;
      if (!dlControls && rows.some(q => ['waiting', 'active', 'done'].includes(q.status))) return;
      const old = rows.filter(q => q.status === 'error' || q.status === 'skipped');
      old.forEach(q => stale.add(q));
      const row = {
        id, spotify_id: id, source: '', list: null, index: t.n ?? n,
        title: t.title, artist: t.artist, album: t.album,
        status: 'waiting', progress: 0, file_path: '', file_size_mb: 0,
        job: job.id, paused: job.status === 'paused', pausing: dlControls && !!job.pausing,
      };
      byTrack.set(id, rows.filter(q => !old.includes(q)).concat(row));
      added.push(row);
    });
  }
  if (stale.size) queue = queue.filter(q => !stale.has(q));
  for (const row of added) queue.push(row);
  if (jobs.length) isDownloading = true;
  let release = false;
  if (dlControls) {
    dlOrderRows(jobs);
    const held = new Set(jobs.filter(j => j.status === 'paused' || j.pausing).map(j => j.id));
    const live = jobs.filter(j => !held.has(j.id));
    // Paused, here or elsewhere: the lists not sent wait too. Resumed: they go.
    if (!live.length && [...held].some(id => !dlHeldJobs.has(id))) dlHoldUnsent();
    release = live.some(j => dlHeldJobs.has(j.id) || dlPausedBatches.has(j.batch));
    for (const j of live) dlPausedBatches.delete(j.batch);
    dlHeldJobs = held;
  }
  if (missing && !dlRecheck) {
    dlRecheck = setTimeout(() => { dlRecheck = null; restoreDownloadQueue(); }, DL_MISSING_MS);
  }
  renderQueue();
  if (release) dlReleaseUnsent();
}

// `keys` null is every listed track. False when nothing was asked for. The
// retried entries read "Retrying", and their background job, where there is
// one, shows its rows.
async function retryFailedTracks(keys = null, chosen = null) {
  if (!await dlCommitRemovals()) return false;
  if (!window.pywebview?.api?.retry_failed_tracks) return false;
  try {
    const config = chosen || await chooseProviderForBatch(buildConfig());
    if (!config) return false;
    const res = await window.pywebview.api.retry_failed_tracks(config, keys);
    if (!res?.queued && !res?.already_queued) {
      showToast('Nothing left to retry.', 'info');
      return true;
    }
    if (!res.queued) showToast('These tracks are already being retried.', 'info');
    const wanted = keys && new Set(keys);
    const picked = failedTracks.filter(t => !wanted || wanted.has(dlExactKey(t)));
    const listed = dlMatcher(failedTracks);
    const retried = new Set(picked.map(t => t.key));
    for (const item of queue) {
      if (item.status === 'error' && retried.has(listed(item)?.key)) dlForgetFailure(item);
    }
    dropLiveFailures(picked.map(t => ({ kind: 'track', key: t.key })));
    for (const t of picked) dlRetrying.set(t.key, t.attempts);
    renderQueue();
    await restoreDownloadQueue();
    return true;
  } catch (e) {
    logMessage('Could not retry the missing tracks: ' + e, 'error');
    return false;
  }
}

function updateQueueItem(qi, status, progress) {
  if (qi < 0 || qi >= queue.length) return;
  queue[qi].status = status; queue[qi].progress = progress;
  renderQueue();
}

async function exportFailures() {
  const failures = dlAllFailures();
  
  if (!failures.length) {
    showToast('No failed tracks to export.');
    logMessage('Export aborted: No failed tracks found.', 'info');
    return;
  }
  
  // Construct the text content for the file
  let text = 'Mornye Failed Downloads Export\n';
  text += 'Date: ' + new Date().toLocaleString() + '\n';
  text += 'Total Failures: ' + failures.length + '\n';
  text += '-'.repeat(40) + '\n\n';
  
  failures.forEach(f => {
    text += `Title:  ${f.title || 'Unknown'}\n`;
    text += `Artist: ${f.artist || 'Unknown'}\n`;
    text += `ID/URL: ${queue.find(item => dlKey(item) === f.key)?.spotify_id || f.key}\n`;
    text += `Error:  ${f.error}\n`;
    text += '-'.repeat(40) + '\n';
  });
  
  try {
    if (!await saveTextFile(`mornye_failures_${Date.now()}.txt`, text)) return;
  } catch (e) {
    showToast(e?.message || 'Could not save the failures.');
    return;
  }

  showToast(`${failures.length} failures exported.`);
  logMessage(`Exported ${failures.length} failed tracks to text file.`, 'ok');
}

// ── Download functions (actually work!) ───────────────────────────────────────
function downloadSingle(i) {
  addToQueue([i]);
  startDownloadQueue();
}

function downloadAll() {
  const all = currentTracks.map((_, i) => i);
  console.log('[downloadAll] Total tracks:', all.length);
  if (!all.length) { setStatus('No tracks loaded.'); return; }
  addToQueue(all, { requeueFinished: detectUrlType(currentUrl) === 'playlist' });
  console.log('[downloadAll] Queue length after addToQueue:', queue.length);
  startDownloadQueue();
}

function downloadSelected() {
  // In list order: the ticks of other pages sit apart from the rows.
  const sel = [...document.querySelectorAll('.track-cb:checked')].map(cb => parseInt(cb.value)).sort((a, b) => a - b);
  console.log('[downloadSelected] Selected tracks:', sel.length);
  if (!sel.length) { setStatus('No tracks selected.'); return; }
  addToQueue(sel);
  console.log('[downloadSelected] Queue length after addToQueue:', queue.length);
  startDownloadQueue();
}

let providerPickerResolve = null;

// Same hosts as core/source_services.py: youtube.com, its subdomains
// (music., www., m.) and youtu.be.
function isYouTubeLink(url) {
  try {
    const host = new URL(String(url || '').trim()).hostname.toLowerCase();
    return ['youtube.com', 'youtu.be'].some(d => host === d || host.endsWith('.' + d));
  } catch (e) {
    return false;
  }
}

function youTubeOnlyConfig(config) {
  return { ...config, services: ['youtube'], preferred_service: 'youtube', fallback_services: false };
}

function chooseProviderForBatch(config) {
  // Started before the settings arrived: wait, and read them again.
  if (typeof settingsLoaded !== 'undefined' && !settingsLoaded) {
    return settingsReady().then(ok => (ok ? chooseProviderForBatch(buildConfig()) : null));
  }
  const activeServices = (config.services || []).filter(Boolean);
  if (!config.ask_provider_before_download) return Promise.resolve(config);
  if (providerPickerResolve) return Promise.resolve(null);
  if (!activeServices.length) {
    toastMgr.error('Enable at least one download source in Settings.');
    return Promise.resolve(null);
  }
  const modal = $('provider-picker-modal');
  const select = $('provider-picker-service');
  const fallback = $('provider-picker-fallback');
  const qualitySelect = $('provider-picker-quality');
  if (!modal || !select || !fallback || !qualitySelect) {
    toastMgr.error('The download source picker is unavailable.');
    return Promise.resolve(null);
  }
  const rows = [...$('services-list').querySelectorAll('.service-sort-item')];
  select.innerHTML = activeServices.map(service => {
    const row = rows.find(item => item.dataset.value === service);
    const label = row?.querySelector('.svc-name')?.textContent || service;
    return `<option value="${escHtml(service)}">${escHtml(label)}</option>`;
  }).join('');
  const preferred = config.preferred_service || activeServices[0];
  select.value = activeServices.includes(preferred) ? preferred : activeServices[0];
  select.onchange = () => updateProviderPickerQuality(select.value);
  updateProviderPickerQuality(select.value, config);
  fallback.checked = config.fallback_services !== false;
  modal.classList.remove('hidden');
  select.focus();
  return new Promise(resolve => { providerPickerResolve = resolve; });
}

function updateProviderPickerQuality(service, config = buildConfig()) {
  const select = $('provider-picker-quality');
  if (!select) return;

  const provider = installedServiceRows.find(row => row.id === service);
  const options = provider?.quality_options || [];
  const savedChoice = config.extension_quality?.[service] || '';

  if (options.length) {
    select.innerHTML = [
      '<option value="">Use global quality</option>',
      ...options.map(option =>
        `<option value="${escHtml(option.id)}" title="${escHtml(option.description || '')}">${escHtml(option.label || option.id)}</option>`
      ),
    ].join('');
    select.value = options.some(option => option.id === savedChoice) ? savedChoice : '';
    select.disabled = false;
    return;
  }

  const globalQuality = $('config-quality');
  select.innerHTML = [...(globalQuality?.options || [])].map(option =>
    `<option value="${escHtml(option.value)}">${escHtml(option.textContent)}</option>`
  ).join('');
  select.value = config.quality || globalQuality?.value || '';
  select.disabled = !select.options.length;
}

function finishProviderPicker(confirmed) {
  const modal = $('provider-picker-modal');
  const resolve = providerPickerResolve;
  providerPickerResolve = null;
  modal?.classList.add('hidden');
  if (!resolve) return;
  if (!confirmed) {
    resolve(null);
    return;
  }
  const config = buildConfig();
  const selected = $('provider-picker-service')?.value;
  const fallback = $('provider-picker-fallback')?.checked === true;
  const ordered = getChecked('services-list');
  if (!selected || !ordered.includes(selected)) {
    toastMgr.error('Choose an enabled download source.');
    resolve(null);
    return;
  }
  config.preferred_service = selected;
  config.fallback_services = fallback;
  config.services = fallback
    ? [selected, ...ordered.filter(service => service !== selected)]
    : [selected];
  const provider = installedServiceRows.find(row => row.id === selected);
  const pickedQuality = $('provider-picker-quality')?.value || '';
  if ((provider?.quality_options || []).length) {
    config.extension_quality = { ...(config.extension_quality || {}) };
    if (pickedQuality) config.extension_quality[selected] = pickedQuality;
    else delete config.extension_quality[selected];
  } else if (pickedQuality) {
    config.quality = pickedQuality;
  }
  resolve(config);
}

function closeProviderPicker() {
  finishProviderPicker(false);
}

function confirmProviderPicker() {
  finishProviderPicker(true);
}

document.addEventListener('keydown', (event) => {
  if (event.key === 'Escape' && !$('provider-picker-modal')?.classList.contains('hidden')) {
    closeProviderPicker();
  }
});

// Execute downloads immediately without waiting for previous batches
async function startDownloadQueue() {
  // One at a time: two calls would both see the same rows as not yet sent.
  if (dlStarting) {
    dlAgain = true;
    return false;
  }
  // The picker is already asking about something else (a retry).
  if (providerPickerResolve) return false;

  // Never a background job's rows: the server is already running those, and
  // their positions point into the job, not into any list on screen.
  const unsent = () => queue.filter(q => q.status === 'waiting' && !q.job && !q.paused);
  const first = unsent()[0];
  if (!first) return false;
  // One tracklist per batch: its positions only mean something against the
  // list they came from (issue #277). The oldest waiting item's list goes
  // now; the others stay waiting and start when this batch ends. Rows of
  // "Download N missing" (`keepFolder`, js/link-owned.js) go on their own:
  // only they ask for the playlist's folder.
  const list = first.list ?? null;
  const keepFolder = !!first.keepFolder;
  const inList = (q) => (q.list ?? null) === list && !!q.keepFolder === keepFolder;

  // A song found through the YouTube search downloads through YouTube only
  // (core/source_services.py enforces it): no picker offering the others.
  // `config` on a row is what was already chosen for its retry.
  let config;
  dlStarting = true;
  try {
    if (isYouTubeLink(first.source)) {
      config = (await settingsReady()) ? youTubeOnlyConfig(buildConfig()) : null;
    } else {
      config = first.config || await chooseProviderForBatch(buildConfig());
    }
  } finally {
    dlStarting = false;
  }
  const again = dlAgain;
  dlAgain = false;
  const waiting = unsent().filter(inList);
  if (!config) {
    // Cancelled: rows nobody can stop, and the next download would send them.
    queue = queue.filter(q => !waiting.includes(q));
    renderQueue();
    return false;
  }
  if (!waiting.length) return false;
  const batch = `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 8)}`;
  config = { ...config, batch_id: batch };
  if (keepFolder) config.keep_playlist_folder = true;
  dlSentBatches.add(batch);
  // Waiting, not downloading, until the server reports each one.
  // While paused the server holds it, and the lists after it wait here.
  const paused = dlAllPaused();
  for (const item of waiting) Object.assign(item, { batch, held: dlControls, paused });
  if (paused) {
    dlPausedBatches.add(batch);
    dlHoldUnsent();
  }
  // Something else was asked for while the source was being chosen.
  if (again) setTimeout(startDownloadQueue);

  queueDockDismissed = false;



  // Force downloading state but do NOT block concurrent executions
  isDownloading = true;

  // Start duration timer if it's the first active batch
  if (!queueStartTime) {
    queueStartTime = Date.now();
    updateQueueDuration();
    queueDurationInterval = setInterval(updateQueueDuration, 1000);
  }

  // Mark this batch's items as active
  // The rows themselves: another list's row of the same song stays waiting.
  const inBatch = new Set(waiting);
  for (let qi = 0; qi < queue.length; qi++) {
    if (queue[qi].status === 'waiting' && inBatch.has(queue[qi])) updateQueueItem(qi, 'active', 0);
  }
  
  setStatus(paused ? '' : `Downloading track(s)…`, !paused);

  const indices = waiting.map(w => w.index);
  // The ids, not the indices, identify these rows: `index` is a position in
  // the fetched tracklist, and a second fetch puts another track at it.
  const batchIds = new Set(waiting.map(w => w.id));
  console.log('[startDownloadQueue] pywebview available:', !!window.pywebview?.api);

  if (window.pywebview?.api) {
    try {
      // Send the tracks directly to the Python backend
      const op = window.pywebview.api.download_tracks(indices, config, list);
      console.log('[startDownloadQueue] download_tracks returned:', op);
      if (op && typeof op.catch === 'function') {
        op.catch(e => {
          console.error('[startDownloadQueue] Download error:', e);
          queue.forEach((item, qi) => {
            if (batchIds.has(item.id) && item.status === 'active') updateQueueItem(qi, 'error', 0);
          });
          logMessage('Download error: ' + e, 'error');
          setStatus('Error during download.');
        });
      }
    } catch(e) {
      console.error('[startDownloadQueue] Exception:', e);
      logMessage('Download error: ' + e, 'error');
    }
  } else {
    console.warn('[startDownloadQueue] pywebview not available, using demo fallback');
    // Demo fallback for immediate download execution
    for (let idx of indices) {
      const qi = queue.findIndex(q => q.index === idx);
      if (qi < 0 || queue[qi].status !== 'active') continue;
      
      const demoProgress = async () => {
        for (let p = 20; p <= 100; p += 20) {
          updateQueueItem(qi, 'active', p);
          await new Promise(r => setTimeout(r, 150));
        }
        updateQueueItem(qi, 'done', 100);
      };
      demoProgress();
    }
  }
}

// ── UI State Helpers ────────────────────────────────────────────────────────
// Global flag to prevent spam clicks
let isFetchingData = false;
let toastTimeout;

let currentFetchToastId = null;

function setFetchingState(state, customMsg = null) {
  // Backward compatibility
  if (state === true) state = 'start';
  if (state === false) state = 'hide';

  const rw = $('recent-wrap');
  const fetchBtn = $('fetchBtn');
  const urlInput = $('urlInput');

  // Update global lock state
  isFetchingData = (state === 'start');

  // Lock/Unlock UI components
  if (rw) {
    if (isFetchingData) rw.classList.add('fetching-disabled');
    else rw.classList.remove('fetching-disabled');
  }
  if (fetchBtn) fetchBtn.disabled = isFetchingData;
  const isSearchMode = $('searchMode')?.value === 'search';
  if (urlInput) urlInput.disabled = isFetchingData && !isSearchMode;

  if (state === 'start') {
    const title = customMsg || 'fetching metadata...';
    // If a toast is already open, close it before opening another
    if (currentFetchToastId) toastMgr.dismiss(currentFetchToastId);
    
    // Plain text, not markup: toastMgr escapes the message (see
    // toast-system.js's escapeHtml), so the <div> that used to be passed
    // here rendered as a literal tag in the corner of the window — which
    // is what made a normal fetch look like a debug popup.
    currentFetchToastId = toastMgr.loading(
      'please wait...',
      { title: title, position: 'bottom-left' } // Lo teniamo a sinistra come l'originale
    );
  }
  else if (state === 'success') {
    if (currentFetchToastId) toastMgr.dismiss(currentFetchToastId);
    // Heard, not shown: a toast covered the first songs.
    announce('Tracklist loaded.');
    currentFetchToastId = null;
  }
  else if (state === 'error') {
    if (currentFetchToastId) toastMgr.dismiss(currentFetchToastId);
    const errorTitle = customMsg || 'error occurred';
    toastMgr.error('Unable to retrieve data', { title: errorTitle, position: 'bottom-left', duration: 3500 });
    currentFetchToastId = null;
  }
  else if (state === 'hide') {
    if (currentFetchToastId) toastMgr.dismiss(currentFetchToastId);
    currentFetchToastId = null;
  }
}

// ── Main fetch action ─────────────────────────────────────────────────────────
async function onFetch() {
  if (isFetchingData) return;

  syncInputMode();
  const mode = $('searchMode').value;
  const url = withScheme($('urlInput').value);
  // 1. Basic check: input must not be empty in any mode
  if (!url) {
    setFetchingState('error', "Input empty. Please enter a URL or search term.");
    return;
  }

  if (mode === 'search') {
     saveRecentSearch(url);
  }

  if (mode === 'search') {
    if (url.length < 2) {
      setFetchingState('error', "Search term not valid. Please enter a non-link search term.");
      return;
    }
  }

  // Results show on Home. From another page, go there first.
  if (!onHomePage()) { switchView('home', onFetch); return; }

  setFetchingState('start');

  if (mode === 'search') {
    clearTimeout(_searchDebounceTimer);
    _lastSearchQuery = url;
    showSearchSkeletons();
    highlightRecentCard(url);
    setStatus(`Searching "${url}"...`, true);
    // -quiet: still a line in the log panel, but setFetchingState('start')
    // above already raised a bottom-left "fetching" toast for this same
    // search — logMessage's own auto-toast would otherwise stack a second
    // "fetching" notice in the opposite corner for the same action.
    logMessage(`Text search: ${url}`, 'info-quiet');
    currentUrl = url;

    if (window.pywebview?.api) {
      window.pywebview.api.search_provider_async(url, 50, currentSearchSource(), nextSearchRequest())
        .then(() => {
          setStatus(`Searching "${url}"...`, true);
        })
        .catch((e) => {
          setStatus(describeError(String(e), 'Search').title + '.', false);
          logMessage('Search error: ' + e, 'error');
          setFetchingState('error');
        });
    } else {
      const searchUrl = `https://open.spotify.com/search/$${encodeURIComponent(url)}`;
      window.open(searchUrl, '_blank');
      setStatus('Demo: opened Spotify in browser (Python not connected)', false);
      setFetchingState('success'); // Sblocca demo
    }
    return;
  }

  clearSearchUI();
  highlightRecentCard(url);
  setStatus('Fetching metadata…', true);
  // -quiet, same reason as the search-mode branch above: setFetchingState('start')
  // already put up a "fetching metadata…" toast bottom-left for this fetch.
  logMessage(`Fetching: ${url}`, 'info-quiet');
  currentUrl = url;
  showSkeletonTracks(5);

  if (window.pywebview?.api) {
    try {
      await window.pywebview.api.fetch_metadata(url);
      // We do not unlock the UI here. Wait for Python callbacks!
    } catch (e) {
      logMessage('Fetch error: ' + e, 'error-quiet');
      // The card with Try again and Back, not the loader left up.
      window.app_handle_fetch_error(String(e));
    }
  } else {
    // Demo mode
    setTimeout(() => {
      setAlbumCard('ICEMAN', 'Drake', '', 'FLAC · 3 tracks');
      const demo = [
        { index:0, id:'abc1', title:'Make Them Cry', artist:'Drake', duration_ms:307000, explicit:true,  cover:'', isrc:'USRC12345678', external_url:'https://open.spotify.com/track/abc1', preview_url:'https://p.scdn.co/mp3-preview/abc1', playcount:'1234567' }
      ];
      renderTracks(demo, 1);
      setStatus('Found: ICEMAN (1 track) — demo mode', false);
      logMessage('Demo data loaded (Python not connected)', 'warn');
      setFetchingState('success'); // Sblocca demo con successo
    }, 1500);
  }
}
