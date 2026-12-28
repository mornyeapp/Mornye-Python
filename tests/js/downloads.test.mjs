// The Downloads page's pure parts (js/queue.js): what the title says, which
// section a live row is in, a failure listed once, and the search field.
import test from 'node:test';
import assert from 'node:assert/strict';
import vm from 'node:vm';
import { appSource, pick, source } from './load.mjs';

const app = pick(['dlHeader', 'dlSplit', 'dlMatches', 'dlLiveId', 'dlMatcher', 'dlKey', 'dlFailures'],
  { dlKeys: new WeakMap(), dlTakenKeys: new Set() });
const plain = (value) => JSON.parse(JSON.stringify(value));

test('the title states the situation and the line under it only real values', () => {
  assert.deepEqual(plain(app.dlHeader({})), { title: 'Downloads', sub: '' });
  assert.deepEqual(plain(app.dlHeader({ ready: 3, downloaded: '12.00 MB' })), { title: '3 ready to start', sub: '' });
  assert.equal(app.dlHeader({ songs: 1, ready: 3 }).title, '1 song downloading');
  assert.equal(app.dlHeader({ songs: 2, speed: '0.0 MB/s', eta: '', downloaded: '0.00 MB' }).sub, '');
  assert.equal(
    app.dlHeader({ songs: 2, speed: '6.4 MB/s', eta: '~2m05s', downloaded: '148.20 MB', elapsed: 192.7 }).sub,
    '6.4 MB/s · ~2m05s left · 148.20 MB downloaded · 3m 12s elapsed',
  );
});

test('live rows split into their sections', () => {
  const rows = ['waiting', 'active', 'done', 'skipped', 'skipped', 'error'].map((status) => ({ status }));
  const split = app.dlSplit(rows);
  assert.deepEqual(plain(split.now.map(([, i]) => i)), [0, 1]);
  assert.deepEqual(plain(split.failed.map(([, i]) => i)), [5]);
  assert.equal(split.skipped, 2);
  assert.equal(split.done, 1);
});

test('a failure is listed once, and a live one the backend does not know stays', () => {
  const backend = [
    { key: 'id:a|https://x/playlist/1', title: 'A', artists: 'One', error: 'Region locked', attempts: 2 },
    { key: 'name:b|two', title: 'B', artists: 'Two', error: '', attempts: 1 },
  ];
  const live = [
    { id: 'l1', spotify_id: 'a', title: 'A', artist: 'One' },
    { id: 'l2', spotify_id: 'other', title: ' b', artist: 'TWO' },
    { id: 'l3', spotify_id: 'c', title: 'C', artist: 'Three' },
    { id: 'l4', spotify_id: 'd', title: 'D', artist: 'Four', job: 'j1' },
  ];
  const staged = [{ id: 's1', title: 'Album', subtitle: 'Five', error: 'No source' }];
  const out = app.dlFailures(backend, live, staged);
  assert.deepEqual(plain(out.map((f) => f.id)),
    ['track:id:a|https://x/playlist/1', 'track:name:b|two', 'live:l3', 'live:l4', 'staged:s1']);
  assert.deepEqual(plain(out.map((f) => f.canRetry)), [true, true, true, false, true]);
  assert.equal(out[1].error, 'No error message');
  assert.equal(out[4].error, 'No source');
});

test('the search field matches any part, whatever the case', () => {
  assert.equal(app.dlMatches('', 'x'), true);
  assert.equal(app.dlMatches(' VELEZ ', 'Glass River', 'Nadia Velez'), true);
  assert.equal(app.dlMatches('velez', 'Glass River', undefined), false);
});

test('two ids that differ are two songs; title and artist stand in for a missing one', () => {
  const find = app.dlMatcher([
    { key: 'id:s1|u', title: 'Skit', artists: 'X' },
    { key: 'isrc:QQ1', title: 'Coda', artists: 'X' },
  ]);
  assert.equal(find({ spotify_id: 's2', title: 'Skit', artist: 'X' }), null);
  assert.equal(find({ spotify_id: 's1', title: 'Other', artist: 'Y' }).key, 'id:s1|u');
  // A link or a made-up row id is no id of the track.
  for (const id of ['https://tidal.com/track/1', 'spotify:track:s1', 'queue-3-ab', 'job-9-0', '']) {
    assert.equal(find({ spotify_id: id, title: 'skit', artist: 'x' }).key, 'id:s1|u', id);
  }
  // The backend had no id to store: the live one cannot contradict it.
  assert.equal(find({ spotify_id: 's9', title: 'Coda', artist: 'X' }).key, 'isrc:QQ1');
});

// ── What the buttons do ─────────────────────────────────────────────────────
// The page's own functions in a context with a stand-in page and backend.
function page({ queue = [], failed = [], staged = [], config = {}, confirm = true, jobs = [], controls, answers = {} } = {}) {
  const calls = [];
  const toasts = [];
  const timers = [];
  const elements = new Map();
  const element = () => {
    const classes = new Set();
    return {
      textContent: '',
      classList: {
        add: (c) => classes.add(c),
        remove: (c) => classes.delete(c),
        contains: (c) => classes.has(c),
        toggle: (c, on) => { if (on) classes.add(c); else classes.delete(c); },
      },
      setAttribute() {},
      focus() {},
      querySelectorAll: () => [],
      contains: () => false,
    };
  };
  const $ = (id) => elements.get(id) || elements.set(id, element()).get(id);
  $('view-queue').classList.add('active');
  const api = new Proxy({}, {
    get: (_, name) => async (...args) => {
      calls.push([name, ...JSON.parse(JSON.stringify(args))]);
      if (name in answers) return answers[name]();
      if (name === 'retry_failed_tracks') return { queued: 1 };
      if (name === 'get_download_queue') return { jobs, controls };
      return { ok: true };
    },
  });
  const noop = () => {};
  const context = vm.createContext({
    $, window: { pywebview: { api } }, console: { log: noop, warn: noop },
    queue, failedTracks: failed, stagedState: { items: staged }, stagedKind: '', queueSearch: '',
    DL_DECIDE_STEP: 3, QUEUE_RENDER_STEP: 200, queueRenderLimit: 200, historyRead: 0, historyTotals: {},
    dlTab: 'all', dlFailLimit: 200, dlSelected: new Set(), dlPending: null, dlSending: Promise.resolve(true),
    dlHidden: new Set(), dlHiddenRev: 0, DL_UNDO_MS: 8000, dlKeys: new WeakMap(), dlTakenKeys: new Set(),
    toastMgr: {
      info: (message, options) => { toasts.push({ message, undo: options?.action?.onClick }); return 't'; },
      dismiss: () => {},
    },
    renderStaged: () => {}, renderHistory: () => {},
    document: { querySelectorAll: () => [], activeElement: null }, dlRetrying: new Map(),
    dlJobRows: '', stagedState: { items: staged }, dlFailCache: null, dlSaid: null, dlSkippedOpen: false, dlStarting: false, dlAgain: false, dlStopping: false, providerPickerResolve: null, dismissDownloadToast: () => {}, downloadToastMuted: false, resetQueueDuration: () => {}, scheduleDownloadsReload: () => {}, historyTab: 'downloads', historyAny: false, historyLoaded: true,
    historyError: '', linkError: '', historyItems: [], linkHistory: [], queueStats: {}, queueStartTime: null,
    queueDurationInterval: 1,
    // The Undo toast's end is run by the test, not waited for.
    setTimeout: (fn, ms) => (ms === 8000 ? timers.push(fn) : setTimeout(fn, ms)), clearTimeout: (id) => { if (typeof id !== 'number') clearTimeout(id); }, setInterval: () => 1, clearInterval: () => {}, queueDockDismissed: false, isDownloading: false,
    KIND_META: {},
    buildConfig: () => ({}),
    chooseProviderForBatch: async () => { calls.push(['pick']); return config; },
    askConfirm: async () => { calls.push(['confirm']); return confirm; },
    apiSafe: async (p) => p,
    isYouTubeLink: () => false,
    renderQueue: noop, renderDecide: noop, loadStaged: noop, loadFailedTracks: noop, setStatus: noop,
    showToast: (message) => { toasts.push({ message }); }, logMessage: noop, updateQueueDuration: noop,
    updateQueueItem: (i, status) => { context.queue[i].status = status; },
    escHtml: (s) => String(s),
  });
  Object.assign(context, {
    dlControls: false, dlJobs: new Map(), dlHeldJobs: new Set(), dlSentBatches: new Set(), dlAway: new Set(), dlSeenJobs: new Set(), dlPutBacks: 0,
    dlCalls: 0, dlReading: false, dlWaiters: [], DL_READ_MS: 15000, dlLost: false, DL_MISSING_MS: 2000, dlRecheck: null, dlPausedBatches: new Set(),
    DL_STEADY_MS: 3000, dlSteady: { n: 0, at: 0 },
  });
  const source = appSource();
  for (const name of [
    'dlRunning', 'dlWaiting', 'dlReadsPaused', 'dlPauseState', 'dlUnsent', 'dlHoldUnsent', 'dlReleaseUnsent', 'dlDrop',
    'dlDropSent', 'dlTakeBack', 'dlPutBack', 'dlPlaces', 'dlAllPaused',
    'dlReadQueue', 'dlApplyQueue', 'dlSettleReads', 'dlAskQueue', 'dlJobPaused', 'dlRetryingAlone', 'dlSteadyCount', 'moveSelected', 'toggleDlPause', 'dlOrderRows',
    'dlHeader', 'dlSplit', 'dlMatches', 'dlLiveId', 'dlMatcher', 'dlExactKey', 'dlKey', 'dlFailures',
    'dlAllFailures', 'dlShownFailures', 'dlRetryingKeys', 'dlStagedRunning', 'dlBusy', 'dlAnnounce', 'announceDownloads',
    'dlSearchCount', 'visibleStaged', 'downloadsPageOpenFn', 'updateDownloadsHeader', 'syncDownloadsPage',
    'renderSkipped', 'dlSetHTML', 'dropLiveFailures', 'dlForgetFailure', 'retryFailures', 'skipFailures',
    'skipShownFailures', 'dlClearable', 'clearFinished', 'removeQueued', 'retryFailedTracks',
    'restoreDownloadQueue', 'dlSettleLost', 'dlAfterStop', 'startDownloadQueue', 'loadHistory', 'addToQueue',
    'dlItems', 'dlRowKeys', 'dlInTab', 'dlRemovable', 'dlShownNow', 'dlShownStaged', 'dlHistory', 'dlDoneTotals',
    'dlCounts', 'renderDlTabs', 'dlRedraw', 'dlRemove', 'dlBringBack', 'dlTakePending', 'dlUndo',
    'dlCommitRemovals', 'dlSendRemoval', 'dlSelectable', 'dlCheckRows', 'syncDlSelection', 'toggleDlSelect',
    'toggleDlSelectAll', 'clearDlSelection', 'retrySelected', 'startSelected', 'removeSelected', 'setDlTab',
    'startStaged', 'startStagedOne', 'removeStaged', 'removeDownloadHistory', 'retryStaged',
  ]) {
    if (name === 'downloadsPageOpenFn') {
      vm.runInContext("function downloadsPageOpen() { return $('view-queue').classList.contains('active'); }", context);
      continue;
    }
    const at = new RegExp(`^(?:async )?function ${name}\\(`, 'm').exec(source);
    assert.ok(at, name);
    vm.runInContext(source.slice(at.index, source.indexOf('\n}\n', at.index) + 2), context);
  }
  return {
    calls,
    toasts,
    // The toast's eight seconds pass.
    expire: async () => { timers.splice(0).forEach((fn) => fn()); await context.dlSending; },
    text: (id) => $(id).textContent,
    context,
    run: (code) => vm.runInContext(code, context),
    shown: (id) => !$(id).classList.contains('hidden'),
    queue: () => plain(context.queue),
    called: (name) => calls.filter((c) => c[0] === name),
  };
}

