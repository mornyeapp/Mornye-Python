// Every saved control, through the page's own change listener and the real
// buildConfig(): what is sent, under which key.
import test from 'node:test';
import assert from 'node:assert/strict';
import vm from 'node:vm';
import { appSource, source } from './load.mjs';

const plain = (value) => JSON.parse(JSON.stringify(value));

function cut(name) {
  const app = appSource();
  const at = new RegExp(`^(?:async )?function ${name}\\(`, 'm').exec(app).index;
  return app.slice(at, app.indexOf('\n}\n', at) + 2);
}

//: [control, value before, value after, what patch_settings gets]
const TABLE = [
  ['config-theme', 'auto', 'dark', { theme: 'dark' }],
  ['config-accent', 'amber', 'blue', { accent: 'blue' }],
  ['config-density', 'comfortable', 'compact', { density: 'compact' }],
  ['config-start-page', 'home', 'downloads', { start_page: 'downloads' }],
  ['config-player-off', false, true, { player_off: true }],
  ['config-sound-enabled', true, false, { sound_enabled: false, notification_sound: false }],
  ['config-preview-volume', '100', '40', { preview_volume: 40 }],
  ['config-provider-fallback', true, false, { fallback_services: false }],
  ['config-ask-provider', false, true, { ask_provider_before_download: true }],
  ['config-quality', 'LOSSLESS', 'HI_RES_LOSSLESS', { quality: 'HI_RES_LOSSLESS' }],
  ['config-fallback', false, true, { allow_fallback: true }],
  ['config-verify-hires', false, true, { verify_hires: true }],
  ['config-redownload-fake-hires', true, false, { redownload_fake_hires: false }],
  ['config-check-clean-edits', false, true, { check_clean_edits: true }],
  ['config-concurrent', '2', '4', { max_concurrent_downloads: 4 }],
  ['config-metadata-delay-min', '0', '2', { metadata_delay_min_s: 2, metadata_delay_max_s: 2 }],
  ['config-metadata-delay-max', '0', '3', { metadata_delay_max_s: 3 }],
  ['config-provider-delay-min', '0', '4', { provider_delay_min_s: 4, provider_delay_max_s: 4 }],
  ['config-provider-delay-max', '0', '5', { provider_delay_max_s: 5 }],
  ['config-auto-rate-limit-cooldown', true, false, { auto_rate_limit_cooldown: false }],
  ['config-retries', '0', '3', { track_max_retries: 3 }],
  ['config-loop', '0', '7', { loop: 7 }],
  ['config-transcode', 'none', 'mp3', { transcode_to: 'mp3' }],
  ['config-transcode-bitrate', '320k', '192k', { transcode_bitrate: '192k' }],
  ['config-transcode-keep', false, true, { transcode_keep_original: true }],
  ['config-dolby-ac3', false, true, { dolby_to_ac3: true }],
  ['config-dolby-ac3-keep', false, true, { dolby_ac3_keep_original: true }],
  ['config-post-action', 'none', 'command', { post_download_action: 'command' }],
  ['config-post-cmd', '', 'run', { post_download_command: 'run' }],
  ['config-filename', '{title}', '{isrc}', { filename_format: '{isrc}' }],
  ['config-track-numbers', false, true, { use_track_numbers: true }],
  ['config-album-track-numbers', false, true, { use_album_track_numbers: true }],
  ['config-artist-sub', false, true, { use_artist_subfolders: true }],
  ['config-album-sub', false, true, { use_album_subfolders: true }],
  ['config-album-year', false, true, { album_folder_year: true }],
  ['config-playlist-sub', false, true, { create_playlist_subfolders: true }],
  ['config-library-scan-dirs', '', '/music', { library_scan_dirs: '/music' }],
  ['config-first-artist', false, true, { first_artist_only: true }],
  ['config-artist-separator', '', ';', { artist_separator: ';' }],
  ['config-network-destination', '', 'nas', { network_destination_id: 'nas' }],
  ['config-enrich', false, true, { enrich_metadata: true }],
  ['config-animated-artwork', false, true, { save_animated_artwork: true }],
  ['config-animated-artwork-api-url', '', 'https://a.test', { animated_artwork_api_url: 'https://a.test' }],
  ['config-lyrics', false, true, { lyrics: true }],
  ['config-apple-wbw', false, true, { apple_lyrics_word_by_word: true }],
  ['config-acoustid-key', '', 'key', { acoustid_api_key: 'key' }],
  ['config-loglevel', 'INFO', 'DEBUG', { log_level: 'DEBUG' }],
];

