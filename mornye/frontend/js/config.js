// js/config.js — buildConfig() and settings persistence, profiles, window controls.
// Part of the app script: see the note at the top of app.js.

// ── Build config ──────────────────────────────────────────────────────────────
// One request delay range (issue #279) from its two fields. A maximum below
// the minimum ("min 2", max left at 0) is a fixed delay of the minimum: the
// backend refuses max < min, and every download would fail.
function delayRange(kind) {
  const read = (edge) => Math.max(0, parseFloat($(`config-${kind}-delay-${edge}`)?.value) || 0);
  const min = read('min');
  return { [`${kind}_delay_min_s`]: min, [`${kind}_delay_max_s`]: Math.max(min, read('max')) };
}

// `raw`: the page as it is, rejected values included (js/settings-save.js).
function buildConfig({ raw = false } = {}) {
  const soundEnabled = $('config-sound-enabled')?.checked ?? true;
  const services = getChecked('services-list');
  const cfg = {
    services,
    preferred_service:      services[0] || null,
    fallback_services:      $('config-provider-fallback')?.checked !== false,
    ask_provider_before_download: $('config-ask-provider')?.checked === true,
    quality:                $('config-quality').value,
    allow_fallback:         $('config-fallback').checked,
    sound_enabled:          soundEnabled,
    notification_sound:     soundEnabled,
    lyrics:                 $('config-lyrics').checked,
    lyrics_providers:       getChecked('lyrics-list'),
    apple_lyrics_word_by_word: $('config-apple-wbw') ? $('config-apple-wbw').checked : true,
    enrich_metadata:        $('config-enrich').checked,
    save_animated_artwork:  $('config-animated-artwork')?.checked || false,
    animated_artwork_api_url: $('config-animated-artwork-api-url')?.value.trim() || '',
    enrich_providers:       getChecked('enrich-list'),
    filename_format:         $('config-filename').value.trim() || '{title} - {artist}',
    use_track_numbers:      $('config-track-numbers').checked,
    use_album_track_numbers:$('config-album-track-numbers').checked,
    use_artist_subfolders:  $('config-artist-sub').checked,
    use_album_subfolders:   $('config-album-sub').checked,
    album_folder_year:      $('config-album-year')?.checked === true,
    create_playlist_subfolders: $('config-playlist-sub') ? $('config-playlist-sub').checked : true,
    library_scan_dirs:      $('config-library-scan-dirs')?.value.trim() || '',
    first_artist_only:       $('config-first-artist').checked,
    artist_separator:        $('config-artist-separator')?.value.trim() || null,
    transcode_to:           $('config-transcode')?.value || 'none',
    transcode_bitrate:      $('config-transcode-bitrate')?.value || '320k',
    transcode_keep_original: $('config-transcode-keep')?.checked || false,
    dolby_to_ac3: $('config-dolby-ac3') ? $('config-dolby-ac3').checked : true,
    dolby_ac3_keep_original: $('config-dolby-ac3-keep') ? $('config-dolby-ac3-keep').checked : true,
    verify_hires:           $('config-verify-hires')?.checked || false,
    redownload_fake_hires:  $('config-redownload-fake-hires')?.checked || false,
    check_clean_edits:      $('config-check-clean-edits')?.checked || false,
    track_max_retries:      parseInt($('config-retries').value) || 0,
    post_download_action:   $('config-post-action').value,
    post_download_command:  $('config-post-cmd')?.value?.trim() || '',
    extension_quality:      collectExtensionQuality(),
    acoustid_api_key:       $('config-acoustid-key')?.value.trim() || '',
    loop:                   parseInt($('config-loop').value) || null,
    log_level:              $('config-loglevel').value,
    max_concurrent_downloads: parseInt($('config-concurrent')?.value) || 2,
    ...delayRange('metadata'),
    ...delayRange('provider'),
    auto_rate_limit_cooldown: $('config-auto-rate-limit-cooldown')?.checked !== false,
    network_destination_id: $('config-network-destination')?.value || '',
  };
  return raw ? cfg : settingsEffective(cfg);
}

let networkDestinations = [];

