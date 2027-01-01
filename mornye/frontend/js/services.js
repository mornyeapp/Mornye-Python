// js/services.js — extension health, storage, extension settings, self-hosted
// endpoints, signed sessions, library stats, listener profile, CSV import.
// Part of the app script: see the note at the top of app.js.

/* ──────────────────────────────────────────────────────────────────────────
   Extension health — see core/provider_stats.py and api_mixins/extension_health.py
   ────────────────────────────────────────────────────────────────────────── */

function healthRate(rate) {
  return rate === null || rate === undefined ? '—' : Math.round(rate * 100) + '%';
}

/** The tone (see [data-tone] in css/utilities.css) of an extension's success rate. */
function healthTone(row) {
  if (!row.attempts) return 'muted';
  if (row.success_rate >= 0.9) return 'ok';
  if (row.success_rate >= 0.5) return 'warn';
  return 'error';
}

// ── Storage & memory (api_mixins/storage.py) ─────────────────────────────
async function loadStorageUsage() {
  const list = $('storage-list');
  const api = window.pywebview?.api;
  if (!list || !api?.storage_usage) return;
  let data;
  try { data = await api.storage_usage(); } catch (e) { data = { status: 'error', error: String(e) }; }
  if (!data || data.status !== 'ok') {
    list.innerHTML = '<div class="s-row"><span class="s-label u-c-red">' + regEscapeHtml(data?.error || 'Could not read storage usage.') + '</span></div>';
    return;
  }
  const mem = data.memory || {};
  $('storage-mem-total').textContent = formatSize(mem.total_bytes) || '—';
  const parts = (mem.processes || []).map((p) => `${p.name}${p.count > 1 ? ' ×' + p.count : ''} ${formatSize(p.bytes)}`);
  $('storage-mem-detail').textContent = parts.length ? parts.join(' · ') : 'Mornye and the helpers it started';
  list.innerHTML = (data.disk || []).map((it) => {
    const size = formatSize(it.bytes) || '0 B';
    const btn = it.compactable
      ? `<button type="button" class="act-btn secondary" data-onclick="compactStorage()">Compact</button>`
      : it.clearable && it.bytes
        ? `<button type="button" class="act-btn secondary" data-onclick="clearStorage('${regEscapeHtml(it.id)}')">Clear</button>`
        : '';
    return `<div class="s-row storage-row">
        <span class="s-label">${regEscapeHtml(it.label)}<small>${regEscapeHtml(it.description)}</small></span>
        <div class="storage-actions"><span class="storage-size">${size}</span>${btn}</div>
      </div>`;
  }).join('');
  $('storage-summary').textContent =
    `${formatSize(data.disk_total_bytes) || '0 B'} on disk in ${data.data_dir}; ${formatSize(data.clearable_bytes) || 'nothing'} can be cleared.`;
  const all = $('storage-clear-all');
  if (all) all.disabled = !data.clearable_bytes;
}

async function clearStorage(id) {
  const api = window.pywebview?.api;
  if (!api?.storage_clear) return;
  const what = id === 'all' ? 'every cache' : 'this cache';
  if (!(await askConfirm(`Clear ${what}? Mornye fetches or rebuilds it again when needed.`, { title: 'Clear cache', ok: 'Clear', danger: true }))) return;
  const r = await apiSafe(api.storage_clear(id));
  if (r?.status === 'ok') showToast(`Freed ${formatSize(r.freed_bytes + (r.compact?.freed_bytes || 0)) || '0 B'}.`);
  else showToast(r?.error || 'Could not clear the cache.', 'error');
  loadStorageUsage();
}

async function compactStorage() {
  const api = window.pywebview?.api;
  if (!api?.storage_compact) return;
  const r = await apiSafe(api.storage_compact());
  if (r?.status === 'ok') showToast(`Database compacted: ${formatSize(r.freed_bytes) || '0 B'} freed.`);
  else showToast(r?.error || 'Could not compact the database.', 'error');
  loadStorageUsage();
}

async function loadExtensionHealth() {
  const list = $('ext-health-list');
  if (!list) return;
  if (!window.pywebview?.api?.get_extension_health) {
    list.innerHTML = '<div class="s-label u-fs-11_5">Extension health is unavailable in this build.</div>';
    return;
  }
  try {
    renderExtensionHealth(await window.pywebview.api.get_extension_health());
  } catch (e) {
    list.innerHTML = '<div class="s-label u-fs-11_5 u-c-red">Unable to load extension health.</div>';
  }
}

function renderExtensionHealth(data) {
  const list = $('ext-health-list');
  if (!list) return;

  if (data?.error) {
    list.innerHTML = '<div class="s-label u-fs-11_5 u-c-red">' + regEscapeHtml(data.error) + '</div>';
    return;
  }
  const rows = data?.providers || [];
  if (!rows.length) {
    list.innerHTML = '<div class="s-label u-fs-11_5">No extensions installed, and nothing has been downloaded yet.</div>';
    return;
  }

  list.innerHTML = rows.map((r) => {
    const version = r.version ? ' · v' + regEscapeHtml(r.version) : '';
    const detail = r.attempts
      ? `${r.successes}/${r.attempts} succeeded · ~${r.avg_duration_s}s each`
      : 'never tried';
    const err = r.last_error
      ? `<div class="s-label u-fs-11 u-c-red" title="${regEscapeHtml(r.last_error)}">Last error: ${regEscapeHtml(plainExtensionError(r.last_error))}</div>`
      : '';
    return `
      <div class="sort-item reg-item">
        <div class="reg-item-main">
          <span class="reg-url">${regEscapeHtml(r.provider)}${version}</span>
          <div class="s-label u-fs-11">${regEscapeHtml(detail)}</div>
          ${err}
        </div>
        <span class="u-fw-600 u-fs-13" data-tone="${healthTone(r)}">${healthRate(r.success_rate)}</span>
      </div>`;
  }).join('');
}

async function resetExtensionHealth() {
  if (!(await askConfirm('Clear the recorded provider statistics?', { title: 'Clear statistics', ok: 'Clear', danger: true }))) return;
  try {
    await window.pywebview.api.reset_extension_health();
    showToast('Extension statistics cleared.');
    loadExtensionHealth();
    loadExtensionSettings();
  } catch (e) {
    showToast('Could not clear the statistics.', 'error');
  }
}

// ── Extension settings (api_mixins/extension_settings.py) ─────────────────
//
// One collapsible card per JS extension that declares `settings` in its
// manifest. Fields are rendered from the manifest's own types; the backend
// validates again on save, so this is presentation only.

// ── Self-hosted endpoints ─────────────────────────────────────────────────
//
// A shortcut to tidal-web's, qobuz-web's and amazon's own "customEndpoint"
// settings (plus qobuz-web's API key and amazon's session token): the same
// values the extension cards below edit.

const CUSTOM_ENDPOINTS = [
  { service: 'tidal', ext: 'tidal-web', input: 'ce-tidal', note: 'ce-tidal-note', key: 'customEndpoint' },
  { service: 'qobuz', ext: 'qobuz-web', input: 'ce-qobuz', note: 'ce-qobuz-note', key: 'customEndpoint',
    secret: { input: 'ce-qobuz-key', key: 'customEndpointApiKey' } },
  { service: 'amazon', ext: 'amazon', input: 'ce-amazon', note: 'ce-amazon-note', key: 'customEndpoint',
    secret: { input: 'ce-amazon-key', key: 'customEndpointApiKey' } },
];

