// js/modern.js — the Modern look's shell (Settings → General → Interface
// Style → Modern), a copy of SpotiFLAC 7.2.2's: a 56px icon rail down the
// left edge, and a 40px bar over the page with Back, Forward and Reload on
// the left and the window's own buttons on the right. css/modern.css draws
// it; this file only moves the nodes it needs and adds the few that the
// console markup has no equivalent for. Part of the app script: see the
// note at the top of app.js.
//
// Like mountHomeFeed() for the music look, every node moved here goes back
// where it came from when the look changes, so Console and Music are as
// they were.

const MODERN_ICONS = {
  reload: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M21 12a9 9 0 1 1-9-9c2.52 0 4.93 1 6.74 2.74L21 8"/><path d="M21 3v5h-5"/></svg>',
  minimize: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M5 12h14"/></svg>',
  maximize: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M8 3H5a2 2 0 0 0-2 2v3"/><path d="M21 8V5a2 2 0 0 0-2-2h-3"/><path d="M3 16v3a2 2 0 0 0 2 2h3"/><path d="M16 21h3a2 2 0 0 0 2-2v-3"/></svg>',
  close: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M18 6 6 18"/><path d="m6 6 12 12"/></svg>',
};

let modernHistoryHome = null;
let modernBar = null;

// The bar's left and right clusters, built once and kept: they hold no
// state of their own (Back and Forward are the sidebar's own buttons,
// moved in, so nav-history.js keeps enabling and disabling them).
function modernBuildBar() {
  if (modernBar) return modernBar;
  const left = document.createElement('div');
  left.className = 'mo-bar-nav';
  const reload = document.createElement('button');
  reload.type = 'button';
  reload.className = 'mo-bar-btn';
  reload.title = 'Reload';
  reload.setAttribute('aria-label', 'Reload');
  reload.innerHTML = MODERN_ICONS.reload;
  reload.addEventListener('click', () => window.location.reload());
  left.appendChild(reload);

  const right = document.createElement('div');
  right.className = 'mo-bar-win';
  for (const [key, label, action] of [
    ['minimize', 'Minimize', 'WindowMinimise'],
    ['maximize', 'Maximize', 'WindowToggleMaximise'],
    ['close', 'Close', 'Quit'],
  ]) {
    const b = document.createElement('button');
    b.type = 'button';
    b.className = `mo-bar-btn mo-win-${key}`;
    b.title = label;
    b.setAttribute('aria-label', label);
    b.innerHTML = MODERN_ICONS[key];
    b.addEventListener('click', () => { try { pyWin(action); } catch (e) {} });
    right.appendChild(b);
  }
  modernBar = { left, right, reload };
  return modernBar;
}

// The head row of SpotiFLAC's tables (# · Title · Details · Status ·
// Actions), which Mornye's lists do not draw: one per list, before it,
// built once. css/modern.css shows it only in this look and only while the
// list has rows; renderStaged() and the History renderers replace the
// list's own content and never touch it.
const MODERN_TABLE_HEADS = {
  'sq-list': ['#', 'Title', 'Details', 'Status', 'Actions'],
  'hist-list': ['#', 'Title', 'Details', '', 'Actions'],
};

function modernTableHeads() {
  for (const [id, cols] of Object.entries(MODERN_TABLE_HEADS)) {
    const list = $(id);
    if (!list || list.previousElementSibling?.classList.contains('mo-thead')) continue;
    const head = document.createElement('div');
    head.className = 'mo-thead';
    head.setAttribute('aria-hidden', 'true');
    head.innerHTML = cols.map((c, i) => `<span class="mo-th mo-th-${i}">${escHtml(c)}</span>`).join('');
    list.before(head);
  }
}