const row = (id, status, extra = {}) => ({
  id, spotify_id: id, title: id.toUpperCase(), artist: 'A', status, index: 0, list: null, source: '', ...extra,
});
const gone = (id, extra = {}) => ({
  key: `id:${id}`, source_url: '', title: id.toUpperCase(), artists: 'A', error: 'e', attempts: 1, ...extra,
});

test('Stop all and Finish current are there whenever something downloads', () => {
  for (const [state, busy] of [
    [{}, false],
    [{ queue: [row('a', 'done')] }, false],
    [{ queue: [row('a', 'active')] }, true],
    [{ queue: [row('a', 'waiting', { job: 'j1' })] }, true],
    [{ staged: [{ id: 's', status: 'running', track_count: 2 }] }, true],
  ]) {
    const p = page(state);
    p.run('syncDownloadsPage()');
    assert.equal(p.shown('dl-stop'), busy, JSON.stringify(state));
    assert.equal(p.shown('dl-finish'), busy, JSON.stringify(state));
  }
});

test('a retry stays visible as downloading and shows the rows of its job', async () => {
  const p = page({
    failed: [gone('a')],
    queue: [row('a', 'error')],
    jobs: [{ id: 'j1', tracks: [{ id: 'a', title: 'A', artist: 'A' }] }],
  });
  await p.run("retryFailures(['track:id:a'])");
  assert.deepEqual(p.called('retry_failed_tracks')[0][2], ['id:a|']);
  assert.deepEqual(p.queue().map((q) => [q.id, q.status, q.job]), [['a', 'waiting', 'j1']]);
  assert.deepEqual(plain(p.run('[...dlRetryingKeys()]')), ['id:a']);
  p.run('syncDownloadsPage()');
  assert.equal(p.shown('dl-stop'), true);
  // The same job read again adds nothing, and keeps what a row has reached.
  p.run("queue[0].status = 'done'");
  await p.run('restoreDownloadQueue()');
  assert.deepEqual(p.queue().map((q) => q.status), ['done']);
});

test('a row of a background job is never sent as a track of this page', async () => {
  const p = page({ queue: [row('j', 'waiting', { job: 'j1', index: 1 })] });
  assert.equal(await p.run('startDownloadQueue()'), false);
  assert.deepEqual(p.calls, []);
  p.context.queue.push(row('b', 'waiting', { index: 4 }));
  await p.run('startDownloadQueue()');
  assert.deepEqual(p.called('download_tracks')[0][1], [4]);
  assert.equal(p.context.queue[0].status, 'waiting');
});

const mixed = () => ({
  failed: [gone('a')],
  queue: [row('a', 'error'), row('b', 'error', { index: 3 })],
  staged: [{ id: 's', status: 'failed', title: 'S', track_count: 1 }],
});

test('cancelling the source picker leaves every failure as it was', async () => {
  const p = page({ ...mixed(), config: null });
  await p.run("retryFailures(['track:id:a', 'live:b', 'staged:s'])");
  assert.deepEqual(p.calls, [['pick']]);
  assert.deepEqual(p.queue().map((q) => q.status), ['error', 'error']);
});

test('a retry of several kinds asks once and uses that choice everywhere', async () => {
  const config = { preferred_service: 'x' };
  const p = page({ ...mixed(), config });
  p.context.queue[1].batch = 'before';
  await p.run("retryFailures(['track:id:a', 'live:b', 'staged:s'])");
  assert.equal(p.called('pick').length, 1);
  assert.deepEqual(p.called('retry_failed_tracks')[0][1], config);
  assert.deepEqual(p.called('start_staged_items')[0].slice(1), [['s'], config]);
  const [, indices, sent] = p.called('download_tracks')[0];
  assert.deepEqual(indices, [3]);
  assert.equal(sent.preferred_service, 'x');
  // The batch it failed in no longer closes it.
  assert.notEqual(p.context.queue.find((q) => q.id === 'b').batch, 'before');
});

test('skipping a track with no collection names that entry alone', async () => {
  const listed = [gone('a'), gone('a', { key: 'id:a|u', source_url: 'u' })];
  const p = page({ failed: listed });
  await p.run("skipFailures(['track:id:a'])");
  await p.expire();
  assert.deepEqual(p.called('clear_failed_tracks')[0][1], ['id:a|']);
});

test('Skip all asks before removing more than is on screen', async () => {
  const failed = ['a', 'b', 'c', 'd'].map((id) => gone(id));
  const no = page({ failed, confirm: false });
  await no.run('skipShownFailures()');
  assert.deepEqual(no.calls, [['confirm']]);
  const yes = page({ failed: failed.slice(0, 2) });
  await yes.run('skipShownFailures()');
  await yes.expire();
  assert.equal(yes.called('confirm').length, 0);
  assert.equal(yes.called('clear_failed_tracks')[0][1].length, 2);
});

const everything = () => ({
  queue: ['done', 'skipped', 'error', 'waiting', 'active'].map((s) => row(s, s))
    .concat(row('jobbed', 'waiting', { job: 'j1' })),
  staged: ['done', 'failed', 'pending', 'running'].map((s) => ({ id: s, status: s })),
});

test('Clear finished takes only what Done shows', async () => {
  const p = page(everything());
  await p.run('clearFinished()');
  assert.deepEqual(p.queue().map((q) => q.id), ['error', 'waiting', 'active', 'jobbed']);
  assert.deepEqual(p.called('clear_staged_queue')[0].slice(1), ['done']);
});

test('Remove everything queued takes what has not started, with Undo', async () => {
  const p = page(everything());
  await p.run('removeQueued()');
  assert.deepEqual(p.queue().map((q) => q.id), ['done', 'skipped', 'error', 'active', 'jobbed']);
  await p.expire();
  assert.deepEqual(p.called('remove_staged_items')[0].slice(1), [['pending']]);
  assert.deepEqual(plain(page({ queue: [row('e', 'error')] }).run('dlClearable()')), { finished: 0, queued: 0 });
});

test('Stop all drops the rows of jobs that will never run', async () => {
  const p = page({
    queue: [row('a', 'waiting', { job: 'cancelled' }), row('b', 'active', { job: 'j1' })],
    jobs: [{ id: 'j1', tracks: [] }],
  });
  await p.run('dlAfterStop()');
  assert.deepEqual(p.queue().map((q) => q.id), ['b']);
});

test('a staged item is listed once: by its rows when its job has them', () => {
  const staged = [
    { id: 's1', status: 'running', track_count: 2, job_id: 'j1' },
    { id: 's2', status: 'running', track_count: 3, job_id: 'j2' },
  ];
  const p = page({ staged, queue: [row('a', 'active', { job: 'j1' }), row('b', 'waiting', { job: 'j1' })] });
  assert.deepEqual(plain(p.run('dlStagedRunning(stagedState.items).map(i => i.id)')), ['s2']);
  p.run('updateDownloadsHeader()');
  assert.equal(p.run("$('dl-title').textContent"), '5 songs downloading');
});

test('a failed staged item stands for the failed rows of its job', () => {
  const p = page({
    staged: [{ id: 's1', status: 'failed', title: 'S', job_id: 'j1' }],
    queue: [row('a', 'error', { job: 'j1' }), row('b', 'error')],
  });
  assert.deepEqual(plain(p.run('dlAllFailures().map(f => f.id)')), ['live:b', 'staged:s1']);
});

