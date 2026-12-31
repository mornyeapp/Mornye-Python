// js/rewind.js — Rewind, "your year in music" (core/listener_profile.py
// `rewind`): a full-window dialog of up to eight pages, and its Home card.
// Part of the app script: see the note at the top of app.js. Focus and Escape
// are those of every .api-modal (keynav.js).

const REWIND_WEEK = ['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday'];
const REWIND_MONTHS = ['January', 'February', 'March', 'April', 'May', 'June', 'July', 'August', 'September', 'October', 'November', 'December'];
let rewindDoc = null;
let rewindPages = [];
let rewindIndex = 0;
let rewindRequest = 0;
let rewindCardYear = null;

// January still looks back on the year just finished.
function rewindYear(now) {
  return now.getMonth() === 0 ? now.getFullYear() - 1 : now.getFullYear();
}

// The year Home offers: 1 December to 31 January, else null.
function rewindSeason(now) {
  return now.getMonth() === 11 || now.getMonth() === 0 ? rewindYear(now) : null;
}

async function renderRewindHomeCard(now = new Date()) {
  const wrap = $('recent-wrap');
  const api = window.pywebview?.api;
  if (!wrap || typeof api?.get_listening_rewind !== 'function') return;
  const year = rewindSeason(now);
  // Asked once a year is known to have enough to tell.
  if (year && rewindCardYear !== year) {
    let doc = null;
    try { doc = await api.get_listening_rewind(year); } catch (e) { doc = null; }
    if (doc?.status === 'ok' && !doc.empty) rewindCardYear = year;
  }
  let card = $('m-home-rewind');
  if (!year || rewindCardYear !== year) { card?.remove(); return; }
  if (!card) {
    card = document.createElement('section');
    card.id = 'm-home-rewind';
    card.className = 'm-only m-shelf m-home-sec rw-home';
    card.style.order = '-1';
    wrap.appendChild(card);
  }
  // Redrawing would drop the button the dialog gives the focus back to.
  if (card.dataset.year === String(year)) return;
  card.dataset.year = String(year);
  card.innerHTML = `<div><h3 class="explore-section-title">Your ${year} in music</h3>
    <p>What you listened to, month by month.</p></div>
    <button type="button" class="act-btn primary" data-onclick="openRewind(${year})">Your ${year}</button>`;
}

async function openRewind(year = rewindYear(new Date())) {
  const modal = $('rewind-modal');
  const api = window.pywebview?.api;
  if (!modal || typeof api?.get_listening_rewind !== 'function') return;
  const request = ++rewindRequest;
  modal.classList.remove('hidden');
  $('rewind-title').textContent = `Your ${Number(year)} in music`;
  rewindDoc = null;
  rewindPages = [];
  showRewindMessage('Loading…');
  let doc = null;
  try { doc = await api.get_listening_rewind(Number(year)); } catch (e) { doc = null; }
  // Closed, or another year chosen, meanwhile.
  if (request !== rewindRequest) return;
  rewindDoc = doc;
  const years = doc?.years || [];
  const select = $('rewind-year');
  // The year on screen stays listed, so the others can still be chosen.
  const listed = years.includes(Number(year)) || !years.length ? years : [Number(year), ...years];
  select.innerHTML = listed.map((y) => `<option value="${Number(y)}">${Number(y)}</option>`).join('');
  select.value = String(Number(year));
  select.classList.toggle('hidden', listed.length < 2);
  if (!doc || doc.status !== 'ok' || doc.empty) {
    showRewindMessage(doc?.empty ? `Not enough was played in ${Number(year)} to look back on.`
      : doc?.error || 'Could not read the listening record.');
    rewindKeepFocus();
    return;
  }
  rewindPages = rewindPagesFor(doc);
  showRewindPage(0);
}

function closeRewind() {
  rewindRequest += 1;
  $('rewind-modal')?.classList.add('hidden');
}

