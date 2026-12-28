// js/extensions.js — extension registries and directories, trusted signing keys,
// duplicate detection.
// Part of the app script: see the note at the top of app.js.

// ── Flacora extensions ─────────────────────────────────────────────────────
// Packages made for Flacora (extensions/flacora.py, api_mixins/flacora.py).
// The package is read here and sent as base64, never as a path, so the same
// code works in the desktop window and over --web.
const FLACORA_KIND_LABELS = {
  downloader: 'Downloader',
  resolver: 'Link resolver',
  lyrics: 'Lyrics',
  metadata: 'Metadata',
};

async function loadFlacoraExtensions() {
  const list = $('flacora-list');
  if (!list) return;
  if (!window.pywebview?.api?.get_flacora_extensions) {
    list.innerHTML = '<div class="s-label u-fs-11_5">Flacora extensions are unavailable in this build.</div>';
    return;
  }
  try {
    renderFlacoraExtensions(await window.pywebview.api.get_flacora_extensions());
  } catch (e) {
    list.innerHTML = '<div class="s-label u-fs-11_5 u-c-red">Unable to load Flacora extensions.</div>';
    return;
  }
  if (_flacoraUpdates.state === 'idle' && _flacoraLastData) checkFlacoraUpdates();
}

// Newer versions from Flacora's public version feed
// (extensions/flacora_updates.py), as Flacora shows them: checked once the
// list first loads (the server keeps the feed for six hours) and written
// beside each version. Information only: a newer package is downloaded
// and installed by hand.
let _flacoraUpdates = { state: 'idle', updates: {}, url: '', password: '', error: '' };
let _flacoraLastData = null;

async function checkFlacoraUpdates(force = false) {
  if (!window.pywebview?.api?.check_flacora_extension_updates) return;
  if (_flacoraUpdates.state === 'checking') return;
  const before = _flacoraUpdates;
  _flacoraUpdates = { ...before, state: 'checking' };
  if (_flacoraLastData) renderFlacoraExtensions(_flacoraLastData);
  try {
    const r = await window.pywebview.api.check_flacora_extension_updates(!!force);
    _flacoraUpdates = r?.ok
      ? { state: 'ready', updates: r.updates || {}, url: r.url || '', password: r.password || '', error: '' }
      : { state: 'failed', updates: before.updates, url: r?.url || before.url, password: r?.password || before.password, error: r?.error || 'Could not check updates.' };
  } catch (e) {
    _flacoraUpdates = { ...before, state: 'failed', error: 'Could not check updates.' };
  }
  if (_flacoraLastData) renderFlacoraExtensions(_flacoraLastData);
  // The page's list was drawn before the answer: it shows the update too.
  if (Object.keys(_flacoraUpdates.updates).length && $('view-extensions')?.classList.contains('active')) loadExtensionSettings();
  scanFlacoraDownloads();
}

// The packages sit in an end-to-end encrypted Proton Drive folder: the
// link opens it with its password already copied, and the packages the
// person downloads are then found in Downloads (desktop only:
// find_downloaded_flacora_updates in api_mixins/flacora.py) and offered,
// one click each. Nothing is installed without that click.
let _flacoraDownloaded = [];
let _flacoraWatch = null;

async function openFlacoraPackages() {
  const u = _flacoraUpdates;
  if (u.password) {
    const copied = await copyText(u.password);
    if (window.toastMgr) {
      if (copied) toastMgr.info('Password copied: paste it on the Proton Drive page.');
      else toastMgr.warning('Password: ' + u.password);
    }
  }
  if (u.url) openExternalUrl(u.url);
  watchFlacoraDownloads();
}

// Look for new packages while the person is downloading them: every few
// seconds for ten minutes, and whenever the window gets the focus back.
function watchFlacoraDownloads() {
  if (!window.pywebview?.api?.find_downloaded_flacora_updates) return;
  clearInterval(_flacoraWatch);
  const until = Date.now() + 10 * 60 * 1000;
  _flacoraWatch = setInterval(() => {
    if (Date.now() > until || !Object.keys(_flacoraUpdates.updates).length) {
      clearInterval(_flacoraWatch);
      return;
    }
    scanFlacoraDownloads();
  }, 5000);
}
window.addEventListener('focus', () => {
  if (Object.keys(_flacoraUpdates.updates).length) scanFlacoraDownloads();
});

