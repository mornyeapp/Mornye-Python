// palette.js — command palette and keyboard shortcuts (N1, docs/redesign-plan.md).
//
// Ctrl+K / Cmd+K opens a list of everything the sidebar, Settings and the main
// actions do, filtered as you type (every word of the query must appear, in
// any order). ↑/↓ move, Enter runs, Escape closes. Outside a text field
// `/` focuses the link/search bar — the TUI's `/` — and `?` opens the
// palette too, which lists the shortcuts beside the commands.
//
// Loaded after app.js (boot-tail.js): every command calls a function app.js
// already exposes; none is new behaviour.

(function () {
  'use strict';

  const $ = (id) => document.getElementById(id);
  const isMac = /Mac|iPhone|iPad/.test(navigator.platform || navigator.userAgent || '');
  const MOD = isMac ? '⌘' : 'Ctrl+';

  const view = (name) => () => window.switchView(name);
  const settingsTab = (tab) => () => {
    window.switchTab(tab);
    window.switchView('settings');
  };
  const setTheme = (mode) => () => {
    const sel = $('config-theme');
    if (!sel) return;
    sel.value = mode;
    window.changeTheme();
  };
  const cardOpen = () => !$('album-card')?.classList.contains('hidden');

  function focusBar() { window.musicSearch(); }

  // [label, group, run, shortcut?, available?]
  const COMMANDS = [
    ['Home', 'Go to', view('home')],
    ['Explore', 'Go to', view('explore')],
    ['Player', 'Go to', view('player')],
    ['Downloads → Queue', 'Go to', view('queue')],
    ['Downloads → History', 'Go to', view('history')],
    ['Upkeep', 'Go to', view('upkeep')],
    ['Fix Local Files', 'Go to', view('local')],
    ['Following', 'Go to', view('following')],
    ['Stats', 'Go to', view('stats')],
    ['Extensions', 'Go to', view('extensions')],
    ['Logs', 'Go to', view('logs')],
    ['Settings', 'Go to', view('settings')],
    ['Settings → Sources', 'Settings', settingsTab('sources')],
    ['Settings → Downloads', 'Settings', settingsTab('downloads')],
    ['Settings → Files', 'Settings', settingsTab('files')],
    ['Settings → Sound', 'Settings', settingsTab('sound')],
    ['Settings → Devices', 'Settings', settingsTab('devices')],
    ['Settings → App', 'Settings', settingsTab('app')],
    ['Focus the link / search bar', 'Action', focusBar, '/'],
    ['Fetch the link in the bar', 'Action', () => window.onFetch()],
    ['Copy as CLI command', 'Action', () => window.copyCliCommand(), null, cardOpen],
    ['Download all tracks of the open card', 'Action', () => window.downloadAll(), null, cardOpen],
    ['Open Downloads', 'Action', () => window.toggleQueueDrawer()],
    ['Start the queue', 'Action', () => { window.switchView('queue'); window.startStaged(false); }],
    ['Pause or resume downloads', 'Action', () => window.toggleDlPause(), null, () => !!window.dlPauseState()],
    ['Stop all downloads', 'Action', () => window.stopAllDownloads()],
    ['Finish current tracks, then stop', 'Action', () => window.finishCurrentDownloads()],
    ['Retry failed tracks', 'Action', () => window.retryFailedTracks()],
    ['Check providers', 'Action', () => { window.openSetting('status-overall'); window.checkAll(); }],
    ['Back', 'Go to', () => window.navBack(), `${MOD}[`],
    ['Forward', 'Go to', () => window.navForward(), `${MOD}]`],
    ['Play / pause', 'Player', () => window.playerToggle(), null, () => !window.playerOff()],
    ['Open Now Playing', 'Player', () => window.openNowPlaying(), null, () => !window.playerOff()],
    ['Theme: dark', 'Appearance', setTheme('dark')],
    ['Theme: light', 'Appearance', setTheme('light')],
    ['Theme: follow the system', 'Appearance', setTheme('auto')],
    ['Command palette', 'Help', () => {}, `${MOD}K`],
  ].map(([label, group, run, key, available]) => ({ label, group, run, key, available }));

  // ── Markup (built here: nothing in index.html depends on it) ─────────────
  const root = document.createElement('div');
  root.id = 'palette';
  root.className = 'palette hidden';
  root.setAttribute('role', 'dialog');
  root.setAttribute('aria-modal', 'true');
  root.setAttribute('aria-label', 'Command palette');
  root.innerHTML = `
    <div class="palette-backdrop"></div>
    <div class="palette-card">
      <input id="palette-input" class="palette-input" type="text" autocomplete="off" spellcheck="false"
        role="combobox" aria-expanded="true" aria-controls="palette-list" aria-autocomplete="list"
        aria-label="Command" placeholder="Type a command…">
      <ul id="palette-list" class="palette-list" role="listbox" aria-label="Commands"></ul>
      <div class="palette-foot"></div>
    </div>`;
  root.querySelector('.palette-foot').textContent =
    `↑↓ move · Enter run · Esc close · ${MOD}K anywhere · / link bar`;
  document.body.appendChild(root);
  const input = $('palette-input');
  const list = $('palette-list');
  let shown = [];
  let active = 0;
  let opener = null;

  function matches(cmd, words) {
    const hay = `${cmd.label} ${cmd.group}`.toLowerCase();
    return words.every((w) => hay.includes(w));
  }

  function render() {
    const words = input.value.toLowerCase().split(/\s+/).filter(Boolean);
    shown = COMMANDS.filter((c) => (!c.available || c.available()) && matches(c, words));
    active = Math.min(active, Math.max(0, shown.length - 1));
    list.textContent = '';
    if (!shown.length) {
      const li = document.createElement('li');
      li.className = 'palette-empty';
      li.setAttribute('role', 'presentation');
      li.textContent = 'No command matches.';
      list.appendChild(li);
    }
    shown.forEach((c, i) => {
      const li = document.createElement('li');
      li.id = `palette-opt-${i}`;
      li.className = 'palette-item';
      li.setAttribute('role', 'option');
      li.setAttribute('aria-selected', String(i === active));
      li.dataset.i = String(i);
      const label = document.createElement('span');
      label.className = 'palette-label';
      label.textContent = c.label;
      const group = document.createElement('span');
      group.className = 'palette-group';
      group.textContent = c.group;
      li.append(label, group);
      if (c.key) {
        const kbd = document.createElement('kbd');
        kbd.className = 'palette-key';
        kbd.textContent = c.key;
        li.appendChild(kbd);
      }
      list.appendChild(li);
    });
    input.setAttribute('aria-activedescendant', shown.length ? `palette-opt-${active}` : '');
    list.querySelector('[aria-selected="true"]')?.scrollIntoView({ block: 'nearest' });
  }

  function open() {
    if (!root.classList.contains('hidden')) { input.select(); return; }
    opener = document.activeElement;
    input.value = '';
    active = 0;
    render();
    root.classList.remove('hidden');
    input.focus();
  }

  function close(restoreFocus = true) {
    root.classList.add('hidden');
    if (restoreFocus && opener && document.contains(opener) && typeof opener.focus === 'function') {
      opener.focus();
    }
  }

  function run(i) {
    const cmd = shown[i];
    if (!cmd) return;
    close(false);
    try {
      cmd.run();
    } catch (err) {
      console.error('[palette]', cmd.label, err);
      window.toastMgr?.error(String((err && err.message) || err), { title: cmd.label });
    }
  }

  const move = (step) => {
    if (!shown.length) return;
    active = (active + step + shown.length) % shown.length;
    render();
  };
  input.addEventListener('input', () => { active = 0; render(); });
  input.addEventListener('keydown', (e) => {
    if (e.key === 'ArrowDown') { e.preventDefault(); move(1); }
    else if (e.key === 'ArrowUp') { e.preventDefault(); move(-1); }
    else if (e.key === 'Enter') { e.preventDefault(); run(active); }
    else if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); close(); }
    else if (e.key === 'Tab') { e.preventDefault(); } // one field: the focus stays in the dialog
  });
  list.addEventListener('mousemove', (e) => {
    const li = e.target.closest('.palette-item');
    if (li && Number(li.dataset.i) !== active) { active = Number(li.dataset.i); render(); }
  });
  list.addEventListener('click', (e) => {
    const li = e.target.closest('.palette-item');
    if (li) run(Number(li.dataset.i));
  });
  root.querySelector('.palette-backdrop').addEventListener('click', () => close());

  function typing(target) {
    return target instanceof Element
      && target.closest('input, textarea, select, [contenteditable=""], [contenteditable="true"]') !== null;
  }
  function anotherDialogOpen() {
    return document.querySelector('#setup:not(.hidden), .api-modal:not(.hidden), #np-view:not(.hidden), .folder-picker') !== null;
  }

  document.addEventListener('keydown', (e) => {
    if ((e.ctrlKey || e.metaKey) && !e.altKey && !e.shiftKey && e.key.toLowerCase() === 'k') {
      e.preventDefault();
      if (!anotherDialogOpen()) open();
      return;
    }
    if (e.ctrlKey || e.metaKey || e.altKey || typing(e.target) || anotherDialogOpen()) return;
    if (!root.classList.contains('hidden')) return;
    if (e.key === '/') { e.preventDefault(); focusBar(); }
    else if (e.key === '?') { e.preventDefault(); open(); }
  });

  window.openCommandPalette = open;
})();