function showRewindMessage(text) {
  $('rewind-page').innerHTML = `<div class="st-page rw-page"><p>${regEscapeHtml(text)}</p></div>`;
  $('rewind-position').textContent = '';
  for (const id of ['rewind-prev', 'rewind-next']) $(id).classList.add('hidden');
}

// The arrows are heard only from inside the dialog: take back a focus lost
// with the replaced page, or by a click (WebKit does not focus buttons).
function rewindKeepFocus() {
  if (!$('rewind-modal').contains(document.activeElement)) $('rewind-page').focus({ preventScroll: true });
}

function showRewindPage(index) {
  if (!rewindPages.length) return;
  rewindIndex = Math.max(0, Math.min(rewindPages.length - 1, index));
  const page = rewindPages[rewindIndex];
  const el = $('rewind-page');
  // A new element each time, so the fade starts again.
  el.innerHTML = `<div class="st-page rw-page">${page.html}</div>`;
  el.scrollTop = 0;
  $('rewind-position').textContent = `Page ${rewindIndex + 1} of ${rewindPages.length}: ${page.name}`;
  // aria-disabled, not disabled: the focus must not fall out of the dialog.
  for (const [id, off] of [['rewind-prev', rewindIndex === 0], ['rewind-next', rewindIndex === rewindPages.length - 1]]) {
    $(id).classList.remove('hidden');
    $(id).setAttribute('aria-disabled', String(off));
  }
  rewindKeepFocus();
  if (typeof fillHomeCovers === 'function') fillHomeCovers(el);
}

function rewindStep(delta) {
  const to = rewindIndex + delta;
  if (to >= 0 && to < rewindPages.length) showRewindPage(to);
  else rewindKeepFocus();
}

// Left and Right turn the pages; kept from the Player, which seeks with them.
function rewindKey(event) {
  if (event.key !== 'ArrowLeft' && event.key !== 'ArrowRight') return;
  if (event.ctrlKey || event.metaKey || event.altKey || event.target?.tagName === 'SELECT') return;
  event.preventDefault();
  rewindStep(event.key === 'ArrowRight' ? 1 : -1);
}

function rewindPlay(index) {
  const songs = rewindDoc?.top_tracks || [];
  if (!songs[index]?.path) return;
  playHomeSongs(songs, songs.slice(0, index).filter((s) => s.path).length, false, `Top songs of ${rewindDoc.year}`);
}

function rewindCover(path) {
  return path
    ? `<div class="rw-cover" data-cover-path="${regEscapeHtml(path)}"><div class="explore-cover-blank" aria-hidden="true">♪</div></div>`
    : '';
}

function rewindChangeText(doc) {
  const percent = doc.change_percent;
  if (percent == null) return '';
  const than = doc.current ? `the same dates of ${doc.year - 1}` : `${doc.year - 1}`;
  if (percent === 0) return `As much as in ${than}.`;
  return `${Math.abs(percent).toLocaleString('en-US')}% ${percent > 0 ? 'more' : 'less'} than in ${than}.`;
}

