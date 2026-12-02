// js/extensions.js — extension registries and directories, trusted signing keys,
// duplicate detection.
// Part of the app script: see the note at the top of app.js.

// ── Extension Registries ───────────────────────────────────────────────────
const REGISTRY_SOURCE_LABELS = {
  environment: 'Terminal export',
  env_file: '.env file',
  custom: 'Added in app',
};

async function loadRegistries() {
  const list = $('registry-list');
  if (!list) return;
  if (!window.pywebview?.api?.get_registries) {
    list.innerHTML = '<div class="s-label u-fs-11_5">Registry management is unavailable in this build.</div>';
    return;
  }
  try {
    const registries = await window.pywebview.api.get_registries();
    renderRegistries(registries);
  } catch (e) {
    list.innerHTML = '<div class="s-label u-fs-11_5 u-c-red">Unable to load registries.</div>';
  }
}

function renderRegistries(registries) {
  const list = $('registry-list');
  if (!list) return;

  if (registries?.error) {
    list.innerHTML = '<div class="s-label u-fs-11_5 u-c-red">Failed to load registries: ' + regEscapeHtml(registries.message || 'unknown error') + '</div>';
    return;
  }

  if (!registries || !registries.length) {
    list.innerHTML = '<div class="s-label u-fs-11_5">No registry links configured yet.</div>';
    return;
  }

  list.innerHTML = registries.map((r) => {
    const badges = (r.sources || []).map((s) =>
      `<span class="reg-badge reg-badge-${regEscapeHtml(s)}">${regEscapeHtml(REGISTRY_SOURCE_LABELS[s] || s)}</span>`
    ).join('');
    const disabledCls = r.enabled ? '' : ' reg-item-disabled';
    return `
      <div class="sort-item reg-item${disabledCls}">
        <div class="reg-item-main">
          <span class="reg-url" title="${regEscapeHtml(r.url)}">${regEscapeHtml(r.url)}</span>
          <div class="reg-badges">${badges}${r.enabled ? '' : '<span class="reg-badge reg-badge-off">Removed</span>'}</div>
        </div>
        <button class="act-btn secondary reg-remove-btn" type="button" data-onclick="removeRegistryLink('${encodeURIComponent(r.url)}')" title="Remove this registry link">
          Remove
        </button>
      </div>`;
  }).join('');
}

async function addRegistryLink() {
  const input = $('registry-url-input');
  const url = (input?.value || '').trim();
  if (!url) return;
  if (!window.pywebview?.api?.add_registry) {
    showToast('Registry management is unavailable in this build.', 'error');
    return;
  }
  try {
    const result = await window.pywebview.api.add_registry(url);
    if (result?.ok) {
      input.value = '';
      renderRegistries(result.registries || []);
      logMessage(`Registry added: ${url}`, 'ok');
      showToast('Registry link added.');
    } else {
      showToast(result?.error || 'Unable to add registry link.', 'error');
    }
  } catch (e) {
    showToast('Unable to add registry link.', 'error');
  }
}

async function removeRegistryLink(encodedUrl) {
  const url = decodeURIComponent(encodedUrl);
  if (!window.pywebview?.api?.remove_registry) return;
  if (!(await askConfirm(`${url} — Extensions already installed stay; the store stops listing what it offers.`, { title: 'Remove this registry?', ok: 'Remove', danger: true }))) return;
  try {
    const result = await window.pywebview.api.remove_registry(url);
    if (result?.ok) {
      renderRegistries(result.registries || []);
      logMessage(`Registry removed: ${url}`, 'ok');
      showToast('Registry link removed.');
    } else {
      showToast(result?.error || 'Unable to remove registry link.', 'error');
    }
  } catch (e) {
    showToast('Unable to remove registry link.', 'error');
  }
}

// ── Registry Discovery (Directories) ─────────────────────────────────────────
// A directory lists *registries* (for review), not extensions directly —
// see extensions/directories.py. Same shape/conventions as the registry
// functions just above, on purpose.
async function loadDirectories() {
  const list = $('directory-list');
  if (!list) return;
  if (!window.pywebview?.api?.get_registry_directories) {
    list.innerHTML = '<div class="s-label u-fs-11_5">Directory management is unavailable in this build.</div>';
    return;
  }
  try {
    const directories = await window.pywebview.api.get_registry_directories();
    renderDirectories(directories);
  } catch (e) {
    list.innerHTML = '<div class="s-label u-fs-11_5 u-c-red">Unable to load directories.</div>';
  }
}

