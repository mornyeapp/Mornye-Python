// The clicks and waits of the import review, the pasted link and Upkeep.
import test from 'node:test';
import assert from 'node:assert/strict';
import { source } from './load.mjs';
import { deferred, page, tick } from './fake_page.mjs';

const settle = async () => { for (let i = 0; i < 20; i++) await tick(); };
const announced = (p) => p.document.body.children.map((c) => c.textContent).join(' ');

// ── Upkeep ────────────────────────────────────────────────────────────
const songs = (job, offset, n) => Array.from({ length: n }, (_, i) => ({
  path: `/m/${job}/${offset + i}.mp3`, title: `${job} ${offset + i}`, artist: 'a', album: 'b',
}));
const summary = (more = {}) => ({
  status: 'ok', total: 200, checked: 200, good: 10, running: false, unreachable: 0,
  jobs: [{ id: 'missing_artist_album', count: 120 }, { id: 'low_quality', count: 120 }, { id: 'duplicates', count: null }],
  ...more,
});

function upkeep(api, globals = {}) {
  const calls = { play: [], edit: [], jobs: 0 };
  const p = page(['js/upkeep.js'], {
    pywebview: { api }, lib: { loading: false, items: [1], skippedFolders: [] },
    libFolders: () => ['/music', '/nas', 'phone://catalog'], libTagsSaved() {},
    startPlayback: (items, i) => calls.play.push([items[i].path, items.length]),
    openTagEditorFor: (path) => calls.edit.push(path),
    initPlayerView: async () => {}, openMusicFolderSettings() {},
    switchView: (name, then) => then?.(),
    setTaBtnState() {}, renderLibraryDedup() {}, libDedupGroups: [],
    scanPlayerLibrary: async () => {}, startDedupScan() {}, startLocalScan() {},
    ...globals,
  });
  // A click on a button of a job's row, or of one song in its open list.
  p.click = (job, what, path) => {
    const row = { dataset: { job } };
    const li = path ? { dataset: { path, title: 't', artist: 'a', album: 'b' } } : null;
    if (li) li.parentElement = { children: [li] };
    const btn = {
      dataset: { up: what }, getAttribute: () => 'false',
      closest: (s) => (s === '.up-job' ? row : s === 'li' ? li : s === '[data-up]' ? btn : null),
    };
    p.ctx.onUpkeepClick({ target: btn });
  };
  p.calls = calls;
  p.$('view-upkeep').classList.add('active');
  return p;
}

test('two "Show songs" answers out of order leave one list, and a row plays its own file', async () => {
  const slow = deferred();
  const p = upkeep({
    get_upkeep_files: async (job, offset, limit) => {
      if (job === 'missing_artist_album') await slow.promise;
      return { status: 'ok', total: 120, files: songs(job, offset, Math.min(limit, 2)) };
    },
  });
  p.click('missing_artist_album', 'list');
  p.click('low_quality', 'list');
  await settle();
  slow.resolve();
  await settle();
  assert.equal(p.$('up-files-missing_artist_album').innerHTML, '');
  assert.match(p.$('up-files-low_quality').innerHTML, /data-path="\/m\/low_quality\/0\.mp3"/);
  p.click('low_quality', 'edit', '/m/low_quality/1.mp3');
  p.click('low_quality', 'play', '/m/low_quality/1.mp3');
  assert.deepEqual(p.calls.edit, ['/m/low_quality/1.mp3']);
  assert.deepEqual(p.calls.play, [['/m/low_quality/1.mp3', 1]]);
});

test('duplicates are looked for in every library folder, not in the path field', async () => {
  const scans = [];
  const p = upkeep({
    scan_library_duplicates: async (paths) => { scans.push([...paths]); return { status: 'started' }; },
    scan_for_duplicates: async () => { scans.push('fingerprint'); return { status: 'started' }; },
  });
  p.$('local-path-input').value = '/tmp/other';
  p.click('duplicates', 'fix');
  await settle();
  assert.deepEqual(scans, [['/music', '/nas']]);
  assert.equal(p.$('local-dup-tools').open, true, 'the results are in a section that starts closed');
});