async function scanFlacoraDownloads() {
  if (!window.pywebview?.api?.find_downloaded_flacora_updates) return;
  if (!Object.keys(_flacoraUpdates.updates).length) return;
  let packages = [];
  try {
    packages = (await window.pywebview.api.find_downloaded_flacora_updates())?.packages || [];
  } catch (e) { return; }
  const key = (list) => list.map((x) => x.id + '@' + x.version + '@' + x.file).join('|');
  if (key(packages) === key(_flacoraDownloaded)) return;
  _flacoraDownloaded = packages;
  if (_flacoraLastData) renderFlacoraExtensions(_flacoraLastData);
}

async function installDownloadedFlacora(id) {
  if (!window.pywebview?.api?.install_downloaded_flacora_update) return false;
  const result = await window.pywebview.api.install_downloaded_flacora_update(id);
  if (!result?.ok) {
    if (window.toastMgr) toastMgr.error(result?.error || 'Could not install the package.');
    return false;
  }
  delete _flacoraUpdates.updates[id];
  _flacoraDownloaded = _flacoraDownloaded.filter((x) => x.id !== id);
  if (window.toastMgr) toastMgr.success(`${result.extension?.name || id} updated to ${result.extension?.version || ''}.`);
  renderFlacoraExtensions(result);
  refreshFlacoraDependents();
  return true;
}

async function installAllDownloadedFlacora() {
  for (const x of [..._flacoraDownloaded]) {
    if (!(await installDownloadedFlacora(x.id))) break;
  }
}

function flacoraDownloadedOffer() {
  const ready = _flacoraDownloaded.filter((x) => _flacoraUpdates.updates[x.id]);
  if (!ready.length) return '';
  const items = ready.map((x) => `
      <div class="s-row u-gap-8 u-fs-12">
        <span class="s-label">${regEscapeHtml(x.name)} ${regEscapeHtml(x.version)} <small class="u-c-muted">${regEscapeHtml(x.file)}</small></span>
        <button class="act-btn primary u-fs-12" type="button" data-onclick="installDownloadedFlacora('${encodeURIComponent(x.id)}')">Install</button>
      </div>`).join('');
  const all = ready.length > 1
    ? '<button class="act-btn secondary u-fs-12" type="button" data-onclick="installAllDownloadedFlacora()">Install all</button>' : '';
  return `<div class="s-label u-fs-11_5" id="flacora-downloaded" role="status">Downloaded and ready to install: ${all}</div>${items}`;
}

function flacoraUpdatesLink(label) {
  const url = _flacoraUpdates.url;
  return url
    ? `<a href="#" class="u-c-accent" data-onclick="openFlacoraPackages(); return false;" title="${_flacoraUpdates.password ? 'Opens the package folder with its password copied' : 'Opens the package page'}">${regEscapeHtml(label)}</a>`
    : regEscapeHtml(label);
}

function flacoraUpdateSummary(rows) {
  const u = _flacoraUpdates;
  if (u.state === 'idle') return '';
  const again = '<a href="#" class="u-c-accent" data-onclick="checkFlacoraUpdates(true); return false;">Check again</a>';
  let text;
  let tone = 'muted';
  if (u.state === 'checking') {
    text = 'Checking extension versions…';
  } else if (u.state === 'failed') {
    tone = 'warn';
    text = regEscapeHtml(u.error) + (Object.keys(u.updates).length ? ' Previous results are kept.' : '') + ' ' + again;
  } else {
    const count = rows.filter((x) => u.updates[x.id]).length;
    text = count
      ? `${count} update${count === 1 ? '' : 's'} available. ${flacoraUpdatesLink(u.password ? 'Download the packages' : 'Download the packages from Rentry')}${u.password ? ' (the password is copied for you)' : ''}: ${window.pywebview?.api?.find_downloaded_flacora_updates ? 'Mornye finds them in Downloads' : 'then install them with Install packages…'}. ${again}`
      : `All extensions are up to date. ${again}`;
  }
  return `<div class="s-label u-fs-11_5" id="flacora-update-summary" role="status" data-tone="${tone}">${text}</div>`;
}