function customEndpointSupport(info, key) {
  if (!info || info.error) return 'not installed';
  if (!(info.settings || []).some((s) => s.key === key)) return `v${info.version} — update the extension to use this`;
  return '';
}

async function loadCustomEndpoints() {
  const api = window.pywebview?.api;
  if (!api?.get_extension_settings || !$('custom-endpoints')) return;
  // Saving before every field has its stored value would blank it.
  $('ce-save').disabled = true;
  for (const item of CUSTOM_ENDPOINTS) {
    let info = null;
    try { info = await api.get_extension_settings(item.ext); } catch (e) { info = null; }
    const problem = customEndpointSupport(info, item.key);
    const input = $(item.input);
    input.disabled = !!problem;
    // A list refresh does not take back what is being typed.
    const value = problem ? '' : String(info.values?.[item.key] ?? '');
    if (problem || input.value === (input.dataset.stored ?? '')) input.value = value;
    input.dataset.stored = value;
    $(item.note).textContent = problem ? `${item.ext}: ${problem}` : `${item.ext} v${info.version}`;
    if (item.secret) {
      const secret = $(item.secret.input);
      const supported = !problem && (info.settings || []).some((s) => s.key === item.secret.key);
      secret.disabled = !supported;
      if (!supported) secret.value = '';
      secret.placeholder = (info?.secrets_set || []).includes(item.secret.key) ? 'Saved — leave empty to keep it' : 'Not set';
    }
  }
  $('ce-save').disabled = false;
}

// The Test buttons: api_mixins/extension_settings.py test_custom_endpoint,
// which checks the server's status route and one call that needs its
// upstream account. An empty field tests the saved value.
async function testCustomEndpoint(service) {
  const api = window.pywebview?.api;
  const item = CUSTOM_ENDPOINTS.find((e) => e.service === service);
  const out = $(`ce-${service}-result`);
  const btn = $(`ce-${service}-test`);
  if (!item || !out) return;
  if (!api?.test_custom_endpoint) {
    out.hidden = false;
    out.className = 'ce-result bad';
    out.textContent = 'Testing endpoints is unavailable in this build.';
    return;
  }
  const url = $(item.input).value.trim();
  const key = item.secret ? $(item.secret.input).value.trim() : '';
  btn.disabled = true;
  out.hidden = false;
  out.className = 'ce-result';
  out.textContent = 'Testing…';
  try {
    const res = await api.test_custom_endpoint(service, url, key);
    out.className = `ce-result ${res?.ok ? 'good' : 'bad'}`;
    out.textContent = res?.message || (res?.ok ? 'It works.' : 'The test failed.');
  } catch (e) {
    out.className = 'ce-result bad';
    out.textContent = 'The test could not run.';
  } finally {
    btn.disabled = false;
  }
}

