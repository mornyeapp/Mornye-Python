// js/import-review.js — after a file import, the rows that need a look: close
// matches to choose between, and the ones that were not found
// (api_mixins/csv_import.py apply_csv_choices).
// Part of the app script: see the note at the top of app.js.

const REVIEW_PAGE = 20;
const REVIEW_VERSIONS = ['live', 'remix', 'acoustic', 'instrumental', 'karaoke', 'remaster', 'remastered', 'demo', 'edit', 'sped up', 'slowed'];

let importReview = null;   // the panel's list, choices and page
let reviewPending = null;  // {token, download, action} between "apply" and the new list
const reviewCancelled = new Set(); // tokens of rebuilds the user walked away from
let reviewDrop = null;             // {listId, card}: the events of one, on their way

function reviewVersionWords(text) {
  const t = String(text || '').toLowerCase();
  return REVIEW_VERSIONS.filter(w => new RegExp(`\\b${w}\\b`).test(t));
}

// Why a row is in the list, in plain words.
function reviewWhy(entry) {
  if (entry.reason === 'search_error') return 'The search failed';
  if (!entry.candidates.length) return 'Not found';
  if (entry.reason === 'ambiguous') return 'More than one recording matches this';
  if (entry.reason === 'low_score') return 'Nothing matches well enough. It is skipped unless you pick one';
  const best = entry.candidates.find(c => c.url === entry.url) || entry.candidates[0];
  const got = reviewVersionWords(best.title);
  const asked = reviewVersionWords(entry.input);
  const extra = got.find(w => !asked.includes(w));
  if (extra) return `The best match is ${/^[aeiou]/.test(extra) ? 'an' : 'a'} ${extra} version`;
  const lost = asked.find(w => !got.includes(w));
  if (lost) return `The best match is not the ${lost} version`;
  return 'The best match is a different version';
}

// The panel's state from a payload: rows to choose first, in file order,
// then those that can only be skipped. A pick is a candidate's position, -1
// for Skip.
function reviewState(payload) {
  const entries = (payload.uncertain || []).map(u => ({ ...u, candidates: (u.candidates || []).filter(c => c.url) }));
  const choose = entries.filter(e => e.candidates.length);
  const rest = entries.filter(e => !e.candidates.length);
  return {
    listId: payload.list_id,
    file: payload.file || '',
    entries: [...choose, ...rest],
    choose: choose.length,
    failed: rest.filter(e => e.reason === 'search_error').length,
    missing: rest.filter(e => e.reason !== 'search_error').length,
    // Unknown when nothing matched: app_csv_error sends no row count.
    rows: payload.rows || 0,
    sure: payload.rows ? Math.max(0, payload.rows - entries.length) : 0,
    withoutData: payload.failed || 0,
    picks: new Map(choose.map(e => [e.row, e.candidates.findIndex(c => c.url === e.url)])),
    page: 0,
    error: '',
    busy: false,
  };
}

// What apply_csv_choices takes. `sureOnly` skips every doubtful row.
function reviewChoices(state, sureOnly = false) {
  const out = {};
  for (const entry of state.entries.slice(0, state.choose)) {
    const pick = state.picks.get(entry.row);
    out[String(entry.row)] = sureOnly || pick < 0 ? null : entry.candidates[pick].url;
  }
  return out;
}

function reviewTitle(state) {
  if (!state.rows) return 'No song matched yet';
  return `${state.sure.toLocaleString('en-US')} of ${state.rows.toLocaleString('en-US')} songs matched`;
}

function reviewSummary(state) {
  return [
    state.choose ? `${state.choose} ${state.choose === 1 ? 'needs' : 'need'} your choice` : '',
    state.missing ? `${state.missing} not found` : '',
    state.failed ? `${state.failed} could not be searched` : '',
    state.withoutData ? `${state.withoutData} without details (see Logs)` : '',
  ].filter(Boolean).join(' · ');
}

