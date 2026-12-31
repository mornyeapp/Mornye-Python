// Lyrics, Up Next and Recent beside the page, on a computer.
//
// The player bar's Lyrics and Up Next buttons open a column on the right of
// the window instead of the full player, so the Library stays in view. A
// narrow window (or a phone in --web) has no room for it: there the buttons
// still open Now Playing on that tab. The lyrics are the ones Now Playing
// parsed (npLines); the queue is the player's own (playerOrder/playerPos).

const SIDE_KEY = 'mornye.sidePanel';
const SIDE_WIDE = window.matchMedia('(min-width: 1100px)');
const side = { open: false, tab: 'lyrics', timer: 0, active: -2, drag: -1, userScroll: 0, wasOpen: false };

function sideHasRoom() {
  return SIDE_WIDE.matches && document.documentElement.dataset.style === 'music';
}

// Spoken word has no Lyrics tab, unless an episode has a transcript.
function sideSpoken() { return !!$('np-view')?.dataset.spoken && !$('np-view').dataset.transcript; }

// A transcript arrived: back to the tab it was moved off, if it was.
function sideShowTranscript() {
  if (side.moved) { side.tab = 'lyrics'; side.moved = false; }
  sideRender();
}

// The bar's buttons: the same tab again closes the column.
function playerSideToggle(tab) {
  if (!sideHasRoom()) { openNowPlaying(); npShow(tab); return; }
  if (side.open && side.tab === tab) { closeSidePanel(); return; }
  openSidePanel(tab);
}

function openSidePanel(tab = side.tab) {
  if (playerOff()) return;
  if (tab === 'lyrics' && sideSpoken()) tab = 'queue';
  side.open = true;
  side.wasOpen = true;
  side.tab = tab;
  side.moved = false;
  document.body.classList.add('side-open');
  $('side-panel').classList.remove('hidden');
  sideSave();
  sideRender();
}

function closeSidePanel() {
  side.open = false;
  side.wasOpen = false;
  document.body.classList.remove('side-open');
  $('side-panel')?.classList.add('hidden');
  sideStopTick();
  sideSave();
  sideMarkButtons();
}

// Put away without forgetting that it was open.
function sideHide() {
  side.open = false;
  document.body.classList.remove('side-open');
  $('side-panel')?.classList.add('hidden');
  sideStopTick();
}

function sideSave() {
  try { localStorage.setItem(SIDE_KEY, JSON.stringify({ open: side.open, tab: side.tab })); } catch (e) {}
}

function sideMarkButtons() {
  for (const [id, tab] of [['pl-lyrics-btn', 'lyrics'], ['pl-queue-btn', 'queue']]) {
    const on = side.open && side.tab === tab;
    $(id)?.classList.toggle('on', on);
    $(id)?.setAttribute('aria-pressed', String(on));
  }
}

const SIDE_TABS = ['lyrics', 'queue', 'recent'];

function sideRender() {
  if (!side.open) return;
  for (const tab of SIDE_TABS) {
    const on = side.tab === tab;
    $(`sp-tab-${tab}`).classList.toggle('active', on);
    $(`sp-tab-${tab}`).setAttribute('aria-selected', String(on));
    $(`sp-${tab}`).classList.toggle('hidden', !on);
  }
  $('sp-tab-lyrics').disabled = sideSpoken();
  sideMarkButtons();
  if (side.tab === 'lyrics') { sideRenderLyrics(); sideStartTick(); return; }
  sideStopTick();
  if (side.tab === 'queue') sideRenderQueue();
  else sideRenderRecent();
}

