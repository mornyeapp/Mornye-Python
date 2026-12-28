// Radio playback and navigation (js/radio.js with the real loadPlayerTrack
// and switchView): where an episode or a book is resumed and saved, and
// what late answers, menus and Back may not do.
import test from 'node:test';
import assert from 'node:assert/strict';
import vm from 'node:vm';
import { page, tick, deferred } from './fake_page.mjs';
import { source } from './load.mjs';

const plain = (v) => JSON.parse(JSON.stringify(v));

function cut(file, name) {
  const code = source(file);
  const at = new RegExp(`^(?:async )?function ${name}\\(`, 'm').exec(code).index;
  return code.slice(at, code.indexOf('\n}\n', at) + 2);
}

// An engine whose pause() tells its listeners at once, as the native one does.
function engine() {
  const on = {};
  const e = {
    kind: 'browser', currentTime: 0, duration: NaN, paused: true, src: '',
    addEventListener: (type, fn) => (on[type] ||= []).push(fn),
    emit: (type) => (on[type] || []).forEach((fn) => fn()),
    load(src) { e.src = src; e.currentTime = 0; e.duration = NaN; },
    async play() { e.paused = false; e.emit('play'); },
    pause() { if (!e.paused) { e.paused = true; e.emit('pause'); } },
    // The file opened.
    opened(duration = 600) { e.duration = duration; e.emit('loadedmetadata'); },
  };
  return e;
}

function rig(api = {}, status = {}) {
  const saved = [];
  const toasts = [];
  const audio = engine();
  let click;
  const p = page([], {
    plural: (n, word) => `${n} ${word}${n === 1 ? '' : 's'}`,
    playerEngine: audio, playerQueue: [], playerIndex: -1, playerOrder: [], playerPos: 0, playerToken: 0,
    playerWhy: 'x', connect: {}, castStartAt: 0, listenState: null, playerSourceQuality: '', playerRemote: {},
    listenFinish() {}, listenNew: () => ({}), listenAdvance() {}, playerLog() {}, playerBecause() {},
    playerBuildOrder() {}, markPlayingRow() {}, setPlayerArtwork() {}, displayArtists: (a) => a,
    marqueeFit() {}, playerAbReset() {}, playerNativePreferred: () => false, playerUseEngineFor: () => false,
    playerShowQuality() {}, fillNowPlaying() {}, playerMediaMetadata() {}, playerUpcomingPath: () => '', playerRefreshNext() {},
    Element: class Element {},
    toastMgr: { error: (m) => toasts.push(m), success: (m) => toasts.push(m), info: (m) => toasts.push(m), warning() {} },
    performance, stopLinkPolling() {}, placeQueueDock() {}, renderQueue() {}, syncLibraryNav() {},
    openActionMenu() {},
  });
  p.ctx.addEventListener = () => {};
  p.document.addEventListener = (type, fn) => { if (type === 'click') click = fn; };
  vm.runInContext(source('js/radio.js'), p.ctx);
  vm.runInContext(cut('js/now-playing.js', 'loadPlayerTrack'), p.ctx);
  p.ctx.startPlayback = (items, i) => {
    p.ctx.playerQueue = items;
    p.ctx.playerIndex = -1;
    return p.ctx.loadPlayerTrack(i);
  };
  p.ctx.playerToggle = () => (audio.paused ? audio.play() : audio.pause());
  p.ctx.pywebview = {
    api: {
      prepare_playback: async (path) => ({ status: 'ok', path }),
      spoken_save_progress: async (key, position) => {
        saved.push([key, position]);
        return { status: 'ok', progress: { position, updated_ms: 5 } };
      },
      ...api,
    },
  };
  p.spoken = vm.runInContext('spoken', p.ctx);
  p.spoken.status = { enabled: true, stations: [], podcasts: [], new_episodes: [], books: [], audiobook_folders: [], radio_country: '', ...status };
  p.$('view-radio').classList.add('active');
  p.audio = audio;
  p.saved = saved;
  p.toasts = toasts;
  p.body = () => p.$('radio-body').innerHTML;
  p.click = (name, value) => {
    const target = Object.assign(new p.ctx.Element(), {
      dataset: { [name]: value, k: value },
      closest(sel) {
        const attr = `[data-${name.replace(/[A-Z]/g, (c) => `-${c.toLowerCase()}`)}]`;
        return sel === '#view-radio' || sel === attr ? target : null;
      },
    });
    click({ target });
  };
  return p;
}

