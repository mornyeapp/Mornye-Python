// A stand-in page for node:test: browser scripts run in one vm context with
// just enough DOM for their click handlers and waits.
import vm from 'node:vm';
import { source } from './load.mjs';

export const tick = () => new Promise((resolve) => setImmediate(resolve));

export function deferred() {
  let resolve;
  const promise = new Promise((r) => { resolve = r; });
  return { promise, resolve };
}

export function page(files, globals = {}) {
  const elements = new Map();
  const document = { activeElement: null, body: null };
  function element(id = '') {
    const classes = new Set();
    const attributes = {};
    const el = {
      id, innerHTML: '', textContent: '', value: '', dataset: {}, style: {}, children: [], listeners: {},
      classList: {
        add: (...c) => c.forEach((x) => classes.add(x)),
        remove: (...c) => c.forEach((x) => classes.delete(x)),
        contains: (c) => classes.has(c),
        toggle: (c, on = !classes.has(c)) => (on ? classes.add(c) : classes.delete(c), on),
      },
      setAttribute: (k, v) => { attributes[k] = String(v); },
      getAttribute: (k) => attributes[k] ?? null,
      removeAttribute: (k) => { delete attributes[k]; },
      addEventListener: (type, fn) => { el.listeners[type] = fn; },
      focus: () => { document.activeElement = el; },
      contains: (other) => other === el,
      scrollIntoView() {},
      append(...c) { el.children.push(...c); },
      prepend(...c) { el.children.unshift(...c); },
      before() {},
      remove() { elements.delete(el.id); },
      querySelector: () => null,
      querySelectorAll: () => [],
      closest: () => null,
    };
    return el;
  }
  const $ = (id) => {
    // Made at run time, so absent until appended (as in the page).
    if (id === 'app-announcer') return document.body.children.find((c) => c.id === id) || null;
    if (!elements.has(id)) elements.set(id, element(id));
    return elements.get(id);
  };
  document.body = element('body');
  Object.assign(document, {
    getElementById: $,
    createElement: () => element(),
    querySelector: () => null,
    querySelectorAll: () => [],
  });
  const ctx = vm.createContext({
    document, $, console, setTimeout, clearTimeout,
    MutationObserver: class { observe() {} },
    apiSafe: async (p) => { try { return await p; } catch { return null; } },
    escHtml: (s) => String(s ?? '').replace(/[&<>"]/g, (c) => `&#${c.charCodeAt(0)};`),
    httpUrlOrNull: () => null,
    artSized: (u) => u,
    formatDuration: () => '',
    toasts: [],
    playerOff: () => false, // "Turn off the player" (player_off.test.mjs)
    ...globals,
  });
  ctx.window = ctx;
  ctx.showToast ??= (message, kind) => ctx.toasts.push([message, kind]);
  ctx.toastMgr ??= { error: (m) => ctx.toasts.push([m, 'error']), success() {}, info() {} };
  for (const file of files) vm.runInContext(source(file), ctx);
  return {
    ctx, $, element, document,
    run: (code) => vm.runInContext(code, ctx),
  };
}