// ── Lyrics ──────────────────────────────────────────────────────────────────
function sideRenderLyrics() {
  const box = $('sp-lyrics');
  side.active = -2;
  box.scrollTop = 0;
  if (playerIndex < 0 || !playerQueue[playerIndex]) {
    box.innerHTML = '<div class="sp-empty">Nothing is playing.</div>';
    return;
  }
  if (!npLines.length) {
    box.innerHTML = '<div class="sp-empty">No lyrics for this song.<br><small>Save a .lrc next to the file, or add them with Edit.</small></div>';
    return;
  }
  box.classList.toggle('plain', !npSynced);
  box.innerHTML = npLines.map((l, i) => {
    if (npSynced && !l.text) return `<div class="sp-line gap" data-i="${i}" aria-hidden="true">• • •</div>`;
    const speaker = l.name ? `<div class="sp-speaker">${escHtml(l.name)}</div>` : '';
    const extra = (l.rom ? `<div class="sp-sub">${escHtml(l.rom)}</div>` : '')
      + (l.tr ? `<div class="sp-sub">${escHtml(l.tr)}</div>` : '');
    return `<div class="sp-line${l.voice === 2 ? ' v2' : ''}" data-i="${i}">${speaker}${escHtml(l.text)}${extra}</div>`;
  }).join('');
  sideUpdateLyrics(true);
}

function sideUpdateLyrics(force) {
  if (!npSynced || !npLines.length) return;
  const box = $('sp-lyrics');
  const now = npLyricsTime(playerEngine.currentTime || 0);
  let active = -1;
  for (let i = 0; i < npLines.length; i++) {
    if (npLines[i].t == null) continue;
    if (npLines[i].t <= now) active = i;
    else break;
  }
  if (active === side.active && !force) return;
  side.active = active;
  box.querySelectorAll('.sp-line.active').forEach(el => el.classList.remove('active'));
  const el = box.querySelector(`.sp-line[data-i="${active}"]`);
  if (!el) return;
  el.classList.add('active');
  // The sung line sits a third of the way down, unless the reader scrolled
  // away from it in the last few seconds.
  if (Date.now() - side.userScroll > 4000) {
    box.scrollTo({ top: el.offsetTop - box.clientHeight / 3, behavior: force ? 'auto' : 'smooth' });
  }
}

function sideStartTick() {
  if (side.timer) return;
  side.timer = setInterval(() => { if (side.open && side.tab === 'lyrics') sideUpdateLyrics(false); }, 200);
}
function sideStopTick() { clearInterval(side.timer); side.timer = 0; }

// ── Up Next ─────────────────────────────────────────────────────────────────
// The song playing heads the list; under it, the ones still to come.
function sideRenderQueue() {
  const box = $('sp-queue');
  const cur = playerQueue[playerIndex];
  const remote = playerEngine.kind === 'remote';
  const upcoming = [];
  for (let n = playerPos + 1; n < Math.min(playerOrder.length, playerPos + 1 + 300); n++) {
    const q = playerQueue[playerOrder[n]];
    if (q) upcoming.push({ n, q });
  }
  const row = (q, attrs, now = false) => {
    const t = libTrackFor(q) || q;
    const dur = t.duration_s || q.duration_s;
    return `<div class="sp-row ${now ? 'now' : ''}" ${attrs}>
      ${libCoverHtml(q.path, 80, 'sp-cover')}
      <div class="sp-row-info"><span class="sp-row-t">${escHtml(q.title || t.title || '')}</span><span class="sp-row-a">${escHtml(q.artist || t.artist || '')}</span></div>
      <span class="sp-row-d">${dur ? fmtTime(dur) : ''}</span>
      ${now || remote ? '' : `<button type="button" class="sp-row-more" data-sp-menu aria-haspopup="menu" aria-label="More for ${escHtml(q.title || '')}" title="More">${LIB_MORE_SVG}</button>`}
    </div>`;
  };
  let html = '';
  // Where the queue came from, as a link to its page.
  const ctx = cur ? playerContext : null;
  if (ctx?.label) {
    const link = ctx.kind && ctx.id != null
      ? `<button type="button" class="sp-from-link" data-sp-from title="Open ${escHtml(ctx.label)}">${escHtml(ctx.label)}</button>`
      : `<span class="sp-from-link">${escHtml(ctx.label)}</span>`;
    html += `<div class="sp-from"><span>Playing from</span>${link}</div>`;
  }
  if (cur) html += `<div class="sp-sec">Now Playing</div>${row(cur, '', true)}`;
  const actions = remote ? '' : `${playerPrevious ? '<button type="button" class="sp-clear" id="sp-previous">Previous queue</button>' : ''}${upcoming.length ? '<button type="button" class="sp-clear" id="sp-clear">Clear</button>' : ''}`;
  html += `<div class="sp-sec"><span>Up Next</span><span class="sp-actions">${actions}</span></div>`;
  html += upcoming.length
    ? `<div class="sp-list" role="list">${upcoming.map(({ n, q }) => row(q, `role="listitem" tabindex="0" data-n="${n}" draggable="${!remote}"`)).join('')}</div>`
    : '<div class="sp-empty">Nothing else is queued.<br><small>Play Next and Add to Queue put songs here.</small></div>';
  box.innerHTML = html;
  libObserve(box);
}

