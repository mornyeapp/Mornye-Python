// js/link-owned.js — a fetched album or playlist against the library: what of
// it you already have, and downloading only the rest (match_list_library).
// Part of the app script: see the note at the top of app.js.

let linkOwned = null;      // {listId, url, result, plan} of the list on Home
let linkOwnedRequest = 0;
let linkOwnedSaid = '';    // the sentence last announced, with its list

// What the card says and offers, or null to leave it as it is. `downloaded`
// are positions fetched since the library last read its folders.
function ownedPlan(result, downloaded = []) {
  if (result?.status !== 'ok' || !result.scanned) return null;
  const owned = new Set([...result.owned, ...downloaded.filter(i => i >= 0 && i < result.total)]);
  if (!owned.size) return null;
  const missing = result.missing.filter(i => !owned.has(i));
  const total = result.total;
  return {
    owned,
    missing,
    total,
    note: missing.length ? `You already have ${owned.size} of ${total}` : `You already have all ${total}`,
    missingLabel: missing.length ? `Download ${missing.length} missing` : '',
    allLabel: `Download all ${total}`,
  };
}

function clearLinkOwned() {
  linkOwnedRequest++;
  linkOwned = null;
  drawLinkOwned();
}

// Only albums and playlists: an artist page lists thousands of songs.
function linkOwnedWants(tracks) {
  return tracks.length > 1 && tracks[0]?.list_id != null
    && ['album', 'playlist'].includes(detectUrlType(currentUrl));
}

async function checkLinkOwned(listId) {
  const match = window.pywebview?.api?.match_list_library;
  if (typeof match !== 'function') return;
  const request = ++linkOwnedRequest;
  const url = currentUrl;
  const result = await apiSafe(window.pywebview.api.match_list_library(listId));
  // Another list took its place while the library was being compared.
  if (request !== linkOwnedRequest || currentTracks[0]?.list_id !== listId) return;
  // "Skipped" is the downloader finding the file already there.
  const downloaded = queue.filter(q => q.list === listId && (q.status === 'done' || q.status === 'skipped'))
    .map(q => q.index);
  linkOwned = { listId, url, result, plan: ownedPlan(result, downloaded) };
  drawLinkOwned();
  const note = linkOwned.plan?.note;
  if (note && linkOwnedSaid !== `${listId}:${note}`) {
    linkOwnedSaid = `${listId}:${note}`;
    announce(note);
  }
}

// The card's buttons are rebuilt by setAlbumCard(), so this starts from
// whatever is there.
function drawLinkOwned() {
  const actions = $('album-actions');
  if (!actions) return;
  const held = document.activeElement
    && [$('lo-missing'), actions.querySelector('[data-onclick="downloadAll()"]')].includes(document.activeElement);
  $('lo-note')?.remove();
  $('lo-missing')?.remove();
  const all = actions.querySelector('[data-onclick="downloadAll()"]');
  if (all?.dataset.loHtml != null) {
    all.innerHTML = all.dataset.loHtml;
    delete all.dataset.loHtml;
    all.classList.remove('lo-btn', 'secondary');
    all.classList.add('primary');
    all.setAttribute('aria-label', 'Download all');
    all.dataset.tip = 'Download all';
  }
  const plan = linkOwned && linkOwned.url === currentUrl ? linkOwned.plan : null;
  markOwnedRows(plan);
  if (!plan || !all) {
    if (held) all?.focus();
    return;
  }
  all.dataset.loHtml = all.innerHTML;
  all.textContent = plan.allLabel;
  all.classList.remove('primary');
  all.classList.add('secondary', 'lo-btn');
  all.setAttribute('aria-label', plan.allLabel);
  all.dataset.tip = plan.allLabel;
  const note = document.createElement('p');
  note.id = 'lo-note';
  note.textContent = plan.note;
  actions.prepend(note);
  if (!plan.missingLabel) {
    if (held) all.focus();
    return;
  }
  const missing = document.createElement('button');
  missing.type = 'button';
  missing.id = 'lo-missing';
  missing.className = 'act-btn primary lo-btn';
  missing.textContent = plan.missingLabel;
  missing.addEventListener('click', downloadMissing);
  all.before(missing);
  if (held) missing.focus();
}

function markOwnedRows(plan) {
  for (const row of $('track-rows')?.querySelectorAll('.track-row') || []) {
    const i = Number(row.id.slice('track-row-'.length));
    // A class, drawn by CSS: text in the row would match the track filter.
    row.classList.toggle('lo-owned', !!plan?.owned.has(currentTracks[i]?._originalIndex ?? i));
  }
}

// The queue's ordinary path, so the rows show their progress.
function downloadMissing() {
  const plan = linkOwned?.plan;
  if (!plan || currentTracks[0]?.list_id !== linkOwned.listId) return;
  const wanted = new Set(plan.missing);
  const indices = currentTracks
    .map((t, i) => (wanted.has(t._originalIndex ?? i) ? i : -1))
    .filter(i => i >= 0);
  addToQueue(indices, { requeueFinished: true });
  // A playlist keeps its folder and M3U even though only part is asked for
  // (keep_playlist_folder): startDownloadQueue reads this from the items.
  if (detectUrlType(currentUrl) === 'playlist') {
    for (const q of queue) {
      if (q.list === linkOwned.listId && q.status === 'waiting' && wanted.has(q.index)) q.keepFolder = true;
    }
  }
  startDownloadQueue();
}

if (typeof document !== 'undefined' && document.getElementById?.('track-rows')) {
  const wrap = (name, after) => {
    const inner = window[name];
    if (!inner) return;
    window[name] = (...args) => {
      const out = inner(...args);
      after(...args);
      return out;
    };
  };
  wrap('showTracklist', (json) => {
    const tracks = typeof json === 'string' ? JSON.parse(json) : json;
    clearLinkOwned();
    if (linkOwnedWants(tracks)) checkLinkOwned(tracks[0].list_id);
  });
  wrap('setAlbumCard', () => drawLinkOwned());
  wrap('closeAlbumCard', () => clearLinkOwned());
  const recheck = () => {
    const id = linkOwned?.listId;
    if (id != null && currentTracks[0]?.list_id === id) setTimeout(() => checkLinkOwned(id), 500);
  };
  wrap('app_download_finished', recheck);
  wrap('app_background_download_finished', recheck);
  // Rows are drawn in batches, and again on every sort and page change.
  new MutationObserver(() => markOwnedRows(linkOwned?.url === currentUrl ? linkOwned.plan : null))
    .observe(document.getElementById('track-rows'), { childList: true });
}
