// js/radio.js — the Radio tab: live radio, podcasts and audiobooks
// (api_mixins/spoken.py, core/spoken.py), as the mobile app's Radio tab.
//
// Off until turned on in Settings → General → Podcasts and audiobooks; the
// sidebar's Radio row and Home's "New episodes" appear with it. Stations and
// episodes stream from their own addresses on the window's engine; books
// are files and play like songs. Episodes and books remember where they
// were left, books keep bookmarks.

const spoken = {
  status: null,
  tab: 'stations',
  popular: {},        // country code ('' = the world) → its most played stations
  countries: null,
  stationResults: null,
  stationQuery: '',
  stationTag: '',
  podcastResults: null,
  podcastQuery: '',
  show: null,
  book: null,
  lastSave: 0,
  pendingSeek: null,
};

const SPOKEN_SAVE_EVERY_MS = 10000;

function spokenApi() { return window.pywebview?.api; }

async function loadSpokenStatus() {
  const res = await apiSafe(spokenApi()?.spoken_status?.());
  if (res?.status !== 'ok') return null;
  spoken.status = res;
  applySpokenEnabled();
  loadPodcastDownloads();
  return res;
}

function spokenEnabled() { return !!spoken.status?.enabled; }

function applySpokenEnabled() {
  const on = spokenEnabled();
  $('nav-radio')?.classList.toggle('hidden', !on);
  const box = $('spoken-enabled');
  if (box) box.checked = on;
}

async function setSpokenEnabled(on) {
  const res = await apiSafe(spokenApi()?.spoken_set_enabled?.(!!on));
  if (res?.status !== 'ok') { toastMgr.error(res?.error || 'Could not change this setting.'); return; }
  spoken.status = res;
  applySpokenEnabled();
  if (typeof renderPersonalHome === 'function') renderPersonalHome({ force: true });
}

// ── The tab ──────────────────────────────────────────────────────────────────

function openRadio(tab) {
  switchView('radio');
  if (tab) setRadioTab(tab);
}

function setRadioTab(tab) {
  spoken.tab = tab;
  spoken.show = null;
  spoken.book = null;
  document.querySelectorAll('#view-radio .seg-tab').forEach(b => {
    const on = b.dataset.tab === tab;
    b.classList.toggle('active', on);
    b.setAttribute('aria-selected', on ? 'true' : 'false');
  });
  renderRadio();
}

async function initRadioView() {
  if (!spoken.status) await loadSpokenStatus();
  renderRadio();
}

function renderRadio() {
  if (!$('radio-body')) return;
  if (spoken.tab === 'podcasts') { if (spoken.show) renderPodcastShow(); else renderRadioPodcasts(); return; }
  if (spoken.tab === 'books') { if (spoken.book) renderAudiobook(); else renderRadioBooks(); return; }
  renderRadioStations();
}

function spokenDuration(s) {
  const t = Math.max(0, Math.round(Number(s) || 0));
  const h = Math.floor(t / 3600), m = Math.floor((t % 3600) / 60), sec = t % 60;
  return h ? `${h}:${String(m).padStart(2, '0')}:${String(sec).padStart(2, '0')}` : `${m}:${String(sec).padStart(2, '0')}`;
}

function spokenDate(ms) {
  if (!ms) return '';
  try { return new Date(ms).toLocaleDateString(undefined, { day: 'numeric', month: 'short', year: 'numeric' }); } catch (e) { return ''; }
}

function spokenArt(url, cls = 'radio-art') {
  return url && /^https?:\/\//.test(url)
    ? `<img class="${cls}" src="${escHtml(url)}" alt="" loading="lazy" referrerpolicy="no-referrer">`
    : `<span class="${cls} radio-art-blank" aria-hidden="true">♪</span>`;
}

// ── Live radio ───────────────────────────────────────────────────────────────

function stationSaved(st) { return (spoken.status?.stations || []).some(s => s.url === st.url); }

function stationRowHtml(st, list, i) {
  const meta = [st.country, (st.tags || []).slice(0, 3).join(', '), st.bitrate ? `${st.bitrate} kbps` : '', st.codec].filter(Boolean).join(' · ');
  const saved = stationSaved(st);
  return `<div class="radio-row" role="listitem">
    <button type="button" class="radio-play" data-radio-play="${list}:${i}" aria-label="Play ${escHtml(st.name)}">${spokenArt(st.favicon)}</button>
    <div class="radio-text"><div class="radio-title">${escHtml(st.name)}</div><div class="radio-sub">${escHtml(meta)}</div></div>
    <button type="button" class="act-btn secondary radio-save" data-radio-save="${list}:${i}">${saved ? 'Saved' : 'Save'}</button>
  </div>`;
}

