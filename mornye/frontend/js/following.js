// js/following.js — Following: subscriptions, multi-select and "Download all".
// Part of the app script: see the note at the top of app.js.

/* ──────────────────────────────────────────────────────────────────────────
   Following (subscriptions) — see core/subscriptions.py

   A subscription is a followed artist or playlist plus the set of releases
   (or tracks) already seen. "Check for new" reports, "Check & download" is
   the explicit second step — or a "Check every…" schedule, which checks on
   its own (core/subscription_scheduler.py) and downloads what is new with
   the download settings sent along with it.
   ────────────────────────────────────────────────────────────────────────── */

/* Minutes; 0 = manual. The backend refuses anything under 15 (see
   core/subscriptions.MIN_INTERVAL_MINUTES). */
const SUB_INTERVALS = [
  [0, 'Manual only'],
  [15, 'Every 15 min'],
  [30, 'Every 30 min'],
  [60, 'Every hour'],
  [180, 'Every 3 hours'],
  [360, 'Every 6 hours'],
  [720, 'Every 12 hours'],
  [1440, 'Every day'],
];

function subIntervalOptions(selected) {
  const minutes = Number(selected) || 0;
  const options = SUB_INTERVALS.some(([m]) => m === minutes)
    ? SUB_INTERVALS
    : [...SUB_INTERVALS, [minutes, `Every ${minutes} min`]];
  return options.map(([m, label]) =>
    `<option value="${m}"${m === minutes ? ' selected' : ''}>${label}</option>`
  ).join('');
}

function subFormatDate(ts) {
  if (!ts) return 'never';
  try {
    return new Date(ts * 1000).toLocaleString();
  } catch (e) {
    return 'unknown';
  }
}

async function loadSubscriptions() {
  const list = $('subscription-list');
  if (!list) return;
  const intervalSelect = $('subscription-interval');
  if (intervalSelect && !intervalSelect.options.length) {
    intervalSelect.innerHTML = subIntervalOptions(0);
  }
  if (!window.pywebview?.api?.get_subscriptions) {
    list.innerHTML = '<div class="s-label u-fs-11_5">Following is unavailable in this build.</div>';
    return;
  }
  try {
    renderSubscriptions(await window.pywebview.api.get_subscriptions());
  } catch (e) {
    list.innerHTML = '<div class="s-label u-fs-11_5 u-c-red">Unable to load subscriptions.</div>';
    syncSubscriptionSelection();
  }
}

function renderSubscriptions(subs) {
  const list = $('subscription-list');
  if (!list) return;

  if (subs?.error) {
    list.innerHTML = '<div class="s-label u-fs-11_5 u-c-red">Failed to load: ' + regEscapeHtml(subs.error) + '</div>';
    syncSubscriptionSelection();
    return;
  }
  if (!subs || !subs.length) {
    list.innerHTML = emptyState(
      'user',
      'Not following anything yet',
      'Paste an artist or playlist link above to be told — or have it downloaded — when something new appears.',
    );
    syncSubscriptionSelection();
    return;
  }

  list.innerHTML = subs.map(subRowHtml).join('');
  subWireImages(list);
  subFillMissingDetails(subs);
  syncSubscriptionSelection();
}

// ── Multi-select and "Download all" (issue #303) ───────────────────────
// Ids survive a re-render (loadSubscriptions redraws every row after each
// change), so a selection is not lost when one row is paused.
const selectedSubscriptions = new Set();

function toggleSubscriptionSelected(id, on) {
  if (on) selectedSubscriptions.add(id); else selectedSubscriptions.delete(id);
  syncSubscriptionSelection();
}

function selectAllSubscriptions(on) {
  document.querySelectorAll('#subscription-list .sub-select input').forEach(box => {
    box.checked = !!on;
    const id = box.closest('.sub-row')?.dataset.subId;
    if (id) (on ? selectedSubscriptions.add(id) : selectedSubscriptions.delete(id));
  });
  syncSubscriptionSelection();
}

// Pure, for tests: the label of the bulk button for `selected` of `total`.
function subscriptionDownloadLabel(selected, total) {
  if (!total) return 'Download all';
  if (!selected || selected >= total) return 'Download all';
  return `Download ${selected} selected`;
}

