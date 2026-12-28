// Settings save themselves (js/settings-save.js): only what changed, in order,
// and a value that was not accepted is neither shown as stored nor used.
import test from 'node:test';
import assert from 'node:assert/strict';
import vm from 'node:vm';
import { source } from './load.mjs';

const plain = (value) => JSON.parse(JSON.stringify(value));

function page() {
  const calls = [];
  const replies = [];
  const form = {
    quality: 'LOSSLESS', allow_fallback: false, services: [], preferred_service: null,
    filename_format: '{title}',
  };
  const fallback = { id: 'config-fallback', type: 'checkbox', checked: false, closest: () => null };
  const list = { id: 'services-list', rows: false, querySelector() { return this.rows ? {} : null; },
    querySelectorAll: () => [], parentElement: null };
  const elements = { 'config-fallback': fallback, 'services-list': list };
  const noop = () => {};
  const ctx = vm.createContext({
    $: (id) => elements[id] || (id === 'config-first-artist' || id.startsWith('config-theme')
      || id === 'config-accent' || id === 'config-density' ? { value: '', checked: false } : null),
    buildConfig: () => ({ ...form, allow_fallback: fallback.checked }),
    previewVolume: 100,
    window: { pywebview: { api: { patch_settings: (changes) => {
      calls.push(plain(changes));
      return new Promise((resolve) => replies.push(resolve));
    } } } },
    document: {},
    localStorage: { getItem: () => null, setItem: noop },
    SETTINGS_STORAGE_KEY: 'settings',
    applyListState: noop, onTNChange: noop, onLyricsChange: noop, onEnrichChange: noop,
    onPostChange: noop, onTranscodeChange: noop, onVerifyHiresChange: noop,
    onDolbyAc3Change: noop, updateArtistSeparatorState: noop, applyTheme: noop,
    applyAccent: noop, applyDensity: noop, clearTimeout, setTimeout,
  });
  vm.runInContext(source('js/settings-save.js'), ctx);
  const run = (code) => vm.runInContext(code, ctx);
  run('initSettingsBaseline()');
  const tick = () => new Promise((resolve) => setImmediate(resolve));
  const reply = async (res = { status: 'ok' }) => { await tick(); replies.shift()(res); await tick(); };
  return { calls, form, fallback, list, run, reply, tick };
}

test('only the settings that changed are sent', async () => {
  const p = page();
  p.form.quality = 'HI_RES_LOSSLESS';
  p.run("saveSettingKeys(['quality', 'filename_format'])");
  await p.reply();
  p.run("saveSettingKeys(['quality', 'filename_format'])");
  await p.tick();
  assert.deepEqual(p.calls, [{ quality: 'HI_RES_LOSSLESS' }]);
});

test('saves go one at a time, and going back while one is on its way is sent', async () => {
  const p = page();
  p.form.quality = 'DOLBY_ATMOS';
  p.run("saveSettingKeys(['quality'])");
  p.form.quality = 'LOSSLESS';
  p.run("saveSettingKeys(['quality'])");
  await p.tick();
  assert.equal(p.calls.length, 1);
  await p.reply();
  await p.reply();
  assert.deepEqual(p.calls, [{ quality: 'DOLBY_ATMOS' }, { quality: 'LOSSLESS' }]);
  assert.equal(p.run('storedSettings.quality'), 'LOSSLESS');
});

test('a refused switch goes back, and refused text is not what downloads use', async () => {
  const p = page();
  p.fallback.checked = true;
  p.run("saveSettingKeys(['allow_fallback'])");
  await p.reply({ status: 'error', error: 'no', fields: {} });
  assert.equal(p.fallback.checked, false);
  p.form.filename_format = 'x'.repeat(400);
  p.run("saveSettingKeys(['filename_format'])");
  await p.reply({ status: 'error', error: 'no', fields: { filename_format: 'Too long.' } });
  assert.equal(p.run("settingsEffective(buildConfig({raw: true})).filename_format"), '{title}');
  assert.equal(p.form.filename_format.length, 400, 'the typed text stays');
});

test('the sources are only saved from a real list', async () => {
  const p = page();
  p.form.services = ['tidal'];
  p.form.preferred_service = 'tidal';
  p.run("saveSettingList('services-list')");
  await p.tick();
  assert.deepEqual(p.calls, []);
  p.list.rows = true;
  p.run("saveSettingList('services-list')");
  await p.reply();
  assert.deepEqual(p.calls, [{ services: ['tidal'], preferred_service: 'tidal' }]);
});

test('a setting fixed by the server is never sent', async () => {
  const p = page();
  p.run("lockedSettings = ['quality']");
  p.form.quality = 'HI_RES_LOSSLESS';
  p.run("saveSettingKeys(['quality'], { all: true })");
  await p.tick();
  assert.deepEqual(p.calls, []);
});

test('a setting only the admin changes says so', async () => {
  const p = page();
  p.run('var notes = {}; settingNote = (el, text) => { notes[el.id] = text; };');
  p.run("window.pywebview.api.get_locked_settings = async () => ({ locked: ['max_concurrent_downloads', 'quality'], admin_only: ['max_concurrent_downloads'] })");
  p.run("$ = ((get) => (id) => (id === 'config-concurrent' || id === 'config-quality' ? { id, closest: () => null } : get(id)))($)");
  await p.run('loadLockedSettings()');
  assert.equal(p.run("notes['config-quality']"), 'Set by the server (MORNYE_QUALITY)');
  assert.equal(p.run("notes['config-concurrent']"), 'Set by the server\u2019s admin');
});

const BROWSER_COPIES = ['mornye-settings', 'mornye-theme-mode', 'mornye-accent',
  'mornye-density', 'mornye-sound-enabled'];

test('signing in drops the browser copies of the last account\'s settings', async () => {
  const stored = new Map([...BROWSER_COPIES, 'mornye-explore-source'].map((k) => [k, 'x']));
  const listeners = {};
  const made = [];
  let reloaded = 0;
  const element = (tag) => {
    const el = { tag, style: {}, setAttribute() {}, append() {}, appendChild() {}, focus() {},
      addEventListener(type, fn) { this[`on${type}`] = fn; } };
    made.push(el);
    return el;
  };
  const ctx = vm.createContext({
    localStorage: { removeItem: (k) => stored.delete(k) },
    document: { createElement: element, body: element('body'),
      addEventListener: (type, fn) => { listeners[type] = fn; } },
    fetch: async (url) => ({ ok: true,
      json: async () => (url === '/api/auth/status' ? { multiuser: true, logged_in: false } : {}) }),
    location: { reload: () => { reloaded += 1; } },
  });
  ctx.window = ctx;
  ctx.window.location = ctx.location;
  vm.runInContext(source('web-shim.js'), ctx);
  await listeners.DOMContentLoaded();
  assert.equal(stored.size, BROWSER_COPIES.length + 1, 'kept until someone signs in');
  await made.find((el) => el.tag === 'form').onsubmit({ preventDefault() {} });
  assert.deepEqual([...stored.keys()], ['mornye-explore-source']);
  assert.equal(reloaded, 1);
});
