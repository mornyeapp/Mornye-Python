// js/scenes.js — development scenes: the GUI in a fixed, made-up state,
// for looking at a component in the situations that break it (a long
// library, a scan half way, a queue with errors, nothing at all, very long
// names, no covers, a History of the last weeks). Open `/?scene=<name>` in --web mode;
// tests/visual/capture_gui.py photographs every scene next to the views.
//
// Loaded by boot-tail.js only when the address has ?scene=, after the app
// script, so a normal start never sees it. A scene answers a few bridge
// calls with its own data (the rest still reach the server, which in the
// capture is an empty throw-away profile) and then drives the page through
// the same functions and push callbacks the server would. Nothing is
// written to the server. Every value is fixed: two loads give the same
// picture (the capture also fixes the clock).

(function () {
  'use strict';
  const name = new URLSearchParams(location.search).get('scene');
  if (!name) return;

  // ── Made-up data ─────────────────────────────────────────────────────
  // A fixed sequence, so the library is the same on every load.
  let seed = 0x5eed;
  const rand = () => {
    seed = (seed * 1103515245 + 12345) & 0x7fffffff;
    return seed / 0x7fffffff;
  };
  const pick = list => list[Math.floor(rand() * list.length)];

  const ARTISTS = ['Aurora Fields', 'The Quiet Hours', 'Nadia Velez', 'Low Tide Club',
    'Marco Bellini', 'Saint Ivory', 'Hollow Pines', 'Kei Morita', 'June & The Lanterns',
    'Odd Weather', 'Lena Sørensen', 'Paper Satellites'];
  const WORDS = ['Night', 'Glass', 'River', 'Summer', 'Echo', 'Gold', 'Static', 'Velvet',
    'Northern', 'Lights', 'Paper', 'Moon', 'Signal', 'Orchard', 'Harbour', 'Slow', 'Fire',
    'Blue', 'Garden', 'Afterglow', 'Satellite', 'Rain', 'Honey', 'Ghost'];
  const FORMATS = [
    { format: 'FLAC', codec: 'FLAC', lossless: true, bit_depth: 24, sample_rate: 96000, bitrate: 2800 },
    { format: 'FLAC', codec: 'FLAC', lossless: true, bit_depth: 16, sample_rate: 44100, bitrate: 900 },
    { format: 'M4A', codec: 'ALAC', lossless: true, bit_depth: 24, sample_rate: 48000, bitrate: 1900 },
    { format: 'MP3', codec: 'MP3', lossless: false, bit_depth: 0, sample_rate: 44100, bitrate: 320 },
  ];
  const LONG = 'An Extraordinarily Long Title That Keeps Going Well Past Where Any Column Could Hold It (Deluxe Anniversary Remaster) [Live at the Royal Albert Hall]';
  const LONG_ARTIST = 'Somebody With A Very Long Name feat. Another Person, A Third Collaborator & The Orchestra of Everybody';

  const words = n => Array.from({ length: n }, () => pick(WORDS)).join(' ');
  const FOLDER = '/Scene/Music';

  function library(count, { long = false } = {}) {
    const rows = [];
    let album = null;
    let track = 0;
    for (let i = 0; i < count; i++) {
      if (!album || track >= album.size) {
        const artist = long && rows.length % 3 === 0 ? LONG_ARTIST : pick(ARTISTS);
        album = {
          title: long && rows.length % 2 === 0 ? `${LONG} ${rows.length}` : words(1 + Math.floor(rand() * 3)),
          artist,
          year: String(1968 + Math.floor(rand() * 57)),
          size: 6 + Math.floor(rand() * 9),
          quality: pick(FORMATS),
        };
        track = 0;
      }
      track += 1;
      const title = long && i % 2 === 0 ? `${LONG} — part ${i}` : words(1 + Math.floor(rand() * 4));
      rows.push({
        path: `${FOLDER}/${album.artist}/${album.title}/${String(track).padStart(2, '0')} ${title}.${album.quality.format.toLowerCase()}`,
        title,
        artist: album.artist,
        album: album.title,
        album_artist: album.artist,
        track,
        disc: 1,
        track_total: album.size,
        year: album.year,
        genre: '',
        isrc: '',
        source_url: '',
        duration_s: 95 + Math.floor(rand() * 360),
        added: 1767000000 - i * 3600,
        ...album.quality,
      });
    }
    return rows;
  }

  // A cover per album: a flat square in a hue taken from the album's folder.
  function cover(path) {
    const key = path.split('/').slice(0, -1).join('/');
    let h = 0;
    for (const ch of key) h = (h * 31 + ch.charCodeAt(0)) % 360;
    const svg = `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 8 8"><rect width="8" height="8" fill="hsl(${h},45%,42%)"/><circle cx="4" cy="4" r="2" fill="hsl(${(h + 40) % 360},55%,62%)"/></svg>`;
    return `data:image/svg+xml;base64,${btoa(svg)}`;
  }

  const QUEUE_ITEMS = [
    { id: 'sc1', kind: 'album', title: 'Northern Lights', subtitle: 'Aurora Fields', status: 'running', track_count: 12 },
    { id: 'sc2', kind: 'playlist', title: 'Late Night Drive', subtitle: 'Kei Morita, Odd Weather, Saint Ivory', status: 'pending', track_count: 48 },
    { id: 'sc3', kind: 'track', title: 'Glass River', subtitle: 'Nadia Velez', status: 'failed', track_count: 1,
      error: 'No provider had this track in lossless quality' },
    { id: 'sc4', kind: 'album', title: 'Paper Satellites', subtitle: 'Paper Satellites', status: 'failed', track_count: 9,
      error: 'Network error: the connection was reset' },
    { id: 'sc5', kind: 'artist', title: 'Hollow Pines', subtitle: 'Discography', status: 'done', track_count: 64 },
    { id: 'sc6', kind: 'album', title: 'Velvet Static', subtitle: 'Low Tide Club', status: 'pending', track_count: 10 },
  ].map((item, i) => ({ ...item, added_at: 1768487400 - i * 900, preview: [] }));

  // Downloads of the last weeks, newest first, one of them failed: History
  // groups them by day (Today, Yesterday, This Week, the month). Made only
  // when its scene runs, so the other scenes draw the same numbers as ever.
  const HOUR = 3600;
  const history = () => [0.5, 2, 5, 26, 30, 50, 75, 100, 170, 400, 700, 900].map((hours, i) => {
    const q = FORMATS[i % FORMATS.length];
    const failed = i === 4;
    return {
      id: i + 1, title: words(1 + (i % 3)), artist: ARTISTS[i % ARTISTS.length], album: words(2),
      provider: ['tidal', 'qobuz', 'amazon'][i % 3], format: q.format.toLowerCase(),
      bytes: failed ? 0 : 9000000 + i * 2345678, success: !failed,
      file_path: failed ? '' : `${FOLDER}/history-${i}.${q.format.toLowerCase()}`,
      downloaded_at: Math.floor(Date.now() / 1000 - hours * HOUR),
    };
  });
  const FAILED = [
    { key: 'f1', title: 'Glass River', artists: 'Nadia Velez', attempts: 3, error: 'No provider had this track in lossless quality' },
    { key: 'f2', title: 'Honey Moon', artists: 'June & The Lanterns', attempts: 1, error: 'Region locked' },
    { key: 'f3', title: 'Signal Fire', artists: 'Saint Ivory', attempts: 2, error: 'Network error: the connection was reset' },
  ];

  // Live rows for Downloads: two in flight, three waiting, some finished
  // and one failed that the backend's list does not have yet.
  const LIVE = ['active', 'active', 'waiting', 'waiting', 'waiting', 'skipped', 'skipped', 'done', 'error']
    .map((status, i) => ({
      id: `live${i}`, spotify_id: `live${i}`, source: '', list: null, index: i,
      title: ['Low Tide', 'Paper Lantern', 'Cold Harbour', 'Amber Line', 'Night Ferry', 'Old Glass', 'Blue Hour', 'Salt Road', 'Far Signal'][i],
      artist: ARTISTS[i % ARTISTS.length], album: 'Northern Lights', status,
      progress: status === 'active' ? [62, 18][i] : 0, file_path: '', file_size_mb: 0,
    }));
  const downloads = () => {
    queue = LIVE.map(item => ({ ...item }));
    isDownloading = true;
    queueStartTime = Date.now() - 192000;
    queueStats = { downloaded: '148.20 MB', speed: '6.4 MB/s', eta: '~2m05s' };
    switchView('queue');
  };
  const LINKS = [
    { url: 'https://open.spotify.com/album/x1', label: 'Harbour Lines', artist: 'Saint Ivory', url_type: 'album', track_count: 11, at: 1768400000 },
    { url: 'https://open.spotify.com/playlist/x2', label: 'Late Night Drive', artist: 'Kei Morita', url_type: 'playlist', track_count: 48, at: 1768300000 },
  ];
  const noHistory = () => ({ items: [], totals: { tracks: 0, bytes: 0 } });

  // ── Scenes ───────────────────────────────────────────────────────────
  // Each: `api` (bridge calls answered here), `library` (the rows a scan
  // finds, and a scan left half way), `run` (what happens once the app has
  // started: the page it shows).
  const SCENES = {
    'library-long': {
      api: { thumbs: cover },
      library: { items: () => library(2000) },
      run: () => openLibrary('songs'),
    },
    scanning: {
      api: { thumbs: cover },
      library: { items: () => library(240), scanning: { phase: 'reading', done: 1200, total: 5000 } },
      run: () => openLibrary('songs'),
    },
    'queue-errors': {
      api: { staged: () => ({ items: QUEUE_ITEMS, counts: {} }), failed: () => ({ tracks: FAILED }) },
      run: () => switchView('queue'),
    },
    empty: {
      run: () => openLibrary('songs'),
    },
    downloads: {
      api: {
        thumbs: cover, staged: () => ({ items: QUEUE_ITEMS, counts: {} }), failed: () => ({ tracks: FAILED }),
        history: () => ({ items: history(), totals: { tracks: 11, bytes: 268000000 } }), links: () => LINKS,
      },
      run: downloads,
    },
    'downloads-empty': {
      api: { staged: () => ({ items: [], counts: {} }), failed: () => ({ tracks: [] }), history: noHistory, links: () => [] },
      run: () => switchView('queue'),
    },
    'long-names': {
      api: {
        thumbs: cover,
        staged: () => ({ items: [{ ...QUEUE_ITEMS[1], title: LONG, subtitle: LONG_ARTIST }, ...QUEUE_ITEMS.slice(2, 4)], counts: {} }),
      },
      library: { items: () => library(60, { long: true }) },
      run: () => openLibrary('songs'),
    },
    history: {
      api: { thumbs: cover, history: () => ({ items: history(), totals: { tracks: 11, bytes: 268000000 } }) },
      run: () => switchView('history'),
    },
    'no-covers': {
      api: { thumbs: () => '' },
      library: { items: () => library(120) },
      run: () => openLibrary('albums'),
    },
  };
  window.MORNYE_SCENES = Object.keys(SCENES);

  const scene = SCENES[name];
  if (!scene) {
    console.warn(`[scene] no scene called "${name}". Known: ${Object.keys(SCENES).join(', ')}`);
    return;
  }

  const api = window.pywebview?.api;
  if (!api) {
    console.warn('[scene] scenes run in --web mode only');
    return;
  }

  // ── Bridge answers ───────────────────────────────────────────────────
  const SCAN = 900000;  // above any scan id the page has seen
  const hooks = scene.api || {};
  if (scene.library || name === 'empty') {
    try { localStorage.setItem(LIB_LIBRARY_KEY, JSON.stringify(scene.library ? [FOLDER] : [])); } catch (e) {}
    api.get_library_default_folder = async () => ({ path: '' });
  }
  if (scene.library) {
    api.scan_music_library = async () => {
      // The rows arrive the way the server pushes them: in chunks, then
      // either the end of the scan or its progress.
      setTimeout(() => {
        const items = scene.library.items();
        const total = scene.library.scanning ? scene.library.scanning.total : items.length;
        for (let i = 0; i < items.length; i += 500) {
          window.app_library_scan_chunk({ scan: SCAN, items: items.slice(i, i + 500), done: Math.min(i + 500, items.length), total });
        }
        if (scene.library.scanning) window.app_library_scan_progress({ scan: SCAN, ...scene.library.scanning });
        else window.app_library_scan_finished({ scan: SCAN, folder: FOLDER });
      }, 0);
      return { status: 'started', scan: SCAN, skipped: [] };
    };
    api.cancel_music_library_scan = async () => ({ status: 'ok' });
  }
  if (hooks.thumbs) {
    api.get_track_thumbs = async paths => Object.fromEntries((paths || []).map(p => [p, hooks.thumbs(p)]));
    api.get_track_thumb = async p => hooks.thumbs(p);
  }
  if (hooks.staged) {
    api.get_staged_queue = async () => hooks.staged();
    // Nothing a scene shows is really started or removed.
    for (const m of ['start_staged_items', 'remove_staged_items', 'retry_staged_items', 'clear_staged_queue']) {
      api[m] = async () => hooks.staged();
    }
  }
  if (hooks.links) api.get_history = async () => hooks.links();
  if (hooks.history) {
    api.get_download_history = async () => hooks.history();
    api.remove_download_history = async () => ({ status: 'ok' });
  }
  if (hooks.failed) {
    api.get_failed_tracks = async () => hooks.failed();
    api.retry_failed_tracks = async () => ({ status: 'ok' });
    api.clear_failed_tracks = async () => ({ status: 'ok' });
  }

  // ── Start ────────────────────────────────────────────────────────────
  // Once the app has done its own first loads; the capture waits for
  // data-scene-ready on <html>.
  async function start() {
    document.documentElement.setAttribute('data-scene', name);
    try { await scene.run(); } catch (e) { console.warn('[scene] run failed:', e); }
    if (hooks.failed) await loadFailedTracks();
    setTimeout(() => document.documentElement.setAttribute('data-scene-ready', ''), 500);
  }
  if (document.readyState === 'complete') setTimeout(start, 300);
  else window.addEventListener('load', () => setTimeout(start, 300));
})();