const episode = (n, extra = {}) => ({ key: `podcast:s:${n}`, url: `http://x/${n}.mp3`, title: `E${n}`, duration_s: 600, progress: {}, ...extra });
const showOf = (episodes, extra = {}) => ({ id: 's', title: 'Show', episodes, ...extra });

async function playing(p, show) {
  p.spoken.tab = 'podcasts';
  p.spoken.show = show;
  p.click('episodePlay', `show:${show.episodes[0].key}`);
  await tick();
  p.audio.opened();
}

test('an episode played again on the same page starts where it was just left', async () => {
  const p = rig();
  await playing(p, showOf([episode(1), episode(2)]));
  p.audio.currentTime = 100;
  p.click('episodePlay', 'show:podcast:s:2');
  await tick(); p.audio.opened();
  assert.equal(p.audio.currentTime, 0);
  p.audio.currentTime = 7;
  p.click('episodePlay', 'show:podcast:s:1');
  await tick(); p.audio.opened();
  assert.equal(p.audio.currentTime, 100);
  p.spoken.tab = 'podcasts';
  p.ctx.renderRadio();
  assert.match(p.body(), /8 min left/);
});

test('what was left of one item is never saved under the next', async () => {
  const p = rig();
  await playing(p, showOf([episode(1), episode(2)]));
  p.audio.currentTime = 100;
  p.click('episodePlay', 'show:podcast:s:2');
  await tick();
  p.audio.emit('pause');
  p.audio.emit('timeupdate');
  assert.deepEqual(p.saved, [['podcast:s:1', 100]]);
  // A queue of songs takes its place: nothing of theirs is an episode's.
  p.audio.opened();
  p.audio.currentTime = 30;
  p.saved.length = 0;
  await p.ctx.startPlayback([{ path: '/song.flac', title: 'Song' }], 0);
  p.audio.currentTime = 55;
  p.audio.opened();
  p.audio.pause();
  assert.deepEqual(p.saved, [['podcast:s:2', 30]]);
  assert.equal(p.spoken.pendingSeek, null);
});

test('a half-heard downloaded episode reached through the queue resumes', async () => {
  const p = rig();
  const show = showOf([episode(1), episode(2, { local_path: '/e2.mp3', progress: { position: 120 } })]);
  await playing(p, show);
  p.audio.currentTime = 599;
  await p.ctx.loadPlayerTrack(1);
  p.audio.opened();
  assert.equal(p.audio.currentTime, 120);
});

test('a chapter or Start over goes where asked, not where the book was left', async () => {
  const p = rig();
  const book = { id: 'b', title: 'B', author: '', duration_s: 300, progress: { part: 0, position: 90 }, parts: [{ path: '/1.mp3', title: '1', duration_s: 300 }] };
  p.ctx.playBook(book, 0, 0);
  await tick(); p.audio.opened(300);
  assert.equal(p.audio.currentTime, 0);
  p.ctx.playBook(book, 0, 40);
  await tick(); p.audio.opened(300);
  assert.equal(p.audio.currentTime, 40);
});

test('a click on the row already playing pauses it, and does not start over', async () => {
  const p = rig();
  await playing(p, showOf([episode(1)]));
  p.audio.currentTime = 50;
  p.click('episodePlay', 'show:podcast:s:1');
  assert.equal(p.audio.paused, true);
  assert.equal(p.audio.currentTime, 50);
  p.click('episodePlay', 'show:podcast:s:1');
  assert.equal(p.audio.paused, false);
});

test('a row menu acts on its item even after the list changed', async () => {
  const marked = [];
  const p = rig({ spoken_mark_played: async (key) => { marked.push(key); return { status: 'ok', progress: { played: true } }; } });
  p.spoken.tab = 'podcasts';
  p.spoken.show = showOf([episode(1), episode(2)]);
  const items = p.ctx.radioMenuItems('episode|show|podcast:s:2');
  p.spoken.show = showOf([episode(3), episode(1), episode(2)]);
  await items[1].action();
  assert.deepEqual(marked, ['podcast:s:2']);

  p.spoken.status.stations = [{ url: 'u|1', name: 'One' }, { url: 'u2', name: 'Two' }];
  assert.equal(p.ctx.radioMenuItems('station|saved|u2').length, 2);
  const removed = [];
  p.ctx.pywebview.api.radio_remove = async (url) => { removed.push(url); return { status: 'ok', stations: [] }; };
  const menu = p.ctx.radioMenuItems('station|saved|u|1');
  p.spoken.status.stations.unshift({ url: 'u3', name: 'Three' });
  await menu[1].action();
  assert.deepEqual(removed, ['u|1']);
});

