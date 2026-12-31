// js/device-copy.js — "Copy to a player…": songs copied to a portable player,
// a USB stick or an SD card (api_mixins/device_copy.py). Desktop window only.
// Part of the app script: see the note at the top of app.js.

// What the dialog is about to copy.
let deviceCopyRequest = null;
let deviceCopyToast = '';

// The menu entry for these songs, and for a playlist its file too.
function deviceCopyItems(tracks, playlistId = '') {
  if (window.__MORNYE_WEB_MODE__ || !window.pywebview?.api?.start_device_copy) return [];
  const paths = tracks.map(t => t.path).filter(Boolean);
  if (!paths.length) return [];
  return [{ label: 'Copy to a player…', action: () => openDeviceCopy(paths, playlistId) }];
}

function deviceCopySize(bytes) {
  const mb = bytes / (1024 * 1024);
  return mb < 1024 ? `${Math.max(1, Math.round(mb))} MB` : `${(mb / 1024).toFixed(1)} GB`;
}

// "2 from a phone, 1 missing": why songs are left out.
function deviceCopySkipped(skipped = {}) {
  const why = { phone: 'on a phone', network: 'in a network library', cue: 'inside a CUE sheet’s file',
    missing: 'missing', outside: 'outside your folders' };
  return Object.entries(skipped).map(([key, n]) => `${n} ${why[key] || key}`).join(', ');
}

function deviceCopyNote(info, format) {
  const left = deviceCopySkipped(info.skipped);
  const songs = `${info.songs} ${info.songs === 1 ? 'song' : 'songs'}`;
  const size = info.songs ? `, ${format === 'original' ? '' : 'at most '}${deviceCopySize(info.bytes)}` : '';
  return `${songs}${size}.${left ? ` Left out: ${left}.` : ''}`;
}

function paintDeviceCopyNote() {
  if (deviceCopyRequest) $('devcopy-note').textContent = deviceCopyNote(deviceCopyRequest.info, $('devcopy-format').value);
}

async function openDeviceCopy(paths, playlistId) {
  const info = await apiSafe(window.pywebview?.api?.get_device_copy?.(paths));
  if (info?.status !== 'ok') { toastMgr.error(info?.error || 'Could not look at those songs.'); return; }
  deviceCopyRequest = { paths, playlistId, info };
  $('devcopy-folder').value = info.destination;
  $('devcopy-format').value = info.format;
  $('devcopy-go').disabled = !info.songs;
  paintDeviceCopyNote();
  $('devcopy-modal').classList.remove('hidden');
}

function closeDeviceCopy() {
  $('devcopy-modal').classList.add('hidden');
  deviceCopyRequest = null;
}

async function chooseDeviceCopyFolder() {
  const res = await apiSafe(window.pywebview?.api?.choose_device_folder?.());
  if (res?.status === 'ok') $('devcopy-folder').value = res.path;
  else if (res?.status === 'unsupported') { toastMgr.info('Type the folder’s path in the field.'); $('devcopy-folder').focus(); }
  else if (res?.status === 'error') toastMgr.error(res.error);
}

async function startDeviceCopy() {
  if (!deviceCopyRequest) return;
  const { paths, playlistId } = deviceCopyRequest;
  const folder = $('devcopy-folder').value.trim();
  if (!folder) { toastMgr.error('Choose a destination folder first.'); return; }
  const res = await apiSafe(window.pywebview?.api?.start_device_copy?.(
    paths, folder, $('devcopy-format').value, playlistId, libFolders()));
  if (res?.status !== 'ok') { toastMgr.error(res?.error || 'The copy could not be started.'); return; }
  if (!res.started) { toastMgr.info('A copy is already running.'); return; }
  closeDeviceCopy();
}

function deviceCopySummary(p) {
  const parts = [`${p.copied || 0} copied`];
  if (p.present) parts.push(`${p.present} already there`);
  if (p.different) parts.push(`${p.different} already there but different (left as they were)`);
  if (p.failed) parts.push(`${p.failed} failed`);
  if (p.dolby) parts.push(`${p.dolby} Dolby, not converted`);
  const skipped = deviceCopySkipped(p.skipped);
  if (skipped) parts.push(`left out: ${skipped}`);
  const playlist = p.playlist ? ` Playlist: ${p.playlist}.` : '';
  const end = p.error ? ` ${p.error}` : p.cancelled ? ' Cancelled.' : '';
  return `Copy to a player: ${parts.join(', ')}.${playlist}${end}`;
}

window.app_device_copy_progress = function (p) {
  if (p?.running) {
    // Before the first copy, what is already on the player is being compared.
    const text = !p.done && p.checked ? `Checking the player: ${p.checked} of ${p.total}`
      : `Copying to the player: ${p.done} of ${p.total}`;
    const shown = document.getElementById(deviceCopyToast)?.querySelector('.toast-message');
    if (shown) shown.textContent = text;
    else deviceCopyToast = toastMgr.loading(text, {
      action: { label: 'Cancel', onClick: () => apiSafe(window.pywebview?.api?.cancel_device_copy?.()) },
    });
    return;
  }
  toastMgr.dismiss(deviceCopyToast);
  deviceCopyToast = '';
  if (p?.error) toastMgr.error(deviceCopySummary(p));
  else toastMgr.info(deviceCopySummary(p || {}));
};
