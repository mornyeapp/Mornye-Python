// js/settings.js — settings helpers, sortable lists, the service tables
// (ALL_SERVICES), per-service quality, HC chips, extension checks, and the
// shared track/page state.
// Part of the app script: see the note at the top of app.js.

// ── Settings helpers ─────────────────────────────────────────────────────────
function onTNChange() {
  $('album-track-row').style.display = $('config-track-numbers').checked ? 'flex' : 'none';
}
function onLyricsChange() {
  const on = $('config-lyrics').checked;
  $('lyrics-prov-wrap').style.opacity = on ? '1' : '.4';
  $('lyrics-prov-wrap').style.pointerEvents = on ? '' : 'none';
}
function onEnrichChange() {
  const on = $('config-enrich').checked;
  $('enrich-prov-wrap').style.opacity = on ? '1' : '.4';
  $('enrich-prov-wrap').style.pointerEvents = on ? '' : 'none';
}
function onPostChange() {
  $('post-cmd-row').style.display = $('config-post-action').value === 'command' ? 'flex' : 'none';
}
// Formats that carry no bitrate knob — must match core/transcode.LOSSLESS_FORMATS.
const LOSSLESS_TRANSCODE_FORMATS = ['flac', 'alac', 'wav', 'aiff', 'wavpack', 'tta'];

function onTranscodeChange() {
  const fmt = $('config-transcode') ? $('config-transcode').value : 'none';
  const on = fmt !== 'none';
  document.querySelectorAll('.transcode-opt').forEach(row => {
    row.style.display = on ? 'flex' : 'none';
  });
  // Bitrate is meaningless for a lossless target: the encoder re-encodes the
  // samples untouched, so the row would offer a setting that does nothing.
  const lossy = on && !LOSSLESS_TRANSCODE_FORMATS.includes(fmt);
  document.querySelectorAll('.transcode-lossy').forEach(row => {
    row.style.display = lossy ? 'flex' : 'none';
  });
}

// Replacing a fake Hi-Res file means first knowing it is one, so the
// replace toggle only exists while the check is on. Hidden rather than
// disabled: an off check makes the setting inapplicable, not unavailable.
function onDolbyAc3Change() {
  const on = $('config-dolby-ac3')?.checked === true;
  document.querySelectorAll('.dolby-ac3-opt').forEach(row => {
    row.style.display = on ? 'flex' : 'none';
  });
}

function onVerifyHiresChange() {
  const on = $('config-verify-hires') ? $('config-verify-hires').checked : false;
  document.querySelectorAll('.verify-hires-opt').forEach(row => {
    row.style.display = on ? 'flex' : 'none';
  });
  // Clearing the nested toggle is the whole point of doing this here. The
  // backend reads "replace" as implying "verify" (one cannot act on a
  // finding it never made), so a checkbox left on behind a hidden row
  // would switch the check the user just turned off straight back on.
  if (!on && $('config-redownload-fake-hires')) {
    $('config-redownload-fake-hires').checked = false;
  }
}

// ── Sortable lists ───────────────────────────────────────────────────────────
function makeSortable(el) {
  let drag = null;
  let startingOrder = [];
  function onDS(e) {
    drag = e.currentTarget;
    startingOrder = [...el.querySelectorAll('.sort-item')].map(item => item.dataset.value);
    setTimeout(() => drag?.classList.add('dragging'), 0);
  }
  function onDE() {
    drag?.classList.remove('dragging');
    el.querySelectorAll('.sort-item').forEach(i => i.classList.remove('drag-over'));
    drag = null;
    renumberList(el);
    if (el.id === 'services-list') {
      refreshServicePriorityIndicators();
    }
    if ([...el.querySelectorAll('.sort-item')].some((item, i) => item.dataset.value !== startingOrder[i])) {
      saveSettingList(el.id);
    }
  }
  function onDO(e) {
    e.preventDefault();
    if (!drag || drag.parentElement !== el) return;
    const items = [...el.querySelectorAll('.sort-item:not(.dragging)')];
    const after = items.find(i => e.clientY < i.getBoundingClientRect().top + i.getBoundingClientRect().height / 2);
    items.forEach(i => i.classList.remove('drag-over'));
    if (after) { after.classList.add('drag-over'); el.insertBefore(drag, after); }
    else el.appendChild(drag);
  }
  const apply = () => {
    el.querySelectorAll('.sort-item').forEach(item => {
      item.setAttribute('draggable', 'true');
      item.removeEventListener('dragstart', onDS); item.removeEventListener('dragend', onDE);
      item.addEventListener('dragstart', onDS); item.addEventListener('dragend', onDE);
    });
  };
  el.addEventListener('dragover', onDO);
  el.addEventListener('dragleave', e => {
    if (!el.contains(e.relatedTarget)) el.querySelectorAll('.sort-item').forEach(i => i.classList.remove('drag-over'));
  });
  apply(); return apply;
}

// ── Data definitions ─────────────────────────────────────────────────────────
const ALL_SERVICES = [
  { id:'tidal',       label:'Tidal',          badge:'FLAC', on:true,  icon:'T',  iconClass:'tidal', iconFile:'tidal_l.png' },
  { id:'qobuz',       label:'Qobuz',          badge:'FLAC', on:true,  icon:'Q',  iconClass:'qobuz', iconFile:'qbz.png' },
  { id:'deezer',      label:'Deezer',         badge:'FLAC', on:true,  icon:'D',  iconClass:'deezer', iconFile:'dzr.png' },
  { id:'amazon',      label:'Amazon Music',   badge:'FLAC', on:true,  icon:'AM', iconClass:'amazon', iconFile:'amzn.png' },
  { id:'joox',        label:'Joox',           badge:'FLAC', on:false, icon:'JX', iconClass:'joox', iconFile:'joox.svg' },
  { id:'netease',     label:'NetEase',        badge:'FLAC', on:false, icon:'NE', iconClass:'netease', iconFile:'netease.svg' },
  { id:'migu',        label:'Migu',           badge:'FLAC', on:false, icon:'MG', iconClass:'migu', iconFile:'migu.jpeg' },
  { id:'kuwo',        label:'Kuwo',           badge:'FLAC', on:false, icon:'KW', iconClass:'kuwo', iconFile:'kuwo.png' },
  { id:'soundcloud',  label:'SoundCloud',     badge:'MP3',  on:false, icon:'SC', iconClass:'soundcloud', iconFile:'soundcloud.svg' },
  { id:'youtube',     label:'YouTube Music',  badge:'M4A',  on:false, icon:'YT', iconClass:'youtube', iconFile:'youtube.svg' },
  { id:'apple',       label:'Apple Music',    badge:'M4A',  on:false, icon:'AM', iconClass:'apple', iconFile:'am.png' },
  { id:'pandora',     label:'Pandora',        badge:'MP3',  on:false, icon:'P',  iconClass:'pandora', iconFile:'pandora.svg' },
];
//: Logos shipped for services that come from extensions rather than the
//: built-in list (ids as get_download_services() names them).
const EXTENSION_SERVICE_ICONS = {
  beatport: 'beatport.png',
  jellyfin: 'jellyfin.png',
  jiosaavn: 'jiosaavn.png',
  'melon-music': 'melon-music.png',
  'bugs-music': 'bugs-music.png',
  'genie-music': 'genie-music.png',
};
const ALL_LYRICS = [
  { id:'apple',      label:'Apple Music',on:true, iconFile:'am.png', iconClass:'apple' },
  { id:'binilyrics', label:'BiniLyrics', on:true, icon:'BL', iconClass:'binilyrics', iconFile:'binilyrics.svg' },
  { id:'lrclib',     label:'LRCLib',     on:true,  iconFile:'lrclib.png', iconClass:'lrclib' },
  { id:'lyricsplus', label:'LyricsPlus', on:false, icon:'LP', iconClass:'lyricsplus', iconFile:'lyricsplus.svg' },
  { id:'lrcred',     label:'lrc.red',    on:false, icon:'LR', iconClass:'lrcred', iconFile:'lrcred.svg' },
  { id:'unison',     label:'Unison',     on:false, icon:'UN', iconClass:'unison', iconFile:'unison.png' },
  { id:'jiosaavn',   label:'JioSaavn',   on:false, icon:'JS', iconClass:'jiosaavn', iconFile:'jiosaavn.png' },
  { id:'kugou',      label:'KuGou',      on:false, icon:'KG', iconClass:'kugou', iconFile:'kugou.png' },
  { id:'qq',         label:'QQ Music',   on:false, icon:'QQ', iconClass:'qq', iconFile:'qq.png' },
  { id:'genius',     label:'Genius',     on:false, icon:'GE', iconClass:'genius', iconFile:'genius.png' },
  { id:'spotify',    label:'Spotify',    on:false, iconFile:'spotify.svg', iconClass:'spotify' },
];
const ALL_ENRICH = [
  { id:'deezer',     label:'Deezer',     on:true, iconFile:'dzr.png', iconClass:'deezer' },
  { id:'apple',      label:'Apple Music',on:true, iconFile:'am.png', iconClass:'apple' },
];

