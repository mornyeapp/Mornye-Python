// "Turn off the player" (Settings › App, js/player.js): nothing on the page
// starts playback, and what was playing is closed.
import test from 'node:test';
import assert from 'node:assert/strict';
import vm from 'node:vm';
import { pick, source } from './load.mjs';

const off = () => true;
const never = (name) => () => { throw new Error(`${name} was reached`); };

test('startPlayback and loadPlayerTrack refuse', async () => {
  const { startPlayback } = pick(['startPlayback'], { playerOff: off, playerKeepQueue: never('the queue') });
  startPlayback([{ path: '/m/a.flac' }], 0);
  const { loadPlayerTrack } = pick(['loadPlayerTrack'], {
    playerOff: off, playerQueue: [{ path: '/m/a.flac' }], listenFinish: never('the load'),
  });
  await loadPlayerTrack(0);
});

test('menus offer nothing that plays, and no stray separator', () => {
  const items = [
    { label: 'Play Next', play: true }, '-', { label: 'Add to Playlist' }, '-',
    { label: 'Play', play: true }, '-', { label: 'Share' }, '-', { label: 'Add to Queue', play: true },
  ];
  const shown = (playerOff) => [...pick(['playerMenuItems'], { playerOff }).playerMenuItems(items)]
    .map((i) => i.label || i);
  assert.deepEqual(shown(off), ['Add to Playlist', '-', 'Share']);
  assert.equal(shown(() => false).length, items.length);
});

test('the palette offers no player command', () => {
  const palette = source('palette.js');
  for (const name of ['Play / pause', 'Open Now Playing']) {
    const line = palette.split('\n').find((l) => l.includes(`['${name}'`));
    assert.match(line, /\(\) => !window\.playerOff\(\)\]/, name);
  }
});

test('a click on a song row opens its menu instead of playing it', () => {
  const opened = [];
  const track = { path: '/m/a.flac' };
  const { libRowClick } = pick(['libRowClick'], {
    playerOff: off, lib: { view: [track], tab: 'songs' }, playFromLibrary: never('playback'),
    trackMenuItems: (t) => [t], openActionMenu: (row, items, title, at) => opened.push([row, items[0], at.x]),
  });
  libRowClick({ stopPropagation() {}, clientX: 5, clientY: 6 }, { dataset: { i: '0' } });
  assert.equal(opened.length, 1);
  assert.equal(opened[0][1], track);
  assert.equal(opened[0][2], 5);
});

test('switching it on while something plays leaves the other device and closes the player', () => {
  const did = [];
  const classes = new Set();
  const spy = (name) => () => did.push(name);
  const store = new Map();
  const { setPlayerOff } = pick(['playerOff', 'setPlayerOff', 'playerStop'], {
    playerOff: undefined, PLAYER_OFF_KEY: 'mornye-player-off',
    document: { documentElement: { classList: {
      contains: (c) => classes.has(c), toggle: (c, on) => (on ? classes.add(c) : classes.delete(c)),
    } } },
    localStorage: { setItem: (k, v) => store.set(k, v), removeItem: (k) => store.delete(k) },
    playerEngine: { kind: 'cast' }, playerIndex: 0,
    ...Object.fromEntries(['resumeSave', 'listenFinish', 'stopCasting', 'connectLeaveRemote', 'closePlayer',
      'sleepCancel', 'closeNowPlaying', 'closePlayerStats', 'closeConnectPanel', 'sideHide',
      'playerShowIdle', 'playerMediaSessionActive'].map((n) => [n, spy(n)])),
  });
  setPlayerOff(true);
  assert.deepEqual(did.slice(0, 4), ['resumeSave', 'listenFinish', 'stopCasting', 'closePlayer']);
  assert.ok(classes.has('player-off') && store.has('mornye-player-off'));
  did.length = 0;
  setPlayerOff(true);
  assert.deepEqual(did, [], 'no change, nothing to do');
  setPlayerOff(false);
  assert.ok(!did.includes('closePlayer') && !classes.size && !store.size);
});

test('a Home section taken off the layout leaves the page at once', () => {
  const section = (sec) => {
    const el = { dataset: { sec }, style: {}, off: false };
    el.classList = { toggle: (c, on) => { if (c === 'm-home-off') el.off = on; } };
    return el;
  };
  const els = { recentlyPlayed: section('recentlyPlayed'), recommended: section('recommended') };
  const nothing = () => {};
  const { drawPersonalHome } = pick(['drawPersonalHome'], {
    $: () => ({ classList: { add: nothing }, querySelectorAll: () => Object.values(els) }),
    personalHome: { layout: [{ id: 'recommended' }], order: ['recommended'] },
    homeSectionEl: (id) => els[id], drawHomeHead: nothing, renderRewindHomeCard: nothing,
    rescueRecentSongs: nothing, drawHomeSection: nothing, renderListenHome: nothing,
  });
  drawPersonalHome();
  assert.equal(els.recentlyPlayed.off, true);
  assert.equal(els.recommended.off, false);
});

