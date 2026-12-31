// js/equalizer.js — Settings' equalizer: the response curve of what the
// native engine applies, the values beside the sliders, and the folded view
// of --web.
// Part of the app script: see the note at the top of app.js.

//: The graphic bands, as in core/native_player.py (EQ_BANDS_HZ).
const EQ_CURVE_BANDS = [31, 62, 125, 250, 500, 1000, 2000, 4000, 8000, 16000];
const EQ_CURVE_RATE = 48000;
//: Where the headroom is measured, as in core/native_player.py.
const EQ_RESPONSE_RATES = [8000, 11025, 16000, 22050, 24000, 32000, 44100, 48000, 96000, 192000];
const EQ_RESPONSE_POINTS = 1500;
//: The limits of core/native_player.py: [lowest, highest, what an unreadable
//: value becomes, decimals kept].
const EQ_LIMITS = {
  band: [-12, 12, 0, 2], preamp: [-24, 24, 0, 2],
  freq: [20, 20000, 1000, 2], gain: [-24, 24, 0, 2], q: [0.1, 20, 0.707, 3],
};

// What the engine keeps of a value.
function eqValue(name, raw) {
  const [low, high, fallback, digits] = EQ_LIMITS[name];
  let value = String(raw ?? '').trim() === '' ? NaN : Number(raw);
  if (Number.isNaN(value)) value = fallback;
  return Math.round(Math.max(low, Math.min(high, value)) * 10 ** digits) / 10 ** digits;
}

// One of ffmpeg's biquads (af_biquads.c, the RBJ cookbook) at `rate`, ready
// to be measured: |b|^2 and |a|^2 as polynomials in p = sin^2(w/2), which
// stays exact at low frequencies. `width` is in octaves for a graphic band, a
// Q for a parametric filter.
function eqTerms(filter, rate) {
  const { type, f, gain, width, unit } = filter;
  const A = 10 ** (gain / 40);
  const w0 = 2 * Math.PI * f / rate;
  const sin = Math.sin(w0), cos = Math.cos(w0);
  const alpha = unit === 'octave'
    ? sin * Math.sinh(Math.LN2 / 2 * width * w0 / sin)
    : sin / (2 * width);
  const root = 2 * Math.sqrt(A) * alpha;
  let b, a;
  if (type === 'lowshelf') {
    b = [A * ((A + 1) - (A - 1) * cos + root), 2 * A * ((A - 1) - (A + 1) * cos),
      A * ((A + 1) - (A - 1) * cos - root)];
    a = [(A + 1) + (A - 1) * cos + root, -2 * ((A - 1) + (A + 1) * cos), (A + 1) + (A - 1) * cos - root];
  } else if (type === 'highshelf') {
    b = [A * ((A + 1) + (A - 1) * cos + root), -2 * A * ((A - 1) + (A + 1) * cos),
      A * ((A + 1) + (A - 1) * cos - root)];
    a = [(A + 1) - (A - 1) * cos + root, 2 * ((A - 1) - (A + 1) * cos), (A + 1) - (A - 1) * cos - root];
  } else {
    b = [1 + alpha * A, -2 * cos, 1 - alpha * A];
    a = [1 + alpha / A, -2 * cos, 1 - alpha / A];
  }
  const poly = ([x, y, z]) => [(x + y + z) ** 2, 4 * (x * y + 4 * x * z + y * z), 16 * x * z];
  return [...poly(b), ...poly(a)];
}

const eqPoint = (freq, rate) => Math.sin(Math.PI * freq / rate) ** 2;

// The filters' gain together at p, in dB.
function eqGainDb(terms, p) {
  let power = 1;
  for (const [n0, n1, n2, d0, d1, d2] of terms) power *= (n0 - p * (n1 - p * n2)) / (d0 - p * (d1 - p * d2));
  return 10 * Math.log10(power);
}

const eqGrids = new Map();   // rate → p at each point of its log scale
const eqPeaks = new Map();   // filters → their highest point

// The highest point of all the filters together, in dB.
function eqPeakDb(filters) {
  if (!filters.length) return 0;
  const key = JSON.stringify(filters);
  if (eqPeaks.has(key)) return eqPeaks.get(key);
  let highest = -Infinity;
  for (const rate of EQ_RESPONSE_RATES) {
    if (!eqGrids.has(rate)) {
      const top = rate / 2 * 0.999;
      eqGrids.set(rate, Float64Array.from({ length: EQ_RESPONSE_POINTS },
        (_, i) => eqPoint(top ** (i / (EQ_RESPONSE_POINTS - 1)), rate)));
    }
    const active = filters.filter((filter) => filter.f < rate / 2);  // ffmpeg bypasses others
    const grid = eqGrids.get(rate);
    const points = new Float64Array(grid.length + active.length);
    points.set(grid);
    points.set(active.map((filter) => eqPoint(filter.f, rate)), grid.length);
    const power = new Float64Array(points.length).fill(1);
    for (const filter of active) {
      const [n0, n1, n2, d0, d1, d2] = eqTerms(filter, rate);
      for (let i = 0; i < points.length; i++) {
        const p = points[i];
        power[i] *= (n0 - p * (n1 - p * n2)) / (d0 - p * (d1 - p * d2));
      }
    }
    for (const value of power) highest = Math.max(highest, value);
  }
  const peak = Math.ceil((10 * Math.log10(highest) - 1e-6) * 100) / 100;
  if (eqPeaks.size > 64) eqPeaks.clear();
  eqPeaks.set(key, peak);
  return peak;
}