const SETTINGS_STORAGE_KEY = 'mornye-settings';
const DEFAULT_SETTINGS = {
  theme: 'auto',
  accent: 'amber',
  density: 'comfortable',
  start_page: 'home',
  player_off: false,
  sound_enabled: true,
  notification_sound: true,
  preview_volume: 100,
  font: "'Inter', -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif",
  quality: 'LOSSLESS',
  allow_fallback: false,
  fallback_services: true,
  ask_provider_before_download: false,
  lyrics: true,
  enrich_metadata: true,
  save_animated_artwork: false,
  animated_artwork_api_url: 'https://artwork.m8tec.top',
  filename_format: '{title} - {artist}',
  use_track_numbers: false,
  use_album_track_numbers: false,
  use_artist_subfolders: true,
  use_album_subfolders: true,
  album_folder_year: false,
  create_playlist_subfolders: true,
  library_scan_dirs: '',
  first_artist_only: false,
  artist_separator: '',
  track_max_retries: 0,
  post_download_action: 'none',
  post_download_command: '',
  transcode_to: 'none',
  transcode_bitrate: '320k',
  transcode_keep_original: false,
  dolby_to_ac3: true,
  dolby_ac3_keep_original: true,
  verify_hires: false,
  redownload_fake_hires: false,
  check_clean_edits: false,
  // Per-service quality id from each extension's manifest qualityOptions,
  // e.g. { amazon: 'ac4' }. Missing = use the global tier.
  extension_quality: {},
  acoustid_api_key: '',
  loop: 0,
  log_level: 'INFO',
  max_concurrent_downloads: 2,
  metadata_delay_min_s: 0,
  metadata_delay_max_s: 0,
  provider_delay_min_s: 0,
  provider_delay_max_s: 0,
  auto_rate_limit_cooldown: true,
  services: ['tidal','qobuz','deezer','amazon','joox','netease','migu','kuwo','apple','soundcloud','youtube','pandora'],
  lyrics_providers: ['apple', 'binilyrics', 'lrclib'],
  apple_lyrics_word_by_word: true,
  enrich_providers: ['deezer','apple'],
};

// Ensure the version is populated even if pywebview API isn't ready yet
async function fetchVersionWithRetry(retries = 10, delayMs = 200) {
  for (let i = 0; i < retries; i++) {
    try {
      if (window.pywebview?.api && typeof window.pywebview.api.get_version === 'function') {
        const local = await window.pywebview.api.get_version();
        // The version on show is the published one on PyPI — what `pip
        // install mornye` gives you — with the local build's own number as
        // the fallback when PyPI cannot be reached.
        let v = local;
        try {
          const pypi = await window.pywebview.api.get_pypi_version?.();
          if (pypi?.version) v = pypi.version;
        } catch (e) { /* offline: keep the local version */ }
        const label = v && v !== 'unknown' ? `v${v}` : 'v...';
        for (const id of ['tb-version', 'hero-version', 'sb-version']) {
          const el = document.getElementById(id);
          if (el) el.innerText = label;
        }
        if (v && v !== 'unknown' && v !== '...') {
          await checkLatestVersion(v);
        }
        return;
      }
    } catch (e) {
      /* ignore */
    }
    await new Promise(r => setTimeout(r, delayMs));
  }
}

document.addEventListener('DOMContentLoaded', () => fetchVersionWithRetry(20, 200));

const UPDATE_RELEASE_URL = 'https://github.com/mornyeapp/Mornye-Python/releases';

function normalizeVersionString(version) {
  return String(version || '').trim().replace(/^v/i, '');
}

function compareVersionStrings(a, b) {
  const normalize = (value) => String(value || '').split(/[.\-+]/).map(part => {
    const num = Number(part);
    return Number.isNaN(num) ? part : num;
  });
  const partsA = normalize(a);
  const partsB = normalize(b);
  const maxLen = Math.max(partsA.length, partsB.length);

  for (let i = 0; i < maxLen; i++) {
    const partA = partsA[i] !== undefined ? partsA[i] : 0;
    const partB = partsB[i] !== undefined ? partsB[i] : 0;

    if (typeof partA === 'number' && typeof partB === 'number') {
      if (partA !== partB) return partA > partB ? 1 : -1;
      continue;
    }

    const aStr = String(partA);
    const bStr = String(partB);
    if (aStr !== bStr) return aStr > bStr ? 1 : -1;
  }
  return 0;
}

function showUpdateBadge(latestVersion, publishedAt) {
  const tbBadge = document.getElementById('tb-update-badge');
  const heroBadge = document.getElementById('hero-update-badge');
  const title = latestVersion ? `Update available: v${latestVersion}` : 'Update available';
  if (tbBadge) {
    tbBadge.title = publishedAt ? `${title}\nReleased: ${publishedAt}` : title;
    tbBadge.classList.remove('hidden');
  }
  if (heroBadge) {
    heroBadge.title = publishedAt ? `${title}\nReleased: ${publishedAt}` : title;
    heroBadge.classList.remove('hidden');
  }
  // Neither badge above shows (the title bar is hidden in a browser, the
  // hero is hidden on Home): the sidebar's version label
  // carries an "Update" pill instead (css/shell.css), and Settings → System
  // says which version is waiting.
  const sbVersion = document.getElementById('sb-version');
  if (sbVersion) {
    sbVersion.classList.add('has-update');
    sbVersion.title = `${title} — click to update`;
  }
  const detail = document.getElementById('update-row-detail');
  if (detail && latestVersion) detail.textContent = `Mornye ${latestVersion} is available.`;
}

async function openReleasePage() {
  if (window.pywebview?.api?.open_url) {
    window.pywebview.api.open_url(UPDATE_RELEASE_URL);
  } else {
    window.open(UPDATE_RELEASE_URL, '_blank');
  }
}