function renderDirectories(directories) {
  const list = $('directory-list');
  if (!list) return;

  if (directories?.error) {
    list.innerHTML = '<div class="s-label u-fs-11_5 u-c-red">Failed to load directories: ' + regEscapeHtml(directories.error) + '</div>';
    return;
  }
  if (!directories || !directories.length) {
    list.innerHTML = '<div class="s-label u-fs-11_5">No directory links configured yet.</div>';
    return;
  }

  list.innerHTML = directories.map((d) => {
    const badges = (d.sources || []).map((s) =>
      `<span class="reg-badge reg-badge-${regEscapeHtml(s)}">${regEscapeHtml(REGISTRY_SOURCE_LABELS[s] || s)}</span>`
    ).join('');
    const disabledCls = d.enabled ? '' : ' reg-item-disabled';
    return `
      <div class="sort-item reg-item${disabledCls}">
        <div class="reg-item-main">
          <span class="reg-url" title="${regEscapeHtml(d.url)}">${regEscapeHtml(d.url)}</span>
          <div class="reg-badges">${badges}${d.enabled ? '' : '<span class="reg-badge reg-badge-off">Removed</span>'}</div>
        </div>
        <button class="act-btn secondary reg-remove-btn" type="button" data-onclick="removeDirectoryLink('${encodeURIComponent(d.url)}')" title="Remove this directory link">
          Remove
        </button>
      </div>`;
  }).join('');
}

async function addDirectoryLink() {
  const input = $('directory-url-input');
  const url = (input?.value || '').trim();
  if (!url) return;
  if (!window.pywebview?.api?.add_registry_directory) {
    showToast('Directory management is unavailable in this build.', 'error');
    return;
  }
  try {
    const result = await window.pywebview.api.add_registry_directory(url);
    if (result?.ok) {
      input.value = '';
      renderDirectories(result.directories || []);
      logMessage(`Directory added: ${url}`, 'ok');
      showToast('Directory link added.');
    } else {
      showToast(result?.error || 'Unable to add directory link.', 'error');
    }
  } catch (e) {
    showToast('Unable to add directory link.', 'error');
  }
}

async function removeDirectoryLink(encodedUrl) {
  const url = decodeURIComponent(encodedUrl);
  if (!window.pywebview?.api?.remove_registry_directory) return;
  if (!(await askConfirm(`${url} — The registries it lists are no longer offered from it.`, { title: 'Remove this directory?', ok: 'Remove', danger: true }))) return;
  try {
    const result = await window.pywebview.api.remove_registry_directory(url);
    if (result?.ok) {
      renderDirectories(result.directories || []);
      logMessage(`Directory removed: ${url}`, 'ok');
      showToast('Directory link removed.');
    } else {
      showToast(result?.error || 'Unable to remove directory link.', 'error');
    }
  } catch (e) {
    showToast('Unable to remove directory link.', 'error');
  }
}

async function runDiscovery() {
  const btn = $('btn-run-discovery');
  const results = $('discovery-results');
  if (!results) return;
  if (!window.pywebview?.api?.discover_registries) {
    showToast('Discovery is unavailable in this build.', 'error');
    return;
  }
  if (btn) { btn.disabled = true; btn.textContent = 'Discovering…'; }
  results.innerHTML = '<div class="s-label u-fs-11_5">Probing registries…</div>';
  try {
    const byDirectory = await window.pywebview.api.discover_registries();
    renderDiscoveryResults(byDirectory);
  } catch (e) {
    results.innerHTML = '<div class="s-label u-fs-11_5 u-c-red">Discovery failed.</div>';
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = 'Discover Registries'; }
  }
}

