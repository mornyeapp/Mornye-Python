// js/sleep-timer.js — stop the music after a while, at the end of the song or
// at the end of the chapter. Kept in memory only.
// Part of the app script: see the note at the top of app.js.

const SLEEP_FADE_MS = 60000;   // the volume falls over the last minute
const SLEEP_RETURN_MS = 2000;  // and comes back over this when cancelled

// {mode: 'time', endsAt, fadeMs} | {mode: 'song'} | {mode: 'chapter', item, start, end}
var sleepTimer = null;
var sleepTicking = 0;
var sleepReturning = 0;
var sleepStoppedAt = -1; // playerToken of the song "End of song" stopped after
var sleepHalted = -1;    // playerToken held when the timer stopped the music

// A deadline on the wall clock: a background window's timers are slowed
// down, so nothing here counts ticks.
function sleepStart(minutes) {
  const ms = minutes * 60000;
  sleepArm({ mode: 'time', endsAt: Date.now() + ms, fadeMs: Math.min(SLEEP_FADE_MS, ms) });
  toastMgr.info(`Sleep timer: ${plural(minutes, 'minute')}`);
}

function sleepAtEndOfSong() {
  sleepArm({ mode: 'song' });
  toastMgr.info('Sleep timer: end of song');
}

function sleepAtEndOfChapter() {
  const item = playerQueue[playerIndex];
  if (!npChapters(item).length) return;
  sleepArm({ mode: 'chapter', item, ...sleepChapterBounds(item, playerEngine.currentTime || 0) });
  toastMgr.info('Sleep timer: end of chapter');
}

function sleepChapterBounds(item, time) {
  const chapters = npChapters(item);
  const at = npChapterAt(chapters, time);
  return { start: at < 0 ? 0 : chapters[at].start, end: chapters[at + 1]?.start ?? Infinity };
}

function sleepArm(timer) {
  // A fade under way comes back gently, unless the new timer fades at once.
  sleepDisarm();
  sleepReturnVolume();
  sleepTimer = timer;
  sleepTicking = setInterval(sleepCheck, 250);
  playerRefreshNext();
}

function sleepDisarm() {
  clearInterval(sleepTicking);
  sleepTimer = null;
}

function sleepCancel() {
  if (!sleepTimer) return;
  sleepDisarm();
  sleepReturnVolume();
  playerRefreshNext();
}

function sleepReturnVolume() {
  clearInterval(sleepReturning);
  const from = playerEngine.fade;
  if (from >= 1) return;
  const started = Date.now();
  sleepReturning = setInterval(() => {
    // Another device's volume is not faded.
    if (playerEngine.kind === 'cast' || playerEngine.kind === 'remote') { clearInterval(sleepReturning); return; }
    const share = Math.min(1, (Date.now() - started) / SLEEP_RETURN_MS);
    playerEngine.setFade(from + (1 - from) * share);
    if (share >= 1) clearInterval(sleepReturning);
  }, 50);
}

// Stops the music; the volume is the user's again.
function sleepStop() {
  sleepDisarm();
  clearInterval(sleepReturning);
  sleepHalted = playerToken;
  if (!playerEngine.paused) {
    playerBecause('the sleep timer');
    playerEngine.pause();
  }
  playerEngine.setFade(1);
  playerRefreshNext();
}

function sleepCheck() {
  const timer = sleepTimer;
  if (!timer) return;
  // Another device plays now: this timer is not for it.
  if (playerEngine.kind === 'remote') { sleepCancel(); return; }
  if (timer.mode === 'chapter') {
    if (playerQueue[playerIndex] !== timer.item) { sleepCancel(); return; }
    const time = playerEngine.currentTime || 0;
    // A jump elsewhere: the end of the chapter it landed in.
    if (time < timer.start - 1 || time > timer.end + 5) sleepSeeked(time);
    else if (time >= timer.end) sleepStop();
    return;
  }
  if (timer.mode !== 'time') return;
  const left = timer.endsAt - Date.now();
  if (left <= 0) { sleepStop(); return; }
  // A receiver is only paused.
  if (left < timer.fadeMs && playerEngine.kind !== 'cast') {
    clearInterval(sleepReturning);
    playerEngine.setFade((left / timer.fadeMs) ** 2);
  }
}

