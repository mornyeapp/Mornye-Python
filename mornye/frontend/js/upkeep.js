// js/upkeep.js — Upkeep's Overview: how much of the library is in good shape
// and what each gap can be fixed with (api_mixins/upkeep.py).
// Part of the app script: see the note at the top of app.js.

const UPKEEP_PAGE = 50;
// `fix`: the button that goes to the tool that repairs it; jobs without one
// only list their songs (the app has no upgrade flow for low quality).
const UPKEEP_JOBS = {
  missing_artist_album: {
    title: 'Missing artist or album', good: 'artists and albums', fix: 'Fix Local Files',
    text: 'Fix Local Files looks each song up and rewrites its tags.',
  },
  low_quality: {
    title: 'Not lossless', good: 'lossless audio', fix: '',
    text: 'Saved in a lossy format. This is a list to look through; nothing replaces them automatically.',
  },
  missing_cover: {
    title: 'No cover', good: 'covers', fix: 'Fix Local Files', needsCheck: true,
    text: 'No picture inside the file. Fix Local Files can add one from the catalogue.',
  },
  missing_lyrics: {
    title: 'No lyrics', good: 'lyrics', fix: '', needsCheck: true,
    text: 'No lyrics in the file or beside it. Find them all at once, or edit a song’s tags.',
  },
  duplicates: {
    title: 'Duplicate copies', good: 'no duplicates', fix: 'Review duplicates',
    text: 'Extra copies of the same recording.',
  },
};

let upkeepData = null;
let upkeepRun = null;        // {done, total} while a check runs
let upkeepOpen = null;       // the one open song list: {job, files, total, loading}
let upkeepRequest = 0;
let upkeepFolderError = '';  // why the music folder could not be read

function upkeepNumber(n) { return Number(n || 0).toLocaleString('en-US'); }
// "Last clean-up, <date>: N files set aside", and what is still out of reach.
function lastCleanupText({ date, files, missing }) {
  return `Last clean-up, ${date}: ${upkeepNumber(files)} ${files === 1 ? 'file' : 'files'} set aside.`
    + (missing?.length ? ` Still missing: ${missing.join(', ')}` : '');
}

function upkeepUndoHtml(last) {
  return `<li class="up-job" data-job="cleanup"><div class="up-row">
    <strong class="up-count" aria-hidden="true"></strong>
    <div class="up-text"><h2>Duplicates set aside</h2><p>${escHtml(lastCleanupText(last))}</p></div>
    <div class="up-actions"><button type="button" class="act-btn secondary" data-up="undo">Undo last clean-up</button></div>
  </div></li>`;
}

function upkeepSongs(n) { return `${upkeepNumber(n)} ${n === 1 ? 'song' : 'songs'}`; }

// What a screen reader hears of a result that only changes the page.
function announce(text) {
  let el = $('app-announcer');
  if (!el) {
    el = document.createElement('p');
    el.id = 'app-announcer';
    el.className = 'up-sr';
    el.setAttribute('role', 'status');
    document.body.append(el);
  }
  el.textContent = text;
}

// Songs not checked, and of those the ones a check could not read.
function upkeepLeft({ total = 0, checked = 0, unreachable = 0 }) {
  const left = Math.max(0, total - checked);
  const unread = Math.min(unreachable, left);
  return { unchecked: left - unread, unread };
}

// The page's title and the line under it. "In good shape" is only said of
// songs that were checked.
function upkeepHeadline(data) {
  const { total = 0, checked = 0, good = 0 } = data;
  if (!total) return { title: 'No songs in your library yet.', note: '', check: '' };
  const { unchecked, unread } = upkeepLeft(data);
  const couldNot = unread ? `${upkeepNumber(unread)} ${unread === 1 ? 'file' : 'files'} could not be read` : '';
  const check = unchecked ? 'Check my library' : unread ? 'Try again' : 'Check again';
  if (!checked) {
    return unchecked
      ? { title: 'Your library has not been checked yet', note: [`${upkeepSongs(unchecked)} to check`, couldNot].filter(Boolean).join(' · '), check }
      : { title: 'Your library could not be checked', note: couldNot, check };
  }
  const shape = `${good === 1 ? 'is' : 'are'} in good shape`;
  if (checked >= total) {
    return { title: `${upkeepNumber(good)} of ${upkeepSongs(total)} ${shape}`, note: '', check };
  }
  return {
    title: `${upkeepNumber(good)} of ${upkeepNumber(checked)} checked ${checked === 1 ? 'song' : 'songs'} ${shape}`,
    note: [unchecked ? `${upkeepNumber(unchecked)} not checked yet` : '', couldNot].filter(Boolean).join(' · '),
    check,
  };
}

