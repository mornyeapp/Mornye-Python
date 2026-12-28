// js/albums.js — album cards and their technical sheet, the artist page, track rendering
// and pagination.
// Part of the app script: see the note at the top of app.js.

// ── Album card ────────────────────────────────────────────────────────────────
let g_albumReleaseDate = '';
let g_albumTrackCount = 0;

// Samples the cover's average colour into --album-glow on #album-card (see
// css/views/home.css #album-card::before) for a soft artwork-derived tint instead of
// a flat surface. Best-effort: a cover served without CORS headers taints
// the canvas and getImageData() throws — caught silently, the card just
// keeps its plain background. Never touches the <img> itself.
function applyAlbumGlow(imgEl) {
  const cardEl = $('album-card');
  if (!cardEl) return;
  try {
    const SIZE = 24; // downsample hard — this is an average, not a picture
    const canvas = document.createElement('canvas');
    canvas.width = SIZE; canvas.height = SIZE;
    const ctx = canvas.getContext('2d');
    ctx.drawImage(imgEl, 0, 0, SIZE, SIZE);
    const { data } = ctx.getImageData(0, 0, SIZE, SIZE);
    let r = 0, g = 0, b = 0, n = 0;
    for (let i = 0; i < data.length; i += 4) {
      if (data[i + 3] < 16) continue; // skip near-transparent pixels
      r += data[i]; g += data[i + 1]; b += data[i + 2]; n++;
    }
    if (!n) { cardEl.style.removeProperty('--album-glow'); return; }
    r = Math.round(r / n); g = Math.round(g / n); b = Math.round(b / n);
    cardEl.style.setProperty('--album-glow', `rgba(${r}, ${g}, ${b}, .5)`);
  } catch (err) {
    // Cross-origin cover, unsupported canvas, whatever — no glow this time.
    cardEl.style.removeProperty('--album-glow');
  }
}

// Reads the clipboard into the fetch bar and runs the fetch — the paste and
// the press, which are always done together for a link that was just copied
// out of Spotify.
async function pasteAndFetch() {
  let text = '';
  try {
    text = (await navigator.clipboard.readText() || '').trim();
  } catch (e) {
    // Denied or unavailable: say so rather than appearing to do nothing.
    toastMgr.warning('Could not read the clipboard. Paste with ' +
      (navigator.platform.startsWith('Mac') ? '⌘V' : 'Ctrl+V') + ' instead.');
    return;
  }
  if (!text) { toastMgr.info('The clipboard is empty.'); return; }
  const input = $('urlInput');
  input.value = text;
  input.dispatchEvent(new Event('input'));
  // In search mode a pasted string is a query, and onFetch() handles both —
  // it reads the mode itself, so nothing here needs to know which we are in.
  onFetch();
}

// The button is only worth showing where the clipboard can actually be read:
// pywebview's web view and a plain browser tab differ here, and a button that
// always fails is worse than no button. Checked once at boot via the
// Permissions API where it exists; where it doesn't, the button stays and the
// catch above covers the refusal.
async function initPasteButton() {
  const btn = $('pasteBtn');
  if (!btn) return;
  if (!navigator.clipboard || !navigator.clipboard.readText) return; // stays hidden
  try {
    const status = await navigator.permissions?.query?.({ name: 'clipboard-read' });
    if (status && status.state === 'denied') return; // stays hidden
  } catch (e) { /* Permissions API missing or does not know this name — show it */ }
  btn.classList.remove('hidden');
}

// Navigates to an artist's own page the same way clicking a recent-fetch
// card does: drop the URL in the fetch bar and run the normal fetch flow,
// rather than a one-off code path that would skip whatever that flow does
// (recent-card highlight, search-mode reset, etc.) and drift from it later.
function goToUrl(url) {
  const safeUrl = httpUrlOrNull(url);
  if (!safeUrl) return;
  $('urlInput').value = safeUrl;
  onFetch();
}

// Kept as its own name because that is what the call sites mean, and because
// an artist link is the one that has to survive being clicked from inside a
// row (see the delegated listener below).
function goToArtist(url) { goToUrl(url); }

// One delegated listener rather than an onclick="" per artist name: the URL
// only ever goes into a data- attribute (escHtml covers both quote chars),
// never into a JS string built by interpolation — the cover-URL comment
// above setAlbumCard's <img> explains why that path is avoided here too.
document.addEventListener('click', (e) => {
  const el = e.target.closest('.artist-link');
  if (!el) return;
  e.stopPropagation();
  goToArtist(el.dataset.artistUrl);
});

// Wraps an artist name as a clickable span when a URL is known, or leaves
// it as plain text otherwise — used everywhere an artist name is set, so a
// track from a provider that never returned an artist_url just shows a
// name, same as before this existed.
function artistNameHtml(name, url) {
  const safeName = escHtml(name || '');
  const safeUrl = httpUrlOrNull(url);
  if (!safeUrl) return safeName;
  return `<span class="artist-link" data-artist-url="${escHtml(safeUrl)}">${safeName}</span>`;
}

