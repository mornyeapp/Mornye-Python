// js/search.js — track quality and actions, download completion, search sources,
// error states.
// Part of the app script: see the note at the top of app.js.

// ── Action button feedback helper ─────────────────────────────────────────────
const _SPIN_SVG  = `<svg class="ta-spin" width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round"><circle cx="12" cy="12" r="9" stroke-opacity=".25"/><path d="M12 3a9 9 0 0 1 9 9"/></svg>`;
const _CHECK_SVG = `<svg width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round"><polyline points="20 6 9 17 4 12"/></svg>`;
const _X_SVG     = `<svg width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round"><line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/></svg>`;

function setTaBtnState(btn, state) {
  if (!btn) return;
  btn.classList.remove('ta-loading', 'ta-state-success', 'ta-state-error');
  if (state === 'loading') {
    btn._savedInner = btn.innerHTML;
    btn.classList.add('ta-loading');
    btn.innerHTML = _SPIN_SVG;
  } else if (state === 'success') {
    btn.classList.add('ta-state-success');
    btn.innerHTML = _CHECK_SVG;
  } else if (state === 'error') {
    btn.classList.add('ta-state-error');
    btn.innerHTML = _X_SVG;
  } else {
    // restore default
    if (btn._savedInner) { btn.innerHTML = btn._savedInner; btn._savedInner = null; }
  }
}

function resetTaBtnAfter(btn, ms) {
  // Cancel any previous timer for this button
  if (btn._resetTimer) {
    clearTimeout(btn._resetTimer);
  }
  // Schedule new timer and store the ID on the button element
  btn._resetTimer = setTimeout(() => {
    setTaBtnState(btn, 'default');
    btn._resetTimer = null;
  }, ms);
}

// ── Track quality (Qobuz / TIDAL) ─────────────────────────────────────────────
// Asked only on demand (check_track_quality, core/track_quality.py). Answers
// are kept by track, not by row, so a re-sort or a page change keeps them.
const trackQualities = new Map();
let qualityRun = null;
//: A run gives up after this many tracks in a row where every service failed.
const QUALITY_MAX_FAILURES = 3;

function trackQualityKey(t) {
  return String(t.isrc || t.id || `${t.title || t.name}|${t.artists || t.artist}|${t.duration_ms}`);
}

function trackQualityChipsHtml(results) {
  return (results || []).map(r => {
    const label = String(r.label || '');
    const title = escHtml(r.detail || label);
    const spec = label.replace(/^(?:Qobuz|TIDAL)\s+/i, '') || label;
    // CD-quality lossless ("16-bit/44.1 kHz", TIDAL's "Lossless") gets the
    // CD disc Qobuz shows for it, laid out like the Hi-Res badge: the gold
    // logo stays for what really is above CD. Lossy tiers stay plain chips.
    const lossless = r.state === 'standard' && /^(?:16-bit\b|Lossless$)/i.test(spec);
    if (r.state !== 'hires' && !lossless) {
      return `<span class="tr-quality-chip" data-state="${escHtml(r.state)}" title="${title}">${escHtml(label)}</span>`;
    }

    const service = r.service === 'qobuz' ? 'Qobuz' : r.service === 'tidal' ? 'TIDAL' : '';
    const mark = lossless
      ? '<svg class="tr-quality-hires__mark tr-quality-lossless__mark" viewBox="0 0 24 24" role="img" aria-label="Lossless, CD quality"><circle cx="12" cy="12" r="10.5" fill="none" stroke="currentColor" stroke-width="2"/><circle cx="12" cy="12" r="4" fill="currentColor"/><circle cx="12" cy="12" r="1.2" fill="var(--surface, #111)"/></svg>'
      : '<img class="tr-quality-hires__mark" src="assets/icons/hi-res-audio.png" alt="Hi-Res Audio" width="26" height="26">';
    const kind = lossless ? 'tr-quality-lossless' : '';
    return `<span class="tr-quality-chip tr-quality-hires ${kind}" data-state="${escHtml(r.state)}" title="${title}">${mark}<span class="tr-quality-hires__meta"><span class="tr-quality-hires__service">${escHtml(service)}</span><span class="tr-quality-hires__spec">${escHtml(spec)}</span></span></span>`;
  }).join('');
}

function trackQualityHtml(t) {
  const key = trackQualityKey(t);
  return `<div class="tr-quality" data-quality-key="${escHtml(key)}">${trackQualityChipsHtml(trackQualities.get(key))}</div>`;
}

function paintTrackQuality(key) {
  document.querySelectorAll('.tr-quality').forEach(el => {
    if (el.dataset.qualityKey !== key) return;
    el.innerHTML = trackQualityChipsHtml(trackQualities.get(key));
    el.closest('.track-quality-row')?.classList.remove('hidden');
  });
}

// Resolves to true when at least one service answered, false when all failed;
// rejects when there was nothing to ask.
async function requestTrackQuality(t) {
  const answer = await apiSafe(window.pywebview.api.check_track_quality(t));
  if (answer?.status !== 'ok') throw new Error(answer?.error || 'Quality check failed.');
  const key = trackQualityKey(t);
  trackQualities.set(key, answer.results);
  paintTrackQuality(key);
  return answer.results.some(r => r.state !== 'error');
}

async function checkTrackQuality(i) {
  const t = currentTracks[i];
  if (!t) return;
  if (!window.pywebview?.api) { logMessage('Python not connected — demo mode', 'warn'); return; }
  const btns = document.querySelectorAll(`#track-row-${i} .ta-btn.ta-quality, .ta-quality[data-track-index="${i}"]`);
  if (btns[0]?.classList.contains('ta-loading')) return;
  btns.forEach(btn => { clearTimeout(btn._resetTimer); setTaBtnState(btn, 'loading'); });
  let state = 'error';
  try {
    if (await requestTrackQuality(t)) state = 'success';
  } catch (e) {
    toastMgr.error(e?.message || String(e));
  }
  btns.forEach(btn => { setTaBtnState(btn, state); resetTaBtnAfter(btn, 2200); });
}

function paintQualityRunButton() {
  const label = $('check-quality-label');
  if (!label) return;
  label.textContent = qualityRun ? `Stop (${qualityRun.done}/${qualityRun.total})` : 'Check Quality';
  $('check-quality-btn')?.classList.toggle('is-running', !!qualityRun);
}

function stopQualityRun() {
  qualityRun = null;
  paintQualityRunButton();
}

// One track at a time over the checked rows; a second click stops it.
async function checkSelectedQuality() {
  if (qualityRun) { stopQualityRun(); onCheckChange(); return; }
  const tracks = [...document.querySelectorAll('.track-cb:checked')]
    .map(cb => currentTracks[parseInt(cb.value, 10)])
    .filter(Boolean);
  if (!tracks.length) { setStatus('No tracks selected.'); return; }
  if (!window.pywebview?.api) { logMessage('Python not connected — demo mode', 'warn'); return; }
  const run = { done: 0, total: tracks.length };
  qualityRun = run;
  paintQualityRunButton();
  let failures = 0;
  for (const t of tracks) {
    // Stopped, or another list is on screen now.
    const key = trackQualityKey(t);
    if (qualityRun !== run || !currentTracks.some(x => trackQualityKey(x) === key)) break;
    try {
      failures = await requestTrackQuality(t) ? 0 : failures + 1;
    } catch (e) {
      toastMgr.error(e?.message || String(e));
      break;
    }
    if (failures >= QUALITY_MAX_FAILURES) {
      toastMgr.error('Quality check stopped: the services are not answering.');
      break;
    }
    run.done += 1;
    paintQualityRunButton();
  }
  if (qualityRun === run) {
    stopQualityRun();
    onCheckChange();
  }
}

// ── Track actions ─────────────────────────────────────────────────────────────
function openExternal(i) {
  const t   = currentTracks[i];
  const url = t?.external_url;
  if (!url) { logMessage('No external URL for this track', 'warn'); return; }
  if (window.pywebview?.api) window.pywebview.api.open_url(url);
  else window.open(url, '_blank');
}

