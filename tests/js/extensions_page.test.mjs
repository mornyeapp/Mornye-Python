// The Extensions page's list: what each row says, from what the backend answers.
import test from 'node:test';
import assert from 'node:assert/strict';
import vm from 'node:vm';
import { source } from './load.mjs';

const ctx = vm.createContext({
  healthTone: (row) => (row.success_rate < 0.5 ? 'error' : 'ok'),
  FLACORA_KIND_LABELS: { lyrics: 'Lyrics' },
});
vm.runInContext(source('js/extensions-page.js'), ctx);
const plain = (value) => JSON.parse(JSON.stringify(value));
const rows = (data) => plain(ctx.extensionRows(data));
const health = (name, more = {}) => ({ provider: `ext:${name}`, installed: true, display_name: name,
  version: '1', attempts: 0, success_rate: null, last_error: '', ...more });

test('a raw technical error is a plain sentence', () => {
  const say = ctx.plainExtensionError;
  assert.equal(say("'mornye.core.signed_session_status' requires 'utilities.sflx'"),
    'This extension needs a feature this version of Mornye does not have. Update Mornye or the extension.');
  assert.equal(say('HTTP 429 Too Many Requests'), 'The service asked to slow down.');
  assert.equal(say('TypeError: x is undefined'), 'The extension stopped with an error.');
  assert.equal(say('The region is not supported.'), 'The region is not supported.');
  assert.equal(say(''), '');
});

test('each row says what the extension does and how it is doing', () => {
  const list = rows({
    health: [health('b-down', { attempts: 10, success_rate: 0.1 }), health('a-words'),
      health('c-web'), { provider: 'ext:gone', attempts: 3 }, health('flacora-x')],
    services: [{ label: 'Tidal', extensions: ['c-web', 'b-down'] }],
    lyrics: [{ id: 'ext:a-words' }],
    sessions: [{ state: 'expired', extensions: ['c-web'] }],
    flacora: [{ id: 'x', name: 'x pack', kind: 'lyrics', version: '2' }],
    updates: { x: '3' },
  });
  assert.deepEqual(list.map((r) => [r.name, r.does, r.state]), [
    ['a-words', 'Lyrics', 'ok'],
    ['b-down', 'Downloads from Tidal', 'failing'],
    ['c-web', 'Downloads from Tidal', 'signin'],
    ['x', 'Lyrics', 'update'],
  ]);
});

test('the heading is the fact that matters most', () => {
  const head = (...states) => ctx.extensionsHeadline(states.map((state) => ({ state })));
  assert.equal(head(), 'No extensions yet');
  assert.equal(head('ok', 'ok'), '2 extensions installed');
  assert.equal(head('ok'), '1 extension installed');
  assert.equal(head('update', 'failing'), '1 extension needs an update');
  assert.equal(head('failing', 'signin', 'ok'), '2 extensions need attention');
});

// cache.addAll() refuses a file listed twice, and the whole install with it.
test('the service worker lists each file once', () => {
  const list = /const SHELL_FILES = \[([\s\S]*?)\];/.exec(source('sw.js'))[1];
  const files = [...list.matchAll(/"([^"]+)"/g)].map((m) => m[1]);
  assert.ok(files.includes('js/extensions-page.js'));
  assert.deepEqual(files.filter((file, i) => files.indexOf(file) !== i), []);
});