function renderDiscoveryResults(byDirectory) {
  const results = $('discovery-results');
  if (!results) return;

  if (byDirectory?.error) {
    results.innerHTML = '<div class="s-label u-fs-11_5 u-c-red">' + regEscapeHtml(byDirectory.error) + '</div>';
    return;
  }

  const directoryUrls = Object.keys(byDirectory || {});
  if (!directoryUrls.length) {
    results.innerHTML = '<div class="s-label u-fs-11_5">No directories configured, or none reachable.</div>';
    return;
  }

  results.innerHTML = directoryUrls.map((dirUrl) => {
    const rows = (byDirectory[dirUrl] || []).map((r) => {
      const health = r.health || {};
      const badge = health.reachable
        ? `<span class="reg-badge reg-badge-reachable">Reachable · ${health.extension_count} ext.</span>`
        : `<span class="reg-badge reg-badge-unreachable">Unreachable</span>`;
      return `
        <div class="sort-item reg-item">
          <div class="reg-item-main">
            <span class="reg-url" title="${regEscapeHtml(r.url)}">${regEscapeHtml(r.name)} — ${regEscapeHtml(r.url)}</span>
            <div class="reg-badges">${badge}</div>
          </div>
          <button class="act-btn secondary reg-remove-btn" type="button" data-onclick="addDiscoveredAsRegistry('${encodeURIComponent(r.url)}')">
            Add as Registry
          </button>
        </div>`;
    }).join('');
    return `<div class="s-label u-fs-11 u-m-8-0-4">${regEscapeHtml(dirUrl)}</div>${rows}`;
  }).join('');
}

async function addDiscoveredAsRegistry(encodedUrl) {
  const url = decodeURIComponent(encodedUrl);
  if (!window.pywebview?.api?.add_registry) return;
  try {
    const result = await window.pywebview.api.add_registry(url);
    if (result?.ok) {
      renderRegistries(result.registries || []);
      showToast('Registry added.');
    } else {
      showToast(result?.error || 'Unable to add registry.', 'error');
    }
  } catch (e) {
    showToast('Unable to add registry.', 'error');
  }
}

// ── Trusted Signing Keys ──────────────────────────────────────────────────────
// See extensions/trust.py: an Ed25519 signature check layered on top of the
// sha256 checksum ExtensionManager already enforces. Nothing trusted by
// default — an unsigned entry is exactly as trusted as it was before.
async function loadTrustedKeys() {
  const list = $('trust-key-list');
  if (!list) return;
  if (!window.pywebview?.api?.get_trusted_keys) {
    list.innerHTML = '<div class="s-label u-fs-11_5">Trust management is unavailable in this build.</div>';
    return;
  }
  try {
    const keys = await window.pywebview.api.get_trusted_keys();
    renderTrustedKeys(keys);
  } catch (e) {
    list.innerHTML = '<div class="s-label u-fs-11_5 u-c-red">Unable to load trusted keys.</div>';
  }
}

function renderTrustedKeys(keys) {
  const list = $('trust-key-list');
  if (!list) return;

  if (keys?.error) {
    list.innerHTML = '<div class="s-label u-fs-11_5 u-c-red">Failed to load trusted keys: ' + regEscapeHtml(keys.error) + '</div>';
    return;
  }
  if (!keys || !keys.length) {
    list.innerHTML = '<div class="s-label u-fs-11_5">No trusted keys yet.</div>';
    return;
  }

  list.innerHTML = keys.map((k) => `
    <div class="sort-item reg-item">
      <div class="reg-item-main">
        <span class="reg-url">${regEscapeHtml(k.name)}</span>
        <div class="reg-badges"><span class="reg-badge">${regEscapeHtml((k.public_key_b64 || '').slice(0, 16))}…</span></div>
      </div>
      <button class="act-btn secondary reg-remove-btn" type="button" data-onclick="removeTrustedKeyLink('${encodeURIComponent(k.name)}')">
        Remove
      </button>
    </div>`).join('');
}

async function addTrustedKeyLink() {
  const nameInput = $('trust-key-name-input');
  const keyInput = $('trust-key-value-input');
  const name = (nameInput?.value || '').trim();
  const key = (keyInput?.value || '').trim();
  if (!name || !key) {
    showToast('Enter both a name and a public key.', 'error');
    return;
  }
  if (!window.pywebview?.api?.add_trusted_key) {
    showToast('Trust management is unavailable in this build.', 'error');
    return;
  }
  try {
    const result = await window.pywebview.api.add_trusted_key(name, key);
    if (result?.ok) {
      nameInput.value = '';
      keyInput.value = '';
      renderTrustedKeys(result.keys || []);
      showToast('Trusted key added.');
    } else {
      showToast(result?.error || 'Unable to add trusted key.', 'error');
    }
  } catch (e) {
    showToast('Unable to add trusted key.', 'error');
  }
}

