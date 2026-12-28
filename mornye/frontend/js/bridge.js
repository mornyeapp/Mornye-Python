// js/bridge.js — the log and the Python bridge callbacks, the status bar.
// Part of the app script: see the note at the top of app.js.

// ── Logging & Python bridge ──────────────────────────────────────────────────
const LOG_MAX_LINES = 2000;

function logMessage(msg, type = '') {
  // A '-quiet' suffix means "colour this line like its base type, but never
  // toast it". It exists for lists the user genuinely wants itemised in the
  // panel — the unmatched rows of a CSV import, say — where itemising the
  // notifications instead would mean hundreds of popups. The panel keeps
  // every line, in its usual colour; a single summary toast is raised by the
  // caller alongside the list.
  const quiet = typeof type === 'string' && type.endsWith('-quiet');
  const base = quiet ? type.slice(0, -'-quiet'.length) : type;

  // Write to the log UI panel
  const area = $('logArea');
  if (area) {
    // Follow new lines only when the reader is already at the bottom: someone
    // scrolled up to read a traceback should not be pulled away from it.
    const atBottom = area.scrollHeight - area.scrollTop - area.clientHeight < 24;
    const line = document.createElement('div');
    line.className = 'log-line';
    if (base) line.dataset.level = base;
    line.innerHTML = `<span class="log-ts">${ts()}</span><span class="log-msg ${base}">${escHtml(msg)}</span>`;
    area.appendChild(line);
    // A long session (a big batch download) logs without end; keep the panel
    // to its most recent lines so it stays quick to scroll and to copy.
    while (area.childElementCount > LOG_MAX_LINES) area.firstElementChild.remove();
    if (atBottom) area.scrollTop = area.scrollHeight;
  }

  // Also generate a visual Toast based on the event type.
  // 'debug' (and an absent type) stay in the panel above and never toast —
  // that is where startup diagnostics go, so a launch no longer greets the
  // user with a stack of notifications they did not ask for.
  if (quiet || base === 'debug' || !base) return;

  // A toast is a headline, not a transcript. A provider that fails logs its
  // whole Python traceback at error level, and passing that through put a
  // wall of stack frames over half the window — unreadable, and it buried
  // the one line that said what went wrong. The panel above still has all
  // of it, which is what the panel is for.
  const headline = toastHeadline(msg);

  if (base === 'ok') toastMgr.success(headline);
  else if (base === 'error') toastMgr.error(headline);
  else if (base === 'warn') toastMgr.warning(headline);
  else if (base === 'info') toastMgr.info(headline, { duration: 2500 });
}

const TOAST_MAX_CHARS = 160;

function toastHeadline(msg) {
  const text = String(msg ?? '');
  const lines = text.split('\n').map(l => l.trim()).filter(Boolean);
  if (!lines.length) return text;

  // A traceback's useful line is its last one ("SomeError: what happened"),
  // not its first ("Traceback (most recent call last):").
  const isTraceback = /^Traceback \(most recent call last\)/.test(lines[0]);
  let headline = isTraceback ? lines[lines.length - 1] : lines[0];

  if (headline.length > TOAST_MAX_CHARS) {
    headline = headline.slice(0, TOAST_MAX_CHARS - 1).trimEnd() + '…';
  } else if (lines.length === 1) {
    return headline;
  }
  return `${headline} (see Logs for the rest)`;
}

function clearLog() { $('logArea').innerHTML = ''; }