// The jobs with something to do, what is fine, and what nobody has looked at.
// A cover or lyrics count of 0 means nothing until every song was opened.
function upkeepJobList({ total = 0, checked = 0, jobs = [] }) {
  const out = { rows: [], good: [], soFar: [], unknown: [] };
  for (const { id, count } of jobs) {
    const job = UPKEEP_JOBS[id];
    if (!job) continue;
    if (count === null) out.rows.push({ id, count: null });
    else if (count > 0) out.rows.push({ id, count });
    else if (!job.needsCheck || checked >= total) out.good.push(job.good);
    else if (checked) out.soFar.push(job.good);
    else out.unknown.push(job.good);
  }
  return out;
}

async function loadUpkeep() {
  const api = window.pywebview?.api;
  if (typeof api?.get_upkeep_summary !== 'function') return;
  const request = ++upkeepRequest;
  const res = await apiSafe(api.get_upkeep_summary());
  if (request !== upkeepRequest) return;
  if (!res || res.status !== 'ok') {
    $('upkeep-title').textContent = 'Your library could not be read';
    $('upkeep-note').textContent = res?.error || '';
    return;
  }
  upkeepData = res;
  if (res.running && !upkeepRun) upkeepRun = { done: 0, total: 0 };
  if (!res.running) upkeepRun = null;
  // The songs are the Library's: nothing is listed until it has read its
  // folders once, which opening the Library would do.
  if (!res.total && typeof initPlayerView === 'function') await initPlayerView();
  drawUpkeep();
  if (upkeepOpen) refreshUpkeepFiles();
}

function drawUpkeep() {
  drawUpkeepHead();
  drawUpkeepJobs();
}

// Everything above the jobs, which starting a check leaves as they are.
function drawUpkeepHead() {
  const data = upkeepData;
  if (!data) return;
  const failed = data.total ? '' : upkeepFolderError;
  const scanning = !data.total && !failed && lib.loading;
  const head = upkeepHeadline(data);
  $('upkeep-title').textContent = scanning ? 'Reading your music folder…'
    : failed ? 'Your music folder could not be read' : head.title;
  $('upkeep-note').textContent = failed || head.note;
  const check = $('upkeep-check');
  check.textContent = head.check;
  check.classList.toggle('hidden', !head.check || !!upkeepRun);
  check.classList.toggle('primary', head.check === 'Check my library');
  check.classList.toggle('secondary', head.check !== 'Check my library');
  $('upkeep-folder').classList.toggle('hidden', !!data.total || scanning);
  drawUpkeepRun();

  const { unchecked, unread } = upkeepLeft(data);
  const parts = { good: data.good, work: data.checked - data.good, unchecked, unreachable: unread };
  $('upkeep-shape').classList.toggle('hidden', !data.total);
  for (const [key, n] of Object.entries(parts)) {
    $(`upkeep-bar-${key}`).style.flexGrow = String(n);
    $(`upkeep-bar-${key}`).classList.toggle('hidden', !n);
    $(`upkeep-count-${key}`).textContent = upkeepNumber(n);
  }
  $('upkeep-unreachable').classList.toggle('hidden', !unread);
}