test('pasting a feed address during a search ends the search', async () => {
  const slow = deferred();
  const p = rig({ podcast_search: () => slow.promise, podcast_follow: async () => ({ status: 'error', error: 'no' }) });
  p.spoken.tab = 'podcasts';
  p.$('radio-podcast-q').value = 'news';
  p.ctx.searchPodcasts();
  assert.match(p.body(), /Searching/);
  p.$('radio-podcast-q').value = 'http://x/feed';
  await p.ctx.searchPodcasts();
  slow.resolve({ status: 'ok', results: [] });
  await tick();
  assert.doesNotMatch(p.body(), /Searching/);
});

test('a late answer neither shows the wrong show nor brings the user back', async () => {
  const slow = deferred();
  const moved = [];
  const p = rig({
    podcast_show: async (id) => (id === 'slow' ? slow.promise : { status: 'ok', show: { id, title: id, episodes: [] } }),
    podcast_refresh: async () => ({ status: 'ok' }),
    spoken_status: async () => ({ status: 'ok', enabled: true, stations: [], podcasts: [], new_episodes: [], books: [], audiobook_folders: [] }),
    audiobook_book: () => slow.promise,
  });
  p.ctx.switchView = (name) => moved.push(name);
  p.spoken.tab = 'podcasts';
  const first = p.ctx.openPodcastShow('slow');
  await p.ctx.openPodcastShow('quick');
  slow.resolve({ status: 'ok', show: { id: 'slow', title: 'slow', episodes: [] } });
  await first;
  assert.equal(p.spoken.show.id, 'quick');

  // Refreshing, then leaving the page, then closing the show.
  const refreshed = p.ctx.refreshPodcasts('quick');
  p.ctx.closeRadioPage();
  p.$('view-radio').classList.remove('active');
  await refreshed;
  assert.equal(p.spoken.show, null);
  await p.ctx.openPodcastShow('quick');
  assert.equal(p.spoken.show, null);
  assert.deepEqual(moved, []);
});

test('auto-download off asks, naming the files, then the rows are read again', async () => {
  let downloaded = true;
  const asked = [];
  let answer = false;
  const show = () => showOf([episode(1, { local_path: downloaded ? '/a' : '' })], { auto_download: downloaded });
  const p = rig({
    podcast_show: async () => ({ status: 'ok', show: show() }),
    podcast_set_auto_download: async () => { downloaded = false; return { status: 'ok', keep: 3 }; },
    spoken_status: async () => ({ status: 'error' }),
    podcast_downloads_status: async () => ({ status: 'error' }),
  });
  p.ctx.askConfirm = async (message) => { asked.push(message); return answer; };
  p.spoken.tab = 'podcasts';
  p.spoken.show = show();
  await p.ctx.toggleShowAutoDownload();
  assert.equal(downloaded, true);
  assert.match(asked[0], /1 downloaded episode is deleted/);
  answer = true;
  await p.ctx.toggleShowAutoDownload();
  assert.equal(p.spoken.show.episodes[0].local_path, '');
  assert.doesNotMatch(p.body(), /Downloaded/);
});

test('a show opens at its top and closes back to where the list was', async () => {
  const p = rig({ podcast_show: async () => ({ status: 'ok', show: showOf([]) }) });
  p.spoken.tab = 'podcasts';
  p.$('content').scrollTop = 900;
  await p.ctx.openPodcastShow('s');
  assert.equal(p.$('content').scrollTop, 0);
  p.ctx.closeRadioPage();
  assert.equal(p.$('content').scrollTop, 900);
});

test('with the setting off, neither a link nor Back opens Radio', () => {
  const p = rig({}, { enabled: false });
  const shown = [];
  p.ctx.syncSectionNav = (name) => shown.push(name);
  vm.runInContext(cut('app.js', 'switchView'), p.ctx);
  p.ctx.switchView('radio');
  assert.deepEqual(shown, []);
  vm.runInContext(`var nav = { stack: [{ view: 'home' }, { view: 'radio' }, { view: 'stats' }], at: 2 };`, p.ctx);
  const restored = [];
  p.ctx.navRestore = (place) => { restored.push(place.view); return true; };
  p.ctx.navMarkButtons = () => {};
  vm.runInContext(cut('js/nav-history.js', 'navGo'), p.ctx);
  p.ctx.navGo(-1);
  assert.deepEqual(restored, ['home']);
});

