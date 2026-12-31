// js/settings-save.js — Settings save themselves: only the settings that
// changed go to patch_settings(), one request at a time and in order.
// Part of the app script: see the note at the top of app.js.

//: Control id -> the settings it holds.
const SETTING_CONTROLS = {
  'config-theme': ['theme'],
  'config-accent': ['accent'],
  'config-density': ['density'],
  'config-start-page': ['start_page'],
  'config-player-off': ['player_off'],
  'config-sound-enabled': ['sound_enabled', 'notification_sound'],
  'config-preview-volume': ['preview_volume'],
  'config-provider-fallback': ['fallback_services'],
  'config-ask-provider': ['ask_provider_before_download'],
  'config-quality': ['quality'],
  'config-fallback': ['allow_fallback'],
  'config-verify-hires': ['verify_hires', 'redownload_fake_hires'],
  'config-redownload-fake-hires': ['redownload_fake_hires'],
  'config-check-clean-edits': ['check_clean_edits'],
  'config-concurrent': ['max_concurrent_downloads'],
  'config-metadata-delay-min': ['metadata_delay_min_s', 'metadata_delay_max_s'],
  'config-metadata-delay-max': ['metadata_delay_min_s', 'metadata_delay_max_s'],
  'config-provider-delay-min': ['provider_delay_min_s', 'provider_delay_max_s'],
  'config-provider-delay-max': ['provider_delay_min_s', 'provider_delay_max_s'],
  'config-auto-rate-limit-cooldown': ['auto_rate_limit_cooldown'],
  'config-retries': ['track_max_retries'],
  'config-loop': ['loop'],
  'config-transcode': ['transcode_to'],
  'config-transcode-bitrate': ['transcode_bitrate'],
  'config-transcode-keep': ['transcode_keep_original'],
  'config-dolby-ac3': ['dolby_to_ac3'],
  'config-dolby-ac3-keep': ['dolby_ac3_keep_original'],
  'config-post-action': ['post_download_action'],
  'config-post-cmd': ['post_download_command'],
  'config-filename': ['filename_format'],
  'config-track-numbers': ['use_track_numbers'],
  'config-album-track-numbers': ['use_album_track_numbers'],
  'config-artist-sub': ['use_artist_subfolders'],
  'config-album-sub': ['use_album_subfolders'],
  'config-album-year': ['album_folder_year'],
  'config-playlist-sub': ['create_playlist_subfolders'],
  'config-library-scan-dirs': ['library_scan_dirs'],
  'config-first-artist': ['first_artist_only'],
  'config-artist-separator': ['artist_separator'],
  'config-network-destination': ['network_destination_id'],
  'config-enrich': ['enrich_metadata'],
  'config-animated-artwork': ['save_animated_artwork'],
  'config-animated-artwork-api-url': ['animated_artwork_api_url'],
  'config-lyrics': ['lyrics'],
  'config-apple-wbw': ['apple_lyrics_word_by_word'],
  'config-acoustid-key': ['acoustid_api_key'],
  'config-loglevel': ['log_level'],
};
//: The lists that are settings too: they save from their own hooks.
const SETTING_LISTS = {
  'services-list': ['services', 'preferred_service'],
  'lyrics-list': ['lyrics_providers'],
  'enrich-list': ['enrich_providers'],
};
//: Turning one of these this way deletes files, so it asks first.
const SETTING_CONFIRMS = {
  'config-redownload-fake-hires': { when: true, title: 'Replace fake Hi-Res files?', ok: 'Replace',
    text: 'A file flagged as fake Hi-Res is deleted once its LOSSLESS replacement is on disk.' },
  'config-transcode-keep': { when: false, title: 'Delete originals?', ok: 'Delete originals',
    text: 'After conversion, the downloaded file is deleted.' },
  'config-dolby-ac3-keep': { when: false, title: 'Replace the Dolby Digital Plus file?', ok: 'Replace',
    text: 'The AC-3 copy replaces the downloaded file, which is deleted.' },
};
//: Starting one of these while its originals are not kept deletes them.
const SETTING_CONVERSIONS = {
  'config-transcode': { keep: 'config-transcode-keep', none: 'none', title: 'Convert downloads?' },
  'config-dolby-ac3': { keep: 'config-dolby-ac3-keep', none: false, title: 'Make AC-3 copies?' },
};
//: The other controls that change settings.
const SETTING_BUTTONS = '[data-onclick^="pickAccent"], [data-onclick="resetSettings()"], '
  + '[data-onclick="loadProfile()"]';