function page(values = {}, { answer = true, reply = { status: 'ok' } } = {}) {
  const calls = [];
  const asked = [];
  let listener;
  const elements = {};
  for (const [id, before] of TABLE) {
    const value = id in values ? values[id] : before;
    elements[id] = typeof before === 'boolean'
      ? { id, type: 'checkbox', tagName: 'INPUT', checked: value, closest: () => null }
      : { id, type: 'text', tagName: 'INPUT', value, closest: () => null };
  }
  elements['view-settings'] = { addEventListener: (name, f) => { if (name === 'change') listener = f; } };
  const noop = () => {};
  const ctx = vm.createContext({
    $: (id) => elements[id] || null,
    getChecked: () => [],
    collectExtensionQuality: () => ({}),
    previewVolume: 100,
    askConfirm: async (text, options) => { asked.push(options.title); return answer; },
    window: { pywebview: { api: { patch_settings: async (changes) => {
      calls.push(plain(changes));
      return reply;
    } } } },
    document: {},
    localStorage: { getItem: () => null, setItem: noop },
    SETTINGS_STORAGE_KEY: 'settings',
    applyListState: noop, onTNChange: noop, onLyricsChange: noop, onEnrichChange: noop,
    onPostChange: noop, onTranscodeChange: noop, onVerifyHiresChange: noop,
    onDolbyAc3Change: noop, updateArtistSeparatorState: noop, applyTheme: noop,
    applyAccent: noop, applyDensity: noop, onNotificationSoundChange: noop,
    changePreviewVolume: noop, setPlayerOff: noop, clearTimeout, setTimeout,
  });
  vm.runInContext([cut('delayRange'), cut('buildConfig'), source('js/settings-save.js')].join('\n'), ctx);
  vm.runInContext('initSettingsBaseline()', ctx);
  const change = async (id, value) => {
    const el = elements[id];
    if (el.type === 'checkbox') el.checked = value; else el.value = value;
    // The slider's own handler keeps this.
    if (id === 'config-preview-volume') ctx.previewVolume = Number(value);
    assert.ok(listener, 'the view listens for changes');
    await listener({ target: el });
  };
  return { calls, asked, change, elements, run: (code) => vm.runInContext(code, ctx) };
}

test('the table covers every saved control', () => {
  const p = page();
  assert.deepEqual(plain(p.run('Object.keys(SETTING_CONTROLS)')).sort(),
    TABLE.map(([id]) => id).sort());
});

for (const [id, , after, sent] of TABLE) {
  test(`${id} saves ${Object.keys(sent).join(', ')}`, async () => {
    // Originals are kept, so choosing a format asks nothing here.
    const p = page(id === 'config-transcode' ? { 'config-transcode-keep': true }
      : id === 'config-dolby-ac3' ? { 'config-dolby-ac3-keep': true } : {});
    await p.change(id, after);
    assert.deepEqual(p.calls, [sent]);
  });
}

for (const [id, unsafe] of [['config-redownload-fake-hires', true],
  ['config-transcode-keep', false], ['config-dolby-ac3-keep', false]]) {
  test(`${id} asks before it deletes files, and no means no`, async () => {
    const p = page({ [id]: !unsafe }, { answer: false });
    await p.change(id, unsafe);
    assert.equal(p.asked.length, 1);
    assert.deepEqual(p.calls, []);
    assert.equal(p.elements[id].checked, !unsafe);
  });
}

test('a refused value is not what buildConfig() hands to a download', async () => {
  const p = page({}, { reply: { status: 'error', error: 'no', fields: { filename_format: 'Too long.' } } });
  await p.change('config-filename', 'x'.repeat(400));
  assert.equal(p.run('buildConfig().filename_format'), '{title}');
  assert.equal(p.elements['config-filename'].value.length, 400);
});