test('the failure reported again by the batch before a retry is not news', () => {
  const p = page({ failed: [], queue: [row('a', 'error', { failed_at: 100 })] });
  const bridge = source('js/bridge.js');
  const at = bridge.indexOf('window.app_update_download_stats = ');
  Object.assign(p.context, {
    currentDownloadToastId: null, downloadToastMuted: true, formatEta: () => '',
    document: { getElementById: () => null },
  });
  p.run(bridge.slice(at, bridge.indexOf('\n    };\n', at) + 7));
  const push = (status, end) => p.run(`window.app_update_download_stats({ queue: [{ id: 'a', status: '${status}', end_time: ${end} }] })`);
  p.run("dlForgetFailure(queue[0]); queue[0].status = 'waiting'");
  push('failed', 100);
  assert.equal(p.context.queue[0].status, 'waiting');
  // It fails again: the end of its batch says so, not the running numbers.
  push('failed', 200);
  assert.equal(p.context.queue[0].status, 'waiting');
});

test('songs and links load independently: one failing leaves the other', async () => {
  for (const bad of ['get_download_history', 'get_history']) {
    const p = page();
    Object.assign(p.context, {
      historyRead: 0, historyTotals: {}, linkError: '', renderHistory: () => {},
    });
    p.context.window.pywebview.api = {
      get_download_history: async () => ({ items: [{ id: 1 }], totals: { tracks: 1 } }),
      get_history: async () => [{ url: 'u' }],
      [bad]: async () => { throw new Error('broke'); },
    };
    await p.run('loadHistory()');
    const songs = bad === 'get_download_history';
    assert.equal(p.context.historyItems.length, songs ? 0 : 1);
    assert.equal(p.context.linkHistory.length, songs ? 1 : 0);
    assert.match(songs ? p.context.historyError : p.context.linkError, /broke/);
    assert.equal(songs ? p.context.linkError : p.context.historyError, '');
  }
});

test('only the rows of "Download N missing" ask for the playlist folder', async () => {
  const p = page({
    queue: [
      row('a', 'waiting', { list: 7, index: 0, keepFolder: true }),
      row('b', 'waiting', { list: 7, index: 1 }),
      row('c', 'waiting', { list: 7, index: 2, keepFolder: true }),
      row('d', 'waiting', { list: 8, index: 3 }),
    ],
  });
  // Each call sends the next batch.
  for (let i = 0; i < 3; i++) await p.run('startDownloadQueue()');
  assert.deepEqual(
    p.called('download_tracks').map(([, indices, config, list]) => [indices, config.keep_playlist_folder ?? false, list]),
    [[[0, 2], true, 7], [[1], false, 7], [[3], false, 8]],
  );
});

test('a row queued again from the list no longer asks for the folder', () => {
  const p = page({ queue: [row('a', 'done', { keepFolder: true })] });
  Object.assign(p.context, { currentTracks: [{ id: 'a', title: 'A', list_id: 1 }], currentUrl: '' });
  p.run('addToQueue([0], { requeueFinished: true })');
  assert.equal(p.context.queue[0].keepFolder, undefined);
});

// ── What the server says about a batch ──────────────────────────────────────
function handler(p, name) {
  const bridge = source('js/bridge.js');
  const at = bridge.indexOf(`window.${name} = `);
  assert.ok(at >= 0, name);
  const end = /\n {2,4}};\n/.exec(bridge.slice(at));
  p.run(bridge.slice(at, at + end.index + end[0].length));
  return (payload) => p.run(`window.${name}(${JSON.stringify(payload)})`);
}
const states = (p) => p.queue().map((q) => [q.id, q.status]);

test('a batch that ends marks only the tracks the server reports, whatever the order', () => {
  const p = page({ queue: [
    row('a', 'active', { batch: 'one' }), row('b', 'active', { batch: 'one' }), row('c', 'active', { batch: 'one' }),
    row('d', 'active', { batch: 'two' }),
  ] });
  const ended = handler(p, 'app_download_batch_ended');
  // The second batch is dropped first: the first one keeps going.
  ended({ batch: 'two', results: {}, rest: 'dropped' });
  assert.deepEqual(states(p), [['a', 'active'], ['b', 'active'], ['c', 'active']]);
  ended({ batch: 'one', results: { a: 'done', b: 'skipped' }, rest: 'dropped' });
  assert.deepEqual(states(p), [['a', 'done'], ['b', 'skipped']]);
});

test('tracks a batch broke off on are failures, those of a paused job wait', () => {
  const p = page({ queue: [row('a', 'active', { batch: 'one' }), row('b', 'active', { job: 'j1' })] });
  const ended = handler(p, 'app_download_batch_ended');
  ended({ batch: 'one', results: {}, rest: 'failed' });
  ended({ job: 'j1', results: {}, rest: 'paused' });
  assert.deepEqual(p.queue().map((q) => [q.id, q.status, !!q.paused]), [['a', 'error', false], ['b', 'waiting', true]]);
});

test('a row of a job that is gone is never taken for downloaded', async () => {
  const p = page({ queue: [row('a', 'waiting', { job: 'x' }), row('b', 'done', { job: 'x' })], jobs: [] });
  await p.run('restoreDownloadQueue()');
  assert.deepEqual(states(p), [['b', 'done']]);
});

test('a job paused elsewhere shows as paused and is not downloading', async () => {
  const p = page({
    queue: [row('a', 'active', { batch: 'one' })],
    jobs: [{ id: 'j1', status: 'paused', batch: 'one', tracks: [{ id: 'a' }] }],
  });
  await p.run('restoreDownloadQueue()');
  assert.deepEqual(p.queue().map((q) => [q.status, q.paused, q.job]), [['waiting', true, 'j1']]);
  assert.equal(p.run('dlBusy()'), false);
});

test('Stop all drops what was never sent, and the next list does not start', async () => {
  const p = page({ queue: [row('a', 'active', { batch: 'one' }), row('b', 'waiting', { list: 2 })] });
  Object.assign(p.context, { window: p.context.window });
  p.context.window.pywebview.api = new Proxy(p.context.window.pywebview.api, {
    get: (api, name) => (name === 'stop_all_downloads' ? async () => ({ ok: true }) : api[name]),
  });
  p.run(source('js/queue.js').match(/^async function stopAllDownloads\(\)[\s\S]*?^}$/m)[0]);
  const ended = handler(p, 'app_download_batch_ended');
  await p.run('stopAllDownloads()');
  ended({ batch: 'one', results: {}, rest: 'dropped' });
  assert.deepEqual(states(p), []);
  assert.equal(p.called('download_tracks').length, 0);
});

test('cancelling the source picker on a new download leaves no row behind', async () => {
  const p = page({ config: null, queue: [row('a', 'waiting'), row('z', 'done')] });
  assert.equal(await p.run('startDownloadQueue()'), false);
  assert.deepEqual(states(p), [['z', 'done']]);
});

test('two clicks while the settings load send each song once', async () => {
  const p = page({ queue: [row('a', 'waiting')] });
  let arrive;
  const settings = new Promise((resolve) => { arrive = resolve; });
  p.context.chooseProviderForBatch = () => settings.then(() => ({}));
  const first = p.run('startDownloadQueue()');
  p.context.queue.push(row('b', 'waiting', { index: 1 }));
  const second = p.run('startDownloadQueue()');
  arrive();
  await Promise.all([first, second]);
  assert.deepEqual(p.called('download_tracks').map((c) => c[1]), [[0, 1]]);
});

test('a retry that ended is no longer "Retrying", whatever came of it', () => {
  const p = page({ queue: [] });
  p.run("dlRetrying.set('id:a|u', 1); dlRetrying.set('id:b|u', 1)");
  const ended = handler(p, 'app_download_batch_ended');
  ended({ job: 'j', results: { a: 'failed' }, rest: 'failed' });
  assert.deepEqual(plain(p.run('[...dlRetrying.keys()]')), ['id:b|u']);
  ended({ job: 'k', results: {}, rest: 'dropped', retry_keys: ['id:b|u'] });
  assert.equal(p.run('dlRetrying.size'), 0);
});

test('leaving an album page keeps the downloads that are running', () => {
  const file = source('js/albums.js');
  const from = file.indexOf('function closeAlbumCard() {');
  const body = file.slice(from, file.indexOf('\nfunction ', from));
  const context = vm.createContext({
    queue: [{ id: 'a', status: 'active' }], isDownloading: true, currentTracks: [{}],
    $: () => null, document: { querySelector: () => null, getElementById: () => null },
  });
  // Everything the page closes besides its own list is not under test.
  const quiet = new Proxy(context, {
    has: () => true,
    get: (target, key) => (key in target ? target[key] : key === Symbol.unscopables ? undefined : () => {}),
  });
  context.$ = () => ({ classList: { add() {} }, style: {}, focus() {} });
  context.document.querySelector = () => ({ dataset: {} });
  vm.runInNewContext(`with (page) { ${body}\ncloseAlbumCard(); }`, { page: quiet });
  assert.equal(context.queue.length, 1);
  assert.equal(context.isDownloading, true);
  assert.equal(context.currentTracks.length, 0);
});

// ── The running numbers ─────────────────────────────────────────────────────
function statsPush(p) {
  const bridge = source('js/bridge.js');
  const at = bridge.indexOf('window.app_update_download_stats = ');
  Object.assign(p.context, {
    currentDownloadToastId: null, downloadToastMuted: true, formatEta: () => '',
    document: { getElementById: () => null },
  });
  p.run(bridge.slice(at, bridge.indexOf('\n    };\n', at) + 7));
  return (queue) => p.run(`window.app_update_download_stats(${JSON.stringify({ queue })})`);
}

test('the same song in a second list leaves the finished row alone', () => {
  const p = page({ queue: [
    row('x', 'done', { batch: 'one' }), row('x', 'active', { batch: 'two', list: 2 }),
  ] });
  const push = statsPush(p);
  push([{ id: 'x', batch: 'two', status: 'downloading', progress: 1, total_size: 4 }]);
  assert.deepEqual(p.queue().map((q) => [q.status, q.progress || 0]), [['done', 0], ['active', 25]]);
  push([{ id: 'x', batch: 'two', status: 'failed', end_time: 5 }]);
  assert.deepEqual(p.queue().map((q) => q.status), ['done', 'active']);
});