function drawUpkeepJobs() {
  const data = upkeepData;
  if (!data) return;
  const box = $('upkeep-jobs');
  // The rows are rebuilt: the button in use is found again afterwards.
  const at = box.contains(document.activeElement) ? document.activeElement : null;
  const was = at && {
    job: at.closest('.up-job')?.dataset.job, what: at.dataset.up, path: at.closest('li')?.dataset.path,
  };
  const jobs = data.total ? upkeepJobList(data) : { rows: [], good: [], soFar: [], unknown: [] };
  // The undo sits under the duplicates job, or last when that job has no row.
  const undo = data.last_cleanup ? upkeepUndoHtml(data.last_cleanup) : '';
  const beside = jobs.rows.some(row => row.id === 'duplicates');
  box.innerHTML = jobs.rows.map(row => upkeepJobHtml(row) + (row.id === 'duplicates' ? undo : '')).join('')
    + (beside ? '' : undo);
  const lines = [
    jobs.good.length ? `All good: ${jobs.good.join(', ')}.` : '',
    jobs.soFar.length ? `Nothing found in the checked songs: ${jobs.soFar.join(', ')}.` : '',
    jobs.unknown.length ? `Not checked yet: ${jobs.unknown.join(', ')}.` : '',
  ].filter(Boolean);
  $('upkeep-fine').textContent = lines.join(' ');
  if (upkeepOpen && !jobs.rows.some(row => row.id === upkeepOpen.job)) upkeepOpen = null;
  if (upkeepOpen) renderUpkeepFiles();
  if (!was) return;
  const row = box.querySelector(`[data-job="${was.job}"]`);
  const buttons = [...(row?.querySelectorAll(`[data-up="${was.what}"]`) || [])];
  (buttons.find(b => b.closest('li')?.dataset.path === was.path) || buttons[0] || $('upkeep-title')).focus();
}

function upkeepJobHtml({ id, count }) {
  const job = UPKEEP_JOBS[id];
  const unknown = count === null;
  const fix = unknown ? 'Look for duplicates' : job.fix;
  return `<li class="up-job" data-job="${id}">
    <div class="up-row">
      <strong class="up-count">${unknown ? '<span aria-hidden="true">–</span>' : upkeepNumber(count)}</strong>
      <div class="up-text">
        <h2>${job.title}</h2>
        <p>${unknown ? 'Not checked' : job.text}</p>
      </div>
      <div class="up-actions">
        ${fix ? `<button type="button" class="act-btn secondary" data-up="fix">${fix}</button>` : ''}
        ${id === 'missing_lyrics' && count ? '<button type="button" class="act-btn secondary" data-up="lyrics">Find lyrics</button>' : ''}
        ${count ? `<button type="button" class="act-btn secondary" data-up="list" aria-expanded="false" aria-controls="up-files-${id}" aria-label="Show songs: ${job.title}">Show songs</button>` : ''}
      </div>
    </div>
    <div class="up-files hidden" id="up-files-${id}"></div>
  </li>`;
}

function drawUpkeepRun() {
  const run = upkeepRun;
  $('upkeep-run').classList.toggle('hidden', !run);
  if (!run) return;
  const bar = $('upkeep-progress');
  if (run.total) { bar.max = run.total; bar.value = run.done; }
  else bar.removeAttribute('value');
  $('upkeep-progress-text').textContent = run.total
    ? `Checking ${upkeepNumber(run.done)} of ${upkeepNumber(run.total)}` : 'Checking…';
}

async function startUpkeepCheck() {
  upkeepRun = { done: 0, total: 0 };
  drawUpkeepHead();
  $('upkeep-cancel').focus();
  const res = await apiSafe(window.pywebview?.api?.start_upkeep_check?.());
  if (res?.status === 'ok') return;
  upkeepRun = null;
  drawUpkeepHead();
  $('upkeep-check').focus();
  toastMgr.error(res?.error || 'The check could not be started.');
}

function cancelUpkeepCheck() {
  apiSafe(window.pywebview?.api?.cancel_upkeep_check?.());
}

window.app_upkeep_progress = async function (p) {
  if (p?.running) {
    const started = !upkeepRun;
    upkeepRun = { done: p.done, total: p.total };
    if (started) drawUpkeepHead(); else drawUpkeepRun();
    return;
  }
  upkeepRun = null;
  if (typeof libLyricsReset === 'function') libLyricsReset();  // more songs may match now
  // Files it could not read are not a stopped check: the page counts them.
  if (p?.error && !p.unreachable) toastMgr.error(`The check stopped: ${p.error}`);
  const at = document.activeElement;
  const follow = !at || at === document.body || at === $('upkeep-cancel');
  await loadUpkeep();
  const head = `${$('upkeep-title').textContent}. ${$('upkeep-note').textContent}`;
  announce(p?.cancelled ? `Check cancelled. ${head}` : head);
  if (follow && $('view-upkeep').classList.contains('active')) $('upkeep-title').focus();
};