function stationList(list) {
  if (list === 'saved') return spoken.status?.stations || [];
  if (list === 'results') return spoken.stationResults || [];
  if (list.startsWith('popular-')) return spoken.popular[list.slice(8)] || [];
  return [];
}

function stationListHtml(list, empty) {
  const stations = stationList(list);
  return stations.length ? stations.map((s, i) => stationRowHtml(s, list, i)).join('') : `<p class="radio-empty">${escHtml(empty)}</p>`;
}

// The country of the page's language ("it-IT" → IT), or '' when it names none.
function radioListenerCountry() {
  for (const tag of navigator.languages || [navigator.language || '']) {
    try {
      const region = new Intl.Locale(tag).maximize().region;
      if (/^[A-Z]{2}$/.test(region || '')) return region;
    } catch (e) { /* not a language tag */ }
  }
  return '';
}

// The country of Popular: the one chosen, else the language's ('' = the world).
function radioCountry() {
  const saved = spoken.status?.radio_country;
  return saved == null || saved === 'auto' ? radioListenerCountry() : saved;
}

let radioRegionNames = null;
function radioCountryName(code) {
  if (!code) return 'Worldwide';
  try {
    radioRegionNames ||= new Intl.DisplayNames(['en'], { type: 'region' });
    const name = radioRegionNames.of(code);
    if (name && name !== code) return name;
  } catch (e) { /* no Intl.DisplayNames */ }
  return spoken.countries?.find(c => c.code === code)?.name || code;
}

function radioCountryOptionsHtml(current) {
  const list = (spoken.countries || []).map(c => ({ code: c.code, name: radioCountryName(c.code) }));
  if (current && !list.some(c => c.code === current)) list.push({ code: current, name: radioCountryName(current) });
  list.sort((a, b) => a.name.localeCompare(b.name));
  return `<option value=""${current ? '' : ' selected'}>Worldwide</option>`
    + list.map(c => `<option value="${escHtml(c.code)}"${c.code === current ? ' selected' : ''}>${escHtml(c.name)}</option>`).join('');
}

function radioPopularTitle(code) {
  if (!code) return 'Popular worldwide';
  return code === radioListenerCountry() ? 'Popular near you' : `Popular in ${radioCountryName(code)}`;
}

function radioPopularHtml(code) {
  const list = `popular-${code}`;
  return spoken.popular[code]
    ? stationListHtml(list, code ? 'No stations here yet.' : 'The station directory cannot be reached.')
    : '<p class="radio-empty">Loading stations…</p>';
}

async function loadRadioPopular(code) {
  if (spoken.popular[code]) return;
  const res = await apiSafe(spokenApi()?.radio_top?.(40, code));
  spoken.popular[code] = res?.status === 'ok' ? res.stations : [];
  const box = document.querySelector(`#view-radio [data-radio-popular="${code}"]`);
  if (spoken.tab === 'stations' && box) {
    box.innerHTML = res?.status === 'ok'
      ? radioPopularHtml(code)
      : `<p class="radio-empty">${escHtml(res?.error || 'The station directory cannot be reached.')}</p>`;
  }
}

async function loadRadioCountries() {
  if (spoken.countries) return;
  const res = await apiSafe(spokenApi()?.radio_countries?.());
  if (res?.status !== 'ok') return;
  spoken.countries = res.countries;
  const sel = $('radio-country');
  if (sel && spoken.tab === 'stations') sel.innerHTML = radioCountryOptionsHtml(radioCountry());
}

async function setRadioCountry(code) {
  const res = await apiSafe(spokenApi()?.radio_set_country?.(code || ''));
  if (res?.status !== 'ok') { toastMgr.error(res?.error || 'Could not change the country.'); return; }
  if (spoken.status) spoken.status.radio_country = res.radio_country;
  renderRadioStations();
}

async function renderRadioStations() {
  const box = $('radio-body');
  const code = radioCountry();
  box.innerHTML = `
    <form class="radio-search" data-onsubmit="event.preventDefault(); searchRadioStations()">
      <input type="search" id="radio-station-q" placeholder="Search stations by name" aria-label="Search stations" value="${escHtml(spoken.stationQuery)}">
      <input type="text" id="radio-station-tag" placeholder="Genre (jazz, news…)" aria-label="Genre" value="${escHtml(spoken.stationTag)}">
      <button class="act-btn primary" type="submit">Search</button>
    </form>
    ${spoken.stationResults ? `<h3 class="radio-sec">Results</h3><div class="radio-list" role="list">${stationListHtml('results', 'No station matches.')}</div>` : ''}
    <h3 class="radio-sec">Saved stations</h3>
    <div class="radio-list" role="list">${stationListHtml('saved', 'Save a station to keep it here.')}</div>
    <div class="radio-sec-row">
      <h3 class="radio-sec">${escHtml(radioPopularTitle(code))}</h3>
      <select id="radio-country" class="radio-country" aria-label="Country" data-onchange="setRadioCountry(this.value)">${radioCountryOptionsHtml(code)}</select>
    </div>
    <div class="radio-list" role="list" data-radio-popular="${escHtml(code)}">${radioPopularHtml(code)}</div>
    ${code ? `<h3 class="radio-sec">Popular worldwide</h3>
    <div class="radio-list" role="list" data-radio-popular="">${radioPopularHtml('')}</div>` : ''}`;
  loadRadioCountries();
  await Promise.all([loadRadioPopular(code), code ? loadRadioPopular('') : null]);
}

