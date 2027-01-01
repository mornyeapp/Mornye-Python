// js/local-tools.js — local files: folder browser and auto-tagger, convert, tag editor,
// audio analysis, reorganiser; weekly releases, concerts, lyrics translation.
// Part of the app script: see the note at the top of app.js.

// ── Folder Browser for Local Auto-Tagger ──────────────────────────────────

let currentFolderBrowserPath = null;
let folderBrowserTarget = 'local';   // which page asked for a folder: 'local' | 'player'
let currentFolderBrowserParent = null;

// Wrapper for the "← Back" button: navigateFolderBrowser() needs the real
// parent path from the server (stored after each browse), not a literal
// '..' — the server resolves paths itself and has no notion of a relative
// '..' relative to nothing.
function goFolderBrowserBack() {
    if (currentFolderBrowserParent) {
        navigateFolderBrowser(currentFolderBrowserParent);
    }
}

async function openFolderBrowser(target) {
    folderBrowserTarget = ['player', 'download'].includes(target) ? target : 'local';
    const modal = $('folder-browser-modal');
    modal.classList.remove('hidden');
    modal.focus();

    // Escape key handler
    const escapeHandler = (e) => {
        if (e.key === 'Escape') {
            closeFolderBrowser();
        }
    };
    modal.addEventListener('keydown', escapeHandler);
    modal.dataset.escapeAttached = 'true';

    currentFolderBrowserParent = null;
    const currentPath = (folderBrowserTarget === 'download'
        ? $('folder-path').textContent
        : $(folderBrowserTarget === 'player' ? 'player-path-input' : 'local-path-input').value
    ).trim() || null;

    if (window.pywebview?.api) {
        const api = window.pywebview.api;
        try {
            // Start where the field already points; the home folder is the
            // fallback. (Starting at '/' is refused in the web build, which
            // only browses inside the approved folders.)
            const homePath = typeof api.get_home_dir === 'function' ? await api.get_home_dir() : null;
            if (currentPath || homePath) {
                await navigateFolderBrowser(currentPath || homePath);
                return;
            }
        } catch (err) {
            console.warn('pywebview folder browse fallback failed:', err);
        }
    }

    if (currentPath) {
        await navigateFolderBrowser(currentPath);
        return;
    }

    try {
        const response = await fetch('/api/get-home-dir');
        if (!response.ok) {
            console.warn('get-home-dir endpoint not available, using /');
            await navigateFolderBrowser('/');
            return;
        }
        const data = await response.json();
        const homePath = data.home_dir || '/';
        await navigateFolderBrowser(homePath);
    } catch (err) {
        console.warn('Failed to get home dir, falling back to root:', err);
        await navigateFolderBrowser('/');
    }
}

function closeFolderBrowser() {
    $('folder-browser-modal').classList.add('hidden');
}

async function navigateFolderBrowser(path) {
    if (!path) return;

    const modal = $('folder-browser-modal');
    if (modal.classList.contains('hidden')) return;

    try {
        let data;

        if (window.pywebview?.api && typeof window.pywebview.api.browse_folder === 'function') {
            data = await window.pywebview.api.browse_folder(path);
        } else {
            console.log('[FolderBrowser] Navigating to:', path);
            const encodedPath = encodeURIComponent(path);
            const url = `/api/browse-folder?path=${encodedPath}`;
            const response = await fetch(url);
            if (!response.ok) {
                const errorData = await response.json().catch(() => ({ error: response.statusText }));
                throw new Error(errorData.error || `HTTP ${response.status}`);
            }
            data = await response.json();
        }

        if (!data || data.error) {
            toastMgr.error(`Browse error: ${data?.error || 'Unknown folder browse error'}`);
            console.error('[FolderBrowser] Backend error:', data?.error || data);
            return;
        }

        currentFolderBrowserPath = data.path;
        currentFolderBrowserParent = data.parent || null;
        $('fb-path').value = data.path;

        const entriesDiv = $('fb-entries');
        entriesDiv.innerHTML = '';

        const items = [];
        (data.directories || []).forEach(dirName => {
            items.push({
                type: 'dir',
                name: dirName,
                path: (data.path || '') + '/' + dirName,
            });
        });
        (data.files || []).forEach(fileName => {
            items.push({
                type: 'file',
                name: fileName,
                path: (data.path || '') + '/' + fileName,
            });
        });

        if (items.length > 0) {
            items.forEach(item => {
                const div = document.createElement('div');
                div.className = 'fb-entry';
                makeActivatable(div);
                const icon = item.type === 'dir'
                    ? '<svg width="14" height="14" viewBox="0 0 24 24" fill="currentColor"><path d="M22 19a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h5l2 3h9a2 2 0 0 1 2 2z"/></svg>'
                    : '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M14 2H7a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8z"/><path d="M14 2v6h6"/><path d="M9 13h6M9 17h6"/></svg>';
                div.innerHTML = icon + ' ';
                div.appendChild(document.createTextNode(item.name));

                div.onclick = async () => {
                    if (item.type === 'dir') {
                        await navigateFolderBrowser(item.path);
                        return;
                    }

                    applyFolderBrowserChoice(item.path);
                };

                entriesDiv.appendChild(div);
            });
        } else {
            entriesDiv.innerHTML = '<div class="fb-empty">No files or subdirectories found.</div>';
        }

        $('fb-back').disabled = !data.parent;
        $('fb-back').classList.toggle('is-root', !data.parent);

    } catch (err) {
        console.error('[FolderBrowser] Navigation error:', err);
        toastMgr.error(`Failed to browse: ${err.message}`);
    }
}

function setFolderPath() {
    if (currentFolderBrowserPath) applyFolderBrowserChoice(currentFolderBrowserPath);
}

// The folder picker is shared: Fix Local Files and the Player open it, and
// so does Settings' Choose Folder when the desktop app is told to use it
// instead of the native dialog (MORNYE_FOLDER_DIALOG=builtin, see app.py).
function applyFolderBrowserChoice(path) {
    closeFolderBrowser();
    if (folderBrowserTarget === 'download') {
        window.pywebview?.api?.set_download_dir?.(path)
            .then((res) => {
                if (res?.ok) toastMgr.success(`Download folder: ${res.download_dir}`);
                else toastMgr.error(res?.error || 'Could not use that folder.');
            })
            .catch((err) => toastMgr.error(`Could not use that folder: ${err}`));
        return;
    }
    if (folderBrowserTarget === 'player') {
        if (addPlayerFolder(path)) playerFoldersChanged();
        else toastMgr.info('That folder is already in the library.');
        return;
    }
    $('local-path-input').value = path;
    toastMgr.success(`Selected: ${path}`);
    startLocalScan();
}

async function startLocalScan() {
    const path = $('local-path-input').value.trim();
    if (!path) {
        toastMgr.error("Please enter a valid folder or file path.");
        return;
    }

    setTaBtnState($('btn-scan-local'), 'loading');
    $('local-results-wrap').classList.add('hidden');
    $('local-footer').classList.add('hidden');
    localScanData = [];
    localScan.pending.clear();
    if (localScan.raf) { cancelAnimationFrame(localScan.raf); localScan.raf = 0; }
    $('local-track-rows').innerHTML = '';
    localList.view = [];
    localList.shown = 0;
    localList.rows.clear();
    localList.picked.clear();
    localList.applied.clear();
    localScan.id = null;
    localScan.path = path;
    paintScanBar('local-scan', { phase: 'listing', done: 0, total: 0 }, localScan);

    try {
        if (window.pywebview?.api && typeof window.pywebview.api.scan_local === 'function') {
            const result = await window.pywebview.api.scan_local(path);
            if (result && result.status === 'error') {
                throw new Error(result.error || 'Scan failed');
            }
            localScanAdopt(result?.scan);
        } else {
            const response = await fetch('/api/scan_local', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify([path]),
            });
            const data = await response.json().catch(() => ({}));
            if (!response.ok) {
                throw new Error(data?.error || 'Failed to start local scan');
            }
            if (data?.result?.status === 'error') {
                throw new Error(data.result.error || 'Scan failed');
            }
            localScanAdopt(data?.result?.scan);
        }
    } catch (err) {
        paintScanBar('local-scan', null, localScan);
        console.error('[LocalScan] start failed:', err);
        setTaBtnState($('btn-scan-local'), 'error');
        setTimeout(() => setTaBtnState($('btn-scan-local'), 'default'), 2500);
        toastMgr.error(err.message || 'Failed to start local scan');
    }
}