// ── Self-update (core/self_update.py) ──────────────────────────────────
// The badge no longer only opens the release page: Mornye updates itself
// the way it was installed, and says which way that is before it starts.
const UPDATE_HOW = {
  'macos-app': 'the new .dmg is downloaded and Mornye.app is replaced; Mornye then reopens.',
  'windows-installer': 'the new installer runs over this copy; Mornye then reopens.',
  'windows-exe': 'Mornye-Windows.exe is replaced with the new one; Mornye then reopens.',
  'appimage': 'the AppImage is replaced with the new one; Mornye then reopens.',
  'binary': 'this Mornye file is replaced with the new one.',
  pip: 'pip upgrades the mornye package.',
  pipx: 'pipx upgrades Mornye.',
  uv: 'uv upgrades the Mornye tool.',
};
let updateToastId = null;
let updateCanRestart = false;

async function openUpdateDialog() {
  const api = window.pywebview?.api;
  if (!api?.get_update_info) { openReleasePage(); return; }
  let info;
  try {
    info = await api.get_update_info();
  } catch (e) {
    openReleasePage();
    return;
  }
  if (!info?.latest) { toastMgr.error(info?.error || 'Could not check for updates.'); return; }
  if (!info.available) { toastMgr.info(`Mornye ${info.current} is up to date.`); return; }
  if (!info.auto) {
    if (await askConfirm(info.hint || 'Download it from the release page.',
      { title: `Mornye ${info.latest} is available`, ok: 'Open release page' })) openReleasePage();
    return;
  }
  updateCanRestart = !!info.can_restart;
  const how = UPDATE_HOW[info.mode] || 'Mornye replaces itself with the new version.';
  if (!(await askConfirm(`Installed as: ${info.label}. To update, ${how}`,
    { title: `Update Mornye ${info.current} → ${info.latest}?`, ok: 'Update now' }))) return;
  let res;
  try {
    res = await api.start_update();
  } catch (e) {
    res = { status: 'error', error: String(e?.message || e) };
  }
  if (res?.status !== 'ok') { toastMgr.error(res?.error || 'Could not start the update.'); return; }
  updateToastId = toastMgr.loading('Starting the update…', { title: 'Updating Mornye' });
}

window.app_update_progress = (p) => {
  if (!p) return;
  const text = p.percent >= 0 ? `${p.message} ${p.percent}%` : p.message;
  const el = updateToastId && document.getElementById(updateToastId);
  const msg = el && el.querySelector('.toast-message');
  if (msg) msg.textContent = text;
  else updateToastId = toastMgr.loading(text, { title: 'Updating Mornye' });
};

// Watchtower recreates the container this page talks to: wait until the
// server has gone and answers again (or reports another version), then load
// the new one. Ten minutes covers a slow image pull.
async function waitForServerAndReload(message) {
  const api = window.pywebview?.api;
  const before = await api?.get_version?.().catch(() => '');
  const toastId = toastMgr.loading(message, { title: 'Updating Mornye' });
  let wentAway = false;
  const deadline = Date.now() + 10 * 60 * 1000;
  while (Date.now() < deadline) {
    await new Promise(r => setTimeout(r, 3000));
    let now = null;
    try {
      const res = await fetch('/api/get_version', { method: 'POST', credentials: 'same-origin',
        headers: { 'Content-Type': 'application/json' }, body: '[]' });
      if (res.ok) now = await res.json();
    } catch (e) { /* server is down: the container is being replaced */ }
    if (now === null) { wentAway = true; continue; }
    const version = typeof now === 'object' && now !== null ? (now.result ?? now.version ?? '') : now;
    if (wentAway || (version && before && version !== before)) { location.reload(); return; }
  }
  toastMgr.dismiss(toastId);
  toastMgr.warning('Mornye did not come back yet. Reload the page in a while.');
}

window.app_update_finished = async (r) => {
  if (updateToastId) toastMgr.dismiss(updateToastId);
  updateToastId = null;
  if (!r?.ok) { toastMgr.error(r?.message || 'The update failed.'); return; }
  if (r.reload) { waitForServerAndReload(r.message); return; }
  if (r.restart && updateCanRestart && window.pywebview?.api?.restart_after_update) {
    if (await askConfirm(r.message, { title: 'Update installed', ok: 'Restart now', cancel: 'Later' })) {
      window.pywebview.api.restart_after_update();
    }
    return;
  }
  toastMgr.success(r.message);
};

async function checkLatestVersion(currentVersion) {
  const normalizedCurrent = normalizeVersionString(currentVersion);
  if (!normalizedCurrent || normalizedCurrent === 'unknown' || normalizedCurrent === '...') return;
  if (!window.pywebview?.api || typeof window.pywebview.api.get_latest_version !== 'function') return;

  try {
    const info = await window.pywebview.api.get_latest_version();
    const latestVersion = normalizeVersionString(info?.latest_version);
    if (latestVersion && compareVersionStrings(latestVersion, normalizedCurrent) > 0) {
      showUpdateBadge(latestVersion, info?.published_at || '');
    }
  } catch (error) {
    console.warn('Failed to check for updates:', error);
  }
}

function buildSortItem(item, index) {
  const d = document.createElement('div');
  d.className = `sort-item ${item.on ? '' : 'inactive'}`;
  d.dataset.value = item.id;
  
  const iconHtml = item.iconFile
    ? `<span class="svc-icon ${item.iconClass} icon-image"><img src="assets/icons/${item.iconFile}" alt="${item.label}" data-onerror="this.onerror=null; this.src='assets/icons/${item.id}.png';"></span>`
    : item.icon ? `<span class="svc-icon ${item.iconClass}">${item.icon}</span>` : '';
  
  // Add the number (index + 1) and the checkbox
  if (item.title) d.title = `Provided by ${item.title}`;
  d.innerHTML = `
    <span class="priority-num">${index + 1}</span>
    <span class="drag-h">⠿</span>
    ${iconHtml}
    <input type="checkbox" ${item.on ? 'checked' : ''} data-onclick="event.stopPropagation(); toggleItemActive(this)">
    <span class="svc-name">${item.label}</span>
    ${item.badge ? `<span class="svc-badge">${item.badge}</span>` : ''}
  `;
  d.querySelector('input')?.setAttribute('aria-label', `Use ${d.querySelector('.svc-name')?.textContent || item.id}`);
  return d;
}

function buildServiceSortItem(item, index) {
  const d = document.createElement('div');
  d.className = `sort-item service-sort-item ${item.on ? '' : 'inactive'}`;
  d.dataset.value = item.id;
  if (item.title) d.title = `Provided by ${item.title}`;
  // A logo shipped with the app, else the one the extension itself ships
  // (iconUrl, a data URL from get_download_services), else two letters.
  const iconHtml = item.iconFile
    ? `<span class="svc-icon ${item.iconClass} icon-image"><img src="assets/icons/${item.iconFile}" alt="" data-onerror="this.onerror=null; this.src='assets/icons/${item.id}.png';"></span>`
    : item.iconUrl && /^data:image\//.test(item.iconUrl)
      ? `<span class="svc-icon ${item.iconClass} icon-image"><img src="${escHtml(item.iconUrl)}" alt=""></span>`
      : item.icon ? `<span class="svc-icon ${item.iconClass}">${escHtml(item.icon)}</span>` : '';
  d.innerHTML = `
    <span class="priority-num">${index + 1}</span>
    <span class="drag-h" aria-hidden="true">⠿</span>
    ${iconHtml}
    <span class="svc-name">${escHtml(item.label)}</span>
    <span class="service-order-status"></span>
    ${item.badge ? `<span class="svc-badge">${escHtml(item.badge)}</span>` : ''}
    <div class="service-row-actions">
      <button type="button" class="service-move" data-onclick="moveService(this, -1)" aria-label="Move ${escHtml(item.label)} up" title="Move up">↑</button>
      <button type="button" class="service-move" data-onclick="moveService(this, 1)" aria-label="Move ${escHtml(item.label)} down" title="Move down">↓</button>
      <label class="service-enable" title="${item.on ? 'Enabled download source' : 'Enable download source'}">
        <input type="checkbox" ${item.on ? 'checked' : ''} data-onchange="onServiceEnabledChange(this)" aria-label="Enable ${escHtml(item.label)} as a download source">
        <span>${item.on ? 'On' : 'Off'}</span>
      </label>
    </div>`;
  d.querySelector('input')?.setAttribute('aria-label', `Use ${d.querySelector('.svc-name')?.textContent || item.id}`);
  return d;
}