async function removeTrustedKeyLink(encodedName) {
  const name = decodeURIComponent(encodedName);
  if (!window.pywebview?.api?.remove_trusted_key) return;
  if (!(await askConfirm(`Extensions signed with “${name}” are no longer trusted until the key is added again.`,
    { title: 'Remove this trusted key?', ok: 'Remove', danger: true }))) return;
  try {
    const result = await window.pywebview.api.remove_trusted_key(name);
    if (result?.ok) {
      loadTrustedKeys();
      showToast('Trusted key removed.');
    } else {
      showToast(result?.error || 'Unable to remove trusted key.', 'error');
    }
  } catch (e) {
    showToast('Unable to remove trusted key.', 'error');
  }
}

// ── Duplicate Detection (acoustic fingerprint) ───────────────────────────────
// See core/audio_fingerprint.py. pyacoustid ships with Mornye, but the
// fingerprinting is done by fpcalc — a system binary pip cannot install —
// so this can still be unavailable. get_dedup_status() lets us say so up
// front instead of just failing after the user waits for a scan.
async function startDedupScan() {
  const path = $('local-path-input').value.trim();
  if (!path) {
    toastMgr.error('Please enter a valid folder or file path.');
    return;
  }

  if (window.pywebview?.api?.get_dedup_status) {
    try {
      const status = await window.pywebview.api.get_dedup_status();
      if (status && status.available === false) {
        toastMgr.error(status.install_hint || 'Duplicate detection is not available on this machine.');
        return;
      }
    } catch (e) {
      // Fall through and let scan_for_duplicates report the real error.
    }
  }

  setTaBtnState($('btn-scan-dedup'), 'loading');
  $('dedup-results-wrap')?.classList.add('hidden');

  try {
    if (window.pywebview?.api && typeof window.pywebview.api.scan_for_duplicates === 'function') {
      const result = await window.pywebview.api.scan_for_duplicates(path);
      if (result && result.status === 'error') {
        throw new Error(result.error || 'Scan failed');
      }
    }
    toastMgr.info('Fingerprinting files for duplicates... this can take a while for a large library.');
  } catch (err) {
    console.error('[Dedup] start failed:', err);
    setTaBtnState($('btn-scan-dedup'), 'error');
    setTimeout(() => setTaBtnState($('btn-scan-dedup'), 'default'), 2500);
    toastMgr.error(err.message || 'Failed to start duplicate scan');
  }
}

// Called by backend when the fingerprint scan finishes
window.app_dedup_results = function (payload) {
  setTaBtnState($('btn-scan-dedup'), 'default');
  renderDuplicateGroups(payload.groups || []);
};

// Called by backend on scan error
window.app_dedup_error = function (err) {
  setTaBtnState($('btn-scan-dedup'), 'error');
  setTimeout(() => setTaBtnState($('btn-scan-dedup'), 'default'), 2500);
  toastMgr.error('Duplicate scan failed: ' + err);
};

function renderDuplicateGroups(groups) {
  const wrap = $('dedup-results-wrap');
  const container = $('dedup-groups');
  if (!wrap || !container) return;

  if (!groups.length) {
    container.innerHTML = '<div class="s-label u-fs-11_5">No duplicates found.</div>';
    wrap.classList.remove('hidden');
    toastMgr.success('No duplicates found.');
    return;
  }

  container.innerHTML = groups.map((group, i) => `
    <div class="sort-item u-dir-column u-items-stretch u-gap-6 u-cursor-default">
      <div class="s-label u-fs-11">Group ${i + 1} (${group.length} files)</div>
      ${group.map((path) => `<span class="reg-url" title="${regEscapeHtml(path)}">${regEscapeHtml(path)}</span>`).join('')}
    </div>`).join('');
  wrap.classList.remove('hidden');
  toastMgr.success(`Found ${groups.length} duplicate group(s).`);
}

// ── Library duplicates (core/library_dedup.py) ───────────────────────────────
// The other duplicate finder: metadata first, so it scales to a real library,
// and it can act on what it found. The report lives on the backend instance
// between the scan and the resolve — this keeps only what the UI needs to
// render it and to say which files the user picked.
let libDedupGroups = [];
let libDedupManifest = '';