// The scan whose events the list follows: a newer scan of the same page
// replaces it, and events of an older one are dropped.
const localScan = { id: null, last: 0, path: '', raf: 0, pending: new Set(), scanSamples: [] };

function localScanAdopt(id) {
  if (typeof id !== 'number') return;
  localScan.last = Math.max(localScan.last, id);
  if (localScan.id === null) localScan.id = id;
}

function localScanAccept(p) {
  if (localScan.id === null) {
    if (typeof p?.scan !== 'number' || p.scan < localScan.last) return false;
    localScan.id = p.scan;
    localScan.last = p.scan;
  }
  return p?.scan === localScan.id;
}

// Results by file, in the order they first came: a later result for the
// same file (it changed on disk, or its stored result had grown old)
// replaces it in place and a new file goes at the end, so the rows already
// on screen keep their index. `touched` is the indices that changed.
function mergeLocalResults(current, incoming) {
  const items = current.slice();
  const at = new Map(items.map((e, i) => [e.file_path, i]));
  const touched = [];
  for (const e of incoming || []) {
    let i = at.get(e.file_path);
    if (i === undefined) { i = items.length; at.set(e.file_path, i); items.push(e); }
    else items[i] = e;
    touched.push(i);
  }
  return { items, touched };
}

//: Rows of the list in the page at a time; the next ones are added as the
//: end of the list scrolls into view. Every file used to get a row, and
//: laying out a list of thousands of rows again after each batch of
//: results (~40 ms a batch at 3,000 files, growing with the folder) is
//: what kept the window stalling for as long as a scan ran.
const LOCAL_PAGE = 120;

// What the list shows. `view` is the indices of localScanData that pass
// the filter, in order; the first `shown` of them have a row, kept in
// `rows` by index. The ticks are kept here by file, not in the rows, since
// most files have no row: `picked` is what the user chose (a file not in
// it is ticked when its match is safe), `applied` the files already tagged.
const localList = { view: [], shown: 0, rows: new Map(), picked: new Map(), applied: new Set() };

function localHasMatch(item) {
  return !!(item && item.candidates && item.candidates[0]);
}

function localIsPicked(item) {
  if (!localHasMatch(item) || localList.applied.has(item.file_path)) return false;
  const choice = localList.picked.get(item.file_path);
  return choice === undefined ? !!item.candidates[0].is_safe : choice;
}

// The indices of the ticked files, rows on screen or not.
function localPickedIndices() {
  const out = [];
  localScanData.forEach((item, i) => { if (localIsPicked(item)) out.push(i); });
  return out;
}

// A row's box was ticked or unticked.
function localPick(cb) {
  const item = localScanData[Number(cb.value)];
  if (item) localList.picked.set(item.file_path, cb.checked);
  updateLocalSelection();
}

function localViewIndices() {
  const terms = localSearchTerms(localQuery);
  const out = [];
  localScanData.forEach((item, i) => {
    if (item && localPassesFilter(item, localFilter)
        && (!terms.length || localMatchesSearch(item, terms))) out.push(i);
  });
  return out;
}

//: What the search box above the list asks for; '' shows every file.
let localQuery = '';
let localSearchTimer = 0;

function localSearchTerms(query) {
  return String(query || '').toLowerCase().split(/\s+/).filter(Boolean);
}

// The text a file is found by: its tags (or what its name gave), its file
// name and the match it would get. Kept per result, since a scan asks
// again every frame while results arrive; a changed result is a new object.
const localSearchText = new WeakMap();

// Every word of the search is somewhere in it, in any order: "queen
// bohemian" finds "Bohemian Rhapsody" by Queen.
function localMatchesSearch(item, terms) {
  let text = localSearchText.get(item);
  if (text === undefined) {
    const meta = (item.candidates && item.candidates[0] && item.candidates[0].metadata) || {};
    text = [
      item.old_title, item.old_artist, item.old_album, item.guessed_title, item.guessed_artist,
      String(item.file_path || '').split(/[\\/]/).pop(), meta.title, meta.first_artist, meta.album,
    ].filter(Boolean).join(' ').toLowerCase();
    localSearchText.set(item, text);
  }
  return terms.every(t => text.includes(t));
}

// Typing in the search box: the list follows once the typing pauses.
function filterLocalSearch() {
  clearTimeout(localSearchTimer);
  localSearchTimer = setTimeout(() => {
    localQuery = ($('local-search')?.value || '').trim();
    $('local-search-clear')?.classList.toggle('hidden', !localQuery);
    renderLocalTracks();
  }, 120);
}

function clearLocalSearch() {
  const input = $('local-search');
  if (input) input.value = '';
  clearTimeout(localSearchTimer);
  localQuery = '';
  $('local-search-clear')?.classList.add('hidden');
  renderLocalTracks();
  input?.focus();
}

// Said in the list when the search or the filter leaves no file to show.
function localNoMatchNote(container) {
  if (localList.view.length || !localScanData.length || container.querySelector(':scope > .local-nomatch')) return;
  const note = document.createElement('div');
  note.className = 'local-nomatch u-p-40-20 u-ta-center u-c-muted u-fs-14';
  note.textContent = localQuery ? `No file matches "${localQuery}".` : 'No file in this group.';
  container.appendChild(note);
}

// Watches the "Loading more" marker against the list itself, which scrolls
// on its own: against the window, the page around the list hides the
// marker and the next rows would never come.
let localIO = null;
function localObserver(container) {
  if (!localIO && typeof IntersectionObserver === 'function') {
    localIO = new IntersectionObserver(entries => {
      for (const en of entries) {
        if (en.isIntersecting && en.target.isConnected) localAppendRows(LOCAL_PAGE);
      }
    }, { root: container, rootMargin: '300px' });
  }
  return localIO;
}

// Adds rows for the next `count` files of the view, then the "Loading
// more" marker when some are still without a row.
function localAppendRows(count) {
  const container = $('local-track-rows');
  if (!container) return;
  if (!localObserver(container)) count = Infinity;
  let more = container.querySelector(':scope > .local-more');
  const from = localList.shown;
  const to = Math.min(localList.view.length, from + count);
  if (to > from) {
    const frag = document.createDocumentFragment();
    for (let k = from; k < to; k++) {
      const i = localList.view[k];
      const row = localRowElement(localScanData[i], i);
      localList.rows.set(i, row);
      frag.appendChild(row);
    }
    container.insertBefore(frag, more);
  }
  localList.shown = to;
  const left = to < localList.view.length;
  if (left && !more) {
    more = document.createElement('div');
    more.className = 'local-more';
    more.textContent = 'Loading more…';
    container.appendChild(more);
    localIO.observe(more);
  } else if (!left && more) {
    localIO?.unobserve(more);
    more.remove();
  } else if (left && to > from) {
    // Observed again so that a marker still in view after this page
    // (the user is at the bottom) asks for the next one.
    localIO.unobserve(more);
    localIO.observe(more);
  }
}

function scheduleLocalRows() {
  if (!localScan.raf) localScan.raf = requestAnimationFrame(paintLocalRows);
}

// Brings the list up to date with the results that came in since the last
// frame: a changed file that has a row gets a new one, and new files get a
// row while the list is still short of a page (else the "Loading more"
// marker adds them as the user scrolls). If the rows on screen are no
// longer the first of the view (a file changed state under a filter), the
// rows are built again.
function paintLocalRows() {
  localScan.raf = 0;
  const container = $('local-track-rows');
  if (!container) return;
  const touched = localScan.pending;
  localScan.pending = new Set();
  const view = localViewIndices();
  const same = localList.shown <= view.length
    && localList.view.slice(0, localList.shown).every((i, k) => view[k] === i);
  const fresh = !localList.shown;
  $('local-results-wrap').classList.remove('hidden');
  $('local-footer').classList.remove('hidden');
  // The first results of a scan start at the top: the list was hidden
  // when the scan began, and a hidden list keeps the old scroll position.
  if (fresh) container.scrollTop = 0;
  if (!same) {
    renderLocalTracks(true);
  } else {
    if (fresh && view.length) container.innerHTML = '';  // the "no files" or "no match" note
    localList.view = view;
    for (const i of touched) {
      const old = localList.rows.get(i);
      if (!old) continue;
      const row = localRowElement(localScanData[i], i);
      old.replaceWith(row);
      localList.rows.set(i, row);
    }
    localAppendRows(Math.max(0, LOCAL_PAGE - localList.shown));
    localNoMatchNote(container);
  }
  scheduleLocalSummary();
}