function refreshServicePriorityIndicators() {
  const el = $('services-list');
  if (!el) return;
  let activeRank = 0;
  el.querySelectorAll('.service-sort-item').forEach((item, index) => {
    const enabled = item.querySelector('input[type="checkbox"]')?.checked;
    item.querySelector('.priority-num').textContent = String(index + 1).padStart(2, '0');
    const status = item.querySelector('.service-order-status');
    if (enabled) {
      activeRank += 1;
      status.textContent = activeRank === 1 ? 'Primary' : `Fallback ${activeRank - 1}`;
      item.classList.toggle('service-primary', activeRank === 1);
    } else {
      status.textContent = 'Disabled';
      item.classList.remove('service-primary');
    }
    item.querySelectorAll('.service-move').forEach((button, moveIndex) => {
      button.disabled = moveIndex === 0 ? index === 0 : index === el.children.length - 1;
    });
    const enableLabel = item.querySelector('.service-enable span');
    if (enableLabel) enableLabel.textContent = enabled ? 'On' : 'Off';
  });
  const count = el.querySelectorAll('input[type="checkbox"]:checked').length;
  const summary = $('services-summary');
  if (summary) summary.textContent = `${count} enabled · first enabled source is tried first`;
  // Lists are drawn once while this file loads, before settings-save.js.
  if (typeof applyLockedSettings === 'function') applyLockedSettings();
}

function moveService(button, direction) {
  const item = button.closest('.service-sort-item');
  const list = $('services-list');
  const target = direction < 0 ? item?.previousElementSibling : item?.nextElementSibling;
  if (!item || !target || !list) return;
  if (direction < 0) list.insertBefore(item, target);
  else list.insertBefore(target, item);
  refreshServicePriorityIndicators();
  saveSettingList('services-list');
}

function onServiceEnabledChange(input) {
  const item = input.closest('.service-sort-item');
  if (item) item.classList.toggle('inactive', !input.checked);
  refreshServicePriorityIndicators();
  saveSettingList('services-list');
}

function toggleItemActive(cb) {
  const item = cb.closest('.sort-item');
  item.classList.toggle('inactive', !cb.checked);
  saveSettingList(item.parentElement.id);
}

function populateList(id, items) {
  const el = $(id); el.innerHTML = '';
  items.forEach((i, idx) => el.appendChild(
    id === 'services-list' ? buildServiceSortItem(i, idx) : buildSortItem(i, idx)
  ));
  makeSortable(el);
  if (id === 'services-list') refreshServicePriorityIndicators();
  if (typeof applyLockedSettings === 'function') applyLockedSettings();
}
function getChecked(id) {
  return [...$(id).querySelectorAll('.sort-item')]
    .filter(el => el.querySelector('input[type="checkbox"]').checked)
    .map(el => el.dataset.value);
}

// The download sources are the installed extensions and nothing else: the
// list starts empty and refreshInstalledServices() fills it from the
// backend. A fresh install with no extension shows that, not twelve
// services that could only fail.
function showServicesPlaceholder(message, withLink = false) {
  const el = $('services-list');
  if (!el) return;
  const link = withLink
    ? ` <a href="#" data-onclick="openExtensionsSettings(); return false;">Extensions</a>.`
    : '';
  el.innerHTML = `<div class="s-label u-fs-11_5 u-p-6-2">${escHtml(message)}${link}</div>`;
}

showServicesPlaceholder('Reading the installed extensions…');
populateList('lyrics-list',   ALL_LYRICS.map(x => ({ ...x, badge: null })));
populateList('enrich-list',   ALL_ENRICH.map(x => ({ ...x, badge: null })));

// ALL_SERVICES above is presentation only — the icon, the badge, the label —
// and it paints instantly so Settings is never empty. What can actually be
// downloaded from is decided by the installed extensions, which only the
// backend knows: refreshInstalledServices() replaces the list with those,
// exactly as the interactive wizard does (both read
// extensions/catalog.installed_download_services).
// The backend installed or removed extensions (startup install finished, a
// registry was added): the provider list and the Extensions page re-read.
window.app_extensions_changed = function () {
  refreshInstalledServices();
  refreshLyricsExtensions();
  refreshEnrichExtensions();
  if ($('view-extensions')?.classList.contains('active')) {
    loadExtensionSettings?.();
    loadExtensionHealth?.();
  }
  if ($('view-settings')?.classList.contains('active')) loadExtensionCount?.();
};

// The lyrics providers saved last, so an extension's entry ("ext:jellyfin")
// keeps its place and tick even though the list is drawn before the backend
// has said which extensions are installed.
let lastAppliedLyrics = null;
//: The same for the metadata providers ("flacora:musicbrainz").
let lastAppliedEnrich = null;

// Extensions of type lyrics_provider (core/extension_lyrics.py) join the
// built-in lyrics providers, off by default, ranked like any other.
async function refreshLyricsExtensions() {
  const api = window.pywebview?.api;
  if (typeof api?.get_lyrics_extensions !== 'function' || !$('lyrics-list')) return;
  let rows;
  try {
    rows = (await api.get_lyrics_extensions())?.extensions || [];
  } catch (e) {
    return;
  }
  // Not from before a save that is changing this list.
  if (typeof settingsSettled === 'function') await settingsSettled();
  const el = $('lyrics-list');
  const shown = [...el.querySelectorAll('.sort-item')].map((x) => x.dataset.value);
  const wanted = getChecked('lyrics-list');
  (lastAppliedLyrics || []).forEach((id, i) => {
    if (!shown.includes(id) && rows.some((r) => r.id === id)) {
      wanted.splice(Math.min(i, wanted.length), 0, id);
    }
  });
  const builtIn = ALL_LYRICS.map((x) => ({ ...x, badge: null }));
  const fromExtensions = rows.map((r) => ({
    id: r.id, label: escHtml(r.label), on: false, icon: 'EX', iconClass: 'ext',
    title: `the ${r.label} extension`,
  }));
  populateList('lyrics-list', [...builtIn, ...fromExtensions]);
  applyListState('lyrics-list', wanted);
}

// Flacora metadata extensions (api get_metadata_extensions) join the
// built-in metadata providers, off by default: picked, they run on each
// FLAC after Mornye has tagged it, in this list's order.
async function refreshEnrichExtensions() {
  const api = window.pywebview?.api;
  if (typeof api?.get_metadata_extensions !== 'function' || !$('enrich-list')) return;
  let rows;
  try {
    rows = (await api.get_metadata_extensions())?.extensions || [];
  } catch (e) {
    return;
  }
  // Not from before a save that is changing this list.
  if (typeof settingsSettled === 'function') await settingsSettled();
  const el = $('enrich-list');
  const shown = [...el.querySelectorAll('.sort-item')].map((x) => x.dataset.value);
  const wanted = getChecked('enrich-list');
  (lastAppliedEnrich || []).forEach((id, i) => {
    if (!shown.includes(id) && rows.some((r) => r.id === id)) {
      wanted.splice(Math.min(i, wanted.length), 0, id);
    }
  });
  const builtIn = ALL_ENRICH.map((x) => ({ ...x, badge: null }));
  const fromExtensions = rows.map((r) => ({
    id: r.id, label: escHtml(r.label), on: false, icon: 'FL', iconClass: 'ext',
    title: `the ${r.label} extension, run on the FLAC after tagging`,
  }));
  populateList('enrich-list', [...builtIn, ...fromExtensions]);
  applyListState('enrich-list', wanted);
}

