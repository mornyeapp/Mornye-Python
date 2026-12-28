// js/albums.js — album cards and their technical sheet, the artist page, track rendering
// and pagination.
// Part of the app script: see the note at the top of app.js.

// ── Album card ────────────────────────────────────────────────────────────────
let g_albumReleaseDate = '';
let g_albumTrackCount = 0;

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

// ── The page's actions ──────────────────────────────────────────────────────
// The same for every type: Download, Add to queue, Select songs, and More
// for the rest. link-owned.js finds [data-onclick="downloadAll()"].
function albumActionsHtml(single = false) {
  return `
    <button type="button" class="act-btn primary" data-onclick="${single ? 'downloadSingle(0)' : 'downloadAll()'}" aria-label="${single ? 'Download' : 'Download all'}">Download</button>
    <button type="button" class="act-btn secondary" data-onclick="addToStagedQueue()" title="Keep it in the Queue and download it later">Add to queue</button>
    ${single ? '' : '<button type="button" class="act-btn secondary" id="select-songs-btn" aria-pressed="false" data-onclick="toggleSelecting()">Select songs</button>'}
    <button type="button" class="act-btn secondary" id="check-quality-btn" style="display:none;" data-onclick="checkSelectedQuality()"><span id="check-quality-label">Check Quality</span></button>
    <button type="button" class="act-btn secondary" id="album-more-btn" aria-haspopup="menu" aria-expanded="false" data-onclick="openAlbumMenu(this)">More</button>
  `;
}

//: What More has started and not finished, by what its status line says.
const albumJobs = new Set();

// Runs one of More's jobs with a line beside the buttons, so More stays
// itself. The jobs paint their progress on a button: they get a spare one.
async function runAlbumJob(label, job) {
  albumJobs.add(label);
  const line = document.createElement('p');
  line.textContent = label;
  $('album-jobs').appendChild(line);
  try {
    await job(document.createElement('button'));
  } finally {
    // A new list has its own lines.
    if (line.isConnected) {
      albumJobs.delete(label);
      line.remove();
    }
  }
}

function clearAlbumJobs() {
  albumJobs.clear();
  $('album-jobs').innerHTML = '';
}

// What More offers.
function albumMenuItems(single) {
  const job = (label, status, run) => ({ label, disabled: albumJobs.has(status), action: () => runAlbumJob(status, run) });
  const items = single ? linkTrackItems(0) : [];
  if (!single) {
    const artist = currentItemType === 'ARTIST';
    if (!isYouTubeLink(currentUrl)) items.push({ label: 'Check quality', action: () => checkSelectedQuality() });
    const cover = $('cover-download-btn');
    if (cover && !artist) items.push({ label: 'Save cover (.jpg)', action: () => cover.click() });
    // An album has one cover, the one above.
    if (currentItemType !== 'ALBUM') items.push(job('Save all covers (.jpg)', 'Saving covers…', downloadAllCovers));
    items.push(job('Save all lyrics (.lrc)', 'Saving lyrics…', downloadAllLyrics));
    if (detectUrlType(currentUrl) === 'playlist') {
      items.push(
        // Into the Player: cover, description and every song.
        job('Import into the Player', 'Importing the playlist…', importFetchedPlaylist),
        job('Save playlist file (.m3u8)', 'Saving the playlist file…', savePlaylistM3u),
      );
    }
    if (artist && g_artistConcerts.length) {
      items.push({ label: `Concerts (${g_artistConcerts.length})`, action: () => openConcerts($('album-title')?.textContent?.trim()) });
    }
  }
  items.push('-', { label: 'Copy as CLI command', action: () => copyCliCommand() });
  return items;
}

function openAlbumMenu(btn) {
  openActionMenu(btn, albumMenuItems(!$('select-songs-btn')));
}

// A track's "…": the row's own buttons (hidden until they have something to
// show) carry the progress of what is picked here.
function linkTrackItems(i) {
  const t = currentTracks[i];
  if (!t) return [];
  const playing = previewPlayingIndex === i;
  const items = [{ label: playing ? 'Pause preview' : 'Play preview', action: () => playPreview(i) }];
  // A YouTube song downloads through YouTube only (core/source_services.py).
  if (!isYouTubeLink(currentUrl)) items.push({ label: 'Check quality', action: () => checkTrackQuality(i) });
  items.push(
    { label: 'Save lyrics (.lrc)', action: () => downloadLyrics(i) },
    { label: 'Save cover (.jpg)', action: () => downloadCover(i) },
  );
  const url = t.external_url || t.externalUrl || t.link || t.url || '';
  if (url) items.push({ label: `Open in ${externalSiteName(url)}`, action: () => openExternal(i) });
  return items;
}

