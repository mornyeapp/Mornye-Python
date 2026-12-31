// boot-tail.js — the app scripts and the service worker (F1: was inline
// script at the end of index.html).
(function () {
  var t = Date.now();
  // The app script, in load order: classic scripts sharing one global scope,
  // each free to use at load time only what the ones before it declare (see
  // the note at the top of app.js). sw.js and the tests read this list.
  var APP_SCRIPTS = [
    'app.js',
    'js/shell.js',
    'js/home.js',
    'js/settings.js',
    'js/bridge.js',
    'js/albums.js',
    'js/search.js',
    'js/queue.js',
    'js/config.js',
    'js/settings-save.js',
    'js/extensions.js',
    'js/boot.js',
    'js/local-tools.js',
    'js/player.js',
    'js/connect.js',
    'js/now-playing.js', 'js/sleep-timer.js', 'js/equalizer.js',
    'js/listen.js',
    'js/setup.js',
    'js/library.js',
    'js/library-extras.js',
    'js/menus.js',
    'js/side-panel.js',
    'js/nav-history.js',
    'js/art-tint.js',
    'js/following.js',
    'js/services.js', 'js/extensions-page.js',
    'js/radio.js',
    'js/tools-grid.js',
    'js/upkeep.js',
    'js/bulk-tags.js',
    'js/device-copy.js',
    'js/link-owned.js',
    'js/import-review.js',
    'js/rewind.js',
  ];
  // inline-handlers.js first: it binds the data-on<event>="…" handlers of
  // the markup above, which a Content-Security-Policy without
  // 'unsafe-inline' would not run as onclick="…" attributes.
  document.write('<script src="inline-handlers.js?_=' + t + '"><\/script>');
  document.write('<script src="toast-system.js?_=' + t + '"><\/script>');
  APP_SCRIPTS.forEach(function (src) {
    document.write('<script src="' + src + '?_=' + t + '"><\/script>');
  });
  // The command palette and shortcuts (N1): after the app script, whose functions it calls.
  document.write('<script src="palette.js?_=' + t + '"><\/script>');
  // Arrow-key navigation of the sidebar and the Player: after the app script too.
  document.write('<script src="keynav.js?_=' + t + '"><\/script>');
  // Development scenes (js/scenes.js): the page in a fixed, made-up state,
  // only when the address asks for one with ?scene=<name>.
  if (/[?&]scene=/.test(location.search)) {
    document.write('<script src="js/scenes.js?_=' + t + '"><\/script>');
  }
})();

// --web mode only (see sw.js's own comment for what the service worker
// actually does — installability, not offline caching of live data).
// window.__MORNYE_WEB_MODE__ is set by web-shim.js, which webapp.py's
// index() route injects before this script; the desktop pywebview window
// never loads it, so this is a no-op there.
if (window.__MORNYE_WEB_MODE__ && 'serviceWorker' in navigator) {
  navigator.serviceWorker.register('sw.js').catch(function () {
    // Registration failing (e.g. served over plain http:// on a LAN
    // address, where service workers require a secure context) should
    // never block the app itself from working.
  });
}