function syncSubscriptionSelection() {
  const rows = [...document.querySelectorAll('#subscription-list .sub-row')];
  const live = new Set(rows.map(r => r.dataset.subId));
  for (const id of [...selectedSubscriptions]) if (!live.has(id)) selectedSubscriptions.delete(id);
  rows.forEach(row => {
    const box = row.querySelector('.sub-select input');
    if (box) box.checked = selectedSubscriptions.has(row.dataset.subId);
  });
  const all = $('subscription-select-all');
  if (all) {
    all.checked = rows.length > 0 && selectedSubscriptions.size === rows.length;
    all.indeterminate = selectedSubscriptions.size > 0 && selectedSubscriptions.size < rows.length;
    all.disabled = !rows.length;
  }
  const btn = $('subscription-redownload-btn');
  if (btn) {
    btn.textContent = subscriptionDownloadLabel(selectedSubscriptions.size, rows.length);
    btn.disabled = !rows.length;
  }
}

async function redownloadSubscriptions() {
  const api = window.pywebview?.api;
  if (!api?.redownload_subscriptions) {
    showToast('Downloading followed catalogues is unavailable in this build.', 'error');
    return;
  }
  const ids = [...selectedSubscriptions];
  const what = ids.length
    ? `the ${ids.length} selected artist${ids.length === 1 ? '' : 's'} and playlist${ids.length === 1 ? '' : 's'}`
    : 'every artist and playlist you follow';
  if (!(await askConfirm(
    `Download the whole catalogue of ${what}? Tracks already in your library are skipped. This can queue a lot of downloads.`,
    { title: 'Download all', ok: 'Download all' },
  ))) return;
  const results = $('subscription-results');
  if (results) {
    results.innerHTML = '<div class="s-label u-fs-11_5">Listing the full catalogues…</div>';
    $('subscription-results-section').style.display = '';
  }
  try {
    if (!(await settingsReady())) return;
    const res = await api.redownload_subscriptions(ids, buildConfig());
    if (res && res.ok === false) {
      showToast(res.error || 'Could not start the download.', 'error');
      if (results) results.innerHTML = '';
      return;
    }
    showToast(`Queueing the full catalogue of ${res?.count || ids.length || 'all'} subscription(s)…`);
  } catch (e) {
    showToast('Could not start the download.', 'error');
    if (results) results.innerHTML = '<div class="s-label u-fs-11_5 u-c-red">Could not start the download.</div>';
  }
}

// A picture that no longer loads (an expired CDN link) shows the kind's
// icon instead of an empty frame.
function subWireImages(root) {
  root.querySelectorAll('.sub-art img').forEach(img => img.addEventListener('error', () => {
    const art = img.parentElement;
    if (!art) return;
    const playlist = art.classList.contains('is-playlist');
    art.classList.add('is-empty');
    art.innerHTML = playlist
      ? '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M9 18V5l12-2v13"/><circle cx="6" cy="18" r="3"/><circle cx="18" cy="16" r="3"/></svg>'
      : '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="8" r="4"/><path d="M4 21a8 8 0 0 1 16 0"/></svg>';
  }, { once: true }));
}

const SUB_GROUP_LABELS = {
  'album,single': 'Albums & singles', album: 'Albums', single: 'Singles', all: 'Everything',
};

function subRelative(ts) {
  if (!ts) return 'never checked';
  const s = Math.round(Date.now() / 1000 - ts);
  if (s < 60) return 'checked just now';
  if (s < 3600) return `checked ${Math.round(s / 60)} min ago`;
  if (s < 86400) return `checked ${Math.round(s / 3600)} h ago`;
  return `checked ${Math.round(s / 86400)} d ago`;
}