function openTrackMenu(btn, i) { openActionMenu(btn, linkTrackItems(i)); }

// The row's buttons that only show while they work (css/views/album.css).
function trackStateButtonsHtml(i, trackId, cls) {
  return `<button type="button" class="${cls} ta-preview ta-quiet" data-preview-index="${i}" data-track-id="${escHtml(trackId)}" data-onclick="playPreview(${i})" aria-label="Preview"></button>
    <button type="button" class="${cls} ta-lyrics ta-quiet" data-track-index="${i}" data-onclick="downloadLyrics(${i})" aria-label="Lyrics"></button>
    <button type="button" class="${cls} ta-quality ta-quiet" data-track-index="${i}" data-onclick="checkTrackQuality(${i})" aria-label="Quality"></button>
    <button type="button" class="${cls} ta-cover ta-quiet" data-track-index="${i}" data-onclick="downloadCover(${i})" aria-label="Cover"></button>`;
}

// ── Selecting songs ─────────────────────────────────────────────────────────
function isSelecting() {
  return !!document.querySelector('.list-container')?.classList.contains('selecting');
}

//: The tab of an artist's page that "Select songs" left.
let g_tabBeforeSelecting = '';

// The ticked songs of other pages wait in #kept-ticks as checkboxes of
// their own, so everything that reads .track-cb:checked sees them.
function keptTickHtml(i) {
  return `<input type="checkbox" class="track-cb" value="${i}" checked>`;
}

// The boxes of the songs the list is showing: this page, through its filter.
function shownTickBoxes() {
  return [...$('track-rows').querySelectorAll('.track-cb')]
    .filter(cb => cb.closest('.track-row').style.display !== 'none');
}

function tickedSongs() {
  return new Set([...document.querySelectorAll('.track-cb:checked')].map(cb => currentTracks[cb.value]));
}

// Ticks exactly these positions of the list, on whatever page they are.
function setTicked(indices) {
  const wanted = new Set(indices);
  $('track-rows').querySelectorAll('.track-cb').forEach(cb => {
    cb.checked = wanted.delete(Number(cb.value));
  });
  $('kept-ticks').innerHTML = [...wanted].map(keptTickHtml).join('');
  onCheckChange();
}

function selectAllTracks() {
  setTicked(currentTracks.map((_, i) => i));
}

// Off, nothing stays ticked: "Add to queue" then takes the whole list.
function setSelecting(on) {
  document.querySelector('.list-container')?.classList.toggle('selecting', on);
  $('select-songs-btn')?.setAttribute('aria-pressed', String(on));
  if (!on) {
    g_tabBeforeSelecting = '';
    $('kept-ticks').innerHTML = '';
    document.querySelectorAll('.track-cb').forEach(c => { c.checked = false; });
  }
  onCheckChange();
}

function enterSelecting() {
  if (isSelecting()) return;
  // An artist's page may be showing releases: the songs are in the list.
  if (currentItemType === 'ARTIST') {
    g_tabBeforeSelecting = artistTabChoice.tab;
    switchArtistTab('tracks');
  }
  setSelecting(true);
}

// ...and back to what was on screen before.
function leaveSelecting() {
  const tab = g_tabBeforeSelecting;
  setSelecting(false);
  if (tab && tab !== 'tracks') switchArtistTab(tab);
}

function toggleSelecting() {
  if (isSelecting()) leaveSelecting();
  else enterSelecting();
}

function clearSelection() {
  leaveSelecting();
  $('select-songs-btn')?.focus();
}

// A new fetch starts, or one failed: what is on screen belongs to another
// link and cannot be downloaded or queued any more.
function clearLinkPage() {
  closeActionMenu();
  setSelecting(false);
  stopQualityRun();
  stopCurrentPreview();
  clearAlbumJobs();
  clearArtistPageParts();
  trackRenderToken++;
  currentTracks = [];
  artistTabChoice = { url: '', tab: '' };
  $('trackSearch').value = '';
  $('album-actions').innerHTML = '';
  $('album-card').classList.add('hidden');
}