// Moves a song from one play-order position to another, both after the one
// playing, as Connect's queue_move does.
function sideMove(from, to) {
  if (from <= playerPos || to <= playerPos || from === to) return;
  connectMove(from, to);
  connectSchedule();
  sideRenderQueue();
}

// ── Recent ──────────────────────────────────────────────────────────────────
// The songs played lately on this device, the latest first. A song counts
// once it has been heard for 30 seconds (half of a shorter one), as
// Spotifast's history does, so skipping through a list does not fill it.
const RECENT_KEY = 'mornye.recentPlays';
const RECENT_MAX = 50;
const recentPlays = { path: '', counted: false };

function recentRead() {
  try {
    const list = JSON.parse(localStorage.getItem(RECENT_KEY) || '[]');
    return Array.isArray(list) ? list.filter(r => r && r.path) : [];
  } catch (e) { return []; }
}

function recentRecord(item) {
  if (!item?.path) return;
  // Only what playing the song again needs.
  const keep = {};
  for (const [k, v] of Object.entries(item)) {
    if (v == null || typeof v === 'object' || typeof v === 'function') continue;
    keep[k] = v;
  }
  keep.at = Date.now();
  const list = [keep, ...recentRead().filter(r => r.path !== item.path)].slice(0, RECENT_MAX);
  try { localStorage.setItem(RECENT_KEY, JSON.stringify(list)); } catch (e) {}
  if (side.open && side.tab === 'recent') sideRenderRecent();
}

function recentAgo(at) {
  const s = Math.max(0, (Date.now() - at) / 1000);
  if (s < 60) return 'Just now';
  if (s < 3600) return `${Math.floor(s / 60)} min ago`;
  if (s < 86400) return `${Math.floor(s / 3600)} h ago`;
  const d = Math.floor(s / 86400);
  return d === 1 ? 'Yesterday' : `${d} days ago`;
}

function sideRenderRecent() {
  const box = $('sp-recent');
  const list = recentRead();
  box.innerHTML = list.length
    ? `<div class="sp-sec"><span>Played lately</span><button type="button" class="sp-clear" id="sp-recent-clear">Clear</button></div>
      <div class="sp-list" role="list">${list.map((q, i) => `<div class="sp-row" role="listitem" tabindex="0" data-r="${i}">
        ${libCoverHtml(q.path, 80, 'sp-cover')}
        <div class="sp-row-info"><span class="sp-row-t">${escHtml(q.title || '')}</span><span class="sp-row-a">${escHtml(q.artist || '')}</span></div>
        <span class="sp-row-d">${escHtml(recentAgo(q.at))}</span>
      </div>`).join('')}</div>`
    : '<div class="sp-empty">Nothing played yet.<br><small>Songs you listen to show up here.</small></div>';
  libObserve(box);
}

// Plays the recent list from row `i`.
function recentPlay(i) {
  const list = recentRead();
  if (!list[i]) return;
  const items = list.map(({ at, ...q }) => q);
  startPlayback(items, i, false, false, { label: 'Recently played', kind: '', id: null });
}

function sideRemove(n) {
  if (n <= playerPos) return;
  connectRemove(n);
  connectSchedule();
  sideRenderQueue();
}