async function loadNetworkDestinations() {
  const jobSelect = $('config-network-destination');
  const profileSelect = $('network-destination-profile');
  if (!jobSelect || !profileSelect || !window.pywebview?.api?.list_network_destinations) return;
  try {
    const profiles = await window.pywebview.api.list_network_destinations();
    networkDestinations = Array.isArray(profiles) ? profiles : [];
    jobSelect.replaceChildren(new Option('Local / mounted folder', ''));
    profileSelect.replaceChildren(new Option('New destination…', ''));
    for (const profile of networkDestinations) {
      const label = `${profile.name} — ${networkDestinationTarget(profile)}`;
      jobSelect.add(new Option(label, profile.id));
      profileSelect.add(new Option(label, profile.id));
    }
    const cfg = JSON.parse(localStorage.getItem(SETTINGS_STORAGE_KEY) || '{}');
    jobSelect.value = storedSettings.network_destination_id ?? cfg.network_destination_id ?? '';
  } catch (error) {
    const status = $('network-destination-status');
    if (status) status.textContent = 'Could not load saved network destinations.';
  }
}

function selectNetworkDestination() {
  const profile = networkDestinations.find(
    item => item.id === $('network-destination-profile')?.value
  );
  if (!profile) {
    $('network-destination-type').value = 'smb';
    for (const id of [
      'network-destination-name', 'network-destination-host',
      'network-destination-share', 'network-destination-subdirectory',
      'network-destination-username', 'network-destination-domain',
      'network-destination-url'
    ]) $(id).value = '';
    $('network-destination-password').value = '';
    $('network-destination-timeout').value = '15';
    $('network-destination-encrypt').checked = false;
    if ($('network-destination-method')) $('network-destination-method').value = 'PUT';
    updateNetworkDestinationFields();
    return;
  }
  if ($('network-destination-method')) $('network-destination-method').value = profile.method || 'PUT';
  $('network-destination-type').value = profile.type || 'smb';
  $('network-destination-name').value = profile.name;
  $('network-destination-host').value = profile.host || '';
  $('network-destination-share').value = profile.share || '';
  $('network-destination-url').value = profile.url || '';
  $('network-destination-subdirectory').value = profile.subdirectory || '';
  $('network-destination-username').value = profile.username || '';
  $('network-destination-domain').value = profile.domain || '';
  $('network-destination-password').value = '';
  $('network-destination-timeout').value = profile.timeout || 15;
  $('network-destination-encrypt').checked = profile.encrypt === true;
  updateNetworkDestinationFields();
}

function networkDestinationTarget(profile) {
  if (profile.type === 'webdav') return profile.url;
  if (profile.type === 'http') return `${profile.method || 'PUT'} ${profile.url}`;
  return `${profile.host}/${profile.share}`;
}

function networkDestinationProtocol(type) {
  if (type === 'webdav') return 'WebDAV';
  if (type === 'http') return 'HTTP(S) upload';
  return 'SMB';
}

function updateNetworkDestinationFields() {
  const type = $('network-destination-type')?.value;
  const isHttp = type === 'http';
  // WebDAV and plain HTTP(S) upload both take a URL instead of a server + share.
  const isWebdav = type === 'webdav' || isHttp;
  $('network-destination-host-field')?.classList.toggle('hidden', isWebdav);
  $('network-destination-share-field')?.classList.toggle('hidden', isWebdav);
  $('network-destination-url-field')?.classList.toggle('hidden', !isWebdav);
  $('network-destination-method-field')?.classList.toggle('hidden', !isHttp);
  $('network-destination-domain')?.classList.toggle('hidden', isWebdav);
  $('network-destination-encryption')?.classList.toggle('hidden', isWebdav);
  const urlLabel = $('network-destination-url-label');
  const urlHint = $('network-destination-url-hint');
  const urlInput = $('network-destination-url');
  if (urlLabel) urlLabel.textContent = isHttp ? 'Upload URL (http:// or https://)' : 'WebDAV collection URL';
  if (urlHint) {
    urlHint.textContent = isHttp
      ? 'Each file is sent here with its path appended, or in place of {path}. Use HTTPS when sending a password.'
      : 'Use HTTPS when connecting over an untrusted network.';
  }
  if (urlInput) {
    urlInput.placeholder = isHttp
      ? 'https://nas.example.net/upload/{path}'
      : 'https://cloud.example.net/remote.php/dav/files/user';
  }
  const usernameLabel = $('network-destination-username')
    ?.closest('.network-destination-field')?.querySelector('span');
  if (usernameLabel) {
    usernameLabel.firstChild.textContent = isWebdav
      ? (isHttp ? 'Username (optional, HTTP Basic)' : 'Username')
      : 'Username and optional domain';
  }
}

