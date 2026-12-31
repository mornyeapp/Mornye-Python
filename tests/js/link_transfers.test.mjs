// Settings › Mornye Link's transfer list (js/now-playing.js) and the phone
// entries of the menus (js/connect.js).
import test from 'node:test';
import assert from 'node:assert/strict';
import { pick, source } from './load.mjs';

const escHtml = (s) => String(s ?? '').replace(/[&<>"]/g, (c) => `&#${c.charCodeAt(0)};`);
const consts = () => {
  const script = source('js/now-playing.js');
  const from = script.indexOf('const LINK_TRANSFER_REASONS');
  return script.slice(from, script.indexOf('// What one row says'));
};
const names = ['linkTransferView', 'linkTransferButton', 'linkTransferRow', 'updateLinkTransfer'];
const load = (globals = {}) => {
  // pick() takes functions only; the two tables are read from the source.
  const tables = new Function(`${consts()}; return { LINK_TRANSFER_REASONS, LINK_TRANSFER_STATES };`)();
  return pick(names, { escHtml, ...tables, ...globals });
};
const running = {
  transferId: 'ab', direction: 'incoming', deviceName: 'Pixel', title: 'Alpha', state: 'running',
  total: 4, index: 1, received: 50, size: 100, skipped: [], failed: [],
};

test('a row says who, which song, where it is and how far', () => {
  const view = load().linkTransferView(running);
  assert.equal(view.title, 'From Pixel · Alpha');
  assert.equal(view.detail, 'Copying · song 2 of 4');
  assert.equal(view.value, 1.5 / 4);
  assert.equal(view.button, 'Stop');
});

test('reasons read as words, and Retry only where the host says', () => {
  const { linkTransferView } = load();
  const failed = { ...running, state: 'failed', reason: 'no_space', failed: [1] };
  assert.equal(linkTransferView(failed).detail, 'Failed: no space left · song 1 of 4 · 1 failed');
  assert.equal(linkTransferView(failed).button, '');
  assert.equal(linkTransferView({ ...failed, retry: [1] }).button, 'Retry');
  assert.match(linkTransferView({ ...running, waiting: true }).detail, /^Waiting for the phone/);
  assert.match(linkTransferView({ ...failed, reason: '<b>' }).detail, /something went wrong/);
});

test('hostile titles and names reach the page as text', () => {
  const html = load().linkTransferRow({
    ...running, transferId: '"><img>', title: '<img src=x onerror=1>', deviceName: '"><script>',
  });
  assert.ok(!html.includes('<img') && !html.includes('<script'));
});

test('progress changes one row in place and leaves its button alone', () => {
  const parts = {
    '.link-device-dot': { classList: { toggle() {} } },
    '[data-part="title"]': {}, '[data-part="detail"]': {}, progress: {},
    '[data-part="button"]': { dataset: { button: 'Stop' }, innerHTML: 'untouched' },
  };
  const row = { dataset: { row: 'ab' }, querySelector: (s) => parts[s] };
  let reloads = 0;
  const box = { querySelectorAll: () => [row] };
  const { updateLinkTransfer } = load({ $: () => box, loadLinkTransferStatus: () => { reloads += 1; } });
  updateLinkTransfer({ ...running, title: '<b>' });
  assert.equal(parts['[data-part="title"]'].textContent, 'From Pixel · <b>');
  assert.equal(parts.progress.value, 1.5 / 4);
  assert.equal(parts['[data-part="button"]'].innerHTML, 'untouched');
  assert.equal(reloads, 0);
  updateLinkTransfer({ ...running, transferId: 'cd' });
  updateLinkTransfer(null);
  assert.equal(reloads, 2);
});

const menu = (devices, api) => pick(['linkSendItems', 'linkSendPaths'], {
  connect: { devices }, window: { pywebview: { api } }, apiSafe: async (p) => p,
  toastMgr: { error() {}, success() {} },
});
const phone = { id: 'phone:p1', name: 'Pixel', kind: 'phone' };
const songs = [{ path: '/a.flac' }, { path: 'phone://link-phone-1/x.flac' }];

test('menu entries are there only while a phone is connected', () => {
  const api = { link_send_tracks() {}, link_save_phone_songs() {} };
  assert.equal(menu([{ kind: 'window' }], api).linkSendItems(songs).length, 0);
  assert.equal(menu([phone], {}).linkSendItems(songs).length, 0);
  assert.deepEqual([...menu([phone], api).linkSendItems(songs)].map((i) => i.label),
    ['Send to Pixel', 'Save to this computer']);
});

test('each entry passes its own songs, and the id as Connect gives it', async () => {
  const calls = [];
  const api = {
    link_send_tracks: (...a) => { calls.push(['send', a[0], [...a[1]]]); return { offered: 1 }; },
    link_save_phone_songs: (a) => { calls.push(['save', [...a]]); return { saving: 1 }; },
  };
  for (const item of menu([phone], api).linkSendItems(songs)) await item.action();
  assert.deepEqual(calls, [['send', 'phone:p1', ['/a.flac']], ['save', [songs[1].path]]]);
});

test('saving says what it left out', async () => {
  const said = [];
  const { linkSendItems } = pick(['linkSendItems', 'linkSendPaths'], {
    connect: { devices: [phone] },
    window: { pywebview: { api: { link_send_tracks() {}, link_save_phone_songs: () => ({ saving: 1, left: 2 }) } } },
    apiSafe: async (p) => p,
    toastMgr: { error() {}, success: (text) => said.push(text) },
  });
  await linkSendItems([songs[1]])[0].action();
  assert.match(said[0], /^Saving 1 song to this computer\. 2 left out: /);
});

test('a refusal by this computer reads as one', () => {
  const view = load().linkTransferView({ ...running, state: 'failed', reason: 'host_forbidden' });
  assert.match(view.detail, /this computer does not allow that phone to copy songs/);
});
