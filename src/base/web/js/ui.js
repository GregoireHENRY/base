// What every view uses: building elements, talking to the hub, times and sizes, statuses, the hash route.

// Conditional children (cond ? el : null) are everywhere: replaceChildren, append and prepend skip null and false,
// as h() does, rather than writing "null" in the page. The page runs no code but base's own.
for (const name of ['replaceChildren', 'append', 'prepend']) {
  const native = Element.prototype[name];
  Element.prototype[name] = function (...kids) {
    return native.apply(this, kids.flat(Infinity).filter((k) => k != null && k !== false));
  };
}

export function h(tag, attrs, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v == null || v === false) continue;
    if (k === 'class') el.className = v;
    else if (k === 'text') el.textContent = v;
    else if (k === 'html') el.innerHTML = v; // only HTML made by the hub: Markdown rendered with raw HTML escaped
    else if (k.startsWith('on')) el.addEventListener(k.slice(2), v);
    else if (k === 'dataset') Object.assign(el.dataset, v);
    else if (k === 'style') el.style.cssText = v; // through the CSSOM: the CSP forbids style attributes
    else if (v === true) el.setAttribute(k, '');
    else el.setAttribute(k, v);
  }
  for (const kid of kids.flat(Infinity)) {
    if (kid == null || kid === false) continue;
    el.append(kid instanceof Node ? kid : String(kid));
  }
  return el;
}

export class ApiError extends Error {
  constructor(message, status, code) { super(message); this.status = status; this.code = code; }
}

export async function api(method, url, body) {
  const opt = { method, credentials: 'same-origin', headers: { 'X-Base': '1' } };
  if (body !== undefined) {
    opt.headers['Content-Type'] = 'application/json';
    opt.body = JSON.stringify(body);
  }
  let r;
  try {
    r = await fetch(url, opt);
  } catch (e) {
    throw new ApiError('base is unreachable', 0, 'network');
  }
  if (r.status === 401) {
    const d = await r.json().catch(() => ({}));
    if (d.error && d.error.code === 'login') { location.reload(); }
    throw new ApiError('not logged in', 401, 'login');
  }
  const data = (r.headers.get('content-type') || '').includes('json') ? await r.json() : await r.text();
  if (!r.ok) {
    const e = (data && data.error) || {};
    // while base restarts, Cloudflare answers with its own error page: a word, never that page (it once filled the chat)
    if ([502, 503, 504, 520, 521, 522, 523, 524].includes(r.status) && !e.message) {
      throw new ApiError(`base is restarting or out of reach (${r.status}): it tries again`, r.status, 'down');
    }
    const text = typeof data === 'string' && data.length < 300 && !/^\s*</.test(data) ? data : '';
    throw new ApiError(e.message || text || `${r.status} ${r.statusText}`, r.status, e.code);
  }
  return data;
}

export const get = (url) => api('GET', url);

export function qs(params) {
  return new URLSearchParams(Object.entries(params).filter(([, v]) => v != null && v !== '')).toString();
}

export function ago(t) {
  if (!t) return '';
  const s = Date.now() / 1000 - t;
  if (s < 60) return 'now';
  if (s < 3600) return `${Math.floor(s / 60)} min`;
  if (s < 86400) return `${Math.floor(s / 3600)} h`;
  if (s < 86400 * 30) return `${Math.floor(s / 86400)} d`;
  return new Date(t * 1000).toLocaleDateString();
}

// "just now", "5 min ago"...
export function since(t) {
  const a = ago(t);
  return !a ? '' : a === 'now' ? 'just now' : `${a} ago`;
}