async function saveCustomEndpoints() {
  const api = window.pywebview?.api;
  if (!api?.save_extension_settings) return;
  let saved = 0;
  for (const item of CUSTOM_ENDPOINTS) {
    const input = $(item.input);
    if (input.disabled) continue;
    const value = input.value.trim();
    if (value && !/^https?:\/\/[^\/?#\s]+/i.test(value)) {
      showToast(`${item.ext}: the endpoint must start with http:// or https://`, 'error');
      return;
    }
    const values = { [item.key]: value };
    if (item.secret && !$(item.secret.input).disabled) values[item.secret.key] = $(item.secret.input).value.trim();
    try {
      const res = await api.save_extension_settings(item.ext, values);
      if (res?.error) { showToast(`${item.ext}: ${res.error}`, 'error'); return; }
      saved++;
    } catch (e) {
      showToast(`Could not save the ${item.ext} endpoint.`, 'error');
      return;
    }
  }
  for (const item of CUSTOM_ENDPOINTS) if (item.secret) $(item.secret.input).value = '';
  showToast(saved ? 'Endpoints saved.' : 'No extension supports custom endpoints yet.', saved ? 'success' : 'error');
  loadExtensionSettings();
}

function extSettingFieldHtml(ext, entry, cardIdx) {
  const id = `ext-set-${cardIdx}-${entry.key}`.replace(/[^A-Za-z0-9_-]/g, '_');
  const attrs = `id="${id}" data-key="${regEscapeHtml(entry.key)}" data-type="${regEscapeHtml(entry.type)}" aria-label="${regEscapeHtml(entry.label)}"`;
  const value = ext.values?.[entry.key];
  const desc = entry.description
    ? `<small>${regEscapeHtml(entry.description)}</small>`
    : '';
  const label = `<span class="s-label">${regEscapeHtml(entry.label)}${desc}</span>`;

  if (entry.type === 'button') {
    return `<div class="s-row">${label}
      <button class="act-btn secondary u-p-6-14 u-fs-12" type="button"
        data-onclick="runExtensionSettingAction('${regEscapeHtml(ext.name)}','${regEscapeHtml(entry.key)}')">${regEscapeHtml(entry.label)}</button>
    </div>`;
  }
  if (entry.type === 'boolean') {
    return `<div class="s-row">${label}
      <label class="toggle"><input type="checkbox" ${attrs} ${value ? 'checked' : ''}><span class="toggle-sl"></span></label>
    </div>`;
  }
  if (entry.type === 'select') {
    const opts = (entry.options || []).map((o) =>
      `<option value="${regEscapeHtml(o.value)}" ${String(o.value) === String(value) ? 'selected' : ''}>${regEscapeHtml(o.label)}</option>`
    ).join('');
    return `<div class="s-row">${label}<select ${attrs}>${opts}</select></div>`;
  }
  if (entry.secret) {
    const isSet = (ext.secrets_set || []).includes(entry.key);
    return `<div class="s-row">${label}
      <input type="password" class="full" autocomplete="off" ${attrs}
        placeholder="${isSet ? 'Saved — leave empty to keep it' : 'Not set'}" style="flex:1;min-width:200px;max-width:320px;">
    </div>`;
  }
  // Free text, optionally with suggestions (e.g. a storefront list).
  const listId = entry.options?.length ? `${id}-suggestions` : '';
  const suggestions = listId
    ? `<datalist id="${listId}">${entry.options.map((o) => `<option value="${regEscapeHtml(o.value)}">`).join('')}</datalist>`
    : '';
  const type = entry.type === 'number' ? 'number' : 'text';
  return `<div class="s-row">${label}
    <input type="${type}" class="full" ${attrs} ${listId ? `list="${listId}"` : ''}
      value="${regEscapeHtml(value ?? '')}" placeholder="${regEscapeHtml(entry.default ?? '')}" style="flex:1;min-width:200px;max-width:320px;">
    ${suggestions}
  </div>`;
}

// "Allow local network access" (extensions/local_network.py). Extensions
// are kept off private addresses; this lets one reach the server typed into
// its own settings — a Jellyfin on 192.168.x.x — and nothing else on the LAN.
// Shown only where a text setting holds a URL: elsewhere it would open nothing.
function extLocalNetworkRowHtml(ext) {
  const hosts = ext.local_network_hosts || [];
  if (!hosts.length && !ext.local_network) return '';
  const what = hosts.length
    ? `Lets it reach ${hosts.map(regEscapeHtml).join(', ')} even on your home network. Nothing else on the local network is opened.`
    : 'No server address is saved yet.';
  return `<div class="s-row">
    <span class="s-label">Allow local network access<small>${what}</small></span>
    <label class="toggle"><input type="checkbox" aria-label="Allow local network access" ${ext.local_network ? 'checked' : ''}
      data-onchange="setExtensionLocalNetwork('${regEscapeHtml(ext.name)}', this)"><span class="toggle-sl"></span></label>
  </div>`;
}

async function setExtensionLocalNetwork(name, input) {
  const api = window.pywebview?.api;
  if (!api?.set_extension_local_network) return;
  const wanted = !!input.checked;
  try {
    const res = await api.set_extension_local_network(name, wanted);
    if (res?.error) throw new Error(res.error);
    showToast(wanted
      ? `${res.display_name || name} may now reach ${(res.local_network_hosts || []).join(', ') || 'its server'}.`
      : `${res.display_name || name} is kept off the local network again.`);
  } catch (e) {
    input.checked = !wanted;
    showToast(e?.message || 'Could not change local network access.', 'error');
  }
}

function collectExtensionSettings(card) {
  const values = {};
  card.querySelectorAll('[data-key][data-type]').forEach((el) => {
    const key = el.dataset.key;
    const type = el.dataset.type;
    if (type === 'button') return;
    if (type === 'boolean') values[key] = !!el.checked;
    else values[key] = el.value;
  });
  return values;
}

async function saveExtensionSettings(name, btn) {
  const card = btn.closest('details[data-ext]');
  if (!card) return;
  try {
    const res = await window.pywebview.api.save_extension_settings(name, collectExtensionSettings(card));
    if (res?.error) {
      showToast(res.error, 'error');
      return;
    }
    showToast(`Settings saved for ${res.display_name || name}.`);
    await loadExtensionSettings(name);
  } catch (e) {
    showToast('Could not save the extension settings.', 'error');
  }
}

async function resetExtensionSettings(name) {
  if (!(await askConfirm(`Reset every setting of ${name} to its default?`, { title: 'Reset settings', ok: 'Reset', danger: true }))) return;
  try {
    const res = await window.pywebview.api.reset_extension_settings(name);
    if (res?.error) {
      showToast(res.error, 'error');
      return;
    }
    showToast(`Settings of ${res.display_name || name} reset.`);
    loadExtensionSettings(name);
  } catch (e) {
    showToast('Could not reset the extension settings.', 'error');
  }
}

async function runExtensionSettingAction(name, key) {
  try {
    const res = await window.pywebview.api.run_extension_setting_action(name, key);
    if (res?.error) {
      showToast(res.error, 'error');
      return;
    }
    showToast('Done.');
  } catch (e) {
    showToast('The extension action failed.', 'error');
  }
}

// ── Signed sessions (core/signed_session_status.py) ───────────────────────
//
// Read from disk, no network. The expiry is sent as seconds-from-now and
// counted down here, re-anchored on every load, so an open tab stays honest
// without polling the backend.

let signedSessionsTimer = null;

const SIGNED_STATE = {
  active: ['active', 'ok'],
  refresh_due: ['refresh due', 'warn'],
  expired: ['expired', 'error'],
  unverified: ['not verified', 'muted'],
  orphaned: ['orphaned', 'muted'],
};

function signedDuration(seconds) {
  // Rounded, not truncated: the first tick runs a few ms after the load, and
  // truncating 7499.99 turned a fresh "2h 05m" into "2h 04m" on sight.
  let s = Math.abs(Math.round(seconds));
  const d = Math.floor(s / 86400); s %= 86400;
  const h = Math.floor(s / 3600); s %= 3600;
  const m = Math.floor(s / 60);
  if (d) return `${d}d ${String(h).padStart(2, '0')}h`;
  if (h) return `${h}h ${String(m).padStart(2, '0')}m`;
  if (m) return `${m}m`;
  return `${s % 60}s`;
}

async function loadSignedSessions() {
  const list = $('signed-sessions-list');
  if (!list) return;
  if (!window.pywebview?.api?.get_signed_sessions) {
    list.innerHTML = '<div class="s-label u-fs-11_5">Signed sessions are unavailable in this build.</div>';
    return;
  }
  try {
    renderSignedSessions(await window.pywebview.api.get_signed_sessions());
  } catch (e) {
    list.innerHTML = '<div class="s-label u-fs-11_5 u-c-red">Unable to load signed sessions.</div>';
  }
}

function renderSignedSessions(data) {
  const list = $('signed-sessions-list');
  if (!list) return;
  if (signedSessionsTimer) { clearInterval(signedSessionsTimer); signedSessionsTimer = null; }

  if (data?.error) {
    list.innerHTML = `<div class="s-label u-fs-11_5 u-c-red" title="${regEscapeHtml(data.error)}">Signed sessions could not be read.</div>`;
    return;
  }
  const rows = data?.sessions || [];
  if (!rows.length) {
    list.innerHTML = '<div class="s-label u-fs-11_5">No signed sessions stored yet — one is created the first time an extension needs it.</div>';
    return;
  }

  const loadedAt = Date.now();
  list.innerHTML = rows.map((r, i) => {
    const [stateLabel, tone] = SIGNED_STATE[r.state] || [r.state, 'muted'];
    const version = r.version ? ' · v' + regEscapeHtml(r.version) : '';
    const details = [];
    if (r.kind !== 'gateway' && r.extensions?.length) details.push('used by ' + r.extensions.join(', '));
    if (r.state === 'orphaned') details.push('no installed extension uses it');
    if (r.capabilities?.length) details.push(r.capabilities.join(', '));
    if (r.auth_paused_s) details.push('verification paused ' + signedDuration(r.auth_paused_s));
    const clearBtn = r.state === 'unverified' ? '' :
      `<button class="act-btn secondary u-p-4-10 u-fs-11" type="button" data-signed-clear="${regEscapeHtml(r.key)}" title="Drop this session so the next request verifies again.">Clear</button>`;
    return `
      <div class="sort-item reg-item">
        <div class="reg-item-main">
          <span class="reg-url">${regEscapeHtml(r.label)}${version}</span>
          <div class="s-label u-fs-11" data-signed-expiry="${i}"></div>
          ${details.length ? `<div class="s-label u-fs-11">${regEscapeHtml(details.join(' · '))}</div>` : ''}
        </div>
        <span class="u-items-center u-gap-8" style="display:flex;">
          <span class="u-fw-600 u-fs-12" data-tone="${tone}">${regEscapeHtml(stateLabel)}</span>
          ${clearBtn}
        </span>
      </div>`;
  }).join('');
  list.querySelectorAll('[data-signed-clear]').forEach(btn => {
    const used = rows.find((r) => r.key === btn.dataset.signedClear)?.extensions;
    btn.addEventListener('click', () => clearSignedSession(btn.dataset.signedClear, used));
  });

  const tick = () => {
    const elapsed = (Date.now() - loadedAt) / 1000;
    let lapsed = false;
    rows.forEach((r, i) => {
      const el = list.querySelector(`[data-signed-expiry="${i}"]`);
      if (!el) return;
      if (r.expires_in_s === null || r.expires_in_s === undefined) {
        el.textContent = r.state === 'unverified' ? 'Verifies on first use' : 'No expiry recorded';
        return;
      }
      const left = r.expires_in_s - elapsed;
      if (r.expires_in_s > 0 && left <= 0) lapsed = true;
      let text = left > 0 ? 'Expires in ' + signedDuration(left) : 'Expired ' + signedDuration(left) + ' ago';
      if (r.state === 'active' && r.refresh_in_s !== null && r.refresh_in_s !== undefined) {
        const refresh = r.refresh_in_s - elapsed;
        if (r.refresh_in_s > 0 && refresh <= 0) lapsed = true;
        text += refresh > 0 ? ' · refresh in ' + signedDuration(refresh) : ' · refresh due';
      }
      el.textContent = text;
    });
    // A session crossed its expiry while the tab was open: the state badge is
    // now wrong, so re-read rather than recolour on the client's guess.
    if (lapsed) loadSignedSessions();
  };
  tick();
  signedSessionsTimer = setInterval(() => {
    if (!document.body.contains(list) || !$('view-extensions')?.classList.contains('active')) {
      clearInterval(signedSessionsTimer); signedSessionsTimer = null;
      return;
    }
    tick();
  }, 1000);
}

async function clearSignedSession(key, extensions = []) {
  const shared = extensions.length > 1 ? ` It is shared by ${extensions.join(', ')}.` : '';
  if (!(await askConfirm(`Clear this signed session? The next request that needs it will verify again.${shared}`,
    { title: 'Clear session', ok: 'Clear' }))) return;
  try {
    const res = await window.pywebview.api.clear_signed_session(key);
    if (res?.ok) showToast('Signed session cleared.');
    else showToast(res?.error || 'Could not clear the session.', 'error');
  } catch (e) {
    showToast('Could not clear the session.', 'error');
  }
  loadSignedSessions();
}

async function pruneSignedSessions() {
  if (!(await askConfirm('Delete the session files no installed extension uses?', { title: 'Delete unused sessions', ok: 'Delete', danger: true }))) return;
  try {
    const res = await window.pywebview.api.prune_signed_sessions();
    if (res?.ok) {
      const n = res.removed?.length || 0;
      showToast(n ? `Removed ${n} orphaned session${n === 1 ? '' : 's'}.` : 'No orphaned sessions to remove.');
    } else {
      showToast(res?.error || 'Could not remove orphaned sessions.', 'error');
    }
  } catch (e) {
    showToast('Could not remove orphaned sessions.', 'error');
  }
  loadSignedSessions();
}

// ── Your library, in numbers (core/stats.py) ──────────────────────────────
//
// The download log read back as a dashboard. Everything here is derived from
// downloads this install actually made, so the view is honest about what it
// cannot know: genre, release year and duration are only recorded for
// downloads made since the feature landed, and each section reports its own
// coverage rather than presenting a fifth of the library as all of it.

function statsPeriodArgs() {
  const value = $('stats-period')?.value || 'all';
  if (value === 'year') return [new Date().getFullYear(), null];
  if (value === '365') return [null, 365];
  if (value === '30') return [null, 30];
  return [null, null];
}

function statsBytes(value) {
  const units = ['B', 'KB', 'MB', 'GB', 'TB'];
  let size = Number(value) || 0;
  let unit = 0;
  while (size >= 1024 && unit < units.length - 1) { size /= 1024; unit += 1; }
  return (unit === 0 ? size.toFixed(0) : size.toFixed(1)) + ' ' + units[unit];
}

function statsDuration(ms) {
  const seconds = Math.floor((Number(ms) || 0) / 1000);
  const days = Math.floor(seconds / 86400);
  const hours = Math.floor((seconds % 86400) / 3600);
  const minutes = Math.floor((seconds % 3600) / 60);
  if (days) return `${days}d ${hours}h`;
  if (hours) return `${hours}h ${minutes}m`;
  return `${minutes}m`;
}

function statsTile(label, value, hint) {
  return `
    <div class="stat-tile">
      <div class="stat-tile-value">${regEscapeHtml(value)}</div>
      <div class="stat-tile-label">${regEscapeHtml(label)}</div>
      ${hint ? `<div class="stat-tile-hint">${regEscapeHtml(hint)}</div>` : ''}
    </div>`;
}

// One ranking as labelled bars. `rows` is [{label, value, caption}], drawn
// relative to the largest value so the shape of the list is readable at a
// glance rather than needing the numbers to be compared by eye.
function statsBars(rows, formatValue) {
  if (!rows.length) return '<div class="s-label u-fs-11_5">Nothing here yet.</div>';
  const peak = Math.max(...rows.map((row) => row.value)) || 1;
  return rows.map((row) => `
    <div class="stat-bar-row">
      <div class="stat-bar-label" title="${regEscapeHtml(row.label)}">${regEscapeHtml(row.label)}</div>
      <div class="stat-bar-track" style="--v:${Math.max(1, Math.round((row.value / peak) * 20)) / 20}"></div>
      <div class="stat-bar-value">${regEscapeHtml((formatValue || String)(row.value))}</div>
    </div>`).join('');
}

function statsSection(title, inner, note) {
  return `
    <section class="st-sec">
      <h2>${regEscapeHtml(title)}</h2>
      ${note ? `<p class="st-note">${regEscapeHtml(note)}</p>` : ''}
      ${inner}
    </section>`;
}

let statsSmbScanActive = false;

function setStatsSmbStatus(message, isError = false) {
  const status = $('stats-smb-status');
  if (!status) return;
  status.textContent = message;
  status.classList.toggle('hidden', !message);
  status.classList.toggle('error', isError);
}

async function loadStatsSmbDestinations() {
  const select = $('stats-smb-destination');
  const button = $('stats-smb-scan');
  if (!select || !button) return;
  const previous = select.value;
  if (!window.pywebview?.api?.list_network_destinations) {
    select.replaceChildren(new Option('Network scan unavailable', ''));
    select.disabled = true;
    button.disabled = true;
    return;
  }
  try {
    // An HTTP(S) upload destination cannot be listed, so it is no library.
    const profiles = (await window.pywebview.api.list_network_destinations())
      .filter(profile => profile.type !== 'http');
    select.replaceChildren(new Option(
      profiles.length ? 'Select network library…' : 'No saved network destinations',
      '',
    ));
    for (const profile of profiles) {
      select.add(new Option(`${profile.name} — ${networkDestinationTarget(profile)}`, profile.id));
    }
    select.value = profiles.some(profile => profile.id === previous) ? previous : '';
    select.disabled = profiles.length === 0 || statsSmbScanActive;
    button.disabled = profiles.length === 0 || statsSmbScanActive;
  } catch (error) {
    select.replaceChildren(new Option('Network destinations unavailable', ''));
    select.disabled = true;
    button.disabled = true;
  }
}

async function scanSmbLibrary() {
  const profileId = $('stats-smb-destination')?.value;
  const button = $('stats-smb-scan');
  const profile = networkDestinations.find(item => item.id === profileId);
  const protocol = profile?.type === 'webdav' ? 'WebDAV' : 'SMB';
  if (!profileId || !button || statsSmbScanActive) return;
  if (!window.pywebview?.api?.scan_smb_library) {
    setStatsSmbStatus('Network library scanning is unavailable in this build.', true);
    return;
  }
  statsSmbScanActive = true;
  button.disabled = true;
  button.classList.add('ta-loading');
  setStatsSmbStatus(`Connecting to ${protocol} library…`);
  $('stats-body').innerHTML = `<div class="s-label u-fs-11_5">Scanning ${protocol} library…</div>`;
  try {
    const result = await window.pywebview.api.scan_smb_library(profileId);
    if (result?.status === 'error') throw new Error(result.error || 'Could not start network scan.');
  } catch (error) {
    finishSmbStatsScan();
    setStatsSmbStatus(error.message || 'Could not start network scan.', true);
  }
}

function finishSmbStatsScan() {
  statsSmbScanActive = false;
  $('stats-smb-scan')?.classList.remove('ta-loading');
  void loadStatsSmbDestinations();
}

window.app_smb_library_progress = function(payload) {
  const { done = 0, total = 0 } = payload || {};
  setStatsSmbStatus(total ? `Scanning network library · ${done} of ${total} files` : 'No supported audio files found.');
};

window.app_smb_library_results = function(report) {
  finishSmbStatsScan();
  const scan = report?.scan || {};
  const unreadable = scan.unreadable || 0;
  setStatsSmbStatus(
    `${scan.readable || 0} audio files read${unreadable ? ` · ${unreadable} unreadable` : ''}`,
    unreadable > 0 && !(scan.readable > 0),
  );
  renderStats(report);
};

window.app_smb_library_error = function(message) {
  finishSmbStatsScan();
  setStatsSmbStatus(message || 'Network library scan failed.', true);
};

// ── Listener profile (from Mornye mobile 5.4.5) ─────────────────────────────
// Stats' Listening tab: what the Player's listening record says about its
// listener (core/listener_profile.py), all time.
var statsTab = 'listening';
let statsLibraryLoaded = false;
let profileDoc = null;

function setStatsTab(tab) {
  statsTab = tab === 'library' ? 'library' : 'listening';
  document.querySelectorAll('[data-stats-tab]').forEach((b) => {
    const on = b.dataset.statsTab === statsTab;
    b.classList.toggle('active', on);
    b.setAttribute('aria-selected', String(on));
  });
  $('profile-body')?.classList.toggle('hidden', statsTab !== 'listening');
  $('stats-library-panel')?.classList.toggle('hidden', statsTab !== 'library');
  if (statsTab === 'listening') loadListenerProfile();
  else if (!statsLibraryLoaded) loadStats();
}

// "42%" of `whole`; "0%" without one.
function profileShare(part, whole) {
  return whole > 0 ? `${Math.round((part / whole) * 100)}%` : '0%';
}

// The last 30 days against the 30 before.
function profileChangeText(percent) {
  if (percent == null) return 'nothing to compare with yet';
  if (percent === 0) return 'as much as the 30 days before';
  return `${percent > 0 ? '+' : '−'}${Math.abs(percent)}% on the 30 days before`;
}

// A length of listening in words: "41 hours", "35 minutes".
function profileSpoken(ms) {
  const minutes = Math.floor((Number(ms) || 0) / 60000);
  if (minutes >= 60) {
    const hours = Math.floor(minutes / 60);
    return `${hours.toLocaleString('en-US')} hour${hours === 1 ? '' : 's'}`;
  }
  if (minutes >= 1) return `${minutes} minute${minutes === 1 ? '' : 's'}`;
  return 'less than a minute';
}

// The page's title.
function profileHeadline(ms) {
  return ms > 0 ? `You listened for ${profileSpoken(ms)} in the last 30 days` : 'Nothing played in the last 30 days';
}

// What is written over a month's column: whole hours.
function profileHoursShort(ms) {
  if (!(ms > 0)) return '0';
  return ms < 3600000 ? '<1h' : `${Math.floor(ms / 3600000)}h`;
}

// A date inside an English sentence, whatever the system's language:
// "4 Jan 2026", or "4 Jan" with `year` false.
function englishDay(date, year = true) {
  return date.toLocaleDateString('en-GB', { day: 'numeric', month: 'short', ...(year ? { year: 'numeric' } : {}) });
}

function profileDayLabel(day) {
  if (!day) return '';
  const d = new Date(`${day}T12:00:00`);
  return Number.isNaN(d.getTime()) ? day : englishDay(d);
}

// The twelve months as columns, each with its value written over it.
function profileMonths(values, labels) {
  const peak = Math.max(1, ...values);
  return `<ol class="st-months">${values.map((v, i) => `
    <li style="--v:${(v / peak).toFixed(3)}">
      <span class="st-sr">${regEscapeHtml(labels[i] || '')}: ${v > 0 ? profileSpoken(v) : 'nothing'}</span>
      <span class="st-month-value" aria-hidden="true">${regEscapeHtml(profileHoursShort(v))}</span>
      <span class="st-month-bar" aria-hidden="true"></span>
      <span class="st-month-name" aria-hidden="true">${regEscapeHtml((labels[i] || '').slice(0, 3))}</span>
    </li>`).join('')}</ol>`;
}

// Many small columns (30 days, 24 hours): the shape, and every value in a
// list that opens under it, for the keyboard and screen readers.
function profileColumns(values, labels, title, format) {
  const peak = Math.max(1, ...values);
  return `<div class="profile-cols" aria-hidden="true">${values.map((v, i) =>
    `<span class="profile-col" style="--v:${(v / peak).toFixed(3)}" title="${regEscapeHtml(`${labels[i]}: ${format(v)}`)}"></span>`).join('')}</div>
    <details class="st-values"><summary>${regEscapeHtml(title)}</summary><dl>${values.map((v, i) =>
      `<div><dt>${regEscapeHtml(labels[i])}</dt><dd>${regEscapeHtml(format(v))}</dd></div>`).join('')}</dl></details>`;
}

// A ranking whose rows open or play what they name. `rows` is
// [{main, sub, value, action}]; a row without an action is just text.
function profileList(title, rows) {
  if (!rows.length) return '';
  return statsSection(title, `<ol class="st-list">${rows.map((r, i) => {
    const inner = `<span class="st-rank">${i + 1}</span>
      <span class="st-row-main"><span class="st-row-title">${regEscapeHtml(r.main)}</span>${r.sub ? `<span class="st-row-sub">${regEscapeHtml(r.sub)}</span>` : ''}</span>
      <span class="st-row-value">${regEscapeHtml(r.value)}</span>`;
    return `<li>${r.action ? `<button type="button" class="st-row" data-onclick="${r.action}">${inner}</button>` : `<div class="st-row">${inner}</div>`}</li>`;
  }).join('')}</ol>`);
}

// A top artist opens their page in the Library, an album its own; a song
// plays, with the other top songs after it.
function statsOpenArtist(i) {
  const name = profileDoc?.top_artists?.[i]?.name;
  if (!name || !enterLibrary()) return;
  const open = () => {
    const key = libArtistKey(name);
    const artists = libAll().artists;
    // The ranking cuts names at "," and "&" (core/listener_profile.py):
    // "Tyler" opens "Tyler, The Creator", the artist the Library knows.
    const found = artists.find(a => a.key === key)
      || artists.find(a => a.name.split(/\s*[;,/]\s*|\s+&\s+|\s+feat\.?\s+|\s+ft\.?\s+/i).some(n => libArtistKey(n) === key));
    if (found) openPlayerArtist(found.key);
    return !!found;
  };
  // The Library may still be loading from its store.
  if (!open()) setTimeout(() => { if (!open()) { $('player-search').value = name; setPlayerTab('songs'); } }, 700);
}

// Its song says which album it is: a guest or a compilation files it under
// another artist than the song's. The Library may still be filling.
async function statsOpenAlbum(i) {
  const a = profileDoc?.top_albums?.[i];
  if (!a || !enterLibrary()) return;
  const find = () => lib.items.find(t => a.path && t.path === a.path);
  for (let waited = 0; a.path && !find() && waited < 20000; waited += 250) {
    if (!lib.loading && (lib.items.length || waited >= 3000)) break;
    await new Promise(resolve => setTimeout(resolve, 250));
    if (!$('view-player').classList.contains('active')) return;
  }
  openHomeAlbum(libAlbumKey(find() || a), a.album);
}

function statsPlaySong(i) {
  const songs = profileDoc?.top_tracks || [];
  if (!songs[i]?.path) return;
  playHomeSongs(songs, songs.slice(0, i).filter(s => s.path).length, false, 'Top songs');
}

// The Library fills from its store or a scan after its view opens.
async function statsPlaySomething() {
  openLibrary('songs');
  for (let waited = 0; waited < 20000; waited += 250) {
    if (!$('view-player').classList.contains('active')) return;
    const songs = lib.view.length ? lib.view : libPlayAll();
    if (songs.some(t => !libTrackMissing(t))) { playAllFromLibrary(true); return; }
    // A moment for the default folder to be found and its scan to start.
    if (!lib.loading && waited >= 3000) {
      toastMgr.info(libFolders().length
        ? 'Your library has no songs to play yet.'
        : 'Add a music folder in Settings, then there is something to play.');
      return;
    }
    await new Promise(resolve => setTimeout(resolve, 250));
  }
  toastMgr.info('The Library is still loading. Press Play there once its songs show.');
}

async function loadListenerProfile() {
  const body = $('profile-body');
  if (!body) return;
  if (!window.pywebview?.api?.get_listener_profile) {
    body.innerHTML = '<div class="s-label u-fs-11_5">The listener profile is unavailable in this build.</div>';
    return;
  }
  body.innerHTML = skeletonHTML(3, false);
  let doc = null;
  try { doc = await window.pywebview.api.get_listener_profile(); } catch (e) { doc = null; }
  renderListenerProfile(doc);
}

function renderListenerProfile(doc) {
  const body = $('profile-body');
  if (!body) return;
  if (!doc || doc.status !== 'ok') {
    body.innerHTML = `<h1>Listening</h1><p class="st-note u-c-red">${regEscapeHtml(doc?.error || 'Could not read the listening record.')}</p>`;
    return;
  }
  profileDoc = doc;
  if (doc.empty) {
    body.innerHTML = `<div class="st-empty"><h1>Nothing played yet</h1>
      <p>Your listening shows up here once you play some music in Mornye.</p>
      <button type="button" class="act-btn primary" data-player data-onclick="statsPlaySomething()">Play something</button></div>`;
    return;
  }
  const at = doc.all_time || {};
  const month = doc.last_30_days || {};
  const hab = doc.habits || {};
  const snd = doc.sound || {};
  const rh = doc.rhythm || {};
  const coll = doc.collection || {};
  const WEEK = ['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday'];
  const count = n => (n || 0).toLocaleString('en-US');
  const parts = [`<header class="st-title"><h1>${regEscapeHtml(profileHeadline(month.milliseconds))}</h1>
    <p>${doc.since ? `Listening recorded since ${regEscapeHtml(profileDayLabel(doc.since))}. ` : ''}${regEscapeHtml(profileSpoken(at.milliseconds))} in all.</p>
    <button type="button" class="act-btn secondary" data-onclick="openRewind()">Your ${rewindYear(new Date())}</button></header>`];

  const months = hab.months || [];
  if (months.some(v => v > 0)) {
    parts.push(statsSection('Last 12 months', profileMonths(months, hab.month_labels || [])));
  }

  const tops = [
    profileList('Top artists', (doc.top_artists || []).map((a, i) => (
      { main: a.name, value: statsDuration(a.milliseconds), action: `statsOpenArtist(${i})` }))),
    profileList('Top albums', (doc.top_albums || []).map((a, i) => (
      { main: a.album, sub: a.artist, value: statsDuration(a.milliseconds), action: `statsOpenAlbum(${i})` }))),
    profileList('Top songs', (doc.top_tracks || []).map((t, i) => (
      { main: t.title, sub: t.artist, value: `${t.plays} play${t.plays === 1 ? '' : 's'}`, action: t.path && !playerOff() ? `statsPlaySong(${i})` : '' }))),
  ].join('');
  if (tops) parts.push(`<div class="st-cols">${tops}</div>`);

  const bars = [];
  const genres = doc.genres || [];
  if (genres.length) {
    bars.push(statsSection('Taste by genre', statsBars(
      genres.slice(0, 10).map(g => ({ label: g.name, value: g.milliseconds })),
      v => profileShare(v, doc.genre_ms)),
      `${doc.genre_count} genres; shares of the songs with a genre tag.`));
  }
  const decades = snd.decades || [];
  if (decades.length) {
    bars.push(statsSection('Decades', statsBars(
      decades.map(d => ({ label: `${d.decade}s`, value: d.milliseconds })), v => profileShare(v, snd.decade_ms))));
  }
  if (rh.played_through + rh.skipped > 0) {
    const hours = rh.hours || [];
    const DAYPART = { morning: 'Morning', afternoon: 'Afternoon', evening: 'Evening', night: 'Night' };
    const note = rh.enough
      ? `Mostly in the ${(rh.daypart || '').toLowerCase()}, busiest around ${rh.peak_hour}:00 · ${profileShare(rh.played_through, rh.played_through + rh.skipped)} played through`
      : `Needs 20 songs played through or skipped to say much; ${rh.played_through + rh.skipped} so far.`;
    bars.push(statsSection('Time of day',
      statsBars(Object.entries(rh.dayparts || {}).map(([k, v]) => ({ label: DAYPART[k] || k, value: v })), v => `${v} songs`)
      + profileColumns(hours, hours.map((_, h) => `${h}:00`), 'Songs played through at each hour', n => `${n} songs`),
      note));
  }
  if (bars.length) parts.push(`<div class="st-cols">${bars.join('')}</div>`);

  const recent = hab.recent || [];
  const dayLabels = recent.map((_, i) => {
    const d = new Date(); d.setDate(d.getDate() - (recent.length - 1 - i));
    return englishDay(d, false);
  });
  parts.push(statsSection('Last 30 days', `<div class="stat-tiles">
      ${statsTile('listened', statsDuration(month.milliseconds), profileChangeText(month.change_percent))}
      ${statsTile('songs', count(month.songs))}
      ${statsTile('days with music', month.active_days || 0)}
      ${statsTile('new artists', month.new_artist_count || 0, (month.new_artists || []).slice(0, 3).join(', '))}
    </div>${profileColumns(recent, dayLabels, 'Listening on each day', statsDuration)}`));

  parts.push(statsSection('All time', `<div class="stat-tiles">
    ${statsTile('listened', statsDuration(at.milliseconds), doc.since ? `since ${profileDayLabel(doc.since)}` : '')}
    ${statsTile('plays', count(at.plays))}
    ${statsTile('songs', count(at.songs))}
    ${statsTile('artists', count(at.artists))}
    ${statsTile('days with music', count(at.active_days))}
    ${statsTile('day streak', at.current_streak || 0, `longest ${at.longest_streak || 0}`)}
    ${at.peak_day ? statsTile('biggest day', statsDuration(at.peak_day_ms), profileDayLabel(at.peak_day)) : ''}
    ${at.replay ? statsTile('on repeat', `${at.replay.plays}×`, `${at.replay.title} on ${profileDayLabel(at.replay.day)}`) : ''}
  </div>`));

  const rest = [];
  const traits = doc.traits || [];
  if (traits.length) {
    rest.push(statsSection('Listener type', `<ul class="profile-traits">${traits.map(t =>
      `<li><strong>${regEscapeHtml(t.name)}</strong><span>${regEscapeHtml(t.text)}</span></li>`).join('')}</ul>`));
  }
  if ((hab.weekdays || []).some(v => v > 0)) {
    const best = hab.weekdays.indexOf(Math.max(...hab.weekdays));
    rest.push(statsSection('Listening habits', statsBars(
      hab.weekdays.map((v, i) => ({ label: WEEK[i], value: v })), statsDuration),
      `An active day averages ${statsDuration(hab.average_ms)}; ${WEEK[best]} is the busiest.`));
  }
  if (snd.quality_ms > 0) {
    const q = snd.quality || {};
    rest.push(statsSection('Sound', statsBars([
      { label: 'Hi-Res', value: q.hiRes || 0 },
      { label: 'Lossless', value: q.lossless || 0 },
      { label: 'Lossy', value: q.lossy || 0 },
      ...(snd.formats || []).map(f => ({ label: f.name, value: f.milliseconds })),
    ].filter(r => r.value > 0), v => profileShare(v, snd.quality_ms))));
  }
  if (rest.length) parts.push(`<div class="st-cols">${rest.join('')}</div>`);

  if (coll.songs || coll.downloads) {
    parts.push(statsSection('Collection', `<div class="stat-tiles">
      ${statsTile('songs', count(coll.songs))}
      ${statsTile('albums', count(coll.albums))}
      ${statsTile('artists', count(coll.artists))}
      ${statsTile('genres', count(coll.genres))}
      ${statsTile('playlists', count(coll.playlists))}
      ${statsTile('of music', statsDuration(coll.duration_ms))}
      ${statsTile('downloaded', count(coll.downloads))}
    </div>`));
  }
  body.innerHTML = parts.join('');
}

// The Library tab's title: what is there.
function statsLibraryTitle(doc) {
  const n = doc?.totals?.tracks || 0;
  if (!n) return 'Your library';
  const where = doc.source === 'webdav' ? 'in your WebDAV library' : doc.source === 'smb' ? 'in your SMB library' : 'on disk';
  return `${n.toLocaleString('en-US')} track${n === 1 ? '' : 's'} ${where}`;
}

let statsRequest = 0;

// The tab on screen; the other is read when it is opened.
async function loadStats() {
  if (statsTab === 'listening') {
    statsLibraryLoaded = false;
    loadListenerProfile();
    return;
  }
  statsLibraryLoaded = true;
  // Only the newest request draws: an older period may answer later.
  const token = ++statsRequest;
  const body = $('stats-body');
  if (!body) return;
  void loadStatsSmbDestinations();
  if (!window.pywebview?.api?.get_stats) {
    body.innerHTML = '<div class="s-label u-fs-11_5">Statistics are unavailable in this build.</div>';
    return;
  }
  body.innerHTML = skeletonHTML(3, false);
  try {
    const [year, days] = statsPeriodArgs();
    const doc = await window.pywebview.api.get_stats(year, days, 10, true);
    if (token === statsRequest) renderStats(doc);
  } catch (e) {
    if (token !== statsRequest) return;
    body.innerHTML = '<div class="s-label u-fs-11_5 u-c-red">Could not read the download log.</div>';
  }
}

function renderStats(doc) {
  const body = $('stats-body');
  if (!body) return;
  if (!doc || doc.error) {
    body.innerHTML = `<div class="s-label u-fs-11_5 u-c-red">${regEscapeHtml(doc?.error || 'No data.')}</div>`;
    return;
  }

  if ($('stats-title')) $('stats-title').textContent = statsLibraryTitle(doc);
  const totals = doc.totals || {};
  const isNetworkScan = ['smb', 'webdav'].includes(doc.source);
  const sourceLabel = doc.source === 'webdav' ? 'WebDAV library' : 'SMB library';
  if (!totals.tracks) {
    const scan = doc.scan || {};
    body.innerHTML = `<div class="st-sec">${emptyState(
      'chart',
      isNetworkScan ? 'No readable audio files' : 'Nothing to count yet',
      isNetworkScan
        ? `${scan.files || 0} supported audio files scanned; none had readable metadata.`
        : 'This is built from the download log, which fills up as you fetch tracks. '
          + 'Come back after a download or two.',
    )}</div>`;
    return;
  }

  const sections = [];
  if (isNetworkScan) {
    const scan = doc.scan || {};
    sections.push(`<div class="stats-source-note"><strong>${sourceLabel}</strong><span>${regEscapeHtml(doc.source_name || '')} · ${scan.files || 0} files scanned${scan.unreadable ? ` · ${scan.unreadable} unreadable` : ''}</span></div>`);
  }

  sections.push(`
    <div class="stat-tiles">
      ${statsTile('tracks', totals.tracks)}
      ${statsTile('artists', totals.artists)}
      ${statsTile('albums', totals.albums)}
      ${statsTile('on disk', statsBytes(totals.bytes))}
      ${totals.listening_known
        ? statsTile('of music', statsDuration(totals.listening_ms),
            totals.listening_known === totals.tracks ? '' : `timed for ${totals.listening_known} of them`)
        : ''}
      ${totals.failed ? statsTile('failed', totals.failed, `${Math.round((totals.success_rate || 0) * 100)}% succeeded`) : ''}
    </div>`);
  // Files the Player found that Mornye did not download (core/stats.py).
  if (totals.library_tracks) {
    sections.push(`<div class="stats-source-note"><strong>${totals.library_tracks.toLocaleString()} from before Mornye</strong><span>tracks in your Player library that Mornye did not download. They count in the totals and rankings, not in the activity.</span></div>`);
  }

  sections.push(statsSection('Top artists', statsBars(
    (doc.top_artists || []).map((e) => ({ label: e.name, value: e.tracks })),
  )));

  const albums = (doc.top_albums || []).map((e) => ({
    label: e.artist ? `${e.name} — ${e.artist}` : e.name,
    value: e.tracks,
  }));
  sections.push(statsSection('Top albums', statsBars(albums)));

  const genres = doc.top_genres || { entries: [] };
  sections.push(statsSection(
    'Top genres',
    statsBars((genres.entries || []).map((e) => ({ label: e.name, value: e.tracks }))),
    genres.unknown
      ? isNetworkScan
        ? `Genre tags found for ${genres.known} of ${totals.tracks} readable tracks.`
        : `Known for ${genres.known} of ${totals.tracks} tracks — a genre needs metadata enrichment to have been on when the track was downloaded.`
      : '',
  ));

  const decades = doc.decades || { entries: [] };
  if ((decades.entries || []).length) {
    sections.push(statsSection(
      'By decade',
      statsBars(decades.entries.map((e) => ({ label: e.name, value: e.tracks }))),
      decades.unknown
        ? `${isNetworkScan ? 'Release year tags' : 'Release year'} known for ${decades.known} of ${totals.tracks} tracks.`
        : '',
    ));
  }

  const repeats = doc.top_tracks || [];
  if (repeats.length) {
    sections.push(statsSection(
      isNetworkScan ? 'Top tracks' : 'Fetched more than once',
      statsBars(repeats.map((e) => ({ label: `${e.name} — ${e.artist}`, value: e.tracks }))),
      isNetworkScan
        ? `Most common track names and artists discovered in the ${doc.source.toUpperCase()} library scan.`
        : 'A re-download after a quality upgrade, or the same song from two playlists.',
    ));
  }

  if (!isNetworkScan) {
    sections.push(statsSection('Providers', statsBars(
      (doc.providers || []).map((e) => ({ label: e.name, value: e.tracks })),
    )));
  }

  const formats = doc.formats || [];
  if (formats.length) {
    sections.push(statsSection('Formats', statsBars(
      formats.map((e) => ({ label: (e.name || '').toUpperCase(), value: e.tracks })),
    )));
  }

  const timeline = (doc.timeline || []).slice(-12);
  if (!isNetworkScan && timeline.length) {
    sections.push(statsSection('Last months', statsBars(
      timeline.map((e) => ({ label: e.month, value: e.tracks })),
    )));
  }

  const activity = doc.activity || {};
  const weekdays = ['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday'];
  if (!isNetworkScan && (activity.by_weekday || []).some((n) => n)) {
    sections.push(statsSection('By weekday', statsBars(
      activity.by_weekday.map((count, index) => ({ label: weekdays[index], value: count })),
    )));
  }

  const facts = [];
  if (!isNetworkScan && activity.busiest_day) {
    facts.push(`Busiest day: ${activity.busiest_day.date} (${activity.busiest_day.tracks} tracks)`);
  }
  if (!isNetworkScan && activity.active_days) {
    facts.push(`Downloaded on ${activity.active_days} day(s) · longest streak ${activity.longest_streak}`);
  }
  if (!isNetworkScan && doc.first) {
    const when = englishDay(new Date((doc.first.downloaded_at || 0) * 1000));
    facts.push(`First in this period: ${doc.first.title} — ${doc.first.artist} (${when})`);
  }
  if (facts.length) {
    sections.push(statsSection(
      'Highlights',
      facts.map((fact) => `<p class="st-note">${regEscapeHtml(fact)}</p>`).join(''),
    ));
  }

  body.innerHTML = sections.join('');
}

// ── CSV import (core/csv_source.py) ───────────────────────────────────────
//
// The file is read here, in the browser, and only its text crosses to Python
// — so this works identically in the desktop window and over `--web`, and a
// server never has to be able to see the user's disk.

// Blob.text() everywhere it exists, FileReader where it doesn't — the
// desktop window runs whatever webview the operating system ships, which on
// an older install predates it.
function readFileAsText(file) {
  if (typeof file.text === 'function') return file.text();
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result || ''));
    reader.onerror = () => reject(reader.error || new Error('read failed'));
    reader.readAsText(file);
  });
}