const SETTING_STORAGE_KEYS = { theme: 'mornye-theme-mode', accent: 'mornye-accent', density: 'mornye-density' };

let storedSettings = {};           // what gui-settings.json holds, as the page spells it
const pendingSettings = new Map(); // key -> {value, seq} on its way to the file
const rejectedSettings = new Set(); // shown on screen, but not stored
let lockedSettings = [];           // fixed by a MORNYE_* variable or the admin
let adminOnlySettings = [];        // those of them the server's admin sets
let settingsSaveQueue = Promise.resolve();
let settingsSaveSeq = 0;
let settingsSaveError = '';
let settingsLoaded = false;        // nothing is changed, used or saved before
let settingsLoadFailed = false;
let settingsWaiters = [];
const heldSettings = new Set();    // controls disabled until then

function readSettings() {
  return {
    ...buildConfig({ raw: true }),
    theme: $('config-theme')?.value,
    accent: $('config-accent')?.value,
    density: $('config-density')?.value,
    font: $('config-font')?.value,
    start_page: $('config-start-page')?.value,
    player_off: $('config-player-off')?.checked,
    preview_volume: previewVolume,
  };
}

function initSettingsBaseline() {
  storedSettings = readSettings();
  // What the backend already applies: saving it again changes nothing.
  playerOffSavedAs = storedSettings.player_off; // js/player.js
  pendingSettings.clear();
  rejectedSettings.clear();
  settingsLoaded = true;
  settingsLoadFailed = false;
  releaseSettings();
  settingsWaiters.splice(0).forEach((resolve) => resolve(true));
}

// Disabled, not merely ignored: what is on the page is not the file yet.
function holdSettings() {
  const view = $('view-settings');
  const lists = [...Object.keys(SETTING_LISTS), 'ext-quality-rows'].flatMap(
    (id) => [...($(id)?.querySelectorAll?.('input, button, select') || [])]);
  [...Object.keys(SETTING_CONTROLS).map($), ...lists,
    ...(view?.querySelectorAll?.(SETTING_BUTTONS) || [])].forEach((el) => {
    if (!el) return;
    el.setAttribute?.('aria-busy', 'true');
    if (!el.disabled) { el.disabled = true; heldSettings.add(el); }
  });
}

function releaseSettings() {
  const view = $('view-settings');
  heldSettings.forEach((el) => { el.disabled = false; });
  heldSettings.clear();
  view?.querySelectorAll?.('[aria-busy]').forEach((el) => el.removeAttribute('aria-busy'));
  updateArtistSeparatorState($('config-first-artist').checked);
  applyLockedSettings();
}

// Whatever starts a download waits here: false means the settings could not be
// loaded, and nothing should start.
function settingsReady() {
  if (settingsLoaded) return Promise.resolve(true);
  if (settingsLoadFailed) { sayNotLoaded(); return Promise.resolve(false); }
  return new Promise((resolve) => settingsWaiters.push(resolve))
    .then((ok) => { if (!ok) sayNotLoaded(); return ok; });
}

function sayNotLoaded() {
  toastMgr.error('Your settings could not be loaded. Open Settings and press Retry.');
}

// Boot and Retry.
async function loadStoredSettings() {
  settingsLoadFailed = false;
  $('settings-load-error')?.classList.add('hidden');
  applyLockedSettings();
  await loadNetworkDestinations(); // the choices, before the saved one
  if (!await loadSettingsFromStorage()) {
    settingsLoadFailed = true;
    $('settings-load-error')?.classList.remove('hidden');
    settingsWaiters.splice(0).forEach((resolve) => resolve(false));
    return false;
  }
  // After the settings, so the saved order is known and can be restored on
  // top of the narrowed list.
  await refreshInstalledServices();
  await refreshLyricsExtensions();
  await refreshEnrichExtensions();
  await loadLockedSettings();
  initSettingsBaseline();
  return true;
}

// Saves already on their way, and any queued while waiting for them.
async function settingsSettled() {
  let queue;
  do { queue = settingsSaveQueue; await queue; } while (queue !== settingsSaveQueue);
}