// Results arrive in parts: those stored by an earlier scan of the folder
// at once (cached), then the files that were new or changed as they are
// matched.
window.app_local_scan_chunk = function(p) {
  if (!localScanAccept(p)) return;
  const { items, touched } = mergeLocalResults(localScanData, p.files);
  localScanData = items;
  touched.forEach(i => localScan.pending.add(i));
  scheduleLocalRows();
};

window.app_local_scan_progress = function(p) {
  if (!localScanAccept(p)) return;
  paintScanBar('local-scan', p, localScan);
};

// Stops the scan in progress: what was worked out so far stays in the
// list (and is stored, so scanning again picks up from there).
async function cancelLocalScan() {
  const stop = $('local-scan-stop');
  if (stop) stop.disabled = true;
  let res = null;
  try {
    res = await window.pywebview?.api?.cancel_local_scan?.();
  } finally {
    if (stop) stop.disabled = false;
  }
  if (!res || res.status !== 'ok') toastMgr.error('Could not stop the scan.');
}

window.app_local_scan_cancelled = function(p) {
  if (localScan.id === null || p?.scan !== localScan.id) return;
  const n = localScanData.length;
  // Nothing found yet is not "no audio files in this folder"; the rows
  // still to paint are painted as usual.
  paintScanBar('local-scan', null, localScan);
  setTaBtnState($('btn-scan-local'), 'default');
  toastMgr.info(n ? `Scan stopped: ${n} file${n === 1 ? '' : 's'} shown.` : 'Scan stopped.');
};

window.app_local_scan_done = function(p) {
  if (!localScanAccept(p)) return;
  const gone = new Set(p.removed || []);
  if (gone.size || !localScanData.length) {
    // Rows leave the list: indices shift, so it is drawn again whole.
    localScanData = localScanData.filter(e => !gone.has(e.file_path));
    if (localScan.raf) { cancelAnimationFrame(localScan.raf); localScan.raf = 0; }
    renderLocalTracks(true);
    $('local-results-wrap').classList.remove('hidden');
    $('local-footer').classList.remove('hidden');
    updateLocalSelection();
  }
  paintScanBar('local-scan', null, localScan);
  setTaBtnState($('btn-scan-local'), 'default');
  const n = localScanData.length;
  const checked = Number(p.checked) || 0;
  toastMgr.success(checked < n
    ? `Scan complete: ${n} files, ${checked} new or changed.`
    : `Scan complete: found ${n} files.`);
};

// Called by backend on scan error
window.app_local_scan_error = function(err) {
    paintScanBar('local-scan', null, localScan);
    setTaBtnState($('btn-scan-local'), 'error');
    setTimeout(() => setTaBtnState($('btn-scan-local'), 'default'), 2500);
    toastMgr.error("Scan failed: " + err);
};

// Builds the rows again from the first file of the view. `keepPlace`
// keeps as many rows as there were and where the list was scrolled to (a
// file was edited, converted or moved); otherwise it starts from the top
// (the filter changed).
function renderLocalTracks(keepPlace = false) {
    const container = $('local-track-rows');
    const top = container.scrollTop;
    const count = keepPlace ? Math.max(LOCAL_PAGE, localList.shown) : LOCAL_PAGE;
    localScan.pending.clear();
    localList.rows.clear();
    localList.shown = 0;
    localList.view = localViewIndices();
    container.innerHTML = '';

    if (!localScanData.length) {
        container.innerHTML = '<div class="u-p-40-20 u-ta-center u-c-muted u-fs-14">No supported audio files found in this folder (FLAC, MP3, M4A/AAC, OGG, Opus, WAV, AIFF, WMA, WavPack, APE and more).</div>';
        return;
    }

    localAppendRows(count);
    localNoMatchNote(container);
    container.scrollTop = keepPlace ? top : 0;
    renderLocalSummary();
}

// One row of the Fix Local Files list; `i` is the item's index in
// localScanData, which its checkbox and buttons carry.
function localRowElement(item, i) {
        const best = item.candidates && item.candidates[0];
        const hasMatch = !!best;
        const isSafe = hasMatch && best.is_safe;
        
        const oldCover = item.old_cover_base64
            ? `<img src="${item.old_cover_base64}" alt="cover" decoding="async">`
            : `🎵`;
            
        const fileName = item.file_path.split(/[\\/]/).pop();
        const oldTitle = item.old_title || item.guessed_title || fileName;
        const oldArtist = item.old_artist || item.guessed_artist || "Unknown Artist";
        
        let newCol = `<div class="u-c-muted u-fs-12_5 u-fst-italic">No match found</div>`;
        let scoreCol = `<span class="local-badge err">No Match</span>`;
        let checkbox = `<input type="checkbox" class="local-cb" value="${i}" data-file-path="${escHtml(item.file_path)}" disabled>`;
        const done = localList.applied.has(item.file_path);

        if (hasMatch) {
            const newCover = best.metadata.cover_url || best.metadata.cover || '';
            // Lazy: a folder of thousands of files would otherwise fetch
            // every candidate's cover from the network as its row appears,
            // the ones far below the fold included.
            const newCoverHtml = newCover
                ? `<img src="${escHtml(newCover)}" alt="" loading="lazy" decoding="async">`
                : `🎵`;
            const newTitle = best.metadata.title || '';
            const newArtist = best.metadata.first_artist || '';

            // Diffing logic: mark as different if texts don't match (case insensitive)
            const hlTitle = oldTitle.toLowerCase() !== newTitle.toLowerCase() ? 'diff' : '';
            const hlArtist = oldArtist.toLowerCase() !== newArtist.toLowerCase() ? 'diff' : '';

            newCol = `
                <div class="local-cell-content">
                    <div class="local-thumb">${newCoverHtml}</div>
                    <div class="local-info">
                        <div class="local-title ${hlTitle}" title="New: ${escHtml(newTitle)}">${escHtml(newTitle)}</div>
                        <div class="local-artist ${hlArtist}">${escHtml(newArtist)}</div>
                    </div>
                </div>
            `;

            // An ISRC hit is an identity check, not a similarity score, so it
            // says so instead of showing a meaningless 100%. A row that scored
            // well but is held back — the title disagrees, or it looks like a
            // live/remix version with no duration to confirm it — explains why
            // it is not pre-ticked, rather than leaving the user to wonder.
            if (best.how === 'isrc') {
                scoreCol = `<span class="local-badge ok" title="Matched by ISRC — the file's own recording ID, not a guess">ISRC</span>`;
            } else {
                let why = 'Confidence score';
                if (!isSafe && best.confidence >= 90) {
                    if (!best.artist_known) {
                        why = 'This file has no artist — in tags or in its name — so only the title was compared. Check before applying';
                    } else if (best.variant_unconfirmed) {
                        why = 'Looks like a different version (live/remix/instrumental) and there is no duration to confirm it — check before applying';
                    } else {
                        why = 'The titles do not agree closely enough to apply this unattended — check before applying';
                    }
                }
                scoreCol = `<span class="local-badge ${isSafe ? 'ok' : 'warn'}" title="${escHtml(why)}">${best.confidence}%</span>`;
            }
            checkbox = `<input type="checkbox" class="local-cb" value="${i}" data-file-path="${escHtml(item.file_path)}" ${localIsPicked(item) ? 'checked' : ''} ${done ? 'disabled' : ''} data-onchange="localPick(this)">`;
        } else if (item.error) {
            scoreCol = `<span class="local-badge err">Error</span>`;
            newCol = `<div class="u-c-red u-fs-11">${escHtml(item.error)}</div>`;
        }

        const row = document.createElement('div');
        row.className = 'track-row local-row u-cols-24-1fr-80-1fr u-cursor-default';
        
        row.innerHTML = `
            <div class="tr-check">${checkbox}</div>
            <div class="local-cell-content">
                <div class="local-thumb">${oldCover}</div>
                <div class="local-info">
                    <div class="local-title" title="Current: ${escHtml(oldTitle)}">${escHtml(oldTitle)}</div>
                    <div class="local-artist">${escHtml(oldArtist)}</div>
                    <div class="u-ff-jetbrains-mono-monospace u-fs-9_5 u-c-muted u-o-hidden u-text-overflow-ellipsis u-ws-nowrap u-mt-3" title="${escHtml(item.file_path)}">${escHtml(fileName)}</div>
                    ${localIssueBadgesHtml(item.issues)}
                    <div class="local-actions">
                      <button type="button" class="local-convert-btn" data-player title="Play this file as it is stored" data-onclick="playLocal(${i})">Play</button>
                      <button type="button" class="local-convert-btn" title="Edit the tags, cover and lyrics of this file" data-onclick="openTagEditor(${i})">Edit</button>
                      <button type="button" class="local-convert-btn" title="Convert this file to another format" data-onclick="openConvertDialog([${i}])">Convert</button>
                      <button type="button" class="local-convert-btn" title="Show technical details and a spectrogram" data-onclick="openAnalyze(${i})">Analyze</button>
                    </div>
                </div>
            </div>
            <div class="u-ta-center">${scoreCol}</div>
            ${newCol}
        `;
        // What the summary above the list counts and filters by.
        row.dataset.state = localRowState(item);
        row.dataset.index = String(i);
        return row;
}