function downloadLyrics(i) {
  const t = currentTracks[i];
  if (!t) return;
  
  // Select both the hidden table button and the visible card button
  const btns = document.querySelectorAll(`#track-row-${i} .ta-btn.ta-lyrics, .ta-lyrics[data-track-index="${i}"]`);
  btns.forEach(btn => setTaBtnState(btn, 'loading'));
  logMessage(`Fetching lyrics: ${t.title}…`, 'info');
  
  if (window.pywebview?.api) {
    Promise.resolve(window.pywebview.api.download_track_lyrics(t))
      .then(() => { btns.forEach(btn => { setTaBtnState(btn, 'success'); resetTaBtnAfter(btn, 2200); }); })
      .catch(() => { btns.forEach(btn => { setTaBtnState(btn, 'error'); resetTaBtnAfter(btn, 2200); }); });
  } else {
    logMessage('Python not connected — demo mode', 'warn');
    setTimeout(() => { btns.forEach(btn => { setTaBtnState(btn, 'success'); resetTaBtnAfter(btn, 2200); }); }, 700);
  }
}

function downloadCover(i) {
  const t = currentTracks[i];
  if (!t || !t.id) return;
  
  // Select both the hidden table button and the visible card button
  const btns = document.querySelectorAll(`#track-row-${i} .ta-btn.ta-cover, .ta-cover[data-track-index="${i}"]`);
  
  // If already loading, ignore further clicks
  if (btns[0] && btns[0].classList.contains('ta-loading')) return;

  // Cancel any previously scheduled reset timers before setting loading state
  btns.forEach(btn => {
    if (btn._resetTimer) {
      clearTimeout(btn._resetTimer);
      btn._resetTimer = null;
    }
  });

  btns.forEach(btn => setTaBtnState(btn, 'loading'));
  logMessage(`Fetching cover: ${t.title}…`, 'info');
  
  if (window.pywebview?.api) {
    // Only starts the process. The 'success'/'error' state gets set
    // by the app_cover_download_finished listener below.
    window.pywebview.api.download_track_cover(t).catch((err) => {
        btns.forEach(btn => { setTaBtnState(btn, 'error'); resetTaBtnAfter(btn, 2200); });
        logMessage('Error starting cover download: ' + err, 'error');
    });
  } else {
    logMessage('Python not connected — demo mode', 'warn');
    setTimeout(() => { btns.forEach(btn => { setTaBtnState(btn, 'success'); resetTaBtnAfter(btn, 2200); }); }, 1500);
  }
}

// ── In ascolto per il completamento REALE dal backend ──
window.app_cover_download_finished = function(payload) {
  const trackId = payload.id;
  const success = payload.success;
  
  const idx = currentTracks.findIndex(t => t.id === trackId);
  if (idx === -1) return;
  
  const btns = document.querySelectorAll(`#track-row-${idx} .ta-btn.ta-cover, .ta-cover[data-track-index="${idx}"]`);
  btns.forEach(btn => {
      setTaBtnState(btn, success ? 'success' : 'error');
      resetTaBtnAfter(btn, 2200);
  });
};

function downloadAlbumCover(btn, imageUrl, title = 'album', artist = 'Unknown', owner = '') {
  const itemType = currentItemType || 'ALBUM';
  const displayName = itemType === 'PLAYLIST' ? owner || title : artist;
  
  // Set loading state
  btn.classList.add('loading');
  btn.disabled = true;
  btn.innerHTML = '<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="10"/><polyline points="12 6 12 12 16 14"/></svg>';
  
  if (window.pywebview?.api) {
    logMessage(`Downloading cover for: ${displayName}…`, 'info');
    try {
      window.pywebview.api.download_cover({
        "title": title,
        "artist": artist,
        "owner": owner,
        "cover": imageUrl,
        "type": itemType
      });
      
      // Simulate completion after 2.5 seconds
      setTimeout(() => {
        btn.classList.remove('loading');
        btn.classList.add('success');
        btn.innerHTML = '<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="3" stroke-linecap="round" stroke-linejoin="round"><polyline points="20 6 9 17 4 12"/></svg>';
        
        // Reset after 2 seconds
        setTimeout(() => {
          btn.classList.remove('success');
          btn.disabled = false;
          btn.innerHTML = '<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="7 10 12 15 17 10"/><line x1="12" y1="15" x2="12" y2="3"/></svg>';
        }, 2000);
      }, 2500);
    } catch (e) {
      btn.classList.remove('loading');
      btn.classList.add('error');
      btn.innerHTML = '<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="3" stroke-linecap="round" stroke-linejoin="round"><line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/></svg>';
      logMessage('Error downloading cover: ' + e, 'error');
      
      // Reset after 3 seconds
      setTimeout(() => {
        btn.classList.remove('error');
        btn.disabled = false;
        btn.innerHTML = '<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="7 10 12 15 17 10"/><line x1="12" y1="15" x2="12" y2="3"/></svg>';
      }, 3000);
    }
  } else {
    logMessage('Download feature not available in demo mode', 'warn');
    btn.classList.remove('loading');
    btn.disabled = false;
  }
}

async function downloadAllCovers(btn) {
  if (!currentTracks.length) { logMessage('No tracks loaded.', 'warn'); return; }
  setTaBtnState(btn, 'loading');
  logMessage(`Saving covers for ${currentTracks.length} tracks…`, 'info');

  if (window.pywebview?.api) {
    try {
      await window.pywebview.api.download_all_covers(currentTracks);
      setTaBtnState(btn, 'success');
      logMessage('All covers saved.', 'ok');
    } catch (e) {
      setTaBtnState(btn, 'error');
      logMessage('Error saving covers: ' + e, 'error');
    } finally {
      resetTaBtnAfter(btn, 2500);
    }
  } else {
    // Demo mode
    let done = 0;
    for (const t of currentTracks) {
      await new Promise(r => setTimeout(r, 40));
      done++;
      logMessage(`Cover ${done}/${currentTracks.length}: ${t.title}`, 'info');
    }
    setTaBtnState(btn, 'success');
    resetTaBtnAfter(btn, 2500);
    logMessage('Demo: all covers saved.', 'ok');
  }
}

async function downloadAllLyrics(btn) {
  if (!currentTracks.length) { logMessage('No tracks loaded.', 'warn'); return; }
  setTaBtnState(btn, 'loading');
  logMessage(`Fetching lyrics for ${currentTracks.length} tracks…`, 'info');

  if (window.pywebview?.api) {
    try {
      await window.pywebview.api.download_all_lyrics(currentTracks);
      setTaBtnState(btn, 'success');
      logMessage('All lyrics saved.', 'ok');
    } catch (e) {
      setTaBtnState(btn, 'error');
      logMessage('Error saving lyrics: ' + e, 'error');
    } finally {
      resetTaBtnAfter(btn, 2500);
    }
  } else {
    // Demo mode
    let done = 0;
    for (const t of currentTracks) {
      await new Promise(r => setTimeout(r, 40));
      done++;
      logMessage(`Lyrics ${done}/${currentTracks.length}: ${t.title}`, 'info');
    }
    setTaBtnState(btn, 'success');
    resetTaBtnAfter(btn, 2500);
    logMessage('Demo: all lyrics saved.', 'ok');
  }
}

function playPreview(i) {
  const t = currentTracks[i];
  let previewUrl = t?.preview_url || t?.previewUrl || t?.preview || t?.preview_uri || t?.previewUri || '';
  
  const buttons = document.querySelectorAll(`button.ta-preview[data-preview-index="${i}"]`);
  const trackId = buttons[0]?.dataset.trackId || t?.id || '';

  if (!t || !trackId) {
    logMessage('Track ID missing', 'warn');
    return;
  }

  if (!previewAudio) {
    previewAudio = document.createElement('audio');
    previewAudio.id = 'preview-player';
    previewAudio.style.display = 'none';
    previewAudio.preload = 'none';
    document.body.appendChild(previewAudio);

    previewAudio.addEventListener('ended', () => {
      stopCurrentPreview();
    });
  }
  // The element is created lazily on the first preview, so the saved volume
  // has to be applied here as well as in applyPreviewVolume() — otherwise the
  // first clip of a session always plays at full volume whatever the setting.
  previewAudio.volume = previewVolume / 100;

  // Toggle pause if already playing this track
  if (previewPlayingIndex === i && !previewAudio.paused) {
    stopCurrentPreview(); 
    return;
  }

  // Stop previous track
  if (previewPlayingIndex !== -1 && previewPlayingIndex !== i) {
    stopCurrentPreview(); 
  }

  // Show spinner while loading on all matched buttons
  buttons.forEach(b => setTaBtnState(b, 'loading'));

  if (!previewUrl) {
    console.log(`Fetching preview for track ${trackId}…`);
    pywebview.api.get_track_preview(trackId).then((url) => {
      if (url) {
        previewUrl = url;
        t.preview_url = url; 
        playPreviewWithUrl(i, previewUrl, buttons, t);
      } else {
        buttons.forEach(b => setTaBtnState(b, 'error'));
        setTimeout(() => buttons.forEach(b => setTaBtnState(b, 'default')), 2200);
        logMessage('No preview available for this track', 'warn');
      }
    }).catch((err) => {
      console.error('Error fetching preview:', err);
      buttons.forEach(b => setTaBtnState(b, 'error'));
      setTimeout(() => buttons.forEach(b => setTaBtnState(b, 'default')), 2200);
      logMessage('Failed to fetch preview', 'error');
    });
  } else {
    playPreviewWithUrl(i, previewUrl, buttons, t);
  }
}

