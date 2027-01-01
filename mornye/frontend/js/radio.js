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
  chapters: {},       // chapters_url → an episode's chapters
  transcripts: {},    // episode key → its transcript's rows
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
  statusError: '',
  popularError: {},   // country code → why its list did not load
  popularLoading: new Set(),
  stationBusy: false,
  stationError: '',
  podcastBusy: false,
  podcastError: '',
  refreshError: null, // { id: the show's, '' for all of them; text }
  bookError: '',
  bookParts: {},      // book id → its parts, to say how much is left
  returnKey: '',      // the row a show or book page was opened from
  returnScroll: 0,
  live: {},           // key → the place reached here, newer than what was read
  on: null,           // the queue item whose file or stream is open
  onDuration: 0,
  asked: 0,           // the latest page asked for: older answers are dropped
  partsLoading: new Set(),
};

const SPOKEN_SAVE_EVERY_MS = 10000;

function spokenApi() { return window.pywebview?.api; }

async function loadSpokenStatus() {
  const res = await apiSafe(spokenApi()?.spoken_status?.());
  if (res?.status !== 'ok') {
    spoken.statusError = res?.error || 'The Radio page could not be loaded.';
    return null;
  }
  spoken.statusError = '';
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

// Turned off in Settings: no link, Back or queue context leads here.
function radioOff() { return !!spoken.status && !spoken.status.enabled; }

function openRadio(tab) {
  if (radioOff()) return;
  switchView('radio');
  if (tab) setRadioTab(tab);
}

// With the player off an episode opens its show.
function openEpisodeShow(showId) {
  openRadio('podcasts');
  openPodcastShow(showId);
}

function setRadioTab(tab) {
  if (playerOff()) tab = 'podcasts'; // stations and audiobooks only play
  spoken.tab = tab;
  spoken.asked++;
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
  renderRadio();
  await loadSpokenStatus();
  // Positions move while you listen elsewhere: read the open page again.
  const open = spoken.show || spoken.book;
  if (spoken.show) {
    const res = await apiSafe(spokenApi()?.podcast_show?.(open.id));
    if (res?.status === 'ok' && spoken.show === open) spoken.show = res.show;
  } else if (spoken.book) {
    const res = await apiSafe(spokenApi()?.audiobook_book?.(open.id));
    if (res?.status === 'ok' && spoken.book === open) spoken.book = res.book;
  }
  renderRadio();
}

// What the page's title states: what is there, per tab.
function radioHeading(tab, status, bookParts = {}) {
  if (tab === 'podcasts') {
    const fresh = status?.new_episodes?.length || 0;
    const shows = status?.podcasts?.length || 0;
    // The list is capped (core/spoken.py, new_episodes), so a full one is "or more".
    if (fresh) return fresh >= 12 ? `${fresh}+ new episodes` : plural(fresh, 'new episode');
    return shows ? `${plural(shows, 'podcast')} followed` : 'Radio';
  }
  if (tab === 'books') {
    const books = status?.books || [];
    const going = books.filter(b => bookInProgress(b, bookParts[b.id])).length;
    if (!books.length) return 'Radio';
    return plural(books.length, 'audiobook') + (going ? `, ${going} in progress` : '');
  }
  const saved = status?.stations?.length || 0;
  return saved ? `${plural(saved, 'station')} saved` : 'Radio';
}

function renderRadio() {
  if (!$('radio-body')) return;
  if (playerOff() && spoken.tab !== 'podcasts') { setRadioTab('podcasts'); return; }
  const detail = (spoken.tab === 'podcasts' && spoken.show) || (spoken.tab === 'books' && spoken.book);
  $('radio-top')?.classList.toggle('hidden', !!detail);
  const title = $('radio-title');
  if (title) title.textContent = radioHeading(spoken.tab, spoken.status, spoken.bookParts);
  if (!spoken.status) {
    radioPaint(spoken.statusError ? radioErrorHtml(spoken.statusError, 'status') : radioLoadingHtml('Loading…'));
    return;
  }
  if (spoken.tab === 'podcasts') { if (spoken.show) renderPodcastShow(); else renderRadioPodcasts(); return; }
  if (spoken.tab === 'books') { if (spoken.book) renderAudiobook(); else renderRadioBooks(); return; }
  renderRadioStations();
}

// Replaces the page's body, keeping what was typed and where the focus was.
function radioPaint(html) {
  const box = $('radio-body');
  const active = document.activeElement;
  const inside = !!active && active !== box && box.contains(active);
  const key = inside ? active.dataset.k : '';
  const at = inside ? [...box.querySelectorAll('[data-k]')].indexOf(active) : -1;
  const typed = [...box.querySelectorAll('input[id]')].map(i => [i.id, i.value]);
  box.innerHTML = html;
  for (const [id, value] of typed) {
    const input = $(id);
    if (input && box.contains(input)) input.value = value;
  }
  if (!inside) return;
  const all = [...box.querySelectorAll('[data-k]')];
  // Its row is gone (removed, unfollowed): the one that took its place.
  (all.find(el => el.dataset.k === key) || all[Math.min(at, all.length - 1)])?.focus({ preventScroll: true });
}

function radioFocus(key) {
  [...($('radio-body')?.querySelectorAll('[data-k]') || [])].find(el => el.dataset.k === key)?.focus({ preventScroll: true });
}

function radioLoadingHtml(text) { return `<p class="rd-note" role="status">${escHtml(text)}</p>`; }

function radioErrorHtml(message, retry) {
  return `<div class="rd-error" role="alert"><span>${escHtml(message)}</span>
    <button type="button" class="act-btn secondary" data-rd-retry="${escHtml(retry)}" data-k="retry:${escHtml(retry)}">Retry</button></div>`;
}

function radioEmptyHtml(text, action, label) {
  return `<div class="rd-empty"><p>${escHtml(text)}</p>
    <button type="button" class="act-btn secondary" data-rd-empty="${action}" data-k="empty:${action}">${escHtml(label)}</button></div>`;
}

const RADIO_MORE_ICON = '<svg width="20" height="20" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><circle cx="5" cy="12" r="2"/><circle cx="12" cy="12" r="2"/><circle cx="19" cy="12" r="2"/></svg>';

function radioMoreHtml(menu, label) {
  return `<button type="button" class="rd-more" data-rd-menu="${escHtml(menu)}" data-k="more:${escHtml(menu)}" aria-haspopup="menu" aria-expanded="false" aria-label="${escHtml(label)}">${RADIO_MORE_ICON}</button>`;
}

// One row: art, two lines, and what is beside them. `attrs` makes the row's
// main part a button.
function radioRowHtml({ art, title, sub, desc = '', attrs, key, label = '', side = '', cls = '' }) {
  return `<div class="rd-row${cls}" role="listitem">
    <button type="button" class="rd-main" ${attrs} data-k="${escHtml(key)}"${label ? ` aria-label="${escHtml(label)}"` : ''}>${art}
      <span class="rd-text"><span class="rd-title">${escHtml(title)}</span>${sub ? `<span class="rd-sub">${escHtml(sub)}</span>` : ''}${desc ? `<span class="rd-desc">${escHtml(desc)}</span>` : ''}</span></button>
    ${side}
  </div>`;
}

function spokenDuration(s) {
  const t = Math.max(0, Math.round(Number(s) || 0));
  const h = Math.floor(t / 3600), m = Math.floor((t % 3600) / 60), sec = t % 60;
  return h ? `${h}:${String(m).padStart(2, '0')}:${String(sec).padStart(2, '0')}` : `${m}:${String(sec).padStart(2, '0')}`;
}

// "12 min left", "1 h 5 min left".
function spokenLeft(seconds) {
  const min = Math.round(Math.max(0, Number(seconds) || 0) / 60);
  if (min < 1) return 'less than 1 min left';
  const h = Math.floor(min / 60), m = min % 60;
  return `${h ? `${h} h` : ''}${h && m ? ' ' : ''}${m ? `${m} min` : ''} left`;
}

function spokenDate(ms) {
  if (!ms) return '';
  try { return new Date(ms).toLocaleDateString('en-GB', { day: 'numeric', month: 'short', year: 'numeric' }); } catch (e) { return ''; }
}

function spokenArt(url, cls = 'rd-art') {
  return url && /^https?:\/\//.test(url)
    ? `<img class="${cls}" src="${escHtml(url)}" alt="" loading="lazy" referrerpolicy="no-referrer">`
    : `<span class="${cls} rd-art-blank" aria-hidden="true">♪</span>`;
}

// ── Live radio ───────────────────────────────────────────────────────────────

function stationSaved(st) { return (spoken.status?.stations || []).some(s => s.url === st.url); }

function stationRowHtml(st, list) {
  const saved = list !== 'saved' && stationSaved(st) ? 'Saved' : '';
  const meta = [saved, st.country, (st.tags || []).slice(0, 3).join(', '), st.bitrate ? `${st.bitrate} kbps` : '', st.codec].filter(Boolean).join(' · ');
  return radioRowHtml({
    art: spokenArt(st.favicon), title: st.name, sub: meta, label: `Play ${st.name}`,
    attrs: `data-radio-play="${escHtml(`${list}:${st.url}`)}"`, key: `st:${list}:${st.url}`,
    side: radioMoreHtml(`station|${list}|${st.url}`, `More for ${st.name}`),
  });
}

function stationList(list) {
  if (list === 'saved') return spoken.status?.stations || [];
  if (list === 'results') return spoken.stationResults || [];
  if (list.startsWith('popular-')) return spoken.popular[list.slice(8)] || [];
  return [];
}

function stationByUrl(list, url) { return stationList(list).find(s => s.url === url); }

function stationListHtml(list) {
  return `<div class="rd-list" role="list">${stationList(list).map(s => stationRowHtml(s, list)).join('')}</div>`;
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
  if (spoken.popularError[code]) return radioErrorHtml(spoken.popularError[code], `popular:${code}`);
  if (!spoken.popular[code]) return radioLoadingHtml('Loading stations…');
  return spoken.popular[code].length ? stationListHtml(`popular-${code}`) : '<p class="rd-note">No stations here yet.</p>';
}

async function loadRadioPopular(code) {
  if (spoken.popular[code] || spoken.popularError[code] || spoken.popularLoading.has(code)) return;
  spoken.popularLoading.add(code);
  const res = await apiSafe(spokenApi()?.radio_top?.(40, code));
  spoken.popularLoading.delete(code);
  if (res?.status === 'ok') spoken.popular[code] = res.stations;
  else spoken.popularError[code] = res?.error || 'The station directory cannot be reached.';
  if (spoken.tab === 'stations') renderRadio();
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
  renderRadio();
}

function radioResultsHtml() {
  if (spoken.stationBusy) return radioLoadingHtml('Searching…');
  if (spoken.stationError) return radioErrorHtml(spoken.stationError, 'stations');
  if (!spoken.stationResults) return '';
  return `<h2 class="rd-sec">Results</h2>${spoken.stationResults.length
    ? stationListHtml('results')
    : radioEmptyHtml('No station matches.', 'clear-stations', 'Clear search')}`;
}

function renderRadioStations() {
  const code = radioCountry();
  radioPaint(`
    <form class="rd-search" data-onsubmit="event.preventDefault(); searchRadioStations()">
      <input type="search" id="radio-station-q" data-k="q" placeholder="Search stations by name" aria-label="Search stations" value="${escHtml(spoken.stationQuery)}">
      <input type="text" id="radio-station-tag" data-k="tag" placeholder="Genre (jazz, news…)" aria-label="Genre" value="${escHtml(spoken.stationTag)}">
      <button class="act-btn primary" type="submit" data-k="search">Search</button>
    </form>
    ${radioResultsHtml()}
    <h2 class="rd-sec">Saved stations</h2>
    ${stationList('saved').length ? stationListHtml('saved') : radioEmptyHtml('Stations you save are kept here.', 'search-stations', 'Search stations')}
    <div class="rd-sec-row">
      <h2 class="rd-sec">${escHtml(radioPopularTitle(code))}</h2>
      <select id="radio-country" class="rd-country" data-k="country" aria-label="Country" data-onchange="setRadioCountry(this.value)">${radioCountryOptionsHtml(code)}</select>
    </div>
    ${radioPopularHtml(code)}
    ${code ? `<h2 class="rd-sec">Popular worldwide</h2>${radioPopularHtml('')}` : ''}`);
  loadRadioCountries();
  loadRadioPopular(code);
  if (code) loadRadioPopular('');
}

async function searchRadioStations() {
  spoken.stationQuery = $('radio-station-q')?.value.trim() || '';
  spoken.stationTag = $('radio-station-tag')?.value.trim() || '';
  await runStationSearch();
}

async function runStationSearch() {
  const query = spoken.stationQuery, tag = spoken.stationTag;
  spoken.stationError = '';
  spoken.stationResults = null;
  spoken.stationBusy = !!(query || tag);
  renderRadio();
  if (!spoken.stationBusy) return;
  const res = await apiSafe(spokenApi()?.radio_search?.(query, tag, ''));
  // A newer search owns the results.
  if (query !== spoken.stationQuery || tag !== spoken.stationTag) return;
  spoken.stationBusy = false;
  if (res?.status === 'ok') spoken.stationResults = res.stations;
  else spoken.stationError = res?.error || 'Could not search stations.';
  renderRadio();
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
  renderRadio();
}

// ── Podcasts ─────────────────────────────────────────────────────────────────

function podcastFollowed(feed) { return (spoken.status?.podcasts || []).some(p => p.feed_url === feed); }

// Where `key` is: the place reached here, unless what was read is newer.
function spokenProgress(key, stored) {
  const live = spoken.live[key];
  return live && !(stored?.updated_ms > live.updated_ms) ? live : stored || {};
}

function episodeProgress(ep) { return spokenProgress(ep.key, ep.progress); }
function bookProgress(book) { return spokenProgress(`book:${book.id}`, book.progress); }

function episodeStarted(ep) {
  const prog = episodeProgress(ep);
  return !prog.played && prog.position > 5;
}

// The order rows are shown in: what was started first, each keeping the
// index the play buttons use.
function startedFirst(episodes) {
  return episodes.map((ep, i) => [ep, i]).sort((a, b) => episodeStarted(b[0]) - episodeStarted(a[0]));
}

// What an episode row says under its title: show, date, time left or Played.
function episodeMeta(ep) {
  const prog = episodeProgress(ep);
  let left = ep.duration_s ? spokenDuration(ep.duration_s) : '';
  if (prog.played) left = 'Played';
  else if (episodeStarted(ep) && ep.duration_s) left = spokenLeft(ep.duration_s - prog.position);
  return [ep.show || '', spokenDate(ep.published_ms), left, ep.local_path ? 'Downloaded' : '']
    .filter(Boolean).join(' · ');
}

function episodeRowHtml(ep, list) {
  return radioRowHtml({
    art: spokenArt(ep.image || ep.show_image || spoken.show?.image),
    title: ep.title, sub: episodeMeta(ep), desc: (ep.description || '').slice(0, 220),
    attrs: `data-episode-play="${escHtml(`${list}:${ep.key}`)}"`, key: `ep:${ep.key}`, cls: episodeProgress(ep).played ? ' played' : '',
    side: list === 'show' ? radioMoreHtml(`episode|show|${ep.key}`, `More for ${ep.title}`) : '',
  });
}

function podcastResultHtml(p, i) {
  const followed = podcastFollowed(p.feed_url);
  return radioRowHtml({
    art: spokenArt(p.image), title: p.title, sub: p.author || '',
    attrs: `data-podcast-result="${i}"`, key: `result:${p.feed_url}`,
    label: `${followed ? 'Open' : 'Follow'} ${p.title}`,
    side: `<span class="rd-hint" aria-hidden="true">${followed ? 'Following' : 'Follow'}</span>`,
  });
}

function podcastResultsHtml() {
  if (spoken.podcastBusy) return radioLoadingHtml('Searching…');
  if (spoken.podcastError) return radioErrorHtml(spoken.podcastError, 'podcasts');
  const results = spoken.podcastResults;
  if (!results) return '';
  return `<h2 class="rd-sec">Results</h2>${results.length
    ? `<div class="rd-list" role="list">${results.map(podcastResultHtml).join('')}</div>`
    : radioEmptyHtml('No podcast matches.', 'clear-podcasts', 'Clear search')}`;
}

function renderRadioPodcasts() {
  const shows = spoken.status?.podcasts || [];
  const fresh = spoken.status?.new_episodes || [];
  radioPaint(`
    <form class="rd-search" data-onsubmit="event.preventDefault(); searchPodcasts()">
      <input type="search" id="radio-podcast-q" data-k="q" placeholder="Search, or paste a feed address" aria-label="Search podcasts or add a feed address" value="${escHtml(spoken.podcastQuery)}">
      <button class="act-btn primary" type="submit" data-k="search">Search</button>
      ${shows.length ? '<button class="act-btn secondary" type="button" data-k="refresh" data-onclick="refreshPodcasts()">Check for new episodes</button>' : ''}
    </form>
    ${spoken.refreshError?.id === '' ? radioErrorHtml(spoken.refreshError.text, 'refresh') : ''}
    ${podcastResultsHtml()}
    ${fresh.length ? `<h2 class="rd-sec">New episodes</h2><div class="rd-list" role="list">${startedFirst(fresh).map(([ep]) => episodeRowHtml(ep, 'new')).join('')}</div>` : ''}
    <h2 class="rd-sec">Your podcasts</h2>
    ${shows.length
      ? `<div class="rd-list" role="list">${shows.map(p => radioRowHtml({
          art: spokenArt(p.image), title: p.title,
          sub: [p.author, p.episode_count ? plural(p.episode_count, 'episode') : '', p.auto_download ? 'Auto-download' : ''].filter(Boolean).join(' · '),
          attrs: `data-podcast-open="${escHtml(p.id)}"`, key: `show:${p.id}`,
        })).join('')}</div>`
      : radioEmptyHtml('Follow a show and its new episodes appear here and on Home.', 'search-podcasts', 'Search podcasts')}`);
}

async function searchPodcasts() {
  const q = $('radio-podcast-q')?.value.trim() || '';
  spoken.podcastQuery = q;
  if (/^https?:\/\//i.test(q)) {
    // A search still on its way is no longer wanted.
    spoken.podcastBusy = false;
    spoken.podcastError = '';
    spoken.podcastResults = null;
    renderRadio();
    await followPodcast(q);
    return;
  }
  await runPodcastSearch();
}

async function runPodcastSearch() {
  const q = spoken.podcastQuery;
  spoken.podcastError = '';
  spoken.podcastResults = null;
  spoken.podcastBusy = !!q;
  renderRadio();
  if (!q) return;
  const res = await apiSafe(spokenApi()?.podcast_search?.(q));
  if (q !== spoken.podcastQuery) return;
  spoken.podcastBusy = false;
  if (res?.status === 'ok') spoken.podcastResults = res.results;
  else spoken.podcastError = res?.error || 'Could not search podcasts.';
  renderRadio();
}

async function followPodcast(feed) {
  toastMgr.info('Reading the feed…');
  const token = ++spoken.asked;
  const res = await apiSafe(spokenApi()?.podcast_follow?.(feed));
  if (res?.status !== 'ok') { toastMgr.error(res?.error || 'Could not follow this podcast.'); return; }
  await loadSpokenStatus();
  toastMgr.success(`Following ${res.show.title}.`);
  if (radioStillOn(token, 'podcasts')) await openPodcastShow(res.show.id);
  else renderRadio();
}

async function unfollowPodcast(id) {
  const res = await apiSafe(spokenApi()?.podcast_unfollow?.(id));
  if (res?.status !== 'ok') { toastMgr.error(res?.error || 'Could not unfollow this podcast.'); return; }
  await loadSpokenStatus();
  if (spoken.show?.id === id) spoken.show = null;
  renderRadio();
  radioFocus('q');
  if (typeof renderPersonalHome === 'function') renderPersonalHome({ force: true });
}

async function refreshPodcasts(id = '') {
  toastMgr.info('Checking for new episodes…');
  spoken.refreshError = null;
  const res = await apiSafe(spokenApi()?.podcast_refresh?.(id));
  if (res?.status !== 'ok' || res.errors?.length) {
    spoken.refreshError = { id, text: res?.errors?.[0] || res?.error || 'Could not check the feeds.' };
  }
  if (res?.status === 'ok') {
    await loadSpokenStatus();
    await reloadPodcastShow();
    if (typeof renderPersonalHome === 'function') renderPersonalHome({ force: true });
  }
  renderRadio();
}

// An answer is used only if nothing else was asked since and the user is
// still where they asked from.
function radioStillOn(token, tab) {
  return token === spoken.asked && spoken.tab === tab && !!$('view-radio')?.classList.contains('active');
}

// A show's or a book's page starts at its top; closing it goes back to
// where the list was.
function radioShowPage() {
  const scroller = $('content');
  if (scroller) { spoken.returnScroll = scroller.scrollTop; scroller.scrollTop = 0; }
}

async function openPodcastShow(id) {
  const token = ++spoken.asked;
  const res = await apiSafe(spokenApi()?.podcast_show?.(id));
  if (!radioStillOn(token, 'podcasts')) return;
  if (res?.status !== 'ok') { toastMgr.error(res?.error || 'Could not open the show.'); return; }
  if (!spoken.show) radioShowPage();
  spoken.show = res.show;
  renderRadio();
  radioFocus('play');
}

// The open show, read again in place: rows follow the files on disk.
async function reloadPodcastShow() {
  const open = spoken.show;
  if (!open) return;
  const res = await apiSafe(spokenApi()?.podcast_show?.(open.id));
  if (res?.status === 'ok' && spoken.show === open) spoken.show = res.show;
}

// The head of a show's or a book's page, in the shape of the album page.
function radioHeadHtml({ art, kind, title, by, facts, description = '', actions, back }) {
  return `<div class="rd-head">
    ${art}
    <div class="rd-head-info">
      <p class="rd-kind">${escHtml(kind)}</p>
      <h1>${escHtml(title)}</h1>
      ${by ? `<p class="rd-by">${escHtml(by)}</p>` : ''}
      <p class="rd-facts">${escHtml(facts.filter(Boolean).join(' · '))}</p>
      ${description ? `<p class="rd-about">${escHtml(description)}</p>` : ''}
      <div class="rd-actions">${actions}</div>
    </div>
    <button type="button" class="rd-close" data-k="back" data-onclick="closeRadioPage()" aria-label="Back to ${escHtml(back)}" title="Back to ${escHtml(back)}">✕</button>
  </div>`;
}

function renderPodcastShow() {
  const show = spoken.show;
  const episodes = show.episodes || [];
  radioPaint(`${radioHeadHtml({
    art: spokenArt(show.image, 'rd-head-art'), kind: 'Podcast', title: show.title, by: show.author,
    facts: [plural(episodes.length, 'episode'), show.auto_download ? 'Auto-download on' : ''],
    description: show.description, back: 'Podcasts',
    actions: `${episodes.length ? '<button type="button" class="act-btn primary" data-player data-k="play" data-onclick="playEpisode(\'show\', 0)">Play latest</button>' : ''}
      ${radioMoreHtml('show', `More for ${show.title}`)}`,
  })}
    ${spoken.refreshError?.id === show.id ? radioErrorHtml(spoken.refreshError.text, 'refresh') : ''}
    ${episodes.length
      ? `<div class="rd-list" role="list">${startedFirst(episodes).map(([ep]) => episodeRowHtml(ep, 'show')).join('')}</div>`
      : radioEmptyHtml('This feed has no episodes.', 'refresh-show', 'Check for new episodes')}`);
}

function refreshOpenShow() { if (spoken.show) refreshPodcasts(spoken.show.id); }

// Unfollowing also removes what was downloaded and where you were: ask first.
async function unfollowOpenShow() {
  const open = spoken.show;
  if (!open) return;
  // Read again: downloads run in the background.
  const res = await apiSafe(spokenApi()?.podcast_show?.(open.id));
  const episodes = (res?.status === 'ok' ? res.show : open).episodes || [];
  const files = episodes.filter(ep => ep.local_path).length;
  const lost = [
    files && `${plural(files, 'downloaded episode')} ${files === 1 ? 'is' : 'are'} deleted from this computer.`,
    episodes.some(ep => ep.progress?.played || ep.progress?.position > 0) && 'Your listening positions are forgotten.',
  ].filter(Boolean).join(' ');
  if (await askConfirm(lost || 'Its new episodes stop appearing.', { title: `Unfollow ${open.title}?`, ok: 'Unfollow', danger: true })) {
    streamRemovedDownloads();
    for (const ep of episodes) delete spoken.live[ep.key];
    await unfollowPodcast(open.id);
  }
}
function startBookOver() { if (spoken.book) playBook(spoken.book, 0, 0); }

function closeRadioPage() {
  spoken.asked++;
  spoken.show = null;
  spoken.book = null;
  renderRadio();
  const scroller = $('content');
  if (scroller) scroller.scrollTop = spoken.returnScroll;
  radioFocus(spoken.returnKey);
  // The list may have been reordered meanwhile: the row stays in sight.
  document.activeElement?.scrollIntoView?.({ block: 'nearest' });
}

function spokenEpisodes(list) {
  return (list === 'show' ? spoken.show?.episodes : spoken.status?.new_episodes) || [];
}

function spokenEpisodeItem(ep, show) {
  const prog = episodeProgress(ep);
  // A downloaded episode plays from its file, like a song of the library.
  const local = ep.local_path || '';
  return {
    path: local || ep.url, ...(local ? {} : { stream: ep.url }), url: ep.url, kind: 'podcast', spokenKey: ep.key, saved: ep.progress,
    title: ep.title, artist: show?.title || ep.show || '', album: show?.title || ep.show || 'Podcast',
    cover: ep.image || show?.image || ep.show_image || '', duration_s: ep.duration_s || 0,
    resume: !prog.played && prog.position > 5 ? prog.position : 0,
    ...(ep.chapters_url ? { chapters_url: ep.chapters_url } : {}),
  };
}

// Episodes of the open show, or Home's / the tab's new episodes, from `i`.
function playEpisode(list, i) {
  const items = list === 'show'
    ? (spoken.show?.episodes || []).map(ep => spokenEpisodeItem(ep, spoken.show))
    : (spoken.status?.new_episodes || []).map(ep => spokenEpisodeItem(ep, null));
  if (!items[i]) return;
  const from = list === 'show' ? spoken.show?.title : 'New episodes';
  startPlayback(items, i, false, false, { label: from || 'Podcasts', kind: 'view', id: 'radio' });
}

// A new episode asked for from Home: read the status again, which says where
// it was left and whether it is downloaded (Home's own list does not).
async function playNewEpisode(key) {
  const res = await loadSpokenStatus();
  const i = (spoken.status?.new_episodes || []).findIndex(ep => ep.key === key);
  if (i >= 0) playEpisode('new', i);
  else toastMgr.error(res ? 'That episode is not in the new ones any more.' : spoken.statusError);
}

async function toggleShowAutoDownload() {
  const show = spoken.show;
  if (!show) return;
  const on = !show.auto_download;
  if (!on) {
    // Read again: downloads run in the background.
    await reloadPodcastShow();
    const files = (spoken.show?.episodes || []).filter(ep => ep.local_path).length;
    if (files && !(await askConfirm(`${plural(files, 'downloaded episode')} ${files === 1 ? 'is' : 'are'} deleted from this computer.`,
      { title: 'Turn auto-download off?', ok: 'Turn off', danger: true }))) return;
  }
  const res = await apiSafe(spokenApi()?.podcast_set_auto_download?.(show.id, on));
  if (res?.status !== 'ok') { toastMgr.error(res?.error || 'Could not change auto-download.'); return; }
  const summary = spoken.status?.podcasts?.find(p => p.id === show.id);
  if (summary) summary.auto_download = on;
  if (spoken.show?.id === show.id) spoken.show.auto_download = on;
  if (!on) {
    streamRemovedDownloads();
    await loadSpokenStatus();
    await reloadPodcastShow();
  }
  renderRadio();
  toastMgr.success(on
    ? `The newest ${plural(res.keep, 'episode')} you have not played will be downloaded.`
    : 'Auto-download is off; its downloaded episodes are removed.');
  loadPodcastDownloads();
}

// Queued episodes of the open show whose files are gone stream again.
function streamRemovedDownloads() {
  const keys = new Set((spoken.show?.episodes || []).map(ep => ep.key));
  const kept = typeof playerPrevious !== 'undefined' ? playerPrevious?.queue || [] : [];
  for (const item of [...playerQueue, ...kept]) {
    if (keys.has(item.spokenKey) && !item.stream) item.path = item.stream = item.url;
  }
}

// ── Settings › Podcasts: what auto-download keeps ────────────────────────────

async function loadPodcastDownloads() {
  const res = await apiSafe(spokenApi()?.podcast_downloads_status?.());
  if (res?.status !== 'ok' || !$('podcast-dl-keep')) return;
  $('podcast-dl-keep').value = res.keep;
  $('podcast-dl-space').value = Math.round(res.max_mb / 1024 * 10) / 10;
  $('podcast-dl-delete').checked = !!res.delete_played;
  spoken.limits = { keep: res.keep, space: Number($('podcast-dl-space').value), remove: !!res.delete_played };
  const used = res.usage || {};
  const shows = res.shows?.length || 0;
  $('podcast-dl-usage').textContent = shows
    ? `${plural(used.episodes || 0, 'episode')} · ${(Math.round((used.bytes || 0) / 1048576 / 102.4) / 10).toLocaleString()} GB used, in ${res.folder}${res.running ? ' · downloading…' : ''}`
    : 'Turn on Auto-download on a podcast\'s page to keep its new episodes here.';
}

async function savePodcastDownloadLimits() {
  const keep = Number($('podcast-dl-keep').value) || 3;
  const space = Number($('podcast-dl-space').value) || 2;
  const remove = $('podcast-dl-delete').checked;
  const was = spoken.limits;
  if (was && (keep < was.keep || space < was.space || (remove && !was.remove))
      && !(await askConfirm('Downloaded episodes past the new limit are deleted from this computer.',
        { title: 'Delete episodes?', ok: 'Apply', danger: true }))) {
    loadPodcastDownloads();
    return;
  }
  const res = await apiSafe(spokenApi()?.podcast_set_download_limits?.(keep, Math.round(space * 1024), remove));
  if (res?.status !== 'ok') { toastMgr.error(res?.error || 'Could not save the download limits.'); return; }
  loadPodcastDownloads();
}

async function downloadPodcastsNow() {
  const res = await apiSafe(spokenApi()?.podcast_download_now?.());
  if (res?.status !== 'ok') { toastMgr.error(res?.error || 'Could not start the downloads.'); return; }
  toastMgr.info(res.shows?.length ? 'Checking for new episodes to download…' : 'Turn on Auto-download on a podcast\'s page first.');
  setTimeout(loadPodcastDownloads, 4000);
}

async function toggleEpisodePlayed(key) {
  const ep = spoken.show?.episodes?.find(e => e.key === key);
  if (!ep) return;
  const res = await apiSafe(spokenApi()?.spoken_mark_played?.(key, !episodeProgress(ep).played));
  if (res?.status !== 'ok') { toastMgr.error(res?.error || 'Could not mark the episode.'); return; }
  ep.progress = spoken.live[key] = res.progress;
  renderRadio();
  if (res.progress.played && ep.local_path) {
    const cfg = await apiSafe(spokenApi()?.podcast_downloads_status?.());
    if (cfg?.delete_played) toastMgr.info('Marked as played: its download will be removed.');
  }
  loadSpokenStatus();
}

// ── Audiobooks ───────────────────────────────────────────────────────────────

// Seconds left of a book, or null when its parts are needed and not read yet.
function bookTimeLeft(book, parts = book.parts) {
  const p = bookProgress(book);
  const part = p.part || 0;
  if (part && !parts) return null;
  // A length that could not be read says nothing about what is left.
  if (!book.duration_s || parts?.some(x => !x.duration_s)) return null;
  const before = (parts || []).slice(0, part).reduce((sum, x) => sum + x.duration_s, 0);
  const left = book.duration_s - before - (p.position || 0);
  return left < -5 ? null : Math.max(0, left);
}

function bookStarted(book) {
  const p = bookProgress(book);
  return p.position > 5 || p.part > 0;
}

function bookInProgress(book, parts) {
  if (!bookStarted(book)) return false;
  const left = bookTimeLeft(book, parts || book.parts);
  return left === null || left >= 60;
}

function bookState(book, parts) {
  if (!bookStarted(book)) return '';
  const left = bookTimeLeft(book, parts || book.parts);
  if (left === null) return 'In progress';
  return left < 60 ? 'Finished' : spokenLeft(left);
}

function bookRowHtml(b) {
  return radioRowHtml({
    art: `<span class="rd-art rd-art-blank" aria-hidden="true">📖</span>`,
    title: b.title, sub: [b.author, spokenDuration(b.duration_s), bookState(b, spoken.bookParts[b.id])].filter(Boolean).join(' · '),
    attrs: `data-book-open="${escHtml(b.id)}" data-cover-path="${escHtml(b.cover_path)}"`, key: `book:${b.id}`,
  });
}

// In progress first, the one listened to last on top.
function booksInOrder(books) {
  const rank = b => (bookInProgress(b, spoken.bookParts[b.id]) ? bookProgress(b).updated_ms || 1 : 0);
  return [...books].sort((a, b) => rank(b) - rank(a));
}

// A book left past its first file needs the files' lengths to say what is left.
async function loadBookParts() {
  const need = (spoken.status?.books || [])
    .filter(b => bookProgress(b).part > 0 && !spoken.bookParts[b.id] && !spoken.partsLoading.has(b.id));
  if (!need.length) return;
  for (const b of need) spoken.partsLoading.add(b.id);
  let read = 0;
  await Promise.all(need.map(async b => {
    const res = await apiSafe(spokenApi()?.audiobook_book?.(b.id));
    spoken.partsLoading.delete(b.id);
    if (res?.status === 'ok') { spoken.bookParts[b.id] = res.book.parts; read++; }
  }));
  if (read && spoken.tab === 'books' && !spoken.book) renderRadio();
}

function renderRadioBooks() {
  const folders = spoken.status?.audiobook_folders || [];
  const books = spoken.status?.books || [];
  const empty = folders.length
    ? radioEmptyHtml('No audiobooks in these folders yet.', 'scan', 'Scan again')
    : radioEmptyHtml('Add the folder your audiobooks are in: each folder of files is a book, and an .m4b plays with its chapters.', 'folder', 'Type a folder path');
  radioPaint(`
    <form class="rd-search" data-onsubmit="event.preventDefault(); addAudiobookFolder()">
      <input type="text" id="radio-book-folder" data-k="q" placeholder="Add an audiobook folder: /Users/you/Audiobooks" aria-label="Audiobook folder">
      <button class="act-btn primary" type="submit" data-k="search">Add folder</button>
      ${folders.length ? '<button class="act-btn secondary" type="button" data-k="refresh" data-onclick="scanAudiobooks()">Scan again</button>' : ''}
    </form>
    ${spoken.bookError ? radioErrorHtml(spoken.bookError, 'scan') : ''}
    <h2 class="rd-sec">Your audiobooks</h2>
    ${books.length ? `<div class="rd-list" role="list">${booksInOrder(books).map(bookRowHtml).join('')}</div>` : empty}
    ${folders.length ? `<h2 class="rd-sec">Folders</h2><div class="rd-list" role="list">${folders.map(f => `
      <div class="rd-row" role="listitem"><span class="rd-main rd-plain"><span class="rd-text"><span class="rd-title">${escHtml(f)}</span></span></span>
        ${radioMoreHtml(`folder|${f}`, `More for ${f}`)}</div>`).join('')}</div>` : ''}`);
  fillSpokenCovers($('radio-body'));
  loadBookParts();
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
    const art = slot.querySelector('.rd-art, .rd-head-art');
    if (!src || !art) continue;
    const img = document.createElement('img');
    img.className = art.classList.contains('rd-head-art') ? 'rd-head-art' : 'rd-art';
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
  spoken.bookError = '';
  spoken.bookParts = {};
  applySpokenEnabled();
  const input = $('radio-book-folder');
  if (input) input.value = '';
  renderRadio();
}

async function scanAudiobooks() {
  toastMgr.info('Looking for audiobooks…');
  const res = await apiSafe(spokenApi()?.audiobook_scan?.());
  spoken.bookError = res?.status === 'ok' ? '' : res?.error || 'Could not scan the folders.';
  if (res?.status === 'ok') { spoken.status = res; spoken.bookParts = {}; }
  renderRadio();
}

async function openAudiobook(id) {
  const token = ++spoken.asked;
  const res = await apiSafe(spokenApi()?.audiobook_book?.(id));
  if (!radioStillOn(token, 'books')) return;
  if (res?.status !== 'ok') { toastMgr.error(res?.error || 'Could not open the book.'); return; }
  radioShowPage();
  spoken.book = res.book;
  renderRadio();
  radioFocus('play');
}

function bookPlaying(book) {
  const cur = playerQueue[playerIndex];
  return !!book && cur?.bookId === book.id;
}

function renderAudiobook() {
  const b = spoken.book;
  const resume = bookStarted(b);
  const marks = b.bookmarks || [];
  radioPaint(`<div data-cover-path="${escHtml(b.cover_path)}">${radioHeadHtml({
    art: '<span class="rd-head-art rd-art-blank" aria-hidden="true">📖</span>', kind: 'Audiobook', title: b.title, by: b.author,
    facts: [spokenDuration(b.duration_s), plural(b.parts.length, 'part'), bookState(b)], back: 'Audiobooks',
    actions: `<button type="button" class="act-btn primary" data-player data-k="play" data-onclick="resumeBook()">${resume ? 'Resume' : 'Play'}</button>
      <button type="button" class="act-btn secondary" data-k="mark" data-onclick="addBookmark()">Add bookmark</button>
      ${resume ? radioMoreHtml('book', `More for ${b.title}`) : ''}`,
  })}</div>
    <h2 class="rd-sec">Chapters</h2>
    <div class="rd-list" role="list">${(b.chapters || []).map((c, i) => `
      <div class="rd-row" role="listitem"><button type="button" class="rd-main" data-book-chapter="${i}" data-k="ch:${i}"><span class="rd-n">${i + 1}</span><span class="rd-text"><span class="rd-title">${escHtml(c.title)}</span></span><span class="rd-time">${spokenDuration(c.book_start)}</span></button></div>`).join('')}</div>
    <h2 class="rd-sec">Bookmarks</h2>
    ${marks.length ? `<div class="rd-list" role="list">${marks.map(m => `
      <div class="rd-row" role="listitem"><button type="button" class="rd-main" data-book-mark="${escHtml(m.id)}" data-k="bm:${escHtml(m.id)}"><span class="rd-text"><span class="rd-title">${escHtml(m.label || 'Bookmark')}</span></span><span class="rd-time">${escHtml(spokenDuration(m.position))}</span></button>
        ${radioMoreHtml(`mark|${m.id}`, `More for ${m.label || 'Bookmark'}`)}</div>`).join('')}</div>`
      : '<p class="rd-note">While the book plays, Add bookmark keeps the place.</p>'}`);
  fillSpokenCovers($('radio-body'));
}

function bookQueueItems(book) {
  return book.parts.map((p, i) => ({
    path: p.path, title: p.title, artist: book.author, album: book.title,
    duration_s: p.duration_s, kind: 'book', spokenKey: `book:${book.id}`, saved: book.progress, bookId: book.id, part: i,
    chapters: (book.chapters || []).filter(c => (c.part || 0) === i),
  }));
}

function playBook(book, part = 0, position = 0) {
  if (!book?.parts?.length) return;
  const index = Math.max(0, Math.min(book.parts.length - 1, Number(part) || 0));
  const items = bookQueueItems(book);
  items[index].startAt = Number(position) || 0;
  startPlayback(items, index, false, false, { label: book.title || 'Audiobook', kind: 'view', id: 'radio' });
}

function resumeBook() {
  const b = spoken.book;
  const p = b ? bookProgress(b) : {};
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
  renderRadio();
  toastMgr.success('Bookmark added.');
}

async function removeBookmark(id) {
  const b = spoken.book;
  const res = await apiSafe(spokenApi()?.audiobook_bookmark_remove?.(b.id, id));
  if (res?.status !== 'ok') { toastMgr.error(res?.error || 'Could not remove the bookmark.'); return; }
  b.bookmarks = res.bookmarks;
  renderRadio();
}

// ── Playing a stream ─────────────────────────────────────────────────────────

// A station or an episode: its own address, on the window's engine (libmpv
// and the receivers are for the files of this computer). Called by
// loadPlayerTrack in place of prepare_playback; false when it cannot play.
async function playSpokenStream(item) {
  if (playerOff()) return false;
  if (playerEngine.kind === 'remote' || playerEngine.kind === 'cast') {
    toastMgr.info('Radio and podcasts play on this device.');
    return false;
  }
  if (playerEngine.kind !== 'browser') playerUseEngineFor({ engine: 'browser' });
  const res = { title: item.title, artist: item.artist, album: item.album, cover: item.cover || '', lyrics: '', info: {}, quality: item.live ? 'Live radio' : 'Podcast' };
  playerSourceQuality = res.quality;
  playerShowQuality();
  const halted = typeof sleepStoppedThis === 'function' && sleepStoppedThis();
  playerEngine.load(item.stream);
  playerLoadedToken = playerToken;
  fillNowPlaying(item, res);
  if (halted) playerEngine.pause(); // the sleep timer went off (js/sleep-timer.js)
  else {
    try { await playerEngine.play(); } catch (e) { /* the play button works */ }
  }
  playerMediaMetadata(item, res, item.artist);
  return true;
}

// An episode's chapters (Podcasting 2.0), read once; an answer that arrives
// after something else was loaded is dropped.
async function spokenLoadChapters(item) {
  const url = item.chapters_url;
  if (!url || spoken.chapters[url]) return;
  const token = playerToken;
  const res = await apiSafe(spokenApi()?.podcast_chapters?.(url));
  if (token !== playerToken || res?.status !== 'ok') return;
  spoken.chapters[url] = res.chapters || [];
  if (!$('np-queue').classList.contains('hidden')) npRenderQueue();
}

// An episode's transcript, asked for by its key (the server keeps it). It is
// shown only while that episode is still the one in the player: also when it
// was opened again while the answer was on its way.
async function spokenLoadTranscript(item) {
  const key = item.kind === 'podcast' && item.spokenKey;
  if (!key || spoken.transcripts[key]) return;
  const res = await apiSafe(spokenApi()?.podcast_transcript?.(key));
  // Asked twice (another episode in between): the first answer is enough.
  if (res?.status !== 'ok' || !res.lines?.length || spoken.transcripts[key]) return;
  spoken.transcripts[key] = res.lines;
  // Else fillNowPlaying, still to come, shows it.
  const shown = NP.song?.item;
  if (shown?.spokenKey === key && playerQueue[playerIndex]?.spokenKey === key) npShowTranscript(shown);
}

// Where the item about to load starts: what was asked for (a chapter, a
// bookmark, Start over), else where it was left. Called by loadPlayerTrack
// for every item, so the queue resumes as a click does.
function spokenArm(item) {
  spoken.pendingSeek = null;
  if (!item?.spokenKey) return;
  const p = spokenProgress(item.spokenKey, item.saved);
  let position = item.startAt;
  delete item.startAt;
  if (position == null) {
    const same = item.kind === 'book' ? (p.part || 0) === (item.part || 0) : !p.played;
    position = same && p.position > 5 ? p.position : 0;
    // At its very end it would only stop again.
    if (item.duration_s && position >= item.duration_s - 2) position = 0;
  }
  if (position > 0) spoken.pendingSeek = { path: item.path, position };
}

// Called by loadPlayerTrack before anything changes: the engine still holds
// the old item, unless it went on to the next one by itself (`advanced`),
// which means the old one played to its end.
function spokenLeave(advanced = false) {
  const cur = spoken.on;
  if (!cur) return;
  spoken.on = null;
  // Stopped, or handed to another device: the engine's position is not its.
  if (playerEngine.hasSource === false || ['cast', 'remote'].includes(playerEngine.kind)) return;
  if (advanced) spokenRecord(cur, spoken.onDuration, spoken.onDuration, true);
  else spokenRecord(cur, playerEngine.currentTime || 0, spokenDurationOf(cur), true);
}

function spokenDurationOf(item) {
  return Number.isFinite(playerEngine.duration) ? playerEngine.duration : (item.duration_s || 0);
}

// Where an episode or a book was left, every ten seconds while it plays,
// and on pause, at its end and when something else is loaded. Only for the
// item whose file is open: the queue's index moves before the engine does.
function saveSpokenProgress(force = false) {
  const cur = spoken.on;
  if (!cur || playerQueue[playerIndex] !== cur) return;
  spokenRecord(cur, playerEngine.currentTime || 0, spokenDurationOf(cur), force);
}

function spokenRecord(cur, position, duration, force) {
  const key = cur.spokenKey;
  if (!key) return;
  const extra = cur.kind === 'book' ? { part: cur.part || 0 } : null;
  // Newer than anything read, until the save says when it was written.
  const entry = {
    position, duration, updated_ms: Infinity, ...extra,
    played: cur.kind === 'podcast' && duration > 0 && position >= duration - 30,
  };
  spoken.live[key] = entry;
  const now = Date.now();
  if (!force && now - spoken.lastSave < SPOKEN_SAVE_EVERY_MS) return;
  spoken.lastSave = now;
  apiSafe(spokenApi()?.spoken_save_progress?.(key, position, duration, extra)).then(res => {
    if (res?.status === 'ok' && spoken.live[key] === entry) spoken.live[key] = res.progress;
  });
}

// Is this the episode or station the player holds?
function spokenPlaying(match) {
  const cur = playerQueue[playerIndex];
  return !!cur && playerEngine.hasSource !== false && match(cur);
}

// A row's "…" (js/menus.js).
function radioMenuItems(menu) {
  const [kind, ...rest] = menu.split('|');
  // Items act by url, key or path: the list may change while the menu is open.
  if (kind === 'station') {
    const [list, ...url] = rest;
    const st = stationByUrl(list, url.join('|'));
    return st ? [
      { label: 'Play', play: true, action: () => playStation(st) },
      { label: stationSaved(st) ? 'Remove from saved' : 'Save station', action: () => toggleSaveStation(st) },
    ] : [];
  }
  const id = rest.join('|');
  if (kind === 'episode') {
    const key = id.slice(id.indexOf('|') + 1);
    const ep = spoken.show?.episodes?.find(e => e.key === key);
    return ep ? [
      { label: 'Play', play: true, action: () => playEpisode('show', spokenEpisodes('show').findIndex(e => e.key === key)) },
      { label: episodeProgress(ep).played ? 'Mark as unplayed' : 'Mark as played', action: () => toggleEpisodePlayed(key) },
    ] : [];
  }
  if (kind === 'show') {
    return [
      { label: 'Check for new episodes', action: refreshOpenShow },
      { label: spoken.show?.auto_download ? 'Turn auto-download off' : 'Turn auto-download on', action: toggleShowAutoDownload },
      '-',
      { label: 'Unfollow', danger: true, action: unfollowOpenShow },
    ];
  }
  if (kind === 'book') return [{ label: 'Start over', play: true, action: startBookOver }];
  if (kind === 'mark') {
    const m = (spoken.book?.bookmarks || []).find(x => x.id === id);
    return m ? [
      { label: 'Play from here', play: true, action: () => playBook(spoken.book, m.part, m.position) },
      { label: 'Remove bookmark', danger: true, action: () => removeBookmark(id) },
    ] : [];
  }
  if (kind === 'folder') {
    return [{ label: 'Remove folder', danger: true,
      action: () => setAudiobookFolders((spoken.status?.audiobook_folders || []).filter(f => f !== id)) }];
  }
  return [];
}

async function radioRetry(what) {
  const [kind, code] = what.split(':');
  if (kind === 'status') { spoken.statusError = ''; await initRadioView(); }
  else if (kind === 'popular') { delete spoken.popularError[code]; renderRadio(); }
  else if (kind === 'stations') await runStationSearch();
  else if (kind === 'podcasts') await runPodcastSearch();
  else if (kind === 'refresh') await refreshPodcasts(spoken.show?.id || '');
  else if (kind === 'scan') await scanAudiobooks();
}

// The one action of an empty list.
function radioEmptyAction(what) {
  if (what === 'search-stations') $('radio-station-q')?.focus();
  else if (what === 'search-podcasts') $('radio-podcast-q')?.focus();
  else if (what === 'folder') $('radio-book-folder')?.focus();
  else if (what === 'scan') scanAudiobooks();
  else if (what === 'refresh-show') refreshOpenShow();
  else if (what === 'clear-stations') {
    spoken.stationQuery = spoken.stationTag = '';
    for (const id of ['radio-station-q', 'radio-station-tag']) if ($(id)) $(id).value = '';
    runStationSearch();
    $('radio-station-q')?.focus();
  } else if (what === 'clear-podcasts') {
    spoken.podcastQuery = '';
    if ($('radio-podcast-q')) $('radio-podcast-q').value = '';
    runPodcastSearch();
    $('radio-podcast-q')?.focus();
  }
}

(function initSpoken() {
  playerEngine.addEventListener('timeupdate', () => saveSpokenProgress(false));
  playerEngine.addEventListener('pause', () => saveSpokenProgress(true));
  playerEngine.addEventListener('ended', () => saveSpokenProgress(true));
  // What is paused or played shows its place in the open list.
  playerEngine.addEventListener('pause', () => {
    if ($('view-radio')?.classList.contains('active') && !document.querySelector('.action-menu')) renderRadio();
  });
  // A resumed episode or book jumps to its place once the file can seek.
  const seekPending = () => {
    const pending = spoken.pendingSeek;
    const cur = playerQueue[playerIndex];
    if (!pending || !cur || cur.path !== pending.path) return;
    spoken.pendingSeek = null;
    playerEngine.currentTime = pending.position;
  };
  playerEngine.addEventListener('loadedmetadata', () => {
    seekPending();
    // The new file is open: from now on its position is this item's.
    const cur = playerQueue[playerIndex];
    spoken.on = cur?.spokenKey ? cur : null;
    spoken.onDuration = spoken.on ? spokenDurationOf(cur) : 0;
  });
  // libmpv says "play" before the file is open: it waits for the metadata.
  playerEngine.addEventListener('play', () => { if (playerEngine.kind !== 'native') seekPending(); });

  document.addEventListener('click', (e) => {
    const t = e.target instanceof Element ? e.target : null;
    if (!t || !t.closest('#view-radio')) return;
    const menu = t.closest('[data-rd-menu]');
    if (menu) { openActionMenu(menu, radioMenuItems(menu.dataset.rdMenu)); return; }
    const retry = t.closest('[data-rd-retry]');
    if (retry) { radioRetry(retry.dataset.rdRetry); return; }
    const empty = t.closest('[data-rd-empty]');
    if (empty) { radioEmptyAction(empty.dataset.rdEmpty); return; }
    const play = t.closest('[data-radio-play]');
    if (play) {
      const [list, ...url] = play.dataset.radioPlay.split(':');
      const st = stationByUrl(list, url.join(':'));
      if (st && spokenPlaying(cur => cur.kind === 'radio' && cur.path === st.url)) playerToggle();
      else playStation(st);
      return;
    }
    const result = t.closest('[data-podcast-result]');
    if (result) {
      const p = spoken.podcastResults?.[Number(result.dataset.podcastResult)];
      spoken.returnKey = result.dataset.k;
      if (p) { if (podcastFollowed(p.feed_url)) openPodcastShow(p.id); else followPodcast(p.feed_url); }
      return;
    }
    const open = t.closest('[data-podcast-open]');
    if (open) { spoken.returnKey = open.dataset.k; openPodcastShow(open.dataset.podcastOpen); return; }
    const ep = t.closest('[data-episode-play]');
    if (ep) {
      const [list, ...rest] = ep.dataset.episodePlay.split(':');
      const key = rest.join(':');
      if (playerOff()) {
        if (list === 'show') { openActionMenu(ep, radioMenuItems(`episode|show|${key}`)); return; }
        spoken.returnKey = ep.dataset.k;
        const found = spokenEpisodes(list).find(x => x.key === key);
        if (found) openPodcastShow(found.show_id);
        return;
      }
      if (spokenPlaying(cur => cur.spokenKey === key)) playerToggle();
      else playEpisode(list, spokenEpisodes(list).findIndex(e => e.key === key));
      return;
    }
    const book = t.closest('[data-book-open]');
    if (book) { spoken.returnKey = book.dataset.k; openAudiobook(book.dataset.bookOpen); return; }
    const chapter = t.closest('[data-book-chapter]');
    if (chapter) { playBookChapter(Number(chapter.dataset.bookChapter)); return; }
    const mark = t.closest('[data-book-mark]');
    if (mark) {
      const m = (spoken.book?.bookmarks || []).find(x => x.id === mark.dataset.bookMark);
      if (m) playBook(spoken.book, m.part, m.position);
    }
  });

  // Station directories are full of dead logos.
  document.addEventListener('error', (e) => {
    const img = e.target;
    if (img?.tagName !== 'IMG' || !img.closest('#view-radio')) return;
    const blank = document.createElement('span');
    blank.className = `${img.className} rd-art-blank`;
    blank.setAttribute('aria-hidden', 'true');
    blank.textContent = '♪';
    img.replaceWith(blank);
  }, true);

  if (window.pywebview?.api) loadSpokenStatus();
  window.addEventListener('pywebviewready', () => loadSpokenStatus());
})();