function reviewRowHtml(state, entry) {
  const line = `<span class="ir-line">Line ${Number(entry.line) || 0}</span>`;
  if (!entry.candidates.length) {
    return `<div class="ir-row ir-gone"><p class="ir-input">${escHtml(entry.input)} ${line}</p><p class="ir-why">${reviewWhy(entry)}</p></div>`;
  }
  const pick = state.picks.get(entry.row);
  const radio = (value, inner) => `<label class="ir-option"><input type="radio" name="ir-${Number(entry.row)}" data-row="${Number(entry.row)}" value="${value}"${pick === value ? ' checked' : ''}>${inner}</label>`;
  const options = entry.candidates.map((c, i) => {
    const cover = httpUrlOrNull(c.cover);
    return radio(i, `<span class="ir-cover">${cover ? `<img src="${escHtml(artSized(cover, 40))}" alt="" loading="lazy">` : ''}</span>
      <span class="ir-song"><span class="ir-title">${escHtml(c.title)}</span><span class="ir-sub">${escHtml([c.artist, c.album].filter(Boolean).join(' · '))}</span></span>
      <span class="ir-dur">${formatDuration(c.duration_ms)}</span>`);
  }).join('');
  return `<fieldset class="ir-row"><legend class="ir-input">${escHtml(entry.input)} ${line}</legend>
    <p class="ir-why">${reviewWhy(entry)}</p>${options}${radio(-1, '<span class="ir-skip">Skip this song</span>')}</fieldset>`;
}

function drawImportReview() {
  const box = $('import-review');
  if (!box) return;
  const state = importReview;
  box.classList.toggle('hidden', !state);
  if (!state) { box.textContent = ''; return; }
  const pages = Math.ceil(state.entries.length / REVIEW_PAGE);
  const start = state.page * REVIEW_PAGE;
  const button = (action, label, kind = 'secondary') =>
    `<button type="button" class="act-btn ${kind}" data-ir="${action}"${state.busy ? ' disabled' : ''}>${label}</button>`;
  box.innerHTML = `
    <div class="ir-head">
      <div>
        <h2 id="ir-title" tabindex="-1">${reviewTitle(state)}</h2>
        <p>${reviewSummary(state)}</p>
      </div>
      <div class="ir-actions">
        ${state.choose ? button('apply', 'Use these choices', 'primary') : ''}
        ${state.choose && state.sure ? button('sure', `Download only the ${state.sure.toLocaleString('en-US')} sure ones`) : ''}
        ${state.failed ? button('again', 'Import the file again') : ''}
        ${button('close', 'Close')}
      </div>
    </div>
    <p class="ir-error${state.error ? '' : ' hidden'}" role="alert">${escHtml(state.error)}</p>
    <div class="ir-list">${state.entries.slice(start, start + REVIEW_PAGE).map(e => reviewRowHtml(state, e)).join('')}</div>
    ${pages > 1 ? `<nav class="ir-pages" aria-label="Rows to review">
      <button type="button" class="act-btn secondary" data-ir="prev"${state.page ? '' : ' disabled'}>Previous</button>
      <span>Page ${state.page + 1} of ${pages}</span>
      <button type="button" class="act-btn secondary" data-ir="next"${state.page < pages - 1 ? '' : ' disabled'}>Next</button>
    </nav>` : ''}`;
}

function closeImportReview() {
  importReview = null;
  drawImportReview();
}

// The user closed the card, searched or opened a link before the rebuilt
// list arrived: it must neither download nor take over the screen.
function cancelImportRebuild() {
  if (reviewPending) reviewCancelled.add(reviewPending.token);
  reviewPending = null;
}

// Another file is being imported, which replaces a rebuild still under way.
// The open review stays until the new list is really there, so a failed
// import loses nothing.
function onImportStarted() {
  cancelImportRebuild();
  if (importReview) {
    importReview.busy = false;
    drawImportReview();
  }
}

// The server announces a rebuild before its card and list.
window.app_csv_rebuild = (payload) => {
  if (reviewCancelled.has(payload?.token)) reviewDrop = { listId: payload.list_id, card: true };
};

// app_csv_loaded / app_csv_error of a rebuild the user left: nothing to show
// or say.
function dropCancelledImport(payload) {
  return reviewCancelled.delete(payload?.token);
}

function focusImportedList() {
  ($('lo-missing') || document.querySelector('#album-actions [data-onclick="downloadAll()"]'))?.focus();
}

