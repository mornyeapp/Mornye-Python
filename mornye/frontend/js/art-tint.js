// js/art-tint.js — the window takes the colour of the cover.
// Part of the app script: see the note at the top of app.js.
//
// The song playing tints the player bar and the Lyrics / Up Next column,
// and an album or playlist page is washed in its own cover's colour from
// the top, fading into the page as it scrolls away. The colour is the
// cover's accent, as Spotifast picks it (src/images.rs, src/theme.rs, MIT):
// the cover's pixels are put into buckets of nearby colours, each weighed
// toward vivid mid-tones so black borders and white lettering lose; the
// heaviest bucket wins, and its lightness is moved to one that sits behind
// text in the current theme (see artTintFor). Settings ▸ Appearance turns it off; Now
// Playing keeps its own colours either way.

const ART_TINT_KEY = 'mornye-art-tint';
const ART_SIZE = 48;  // the cover is read at 48 × 48
const artTint = { playing: null, playingSrc: '', page: null, pageSrc: '', cache: new Map() };

function artTintEnabled() {
  try { return localStorage.getItem(ART_TINT_KEY) !== 'off'; } catch (e) { return true; }
}

function setArtTintEnabled(on) {
  try { localStorage.setItem(ART_TINT_KEY, on ? 'on' : 'off'); } catch (e) {}
  artTintPaint();
}

// The accent of rgba `data` (size × size pixels): [r, g, b], or null when
// the cover is empty.
function artAccent(data) {
  const buckets = new Map();
  for (let k = 0; k < data.length; k += 4) {
    if (data[k + 3] < 128) continue;  // transparent: not part of the cover
    const r = data[k], g = data[k + 1], b = data[k + 2];
    const max = Math.max(r, g, b), min = Math.min(r, g, b);
    const saturation = max === 0 ? 0 : (max - min) / max;
    const lightness = (max + min) / 510;
    const weight = Math.floor(100 * (1 + saturation * 6) * Math.max(0.05, 1 - Math.abs(lightness - 0.5) * 1.4));
    if (weight <= 0) continue;
    const key = ((r >> 4) << 8) | ((g >> 4) << 4) | (b >> 4);
    const bucket = buckets.get(key) || { w: 0, r: 0, g: 0, b: 0, key };
    bucket.w += weight; bucket.r += r * weight; bucket.g += g * weight; bucket.b += b * weight;
    buckets.set(key, bucket);
  }
  let best = null;
  // The key settles ties, so a cover always gives the same colour.
  for (const b of buckets.values()) {
    if (!best || b.w > best.w || (b.w === best.w && b.key < best.key)) best = b;
  }
  return best ? [best.r / best.w, best.g / best.w, best.b / best.w].map(Math.round) : null;
}

// `rgb` with its lightness moved to one that reads as a background: dark in
// the dark theme, pale in the light one (Spotifast's 0.30 and 0.72). Its hue
// stays; its saturation is capped, so a pure red cover gives a deep or a
// dusty red rather than a signal one (scaling the channels, as Spotifast
// does, clips a vivid colour to full red in the light theme).
function artTintFor(rgb, dark) {
  const [r, g, b] = rgb.map(c => c / 255);
  const max = Math.max(r, g, b), min = Math.min(r, g, b);
  const l = dark ? 0.30 : 0.72;
  const lightness = (max + min) / 2;
  let h = 0, sat = 0;
  if (max !== min) {
    const d = max - min;
    sat = d / (1 - Math.abs(2 * lightness - 1));
    h = max === r ? ((g - b) / d + (g < b ? 6 : 0)) : max === g ? (b - r) / d + 2 : (r - g) / d + 4;
    h /= 6;
  }
  sat = Math.min(sat, dark ? 0.6 : 0.5);
  const q = l < 0.5 ? l * (1 + sat) : l + sat - l * sat;
  const p = 2 * l - q;
  const channel = (t) => {
    t = (t + 1) % 1;
    if (t < 1 / 6) return p + (q - p) * 6 * t;
    if (t < 1 / 2) return q;
    if (t < 2 / 3) return p + (q - p) * (2 / 3 - t) * 6;
    return p;
  };
  return [channel(h + 1 / 3), channel(h), channel(h - 1 / 3)].map(c => Math.round(c * 255));
}

