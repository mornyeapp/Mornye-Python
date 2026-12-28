// js/extensions-page.js — the Extensions page: what is installed, how each one
// is doing, and its own settings.
// Part of the app script: see the note at the top of app.js.

//: What a raw error means, in the order they are tried.
const EXT_ERRORS = [
  [/requires ['"]?[\w.]*(utilities|signed_session)|no module named|has no attribute|is not a function|does not implement|no method:/i,
    'This extension needs a feature this version of Mornye does not have. Update Mornye or the extension.'],
  [/\b429\b|rate.?limit|too many requests/i, 'The service asked to slow down.'],
  [/\b40[13]\b|unauthori[sz]ed|forbidden|verification/i, 'The service refused the request. It may need you to sign in again.'],
  [/\b404\b|not found/i, 'The service did not have what was asked for.'],
  [/timed? ?out|timeout/i, 'The service did not answer in time.'],
  [/connection|connect error|network|resolve|getaddrinfo|ECONN|\b5\d\d\b/i, 'Could not reach the service.'],
];

function plainExtensionError(text) {
  const raw = String(text || '').trim();
  if (!raw) return '';
  const known = EXT_ERRORS.find(([pattern]) => pattern.test(raw));
  if (known) return known[1];
  // A sentence of the extension's own stays; a traceback does not.
  return /Traceback|Error:|Exception|['"]\w+(\.\w+){2,}['"]/.test(raw)
    ? 'The extension stopped with an error.' : raw;
}

// One row per installed extension, from what the backend already answers.
function extensionRows({ health = [], settings = [], services = [], lyrics = [], metadata = [],
  feeds = [], sessions = [], flacora = [], updates = {} }) {
  const names = (list) => new Set(list.map((row) => String(row.id || '').replace(/^ext:/, '')));
  const [lyricsIds, metadataIds, feedIds] = [lyrics, metadata, feeds].map(names);
  const stats = new Map(health.map((row) => [row.provider, row]));
  const row = (name, key, base) => {
    const stat = stats.get(key) || {};
    const does = [];
    const types = stat.types || [];
    const from = services.filter((s) => (s.extensions || []).includes(name)).map((s) => s.label);
    if (from.length) does.push(`Downloads from ${from.join(', ')}`);
    else if (types.includes('download_provider')) does.push('Downloads');
    if (lyricsIds.has(name) || types.includes('lyrics_provider')) does.push('Lyrics');
    if (metadataIds.has(name) || types.includes('metadata_provider')) does.push('Song details');
    if (feedIds.has(name)) does.push('Recommendations');
    const lapsed = sessions.some((s) => (s.extensions || []).includes(name)
      && (s.state === 'expired' || s.auth_paused_s));
    const failing = stat.attempts > 0 && healthTone(stat) === 'error';
    return {
      name, key, ...base,
      does: does.join(' · ') || base.does || 'Extension',
      stat,
      error: plainExtensionError(stat.last_error),
      state: base.problem ? 'problem' : base.update ? 'update' : lapsed ? 'signin' : failing ? 'failing' : 'ok',
    };
  };
  const own = health.filter((r) => r.installed && String(r.provider).startsWith('ext:')
    && !String(r.provider).startsWith('ext:flacora-'))
    .map((r) => {
      const name = r.provider.slice(4);
      const form = settings.find((s) => s.name === name);
      return row(name, r.provider, { label: r.display_name || name, version: r.version || form?.version || '', form });
    });
  const theirs = flacora.map((x) => row(x.id, `ext:flacora-${x.id}`, {
    label: x.name, version: x.version || '', flacora: true, problem: x.problem || '',
    update: updates[x.id] || '',
    does: (x.services || []).length ? `Downloads from ${x.services.join(', ')}` : FLACORA_KIND_LABELS[x.kind] || x.kind,
  }));
  return [...own, ...theirs].sort((a, b) => a.label.toLowerCase().localeCompare(b.label.toLowerCase()));
}

function extensionsHeadline(rows) {
  if (!rows.length) return 'No extensions yet';
  const many = (n, one, some) => `${n} extension${n === 1 ? '' : 's'} ${n === 1 ? one : some}`;
  const count = (state) => rows.filter((row) => row.state === state).length;
  if (count('update')) return many(count('update'), 'needs an update', 'need an update');
  const broken = count('failing') + count('problem') + count('signin');
  if (broken) return many(broken, 'needs attention', 'need attention');
  return many(rows.length, 'installed', 'installed');
}

const EXT_STATES = {
  ok: ['Working', 'ok', ''],
  failing: ['Failing often', 'error', 'Details'],
  problem: ['Not working', 'error', 'Details'],
  update: ['Update available', 'warn', 'Get update'],
  signin: ['Needs sign-in', 'warn', 'Verify again'],
};

function extensionRowHtml(x) {
  const [state, tone, action] = EXT_STATES[x.state];
  const stat = x.stat.attempts
    ? `${x.stat.successes} of ${x.stat.attempts} requests succeeded, about ${x.stat.avg_duration_s} s each.`
    : 'Not used yet.';
  const why = x.problem || x.error;
  const form = x.form
    ? `${x.form.settings.map((entry) => extSettingFieldHtml(x.form, entry, x.name)).join('')}
        ${extLocalNetworkRowHtml(x.form)}
        <div class="s-row ext-form-actions">
          <button class="act-btn secondary" type="button" data-onclick="resetExtensionSettings('${regEscapeHtml(x.name)}')">Reset to defaults</button>
          <button class="act-btn primary" type="button" data-onclick="saveExtensionSettings('${regEscapeHtml(x.name)}', this)">Save</button>
        </div>`
    : `<p class="ext-none">${x.flacora ? 'Its options are under Advanced, Flacora extensions.' : 'This extension has no settings.'}</p>`;
  return `
    <details class="ext-row" data-ext="${regEscapeHtml(x.name)}">
      <summary>
        <span class="ext-main"><strong>${regEscapeHtml(x.label)}</strong><small>${regEscapeHtml(x.does)}</small></span>
        <span class="ext-version">${x.version ? 'v' + regEscapeHtml(x.version) : ''}</span>
        <span class="ext-state" data-tone="${tone}">${state}${why && x.state !== 'ok' ? `<small>${regEscapeHtml(why)}</small>` : ''}</span>
        <span class="ext-actions">
          ${action ? `<button type="button" class="act-btn secondary" data-onclick="event.preventDefault(); extensionAction(this, '${x.state}')">${action}</button>` : ''}
          <button type="button" class="ext-more" aria-label="More for ${regEscapeHtml(x.label)}" aria-haspopup="menu" data-onclick="event.preventDefault(); extensionMenu(this, ${x.flacora ? 'true' : 'false'})">…</button>
        </span>
      </summary>
      <div class="ext-body">
        <p class="ext-health">${stat}${x.error ? ` Last error: <span title="${regEscapeHtml(x.stat.last_error)}">${regEscapeHtml(x.error)}</span>` : ''}</p>
        ${form}
      </div>
    </details>`;
}

// A field of this row holds something that is not stored yet.
function extRowEdited(row) {
  return [...row.querySelectorAll('[data-key]')].some((el) => {
    if (el.type === 'checkbox') return el.checked !== el.defaultChecked;
    if (el.tagName !== 'SELECT') return el.value !== el.defaultValue;
    const stored = [...el.options].findIndex((o) => o.defaultSelected);
    return el.selectedIndex !== Math.max(0, stored);
  });
}

// Where the focus was inside a row, to find the same place in the redrawn one.
function extFocusSelector(el) {
  if (el.dataset.key) return `[data-key="${CSS.escape(el.dataset.key)}"]`;
  if (el.classList.contains('ext-more')) return '.ext-more';
  if (el.dataset.onclick) return `[data-onclick="${CSS.escape(el.dataset.onclick)}"]`;
  return 'summary';
}

// Only one accent button in view: Save of an open row, else Add.
function syncExtensionPrimary() {
  const add = document.querySelector('[data-onclick="addRegistryLink()"]');
  if (!add) return;
  const saving = !!$('ext-settings-list').querySelector('details[open] .ext-form-actions');
  add.classList.toggle('primary', !saving);
  add.classList.toggle('secondary', saving);
}
if (typeof document !== 'undefined') {
  $('ext-settings-list')?.addEventListener('toggle', syncExtensionPrimary, true);
}

// Redraws the list around what is being edited: a row with unsaved fields, or
// with the focus in its form, keeps its form.
function renderExtensionSettings(rows, note = '') {
  const list = $('ext-settings-list');
  if (!list) return;
  $('ext-page-title').textContent = extensionsHeadline(rows);
  const focused = document.activeElement;
  const at = list.contains(focused) ? focused.closest('details')?.dataset.ext : undefined;
  const selector = at === undefined ? '' : extFocusSelector(focused);
  const old = new Map([...list.querySelectorAll('details[data-ext]')].map((d) => [d.dataset.ext, d]));
  const box = document.createElement('div');
  box.innerHTML = (note ? `<p class="ext-none" role="status">${regEscapeHtml(note)}</p>` : '')
    + (rows.length ? rows.map(extensionRowHtml).join('')
      : '<p class="ext-none">Nothing is installed. Add a registry below.</p>');
  const next = [...box.children].map((fresh) => {
    const row = old.get(fresh.dataset.ext);
    if (!row) return fresh;
    fresh.open = row.open;
    const editing = extRowEdited(row) || !!row.querySelector('.ext-body').contains(focused);
    if (extRedraw.has(row.dataset.ext) || !editing) return fresh;
    row.querySelector('summary').replaceWith(fresh.querySelector('summary'));
    row.querySelector('.ext-health').replaceWith(fresh.querySelector('.ext-health'));
    return row;
  });
  extRedraw.clear();
  [...list.children].forEach((child) => { if (!next.includes(child)) child.remove(); });
  next.forEach((child, i) => {
    if (list.children[i] !== child) list.insertBefore(child, list.children[i] || null);
  });
  if (at !== undefined && document.activeElement !== focused) {
    const row = next.find((child) => child.dataset.ext === at);
    const target = focused.isConnected ? focused
      : row?.querySelector(selector) || row?.querySelector('summary');
    target?.focus({ preventScroll: true });
  }
  syncExtensionPrimary();
}

let extListSeq = 0;
let extListLatest = Promise.resolve();
const extRedraw = new Set(); // rows just saved or reset: drawn afresh

// The page's list; also what its Refresh and every change to a setting call.
// `saved` names a row whose fields are stored now.
function loadExtensionSettings(saved) {
  if (saved) extRedraw.add(saved);
  extListLatest = readExtensionList(++extListSeq);
  return extListLatest;
}

// An answer that a newer request has overtaken draws nothing.
async function readExtensionList(seq) {
  loadCustomEndpoints();
  const list = $('ext-settings-list');
  const api = window.pywebview?.api;
  if (!list || !api?.get_extension_health) return;
  const ask = async (method, pick) => {
    try { return pick(await api[method]()) || []; } catch (e) { return []; }
  };
  let answer;
  try { answer = await api.get_extension_health(); } catch (e) { answer = { error: String(e) }; }
  if (seq !== extListSeq) return extListLatest;
  if (!answer || answer.error) {
    if (list.querySelector('details')) { showToast('Could not read the installed extensions.', 'error'); return; }
    $('ext-page-title').textContent = 'Extensions';
    list.innerHTML = '<p class="ext-none">Could not read the installed extensions.</p>';
    return;
  }
  let signed;
  try { signed = await api.get_signed_sessions(); } catch (e) { signed = { error: String(e) }; }
  const [settings, services, lyrics, metadata, feeds, flacora] = await Promise.all([
    ask('list_extension_settings', (r) => r?.extensions),
    ask('get_download_services', (r) => r?.services),
    ask('get_lyrics_extensions', (r) => r?.extensions),
    ask('get_metadata_extensions', (r) => r?.extensions),
    ask('get_home_feed_sources', (r) => r?.sources),
    ask('get_flacora_extensions', (r) => r?.extensions),
  ]);
  if (seq !== extListSeq) return extListLatest;
  renderExtensionSettings(extensionRows({
    health: answer.providers || [], settings, services, lyrics, metadata, feeds, flacora,
    sessions: signed?.sessions || [], updates: _flacoraUpdates.updates,
  }), signed?.error ? 'Signed sessions could not be read, so a sign-in that is needed may not show here.' : '');
}

function openExtensionRow(name) {
  switchView('extensions', () => {
    const row = [...document.querySelectorAll('#ext-settings-list details')]
      .find((d) => d.dataset.ext === name);
    if (row) { row.open = true; row.querySelector('summary').focus(); }
  });
}

async function extensionAction(button, state) {
  const row = button.closest('details');
  if (state === 'update') { openSetting('btn-flacora-install'); return; }
  if (state === 'signin') {
    const name = row.dataset.ext;
    const title = (ext) => extensionRowNamed(ext)?.querySelector('.ext-main strong').textContent || ext;
    const sessions = (await apiSafe(window.pywebview.api.get_signed_sessions()))?.sessions || [];
    for (const s of sessions) {
      if ((s.extensions || []).includes(name) && (s.state === 'expired' || s.auth_paused_s)) {
        await clearSignedSession(s.key, s.extensions.map(title));
      }
    }
    loadExtensionSettings();
    return;
  }
  row.open = true;
}

function extensionRowNamed(name) {
  return [...document.querySelectorAll('#ext-settings-list details')].find((d) => d.dataset.ext === name);
}

function extensionMenu(button, flacora) {
  // By name: the list may be redrawn while the menu is open.
  const name = button.closest('details').dataset.ext;
  const items = [
    { label: 'Health Details', action: () => {
      const row = extensionRowNamed(name);
      if (row) { row.open = true; row.querySelector('summary').focus(); }
    } },
    { label: 'Refresh List', action: () => loadExtensionSettings() },
    { label: 'Reset All Extension Stats…', action: () => resetExtensionHealth() },
  ];
  if (flacora) {
    items.push('-', { label: 'Remove…', danger: true,
      action: () => removeFlacoraExtension(encodeURIComponent(name)) });
  }
  openActionMenu(button, items);
}

// Sources' one line about them.
async function loadExtensionCount() {
  const out = $('ext-count');
  if (!out) return;
  const health = await apiSafe(window.pywebview?.api?.get_extension_health?.());
  const flacora = await apiSafe(window.pywebview?.api?.get_flacora_extensions?.());
  if (!health || health.error) return;
  const n = (health.providers || []).filter((r) => r.installed && !String(r.provider).startsWith('ext:flacora-')).length
    + (flacora?.extensions || []).length;
  out.textContent = n ? `${n} installed` : 'None installed';
}

async function loadExtensionsPage() {
  await Promise.allSettled([loadExtensionSettings(), loadExtensionHealth(), loadSignedSessions(),
    loadFlacoraExtensions(), loadRegistries(), loadDirectories(), loadTrustedKeys()]);
}

// Settings' search also finds what is on this page.
function extensionSearchHits(query) {
  const q = query.trim().toLowerCase();
  if (!q) return [];
  const hits = [];
  const seen = new Set();
  const add = (label, target) => {
    const text = label.replace(/\s+/g, ' ').trim();
    if (text && !seen.has(text)) { seen.add(text); hits.push({ label: text, ...target }); }
  };
  document.querySelectorAll('#view-extensions .ext-row').forEach((row) => {
    const name = row.querySelector('.ext-main strong').textContent;
    if (row.querySelector('.ext-main').textContent.toLowerCase().includes(q)) add(name, { ext: row.dataset.ext });
    row.querySelectorAll('.ext-body .s-row .s-label').forEach((l) => {
      if (l.textContent.toLowerCase().includes(q)) add(`${name}: ${l.firstChild.textContent}`, { ext: row.dataset.ext });
    });
  });
  document.querySelectorAll('#view-extensions .s-section').forEach((section) => {
    const title = section.querySelector('.s-title')?.textContent || '';
    const first = section.querySelector('input:not([type="file"]), select, textarea, button');
    if (title.toLowerCase().includes(q) && first?.id) add(title, { id: first.id });
    else if (title.toLowerCase().includes(q)) add(title, { section: section.id });
    section.querySelectorAll('.s-row').forEach((r) => {
      if (r.closest('.ext-row')) return;
      const control = r.querySelector('input[id], select[id], button[id]');
      const label = r.querySelector('.s-label')?.firstChild?.textContent || control?.getAttribute('aria-label') || '';
      if (control && r.textContent.toLowerCase().includes(q)) add(label || title, { id: control.id });
    });
  });
  return hits;
}

function renderExtensionSearch(query) {
  const box = $('settings-search-ext');
  if (!box) return 0;
  const hits = extensionSearchHits(query);
  box.classList.toggle('hidden', !hits.length);
  box.innerHTML = hits.length
    ? '<div class="s-title">On the Extensions page</div>' + hits.map((h) =>
      `<button type="button" class="act-btn secondary" data-ext="${regEscapeHtml(h.ext || '')}" data-target="${regEscapeHtml(h.id || h.section || '')}" data-onclick="openExtensionHit(this)">${regEscapeHtml(h.label)}</button>`).join('')
    : '';
  return hits.length;
}

function openExtensionHit(button) {
  const { ext, target } = button.dataset;
  if (ext) openExtensionRow(ext);
  else openSetting(target);
}