test('running numbers never finish a row, nor touch another batch or a paused one', () => {
  const p = page({ queue: [
    row('a', 'waiting', { job: 'j' }), row('b', 'active', { batch: 'one' }),
    row('c', 'waiting', { job: 'k', paused: true }),
  ] });
  const push = statsPush(p);
  push([{ id: 'a', job: 'j', status: 'downloading' }, { id: 'b', batch: 'two', status: 'downloading', progress: 2, total_size: 4 },
    { id: 'c', job: 'k', status: 'downloading' }]);
  assert.deepEqual(states(p), [['a', 'active'], ['b', 'active'], ['c', 'waiting']]);
  assert.equal(p.context.queue[1].progress, undefined);
  push([{ id: 'b', batch: 'one', status: 'completed', progress: 4, total_size: 4 }]);
  assert.equal(p.context.queue[1].status, 'active');
  assert.equal(p.context.queue[1].progress, 100);
});

test('a track reported while its batch runs is settled, and nothing else is', () => {
  const p = page({ queue: [row('a', 'active', { batch: 'one' }), row('b', 'active', { batch: 'one' }), row('c', 'waiting', { list: 2 })] });
  const ended = handler(p, 'app_download_batch_ended');
  ended({ batch: 'one', results: { a: 'done' }, rest: 'running' });
  assert.deepEqual(states(p), [['a', 'done'], ['b', 'active'], ['c', 'waiting']]);
  assert.equal(p.called('download_tracks').length, 0);
});

test('one job cancelled on its own does not hold back the next list; a Stop does', async () => {
  for (const stopped of [false, true]) {
    const p = page({ queue: [row('x', 'active', { batch: 'one', job: 'j', list: 1 }), row('y', 'waiting', { list: 2 })] });
    const ended = handler(p, 'app_download_batch_ended');
    ended({ batch: 'one', job: 'j', results: {}, rest: 'dropped', stopped });
    await new Promise((resolve) => { setTimeout(resolve, 10); });
    assert.equal(p.called('download_tracks').length, stopped ? 0 : 1, `stopped ${stopped}`);
  }
});

test('a dropped batch leaves another retry "Retrying"', () => {
  const p = page({ queue: [row('a', 'active', { batch: 'one' })] });
  p.run("dlRetrying.set('id:a|u', 1); dlRetrying.set('id:b|u', 1)");
  handler(p, 'app_download_batch_ended')({ batch: 'one', results: {}, rest: 'dropped' });
  assert.deepEqual(plain(p.run('[...dlRetrying.keys()]')), ['id:b|u']);
});

test('a job running a song again does not put its finished row back to waiting', async () => {
  const p = page({
    queue: [row('a', 'done', { batch: 'one' })],
    jobs: [{ id: 'j2', status: 'queued', batch: 'two', tracks: [{ id: 'a' }] }],
  });
  await p.run('restoreDownloadQueue()');
  assert.deepEqual(p.queue().map((q) => [q.status, q.job || '']).filter(([s]) => s === 'done'), [['done', '']]);
});

// ── After the connection was lost ───────────────────────────────────────────
function reconnect(state, queue) {
  const p = page({ queue });
  handler(p, 'app_download_batch_ended');
  p.context.window.pywebview.api = new Proxy(p.context.window.pywebview.api, {
    get: (api, name) => (name === 'get_download_queue' ? async () => state : api[name]),
  });
  return p;
}

test('a reconnected page settles its rows from what the server kept', async () => {
  const p = reconnect({
    jobs: [],
    open: ['three'],
    ended: [
      { batch: 'one', job: null, results: { a: 'done' }, rest: 'failed' },
      { batch: 'two', job: 'j', results: { b: 'done' }, rest: 'dropped' },
    ],
  }, [
    row('a', 'active', { batch: 'one' }), row('b', 'active', { batch: 'two', job: 'j' }),
    row('c', 'active', { batch: 'three' }), row('d', 'active', { batch: 'gone' }),
    row('e', 'active', { job: 'lost' }), row('f', 'waiting', { list: 2 }),
  ]);
  await p.run('restoreDownloadQueue(true)');
  assert.deepEqual(states(p).slice(0, 5), [['a', 'done'], ['b', 'done'], ['c', 'active'], ['d', 'error'], ['e', 'error']]);
});

test('ended news of a job still listed settles only its finished tracks', async () => {
  const p = reconnect({
    jobs: [{ id: 'j', status: 'running', batch: 'one', tracks: [{ id: 'a' }, { id: 'b' }] }],
    open: [],
    ended: [{ batch: 'one', job: 'j', results: { a: 'done' }, rest: 'paused' }],
  }, [row('a', 'active', { batch: 'one', job: 'j' }), row('b', 'active', { batch: 'one', job: 'j' })]);
  await p.run('restoreDownloadQueue(true)');
  assert.deepEqual(p.queue().map((q) => [q.status, !!q.paused]), [['done', false], ['active', false]]);
});

test('the socket asks for the truth when it comes back, not the first time', () => {
  const file = source('web-shim.js');
  const from = file.indexOf('function connectWs()');
  const body = file.slice(file.lastIndexOf('\n', file.lastIndexOf('let wsOpened', from)), file.indexOf('\n  // Gate the WebSocket', from));
  const sockets = [];
  const asked = [];
  const context = vm.createContext({
    window: { restoreDownloadQueue: (lost) => asked.push(lost) },
    location: { protocol: 'http:', host: 'h' }, localStorage: { getItem: () => '' },
    WebSocket: function WebSocket() { sockets.push(this); }, setTimeout: (fn) => fn(), encodeURIComponent, console,
    ALLOWED_PUSH_FNS: new Set(),
  });
  vm.runInContext(`${body}\nconnectWs();`, context);
  sockets[0].onopen();
  assert.deepEqual(asked, []);
  sockets[0].onclose();
  sockets[1].onopen();
  assert.deepEqual(asked, [true]);
});

// ── Status tabs ─────────────────────────────────────────────────────────────
const busyPage = () => page({
  failed: [gone('f')],
  queue: [
    row('f', 'error'), row('act', 'active', { batch: 'b' }), row('wait', 'waiting'),
    row('held', 'waiting', { job: 'j1', paused: true }), row('j', 'active', { job: 'j2' }),
  ],
  staged: [
    { id: 'rows', status: 'running', track_count: 9, job_id: 'j2' },
    { id: 'run', status: 'running', track_count: 3, job_id: 'x' },
    { id: 'sub', status: 'running', track_count: 2, job_id: 'y', waiting: true },
    { id: 'pend', status: 'pending', track_count: 4, title: 'P' },
    { id: 'fin', status: 'done', track_count: 1 },
  ],
});

test('each tab counts its songs once, whatever the filters', () => {
  const p = busyPage();
  Object.assign(p.context, { historyTotals: { tracks: 1234 }, queueSearch: 'nothing like it' });
  assert.deepEqual(plain(p.run('dlCounts()')), { downloading: 5, waiting: 8, failed: 1, done: 1234, all: 1248 });
  p.run('renderDlTabs()');
  assert.equal(p.text('dl-count-done'), '1,234');
});

test('a failure its job is running again is counted by the row alone', () => {
  const p = page({ failed: [gone('a')], queue: [row('a', 'waiting', { job: 'j' })] });
  assert.deepEqual(plain(p.run('dlCounts()')), { downloading: 0, waiting: 1, failed: 0, done: 0, all: 1 });
});

test('a tab decides which rows and sections show', () => {
  const p = busyPage();
  Object.assign(p.context, { historyAny: true, historyItems: [{ id: 1, success: true }] });
  const see = (tab) => {
    p.context.dlTab = tab;
    p.run('syncDownloadsPage()');
    return [
      p.run('dlShownNow(dlSplit(queue)).map(([q]) => q.id).join()'),
      p.run('dlShownStaged().map(i => i.id).join()'),
      p.shown('dl-now'), p.shown('dl-done'),
    ];
  };
  assert.deepEqual(see('all'), ['act,wait,held,j', 'run,sub,pend', true, true]);
  assert.deepEqual(see('downloading'), ['act,j', 'run', true, false]);
  assert.deepEqual(see('waiting'), ['wait,held', 'sub,pend', true, false]);
  assert.deepEqual(see('failed'), ['', '', false, false]);
  assert.deepEqual(see('done'), ['', '', false, true]);
});

test('an empty tab says so, and a filter with no result says that', () => {
  const p = page({ queue: [row('a', 'waiting')] });
  p.context.dlTab = 'failed';
  p.run('syncDownloadsPage()');
  assert.equal(p.text('dl-nomatch'), 'Nothing here.');
  assert.equal(p.shown('dl-nomatch'), true);
  Object.assign(p.context, { dlTab: 'waiting', queueSearch: 'zz' });
  p.run('syncDownloadsPage()');
  assert.equal(p.text('dl-nomatch'), 'Nothing matches.');
});

// ── Picking rows ────────────────────────────────────────────────────────────
test('Select all takes every row of the tab, drawn or not, and no later one', () => {
  const failed = Array.from({ length: 500 }, (_, i) => gone(`x${i}`));
  const p = page({ failed });
  p.run('toggleDlSelectAll(true)');
  assert.equal(p.run('dlSelected.size'), 500);
  assert.equal(p.text('dl-picked'), '500 selected');
  p.context.failedTracks = [...failed, gone('new')];
  p.run('syncDlSelection()');
  assert.equal(p.run('dlSelected.size'), 500);
  // A row that is gone drops out.
  p.context.failedTracks = failed.slice(1);
  p.run('syncDlSelection()');
  assert.equal(p.run('dlSelected.size'), 499);
  p.run("setDlTab('waiting')");
  assert.equal(p.run('dlSelected.size'), 0);
});