async function refreshInstalledServices() {
  if (typeof window.pywebview?.api?.get_download_services !== 'function') {
    // An older backend that cannot say what is installed: the built-in list.
    populateList('services-list', ALL_SERVICES);
    applyListState('services-list', lastAppliedServices);
    return;
  }
  let services;
  try {
    const result = await window.pywebview.api.get_download_services();
    services = result?.services;
  } catch (e) {
    console.warn('[services] could not read the installed providers:', e);
    showServicesPlaceholder('Could not read the installed extensions.');
    return;
  }
  // Not from before a save that is changing this list.
  if (typeof settingsSettled === 'function') await settingsSettled();
  // Nothing installed: say so instead of offering sources that cannot work.
  if (!Array.isArray(services) || !services.length) {
    installedServiceRows = [];
    renderExtensionQualityRows();
    showServicesPlaceholder('No download extension is installed yet. Add a registry in', true);
    return;
  }

  installedServiceRows = services;
  renderExtensionQualityRows();

  const known = new Map(ALL_SERVICES.map(x => [x.id, x]));
  const items = services.map(svc => {
    const preset = known.get(svc.id);
    // The JS extension downloads first; the Python one, if any, is its
    // fallback. Say so in the tooltip, and take the badge from what the
    // primary extension's manifest says it delivers.
    const title = serviceTitle(svc);
    const badge = serviceBadge(svc);
    if (preset) return { ...preset, badge: badge || preset.badge, title, iconUrl: svc.icon || '' };
    // A provider this build has no artwork or label for — a third-party
    // extension, most likely. It still belongs in the list, with the logo
    // its extension ships when there is one.
    return {
      id: svc.id,
      label: svc.label || svc.id,
      badge,
      on: false,
      icon: (svc.id || '?').slice(0, 2).toUpperCase(),
      iconFile: EXTENSION_SERVICE_ICONS[svc.id] || '',
      iconUrl: svc.icon || '',
      iconClass: svc.id,
      title,
    };
  });

  populateList('services-list', items);
  // Re-apply what was saved: populateList rebuilt the rows, so the order and
  // the ticks that applySettings() put there are gone with them.
  applyListState('services-list', lastAppliedServices.filter(id => known.has(id) || services.some(s => s.id === id)));
}

//: What applySettings() last put in the services list, so a refresh that
//: arrives after it can restore the user's order instead of the defaults.
let lastAppliedServices = ALL_SERVICES.filter(s => s.on).map(s => s.id);

// ── Per-service quality (extension qualityOptions) ───────────────────────────
// `var`, not `let`: applySettings() can run before this part of the file has
// been evaluated, and a `let` would still be in its temporal dead zone.
//: Rows from get_download_services(), with each service's quality_options.
var installedServiceRows = [];
//: { serviceId: qualityOptionId } — what the user picked per service.
var extensionQualityChoices = {};

function serviceTitle(svc) {
  const exts = svc.extensions || [];
  if (!svc.primary || exts.length < 2) return exts.join(', ');
  const fallback = exts.filter(e => e !== svc.primary);
  return `${svc.primary} (fallback: ${fallback.join(', ')})`;
}

function serviceBadge(svc) {
  const opts = svc.quality_options || [];
  if (!opts.length) return null;
  if (svc.atmos) return 'ATMOS';
  const text = o => `${o.id} ${o.label}`.toLowerCase();
  if (opts.some(o => o.kind === 'lossless' || /flac|lossless|alac/.test(text(o)))) return 'FLAC';
  const first = opts[0];
  const m = /(aac|opus|mp3|m4a)/.exec(text(first));
  return m ? m[1].toUpperCase() : null;
}

function renderExtensionQualityRows() {
  const section = $('ext-quality-section');
  const box = $('ext-quality-rows');
  if (!section || !box) return;
  const rows = (installedServiceRows || []).filter(s => (s.quality_options || []).length > 1);
  section.style.display = rows.length ? '' : 'none';
  box.innerHTML = rows.map(svc => {
    const current = extensionQualityChoices?.[svc.id] || '';
    const opts = [`<option value="">Use global quality</option>`].concat(
      svc.quality_options.map(o =>
        `<option value="${regEscapeHtml(o.id)}" ${o.id === current ? 'selected' : ''} title="${regEscapeHtml(o.description || '')}">${regEscapeHtml(o.label || o.id)}</option>`)
    ).join('');
    return `<div class="extension-quality-row">
      <span class="s-label">${regEscapeHtml(svc.label || svc.id)}<small>${regEscapeHtml(svc.primary || '')}</small></span>
      <select aria-label="Quality for ${regEscapeHtml(svc.label || svc.id)}" data-service="${regEscapeHtml(svc.id)}" data-onchange="onExtensionQualityChange(this)">${opts}</select>
    </div>`;
  }).join('');
  if (typeof applyLockedSettings === 'function') applyLockedSettings();
}

function onExtensionQualityChange(select) {
  const service = select.dataset.service;
  if (!service) return;
  if (select.value) extensionQualityChoices[service] = select.value;
  else delete extensionQualityChoices[service];
  saveSettingKeys(['extension_quality']);
}

function collectExtensionQuality() {
  const out = {};
  for (const [service, id] of Object.entries(extensionQualityChoices || {})) {
    if (id) out[service] = id;
  }
  return out;
}

// ── HC chips ─────────────────────────────────────────────────────────────────
const API_SOURCES = [
  { id:'apple',      type:'apple',      name:'Apple Music Lyrics', url:'' },
  { id:'lyricsplus', type:'lyricsplus', name:'LyricsPlus',          url:'' },
  { id:'lrcred',     type:'lrcred',     name:'lrc.red',             url:'' },
  { id:'lrclib',     type:'lrclib',     name:'LRCLIB',             url:'' },
  { id:'spotify',    type:'spotify',    name:'Spotify Lyrics',     url:'' },
  { id:'binilyrics', type:'binilyrics', name:'BiniLyrics',        url:'' },
  { id:'unison',     type:'unison',     name:'Unison',            url:'' },
  { id:'jiosaavn',   type:'jiosaavn',   name:'JioSaavn',          url:'' },
];
let apiStatusState = {
  checkingSources: {},
  statuses: {},
  // id → {label, url}: the endpoint the check asks (api check_extension_health).
  endpoints: {},
  // id → [{label, url, ok, latency, detail}]: what the last check found.
  results: {},
};

function renderStatusIcon(status) {
  if (status === 'online') return '<span class="status-icon-dot online">✓</span>';
  if (status === 'offline') return '<span class="status-icon-dot offline">✗</span>';
  if (status === 'checking') return '<span class="status-icon-dot checking"></span>';
  return '<span class="status-icon-dot idle"></span>';
}
/**
 * Copies the visible application logs to the clipboard.
 */