// Upkeep's Overview, the import review and a list you partly have.
(function () {
  'use strict';
  const name = new URLSearchParams(location.search).get('scene');
  const api = window.pywebview?.api;
  const songs = n => Array.from({ length: n }, (_, i) => ({
    index: i, list_id: 1, title: `Road Song ${i + 1}`, artist: 'Saint Ivory', album: 'Northern Velvet', duration_ms: 180000,
  }));
  const candidate = (url, title) => ({ url, title, artist: 'Saint Ivory', album: 'Northern Velvet', duration_ms: 214000, cover: '' });
  const scenes = {
    upkeep: () => {
      api.get_upkeep_summary = async () => ({
        status: 'ok', total: 2000, checked: 1200, good: 1100, running: false,
        jobs: [{ id: 'missing_artist_album', count: 34 }, { id: 'low_quality', count: 61 },
          { id: 'missing_cover', count: 12 }, { id: 'missing_lyrics', count: 0 }, { id: 'duplicates', count: null }],
      });
      switchView('upkeep');
    },
    'import-review': () => window.app_csv_loaded({
      file: 'road-trip.csv', list_id: 1, rows: 48, tracks: 44, search_errors: 0, uncertain: [
        { row: 1, line: 3, input: 'Glass River — Saint Ivory', reason: 'version_mismatch', url: 'a',
          candidates: [candidate('a', 'Glass River - Live'), candidate('b', 'Glass River')] },
        { row: 2, line: 9, input: 'Paper Moon — Saint Ivory', reason: 'low_score', url: '', candidates: [candidate('c', 'Paper Moonlight')] },
        { row: 3, line: 12, input: 'Untitled demo', reason: 'not_found', url: '', candidates: [] },
      ],
    }),
    'link-owned': () => {
      api.match_list_library = async () => ({ status: 'ok', scanned: true, total: 12, owned: [0, 1, 2, 3, 4, 5, 6, 7, 8], missing: [9, 10, 11] });
      currentUrl = 'https://open.spotify.com/album/scene';
      window.setAlbumCard('Northern Velvet', 'Saint Ivory', '', 'Album — 12 tracks');
      window.showTracklist(songs(12));
    },
  };
  const scene = Object.entries(scenes).find(([key]) => key === name)?.[1];
  if (!api || !scene) return;
  const start = () => {
    document.documentElement.setAttribute('data-scene', name);
    scene();
    setTimeout(() => document.documentElement.setAttribute('data-scene-ready', ''), 800);
  };
  if (document.readyState === 'complete') setTimeout(start, 300);
  else window.addEventListener('load', () => setTimeout(start, 300));
})();

