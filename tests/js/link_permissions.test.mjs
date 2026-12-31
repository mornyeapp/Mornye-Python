// Settings › Mornye Link: what each paired device may do (js/now-playing.js).
import test from 'node:test';
import assert from 'node:assert/strict';
import vm from 'node:vm';
import { pick, source } from './load.mjs';

const NAMES = ['player', 'catalog', 'stream', 'transfers', 'collections', 'settings', 'files'];
const { escHtml } = pick(['escHtml']);

const device = (over = {}) => ({
  deviceId: 'p1', name: 'Pixel', platform: 'android', connected: true,
  permissions: [...NAMES, 'relay'], chosen: [...NAMES, 'relay'], ...over,
});
const without = (...off) => {
  const left = [...NAMES, 'relay'].filter((n) => !off.includes(n));
  return { permissions: left, chosen: left };
};

// #link-devices: counts its redraws and hands out the elements with a data-key.
function fakeBox(document) {
  let html = '';
  let elements = [];
  return {
    writes: 0,
    get innerHTML() { return html; },
    set innerHTML(value) {
      html = value;
      this.writes += 1;
      elements = [...value.matchAll(/data-key="([^"]*)"/g)].map(([, key]) => {
        const el = { dataset: { key }, focus: () => { document.activeElement = el; } };
        return el;
      });
    },
    contains: (el) => elements.includes(el),
    querySelectorAll: () => elements,
  };
}

function page(api = {}) {
  const document = { activeElement: null };
  const box = fakeBox(document);
  const window = { pywebview: { api } };
  const errors = [];
  const rendered = [];
  const ctx = vm.createContext({
    document, escHtml,
    $: () => box,
    linkAgo: () => 'just now',
    linkCall: pick(['linkCall'], { window }).linkCall,
    renderLink: (status) => rendered.push(status),
    toastMgr: { error: (message) => errors.push(message) },
  });
  const script = source('js/now-playing.js');
  const from = script.indexOf('const LINK_PERMISSIONS');
  vm.runInContext(script.slice(from, script.indexOf('const LINK_TRANSFER_REASONS')), ctx);
  const open = (id = 'p1') => ctx.toggleLinkPermissions({ dataset: { device: id } });
  return { ctx, box, document, errors, rendered, open };
}

const input = (html, name) => new RegExp(`<input[^>]*data-permission="${name}"[^>]*>`).exec(html)[0];

test('the switches are grouped, under a panel that opens and closes', () => {
  const { ctx, box, open } = page();
  ctx.renderLinkDevices([device()]);
  assert.ok(!box.innerHTML.includes('type="checkbox"'));
  assert.match(box.innerHTML, /aria-expanded="false"/);
  open();
  assert.match(box.innerHTML, /aria-expanded="true"/);
  const seen = [...box.innerHTML.matchAll(/link-permission-group">([^<]*)<|data-permission="([^"]*)"/g)]
    .map(([, group, name]) => group || name);
  assert.deepEqual(seen, ['Playback', 'player', 'Library', 'catalog', 'stream', 'transfers',
    'Sync', 'collections', 'settings', 'Files', 'files']);
  for (const name of NAMES) assert.match(input(box.innerHTML, name), / checked/);
  open();
  assert.ok(!box.innerHTML.includes('type="checkbox"'));
});

test('a switch whose requirement is off says which and is off and disabled', () => {
  const { ctx, box, open } = page();
  open();
  // stream was chosen, but catalog is off.
  ctx.renderLinkDevices([device({ chosen: ['player', 'stream', 'settings'], permissions: ['player', 'settings'] })]);
  for (const name of ['stream', 'transfers', 'collections', 'files']) {
    assert.match(input(box.innerHTML, name), / disabled/);
    assert.ok(!input(box.innerHTML, name).includes(' checked'));
  }
  assert.ok(!input(box.innerHTML, 'catalog').includes('disabled'));
  assert.equal(box.innerHTML.match(/Turn on Browse the Library first/g).length, 4);
  ctx.renderLinkDevices([device(without('stream', 'transfers'))]);
  assert.match(box.innerHTML, /Turn on Play songs first/);
  assert.match(input(box.innerHTML, 'transfers'), / disabled/);
  assert.ok(!input(box.innerHTML, 'stream').includes('disabled'));
});

test('"Limited access" is said only of a narrowed device', () => {
  const { ctx, box } = page();
  ctx.renderLinkDevices([device()]);
  assert.ok(!box.innerHTML.includes('Limited access'));
  ctx.renderLinkDevices([device(without('files'))]);
  assert.match(box.innerHTML, /Limited access/);
});

test('hostile ids, names and platforms come out as text', () => {
  const { ctx, box, open } = page();
  const bad = `"'><img src=x onerror=1>`;
  open(bad);
  ctx.renderLinkDevices([device({ deviceId: bad, name: `<script>${bad}`, platform: `<b>${bad}` })]);
  assert.match(box.innerHTML, /data-permission="files"/);
  assert.ok(!/<(img|script|b)\b/.test(box.innerHTML));
  assert.ok(!box.innerHTML.includes(bad));
  assert.match(box.innerHTML, /data-device="&quot;&#39;&gt;&lt;img/);
});

test('the same status is not drawn again', () => {
  const { ctx, box } = page();
  ctx.renderLinkDevices([device()]);
  ctx.renderLinkDevices([device()]);
  assert.equal(box.writes, 1);
});

test('a changed status keeps the focus and the open panel', () => {
  const { ctx, box, document, open } = page();
  ctx.renderLinkDevices([device()]);
  open();
  const before = box.querySelectorAll().find((el) => el.dataset.key === 'p1 files');
  before.focus();
  ctx.renderLinkDevices([device({ connected: false })]);
  assert.notEqual(document.activeElement, before);
  assert.equal(document.activeElement.dataset.key, 'p1 files');
  assert.ok(box.contains(document.activeElement));
  assert.match(box.innerHTML, /data-permission="files"/);
});

const toggle = (name, checked) => ({ dataset: { device: 'p1', permission: name }, checked });

test('a switch sends its name and state, and draws the answer', async () => {
  const calls = [];
  const answer = { devices: [] };
  const api = { link_set_permissions: async (...args) => { calls.push(JSON.stringify(args)); return answer; } };
  const { ctx, rendered, errors } = page(api);
  await ctx.setLinkPermission(toggle('files', false));
  await ctx.setLinkPermission(toggle('player', true));
  assert.deepEqual(calls, ['["p1",{"files":false}]', '["p1",{"player":true}]']);
  assert.deepEqual(rendered, [answer, answer]);
  assert.deepEqual(errors, []);
});

test('a failed save draws the old state again and says so', async () => {
  const api = { link_set_permissions: async () => ({ error: 'The permissions could not be saved' }) };
  const { ctx, box, errors, rendered, open } = page(api);
  ctx.renderLinkDevices([device()]);
  open();
  const { writes, innerHTML } = box;
  await ctx.setLinkPermission(toggle('files', false));
  assert.equal(box.writes, writes + 1);
  assert.equal(box.innerHTML, innerHTML);
  assert.match(input(box.innerHTML, 'files'), / checked/);
  assert.equal(errors.length, 1);
  assert.deepEqual(rendered, []);
});