// What the card on screen is: ALBUM, TRACK, PLAYLIST, ARTIST or SEARCH.
function linkItemType() {
  // A CSV file is a list of songs from anywhere.
  if (g_albumSource === 'CSV') return 'PLAYLIST';
  if (currentUrl && !isLinkInput(currentUrl)) return 'SEARCH';
  return (detectUrlType(currentUrl) || 'album').toUpperCase();
}

// While selecting, the whole row ticks its song.
document.addEventListener('click', (e) => {
  const row = e.target.closest?.('#track-rows .track-row');
  if (!row || !isSelecting() || e.target.closest('button, a, input, label, .artist-link')) return;
  const cb = row.querySelector('.track-cb');
  cb.checked = !cb.checked;
  onCheckChange();
});

// ── The facts line ──────────────────────────────────────────────────────────
function releaseYear(date) {
  return String(date || '').match(/^\d{4}/)?.[0] || '';
}

function countSongs(n) {
  return n > 0 ? `${n.toLocaleString('en-US')} song${n !== 1 ? 's' : ''}` : '';
}

function setAlbumFacts({ year = '', songs = '', duration = '', label = '' } = {}) {
  $('album-year').textContent = year;
  $('album-tracks-count').textContent = songs;
  $('album-duration').textContent = duration;
  $('album-label').textContent = label && label !== 'Unknown' ? label : '';
}

//: The collection on screen, for "Import playlist" (importFetchedPlaylist).
let g_albumImport = { title: '', description: '', cover: '' };
let g_albumSource = '';

function setAlbumCard(title, artist, coverUrl, quality, description, followers, owner, ownerAvatar, source, artistListeners, artistRank, artistVerified, artistBiography, releaseDate, trackCount, artistUrl, artistsData, artistAvatar) {
  g_albumImport = { title: title || '', description: description || '', cover: coverUrl || '' };
  g_albumSource = source || '';
  // A CSV has no link (the backend blanks its own too).
  if (source === 'CSV') currentUrl = '';
  closeActionMenu();
  clearAlbumJobs();
  $('trackSearch').value = '';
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
  setAlbumFacts();
  // showSingleTrackCard()'s quality chip row is cleaned up from
  // renderTracks()'s own single-track-vs-not branch, not from here — see
  // the comment there for why (setAlbumCard and renderTracks run off two
  // separate, not-strictly-ordered backend callbacks).

  stopQualityRun();
  setSelecting(false);
  $('album-actions').innerHTML = albumActionsHtml();
  $('album-title').innerHTML = escHtml(title || '—') + (artistVerified
    ? ` <span class="artist-verified-badge" title="Verified Artist"><svg width="20" height="20" viewBox="0 0 24 24" role="img" aria-label="Verified Artist"><circle cx="12" cy="12" r="12" fill="currentColor"/><path d="M8 12.5l2.5 2.5 5.5-5.5" stroke="var(--ground)" stroke-width="2.2" fill="none" stroke-linecap="round" stroke-linejoin="round"/></svg></span>`
    : '');

  // For artists, show rank or listeners; for playlists, show quality
  // An artist link is an artist page even when its provider sends none of
  // Spotify's extras (rank, listeners, verified, biography): Apple Music's
  // artists came without them and lost the photo banner and the name.
  const isArtistUrl = detectUrlType(currentUrl) === 'artist';
  const isArtistCard = !!(artistRank || artistListeners || artistVerified || artistBiography || isArtistUrl);
  setArtistHero(isArtistCard);
  g_artistAbout = isArtistCard ? {
    name: title || '',
    avatar: artistAvatar || coverUrl || '',
    rank: artistRank,
    listeners: artistListeners,
    followers,
    bio: artistBiography || description || '',
  } : null;
  if (!isArtistCard) setArtistOverviewMode(false);
  $('album-card').classList.toggle('playlist-mode', !isArtistCard && linkItemType() === 'PLAYLIST');
  renderArtistAbout();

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
  // An artist's cover is their picture, not the wide header image.
  const safeCover = httpUrlOrNull((isArtistCard && artistAvatar) || coverUrl);
  if (safeCover) {
    const displayArtist = artist || title || 'Unknown';
    // Built with DOM calls rather than a template string: coverUrl is remote
    // metadata, and the old markup dropped it unescaped into both a src=""
    // attribute and a JS string literal inside onclick="" — one apostrophe in
    // a cover URL was enough to break out and run as script.
    coverEl.textContent = '';

    const img = document.createElement('img');
    img.alt = '';
    img.className = 'cover-loading'; // blur-up, cleared once decode() resolves
    img.src = safeCover;
    img.addEventListener('error', () => { coverEl.textContent = '🎵'; });
    (img.decode ? img.decode().catch(() => {}) : Promise.resolve()).then(() => {
      img.classList.remove('cover-loading');
    });
    coverEl.appendChild(img);

    const btn = document.createElement('button');
    btn.id = 'cover-download-btn';
    btn.className = 'cover-download-btn';
    btn.type = 'button';
    btn.title = 'Download cover';
    btn.setAttribute('aria-label', 'Download cover');
    btn.style.cssText = 'left: 50%; top: 50%; transform: translate(-50%, -50%);';
    // Static markup, no interpolation.
    btn.innerHTML = '<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="7 10 12 15 17 10"/><line x1="12" y1="15" x2="12" y2="3"/></svg>';
    btn.addEventListener('click', () => {
      downloadAlbumCover(btn, safeCover, title || 'album', displayArtist, owner || '');
    });
    coverEl.appendChild(btn);
  } else {
    coverEl.textContent = '🎵';
  }
  $('album-card').classList.remove('hidden');
  $('text-search-container')?.classList.add('hidden');
}
// An artist's page is laid out like an album's, with a round picture.
function setArtistHero(on) {
  const card = $('album-card');
  if (!card) return;
  card.classList.toggle('artist-mode', !!on);
  if (!on) card.querySelector('#album-cover video')?.remove();
}