// The library's folders on this computer or a share.
async function upkeepFolders() {
  const folders = libFolders().filter(f => f !== 'phone://catalog');
  if (folders.length) return folders;
  const path = (await apiSafe(window.pywebview?.api?.get_library_default_folder?.()))?.path;
  return path ? [path] : [];
}

// The tool that repairs a job, pointed at the music folder.
async function openUpkeepFix(job) {
  if (job === 'duplicates') return findUpkeepDuplicates();
  const folder = (await upkeepFolders())[0] || '';
  switchView('local', () => {
    const input = $('local-path-input');
    if (!input.value.trim()) input.value = folder;
    input.focus();
  });
}

// The library duplicate scan over every folder (not the path field), which
// lists the copies under Fix Local Files and updates the Overview's count.
async function findUpkeepDuplicates() {
  const folders = await upkeepFolders();
  if (!folders.length) {
    toastMgr.error('Add a music folder first.');
    openMusicFolderSettings();
    return;
  }
  switchView('local', async () => {
    $('local-dup-tools').open = true;
    libDedupGroups = [];
    renderLibraryDedup(null);
    setTaBtnState($('btn-libdedup-scan'), 'loading');
    const progress = $('libdedup-progress');
    progress.textContent = 'Looking for duplicates in your library…';
    progress.classList.remove('hidden');
    progress.scrollIntoView({ block: 'center' });
    $('btn-libdedup-scan').focus();
    const res = await apiSafe(window.pywebview?.api?.scan_library_duplicates?.(folders));
    if (res?.status === 'started') return;
    setTaBtnState($('btn-libdedup-scan'), 'default');
    progress.classList.add('hidden');
    toastMgr.error(res?.error || 'The duplicate scan could not be started.');
  });
}

// One list open at a time. `upkeepOpen` is the token: an answer for a list
// that is no longer that object is dropped.
function openUpkeepFiles(job) {
  closeUpkeepFiles();
  upkeepOpen = { job, files: [], total: 0, loading: false };
  return fetchUpkeepFiles(upkeepOpen, 0, UPKEEP_PAGE);
}

// The open list read again, after the library or a check changed it.
function refreshUpkeepFiles() {
  upkeepOpen = { ...upkeepOpen, loading: false };
  return fetchUpkeepFiles(upkeepOpen, 0, Math.max(UPKEEP_PAGE, upkeepOpen.files.length));
}

async function fetchUpkeepFiles(open, offset, limit) {
  if (open.loading) return;
  open.loading = true;
  const res = await apiSafe(window.pywebview?.api?.get_upkeep_files?.(open.job, offset, limit));
  if (upkeepOpen !== open) return;
  open.loading = false;
  if (!res || res.status !== 'ok') {
    toastMgr.error(res?.error || 'Could not list those songs.');
    if (!open.files.length) closeUpkeepFiles();
    return;
  }
  open.total = res.total;
  open.files = [...open.files.slice(0, offset), ...res.files];
  const more = offset > 0;
  renderUpkeepFiles();
  if (more) $(`up-files-${open.job}`).querySelectorAll('[data-up="play"]')[offset]?.focus();
}