function playPreviewWithUrl(i, previewUrl, buttons, t) {
  previewAudio.src = previewUrl;
  previewAudio.currentTime = 0;
  previewAudio.play().then(() => {
    buttons.forEach(b => {
      b.classList.remove('ta-loading', 'ta-state-success', 'ta-state-error');
      setPreviewButtonState(b, true);
    });
    previewPlayingIndex = i;
    logMessage(`Playing preview: ${t.title}`, 'info');
  }).catch(() => {
    buttons.forEach(b => setTaBtnState(b, 'error'));
    setTimeout(() => buttons.forEach(b => setTaBtnState(b, 'default')), 2200);
    logMessage('Preview playback failed, opening in browser…', 'warn');
    window.open(previewUrl, '_blank');
  });
}

function setPreviewButtonState(button, active) {
  if (!button) return;
  button.classList.toggle('active', active);
  
  // Check whether this is the single-card button (.act-btn) or the table button
  const isCardBtn = button.classList.contains('act-btn');
  const svgSize = isCardBtn ? "13" : "11";

  // Dynamic tooltip handling
  if (isCardBtn) {
    button.title = active ? 'Pause preview' : 'Play Preview';
  } else {
    button.dataset.tip = active ? 'Pause preview' : 'Play Preview';
  }

  // Cambio icona dinamico mantenendo le proporzioni corrette
  button.innerHTML = active
    ? `<svg width="${svgSize}" height="${svgSize}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="6" y="5" width="4" height="14"/><rect x="14" y="5" width="4" height="14"/></svg>`
    : `<svg width="${svgSize}" height="${svgSize}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polygon points="5 3 19 12 5 21 5 3"/></svg>`;
  }

// ── Effetto Typewriter per il Placeholder ──
// ── Effetto Typewriter per il Placeholder ──
const placeholderLinks = [
  // Spotify
  "open.spotify.com/track/...",
  "open.spotify.com/album/...",
  "open.spotify.com/playlist/...",
  "open.spotify.com/artist/...",
  
  // Tidal
  "https://listen.tidal.com/track/12345678",
  "https://listen.tidal.com/album/12345678",
  "https://listen.tidal.com/playlist/12345678",
  "https://listen.tidal.com/artist/12345678/discography/albums",
  
  // Apple Music
  "https://music.apple.com/us/song/track-name/12345678",
  "https://music.apple.com/us/album/album-name/12345678",
  "https://music.apple.com/us/playlist/playlist-name/pl.123456",
  "https://music.apple.com/us/artist/artist-name/12345678",
  
  // SoundCloud
  "https://soundcloud.com/artist/track-slug",
  "https://soundcloud.com/artist/sets/set-slug",
  "https://on.soundcloud.com/abcd123",
  
  // YouTube / YT Music
  "https://youtube.com/watch?v=dQw4w9WgXcQ",
  "https://youtu.be/dQw4w9WgXcQ",
  "https://music.youtube.com/playlist?list=OLAK5uy_...",
  "https://youtube.com/playlist?list=PL...",
  
  // Pandora
  "https://pandora.com/artist/artist-name/album-name/song-name/TR:12345",
  "https://pandora.app.link/abcd123"
];

const searchPlaceholderLinks = [
  "Drake", "Taylor Swift", "Latest Hits", "Techno", "Summer Vibes", "Lo-fi"
];

let phIndex = 0;
let phCharIndex = 0;
let phIsDeleting = false;
let phTimeout;

function runTypewriter() {
  const mode = $('searchMode').value;
  const input = $('urlInput');
  
  // Choose the correct array based on the current mode
  const links = (mode === 'search') ? searchPlaceholderLinks : placeholderLinks;
  const currentText = links[phIndex];

  if (phIsDeleting) {
    input.placeholder = currentText.substring(0, phCharIndex - 1);
    phCharIndex--;
  } else {
    input.placeholder = currentText.substring(0, phCharIndex + 1);
    phCharIndex++;
  }

  let typeSpeed = phIsDeleting ? 25 : 60;

  if (!phIsDeleting && phCharIndex === currentText.length) {
    typeSpeed = 2500;
    phIsDeleting = true;
  } else if (phIsDeleting && phCharIndex === 0) {
    phIsDeleting = false;
    // Scegli un indice casuale dall'array corrente
    phIndex = Math.floor(Math.random() * links.length);
    typeSpeed = 400;
  }

  phTimeout = setTimeout(runTypewriter, typeSpeed);
}

// ── Check all ────────────────────────────────────────────────────────────────
function toggleAll(cb) {
  document.querySelectorAll('.track-cb').forEach(c => c.checked = cb.checked);
  onCheckChange();
}
// Ticks exactly the given track indices and unticks the rest — the fallback
// for an album card with no album URL to open (a provider that never sent
// one): you end up with that album's tracks selected in the list, ready for
// "Download Selected", instead of a click that does nothing.
function selectOnlyTracks(indices) {
  const wanted = new Set(indices.map(Number));
  document.querySelectorAll('.track-cb').forEach(cb => {
    cb.checked = wanted.has(Number(cb.value));
  });
  onCheckChange();
  const first = document.getElementById(`track-row-${indices[0]}`);
  first?.scrollIntoView({ behavior: scrollBehavior(), block: 'center' });
}

function onCheckChange() {
  const checked = document.querySelectorAll('.track-cb:checked').length;
  const total   = document.querySelectorAll('.track-cb').length;
  const selectBtn = $('dl-selected-btn');

  const checkAllEl = $('check-all');
  if (checkAllEl) {
    checkAllEl.checked = total > 0 && checked === total;
    checkAllEl.indeterminate = checked > 0 && checked < total;
  }

  if (selectBtn) {
    selectBtn.style.display = checked > 0 ? 'flex' : 'none';
  }
  const qualityBtn = $('check-quality-btn');
  // Stays while running, so it can still be stopped. Not for a YouTube list,
  // which downloads through YouTube only.
  const offerQuality = (checked > 0 && !isYouTubeLink(currentUrl)) || qualityRun;
  if (qualityBtn) qualityBtn.style.display = offerQuality ? 'flex' : 'none';
}
// 1. Handling Ricerche Recenti nel LocalStorage
function loadRecentSearches() {
    try {
        const list = JSON.parse(localStorage.getItem('recent_searches') || '[]');
        return Array.isArray(list) ? list.filter(s => typeof s === 'string') : [];
    } catch (e) {
        return [];
    }
}

function storeRecentSearches(list) {
    try { localStorage.setItem('recent_searches', JSON.stringify(list)); } catch (e) { /* private mode */ }
}

// Searching runs as you type, so a query is kept once typing settles (or on
// Enter). Typing "tayl" then "taylor swift" keeps only the finished query:
// an entry the new one extends is dropped, case-insensitively.
function saveRecentSearch(query) {
    query = String(query || '').trim();
    if (query.length < 2) return;
    const lower = query.toLowerCase();
    let searches = loadRecentSearches().filter(s => {
        const other = s.toLowerCase();
        return other !== lower && !lower.startsWith(other);
    });
    searches.unshift(query);
    storeRecentSearches(searches.slice(0, 15));
}

function removeRecentSearch(query) {
    storeRecentSearches(loadRecentSearches().filter(s => s !== query));
    renderRecentSearches();
}