function sleepSeeked(time) {
  if (sleepTimer?.mode !== 'chapter') return;
  Object.assign(sleepTimer, sleepChapterBounds(sleepTimer.item, time));
}

// Whether the engine must not go on to the next file by itself. Any chapter
// timer: a chapter said to start past the file's end is never reached.
function sleepHoldsNext() {
  return sleepTimer?.mode === 'song' || sleepTimer?.mode === 'chapter';
}

// Whether the timer stopped the music during the current load: what is still
// on its way must not start it again.
function sleepStoppedThis() {
  return sleepHalted === playerToken;
}

// Called by playerEnded: true when the music stops here.
function sleepSongEnded() {
  const timer = sleepTimer;
  if (!timer || timer.mode === 'time') return false;
  if (timer.mode === 'chapter' && playerQueue[playerIndex] !== timer.item) return false;
  sleepStoppedAt = playerToken;
  sleepDisarm();
  return true;
}

// Play, after "End of song": the next song, unless the bar was moved back.
function sleepResumeNext() {
  sleepHalted = -1;
  if (sleepStoppedAt !== playerToken) return false;
  sleepStoppedAt = -1;
  if (playerEngine.currentTime < playerEngine.duration - 0.5) return false;
  if (playerPos + 1 >= playerOrder.length && playerRepeat !== 'all') return false;
  playerNext();
  return true;
}

// The entry in Now Playing's More menu, with what is left.
function sleepMenuItem() {
  const timer = sleepTimer;
  const state = !timer ? ''
    : timer.mode === 'song' ? ' (end of song)'
      : timer.mode === 'chapter' ? ' (end of chapter)'
        : ` (${fmtTime(Math.ceil(Math.max(0, timer.endsAt - Date.now()) / 1000))} left)`;
  return { label: `Sleep Timer${state}`, submenu: () => [
    ...[15, 30, 45, 60].map(m => ({ label: `${m} minutes`, action: () => sleepStart(m) })),
    { label: 'Custom…', action: sleepAskCustom },
    ...(playerQueue[playerIndex]?.live ? [] : [{ label: 'End of Song', action: sleepAtEndOfSong }]),
    ...(npChapters(playerQueue[playerIndex]).length ? [{ label: 'End of Chapter', action: sleepAtEndOfChapter }] : []),
    { label: 'Off', disabled: !timer, action: () => { sleepCancel(); toastMgr.info('Sleep timer off'); } },
  ] };
}

function sleepAskCustom() {
  const dialog = document.createElement('dialog');
  dialog.className = 'sleep-dialog';
  dialog.setAttribute('aria-label', 'Sleep timer');
  // Start comes first in the form so that Enter is Start.
  dialog.innerHTML = `<form method="dialog">
    <label>Stop after (minutes)<input type="number" min="1" max="1440" step="1" value="20" required autofocus></label>
    <div><button class="act-btn primary" value="ok">Start</button><button class="act-btn secondary" value="cancel" formnovalidate>Cancel</button></div>
  </form>`;
  // Escape closes this, not Now Playing under it.
  dialog.addEventListener('keydown', e => e.stopPropagation());
  dialog.addEventListener('close', () => {
    const minutes = Math.round(Number(dialog.querySelector('input').value));
    if (dialog.returnValue === 'ok' && minutes > 0) sleepStart(minutes);
    dialog.remove();
  });
  document.body.appendChild(dialog);
  dialog.showModal();
}

playerEngine.addEventListener('timeupdate', sleepCheck);
// Started again, from a receiver's own buttons too.
playerEngine.addEventListener('play', () => { if (!playerEngine.paused) sleepHalted = -1; });