// What the scan found wrong with a file as it is (core/library_health.py).
const LOCAL_ISSUE_LABELS = {
  missing_title: 'No title',
  missing_artist: 'No artist',
  missing_album: 'No album',
  missing_cover: 'No cover',
  lyrics_missing: 'No lyrics',
  lyrics_unsynced: 'Lyrics not synced',
  lyrics_zero_stamps: 'Lyrics all at 00:00',
  lyrics_timing: 'Lyrics timed for another length',
  lyrics_wrong_script: 'Lyrics in another script',
  lyrics_censored: 'Censored words in lyrics',
};

function localIssueBadgesHtml(issues) {
  const list = Array.isArray(issues) ? issues : [];
  if (!list.length) return '';
  return `<div class="local-issues">${list.map(code =>
    `<span class="local-issue" data-issue="${escHtml(code)}">${escHtml(LOCAL_ISSUE_LABELS[code] || code)}</span>`).join('')}</div>`;
}

// What "Restore censored words" works on: among the listed files that have
// them, the ones the user ticked, else all. A file with no match cannot be
// ticked and a sure one is ticked from the start, so only a tick the user
// made counts.
function localCensoredPaths(items, view, picked) {
  const listed = view.map(i => items[i])
    .filter(item => item?.issues?.includes('lyrics_censored'))
    .map(item => item.file_path);
  const chosen = listed.filter(path => picked.get(path) === true);
  return chosen.length ? chosen : listed;
}

// True while the backend is restoring.
let localRestoringCensored = false;

function updateCensoredButton() {
  const btn = $('btn-uncensor-local');
  if (!btn || localRestoringCensored) return;
  const n = localCensoredPaths(localScanData, localList.view, localList.picked).length;
  btn.classList.toggle('hidden', !n || !window.pywebview?.api?.restore_censored_lyrics);
  btn.disabled = false;
  btn.textContent = `Restore censored words (${n})`;
}

async function restoreCensoredLyrics() {
  const paths = localCensoredPaths(localScanData, localList.view, localList.picked);
  if (!paths.length) return;
  const btn = $('btn-uncensor-local');
  localRestoringCensored = true;
  btn.disabled = true;
  btn.textContent = `Restoring 0/${paths.length}…`;
  const res = await apiSafe(window.pywebview?.api?.restore_censored_lyrics?.(paths));
  if (res?.status !== 'started') window.app_local_censored_error(res?.error || 'Could not start.');
}

window.app_local_censored_progress = function(p) {
  localRestoringCensored = true;
  const btn = $('btn-uncensor-local');
  if (btn) { btn.disabled = true; btn.textContent = `Restoring ${p.done}/${p.total}…`; }
};

window.app_local_censored_finished = function(p) {
  localRestoringCensored = false;
  // A file with no censored word left loses its flag.
  const clean = new Set((p.results || [])
    .filter(r => r.status === 'restored' && !r.left).map(r => r.file_path));
  localScanData = localScanData.map(item => clean.has(item.file_path)
    ? { ...item, issues: (item.issues || []).filter(code => code !== 'lyrics_censored') }
    : item);
  // One toast whatever the number of files; each reason is in the Logs.
  const text = `Censored words: ${p.restored} restored, ${p.nothing} with nothing found, ${p.failed} failed.`;
  const first = (p.results || []).find(r => r.status === 'failed');
  if (first) {
    const name = String(first.file_path || '').split(/[\\/]/).pop();
    toastMgr.warning(`${text} ${name}: ${first.error}${p.failed > 1 ? ' (all reasons in Logs)' : ''}`);
  } else toastMgr.success(text);
  if (localScanData.length) renderLocalTracks(true);
  updateLocalSelection();
};

window.app_local_censored_error = function(err) {
  localRestoringCensored = false;
  updateCensoredButton();
  toastMgr.error(`Could not restore censored words: ${err}`);
};

// 'issues' is a filter of its own, across the match states: a file can be
// "Ready" to retag and still have no lyrics.
function localPassesFilter(item, filter) {
  if (!filter) return true;
  if (filter === 'issues') return Array.isArray(item.issues) && item.issues.length > 0;
  return localRowState(item) === filter;
}

// A result's state in the list: what its row shows and the chips count.
function localRowState(item) {
    const best = item.candidates && item.candidates[0];
    if (!best) return item.error ? 'error' : 'none';
    return best.is_safe ? 'matched' : 'review';
}

//: Which rows the list shows: '' for all, else one row state.
let localFilter = '';

// Counts per state above the list; a click shows only that state.
//
// Counted from localScanData, not by querying the rows: during a scan this
// ran after every painted batch, and walking 4,000 rows each time (plus the
// filter and the selection count doing the same) is what made a large
// folder grind as it filled up.
function renderLocalSummary() {
    updateCensoredButton();
    const box = $('local-summary');
    if (!box) return;
    const counts = { matched: 0, review: 0, none: 0, error: 0, issues: 0 };
    let total = 0;
    for (const item of localScanData) {
        if (!item) continue;
        total += 1;
        counts[localRowState(item)] += 1;
        if (Array.isArray(item.issues) && item.issues.length) counts.issues += 1;
    }
    const chips = [
        ['', `${total} file${total === 1 ? '' : 's'}`, total],
        ['issues', 'Needs fixing', counts.issues],
        ['matched', 'Ready', counts.matched],
        ['review', 'Check', counts.review],
        ['none', 'No match', counts.none],
        ['error', 'Errors', counts.error],
    ].filter(([state, , n]) => state === '' || n > 0);
    const lost = localFilter && !chips.some(([state]) => state === localFilter);
    if (lost) localFilter = '';
    box.innerHTML = total ? chips.map(([state, label, n]) =>
        `<button type="button" class="local-chip ${state || 'all'}${localFilter === state ? ' active' : ''}" data-state="${state}" aria-pressed="${localFilter === state}">`
        + (state ? `<span class="local-chip-n">${n}</span> ` : '') + `${escHtml(label)}</button>`).join('') : '';
    box.querySelectorAll('.local-chip').forEach(btn => btn.addEventListener('click', () => {
        localFilter = btn.dataset.state === localFilter ? '' : btn.dataset.state;
        renderLocalTracks();
    }));
    if (lost) renderLocalTracks();  // its last file changed state
}

//: Pending timer for the summary and selection count while a scan paints.
let localSummaryTimer = 0;

// Both walk the whole result set, so while results keep arriving they run
// at most a few times a second instead of after every painted batch.
function scheduleLocalSummary() {
    if (localSummaryTimer) return;
    localSummaryTimer = setTimeout(() => {
        localSummaryTimer = 0;
        renderLocalSummary();
        updateLocalSelection();
    }, 400);
}

// ── Convert files to another format ─────────────────────────────────────────
let convertPaths = [];
let convertFormats = null;