// The seconds two durations may differ by and still count as the same track.
// 0 is a meaningful setting — "the durations must match exactly" — so an empty
// or non-numeric box is what falls back to the default, not every falsy parse.
function libDedupTolerance() {
  const parsed = parseFloat($('libdedup-tolerance')?.value ?? '');
  return Number.isFinite(parsed) ? parsed : 4;
}

async function startLibraryDedupScan() {
  const path = $('local-path-input').value.trim();
  if (!path) {
    toastMgr.error('Please enter a valid folder or file path.');
    return;
  }

  if (typeof window.pywebview?.api?.scan_library_duplicates !== 'function') {
    toastMgr.error('The backend is not ready yet — try again in a moment.');
    return;
  }

  const verify = $('libdedup-verify')?.checked || false;
  if (verify && window.pywebview?.api?.get_dedup_status) {
    // Same courtesy as the fingerprint scan: say the optional dependency is
    // missing now, rather than after the user has waited for a walk.
    try {
      const status = await window.pywebview.api.get_dedup_status();
      if (status && status.available === false) {
        toastMgr.error(status.install_hint || 'Audio confirmation is not available on this machine.');
        return;
      }
    } catch (e) {
      // Fall through; the scan reports its own note if it cannot verify.
    }
  }

  setTaBtnState($('btn-libdedup-scan'), 'loading');
  libDedupGroups = [];
  renderLibraryDedup(null);
  $('libdedup-progress')?.classList.remove('hidden');
  if ($('libdedup-progress')) $('libdedup-progress').textContent = 'Scanning…';

  try {
    const result = await window.pywebview.api.scan_library_duplicates(
      path,
      true,
      $('libdedup-match')?.value || 'both',
      libDedupTolerance(),
      verify,
      0.95,
      $('libdedup-db')?.checked || false,
    );
    if (result && result.status === 'error') throw new Error(result.error || 'Scan failed');
  } catch (err) {
    console.error('[LibDedup] start failed:', err);
    setTaBtnState($('btn-libdedup-scan'), 'error');
    setTimeout(() => setTaBtnState($('btn-libdedup-scan'), 'default'), 2500);
    $('libdedup-progress')?.classList.add('hidden');
    toastMgr.error(err.message || 'Failed to start the library scan');
  }
}

window.app_library_dedup_progress = function (payload) {
  const el = $('libdedup-progress');
  if (!el) return;
  el.classList.remove('hidden');
  el.textContent = `Scanning ${payload.done} / ${payload.total} file(s)…`;
};

window.app_library_dedup_results = function (report) {
  setTaBtnState($('btn-libdedup-scan'), 'default');
  $('libdedup-progress')?.classList.add('hidden');
  renderLibraryDedup(report);
};

window.app_library_dedup_error = function (err) {
  setTaBtnState($('btn-libdedup-scan'), 'error');
  setTimeout(() => setTaBtnState($('btn-libdedup-scan'), 'default'), 2500);
  $('libdedup-progress')?.classList.add('hidden');
  toastMgr.error('Library scan failed: ' + err);
};