async function searchRadioStations() {
  spoken.stationQuery = $('radio-station-q')?.value.trim() || '';
  spoken.stationTag = $('radio-station-tag')?.value.trim() || '';
  if (!spoken.stationQuery && !spoken.stationTag) { spoken.stationResults = null; renderRadioStations(); return; }
  const res = await apiSafe(spokenApi()?.radio_search?.(spoken.stationQuery, spoken.stationTag, ''));
  if (res?.status !== 'ok') { toastMgr.error(res?.error || 'Could not search stations.'); return; }
  spoken.stationResults = res.stations;
  renderRadioStations();
}

function spokenStationItem(st) {
  const sub = [st.country, (st.tags || []).slice(0, 2).join(', ')].filter(Boolean).join(' · ');
  return {
    path: st.url, stream: st.url, kind: 'radio', live: true,
    title: st.name, artist: sub || 'Live radio', album: 'Live radio',
    cover: st.favicon || '', duration_s: 0,
  };
}

function playStation(st) {
  if (!st) return;
  apiSafe(spokenApi()?.radio_click?.(st.uuid || ''));
  startPlayback([spokenStationItem(st)], 0, false, false, { label: st.name || 'Radio', kind: 'view', id: 'radio' });
}

async function toggleSaveStation(st) {
  if (!st) return;
  const api = spokenApi();
  const res = await apiSafe(stationSaved(st) ? api?.radio_remove?.(st.url) : api?.radio_save?.(st));
  if (res?.status !== 'ok') { toastMgr.error(res?.error || 'Could not save the station.'); return; }
  if (spoken.status) spoken.status.stations = res.stations;
  renderRadioStations();
}

// ── Podcasts ─────────────────────────────────────────────────────────────────

function podcastFollowed(feed) { return (spoken.status?.podcasts || []).some(p => p.feed_url === feed); }

function podcastCardHtml(p, attrs) {
  return `<div class="radio-card" role="listitem" tabindex="0" data-activate ${attrs}>
    ${spokenArt(p.image, 'radio-card-art')}
    <div class="radio-card-title">${escHtml(p.title)}</div>
    <div class="radio-card-sub">${escHtml(p.author || '')}</div>
  </div>`;
}

// What an episode row says under its title: show, date, time left or Played.
function episodeMeta(ep) {
  const prog = ep.progress || {};
  let left = ep.duration_s ? spokenDuration(ep.duration_s) : '';
  if (prog.played) left = 'Played';
  else if (prog.position > 5 && ep.duration_s) left = `${spokenDuration(Math.max(0, ep.duration_s - prog.position))} left`;
  return [ep.show || '', spokenDate(ep.published_ms), left, ep.local_path ? 'Downloaded' : '']
    .filter(Boolean).join(' · ');
}

function episodeRowHtml(ep, i, list) {
  const prog = ep.progress || {};
  return `<div class="radio-row${prog.played ? ' played' : ''}" role="listitem">
    <button type="button" class="radio-play" data-episode-play="${list}:${i}" aria-label="Play ${escHtml(ep.title)}">${spokenArt(ep.image || ep.show_image || spoken.show?.image)}</button>
    <div class="radio-text"><div class="radio-title">${escHtml(ep.title)}</div><div class="radio-sub">${escHtml(episodeMeta(ep))}</div>
      ${ep.description ? `<div class="radio-desc">${escHtml(ep.description.slice(0, 220))}</div>` : ''}</div>
    ${list === 'show' ? `<button type="button" class="act-btn secondary radio-save" data-episode-played="${i}">${prog.played ? 'Unplayed' : 'Played'}</button>` : ''}
  </div>`;
}