function sideClear() {
  if (playerPos + 1 >= playerOrder.length) return;
  const before = playerSnapshot();
  if (before) playerPrevious = before;
  // Out of the queue too, or shuffling would bring the cleared songs back.
  const { queue, order, at } = playerCompact(playerQueue, playerOrder.slice(0, playerPos + 1));
  playerQueue = queue;
  playerOrder = order;
  playerIndex = at.get(playerIndex) ?? -1;
  playerRefreshNext();
  connectSchedule();
  sideRenderQueue();
  if (!$('np-queue').classList.contains('hidden')) npRenderQueue();
  if (!before) return;
  const trimmed = playerQueue;
  const id = toastMgr.info('Up Next cleared', {
    duration: 8000,
    action: {
      label: 'Undo',
      // Nothing once another queue has started.
      onClick: () => {
        toastMgr.dismiss(id);
        if (playerQueue === trimmed && playerPrevious === before) playerRestorePrevious();
      },
    },
  });
}

function sideQueueMenu(anchor, n, at = null) {
  const q = playerQueue[playerOrder[n]];
  if (!q) return;
  const items = [
    { label: 'Play Now', play: true, action: () => loadPlayerTrack(playerOrder[n]) },
    { label: 'Play Next', disabled: n === playerPos + 1, play: true, action: () => sideMove(n, playerPos + 1) },
    { label: 'Remove from Up Next', action: () => sideRemove(n) },
  ];
  // The song's own menu (album, artist, playlists…) when it is in the Library.
  const t = lib.items.find(x => x.path === q.path);
  if (t) {
    const own = trackMenuItems(t).filter(i => i === '-' || !/^(Play Next|Add to Queue)$/.test(i.label || ''));
    while (own[0] === '-') own.shift();
    if (own.length) items.push('-', ...own);
  }
  openActionMenu(anchor, items, '', at);
}