// Something on the page that the file does not have yet.
function settingsBeingEdited() {
  const active = document.activeElement;
  const typing = !!active?.closest?.('#view-settings')
    && (active.tagName === 'TEXTAREA' || (active.tagName === 'INPUT'
      && !['checkbox', 'radio', 'range', 'button', 'search'].includes(active.type)));
  if (typing || pendingSettings.size || $('confirm-modal')?.classList.contains('hidden') === false) {
    return true;
  }
  const now = readSettings();
  return [...rejectedSettings].some(
    (key) => JSON.stringify(now[key]) !== JSON.stringify(storedSettings[key]));
}

// Another tab or device may have saved since this page read the file.
async function reloadStoredSettings() {
  if (!settingsLoaded || settingsBeingEdited()) return;
  const seq = settingsSaveSeq;
  let stored;
  try { stored = await window.pywebview.api.load_settings(); } catch (e) { return; }
  if (!stored || !Object.keys(stored).length || seq !== settingsSaveSeq || settingsBeingEdited()) return;
  // The file is newer than this browser's own copy of the look.
  try {
    Object.entries(SETTING_STORAGE_KEYS).forEach(([key, name]) => {
      if (stored[key]) localStorage.removeItem(name);
    });
  } catch (e) {}
  await loadNetworkDestinations();
  if (seq !== settingsSaveSeq || settingsBeingEdited()) return;
  applySettings(stored);
  storedSettings = readSettings();
  rejectedSettings.clear();
  applyLockedSettings();
}

// Downloads read buildConfig() live: a value that was not accepted must not
// be what they use.
function settingsEffective(cfg) {
  for (const key of [...rejectedSettings, ...lockedSettings]) {
    if (key in cfg && key in storedSettings) cfg[key] = storedSettings[key];
  }
  return cfg;
}

function settingControl(key) {
  const list = Object.keys(SETTING_LISTS).find((id) => SETTING_LISTS[id].includes(key));
  if (list) return $(list);
  if (key === 'extension_quality') return $('ext-quality-rows');
  return $(Object.keys(SETTING_CONTROLS).find((id) => ownSettingKeys(id)[0] === key)
    || Object.keys(SETTING_CONTROLS).find((id) => SETTING_CONTROLS[id].includes(key)));
}

// The keys a control shows. A delay field saves the pair but shows one of it.
function ownSettingKeys(id) {
  const keys = SETTING_CONTROLS[id];
  const delay = /-delay-(min|max)$/.exec(id);
  return delay ? [keys[delay[1] === 'max' ? 1 : 0]] : keys;
}

// The quiet line by a control: "Saved", what was wrong, or why it is locked.
// kind "" removes it.
function settingNote(el, text, kind) {
  if (!el) return;
  const isList = !!SETTING_LISTS[el.id] || el.id === 'ext-quality-rows';
  const home = isList ? el.parentElement
    : el.closest('.s-row, .source-routing-option, .network-destination-field, .s-section');
  if (!home) return;
  let note = home.querySelector(':scope > .set-note');
  if (!kind) { note?.remove(); return; }
  if (!note) {
    note = document.createElement('span');
    note.setAttribute('role', 'status');
    home.appendChild(note);
  }
  note.className = `set-note ${kind}`;
  note.textContent = text;
  clearTimeout(note.timer);
  if (kind === 'ok') note.timer = setTimeout(() => note.remove(), 2000);
}

// Saves those of `keys` whose value is not the one already stored (or on its
// way there). `all` sends them whatever the page remembers: Reset. For the
// other options see patchSettings().
function saveSettingKeys(keys, { all = false, ...options } = {}) {
  if (!settingsLoaded) return Promise.resolve(false);
  const now = readSettings();
  const changes = {};
  for (const key of keys) {
    if (lockedSettings.includes(key)) continue;
    const known = knownSetting(key);
    if (!all && JSON.stringify(now[key]) === JSON.stringify(known)) {
      // Back to what is stored: a complaint about it no longer applies.
      if (rejectedSettings.delete(key)) settingNote(settingControl(key), '', '');
      continue;
    }
    changes[key] = now[key];
  }
  return patchSettings(changes, options);
}

// Stored, or on its way there.
function knownSetting(key) {
  return pendingSettings.has(key) ? pendingSettings.get(key).value : storedSettings[key];
}