// The pages that have something to say: [{name, html}].
function rewindPagesFor(doc) {
  const count = (n) => (n || 0).toLocaleString('en-US');
  const plural = (n, word) => `${count(n)} ${word}${n === 1 ? '' : 's'}`;
  const minutes = count(Math.floor(doc.milliseconds / 60000));
  const pages = [];
  const add = (name, headline, inner = '') => pages.push({
    name, html: `<header class="st-title"><h1>${regEscapeHtml(headline)}</h1></header>${inner}`,
  });

  if (doc.milliseconds > 0) {
    const change = rewindChangeText(doc);
    add('Minutes', `${plural(Math.floor(doc.milliseconds / 60000), 'minute')} of music in ${doc.year}`,
      `<p>${regEscapeHtml(`${plural(doc.plays, 'play')} on ${plural(doc.active_days, 'day')}.`)}</p>${change ? `<p>${regEscapeHtml(change)}</p>` : ''}`);
  }
  const months = doc.months || [];
  if (months.some((v) => v > 0)) {
    const artists = months.map((v, i) => ({ month: REWIND_MONTHS[i], artist: doc.month_artists?.[i], ms: v }))
      .filter((m) => m.ms > 0 && m.artist);
    add('Months', `${REWIND_MONTHS[doc.biggest_month]} was your biggest month`,
      profileMonths(months, REWIND_MONTHS.slice(0, months.length))
      + profileList('Top artist of each month', artists.map((m) => ({ main: m.artist, sub: m.month, value: statsDuration(m.ms) }))));
  }
  const artists = doc.top_artists || [];
  if (artists.length) {
    add('Top artists', `${artists[0].name} was your top artist`,
      profileList('Top artists', artists.map((a) => ({ main: a.name, value: statsDuration(a.milliseconds) }))));
  }
  const songs = doc.top_tracks || [];
  if (songs.length) {
    add('Top songs', `${songs[0].title} was your top song`, rewindCover(songs[0].path)
      + profileList('Top songs', songs.map((t, i) => ({
        main: t.title, sub: t.artist, value: statsDuration(t.milliseconds), action: t.path && !playerOff() ? `rewindPlay(${i})` : '',
      }))));
  }
  const album = (doc.top_albums || [])[0];
  if (album) {
    add('Album', `${album.album} was your top album`, rewindCover(album.path)
      + `<p>${regEscapeHtml(`${album.artist ? `${album.artist} · ` : ''}${statsDuration(album.milliseconds)} · ${plural(album.plays, 'play')}`)}</p>`);
  }
  const first = doc.first_day;
  const fresh = doc.new_artist_count || 0;
  if (first || fresh) {
    add('Discoveries', fresh ? `You met ${plural(fresh, 'new artist')}` : `How your ${doc.year} began`,
      (first ? `${rewindCover(first.path)}<p>${regEscapeHtml(`Your first day of music was ${profileDayLabel(first.day)}. You played ${first.songs === 1 ? 'only ' : ''}${first.title}${first.artist ? ` by ${first.artist}` : ''}${first.songs === 1 ? '' : ' the most'}.`)}</p>` : '')
      + profileList('New artists', (doc.new_artists || []).map((name) => ({ main: name, value: '' }))));
  }
  const weekday = REWIND_WEEK[doc.favorite_weekday];
  const loyal = doc.loyal_artist;
  if (doc.longest_streak || doc.peak_day) {
    add('Habits', `Your longest streak: ${plural(doc.longest_streak, 'day')}`, `<div class="stat-tiles">
      ${doc.peak_day ? statsTile('biggest day', statsDuration(doc.peak_day_ms), profileDayLabel(doc.peak_day)) : ''}
      ${weekday ? statsTile('favorite weekday', weekday) : ''}
      ${loyal ? statsTile('most loyal to', loyal.name, `heard on ${plural(loyal.days, 'day')}`) : ''}
    </div>`);
  }
  const genre = doc.genre;
  add('Summary', `Your ${doc.year} in music`, `<div class="stat-tiles">
    ${statsTile('minutes', minutes)}
    ${statsTile('songs', count(doc.songs))}
    ${statsTile('artists', count(doc.artists))}
    ${statsTile('days with music', count(doc.active_days))}
    ${artists.length ? statsTile('top artist', artists[0].name) : ''}
    ${songs.length ? statsTile('top song', songs[0].title, songs[0].artist) : ''}
    ${genre && doc.genre_ms > 0 ? statsTile('top genre', genre.name, `${profileShare(genre.milliseconds, doc.genre_ms)} of the listening with a genre tag, which is ${profileShare(doc.genre_ms, doc.milliseconds)} of the year`) : ''}
  </div>`);
  return pages;
}
