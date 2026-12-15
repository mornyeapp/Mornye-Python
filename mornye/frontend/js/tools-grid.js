// js/tools-grid.js — the Tools grid on Fix Local Files, in both interface
// styles (css/components/pages.css): a card per tool, each a coloured icon
// tile, a name, a line under it and a chevron. Mornye's tools live on that
// page and in dialogs it opens; the cards call the same functions as its
// buttons. Built once, under the page's title. Part of the app script: see
// the note at the top of app.js.

const TOOLS_GRID = [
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

function buildToolsGrid() {
  const view = $('view-local');
  if (!view || view.querySelector('.mo-tools')) return;
  const grid = document.createElement('div');
  grid.className = 'mo-tools';
  for (const tool of TOOLS_GRID) {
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

(function initToolsGrid() {
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', buildToolsGrid);
  else buildToolsGrid();
})();