function renderFlacoraExtensions(data) {
  const list = $('flacora-list');
  if (!list) return;
  if (data?.error) {
    list.innerHTML = '<div class="s-label u-fs-11_5 u-c-red">Failed to load Flacora extensions: ' + regEscapeHtml(data.error) + '</div>';
    return;
  }
  const rows = data?.extensions || [];
  if (!rows.length) {
    _flacoraLastData = null;
    list.innerHTML = '<div class="s-label u-fs-11_5">No Flacora extensions installed.</div>';
    return;
  }
  _flacoraLastData = data;
  list.innerHTML = renderCloakBrowserStatus(data.cloakbrowser) + flacoraUpdateSummary(rows) + flacoraDownloadedOffer() + rows.map((x) => {
    const id = encodeURIComponent(x.id);
    const latest = _flacoraUpdates.updates[x.id];
    const update = latest
      ? ` · ${flacoraUpdatesLink('v' + latest + ' available')}` : '';
    const state = x.problem
      ? `<span class="reg-badge reg-badge-off" title="${regEscapeHtml(x.problem)}">${regEscapeHtml(x.problem)}</span>`
      : `<span class="reg-badge">${regEscapeHtml(x.usage)}</span>`;
    const services = (x.services || []).length
      ? `<span class="reg-badge">${regEscapeHtml(x.services.join(', '))}</span>` : '';
    const quality = x.follows_quality
      ? '<span class="reg-badge" title="Set under Settings → Downloads → Show more">Quality: from Download settings</span>' : '';
    const options = (x.options || []).map((o) => `
        <label class="s-row u-gap-8 u-fs-12">
          <span class="s-label">${regEscapeHtml(o.label)}</span>
          <select data-onchange="setFlacoraOption('${id}', '${encodeURIComponent(o.key)}', this.value)">
            ${(o.choices || []).map((c) =>
              `<option value="${regEscapeHtml(c.value)}" ${c.value === o.value ? 'selected' : ''}>${regEscapeHtml(c.label)}</option>`
            ).join('')}
          </select>
        </label>`).join('');
    return `
      <div class="sort-item reg-item">
        <div class="reg-item-main">
          <span class="reg-url">${regEscapeHtml(x.name)} <small class="u-c-muted">${regEscapeHtml(x.version)} · ${regEscapeHtml(FLACORA_KIND_LABELS[x.kind] || x.kind)}${update}</small></span>
          <div class="reg-badges">${state}${services}${quality}</div>
          ${options ? `<div class="s-row u-gap-8 u-mt-8" style="flex-wrap:wrap;">${options}</div>` : ''}
        </div>
        <button class="act-btn secondary reg-remove-btn" type="button" data-onclick="removeFlacoraExtension('${id}')" title="Uninstall this extension">
          Remove
        </button>
      </div>`;
  }).join('');
}

// Installing or removing one changes the download services and the
// lyrics and metadata provider lists.
function refreshFlacoraDependents() {
  if (typeof loadExtensionSettings === 'function') loadExtensionSettings();
  if (typeof refreshInstalledServices === 'function') refreshInstalledServices();
  if (typeof refreshLyricsExtensions === 'function') refreshLyricsExtensions();
  if (typeof refreshEnrichExtensions === 'function') refreshEnrichExtensions();
}

let _cloakBrowserPoll = null;

// CloakBrowser downloads in the background once a Flacora extension is
// installed: say where it stands, and look again while it is under way.
function renderCloakBrowserStatus(cb) {
  clearTimeout(_cloakBrowserPoll);
  if (!cb) return '';
  if (cb.state === 'installing') {
    _cloakBrowserPoll = setTimeout(() => {
      if ($('flacora-list')?.offsetParent) loadFlacoraExtensions();
    }, 5000);
  }
  let text;
  if (cb.state === 'installed') {
    text = `<span class="reg-badge" title="${regEscapeHtml(cb.path)}">CloakBrowser installed</span>`;
  } else if (cb.state === 'installing') {
    text = `<span class="reg-badge">CloakBrowser: downloading… ${Number(cb.progress) || 0}%</span>`;
  } else if (cb.state === 'failed' || cb.state === 'unsupported') {
    text = `<span class="reg-badge reg-badge-off" title="${regEscapeHtml(cb.error)}">CloakBrowser could not be installed</span>`;
  } else {
    return '';
  }
  return `<div class="s-label u-fs-11_5 u-mb-8">${text}</div>`;
}

function pickFlacoraFile() {
  const input = $('flacora-file-input');
  if (!input) return;
  input.value = '';
  input.click();
}

function readFileAsBase64(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => {
      const text = String(reader.result || '');
      resolve(text.slice(text.indexOf(',') + 1));
    };
    reader.onerror = () => reject(reader.error);
    reader.readAsDataURL(file);
  });
}