// Each row carries its own file: Play and Edit never look it up elsewhere.
function renderUpkeepFiles() {
  const open = upkeepOpen;
  const box = $(`up-files-${open.job}`);
  if (!open.files.length && !open.total) return;
  box.innerHTML = '<ul>' + open.files.map((f) => {
    const name = f.title || f.path.split(/[\\/]/).pop();
    const about = [f.artist, f.album].filter(Boolean).join(' · ') || f.path;
    return `<li data-path="${escHtml(f.path)}" data-title="${escHtml(name)}" data-artist="${escHtml(f.artist || '')}" data-album="${escHtml(f.album || '')}"><div class="up-song"><span class="up-song-title">${escHtml(name)}</span><span class="up-song-sub">${escHtml(about)}</span></div>
      <button type="button" class="act-btn secondary" data-player data-up="play" aria-label="Play ${escHtml(name)}">Play</button>
      <button type="button" class="act-btn secondary" data-up="edit" aria-label="Edit tags of ${escHtml(name)}">Edit tags</button></li>`;
  }).join('') + '</ul>' + (open.files.length < open.total
    ? `<button type="button" class="act-btn secondary up-more" data-up="more">Show more (${upkeepNumber(open.total - open.files.length)} left)</button>` : '');
  box.classList.remove('hidden');
  box.parentElement?.querySelector('[data-up="list"]')?.setAttribute('aria-expanded', 'true');
}

function closeUpkeepFiles() {
  upkeepOpen = null;
  document.querySelectorAll('#upkeep-jobs .up-files').forEach(b => { b.classList.add('hidden'); b.textContent = ''; });
  document.querySelectorAll('#upkeep-jobs [data-up="list"]').forEach(b => b.setAttribute('aria-expanded', 'false'));
}

function onUpkeepClick(event) {
  const btn = event.target.closest('[data-up]');
  const job = btn?.closest('.up-job')?.dataset.job;
  if (!job) return;
  const what = btn.dataset.up;
  if (what === 'undo') {
    btn.disabled = true;
    libDedupManifest = upkeepData.last_cleanup.manifest;
    undoLibraryDedup().then(loadUpkeep);
  } else if (what === 'fix') openUpkeepFix(job);
  else if (what === 'lyrics') findUpkeepLyrics(btn);
  else if (what === 'more') {
    if (upkeepOpen?.job === job) fetchUpkeepFiles(upkeepOpen, upkeepOpen.files.length, UPKEEP_PAGE);
  } else if (what === 'list') {
    if (upkeepOpen?.job === job) closeUpkeepFiles();
    else openUpkeepFiles(job);
  } else {
    const row = btn.closest('li');
    if (!row) return;
    if (what === 'play') {
      const rows = [...row.parentElement.children];
      const items = rows.map(({ dataset: d }) => ({ path: d.path, title: d.title, artist: d.artist, album: d.album }));
      startPlayback(items, rows.indexOf(row), undefined, false, { label: UPKEEP_JOBS[job].title, kind: 'view', id: 'upkeep' });
    } else {
      openTagEditorFor(row.dataset.path, -1, (path, res, opts) => { libTagsSaved(path, res, opts); loadUpkeep(); });
    }
  }
}

// Every song of the "No lyrics" list, not only the page shown.
async function findUpkeepLyrics(btn) {
  btn.disabled = true;
  const paths = [];
  let total = 1;
  for (let offset = 0; offset < total; offset += 500) {
    const res = await apiSafe(window.pywebview?.api?.get_upkeep_files?.('missing_lyrics', offset, 500));
    if (res?.status !== 'ok') { btn.disabled = false; toastMgr.error(res?.error || 'Could not list those songs.'); return; }
    total = res.total;
    paths.push(...res.files.map(f => f.path));
  }
  btn.disabled = false;
  await findLyricsFor(paths);
}

// ── Lyrics for several songs (api_mixins/bulk_lyrics.py) ────────────────────
let bulkLyricsToast = '';
// bulk_lyrics.MAX_WRITTEN: what one run writes, so that each change can be undone.
const BULK_LYRICS_MAX = 500;

