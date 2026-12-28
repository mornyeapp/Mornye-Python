// js/shell.js — the window's shell: the sections of the navigation (Settings
// is at the sidebar's foot, or behind the gear on a phone) and what the top bar's one field holds.
// Part of the app script: see the note at the top of app.js.
//
// A section is a set of views (#view-<name>). Its sidebar button (the bottom
// bar on a phone) opens the page of it seen last in this session, and the row
// of tabs above the page (#section-tabs) moves between them. The Library is
// one view with its own pages, whose tabs are the Player's (.player-tabs).

const SECTIONS = {
  listen: ['home', 'radio', 'stats'],
  library: ['player'],
  downloads: ['queue', 'following'],
  upkeep: ['upkeep', 'local'],
  settings: ['settings', 'extensions', 'logs'],
};
const sectionLast = {};

function sectionOf(view) {
  return Object.keys(SECTIONS).find(s => SECTIONS[s].includes(view)) || null;
}

// The view a section opens: the last one seen if it is still `offered`
// (Radio can be turned off), else its first.
function sectionTarget(section, last, offered) {
  return SECTIONS[section].includes(last) && offered(last) ? last : SECTIONS[section][0];
}

function openSection(section) {
  if (section === 'library') {
    // Once seen, the Player keeps the album or playlist it was showing.
    if (sectionLast.library) switchView('player');
    else openLibrary(librarySections().find(s => s.shown).id);
    return;
  }
  switchView(sectionTarget(section, sectionLast[section], view =>
    !document.querySelector(`#section-tabs [data-view="${view}"]`)?.classList.contains('hidden')));
}

function markNav(el, current) {
  if (!el) return;
  el.classList.toggle('active', current);
  if (current) el.setAttribute('aria-current', 'page'); else el.removeAttribute('aria-current');
}

// Highlights the section and the tab of `view`, and shows that section's tabs.
function syncSectionNav(view) {
  const section = sectionOf(view);
  if (section) sectionLast[section] = view;
  document.querySelectorAll('#sidebar .sec-btn').forEach(b => markNav(b, b.dataset.section === section));
  markNav($('nav-settings'), section === 'settings');
  document.querySelectorAll('#section-tabs [data-view]').forEach(b => markNav(b, b.dataset.view === view));
  const tabs = $('section-tabs');
  // A section of one page has no row of tabs.
  if (tabs) tabs.dataset.current = tabs.querySelector(`[data-section="${section}"]`) ? section : '';
}

// A link copied without its scheme ("open.spotify.com/track/…") gets it.
function withScheme(text) {
  const t = String(text).trim();
  return /^([\w-]+\.)+[a-z]{2,}\/\S+$/i.test(t) ? 'https://' + t : t;
}

// What the field takes as a link: it is fetched; anything else is searched.
function isLinkInput(text) {
  return /^(https?:\/\/|spotify:)/i.test(withScheme(text));
}

// The field's mode follows what is in it; emptied, it stays as it was.
function syncInputMode() {
  const text = $('urlInput').value.trim();
  if (text) setSearchModeTo(isLinkInput(text) ? 'link' : 'search');
}

function onHomePage() {
  return !!$('view-home')?.classList.contains('active');
}

function onComposerKey(event) {
  if (event.key !== 'Enter') return;
  // Else the same press would answer the unsaved-changes dialog it may open.
  event.preventDefault();
  onFetch();
}