function saveSettingList(id) {
  if (!SETTING_LISTS[id]) return Promise.resolve(true);
  // A placeholder is not a list: saving it would store "no sources".
  if (!$(id)?.querySelector('.sort-item')) return Promise.resolve(false);
  return saveSettingKeys(SETTING_LISTS[id]);
}

// On failure: `restore` puts typed values back too, `quiet` leaves the message
// to the caller, and `invalid` (an array) collects the refused names and saves
// the others without them.
function patchSettings(changes, { restore = false, quiet = false, invalid = null, confirm = [] } = {}) {
  if (!Object.keys(changes).length) return Promise.resolve(true);
  const seq = ++settingsSaveSeq;
  for (const [key, value] of Object.entries(changes)) pendingSettings.set(key, { value, seq });
  const send = async (sent, confirmed) => {
    let res;
    const api = window.pywebview.api;
    try {
      res = await (confirmed.length ? api.patch_settings(sent, confirmed) : api.patch_settings(sent));
    } catch (e) { res = { status: 'error', error: String(e?.message || e) }; }
    if (res?.status === 'confirm') {
      const { next, yes } = await confirmDeleting(sent, confirmed, res, seq);
      return Object.keys(next).length ? send(next, yes) : false;
    }
    const fields = res?.status === 'ok' ? {} : res?.fields || {};
    const keys = Object.keys(sent);
    const refused = invalid ? keys.filter((key) => fields[key]) : [];
    const again = refused.length && refused.length < keys.length;
    // A newer change to the same setting is queued: it speaks for the control.
    const latest = (again ? refused : keys).filter((key) => pendingSettings.get(key)?.seq === seq);
    latest.forEach((key) => pendingSettings.delete(key));
    if (res?.status === 'ok') {
      // The server's word for it: it may add to what was sent.
      const saved = res.saved || sent;
      Object.assign(storedSettings, saved);
      Object.keys(saved).forEach((key) => rejectedSettings.delete(key));
      settingsStored(saved);
      latest.forEach((key) => settingNote(settingControl(key), 'Saved', 'ok'));
      return true;
    }
    invalid?.push(...refused);
    settingsSaveError = res?.error || 'Could not save.';
    const named = latest.some((key) => fields[key]);
    for (const key of latest) {
      if (!restore) rejectedSettings.add(key);
      revertSetting(key, restore);
      if (!quiet && (!named || fields[key])) {
        settingNote(settingControl(key), fields[key] || settingsSaveError, 'error');
      }
    }
    if (!again) return false;
    return send(Object.fromEntries(Object.entries(sent).filter(([key]) => !refused.includes(key))), confirmed);
  };
  settingsSaveQueue = settingsSaveQueue.then(() => send(changes, confirm));
  return settingsSaveQueue;
}

// The page's other copies of what was just stored.
function settingsStored(changes) {
  if (changes.services) lastAppliedServices = changes.services;
  if (changes.lyrics_providers) lastAppliedLyrics = changes.lyrics_providers;
  if (changes.enrich_providers) lastAppliedEnrich = changes.enrich_providers;
  if ('player_off' in changes) window.app_player_off?.(changes.player_off);
  try {
    const saved = JSON.parse(localStorage.getItem(SETTINGS_STORAGE_KEY) || '{}');
    localStorage.setItem(SETTINGS_STORAGE_KEY, JSON.stringify({ ...saved, ...changes }));
  } catch (e) { /* the file is what counts */ }
}

// Puts a switch, a select or a list back to what is stored. Typed text stays:
// the person is still working on it (unless `restore`).
function revertSetting(key, restore = false) {
  if (!(key in storedSettings)) return;
  const value = storedSettings[key];
  if (key === 'services') applyListState('services-list', lastAppliedServices);
  else if (key === 'lyrics_providers') applyListState('lyrics-list', value);
  else if (key === 'enrich_providers') applyListState('enrich-list', value);
  else if (key === 'extension_quality') {
    extensionQualityChoices = { ...value };
    renderExtensionQualityRows();
  } else {
    const el = settingControl(key);
    if (!el) return;
    if (el.type === 'checkbox') el.checked = !!value;
    else if (restore || el.tagName === 'SELECT' || el.type === 'hidden' || el.type === 'range') {
      el.value = Array.isArray(value) ? value.join('; ') : String(value ?? '');
    } else return;
    if (el.id === 'config-sound-enabled') onNotificationSoundChange();
    if (el.id === 'config-preview-volume') { previewVolume = Number(value); changePreviewVolume(); }
    if (SETTING_STORAGE_KEYS[key]) {
      try { localStorage.setItem(SETTING_STORAGE_KEYS[key], value); } catch (e) {}
    }
    syncSettingDependents();
  }
}