// The songs whose file Mornye can write: not a phone's, a share's or a CUE
// sheet's track.
function bulkLyricsPaths(paths) {
  return [...new Set(paths)].filter(p => libTagsEditable(p) && !/^[a-z][a-z0-9+.-]+:\/\//i.test(p));
}

async function findLyricsFor(wanted) {
  const api = window.pywebview?.api;
  const paths = bulkLyricsPaths(wanted);
  if (!paths.length) { toastMgr.info('None of these songs can have lyrics written into its file.'); return; }
  const stops = paths.length > BULK_LYRICS_MAX
    ? ` It stops after lyrics were added to ${upkeepNumber(BULK_LYRICS_MAX)} songs.` : '';
  const ok = await askConfirm(`Look up lyrics for ${upkeepSongs(paths.length)} and write them into the files? Songs that already have lyrics are left alone. Each change can be undone.${stops}`,
    { title: 'Find lyrics', ok: 'Find lyrics' });
  if (!ok) return;
  const res = await apiSafe(api?.start_find_lyrics?.(paths));
  if (res?.status !== 'ok') toastMgr.error(res?.error || 'The lyrics search could not be started.');
  else if (!res.started) toastMgr.info('Lyrics are already being looked up.');
}

function bulkLyricsSummary({ found = 0, not_found: none = 0, unavailable = 0, skipped = 0, failed = 0, left = 0, cancelled }) {
  const summary = [`${cancelled ? 'Lyrics search stopped' : 'Lyrics search done'}: ${upkeepNumber(found)} added`,
    none ? `${upkeepNumber(none)} not found` : '',
    unavailable ? `${upkeepNumber(unavailable)} could not be looked up` : '', skipped ? `${upkeepNumber(skipped)} skipped` : '',
    failed ? `${upkeepNumber(failed)} failed` : '',
    left ? `${upkeepNumber(left)} not reached` : ''].filter(Boolean).join(', ') + '.';
  return left ? `${summary} Running it again goes on.` : summary;
}

window.app_bulk_lyrics_progress = function (p) {
  if (p?.running) {
    const text = `Finding lyrics: ${upkeepNumber(p.done)} of ${upkeepNumber(p.total)}`;
    const shown = document.getElementById(bulkLyricsToast)?.querySelector('.toast-message');
    if (shown) shown.textContent = text;
    else bulkLyricsToast = toastMgr.loading(text, {
      action: { label: 'Cancel', onClick: () => apiSafe(window.pywebview?.api?.cancel_find_lyrics?.()) },
    });
    return;
  }
  toastMgr.dismiss(bulkLyricsToast);
  bulkLyricsToast = '';
  toastMgr.info(bulkLyricsSummary(p || {}));
  if ($('view-upkeep').classList.contains('active')) loadUpkeep();
};

// The Library reads its folders in the background; its songs are ours.
function watchUpkeepLibrary() {
  const redraw = () => { if ($('view-upkeep').classList.contains('active')) loadUpkeep(); };
  const scan = window.scanPlayerLibrary;
  if (scan) {
    window.scanPlayerLibrary = async (...args) => {
      upkeepFolderError = '';
      await scan(...args);
      // Refused outright: no scan event will follow.
      if (!lib.loading && !lib.items.length) upkeepFolderError = $('player-status').textContent;
      redraw();
    };
  }
  const why = {
    app_library_scan_finished: () => (lib.skippedFolders?.length ? 'A music folder could not be read.' : ''),
    app_library_scan_synced: () => '',
    app_library_scan_cancelled: () => 'The scan was stopped.',
    app_library_scan_error: p => p?.error || 'The scan failed.',
    app_library_dedup_results: () => '',
  };
  // A scan that left folders out must not read as "no duplicates" for them.
  const listed = window.app_library_dedup_results;
  if (listed) {
    window.app_library_dedup_results = (report) => {
      const skipped = report?.skipped_folders?.join(', ');
      if (!skipped || report.groups) return listed(report);
      setTaBtnState($('btn-libdedup-scan'), 'default');
      $('libdedup-progress').classList.add('hidden');
      libDedupGroups = [];
      renderLibraryDedup(null);
      const said = `No duplicates found in the folders compared. Not compared (not available): ${skipped}`;
      $('libdedup-groups').innerHTML = `<div class="s-label u-fs-11_5">${escHtml(said)}</div>`;
      showToast(said, 'info');
    };
  }
  for (const [event, reason] of Object.entries(why)) {
    const inner = window[event];
    if (!inner) continue;
    window[event] = (...args) => {
      inner(...args);
      if (!lib.items.length) upkeepFolderError = reason(...args);
      redraw();
    };
  }
}

if (typeof document !== 'undefined') {
  announce('');
  document.getElementById('upkeep-jobs').addEventListener('click', onUpkeepClick);
  watchUpkeepLibrary();
}