test('rows the backend already has, and running ones, cannot be picked', () => {
  const p = busyPage();
  p.context.historyItems = [{ id: 7, success: true }];
  assert.deepEqual(plain(p.run('dlSelectable().map(c => c.id)')),
    ['track:id:f', 'live:wait', 'staged:pend', 'staged:fin', 'history:7']);
  p.context.queue.find((q) => q.id === 'wait').batch = 'sent';
  assert.equal(p.run("dlSelectable().some(c => c.id === 'live:wait')"), false);
});

test('the bar offers only what has something to act on', () => {
  const p = busyPage();
  p.run("toggleDlSelect('live:wait', true)");
  assert.deepEqual([p.shown('dl-selection'), p.shown('dl-fields'), p.shown('dl-sel-retry'), p.shown('dl-sel-start')],
    [true, false, false, false]);
  p.run("toggleDlSelect('staged:pend', true)");
  assert.equal(p.text('dl-sel-start'), 'Start 1');
  assert.equal(p.text('dl-sel-remove'), 'Remove 2');
});

test('Start N starts the picked items; cancelling the picker keeps the selection', async () => {
  const state = { staged: [{ id: 's1', status: 'pending' }, { id: 's2', status: 'pending' }] };
  const no = page({ ...state, config: null });
  no.run("toggleDlSelect('staged:s2', true)");
  await no.run('startSelected()');
  assert.deepEqual(no.calls, [['pick']]);
  assert.equal(no.run('dlSelected.size'), 1);
  const yes = page(state);
  yes.run("toggleDlSelect('staged:s2', true)");
  await yes.run('startSelected()');
  assert.deepEqual(yes.called('start_staged_items')[0][1], ['s2']);
  assert.equal(yes.run('dlSelected.size'), 0);
});

test('cancelling the picker on Retry N keeps the selection', async () => {
  const p = page({ failed: [gone('a')], config: null });
  p.run('toggleDlSelectAll(true)');
  await p.run('retrySelected()');
  assert.equal(p.run('dlSelected.size'), 1);
});

// ── Removing, with Undo ─────────────────────────────────────────────────────
const removable = (answers = {}) => {
  const p = page({
    answers,
    failed: [gone('f')],
    queue: [row('f', 'error'), row('w', 'waiting'), row('z', 'waiting', { index: 1 })],
    staged: [{ id: 's', status: 'pending' }],
  });
  Object.assign(p.context, { historyAny: true, historyItems: [{ id: 7, success: true }], historyTotals: { tracks: 1 } });
  return p;
};
const pickedRows = "dlRemove(['track:id:f', 'live:w', 'staged:s', 'history:7'])";

test('a removal hides the rows at once and calls the backend when the toast ends', async () => {
  const p = removable();
  await p.run(pickedRows);
  assert.deepEqual(p.calls, []);
  assert.equal(p.toasts[0].message, '4 removed from the list. The files stay where they are.');
  assert.deepEqual(p.queue().map((q) => q.id), ['f', 'z']);
  assert.deepEqual(plain(p.run('dlCounts()')), { downloading: 0, waiting: 1, failed: 0, done: 0, all: 1 });
  assert.deepEqual(plain(p.run('dlSelectable().map(c => c.id)')), ['live:z']);
  await p.expire();
  assert.deepEqual(p.called('remove_staged_items')[0][1], ['s']);
  assert.deepEqual(p.called('clear_failed_tracks')[0][1], ['id:f|']);
  assert.deepEqual(p.called('remove_download_history')[0][1], [7]);
  assert.deepEqual(p.queue().map((q) => q.id), ['z']);
  assert.equal(p.run('dlHidden.size'), 0);
});

test('Undo brings every row back where it was, and nothing is called', async () => {
  const p = removable();
  // Something downloads: its batch end is what starts the waiting rows.
  p.context.queue.push(row('on', 'active', { batch: 'b' }));
  await p.run(pickedRows);
  p.toasts[0].undo();
  await p.expire();
  assert.deepEqual(p.calls, []);
  assert.deepEqual(p.queue().map((q) => q.id), ['f', 'w', 'z', 'on']);
  assert.deepEqual(plain(p.run('dlCounts()')), { downloading: 1, waiting: 3, failed: 1, done: 1, all: 6 });
});

test('a removal is made before anything starts, is retried or is removed next', async () => {
  for (const action of [
    'startStaged(false)', "startStagedOne('t')", "retryFailures(['track:id:g'])", "retryStaged('t')",
    'clearFinished()', 'removeQueued()', "removeStaged('t')",
  ]) {
    const p = page({ failed: [gone('g')], staged: [{ id: 's', status: 'pending' }, { id: 't', status: 'pending' }] });
    await p.run("removeStaged('s')");
    await p.run(action);
    const names = p.calls.map((c) => c[0]).filter((n) => !['pick', 'confirm'].includes(n));
    assert.equal(names[0], 'remove_staged_items', action);
  }
});

test('a removal the backend refuses brings the rows back, and starts nothing', async () => {
  const p = removable({ remove_staged_items: async () => { throw new Error('broke'); } });
  await p.run(pickedRows);
  await p.run('startStaged(false)');
  assert.equal(p.called('start_staged_items').length, 0);
  assert.deepEqual(p.queue().map((q) => q.id), ['f', 'w', 'z']);
  assert.equal(p.run('dlHidden.size'), 0);
  // The next start is not held back by that failure.
  await p.run('startStaged(false)');
  assert.equal(p.called('start_staged_items').length, 1);
});

test('a failed staged item removed takes its job rows with it', async () => {
  const p = page({
    staged: [{ id: 's', status: 'failed', job_id: 'j' }],
    queue: [row('a', 'error', { job: 'j' })],
  });
  await p.run("skipFailures(['staged:s'])");
  assert.equal(p.toasts[0].message, '1 removed from the list');
  await p.expire();
  assert.deepEqual(p.queue(), []);
});

// ── The same song in two lists ──────────────────────────────────────────────
const twins = (p) => p.queue().map((q) => [q.id, q.source, q.status]);

test('skipping a failed song leaves the same one waiting in another list', async () => {
  const p = page({ queue: [row('x', 'error', { source: 'A' }), row('x', 'waiting', { source: 'B' })] });
  await p.run('skipFailures([dlAllFailures()[0].id])');
  assert.deepEqual(twins(p), [['x', 'B', 'waiting']]);
});

test('ticking one of two waiting rows of a song removes that one', async () => {
  const p = page({ queue: [row('x', 'waiting', { source: 'A' }), row('x', 'waiting', { source: 'B' })] });
  const ids = plain(p.run('dlSelectable().map(c => c.id)'));
  assert.equal(new Set(ids).size, 2);
  await p.run(`dlRemove(['${ids[1]}'])`);
  assert.deepEqual(twins(p), [['x', 'A', 'waiting']]);
  // The one left keeps its key.
  assert.deepEqual(plain(p.run('dlSelectable().map(c => c.id)')), [ids[0]]);
});

test('Undo restores a row although another list is downloading that song', async () => {
  const p = page({ queue: [row('x', 'active', { source: 'A', batch: 'one' }), row('x', 'waiting', { source: 'B' })] });
  await p.run('dlRemove(dlSelectable().map(c => c.id))');
  p.toasts[0].undo();
  assert.deepEqual(twins(p), [['x', 'A', 'active'], ['x', 'B', 'waiting']]);
});

test('Undo does not double a failed row a job brought back meanwhile', async () => {
  const p = page({
    queue: [row('x', 'error')],
    jobs: [{ id: 'j', tracks: [{ id: 'x', title: 'X', artist: 'A' }] }],
  });
  await p.run('dlRemove([dlAllFailures()[0].id])');
  await p.run('restoreDownloadQueue()');
  p.toasts[0].undo();
  assert.deepEqual(p.queue().map((q) => [q.status, q.job]), [['waiting', 'j']]);
});

test('retrying a song in one list leaves the other list waiting', async () => {
  const p = page({ queue: [row('x', 'error', { source: 'A', list: 1 }), row('x', 'waiting', { source: 'B', list: 2 })] });
  await p.run('retryFailures([dlAllFailures()[0].id])');
  assert.deepEqual(twins(p), [['x', 'A', 'active'], ['x', 'B', 'waiting']]);
});

test('two rows of one song are two nodes, each with its own checkbox', () => {
  const node = () => ({
    dataset: {}, classList: { toggle() {} }, style: {}, setAttribute() {},
  });
  const app = pick(['dlKey', 'queueItemNode', 'paintQueueItem', 'dlRemovable', 'dlRunning', 'dlWaiting', 'dlReadsPaused'], {
    dlKeys: new WeakMap(), dlTakenKeys: new Set(), queueNodes: new Map(),
    document: { createElement: () => { const parts = {}; return { querySelector: (s) => (parts[s] ||= node()) }; } },
  });
  const rows = [row('x', 'waiting'), row('x', 'waiting')];
  const sels = rows.map((item, i) => {
    const el = app.queueItemNode(item);
    app.paintQueueItem(el, item, i);
    assert.equal(app.queueItemNode(item), el);
    return el._parts.check.dataset.sel;
  });
  assert.deepEqual(sels, ['live:x', 'live:x#2']);
});

// ── Retry and Undo ──────────────────────────────────────────────────────────
test('the palette retry makes a waiting removal first', async () => {
  const p = page({ failed: [gone('a'), gone('b')] });
  await p.run("skipFailures(['track:id:a'])");
  await p.run('retryFailedTracks()');
  const names = p.calls.map((c) => c[0]).filter((n) => n !== 'pick');
  assert.deepEqual(names.slice(0, 2), ['clear_failed_tracks', 'retry_failed_tracks']);
  await p.expire();
  assert.equal(p.called('clear_failed_tracks').length, 1);
});