function copyLogs() {
    const logArea = $('logArea');
    if (!logArea) {
        logMessage('Error: Log area not found.', 'error');
        return;
    }

    // One line per entry, "time  message". innerText of the flex rows put
    // the time and the message on separate lines.
    const logsText = [...logArea.querySelectorAll('.log-line')].map(line => {
        const time = line.querySelector('.log-ts')?.textContent || '';
        const msg = line.querySelector('.log-msg')?.textContent || '';
        return `${time}  ${msg}`;
    }).join('\n');
    if (!logsText) {
        toastMgr.info('There are no logs to copy.');
        return;
    }

    if (navigator.clipboard) {
        navigator.clipboard.writeText(logsText).then(() => {
            toastMgr.success('Logs copied to clipboard!');
        }).catch(err => {
            toastMgr.error('Error copying logs.');
        });
    } else {
        // Fallback for older browsers
        const textArea = document.createElement("textarea");
        textArea.value = logsText;
        document.body.appendChild(textArea);
        textArea.select();
        document.execCommand("copy");
        document.body.removeChild(textArea);
        toastMgr.info('Logs copied (fallback).');
    }
}

/**
 * Creates the HTML icon markup for a platform or extension type.
 * @param {string} type - The platform or extension identifier.
 * @returns {string} HTML markup containing the corresponding icon.
 */
function renderPlatformIcon(type) {
  if (type === 'extensions') {
    return '<span class="svc-icon icon-glyph extensions">🧩</span>';
  }
  const iconMap = {
    tidal: 'tidal_l.png',
    qobuz: 'qbz.png',
    deezer: 'dzr.png',
    amazon: 'amzn.png',
    apple: 'am.png',
    soundcloud: 'soundcloud.svg',
    pandora: 'pandora.svg',
    youtube: 'youtube.svg',
    musicbrainz: 'musicbrainz_l.png',
    kuwo: 'kuwo.png',
    joox: 'joox.svg',
    netease: 'netease.svg',
    migu: 'migu.jpeg',
    songstats: 'songstats.png',
    ...EXTENSION_SERVICE_ICONS,
  };
  // The provider tables carry their own artwork (LRCLib, lrc.red, Unison,
  // BiniLyrics, …): the Status tab used to show letters for those.
  const known = [...ALL_SERVICES, ...ALL_LYRICS, ...ALL_ENRICH].find(x => x.id === type);
  const iconFile = iconMap[type] || known?.iconFile;
  if (!iconFile) {
    // No artwork shipped for this one. The provider tables already carry a
    // letter glyph for exactly this case; guessing at `${type}.svg` and then
    // at `${type}.png` just put two 404s and a broken-image icon on screen.
    const glyph = known?.icon || (type || '?').slice(0, 2).toUpperCase();
    return `<span class="svc-icon icon-glyph ${type}">${escHtml(glyph)}</span>`;
  }
  return `<span class="svc-icon icon-image ${type}"><img src="assets/icons/${iconFile}" alt="${type}" data-onerror="this.onerror=null; this.src='assets/icons/${type}.png';"></span>`;
}

function flacoraLyricsFor(source) {
  return (flacoraLyricsRows || []).find((row) => lyricsSourceKey(row.display_name) === lyricsSourceKey(source.id));
}

/** A lyrics card's state: online when any of its APIs works, Flacora's
 *  included, as for the providers above. */
function lyricsCardStatus(source) {
  const status = apiStatusState.statuses[source.id] || 'idle';
  if (apiStatusState.checkingSources[source.id] === true) return 'checking';
  return flacoraLyricsFor(source)?.ok === true ? 'online' : status;
}

function buildStatusCard(source) {
  // A Flacora lyrics extension for the same service shows under it.
  const flacora = flacoraLyricsFor(source);
  const shown = lyricsCardStatus(source);
  return `<div class="status-card">
    <div class="status-card-header">
      <div class="status-card-left">
        ${renderPlatformIcon(source.id)}
        <div class="status-card-name">${source.name}</div>
      </div>
      ${renderStatusIcon(shown)}
    </div>
    ${renderCheckLines(lyricsSourceChecks(source.id))}
    ${flacora ? renderCheckLines(flacora.checks) : ''}
  </div>`;
}

/** The endpoint lines under a lyrics card: the last result, else (not
 *  checked yet) the endpoint a check would ask. */
function lyricsSourceChecks(id) {
  const found = apiStatusState.results[id];
  if (found?.length) return found;
  const endpoint = apiStatusState.endpoints[id];
  return endpoint ? [{ ...endpoint, ok: null, latency: -1, detail: '' }] : [];
}

function hostOf(url) {
  try { return new URL(url).hostname; } catch (e) { return url || ''; }
}

/** "lrc.red", "LRCLIB", "lrcred" → one key, to match a lyrics service. */
function lyricsSourceKey(name) {
  return String(name || '').toLowerCase().replace(/[^a-z0-9]/g, '');
}

/** A Flacora lyrics provider with no card of Mornye's own (Musixmatch). */
function buildFlacoraLyricsCard(row) {
  return `<div class="status-card" title="${regEscapeHtml(row.name)}">
    <div class="status-card-header">
      <div class="status-card-left">
        ${renderPlatformIcon(row.service)}
        <div class="status-card-name">${regEscapeHtml(row.display_name)}</div>
      </div>
      ${renderStatusIcon(extensionStatusOf(row))}
    </div>
    ${renderCheckLines(row.checks)}
  </div>`;
}

/** One line per API under a provider: "✓ Zarz API — HTTP 200 · 566 ms". */
function renderCheckLines(checks) {
  return (checks || []).map((c) => {
    const state = c.ok === true ? '✓' : c.ok === false ? '✗' : '·';
    const latency = c.latency >= 0 ? ` · ${c.latency} ms` : '';
    const detail = c.detail ? ` — ${c.detail}` : '';
    return `<div class="s-label u-fs-11" title="${regEscapeHtml(c.url)}">${state} ${regEscapeHtml(c.label)}${regEscapeHtml(detail)}${latency}</div>`;
  }).join('');
}

/** Renders the extension and lyrics provider status cards. */
function renderStatusGrids() {
  renderExtensionStatusGrid();
  const servicesGrid = $('status-services-grid');
  if (servicesGrid) {
    const shown = API_SOURCES.filter((source) => apiStatusState.statuses[source.id] !== 'none');
    const own = new Set(shown.map((source) => lyricsSourceKey(source.id)));
    servicesGrid.innerHTML = shown.map((source) => buildStatusCard(source)).join('')
      + (flacoraLyricsRows || [])
        .filter((row) => !own.has(lyricsSourceKey(row.display_name)))
        .map((row) => buildFlacoraLyricsCard(row))
        .join('');
  }
}

// ── Extension checks (manifest `serviceHealth`, core/health_check.py) ──────
// `var`: renderStatusGrids() runs while this file is still being evaluated.
var extensionStatusRows = [];
// Flacora lyrics extensions (api check_extension_health → lyrics): shown in
// the Lyrics section, under the card of the service they read.
var flacoraLyricsRows = [];
var extensionStatusChecking = false;
var extensionStatusLoaded = false;

function extensionStatusOf(row) {
  if (extensionStatusChecking) return 'checking';
  if (row.ok === true) return 'online';
  if (row.ok === false) return 'offline';
  return 'idle';
}

function renderExtensionStatusGrid() {
  const grid = $('status-extensions-grid');
  if (!grid) return;
  if (!extensionStatusRows.length) {
    grid.innerHTML = `<div class="s-label u-fs-11_5 u-grid-column-1-n1">${
      extensionStatusLoaded
        ? 'No installed extension declares a health check.'
        : 'Loading the installed extensions…'}</div>`;
    return;
  }
  grid.innerHTML = extensionStatusRows.map((row) => {
    const checks = renderCheckLines(row.checks);
    return `<div class="status-card" title="${regEscapeHtml(row.name)}">
      <div class="status-card-header">
        <div class="status-card-left">
          ${renderPlatformIcon(row.service)}
          <div class="status-card-name">${regEscapeHtml(row.display_name)}</div>
        </div>
        ${renderStatusIcon(extensionStatusOf(row))}
      </div>
      ${checks}
    </div>`;
  }).join('');
}