function renderRecentSearches() {
    const searches = loadRecentSearches();
    const grid = $('recent-grid');
    grid.innerHTML = '';
    // Chips that wrap, not one full-width row per search: a past query is
    // two or three words, and giving each of them a row of its own pushed
    // everything below the fold to list five words. See #recent-grid.searches
    // in css/views/home.css — the same grid is a track-artwork grid for fetches.
    grid.classList.add('searches');
    const label = $('recent-wrap').querySelector('.recent-label');
    if (label) label.textContent = 'RECENT SEARCHES';

    searches.forEach(q => {
        const chip = document.createElement('button');
        chip.type = 'button';
        chip.className = 'search-chip';
        chip.title = q;
        // Same stroke icon as the search-mode toggle, not an emoji: it sits
        // in a themed chip and has to take its colour from the theme.
        chip.innerHTML = `<span class="rc-search-icon"><svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="11" cy="11" r="7"/><path d="M21 21l-4.35-4.35"/></svg></span><span class="search-chip-text">${escHtml(q)}</span><span class="search-chip-remove" role="button" tabindex="0" aria-label="Remove this search" title="Remove">✕</span>`;
        chip.onclick = (e) => {
            if (e.target.closest('.search-chip-remove')) {
                e.stopPropagation();
                removeRecentSearch(q);
                return;
            }
            $('urlInput').value = q;
            $('urlInput').dispatchEvent(new Event('input'));
        };
        grid.appendChild(chip);
    });
    if (!searches.length) {
        grid.innerHTML = '<div class="search-chip-empty">Your searches will appear here.</div>';
    }
}

// What an artist's page adds below its card (tabs, Latest Release / Top
// Songs, About): it outlived the card, so a search showed the last artist's
// sections under its own results.
function clearArtistPageParts() {
  document.getElementById('artist-tabs-section')?.remove();
  document.querySelectorAll('.artist-highlights, #artist-about, #artist-overview').forEach(el => el.remove());
  setArtistOverviewMode(false);
  setArtistHero(false);
}

function toggleSearchMode() {
    clearSearchUI();
    clearTimeout(_searchDebounceTimer);
    _searchDebounceTimer = null;
    
    // Resetta le variabili del typewriter
    phIsDeleting = false;
    phCharIndex = 0;
    phIndex = 0;
    clearTimeout(phTimeout);

    const toggle = $('searchModeToggle');
    const input = $('urlInput');
    const mode = $('searchMode');
    const label = $('searchModeText');
    const fetchBtn = $('fetchBtn');

    if (mode.value === 'link') {
        mode.value = 'search';
        syncModeSeg();
        toggle.classList.add('active');
        label.textContent = 'Search';
        toggle.title = 'Switch to Fetch Mode';
        syncSearchSourceVisibility();

        fetchBtn.style.display = 'none';
        renderRecentSearches();
        
        input.placeholder = searchPlaceholderLinks[0];
        // A link left in the field is not a search: start from empty.
        if (/^(https?:|spotify:)/i.test(input.value.trim())) input.value = '';
        $('track-table-wrap')?.classList.add('hidden');
        $('track-controls')?.classList.add('hidden');
        $('album-card')?.classList.add('hidden');
        clearArtistPageParts();
    } else {
        mode.value = 'link';
        // Search words left in the field are not a link: start from empty.
        if (input.value.trim() && !/^(https?:|spotify:)/i.test(input.value.trim())) input.value = '';
        syncModeSeg();
        toggle.classList.remove('active');
        label.textContent = 'Fetch';
        toggle.title = 'Switch to Search Mode';
        syncSearchSourceVisibility();

        fetchBtn.style.display = 'inline-flex';
        
        const rl = $('recent-wrap').querySelector('.recent-label');
        if (rl) rl.textContent = 'RECENT FETCHES';
        if (window.pywebview?.api) window.pywebview.api.get_history().then(renderRecent);
        
        input.placeholder = placeholderLinks[0];
    }
    runTypewriter();
}

// ── Search source (Spotify or a catalogue extension) ─────────────────────────
function currentSearchSource() {
  return $('searchSource')?.value || 'spotify';
}

function currentSearchSourceLabel() {
  const sel = $('searchSource');
  return sel?.selectedOptions?.[0]?.textContent || 'Spotify';
}

function syncSearchSourceVisibility() {
  const sel = $('searchSource');
  if (!sel) return;
  const show = $('searchMode')?.value === 'search' && sel.options.length > 1;
  sel.classList.toggle('hidden', !show);
}

// ── Metadata priority ───────────────────────────────────────────────────────
// Settings › Metadata Priority: Spotify and the catalogue extensions in the
// order they are asked. Search starts on the first one, and Home's
// recommendations come from the first one that has a feed, until a source is
// picked by hand there; reordering the list makes both follow it again.
const METADATA_PRIORITY_KEY = 'mornye.metadataPriority';
function metadataPriority() {
  try {
    const list = JSON.parse(localStorage.getItem(METADATA_PRIORITY_KEY) || '[]');
    return Array.isArray(list) ? list.filter(x => typeof x === 'string') : [];
  } catch (e) { return []; }
}
// `list` in priority order; ones the saved order does not name keep their
// own order after the named ones.
function byMetadataPriority(list, idOf = s => s.id) {
  const order = metadataPriority();
  const rank = id => { const i = order.indexOf(id); return i < 0 ? order.length : i; };
  return list.map((s, i) => [s, i])
    .sort((a, b) => rank(idOf(a[0])) - rank(idOf(b[0])) || a[1] - b[1])
    .map(x => x[0]);
}

function renderMetadataPriority(sources) {
  const el = $('metadata-priority-list');
  if (!el || !Array.isArray(sources)) return;
  el.innerHTML = byMetadataPriority(sources).map((s, i) => `
    <div class="sort-item" data-value="${escHtml(s.id)}">
      <span class="priority-num">${i + 1}</span>
      <span class="drag-h" aria-hidden="true">⠿</span>
      <span class="svc-name">${escHtml(s.label)}</span>
      <span class="mp-moves">
        <button type="button" class="mp-move" data-mp-move="-1" ${i === 0 ? 'disabled' : ''} aria-label="Move ${escHtml(s.label)} up" title="Move up">↑</button>
        <button type="button" class="mp-move" data-mp-move="1" ${i === sources.length - 1 ? 'disabled' : ''} aria-label="Move ${escHtml(s.label)} down" title="Move down">↓</button>
      </span>
    </div>`).join('');
  if (!el.dataset.sortable) {
    el.dataset.sortable = '1';
    el.addEventListener('dragend', () => saveMetadataPriority());
    el.addEventListener('click', e => {
      const b = e.target.closest('[data-mp-move]');
      if (!b) return;
      const item = b.closest('.sort-item');
      const sibling = Number(b.dataset.mpMove) < 0 ? item.previousElementSibling : item.nextElementSibling;
      if (!sibling) return;
      if (Number(b.dataset.mpMove) < 0) el.insertBefore(item, sibling); else el.insertBefore(sibling, item);
      saveMetadataPriority();
      el.querySelector(`.sort-item[data-value="${CSS.escape(item.dataset.value)}"] [data-mp-move="${b.dataset.mpMove}"]:not(:disabled)`)?.focus();
    });
  }
  // The list's own drag handlers once; the rows of each render after that.
  if (el._apply) el._apply(); else el._apply = makeSortable(el);
}

function saveMetadataPriority() {
  const el = $('metadata-priority-list');
  const order = [...el.querySelectorAll('.sort-item')].map(i => i.dataset.value);
  if (JSON.stringify(order) === JSON.stringify(metadataPriority())) { renumberMetadataPriority(); return; }
  try {
    localStorage.setItem(METADATA_PRIORITY_KEY, JSON.stringify(order));
    // Search and Home follow the new order again, over a source picked by hand.
    localStorage.removeItem('searchSource');
    localStorage.removeItem(EXPLORE_SOURCE_KEY);
  } catch (e) { /* private mode */ }
  renumberMetadataPriority();
  loadSearchSources();
  if (typeof loadExploreData === 'function' && $('explore-sections')?.childElementCount) loadExploreData({ quiet: true });
}

function renumberMetadataPriority() {
  const items = [...$('metadata-priority-list').querySelectorAll('.sort-item')];
  items.forEach((item, i) => {
    item.querySelector('.priority-num').textContent = i + 1;
    item.querySelector('[data-mp-move="-1"]').disabled = i === 0;
    item.querySelector('[data-mp-move="1"]').disabled = i === items.length - 1;
  });
}

async function loadSearchSources() {
  const sel = $('searchSource');
  if (!sel || !window.pywebview?.api?.get_metadata_sources) return;
  let sources = [];
  try {
    sources = await window.pywebview.api.get_metadata_sources();
  } catch (e) {
    return;
  }
  if (!Array.isArray(sources) || !sources.length) return;
  renderMetadataPriority(sources);
  sources = byMetadataPriority(sources);
  let saved = sources[0].id;
  try { saved = localStorage.getItem('searchSource') || saved; } catch (e) {}
  sel.innerHTML = '';
  sources.forEach(s => {
    const opt = document.createElement('option');
    opt.value = s.id;
    opt.textContent = s.label;
    sel.appendChild(opt);
  });
  sel.value = sources.some(s => s.id === saved) ? saved : sources[0].id;
  syncSearchSourceVisibility();
  if ($('searchMode')?.value === 'search') updateSearchMode();
}