// Apple Music's motion artwork plays where the artist's picture is. HLS
// plays natively in WebKit (the desktop app) and Safari; elsewhere the
// still picture stays.
function setArtistExpression(d) {
  const cover = $('album-cover');
  cover?.querySelector('video')?.remove();
  const video = $('album-card')?.classList.contains('artist-mode') ? httpUrlOrNull(d?.artist_video) : null;
  if (!cover || !video) return;
  const v = document.createElement('video');
  if (!v.canPlayType('application/vnd.apple.mpegurl')) return;
  Object.assign(v, { muted: true, loop: true, autoplay: true, playsInline: true });
  v.setAttribute('muted', '');
  v.poster = cover.querySelector('img')?.src || '';
  v.addEventListener('error', () => v.remove(), { once: true });
  v.src = video;
  cover.appendChild(v);
  v.play?.().catch(() => {});
}

function updateAlbumMeta(trackCount) {
  // What the card shows, not what the field holds: words may be typed over it.
  const badgeType = linkItemType();

  currentItemType = badgeType;
  $('album-card')?.classList.toggle('artist-mode', badgeType === 'ARTIST');
  $('album-type-badge').textContent = badgeType;
  // The list hides covers on an album, where every one is the same.
  const list = document.querySelector('.list-container');
  if (list) list.dataset.kind = badgeType.toLowerCase();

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
  
  // One clickable span per credited artist.
  if (badgeType === 'ALBUM') {
    const artistEl = $('album-artist');
    const artist = artistEl.textContent?.trim() || '';
    if (artist) artistEl.innerHTML = artistsCreditHtml(g_albumArtistsData, artist, g_albumArtistUrl);
  }

  const artistEl = $('album-artist');
  const hasArtist = Boolean(artistEl.textContent && artistEl.textContent.trim());
  $('album-meta').classList.toggle('no-artist', !hasArtist);
  artistEl.style.display = hasArtist ? '' : 'none';
  const isPlaylist = badgeType === 'PLAYLIST';
  $('album-card')?.classList.toggle('playlist-mode', isPlaylist);
  tidyOwnerRow();

  // Per-track fields are shared across an album, so the first track stands
  // in for the release; ISRC is genuinely per-track and stays out of it.
  // An artist's counts are on their own line (artist-stats-row above).
  const t0 = currentTracks[0] || {};
  const totalMs = currentTracks.reduce((s, t) => s + (Number(t.duration_ms) || 0), 0);
  const released = g_albumReleaseDate
    ? String(g_albumReleaseDate).split('T')[0]
    : (t0.release_date ? String(t0.release_date).split('T')[0] : '');
  const album = badgeType === 'ALBUM';
  if (badgeType === 'ARTIST') {
    setAlbumFacts();
  } else if (badgeType !== 'TRACK') {
    setAlbumFacts({
      year: album ? releaseYear(released) : '',
      songs: countSongs(trackCount),
      duration: formatLongDuration(totalMs),
      label: album ? (t0.publisher || t0.label || '') : '',
    });
  }
  if (album) {
    renderAlbumTech([
      ['Released', withRelativeAge(released)],
      ['UPC', t0.upc],
      ['Copyright', collapseCopyright(t0.copyright)],
    ]);
  } else if (badgeType !== 'TRACK') {
    // showSingleTrackCard owns the TRACK case.
    renderAlbumTech([]);
  }

  // Also update the tracks table header label
  setPlaycountHeaderLabel(badgeType === 'PLAYLIST' ? 'Album' : 'Playcount');
}