function renderLibraryDedup(report) {
  const summary = $('libdedup-summary');
  const container = $('libdedup-groups');
  const actions = $('libdedup-actions');
  if (!container) return;

  if (!report) {
    container.innerHTML = '';
    summary?.classList.add('hidden');
    actions?.classList.add('hidden');
    return;
  }

  const lib = report.library || {};
  const lines = [
    `${lib.files || 0} file(s) scanned · ${lib.total_size || '0 B'}`,
    `${report.groups || 0} duplicate group(s) · ${report.duplicate_files || 0} redundant copies · ${report.reclaimable || '0 B'} reclaimable`,
    `${lib.missing_isrc || 0} without ISRC · ${lib.missing_tags || 0} without artist/title${lib.unreadable ? ` · ${lib.unreadable} unreadable` : ''}`,
  ];
  if (report.database) lines.push(`index written to ${report.database}`);
  (report.notes || []).forEach((n) => lines.push(`note: ${n}`));
  if (summary) {
    summary.textContent = lines.join('\n');
    summary.classList.remove('hidden');
  }

  // Each group keeps its own chosen keeper and its own selection, so the
  // user can disagree with the ranking on one group without disturbing the
  // rest. The backend is told both when they resolve.
  libDedupGroups = (report.duplicate_groups || []).map((group) => {
    const files = [group.keep, ...(group.duplicates || [])];
    return {
      key: group.key,
      label: group.label,
      matchedBy: group.matched_by,
      reclaimable: group.reclaimable_bytes || 0,
      files,
      keepPath: group.keep?.path || '',
      selected: new Set((group.duplicates || []).map((f) => f.path)),
    };
  });

  if (!libDedupGroups.length) {
    container.innerHTML = '<div class="s-label u-fs-11_5">No duplicates found.</div>';
    actions?.classList.add('hidden');
    toastMgr.success('No duplicates found.');
    return;
  }

  container.innerHTML = libDedupGroups.map((group, i) => `
    <div class="sort-item u-dir-column u-items-stretch u-gap-6 u-cursor-default">
      <div class="s-label u-fs-11">
        ${regEscapeHtml(group.label)} — ${group.files.length} copies, ${formatLibDedupSize(group.reclaimable)} reclaimable, matched by ${regEscapeHtml(group.matchedBy)}
      </div>
      ${group.files.map((file, j) => {
        const isKeeper = file.path === group.keepPath;
        return `
        <div class="u-items-center u-gap-8" style="display:flex;">
          <input type="radio" name="libdedup-keep-${i}" ${isKeeper ? 'checked' : ''}
                 data-onchange="setLibDedupKeeper(${i}, ${j})" title="Keep this copy">
          <input type="checkbox" ${group.selected.has(file.path) ? 'checked' : ''}
                 ${isKeeper ? 'disabled' : ''}
                 data-onchange="toggleLibDedupFile(${i}, ${j}, this.checked)"
                 title="${isKeeper ? 'The kept copy is never removed' : 'Remove this copy'}">
          <span class="reg-url u-flex-1 u-minw-0" title="${regEscapeHtml(file.path)}">${regEscapeHtml(file.path)}</span>
          <span class="s-label u-fs-10_5 u-ws-nowrap">${regEscapeHtml(file.quality || '')}</span>
        </div>`;
      }).join('')}
    </div>`).join('');

  if (report.shown_groups !== undefined && report.shown_groups < report.groups) {
    container.innerHTML += `<div class="s-label u-fs-11">Showing ${report.shown_groups} of ${report.groups} groups — resolve these, then scan again for the rest.</div>`;
  }
  actions?.classList.remove('hidden');
  updateLibDedupCount();
  toastMgr.success(`Found ${report.groups} duplicate group(s), ${report.reclaimable} reclaimable.`);
}

function formatLibDedupSize(bytes) {
  const units = ['B', 'KB', 'MB', 'GB', 'TB'];
  let value = bytes || 0;
  let unit = 0;
  while (value >= 1024 && unit < units.length - 1) { value /= 1024; unit++; }
  return `${unit === 0 ? value.toFixed(0) : value.toFixed(1)} ${units[unit]}`;
}

function setLibDedupKeeper(groupIndex, fileIndex) {
  const group = libDedupGroups[groupIndex];
  if (!group) return;
  const chosen = group.files[fileIndex];
  if (!chosen) return;
  // The copy being kept is never also a copy being removed; the one it
  // replaces goes back to being selectable (and selected, since the point of
  // the group is that it is redundant).
  group.selected.delete(chosen.path);
  group.selected.add(group.keepPath);
  group.keepPath = chosen.path;
  renderLibraryDedupGroup(groupIndex);
  updateLibDedupCount();
}

function toggleLibDedupFile(groupIndex, fileIndex, checked) {
  const group = libDedupGroups[groupIndex];
  const file = group?.files[fileIndex];
  if (!file || file.path === group.keepPath) return;
  if (checked) group.selected.add(file.path); else group.selected.delete(file.path);
  updateLibDedupCount();
}