test('a music folder that cannot be read ends "Reading…" and says why', async () => {
  const lib = { loading: false, items: [], skippedFolders: [], started: false };
  const scan = deferred();
  let p;
  p = upkeep({ get_upkeep_summary: async () => summary({ total: 0, checked: 0, good: 0, jobs: [] }) }, {
    lib,
    scanPlayerLibrary: async () => {
      lib.loading = true;
      await scan.promise;
      lib.loading = false;
      p.$('player-status').textContent = '/nope is not a folder';
    },
    initPlayerView: async () => { if (!lib.started) { lib.started = true; p.ctx.scanPlayerLibrary(); } },
  });
  await p.ctx.loadUpkeep();
  assert.equal(p.$('upkeep-title').textContent, 'Reading your music folder…');
  scan.resolve();
  await settle();
  assert.equal(p.$('upkeep-title').textContent, 'Your music folder could not be read');
  assert.equal(p.$('upkeep-note').textContent, '/nope is not a folder');
  assert.equal(p.$('upkeep-folder').classList.contains('hidden'), false);
});

test('unreadable files are a figure of their own, not a stopped check', async () => {
  const p = upkeep({ get_upkeep_summary: async () => summary({ checked: 197, good: 100, unreachable: 3 }) });
  p.ctx.app_upkeep_progress({ running: false, error: '3 file(s) could not be read.', unreachable: 3 });
  await settle();
  assert.deepEqual(p.ctx.toasts, []);
  assert.equal(p.$('upkeep-note').textContent, '3 files could not be read');
  assert.equal(p.$('upkeep-count-unreachable').textContent, '3');
  assert.equal(p.$('upkeep-count-unchecked').textContent, '0');
  assert.equal(p.$('upkeep-check').textContent, 'Try again');
});

test('a second "Show more" waits for the first, and rows are not doubled', async () => {
  const gate = deferred();
  const asked = [];
  const p = upkeep({
    get_upkeep_files: async (job, offset) => {
      asked.push(offset);
      if (offset) await gate.promise;
      return { status: 'ok', total: 6, files: songs(job, offset, 2) };
    },
  });
  p.click('low_quality', 'list');
  await settle();
  p.click('low_quality', 'more');
  p.click('low_quality', 'more');
  gate.resolve();
  await settle();
  assert.deepEqual(asked, [0, 2]);
  assert.equal(p.$('up-files-low_quality').innerHTML.match(/<li /g).length, 4);
});

test('starting a check keeps the open list; its end moves focus and is announced', async () => {
  const p = upkeep({
    get_upkeep_summary: async () => summary(),
    get_upkeep_files: async (job, offset) => ({ status: 'ok', total: 120, files: songs(job, offset, 2) }),
    start_upkeep_check: async () => ({ status: 'ok' }),
  });
  await p.ctx.loadUpkeep();
  p.click('low_quality', 'list');
  await settle();
  const jobs = p.$('upkeep-jobs').innerHTML;
  p.$('upkeep-jobs').innerHTML = `${jobs}<!--untouched-->`;
  await p.ctx.startUpkeepCheck();
  assert.match(p.$('upkeep-jobs').innerHTML, /untouched/);
  assert.equal(p.document.activeElement.id, 'upkeep-cancel');
  p.ctx.app_upkeep_progress({ running: false, done: 200, total: 200 });
  await settle();
  assert.match(p.$('up-files-low_quality').innerHTML, /data-path/);
  assert.equal(p.document.activeElement.id, 'upkeep-title');
  assert.match(announced(p), /10 of 200 songs are in good shape/);
});

// ── Import review ─────────────────────────────────────────────────────
const uncertain = [{
  row: 1, line: 3, input: 'Song', reason: 'ambiguous', url: 'u1',
  candidates: [{ url: 'u1', title: 'Song' }, { url: 'u2', title: 'Song' }],
}];
const loaded = (more = {}) => ({ file: 'a.csv', list_id: 1, rows: 10, tracks: 10, uncertain, ...more });
const tracks = (listId, n) => Array.from({ length: n }, (_, i) => ({ list_id: listId, title: `${i}` }));

