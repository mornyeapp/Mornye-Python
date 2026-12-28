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