function openCsvPicker() {
  $('csvFileInput')?.click();
}

async function onCsvFileChosen(input) {
  const file = input?.files?.[0];
  // Cleared straight away so choosing the same file twice in a row still
  // fires a change event.
  if (input) input.value = '';
  if (!file) return;

  if (file.size > 2000000) {
    showToast('That file is too large to import (2 MB max).', 'error');
    return;
  }
  if (!window.pywebview?.api?.fetch_csv) {
    showToast('CSV import is unavailable in this build.', 'error');
    return;
  }

  let text;
  try {
    text = await readFileAsText(file);
  } catch (e) {
    showToast('Could not read that file.', 'error');
    return;
  }

  // The tracklist shows on Home; a page with unsaved edits may keep the window.
  await new Promise(done => switchView('home', done));

  try {
    const started = await window.pywebview.api.fetch_csv(text, file.name);
    if (started?.status === 'error') {
      showToast(started.error || 'Could not read that file.', 'error');
      return;
    }
    onImportStarted();
    showToast(`Reading ${file.name}… rows without a link are matched against the catalogue.`, 'info');
  } catch (e) {
    showToast(e.message || 'CSV import failed.', 'error');
  }
}

// Pushed by api_mixins/csv_import.py through both long phases of an import:
// matching the rows against the catalogue, then fetching the metadata of
// every link that matched. A large file is minutes of work in each, and
// without this the import said nothing between "Reading the file…" and the
// finished track list — a file whose columns were mapped wrong looked
// exactly like one that was working, and a stalled fetch like a slow one.
// Three numbers, because they answer different questions: how far along it
// is, how much of it is coming back, and how much is being lost.
window.app_csv_progress = function (payload) {
  const { phase = 'matching', done = 0, total = 0, found = 0, missing = 0 } = payload || {};
  const matching = phase === 'matching';
  const label =
    `${matching ? 'Matching' : 'Fetching metadata'} ${done}/${total} · ` +
    `${found} ${matching ? 'found' : 'ready'}` +
    (missing ? ` · ${missing} ${matching ? 'not found' : 'without metadata'}` : '');
  // The line itself is already on screen: the same counter arrives as an
  // app_set_progress label. This puts it on the button that started the
  // import too, since that is where the pointer is, and marks the button
  // busy — without touching its innerHTML, which is the icon.
  const btn = $('csvBtn');
  if (!btn) return;
  btn.title = label;
  btn.setAttribute('aria-label', label);
  // Only the metadata phase reaching its total ends the import; matching
  // hits done === total and is immediately followed by the second phase.
  btn.classList.toggle('is-busy', matching || done < total);
};

