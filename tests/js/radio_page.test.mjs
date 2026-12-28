// The Radio page (js/radio.js): what its title states, the order of its
// lists, the rows' "…" menus, failures with Retry, and redraws that keep
// the focus and what was typed.
import test from 'node:test';
import assert from 'node:assert/strict';
import vm from 'node:vm';
import { page, tick, deferred } from './fake_page.mjs';
import { source } from './load.mjs';

const plain = (v) => JSON.parse(JSON.stringify(v));

function radio(api = {}, status = {}) {
  const p = page([], {
    plural: (n, word) => `${n} ${word}${n === 1 ? '' : 's'}`,
    playerEngine: { addEventListener() {}, currentTime: 0, duration: NaN },
    playerQueue: [], playerIndex: 0,
    pywebview: undefined,
  });
  p.ctx.addEventListener = () => {};
  p.document.addEventListener = () => {};
  vm.runInContext(source('js/radio.js'), p.ctx);
  p.ctx.pywebview = { api };
  p.spoken = vm.runInContext('spoken', p.ctx);
  p.spoken.status = { enabled: true, stations: [], podcasts: [], new_episodes: [], books: [], audiobook_folders: [], radio_country: '', ...status };
  p.body = () => p.$('radio-body').innerHTML;
  p.call = (code) => vm.runInContext(code, p.ctx);
  return p;
}

test('the title states what is there, and is Radio when nothing is', () => {
  const p = radio();
  const head = (tab, status) => p.ctx.radioHeading(tab, status);
  for (const tab of ['stations', 'podcasts', 'books']) assert.equal(head(tab, {}), 'Radio');
  assert.equal(head('stations', { stations: Array(6).fill({}) }), '6 stations saved');
  assert.equal(head('podcasts', { new_episodes: Array(3).fill({}), podcasts: [{}] }), '3 new episodes');
  assert.equal(head('podcasts', { new_episodes: Array(12).fill({}) }), '12+ new episodes');
  assert.equal(head('podcasts', { podcasts: [{}, {}] }), '2 podcasts followed');
  const books = [{ duration_s: 100, progress: {} }, { duration_s: 9000, progress: { position: 60 } },
    { duration_s: 100, progress: { position: 90 } }];
  assert.equal(head('books', { books }), '3 audiobooks, 1 in progress');
});

test('how much is left of a book counts the parts already heard', () => {
  const p = radio();
  const book = { duration_s: 3000, progress: { part: 1, position: 280 } };
  assert.equal(p.ctx.bookTimeLeft(book), null);
  assert.equal(p.ctx.bookState(book), 'In progress');
  const parts = [{ duration_s: 2000 }, { duration_s: 1000 }];
  assert.equal(p.ctx.bookState(book, parts), '12 min left');
  assert.equal(p.ctx.bookState({ ...book, progress: { part: 1, position: 990 } }, parts), 'Finished');
  assert.equal(p.ctx.spokenLeft(3900), '1 h 5 min left');
});

test('books in progress come first, read with their parts when needed', async () => {
  const b = (id, progress) => ({ id, title: id, author: '', duration_s: 3000, cover_path: '', progress });
  const p = radio({
    audiobook_book: async (id) => ({ status: 'ok', book: { id, parts: [{ duration_s: 2000 }, { duration_s: 1000 }] } }),
  }, { books: [b('new', {}), b('older', { position: 90, updated_ms: 1 }), b('latest', { part: 1, position: 280, updated_ms: 2 })] });
  p.call("spoken.tab = 'books'; renderRadio()");
  await tick();
  const order = [...p.body().matchAll(/data-book-open="(\w+)"/g)].map((m) => m[1]);
  assert.deepEqual(order, ['latest', 'older', 'new']);
  assert.match(p.body(), /12 min left/);
});

test('a half-heard episode comes first and still plays its own place in the feed', () => {
  const started = [];
  const p = radio({});
  p.ctx.startPlayback = (items, i) => started.push(items[i].title);
  p.spoken.tab = 'podcasts';
  p.spoken.show = { id: 's', title: 'Show', episodes: [
    { key: 'a', url: 'u1', title: 'Newest', duration_s: 600, progress: {} },
    { key: 'b', url: 'u2', title: 'Half <heard>', duration_s: 600, progress: { position: 300 } },
  ] };
  p.call('renderRadio()');
  const rows = [...p.body().matchAll(/data-episode-play="show:(\w)"/g)].map((m) => m[1]);
  assert.deepEqual(rows, ['b', 'a']);
  assert.doesNotMatch(p.body(), /<heard>/);
  p.ctx.playEpisode('show', 1);
  assert.deepEqual(started, ['Half <heard>']);
});

test('the row menus keep every secondary action', () => {
  const p = radio({}, { stations: [{ url: 'u', name: 'One' }] });
  const labels = (menu) => plain(p.ctx.radioMenuItems(menu)).filter((x) => x !== '-').map((x) => x.label);
  assert.deepEqual(labels('station|saved|u'), ['Play', 'Remove from saved']);
  p.spoken.stationResults = [{ url: 'other', name: 'Two' }];
  assert.deepEqual(labels('station|results|other'), ['Play', 'Save station']);
  p.spoken.show = { auto_download: false, episodes: [{ key: 'k', progress: { played: true } }] };
  assert.deepEqual(labels('show'), ['Check for new episodes', 'Turn auto-download on', 'Unfollow']);
  assert.deepEqual(labels('episode|show|k'), ['Play', 'Mark as unplayed']);
  p.spoken.book = { bookmarks: [{ id: 'm' }] };
  assert.deepEqual(labels('book'), ['Start over']);
  assert.deepEqual(labels('mark|m'), ['Play from here', 'Remove bookmark']);
  assert.deepEqual(labels('folder|0'), ['Remove folder']);
});