(function initSidePanel() {
  const panel = $('side-panel');
  if (!panel) return;
  try {
    const saved = JSON.parse(localStorage.getItem(SIDE_KEY) || '{}');
    if (SIDE_TABS.includes(saved.tab)) side.tab = saved.tab;
    side.wasOpen = !!saved.open;
  } catch (e) {}

  $('sp-tab-lyrics').addEventListener('click', () => openSidePanel('lyrics'));
  $('sp-tab-queue').addEventListener('click', () => openSidePanel('queue'));
  $('sp-tab-recent').addEventListener('click', () => openSidePanel('recent'));

  const recent = $('sp-recent');
  recent.addEventListener('click', e => {
    if (e.target.closest('#sp-recent-clear')) {
      try { localStorage.removeItem(RECENT_KEY); } catch (err) {}
      sideRenderRecent();
      return;
    }
    const r = e.target.closest('.sp-row[data-r]');
    if (r) recentPlay(Number(r.dataset.r));
  });
  recent.addEventListener('keydown', e => {
    const r = e.target.closest('.sp-row[data-r]');
    if (r && e.target === r && e.key === 'Enter') { e.preventDefault(); recentPlay(Number(r.dataset.r)); }
  });
  // A song joins Recent once it has been heard long enough (see above).
  playerEngine.addEventListener('timeupdate', () => {
    const item = playerQueue[playerIndex];
    if (!item?.path) return;
    if (item.path !== recentPlays.path) { recentPlays.path = item.path; recentPlays.counted = false; }
    if (recentPlays.counted) return;
    const dur = Number(playerEngine.duration) || Number(item.duration_s) || 0;
    const need = dur > 0 ? Math.min(30, dur / 2) : 30;
    if ((Number(playerEngine.currentTime) || 0) >= need) {
      recentPlays.counted = true;
      recentRecord(item);
    }
  });
  $('sp-close').addEventListener('click', closeSidePanel);

  const lyrics = $('sp-lyrics');
  lyrics.addEventListener('wheel', () => { side.userScroll = Date.now(); }, { passive: true });
  lyrics.addEventListener('click', e => {
    const el = e.target.closest('.sp-line');
    const l = el && npLines[Number(el.dataset.i)];
    if (!npSynced || !l || l.t == null) return;
    if ($('np-view').dataset.transcript && typeof sleepSeeked === 'function') sleepSeeked(l.t);
    playerEngine.currentTime = npAudioTimeForLyrics(l.t);
    playerEngine.play();
    side.userScroll = 0;
  });

  const queue = $('sp-queue');
  queue.addEventListener('click', e => {
    if (e.target.closest('#sp-clear')) { sideClear(); return; }
    if (e.target.closest('#sp-previous')) { playerRestorePrevious(); return; }
    if (e.target.closest('[data-sp-from]')) { openPlayerContext(); return; }
    const r = e.target.closest('.sp-row[data-n]');
    const more = e.target.closest('[data-sp-menu]');
    if (more && r) { e.stopPropagation(); sideQueueMenu(more, Number(r.dataset.n)); return; }
    if (r) loadPlayerTrack(playerOrder[Number(r.dataset.n)]);
  });
  queue.addEventListener('keydown', e => {
    const r = e.target.closest('.sp-row[data-n]');
    if (!r || e.target !== r) return;
    if (e.key === 'Enter') { e.preventDefault(); loadPlayerTrack(playerOrder[Number(r.dataset.n)]); }
    else if (e.key === 'Delete' || e.key === 'Backspace') { e.preventDefault(); sideRemove(Number(r.dataset.n)); }
  });
  queue.addEventListener('contextmenu', e => {
    const r = e.target.closest('.sp-row[data-n]');
    if (!r) return;
    e.preventDefault();
    sideQueueMenu(r, Number(r.dataset.n), { x: e.clientX, y: e.clientY });
  });
  // Drag a song up or down the list.
  const clearMarks = () => queue.querySelectorAll('.dragging, .drop-before, .drop-after')
    .forEach(x => x.classList.remove('dragging', 'drop-before', 'drop-after'));
  queue.addEventListener('dragstart', e => {
    const r = e.target.closest('.sp-row[data-n]');
    if (!r) return;
    side.drag = Number(r.dataset.n);
    r.classList.add('dragging');
    e.dataTransfer.effectAllowed = 'move';
    try { e.dataTransfer.setData('text/plain', r.dataset.n); } catch (err) {}
  });
  queue.addEventListener('dragover', e => {
    const r = e.target.closest('.sp-row[data-n]');
    if (!r || side.drag < 0) return;
    e.preventDefault();
    const below = e.clientY > r.getBoundingClientRect().top + r.offsetHeight / 2;
    queue.querySelectorAll('.drop-before, .drop-after').forEach(x => x.classList.remove('drop-before', 'drop-after'));
    r.classList.add(below ? 'drop-after' : 'drop-before');
  });
  queue.addEventListener('drop', e => {
    const r = e.target.closest('.sp-row[data-n]');
    if (!r || side.drag < 0) return;
    e.preventDefault();
    // Where it lands once taken out of its old place.
    let to = Number(r.dataset.n) + (r.classList.contains('drop-after') ? 1 : 0);
    if (to > side.drag) to -= 1;
    const from = side.drag;
    side.drag = -1;
    clearMarks();
    sideMove(from, to);
  });
  queue.addEventListener('dragend', () => { side.drag = -1; clearMarks(); });

  // The column follows the player: a new song (its lyrics) and any change to
  // the queue (each one ends in playerRefreshNext).
  const after = (name, fn) => {
    const orig = window[name];
    if (typeof orig !== 'function') return;
    window[name] = function (...args) {
      const out = orig.apply(this, args);
      try { fn(); } catch (e) { console.error(e); }
      return out;
    };
  };
  after('fillNowPlaying', () => {
    if (!side.open) return;
    if (side.tab === 'lyrics' && sideSpoken()) { side.tab = 'queue'; side.moved = true; }
    else if ($('np-view').dataset.transcript) { sideShowTranscript(); return; }
    sideRender();
  });
  after('playerRefreshNext', () => { if (side.open && side.tab === 'queue') sideRenderQueue(); });
  after('playerShowIdle', () => { if (side.open) sideRender(); });

  // Too narrow now: the column steps aside, and comes back with the room.
  SIDE_WIDE.addEventListener('change', () => {
    if (!sideHasRoom() && side.open) {
      side.open = false;
      document.body.classList.remove('side-open');
      panel.classList.add('hidden');
      sideStopTick();
      sideMarkButtons();
    } else if (sideHasRoom() && side.wasOpen && !side.open) {
      openSidePanel(side.tab);
    }
  });
  if (side.wasOpen && sideHasRoom()) openSidePanel(side.tab);
})();