async function openConvertDialog(indices) {
  const idx = Array.isArray(indices)
    ? indices
    : localPickedIndices();
  convertPaths = idx.map(i => localScanData[i]?.file_path).filter(Boolean);
  if (!convertPaths.length) {
    toastMgr.info('Tick at least one file to convert.');
    return;
  }
  if (!convertFormats) {
    try {
      convertFormats = (await window.pywebview?.api?.get_convert_formats?.()) || [];
    } catch (e) { convertFormats = []; }
  }
  if (!convertFormats.length) {
    toastMgr.error('Could not load the list of formats.');
    return;
  }
  const sel = $('convert-format');
  if (!sel.options.length) {
    sel.innerHTML = convertFormats.map(f =>
      `<option value="${escHtml(f.value)}">${escHtml(f.label)} — ${escHtml(f.hint)}</option>`).join('');
    $('convert-bitrate').innerHTML = [320, 256, 192, 160, 128, 96, 64]
      .map(b => `<option value="${b}">${b} kbps</option>`).join('');
  }
  $('convert-desc').textContent = convertPaths.length === 1
    ? convertPaths[0].split(/[\\/]/).pop()
    : `${convertPaths.length} files`;
  updateConvertOptions();
  $('convert-modal').classList.remove('hidden');
}

function closeConvertDialog() {
  $('convert-modal').classList.add('hidden');
}

function updateConvertOptions() {
  const f = (convertFormats || []).find(x => x.value === $('convert-format').value);
  const lossless = !!f?.lossless;
  $('convert-lossy-opts').classList.toggle('hidden', lossless);
  $('convert-lossless-opts').classList.toggle('hidden', !lossless);
  $('convert-lossless-opts').style.display = lossless ? 'flex' : 'none';
  $('convert-note').textContent = lossless
    ? 'Lossless targets only work on lossless sources (FLAC, ALAC, WAV, AIFF…): converting an MP3 or AAC file would only make it bigger.'
    : 'Tags, cover art and lyrics are carried over to the new file.';
}

async function startConvert() {
  const btn = $('convert-start-btn');
  const options = {
    format: $('convert-format').value,
    bitrate: $('convert-bitrate').value,
    keep_original: $('convert-keep').checked,
    max_bit_depth: parseInt($('convert-depth').value) || 0,
    dither: $('convert-dither')?.value || 'tpdf',
    max_sample_rate: parseInt($('convert-rate').value) || 0,
  };
  btn.disabled = true;
  btn.textContent = `Converting 0/${convertPaths.length}…`;
  const res = await apiSafe(window.pywebview?.api?.convert_local_files?.(convertPaths, options));
  if (!res || res.status !== 'started') {
    btn.disabled = false;
    btn.textContent = 'Convert';
    toastMgr.error(res?.error || 'Could not start the conversion.');
  }
}

window.app_local_convert_progress = function(payload) {
  $('convert-start-btn').textContent = `Converting ${payload.done}/${payload.total}…`;
  const last = payload.last || {};
  if (!last.success) {
    toastMgr.error(`${(last.file_path || '').split(/[\\/]/).pop()}: ${last.error}`);
  }
};

window.app_local_convert_finished = function(payload) {
  const btn = $('convert-start-btn');
  btn.disabled = false;
  btn.textContent = 'Convert';
  closeConvertDialog();
  const results = payload.results || [];
  const ok = results.filter(r => r.success);
  // Point each converted row at its new file so a follow-up "Apply tags"
  // does not aim at a source that has just been removed.
  ok.forEach(r => {
    const item = localScanData.find(e => e.file_path === r.file_path);
    if (item && r.output_path) item.file_path = r.output_path;
  });
  if (ok.length) renderLocalTracks(), updateLocalSelection();
  if (ok.length) toastMgr.success(`Converted ${ok.length} of ${results.length} file(s).`);
};

window.app_local_convert_error = function(err) {
  const btn = $('convert-start-btn');
  btn.disabled = false;
  btn.textContent = 'Convert';
  toastMgr.error('Conversion failed: ' + err);
};

// ── Tag editor ──────────────────────────────────────────────────────────────
const TAG_LABELS = {
  TITLE: 'Title', ARTIST: 'Artist', ALBUM: 'Album', ALBUMARTIST: 'Album artist',
  DATE: 'Date', GENRE: 'Genre', TRACKNUMBER: 'Track #', DISCNUMBER: 'Disc #',
  COMPOSER: 'Composer', ISRC: 'ISRC', COPYRIGHT: 'Copyright',
};
let tagEditState = null;

async function openTagEditor(index) {
  const item = localScanData[index];
  if (!item) return;
  return openTagEditorFor(item.file_path, index);
}

// The editor for the file at `path`. `index` is its Fix Local Files row (-1
// for none); `onSaved(path, res)` runs after a save, instead of refreshing
// Fix Local Files, for an editor opened from elsewhere (the library).
async function openTagEditorFor(path, index = -1, onSaved = null) {
  const res = await apiSafe(window.pywebview?.api?.read_file_tags?.(path));
  if (!res || res.status !== 'ok') {
    toastMgr.error(res?.error || 'Could not read the tags.');
    return;
  }
  tagEditState = { path, index, onSaved, cover: undefined, removeCover: false, original: res.tags, lyrics: res.lyrics };
  $('tagedit-file').textContent = path.split(/[\\/]/).pop();
  $('tagedit-fields').innerHTML = res.fields.map(f => `
    <div style="${f === 'TITLE' || f === 'COPYRIGHT' ? 'grid-column:1/-1;' : ''}">
      <label class="u-fs-12 u-c-muted" for="tagedit-${f}">${escHtml(TAG_LABELS[f] || f)}</label>
      <input class="u-w-100pct u-mt-3" type="text" id="tagedit-${f}" data-tag="${f}" value="${escHtml(res.tags[f] || '')}">
    </div>`).join('');
  $('tagedit-lyrics').value = res.lyrics || '';
  $('tagedit-lyrics-source').textContent = '';
  fillTagEditorLyricsProviders();
  $('tagedit-translation-wrap').classList.add('hidden');
  $('tagedit-translation').value = '';
  await ensureTranslationLanguages();
  const img = $('tagedit-cover');
  img.src = res.cover || '';
  img.style.visibility = res.cover ? 'visible' : 'hidden';
  $('tagedit-modal').classList.remove('hidden');
  tagEditState.snapshot = tagEditorSnapshot();
}

function closeTagEditor() { $('tagedit-modal').classList.add('hidden'); tagEditState = null; }

// What the editor holds now, to tell whether anything was changed since it opened.
function tagEditorSnapshot() {
  const tags = [...document.querySelectorAll('#tagedit-fields [data-tag]')].map(i => i.value);
  return JSON.stringify([tags, $('tagedit-lyrics').value, $('tagedit-translation').value,
    tagEditState?.cover !== undefined, !!tagEditState?.removeCover]);
}

// Cancel, ✕ and the backdrop: unsaved changes ask before they are dropped.
async function leaveTagEditor() {
  if (tagEditState?.snapshot && tagEditorSnapshot() !== tagEditState.snapshot) {
    const ok = await askConfirm('The changes to this file’s tags and lyrics are not saved yet.',
      { title: 'Discard changes?', ok: 'Discard', cancel: 'Keep Editing', danger: true });
    if (!ok) return;
  }
  closeTagEditor();
}

function pickTagEditorCover(input) {
  const file = input.files && input.files[0];
  if (!file || !tagEditState) return;
  const reader = new FileReader();
  reader.onload = () => {
    tagEditState.cover = reader.result;
    tagEditState.removeCover = false;
    $('tagedit-cover').src = reader.result;
    $('tagedit-cover').style.visibility = 'visible';
  };
  reader.readAsDataURL(file);
  input.value = '';
}

function removeTagEditorCover() {
  if (!tagEditState) return;
  tagEditState.cover = undefined;
  tagEditState.removeCover = true;
  $('tagedit-cover').style.visibility = 'hidden';
}