function onSearchSourceChange() {
  try { localStorage.setItem('searchSource', currentSearchSource()); } catch (e) {}
  if ($('searchMode')?.value !== 'search') return;
  $('urlInput').placeholder = `Search ${currentSearchSourceLabel()} with keywords, artist or track name…`;
  // Re-run the query already typed, against the new source.
  _lastSearchQuery = '';
  $('urlInput').dispatchEvent(new Event('input'));
}

function updateSearchMode() {
  syncModeSeg();
  const mode = $('searchMode').value;
  const input = $('urlInput');
  const toggle = $('searchModeToggle');
  const label = $('searchModeText');
  syncSearchSourceVisibility();

  if (mode === 'search') {
    // Text mode: stop the animation and set the fixed text
    clearTimeout(phTimeout);
    input.placeholder = `Search ${currentSearchSourceLabel()} with keywords, artist or track name…`;
    toggle.classList.add('active');
    label.textContent = 'Search';
    toggle.title = 'Switch to Fetch Mode';
    $('track-table-wrap')?.classList.add('hidden');
    $('track-controls')?.classList.add('hidden');
    $('album-card')?.classList.add('hidden');
  } else {
    // Link mode: reset and restart the animation
    toggle.classList.remove('active');
    label.textContent = 'Fetch';
    toggle.title = 'Switch to Search Mode';
    
    phIsDeleting = false;
    phCharIndex = 0;
    clearTimeout(phTimeout);
    runTypewriter();
  }
}

function renderCodeResults(results) {
  const container = $('track-rows');
  container.innerHTML = '';
  if (!results || results.length === 0) {
    container.innerHTML = `<div class="queue-empty">No matches found.</div>`;
    $('track-controls').classList.add('hidden');
    $('track-table-wrap').classList.remove('hidden');
    return;
  }
  results.forEach((r, idx) => {
    const row = document.createElement('div');
    row.className = 'track-row';
    row.id = `code-row-${idx}`;
    const pathHtml = `<div class="u-ff-jetbrains-mono-monospace u-c-text2 u-fs-12">${escHtml(r.path)}:${r.line}</div>`;
    const snippet = `<pre class="u-ws-pre-wrap u-m-6-0-0 u-c-text u-fs-13">${escHtml(r.snippet)}</pre>`;
    row.innerHTML = `
      <div class="u-p-10-12 u-grid-column-1-n1">
        ${pathHtml}
        ${snippet}
      </div>
    `;
    container.appendChild(row);
  });
  // hide album/track UI and show the code results area
  $('track-controls').classList.add('hidden');
  $('track-table-wrap').classList.remove('hidden');
}