// Installs every package picked at once, one after another (each is a
// separate upload), then says in one toast how it went.
async function installFlacoraFile(input) {
  const files = Array.from(input?.files || []);
  if (!files.length) return;
  if (!window.pywebview?.api?.install_flacora_extension) {
    showToast('Flacora extensions are unavailable in this build.', 'error');
    return;
  }
  const button = $('btn-flacora-install');
  if (button) button.disabled = true;
  const installed = [];
  const cannotRun = [];
  const failed = [];
  try {
    for (const [i, file] of files.entries()) {
      if (button) {
        button.textContent = files.length > 1
          ? `Installing ${i + 1} of ${files.length}…` : 'Installing…';
      }
      try {
        const data = await readFileAsBase64(file);
        const result = await window.pywebview.api.install_flacora_extension(data, file.name);
        if (result?.ok) {
          for (const x of result.extensions || []) {
            if (_flacoraUpdates.updates[x.id] === x.version) delete _flacoraUpdates.updates[x.id];
          }
          renderFlacoraExtensions(result);
          const name = result.extension?.name || file.name;
          installed.push(name);
          logMessage(`Flacora extension installed: ${name}`, 'ok');
          if (result.extension?.problem) cannotRun.push(`${name} (${result.extension.problem})`);
        } else {
          failed.push(`${file.name}: ${result?.error || 'unable to install'}`);
        }
      } catch (e) {
        failed.push(`${file.name}: unable to install`);
      }
    }
  } finally {
    if (button) { button.disabled = false; button.textContent = 'Install packages…'; }
    input.value = '';
  }
  if (installed.length) refreshFlacoraDependents();
  failed.forEach((line) => logMessage(`Flacora extension not installed: ${line}`, 'error'));
  const parts = [];
  if (installed.length) {
    parts.push(installed.length === 1 ? `${installed[0]} installed.` : `${installed.length} extensions installed.`);
  }
  if (cannotRun.length) parts.push(`Cannot run here: ${cannotRun.join(', ')}.`);
  if (failed.length) {
    parts.push(failed.length === 1 && files.length === 1 ? failed[0].split(': ').slice(1).join(': ') : `${failed.length} not installed: ${failed.join('; ')}.`);
  }
  showToast(parts.join(' '), failed.length || cannotRun.length ? 'error' : undefined);
}

async function removeFlacoraExtension(encodedId) {
  const id = decodeURIComponent(encodedId);
  if (!window.pywebview?.api?.remove_flacora_extension) return;
  if (!(await askConfirm(`${id} — its program and files are deleted.`, { title: 'Remove this Flacora extension?', ok: 'Remove', danger: true }))) return;
  try {
    const result = await window.pywebview.api.remove_flacora_extension(id);
    if (result?.ok) {
      renderFlacoraExtensions(result);
      logMessage(`Flacora extension removed: ${id}`, 'ok');
      showToast('Flacora extension removed.');
      refreshFlacoraDependents();
    } else {
      showToast(result?.error || 'Unable to remove this extension.', 'error');
    }
  } catch (e) {
    showToast('Unable to remove this extension.', 'error');
  }
}

async function setFlacoraOption(encodedId, encodedKey, value) {
  if (!window.pywebview?.api?.set_flacora_option) return;
  try {
    const result = await window.pywebview.api.set_flacora_option(
      decodeURIComponent(encodedId), decodeURIComponent(encodedKey), value);
    if (result?.ok) renderFlacoraExtensions(result);
    else showToast(result?.error || 'Unable to save this option.', 'error');
  } catch (e) {
    showToast('Unable to save this option.', 'error');
  }
}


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

// `input` holds the link: Settings' field, or the first run's (js/setup.js).
// True once the link is added.
async function addRegistryLink(input = $('registry-url-input')) {
  const url = (input?.value || '').trim();
  if (!url) {
    showToast('Paste a registry link first.', 'error');
    input?.focus();
    return;
  }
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
      return true;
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

    renderLibraryUndo(result.last_cleanup);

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

// Offered for as long as something of the last clean-up can be put back,
// which outlives the page: the server keeps track.
function renderLibraryUndo(last) {
  libDedupManifest = last?.manifest || '';
  $('libdedup-undo')?.classList.toggle('hidden', !last);
  if (!last) return;
  $('libdedup-manifest').textContent = lastCleanupText(last);
  $('btn-libdedup-undo').textContent = 'Undo last clean-up';
}

if (typeof document !== 'undefined') {
  document.getElementById('local-dup-tools')?.addEventListener('toggle', async (event) => {
    if (!event.target.open) return;
    const res = await apiSafe(window.pywebview?.api?.get_upkeep_summary?.());
    if (res?.status === 'ok') renderLibraryUndo(res.last_cleanup);
  });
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
    renderLibraryUndo(result.last_cleanup);
  } catch (err) {
    setTaBtnState($('btn-libdedup-undo'), 'error');
    setTimeout(() => setTaBtnState($('btn-libdedup-undo'), 'default'), 2500);
    toastMgr.error(err.message || 'Could not restore the files');
  }
}