// What core/native_player.py's filter_chain() builds from these options: the
// gain applied before the filters, and the filters that change something.
function eqChain(options) {
  const changes = (gain) => Math.abs(gain) > 0.01;
  let filters = [];
  let preamp = null; // null: only as much as the filters need
  if (options.eq_mode === 'parametric') {
    preamp = eqValue('preamp', options.eq_preamp);
    filters = eqParametric(options.eq_filters);
  } else {
    const gains = (options.eq_gains || []).map((g) => eqValue('band', g));
    filters = EQ_CURVE_BANDS.map((f, i) => ({ type: 'peak', f, gain: gains[i] || 0, width: 1, unit: 'octave' }))
      .filter((band) => changes(band.gain));
  }
  // The headphones' correction lies under the listener's own sound.
  filters = [...eqParametric(options.correction), ...filters];
  const peak = eqPeakDb(filters);
  return { preamp: (preamp === null ? -Math.max(0, peak) : Math.min(preamp, -peak)) || 0, filters };
}

function eqParametric(list) {
  return (list || []).filter((f) => f.enabled !== false)
    .map((f) => ({ type: f.type, f: eqValue('freq', f.freq), gain: eqValue('gain', f.gain),
      width: eqValue('q', f.q), unit: 'q' }))
    .filter((f) => Math.abs(f.gain) > 0.01);
}

// The level and each filter's terms at the rate the curve is drawn at.
function eqDrawn(options) {
  const { preamp, filters } = eqChain(options);
  return { preamp, terms: filters.map((filter) => eqTerms(filter, EQ_CURVE_RATE)) };
}

function eqResponseDb(options, freq, drawn = eqDrawn(options)) {
  return drawn.preamp + eqGainDb(drawn.terms, eqPoint(freq, EQ_CURVE_RATE));
}

const eqSigned = (db) => `${db > 0 ? '+' : ''}${Math.round(db * 10) / 10}`;
const eqHz = (f) => (f >= 1000 ? `${Math.round(f / 100) / 10} kHz` : `${Math.round(f)} Hz`);

// The curve's points (20 Hz to 20 kHz, evenly on a log scale), its scale and
// the same in words.
function eqCurve(options, count = 160) {
  const drawn = eqDrawn(options);
  const points = Array.from({ length: count }, (_, i) => {
    const freq = 20 * 1000 ** (i / (count - 1));
    return { freq, db: eqResponseDb(options, freq, drawn) };
  });
  const top = points.reduce((a, p) => (p.db > a.db ? p : a));
  const bottom = points.reduce((a, p) => (p.db < a.db ? p : a));
  const scale = Math.max(12, Math.ceil(Math.max(top.db, -bottom.db) / 6) * 6);
  const path = points.map((p, i) =>
    `${i ? 'L' : 'M'}${(i * 600 / (count - 1)).toFixed(1)} ${(80 - p.db / scale * 76).toFixed(1)}`).join('');
  const flat = top.db < 0.05 && bottom.db > -0.05;
  const text = flat ? 'Equalizer response: flat.'
    : `Equalizer response: highest ${eqSigned(top.db)} dB at ${eqHz(top.freq)}, lowest ${eqSigned(bottom.db)} dB at ${eqHz(bottom.freq)}.`;
  return { path, scale, text };
}

// Redraws from what the controls show; folded away while the equalizer is off.
function npEqRefresh() {
  const body = $('np-eq-body');
  if (!body) return;
  body.classList.toggle('hidden', !$('np-opt-eq_enabled').checked);
  const sliders = [...document.querySelectorAll('#np-eq .np-eq-slider')];
  sliders.forEach((slider) => {
    const db = `${eqSigned(Number(slider.value))} dB`;
    slider.setAttribute('aria-valuetext', db);
    slider.closest('.np-eq-band').querySelector('output').textContent = eqSigned(Number(slider.value));
  });
  if (!$('np-opt-eq_enabled').checked) return;  // folded: nothing to draw
  const curve = eqCurve({
    eq_mode: $('np-opt-eq_mode').value,
    eq_gains: sliders.map((s) => Number(s.value)),
    eq_preamp: Number($('np-opt-eq_preamp').value),
    eq_filters: npPeqCollect(),
    correction: npHeadphones?.correction?.enabled ? npHeadphones.correction.filters : [],
  });
  const svg = $('np-eq-curve');
  svg.querySelector('path').setAttribute('d', curve.path);
  svg.setAttribute('aria-label', curve.text);
  $('np-eq-scale').textContent = `±${curve.scale} dB`;
}