function showSingleTrackCard(t) {
  // Explicit badge inline nel titolo
  const titleEl = $('album-title');
  titleEl.innerHTML = escHtml(t.title || t.name || '—');
  if (t.explicit) {
    titleEl.innerHTML = escHtml(t.title || t.name || '—') +
      ' <span class="track-explicit-title">E</span>';
  }

  const section = $('track-meta-section');
  if (section) { section.innerHTML = ''; section.style.display = 'none'; }
  const playcountRaw = t.plays ?? t.playcount ?? t.playCount ?? t.plays_count;
  const playcountVal = playcountRaw != null && String(playcountRaw).trim() && String(playcountRaw) !== '0'
    ? Number(playcountRaw).toLocaleString('en-US')
    : null;

  const dur = formatDuration(t.duration_ms);
  setAlbumFacts({
    year: releaseYear(t.release_date || t.year),
    duration: dur === '—' ? '' : dur,
    label: t.publisher || t.label || '',
  });
  // The facts you actually read first, with the copyright boilerplate last.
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
    // Apple Music's credits, as its song page lists them.
    ...(Array.isArray(t.credits) ? t.credits : []).map(group => [
      String(group.title || '').toLowerCase().replace(/(^|\s|&\s)\S/g, c => c.toUpperCase()),
      (group.artists || []).map(a => a.name).filter(Boolean).join(', '),
    ]),
    ['UPC', t.upc],
    ['Copyright', collapseCopyright(t.copyright)],
  ]);

  $('album-actions').innerHTML = albumActionsHtml(true) + trackStateButtonsHtml(0, t.id || '', 'act-btn secondary');

  // What Qobuz and TIDAL hold of it, once asked.
  let factsRow = document.getElementById('track-quality-row');
  if (!factsRow) {
    factsRow = document.createElement('div');
    factsRow.id = 'track-quality-row';
    factsRow.className = 'track-quality-row';
    $('album-actions').insertAdjacentElement('afterend', factsRow);
  }
  factsRow.innerHTML = trackQualityHtml(t);
  factsRow.classList.toggle('hidden', !trackQualities.has(trackQualityKey(t)));
}