function renderRadioPodcasts() {
  const box = $('radio-body');
  const shows = spoken.status?.podcasts || [];
  const fresh = spoken.status?.new_episodes || [];
  const results = spoken.podcastResults;
  box.innerHTML = `
    <form class="radio-search" data-onsubmit="event.preventDefault(); searchPodcasts()">
      <input type="search" id="radio-podcast-q" placeholder="Search podcasts, or paste a feed address" aria-label="Search podcasts" value="${escHtml(spoken.podcastQuery)}">
      <button class="act-btn primary" type="submit">Search</button>
      <button class="act-btn secondary" type="button" data-onclick="refreshPodcasts()">Check for new episodes</button>
    </form>
    ${results ? `<h3 class="radio-sec">Results</h3><div class="radio-grid" role="list">${results.length ? results.map((p, i) => podcastCardHtml(p, `data-podcast-result="${i}"`)).join('') : '<p class="radio-empty">No podcast matches.</p>'}</div>` : ''}
    ${fresh.length ? `<h3 class="radio-sec">New episodes</h3><div class="radio-list" role="list">${fresh.map((ep, i) => episodeRowHtml(ep, i, 'new')).join('')}</div>` : ''}
    <h3 class="radio-sec">Your podcasts</h3>
    <div class="radio-grid" role="list">${shows.length ? shows.map(p => podcastCardHtml(p, `data-podcast-open="${escHtml(p.id)}"`)).join('') : '<p class="radio-empty">Search for a show and follow it: its new episodes show here and on Home.</p>'}</div>`;
}