// The rows and styles that follow a control's value.
function syncSettingDependents() {
  onTNChange();
  onLyricsChange();
  onEnrichChange();
  onPostChange();
  onTranscodeChange();
  onVerifyHiresChange();
  onDolbyAc3Change();
  updateArtistSeparatorState($('config-first-artist').checked);
  if ($('config-player-off')) setPlayerOff($('config-player-off').checked);
  applyTheme($('config-theme').value);
  applyAccent($('config-accent').value);
  applyDensity($('config-density').value);
  applyLockedSettings();
}

// What the page itself can tell is wrong; the rest patch_settings says.
function settingProblem(el) {
  if (el.type === 'number') {
    if (el.value.trim() === '' || !Number.isFinite(Number(el.value))) return 'Enter a number.';
    let value = Number(el.value);
    if (el.min !== '') value = Math.max(Number(el.min), value);
    value = Math.min(el.max !== '' ? Number(el.max) : 3600, value);
    if (!el.id.includes('delay')) value = Math.round(value);
    el.value = String(value);
  }
  if (el.id === 'config-filename' && !el.value.trim()) return 'Cannot be empty.';
  return '';
}

// The question before a conversion that would delete originals. Answers false,
// 'keep' (convert and keep them) or true (convert and delete them).
async function askToConvert(id) {
  const conversion = SETTING_CONVERSIONS[id];
  const keepLocked = lockedSettings.includes(SETTING_CONTROLS[conversion.keep][0]);
  const answer = await askConfirm(
    'The originals are deleted once they have been converted.',
    keepLocked
      ? { title: conversion.title, ok: 'Delete originals after converting', danger: true }
      : { title: conversion.title, ok: 'Keep the originals', alt: 'Delete originals after converting' });
  if (!answer) return false;
  return answer === true && !keepLocked ? 'keep' : true;
}

// The server found that a change would newly delete originals (the file may
// hold more than this page read): the same questions, then it is sent again
// confirmed, or without what was declined.
async function confirmDeleting(sent, confirmed, res, seq) {
  Object.assign(storedSettings, res.values);
  const next = { ...sent };
  const yes = [...confirmed];
  for (const key of res.confirm) {
    const control = settingControl(key).id;
    const id = Object.keys(SETTING_CONVERSIONS)
      .find((c) => c === control || SETTING_CONVERSIONS[c].keep === control);
    const pair = [SETTING_CONTROLS[id][0], SETTING_CONTROLS[SETTING_CONVERSIONS[id].keep][0]];
    const ask = SETTING_CONFIRMS[control];
    pair.forEach((k) => rejectedSettings.add(k));
    const answer = key === pair[0] ? await askToConvert(id)
      : await askConfirm(ask.text, { title: ask.title, ok: ask.ok, danger: true });
    pair.forEach((k) => rejectedSettings.delete(k));
    if (answer === 'keep') {
      next[pair[1]] = true;
      $(SETTING_CONVERSIONS[id].keep).checked = true;
      pendingSettings.set(pair[1], { value: true, seq });
    } else if (answer) {
      yes.push(key);
    } else {
      for (const k of pair) {
        delete next[k];
        if (pendingSettings.get(k)?.seq === seq) pendingSettings.delete(k);
        revertSetting(k, true);
      }
    }
  }
  return { next, yes };
}

// Converting while originals are not kept deletes files: ask before saving.
// Returns false when this change is not such a start.
async function askAboutOriginals(el) {
  const conversion = SETTING_CONVERSIONS[el.id];
  if (!conversion) return false;
  const [key] = SETTING_CONTROLS[el.id];
  const [keepKey] = SETTING_CONTROLS[conversion.keep];
  const value = el.type === 'checkbox' ? el.checked : el.value;
  const was = knownSetting(key);
  if (value === conversion.none || was !== conversion.none || knownSetting(keepKey) !== false) {
    return false;
  }
  rejectedSettings.add(key);
  const answer = await askToConvert(el.id);
  rejectedSettings.delete(key);
  if (!answer) {
    if (el.type === 'checkbox') el.checked = was;
    else el.value = was;
    syncSettingDependents();
  } else if (answer === 'keep') {
    $(conversion.keep).checked = true;
    await saveSettingKeys([key, keepKey]);
  } else {
    await saveSettingKeys([key], { confirm: [key] });
  }
  return true;
}