// app_csv_loaded / app_csv_error. True when the panel is what reports the
// import, so the caller has nothing left to announce.
function onImportResult(payload) {
  if (reviewPending && payload.token === reviewPending.token) {
    // Every doubtful row was just decided: the panel does not come back.
    const { download } = reviewPending;
    reviewPending = null;
    const at = document.activeElement;
    const follow = !at || at === document.body || $('import-review').contains(at);
    closeImportReview();
    const failed = payload.failed || 0;
    const report = `${payload.tracks} track(s) in the list`
      + (failed ? ` · ${failed} link(s) returned no details (see the log).` : '.');
    if (download && currentTracks[0]?.list_id === payload.list_id) {
      if (failed) showToast(report, 'info');
      downloadAll();
    } else showToast(report, failed ? 'info' : 'success');
    if (follow) focusImportedList();
    return true;
  }
  if (!payload.uncertain?.length || payload.list_id == null) return false;
  importReview = reviewState(payload);
  drawImportReview();
  announce(`${reviewTitle(importReview)}. ${reviewSummary(importReview)}`);
  return true;
}

// The rebuild failed: the choices are still there to try again.
function onImportApplyError(message, token) {
  // An error without the rebuild's token belongs to another import.
  if (!reviewPending || reviewPending.token !== token) return;
  const { action } = reviewPending;
  reviewPending = null;
  if (!importReview) return;
  importReview.busy = false;
  importReview.error = message;
  drawImportReview();
  $('import-review').querySelector(`[data-ir="${action}"]`)?.focus();
}

async function applyImportReview(sureOnly) {
  const state = importReview;
  if (!state || state.busy) return;
  state.busy = true;
  state.error = '';
  // Set first: the new list can arrive before the answer does.
  const token = `${Date.now().toString(36)}-${Math.random().toString(36).slice(2)}`;
  reviewPending = { token, download: sureOnly, action: sureOnly ? 'sure' : 'apply' };
  drawImportReview();
  // The buttons are disabled meanwhile: focus would fall to the page.
  $('ir-title').focus();
  const res = await apiSafe(window.pywebview?.api?.apply_csv_choices?.(state.listId, reviewChoices(state, sureOnly), token));
  if (res?.status === 'ok') return;
  reviewCancelled.delete(token);
  if (importReview === state) onImportApplyError(res?.error || 'Could not use those choices.', token);
}

function onImportReviewClick(event) {
  const action = event.target.closest('[data-ir]')?.dataset.ir;
  if (!action || !importReview) return;
  if (action === 'apply') applyImportReview(false);
  else if (action === 'sure') applyImportReview(true);
  else if (action === 'again') openCsvPicker();
  else if (action === 'close') closeImportReview();
  else {
    importReview.page += action === 'next' ? 1 : -1;
    drawImportReview();
    $('ir-title').focus();
    $('ir-title').scrollIntoView({ block: 'nearest' });
  }
}

if (typeof document !== 'undefined' && document.getElementById?.('import-review')) {
  const box = document.getElementById('import-review');
  box.addEventListener('click', onImportReviewClick);
  box.addEventListener('change', (e) => {
    if (e.target.dataset.row != null) importReview?.picks.set(Number(e.target.dataset.row), Number(e.target.value));
  });
  // A link, a search or Close put something else where the imported list was.
  const listId = (json) => (typeof json === 'string' ? JSON.parse(json) : json)[0]?.list_id;
  const wrap = (name, before) => {
    const inner = window[name];
    if (!inner) return;
    window[name] = (...args) => { before(...args); return inner(...args); };
  };
  const leave = () => { cancelImportRebuild(); closeImportReview(); };
  wrap('showSkeletonTracks', leave);
  wrap('closeAlbumCard', leave);
  // The rebuild arrives as card, list, then app_csv_loaded: a cancelled one
  // is dropped at each.
  const shown = window.showTracklist;
  window.showTracklist = (json) => {
    const tracks = typeof json === 'string' ? JSON.parse(json) : json;
    if (reviewDrop && listId(tracks) === reviewDrop.listId) { reviewDrop = null; return; }
    if (importReview && listId(tracks) !== importReview.listId) closeImportReview();
    shown(json);
  };
  const card = window.app_set_metadata;
  window.app_set_metadata = (data) => {
    const d = typeof data === 'string' ? JSON.parse(data) : data;
    if (reviewDrop?.card && d?.source === 'CSV') { reviewDrop.card = false; return; }
    card(data);
  };
  // A failing rebuild also logs and sets the status line.
  const log = window.app_log;
  if (log) {
    window.app_log = (msg, type) => log(msg,
      reviewCancelled.size && type === 'error' && String(msg).startsWith('CSV rebuild: ') ? 'error-quiet' : type);
  }
}