// The page of an album, a playlist, an artist and a song, and Stats.
(function () {
  'use strict';
  const name = new URLSearchParams(location.search).get('scene');
  const api = window.pywebview?.api;
  const art = () => `${location.origin}/assets/icons/logo-transparent.png`;
  const LONG = 'An Extraordinarily Long Title That Keeps Going Well Past Where Any Column Could Hold It (Deluxe Anniversary Remaster)';
  const tracks = (n, extra = {}) => Array.from({ length: n }, (_, i) => ({
    id: `s${i}`, list_id: 1, title: i === 2 ? LONG : `Road Song ${i + 1}`, artists: 'Saint Ivory',
    album: `Northern Velvet ${1 + (i % 4)}`, duration_ms: 180000 + i * 1000, playcount: 1000000 - i * 977,
    external_url: `https://open.spotify.com/track/s${i}`, cover: i % 3 ? art() : '',
    release_date: '2024-05-17', publisher: 'Harbour Records', upc: '036000291452', copyright: '℗ 2024 Harbour Records',
    ...extra,
  }));
  // [url, setAlbumCard's arguments, tracks]
  const open = (url, card, list) => {
    currentUrl = url;
    window.setAlbumCard(...card);
    window.showTracklist(list);
  };
  const minutes = m => m * 60000;
  const profile = () => ({
    status: 'ok', empty: false, since: '2026-01-04',
    all_time: { milliseconds: minutes(24600), plays: 5210, songs: 840, artists: 96, active_days: 214,
      current_streak: 6, longest_streak: 31, peak_day: '2026-03-14', peak_day_ms: minutes(412),
      replay: { title: 'Glass River', plays: 14, day: '2026-06-02' } },
    last_30_days: { milliseconds: minutes(2470), songs: 212, active_days: 24, new_artist_count: 3,
      new_artists: ['Kei Morita', 'Odd Weather', 'Hollow Pines'], change_percent: 12 },
    habits: { months: [900, 1100, 1500, 1300, 2000, 2600, 2400, 1900, 2100, 2700, 3630, 2470].map(minutes),
      month_labels: ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'].map(m => `${m} 2026`),
      recent: Array.from({ length: 30 }, (_, i) => minutes((i * 37) % 140)),
      weekdays: [300, 280, 350, 310, 500, 720, 610].map(minutes), average_ms: minutes(115) },
    genres: ['Indie Pop', 'Folk', 'Electronic', 'Jazz', 'Ambient'].map((g, i) => ({ name: g, milliseconds: minutes(5000 - i * 800) })),
    genre_count: 14, genre_ms: minutes(14000),
    sound: { decades: [1990, 2000, 2010, 2020].map((d, i) => ({ decade: d, milliseconds: minutes(1000 + i * 1500) })),
      decade_ms: minutes(13000), quality: { hiRes: minutes(9000), lossless: minutes(12000), lossy: minutes(3600) },
      quality_ms: minutes(24600), formats: [{ name: 'FLAC', milliseconds: minutes(21000) }, { name: 'MP3', milliseconds: minutes(3600) }] },
    rhythm: { hours: Array.from({ length: 24 }, (_, h) => (h > 6 ? (h * 13) % 47 : 1)), played_through: 640, skipped: 120,
      enough: true, daypart: 'evening', peak_hour: 21, dayparts: { morning: 90, afternoon: 180, evening: 290, night: 80 } },
    traits: [{ name: 'Night owl', text: '31% of your songs play late at night' }, { name: 'Explorer', text: '96 artists so far' }],
    top_artists: ['Saint Ivory', 'Nadia Velez', 'Low Tide Club', 'Aurora Fields', 'Somebody With A Very Long Name feat. Another Person & The Orchestra of Everybody']
      .map((a, i) => ({ name: a, milliseconds: minutes(3000 - i * 500) })),
    top_albums: ['Northern Velvet', 'Harbour Lines', LONG, 'Glass Orchard', 'Paper Moon']
      .map((a, i) => ({ album: a, artist: 'Saint Ivory', milliseconds: minutes(900 - i * 120), plays: 40 - i })),
    top_tracks: ['Glass River', 'Honey Moon', LONG, 'Signal Fire', 'Low Tide']
      .map((t, i) => ({ title: t, artist: 'Nadia Velez', path: i === 4 ? '' : `/Scene/${i}.flac`, plays: 60 - i * 7 })),
    collection: { songs: 2000, albums: 180, artists: 96, genres: 14, playlists: 7, duration_ms: minutes(8940), downloads: 640 },
  });
  const libraryStats = () => ({
    totals: { tracks: 1204, artists: 96, albums: 180, bytes: 48e9, listening_ms: minutes(4800), listening_known: 1204 },
    top_artists: [{ name: 'Saint Ivory', tracks: 84 }, { name: 'Nadia Velez', tracks: 51 }],
    top_albums: [{ name: 'Northern Velvet', artist: 'Saint Ivory', tracks: 12 }],
    top_genres: { entries: [{ name: 'Indie Pop', tracks: 300 }], known: 900, unknown: 304 },
    providers: [{ name: 'qobuz', tracks: 700 }, { name: 'tidal', tracks: 504 }], formats: [{ name: 'flac', tracks: 1204 }],
  });
  const stats = (doc) => {
    api.get_listener_profile = async () => doc;
    api.get_stats = async () => libraryStats();
    api.list_network_destinations = async () => [];
    switchView('stats');
  };
  const scenes = {
    'page-album': () => open('https://open.spotify.com/album/scene',
      ['Northern Velvet', 'Saint Ivory', art(), '', '', null, '', '', '', null, null, false, '', '2024-05-17', 12], tracks(12)),
    'page-playlist': () => open('https://open.spotify.com/playlist/scene',
      [LONG, 'Kei Morita', '', '', 'Songs for the drive home, collected over one long summer.', 1240, 'Kei Morita', '', 'Spotify'], tracks(130)),
    'page-artist': () => open('https://open.spotify.com/artist/scene',
      ['Saint Ivory', '', art(), '', '', 88000, '', '', '', 412000, 320, true, 'A band from the north.', '', 48, '', [], art()], tracks(48)),
    'page-track': () => open('https://open.spotify.com/track/s0',
      ['Road Song 1', 'Saint Ivory', '', '', '', null, '', '', '', null, null, false, '', '2024-05-17', 1], tracks(1, { isrc: 'XX0000000001', genre: 'Folk' })),
    stats: () => stats(profile()),
    'stats-empty': () => stats({ status: 'ok', empty: true }),
  };
  const scene = Object.entries(scenes).find(([key]) => key === name)?.[1];
  if (!api || !scene) return;
  const start = () => {
    document.documentElement.setAttribute('data-scene', name);
    scene();
    setTimeout(() => document.documentElement.setAttribute('data-scene-ready', ''), 800);
  };
  if (document.readyState === 'complete') setTimeout(start, 300);
  else window.addEventListener('load', () => setTimeout(start, 300));
})();

