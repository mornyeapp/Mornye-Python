// js/setup.js — the first run: a full page that asks where the music goes and
// where downloads come from, and Home's notice for a download folder that is
// not there.
// Part of the app script: see the note at the top of app.js.

var setupState = null;
var setupList = []; // the steps shown, in order
var setupAt = 0;
var setupLoading = null;

// The steps of a first run: what may not be done is left out, and with
// nothing left to ask there is no setup.
function setupSteps(state) {
  if (!state?.needed) return [];
  const steps = [];
  // A folder set by the server is shown, with nothing to choose.
  if (state.can_choose_folder || state.folder_from_server) steps.push('folder');
  if (state.can_add_source) steps.push('source');
  return steps.length ? [...steps, 'done'] : [];
}

async function loadSetup() {
  const api = window.pywebview?.api;
  if (!api?.get_setup_state || /[?&]scene=/.test(location.search)) return;
  const res = await apiSafe(api.get_setup_state());
  if (res?.status !== 'ok') return;
  setupState = res;
  setupShowNotice();
  $('listen-empty-folder')?.classList.toggle('hidden', !res.can_choose_folder);
  setupList = setupSteps(res);
  if (!setupList.length) return;
  $('setup-folder').textContent = res.download_dir;
  $('setup-folder-server').classList.toggle('hidden', !res.folder_from_server);
  $('setup-folder-choose').classList.toggle('hidden', !res.can_choose_folder);
  if (res.has_source) $('setup-source-note').textContent = 'You already have a source. Add another here, or go on.';
  setupAt = 0;
  setupOpen(true);
}

function setupOpen(open) {
  $('setup').classList.toggle('hidden', !open);
  document.body.classList.toggle('in-setup', open); // no player bar meanwhile
  // The page behind takes no focus and no clicks while setup covers it.
  for (const id of ['app-body', 'player-bar']) { const el = $(id); if (el) el.inert = open; }
  if (open) setupShowStep();
}

function setupShowStep() {
  const step = setupList[setupAt];
  document.querySelectorAll('#setup [data-step]').forEach(el => el.classList.toggle('hidden', el.dataset.step !== step));
  $('setup-count').textContent = `Step ${setupAt + 1} of ${setupList.length}`;
  $('setup-skip').classList.toggle('hidden', step === 'done');
  const title = document.querySelector(`#setup [data-step="${step}"] h1`);
  $('setup').setAttribute('aria-labelledby', title.id);
  title.focus();
}

function setupNext() {
  if (setupAt + 1 < setupList.length) { setupAt++; setupShowStep(); }
}

function setupChooseFolder() {
  window.pywebview?.api?.choose_folder?.();
}

// window.updateFolderLabel (js/bridge.js) says which folder is in use now.
async function setupFolderChanged(path) {
  const shown = $('setup-folder');
  if (shown) shown.textContent = path;
  if (!setupState) return;
  if (path !== setupState.download_dir) {
    setupState = { ...setupState, download_dir: path, unavailable_dir: '' };
  } else if (setupState.unavailable_dir) {
    // The same folder again: the start-up's own label, or the stand-in chosen
    // on purpose. Only the backend knows which.
    const res = await apiSafe(window.pywebview?.api?.get_setup_state?.());
    if (res?.status !== 'ok') return;
    setupState = res;
  } else return;
  setupShowNotice();
}

async function setupAddSource() {
  if (await addRegistryLink($('setup-source-url'))) setupNext();
}

// Closes first: a failure to remember it must not keep anyone on this page.
async function setupFinish() {
  setupOpen(false);
  // The button that had the focus is gone: go on from the top of the page.
  [...$('view-home').querySelectorAll('button, [href], input')].find(el => el.getClientRects().length)?.focus();
  const res = await apiSafe(window.pywebview?.api?.finish_setup?.());
  if (res?.status !== 'ok') toastMgr.warning('Could not save that setup is done: it may appear again.');
}

function setupPasteLink() {
  setupFinish();
  switchView('home');
  musicSearch();
}

function setupOpenLibrary() {
  setupFinish();
  openLibrary('songs');
}

function setupShowNotice() {
  const box = $('listen-notice');
  if (!box) return;
  const gone = setupState?.unavailable_dir;
  box.classList.toggle('hidden', !gone);
  box.innerHTML = gone ? `<p>Your download folder is not available: <b>${escHtml(gone)}</b>. Downloads go to ${escHtml(setupState.download_dir)} for now.</p>
    ${setupState.can_choose_folder ? '<button type="button" class="act-btn secondary" data-onclick="setupChooseFolder()">Choose a folder</button>' : ''}` : '';
}

(function initSetup() {
  const page = $('setup');
  if (!page) return;
  // openStartPage (js/boot.js) waits to know whether setup is showing.
  window.addEventListener('pywebviewready', () => { setupLoading = loadSetup(); });
  // Tab stays on this page, round and round.
  page.addEventListener('keydown', (e) => {
    if (e.key === 'Enter' && e.target.id === 'setup-source-url') { e.preventDefault(); setupAddSource(); return; }
    if (e.key !== 'Tab') return;
    const items = [...page.querySelectorAll('button, input')].filter(el => el.getClientRects().length);
    const at = items.indexOf(document.activeElement);
    const next = e.shiftKey ? (at <= 0 ? items.length - 1 : -1) : (at === items.length - 1 ? 0 : -1);
    if (next >= 0) { e.preventDefault(); items[next].focus(); }
  });
})();