test('a retry that went through clears the selection', async () => {
  const p = page({ failed: [gone('a')] });
  p.run('toggleDlSelectAll(true)');
  await p.run('retrySelected()');
  assert.equal(p.called('retry_failed_tracks').length, 1);
  assert.equal(p.run('dlSelected.size'), 0);
});

test('Undo on an idle page starts the rows it brings back', async () => {
  const p = page({ queue: [row('w', 'waiting', { index: 2 })] });
  await p.run("dlRemove(['live:w'])");
  p.toasts[0].undo();
  await new Promise((resolve) => { setTimeout(resolve, 10); });
  assert.deepEqual(p.called('download_tracks').map((c) => c[1]), [[2]]);
});

test('Undo starts nothing during a stop, or when no unsent row comes back', async () => {
  for (const [state, stopping] of [['waiting', true], ['error', false]]) {
    const p = page({ queue: [row('w', state)] });
    await p.run("dlRemove(['live:w'])");
    p.context.dlStopping = stopping;
    p.toasts[0].undo();
    await new Promise((resolve) => { setTimeout(resolve, 10); });
    assert.equal(p.called('download_tracks').length, 0, state);
  }
});

test('the removals outlive the page only while their bodies fit', async () => {
  const sent = [];
  const window = {};
  vm.runInNewContext(source('web-shim.js'), {
    window, Blob, document: { addEventListener() {} },
    fetch: async (url, options) => { sent.push([url.slice(5), options.keepalive]); return { ok: true, json: async () => ({}) }; },
  });
  const { api } = window.pywebview;
  for (const name of ['remove_staged_items', 'clear_failed_tracks', 'remove_download_history', 'save_resume_state']) await api[name]([1]);
  await api.clear_failed_tracks(['x'.repeat(61000)]);
  await api.get_history();
  // Together they would pass the browser's limit.
  await Promise.all([api.remove_staged_items(['x'.repeat(40000)]), api.clear_failed_tracks(['x'.repeat(40000)])]);
  await api.clear_failed_tracks(['x'.repeat(40000)]);
  assert.deepEqual(sent.map(([, keep]) => keep), [true, true, true, true, false, false, true, false, true]);
});

// ── Songs of a download already sent, pause and order ───────────────────────
const job = (id, ids, extra = {}) => ({ id, status: 'queued', pausing: false, tracks: ids.map((t) => ({ id: t })), ...extra });

// A server that says what it does: everything changes unless listed late.
async function server({ queue = [], jobs = [], late = [], lateBack = [], refuse = false, ...rest } = {}) {
  const p = page({ queue, jobs, controls: true, ...rest });
  const api = p.context.window.pywebview.api;
  p.context.window.pywebview.api = new Proxy(api, {
    get: (target, name) => (name === 'drop_download_tracks'
      ? async (items, drop) => {
        p.calls.push([name, plain(items), drop]);
        if (refuse) return { ok: false, error: 'No' };
        const no = drop ? late : lateBack;
        return { ok: true, changed: items.filter((i) => !no.includes(i.id)), late: items.filter((i) => no.includes(i.id)) };
      }
      : target[name]),
  });
  await p.run('restoreDownloadQueue()');
  // The rows with a batch were sent by this page.
  queue.forEach((q) => q.batch && p.context.dlSentBatches.add(q.batch));
  p.calls.length = 0;
  return p;
}
const settle = () => new Promise((resolve) => setTimeout(resolve, 10));
const said = (p) => p.toasts.map((t) => t.message);
const sent = (ids = ['a', 'b', 'c']) => ({
  queue: ids.map((id, n) => row(id, 'active', { batch: 'one', index: n, held: true })),
  jobs: [job('j1', ids, { batch: 'one', status: 'running' })],
});

test('a sent song not reported downloading is Waiting, counted once', async () => {
  const p = await server({ ...sent(), jobs: [] });
  p.context.dlControls = true;
  p.run('queue[0].held = false');
  const counts = plain(p.run('dlCounts()'));
  assert.deepEqual([counts.downloading, counts.waiting, counts.all], [1, 2, 3]);
  p.run("setDlTab('waiting')");
  assert.deepEqual(plain(p.run('dlShownNow(dlSplit(queue)).map(([q]) => q.id)')), ['b', 'c']);
  assert.deepEqual(plain(p.run('dlSelectable().map(c => c.id)')), ['live:b', 'live:c']);
});

test('a sent batch waits until the running numbers say a song started', async () => {
  const p = await server({ queue: [row('a', 'waiting'), row('b', 'waiting', { index: 1 })] });
  await p.run('startDownloadQueue()');
  assert.deepEqual(p.queue().map((q) => [q.status, q.held]), [['active', true], ['active', true]]);
  const batch = p.context.queue[0].batch;
  statsPush(p)([{ id: 'a', batch, status: 'downloading', progress: 0, total_size: 0 }, { id: 'b', batch, status: 'queued' }]);
  assert.deepEqual(p.queue().map((q) => !!q.held), [false, true]);
  // A job of this batch adds no row, even for one that ended before it was read.
  p.run("queue[1].status = 'skipped'");
  p.context.window.pywebview.api = { get_download_queue: async () => ({ controls: true, jobs: [job('j1', ['a', 'b', 'gone'], { batch, status: 'running' })] }) };
  await p.run('restoreDownloadQueue()');
  assert.deepEqual(states(p), [['a', 'active'], ['b', 'skipped']]);
});

test('without controls a sent song is downloading and cannot be picked, as before', async () => {
  const p = page({ queue: [row('a', 'waiting')], jobs: [job('j1', ['a'])] });
  await p.run('restoreDownloadQueue()');
  p.run('delete queue[0].job');
  await p.run('startDownloadQueue()');
  assert.equal(p.queue()[0].held, false);
  p.run('syncDownloadsPage()');
  assert.equal(p.shown('dl-pause'), false);
  assert.equal(p.run('dlCounts().downloading'), 1);
  assert.deepEqual(plain(p.run('dlSelectable()')), []);
  const other = page({ queue: [row('b', 'waiting', { job: 'j1' })], jobs: [job('j1', ['b'])] });
  await other.run('restoreDownloadQueue()');
  assert.deepEqual(plain(other.run('dlSelectable()')), []);
});

test('removing sent songs asks at once; Undo takes them back in their place', async () => {
  const p = await server(sent());
  p.run("dlRemove(['live:a', 'live:b'])");
  assert.deepEqual(p.called('drop_download_tracks')[0].slice(1), [
    [{ batch: 'one', job: 'j1', id: 'a' }, { batch: 'one', job: 'j1', id: 'b' }], true,
  ]);
  assert.deepEqual(p.queue().map((q) => q.id), ['c']);
  p.toasts[0].undo();
  await settle();
  assert.equal(p.called('drop_download_tracks')[1][2], false);
  assert.deepEqual(p.queue().map((q) => q.id), ['a', 'b', 'c']);
});

test('songs that had started stay, and Undo brings back the rest', async () => {
  const p = await server({ ...sent(), late: ['a'], lateBack: ['b'] });
  p.run("dlRemove(['live:a', 'live:b', 'live:c'])");
  await settle();
  assert.deepEqual(p.queue().map((q) => [q.id, q.status, !!q.held]), [['a', 'active', false]]);
  assert.ok(said(p).includes('1 had already started.'));
  p.toasts[0].undo();
  await settle();
  assert.deepEqual(p.queue().map((q) => q.id), ['a', 'c']);
  assert.ok(said(p).includes('1 could not come back.'));
});

test('a refused removal of sent songs brings the rows back', async () => {
  const p = await server({ ...sent(), refuse: true });
  p.run("dlRemove(['live:b'])");
  await settle();
  assert.deepEqual(p.queue().map((q) => q.id), ['a', 'b', 'c']);
  assert.ok(said(p).includes('Could not remove: No'));
  assert.equal(p.context.dlPending, null);
});

test('a mixed removal has one toast and one Undo, and a refusal keeps dropped songs out', async () => {
  const p = await server({
    ...sent(['a', 'b']), failed: [gone('f')],
    answers: { clear_failed_tracks: () => ({ ok: false, error: 'busy' }) },
  });
  p.context.queue.push(row('u', 'waiting', { list: 2 }));
  p.run("dlRemove(['live:a', 'live:u', 'track:id:f'])");
  assert.equal(p.toasts.length, 1);
  assert.match(p.toasts[0].message, /^3 removed/);
  await p.expire();
  assert.deepEqual(p.queue().map((q) => q.id), ['b', 'u']);
  assert.equal(p.run('dlAway.size'), 0);
});

test('the queue read again during Undo neither doubles nor revives a removed row', async () => {
  const p = await server({ queue: [row('a', 'waiting', { job: 'j1' }), row('b', 'waiting', { job: 'j1' })], jobs: [job('j1', ['a', 'b'])] });
  p.run("dlRemove(['live:a'])");
  // The server has not dropped it yet in this answer.
  await p.run('restoreDownloadQueue()');
  assert.deepEqual(p.queue().map((q) => q.id), ['b']);
  p.toasts[0].undo();
  await settle();
  await p.run('restoreDownloadQueue()');
  assert.deepEqual(p.queue().map((q) => q.id), ['a', 'b']);
});

test('a batch ending during Undo marks no removed song failed, and keeps what did finish', async () => {
  const p = await server({ ...sent(), lateBack: ['a'] });
  p.run("dlRemove(['live:a', 'live:b'])");
  const ended = handler(p, 'app_download_batch_ended');
  ended({ batch: 'one', job: 'j1', results: { a: 'done', b: 'dropped', c: 'failed' }, rest: 'failed' });
  assert.deepEqual(states(p), [['c', 'error']]);
  // The server lists only what is still to do.
  p.context.window.pywebview.api = new Proxy(p.context.window.pywebview.api, {
    get: (api, name) => (name === 'get_download_queue'
      ? async () => ({ controls: true, jobs: [job('j1', ['b'], { batch: 'one' })] }) : api[name]),
  });
  p.toasts[0].undo();
  await settle();
  assert.deepEqual(states(p).map(([id]) => id), ['b', 'c']);
});