// One followed artist or playlist: its picture, name and description, what
// has been seen, and its controls. Artists get a round photo, playlists a
// square cover, as in the music apps.
function subRowHtml(s) {
  const id = regEscapeHtml(s.id);
  const isPlaylist = s.kind === 'playlist';
  const target = isPlaylist ? 'playlist' : 'artist';
  const name = regEscapeHtml(s.name || (isPlaylist ? 'Playlist' : 'Artist'));
  const icon = isPlaylist
    ? '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M9 18V5l12-2v13"/><circle cx="6" cy="18" r="3"/><circle cx="18" cy="16" r="3"/></svg>'
    : '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="8" r="4"/><path d="M4 21a8 8 0 0 1 16 0"/></svg>';
  const art = s.image_url
    ? `<img src="${regEscapeHtml(s.image_url)}" alt="" loading="lazy" referrerpolicy="no-referrer">`
    : icon;
  const facts = [
    s.subtitle ? regEscapeHtml(s.subtitle) : '',
    isPlaylist ? '' : regEscapeHtml(SUB_GROUP_LABELS[s.include_groups] || s.include_groups),
  ].filter(Boolean).join(' · ');
  const seen = `${s.seen_count} ${isPlaylist ? 'track' : 'release'}${s.seen_count === 1 ? '' : 's'} seen`;
  const next = s.next_check_at && s.enabled
    ? ` · next ${regEscapeHtml(subFormatDate(s.next_check_at))}`
    : '';
  const status = !s.enabled
    ? '<span class="sub-state paused">Paused</span>'
    : (s.interval_minutes ? '<span class="sub-state auto">Auto</span>' : '');
  const err = s.last_error
    ? `<div class="sub-error" title="${regEscapeHtml(s.last_error)}">Last check failed: ${regEscapeHtml(s.last_error)}</div>`
    : '';
  return `
    <div class="sub-row ${s.enabled ? '' : 'is-paused'}" data-sub-id="${id}">
      <label class="sub-select" title="Select ${name}">
        <input type="checkbox" aria-label="Select ${name}"
               data-onchange="toggleSubscriptionSelected('${id}', this.checked)">
      </label>
      <a class="sub-art ${isPlaylist ? 'is-playlist' : 'is-artist'}${s.image_url ? '' : ' is-empty'}"
         href="${regEscapeHtml(s.url)}" target="_blank" rel="noopener" title="Open on Spotify">${art}</a>
      <div class="sub-main">
        <div class="sub-name-row">
          <span class="sub-kind">${isPlaylist ? 'Playlist' : 'Artist'}</span>
          <span class="sub-name" title="${regEscapeHtml(s.url)}">${name}</span>
          ${status}
        </div>
        ${facts ? `<div class="sub-facts">${facts}</div>` : ''}
        <div class="sub-meta">${seen} · ${regEscapeHtml(subRelative(s.last_checked_at))}${next}</div>
        ${err}
      </div>
      <div class="sub-actions">
        <select title="Check this ${target} automatically and download what is new"
                aria-label="Schedule for ${name}"
                data-onchange="setSubscriptionInterval('${id}', this.value)">
          ${subIntervalOptions(s.interval_minutes)}
        </select>
        <button class="act-btn secondary sub-btn" type="button"
                data-onclick="toggleSubscription('${id}', ${s.enabled ? 'false' : 'true'})"
                title="${s.enabled ? `Stop checking this ${target} without forgetting what has been seen` : `Resume checking this ${target}`}">
          ${s.enabled ? 'Pause' : 'Resume'}
        </button>
        <button class="act-btn secondary sub-btn" type="button"
                data-onclick="resetSubscription('${id}')"
                title="Forget what this subscription has seen, so the whole back catalogue counts as new again">
          Reset
        </button>
        <button class="act-btn secondary sub-btn sub-unfollow" type="button"
                data-onclick="removeSubscription('${id}')" title="Stop following this ${target}">
          Unfollow
        </button>
      </div>
    </div>`;
}

// Rows followed before pictures were stored get them now, one at a time in
// the background, each row redrawn as its details arrive. Asked once per id
// per page load, so a link Spotify cannot describe is not asked forever.
const subDetailsAsked = new Set();
async function subFillMissingDetails(subs) {
  if (!window.pywebview?.api?.refresh_subscription_details) return;
  for (const s of subs || []) {
    if (s.image_url || subDetailsAsked.has(s.id)) continue;
    subDetailsAsked.add(s.id);
    try {
      const res = await window.pywebview.api.refresh_subscription_details(s.id);
      if (!res?.ok || !res.subscription) continue;
      const row = document.querySelector(`.sub-row[data-sub-id="${CSS.escape(s.id)}"]`);
      if (row) {
        row.outerHTML = subRowHtml(res.subscription);
        const fresh = document.querySelector(`.sub-row[data-sub-id="${CSS.escape(s.id)}"]`);
        if (fresh) subWireImages(fresh);
      }
    } catch (e) { /* the row stays as it is */ }
  }
}