async function loadExtensionStatusList() {
  if (!window.pywebview?.api?.check_extension_health) return;
  try {
    const res = await window.pywebview.api.check_extension_health(null, false);
    // Keep the last result of an extension that is still installed.
    const previous = new Map(extensionStatusRows.map((row) => [row.name, row]));
    extensionStatusRows = (res?.extensions || []).map((row) => previous.get(row.name) || row);
    apiStatusState.endpoints = res?.lyrics_endpoints || apiStatusState.endpoints;
    const previousLyrics = new Map(flacoraLyricsRows.map((row) => [row.name, row]));
    flacoraLyricsRows = (res?.lyrics || []).map((row) => previousLyrics.get(row.name) || row);
  } catch (e) {
    extensionStatusRows = [];
    flacoraLyricsRows = [];
  }
  extensionStatusLoaded = true;
  renderStatusGrids();
}

async function checkExtensions() {
  if (!window.pywebview?.api?.check_extension_health) return { ok: 0, total: 0 };
  extensionStatusChecking = true;
  renderExtensionStatusGrid();
  try {
    const res = await window.pywebview.api.check_extension_health(null, true);
    extensionStatusRows = res?.extensions || [];
    flacoraLyricsRows = res?.lyrics || [];
    apiStatusState.endpoints = res?.lyrics_endpoints || apiStatusState.endpoints;
  } catch (e) {
    extensionStatusRows = extensionStatusRows.map((row) => ({ ...row, ok: false }));
  } finally {
    extensionStatusChecking = false;
    extensionStatusLoaded = true;
    renderStatusGrids();
  }
  return {
    ok: extensionStatusRows.filter((row) => row.ok === true).length,
    total: extensionStatusRows.length,
  };
}

/**
 * Updates the health-check summary label.
 * @param {string} text - The summary text to display.
 */
/** The overall pill from what the cards show: extensions and lyrics. */
//: The pill counts once both checks are in: the lyrics servers' (pushed
//: through updateHealthResults) answer first, the extensions' — with the
//: Flacora ones, which can take seconds — after. Counting each as it came
//: showed a total ("6/8") that then changed.
function updateOverallStatusFromCards() {
  const lyricsChecking = API_SOURCES.some((s) => apiStatusState.checkingSources[s.id] === true);
  if (extensionStatusChecking || lyricsChecking) {
    const el = $('status-overall');
    if (el) {
      el.className = 'status-overall idle';
      el.querySelector('.status-overall-icon').textContent = '…';
      el.querySelector('.status-overall-text').textContent = 'Checking…';
    }
    return;
  }
  setFetchingState('hide');
  // Every card as it shows: a lyrics card is online when any of its APIs
  // is, Flacora's included (buildStatusCard), and the Flacora-only lyrics
  // cards (Musixmatch…) count too.
  const states = [
    ...API_SOURCES.map((source) => lyricsCardStatus(source)),
    ...flacoraLyricsRows
      .filter((row) => !API_SOURCES.some((s) => lyricsSourceKey(s.id) === lyricsSourceKey(row.display_name)))
      .map((row) => (row.ok === true ? 'online' : row.ok === false ? 'offline' : 'idle')),
    ...extensionStatusRows.map((row) => (row.ok === true ? 'online' : row.ok === false ? 'offline' : 'idle')),
  ];
  const done = states.filter((state) => state === 'online' || state === 'offline');
  updateOverallStatus(done.filter((state) => state === 'online').length, done.length);
}

function updateOverallStatus(okCount, totalCount) {
  const el = $('status-overall');
  if (!el) return;
  const online = okCount > 0;
  el.className = `status-overall ${online ? 'online' : 'offline'}`;
  el.querySelector('.status-overall-icon').textContent = online ? '✓' : '✗';
  el.querySelector('.status-overall-text').textContent = totalCount > 0 ? `${okCount}/${totalCount} providers OK` : 'No checks yet';
}

/**
 * Checks the status of all configured providers and extensions.
 * Updates the health-check interface while the check is running and marks all sources offline if the check fails or no backend is available.
 */
function checkAll() {
  setFetchingState('start', 'checking provider status...');
  const sources = API_SOURCES.map((source) => source.id);
  sources.forEach((sourceId) => {
    apiStatusState.checkingSources[sourceId] = true;
    apiStatusState.statuses[sourceId] = 'checking';
  });
  renderStatusGrids();
  // The extensions' own checks run alongside; they answer directly rather
  // than through the pushed updateHealthResults().
  checkExtensions().then(() => updateOverallStatusFromCards());
  updateOverallStatusFromCards();  // "Checking…" until both are in
  if (window.pywebview?.api?.run_health_check) {
    window.pywebview.api.run_health_check(sources).catch(() => {
      setFetchingState('hide');
      sources.forEach((sourceId) => {
        apiStatusState.statuses[sourceId] = 'offline';
        apiStatusState.checkingSources[sourceId] = false;
      });
      renderStatusGrids();
      updateOverallStatusFromCards();
    });
  } else {
    setTimeout(() => {
      sources.forEach((sourceId) => {
        apiStatusState.statuses[sourceId] = 'offline';
        apiStatusState.checkingSources[sourceId] = false;
      });
      renderStatusGrids();
      updateOverallStatusFromCards();
    }, 800);
  }
}

function withTimeout(promise, ms, message) {
  return Promise.race([
    promise,
    new Promise((_, reject) => window.setTimeout(() => reject(new Error(message)), ms)),
  ]);
}

function checkOne(sourceId) {
  apiStatusState.checkingSources[sourceId] = true;
  apiStatusState.statuses[sourceId] = 'checking';
  renderStatusGrids();
  if (window.pywebview?.api?.run_health_check) {
    window.pywebview.api.run_health_check([sourceId]).catch(() => {
      apiStatusState.statuses[sourceId] = 'offline';
      renderStatusGrids();
    }).finally(() => {
      apiStatusState.checkingSources[sourceId] = false;
      renderStatusGrids();
    });
  } else {
    setTimeout(() => {
      apiStatusState.statuses[sourceId] = 'offline';
      apiStatusState.checkingSources[sourceId] = false;
      renderStatusGrids();
    }, 800);
  }
}

/**
 * Updates health-check statuses for lyrics providers.
 * @param {Array<Object>} data - Health-check results containing provider identifiers and success states.
 */
function updateStatusesFromResults(data) {
  const statusMap = {};
  const found = {};
  data.forEach((result) => {
    if (!result.provider) return;
    (found[result.provider] ||= []).push({
      label: apiStatusState.endpoints[result.provider]?.label || hostOf(result.url),
      url: result.url || '',
      ok: result.ok,
      latency: typeof result.latency === 'number' ? result.latency : -1,
      detail: result.detail || '',
    });
    const current = statusMap[result.provider];
    if (result.ok) {
      statusMap[result.provider] = 'online';
    } else if (!current) {
      statusMap[result.provider] = 'offline';
    }
  });
  Object.assign(apiStatusState.results, found);
  for (const source of API_SOURCES) {
    if (statusMap[source.id]) {
      apiStatusState.statuses[source.id] = statusMap[source.id];
    } else if (apiStatusState.statuses[source.id] === 'checking') {
      // Asked but not answered: the check has no server for it. Not
      // offline — there is nothing to reach.
      apiStatusState.statuses[source.id] = 'none';
    }
    apiStatusState.checkingSources[source.id] = false;
  }
  renderStatusGrids();
}