function renderLibraryDedupGroup(groupIndex) {
  // Only the radios and checkboxes of one group change when its keeper does,
  // and re-rendering the whole list would scroll a long report back to the
  // top under the user's cursor.
  const group = libDedupGroups[groupIndex];
  const container = $('libdedup-groups');
  const item = container?.children[groupIndex];
  if (!group || !item) return;
  const rows = item.querySelectorAll('div[style*="display:flex"]');
  group.files.forEach((file, j) => {
    const row = rows[j];
    if (!row) return;
    const [radio, box] = row.querySelectorAll('input');
    const isKeeper = file.path === group.keepPath;
    if (radio) radio.checked = isKeeper;
    if (box) {
      box.disabled = isKeeper;
      box.checked = group.selected.has(file.path);
    }
  });
}

function updateLibDedupCount() {
  const total = libDedupGroups.reduce((sum, g) => sum + g.selected.size, 0);
  const el = $('libdedup-selected');
  if (el) el.textContent = `${total} selected`;
  ['btn-libdedup-trash', 'btn-libdedup-delete'].forEach((id) => {
    const btn = $(id);
    if (btn) btn.disabled = total === 0;
  });
}

async function resolveLibraryDuplicates(action) {
  const paths = [];
  const keepPaths = [];
  libDedupGroups.forEach((group) => {
    if (!group.selected.size) return;
    keepPaths.push(group.keepPath);
    group.selected.forEach((path) => paths.push(path));
  });
  if (!paths.length) {
    toastMgr.error('Nothing selected.');
    return;
  }

  const question = action === 'delete'
    ? `Delete ${paths.length} file(s) permanently? This cannot be undone.`
    : `Move ${paths.length} file(s) into the quarantine folder? You can undo this afterwards.`;
  if (!(await askConfirm(question, { title: action === 'delete' ? 'Delete duplicates' : 'Quarantine duplicates', ok: action === 'delete' ? 'Delete' : 'Move', danger: action === 'delete' }))) return;

  const btn = $(action === 'delete' ? 'btn-libdedup-delete' : 'btn-libdedup-trash');
  setTaBtnState(btn, 'loading');
  try {
    const result = await window.pywebview.api.resolve_library_duplicates(
      paths, keepPaths, action, false,
    );
    if (!result || result.status === 'error') throw new Error(result?.error || 'Failed');

    setTaBtnState(btn, 'default');
    toastMgr.success(`${result.resolved} file(s) resolved, ${result.freed} reclaimed.`);
    (result.actions || [])
      .filter((a) => a.action === 'skip')
      .slice(0, 10)
      .forEach((a) => toastMgr.info(`Left alone: ${a.path} — ${a.error}`));

    libDedupManifest = result.manifest || '';
    const undo = $('libdedup-undo');
    if (libDedupManifest && action !== 'delete') {
      if ($('libdedup-manifest')) $('libdedup-manifest').textContent = libDedupManifest;
      undo?.classList.remove('hidden');
    } else {
      undo?.classList.add('hidden');
    }

    // The scan describes a library that no longer exists; the backend has
    // dropped the report for the same reason, so offering the stale list
    // again would only produce "gone since the scan" for every row.
    libDedupGroups = [];
    renderLibraryDedup(null);
  } catch (err) {
    console.error('[LibDedup] resolve failed:', err);
    setTaBtnState(btn, 'error');
    setTimeout(() => setTaBtnState(btn, 'default'), 2500);
    toastMgr.error(err.message || 'Could not resolve the duplicates');
  }
}

async function undoLibraryDedup() {
  if (!libDedupManifest) return;
  setTaBtnState($('btn-libdedup-undo'), 'loading');
  try {
    const result = await window.pywebview.api.restore_library_duplicates(libDedupManifest);
    if (!result || result.status === 'error') throw new Error(result?.error || 'Failed');
    setTaBtnState($('btn-libdedup-undo'), 'default');
    toastMgr.success(`${result.resolved} file(s) put back.`);
    (result.actions || [])
      .filter((a) => a.action === 'skip')
      .slice(0, 10)
      .forEach((a) => toastMgr.info(`Not restored: ${a.path} — ${a.error}`));
    libDedupManifest = '';
    $('libdedup-undo')?.classList.add('hidden');
  } catch (err) {
    setTaBtnState($('btn-libdedup-undo'), 'error');
    setTimeout(() => setTaBtnState($('btn-libdedup-undo'), 'default'), 2500);
    toastMgr.error(err.message || 'Could not restore the files');
  }
}