window.app_handle_provider_search_results = function(results) {
  // An answer to a search that has since been replaced — typed over, its
  // source switched, its box cleared — must not paint over the newer one.
  if (!isCurrentSearchRequest(results)) return;
  const isSearchMode = $('searchMode')?.value === 'search';
  if (!isSearchMode) {
    return;
  }
  // The results are the answer: take down the "fetching metadata…" notice
  // onFetch() raised and unlock the bar and the recents. This branch used
  // to clear only isFetchingData and the Fetch button, so the notice stayed
  // in the corner over the results until the next fetch replaced it.
  setFetchingState('hide');

  // ── Build data ────────────────────────────────────────────────────────────
  const allItems = [
    ...(results.tracks   || []).map(i => ({ ...i, _kind: 'track' })),
    ...(results.albums   || []).map(i => ({ ...i, _kind: 'album' })),
    ...(results.artists  || []).map(i => ({ ...i, _kind: 'artist' })),
    ...(results.playlists|| []).map(i => ({ ...i, _kind: 'playlist' })),
  ];
  const counts = {
    all:      allItems.length,
    track:    (results.tracks    || []).length,
    album:    (results.albums    || []).length,
    artist:   (results.artists   || []).length,
    playlist: (results.playlists || []).length,
  };

  // ── State ─────────────────────────────────────────────────────────────────
  let activeTab = 'track';
  let filterVal = '';

  // ── Helpers ───────────────────────────────────────────────────────────────
  function fmtMs(ms) {
    if (!ms) return '';
    const s = Math.round(ms / 1000);
    return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`;
  }

  function defaultIcon(kind) {
    return kind === 'artist' ? '👤' : kind === 'album' ? '💿' : kind === 'playlist' ? '📋' : '🎵';
  }

  function resolveSearchImage(value) {
    if (!value) return '';
    if (typeof value === 'string') return value;
    if (Array.isArray(value)) {
      for (const entry of value) {
        const resolved = resolveSearchImage(entry);
        if (resolved) return resolved;
      }
      return '';
    }
    if (typeof value === 'object') {
      return value.url || value.src || value.href || '';
    }
    return '';
  }

  function makeItemHTML(item) {
    const url  = item.external_url || item.external_urls || '';
    const img  = artSized(resolveSearchImage(item.cover_url || item.cover || item.image || item.images), 160);
    const name = escHtml(item.name || item.title || '');
    const meta = escHtml(item.artists || item.artist || item.owner || '');
    const dur  = item._kind === 'track' ? fmtMs(item.duration_ms) : '';
    const typeLabel = item._kind === 'artist' ? 'Artist' : '';
    const thumbClass = item._kind === 'artist' ? 'search-result-thumbnail artist-thumb' : 'search-result-thumbnail';
    // Debug log per gli artisti
    if (item._kind === 'artist') {
      console.log('[Artist] Name:', name, 'cover_url:', item.cover_url, 'images:', item.images, 'cover:', item.cover, 'image:', item.image, 'full item:', item);
    }
    const row = `
      <div class="search-result-item" role="button" tabindex="0" data-activate data-url="${escHtml(url)}" data-name="${name}|${meta}">
        <div class="${thumbClass}">
          ${img ? `<img src="${escHtml(img)}" alt="" data-onerror="this.parentElement.innerHTML='${defaultIcon(item._kind)}'">` : defaultIcon(item._kind)}
        </div>
        <div class="search-result-info">
          <div class="search-result-title">${name}</div>
          ${typeLabel ? `<div class="search-result-meta">${typeLabel}</div>` : ''}
          ${meta && typeLabel ? `<div class="search-result-meta">${meta}</div>` : meta ? `<div class="search-result-meta">${meta}</div>` : ''}
        </div>
        ${dur ? `<span class="sr-duration">${dur}</span>` : ''}
      </div>`;
    if (item._kind !== 'playlist' || !url) return row;
    return `
      <div class="search-result-playlist-row">
        ${row}
        <button type="button" class="act-btn secondary sr-import-playlist"
                data-import-search-playlist data-url="${escHtml(url)}" data-name="${name}">
          Import playlist
        </button>
      </div>`;
  }

  // ── Render ────────────────────────────────────────────────────────────────
  const container = $('text-search-results');
  container.innerHTML = '';

  const panel = document.createElement('div');
  panel.className = 'sr-panel';

  // Tab bar
  const tabBar = document.createElement('div');
  tabBar.className = 'sr-tab-bar';
  const tabs = [
    { id: 'track',    label: 'Tracks' },
    { id: 'album',    label: 'Albums' },
    { id: 'artist',   label: 'Artists' },
    { id: 'playlist', label: 'Playlists' },
  ];
  tabs.forEach(t => {
    const btn = document.createElement('button');
    btn.className = 'sr-tab' + (t.id === activeTab ? ' active' : '');
    btn.dataset.tab = t.id;
    btn.innerHTML = `${t.label}<span class="sr-tab-badge">${counts[t.id]}</span>`;
    btn.onclick = () => {
      activeTab = t.id;
      tabBar.querySelectorAll('.sr-tab').forEach(b => b.classList.remove('active'));
      btn.classList.add('active');
      renderList();
    };
    tabBar.appendChild(btn);
  });
  panel.appendChild(tabBar);

  // Filter row
  const filterRow = document.createElement('div');
  filterRow.className = 'sr-filter-row';
  const filterInp = document.createElement('input');
  filterInp.className = 'sr-filter-input';
  filterInp.placeholder = 'Filter results…';
  filterInp.oninput = () => { filterVal = filterInp.value.toLowerCase(); renderList(); };
  filterRow.appendChild(filterInp);
  panel.appendChild(filterRow);

  // Content area
  const contentArea = document.createElement('div');
  contentArea.className = 'sr-tab-content';
  panel.appendChild(contentArea);

  container.appendChild(panel);

  function renderList() {
    let items = activeTab === 'all' ? allItems : allItems.filter(i => i._kind === activeTab);
    if (filterVal) {
      items = items.filter(i => {
        const name = (i.name || i.title || '').toLowerCase();
        const meta = (i.artists || i.artist || i.owner || '').toLowerCase();
        return name.includes(filterVal) || meta.includes(filterVal);
      });
    }
    if (!items.length) {
      contentArea.innerHTML = `<div class="search-result-empty">No results found.</div>`;
      return;
    }
    contentArea.innerHTML = items.slice(0, 100).map(makeItemHTML).join('');
    // Attach click → auto-switch to fetch mode + load
    contentArea.querySelectorAll('.search-result-item').forEach(el => {
      el.onclick = () => onSearchResultClick(el.dataset.url);
    });
    contentArea.querySelectorAll('[data-import-search-playlist]').forEach(button => {
      button.onclick = event => {
        event.preventDefault();
        event.stopPropagation();
        importPlayerPlaylistSearchResult(button);
      };
    });
  }

  renderList();

  $('text-search-container').classList.remove('hidden');
  $('track-table-wrap').classList.add('hidden');
};

// Click on a search result: switch to link mode, populate URL, fetch
function onSearchResultClick(url) {
  if (!url) return;
  // Switch to link mode if still in search mode
  const hiddenMode = $('searchMode');
  if (hiddenMode && hiddenMode.value === 'search') {
    hiddenMode.value = 'link';
    updateSearchMode();
  }
  $('urlInput').value = url;
  onFetch();
}

async function importPlayerPlaylistSearchResult(button) {
  const url = button.dataset.url;
  button.disabled = true;
  try {
    const result = await window.pywebview?.api?.fetch_player_playlist_search_import?.(url);
    if (!result || result.status !== 'ok') {
      toastMgr.error(result?.error || 'Could not fetch the playlist.');
      return;
    }
    await importPlaylistCollection({
      name: result.name || button.dataset.name || '',
      description: result.description || '',
      cover: result.cover || '',
      tracks: result.tracks || [],
      sourceUrl: url,
    });
  } catch (e) {
    toastMgr.error(e?.message || 'Could not fetch the playlist.');
  } finally {
    button.disabled = false;
  }
}

// "Import playlist" beside Download All, on a playlist opened from a link
// or a search: the Player gets the same name, description, cover and every
// song. Songs not in the library are kept and labelled "Not downloaded".
function renderImportPlaylistButton() {
  renderSaveM3uButton();
  document.getElementById('import-playlist-btn')?.remove();
  const actions = $('album-actions');
  if (!actions || detectUrlType(currentUrl) !== 'playlist') return;
  const btn = document.createElement('button');
  btn.id = 'import-playlist-btn';
  btn.type = 'button';
  btn.className = 'act-btn secondary';
  // data-tip is the hover bubble (the round header buttons have no visible
  // label); the longer wording stays as the accessible name.
  btn.setAttribute('aria-label', 'Copy this playlist into the Player: cover, description and every song');
  btn.dataset.tip = 'Import into the Player';
  btn.innerHTML = `<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M21 15V6"/><path d="M18.5 18a2.5 2.5 0 1 0 0-5 2.5 2.5 0 0 0 0 5z"/><path d="M12 12H3"/><path d="M16 6H3"/><path d="M12 18H3"/></svg> Import playlist`;
  btn.onclick = () => importFetchedPlaylist(btn);
  const cli = actions.querySelector('[data-onclick*="CliCommand"], .cli-btn');
  cli ? actions.insertBefore(btn, cli) : actions.appendChild(btn);
}

// "Save .m3u8" beside Download All, on a playlist: rebuilds the playlist file
// (deleted by mistake, or never written) from the tracks already in the
// download folder, where a download would have put it — nothing is fetched.
function renderSaveM3uButton() {
  document.getElementById('save-m3u-btn')?.remove();
  const actions = $('album-actions');
  if (!actions || detectUrlType(currentUrl) !== 'playlist') return;
  const btn = document.createElement('button');
  btn.id = 'save-m3u-btn';
  btn.type = 'button';
  btn.className = 'act-btn secondary';
  btn.setAttribute('aria-label', 'Write this playlist\u2019s .m3u8 file from the tracks already downloaded');
  btn.dataset.tip = 'Save the playlist file (.m3u8)';
  btn.innerHTML = `<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><polyline points="14 2 14 8 20 8"/><line x1="8" y1="13" x2="16" y2="13"/><line x1="8" y1="17" x2="13" y2="17"/></svg> Save .m3u8`;
  btn.onclick = () => savePlaylistM3u(btn);
  const cli = actions.querySelector('[data-onclick*="CliCommand"], .cli-btn');
  cli ? actions.insertBefore(btn, cli) : actions.appendChild(btn);
}

async function savePlaylistM3u(btn) {
  if (!currentTracks.length) {
    toastMgr.error('Wait for the playlist\u2019s tracks to load.');
    return;
  }
  if (!window.pywebview?.api?.save_playlist_m3u) return;
  setTaBtnState(btn, 'loading');
  try {
    const res = await window.pywebview.api.save_playlist_m3u(
      buildConfig(), currentTracks[0]?.list_id ?? null);
    if (res?.ok) {
      setTaBtnState(btn, 'success');
      const missing = (res.total || 0) - (res.found || 0);
      toastMgr.success(missing > 0
        ? `Playlist file saved with ${res.found} of ${res.total} tracks (${missing} not downloaded yet).`
        : `Playlist file saved with all ${res.found} tracks.`);
      logMessage(`Playlist file saved: ${res.path}`, 'ok');
    } else {
      setTaBtnState(btn, 'error');
      toastMgr.error(res?.error || 'Could not write the playlist file.');
    }
  } catch (e) {
    setTaBtnState(btn, 'error');
    toastMgr.error('Could not write the playlist file: ' + e);
  } finally {
    resetTaBtnAfter(btn, 2500);
  }
}

async function importFetchedPlaylist(button) {
  if (!currentTracks.length) {
    toastMgr.error('Wait for the playlist\u2019s tracks to load.');
    return;
  }
  button.disabled = true;
  try {
    await importPlaylistCollection({
      name: g_albumImport.title,
      description: g_albumImport.description,
      cover: g_albumImport.cover,
      tracks: currentTracks.map(t => ({
        title: t.title || t.name || '',
        artists: t.artists || t.artist || '',
        album: t.album || t.album_name || '',
        duration_ms: t.duration_ms || 0,
        isrc: t.isrc || '',
        external_url: t.external_url || t.externalUrl || t.link || '',
      })),
      sourceUrl: currentUrl,
    });
  } finally {
    button.disabled = false;
  }
}

//: Casefolded title without "(feat. …)", for matching files to songs.
// Same shape as core/playlist_sync.bare_title(): accents, a guest credit in
// or out of brackets and a remaster / album-version suffix leave the song
// the same, so "Halo - 2011 Remaster" on disk links to a playlist's "Halo".
// "Live", "Remix", "Acoustic" stay: those are other recordings.
function playlistMatchTitle(text) {
  const noise = /\s*[([-]?\s*(?:(?:\d{4}\s+)?re-?master(?:ed)?(?:\s+version)?(?:\s+\d{4})?|album\s+version|original\s+version|original\s+mix|bonus\s+track|single\s+version)\s*[)\]]?\s*$/i;
  let title = String(text || '')
    .normalize('NFKD').replace(/\p{M}+/gu, '')
    .replace(/\s*[([](?:feat|ft|featuring|with)\b\.?[^)\]]*[)\]]/gi, '')
    .replace(/(?:\s-\s*|\s)(?:feat|ft|featuring)\b\.?.*$/i, '');
  for (let i = 0; i < 3; i++) {
    const stripped = title.replace(noise, '');
    if (stripped === title) break;
    title = stripped;
  }
  return title
    .toLowerCase()
    .replace(/[^\p{L}\p{N}\s]/gu, ' ')
    .replace(/\s+/g, ' ')
    .trim();
}

