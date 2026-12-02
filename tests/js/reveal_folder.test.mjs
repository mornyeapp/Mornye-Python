// "Show in Finder" on a folder's right click (menus.js revealFolderItem).
import test from 'node:test';
import assert from 'node:assert/strict';
import { pick } from './load.mjs';

const load = (api) => pick(['revealLabel', 'revealFolderItem'], {
  navigator: { userAgent: 'Macintosh' },
  window: { pywebview: api ? { api } : undefined },
});

test('a local folder gets Show in Finder', () => {
  const f = load({ reveal_in_folder() {} });
  assert.equal(f.revealFolderItem('/Users/me/Music').label, 'Show in Finder');
});

test('a network folder, nothing, or the web interface get no item', () => {
  const f = load({ reveal_in_folder() {} });
  assert.equal(f.revealFolderItem('smb://nas/music'), null);
  assert.equal(f.revealFolderItem('https://dav.example/music'), null);
  assert.equal(f.revealFolderItem(''), null);
  assert.equal(load(null).revealFolderItem('/Users/me/Music'), null);
});