// Radio: its three tabs, full (`?scene=radio`) and empty (`radio-empty`).
(function () {
  'use strict';
  const name = new URLSearchParams(location.search).get('scene');
  const api = window.pywebview?.api;
  if (!api || !['radio', 'radio-empty'].includes(name)) return;
  const full = name === 'radio';
  const LONG = 'An Extraordinarily Long Title That Keeps Going Well Past Where Any Column Could Hold It (Deluxe Anniversary Remaster)';
  const station = (n, i) => ({ uuid: `u${i}`, name: n, url: `https://radio.invalid/${i}`, country: 'Italy', tags: ['jazz', 'news'], bitrate: 128, codec: 'MP3', favicon: '' });
  const stations = ['Jazz Harbour', 'Radio Orchard', LONG, 'Northern Signal', 'Paper Moon FM', 'Slow Fire'].map(station);
  const episode = (n, i, progress = {}) => ({
    key: `podcast:s1:${i}`, url: `https://radio.invalid/e${i}.mp3`, title: n, show: 'The Quiet Hours', show_id: 's1',
    published_ms: 1768400000000 - i * 86400000, duration_s: 1800, progress, description: 'A walk through the records of the week, with the stories behind them.',
  });
  const episodes = [episode('Glass River', 0), episode(LONG, 1), episode('Echoes of summer', 2, { position: 1080 }), episode('Honey Moon', 3, { position: 1800, played: true })];
  const book = (id, title, author, progress) => ({ id, title, author, cover_path: '', duration_s: 30000, progress });
  const books = [book('b1', 'The Harbour', 'Nadia Velez', {}), book('b2', 'Night Ferry', 'Marco Bellini', { position: 29280, updated_ms: 1 }), book('b3', LONG, 'Kei Morita', {})];
  api.spoken_status = async () => ({
    status: 'ok', enabled: true, radio_country: 'IT', stations: full ? stations : [],
    podcasts: full ? [{ id: 's1', title: 'The Quiet Hours', author: 'Saint Ivory', episode_count: 4, auto_download: true }] : [],
    new_episodes: full ? episodes.slice(0, 3) : [], audiobook_folders: full ? ['/Scene/Audiobooks'] : [], books: full ? books : [],
  });
  api.radio_top = async () => ({ status: 'ok', stations: stations.slice(1, 4) });
  api.radio_countries = async () => ({ status: 'ok', countries: [{ code: 'IT' }, { code: 'FR' }] });
  api.get_track_thumbs = async () => ({});
  api.podcast_downloads_status = async () => ({ status: 'error' });
  api.podcast_show = async () => ({ status: 'ok', show: { id: 's1', title: 'The Quiet Hours', author: 'Saint Ivory', description: 'Records, and the stories behind them.', auto_download: true, episodes } });
  api.audiobook_book = async () => ({ status: 'ok', book: {
    ...books[1], parts: [{ path: '/Scene/1.m4b', title: 'Night Ferry', duration_s: 30000 }],
    chapters: ['Departure', 'The crossing', LONG, 'Arrival'].map((title, i) => ({ title, part: 0, start: i * 7500, book_start: i * 7500 })),
    bookmarks: [{ id: 'm1', part: 0, position: 4000, label: 'Night Ferry · 1:06:40' }],
  } });
  const start = () => {
    document.documentElement.setAttribute('data-scene', name);
    switchView('radio');
    setTimeout(() => document.documentElement.setAttribute('data-scene-ready', ''), 800);
  };
  if (document.readyState === 'complete') setTimeout(start, 300);
  else window.addEventListener('load', () => setTimeout(start, 300));
})();