// A credit line where *each* artist is its own link. artistsData is the
// backend's per-artist [{id,name,url}] list (see _artist_nodes in
// core/spotify_metadata.py); when it's missing — another provider, an
// older payload — this falls back to the joined string with one link on
// the whole thing, which is what it did before.
//
// The joined string is never split back apart to do this: "Tyler, The
// Creator" is one artist whose name contains the separator, and splitting
// is exactly what turns that into two wrong links.
// A link to one song: Spotify's /track/, a YouTube video, and Apple Music's
// /song/ page or an album link pointing at one of its tracks (?i=).
function isSongUrl(url) {
  const u = String(url || '').toLowerCase();
  return u.includes('/track/') || u.includes('spotify:track:') || u.includes('watch?v=') || u.includes('youtu.be/')
    || /music\.apple\.com\/.*\/song\//.test(u) || /music\.apple\.com\/.*\/album\/.*[?&]i=\d+/.test(u)
    // Amazon Music: /tracks/<asin>, or an album link pointing at one track.
    || /music\.amazon\.[a-z.]+\/(tracks\/|albums\/[^?#]*[?&]trackasin=)/.test(u);
}

function artistsCreditHtml(artistsData, joinedNames, fallbackUrl) {
  const list = Array.isArray(artistsData) ? artistsData.filter(a => a && a.name) : [];
  if (!list.length) return artistNameHtml(joinedNames, fallbackUrl);
  return list.map(a => artistNameHtml(a.name, a.url)).join(', ');
}

let g_albumArtistUrl = '';
let g_albumArtistsData = [];

// "See more…" toggle for long artist bios. The bio is line-clamped in CSS; the
// button only shows while the text is actually truncated (or already expanded),
// and is re-evaluated on resize since the card may be hidden when this runs.
let _bioObserver = null;
function setupBioToggle(subtitle, enabled) {
  let btn = document.getElementById('artist-bio-toggle');
  if (_bioObserver) { _bioObserver.disconnect(); _bioObserver = null; }
  if (!enabled) { btn?.remove(); return; }
  if (!btn) {
    btn = document.createElement('button');
    btn.id = 'artist-bio-toggle';
    btn.type = 'button';
    btn.className = 'artist-bio-toggle';
    subtitle.insertAdjacentElement('afterend', btn);
  }
  btn.onclick = () => {
    const expanded = subtitle.classList.toggle('expanded');
    btn.textContent = expanded ? 'See less' : 'See more…';
    btn.setAttribute('aria-expanded', String(expanded));
  };
  btn.textContent = 'See more…';
  btn.setAttribute('aria-expanded', 'false');
  btn.hidden = true;
  const update = () => {
    if (!subtitle.clientHeight) return; // card not laid out yet
    const expanded = subtitle.classList.contains('expanded');
    btn.hidden = !(expanded || subtitle.scrollHeight > subtitle.clientHeight + 1);
  };
  if (typeof ResizeObserver !== 'undefined') {
    _bioObserver = new ResizeObserver(update);
    _bioObserver.observe(subtitle);
  }
  requestAnimationFrame(update);
}

// Providers join the © and ℗ lines with " · "; when both say the same thing
// show it once (mirrors collapse_copyright in core/models.py).
function collapseCopyright(value) {
  const mark = /^\s*(?:[©℗]|\([cp]\))\s*/i;
  const parts = String(value || '').split(' · ').map(p => p.trim()).filter(Boolean);
  if (parts.length < 2) return String(value || '').trim();
  const seen = new Map();
  const marks = new Set();
  for (const part of parts) {
    const m = part.match(mark);
    if (m) marks.add(m[0].trim().toUpperCase());
    const key = part.replace(mark, '').toLowerCase().split(/\s+/).join(' ');
    if (!seen.has(key)) seen.set(key, part);
  }
  if (seen.size === 1 && marks.has('©') && marks.has('℗')) {
    return '©℗ ' + [...seen.values()][0].replace(mark, '');
  }
  return [...seen.values()].join(' · ');
}

// The owner row is a fixed run of fields with a "·" between each; any of
// them can be empty (no follower count, no source…). Empty fields are
// hidden and a separator is shown only between two visible fields, so the
// row never reads "Spotify · · 90 tracks ·".
function tidyOwnerRow() {
  const row = $('album-owner-row');
  if (!row) return;
  let pendingSep = null;
  let seenField = false;
  for (const el of row.children) {
    if (el.id === 'album-owner-avatar') continue;
    if (el.classList.contains('dot-sep')) {
      el.style.display = 'none';
      if (seenField) pendingSep = el;
      continue;
    }
    const filled = !!el.textContent.trim();
    el.style.display = filled ? '' : 'none';
    if (!filled) continue;
    if (pendingSep) pendingSep.style.display = '';
    pendingSep = null;
    seenField = true;
  }
}

//: The collection on screen, for "Import playlist" (importFetchedPlaylist).
let g_albumImport = { title: '', description: '', cover: '' };

function setAlbumCard(title, artist, coverUrl, quality, description, followers, owner, ownerAvatar, source, artistListeners, artistRank, artistVerified, artistBiography, releaseDate, trackCount, artistUrl, artistsData, artistAvatar) {
  g_albumImport = { title: title || '', description: description || '', cover: coverUrl || '' };
  g_albumReleaseDate = releaseDate || '';
  g_albumTrackCount = trackCount || 0;
  g_albumArtistUrl = artistUrl || '';
  g_albumArtistsData = Array.isArray(artistsData) ? artistsData : [];
  
  const metaSection = $('track-meta-section');
  if (metaSection) {
    metaSection.innerHTML = '';
    metaSection.style.display = 'none';
  }
  // Cleared now, repopulated once the tracks are in (updateAlbumMeta, or
  // showSingleTrackCard) — otherwise the previous fetch's sheet lingers
  // while the new one loads.
  renderAlbumTech([]);
  $('album-cover').querySelector('.cover-duration')?.remove();
  $('album-subtitle').style.display = '';
  // showSingleTrackCard()'s quality/duration chip row is cleaned up from
  // renderTracks()'s own single-track-vs-not branch, not from here — see
  // the comment there for why (setAlbumCard and renderTracks run off two
  // separate, not-strictly-ordered backend callbacks).

  stopQualityRun();
  $('album-actions').innerHTML = `
    <button class="act-btn primary" data-onclick="downloadAll()" data-tip="Download all" aria-label="Download all">
      <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="7 10 12 15 17 10"/><line x1="12" y1="15" x2="12" y2="3"/></svg>
      Download All
    </button>
    <button class="act-btn secondary" data-onclick="downloadSelected()" id="dl-selected-btn" style="display:none;" data-tip="Download selected" aria-label="Download selected">
      <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="3" width="18" height="18" rx="2"/><polyline points="9 12 11 14 15 10"/></svg>
      Download Selected
    </button>
    <button class="act-btn secondary" data-onclick="checkSelectedQuality()" id="check-quality-btn" style="display:none;" data-tip="Qobuz and TIDAL quality of the selected tracks" aria-label="Check quality of the selected tracks">
      <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M4 10v4"/><path d="M8 6v12"/><path d="M12 3v18"/><path d="M16 7v10"/><path d="M20 10v4"/></svg>
      <span id="check-quality-label">Check Quality</span>
    </button>
    <button class="act-btn secondary" id="save-all-covers-btn" data-tip="Save all covers as .jpg" data-onclick="downloadAllCovers(this)">
      <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="3" width="18" height="18" rx="2"/><circle cx="8.5" cy="8.5" r="1.5"/><polyline points="21 15 16 10 5 21"/></svg>
    </button>
    <button class="act-btn secondary" id="save-all-lyrics-btn" data-tip="Save all lyrics as .lrc" data-onclick="downloadAllLyrics(this)">
      <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M9 18V5l12-2v13"/><circle cx="6" cy="18" r="3"/><circle cx="18" cy="16" r="3"/></svg>
    </button>
    ${CLI_BUTTON_HTML}
  `;
  renderImportPlaylistButton();
  $('album-title').innerHTML = escHtml(title || '—') + (artistVerified
    ? ` <span class="artist-verified-badge" title="Verified Artist"><svg width="20" height="20" viewBox="0 0 24 24" fill="none"><circle cx="12" cy="12" r="12" fill="#1d9bf0"/><path d="M8 12.5l2.5 2.5 5.5-5.5" stroke="#fff" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"/></svg></span>`
    : '');
  const subtitle = $('album-subtitle');
  
  // For artists, show rank or listeners; for playlists, show quality
  // An artist link is an artist page even when its provider sends none of
  // Spotify's extras (rank, listeners, verified, biography): Apple Music's
  // artists came without them and lost the photo banner and the name.
  const isArtistUrl = /\/artists?\/|\/browse\/artist|spotify:artist:/i.test(currentUrl || '');
  const isArtistCard = !!(artistRank || artistListeners || artistVerified || artistBiography || isArtistUrl);
  setArtistHero(isArtistCard, coverUrl);
  if (isArtistCard) {
    // On the banner, Spotify-style: "Verified Artist" over the name, the
    // monthly listeners under it.
    const listenerCount = Number(artistListeners) || 0;
    $('album-title').innerHTML = `
      ${artistVerified ? `<span class="hero-verified"><svg width="22" height="22" viewBox="0 0 24 24" fill="none" aria-hidden="true"><circle cx="12" cy="12" r="12" fill="#3d91f4"/><path d="M8 12.5l2.5 2.5 5.5-5.5" stroke="#fff" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"/></svg>Verified Artist</span>` : ''}
      <span class="hero-name">${escHtml(title || '—')}</span>
      ${listenerCount > 0 ? `<span class="hero-listeners">${listenerCount.toLocaleString('en-US')} monthly listeners</span>` : ''}`;
  }
  g_artistAbout = isArtistCard ? {
    name: title || '',
    avatar: artistAvatar || coverUrl || '',
    rank: artistRank,
    listeners: artistListeners,
    followers,
    bio: artistBiography || description || '',
  } : null;
  if (!isArtistCard) setArtistOverviewMode(false);
  $('album-card').classList.toggle('playlist-mode', !isArtistCard && /\/playlist\/|spotify:playlist:/i.test(currentUrl || ''));
  renderArtistAbout();

  if (isArtistCard) {
    const bio = artistBiography || description || '';
    // textContent, not innerHTML: the bio comes from whichever metadata
    // provider (or third-party extension) answered, and the server-side
    // `re.sub(r"<[^>]+>", "", ...)` in spotify_metadata.py is a tag stripper,
    // not a sanitiser — it doesn't cover every provider and doesn't survive
    // an unterminated tag. Nothing renders differently here: .artist-bio is
    // a -webkit-box line clamp, so markup never contributed anything anyway.
    subtitle.textContent = bio;
    subtitle.className = bio ? 'artist-bio' : '';
    subtitle.style.display = bio ? '' : 'none';
  } else {
    subtitle.textContent = description || '';
    subtitle.className = '';
    subtitle.style.display = description ? '' : 'none';
  }
  setupBioToggle(subtitle, isArtistCard);

  const ownerEl = $('album-owner');
  const followersEl = $('album-followers');
  const sourceEl = $('album-source');
  const metaDetails = $('album-meta-details');
  const avatarEl = $('album-owner-avatar');
  
  // Create a safe container for artist stats without breaking the original HTML
  let artistStatsRow = $('artist-stats-row');
  if (!artistStatsRow) {
    artistStatsRow = document.createElement('div');
    artistStatsRow.id = 'artist-stats-row';
    artistStatsRow.style.cssText = 'display:flex;align-items:center;gap:8px;';
    metaDetails.insertBefore(artistStatsRow, metaDetails.firstChild);
  }
  
  const ownerRow = $('album-owner-row');

  if (isArtistCard) {
    const parts = [];
    if (artistRank)      parts.push(`#${artistRank} rank`);
    if (followers)       parts.push(`${Number(followers).toLocaleString('en-US')} followers`);
    if (artistListeners) parts.push(`${Number(artistListeners).toLocaleString('en-US')} listeners`);
    
    artistStatsRow.innerHTML = parts.map(p => `<span>${escHtml(p)}</span>`).join('<span class="dot-sep"> · </span>');
    artistStatsRow.style.display = 'flex';
    if (ownerRow) ownerRow.style.display = 'none'; // Hide the original row while keeping it intact
    
    metaDetails.classList.remove('hidden');
    if (avatarEl) avatarEl.classList.add('hidden');
  } else {
    artistStatsRow.style.display = 'none';
    if (ownerRow) ownerRow.style.display = 'flex';
    
    if (ownerEl) ownerEl.textContent = owner || '';
    // Number('') and Number(null) are both 0, not NaN — so an album with no
    // follower count was showing "0 followers", and that non-empty string
    // then kept the whole meta-details row visible.
    const followerCount = (followers === 0 || followers) ? Number(followers) : NaN;
    if (followersEl) followersEl.textContent = Number.isFinite(followerCount) && followerCount > 0 ? `${followerCount.toLocaleString()} followers` : '';
    // "Spotify · 90 tracks · … · Spotify": a playlist Spotify curates has
    // Spotify as both owner and source, and the second says nothing new.
    const sameAsOwner = owner && source && owner.trim().toLowerCase() === source.trim().toLowerCase();
    if (sourceEl) sourceEl.textContent = sameAsOwner ? '' : (source || '');
  }
  tidyOwnerRow();

  if (!isArtistCard) {
    const hasMetaDetails = !!(
      (ownerEl && ownerEl.textContent) ||
      (followersEl && followersEl.textContent) ||
      (sourceEl && sourceEl.textContent) ||
      ownerAvatar
    );
    metaDetails.classList.toggle('hidden', !hasMetaDetails);
  }

  // If owner present, prefer showing owner as the album artist (playlist behavior)
  //
  // This is the single place #album-artist is written. It used to be the
  // second: an earlier line set the linked markup and this one overwrote it
  // with plain textContent a few statements later, so the artist name in
  // the single-track card — the one view where this span is what's actually
  // on screen — was never clickable however well the backend resolved it.
  //
  // innerHTML: one clickable span per credited artist when the backend sent
  // the per-artist list, a single link when it only sent one URL, plain
  // escaped text when it sent neither (an artist's own page sends neither —
  // no point linking a page to itself).
  const artistEl = $('album-artist');
  if (owner) {
    artistEl.textContent = "";
  } else {
    artistEl.innerHTML = artistsCreditHtml(artistsData, artist, artistUrl);
  }

  if (ownerAvatar) {
    avatarEl.style.backgroundImage = `url('${encodeURI(ownerAvatar)}')`;
    avatarEl.textContent = '';
    avatarEl.classList.remove('hidden');
  } else if (owner) {
    avatarEl.style.backgroundImage = '';
    avatarEl.textContent = owner.trim().charAt(0).toUpperCase();
    avatarEl.classList.remove('hidden');
  } else {
    avatarEl.style.backgroundImage = '';
    avatarEl.textContent = '';
    avatarEl.classList.add('hidden');
  }

  const descriptionEl = $('album-description');
  if (!isArtistCard && description) {
    descriptionEl.textContent = description;
    descriptionEl.classList.add('visible');
  } else {
    descriptionEl.textContent = '';
    descriptionEl.classList.remove('visible');
  }

  const coverEl = $('album-cover');
  const safeCover = httpUrlOrNull(coverUrl);
  if (safeCover) {
    const displayArtist = artist || title || 'Unknown';
    // Built with DOM calls rather than a template string: coverUrl is remote
    // metadata, and the old markup dropped it unescaped into both a src=""
    // attribute and a JS string literal inside onclick="" — one apostrophe in
    // a cover URL was enough to break out and run as script.
    coverEl.textContent = '';
    $('album-card')?.style.removeProperty('--album-glow'); // don't carry the previous cover's tint while this one loads

    const img = document.createElement('img');
    img.alt = 'cover';
    img.className = 'cover-loading'; // blur-up: css/views/home.css clears it once decode() resolves
    // Asked for with CORS so applyAlbumGlow can read its colour (Spotify's
    // image host allows it); a host that refuses gets one retry without,
    // which shows the cover and simply leaves the card untinted.
    img.crossOrigin = 'anonymous';
    img.src = safeCover;
    img.addEventListener('error', () => {
      if (img.crossOrigin) {
        img.removeAttribute('crossorigin');
        img.src = safeCover;
        return;
      }
      coverEl.textContent = '🎵';
      $('album-card')?.style.removeProperty('--album-glow');
    });
    (img.decode ? img.decode().catch(() => {}) : Promise.resolve()).then(() => {
      img.classList.remove('cover-loading');
      applyAlbumGlow(img);
    });
    coverEl.appendChild(img);

    const btn = document.createElement('button');
    btn.id = 'cover-download-btn';
    btn.className = 'cover-download-btn';
    btn.title = 'Download cover';
    btn.style.cssText = 'left: 50%; top: 50%; transform: translate(-50%, -50%);';
    // Static markup, no interpolation.
    btn.innerHTML = '<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="7 10 12 15 17 10"/><line x1="12" y1="15" x2="12" y2="3"/></svg>';
    btn.addEventListener('click', () => {
      downloadAlbumCover(btn, safeCover, title || 'album', displayArtist, owner || '');
    });
    coverEl.appendChild(btn);
  } else {
    coverEl.textContent = '🎵';
    $('album-card')?.style.removeProperty('--album-glow');
  }
  $('album-card').classList.remove('hidden');
  $('text-search-container')?.classList.add('hidden');
}
// An artist page opens on a hero: the artist's picture, blurred, behind the
// name and the round download controls (css/views/home.css, .artist-mode).
function setArtistHero(on, coverUrl) {
  const card = $('album-card');
  if (!card) return;
  card.classList.toggle('artist-mode', !!on);
  let bg = card.querySelector('.artist-hero-bg');
  const safe = httpUrlOrNull(coverUrl);
  if (!on) { bg?.remove(); return; }
  // Kept without a picture too: the banner's dark gradient is what the
  // white name is drawn on, and removing it left the name white on a white
  // page for an artist with no photo (an Amazon Music artist, say).
  if (!bg) {
    bg = document.createElement('div');
    bg.className = 'artist-hero-bg';
    bg.setAttribute('aria-hidden', 'true');
    bg.appendChild(document.createElement('img'));
    card.prepend(bg);
  }
  const img = bg.querySelector('img');
  img.alt = '';
  if (safe) {
    img.hidden = false;
    img.src = safe;
  } else {
    img.hidden = true;
    img.removeAttribute('src');
  }
}

// Apple Music's artist header, as music.apple.com draws it: the motion
// video over its preview frame (the still setArtistHero already shows),
// the artist's wordmark in place of the typed name, and the page tinted
// in the colour the video was graded in. Every piece is optional — a
// Spotify artist, or an Apple one without editorial art, keeps the plain
// banner and the app's own colours.
const HEX_COLOR = /^[0-9a-f]{6}$/i;
function setArtistExpression(d) {
  const card = $('album-card');
  const root = document.documentElement;
  const on = !!card?.classList.contains('artist-mode');
  const bg = card?.querySelector('.artist-hero-bg');

  // Tint: the site sets --artist-joe-color from this same bgColor.
  const tint = on && HEX_COLOR.test(d?.artist_bg_color || '') ? `#${d.artist_bg_color}` : '';
  if (tint) {
    root.style.setProperty('--artist-tint', tint);
    root.dataset.artistTint = '';
  } else {
    root.style.removeProperty('--artist-tint');
    delete root.dataset.artistTint;
  }

  // Video: HLS plays natively in WebKit (the desktop app) and Safari;
  // elsewhere the still frame stays. It plays with Reduce Motion on too, as
  // music.apple.com does: the still is only the video's poster frame, often
  // a different shot, so without it the header did not look like the site's.
  bg?.querySelector('video')?.remove();
  const video = on ? httpUrlOrNull(d?.artist_video) : null;
  if (bg && video) {
    const v = document.createElement('video');
    if (v.canPlayType('application/vnd.apple.mpegurl')) {
      Object.assign(v, { muted: true, loop: true, autoplay: true, playsInline: true });
      v.setAttribute('muted', '');
      v.poster = bg.querySelector('img')?.src || '';
      v.addEventListener('error', () => v.remove(), { once: true });
      v.src = video;
      bg.appendChild(v);
      v.play?.().catch(() => {});
    }
  }

  // Wordmark: a transparent PNG, drawn white by Apple, sized like the name.
  const nameEl = card?.querySelector('.hero-name');
  const logo = on ? httpUrlOrNull(d?.artist_logo) : null;
  if (nameEl && logo) {
    const name = nameEl.textContent;
    const img = document.createElement('img');
    img.className = 'hero-logo';
    img.alt = name;
    img.decoding = 'async';
    // A logo that fails to load gives the typed name back.
    img.addEventListener('error', () => { nameEl.textContent = name; nameEl.classList.remove('has-logo'); }, { once: true });
    img.src = logo;
    nameEl.textContent = '';
    nameEl.classList.add('has-logo');
    nameEl.appendChild(img);
  }
}

function updateAlbumMeta(trackCount) {
  // What the card shows, not what the field holds: words may be typed over it.
  const searchMode = !!currentUrl && !isLinkInput(currentUrl);
  const url = currentUrl.toLowerCase();
  let badgeType = 'ALBUM';

  if (searchMode) {
    badgeType = 'SEARCH';
  } else if (isSongUrl(url)) {
    badgeType = 'TRACK';
  } else if (url.includes('/playlist/') || url.includes('/playlists/')) {
    // Plural paths are Amazon Music's (/playlists/…, /artists/…).
    badgeType = 'PLAYLIST';
  } else if (url.includes('/artist/') || url.includes('/artists/') || url.includes('/browse/artist')) {
    badgeType = 'ARTIST';
  }

  currentItemType = badgeType;
  $('album-card')?.classList.toggle('artist-mode', badgeType === 'ARTIST');
  $('album-type-badge').textContent = badgeType;

  // Hide "Save all covers" button for albums since they only have one cover
  const saveAllCoversBtn = $('save-all-covers-btn');
  if (saveAllCoversBtn) {
    saveAllCoversBtn.style.display = badgeType === 'ALBUM' ? 'none' : '';
  }

  if (badgeType === 'ARTIST') {
    const albumSet = new Set(
      currentTracks.map(t => t.album || t.album_name || t.release).filter(Boolean)
    );
    const artistStatsRow = $('artist-stats-row');
    if (artistStatsRow) {
      const ac = albumSet.size;
      const albumTrackText = `${ac} album${ac !== 1 ? 's' : ''} · ${trackCount} track${trackCount !== 1 ? 's' : ''}`;
      
      // Append the album/track part to the existing row — once: this runs
      // again on every re-sort, and used to add the same segment each time.
      artistStatsRow.querySelectorAll('.stats-albumtrack').forEach(el => el.remove());
      artistStatsRow.insertAdjacentHTML('beforeend', `<span class="dot-sep stats-albumtrack"> · </span><span class="stats-albumtrack">${escHtml(albumTrackText)}</span>`);
    }
  }
  
  // For albums, show artist, date, and track count in the subtitle
  if (badgeType === 'ALBUM') {
    const artistEl = $('album-artist');
    const artist = artistEl.textContent?.trim() || '';
    const subtitleEl = $('album-subtitle');

    // Built as HTML, not a joined text string: the artist segment needs to
    // be the same clickable span as everywhere else an artist name shows,
    // the date/track-count segments stay plain text.
    let subtitleParts = [];
    if (artist) subtitleParts.push(artistsCreditHtml(g_albumArtistsData, artist, g_albumArtistUrl));
    if (g_albumReleaseDate) {
      const dateStr = String(g_albumReleaseDate).split('T')[0];
      if (dateStr) subtitleParts.push(escHtml(dateStr));
    }
    if (trackCount > 0) {
      subtitleParts.push(escHtml(`${trackCount} track${trackCount !== 1 ? 's' : ''}`));
    }

    const subtitleHtml = subtitleParts.join(' · ');
    subtitleEl.innerHTML = subtitleHtml;
    subtitleEl.style.display = subtitleHtml ? '' : 'none';
  }

  
  
  const artistEl = $('album-artist');
  const hasArtist = Boolean(artistEl.textContent && artistEl.textContent.trim());
  $('album-meta').classList.toggle('no-artist', !hasArtist);
  artistEl.style.display = hasArtist ? '' : 'none';
  const trackCountEl = $('album-tracks-count');
  if (trackCountEl) {
    trackCountEl.textContent = `${trackCount} track${trackCount !== 1 ? 's' : ''}`;
  }
  // A playlist opens like Spotify's: cover beside a big title, then one
  // line of owner · tracks · total time · followers, the buttons under it.
  const isPlaylist = badgeType === 'PLAYLIST';
  $('album-card')?.classList.toggle('playlist-mode', isPlaylist);
  const durationEl = $('album-duration');
  if (durationEl) {
    const totalMs = currentTracks.reduce((s, t) => s + (Number(t.duration_ms) || 0), 0);
    durationEl.textContent = isPlaylist && totalMs > 0 ? formatLongDuration(totalMs) : '';
  }
  tidyOwnerRow();
  // For an album the subtitle already reads "<artist> · <date> · <n> tracks";
  // the standalone artist line right under it was the same word again.
  $('album-meta').style.display = badgeType === 'ALBUM' ? 'none' : '';

  // Technical sheet (right column of the card). Per-track fields are shared
  // across an album, so the first track stands in for the release; ISRC is
  // genuinely per-track and stays out of an album-level sheet.
  if (badgeType === 'PLAYLIST') {
    // Track count and runtime are on the owner line; the rest of the sheet
    // (label, UPC, ℗) would only describe whichever track came first.
    renderAlbumTech([]);
  } else if (badgeType === 'ALBUM') {
    const t0 = currentTracks[0] || {};
    const totalMs = currentTracks.reduce((s, t) => s + (Number(t.duration_ms) || 0), 0);
    const released = g_albumReleaseDate
      ? String(g_albumReleaseDate).split('T')[0]
      : (t0.release_date ? String(t0.release_date).split('T')[0] : '');
    // Ordered by how much the fact is worth here, not by how the metadata
    // happens to arrive: copyright is four lines of legal boilerplate and
    // the least actionable thing in the sheet, and leading with it pushed
    // the release date, the track count and the runtime to the bottom of
    // the column. Those go first now; the ℗ line brings up the rear.
    renderAlbumTech([
      ['Released', withRelativeAge(released)],
      ['Tracks', trackCount > 0 ? String(trackCount) : ''],
      ['Total time', formatLongDuration(totalMs)],
      ['Label', t0.publisher || t0.label],
      ['UPC', t0.upc],
      ['Copyright', collapseCopyright(t0.copyright)],
    ]);
  } else if (badgeType !== 'TRACK') {
    // ARTIST / SEARCH — showSingleTrackCard owns the TRACK case.
    renderAlbumTech([]);
  }

  // Also update the tracks table header label
  setPlaycountHeaderLabel(badgeType === 'PLAYLIST' ? 'Album' : 'Playcount');
}

function showSingleTrackCard(t) {
  
  // Duration overlay sul cover
  const coverEl = $('album-cover');
  coverEl.querySelector('.cover-duration')?.remove();
  const dur = formatDuration(t.duration_ms);
  if (dur && dur !== '—') {
    const badge = document.createElement('span');
    badge.className = 'cover-duration';
    badge.textContent = dur;
    coverEl.appendChild(badge);
  }

  // Explicit badge inline nel titolo
  const titleEl = $('album-title');
  titleEl.innerHTML = escHtml(t.title || t.name || '—');
  if (t.explicit) {
    titleEl.innerHTML = escHtml(t.title || t.name || '—') +
      ' <span class="track-explicit-title">E</span>';
  }

  // setAlbumCard() put the quality string into #album-subtitle, but that
  // sits above the artist name — showing it there too would duplicate the
  // quality chip added below (see track-quality-row below), just in a less
  // useful spot. Hidden here, same as before.
  $('album-subtitle').style.display = 'none';

  // The old below-the-title grid is superseded by the technical sheet in the
  // card's right column — same facts, plus ISRC and label, in the space that
  // was empty anyway.
  const section = $('track-meta-section');
  if (section) { section.innerHTML = ''; section.style.display = 'none'; }
  const playcountRaw = t.plays ?? t.playcount ?? t.playCount ?? t.plays_count;
  const playcountVal = playcountRaw != null && String(playcountRaw).trim() && String(playcountRaw) !== '0'
    ? Number(playcountRaw).toLocaleString('en-US')
    : null;

  // Same ordering rationale as the album sheet in updateAlbumMeta(): the
  // facts you actually read first, with the copyright boilerplate last.
  // A single named after itself (every YouTube video: core's
  // tidy_youtube_track) would only repeat the title in big letters.
  const albumName = t.album || t.album_name || t.release || '';
  const sameAsTitle = String(albumName).trim().toLowerCase()
    === String(t.title || t.name || '').trim().toLowerCase();
  renderAlbumTech([
    ['Album', sameAsTitle ? '' : albumName],
    ['Released', withRelativeAge(t.release_date ? String(t.release_date).split('T')[0] : (t.year || ''))],
    ['Plays', playcountVal],
    ['Genre', t.genre],
    ['ISRC', t.isrc],
    ['Label', t.publisher || t.label],
    // Apple Music's credits, as its song page lists them.
    ...(Array.isArray(t.credits) ? t.credits : []).map(group => [
      String(group.title || '').toLowerCase().replace(/(^|\s|&\s)\S/g, c => c.toUpperCase()),
      (group.artists || []).map(a => a.name).filter(Boolean).join(', '),
    ]),
    ['UPC', t.upc],
    ['Copyright', collapseCopyright(t.copyright)],
  ]);

  // Bottoni azione specifici per la track
  const previewUrl = t.preview_url || t.previewUrl || '';
  const extUrl     = t.external_url || t.externalUrl || t.link || '';
  const trackId    = t.id || '';
  // A YouTube song downloads through YouTube only (core/source_services.py):
  // what Qobuz and TIDAL hold of it is beside the point.
  const fromYouTube = isYouTubeLink(currentUrl);
  $('album-actions').innerHTML = `
  <button class="act-btn primary" data-tip="Download" data-onclick="downloadSingle(0)">
    <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="7 10 12 15 17 10"/><line x1="12" y1="15" x2="12" y2="3"/></svg>
    Download
  </button>
  <button class="act-btn secondary ta-preview" data-tip="Play Preview" data-preview-index="0" data-track-id="${trackId}" data-onclick="playPreview(0)">
    <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polygon points="5 3 19 12 5 21 5 3"/></svg>
  </button>
  ${fromYouTube ? '' : `
  <button class="act-btn secondary ta-quality" data-tip="Check Quality" aria-label="Check Qobuz and TIDAL quality" data-track-index="0" data-onclick="checkTrackQuality(0)">
    <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M4 10v4"/><path d="M8 6v12"/><path d="M12 3v18"/><path d="M16 7v10"/><path d="M20 10v4"/></svg>
  </button>`}
  <button class="act-btn secondary ta-lyrics" data-tip="Save Lyrics (.lrc)" data-track-index="0" data-onclick="downloadLyrics(0)">
    <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M9 18V5l12-2v13"/><circle cx="6" cy="18" r="3"/><circle cx="18" cy="16" r="3"/></svg>
  </button>
  <button class="act-btn secondary ta-cover" data-tip="Save Cover (.jpg)" data-track-index="0" data-onclick="downloadCover(0)">
    <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="3" width="18" height="18" rx="2"/><circle cx="8.5" cy="8.5" r="1.5"/><polyline points="21 15 16 10 5 21"/></svg>
  </button>
  ${extUrl ? `
  <button class="act-btn secondary" data-tip="Open in ${escHtml(externalSiteName(extUrl))}" data-onclick="openExternal(0)">
    <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6"/><polyline points="15 3 21 3 21 9"/><line x1="10" y1="14" x2="21" y2="3"/></svg>
  </button>` : ''}
  ${CLI_BUTTON_HTML}
`;

  // The left column (cover + title + artist + actions) is almost always
  // shorter than the right column's technical sheet, leaving the card's
  // lower-left empty. Quality is real, relevant info that was set into
  // #album-subtitle by setAlbumCard() but never shown here (that element
  // sits above the artist name and stays hidden — see above); duration is
  // otherwise only a small overlay on the cover. A quiet chip row under the
  // actions fills the gap with facts about *this* track, not a re-listing
  // of the technical sheet (that already covers ISRC/label/genre/etc).
  let factsRow = document.getElementById('track-quality-row');
  if (!factsRow) {
    factsRow = document.createElement('div');
    factsRow.id = 'track-quality-row';
    factsRow.className = 'track-quality-row';
    $('album-actions').insertAdjacentElement('afterend', factsRow);
  }
  const chips = [];
  if (dur && dur !== '—') chips.push(`<span class="track-quality-chip">${escHtml(dur)}</span>`);
  factsRow.innerHTML = chips.join('') + trackQualityHtml(t);
  factsRow.classList.toggle('hidden', chips.length === 0 && !trackQualities.has(trackQualityKey(t)));
}

function closeAlbumCard() {
  setArtistOverviewMode(false);
  setFetchingState(false);
  stopCurrentPreview();
  $('album-card').classList.add('hidden');
  $('text-search-container')?.classList.add('hidden');
  $('album-subtitle').style.display = '';
  $('track-controls').classList.add('hidden');
  $('track-table-wrap').classList.add('hidden');
  $('recent-wrap').style.display = '';
  $('dl-selected-btn').style.display = 'none';
  stopQualityRun();
  currentTracks  = [];
  queue          = [];
  isDownloading  = false;
  renderQueue();
  setStatus('Ready — paste a link and press Fetch');
  $('fetchBtn').disabled  = false;
  $('urlInput').disabled  = false;
  const metaSection = $('track-meta-section');
  if (metaSection) {
  metaSection.innerHTML = '';
  metaSection.style.display = 'none';
}
  renderAlbumTech([]);
  $('album-cover').querySelector('.cover-duration')?.remove();
  document.getElementById('artist-tabs-section')?.remove();
  loadHistoryAndProfiles();
}

// The site an external link opens, for its button's tooltip: the links are
// no longer all Spotify's.
function externalSiteName(url) {
  if (isYouTubeLink(url)) return 'YouTube';
  let host = '';
  try { host = new URL(String(url || '')).hostname.toLowerCase(); } catch (e) { return 'Spotify'; }
  const sites = [['tidal.com', 'TIDAL'], ['music.apple.com', 'Apple Music'], ['qobuz.com', 'Qobuz'],
    ['deezer.com', 'Deezer'], ['soundcloud.com', 'SoundCloud'], ['amazon.', 'Amazon Music']];
  const hit = sites.find(([d]) => host === d || host.endsWith('.' + d) || (d.endsWith('.') && host.includes(d)));
  return hit ? hit[1] : 'Spotify';
}

// ── Album card: the technical sheet ─────────────────────────────────────────
// Fills the column on the right of #album-card. `rows` is [[key, value], …];
// a row whose value is empty or "—" is dropped, and an empty result hides
// the whole column so artist pages (which have none of this) don't show an
// empty rule. Values are plain text — an ISRC belongs in a box you can
// select from, not behind a link.
function renderAlbumTech(rows) {
  const el = $('album-tech');
  if (!el) return;
  const clean = (rows || []).filter(r => {
    const v = r && r[1] != null ? String(r[1]).trim() : '';
    // "Unknown" is the backend's stand-in for a field nobody filled in
    // (a YouTube video has no album), not a fact worth a row.
    return v && v !== '—' && v !== 'Unknown';
  });
  el.innerHTML = clean.map(([k, v]) => {
    const val = String(v);
    const barcode = k === 'UPC' ? retailBarcodeSvg(val) : '';
    if (barcode) {
      return `<div class="tech-row"><div class="tech-k">${escHtml(k)}</div>` +
        `<button type="button" class="tech-barcode" data-copy="${escHtml(val)}" ` +
        `title="Click to copy ${escHtml(val)}" aria-label="UPC ${escHtml(val)}, click to copy">` +
        `${barcode}<span class="tech-barcode-num">${escHtml(val)}</span></button></div>`;
    }
    // The ℗/© line is the one long value: it gets the sheet's full width.
    const wide = /copyright|℗|©/i.test(k) ? ' wide' : '';
    return `<div class="tech-row${wide}"><div class="tech-k">${escHtml(k)}</div>` +
      `<div class="tech-v" title="${escHtml(val)}">${escHtml(val)}</div></div>`;
  }).join('');
  el.classList.toggle('hidden', clean.length === 0);
}

// Clicking a rendered barcode copies the number it encodes.
document.addEventListener('click', (e) => {
  const btn = e.target.closest?.('.tech-barcode');
  if (!btn) return;
  const text = btn.dataset.copy || '';
  if (navigator.clipboard?.writeText) {
    navigator.clipboard.writeText(text).then(
      () => toastMgr.success('UPC copied'),
      () => toastMgr.warning('Could not copy the UPC'));
  }
});

// UPC-A (12 digits) / EAN-13 (13 digits) as an inline SVG, like the mobile
// app's metadata screen. Anything that is not a valid retail code (wrong
// length, bad check digit) returns '' and the caller shows plain text.
const _EAN_L = ['0001101','0011001','0010011','0111101','0100011','0110001','0101111','0111011','0110111','0001011'];
const _EAN_G = ['0100111','0110011','0011011','0100001','0011101','0111001','0000101','0010001','0001001','0010111'];
const _EAN_R = ['1110010','1100110','1101100','1000010','1011100','1001110','1010000','1000100','1001000','1110100'];
const _EAN_PARITY = ['LLLLLL','LLGLGG','LLGGLG','LLGGGL','LGLLGG','LGGLLG','LGGGLL','LGLGLG','LGLGGL','LGGLGL'];

function retailBarcodeSvg(value) {
  const digits = String(value || '').replace(/[\s-]/g, '');
  if (!/^\d{12,13}$/.test(digits)) return '';
  const ean = digits.length === 12 ? '0' + digits : digits;
  const d = [...ean].map(Number);
  const sum = d.slice(0, 12).reduce((a, n, i) => a + n * (i % 2 ? 3 : 1), 0);
  if ((10 - (sum % 10)) % 10 !== d[12]) return '';
  const parity = _EAN_PARITY[d[0]];
  let modules = '101';
  for (let i = 0; i < 6; i++) modules += (parity[i] === 'L' ? _EAN_L : _EAN_G)[d[i + 1]];
  modules += '01010';
  for (let i = 7; i < 13; i++) modules += _EAN_R[d[i]];
  modules += '101';
  const quiet = 9;
  let path = '';
  for (let i = 0; i < modules.length; ) {
    if (modules[i] !== '1') { i++; continue; }
    let j = i;
    while (modules[j] === '1') j++;
    path += `M${quiet + i} 0h${j - i}v1h-${j - i}z`;
    i = j;
  }
  return `<svg class="tech-barcode-svg" viewBox="0 0 ${modules.length + quiet * 2} 1" ` +
    `preserveAspectRatio="none" aria-hidden="true"><path d="${path}"/></svg>`;
}

const ARTIST_DL_SVG = '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="7 10 12 15 17 10"/><line x1="12" y1="15" x2="12" y2="3"/></svg>';

function downloadTrackIndices(indices) {
  addToQueue(indices);
  startDownloadQueue();
  $('queue-drawer').classList.add('open');
}

// "Latest Release" beside "Top Songs", above the artist's tabs: the newest
// album (by release date) and the five most played tracks.
function artistHighlightsEl(tracks, albumMap) {
  const albums = [...albumMap.values()];
  const dateOf = a => {
    const t = tracks[a.indices[0]] || {};
    return String(t.release_date || a.year || '').split('T')[0];
  };
  const latest = albums.slice().sort((x, y) => dateOf(y).localeCompare(dateOf(x)))[0];
  const plays = t => Number(t.plays ?? t.playcount ?? t.playCount ?? t.plays_count ?? 0) || 0;
  // The same song on several releases (single, album, deluxe) shows once.
  const seenTitles = new Set();
  // Apple Music sends its own Top Songs order (top_rank) and no play
  // counts; Spotify sends play counts.
  const ranked = tracks.some(t => Number(t.top_rank) > 0);
  const top = tracks.map((t, i) => ({ t, i }))
    .filter(x => (ranked ? Number(x.t.top_rank) > 0 : plays(x.t) > 0))
    .sort((x, y) => (ranked ? Number(x.t.top_rank) - Number(y.t.top_rank) : plays(y.t) - plays(x.t)))
    .filter(({ t }) => {
      const k = String(t.title || t.name || '').toLowerCase().replace(/\s+/g, ' ').trim();
      if (seenTitles.has(k)) return false;
      seenTitles.add(k);
      return true;
    }).slice(0, 5);
  if (!latest && !top.length) return null;

  const wrap = document.createElement('div');
  wrap.className = 'artist-highlights';

  if (latest) {
    const sec = document.createElement('section');
    sec.className = 'ah-sec';
    const cover = httpUrlOrNull(artSized(latest.cover, 220));
    const date = dateOf(latest);
    sec.innerHTML = `<h3 class="ah-title">Latest Release</h3>
      <div class="ah-latest" title="${escHtml(latest.name)}">
        <div class="ah-latest-cover">${cover ? `<img src="${escHtml(cover)}" alt="" loading="lazy">` : '🎵'}</div>
        <div class="ah-latest-info">
          ${date ? `<span class="ah-muted">${escHtml(date)}</span>` : ''}
          <span class="ah-latest-name">${escHtml(latest.name)}</span>
          <span class="ah-muted">${latest.indices.length} track${latest.indices.length !== 1 ? 's' : ''}</span>
          <button type="button" class="ah-dl" title="Download this release" aria-label="Download ${escHtml(latest.name)}">${ARTIST_DL_SVG}</button>
        </div>
      </div>`;
    const card = sec.querySelector('.ah-latest');
    makeActivatable(card);
    card.onclick = () => {
      if (latest.url) { goToUrl(latest.url); return; }
      switchArtistTab('tracks');
      selectOnlyTracks(latest.indices);
    };
    sec.querySelector('.ah-dl').onclick = e => { e.stopPropagation(); downloadTrackIndices(latest.indices); };
    wrap.appendChild(sec);
  }

  if (top.length) {
    const sec = document.createElement('section');
    sec.className = 'ah-sec';
    sec.innerHTML = `<h3 class="ah-title">Top Songs</h3><div class="ah-top" role="list"></div>`;
    const list = sec.querySelector('.ah-top');
    top.forEach(({ t, i }) => {
      const row = document.createElement('div');
      row.className = 'ah-top-row';
      row.setAttribute('role', 'listitem');
      const cover = httpUrlOrNull(artSized(t.cover_url || t.cover || t.image, 96));
      row.innerHTML = `
        <div class="ah-top-cover">${cover ? `<img src="${escHtml(cover)}" alt="" loading="lazy">` : ''}</div>
        <div class="ah-top-info">
          <span class="ah-top-name">${escHtml(t.title || t.name || '—')}</span>
          <span class="ah-muted">${escHtml(plays(t) > 0 ? (t.artists || t.artist || '') : [t.album, String(t.release_date || '').slice(0, 4)].filter(Boolean).join(' · '))}</span>
        </div>
        <span class="ah-muted ah-num">${plays(t) > 0 ? plays(t).toLocaleString('en-US') : ''}</span>
        <button type="button" class="ah-dl" title="Download" aria-label="Download ${escHtml(t.title || t.name || '')}">${ARTIST_DL_SVG}</button>`;
      row.querySelector('.ah-dl').onclick = () => downloadTrackIndices([i]);
      list.appendChild(row);
    });
    wrap.appendChild(sec);
  }
  return wrap;
}

// "About", under Latest Release / Top Songs: the artist's picture with the
// world rank, listeners and biography over it. The hero above keeps only the
// name and the download controls, the way Spotify lays out an artist page.
//
// Called from setAlbumCard (metadata) and injectArtistTabs (tracks): the two
// arrive on separate callbacks in either order, so whichever comes second
// is the one that actually draws it.
let g_artistAbout = null;
function renderArtistAbout() {
  const host = document.getElementById('artist-tabs-section');
  document.getElementById('artist-about')?.remove();
  const a = g_artistAbout;
  if (!host || !a) return;
  const num = v => (v === 0 || v) && Number.isFinite(Number(v)) && Number(v) > 0 ? Number(v) : 0;
  const listeners = num(a.listeners), followers = num(a.followers), rank = num(a.rank);
  const albums = new Set(currentTracks.map(t => t.album_url || t.album || t.album_name || t.release).filter(Boolean)).size;
  const tracks = currentTracks.length;
  const facts = [];
  if (followers) facts.push(`${followers.toLocaleString('en-US')} followers`);
  if (albums) facts.push(`${albums} album${albums !== 1 ? 's' : ''}`);
  if (tracks) facts.push(`${tracks} track${tracks !== 1 ? 's' : ''}`);
  if (!listeners && !rank && !a.bio && !facts.length) return;

  const sec = document.createElement('section');
  sec.id = 'artist-about';
  sec.className = 'artist-about';
  const img = httpUrlOrNull(artSized(a.avatar, 1000));
  sec.innerHTML = `<h3 class="ah-title">About</h3>
    <div class="about-card${img ? '' : ' no-photo'}">
      ${img ? `<img class="about-photo" src="${escHtml(img)}" alt="" loading="lazy">` : ''}
      ${rank ? `<div class="about-rank"><strong>#${rank}</strong><span>in the world</span></div>` : ''}
      <div class="about-text">
        ${listeners ? `<p class="about-listeners">${listeners.toLocaleString('en-US')} monthly listeners</p>` : ''}
        ${facts.length ? `<p class="about-facts">${facts.map(escHtml).join(' · ')}</p>` : ''}
        <p class="about-bio"></p>
        <button type="button" class="about-more" hidden aria-expanded="false">See more…</button>
      </div>
    </div>`;
  // textContent: the bio is remote text (see setAlbumCard).
  const bio = sec.querySelector('.about-bio');
  // Providers send it with HTML entities left in ("World&#39;s"); decoded
  // through an inert document, then set as text.
  bio.textContent = a.bio.includes('&')
    ? (new DOMParser().parseFromString(a.bio, 'text/html').documentElement.textContent || a.bio)
    : a.bio;
  if (!a.bio) bio.remove();
  const more = sec.querySelector('.about-more');
  more.onclick = () => {
    const open = sec.classList.toggle('expanded');
    more.textContent = open ? 'See less' : 'See more…';
    more.setAttribute('aria-expanded', String(open));
  };
  // At the foot of the Spotify-style overview when there is one, otherwise
  // after the highlights, ahead of the Albums/Tracks tabs.
  const overview = host.querySelector('#artist-overview');
  const highlights = host.querySelector('.artist-highlights');
  if (overview) overview.appendChild(sec);
  else if (highlights) highlights.after(sec);
  else host.prepend(sec);
  if (a.bio) requestAnimationFrame(() => {
    more.hidden = !(bio.scrollHeight > bio.clientHeight + 1);
  });
}

// ── Artist page overview ─────────────────────────────────────────────────
// A Spotify artist link opens like Spotify's own page: Popular, the
// artist's pick, Discography, the playlists that feature the artist, Fans
// also like, Appears on and About (core/artist_overview.py sends the data).
// The full track list — what selection and Download All work on — sits
// behind Discography's "Show all", with a way back.
//
// Anything that can be opened opens in Mornye, like pasting its link; the
// round button on a release's cover downloads it straight away, but only
// for releases whose tracks are in this artist's list.
let g_artistOverviewToken = 0;

function artistCardEl(item, { round = false, sub = '', albumMap = null } = {}) {
  const card = document.createElement('div');
  card.className = 'ao-card' + (round ? ' round' : '');
  card.setAttribute('role', 'listitem');
  const img = httpUrlOrNull(artSized(round ? item.avatar : item.cover, 240));
  const album = albumMap && item.url ? albumMap.get(item.url) : null;
  card.innerHTML = `
    <div class="ao-card-img">${img ? `<img src="${escHtml(img)}" alt="" loading="lazy">` : '<span aria-hidden="true">🎵</span>'}
      ${album ? `<button type="button" class="ao-card-dl" title="Download" aria-label="Download ${escHtml(item.name)}">${ARTIST_DL_SVG}</button>` : ''}
    </div>
    <span class="ao-card-name" title="${escHtml(item.name)}">${escHtml(item.name || '—')}</span>
    ${sub ? `<span class="ao-card-sub">${escHtml(sub)}</span>` : ''}`;
  if (item.url) {
    makeActivatable(card);
    card.onclick = () => goToUrl(item.url);
  }
  if (album) card.querySelector('.ao-card-dl').onclick = e => { e.stopPropagation(); downloadTrackIndices(album.indices); };
  return card;
}

function artistShelfEl(title, items, opts = {}) {
  if (!items?.length) return null;
  const sec = document.createElement('section');
  sec.className = 'ao-sec';
  sec.innerHTML = `<div class="ao-head"><h3 class="ah-title">${escHtml(title)}</h3>
      <button type="button" class="ao-showall" aria-expanded="false">Show all</button></div>
    <div class="ao-row" role="list"></div>`;
  const row = sec.querySelector('.ao-row');
  items.forEach(it => row.appendChild(artistCardEl(it, { ...opts, sub: opts.subOf ? opts.subOf(it) : '' })));
  // "Show all" lays the shelf out as a grid of every card; the row itself
  // scrolls sideways with no scrollbar (trackpad / touch).
  const all = sec.querySelector('.ao-showall');
  all.onclick = () => {
    const open = sec.classList.toggle('show-all');
    all.textContent = open ? 'Show less' : 'Show all';
    all.setAttribute('aria-expanded', String(open));
    if (!open) sec.scrollIntoView({ block: 'nearest' });
  };
  return sec;
}

const RELEASE_KIND = { album: 'Album', single: 'Single', ep: 'EP', compilation: 'Compilation' };
const releaseSub = r => [r.year, RELEASE_KIND[r.type] || ''].filter(Boolean).join(' · ');

function artistPopularEl(top, tracks) {
  if (!top.length) return null;
  // By Spotify id first; a hit Spotify credits to another release of the
  // same song (a single vs. the album) falls back to its title.
  const byId = new Map(tracks.map((t, i) => [t.id, i]));
  const key = v => String(v || '').toLowerCase().replace(/\s+/g, ' ').trim();
  const byTitle = new Map();
  tracks.forEach((t, i) => { const k = key(t.title || t.name); if (k && !byTitle.has(k)) byTitle.set(k, i); });
  const sec = document.createElement('section');
  sec.className = 'ao-sec ao-popular';
  sec.innerHTML = `<h3 class="ah-title">Popular</h3><div class="ao-pop" role="list"></div>
    ${top.length > 5 ? '<button type="button" class="ao-more" aria-expanded="false">Show more</button>' : ''}`;
  const list = sec.querySelector('.ao-pop');
  top.forEach((t, n) => {
    const idx = byId.has(t.id) ? byId.get(t.id) : byTitle.get(key(t.name));
    const row = document.createElement('div');
    row.className = 'ao-pop-row' + (n >= 5 ? ' extra' : '');
    row.setAttribute('role', 'listitem');
    const cover = httpUrlOrNull(t.cover);
    row.innerHTML = `
      <span class="ao-pop-n">${n + 1}</span>
      <div class="ah-top-cover">${cover ? `<img src="${escHtml(cover)}" alt="" loading="lazy">` : ''}</div>
      <div class="ah-top-info">
        <span class="ah-top-name">${escHtml(t.name)}</span>
        <span class="ah-muted">${t.explicit ? '<span class="ao-explicit" title="Explicit">E</span> ' : ''}${escHtml((t.artists || []).join(', '))}</span>
      </div>
      <span class="ah-muted ah-num ao-pop-plays">${t.plays ? t.plays.toLocaleString('en-US') : ''}</span>
      <span class="ah-muted ah-num">${t.duration_ms ? formatDuration(t.duration_ms) : ''}</span>
      ${idx !== undefined || t.url ? `<button type="button" class="ah-dl" title="Download" aria-label="Download ${escHtml(t.name)}">${ARTIST_DL_SVG}</button>` : '<span></span>'}`;
    const dl = row.querySelector('.ah-dl');
    if (idx !== undefined) dl.onclick = e => { e.stopPropagation(); downloadTrackIndices([idx]); };
    // A song from someone else's record (a feature) is not in this artist's
    // list: fetched from its own link and queued as a list of its own.
    else if (dl) dl.onclick = e => { e.stopPropagation(); downloadTrackLink(t, dl); };
    if (t.url) {
      const name = row.querySelector('.ah-top-name');
      name.classList.add('ao-link');
      makeActivatable(name, 'link');
      name.onclick = () => goToUrl(t.url);
    }
    list.appendChild(row);
  });
  const more = sec.querySelector('.ao-more');
  if (more) more.onclick = () => {
    const open = sec.classList.toggle('expanded');
    more.textContent = open ? 'Show less' : 'Show more';
    more.setAttribute('aria-expanded', String(open));
  };
  return sec;
}

// Queue one track by its link (load_track_for_queue keeps it backend-side as
// a one-track list), then start the Queue the same way a row's button does.
async function downloadTrackLink(t, btn) {
  if (btn?.classList.contains('ta-loading')) return;
  const already = queue.find(q => q.spotify_id === t.id && q.source === t.url && !['error', 'skipped'].includes(q.status));
  if (already) { showToast(`"${t.name}" is already in the Queue`, 'info'); return; }
  setTaBtnState(btn, 'loading');
  let res = null;
  try { res = await window.pywebview.api.load_track_for_queue(t.url); } catch (e) { res = null; }
  if (!res || res.status !== 'ok') {
    setTaBtnState(btn, 'error');
    resetTaBtnAfter(btn, 2000);
    showToast(`Could not load "${t.name}"${res?.error ? `: ${res.error}` : ''}`, 'error');
    return;
  }
  const tr = res.track || {};
  queue.push({
    id: tr.id || t.id || t.url,
    spotify_id: tr.id || t.id || t.url,
    source: t.url,
    list: res.list_id,
    index: 0,
    title: tr.title || t.name,
    artist: tr.artist || (t.artists || []).join(', '),
    album: tr.album || '',
    status: 'waiting',
    progress: 0,
    file_path: '',
    file_size_mb: 0,
  });
  renderQueue();
  const emptyMsg = $('queue-empty');
  if (emptyMsg) emptyMsg.style.display = 'none';
  setTaBtnState(btn, 'success');
  resetTaBtnAfter(btn, 1500);
  startDownloadQueue();
  $('queue-drawer')?.classList.add('open');
}

function artistPickEl(pick) {
  if (!pick?.url) return null;
  const sec = document.createElement('section');
  sec.className = 'ao-sec ao-pick';
  const cover = httpUrlOrNull(pick.cover);
  sec.innerHTML = `<h3 class="ah-title">Artist pick</h3>
    <div class="ao-pick-card">
      <div class="ao-pick-cover">${cover ? `<img src="${escHtml(cover)}" alt="" loading="lazy">` : ''}</div>
      <div class="ao-pick-info">
        ${pick.comment ? `<span class="ao-pick-note">${escHtml(pick.comment)}</span>` : ''}
        <span class="ah-latest-name">${escHtml(pick.name)}</span>
        <span class="ah-muted">${escHtml(RELEASE_KIND[pick.type] || (pick.type === 'playlist' ? 'Playlist' : ''))}</span>
      </div>
    </div>`;
  const card = sec.querySelector('.ao-pick-card');
  makeActivatable(card);
  card.onclick = () => goToUrl(pick.url);
  return sec;
}

function artistDiscographyEl(disc, albumMap, onShowAll) {
  const groups = [
    ['popular', 'Popular releases'],
    ['albums', 'Albums'],
    ['singles', 'Singles and EPs'],
    ['compilations', 'Compilations'],
  ].filter(([k]) => disc?.[k]?.length);
  if (!groups.length) return null;
  const sec = document.createElement('section');
  sec.className = 'ao-sec';
  sec.innerHTML = `<div class="ao-head"><h3 class="ah-title">Discography</h3>
      <button type="button" class="ao-showall">Show all</button></div>
    <div class="ao-chips" role="group" aria-label="Release type"></div>
    <div class="ao-row" role="list"></div>`;
  const chips = sec.querySelector('.ao-chips');
  const row = sec.querySelector('.ao-row');
  const show = key => {
    chips.querySelectorAll('button').forEach(b => b.setAttribute('aria-pressed', String(b.dataset.k === key)));
    row.textContent = '';
    row.scrollLeft = 0;
    disc[key].forEach(r => row.appendChild(artistCardEl(r, { albumMap, sub: releaseSub(r) })));
  };
  groups.forEach(([k, label]) => {
    const b = document.createElement('button');
    b.type = 'button';
    b.className = 'ao-chip';
    b.dataset.k = k;
    b.textContent = label;
    b.onclick = () => show(k);
    chips.appendChild(b);
  });
  sec.querySelector('.ao-showall').onclick = onShowAll;
  show(groups[0][0]);
  return sec;
}

function setArtistOverviewMode(on) {
  document.querySelector('.list-container')?.classList.toggle('artist-overview-mode', !!on);
}

async function loadArtistOverview(host, tracks, albumMap) {
  const token = ++g_artistOverviewToken;
  const url = currentUrl;
  let data = null;
  if (window.pywebview?.api?.get_artist_overview && /spotify(\.com\/(intl-[a-z-]+\/)?artist\/|:artist:)/i.test(url)) {
    try { data = await window.pywebview.api.get_artist_overview(url); } catch (e) { data = null; }
  }
  if (token !== g_artistOverviewToken || !host.isConnected) return; // another artist opened meanwhile
  host.querySelector('#artist-overview')?.remove();
  if (!data || data.status !== 'ok') {
    // No overview (another provider, or Spotify refused): the earlier
    // layout — highlights over the full list — rather than an empty page.
    setArtistOverviewMode(false);
    const highlights = artistHighlightsEl(tracks, albumMap);
    if (highlights) host.prepend(highlights);
    renderArtistAbout();
    return;
  }
  const byUrl = new Map([...albumMap.values()].filter(a => a.url).map(a => [a.url, a]));
  const ov = document.createElement('div');
  ov.id = 'artist-overview';
  const top = document.createElement('div');
  top.className = 'ao-top';
  const pop = artistPopularEl(data.top_tracks || [], tracks);
  const pick = artistPickEl(data.pick);
  if (pop) top.appendChild(pop);
  if (pick) top.appendChild(pick);
  if (top.childElementCount) ov.appendChild(top);
  const name = g_artistAbout?.name || 'the artist';
  const showAll = () => {
    setArtistOverviewMode(false);
    switchArtistTab('albums');
    host.querySelector('.artist-tabs-bar')?.scrollIntoView({ behavior: scrollBehavior(), block: 'start' });
  };
  const playlistSub = p => p.owner ? `By ${p.owner}` : '';
  [
    artistDiscographyEl(data.discography, byUrl, showAll),
    artistShelfEl(`Featuring ${name}`, data.featuring, { subOf: p => p.description || playlistSub(p) }),
    artistShelfEl('Artist playlists', data.playlists, { subOf: playlistSub }),
    artistShelfEl('Discovered on', data.discovered_on, { subOf: p => p.description || playlistSub(p) }),
    artistShelfEl('Fans also like', data.related_artists, { round: true, subOf: () => 'Artist' }),
    artistShelfEl('Appears on', data.appears_on, { albumMap: byUrl, subOf: r => [r.year, (r.artists || []).join(', ')].filter(Boolean).join(' · ') }),
  ].forEach(el => el && ov.appendChild(el));
  host.prepend(ov);
  setArtistOverviewMode(true);
  renderArtistAbout();
}

// The artist's releases in a music app's order: their own albums, their
// singles and EPs (Apple marks singles; three tracks or fewer, or "Single"
// / "EP" in the title, count too), then other artists' releases they appear
// on. Empty groups are left out.
function artistAlbumGroups(albumMap) {
  const artist = String(g_artistAbout?.name || '').trim().toLowerCase();
  const newest = list => list.sort((x, y) => String(y.date || y.year).localeCompare(String(x.date || x.year)));
  const groups = { albums: [], singles: [], appears: [] };
  albumMap.forEach(album => {
    const owner = album.albumArtist.toLowerCase();
    if (artist && owner && !owner.includes(artist)) groups.appears.push(album);
    else if (album.type === 'single' || /(?:^|[\s(\[-])(single|ep)(?:$|[\s)\]])/i.test(album.name)
      || (album.type !== 'album' && album.indices.length <= 3)) groups.singles.push(album);
    else groups.albums.push(album);
  });
  return [
    { title: 'Albums', albums: newest(groups.albums) },
    { title: 'Singles & EPs', albums: newest(groups.singles) },
    { title: 'Appears On', albums: newest(groups.appears) },
  ].filter(g => g.albums.length);
}

function injectArtistTabs(tracks) {
  document.getElementById('artist-tabs-section')?.remove();

  // Raggruppa per album
  const albumMap = new Map();
  tracks.forEach((t, idx) => {
    // Keyed on the album's own URL when the backend resolved one: two
    // different albums can share a name (a re-release, a deluxe edition),
    // and grouping those together put one cover on someone else's tracks.
    const name = t.album || t.album_name || t.release || '—';
    const key = t.album_url || name;
    if (!albumMap.has(key)) {
      albumMap.set(key, {
        name,
        url: t.album_url || '',
        cover: t.cover_url || t.cover || t.image || '',
        year: t.release_date ? String(t.release_date).split('T')[0].substring(0, 4) : (t.year || ''),
        date: String(t.release_date || '').split('T')[0],
        type: String(t.album_type || '').toLowerCase(),
        albumArtist: String(t.album_artist || ''),
        explicit: false,
        indices: []
      });
    }
    const entry = albumMap.get(key);
    entry.indices.push(idx);
    // Apple lists the clean and explicit editions as two albums with the
    // same name and cover; as on its site, one explicit track marks the album.
    if (t.explicit) entry.explicit = true;
  });

  const section = document.createElement('div');
  section.id = 'artist-tabs-section';
  // The overview (or, failing that, the highlights) is put in by
  // loadArtistOverview once it arrives.

  // ── Tab bar ──
  const tabBar = document.createElement('div');
  tabBar.className = 'artist-tabs-bar';
  [
    { id: 'albums',  label: `Albums · ${albumMap.size}` },
    { id: 'tracks',  label: `All Tracks · ${tracks.length}` },
    { id: 'gallery', label: 'Gallery' },
  ].forEach((tab, i) => {
    const btn = document.createElement('button');
    btn.className = 'artist-tab' + (i === 1 ? ' active' : '');
    btn.id = `artist-tab-${tab.id}-btn`;
    btn.textContent = tab.label;
    btn.onclick = () => switchArtistTab(tab.id);
    tabBar.appendChild(btn);
  });
  const back = document.createElement('button');
  back.type = 'button';
  back.className = 'artist-tab ao-back';
  back.textContent = '← Overview';
  back.onclick = () => {
    setArtistOverviewMode(true);
    $('artist-overview')?.scrollIntoView({ behavior: scrollBehavior(), block: 'start' });
  };
  tabBar.prepend(back);
  section.appendChild(tabBar);

  // ── Albums Panel ──
  const albumsPanel = document.createElement('div');
  albumsPanel.id = 'artist-panel-albums';
  albumsPanel.className = 'artist-albums-grid';
  albumsPanel.style.display = 'none';
  // As a music app's artist page: Albums, then Singles & EPs, then the
  // releases of others it appears on, each newest first under its title.
  artistAlbumGroups(albumMap).forEach(group => {
    const head = document.createElement('h3');
    head.className = 'aac-group';
    head.textContent = group.title;
    albumsPanel.appendChild(head);
    group.albums.forEach(album => {
    const card = document.createElement('div');
    card.className = 'artist-album-card';
    makeActivatable(card);
    // A card-sized copy, not the 3000px original (artSized).
    const coverHtml = album.cover
      ? `<img src="${escHtml(artSized(album.cover, 240))}" alt="cover" loading="lazy" decoding="async" data-onerror="this.parentElement.innerHTML='🎵'">`
      : '🎵';
    card.innerHTML = `
      <div class="aac-cover">${coverHtml}
        <button class="aac-dl" title="Download this album" aria-label="Download this album">
          <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="7 10 12 15 17 10"/><line x1="12" y1="15" x2="12" y2="3"/></svg>
        </button>
      </div>
      <div class="aac-body">
        <div class="aac-name" title="${escHtml(album.name)}${album.explicit ? ' (Explicit)' : ''}">${album.explicit ? '<span class="explicit-badge" aria-label="Explicit">E</span> ' : ''}${escHtml(album.name)}</div>
        <div class="aac-meta">${album.year ? album.year + ' · ' : ''}${album.indices.length} track${album.indices.length !== 1 ? 's' : ''}</div>
      </div>`;

    // Clicking the card *opens* the album — the same view you would get by
    // pasting its link. It used to queue every track and start downloading
    // immediately, which is a surprising amount to set in motion for one
    // click on a picture, and left no way to simply look at an album.
    // Downloading is still one click, on the button on the cover.
    const openAlbum = () => {
      if (album.url) { goToUrl(album.url); return; }
      // No album URL from this provider: fall back to selecting the album's
      // tracks in the list below, which is at least non-destructive.
      switchArtistTab('tracks');
      selectOnlyTracks(album.indices);
    };
    card.onclick = openAlbum;
    card.querySelector('.aac-dl').onclick = (e) => {
      e.stopPropagation();
      addToQueue(album.indices);
      startDownloadQueue();
      $('queue-drawer').classList.add('open');
    };
    albumsPanel.appendChild(card);
    });
  });
  section.appendChild(albumsPanel);

  // ── Gallery Panel ──
  const galleryPanel = document.createElement('div');
  galleryPanel.id = 'artist-panel-gallery';
  galleryPanel.className = 'artist-gallery-grid';
  galleryPanel.style.display = 'none';
  galleryPanel.innerHTML = `<div class="artist-gallery-empty">⏳ Loading gallery…</div>`;
  section.appendChild(galleryPanel);

  // Insert before track-controls
  const listContainer = document.querySelector('.list-container');
  listContainer.insertBefore(section, $('track-controls'));
  // Spotify links start on the overview; the list shows once it is asked for.
  const spotifyArtist = /spotify(\.com\/(intl-[a-z-]+\/)?artist\/|:artist:)/i.test(currentUrl);
  setArtistOverviewMode(spotifyArtist);
  if (spotifyArtist) {
    const loading = document.createElement('div');
    loading.id = 'artist-overview';
    loading.className = 'ao-loading';
    loading.textContent = 'Loading the artist page…';
    section.prepend(loading);
  }
  renderArtistAbout();
  loadArtistOverview(section, tracks, albumMap);

  // Load gallery in background
  loadArtistGallery(galleryPanel);
}

async function loadArtistGallery(panel) {
  try {
    // Prova API Python se disponibile
    if (window.pywebview?.api?.get_artist_images) {
      const images = await window.pywebview.api.get_artist_images(currentUrl);
      if (images?.length) {
        panel.innerHTML = images.map(url =>
          `<img class="artist-gallery-img" src="${escHtml(url)}" alt="Artist photo" loading="lazy" data-onerror="this.remove()">`
        ).join('');
        return;
      }
    }
  } catch(e) {}

  // Fallback: cover degli album come gallery
  const covers = [...new Set(currentTracks.map(t => t.cover_url || t.cover || t.image).filter(Boolean))];
  if (covers.length) {
    panel.innerHTML = covers.map(url =>
      `<img class="artist-gallery-img" src="${escHtml(url)}" alt="Cover" loading="lazy" data-onerror="this.remove()">`
    ).join('');
  } else {
    panel.innerHTML = `<div class="artist-gallery-empty">🖼 No gallery images available.</div>`;
  }
}

// The tab picked on this artist's page, kept while the same page re-renders
// (a sort, another page of tracks); a new artist opens on Albums.
let artistTabChoice = { url: '', tab: 'albums' };
function switchArtistTab(tabName) {
  artistTabChoice = { url: currentUrl, tab: tabName };
  document.querySelectorAll('.artist-tab').forEach(b => b.classList.remove('active'));
  $(`artist-tab-${tabName}-btn`)?.classList.add('active');

  const albumsPanel   = $('artist-panel-albums');
  const galleryPanel  = $('artist-panel-gallery');
  const trackControls = $('track-controls');
  const trackTable    = $('track-table-wrap');

  if (albumsPanel)  albumsPanel.style.display  = tabName === 'albums'  ? 'grid' : 'none';
  if (galleryPanel) galleryPanel.style.display  = tabName === 'gallery' ? 'grid' : 'none';

  if (tabName === 'tracks') {
    trackControls?.classList.remove('hidden');
    trackTable?.classList.remove('hidden');
  } else {
    trackControls?.classList.add('hidden');
    trackTable?.classList.add('hidden');
  }
}

// ── Track rendering ───────────────────────────────────────────────────────────
function renderTracks(tracks, page = 1) {
  stopCurrentPreview();
  
  // Save original order so it can be restored later
  tracks.forEach((t, idx) => {
    if (t._originalIndex === undefined) {
      t._originalIndex = idx;
    }
  });

  currentTracks = tracks;
  currentPage = page;
  
  // Calculate pagination
  const totalPages = Math.ceil(tracks.length / TRACKS_PER_PAGE);
  const startIdx = (currentPage - 1) * TRACKS_PER_PAGE;
  const endIdx = startIdx + TRACKS_PER_PAGE;
  const pageTrackS = tracks.slice(startIdx, endIdx);
  
  const container = $('track-rows');
  // Keep the table's height while it refills, so a re-sort or page change
  // doesn't collapse the page under the scroll position.
  if (container.offsetHeight) container.style.minHeight = container.offsetHeight + 'px';
  container.innerHTML = '';
  const header = document.querySelector('.track-table-header');
  if (header) header.style.display = '';
  const renderToken = ++trackRenderToken;
  const batchSize = 40;
  let index = 0;
  // A re-sort redraws one page in a blink: the "Rendering…" line would
  // only push the table down and pull it back up under the pointer.
  const quietRender = !!g_sortAnchor;
  setTrackRenderStatus(`Rendering 0/${pageTrackS.length} tracks…`, pageTrackS.length > 0 && !quietRender);

  // Detect if current view is a playlist so we can show album instead of playcount
  const searchMode = $('searchMode')?.value === 'search';
  const url = (currentUrl || '').toLowerCase();
  const isPlaylist = url && (url.includes('/playlist/') || url.includes('/playlists/') || (url.includes('list=') && !url.includes('olak5uy_')));
  setPlaycountHeaderLabel(isPlaylist ? 'Album' : 'Playcount');

  const renderBatch = () => {
    if (renderToken !== trackRenderToken) return;
    const fragment = document.createDocumentFragment();
    const end = Math.min(index + batchSize, pageTrackS.length);

    for (; index < end; index += 1) {
      const t = pageTrackS[index];
      const globalIndex = startIdx + index; // For compatibility with global indices
      const row = document.createElement('div');
      row.className = 'track-row';
      row.id = `track-row-${globalIndex}`;
      // Same identity addToQueue() uses for a queue item's spotify_id — lets
      // syncTrackRowsWithQueue() find this row even after a re-sort changes
      // which #track-row-N id it currently holds.
      if (t.id || t.external_url) row.dataset.spotifyId = t.id || t.external_url;

      const explicit = t.explicit ? `<span class="explicit-badge">E</span>` : '';
      const coverUrl = t.cover_url || t.cover || t.image || '';
      let thumb;
      if (coverUrl) {
        // AGGIUNTO data-url QUI SOTTO
        const shown = artSized(coverUrl, 96);
        thumb = `<div class="tr-thumb" data-url="${escHtml(coverUrl)}" style="background-image:url('${encodeURI(shown)}')">
                   <img src="${escHtml(shown)}" alt="cover" loading="lazy" decoding="async" data-onerror="this.parentElement.innerHTML='🎵';console.warn('cover load failed', this.src)">
                 </div>`;
      } else {
        thumb = `<div class="tr-thumb">🎵</div>`;
      }
      if (!coverUrl) console.debug('renderTracks: missing cover for', globalIndex, t);

      const dur = formatDuration(t.duration_ms);
      const playcountValue = t.plays ?? t.playcount ?? t.playCount ?? t.plays_count;
      const playcount = playcountValue ? String(playcountValue).replace(/\B(?=(\d{3})+(?!\d))/g, ',') : '—';
      const albumName = t.album || t.album_name || t.release || t.release_name || '';
      const playcountCell = isPlaylist ? escHtml(albumName || '—') : playcount;
      let previewUrl = t.preview_url || '';
      
      // If it is not present, check whether it is a property of the track object
      if (!previewUrl && t.previewUrl) previewUrl = t.previewUrl;
      
      // Lazy Loading: the button is always enabled, but it will fetch the preview on click if necessary
      const previewBtn = `<button class="ta-btn ta-preview" data-preview-index="${globalIndex}" data-track-id="${t.id || ''}" data-tip="Play Preview" data-onclick="playPreview(${globalIndex})">
             <svg width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polygon points="5 3 19 12 5 21 5 3"/></svg>
           </button>`;

      const extUrl  = t.external_url || t.externalUrl || t.link || t.url || '';
      const linkBtn = extUrl
        ? `<button class="ta-btn ta-link" data-tip="Open in ${escHtml(externalSiteName(extUrl))}" data-onclick="openExternal(${globalIndex})">
             <svg width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6"/><polyline points="15 3 21 3 21 9"/><line x1="10" y1="14" x2="21" y2="3"/></svg>
           </button>`
        : `<button class="ta-btn" data-tip="No link" disabled style="opacity:.3;">
             <svg width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6"/><polyline points="15 3 21 3 21 9"/><line x1="10" y1="14" x2="21" y2="3"/></svg>
           </button>`;

      row.innerHTML = `
        <div class="tr-check"><input type="checkbox" class="track-cb" value="${globalIndex}" checked data-onchange="onCheckChange()"></div>
        <div class="tr-num">${globalIndex + 1}</div>
        <div class="tr-title-cell">
          ${thumb}
          <div class="tr-info">
            <div class="tr-name">${escHtml(t.title || t.name || '?')} ${explicit}</div>
            <div class="tr-artist">${artistsCreditHtml(t.artists_data, t.artists || t.artist || '', t.artist_url)}</div>
            ${trackQualityHtml(t)}
          </div>
        </div>
        <div class="tr-playcount">${playcountCell}</div>
        <div class="tr-dur">${dur}</div>
        <div class="tr-actions">
          <button class="ta-btn dl" data-tip="Download" data-onclick="downloadSingle(${globalIndex})">
            <svg width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="7 10 12 15 17 10"/><line x1="12" y1="15" x2="12" y2="3"/></svg>
          </button>
          <button class="ta-btn ta-lyrics" data-tip="Save Lyrics (.lrc)" data-onclick="downloadLyrics(${globalIndex})">
            <svg width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M9 18V5l12-2v13"/><circle cx="6" cy="18" r="3"/><circle cx="18" cy="16" r="3"/></svg>
          </button>
          ${previewBtn}
          ${isYouTubeLink(currentUrl) ? '' : `
          <button class="ta-btn ta-quality" data-tip="Check Quality" aria-label="Check Qobuz and TIDAL quality" data-onclick="checkTrackQuality(${globalIndex})">
            <svg width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M4 10v4"/><path d="M8 6v12"/><path d="M12 3v18"/><path d="M16 7v10"/><path d="M20 10v4"/></svg>
          </button>`}
          <button class="ta-btn ta-cover" data-tip="Save Cover (.jpg)" data-onclick="downloadCover(${globalIndex})">
            <svg width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="3" width="18" height="18" rx="2"/><circle cx="8.5" cy="8.5" r="1.5"/><polyline points="21 15 16 10 5 21"/></svg>
          </button>
          ${linkBtn}
        </div>
      `;
      

      
      fragment.appendChild(row);
    }

    container.appendChild(fragment);
    setTrackRenderStatus(`Rendering ${Math.min(index, pageTrackS.length)}/${pageTrackS.length} tracks…`, index < pageTrackS.length && !quietRender);

    if (index < pageTrackS.length) {
      if (window.requestIdleCallback) {
        requestIdleCallback(renderBatch, { timeout: 200 });
      } else {
        requestAnimationFrame(renderBatch);
      }
    } else {
      setTrackRenderStatus('', false);
      container.style.minHeight = '';
      updateAlbumMeta(tracks.length);
      // If this is an artist page, inject the album section above the tracks
      const urlLower = (currentUrl || '').toLowerCase();
      const isArtist = urlLower.includes('/artist/') || urlLower.includes('/artists/') || urlLower.includes('spotify:artist:') || urlLower.includes('/browse/artist');
      document.getElementById('artist-tabs-section')?.remove();
      if (isArtist) injectArtistTabs(tracks);
      const isTrackUrl = isSongUrl(urlLower);
      if (isTrackUrl && tracks.length === 1) {
        $('track-controls').classList.add('hidden');
        $('track-table-wrap').classList.add('hidden');
        showSingleTrackCard(tracks[0]);
      } else {
        $('track-controls').classList.remove('hidden');
        $('track-table-wrap').classList.remove('hidden');
        // An artist's page opens on its albums, like a music app's, not on a
        // table of every track; the tab chosen since then is kept.
        const overview = document.querySelector('.list-container')?.classList.contains('artist-overview-mode');
        if (isArtist && !overview && $('artist-panel-albums')?.children.length) {
          switchArtistTab(artistTabChoice.url === currentUrl ? artistTabChoice.tab : 'albums');
        }
        // showSingleTrackCard()'s quality/duration chip row, if the previous
        // fetch on this same card was a single track — removing it here
        // (same render pass that decides "not a single track this time")
        // instead of from setAlbumCard avoids a race: setAlbumCard and
        // renderTracks are driven by two separate backend callbacks
        // (app_set_metadata / showTracklist) that aren't guaranteed to run
        // in a fixed order, so a removal in setAlbumCard could fire *after*
        // showSingleTrackCard had already (re)built the row for the fetch
        // that was actually meant to show it — silently deleting it again.
        document.getElementById('track-quality-row')?.remove();
      }
      $('recent-wrap').style.display = 'none';
      
      // Show/hide pagination
      updatePaginationControls(totalPages);
      restoreSortAnchor();
    }
  };

  renderBatch();

onCheckChange();
}

function updatePaginationControls(totalPages) {
  const pagetionDiv = $('pagetion-controls');
  if (totalPages > 1) {
    pagetionDiv.classList.remove('hidden');
    pagetionDiv.style.display = 'flex';
    
    const jump = $('page-jump');
    if (jump) {
      jump.max = String(totalPages);
      if (document.activeElement !== jump) jump.value = String(currentPage);
    }
    $('page-total').textContent = `of ${totalPages} (${TRACKS_PER_PAGE} per page)`;
    
    $('page-prev').disabled = currentPage === 1;
    $('page-next').disabled = currentPage === totalPages;
  } else {
    pagetionDiv.classList.add('hidden');
    pagetionDiv.style.display = 'none';
  }
}

// The page a typed value asks for, kept within 1..total; null when it is
// not a number at all.
function clampPage(value, total) {
  const n = Math.round(Number(String(value ?? '').trim()));
  if (!String(value ?? '').trim() || !Number.isFinite(n)) return null;
  return Math.min(Math.max(1, n), Math.max(1, total));
}

// Shows page `value` of the track list (typed in the page field, or from
// Previous / Next). Something that is not a page puts the field back.
function goToPage(value) {
  const totalPages = Math.max(1, Math.ceil(currentTracks.length / TRACKS_PER_PAGE));
  const page = clampPage(value, totalPages);
  const jump = $('page-jump');
  if (page === null || page === currentPage) {
    if (jump) jump.value = String(currentPage);
    return;
  }
  currentPage = page;
  renderTracks(currentTracks, currentPage);
  $('track-table-wrap').scrollTop = 0;
  if (jump) jump.value = String(currentPage);
}

function previousPage() { goToPage(currentPage - 1); }

function nextPage() { goToPage(currentPage + 1); }