window.app_log = (msg, type = '') => logMessage(msg, type);
// The backend pushes a bare string, so whether the job is still running has
// to be read off the line itself: it ends in "…" while something is in
// flight ("Reading the file…"), or carries a counter ("Matching 812/1875 ·
// 806 found"), and finishes on a full stop ("Ready for download.", "Error.").
// Getting it wrong only spins or stops a small dial, which is why a
// heuristic is worth more here than a second event.
window.app_set_progress = (label) => setStatus(label || '', /…|\d+\/\d+/.test(label || ''));
window.app_set_metadata = (data) => {
  try {
    const d = typeof data === 'string' ? JSON.parse(data) : data;
    setAlbumCard(
      d.title,
      d.artist,
      d.cover,
      d.quality,
      d.description,
      d.followers,
      d.owner,
      d.owner_avatar,
      d.source,
      d.artist_listeners,
      d.artist_rank,
      d.artist_verified,
      d.artist_biography,
      d.release_date,
      d.track_count,
      d.artist_url,
      d.artists_data,
      d.artist_avatar
    );
    setArtistExpression(d);
    g_artistConcerts = Array.isArray(d.artist_concerts) ? d.artist_concerts : [];
    renderConcertsButton(d.artist);
  } catch(e) {}
};
window.updateFolderLabel = (path) => {
  $('folder-path').textContent = path; $('folder-path').title = path;
};
// Sent by choose_folder() when the native dialog is switched off
// (MORNYE_FOLDER_DIALOG=builtin): the download folder is picked in the page.
window.openDownloadFolderBrowser = () => openFolderBrowser('download');
    let currentDownloadToastId = null;
    let downloadToastMuted = false;
    // Hidden quietly: no "closed by the user" mute when the app removes it.
    window.dismissDownloadToast = () => {
      if (currentDownloadToastId) toastMgr.dismiss(currentDownloadToastId);
      currentDownloadToastId = null;
    };

    window.app_update_download_stats = (payload) => {
      try {
        const data = typeof payload === 'string' ? JSON.parse(payload) : payload;
        if (!data) return;
        
        queueStats.downloaded = `${Number(data.total_downloaded || 0).toFixed(2)} MB`;
        // One decimal, as Mornye shows it; the ETA is the backend's
        // (core/progress.py estimate_eta_seconds): remaining bytes over the
        // current speed, only when the size is known and under an hour.
        queueStats.speed = `${Number(data.current_speed || 0).toFixed(1)} MB/s`;
        queueStats.eta = formatEta(data.eta_seconds);

        // The Downloads page already shows all of this (title + bottom bar),
        // so the toast would only cover the list there. Elsewhere it stays,
        // but the user can close it and it stays closed for this run.
        const onQueuePage = $('view-queue')?.classList.contains('active');
        if (currentDownloadToastId && !document.getElementById(currentDownloadToastId)) {
          currentDownloadToastId = null;
          downloadToastMuted = true;
        }
        if (onQueuePage && currentDownloadToastId) dismissDownloadToast();
        if (isDownloading && !onQueuePage && !downloadToastMuted) {
          const activeItem = queue.find(q => q.status === 'active');
          if (activeItem) {
            // Plain text, not an HTML fragment: toastMgr's rendering path
            // escapes the message (see toast-system.js escapeHtml), so
            // markup passed here would show up as literal tags instead of
            // being rendered.
            const msg = `${activeItem.title} — ${activeItem.progress}% · ${queueStats.speed}`
              + (queueStats.eta ? ` · ${queueStats.eta} left` : '');

            if (!currentDownloadToastId) {
              currentDownloadToastId = toastMgr.loading(msg, {
                title: 'Downloading Tracks...', dismissible: true, className: 'toast-compact',
              });
            } else {
              // Update il testo del toast esistente
              const toastEl = document.getElementById(currentDownloadToastId);
              const toastMsgEl = toastEl && toastEl.querySelector('.toast-message');
              if (toastMsgEl) toastMsgEl.textContent = msg;
            }
          }
        }
        if (Array.isArray(data.queue) && data.queue.length) {
          // The queue is indexed once per push instead of being scanned once
          // per stat entry: those scans were quadratic in the queue length,
          // and Python pushes this payload four times a second for the whole
          // queue. First match wins, as findIndex() did here before.
          const byId = new Map(), bySpotifyId = new Map(), byName = new Map();
          queue.forEach(q => {
            if (q.id && !byId.has(q.id)) byId.set(q.id, q);
            if (q.spotify_id && !bySpotifyId.has(q.spotify_id)) bySpotifyId.set(q.spotify_id, q);
            const nameKey = `${q.title}\u0000${q.artist}`;
            if (!byName.has(nameKey)) byName.set(nameKey, q);
          });
          data.queue.forEach(stat => {
            const item = (stat.id ? byId.get(stat.id) : null)
              || (stat.spotify_id ? bySpotifyId.get(stat.spotify_id) : null)
              || (stat.track_name ? byName.get(`${stat.track_name}\u0000${stat.artist_name}`) : null);
            if (!item) return;
            if (stat.status === 'downloading') item.status = 'active';
            else if (stat.status === 'skipped') item.status = 'skipped';
            else if (stat.status === 'completed') item.status = 'done';
            else if (stat.status === 'failed') item.status = 'error';
            if (stat.total_size > 0) {
              item.progress = Math.min(100, Math.round((stat.progress / stat.total_size) * 100));
            } else if (stat.status === 'completed') {
              item.progress = 100;
            }
            if (stat.file_path) item.file_path = stat.file_path;
            if (stat.total_size > 0) item.file_size_mb = (stat.total_size / (1024 * 1024));
          });
        }
        renderQueue();
      } catch (e) {
        console.warn('Failed to parse download stats', e);
      }
    };

