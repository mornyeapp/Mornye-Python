// The Downloads page's pure parts (js/queue.js): what the title says, which
// section a live row is in, a failure listed once, and the search field.
import test from 'node:test';
import assert from 'node:assert/strict';
import vm from 'node:vm';
import { appSource, pick, source } from './load.mjs';

const app = pick(['dlHeader', 'dlSplit', 'dlMatches', 'dlLiveId', 'dlMatcher', 'dlFailures']);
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
function page({ queue = [], failed = [], staged = [], config = {}, confirm = true, jobs = [] } = {}) {
  const calls = [];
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
      querySelectorAll: () => [],
      contains: () => false,
    };
  };
  const $ = (id) => elements.get(id) || elements.set(id, element()).get(id);
  $('view-queue').classList.add('active');
  const api = new Proxy({}, {
    get: (_, name) => async (...args) => {
      calls.push([name, ...JSON.parse(JSON.stringify(args))]);
      if (name === 'retry_failed_tracks') return { queued: 1 };
      if (name === 'get_download_queue') return { jobs };
      return { ok: true };
    },
  });
  const noop = () => {};
  const context = vm.createContext({
    $, window: { pywebview: { api } }, console: { log: noop, warn: noop },
    queue, failedTracks: failed, stagedState: { items: staged }, stagedKind: '', queueSearch: '',
    dlDecideAll: false, DL_DECIDE_STEP: 3, dlRetrying: new Map(),
    dlJobRows: '', stagedState: { items: staged }, dlFailCache: null, dlSaid: null, dlSkippedOpen: false, dlStarting: false, dlAgain: false, dlStopping: false, providerPickerResolve: null, dismissDownloadToast: () => {}, downloadToastMuted: false, resetQueueDuration: () => {}, scheduleDownloadsReload: () => {}, historyTab: 'downloads', historyAny: false, historyLoaded: true,
    historyError: '', historyItems: [], linkHistory: [], queueStats: {}, queueStartTime: null,
    queueDurationInterval: 1, setTimeout, clearTimeout, setInterval: () => 1, clearInterval: () => {}, queueDockDismissed: false, isDownloading: false,
    KIND_META: {},
    buildConfig: () => ({}),
    chooseProviderForBatch: async () => { calls.push(['pick']); return config; },
    askConfirm: async () => { calls.push(['confirm']); return confirm; },
    apiSafe: async (p) => p,
    isYouTubeLink: () => false,
    renderQueue: noop, renderDecide: noop, loadStaged: noop, loadFailedTracks: noop, setStatus: noop,
    showToast: noop, logMessage: noop, updateQueueDuration: noop,
    updateQueueItem: (i, status) => { context.queue[i].status = status; },
    escHtml: (s) => String(s),
  });
  const source = appSource();
  for (const name of [
    'dlHeader', 'dlSplit', 'dlMatches', 'dlLiveId', 'dlMatcher', 'dlExactKey', 'dlFailures',
    'dlAllFailures', 'dlShownFailures', 'dlRetryingKeys', 'dlStagedRunning', 'dlBusy', 'dlAnnounce', 'announceDownloads',
    'dlSearchCount', 'visibleStaged', 'downloadsPageOpenFn', 'updateDownloadsHeader', 'syncDownloadsPage',
    'renderSkipped', 'dlSetHTML', 'dropLiveFailures', 'dlForgetFailure', 'retryFailures', 'skipFailures',
    'skipShownFailures', 'dlClearable', 'clearFinished', 'removeQueued', 'retryFailedTracks',
    'restoreDownloadQueue', 'dlSettleLost', 'dlAfterStop', 'startDownloadQueue', 'loadHistory', 'addToQueue',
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
  assert.deepEqual(p.called('clear_failed_tracks')[0][1], ['id:a|']);
});

test('Skip all asks before removing more than is on screen', async () => {
  const failed = ['a', 'b', 'c', 'd'].map((id) => gone(id));
  const no = page({ failed, confirm: false });
  await no.run('skipShownFailures()');
  assert.deepEqual(no.calls, [['confirm']]);
  const yes = page({ failed: failed.slice(0, 2) });
  await yes.run('skipShownFailures()');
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

test('Remove everything queued takes only what is waiting here', async () => {
  const p = page(everything());
  await p.run('removeQueued()');
  assert.deepEqual(p.queue().map((q) => q.id), ['done', 'skipped', 'error', 'active', 'jobbed']);
  assert.deepEqual(p.called('clear_staged_queue')[0].slice(1), ['pending']);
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