function networkDestinationForm() {
  const profile = {
    id: $('network-destination-profile').value || undefined,
    type: $('network-destination-type').value,
    name: $('network-destination-name').value.trim(),
    subdirectory: $('network-destination-subdirectory').value.trim(),
    username: $('network-destination-username').value.trim(),
    timeout: Number($('network-destination-timeout').value || 15),
  };
  if (profile.type === 'webdav') {
    profile.url = $('network-destination-url').value.trim();
  } else if (profile.type === 'http') {
    profile.url = $('network-destination-url').value.trim();
    profile.method = $('network-destination-method').value || 'PUT';
  } else {
    profile.host = $('network-destination-host').value.trim();
    profile.share = $('network-destination-share').value.trim();
    profile.domain = $('network-destination-domain').value.trim();
    profile.encrypt = $('network-destination-encrypt').checked;
  }
  return profile;
}

async function saveNetworkDestination() {
  const status = $('network-destination-status');
  if (!window.pywebview?.api?.save_network_destination) {
    status.textContent = 'Network destination management is unavailable.';
    return null;
  }
  try {
    const result = await window.pywebview.api.save_network_destination(
      networkDestinationForm(),
      $('network-destination-password').value || null
    );
    if (!result?.ok) throw new Error(result?.error || 'Could not save the destination.');
    $('network-destination-password').value = '';
    const storage = result.credential_storage;
    status.textContent = storage === 'OS credential store'
      ? 'Profile saved. Password saved in the OS credential store.'
      : storage === 'session-only'
        ? 'Profile saved. Password is session-only.'
        : 'Profile saved. Enter a password, then test the connection.';
    await loadNetworkDestinations();
    $('network-destination-profile').value = result.destination.id;
    return result.destination.id;
  } catch (error) {
    status.textContent = error.message || 'Could not save the destination.';
    return null;
  }
}

async function testNetworkDestination() {
  const status = $('network-destination-status');
  let id = $('network-destination-profile').value;
  if (!id) id = await saveNetworkDestination();
  if (!id) return;
  const protocol = networkDestinationProtocol(networkDestinationForm().type);
  status.textContent = `Testing ${protocol} connection and write permissions…`;
  try {
    const result = await window.pywebview.api.test_network_destination(
      id,
      $('network-destination-password').value || null
    );
    $('network-destination-password').value = '';
    status.textContent = result?.ok
      ? result.message
      : (result?.error || `${protocol} connection test failed.`);
  } catch (error) {
    status.textContent = error.message || `${protocol} connection test failed.`;
  }
}

async function removeNetworkDestination() {
  const id = $('network-destination-profile').value;
  const status = $('network-destination-status');
  if (!id) {
    status.textContent = 'Select a saved destination to remove.';
    return;
  }
  const name = $('network-destination-profile').selectedOptions[0]?.textContent?.trim() || 'this destination';
  if (!(await askConfirm('Downloads and the Player stop using it. The files already on it stay where they are.',
    { title: `Remove ${name}?`, ok: 'Remove', danger: true }))) return;
  try {
    const result = await window.pywebview.api.remove_network_destination(id);
    if (!result?.ok) throw new Error('That destination no longer exists.');
    if ($('config-network-destination').value === id) {
      $('config-network-destination').value = '';
      saveSettingKeys(['network_destination_id']);
    }
    $('network-destination-profile').value = '';
    selectNetworkDestination();
    status.textContent = 'Destination removed.';
    await loadNetworkDestinations();
  } catch (error) {
    status.textContent = error.message || 'Could not remove the destination.';
  }
}

async function retryNetworkDelivery() {
  const id = $('config-network-destination').value;
  const stagingId = $('network-destination-retry-id').value.trim();
  const status = $('network-destination-status');
  if (!id) {
    status.textContent = 'Select the destination used by the failed transfer.';
    return;
  }
  status.textContent = 'Retrying retained network transfer…';
  try {
    const result = await window.pywebview.api.retry_network_delivery(id, stagingId);
    status.textContent = result?.ok
      ? result.message
      : (result?.error || 'Network transfer retry failed.');
    if (result?.ok) $('network-destination-retry-id').value = '';
  } catch (error) {
    status.textContent = error.message || 'Network transfer retry failed.';
  }
}

let apiConfigTarget = null;