test('a command from another device and a media key are refused', async () => {
  const { connectRun } = pick(['connectRun'], { playerOff: off, playerEngine: {}, playerLog: never('the command') });
  await connectRun('play');
  const { playerMediaAction } = pick(['playerMediaAction'], {
    playerOff: off, playerMediaHandlers: never('the key'),
  });
  assert.equal(playerMediaAction('play', 'key'), false);
});

test('saving what was loaded registers nothing again; a change does', () => {
  for (const loaded of [false, true]) {
    const did = [];
    const ctx = vm.createContext({
      window: {}, $: () => null, storedSettings: {}, lib: { items: [] }, setPlayerOff() {},
      pendingSettings: new Set(), rejectedSettings: new Set(), settingsWaiters: [], releaseSettings() {},
      readSettings: () => ({ player_off: loaded }),
      playerSetupEngine() {}, renderPersonalHome() {}, connectReregister: () => did.push('again'),
    });
    const player = source('js/player.js');
    const from = player.indexOf('let playerOffSavedAs');
    const to = player.indexOf('\n};\n', player.indexOf('window.app_player_off')) + 4;
    const baseline = /^function initSettingsBaseline\(\)[\s\S]*?\n}\n/m.exec(source('js/settings-save.js'))[0];
    vm.runInContext(`var settingsLoaded, settingsLoadFailed;\n${player.slice(from, to)}\n${baseline}\ninitSettingsBaseline();`, ctx);
    ctx.window.app_player_off(loaded);
    assert.deepEqual(did, [], `loaded ${loaded}`);
    ctx.window.app_player_off(!loaded);
    assert.deepEqual(did, ['again']);
  }
});

test('a change while the page is registering registers once more after it', async () => {
  const calls = [];
  let answer;
  const connect = { ready: false, starting: false, again: false, id: '' };
  const fns = pick(['connectInit', 'connectReregister'], {
    connect, connectApi: () => ({
      connect_register: () => { calls.push('register'); return new Promise((r) => { answer = r; }); },
      connect_unregister: async () => { calls.push('unregister'); },
    }),
    sessionStorage: { getItem: () => 'tab', setItem() {} }, localStorage: { getItem: () => '' },
    CONNECT_ID_KEY: 'id', CONNECT_NAME_KEY: 'name', CONNECT_HEARTBEAT_MS: 1, connectBeat() {},
    navigator: { userAgent: '' }, connectDefaultName: () => 'Tab', connectDevices() {}, connectSchedule() {},
    setInterval: () => 1, clearInterval() {}, clearTimeout() {}, playerIndex: -1, console,
  });
  const tick = () => new Promise((r) => setImmediate(r));
  const done = { status: 'ok', device: { name: 'Tab', kind: 'browser' } };
  const first = fns.connectInit();
  await fns.connectReregister();
  await fns.connectReregister();
  answer(done);
  await first;
  await tick();
  answer(done);
  await tick();
  assert.deepEqual(calls, ['register', 'unregister', 'register']);
  assert.ok(connect.ready && !connect.again);
});

test('the song menu pins no genre or folder, but still unpins', () => {
  const nothing = () => [];
  const menu = (playerOff, pinned) => {
    const items = pick(['trackMenuItems'], {
      playerOff: () => playerOff, window: {}, libTrackFor: (t) => t, libTrackMissing: () => false,
      isPlayerFavorite: () => false, artistNames: () => [], linkSendItems: nothing, deviceCopyItems: nothing,
      homeFolderOf: () => '/m', homeGenreKey: (g) => g, libTagsEditable: () => false,
      homePinMenuItem: (pin) => ({ label: pinned === pin.kind ? 'Unpin from Home' : 'Pin to Home' }),
    }).trackMenuItems({ path: '/m/a.flac', genre: 'Rock' });
    const pin = items.find((i) => i.label === 'Pin to Home');
    return pin ? [...pin.submenu()].map((i) => i.label) : [];
  };
  assert.deepEqual(menu(false, ''), ['Genre: Rock', 'Folder: m']);
  assert.deepEqual(menu(true, ''), []);
  assert.deepEqual(menu(true, 'folder'), ['Unpin Folder: m']);
});