async function saveTagEditor() {
  if (!tagEditState) return;
  const edits = {};
  document.querySelectorAll('#tagedit-fields [data-tag]').forEach(el => {
    const key = el.dataset.tag;
    if (el.value.trim() !== (tagEditState.original[key] || '')) edits[key] = el.value;
  });
  const lyricsNow = $('tagedit-lyrics').value;
  const lyrics = lyricsNow !== (tagEditState.lyrics || '') ? lyricsNow : null;
  if (!Object.keys(edits).length && lyrics === null && !tagEditState.cover && !tagEditState.removeCover) {
    closeTagEditor();
    return;
  }
  const btn = $('tagedit-save-btn');
  btn.disabled = true;
  btn.textContent = 'Saving…';
  const res = await apiSafe(window.pywebview?.api?.save_file_tags?.(
    tagEditState.path, edits, lyrics, tagEditState.cover || '', tagEditState.removeCover));
  btn.disabled = false;
  btn.textContent = 'Save';
  if (!res || res.status !== 'ok') {
    toastMgr.error(res?.error || 'Could not save the tags.');
    return;
  }
  const { path: savedPath, onSaved, cover: newCover, removeCover } = tagEditState;
  const item = tagEditState.index >= 0 ? localScanData[tagEditState.index] : null;
  if (item) {
    if ('TITLE' in edits) item.old_title = edits.TITLE;
    if ('ARTIST' in edits) item.old_artist = edits.ARTIST;
    if ('ALBUM' in edits) item.old_album = edits.ALBUM;
    if (tagEditState.cover) item.old_cover_base64 = tagEditState.cover;
    if (tagEditState.removeCover) item.old_cover_base64 = '';
  }
  toastMgr.success('Tags saved.');
  closeTagEditor();
  if (onSaved) { onSaved(savedPath, res, { coverChanged: !!newCover || !!removeCover }); return; }
  renderLocalTracks();
  updateLocalSelection();
}

// ── Audio analysis ──────────────────────────────────────────────────────────
async function openAnalyze(index) {
  const item = localScanData[index];
  if (!item) return;
  $('analyze-file').textContent = item.file_path.split(/[\\/]/).pop();
  $('analyze-info').innerHTML = '';
  $('analyze-img').classList.add('hidden');
  $('analyze-status').textContent = 'Drawing the spectrogram…';
  $('analyze-status').classList.remove('hidden');
  $('analyze-modal').classList.remove('hidden');
  const res = await apiSafe(window.pywebview?.api?.analyze_audio_file?.(item.file_path));
  if ($('analyze-modal').classList.contains('hidden')) return;
  if (!res || res.status !== 'ok') {
    $('analyze-status').textContent = res?.error || 'Analysis failed.';
    return;
  }
  const i = res.info || {};
  const mb = i.size_bytes ? (i.size_bytes / 1048576).toFixed(1) + ' MB' : '';
  const dur = i.duration_s ? `${Math.floor(i.duration_s / 60)}:${String(Math.round(i.duration_s % 60)).padStart(2, '0')}` : '';
  const facts = [
    ['Format', i.format], ['Sample rate', i.sample_rate ? (i.sample_rate / 1000) + ' kHz' : ''],
    ['Bit depth', i.bit_depth ? i.bit_depth + '-bit' : ''], ['Channels', i.channels],
    ['Bitrate', i.bitrate ? Math.round(i.bitrate / 1000) + ' kbps' : ''], ['Duration', dur], ['Size', mb],
  ].filter(f => f[1]);
  $('analyze-info').innerHTML = facts.map(([k, v]) =>
    `<span><span class="u-c-muted">${escHtml(k)}</span> ${escHtml(String(v))}</span>`).join('');
  $('analyze-img').src = res.spectrogram;
  $('analyze-img').classList.remove('hidden');
  $('analyze-status').classList.add('hidden');
}

function closeAnalyze() { $('analyze-modal').classList.add('hidden'); }

// ── Library reorganiser ─────────────────────────────────────────────────────
let reorgPlan = null;
let reorgRoot = '';

async function openReorganizeDialog() {
  reorgRoot = ($('local-path-input')?.value || '').trim();
  if (!reorgRoot) { toastMgr.info('Scan a folder first.'); return; }
  const defaults = await apiSafe(window.pywebview?.api?.get_reorganize_defaults?.());
  if (!defaults) { toastMgr.error('Could not load the organizer.'); return; }
  if (!$('reorg-template').value) $('reorg-template').value = defaults.template;
  $('reorg-hint').textContent = 'Placeholders: ' + defaults.placeholders.map(p => '{' + p + '}').join(' ');
  $('reorg-root').textContent = reorgRoot;
  invalidateReorganizePlan();
  $('reorg-modal').classList.remove('hidden');
}

function closeReorganize() { $('reorg-modal').classList.add('hidden'); }

function invalidateReorganizePlan() {
  reorgPlan = null;
  $('reorg-apply-btn').disabled = true;
  $('reorg-summary').textContent = '';
  $('reorg-list').innerHTML = '';
}

async function previewReorganize() {
  const btn = $('reorg-preview-btn');
  btn.disabled = true;
  const res = await apiSafe(window.pywebview?.api?.plan_library_reorganize?.(reorgRoot, $('reorg-template').value));
  btn.disabled = false;
  if (!res || res.status !== 'ok') {
    $('reorg-summary').textContent = res?.error || 'Could not build the plan.';
    return;
  }
  reorgPlan = res.moves;
  const count = s => reorgPlan.filter(m => m.status === s).length;
  $('reorg-summary').textContent =
    `${count('move')} to move · ${count('same')} already in place · ${count('conflict')} skipped (destination exists)`;
  const rel = p => p.startsWith(reorgRoot) ? p.slice(reorgRoot.length).replace(/^[\\/]/, '') : p;
  $('reorg-list').innerHTML = reorgPlan.filter(m => m.status !== 'same').slice(0, 300).map(m =>
    `<div${m.status === 'conflict' ? ' data-tone="error"' : ''}>${escHtml(rel(m.src))} → ${escHtml(rel(m.dest))}</div>`).join('');
  $('reorg-apply-btn').disabled = count('move') === 0;
}

async function applyReorganize() {
  if (!reorgPlan) return;
  const btn = $('reorg-apply-btn');
  btn.disabled = true;
  btn.textContent = 'Moving…';
  const res = await apiSafe(window.pywebview?.api?.apply_library_reorganize?.(reorgRoot, reorgPlan));
  btn.textContent = 'Move files';
  if (!res || res.status !== 'ok') {
    toastMgr.error(res?.error || 'Could not move the files.');
    return;
  }
  const ok = res.results.filter(r => r.success);
  res.results.filter(r => !r.success).slice(0, 3).forEach(r => toastMgr.error(`${r.src.split(/[\\/]/).pop()}: ${r.error}`));
  followMovedFiles(res.paths || {});
  toastMgr.success(`Moved ${ok.length} file(s).`);
  const left = ok.filter(r => r.warning);
  left.slice(0, 3).forEach(r => toastMgr.warning(`${r.src.split(/[\\/]/).pop()}: ${r.warning}`));
  if (left.length > 3) toastMgr.warning(`${left.length - 3} more song(s) left files behind.`);
  if (res.warning) toastMgr.warning(res.warning);
  closeReorganize();
  renderLocalTracks();
  updateLocalSelection();
  if (ok.length) {
    // Playlists and favorites now name the new paths, and so must the
    // library's own list: it scans again if it is open.
    refreshPlayerPlaylists(lib.playlist || undefined);
    refreshPlayerFavorites();
    playerFoldersChanged();
  }
}

// Points everything the page holds by path at the moved files (`paths`: old
// to new, as the backend answers it). The song playing goes on.
function followMovedFiles(paths) {
  const moved = new Map(Object.entries(paths));
  if (!moved.size) return;
  const done = new Set();
  const follow = (item, key = 'path') => {
    if (!item || done.has(item) || !moved.has(item[key])) return false;
    done.add(item);
    item[key] = moved.get(item[key]);
    return true;
  };
  localScanData.forEach(e => follow(e, 'file_path'));
  for (const keys of [localList.picked, localList.applied]) {
    // All taken out first: one file may move to where another just was.
    const held = [...moved].filter(([old]) => keys.has(old)).map(([old, to]) => [old, to, keys.get?.(old)]);
    held.forEach(([old]) => keys.delete(old));
    held.forEach(([, to, value]) => (keys.set ? keys.set(to, value) : keys.add(to)));
  }
  const current = playerQueue[playerIndex];
  const before = current?.path;
  playerQueue.forEach(q => follow(q));
  if (typeof playerPrevious !== 'undefined') playerPrevious?.queue.forEach(q => follow(q));
  // A new array: what is cached of the library goes by it (js/library.js).
  if (lib.items.map(t => follow(t) || done.has(t)).includes(true)) lib.items = [...lib.items];
  [listenState?.item, resumeSaved, resumeSeek, resumeOffered, recentPlays].forEach(x => follow(x));
  const recent = recentRead();
  if (recent.filter(r => follow(r)).length) {
    try { localStorage.setItem(RECENT_KEY, JSON.stringify(recent)); } catch (e) {}
  }
  playerNative?.moved(paths);
  playerRefreshNext();
  connectSchedule();
  if (current && current.path !== before) playerReopenMoved(current);
  if (personalHome) renderPersonalHome({ force: true });
}