test('a song reported as dropped leaves the list, neither failed nor done', () => {
  const p = page({ queue: [row('a', 'active', { batch: 'one' }), row('b', 'active', { batch: 'one' })] });
  handler(p, 'app_download_batch_ended')({ batch: 'one', results: { a: 'dropped' }, rest: 'running' });
  assert.deepEqual(states(p), [['b', 'active']]);
});

test('the button pauses or resumes what was sent, and Stop all stays', async () => {
  for (const [jobs, label] of [
    [[], ''],
    [[job('j1', ['a'], { status: 'running' })], 'Pause'],
    [[job('j1', ['a'], { status: 'running', pausing: true })], 'Resume'],
    [[job('j1', ['a'], { status: 'paused' })], 'Resume'],
    [[job('j1', ['a'], { status: 'paused' }), job('j2', ['b'])], 'Pause'],
  ]) {
    const p = await server({ jobs });
    p.run('syncDownloadsPage()');
    assert.equal(p.shown('dl-pause'), !!label, JSON.stringify(jobs));
    assert.equal(p.shown('dl-stop'), !!label);
    if (label) assert.equal(p.text('dl-pause'), label);
  }
});

test('pausing and paused, the heading and the rows say so', async () => {
  const p = await server({ ...sent(), jobs: [job('j1', ['a', 'b', 'c'], { batch: 'one', status: 'running', pausing: true })] });
  p.run('queue[0].held = false; syncDownloadsPage()');
  assert.equal(p.text('dl-title'), '1 song downloading');
  assert.match(p.text('dl-sub'), /^Pausing… the current songs finish first · 2 paused/);
  assert.deepEqual(plain(p.run('queue.map(dlReadsPaused)')), [false, true, true]);
  const q = await server({ queue: [row('a', 'waiting', { job: 'j1' })], jobs: [job('j1', ['a'], { status: 'paused' })] });
  q.run('syncDownloadsPage()');
  assert.equal(q.text('dl-title'), '1 song paused');
});

test('paused, what is asked for waits too, says so, and Resume starts the unsent lists', async () => {
  const p = await server(sent(['a']));
  p.context.queue.push(row('n', 'waiting', { list: 2, index: 5 }));
  let jobs = [job('j1', ['a'], { batch: 'one', status: 'paused' })];
  const api = p.context.window.pywebview.api;
  p.context.window.pywebview.api = new Proxy(api, {
    get: (target, name) => (name === 'get_download_queue' ? async () => ({ controls: true, jobs }) : target[name]),
  });
  await p.run('toggleDlPause()');
  assert.equal(p.called('pause_downloads').length, 1);
  handler(p, 'app_download_batch_ended')({ batch: 'one', job: 'j1', results: {}, rest: 'paused' });
  assert.equal(p.called('download_tracks').length, 0);
  // Asked for while paused: sent, held by the server, and read as Paused.
  p.context.queue.push(row('new', 'waiting', { list: 3, index: 9 }));
  p.context.queue.splice(p.context.queue.findIndex((q) => q.id === 'n'), 1, row('new2', 'waiting', { list: 4, index: 7 }));
  await p.run('startDownloadQueue()');
  assert.deepEqual(p.called('download_tracks').map((c) => c[1]), [[7]]);
  assert.deepEqual(plain(p.run('queue.map(dlReadsPaused)')), [true, true, true]);
  const batch = p.context.queue.find((q) => q.id === 'new2').batch;
  jobs = jobs.concat(job('j2', ['new2'], { batch, status: 'paused' }));
  await p.run('restoreDownloadQueue()');
  await p.run('restoreDownloadQueue()');
  assert.equal(said(p).filter((m) => m.startsWith('Downloads are paused')).length, 1);
  assert.equal(p.run('dlPauseState()'), 'resume');
  assert.deepEqual(plain(p.run('[dlCounts().downloading, dlCounts().waiting]')), [0, 3]);
  jobs = jobs.map((j) => ({ ...j, status: 'queued' }));
  await p.run('toggleDlPause()');
  await settle();
  assert.equal(p.called('resume_downloads').length, 1);
  assert.deepEqual(p.called('download_tracks').map((c) => c[1]), [[7], [9]]);
});

test('a staged item started while paused is not announced as starting', async () => {
  const p = await server({
    jobs: [job('j1', ['a'], { status: 'paused' })],
    answers: { start_staged_items: () => ({ ok: true, started: 1 }) },
  });
  await p.run("startStagedOne('s')");
  p.run("dlSelected.add('staged:s')");
  await p.run('startStaged(false)');
  assert.deepEqual(said(p).filter((m) => m.startsWith('Starting')), []);
});

test('Undo of a whole emptied job does not show its rows twice', async () => {
  for (const extra of [{}, { batch: 'one' }]) {
    let jobs = [job('j1', ['a', 'b'], extra)];
    const p = await server({
      queue: ['a', 'b'].map((id) => row(id, 'waiting', { job: 'j1', ...extra })), jobs,
    });
    const api = p.context.window.pywebview.api;
    p.context.window.pywebview.api = new Proxy(api, {
      get: (target, name) => (name === 'get_download_queue' ? async () => ({ controls: true, jobs }) : target[name]),
    });
    p.run("dlRemove(['live:a', 'live:b'])");
    jobs = [];
    await p.run('restoreDownloadQueue()');
    p.toasts[0].undo();
    // The job is back before the answer to Undo is.
    jobs = [job('j1', ['a', 'b'], extra)];
    await p.run('restoreDownloadQueue()');
    await settle();
    await p.run('restoreDownloadQueue()');
    assert.deepEqual(p.queue().map((q) => q.id), ['a', 'b'], JSON.stringify(extra));
  }
});

test('a queue read before songs came back does not take them away again', async () => {
  const p = await server(sent(['a']));
  let reads = 0;
  p.context.window.pywebview.api = {
    get_download_queue: async () => {
      reads++;
      if (reads > 1) return { controls: true, jobs: [job('j1', ['a'], { batch: 'one' })] };
      p.run('dlPutBack([])');
      return { controls: true, jobs: [] };
    },
  };
  p.run('queue[0].job = "j1"');
  await p.run('restoreDownloadQueue()');
  assert.deepEqual(p.queue().map((q) => q.id), ['a']);
});

test('paused and resumed elsewhere, the unsent list waits and then goes', async () => {
  const p = await server(sent(['a']));
  p.context.queue.push(row('n', 'waiting', { list: 2, index: 5 }));
  const read = (status) => {
    p.context.window.pywebview.api = new Proxy(p.context.window.pywebview.api, {
      get: (api, name) => (name === 'get_download_queue'
        ? async () => ({ controls: true, jobs: [job('j1', ['a'], { batch: 'one', status })] }) : api[name]),
    });
    return p.run('restoreDownloadQueue()');
  };
  await read('paused');
  assert.equal(p.queue().find((q) => q.id === 'n').paused, true);
  await read('queued');
  await settle();
  assert.deepEqual(p.called('download_tracks').map((c) => c[1]), [[5]]);
});

test('Move to top sends whole jobs and pending items, says so, and the rows follow', async () => {
  const jobs = [job('j0', ['r'], { status: 'running' }), job('j1', ['a']), job('j2', ['b', 'c'])];
  const p = await server({
    queue: ['r', 'a', 'b', 'c'].map((id) => row(id, 'waiting', { job: id === 'r' ? 'j0' : id === 'a' ? 'j1' : 'j2' })),
    jobs, staged: [{ id: 's', status: 'pending', title: 'S' }],
  });
  p.run("dlSelected.add('live:r'); syncDlSelection()");
  assert.equal(p.shown('dl-sel-top'), false);
  p.run("dlSelected.clear(); dlSelected.add('live:b'); dlSelected.add('staged:s'); syncDlSelection()");
  assert.equal(p.shown('dl-sel-top'), true);
  jobs.splice(1, 2, jobs[2], jobs[1]);
  await p.run('moveSelected()');
  assert.deepEqual(p.called('move_downloads_first')[0].slice(1), [['j2'], ['s']]);
  assert.deepEqual(p.queue().map((q) => q.id), ['r', 'b', 'c', 'a']);
  assert.ok(said(p).includes('Moved to the top. The whole download moved with the songs picked.'));
  assert.equal(p.run('dlSelected.size'), 0);
  p.run("dlSelected.add('live:a')");
  await p.run('moveSelected()');
  assert.ok(said(p).includes('Moved to the top.'));
});

test('Move to top makes a waiting removal first', async () => {
  const p = await server({ queue: [row('a', 'waiting', { job: 'j1' })], jobs: [job('j1', ['a'])], failed: [gone('f')] });
  await p.run("dlRemove(['track:id:f'])");
  p.run("dlSelected.add('live:a')");
  await p.run('moveSelected()');
  assert.deepEqual(p.calls.map((c) => c[0]).filter((n) => /^(clear|move)/.test(n)), ['clear_failed_tracks', 'move_downloads_first']);
});

// ── Reading the queue ───────────────────────────────────────────────────────
// A server whose answers are given by hand.
function held(p, more = {}) {
  const out = [];
  // A read a test leaves open is given up soon, not in 15 s.
  p.context.DL_READ_MS = 500;
  p.context.window.pywebview.api = {
    ...more,
    get_download_queue: () => new Promise((resolve) => out.push((jobs) => resolve({ controls: true, jobs }))),
  };
  return out;
}
const answering = (p, read) => {
  p.context.window.pywebview.api = new Proxy(p.context.window.pywebview.api, {
    get: (api, name) => (name === 'get_download_queue' ? async () => ({ controls: true, jobs: read() }) : api[name]),
  });
};