// ToolsPage.tsx: the title "Tools" and a grid of cards, each a coloured
// icon tile, a name, a line under it and a chevron. Mornye's tools live on
// the Fix Local Files page and in dialogs it opens; the cards call the
// same functions as its buttons. Built once, before the page's body; the
// look's sheet hides them outside Modern.
const MODERN_TOOLS = [
  { tone: 'green', name: 'Auto-tagger', sub: 'Match local files and fix their tags', run: () => $('local-path-input')?.focus(),
    icon: '<path d="M12 2H2v10l9.29 9.29c.94.94 2.48.94 3.42 0l6.58-6.58c.94-.94.94-2.48 0-3.42L12 2Z"/><path d="M7 7h.01"/>' },
  { tone: 'violet', name: 'Find duplicates', sub: 'Same recording by acoustic fingerprint', run: () => startDedupScan(),
    icon: '<rect x="3" y="3" width="7" height="7" rx="1"/><rect x="14" y="3" width="7" height="7" rx="1"/><rect x="3" y="14" width="7" height="7" rx="1"/><rect x="14" y="14" width="7" height="7" rx="1"/>' },
  { tone: 'rose', name: 'Edit history', sub: 'Undo tag and cover changes', run: () => openEditHistory(),
    icon: '<path d="M3 12a9 9 0 1 0 3-6.7L3 8"/><path d="M3 3v5h5"/><path d="M12 7v5l4 2"/>' },
  { tone: 'blue', name: 'Reorganise library', sub: 'Move files into folders from a template', run: () => openReorganizeDialog(),
    icon: '<path d="M4 20h16a2 2 0 0 0 2-2V8a2 2 0 0 0-2-2h-7.93a2 2 0 0 1-1.66-.9l-.82-1.2A2 2 0 0 0 7.93 3H4a2 2 0 0 0-2 2v13c0 1.1.9 2 2 2Z"/>' },
  { tone: 'amber', name: 'Library stats', sub: 'Your library in numbers', run: () => switchView('stats'),
    icon: '<path d="M3 3v18h18"/><path d="M18 17V9"/><path d="M13 17V5"/><path d="M8 17v-3"/>' },
  { tone: 'teal', name: 'Logs', sub: 'What Mornye is doing right now', run: () => switchView('logs'),
    icon: '<polyline points="4 17 10 11 4 5"/><line x1="12" y1="19" x2="20" y2="19"/>' },
];

function modernToolsGrid() {
  const view = $('view-local');
  if (!view || view.querySelector('.mo-tools')) return;
  const head = view.querySelector('.s-header h1');
  if (head && !head.querySelector('.mo-alt')) {
    const alt = document.createElement('span');
    alt.className = 'mo-alt';
    alt.textContent = 'Tools';
    head.appendChild(alt);
  }
  const grid = document.createElement('div');
  grid.className = 'mo-tools';
  for (const tool of MODERN_TOOLS) {
    const card = document.createElement('button');
    card.type = 'button';
    card.className = 'mo-tool';
    card.innerHTML = `<span class="mo-tool-icon mo-tone-${tool.tone}"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${tool.icon}</svg></span>
      <span class="mo-tool-text"><span class="mo-tool-name">${escHtml(tool.name)}</span><span class="mo-tool-sub">${escHtml(tool.sub)}</span></span>
      <svg class="mo-tool-go" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m9 18 6-6-6-6"/></svg>`;
    card.addEventListener('click', () => { try { tool.run(); } catch (e) {} });
    grid.appendChild(card);
  }
  view.querySelector('.s-header')?.after(grid);
}

function applyModernLayout(on) {
  if (on) { modernTableHeads(); modernToolsGrid(); }
  const titlebar = $('titlebar');
  const history = document.querySelector('.sb-history');
  if (!titlebar) return;
  const bar = modernBuildBar();
  if (on) {
    if (history) {
      if (!modernHistoryHome) modernHistoryHome = { parent: history.parentElement, next: history.nextSibling };
      bar.left.insertBefore(history, bar.reload);
    }
    if (bar.left.parentElement !== titlebar) titlebar.prepend(bar.left);
    if (bar.right.parentElement !== titlebar) titlebar.appendChild(bar.right);
  } else {
    if (history && modernHistoryHome && history.parentElement !== modernHistoryHome.parent) {
      modernHistoryHome.parent.insertBefore(history, modernHistoryHome.next);
    }
    bar.left.remove();
    bar.right.remove();
  }
  modernSyncWide();
}

// SpotiFLAC centres Home in a 896px column while it is empty and lets it
// run the full width once a search or a fetched album is on it. Its
// Settings is centred too, but has six tabs where Mornye has eight and a
// search, so here it takes the full width like the other pages. data-mo-wide on <body> says which, for css/modern.css.
function modernSyncWide() {
  const body = document.body;
  if (!body) return;
  if (document.documentElement.getAttribute('data-style') !== 'modern') {
    body.removeAttribute('data-mo-wide');
    return;
  }
  const active = document.querySelector('#content > .view.active');
  const id = active?.id || '';
  let wide = true;
  if (id === 'view-home') {
    const hasAlbum = !$('album-card')?.classList.contains('hidden');
    const hasSearch = !$('text-search-container')?.classList.contains('hidden');
    wide = hasAlbum || hasSearch;
  }
  const val = wide ? '1' : '0';
  if (body.getAttribute('data-mo-wide') !== val) body.setAttribute('data-mo-wide', val);
}

// The active view and Home's result panels change through many paths
// (switchView, a fetch, closing a card); watching their classes keeps the
// width right without hooking each of them.
(function modernWatchViews() {
  const start = () => {
    const content = $('content');
    if (!content) return;
    const obs = new MutationObserver(() => modernSyncWide());
    const watched = [...content.querySelectorAll(':scope > .view'), $('album-card'), $('text-search-container')];
    for (const el of watched) if (el) obs.observe(el, { attributes: true, attributeFilter: ['class'] });
    modernSyncWide();
  };
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', start);
  else start();
})();