// The window's own engine and a cast receiver read the file by an address
// made from its path: open it again where it was. The native engine holds
// the file itself.
async function playerReopenMoved(item) {
  const kind = playerEngine.kind;
  if ((kind !== 'browser' && kind !== 'cast') || !playerEngine.hasSource) return;
  const token = playerToken;
  const res = await apiSafe(window.pywebview?.api?.prepare_playback?.(item.path, !window.__mornyeWeb, kind === 'cast', false));
  if (token !== playerToken || res?.status !== 'ok') return;
  if (kind === 'cast') {
    playerEngine.active.moved(res.path, {
      title: res.title || item.title, artist: res.artist || item.artist || '', album: res.album || item.album || '',
      duration: item.duration_s || res.info?.duration || 0,
    });
    return;
  }
  const at = playerEngine.currentTime;
  const paused = playerEngine.paused;
  const rate = playerEngine.playbackRate; // a new source resets it
  playerEngine.load(res.url || ('/api/media?path=' + encodeURIComponent(res.path)));
  playerEngine.playbackRate = rate;
  playerEngine.currentTime = at;
  if (!paused) {
    try { await playerEngine.play(); } catch (e) { /* the play button works */ }
  }
}

// ── Weekly releases (Following page) ────────────────────────────────────────
let weeklyLoading = false;

async function loadWeeklyReleases(refresh) {
  const status = $('weekly-status');
  const list = $('weekly-list');
  if (!status || !list || weeklyLoading) return;
  if (!window.pywebview?.api?.get_weekly_releases) {
    status.textContent = 'Not available in this build.';
    return;
  }
  weeklyLoading = true;
  $('weekly-refresh-btn').disabled = true;
  status.textContent = 'Checking the artists you follow…';
  list.innerHTML = '';
  try {
    const res = await window.pywebview.api.get_weekly_releases(parseInt($('weekly-days').value) || 7, !!refresh);
    if (!res || res.status !== 'ok') {
      status.textContent = res?.error || 'Could not load the releases.';
      return;
    }
    if (!res.followed) {
      status.textContent = 'Follow an artist below to see their new releases here.';
      return;
    }
    status.textContent = res.releases.length
      ? `${res.releases.length} release(s) from ${res.followed} followed artist(s).`
      : `Nothing new from the ${res.followed} artist(s) you follow in this period.`;
    if (res.unavailable?.length) {
      status.textContent += ` Could not check: ${res.unavailable.join(', ')}.`;
    }
    list.innerHTML = res.releases.map((r, i) => `
      <div class="weekly-row">
        <div class="weekly-day">${escHtml(r.day)}</div>
        <div class="weekly-info">
          <div class="weekly-title">${escHtml(r.title || '—')}</div>
          <div class="weekly-artist">${escHtml(r.artist)} · ${escHtml(r.type)}</div>
        </div>
        <button type="button" class="act-btn secondary u-p-5-12 u-fs-12" data-weekly="${i}">Open</button>
      </div>`).join('');
    list.querySelectorAll('[data-weekly]').forEach(btn => btn.addEventListener('click', () => {
      const rel = res.releases[parseInt(btn.dataset.weekly)];
      if (rel) { switchView('home'); goToUrl(rel.url); }
    }));
  } catch (e) {
    status.textContent = 'Could not load the releases.';
  } finally {
    weeklyLoading = false;
    $('weekly-refresh-btn').disabled = false;
  }
}

// ── Artist concerts ─────────────────────────────────────────────────────────
let g_artistConcerts = [];

// The venue's own wall-clock date and time, not the viewer's.
function concertWhen(c) {
  const hasZone = c.has_time && c.time_zone && /(Z|[+-]\d{2}:?\d{2})$/.test(c.start_at);
  const d = new Date(c.has_time ? c.start_at : c.start_at + 'T00:00:00Z');
  try {
    const opts = { weekday: 'short', day: 'numeric', month: 'short', year: 'numeric' };
    if (c.has_time) { opts.hour = '2-digit'; opts.minute = '2-digit'; }
    opts.timeZone = hasZone ? c.time_zone : (c.has_time ? undefined : 'UTC');
    return new Intl.DateTimeFormat(undefined, opts).format(d);
  } catch (e) {
    return c.start_at;
  }
}

function concertIcs(c, artist) {
  const esc = t => String(t || '').replace(/[\\,;]/g, m => '\\' + m).replace(/\n/g, '\\n');
  const fmt = dt => dt.toISOString().replace(/[-:]/g, '').replace(/\.\d{3}/, '');
  const lines = ['BEGIN:VCALENDAR', 'VERSION:2.0', 'PRODID:-//Mornye//Concerts//EN', 'BEGIN:VEVENT',
    `UID:${esc(c.id)}@mornye`, `DTSTAMP:${fmt(new Date())}`];
  if (c.has_time) {
    const start = new Date(c.start_at);
    lines.push(`DTSTART:${fmt(start)}`, `DTEND:${fmt(new Date(start.getTime() + 3 * 3600e3))}`);
  } else {
    const day = c.start_at.replace(/-/g, '');
    const next = new Date(c.start_at + 'T00:00:00Z'); next.setUTCDate(next.getUTCDate() + 1);
    lines.push(`DTSTART;VALUE=DATE:${day}`, `DTEND;VALUE=DATE:${next.toISOString().slice(0, 10).replace(/-/g, '')}`);
  }
  lines.push(`SUMMARY:${esc(artist || 'Concert')}`, `LOCATION:${esc([c.venue, c.location].filter(Boolean).join(', '))}`);
  if (c.url) lines.push(`URL:${c.url}`);
  lines.push('END:VEVENT', 'END:VCALENDAR');
  return lines.join('\r\n');
}

async function downloadConcertIcs(index) {
  const c = g_artistConcerts[index];
  if (!c) return;
  try {
    await saveTextFile('concert.ics', concertIcs(c, $('album-title')?.textContent?.trim()), 'text/calendar');
  } catch (e) {
    toastMgr.error(e?.message || 'Could not save the concert.');
  }
}

function openConcerts(artistName) {
  $('concerts-title').textContent = `Concerts${artistName ? ' — ' + artistName : ''}`;
  $('concerts-list').innerHTML = g_artistConcerts.map((c, i) => `
    <div class="weekly-row">
      <div class="weekly-info">
        <div class="weekly-title">${escHtml(concertWhen(c))}</div>
        <div class="weekly-artist">${escHtml([c.venue, c.location].filter(Boolean).join(' · '))}</div>
      </div>
      <button type="button" class="act-btn secondary u-p-5-12 u-fs-12" data-onclick="downloadConcertIcs(${i})" title="Download a calendar event">Add to calendar</button>
      ${c.url ? `<button type="button" class="act-btn secondary u-p-5-12 u-fs-12" data-onclick="openExternalUrl(${escHtml(JSON.stringify(c.url))})">Details</button>` : ''}
    </div>`).join('');
  $('concerts-modal').classList.remove('hidden');
}

function closeConcerts() { $('concerts-modal').classList.add('hidden'); }

function openExternalUrl(url) {
  const safe = httpUrlOrNull(url);
  if (!safe) return;
  if (window.pywebview?.api?.open_url) window.pywebview.api.open_url(safe);
  else window.open(safe, '_blank', 'noopener');
}

// ── Lyrics translation ──────────────────────────────────────────────────────
let aiConfig = null;

async function ensureTranslationLanguages() {
  const sel = $('tagedit-lang');
  if (!sel || sel.options.length) return;
  aiConfig = await apiSafe(window.pywebview?.api?.get_lyrics_ai_config?.());
  if (!Array.isArray(aiConfig?.languages)) return;
  sel.innerHTML = aiConfig.languages.map(l => `<option value="${escHtml(l.code)}">${escHtml(l.name)}</option>`).join('');
  const prefer = (navigator.language || 'en').slice(0, 2);
  if ([...sel.options].some(o => o.value === prefer)) sel.value = prefer;
  // The language synced with the phone (Settings → Mornye Link → Sync settings).
  if (typeof loadLinkSync === 'function') await loadLinkSync();
  // Picked here, it goes to the phone too while settings sync is on.
  sel.addEventListener('change', () => {
    if (linkSync?.syncSettings) linkCall('link_set_synced_setting', 'lyricsTranslationLanguage', sel.value);
  });
}