function review(globals = {}) {
  const seen = { shown: [], downloads: 0, metadata: 0 };
  const api = {
    apply_csv_choices: async (listId, choices, token) => { seen.token = token; return { status: 'ok' }; },
  };
  let p;
  p = page(['js/upkeep.js', 'js/import-review.js'], {
    pywebview: { api }, currentTracks: [], lib: {},
    showTracklist: (t) => { seen.shown.push(t[0].list_id); p.ctx.currentTracks = t; },
    showSkeletonTracks() {}, closeAlbumCard() {},
    app_set_metadata: () => { seen.metadata += 1; },
    downloadAll: () => { seen.downloads += 1; },
    openCsvPicker() {},
    ...globals,
  });
  p.click = (action) => {
    const btn = { dataset: { ir: action } };
    p.$('import-review').listeners.click({ target: { closest: () => btn } });
  };
  // What the server pushes when a rebuilt list is ready.
  p.rebuild = (n = 9, more = {}) => {
    const { token } = seen;
    p.ctx.app_csv_rebuild?.({ token, list_id: 2 });
    p.ctx.app_set_metadata({ title: 'a.csv', source: 'CSV', quality: `CSV — ${n} tracks` });
    p.ctx.showTracklist(tracks(2, n));
    const payload = loaded({ list_id: 2, tracks: n, token, ...more });
    if (!p.ctx.dropCancelledImport(payload)) p.ctx.onImportResult(payload);
  };
  p.open = () => { p.ctx.showTracklist(tracks(1, 10)); p.ctx.onImportResult(loaded()); };
  p.seen = seen;
  p.api = api;
  return p;
}

for (const [way, leave] of [
  ['closing the card', (p) => p.ctx.closeAlbumCard()],
  ['a search or another link', (p) => p.ctx.showSkeletonTracks()],
]) {
  test(`"only the sure ones" is called off by ${way}`, async () => {
    const p = review();
    p.open();
    p.click('sure');
    leave(p);
    await settle();
    p.rebuild();
    assert.equal(p.seen.downloads, 0);
    assert.deepEqual(p.seen.shown, [1]);
    assert.equal(p.seen.metadata, 0);
  });
}

test('left alone, "only the sure ones" downloads the new list and focus follows', async () => {
  const p = review();
  p.open();
  p.$('import-review').contains = () => true;
  p.click('sure');
  assert.equal(p.document.activeElement.id, 'ir-title');
  await settle();
  p.rebuild(9, { failed: 2 });
  assert.equal(p.seen.downloads, 1);
  assert.match(p.ctx.toasts[0][0], /9 track\(s\) in the list · 2 link\(s\) returned no details/);
  assert.equal(p.document.activeElement.id, 'lo-missing', 'focus moves to the list\'s download button');
});

test('"use these choices" reports the links that failed', async () => {
  const p = review();
  p.open();
  p.click('apply');
  await settle();
  p.rebuild(7, { failed: 3 });
  assert.equal(p.ctx.toasts.length, 1);
  assert.match(p.ctx.toasts[0][0], /3 link\(s\) returned no details/);
  assert.equal(p.ctx.toasts[0][1], 'info');
});

test('a refused choice puts focus back on its button', async () => {
  const p = review();
  const button = p.element('apply-button');
  p.$('import-review').querySelector = (s) => (s === '[data-ir="apply"]' ? button : null);
  p.open();
  assert.match(announced(p), /9 of 10 songs matched\. 1 needs your choice/);
  p.api.apply_csv_choices = async () => ({ status: 'error', error: 'Nope' });
  p.click('apply');
  await settle();
  assert.equal(p.document.activeElement.id, 'apply-button');
});

