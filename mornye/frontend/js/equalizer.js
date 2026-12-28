// js/equalizer.js — Settings' equalizer: the response curve of what the
// native engine applies, the values beside the sliders, and the folded view
// of --web.
// Part of the app script: see the note at the top of app.js.

//: The graphic bands, as in core/native_player.py (EQ_BANDS_HZ).
const EQ_CURVE_BANDS = [31, 62, 125, 250, 500, 1000, 2000, 4000, 8000, 16000];
const EQ_CURVE_RATE = 48000;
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

// One of ffmpeg's biquads (af_biquads.c, the RBJ cookbook) at `freq`, in dB.
// `width` is in octaves for a graphic band, a Q for a parametric filter.
function eqBiquadDb(filter, freq) {
  const { type, f, gain, width, unit } = filter;
  const A = 10 ** (gain / 40);
  const w0 = 2 * Math.PI * f / EQ_CURVE_RATE;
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
  const w = 2 * Math.PI * freq / EQ_CURVE_RATE;
  const power = ([x, y, z]) => (x + y * Math.cos(w) + z * Math.cos(2 * w)) ** 2
    + (y * Math.sin(w) + z * Math.sin(2 * w)) ** 2;
  return 10 * Math.log10(power(b) / power(a));
}

// What core/native_player.py's filter_chain() builds from these options: the
// gain applied before the filters, and the filters that change something.
function eqChain(options) {
  const changes = (gain) => Math.abs(gain) > 0.01;
  if (options.eq_mode === 'parametric') {
    const preamp = eqValue('preamp', options.eq_preamp);
    return {
      preamp: changes(preamp) ? preamp : 0,
      filters: (options.eq_filters || []).filter((f) => f.enabled !== false)
        .map((f) => ({ type: f.type, f: eqValue('freq', f.freq), gain: eqValue('gain', f.gain),
          width: eqValue('q', f.q), unit: 'q' }))
        .filter((f) => changes(f.gain)),
    };
  }
  const gains = (options.eq_gains || []).map((g) => eqValue('band', g));
  if (!gains.some(changes)) return { preamp: 0, filters: [] };
  return {
    // Headroom: everything is lowered by the largest boost.
    preamp: -Math.max(0, ...gains) || 0,
    filters: EQ_CURVE_BANDS.map((f, i) => ({ type: 'peak', f, gain: gains[i] || 0, width: 1, unit: 'octave' }))
      .filter((band) => changes(band.gain)),
  };
}

function eqResponseDb(options, freq) {
  const { preamp, filters } = eqChain(options);
  return filters.reduce((sum, filter) => sum + eqBiquadDb(filter, freq), preamp);
}

const eqSigned = (db) => `${db > 0 ? '+' : ''}${Math.round(db * 10) / 10}`;
const eqHz = (f) => (f >= 1000 ? `${Math.round(f / 100) / 10} kHz` : `${Math.round(f)} Hz`);

// The curve's points (20 Hz to 20 kHz, evenly on a log scale), its scale and
// the same in words.
function eqCurve(options, count = 160) {
  const points = Array.from({ length: count }, (_, i) => {
    const freq = 20 * 1000 ** (i / (count - 1));
    return { freq, db: eqResponseDb(options, freq) };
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
  const curve = eqCurve({
    eq_mode: $('np-opt-eq_mode').value,
    eq_gains: sliders.map((s) => Number(s.value)),
    eq_preamp: Number($('np-opt-eq_preamp').value),
    eq_filters: npPeqCollect(),
  });
  const svg = $('np-eq-curve');
  svg.querySelector('path').setAttribute('d', curve.path);
  svg.setAttribute('aria-label', curve.text);
  $('np-eq-scale').textContent = `±${curve.scale} dB`;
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