window.updateHealthResults = (results) => {
  const data = typeof results === 'string' ? JSON.parse(results) : results;
  updateStatusesFromResults(data);
  updateOverallStatusFromCards();
};

renderStatusGrids();

// ── State ────────────────────────────────────────────────────────────────────
let currentTracks  = [];
let trackRenderToken = 0;
let currentUrl     = '';
let currentItemType = 'ALBUM'; // ALBUM, TRACK, ARTIST, PLAYLIST
let queue          = [];
let queueStats     = { downloaded:'0.00 MB', speed:'0.0 MB/s', eta:'' };
let isDownloading  = false;
let queueStartTime = null;
let queueDurationInterval = null;
//: What the Downloads page's search field holds.
let queueSearch = '';
let previewAudio = null;
let previewPlayingIndex = -1;
//: 0-100. A 30-second clip at whatever the system volume happens to be is
//: the one sound this app makes, and it was always full blast.
let previewVolume = 100;
// Destroy current audio to release OS media keys
function stopCurrentPreview() {
  if (previewAudio) {
    previewAudio.pause();
    previewAudio.removeAttribute('src'); // Removes the source
    previewAudio.load(); // Forces the browser to release the media session
  }
  if (previewPlayingIndex >= 0) {
    const prevBtns = document.querySelectorAll(`button.ta-preview[data-preview-index="${previewPlayingIndex}"]`);
    prevBtns.forEach(btn => setPreviewButtonState(btn, false));
    previewPlayingIndex = -1;
  }
}

// ── Pagination state ──────────────────────────────────────────────────────────
let currentPage = 1;
const TRACKS_PER_PAGE = 50;

// ── Backup & Restore (api_mixins/backup.py) ─────────────────────────────────
// A backup is one JSON file. Restoring shows each part of it with what it
// would change here, and restores only the parts left ticked.
let backupRestoreText = '';

function backupDeviceSettings() {
  const out = {};
  try {
    for (let i = 0; i < localStorage.length; i++) {
      const key = localStorage.key(i);
      if (key) out[key] = localStorage.getItem(key) ?? '';
    }
  } catch {}
  return out;
}

async function exportBackup() {
  const btn = $('backup-export-btn');
  if (btn) btn.disabled = true;
  try {
    const res = await apiSafe(window.pywebview?.api?.export_backup?.(backupDeviceSettings()));
    if (!res || res.status !== 'ok') {
      toastMgr.error(res?.error || 'Could not make the backup.');
      return;
    }
    if (await saveTextFile(res.name, res.text, 'application/json')) toastMgr.success('Backup saved.');
  } catch (e) {
    toastMgr.error(e?.message || 'Could not save the backup.');
  } finally {
    if (btn) btn.disabled = false;
  }
}

function pickBackupFile() {
  const input = $('backup-file');
  if (!input) return;
  input.value = '';
  input.click();
}

// The automatic backups (core/backup.py): how often, how many, and each one
// there is to restore.
function paintAutoBackups(state) {
  const box = $('auto-backup');
  if (!box) return;
  box.classList.toggle('hidden', !state?.available);
  if (!state?.available) return;
  $('auto-backup-interval').value = state.interval;
  $('auto-backup-keep').value = String(state.keep);
  $('auto-backup-list').innerHTML = state.backups.map(b => `<div class="s-row">
    <span class="s-label">${escHtml(new Date(b.created_ms).toLocaleString())}<small>${escHtml(b.name)}</small></span>
    <button type="button" class="act-btn secondary" data-name="${escHtml(b.name)}" data-onclick="previewAutoBackup(this.dataset.name)">Restore&hellip;</button>
  </div>`).join('');
}

async function loadAutoBackups() {
  const api = window.pywebview?.api;
  if (!api?.get_auto_backups) return;
  const res = await apiSafe(api.get_auto_backups());
  // Refused to anyone but the admin of a multi-user instance.
  paintAutoBackups(res?.status === 'ok' ? res : null);
}

async function saveAutoBackup() {
  const res = await apiSafe(window.pywebview?.api?.set_auto_backup?.(
    $('auto-backup-interval').value, Number($('auto-backup-keep').value)));
  if (res?.status === 'ok') { paintAutoBackups(res); return; }
  toastMgr.error(res?.error || 'Could not save automatic backups.');
  loadAutoBackups();
}

async function previewAutoBackup(name) {
  const res = await apiSafe(window.pywebview?.api?.read_auto_backup?.(name));
  if (res?.status !== 'ok') { toastMgr.error(res?.error || 'That backup could not be read.'); return; }
  await showBackupPreview(res.text, name);
}

async function previewBackupFile(input) {
  const file = input?.files?.[0];
  if (!file) return;
  let text = '';
  try {
    text = await file.text();
  } catch {
    toastMgr.error('The file could not be read.');
    return;
  }
  await showBackupPreview(text, file.name);
}

// The restore dialog for the backup in `text`.
async function showBackupPreview(text, name) {
  const res = await apiSafe(window.pywebview?.api?.preview_backup?.(text));
  if (!res || res.status !== 'ok') {
    toastMgr.error(res?.error || 'This file is not a Mornye backup.');
    return;
  }
  backupRestoreText = text;
  const made = res.created_ms ? new Date(res.created_ms).toLocaleString() : '';
  $('backup-meta').textContent = [name, made && `made ${made}`,
    res.app_version && `Mornye ${res.app_version}`].filter(Boolean).join(' · ');
  $('backup-sections').innerHTML = (res.sections || []).map(part => {
    const empty = !part.count;
    const items = (part.items || []).length
      ? `<span class="backup-part-items">${part.items.map(escHtml).join(', ')}${part.count > part.items.length && part.id !== 'settings' ? '…' : ''}</span>`
      : '';
    return `<label class="backup-part${empty ? ' empty' : ''}">
      <input type="checkbox" data-backup-part="${escHtml(part.id)}" ${empty ? 'disabled' : 'checked'} data-onchange="updateBackupRestoreButton()">
      <span class="backup-part-name">${escHtml(part.label)}</span>
      <span class="backup-part-detail">${escHtml(part.summary)} · ${escHtml(part.changes)}</span>
      ${items}
    </label>`;
  }).join('');
  updateBackupRestoreButton();
  $('backup-modal').classList.remove('hidden');
}

function chosenBackupParts() {
  return [...document.querySelectorAll('#backup-sections [data-backup-part]')]
    .filter(box => box.checked && !box.disabled)
    .map(box => box.dataset.backupPart);
}

function updateBackupRestoreButton() {
  const btn = $('backup-restore-btn');
  if (btn) btn.disabled = !chosenBackupParts().length;
}

function closeBackupRestore() {
  backupRestoreText = '';
  $('backup-modal')?.classList.add('hidden');
}

async function applyBackupRestore() {
  const parts = chosenBackupParts();
  if (!parts.length || !backupRestoreText) return;
  const ok = await askConfirm('The chosen parts of the backup replace what you have now.',
    { title: 'Restore this backup?', ok: 'Restore', cancel: 'Cancel', danger: true });
  if (!ok) return;
  const btn = $('backup-restore-btn');
  if (btn) btn.disabled = true;
  const res = await apiSafe(window.pywebview?.api?.restore_backup?.(backupRestoreText, parts));
  if (!res || res.status !== 'ok') {
    toastMgr.error(res?.error || 'The backup could not be restored.');
    updateBackupRestoreButton();
    return;
  }
  try {
    for (const [key, value] of Object.entries(res.device || {})) localStorage.setItem(key, value);
  } catch {}
  closeBackupRestore();
  toastMgr.success('Backup restored. Reloading…');
  setTimeout(() => window.location.reload(), 900);
}
