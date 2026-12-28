// Which page Mornye opens on (js/boot.js, "Open Mornye on").
import test from 'node:test';
import assert from 'node:assert/strict';
import { pick } from './load.mjs';

const { startView } = pick(['startView']);
const at = (over) => startView({
  setting: 'last', last: 'library', exists: (v) => ['home', 'queue', 'radio', 'library'].includes(v), ...over,
});

test('the setting names the page', () => {
  assert.equal(at({ setting: 'home' }), null);
  assert.equal(at({ setting: 'downloads' }), 'queue');
  assert.equal(at({ setting: 'last' }), 'library');
});

test('an unknown or unavailable last page stays on Home', () => {
  for (const last of [null, '', 'home', 'gone']) assert.equal(at({ last }), null, String(last));
  assert.equal(at({ last: 'radio', radioOff: true }), null);
  assert.equal(at({ last: 'radio', radioOff: false }), 'radio');
});

test('what was already asked for wins', () => {
  for (const reason of ['navigated', 'typed', 'setup', 'elsewhere']) {
    assert.equal(at({ setting: 'downloads', [reason]: true }), null, reason);
  }
});

test('a link opened by code before the settings arrive wins over the start page', async () => {
  for (const [fetching, url, expected] of [[false, '', ['queue']], [true, '', []], [false, 'https://x/album/1', []]]) {
    const shown = [];
    const { openStartPage } = pick(['startView', 'openStartPage'], {
      $: (id) => (id === 'config-start-page' ? { value: 'downloads' } : id === 'view-queue' ? {} : null),
      lastPage: null, radioOff: () => false, nav: { stack: [0] }, startTyped: false,
      location: { hash: '', search: '' }, isFetchingData: fetching, currentUrl: url,
      switchView: (name) => shown.push(name), navStartHere: () => {},
    });
    await openStartPage();
    assert.deepEqual(shown, expected, `${fetching} ${url}`);
  }
});