// Pushed by api_mixins/csv_import.py once the track list is ready. The table
// itself is filled by the ordinary showTracklist event, so this only reports
// on the rows that did not make it.
window.app_csv_loaded = function (payload) {
  const missed = (payload?.unresolved || []).length;
  const failed = payload?.failed || 0;
  const btn = $('csvBtn');
  if (btn) btn.classList.remove('is-busy');
  if (dropCancelledImport(payload)) return;
  // The list on screen is a file's now, not the last link's.
  currentUrl = '';
  clearLinkOwned();
  if (onImportResult(payload || {})) return;
  if (missed || failed) {
    const parts = [];
    if (missed) parts.push(`${missed} row(s) could not be matched`);
    // A row can match a link whose metadata then fails to fetch, which is
    // why this is a separate number from the unmatched rows: together they
    // account for the gap between the file's line count and the table's.
    if (failed) parts.push(`${failed} link(s) returned no metadata`);
    showToast(`${payload.tracks} track(s) loaded · ${parts.join(' · ')} (see the log).`, 'info');
  } else {
    showToast(`${payload.tracks} track(s) loaded from ${payload.file}.`, 'success');
  }
};

window.app_csv_error = function (payload) {
  const btn = $('csvBtn');
  if (btn) btn.classList.remove('is-busy');
  if (dropCancelledImport(payload)) return;
  onImportApplyError(payload?.error || 'CSV import failed.', payload?.token);
  // Nothing matched, but there are close guesses to choose from.
  if (payload?.uncertain?.length) onImportResult(payload);
  showToast(payload?.error || 'CSV import failed.', 'error');
};