test('a second import that fails leaves the open review', async () => {
  const p = review();
  p.ctx.switchView = (name, done) => done();
  p.ctx.readFileAsText = async () => '';
  const app = source('js/services.js');
  const from = app.indexOf('async function onCsvFileChosen(');
  p.run(app.slice(from, app.indexOf('\n}\n', from) + 2));
  p.open();
  for (const fetch_csv of [async () => ({ status: 'error', error: 'The file is empty.' }), async () => ({ status: 'started' })]) {
    p.api.fetch_csv = fetch_csv;
    await p.ctx.onCsvFileChosen({ files: [{ name: 'b.csv', size: 1 }] });
    assert.notEqual(p.run('importReview'), null);
  }
  p.ctx.showTracklist(tracks(5, 4));
  assert.equal(p.run('importReview'), null, 'the new list replaces it');
});

// ── Pasted link ───────────────────────────────────────────────────────
test('songs the downloader skipped count as yours, said once, focus kept', async () => {
  const queue = [{ list: 1, index: 1, status: 'skipped' }, { list: 1, index: 2, status: 'skipped' }];
  const p = page(['js/upkeep.js', 'js/link-owned.js'], {
    pywebview: { api: { match_list_library: async () => ({ status: 'ok', scanned: true, total: 3, owned: [0], missing: [1, 2] }) } },
    queue, currentTracks: tracks(1, 3), currentUrl: 'u', lib: {},
  });
  const all = p.element('all');
  p.$('album-actions').querySelector = () => all;
  p.document.activeElement = all;
  await p.ctx.checkLinkOwned(1);
  assert.match(announced(p), /You already have all 3/);
  assert.equal(p.document.activeElement, all, 'the redraw keeps focus on the button');
});