test('an older answer never removes rows nor overwrites the jobs, and lost is passed on', async () => {
  const p = await server({ jobs: [] });
  p.context.queue.push(row('x', 'waiting', { batch: 'gone' }));
  const reads = held(p);
  const first = p.run('restoreDownloadQueue(true)');
  const second = p.run('restoreDownloadQueue()');
  assert.equal(reads.length, 1);
  reads[0]([job('old', ['o'])]);
  await settle();
  assert.equal(p.run('dlJobs.size'), 0);
  assert.deepEqual(states(p), [['x', 'waiting']]);
  reads[1]([job('new', ['n'])]);
  await Promise.all([first, second]);
  assert.deepEqual(plain(p.run('[...dlJobs.keys()]')), ['new']);
  // The lost connection still counts: the row nothing knows of has failed.
  assert.deepEqual(states(p), [['x', 'error'], ['n', 'waiting']]);
});

test('reads asked for faster than they answer cannot starve the page', async () => {
  const p = await server({ jobs: [] });
  const reads = held(p);
  p.run('restoreDownloadQueue()');
  for (let i = 0; i < 3; i++) {
    p.run('restoreDownloadQueue()');
    reads[i]([job('j1', ['a'])]);
    await settle();
  }
  assert.deepEqual(states(p), [['a', 'waiting']]);
});

test('a batch stopped and retried from the phone shows again', async () => {
  const p = await server(sent(['a', 'b']));
  handler(p, 'app_download_batch_ended')({ batch: 'one', job: 'j1', results: {}, rest: 'dropped' });
  assert.deepEqual(states(p), []);
  answering(p, () => [job('j1', ['a', 'b'], { batch: 'one' })]);
  await p.run('restoreDownloadQueue()');
  assert.deepEqual(states(p), [['a', 'waiting'], ['b', 'waiting']]);
});

test('a waiting song its job no longer lists goes, but not before its news can arrive', async () => {
  const p = await server({
    queue: ['a', 'b', 'c'].map((id) => row(id, 'waiting', { job: 'j1' })), jobs: [job('j1', ['a', 'b', 'c'])],
  });
  answering(p, () => [job('j1', ['a'])]);
  await p.run('restoreDownloadQueue()');
  assert.equal(p.queue().length, 3);
  // b had finished all along; c was removed in another tab.
  handler(p, 'app_download_batch_ended')({ job: 'j1', results: { b: 'done' }, rest: 'running' });
  p.run('queue.forEach(q => { if (q.missingAt) q.missingAt -= DL_MISSING_MS; })');
  await p.run('restoreDownloadQueue()');
  assert.deepEqual(states(p), [['a', 'waiting'], ['b', 'done']]);
});

test('a song found on disk by a second run stays done', () => {
  const p = page({ queue: [row('a', 'done', { batch: 'one' })] });
  handler(p, 'app_download_batch_ended')({ batch: 'one', results: { a: 'skipped' }, rest: 'running' });
  assert.deepEqual(states(p), [['a', 'done']]);
});

test('a retry held in a paused job is not downloading', async () => {
  const p = await server({
    failed: [gone('a')], queue: [row('a', 'waiting', { job: 'j1' })], jobs: [job('j1', ['a'], { status: 'paused' })],
  });
  p.run("dlRetrying.set('id:a', 1); syncDownloadsPage()");
  assert.equal(p.text('dl-title'), '1 song paused');
  assert.equal(p.shown('dl-finish'), false);
});

test('a staged item in a paused job offers no Finish current, and the pause is announced', async () => {
  const staged = [{ id: 's', status: 'running', waiting: true, job_id: 'j1', track_count: 2 }];
  const p = await server({ staged, jobs: [job('j1', [], { status: 'paused' })] });
  p.run("dlSaid = { failures: 0, busy: true }; dlAnnounce = (t) => { dlSaid.heard = t; }");
  assert.equal(p.run('dlBusy()'), false);
  p.run('syncDownloadsPage()');
  assert.equal(p.shown('dl-finish'), false);
  assert.equal(p.text('dl-title'), '2 songs paused');
});

test('a song the server cannot find yet stays waiting and says so', async () => {
  const p = await server({ queue: [row('a', 'active', { batch: 'one', held: true })], jobs: [], late: ['a'] });
  p.context.dlControls = true;
  p.run("dlRemove(['live:a'])");
  await settle();
  assert.deepEqual(p.queue().map((q) => [q.id, q.held]), [['a', true]]);
  assert.ok(said(p).includes('1 could not be removed yet. Try again in a moment.'));
  assert.ok(!said(p).some((m) => m.includes('already started')));
});

test('lists held behind a batch sent as paused go when it runs after all', async () => {
  for (const how of ['read', 'news']) {
    const p = await server({ jobs: [job('j0', ['z'], { status: 'paused' })] });
    p.context.dlHeldJobs = new Set();
    p.context.queue.push(row('a', 'waiting', { list: 2, index: 1 }), row('b', 'waiting', { list: 3, index: 2 }));
    await p.run('startDownloadQueue()');
    const batch = p.context.queue.find((q) => q.id === 'a').batch;
    assert.equal(p.queue().find((q) => q.id === 'b').paused, true);
    p.context.dlJobs = new Map();
    if (how === 'read') {
      answering(p, () => [job('j1', ['a'], { batch, status: 'running' })]);
      await p.run('restoreDownloadQueue()');
    } else {
      handler(p, 'app_download_batch_ended')({ batch, results: { a: 'done' }, rest: 'running' });
    }
    await settle();
    assert.deepEqual(p.called('download_tracks').map((c) => c[1]), [[1], [2]], how);
  }
});

test('Remove everything queued takes the sent songs that have not started', async () => {
  const p = await server(sent());
  p.run('queue[0].held = false');
  assert.equal(p.run('dlClearable().queued'), 2);
  await p.run('removeQueued()');
  assert.deepEqual(p.called('drop_download_tracks')[0][1].map((i) => i.id), ['b', 'c']);
  assert.deepEqual(p.queue().map((q) => q.id), ['a']);
  assert.ok(p.toasts.some((t) => t.undo));
});

test('after a reload the same song of two lists has two rows', async () => {
  const p = await server({ jobs: [job('j1', ['a']), job('j2', ['a'])] });
  await p.run('restoreDownloadQueue()');
  assert.deepEqual(p.queue().map((q) => [q.id, q.job]), [['a', 'j1'], ['a', 'j2']]);
});

test('the title counts what downloads, the line under it what waits', async () => {
  const jobs = [job('j1', ['a', 'b', 'c'], { status: 'running' })];
  const p = await server({ queue: ['a', 'b', 'c'].map((id) => row(id, 'waiting', { job: 'j1' })), jobs });
  p.run('syncDownloadsPage()');
  assert.deepEqual([p.text('dl-title'), p.text('dl-sub')], ['Waiting to start', '3 waiting']);
  p.run("queue[0].status = 'active'; updateDownloadsHeader()");
  assert.deepEqual([p.text('dl-title'), p.text('dl-sub')], ['1 song downloading', '2 waiting']);
  // Between two songs the title holds; after a while it says how things are.
  p.run("queue[0].status = 'done'; updateDownloadsHeader()");
  assert.equal(p.text('dl-title'), '1 song downloading');
  p.run('dlSteady.at -= DL_STEADY_MS; updateDownloadsHeader()');
  assert.equal(p.text('dl-title'), 'Waiting to start');
});

test('a song with a made-up id keeps it by its place in the job, and is never taken as removed', async () => {
  const p = await server({ jobs: [job('j1', [], { tracks: [{ id: '', n: 0 }, { id: '', n: 1 }] })] });
  assert.deepEqual(p.queue().map((q) => q.id), ['job-j1-0', 'job-j1-1']);
  // The first one finished: the second is still itself.
  answering(p, () => [job('j1', [], { tracks: [{ id: '', n: 1 }] })]);
  await p.run('restoreDownloadQueue()');
  p.run('queue.forEach(q => { if (q.missingAt) q.missingAt -= DL_MISSING_MS; })');
  await p.run('restoreDownloadQueue()');
  assert.deepEqual(p.queue().map((q) => [q.id, q.missingAt]), [['job-j1-0', undefined], ['job-j1-1', undefined]]);
  const fresh = await server({ jobs: [job('j1', [], { tracks: [{ id: '', n: 7 }] })] });
  assert.deepEqual(fresh.queue().map((q) => [q.id, q.index]), [['job-j1-7', 7]]);
});

test('a read that never answers is given up, and its late answer ignored', async () => {
  const p = await server({ jobs: [] });
  const reads = held(p);
  p.context.DL_READ_MS = 20;
  p.run('restoreDownloadQueue()');
  await new Promise((resolve) => setTimeout(resolve, 40));
  const next = p.run('restoreDownloadQueue()');
  assert.equal(reads.length, 2);
  reads[1]([job('new', ['n'])]);
  await next;
  reads[0]([job('old', ['o'])]);
  await settle();
  assert.deepEqual(states(p), [['n', 'waiting']]);
});

test('a caller is answered by the first answer applied, while reading goes on', async () => {
  const p = await server({ jobs: [] });
  const reads = held(p);
  let answered = false;
  p.run('restoreDownloadQueue()').then(() => { answered = true; });
  for (let i = 0; i < 3; i++) {
    p.run('restoreDownloadQueue()');
    reads[i]([job('j1', ['a'])]);
    await settle();
  }
  // Another read is out, and will be for as long as it likes.
  assert.equal(reads.length, 4);
  assert.equal(answered, true);
  reads[3]([job('j1', ['a'])]);
});
