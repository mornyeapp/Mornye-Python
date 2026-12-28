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
  } catch(e) {}
};
window.updateFolderLabel = (path) => {
  $('folder-path').textContent = path; $('folder-path').title = path;
  if (typeof setupFolderChanged === 'function') setupFolderChanged(path);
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
          const activeItem = queue.find(q => q.status === 'active' && !q.held);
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
          // Only the unfinished rows of the batch (or job) an entry belongs
          // to: the same song may be a row of another list, finished or not.
          // These numbers show progress; app_download_batch_ended alone says
          // how a track ended.
          //
          // The rows are indexed once per push instead of being scanned once
          // per entry: those scans were quadratic in the queue length, and
          // Python pushes this payload four times a second.
          const rows = new Map();
          const keysOf = (scope, id, title, artist) => [
            id && `${scope}\u0000${id}`, title && `${scope}\u0000${title}\u0000${artist}`,
          ].filter(Boolean);
          queue.forEach(q => {
            if (q.paused || (q.status !== 'waiting' && q.status !== 'active')) return;
            for (const scope of [q.job, q.batch].filter(Boolean)) {
              for (const key of [...keysOf(scope, q.spotify_id), ...keysOf(scope, q.id, q.title, q.artist)]) {
                if (!rows.has(key)) rows.set(key, q);
              }
            }
          });
          data.queue.forEach(stat => {
            let item = null;
            for (const scope of [stat.job, stat.batch].filter(Boolean)) {
              const key = [
                ...keysOf(scope, stat.id), ...keysOf(scope, stat.spotify_id, stat.track_name, stat.artist_name),
              ].find(k => rows.has(k));
              if (key) { item = rows.get(key); break; }
            }
            if (!item) return;
            if (stat.status === 'downloading') item.status = 'active';
            if (stat.status && stat.status !== 'queued') delete item.held;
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

// The batch is over as far as the toasts go. Its rows are settled by
// app_download_batch_ended, which says what happened to each track.
window.app_download_finished = (success = true, indices = null) => {
    dismissDownloadToast();
    loadFailedTracks();
  };
// The end of one batch: `results` is the server's word for each track it
// finished; `rest` says what became of the others, "running" while the batch
// still is. A row is downloaded only when its own track is in `results`,
// whatever order batches end in. `stopped` marks a Stop all or Finish current.
window.app_download_batch_ended = ({
    batch, job, results = {}, rest = 'failed', stopped = false, retry_keys = [],
  } = {}) => {
    const gone = new Set();
    const mine = new Set();
    for (const item of queue) {
      if (!(batch && item.batch === batch) && !(job && item.job === job)) continue;
      mine.add(item.spotify_id);
      const result = results[item.spotify_id];
      if (result === 'dropped') {
        // Taken out of the download: neither downloaded nor failed.
        gone.add(item);
      } else if (result === 'skipped' && item.status === 'done') {
        // Run again and found on disk: it was downloaded all the same.
        continue;
      } else if (result) {
        item.status = result === 'failed' ? 'error' : result;
        if (result !== 'failed') item.progress = 100;
      } else if (item.status === 'done' || item.status === 'skipped' || rest === 'running') {
        continue;
      } else if (rest === 'paused') {
        Object.assign(item, { status: 'waiting', progress: 0, paused: true, job });
      } else if (rest === 'failed') {
        item.status = 'error';
      } else {
        // Never started, or cut off: not downloaded.
        gone.add(item);
      }
    }
    if (gone.size) queue = queue.filter(q => !gone.has(q));
    // A song being removed may have finished all the same: Undo, or "had
    // already started", brings it back as it ended.
    for (const item of dlAway) {
      if (!(batch && item.batch === batch) && !(job && item.job === job)) continue;
      const result = results[item.spotify_id];
      if (result && result !== 'dropped' && !(result === 'skipped' && item.status === 'done')) item.status = result === 'failed' ? 'error' : result;
    }
    // Only this batch's own retries: another may be waiting its turn.
    for (const key of [...dlRetrying.keys()]) {
      const id = key.split('|')[0].replace(/^id:/, '');
      if (results[id] || (rest === 'dropped' && (retry_keys.includes(key) || mine.has(id)))) {
        dlRetrying.delete(key);
      }
    }
    // Over: run again (a retry from the phone), it is listed from the server.
    if (rest !== 'running' && rest !== 'paused') dlSentBatches.delete(batch);
    // Sent as paused and running after all: the lists held behind it go.
    if (dlPausedBatches.has(batch) && (rest === 'running' || rest === 'failed')) {
      dlPausedBatches.delete(batch);
      dlReleaseUnsent();
    }
    if (rest === 'running') {
      if (Object.values(results).includes('failed')) loadFailedTracks();
      renderQueue();
      return;
    }
    loadFailedTracks();
    renderQueue();

    if (!queue.some(q => q.status === 'active')) {
      isDownloading = false;
      downloadToastMuted = false;
      resetQueueDuration();
      const failed = Object.values(results).includes('failed') || (rest === 'failed' && !Object.keys(results).length);
      setStatus(rest === 'dropped' || rest === 'paused' ? '' : failed ? 'Error during download.' : 'Download complete! ✓');
    }
    // Lists waiting their turn. Not after a Stop: it removes them. Nor after a
    // Pause: Resume starts them.
    if (!dlStopping && !stopped && !(dlControls && rest === 'paused')
      && queue.some(q => q.status === 'waiting' && !q.job && !q.paused)) {
      startDownloadQueue();
    }
  };
// The persisted queue changed: a job paused, resumed or cancelled somewhere.
let dlJobsTimer = null;
window.app_download_jobs_changed = () => {
    clearTimeout(dlJobsTimer);
    dlJobsTimer = setTimeout(() => restoreDownloadQueue(), 150);
  };
// A download this page did not dispatch — a batch the backend resumed after a
// restart, or a retry from the missing-tracks list — ends here instead of in
// app_download_finished, which closes the oldest batch *this page* sent and
// would close the wrong rows.
window.app_background_download_finished = (success = true, count = 0) => {
  // A retry that failed to run at all leaves its entry as it was.
  if (!success) dlRetrying.clear();
  loadFailedTracks();
  restoreDownloadQueue();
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