test('the book list says what is left after listening', async () => {
  const p = rig({}, { books: [{ id: 'b', title: 'B', author: '', duration_s: 600, cover_path: '', progress: {} }] });
  p.ctx.playBook({ id: 'b', title: 'B', duration_s: 600, parts: [{ path: '/1.mp3', title: '1', duration_s: 600 }] }, 0, 0);
  await tick(); p.audio.opened();
  p.audio.currentTime = 120;
  p.spoken.tab = 'books';
  p.audio.pause();
  assert.match(p.body(), /8 min left/);
  assert.match(p.ctx.radioHeading('books', p.spoken.status), /1 in progress/);
});

test('a refresh error stays with its show', async () => {
  const p = rig({
    podcast_refresh: async () => ({ status: 'ok', errors: ['A: unreachable'] }),
    podcast_show: async (id) => ({ status: 'ok', show: { id, title: id, episodes: [] } }),
    spoken_status: async () => ({ status: 'error' }),
  });
  p.spoken.tab = 'podcasts';
  p.spoken.show = { id: 'a', title: 'a', episodes: [] };
  await p.ctx.refreshPodcasts('a');
  assert.match(p.body(), /unreachable/);
  p.ctx.closeRadioPage();
  await p.ctx.openPodcastShow('b');
  assert.doesNotMatch(p.body(), /unreachable/);
});

test('a book of unknown length is not Finished', () => {
  const p = rig();
  assert.equal(p.ctx.bookState({ duration_s: 0, progress: { position: 900 } }), 'In progress');
  assert.equal(p.ctx.bookState({ duration_s: 100, progress: { part: 1, position: 90 } }, [{ duration_s: 100 }, { duration_s: 0 }]), 'In progress');
});

test('a book past its first file is read once', async () => {
  let calls = 0;
  const slow = deferred();
  const p = rig({ audiobook_book: () => { calls++; return slow.promise; } },
    { books: [{ id: 'b', title: 'B', author: '', duration_s: 600, cover_path: '', progress: { part: 1, position: 9 } }] });
  p.spoken.tab = 'books';
  p.ctx.renderRadio();
  p.ctx.renderRadio();
  assert.equal(calls, 1);
});

test('marking a downloaded episode played says its download goes', async () => {
  const p = rig({
    spoken_mark_played: async () => ({ status: 'ok', progress: { played: true } }),
    podcast_downloads_status: async () => ({ status: 'ok', delete_played: true }),
    spoken_status: async () => ({ status: 'error' }),
  });
  p.spoken.tab = 'podcasts';
  p.spoken.show = showOf([episode(1, { local_path: '/a' })]);
  await p.ctx.toggleEpisodePlayed('podcast:s:1');
  assert.match(p.toasts.join(), /download will be removed/);
});

test('closing the player keeps the place, and nothing later overwrites it', async () => {
  const p = rig();
  Object.assign(p.ctx, { playerShowIdle() {}, connectSchedule() {}, navigator: {}, playerMediaSessionOn: false });
  vm.runInContext(cut('js/now-playing.js', 'closePlayer'), p.ctx);
  p.audio.clear = () => { p.audio.currentTime = 0; p.audio.hasSource = false; };
  await playing(p, showOf([episode(1)]));
  p.audio.currentTime = 100;
  p.ctx.closePlayer();
  await p.ctx.startPlayback([{ path: '/song.flac', title: 'Song' }], 0);
  assert.deepEqual(p.saved, [['podcast:s:1', 100]]);
});

test('an episode the engine went on from by itself is saved as played to its end', async () => {
  const p = rig();
  await playing(p, showOf([episode(1, { local_path: '/1.mp3' }), episode(2, { local_path: '/2.mp3' })]));
  // libmpv has already opened the next file when the page hears of it.
  p.audio.currentTime = 0;
  p.audio.duration = 50;
  await p.ctx.loadPlayerTrack(1, { advanced: true });
  assert.deepEqual(p.saved, [['podcast:s:1', 600]]);
});