// The provider APIs (Tidal, Qobuz…) moved into each extension's own
// settings; the popup now only configures the animated artwork API.
function openApiConfigPopup(target) {
  apiConfigTarget = target;
  const title = 'Animated artwork API';
  const description = 'Enter your Apple Music animated artwork API URL and verify reachability.';
  const existingValue = $('config-animated-artwork-api-url').value.trim();

  const status = $('api-config-status');
  $('api-config-title').textContent = title;
  $('api-config-desc').textContent = description;
  $('api-config-value').value = existingValue || '';
  status.textContent = 'Enter a URL and press Check.';
  status.dataset.tone = '';
  const helpLink = $('api-config-help');
  if (helpLink) {
    helpLink.href = 'https://github.com/m8tec/apple-music-animated-artworks';
    helpLink.textContent = 'How to create your own instance';
  }
  $('api-config-modal').classList.remove('hidden');
  setTimeout(() => $('api-config-value').focus(), 0);
}

function closeApiConfigPopup() {
  apiConfigTarget = null;
  $('api-config-modal').classList.add('hidden');
}

function normalizeApiInput(raw) {
  const trimmed = raw.trim();
  if (!trimmed) return '';
  const first = trimmed.split(/\s+/)[0];
  return first;
}

async function checkApiConfig() {
  const rawValue = $('api-config-value').value;
  const url = normalizeApiInput(rawValue);
  const status = $('api-config-status');
  const button = $('api-config-check-btn');
  if (!url) {
    status.textContent = 'Enter a URL first.';
    status.dataset.tone = 'error';
    return;
  }
  if (rawValue.trim() !== url) {
    status.textContent = 'Multiple URLs detected; only the first will be tested.';
    status.dataset.tone = 'warn';
    $('api-config-value').value = url;
  } else {
    status.textContent = 'Checking…';
    status.dataset.tone = '';
  }
  button.disabled = true;
  try {
    if (!window.pywebview?.api) {
      status.textContent = 'API check unavailable in this environment.';
      status.dataset.tone = 'error';
      return;
    }
    let result = null;
    if (apiConfigTarget === 'animated') {
      result = await window.pywebview.api.check_animated_artwork_api(url);
    }
    if (result?.ok) {
      status.textContent = 'Reachable ✓';
      status.dataset.tone = 'ok';
    } else {
      status.textContent = `Check failed: ${result?.error || 'invalid response'}`;
      status.dataset.tone = 'error';
    }
  } catch (e) {
    status.textContent = `Check failed: ${e?.message || e}`;
    status.dataset.tone = 'error';
  } finally {
    button.disabled = false;
  }
}

function clearApiConfigValue() {
  const input = $('api-config-value');
  const status = $('api-config-status');
  const current = normalizeApiInput(input.value);
  if (!current) {
    status.textContent = 'No API configured to clear.';
    status.dataset.tone = 'error';
    return;
  }
  input.value = '';
  status.textContent = 'API cleared from the field. Save to remove it from settings.';
  status.dataset.tone = 'ok';
}

function saveApiConfig() {
  if (!apiConfigTarget) return;
  const rawValue = $('api-config-value').value;
  const value = normalizeApiInput(rawValue);
  if (apiConfigTarget === 'animated') {
    $('config-animated-artwork-api-url').value = value;
  }
  if (rawValue.trim() !== value) {
    const status = $('api-config-status');
    status.textContent = 'Only the first URL was saved.';
    status.dataset.tone = 'warn';
  }
  updateAllApiConfigDisplays();
  closeApiConfigPopup();
  saveSettingKeys(['animated_artwork_api_url']);
}

function updateApiConfigDisplay(target) {
  if (target !== 'animated') return;
  const value = $('config-animated-artwork-api-url')?.value.trim() || '';
  const display = $('config-animated-artwork-api-display');
  if (!display) return;
  display.textContent = value ? 'Configured' : 'Not set';
  display.classList.toggle('configured', !!value);
}

function updateAllApiConfigDisplays() {
  updateApiConfigDisplay('animated');
}