test('the "In library" badge is not part of what the track filter reads', () => {
  const p = page(['js/link-owned.js'], { currentTracks: [{}, {}], currentUrl: 'u' });
  const rows = [0, 1].map((i) => {
    const row = p.element(`track-row-${i}`);
    row.querySelector = () => ({ insertAdjacentHTML: () => assert.fail('text was added to the row') });
    return row;
  });
  p.$('track-rows').querySelectorAll = () => rows;
  p.ctx.markOwnedRows({ owned: new Set([1]) });
  assert.deepEqual(rows.map((r) => r.classList.contains('lo-owned')), [false, true]);
  assert.match(source('css/views/upkeep.css'), /\.lo-owned \.tr-artist::before \{ content: 'In library'/);
});

// ── After a rebuild was called off ────────────────────────────────────
const errorHandler = (p) => {
  const text = source('js/services.js');
  const from = text.indexOf('window.app_csv_error = ');
  p.run(text.slice(from, text.indexOf('\n};\n', from) + 3));
};

test('a called-off rebuild that fails says nothing', async () => {
  const said = [];
  const p = review({ app_log: (msg, type) => said.push(type) });
  errorHandler(p);
  p.ctx.showToast = (m) => said.push(m);
  p.open();
  p.click('sure');
  p.ctx.closeAlbumCard();
  await settle();
  p.ctx.app_log('CSV rebuild: No track could be fetched.', 'error');
  p.ctx.app_csv_error({ error: 'No track could be fetched.', token: p.seen.token });
  assert.deepEqual(said, ['error-quiet']);
});

test('a new import that fails after a called-off rebuild still says so', async () => {
  const said = [];
  const p = review({ app_log: (msg, type) => said.push(type) });
  errorHandler(p);
  p.ctx.showToast = (m) => said.push(m);
  p.open();
  p.click('sure');
  p.ctx.closeAlbumCard();
  await settle();
  p.ctx.app_log('CSV: no rows', 'error');
  p.ctx.app_csv_error({ error: 'no rows' });
  p.ctx.app_csv_error({ error: 'old', token: p.seen.token });
  assert.deepEqual(said, ['error', 'no rows']);
});

test('the same file imported again, finishing first, is not the "sure ones" list', async () => {
  const p = review();
  p.open();
  p.click('sure');
  await settle();
  p.ctx.onImportStarted('a.csv');
  p.ctx.showTracklist(tracks(3, 10));
  p.ctx.onImportResult(loaded({ list_id: 3 }));
  p.rebuild();
  assert.equal(p.seen.downloads, 0);
  assert.deepEqual(p.seen.shown, [1, 3], 'the replaced rebuild is not shown over it');
});

// ── Add to queue ──────────────────────────────────────────────────────
test('"Add to queue" names the list and each song\'s own position, in list order', async () => {
  const sent = [];
  const p = page([], {
    pywebview: { api: { add_to_staged_queue: async (...args) => { sent.push(args); return { ok: false }; } } },
    currentTracks: [{ list_id: 7, _originalIndex: 2 }, { list_id: 7, _originalIndex: 0 }, { list_id: 7, _originalIndex: 1 }],
    currentUrl: '', detectUrlType: () => null, setStatus() {}, logMessage() {},
  });
  const text = source('js/queue.js');
  const from = text.indexOf('async function addToStagedQueue(');
  p.run(text.slice(from, text.indexOf('\n}\n', from) + 2));
  p.document.querySelectorAll = () => [{ value: '0' }, { value: '2' }];
  await p.ctx.addToStagedQueue();
  p.document.querySelectorAll = () => [];
  await p.ctx.addToStagedQueue();
  assert.deepEqual(sent.map(([indices, , list]) => [[...indices], list]), [[[1, 2], 7], [[0, 1, 2], 7]]);
});

// ── Undo of the last clean-up ─────────────────────────────────────────
function undoTools(api) {
  const p = page(['js/upkeep.js'], { pywebview: { api }, setTaBtnState() {}, lib: {}, libFolders: () => [] });
  const text = source('js/extensions.js');
  const cut = (name) => {
    const from = text.search(new RegExp(`(async )?function ${name}\\(`));
    assert.notEqual(from, -1, `${name} is missing`);
    return text.slice(from, text.indexOf('\n}\n', from) + 2);
  };
  p.run("let libDedupManifest = '';" + cut('renderLibraryUndo') + cut('undoLibraryDedup'));
  return p;
}
const cleanup = (more = {}) => ({ manifest: '/a/m.json', date: '2026-12-27 19:00', files: 2, missing: [], ...more });

test('Undo stays, naming the folder, until everything is back', async () => {
  const answers = [
    { status: 'ok', resolved: 1, actions: [], last_cleanup: cleanup({ files: 1, missing: ['/nas'] }) },
    { status: 'error', error: 'Nope' },
    { status: 'ok', resolved: 1, actions: [], last_cleanup: null },
  ];
  const p = undoTools({ restore_library_duplicates: async () => answers.shift() });
  const hidden = () => p.$('libdedup-undo').classList.contains('hidden');
  p.ctx.renderLibraryUndo(cleanup());
  assert.equal(hidden(), false);
  assert.equal(p.$('libdedup-manifest').textContent, 'Last clean-up, 2026-12-27 19:00: 2 files set aside.');
  assert.equal(p.$('btn-libdedup-undo').textContent, 'Undo last clean-up');
  await p.ctx.undoLibraryDedup();
  assert.equal(hidden(), false);
  assert.match(p.$('libdedup-manifest').textContent, /1 file set aside\. Still missing: \/nas/);
  await p.ctx.undoLibraryDedup();
  assert.equal(hidden(), false, 'a refused undo keeps the button');
  await p.ctx.undoLibraryDedup();
  assert.equal(hidden(), true);
});

test('the Overview offers the last clean-up, and its button undoes it', async () => {
  const undone = [];
  let last = cleanup();
  const p = upkeep({ get_upkeep_summary: async () => summary({ last_cleanup: last }) }, {
    renderLibraryUndo() {},
    undoLibraryDedup: async () => { undone.push(p.run('libDedupManifest')); last = null; },
  });
  p.run("var libDedupManifest = ''");
  await p.ctx.loadUpkeep();
  assert.match(p.$('upkeep-jobs').innerHTML, /data-up="undo"[^>]*>Undo last clean-up/);
  assert.match(p.$('upkeep-jobs').innerHTML, /2 files set aside/);
  p.click('cleanup', 'undo');
  await settle();
  assert.deepEqual(undone, ['/a/m.json']);
  assert.doesNotMatch(p.$('upkeep-jobs').innerHTML, /data-up="undo"/);
});