// ── Headphone corrections (core/autoeq.py) ──────────────────────────────────
// Desktop only: the correction chosen for the output playing now.
let npHeadphones = null;    // native_player_headphones()
let npHeadphonesAsked = 0;  // only the answer to the latest search is shown

function npHeadphonesPaint() {
  const output = npHeadphones.output?.name || 'the current output';
  const chosen = npHeadphones.correction;
  $('np-headphones-state').textContent = chosen
    ? `${output}: ${chosen.model}${chosen.enabled ? '' : ' (off)'}`
    : `${output}: no correction`;
  $('headphones-output').textContent = `For ${output}. Each audio output keeps its own.`;
  $('headphones-chosen').classList.toggle('hidden', !chosen);
  $('headphones-model').textContent = chosen?.model || '';
  $('headphones-source').textContent = chosen?.source || '';
  $('headphones-on').checked = !!chosen?.enabled;
}

async function npHeadphonesRefresh() {
  const api = window.pywebview?.api;
  let res = null;
  if (!window.__mornyeWeb && api?.native_player_headphones) {
    try { res = await api.native_player_headphones(); } catch (e) { res = null; }
  }
  npHeadphones = res?.status === 'ok' ? res : null;
  $('np-headphones-row').classList.toggle('hidden', !npHeadphones);
  if (!npHeadphones) return;
  npHeadphonesPaint();
  npEqRefresh();
}

async function openHeadphones() {
  await npHeadphonesRefresh();
  if (!npHeadphones) return;
  $('headphones-search').value = npHeadphones.query || '';
  $('headphones-results').innerHTML = '';
  $('headphones-modal').classList.remove('hidden');
  await npHeadphonesSearch(true);
}

function closeHeadphones() { $('headphones-modal').classList.add('hidden'); }

function npHeadphonesRows(results) {
  return results.map((r) => `<div class="s-row"><span class="s-label">${escHtml(r.name)}<small>${escHtml(r.rig ? `${r.source} on ${r.rig}` : r.source)}</small></span>`
    + `<button class="act-btn secondary" type="button" data-path="${escHtml(r.path)}" data-onclick="npHeadphonesApply(this)">Apply</button></div>`).join('');
}

// `opening` the picker is what may fetch the list; typing only searches it.
async function npHeadphonesSearch(opening) {
  const asked = ++npHeadphonesAsked;
  const query = $('headphones-search').value;
  const status = $('headphones-status');
  if (opening) status.textContent = 'Loading the list…';
  let res;
  try { res = await window.pywebview.api.native_player_headphones_search(query, opening); } catch (e) { res = { status: 'error', error: String(e) }; }
  if (asked !== npHeadphonesAsked) return;
  const results = res?.status === 'ok' ? res.results : [];
  $('headphones-results').innerHTML = npHeadphonesRows(results);
  if (res?.status !== 'ok') status.textContent = res?.error || 'The list could not be read.';
  else if (!query.trim()) status.textContent = 'Type the maker or the model.';
  else status.textContent = results.length ? '' : 'No model matches.';
}

async function npHeadphonesChange(method, ...args) {
  let res;
  try { res = await window.pywebview.api[method](...args); } catch (e) { res = { status: 'error', error: String(e) }; }
  if (res?.status !== 'ok') toastMgr.error(res?.error || 'Could not change the headphone correction.');
  await npHeadphonesRefresh();
}

async function npHeadphonesApply(button) {
  button.disabled = true;
  await npHeadphonesChange('native_player_headphones_apply', button.dataset.path, npHeadphones.key);
  button.disabled = false;
}

function npHeadphonesEnable(box) {
  return npHeadphonesChange('native_player_headphones_enable', npHeadphones.key, box.checked);
}

function npHeadphonesRemove() {
  return npHeadphonesChange('native_player_headphones_remove', npHeadphones.key);
}

function npEqReset() {
  if ($('np-opt-eq_mode').value === 'parametric') {
    $('np-opt-eq_preamp').value = '0';
    npPeqRender([]);
    npOptQueue({ eq_filters: [], eq_preamp: 0 }, 0);
  } else {
    $('np-opt-eq_preset').value = 'flat';
    npOptQueue({ eq_preset: 'flat' }, 0);
  }
}

{
  const preamp = $('np-opt-eq_preamp');
  if (preamp) [preamp.min, preamp.max] = EQ_LIMITS.preamp;
}

$('tc-sound')?.addEventListener('input', npEqRefresh);
$('tc-sound')?.addEventListener('change', npEqRefresh);

// The web page plays in the browser: one sentence says so, and the desktop
// app's settings are behind a disclosure.
if (window.__mornyeWeb && $('sound-native')) {
  const details = document.createElement('details');
  details.className = 'np-web-details';
  details.innerHTML = '<summary>Show the desktop app’s sound settings</summary>';
  details.append(...[...$('sound-native').children].filter((el) => el.id !== 'np-engine-note'));
  $('sound-native').appendChild(details);
}