// The accent of the image at `src`, read once per cover.
function artAccentOf(src) {
  if (!src) return Promise.resolve(null);
  if (artTint.cache.has(src)) return artTint.cache.get(src);
  const job = new Promise(resolve => {
    const img = new Image();
    img.onload = () => {
      try {
        const c = document.createElement('canvas');
        c.width = c.height = ART_SIZE;
        const ctx = c.getContext('2d', { willReadFrequently: true });
        ctx.drawImage(img, 0, 0, ART_SIZE, ART_SIZE);
        resolve(artAccent(ctx.getImageData(0, 0, ART_SIZE, ART_SIZE).data));
      } catch (e) { resolve(null); }  // a cover from another site cannot be read
    };
    img.onerror = () => resolve(null);
    img.src = src;
  });
  if (artTint.cache.size > 64) artTint.cache.delete(artTint.cache.keys().next().value);
  artTint.cache.set(src, job);
  return job;
}

function artIsDark() {
  return document.documentElement.classList.contains('dark-theme');
}

// Writes the two colours as tokens: --art-tint (the song playing) on <html>,
// --page-tint (the album or playlist shown) on #content, which paints the
// wash (it scrolls, so the wash goes with the page), with .page-tinted on
// #view-player saying the Player has one.
function artTintPaint() {
  const root = document.documentElement;
  const on = artTintEnabled();
  const dark = artIsDark();
  if (on && artTint.playing) {
    root.style.setProperty('--art-tint', `rgb(${artTintFor(artTint.playing, dark).join(', ')})`);
  }
  // Only on a change: the observer below watches <html>'s classes, and even
  // adding a class it already has counts as one.
  const tinted = on && !!artTint.playing;
  if (root.classList.contains('art-tinted') !== tinted) root.classList.toggle('art-tinted', tinted);
  const page = $('view-player');
  if (page) {
    if (on && artTint.page) {
      $('content')?.style.setProperty('--page-tint', `rgb(${artTintFor(artTint.page, dark).join(', ')})`);
      page.classList.add('page-tinted');
    } else {
      page.classList.remove('page-tinted');
    }
  }
}

async function artTintFromPlaying(src) {
  const rgb = await artAccentOf(src);
  // Another song may have started while this cover was read.
  if (src !== artTint.playingSrc) return;
  artTint.playing = rgb;
  artTintPaint();
}

// The cover of the album or playlist page, once its image has loaded (the
// Library fills covers in as they scroll into view).
function artTintFromPage() {
  const onPage = lib.album || lib.playlist;
  const img = onPage ? document.querySelector('#view-player .pl-detail-head .pl-detail-cover img') : null;
  if (!img) {
    artTint.pageSrc = '';
    if (artTint.page) { artTint.page = null; artTintPaint(); }
    return;
  }
  const use = async () => {
    const src = img.currentSrc || img.src;
    if (!src || src === artTint.pageSrc) return;
    artTint.pageSrc = src;
    const rgb = await artAccentOf(src);
    if (artTint.pageSrc !== src) return;
    artTint.page = rgb;
    artTintPaint();
  };
  if (img.complete && img.naturalWidth) use();
  else img.addEventListener('load', use, { once: true });
}

(function initArtTint() {
  const after = (name, fn) => {
    const orig = window[name];
    if (typeof orig !== 'function') return;
    window[name] = function (...args) {
      const out = orig.apply(this, args);
      try { fn(...args); } catch (e) { console.error(e); }
      return out;
    };
  };
  after('fillNowPlaying', (item, res) => {
    artTint.playingSrc = res?.cover || '';
    if (!artTint.playingSrc) { artTint.playing = null; artTintPaint(); return; }
    artTintFromPlaying(artTint.playingSrc);
  });
  after('playerShowIdle', () => { artTint.playingSrc = ''; artTint.playing = null; artTintPaint(); });
  after('filterPlayerLibrary', () => artTintFromPage());
  // The tint's lightness depends on the theme.
  let wasDark = artIsDark();
  new MutationObserver(() => {
    if (artIsDark() === wasDark) return;
    wasDark = artIsDark();
    artTintPaint();
  }).observe(document.documentElement, { attributes: true, attributeFilter: ['class'] });
  const box = $('art-tint-enabled');
  if (box) box.checked = artTintEnabled();
})();