// a Markdown text as plain text, for one-line previews
export function plain(text) {
  return (text || '').replace(/```[\s\S]*?```/g, ' ').replace(/`([^`]*)`/g, '$1').replace(/\*\*([^*]*)\*\*/g, '$1')
    .replace(/\[([^\]]*)\]\([^)]*\)/g, '$1').replace(/^\s*[-*#>]+\s*/gm, '').replace(/\s+/g, ' ').trim();
}

export function when(t) {
  return t ? new Date(t * 1000).toLocaleString([], { dateStyle: 'medium', timeStyle: 'short' }) : '';
}

// a history's day headings (Today, Yesterday, Mon 3 Mar) and the time of day under them
export function dayOf(t) {
  const d = new Date(t * 1000);
  const today = new Date();
  const yesterday = new Date(today.getFullYear(), today.getMonth(), today.getDate() - 1);
  if (d.toDateString() === today.toDateString()) return 'Today';
  if (d.toDateString() === yesterday.toDateString()) return 'Yesterday';
  return d.toLocaleDateString([], { weekday: 'short', day: 'numeric', month: 'short',
    year: d.getFullYear() === today.getFullYear() ? undefined : 'numeric' });
}

export function hm(t) {
  return t ? new Date(t * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }) : '';
}

// where in an agent's chat a comment was said (a click on a task's comment opens that moment there):
// the session kept with it, else the live session of its agent's name (its own words, on that computer) or of
// where it was sent (yours); null for words never in a chat
export function chatOf(c, node) {
  if (c.session) {
    const i = c.session.indexOf('/');
    return { node: c.session.slice(0, i), id: c.session.slice(i + 1) };
  }
  let want = null;
  if (c.actor !== 'you') want = { node, name: c.actor };
  else if (c.sent) want = { node: c.sent.slice(0, c.sent.indexOf('/')), name: c.sent.slice(c.sent.indexOf('/') + 1) };
  if (!want || !want.name) return null;
  const s = ((state.overview && state.overview.sessions) || []).find((x) => (!want.node || x.node === want.node)
    && (x.name === want.name || x.title === want.name));
  return s ? { node: s.node, id: s.id } : null;
}

// that moment, in Agents: the turn it fell in, shown and lit. Your own words are looked for too (handed over
// here, not in the address): your message may show a few seconds off the time base kept (another computer's clock),
// or wait in the chat while the agent works
export const handoff = { text: null };

export function openAt(where, at, text) {
  handoff.text = text || null;
  go('agents', where.node, where.id, `at:${Math.floor(at)}`);
}

export function iso(s) {
  const t = Date.parse(s || '');
  return Number.isNaN(t) ? null : t / 1000;
}

export function size(n) {
  if (n == null) return '';
  if (n < 1024) return `${n} B`;
  if (n < 1024 ** 2) return `${(n / 1024).toFixed(n < 10240 ? 1 : 0)} kB`;
  if (n < 1024 ** 3) return `${(n / 1024 ** 2).toFixed(1)} MB`;
  return `${(n / 1024 ** 3).toFixed(1)} GB`;
}

let toastTimer = null;
export function toast(msg, ms = 3500) {
  document.querySelector('.toast')?.remove();
  const el = h('div', { class: 'toast', text: msg });
  document.body.append(el);
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => el.remove(), ms);
}

// statuses of sessions and tasks: one symbol each; what needs you is inverted (css)
export const SYM = {
  input: '?', working: '●', done: '✓', idle: '○', shell: '$', offline: '–', unknown: '·',
  doing: '●', todo: '○', blocked: '■', review: '◆',
  agent_input: '?', task_input: '?', task_review: '◆', agent_done: '✓', result: '▣', device: '!',
};
export const SESSION_LABEL = {
  input: 'waiting for you', working: 'working', done: 'finished', idle: 'idle', shell: 'in a shell',
  offline: 'computer offline', unknown: 'unknown', device: 'a new device asks to log in',
};
export function sym(st, title) {
  return h('span', { class: `st st-${st}`, title: title || SESSION_LABEL[st] || st, text: SYM[st] || '·' });
}

// the shared state: the overview the hub sends every few seconds
export const state = { overview: null };

export function labels() {
  return (state.overview && state.overview.labels) || {};
}

export function statuses() {
  return (state.overview && state.overview.statuses) || ['input', 'doing', 'blocked', 'todo', 'review', 'done'];
}

// Groups folded in this browser (a computer's sessions in Agents, an area's projects in Projects), remembered here
// only: a work computer keeps the personal ones out of sight while a home one shows them.
const FOLDED = 'base-folded';
let folds = null;
function foldSet() {
  if (!folds) {
    try { folds = new Set(JSON.parse(localStorage.getItem(FOLDED) || '[]')); } catch (e) { folds = new Set(); }
  }
  return folds;
}

export function isFolded(key) { return foldSet().has(key); }

export function toggleFold(key) {
  const s = foldSet();
  if (!s.delete(key)) s.add(key);
  try { localStorage.setItem(FOLDED, JSON.stringify([...s])); } catch (e) { /* for this page only */ }
}

// a group's heading that folds it: folded, only its name shows, and how many things it hides
export function foldHead(key, label, count, redraw) {
  const shut = isFolded(key);
  return h('button', { class: `group fold${shut ? ' shut' : ''}`, 'aria-expanded': shut ? 'false' : 'true',
    title: shut ? 'Show what is folded here' : 'Fold: hide what is under this heading (this browser remembers it)',
    onclick: () => { toggleFold(key); redraw(); } },
  h('span', { class: 'chev' }, shut ? '▸' : '▾'), label, shut && count ? ` · ${count} hidden` : '');
}

// An order chosen in this browser (the work computer's sessions above the home one's at work, the other way
// at home; projects the same): per kind, the keys in the order wanted, the others after them as they come.
const ORDER = 'base-order';
let orders = null;
function orderOf(kind) {
  if (!orders) {
    try { orders = JSON.parse(localStorage.getItem(ORDER) || '{}') || {}; } catch (e) { orders = {}; }
  }
  return orders[kind] || [];
}

export function ordered(kind, items, keyOf) {
  const want = orderOf(kind);
  const at = (x) => { const i = want.indexOf(keyOf(x)); return i < 0 ? want.length : i; };
  return items.map((x, i) => [x, i]).sort((a, b) => at(a[0]) - at(b[0]) || a[1] - b[1]).map(([x]) => x);
}

// ↑ ↓ beside a heading or a card: one place earlier or later among keys, the order shown
export function mover(kind, keys, key, redraw) {
  orderOf(kind);
  const i = keys.indexOf(key);
  const move = (step) => (e) => {
    e.stopPropagation();
    const k = [...keys];
    [k[i], k[i + step]] = [k[i + step], k[i]];
    orders[kind] = k;
    try { localStorage.setItem(ORDER, JSON.stringify(orders)); } catch (err) { /* for this page only */ }
    redraw();
  };
  return h('span', { class: 'mover' },
    h('button', { title: 'Earlier', disabled: i <= 0, onclick: move(-1) }, '↑'),
    h('button', { title: 'Later', disabled: i < 0 || i >= keys.length - 1, onclick: move(1) }, '↓'));
}

// the route: #tab/arg/arg...
export function go(tab, ...args) {
  const hash = '#' + [tab, ...args.filter((a) => a != null).map((a) => encodeURIComponent(a))].join('/');
  if (location.hash !== hash) location.hash = hash;
}

// a file as it is; with its modification time (version) in the address, a changed file is a new address: the
// browser keeps a file a minute, and a plot written again would otherwise show as it was
export function rawUrl(node, root, path, download, version) {
  return `/api/files/${encodeURIComponent(node)}/raw?${qs({ root, path, v: version || null, download: download ? 1 : null })}`;
}

export const IMAGE = /\.(png|jpe?g|gif|webp|avif|svg|bmp)$/i;
export const PDF = /\.pdf$/i;

// a text box sent with Cmd/Ctrl+Enter
export function sendOnEnter(textarea, send) {
  textarea.addEventListener('keydown', (e) => {
    if (e.key === 'Enter' && (e.metaKey || e.ctrlKey)) { e.preventDefault(); send(); }
  });
}

// a big photo is sent at 2000 px at most, as JPEG: the agent sees no more than that, and it goes through faster
export async function shrink(file) {
  const bmp = await createImageBitmap(file).catch(() => null);
  if (bmp && (file.size > 1.5e6 || Math.max(bmp.width, bmp.height) > 2000)) {
    const k = Math.min(1, 2000 / Math.max(bmp.width, bmp.height));
    const c = document.createElement('canvas');
    c.width = Math.round(bmp.width * k);
    c.height = Math.round(bmp.height * k);
    c.getContext('2d').drawImage(bmp, 0, 0, c.width, c.height);
    return base64(await new Promise((ok) => c.toBlob(ok, 'image/jpeg', 0.88)));
  }
  return base64(file);
}

export function base64(blob) {
  return new Promise((ok, no) => {
    const r = new FileReader();
    r.onload = () => ok(String(r.result).split(',')[1] || '');
    r.onerror = () => no(new Error('could not read the file'));
    r.readAsDataURL(blob);
  });
}

// text into this device's clipboard, from a click (a menu's item): through the clipboard API, else as a selected text
// copied (a browser, or an app's web view, without that API or refusing it); false when neither worked
export async function copyText(text) {
  try {
    await navigator.clipboard.writeText(text);
    return true;
  } catch (e) { /* the older way */ }
  // read-only: no phone keyboard comes up for it
  const ta = h('textarea', { readonly: true, style: 'position:fixed;top:0;left:0;width:1px;height:1px;opacity:0' }, text);
  document.body.append(ta);
  ta.select();
  ta.setSelectionRange(0, text.length);
  let done = false;
  try { done = document.execCommand('copy'); } catch (e) { /* not copied */ }
  ta.remove();
  return done;
}