window.showTracklist = (tracksJson) => {
  setFetchingState('success');
  const tracks = typeof tracksJson === 'string' ? JSON.parse(tracksJson) : tracksJson;
  renderTracks(tracks, 1);
  $('fetchBtn').disabled = false;
  $('text-search-container')?.classList.add('hidden');
};

window.app_download_finished = (success = true, indices = null) => {
  // Close out the items of *this* batch only. Marking every active row done
  // was wrong as soon as a second batch was queued behind the first (the
  // backend runs them one at a time now, see _await_download_slot): the
  // waiting batch's tracks were reported finished before they had started.
  // Matched on the ids startDownloadQueue dispatched, not on `indices`:
  // those are tracklist positions, and two fetches put two different tracks
  // at index 0, so a queue holding both closed out the wrong rows. `indices`
  // is still accepted for older builds, and a build that pushes neither
  // falls back to the previous all-active behaviour.
  const dispatched = dispatchedBatches.shift() || null;
  const byIndex = !dispatched && Array.isArray(indices) ? new Set(indices) : null;
  const inBatch = (item) => {
    if (dispatched) return dispatched.has(item.id);
    if (byIndex) return byIndex.has(item.index);
    return true;
  };
  const activeItems = queue
    .map((item, qi) => (item.status === 'active' && inBatch(item) ? qi : -1))
    .filter(i => i >= 0);
  
  // Close out items from the completed batch
  if (activeItems.length > 0) {
    activeItems.forEach(qi => updateQueueItem(qi, success ? 'done' : 'error', success ? 100 : 0));
  }

  dismissDownloadToast();
  
  // Check if there are still any downloads running concurrently
  const stillActive = queue.some(q => q.status === 'active');
  if (!stillActive) {
    isDownloading = false;
    downloadToastMuted = false;
    resetQueueDuration();
    setStatus(success ? 'Download complete! ✓' : 'Error during download.');
    logMessage(success ? 'All downloads finished.' : 'Download failed.', success ? 'ok' : 'error');
  }
  
  // Safety fallback: trigger any newly added tracks that got stuck
  const waiting = queue.filter(q => q.status === 'waiting');
  if (waiting.length > 0) {
    startDownloadQueue();
  }
  loadFailedTracks();
};
// A download this page did not dispatch — a batch the backend resumed after a
// restart, or a retry from the missing-tracks list — ends here instead of in
// app_download_finished, which closes the oldest batch *this page* sent and
// would close the wrong rows.
window.app_background_download_finished = (success = true, count = 0) => {
  loadFailedTracks();
  restoreDownloadQueue(success);
  scheduleDownloadsReload();
  logMessage(
    success
      ? `Background download finished (${count} track(s)).`
      : 'Background download failed.',
    success ? 'ok' : 'error',
  );
};
window.loadHistoryAndProfiles = async () => {
  if (!window.pywebview?.api) return;
  loadFailedTracks();
  restoreDownloadQueue();
  try {
    const hist     = await window.pywebview.api.get_history();
    renderRecent(hist);
    const profiles = await window.pywebview.api.get_profiles();
    const sel      = $('profile-select');
    sel.innerHTML  = '<option value="">Select…</option>';
    profiles.forEach(p => {
      const o = document.createElement('option'); o.value = p; o.textContent = p;
      sel.appendChild(o);
    });
    try {
      const v = await window.pywebview.api.get_version();
      const tb = document.getElementById('tb-version');
      const hero = document.getElementById('hero-version');
      if (tb) tb.innerText = v;
      if (hero) hero.innerText = v && v !== 'unknown' ? `v${v}` : 'v...';
    } catch(e) { /* ignore */ }
  } catch(e) { logMessage('Could not load history/profiles: ' + e, 'warn'); }
};

// ── Status bar ────────────────────────────────────────────────────────────────
function setStatus(msg, loading = false) {
  const statusText = $('status-text');
  if (statusText) statusText.textContent = msg || '';
  // The strip only exists while it has something to say; an empty message is
  // how every caller clears it.
  const bar = $('status-bar');
  if (bar) bar.classList.toggle('hidden', !msg);
  const spinner = $('spinner');
  if (spinner) spinner.style.display = loading && msg ? 'block' : 'none';
}
function setTrackRenderStatus(msg, visible = false) {
  const el = $('track-render-status');
  if (!el) return;
  el.textContent = msg;
  el.classList.toggle('hidden', !visible);
}

function setPlaycountHeaderLabel(label) {
  const header = document.querySelector('.track-table-header');
  if (!header) return;
  // header children: [empty, #, Title, Playcount, Duration, Actions]
  if (header.children && header.children[3]) header.children[3].textContent = label;
}