// The lyrics in the editor, looked up again from the lyrics services. Only
// the text box changes; Save writes it to the file like a hand edit.
// "Settings order" first (every service ticked in Settings, ranked), then
// each lyrics service on its own: the built-in ones and any extension.
async function fillTagEditorLyricsProviders() {
  const sel = $('tagedit-lyrics-provider');
  if (!sel) return;
  const keep = sel.value;
  let exts = [];
  try { exts = (await window.pywebview?.api?.get_lyrics_extensions?.())?.extensions || []; } catch (e) { exts = []; }
  const opts = [{ id: '', label: 'Settings order' }, ...ALL_LYRICS, ...exts];
  sel.innerHTML = opts.map(o => `<option value="${escHtml(o.id)}">${escHtml(o.label)}</option>`).join('');
  if ([...sel.options].some(o => o.value === keep)) sel.value = keep;
}

async function fetchTagEditorLyrics() {
  if (!tagEditState) return;
  const path = tagEditState.path;
  const tags = {};
  document.querySelectorAll('#tagedit-fields [data-tag]').forEach(el => {
    if (['TITLE', 'ARTIST', 'ALBUMARTIST', 'ALBUM', 'ISRC'].includes(el.dataset.tag)) tags[el.dataset.tag] = el.value.trim();
  });
  const btn = $('tagedit-fetch-lyrics-btn');
  btn.disabled = true;
  btn.textContent = 'Searching…';
  const provider = $('tagedit-lyrics-provider')?.value || '';
  const res = await apiSafe(window.pywebview?.api?.fetch_file_lyrics?.(path, tags, provider));
  btn.disabled = false;
  btn.textContent = 'Fetch again';
  if (!tagEditState || tagEditState.path !== path) return;
  if (!res || res.status !== 'ok') { toastMgr.error(res?.error || 'Could not fetch the lyrics.'); return; }
  $('tagedit-lyrics').value = res.lyrics;
  $('tagedit-lyrics-source').textContent = res.provider ? `· from ${res.provider}, not saved yet` : '· not saved yet';
  toastMgr.info(`Lyrics found${res.provider ? ' on ' + res.provider : ''}. Press Save to write them to the file.`);
}

async function translateTagEditorLyrics() {
  const lyrics = $('tagedit-lyrics').value;
  if (!lyrics.trim()) { toastMgr.info('There are no lyrics to translate.'); return; }
  aiConfig = await apiSafe(window.pywebview?.api?.get_lyrics_ai_config?.());
  if (!aiConfig?.configured) { toastMgr.info('Set up an AI provider first.'); openAiConfig(); return; }
  const btn = $('tagedit-translate-btn');
  btn.disabled = true;
  btn.textContent = 'Translating…';
  const res = await apiSafe(window.pywebview.api.translate_lyrics(lyrics, $('tagedit-lang').value));
  btn.disabled = false;
  btn.textContent = 'Translate';
  if (!res || res.status !== 'ok') { toastMgr.error(res?.error || 'Translation failed.'); return; }
  $('tagedit-translation').value = res.lyrics;
  $('tagedit-translation-wrap').classList.remove('hidden');
}

async function saveTagEditorTranslation() {
  if (!tagEditState) return;
  const res = await apiSafe(window.pywebview.api.save_translated_lyrics(
    tagEditState.path, $('tagedit-lang').value, $('tagedit-translation').value, $('tagedit-lyrics').value));
  if (res?.status === 'ok') toastMgr.success('Saved ' + res.path.split(/[\\/]/).pop());
  else toastMgr.error(res?.error || 'Could not save the translation.');
}

async function openAiConfig() {
  aiConfig = await apiSafe(window.pywebview?.api?.get_lyrics_ai_config?.());
  if (!aiConfig) return;
  $('aiconf-provider').innerHTML = aiConfig.providers.map(p =>
    `<option value="${escHtml(p.id)}">${escHtml(p.label)}</option>`).join('');
  $('aiconf-provider').value = aiConfig.provider;
  $('aiconf-model').value = aiConfig.model;
  $('aiconf-url').value = aiConfig.base_url;
  $('aiconf-key').value = '';
  updateAiConfigFields();
  $('aiconf-modal').classList.remove('hidden');
}

function closeAiConfig() { $('aiconf-modal').classList.add('hidden'); }

function updateAiConfigFields() {
  const p = aiConfig?.providers.find(x => x.id === $('aiconf-provider').value);
  if (!p) return;
  $('aiconf-model').placeholder = p.model || 'model name';
  $('aiconf-url-wrap').classList.toggle('hidden', p.id !== 'custom');
  $('aiconf-key-note').textContent = aiConfig.has_key
    ? 'A key is stored. Leave this empty to keep it.'
    : (p.key ? 'Required.' : 'Optional for a local server.');
}

async function saveAiConfig() {
  const key = $('aiconf-key').value;
  const res = await apiSafe(window.pywebview.api.save_lyrics_ai_config(
    $('aiconf-provider').value, $('aiconf-model').value, $('aiconf-url').value,
    key ? key : null));
  if (res?.status === 'ok') {
    toastMgr.success(res.configured ? 'AI provider saved.' : 'Saved — still missing a key or model.');
    closeAiConfig();
  } else {
    toastMgr.error(res?.error || 'Could not save the settings.');
  }
}

// ── Edit History (core/edit_history.py) ─────────────────────────────────────
// Every tag, lyrics and cover change the tag editor and Fix Local Files made,
// newest first, each with Undo while it is its file's latest change.
async function openEditHistory() {
  $('edit-history-modal').classList.remove('hidden');
  await renderEditHistory();
}

function closeEditHistory() { $('edit-history-modal').classList.add('hidden'); }

function editChangeText(value) {
  return value === '' ? '—' : value;
}

async function renderEditHistory() {
  const list = $('edit-history-list');
  const res = await apiSafe(window.pywebview?.api?.get_library_edits?.('', 300));
  if (!res || res.status !== 'ok') {
    list.innerHTML = `<p class="u-c-muted u-fs-12_5">${escHtml(res?.error || 'Could not read the history.')}</p>`;
    return;
  }
  const edits = res.edits || [];
  $('edit-history-count').textContent = edits.length ? plural(edits.length, 'change') : '';
  if (!edits.length) {
    list.innerHTML = '<p class="u-c-muted u-fs-12_5">No changes yet. Tags you edit or fix from now on are listed here.</p>';
    return;
  }
  list.innerHTML = edits.map(edit => {
    const name = String(edit.path).split(/[\\/]/).pop();
    const when = new Date(edit.at * 1000).toLocaleString();
    const changes = (edit.changes || []).map(c =>
      `<dt>${escHtml(c.field)}</dt><dd><del>${escHtml(editChangeText(c.before))}</del> → ${escHtml(editChangeText(c.after))}</dd>`).join('');
    const action = edit.undone
      ? '<span class="edit-row-note">Undone</span>'
      : edit.can_undo
        ? `<button type="button" class="act-btn secondary edit-row-action" data-undo-edit="${edit.id}">Undo</button>`
        : `<span class="edit-row-note edit-row-action">${escHtml(edit.blocked)}</span>`;
    return `<div class="edit-row${edit.undone ? ' undone' : ''}" role="listitem">
      <div class="edit-row-file" title="${escHtml(edit.path)}">${escHtml(name)}</div>
      ${action}
      <div class="edit-row-meta">${escHtml(edit.source)} · ${escHtml(when)}</div>
      <dl class="edit-row-changes">${changes}</dl>
    </div>`;
  }).join('');
}

async function undoLibraryEdit(id, button) {
  if (button) button.disabled = true;
  const res = await apiSafe(window.pywebview?.api?.undo_library_edit?.(Number(id)));
  if (!res || res.status !== 'ok') {
    toastMgr.error(res?.error || 'Could not undo this change.');
    if (button) button.disabled = false;
    return;
  }
  toastMgr.success(`Undone: ${res.summary} of ${String(res.path).split(/[\\/]/).pop()}.`);
  await renderEditHistory();
}

(function initEditHistory() {
  const list = $('edit-history-list');
  if (!list) return;
  list.addEventListener('click', e => {
    const undo = e.target.closest('[data-undo-edit]');
    if (undo) undoLibraryEdit(undo.dataset.undoEdit, undo);
  });
})();