// ── Profiles ──────────────────────────────────────────────────────────────────
async function saveProfile() {
  const name = $('profile-name').value.trim();
  if (!name) { logMessage('Enter a profile name', 'error'); return; }
  if (window.pywebview?.api) {
    if (!(await settingsReady())) return;
    await window.pywebview.api.save_profile_data(name, buildConfig());
    logMessage(`Profile '${name}' saved.`, 'ok');
    loadHistoryAndProfiles();
  }
}
async function deleteProfile() {
  const name = $('profile-select').value;
  if (!name) {
    logMessage('Select a profile to delete.', 'error');
    return;
  }
  if (!(await askConfirm(`Delete profile '${name}'? This cannot be undone.`, { title: 'Delete profile', ok: 'Delete', danger: true }))) return;
  if (window.pywebview?.api) {
    const result = await window.pywebview.api.delete_profile_data(name);
    if (result) {
      logMessage(`Profile '${name}' deleted.`, 'ok');
      loadHistoryAndProfiles();
    } else {
      logMessage(`Unable to delete profile '${name}'.`, 'error');
    }
  }
}
async function loadProfile() {
  const name = $('profile-select').value;
  if (!name || !window.pywebview?.api) return;
  const data = await apiSafe(window.pywebview.api.load_profile_data(name));
  if (!data) return;
  if (!(await settingsReady())) return;
  const fields = {
    quality: 'config-quality',
    filename_format: 'config-filename',
    use_track_numbers: 'config-track-numbers',
    lyrics: 'config-lyrics',
    apple_lyrics_word_by_word: 'config-apple-wbw',
    enrich_metadata: 'config-enrich',
    save_animated_artwork: 'config-animated-artwork',
    animated_artwork_api_url: 'config-animated-artwork-api-url',
    extension_quality: null,
  };
  const keys = [];
  const invalid = [];
  for (const [key, id] of Object.entries(fields)) {
    // What the profile does not say, and what the server fixes, stays.
    if (data[key] == null || lockedSettings.includes(key)) continue;
    const value = data[key];
    const el = id && $(id);
    let ok;
    if (!id) ok = !!value && typeof value === 'object' && !Array.isArray(value);
    else if (el.type === 'checkbox') ok = typeof value === 'boolean';
    else if (el.tagName === 'SELECT') ok = [...el.options].some((o) => o.value === value);
    else ok = typeof value === 'string' && (key !== 'filename_format' || !!value.trim());
    if (!ok) { invalid.push(key); continue; }
    if (!id) { extensionQualityChoices = { ...value }; renderExtensionQualityRows(); }
    else if (el.type === 'checkbox') el.checked = value;
    else el.value = value;
    keys.push(key);
  }
  syncSettingDependents();
  updateAllApiConfigDisplays();
  if (!await saveSettingKeys(keys, { restore: true, quiet: true, invalid })) {
    logMessage(`Profile '${name}' was not loaded: ${settingsSaveError}`, 'error');
    toastMgr.error(`Could not load profile '${name}'.`);
  } else if (invalid.length) {
    logMessage(`Profile '${name}' loaded, except: ${invalid.join(', ')}.`, 'error');
  } else {
    logMessage(`Profile '${name}' loaded.`, 'ok');
  }
}

// ── Window controls (no-drag safe wrappers) ───────────────────────────────────
function pyWin(method, arg) {
  if (arg !== undefined) window.pywebview?.api?.[method]?.(arg);
  else window.pywebview?.api?.[method]?.();
}

// Double-clicking the titlebar zooms / restores the window, as a native
// title bar does — the frameless window has none of its own.
document.addEventListener('dblclick', (e) => {
  if (e.target.closest?.('#titlebar .pywebview-drag-region, #np-view .np-drag')) pyWin('WindowToggleMaximise');
});

// Dragging the frameless window on macOS. pywebview's handler (switched off
// in app.py there) mixes CSS pixels with screen points, so under a page zoom
// other than 1 (the 'large' density) the window jumped on the first move.
// Here the window follows the cursor's screen delta from its origin at
// mousedown: both in screen points, so the zoom never enters the sum.
(() => {
  let drag = null;
  document.addEventListener('mousedown', (e) => {
    if (e.button !== 0 || window.pywebview?.platform !== 'cocoa') return;
    if (!e.target.closest?.('.pywebview-drag-region, #np-view .np-drag')) return;
    const origin = window.pywebview?.api?.window_origin;
    if (typeof origin !== 'function' || typeof window.pywebview._jsApiCallback !== 'function') return;
    const start = { sx: e.screenX, sy: e.screenY, x: null, y: null };
    drag = start;
    Promise.resolve(origin()).then((o) => {
      if (drag === start && o) { start.x = o.x; start.y = o.y; }
    }).catch(() => {});
  });
  window.addEventListener('mousemove', (e) => {
    if (!drag || drag.x === null) return;
    if (!(e.buttons & 1)) { drag = null; return; }
    window.pywebview._jsApiCallback('pywebviewMoveWindow',
      [drag.x + e.screenX - drag.sx, drag.y + e.screenY - drag.sy], 'move');
  });
  window.addEventListener('mouseup', () => { drag = null; });
})();