test('a station list that fails offers Retry, which asks again', async () => {
  let calls = 0;
  const p = radio({
    radio_top: async () => (++calls === 1
      ? { status: 'error', error: 'Directory is down' }
      : { status: 'ok', stations: [{ url: 'u', name: 'Back again' }] }),
  });
  p.call('renderRadio()');
  await tick();
  assert.match(p.body(), /Directory is down[\s\S]*data-rd-retry="popular:"/);
  await p.ctx.radioRetry('popular:');
  await tick();
  assert.match(p.body(), /Back again/);
  assert.doesNotMatch(p.body(), /Directory is down/);
});

test('a slow search does not replace the newer one, and a failed one says so', async () => {
  const slow = deferred();
  const p = radio({
    radio_top: async () => ({ status: 'ok', stations: [] }),
    radio_search: async (q) => (q === 'old' ? slow.promise : { status: 'error', error: 'No network' }),
  });
  p.spoken.stationQuery = 'old';
  const first = p.ctx.runStationSearch();
  p.spoken.stationQuery = 'new';
  await p.ctx.runStationSearch();
  slow.resolve({ status: 'ok', stations: [{ url: 'u', name: 'Stale' }] });
  await first;
  assert.match(p.body(), /No network[\s\S]*data-rd-retry="stations"/);
  assert.doesNotMatch(p.body(), /Stale/);
});

test('a status that cannot be read is an error with Retry', async () => {
  const p = radio({ spoken_status: async () => ({ status: 'error', error: 'Server gone' }) });
  p.spoken.status = null;
  await p.ctx.initRadioView();
  assert.match(p.body(), /Server gone[\s\S]*data-rd-retry="status"/);
});

test('a redraw keeps the focus and what was typed', () => {
  const p = radio();
  const box = p.$('radio-body');
  const input = p.$('radio-station-q');
  let rows = [];
  const row = (k) => p.element(k);
  const make = (keys) => keys.map((k) => Object.assign(row(k), { dataset: { k } }));
  box.querySelectorAll = (sel) => (sel === 'input[id]' ? [input] : sel === '[data-k]' ? rows : []);
  box.contains = (el) => el === input || rows.includes(el);
  const paint = (next) => {
    const after = make(next);
    Object.defineProperty(box, 'innerHTML', { configurable: true, set: () => { rows = after; input.value = ''; }, get: () => '' });
    p.ctx.radioPaint('x');
  };
  rows = make(['a', 'b', 'c']);
  p.document.activeElement = rows[1];
  input.value = 'jaz';
  paint(['a', 'b', 'c']);
  assert.equal(p.document.activeElement, rows[1]);
  assert.equal(input.value, 'jaz');
  // The focused row was removed: the one that took its place.
  paint(['a', 'c']);
  assert.equal(p.document.activeElement.dataset.k, 'c');
});

test('unfollow asks first and names only what is lost', async () => {
  const asked = [];
  const gone = [];
  let episodes;
  let answer = false;
  const p = radio({
    podcast_show: async () => ({ status: 'ok', show: { id: 's', title: 'Show', episodes } }),
    podcast_unfollow: async (id) => { gone.push(id); return { status: 'ok' }; },
    spoken_status: async () => ({ status: 'ok' }),
  });
  p.ctx.askConfirm = async (message, options) => { asked.push([message, options.title]); return answer; };
  p.spoken.tab = 'podcasts';
  p.spoken.show = { id: 's', title: 'Show', episodes: [] };
  episodes = [{ local_path: '/a', progress: { position: 10 } }, { local_path: '/b', progress: {} }];
  await p.ctx.unfollowOpenShow();
  assert.deepEqual(asked.pop(), ['2 downloaded episodes are deleted from this computer. Your listening positions are forgotten.', 'Unfollow Show?']);
  assert.deepEqual(gone, []);
  episodes = [{ local_path: '', progress: { played: true } }];
  await p.ctx.unfollowOpenShow();
  assert.equal(asked.pop()[0], 'Your listening positions are forgotten.');
  episodes = [{ progress: {} }];
  answer = true;
  await p.ctx.unfollowOpenShow();
  assert.equal(asked.pop()[0], 'Its new episodes stop appearing.');
  assert.deepEqual(gone, ['s']);
});

test('a new episode played from Home starts where it was left', async () => {
  const started = [];
  const p = radio({
    spoken_status: async () => ({ status: 'ok', new_episodes: [
      { key: 'other', url: 'u0', title: 'Other', progress: {} },
      { key: 'k', url: 'u1', local_path: '/e.mp3', title: 'Half', duration_s: 600, progress: { position: 300 } },
    ] }),
  });
  p.ctx.startPlayback = (items, i) => started.push(items[i]);
  await p.ctx.playNewEpisode('k');
  assert.equal(started[0].path, '/e.mp3');
  p.ctx.spokenArm(started[0]);
  assert.deepEqual(plain(p.spoken.pendingSeek), { path: '/e.mp3', position: 300 });
});

test('Home plays its new episodes through that', () => {
  assert.match(source('js/home.js'), /data-home-episode[\s\S]{0,300}playNewEpisode\(/);
});
