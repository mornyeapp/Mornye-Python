import test from 'node:test';
import assert from 'node:assert/strict';
import { pick } from './load.mjs';

// Info of a song that is playing on another device: its path is that
// device's, and a .lrc saved here would do nothing.
function info(kind) {
  const box = { innerHTML: '' };
  const item = { title: 'Song', artist: 'Someone', path: '/their/disk/song.flac' };
  const { npRenderInfo } = pick(['npRenderInfo', 'npSpokenMode'], {
    $: () => box,
    NP: { song: { item, res: {} } },
    NP_TIERS: {},
    npTechLabel: () => '',
    npLines: [],
    npSynced: false,
    playerEngine: { kind },
    displayArtists: a => a,
    escHtml: s => String(s),
  });
  npRenderInfo();
  return box.innerHTML;
}

test('a song played on another device shows no file and no .lrc advice', () => {
  const html = info('remote');
  assert.match(html, /Song/);
  assert.doesNotMatch(html, /their\/disk|\.lrc|File/);
});

test('a song played here shows its file and where lyrics go', () => {
  const html = info('browser');
  assert.match(html, /their\/disk/);
  assert.match(html, /\.lrc/);
});