// Only the library files that could be one of `tracks` travel to the
// server, which makes the final choice (core matching in
// api_mixins/player_playlists.py).
function playlistLibraryCandidates(tracks) {
  const isrcs = new Set(tracks.map(t => String(t.isrc || '').toUpperCase()).filter(Boolean));
  const titles = new Set(tracks.map(t => playlistMatchTitle(t.title)).filter(Boolean));
  return lib.items
    .filter(t => (t.isrc && isrcs.has(String(t.isrc).toUpperCase())) || titles.has(playlistMatchTitle(t.title)))
    .map(t => ({ path: t.path, title: t.title, artist: t.artist, album: t.album, duration_s: t.duration_s, isrc: t.isrc || '' }));
}

// `sourceUrl` is the provider playlist: the imported copy follows it and
// gets the songs added there later (syncFollowedPlaylists).
async function importPlaylistCollection({ name, description, cover, tracks, sourceUrl }) {
  if (!tracks?.length) {
    toastMgr.error('The playlist has no tracks to import.');
    return;
  }
  const res = await apiSafe(window.pywebview?.api?.import_player_playlist_collection?.(
    name || 'Imported playlist',
    description || '',
    cover || '',
    tracks,
    playlistLibraryCandidates(tracks),
    '',
    /^https?:\/\//i.test(sourceUrl || '') ? sourceUrl : ''
  ));
  if (!res || res.status !== 'ok') {
    toastMgr.error(res?.error || 'Could not import the playlist.');
    return;
  }
  await refreshPlayerPlaylists(res.playlist.id);
  const missing = res.not_downloaded
    ? ` · ${res.not_downloaded} not downloaded`
    : '';
  toastMgr.success(`Imported "${res.playlist.name}": ${res.imported} tracks${missing}.`);
}

// Playlists imported from a provider follow it: the songs added there since
// the last check are appended (as "Not downloaded" until they are in the
// library). Checked when the Player opens and every hour after, each
// playlist at most every PLAYLIST_SYNC_EVERY_MS; `ids` forces those now.
const PLAYLIST_SYNC_EVERY_MS = 6 * 60 * 60 * 1000;
let playlistSyncBusy = false;
let playlistSyncTimer = null;
async function syncFollowedPlaylists(ids) {
  const api = window.pywebview?.api;
  if (playlistSyncBusy || !api?.sync_player_playlist) return;
  const now = Date.now();
  const due = lib.playlists.filter(p => p.source_url && (ids
    ? ids.includes(p.id)
    : now - (p.synced_at || 0) * 1000 >= PLAYLIST_SYNC_EVERY_MS));
  if (!due.length) return;
  playlistSyncBusy = true;
  let added = 0;
  let removed = 0;
  const grown = [];
  try {
    for (const playlist of due) {
      try {
        const res = await api.sync_player_playlist(playlist.id);
        if (res?.status !== 'ok') {
          if (ids) toastMgr.error(res?.error || `Could not update "${playlist.name}".`);
          continue;
        }
        if (res.added) { added += res.added; grown.push(res.playlist?.name || playlist.name); }
        removed += res.removed || 0;
      } catch (e) {
        if (ids) toastMgr.error(e?.message || `Could not update "${playlist.name}".`);
      }
    }
  } finally {
    playlistSyncBusy = false;
  }
  if (removed) toastMgr.info(`${plural(removed, 'repeated song')} removed.`);
  if (added) {
    await refreshPlayerPlaylists(lib.playlist || undefined);
    linkPlaylistTracksToLibrary();
    toastMgr.success(grown.length === 1
      ? `"${grown[0]}": ${plural(added, 'new song')} added.`
      : `${plural(added, 'new song')} added to ${grown.length} playlists.`);
  } else if (removed) {
    await refreshPlayerPlaylists(lib.playlist || undefined);
  } else if (ids) {
    await refreshPlayerPlaylists(lib.playlist || undefined);
    toastMgr.info('The playlist is up to date.');
  }
}
function startPlaylistSync() {
  syncFollowedPlaylists();
  if (!playlistSyncTimer) playlistSyncTimer = setInterval(() => syncFollowedPlaylists(), 60 * 60 * 1000);
}

// A track link without the share junk (?si=…) two copies of it differ by:
// host and path. '' when it is not a link.
function playlistTrackLink(url) {
  try {
    const u = new URL(String(url || '').trim());
    if (!/^https?:$/.test(u.protocol)) return '';
    return u.host.toLowerCase() + u.pathname.replace(/\/+$/, '');
  } catch (e) {
    return '';
  }
}

// The artists of a credit, folded like titles. "Unknown Artist" and the
// like are what a list writes when it does not know: no artist at all.
function playlistArtistNames(text) {
  return new Set(String(text || '')
    .split(/\s*(?:,|&|;|\/|\bfeat\.?|\bft\.?|\bx\b|\band\b)\s*/i)
    .map(playlistMatchTitle)
    .filter(n => n && !['unknown', 'unknown artist', 'various', 'various artists'].includes(n)));
}

// Which library files hold the not-downloaded playlist songs `remote`: the
// file downloaded from the song's link (its URL tag), the same ISRC, else
// the same title with an artist in common and a duration within 10 s. A
// file with no tags shows its file name, "Title - Artist" in Mornye's
// naming, so that name stands in for them. Returns [{ key, track }] for
// link_player_playlist_tracks.
function playlistLibraryLinks(remote, items) {
  const byLink = new Map();
  const byIsrc = new Map();
  const byTitle = new Map();
  for (const t of items) {
    const link = playlistTrackLink(t.source_url);
    if (link && !byLink.has(link)) byLink.set(link, t);
    if (t.isrc) byIsrc.set(String(t.isrc).toUpperCase(), t);
    let title = t.title;
    let artist = t.artist;
    const stem = String(t.path || '').split(/[\\/]/).pop().replace(/\.[^.]*$/, '');
    const cut = !artist && title === stem ? String(title || '').lastIndexOf(' - ') : -1;
    if (cut > 0) { artist = title.slice(cut + 3); title = title.slice(0, cut); }
    const key = playlistMatchTitle(title);
    if (!key) continue;
    if (!byTitle.has(key)) byTitle.set(key, []);
    byTitle.get(key).push({ t, names: playlistArtistNames(artist) });
  }
  const links = [];
  const seen = new Set();
  for (const t of remote) {
    if (seen.has(t.path)) continue;
    seen.add(t.path);
    let hit = byLink.get(playlistTrackLink(t.source_url))
      || (t.isrc ? byIsrc.get(String(t.isrc).toUpperCase()) : null);
    const key = playlistMatchTitle(t.title);
    if (!hit && key && key !== 'unknown') {
      const want = playlistArtistNames(t.artist);
      hit = (byTitle.get(key) || []).find(({ t: c, names }) =>
        (!want.size || [...want].some(n => names.has(n)))
          && (!t.duration_s || !c.duration_s || Math.abs(c.duration_s - t.duration_s) <= 10))?.t;
    }
    if (hit) links.push({ key: t.path, track: { path: hit.path, title: hit.title, artist: hit.artist, album: hit.album, duration_s: hit.duration_s, isrc: hit.isrc || '' } });
  }
  return links;
}

// Songs a playlist lists as "Not downloaded" that are now in the library
// are pointed at their file (playlistLibraryLinks).
let playlistLinkBusy = false;
async function linkPlaylistTracksToLibrary() {
  if (playlistLinkBusy || !lib.items.length || !lib.playlists.length) return;
  const remote = lib.playlists.flatMap(p => p.tracks.filter(t => t.downloaded === false));
  if (!remote.length) return;
  const links = playlistLibraryLinks(remote, lib.items);
  if (!links.length) return;
  playlistLinkBusy = true;
  try {
    const res = await window.pywebview?.api?.link_player_playlist_tracks?.(links);
    if (res?.status === 'ok' && res.linked) await refreshPlayerPlaylists(lib.playlist || undefined);
  } catch (e) {
    console.warn('[playlists] could not link downloaded tracks:', e);
  } finally {
    playlistLinkBusy = false;
  }
}