const SPOTIFY_ARTIST_URL = /^https?:\/\/open\.spotify\.com\/(?:intl-[a-z-]+\/)?artist\/[A-Za-z0-9]+(?:[/?#].*)?$/i;

// Under the bulk box: how many artists the pasted text holds, and how many
// lines are not artist links, before the user presses the button.
function updateBulkFollowCount() {
  const urls = parseSubscriptionUrlList($('subscription-bulk-input')?.value);
  const bad = urls.filter(url => !SPOTIFY_ARTIST_URL.test(url)).length;
  const good = urls.length - bad;
  const count = $('subscription-bulk-count');
  const btn = $('subscription-bulk-btn');
  if (count) {
    const parts = [];
    if (good) parts.push(`${good} ${good === 1 ? 'artist' : 'artists'}`);
    if (bad) parts.push(`${bad} not ${bad === 1 ? 'an artist link' : 'artist links'}`);
    count.textContent = parts.join(' · ');
    count.classList.toggle('has-error', bad > 0);
  }
  if (btn) {
    btn.disabled = !good || bad > 0;
    btn.textContent = good > 1 && !bad ? `Follow ${good} artists` : 'Follow all';
  }
}

function parseSubscriptionUrlList(raw) {
  // Split on newlines and commas; trim whitespace and discard empty/duplicate entries.
  const values = String(raw || '').split(/[\n,]+/).map(value => value.trim()).filter(Boolean);
  return [...new Set(values)];
}

async function addSubscriptionsBulk() {
  const input = $('subscription-bulk-input');
  const urls = parseSubscriptionUrlList(input?.value);
  if (!urls.length) {
    showToast('Paste at least one Spotify artist URL.', 'error');
    return;
  }

  const invalid = urls.filter(url => !SPOTIFY_ARTIST_URL.test(url));
  if (invalid.length) {
    showToast('Only Spotify artist URLs are accepted in bulk mode. Check the pasted list.', 'error');
    return;
  }
  if (!(await askConfirm(`Follow ${urls.length} artist(s)?${$('subscription-bulk-backfill')?.checked ? '\nTheir seen history will be reset so existing releases count as new.' : ''}`, { title: 'Follow artists', ok: 'Follow' }))) return;

  const interval = Number($('subscription-interval')?.value || 0);
  const groups = $('subscription-groups')?.value || 'album,single';
  const backfill = !!$('subscription-bulk-backfill')?.checked;
  const results = { added: 0, reset: 0, failed: [] };
  if (!(await settingsReady())) return;

  // Sequential calls avoid flooding Spotify/API and make partial failures clear.
  for (const url of urls) {
    try {
      const res = await window.pywebview.api.add_subscription(
        url, '', groups, '', interval, buildConfig()
      );
      if (!res?.ok) {
        results.failed.push({ url, error: res?.error || 'Could not follow URL.' });
        continue;
      }
      results.added++;
      if (backfill) {
        const reset = await window.pywebview.api.reset_subscription(res.subscription.id);
        if (!reset?.ok) {
          results.failed.push({ url, error: reset?.error || 'Followed, but could not reset seen history.' });
        } else {
          results.reset++;
        }
      }
    } catch (e) {
      results.failed.push({ url, error: e?.message || 'Request failed.' });
    }
  }

  input.value = results.failed.map(({ url }) => url).join('\n');
  updateBulkFollowCount();
  loadSubscriptions();
  if (results.failed.length) {
    showToast(`Followed ${results.added}; reset ${results.reset}; ${results.failed.length} failed. See the Logs or retry failed URLs.`, 'error');
    results.failed.forEach(({ url, error }) => {
      logMessage(`Could not complete bulk follow for ${url}: ${error}`, 'error-quiet');
    });
  } else {
    showToast(`Followed ${results.added} artist(s)${backfill ? ' with unseen back catalogues' : ''}.`);
  }
}

async function addSubscription() {
  if (!(await settingsReady())) return;
  const input = $('subscription-url-input');
  const url = (input?.value || '').trim();
  if (!url) {
    showToast('Paste an artist or playlist link first.', 'error');
    return;
  }
  const interval = Number($('subscription-interval')?.value || 0);
  try {
    const res = await window.pywebview.api.add_subscription(
      url, '', $('subscription-groups')?.value || 'album,single', '',
      interval, buildConfig()
    );
    if (res?.ok) {
      input.value = '';
      const what = res.subscription?.kind === 'playlist' ? 'that playlist' : 'that artist';
      showToast('Now following ' + (res.subscription?.name || what) +
        (interval ? ' — checked automatically.' : '.'));
      loadSubscriptions();
    } else {
      showToast(res?.error || 'Could not follow that link.', 'error');
    }
  } catch (e) {
    showToast('Could not follow that link.', 'error');
  }
}

async function setSubscriptionInterval(id, minutes) {
  if (!(await settingsReady())) return;
  try {
    const res = await window.pywebview.api.set_subscription_interval(
      id, Number(minutes) || 0, buildConfig()
    );
    if (res?.ok) {
      showToast(Number(minutes)
        ? 'Scheduled — new items will be downloaded with your current settings.'
        : 'Back to manual checks.');
    } else {
      showToast(res?.error || 'Could not change the schedule.', 'error');
    }
  } catch (e) {
    showToast('Could not change the schedule.', 'error');
  }
  loadSubscriptions();
}

async function removeSubscription(id) {
  try {
    await window.pywebview.api.remove_subscription(id);
    loadSubscriptions();
  } catch (e) {
    showToast('Could not unfollow.', 'error');
  }
}

async function toggleSubscription(id, enabled) {
  try {
    await window.pywebview.api.set_subscription_enabled(id, enabled);
    loadSubscriptions();
  } catch (e) {
    showToast('Could not update that subscription.', 'error');
  }
}

async function resetSubscription(id) {
  if (!(await askConfirm('Forget what this subscription has seen? The next check with downloading on will treat the whole back catalogue as new.', { title: 'Reset subscription', ok: 'Reset', danger: true }))) return;
  try {
    await window.pywebview.api.reset_subscription(id);
    showToast('Reset. The next check with downloading on will treat the whole back catalogue as new.');
    loadSubscriptions();
  } catch (e) {
    showToast('Could not reset that subscription.', 'error');
  }
}

async function checkSubscriptions(download) {
  const results = $('subscription-results');
  if (results) {
    results.innerHTML = '<div class="s-label u-fs-11_5">Checking…</div>';
    $('subscription-results-section').style.display = '';
  }
  try {
    // The settings go along only when downloading: they are what the
    // downloads use, and they are saved for scheduled checks too.
    if (download && !(await settingsReady())) return;
    await window.pywebview.api.check_subscriptions(
      !!download, download ? buildConfig() : null
    );
  } catch (e) {
    showToast('Could not start the check.', 'error');
  }
}

/* Pushed by SubscriptionsMixin._check_subscriptions_thread when it finishes. */
function subscriptionsChecked(payload) {
  const results = $('subscription-results');
  const section = $('subscription-results-section');
  if (!results || !section) return;
  section.style.display = '';

  if (payload?.error) {
    results.innerHTML = '<div class="s-label u-fs-11_5 u-c-red">' + regEscapeHtml(payload.error) + '</div>';
    return;
  }

  const rows = payload?.results || [];
  if (!rows.length) {
    results.innerHTML = '<div class="s-label u-fs-11_5">Nothing is being followed yet.</div>';
    return;
  }

  results.innerHTML = rows.map((r) => {
    const artist = regEscapeHtml(r.artist || r.url);
    const isPlaylist = r.kind === 'playlist';
    const unit = isPlaylist ? 'track' : 'release';
    if (r.error) {
      return `<div class="sort-item reg-item"><div class="reg-item-main">
        <span class="reg-url">${artist}</span>
        <div class="s-label u-fs-11 u-c-red">${regEscapeHtml(r.error)}</div>
      </div></div>`;
    }
    if (r.watermarked) {
      return `<div class="sort-item reg-item"><div class="reg-item-main">
        <span class="reg-url">${artist}</span>
        <div class="s-label u-fs-11">First check — ${r.total_releases} ${unit}(s) recorded as seen. Only ${isPlaylist ? 'tracks added later' : 'later releases'} will be fetched.</div>
      </div></div>`;
    }
    const releases = (r.new_releases || []).map((rel) =>
      isPlaylist
        ? `<div class="s-label u-fs-11">· ${regEscapeHtml(rel.title)}</div>`
        : `<div class="s-label u-fs-11">· ${regEscapeHtml(rel.title)}${rel.year ? ' (' + regEscapeHtml(rel.year) + ')' : ''} [${regEscapeHtml(rel.type)}]</div>`
    ).join('');
    return `<div class="sort-item reg-item"><div class="reg-item-main">
      <span class="reg-url">${artist}</span>
      <div class="s-label u-fs-11">${(r.new_releases || []).length} new ${unit}(s)${payload?.scheduled ? ' · scheduled check' : ''}</div>
      ${releases}
    </div></div>`;
  }).join('');

  loadSubscriptions();
}