function closeAlbumCard() {
  closeActionMenu();
  clearAlbumJobs();
  setArtistOverviewMode(false);
  setFetchingState(false);
  stopCurrentPreview();
  $('album-card').classList.add('hidden');
  $('text-search-container')?.classList.add('hidden');
  setSelecting(false);
  delete document.querySelector('.list-container')?.dataset.kind;
  $('track-controls').classList.add('hidden');
  $('track-table-wrap').classList.add('hidden');
  $('recent-wrap').style.display = '';
  stopQualityRun();
  currentTracks  = [];
  renderQueue();
  setStatus('Ready — paste a link and press Fetch');
  $('fetchBtn').disabled  = false;
  $('urlInput').disabled  = false;
  // The button that was pressed is gone.
  $('urlInput').focus();
  const metaSection = $('track-meta-section');
  if (metaSection) {
  metaSection.innerHTML = '';
  metaSection.style.display = 'none';
}
  renderAlbumTech([]);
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
// Behind "Details", under the actions. `rows` is [[key, value], …]; a row
// whose value is empty or "—" is dropped, and an empty result hides it all
// (artist pages have none of this). Values are plain text — an ISRC belongs in a box you can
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
  $('album-details')?.classList.toggle('hidden', clean.length === 0);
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
  setTaBtnState(btn, 'success');
  resetTaBtnAfter(btn, 1500);
  startDownloadQueue();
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
    host.querySelector('[data-artist-tab="overview"]')?.remove();
    if (artistTabChoice.tab === 'overview') switchArtistTab('albums');
    const highlights = artistHighlightsEl(tracks, albumMap);
    if (highlights) host.querySelector('.artist-tabs-bar').after(highlights);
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
  host.querySelector('.artist-tabs-bar').after(ov);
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

  const spotifyArtist = /spotify(\.com\/(intl-[a-z-]+\/)?artist\/|:artist:)/i.test(currentUrl);
  // Only a new artist picks the tab: a sort or a page change keeps it.
  // Spotify's opens on the overview, others on their releases.
  if (artistTabChoice.url !== currentUrl) {
    artistTabChoice = { url: currentUrl, tab: spotifyArtist ? 'overview' : 'albums' };
  }

  // ── Tab bar ──
  const tabBar = document.createElement('div');
  tabBar.className = 'artist-tabs-bar seg-tabs';
  [
    ...(spotifyArtist ? [{ id: 'overview', label: 'Overview' }] : []),
    { id: 'tracks', label: `Songs · ${tracks.length}` },
    { id: 'albums', label: `Albums · ${albumMap.size}` },
  ].forEach(tab => {
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'artist-tab seg-tab';
    btn.id = `artist-tab-${tab.id}-btn`;
    btn.dataset.artistTab = tab.id;
    btn.textContent = tab.label;
    btn.onclick = () => switchArtistTab(tab.id);
    tabBar.appendChild(btn);
  });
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
      selectOnlyTracks(album.indices);
    };
    card.onclick = openAlbum;
    card.querySelector('.aac-dl').onclick = (e) => {
      e.stopPropagation();
      addToQueue(album.indices);
      startDownloadQueue();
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
  switchArtistTab(artistTabChoice.tab);
  if (spotifyArtist) {
    const loading = document.createElement('div');
    loading.id = 'artist-overview';
    loading.className = 'ao-loading';
    loading.textContent = 'Loading the artist page…';
    tabBar.after(loading);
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
// (a sort, another page of tracks).
let artistTabChoice = { url: '', tab: '' };
function switchArtistTab(tabName) {
  artistTabChoice = { url: currentUrl, tab: tabName };
  if (tabName !== 'tracks' && isSelecting()) setSelecting(false);
  setArtistOverviewMode(tabName === 'overview');
  document.querySelectorAll('.artist-tab').forEach(b => {
    const on = b.id === `artist-tab-${tabName}-btn`;
    b.classList.toggle('active', on);
    b.setAttribute('aria-pressed', String(on));
  });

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

  const ticked = tickedSongs();
  currentTracks = tracks;
  currentPage = page;
  $('kept-ticks').innerHTML = tracks.map((t, i) => (ticked.has(t) ? keptTickHtml(i) : '')).join('');
  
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
  const isPlaylist = linkItemType() === 'PLAYLIST';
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
      // A tick of this song waiting off the page moves into its row.
      const kept = $('kept-ticks').querySelector(`[value="${globalIndex}"]`);
      kept?.remove();
      row.innerHTML = `
        <label class="tr-check"><input type="checkbox" class="track-cb" value="${globalIndex}" data-onchange="onCheckChange()" ${kept ? 'checked' : ''} aria-label="Select ${escHtml(t.title || t.name || '')}"></label>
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
          <button type="button" class="ta-btn dl" data-tip="Download" aria-label="Download ${escHtml(t.title || t.name || '')}" data-onclick="downloadSingle(${globalIndex})">
            <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="7 10 12 15 17 10"/><line x1="12" y1="15" x2="12" y2="3"/></svg>
          </button>
          ${trackStateButtonsHtml(globalIndex, t.id || '', 'ta-btn')}
          <button type="button" class="ta-btn ta-more" aria-haspopup="menu" aria-expanded="false" aria-label="More actions for ${escHtml(t.title || t.name || '')}" data-onclick="openTrackMenu(this, ${globalIndex})">
            <svg width="16" height="16" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><circle cx="5" cy="12" r="1.8"/><circle cx="12" cy="12" r="1.8"/><circle cx="19" cy="12" r="1.8"/></svg>
          </button>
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
      filterTracks();
      updateAlbumMeta(tracks.length);
      // If this is an artist page, inject the album section above the tracks
      const urlLower = (currentUrl || '').toLowerCase();
      const isArtist = linkItemType() === 'ARTIST';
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
        // An artist's page keeps the tab it was on.
        if (isArtist) switchArtistTab(artistTabChoice.tab);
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