async function onSettingsChange(event) {
  const el = event.target;
  const keys = SETTING_CONTROLS[el.id];
  if (!keys) return;
  applyLockedSettings();
  const problem = settingProblem(el);
  if (problem) {
    keys.forEach((key) => rejectedSettings.add(key));
    settingNote(el, problem, 'error');
    return;
  }
  const delay = /^config-(metadata|provider)-delay-/.exec(el.id);
  if (delay) {
    // A maximum below the minimum is a fixed delay: show the one stored.
    const range = delayRange(delay[1]);
    for (const edge of ['min', 'max']) {
      const key = `${delay[1]}_delay_${edge}_s`;
      if (!lockedSettings.includes(key)) $(`config-${delay[1]}-delay-${edge}`).value = String(range[key]);
    }
  }
  if (await askAboutOriginals(el)) return;
  const ask = SETTING_CONFIRMS[el.id];
  if (ask && el.checked === ask.when) {
    keys.forEach((key) => rejectedSettings.add(key));
    const yes = await askConfirm(ask.text, { title: ask.title, ok: ask.ok, danger: true });
    if (!yes) el.checked = !ask.when;
    keys.forEach((key) => rejectedSettings.delete(key));
    if (!yes) return;
    // Answered here already: the server need not ask again.
    await saveSettingKeys(keys, { confirm: keys });
    return;
  }
  await saveSettingKeys(keys);
}

function lockedSettingName(key) {
  return `MORNYE_${key === 'lyrics' ? 'EMBED_LYRICS' : key.toUpperCase()}`;
}

function lockedNote(key) {
  return adminOnlySettings.includes(key)
    ? 'Set by the server\u2019s admin' : `Set by the server (${lockedSettingName(key)})`;
}

// The key that keeps a control from being changed, if one does.
function lockedKeyOf(id) {
  // "Replace fake Hi-Res" forced on forces the check it needs.
  if (id === 'config-verify-hires' && lockedSettings.includes('redownload_fake_hires')
    && $('config-redownload-fake-hires')?.checked) return 'redownload_fake_hires';
  return ownSettingKeys(id).find((key) => lockedSettings.includes(key));
}

function applyLockedSettings() {
  if (!settingsLoaded) holdSettings();
  for (const id of [...Object.keys(SETTING_LISTS), 'ext-quality-rows']) {
    const el = $(id);
    const keys = SETTING_LISTS[id] || ['extension_quality'];
    const key = keys.find((k) => lockedSettings.includes(k));
    if (!el || !key) continue;
    el.querySelectorAll('input, button, select').forEach((c) => { c.disabled = true; });
    el.querySelectorAll('.sort-item').forEach((c) => c.setAttribute('draggable', 'false'));
    settingNote(el, lockedNote(key), 'locked');
  }
  for (const id of Object.keys(SETTING_CONTROLS)) {
    const el = $(id);
    const key = el && lockedKeyOf(id);
    if (!key) continue;
    el.disabled = true;
    if (id === 'config-verify-hires' && key === 'redownload_fake_hires') el.checked = true;
    if (el.type === 'hidden') el.parentElement.querySelectorAll('button').forEach((b) => { b.disabled = true; });
    settingNote(el, lockedNote(key), 'locked');
  }
}

async function loadLockedSettings() {
  const api = window.pywebview?.api;
  if (typeof api?.get_locked_settings !== 'function') return;
  try {
    const answer = await api.get_locked_settings();
    lockedSettings = answer?.locked || [];
    adminOnlySettings = answer?.admin_only || [];
  } catch (e) { return; }
  applyLockedSettings();
}

// On the view itself, after the controls' own data-onchange handlers.
$('view-settings')?.addEventListener('change', onSettingsChange);
document.addEventListener?.('visibilitychange', () => {
  if (!document.hidden && $('view-settings')?.classList.contains('active')) reloadStoredSettings();
});
applyLockedSettings(); // inert until loadStoredSettings() is through
