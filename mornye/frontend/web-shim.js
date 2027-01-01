// web-shim.js — makes the existing app.js work unmodified in a plain
// browser, talking to mornye/webapp.py (FastAPI) instead of pywebview.
//
// Only loaded by webapp.py's index() route (web mode). The desktop build
// loads frontend/index.html directly from disk via pywebview and never
// sees this file, so real pywebview.api is completely unaffected.
//
// Methods listed in ALLOWED_METHODS on the Python side become
// `window.pywebview.api.<name>(...)` calls that POST to /api/<name> with
// the arguments as a JSON array, matching how pywebview itself calls into
// Python (positional args). Window-chrome methods that only make sense for
// a native window (minimize/maximize/resize/move/destroy) are no-ops here.
// choose_folder() is replaced by a small built-in folder browser modal
// that calls set_download_dir() once the user picks a directory.

(function () {
  'use strict';
  // The page is served by webapp.py: audio streams through /api/media.
  window.__mornyeWeb = true;
  // Read by boot-tail.js (service worker) and app.js. Set here rather than in
  // an inline <script> webapp.py used to inject: the page's
  // Content-Security-Policy runs scripts only from files (F1).
  window.__MORNYE_WEB_MODE__ = true;

  // The removals the Downloads page makes on the way out. Browsers refuse
  // keepalive bodies past 64 KB, counted over the requests still out.
  const REMOVALS = ['remove_staged_items', 'clear_failed_tracks', 'remove_download_history'];
  let keptBytes = 0;

  async function callApi(name, args) {
    const body = JSON.stringify(args || []);
    let size = REMOVALS.includes(name) ? new Blob([body]).size : 0;
    if (keptBytes + size > 60000) size = 0;
    keptBytes += size;
    const res = await fetch('/api/' + name, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body,
      // Sent as the page is left too: it must outlive the page.
      keepalive: name === 'save_resume_state' || size > 0,
    }).finally(() => { keptBytes -= size; });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      throw new Error((data && data.error) || ('Request failed: ' + name));
    }
    return data.result;
  }


  // ── Login (multi-user mode only) ───────────────────────────────────────
  //
  // Until now `--web-multiuser` had no way in from a browser at all: the
  // README's instruction was to POST /api/auth/login with curl and let the
  // cookie carry you. This puts a form in front of the app when the server
  // says one is needed, and gets out of the way entirely when it isn't —
  // single-user instances never see any of it.

  // applySettings() prefers this browser's own copy of the look and sends it
  // back to be saved: left in place, the last account's would be written into
  // the next one's settings. The server's copy restores one's own.
  window.forgetBrowserSettings = function () {
    try {
      ['mornye-settings', 'mornye-theme-mode', 'mornye-accent', 'mornye-density',
        'mornye-sound-enabled'].forEach((key) => localStorage.removeItem(key));
    } catch (e) { /* private mode */ }
  };

  function buildLoginOverlay() {
    const overlay = document.createElement('div');
    overlay.id = 'sf-login-overlay';
    overlay.setAttribute('role', 'dialog');
    overlay.setAttribute('aria-modal', 'true');
    overlay.setAttribute('aria-labelledby', 'sf-login-title');
    overlay.style.cssText = [
      'position:fixed', 'inset:0', 'z-index:99999',
      'display:flex', 'align-items:center', 'justify-content:center',
      'background:rgba(8,12,14,.86)', 'backdrop-filter:blur(6px)',
      'font-family:system-ui,-apple-system,Segoe UI,sans-serif',
    ].join(';');

    const card = document.createElement('form');
    card.style.cssText = [
      'background:#141a1d', 'color:#e6edee', 'padding:28px 30px',
      'border:1px solid #263238', 'border-radius:10px',
      'min-width:min(340px,90vw)', 'display:flex', 'flex-direction:column',
      'gap:14px', 'box-shadow:0 24px 60px -20px rgba(0,0,0,.8)',
    ].join(';');

    const title = document.createElement('h2');
    title.id = 'sf-login-title';
    title.textContent = 'Sign in to Mornye';
    title.style.cssText = 'margin:0;font-size:1.15rem;font-weight:600';

    const user = document.createElement('input');
    user.type = 'text';
    user.name = 'username';
    user.placeholder = 'Username';
    user.autocomplete = 'username';
    user.required = true;

    const pass = document.createElement('input');
    pass.type = 'password';
    pass.name = 'password';
    pass.placeholder = 'Password';
    pass.autocomplete = 'current-password';
    pass.required = true;

    for (const field of [user, pass]) {
      field.style.cssText = [
        'padding:10px 12px', 'border-radius:6px', 'border:1px solid #2d3a40',
        'background:#0e1417', 'color:inherit', 'font-size:.95rem',
      ].join(';');
    }

    const submit = document.createElement('button');
    submit.type = 'submit';
    submit.textContent = 'Sign in';
    submit.style.cssText = [
      'padding:10px 12px', 'border-radius:6px', 'border:0', 'cursor:pointer',
      'background:#1db954', 'color:#062313', 'font-weight:600',
      'font-size:.95rem',
    ].join(';');

    const error = document.createElement('p');
    error.setAttribute('role', 'alert');
    error.style.cssText = 'margin:0;min-height:1.2em;color:#f0685b;font-size:.85rem';

    card.append(title, user, pass, submit, error);
    overlay.appendChild(card);

    card.addEventListener('submit', async (event) => {
      event.preventDefault();
      submit.disabled = true;
      error.textContent = '';
      try {
        const res = await fetch('/api/auth/login', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ username: user.value, password: pass.value }),
        });
        if (res.ok) {
          // Reload rather than patch state in place: the whole app boots
          // against one account, and this way it boots against the right one.
          window.forgetBrowserSettings();
          window.location.reload();
          return;
        }
        const data = await res.json().catch(() => ({}));
        // 429 carries the backoff from LoginRateLimiter; say how long rather
        // than leaving the button looking broken.
        const retry = res.headers.get('Retry-After');
        error.textContent = res.status === 429 && retry
          ? `Too many attempts. Try again in ${retry}s.`
          : (data.error || 'Sign-in failed.');
      } catch {
        error.textContent = 'Could not reach the server.';
      } finally {
        submit.disabled = false;
        pass.value = '';
      }
    });

    return { overlay, user };
  }

  async function ensureSignedIn() {
    let status;
    try {
      status = await (await fetch('/api/auth/status')).json();
    } catch {
      return true;  // server unreachable: let the app show its own error
    }
    if (!status.multiuser || status.logged_in) return true;

    const { overlay, user } = buildLoginOverlay();
    document.body.appendChild(overlay);
    user.focus();
    return false;
  }

  function makeMethod(name) {
    return function (...args) {
      return callApi(name, args);
    };
  }

  const REMOTE_METHODS = [
    'get_version', 'get_latest_version', 'get_pypi_version', 'get_update_info', 'start_update', 'get_network_shares', 'get_staged_queue', 'add_to_staged_queue', 'remove_staged_items', 'clear_staged_queue', 'retry_staged_items', 'start_staged_items', 'get_download_history', 'remove_download_history', 'clear_download_history', 'clear_fetch_history', 'get_artist_images', 'get_artist_overview', 'load_track_for_queue', 'get_ffmpeg_status', 'get_node_status',
    'save_settings', 'save_theme', 'load_settings', 'get_registries', 'add_registry', 'remove_registry',
    'get_history', 'get_profiles', 'load_profile_data', 'cache_image', 'get_home_feed_sources', 'get_extension_home_feed', 'check_track_quality', 'get_spotify_home_feed',
    'search_provider', 'search_provider_async', 'get_metadata_sources', 'remove_history_item',
    'save_profile_data', 'delete_profile_data', 'check_animated_artwork_api',
    'get_download_dir', 'open_config_folder', 'open_url', 'download_track_lyrics',
    'download_track_cover', 'download_cover', 'download_album_cover', 'download_all_covers',
    'download_all_lyrics', 'save_playlist_m3u', 'get_track_preview', 'fetch_metadata', 'download_tracks',
    'stop_all_downloads', 'finish_current_downloads', 'get_download_queue',
    'pause_downloads', 'resume_downloads', 'move_downloads_first', 'drop_download_tracks',
    'run_health_check', 'scan_local', 'apply_local_tags', 'restore_censored_lyrics', 'get_convert_formats', 'convert_local_files', 'read_file_tags', 'fetch_file_lyrics', 'delete_phone_song', 'save_file_tags', 'start_find_lyrics', 'cancel_find_lyrics', 'start_bulk_tag_edit', 'start_bulk_tag_undo', 'cancel_bulk_tag_edit', 'get_library_edits', 'undo_library_edit', 'analyze_audio_file', 'probe_audio_quality', 'get_cli_command', 'save_density', 'get_reorganize_defaults', 'plan_library_reorganize', 'apply_library_reorganize', 'prepare_playback', 'get_library_default_folder', 'scan_music_library', 'cancel_music_library_scan', 'cancel_local_scan', 'get_track_thumb', 'get_track_thumbs', 'get_artist_photos', 'get_player_playlists', 'get_file_playlists', 'create_player_playlist', 'update_player_playlist', 'delete_player_playlist', 'add_player_playlist_tracks', 'remove_player_playlist_track', 'reorder_player_playlist_tracks', 'export_player_playlist', 'get_smart_playlist_options', 'preview_smart_playlist', 'set_player_playlist_smart', 'refresh_smart_playlist', 'export_backup', 'preview_backup', 'restore_backup', 'get_auto_backups', 'set_auto_backup', 'read_auto_backup', 'fetch_player_playlist_import', 'fetch_player_playlist_search_import', 'preview_player_playlist_import', 'import_player_playlist', 'import_player_playlist_collection', 'sync_player_playlist', 'set_player_playlist_source', 'link_player_playlist_tracks', 'download_player_playlist_tracks', 'get_player_favorites', 'set_player_favorite', 'get_weekly_releases', 'get_lyrics_ai_config', 'save_lyrics_ai_config', 'translate_lyrics', 'track_share_links', 'spoken_status', 'spoken_set_enabled', 'radio_top', 'radio_search', 'radio_countries', 'radio_set_country', 'radio_click', 'radio_save', 'radio_remove', 'podcast_search', 'podcast_follow', 'podcast_unfollow', 'podcast_show', 'podcast_refresh', 'podcast_chapters', 'podcast_transcript', 'podcast_downloads_status', 'podcast_set_auto_download', 'podcast_set_download_limits', 'podcast_download_now', 'spoken_save_progress', 'spoken_mark_played', 'audiobook_set_folders', 'audiobook_scan', 'audiobook_book', 'audiobook_bookmark_add', 'audiobook_bookmark_remove', 'audiobook_default_folder', 'album_share_links', 'save_translated_lyrics', 'set_download_dir',
    'get_registry_directories', 'add_registry_directory', 'remove_registry_directory',
    'discover_registries', 'get_download_services', 'get_dedup_status',
    'scan_for_duplicates',
    'scan_library_duplicates', 'resolve_library_duplicates',
    'restore_library_duplicates',
    'get_trusted_keys',
    'get_subscriptions', 'add_subscription', 'remove_subscription',
    'set_subscription_enabled', 'set_subscription_interval',
    'reset_subscription', 'refresh_subscription_details', 'check_subscriptions',
    'redownload_subscriptions', 'get_local_autofix', 'set_local_autofix',
    'get_extension_health', 'reset_extension_health', 'check_extension_health',
    // Flacora extensions (api_mixins/flacora.py); changes are admin-only.
    'get_flacora_extensions', 'install_flacora_extension', 'remove_flacora_extension',
    'set_flacora_option', 'check_flacora_extension_updates',
    'get_signed_sessions', 'clear_signed_session', 'prune_signed_sessions',
    'get_stats',
    // Listening record, personal Home and profile (api_mixins/personal.py).
    'record_listening', 'clear_listening_record', 'get_personal_home', 'get_home_recommendations', 'find_missing_album_songs', 'save_home_layout', 'reset_home_layout', 'pin_to_home', 'unpin_from_home', 'move_home_pin', 'get_home_pin_songs', 'get_listener_profile', 'get_listening_rewind', 'get_similar_songs',
    'scan_smb_library',
    'get_failed_tracks', 'retry_failed_tracks', 'clear_failed_tracks',
    'list_network_destinations', 'save_network_destination',
    'remove_network_destination', 'test_network_destination',
    'retry_network_delivery',
    // CSV import sends the file's text, read in the browser — never a path.
    'preview_csv', 'fetch_csv',
    // Resume, setup, list vs library, upkeep and one-key settings saves.
    'save_resume_state', 'get_resume_state', 'get_setup_state', 'finish_setup', 'get_library_presence', 'match_list_library', 'apply_csv_choices', 'get_upkeep_summary', 'start_upkeep_check', 'cancel_upkeep_check', 'get_upkeep_files', 'search_library_lyrics', 'patch_settings', 'get_locked_settings',
    // Each JS extension's own settings (api_mixins/extension_settings.py).
    // Mornye Link pairing (api_mixins/link.py; admin-only in multi-user).
    'link_status', 'link_set_enabled', 'link_begin_pairing', 'link_end_pairing', 'link_revoke_device', 'link_set_permissions',
    'link_computers', 'link_find_computers', 'link_pair_computer', 'link_remove_computer',
    'link_answer_pair_request', 'link_set_trust_network', 'link_set_accept_downloads', 'link_set_send_format', 'link_set_direct_source', 'link_check_direct_source', 'link_set_direct_serve', 'link_direct_serve_secret', 'link_sync_status', 'link_set_sync', 'link_set_profile', 'link_set_synced_setting', 'link_connect_computer', 'link_agree_computer',
    'link_send_tracks', 'link_transfer_status', 'link_library_jobs',
    'link_save_phone_songs', 'link_transfer_cancel', 'link_transfer_retry', 'link_transfers_clear',
    'storage_usage', 'storage_clear', 'storage_compact',
    // Mornye Connect: this account's devices (api_mixins/connect.py).
    'connect_register', 'connect_heartbeat', 'connect_unregister', 'connect_rename',
    'connect_devices', 'connect_report_state', 'connect_command', 'connect_transfer',
    'connect_resolve', 'connect_song_info', 'connect_speaker_status', 'connect_speaker_set', 'connect_web_players_set',
    'list_extension_settings', 'get_extension_settings', 'get_lyrics_extensions', 'get_metadata_extensions',
    'save_extension_settings', 'reset_extension_settings',
    'run_extension_setting_action', 'set_extension_local_network',
    // The Test buttons next to the self-hosted endpoints (admin-only).
    'test_custom_endpoint',
  ];

  // Deliberately NOT here (and not in webapp.py's ALLOWED_METHODS):
  //   add_trusted_key / remove_trusted_key — these write the Ed25519 trust
  //     store that decides which extension registry entries count as signed.
  //     Editing the root of trust must not be reachable from the same channel
  //     an untrusted caller can reach. Use tools/registry_signing_cli.py.
  //   search_code — a development helper that greps an arbitrary path and
  //     returns matching lines; the UI never called it.

  const api = {};
  for (const name of REMOTE_METHODS) {
    api[name] = makeMethod(name);
  }

  // The trust panel can still *read* the key list in web mode, but writing it
  // is CLI-only (see the note above). Answer with the shape the panel already
  // handles — {ok:false, error} — so it shows why, instead of falling into its
  // "unavailable in this build" branch, which would send someone looking at
  // the wrong thing entirely.
  const TRUST_WRITE_MESSAGE =
    'Adding or removing trusted keys is not available over the web interface. ' +
    'Use: mornye --trust-key-add <name> <public-key>';
  api.add_trusted_key = async () => ({ ok: false, error: TRUST_WRITE_MESSAGE });
  api.remove_trusted_key = async () => ({ ok: false, error: TRUST_WRITE_MESSAGE });

  // Window-chrome: no-op. The browser tab already has its own chrome.
  api.window_minimize = () => Promise.resolve();
  api.window_restore = () => Promise.resolve();
  api.window_maximize = () => Promise.resolve();

  // choose_folder(): a browser can't open a native dialog that returns a
  // real server-side path, so this opens a tiny built-in folder browser
  // instead and, once the user confirms, calls set_download_dir() — the
  // web-mode equivalent already added to mornye/app.py.
  api.choose_folder = function () {
    return openFolderBrowser();
  };

  // The look is css/feedback.css, over the app's own dialog classes.
  const FOLDER_ICON = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M3 7h6l2 2h10v10H3z"/></svg>';

  function openFolderBrowser() {
    return new Promise((resolve) => {
      const opener = document.activeElement;
      const overlay = document.createElement('div');
      overlay.className = 'api-modal folder-picker';
      overlay.setAttribute('role', 'dialog');
      overlay.setAttribute('aria-modal', 'true');
      overlay.setAttribute('aria-label', 'Choose a folder');
      overlay.innerHTML = `
        <div class="api-modal-backdrop"></div>
        <div class="api-modal-card" tabindex="-1">
          <div class="api-modal-header">
            <div>
              <h2 class="s-title">Choose a folder</h2>
              <p class="folder-picker-path"></p>
            </div>
          </div>
          <div class="api-modal-body">
            <button type="button" class="act-btn secondary folder-picker-up" disabled>Up one folder</button>
            <div class="folder-picker-list"></div>
          </div>
          <div class="api-modal-actions">
            <div></div>
            <div>
              <button type="button" class="act-btn secondary folder-picker-cancel">Cancel</button>
              <button type="button" class="act-btn primary folder-picker-use" disabled>Use this folder</button>
            </div>
          </div>
        </div>`;
      document.body.appendChild(overlay);
      const find = (selector) => overlay.querySelector(selector);
      const pathLabel = find('.folder-picker-path');
      const list = find('.folder-picker-list');
      const upBtn = find('.folder-picker-up');
      const cancelBtn = find('.folder-picker-cancel');
      const useBtn = find('.folder-picker-use');

      let currentPath = null; // the last folder that opened
      let chosen = null;      // the folder "Use this folder" takes
      let up = null;

      function row(name, path) {
        const el = document.createElement('button');
        el.type = 'button';
        el.innerHTML = FOLDER_ICON;
        const label = document.createElement('span');
        label.textContent = name;
        el.appendChild(label);
        el.onclick = () => load(path);
        return el;
      }

      function say(message) {
        const el = document.createElement('p');
        el.setAttribute('role', 'status');
        el.textContent = message;
        list.appendChild(el);
      }

      async function load(path) {
        const qs = path ? ('?path=' + encodeURIComponent(path)) : '';
        let data = null;
        try {
          const res = await fetch('/api/browse-folder' + qs);
          data = await res.json();
        } catch (e) { /* said below */ }
        list.innerHTML = '';
        if (!data || data.error || !data.path) {
          // Nothing to take here: "up" goes back to where it was opened from.
          pathLabel.textContent = path || '';
          chosen = null;
          up = currentPath;
          say('This folder cannot be opened.');
        } else {
          currentPath = chosen = data.path;
          up = data.parent;
          pathLabel.textContent = currentPath;
          for (const name of data.directories) list.appendChild(row(name, currentPath + '/' + name));
          if (!data.directories.length) say('No folders in here.');
        }
        upBtn.disabled = !up;
        useBtn.disabled = !chosen;
        // The row that had the focus is gone with the old list.
        (list.querySelector('button') || (chosen ? useBtn : upBtn.disabled ? cancelBtn : upBtn)).focus();
      }

      function close(path) {
        document.body.removeChild(overlay);
        if (opener?.isConnected) opener.focus();
        resolve(path);
      }

      // A dialog of its own: no key reaches the page or a dialog under it.
      overlay.addEventListener('keydown', (e) => {
        e.stopPropagation();
        if (e.key === 'Escape') { e.preventDefault(); close(null); return; }
        if (e.key !== 'Tab') return;
        const items = [...overlay.querySelectorAll('button:not(:disabled)')];
        const at = items.indexOf(document.activeElement);
        e.preventDefault();
        items[(at + (e.shiftKey ? -1 : 1) + items.length) % items.length].focus();
      });

      upBtn.onclick = () => load(up);
      cancelBtn.onclick = () => close(null);
      find('.api-modal-backdrop').onclick = () => close(null);
      useBtn.onclick = async () => {
        const path = chosen;
        await callApi('set_download_dir', [path]);
        close(path);
      };

      cancelBtn.focus();
      load(null);
    });
  }

  window.pywebview = window.pywebview || {};
  window.pywebview.api = api;

  // ── WebSocket push channel: mirrors what pywebview's evaluate_js does
  //    for real desktop windows. See mornye/app.py's _push().
  //
  // `fn` below names the global function to invoke and travels over the
  // WebSocket message, so it's dispatched only against this explicit
  // allowlist rather than an unrestricted `window[fn](...)` — that keeps a
  // compromised/malicious message from invoking arbitrary global functions.
  //
  // Every `self._push("...")` name in the Python source must appear here or
  // the event is dropped with a console warning and the feature simply does
  // nothing in --web mode, silently. tests/test_web_shim_methods_in_sync.py
  // checks the two agree; three names had already drifted out before it did.
  const ALLOWED_PUSH_FNS = new Set([
    '__set_version_label',
    'app_background_download_finished', 'app_update_progress', 'app_update_finished',
    'app_cover_download_finished',
    'app_csv_error',
    'app_player_off',
    'app_csv_loaded',
    'app_csv_progress',
    'app_csv_rebuild',
    'app_upkeep_progress',
    'app_bulk_lyrics_progress',
    'app_bulk_tags_progress',
    'app_dedup_error',
    'app_dedup_results',
    'app_download_finished',
    'app_download_batch_ended',
    'app_download_jobs_changed',
    'app_handle_fetch_error',
    'app_handle_provider_search_error',
    'app_handle_provider_search_results',
    'app_library_dedup_error',
    'app_library_dedup_progress',
    'app_library_dedup_results',
    'app_library_scan_cancelled',
    'app_library_scan_chunk',
    'app_library_scan_delta',
    'app_library_scan_error',
    'app_library_scan_finished',
    'app_library_scan_progress',
    'app_library_scan_synced',
    'app_library_phone_removed',
    'app_local_apply_error',
    'app_local_apply_finished',
    'app_local_apply_progress',
    'app_local_autofix_started',
    'app_local_censored_error',
    'app_local_censored_finished',
    'app_local_censored_progress',
    'app_local_convert_error',
    'app_local_convert_finished',
    'app_local_convert_progress',
    'app_local_scan_cancelled',
    'app_local_scan_chunk',
    'app_local_scan_done',
    'app_local_scan_error',
    'app_local_scan_progress',
    'app_log',
    'app_set_metadata',
    'app_set_progress',
    'app_smb_library_error',
    'app_smb_library_progress',
    'app_smb_library_results',
    'app_staged_queue_changed',
    'app_extensions_changed',
    'app_update_download_stats',
    'app_update_playcounts',
    'loadHistoryAndProfiles',
    'showFfmpegWarning',
    'showNodeWarning',
    'showTracklist',
    'subscriptionsChecked',
    // Desktop-only in practice (choose_folder() is replaced above here),
    // listed so every event the backend can push has a dispatcher.
    'openDownloadFolderBrowser',
    'updateFolderLabel',
    'updateHealthResults',
    // Mornye Connect (api_mixins/connect.py): the account's devices, the
    // playing one's state, and commands addressed to this page.
    'app_connect_devices',
    'app_connect_state',
    'app_connect_command',
    // A playlist changed elsewhere (core/connect/link_playlists.py).
    'app_player_playlists_changed',
    // A device asks to connect without a PIN (link_server.py).
    'app_link_pair_request',
    'app_link_transfer_changed',
    'app_link_library_job_changed',
  ]);

  let wsOpened = false;
  function connectWs() {
    const proto = location.protocol === 'https:' ? 'wss:' : 'ws:';
    // The socket names this tab's Connect device, so the server drops the
    // device when the tab goes away (app.js reads the same id).
    let device = '';
    try {
      device = sessionStorage.getItem('mornye-connect-id') || '';
      if (!device) {
        device = (crypto.randomUUID && crypto.randomUUID())
          || (Date.now().toString(36) + '-' + Math.random().toString(36).slice(2));
        sessionStorage.setItem('mornye-connect-id', device);
      }
    } catch (e) { device = ''; }
    const query = device ? '?device=' + encodeURIComponent(device) : '';
    const ws = new WebSocket(proto + '//' + location.host + '/ws' + query);
    ws.onopen = () => {
      // Back after a drop: what was pushed meanwhile is lost, so ask.
      if (wsOpened) window.restoreDownloadQueue?.(true);
      wsOpened = true;
    };
    ws.onmessage = (evt) => {
      let msg;
      try {
        msg = JSON.parse(evt.data);
      } catch {
        return;
      }
      const fn = msg && msg.fn;
      const args = (msg && msg.args) || [];
      if (fn === '__set_version_label') {
        if (typeof window.__set_version_label === 'function') {
          window.__set_version_label(...args);
        }
        return;
      }
      if (typeof fn === 'string' && ALLOWED_PUSH_FNS.has(fn) && typeof window[fn] === 'function') {
        try {
          window[fn](...args);
        } catch (e) {
          console.error('web-shim: error dispatching', fn, e);
        }
      } else if (fn) {
        console.warn('web-shim: ignoring push for non-allowlisted function', fn);
      }
    };
    ws.onclose = () => {
      // Best-effort reconnect; a page refresh also recovers.
      setTimeout(connectWs, 2000);
    };
  }
  // Gate the WebSocket on being signed in: an unauthenticated /ws is closed
  // with 1008 by the server anyway, and retrying it every 2s behind a login
  // form is just noise in the console.
  document.addEventListener('DOMContentLoaded', async () => {
    const signedIn = await ensureSignedIn();
    if (!signedIn) return;
    connectWs();
    // pywebview normally fires this once its bridge is ready; app.js may
    // listen for it, so we fire it too.
    window.dispatchEvent(new Event('pywebviewready'));
  });

  // Logout, for a UI that wants to offer it.
  api.logout = async () => {
    await fetch('/api/auth/logout', { method: 'POST' });
    window.location.reload();
  };
})();