async function searchPodcasts() {
  const q = $('radio-podcast-q')?.value.trim() || '';
  spoken.podcastQuery = q;
  if (!q) { spoken.podcastResults = null; renderRadioPodcasts(); return; }
  if (/^https?:\/\//i.test(q)) { await followPodcast(q); return; }
  const res = await apiSafe(spokenApi()?.podcast_search?.(q));
  if (res?.status !== 'ok') { toastMgr.error(res?.error || 'Could not search podcasts.'); return; }
  spoken.podcastResults = res.results;
  renderRadioPodcasts();
}

async function followPodcast(feed) {
  toastMgr.info('Reading the feed…');
  const res = await apiSafe(spokenApi()?.podcast_follow?.(feed));
  if (res?.status !== 'ok') { toastMgr.error(res?.error || 'Could not follow this podcast.'); return; }
  await loadSpokenStatus();
  toastMgr.success(`Following ${res.show.title}.`);
  openPodcastShow(res.show.id);
}

async function unfollowPodcast(id) {
  await apiSafe(spokenApi()?.podcast_unfollow?.(id));
  await loadSpokenStatus();
  spoken.show = null;
  renderRadio();
  if (typeof renderPersonalHome === 'function') renderPersonalHome({ force: true });
}

async function refreshPodcasts(id = '') {
  toastMgr.info('Checking for new episodes…');
  const res = await apiSafe(spokenApi()?.podcast_refresh?.(id));
  if (res?.status !== 'ok') { toastMgr.error(res?.error || 'Could not check the feeds.'); return; }
  if (res.errors?.length) toastMgr.warning(res.errors[0]);
  await loadSpokenStatus();
  if (spoken.show) await openPodcastShow(spoken.show.id); else renderRadio();
  if (typeof renderPersonalHome === 'function') renderPersonalHome({ force: true });
}

async function openPodcastShow(id) {
  const res = await apiSafe(spokenApi()?.podcast_show?.(id));
  if (res?.status !== 'ok') { toastMgr.error(res?.error || 'Could not open the show.'); return; }
  if (spoken.tab !== 'podcasts' || !$('view-radio')?.classList.contains('active')) openRadio('podcasts');
  spoken.show = res.show;
  renderPodcastShow();
}

function renderPodcastShow() {
  const show = spoken.show;
  $('radio-body').innerHTML = `<button type="button" class="pl-back" data-onclick="closeRadioPage()">‹ Podcasts</button>
    <div class="radio-head">${spokenArt(show.image, 'radio-head-art')}
      <div><div class="pl-detail-kind">Podcast</div><h2 class="pl-detail-title">${escHtml(show.title)}</h2>
        <div class="radio-sub">${escHtml(show.author || '')}</div>
        ${show.description ? `<p class="radio-desc">${escHtml(show.description)}</p>` : ''}
        <div class="pl-detail-actions">
          <button type="button" class="pt-btn primary" data-onclick="playEpisode('show', 0)">Play latest</button>
          <button type="button" class="pt-btn" data-onclick="refreshOpenShow()">Check for new</button>
          <button type="button" class="pt-btn" data-onclick="toggleShowAutoDownload()" aria-pressed="${show.auto_download ? 'true' : 'false'}"
            title="Keeps the newest episodes you have not played on this computer, within the space set in Settings">${show.auto_download ? 'Auto-download: On' : 'Auto-download: Off'}</button>
          <button type="button" class="pt-btn" data-onclick="unfollowOpenShow()">Unfollow</button>
        </div></div></div>
    <div class="radio-list" role="list">${(show.episodes || []).map((ep, i) => episodeRowHtml(ep, i, 'show')).join('') || '<p class="radio-empty">This feed has no episodes.</p>'}</div>`;
}

function refreshOpenShow() { if (spoken.show) refreshPodcasts(spoken.show.id); }
function unfollowOpenShow() { if (spoken.show) unfollowPodcast(spoken.show.id); }
function startBookOver() { if (spoken.book) playBook(spoken.book, 0, 0); }

function closeRadioPage() {
  spoken.show = null;
  spoken.book = null;
  renderRadio();
}

function spokenEpisodeItem(ep, show) {
  const prog = ep.progress || {};
  // A downloaded episode plays from its file, like a song of the library.
  const local = ep.local_path || '';
  return {
    path: local || ep.url, ...(local ? {} : { stream: ep.url }), kind: 'podcast', spokenKey: ep.key,
    title: ep.title, artist: show?.title || ep.show || '', album: show?.title || ep.show || 'Podcast',
    cover: ep.image || show?.image || ep.show_image || '', duration_s: ep.duration_s || 0,
    resume: !prog.played && prog.position > 5 ? prog.position : 0,
  };
}

// Episodes of the open show, or Home's / the tab's new episodes, from `i`.
function playEpisode(list, i) {
  const items = list === 'show'
    ? (spoken.show?.episodes || []).map(ep => spokenEpisodeItem(ep, spoken.show))
    : (spoken.status?.new_episodes || []).map(ep => spokenEpisodeItem(ep, null));
  if (!items[i]) return;
  // A file resumes where it was left once it can seek (a stream does it in
  // playSpokenStream).
  const first = items[i];
  spoken.pendingSeek = !first.stream && first.resume > 0 ? { path: first.path, position: first.resume } : null;
  const from = list === 'show' ? spoken.show?.title : 'New episodes';
  startPlayback(items, i, false, false, { label: from || 'Podcasts', kind: 'view', id: 'radio' });
}

async function toggleShowAutoDownload() {
  const show = spoken.show;
  if (!show) return;
  const on = !show.auto_download;
  const res = await apiSafe(spokenApi()?.podcast_set_auto_download?.(show.id, on));
  if (res?.status !== 'ok') { toastMgr.error(res?.error || 'Could not change auto-download.'); return; }
  show.auto_download = on;
  renderPodcastShow();
  toastMgr.success(on
    ? `The newest ${plural(res.keep, 'episode')} you have not played will be downloaded.`
    : 'Auto-download is off; its downloaded episodes are removed.');
  loadPodcastDownloads();
}

// ── Settings › Podcasts: what auto-download keeps ────────────────────────────

async function loadPodcastDownloads() {
  const res = await apiSafe(spokenApi()?.podcast_downloads_status?.());
  if (res?.status !== 'ok' || !$('podcast-dl-keep')) return;
  $('podcast-dl-keep').value = res.keep;
  $('podcast-dl-space').value = Math.round(res.max_mb / 1024 * 10) / 10;
  $('podcast-dl-delete').checked = !!res.delete_played;
  const used = res.usage || {};
  const shows = res.shows?.length || 0;
  $('podcast-dl-usage').textContent = shows
    ? `${plural(used.episodes || 0, 'episode')} · ${(Math.round((used.bytes || 0) / 1048576 / 102.4) / 10).toLocaleString()} GB used, in ${res.folder}${res.running ? ' · downloading…' : ''}`
    : 'Turn on Auto-download on a podcast\'s page to keep its new episodes here.';
}

async function savePodcastDownloadLimits() {
  const keep = Number($('podcast-dl-keep').value) || 3;
  const space = Number($('podcast-dl-space').value) || 2;
  const res = await apiSafe(spokenApi()?.podcast_set_download_limits?.(keep, Math.round(space * 1024), $('podcast-dl-delete').checked));
  if (res?.status !== 'ok') { toastMgr.error(res?.error || 'Could not save the download limits.'); return; }
  loadPodcastDownloads();
}

async function downloadPodcastsNow() {
  const res = await apiSafe(spokenApi()?.podcast_download_now?.());
  if (res?.status !== 'ok') { toastMgr.error(res?.error || 'Could not start the downloads.'); return; }
  toastMgr.info(res.shows?.length ? 'Checking for new episodes to download…' : 'Turn on Auto-download on a podcast\'s page first.');
  setTimeout(loadPodcastDownloads, 4000);
}

async function toggleEpisodePlayed(i) {
  const ep = spoken.show?.episodes?.[i];
  if (!ep) return;
  const res = await apiSafe(spokenApi()?.spoken_mark_played?.(ep.key, !ep.progress?.played));
  if (res?.status === 'ok') { ep.progress = res.progress; renderPodcastShow(); loadSpokenStatus(); }
}

// ── Audiobooks ───────────────────────────────────────────────────────────────

function bookCardHtml(b) {
  const p = b.progress || {};
  const done = (p.part > 0 || p.position > 0) ? 'Started' : '';
  return `<div class="radio-card" role="listitem" tabindex="0" data-activate data-book-open="${escHtml(b.id)}" data-cover-path="${escHtml(b.cover_path)}">
    <span class="radio-card-art radio-art-blank" aria-hidden="true">📖</span>
    <div class="radio-card-title">${escHtml(b.title)}</div>
    <div class="radio-card-sub">${escHtml([b.author, spokenDuration(b.duration_s), done].filter(Boolean).join(' · '))}</div>
  </div>`;
}

function renderRadioBooks() {
  const box = $('radio-body');
  const folders = spoken.status?.audiobook_folders || [];
  const books = spoken.status?.books || [];
  const empty = folders.length
    ? 'No audiobooks in these folders yet.'
    : 'Add the folder your audiobooks are in: each folder of files is a book, and an .m4b plays with its chapters.';
  box.innerHTML = `
    <div class="radio-search">
      <input type="text" id="radio-book-folder" placeholder="Add an audiobook folder: /Users/you/Audiobooks" aria-label="Audiobook folder">
      <button class="act-btn primary" type="button" data-onclick="addAudiobookFolder()">Add folder</button>
      <button class="act-btn secondary" type="button" data-onclick="scanAudiobooks()">Scan again</button>
    </div>
    ${folders.length ? `<ul class="radio-folders">${folders.map((f, i) => `<li><span>${escHtml(f)}</span><button type="button" class="psrc-remove" data-book-folder-remove="${i}" aria-label="Remove ${escHtml(f)}">✕</button></li>`).join('')}</ul>` : ''}
    <h3 class="radio-sec">Your audiobooks</h3>
    <div class="radio-grid" role="list">${books.length ? books.map(bookCardHtml).join('') : `<p class="radio-empty">${escHtml(empty)}</p>`}</div>`;
  fillSpokenCovers(box);
}

// Book covers are read from their first file, as the Library's are.
async function fillSpokenCovers(box) {
  const slots = [...box.querySelectorAll('[data-cover-path]')];
  const api = spokenApi();
  if (!slots.length || typeof api?.get_track_thumbs !== 'function') return;
  let covers = {};
  try { covers = (await api.get_track_thumbs([...new Set(slots.map(s => s.dataset.coverPath))], 220)) || {}; } catch (e) { covers = {}; }
  for (const slot of slots) {
    const src = covers[slot.dataset.coverPath];
    const art = slot.querySelector('.radio-card-art, .radio-head-art');
    if (!src || !art) continue;
    const img = document.createElement('img');
    img.className = art.classList.contains('radio-head-art') ? 'radio-head-art' : 'radio-card-art';
    img.alt = '';
    img.src = src;
    art.replaceWith(img);
  }
}

async function addAudiobookFolder() {
  const path = $('radio-book-folder')?.value.trim();
  if (!path) { toastMgr.error('Type the folder first.'); return; }
  await setAudiobookFolders([...(spoken.status?.audiobook_folders || []), path]);
}

async function setAudiobookFolders(folders) {
  toastMgr.info('Looking for audiobooks…');
  const res = await apiSafe(spokenApi()?.audiobook_set_folders?.(folders));
  if (res?.status !== 'ok') { toastMgr.error(res?.error || 'Could not use that folder.'); return; }
  spoken.status = res;
  applySpokenEnabled();
  renderRadioBooks();
}

async function scanAudiobooks() {
  const res = await apiSafe(spokenApi()?.audiobook_scan?.());
  if (res?.status !== 'ok') { toastMgr.error(res?.error || 'Could not scan the folders.'); return; }
  spoken.status = res;
  renderRadioBooks();
}

async function openAudiobook(id) {
  const res = await apiSafe(spokenApi()?.audiobook_book?.(id));
  if (res?.status !== 'ok') { toastMgr.error(res?.error || 'Could not open the book.'); return; }
  if (spoken.tab !== 'books') setRadioTab('books');
  spoken.book = res.book;
  renderAudiobook();
}

function bookPlaying(book) {
  const cur = playerQueue[playerIndex];
  return !!book && cur?.bookId === book.id;
}

function renderAudiobook() {
  const b = spoken.book;
  const p = b.progress || {};
  const resume = p.position > 5 || p.part > 0;
  const parts = `${b.parts.length} part${b.parts.length === 1 ? '' : 's'}`;
  $('radio-body').innerHTML = `<button type="button" class="pl-back" data-onclick="closeRadioPage()">‹ Audiobooks</button>
    <div class="radio-head" data-cover-path="${escHtml(b.cover_path)}"><span class="radio-head-art radio-art-blank" aria-hidden="true">📖</span>
      <div><div class="pl-detail-kind">Audiobook</div><h2 class="pl-detail-title">${escHtml(b.title)}</h2>
        <div class="radio-sub">${escHtml([b.author, spokenDuration(b.duration_s), parts].filter(Boolean).join(' · '))}</div>
        <div class="pl-detail-actions">
          <button type="button" class="pt-btn primary" data-onclick="resumeBook()">${resume ? 'Resume' : 'Play'}</button>
          ${resume ? '<button type="button" class="pt-btn" data-onclick="startBookOver()">Start over</button>' : ''}
          <button type="button" class="pt-btn" data-onclick="addBookmark()">Add bookmark</button>
        </div></div></div>
    <h3 class="radio-sec">Chapters</h3>
    <div class="radio-list" role="list">${(b.chapters || []).map((c, i) => `
      <button type="button" class="radio-chapter" data-book-chapter="${i}"><span class="radio-chapter-n">${i + 1}</span><span class="radio-chapter-t">${escHtml(c.title)}</span><span class="radio-chapter-d">${spokenDuration(c.book_start)}</span></button>`).join('')}</div>
    <h3 class="radio-sec">Bookmarks</h3>
    <div class="radio-list" role="list">${(b.bookmarks || []).map(m => `
      <div class="radio-row" role="listitem"><button type="button" class="radio-chapter" data-book-mark="${escHtml(m.id)}"><span class="radio-chapter-t">${escHtml(m.label || 'Bookmark')}</span><span class="radio-chapter-d">${escHtml(spokenDuration(m.position))}</span></button>
        <button type="button" class="psrc-remove" data-book-mark-remove="${escHtml(m.id)}" aria-label="Remove bookmark">✕</button></div>`).join('') || '<p class="radio-empty">While the book plays, Add bookmark keeps the place.</p>'}</div>`;
  fillSpokenCovers($('radio-body'));
}

function bookQueueItems(book) {
  return book.parts.map((p, i) => ({
    path: p.path, title: p.title, artist: book.author, album: book.title,
    duration_s: p.duration_s, kind: 'book', spokenKey: `book:${book.id}`, bookId: book.id, part: i,
  }));
}

function playBook(book, part = 0, position = 0) {
  if (!book?.parts?.length) return;
  const index = Math.max(0, Math.min(book.parts.length - 1, Number(part) || 0));
  spoken.pendingSeek = position > 0 ? { path: book.parts[index].path, position: Number(position) } : null;
  startPlayback(bookQueueItems(book), index, false, false, { label: book.title || 'Audiobook', kind: 'view', id: 'radio' });
}

function resumeBook() {
  const b = spoken.book;
  const p = b?.progress || {};
  const resume = p.position > 5 || p.part > 0;
  playBook(b, resume ? p.part || 0 : 0, resume ? p.position || 0 : 0);
}

function playBookChapter(i) {
  const b = spoken.book;
  const c = b?.chapters?.[i];
  if (c) playBook(b, c.part || 0, c.start || 0);
}

async function addBookmark() {
  const b = spoken.book;
  if (!bookPlaying(b)) { toastMgr.info('Play the book first: the bookmark keeps the place playing.'); return; }
  const cur = playerQueue[playerIndex];
  const label = `${cur.title} · ${spokenDuration(playerEngine.currentTime)}`;
  const res = await apiSafe(spokenApi()?.audiobook_bookmark_add?.(b.id, cur.part || 0, playerEngine.currentTime || 0, label));
  if (res?.status !== 'ok') { toastMgr.error(res?.error || 'Could not add the bookmark.'); return; }
  b.bookmarks = res.bookmarks;
  renderAudiobook();
  toastMgr.success('Bookmark added.');
}

async function removeBookmark(id) {
  const b = spoken.book;
  const res = await apiSafe(spokenApi()?.audiobook_bookmark_remove?.(b.id, id));
  if (res?.status === 'ok') { b.bookmarks = res.bookmarks; renderAudiobook(); }
}

// ── Playing a stream ─────────────────────────────────────────────────────────

// A station or an episode: its own address, on the window's engine (libmpv
// and the receivers are for the files of this computer). Called by
// loadPlayerTrack in place of prepare_playback; false when it cannot play.
async function playSpokenStream(item) {
  if (playerEngine.kind === 'remote' || playerEngine.kind === 'cast') {
    toastMgr.info('Radio and podcasts play on this device.');
    return false;
  }
  if (playerEngine.kind !== 'browser') playerUseEngineFor({ engine: 'browser' });
  const res = { title: item.title, artist: item.artist, album: item.album, cover: item.cover || '', lyrics: '', info: {}, quality: item.live ? 'Live radio' : 'Podcast' };
  playerSourceQuality = res.quality;
  playerShowQuality();
  if (item.resume > 0) spoken.pendingSeek = { path: item.path, position: item.resume };
  playerEngine.load(item.stream);
  fillNowPlaying(item, res);
  try { await playerEngine.play(); } catch (e) { /* the play button works */ }
  playerMediaMetadata(item, res, item.artist);
  return true;
}

function spokenCurrent() {
  const cur = playerQueue[playerIndex];
  return cur && (cur.spokenKey || cur.stream) ? cur : null;
}

// Where an episode or a book was left, every ten seconds while it plays,
// and on pause and at its end.
function saveSpokenProgress(force = false) {
  const cur = spokenCurrent();
  if (!cur?.spokenKey) return;
  const now = Date.now();
  if (!force && now - spoken.lastSave < SPOKEN_SAVE_EVERY_MS) return;
  spoken.lastSave = now;
  const position = playerEngine.currentTime || 0;
  const duration = Number.isFinite(playerEngine.duration) ? playerEngine.duration : (cur.duration_s || 0);
  const extra = cur.kind === 'book' ? { part: cur.part || 0 } : null;
  apiSafe(spokenApi()?.spoken_save_progress?.(cur.spokenKey, position, duration, extra));
}

(function initSpoken() {
  playerEngine.addEventListener('timeupdate', () => saveSpokenProgress(false));
  playerEngine.addEventListener('pause', () => saveSpokenProgress(true));
  playerEngine.addEventListener('ended', () => saveSpokenProgress(true));
  // A resumed episode or book jumps to its place once the file can seek.
  const seekPending = () => {
    const pending = spoken.pendingSeek;
    const cur = playerQueue[playerIndex];
    if (!pending || !cur || cur.path !== pending.path) return;
    spoken.pendingSeek = null;
    playerEngine.currentTime = pending.position;
  };
  playerEngine.addEventListener('loadedmetadata', seekPending);
  playerEngine.addEventListener('play', seekPending);

  document.addEventListener('click', (e) => {
    const t = e.target instanceof Element ? e.target : null;
    if (!t || !t.closest('#view-radio')) return;
    const play = t.closest('[data-radio-play]');
    if (play) { const [list, i] = play.dataset.radioPlay.split(':'); playStation(stationList(list)[Number(i)]); return; }
    const save = t.closest('[data-radio-save]');
    if (save) { const [list, i] = save.dataset.radioSave.split(':'); toggleSaveStation(stationList(list)[Number(i)]); return; }
    const result = t.closest('[data-podcast-result]');
    if (result) {
      const p = spoken.podcastResults?.[Number(result.dataset.podcastResult)];
      if (p) { if (podcastFollowed(p.feed_url)) openPodcastShow(p.id); else followPodcast(p.feed_url); }
      return;
    }
    const open = t.closest('[data-podcast-open]');
    if (open) { openPodcastShow(open.dataset.podcastOpen); return; }
    const ep = t.closest('[data-episode-play]');
    if (ep) { const [list, i] = ep.dataset.episodePlay.split(':'); playEpisode(list, Number(i)); return; }
    const played = t.closest('[data-episode-played]');
    if (played) { toggleEpisodePlayed(Number(played.dataset.episodePlayed)); return; }
    const book = t.closest('[data-book-open]');
    if (book) { openAudiobook(book.dataset.bookOpen); return; }
    const chapter = t.closest('[data-book-chapter]');
    if (chapter) { playBookChapter(Number(chapter.dataset.bookChapter)); return; }
    const markRemove = t.closest('[data-book-mark-remove]');
    if (markRemove) { removeBookmark(markRemove.dataset.bookMarkRemove); return; }
    const mark = t.closest('[data-book-mark]');
    if (mark) {
      const m = (spoken.book?.bookmarks || []).find(x => x.id === mark.dataset.bookMark);
      if (m) playBook(spoken.book, m.part, m.position);
      return;
    }
    const folderRemove = t.closest('[data-book-folder-remove]');
    if (folderRemove) {
      const i = Number(folderRemove.dataset.bookFolderRemove);
      setAudiobookFolders((spoken.status?.audiobook_folders || []).filter((_, k) => k !== i));
    }
  });

  if (window.pywebview?.api) loadSpokenStatus();
  window.addEventListener('pywebviewready', () => loadSpokenStatus());
})();