// ── Error states ─────────────────────────────────────────────────────────────
// Turns a backend error into something a person can act on. The commonest one
// on a fresh install is a missing extension ("The optional utilities extension
// is not installed; '…' requires 'utilities.sflx' …"): that is not a network
// problem, and saying "check your connection" sent people the wrong way.
function describeError(message, what) {
  const text = String(message || '').trim();
  const missing = text.match(/optional (\S+) extension is not installed/i)
    || text.match(/requires '([\w-]+)\./i);
  if (missing || /no (provider|extension)s? (is |are )?installed/i.test(text)) {
    const name = missing ? missing[1] : '';
    const pretty = name ? name.charAt(0).toUpperCase() + name.slice(1) : '';
    return {
      kind: 'setup',
      title: pretty ? `${pretty} extension needed` : 'No extension installed',
      body: `${what} runs through extensions, and ${pretty ? `the ${pretty} one is not` : 'none is'} installed yet. `
        + 'Add one from Settings → Extensions, then try again.',
      action: { label: 'Open Extensions', onclick: 'openExtensionsSettings()' },
      detail: text,
    };
  }
  if (/does not implement \w+\(\)|No method: /i.test(text)) {
    return {
      kind: 'error',
      title: `${what} is not available here`,
      body: 'The extension behind this source has no such feature. Pick another source, or update the extension from Settings → Extensions.',
      action: { label: 'Open Extensions', onclick: 'openExtensionsSettings()' },
      detail: text,
    };
  }
  if (/timed? ?out|network|connection|ENOTFOUND|getaddrinfo|unreachable/i.test(text)) {
    return {
      kind: 'network',
      title: 'Could not reach the service',
      body: `${what} needs a connection, and the request did not get through. Check that you are online, then retry.`,
      detail: text,
    };
  }
  return {
    kind: 'error',
    title: `${what} failed`,
    body: text ? 'The provider answered with an error. The details are below and in Logs.' : 'Something went wrong. The details are in Logs.',
    detail: text,
  };
}

// `back`, when given, is the handler of a Back button: a failed search or
// link replaces Home's feed with this card, and Back puts the feed back.
function errorStateHTML(info, retry, back = '') {
  const icon = info.kind === 'setup'
    ? '<path d="M12 2v4"/><path d="M12 18v4"/><path d="m4.93 4.93 2.83 2.83"/><path d="m16.24 16.24 2.83 2.83"/><path d="M2 12h4"/><path d="M18 12h4"/><circle cx="12" cy="12" r="3"/>'
    : info.kind === 'network'
      ? '<path d="M5 12.55a11 11 0 0 1 14.08 0"/><path d="M1.42 9a16 16 0 0 1 21.16 0"/><path d="M8.53 16.11a6 6 0 0 1 6.95 0"/><line x1="12" y1="20" x2="12.01" y2="20"/><line x1="2" y1="2" x2="22" y2="22"/>'
      : '<circle cx="12" cy="12" r="10"/><line x1="12" y1="8" x2="12" y2="12"/><line x1="12" y1="16" x2="12.01" y2="16"/>';
  const buttons = [
    info.action ? `<button type="button" class="act-btn primary" data-onclick="${info.action.onclick}">${escHtml(info.action.label)}</button>` : '',
    retry ? `<button type="button" class="act-btn secondary" data-onclick="${retry}">Try again</button>` : '',
    back ? `<button type="button" class="act-btn secondary" data-onclick="${back}">Back</button>` : '',
  ].join('');
  return `<div class="error-state ${info.kind}" role="alert">
    <div class="es-icon" aria-hidden="true"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">${icon}</svg></div>
    <div class="es-title">${escHtml(info.title)}</div>
    <p class="es-body">${escHtml(info.body)}</p>
    ${buttons ? `<div class="es-actions">${buttons}</div>` : ''}
    ${info.detail ? `<details class="es-detail"><summary>Technical details</summary><code>${escHtml(info.detail)}</code></details>` : ''}
  </div>`;
}

function openExtensionsSettings() {
  switchView('settings');
  const btn = [...document.querySelectorAll('.stab')].find(b => b.textContent.trim() === 'Extensions');
  if (btn) switchTab('extensions', btn);
}

window.app_handle_provider_search_error = function(message) {
  if (message && typeof message === 'object') {
    if (!isCurrentSearchRequest(message)) return;
    message = message.message;
  }
  clearSearchUI();
  // 'hide', not 'error': the card below says what happened, and the generic
  // "Unable to retrieve data" toast on top of it said the same thing less well.
  setFetchingState('hide');
  const info = describeError(message, 'Search');
  $('track-rows').innerHTML = errorStateHTML(info, info.kind === 'setup' ? '' : 'onFetch()', 'closeAlbumCard()');
  $('track-controls').classList.add('hidden');
  $('track-table-wrap').classList.remove('hidden');
  // One error, one place (redesign §8): the card says it, the status line
  // under the search bar no longer repeats its title.
  setStatus('', false);
  // Quiet: into the Logs panel, without a second toast for the same failure.
  logMessage(`Provider search error: ${message}`, 'error-quiet');
  $('urlInput').disabled = false;
  $('fetchBtn').disabled = false;
};

// A link that could not be fetched (fetch_metadata in app.py). The loader
// showSkeletonTracks() put up made way for nothing before: it stayed, with
// Fetch disabled and the feed hidden. Now the same card as a failed search,
// with Try again and Back.
window.app_handle_fetch_error = function(payload) {
  const message = payload && typeof payload === 'object' ? payload.message : payload;
  setFetchingState('hide');
  clearSearchUI();
  $('album-card')?.classList.add('hidden');
  const info = describeError(message, 'This link');
  $('track-rows').innerHTML = errorStateHTML(info, info.kind === 'setup' ? '' : 'onFetch()', 'closeAlbumCard()');
  $('track-controls').classList.add('hidden');
  $('track-table-wrap').classList.remove('hidden');
  setStatus('', false);
  $('urlInput').disabled = false;
  $('fetchBtn').disabled = false;
};

function filterTracks() {
  const q = $('trackSearch').value.toLowerCase();
  document.querySelectorAll('.track-row').forEach(row => {
    const title  = row.querySelector('.tr-name')?.textContent?.toLowerCase()   || '';
    const artist = row.querySelector('.tr-artist')?.textContent?.toLowerCase() || '';
    row.style.display = (!q || title.includes(q) || artist.includes(q)) ? '' : 'none';
  });
}
function reverseTracks() {
  const c = $('track-rows'); const rows = [...c.children];
  rows.reverse().forEach(r => c.appendChild(r));
}
// The nearest ancestor that actually scrolls (the view, or the page).
function scrollParentOf(el) {
  for (let n = el?.parentElement; n; n = n.parentElement) {
    const oy = getComputedStyle(n).overflowY;
    if ((oy === 'auto' || oy === 'scroll') && n.scrollHeight > n.clientHeight) return n;
  }
  return document.scrollingElement || document.documentElement;
}

// Re-sorting rebuilds the table and the artist section above it. Without
// this the page shrinks for a moment, the browser clamps the scroll, and
// the list jumps: the sort box is put back where it was on screen.
let g_sortAnchor = null;
function sortTracks() {
  const box = $('sort-select');
  g_sortAnchor = box ? { el: box, top: box.getBoundingClientRect().top, scroller: scrollParentOf(box) } : null;
  _sortTracks();
}
function restoreSortAnchor() {
  const a = g_sortAnchor;
  g_sortAnchor = null;
  if (!a || !a.el.isConnected) return;
  const delta = a.el.getBoundingClientRect().top - a.top;
  if (Math.abs(delta) > 0.5) a.scroller.scrollTop += delta;
}
function _sortTracks() {
  const val = $('sort-select').value;
  const sorted = [...currentTracks]; // Always works on a copy
  
  // Restore the array using the hidden index saved previously
  if (val === 'default') { 
    sorted.sort((a, b) => a._originalIndex - b._originalIndex);
    renderTracks(sorted, 1); 
    return; 
  }
  
  const pc = t => parseInt(t.plays ?? t.playcount ?? t.playCount ?? t.plays_count ?? '0', 10) || 0;
  if (val === 'title_asc')     sorted.sort((a, b) => (a.title || '').localeCompare(b.title || ''));
  if (val === 'title_desc')    sorted.sort((a, b) => (b.title || '').localeCompare(a.title || ''));
  if (val === 'artist_asc')    sorted.sort((a, b) => (a.artist || a.artists || '').localeCompare(b.artist || b.artists || ''));
  if (val === 'artist_desc')   sorted.sort((a, b) => (b.artist || b.artists || '').localeCompare(a.artist || a.artists || ''));
  if (val === 'duration_asc')  sorted.sort((a, b) => (a.duration_ms || 0) - (b.duration_ms || 0));
  if (val === 'duration_desc') sorted.sort((a, b) => (b.duration_ms || 0) - (a.duration_ms || 0));
  if (val === 'plays_asc')     sorted.sort((a, b) => pc(a) - pc(b));
  if (val === 'plays_desc')    sorted.sort((a, b) => pc(b) - pc(a));
  renderTracks(sorted, 1);
}
