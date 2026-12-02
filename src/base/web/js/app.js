// base: one page; a slim bar of square tabs, each tab filling the rest. The overview (nodes, sessions, inbox) comes
// every 8 s while the page is in view; each view redraws what it shows from it.
import { h, api, state, toast } from './ui.js';
import * as inbox from './inbox.js';
import * as board from './board.js';
import * as agents from './agents.js';
import * as projects from './projects.js';
import * as git from './git.js';
import * as files from './files.js';
import * as activity from './activity.js';

const VIEWS = { inbox, board, agents, projects, git, files, activity };
const main = document.getElementById('main');
let current = null;

// after the login page (login.js): the view it was opened at, which it couldn't keep, and the sign it waits for that
// the app did load
try {
  const view = sessionStorage.getItem('base-view');
  sessionStorage.removeItem('base-view');
  sessionStorage.removeItem('base-entered');
  if (view && !location.hash) history.replaceState(null, '', view);
} catch (e) { /* none kept */ }

function parse() {
  const [tab, ...rest] = location.hash.slice(1).split('/');
  return { tab: VIEWS[tab] ? tab : 'inbox', args: rest.map((a) => decodeURIComponent(a)) };
}

// each tab where it was left (a click on Agents brings back the chat that was open, on Files the folder): its last
// address, kept in this browser. A click on the tab already open goes to its start, as before.
const TABS = 'base-tabs';
let last = {};
try { last = JSON.parse(localStorage.getItem(TABS) || '{}') || {}; } catch (e) { /* none kept */ }

function remember() {
  const { tab } = parse();
  if (location.hash.slice(1).split('/')[0] !== tab || last[tab] === location.hash) return;
  last[tab] = location.hash;
  try { localStorage.setItem(TABS, JSON.stringify(last)); } catch (e) { /* for this page only */ }
}

function route() {
  remember();
  const { tab, args } = parse();
  for (const b of document.querySelectorAll('#tabs button')) b.classList.toggle('on', b.dataset.tab === tab);
  if (current && current.name === tab && current.view.route) {
    current.view.route(args);
    return;
  }
  if (current && current.view.unmount) current.view.unmount();
  const el = h('section', { class: VIEWS[tab].full ? 'full' : '' });
  main.replaceChildren(el);
  current = { name: tab, view: VIEWS[tab], el };
  VIEWS[tab].mount(el, args);
}

function header() {
  const ov = state.overview;
  const count = document.getElementById('inbox-count');
  const urgent = ov.inbox.filter((i) => ['device', 'agent_input', 'task_input', 'blocked'].includes(i.kind)).length;
  count.hidden = ov.inbox.length === 0;
  count.textContent = urgent ? `${urgent}` : `${ov.inbox.length}`;
  count.title = urgent ? `${urgent} need you` : `${ov.inbox.length} to look at`;
  const mine = here();
  const chips = ov.nodes.map((n) => (n.name === mine ? shareChip(n) : chip(n)));
  if (mine && !ov.nodes.some((n) => n.name === mine)) chips.push(shareChip(null)); // not on the hub yet
  document.getElementById('nodes').replaceChildren(limits(ov), ...chips);
  document.title = urgent ? `(${urgent}) base` : 'base';
}

// In base's Android app (window.BaseApp, android/), the phone's own computer in the top bar is the switch between
// sharing its files and being a viewer only.
// Elsewhere a computer's chip only says how it is: online, offline, or a viewer only (its files not shared).
const here = () => (window.BaseApp && window.BaseApp.node ? window.BaseApp.node() : null);

function chip(n) {
  if (n.sharing === false) return h('span', { class: 'viewer', title: `${n.name}: not sharing its files (a viewer only)` }, `${n.name} · viewer`);
  return h('span', { class: n.online ? 'on' : 'off', title: n.online ? `${n.host || n.name}: online` : `${n.name}: offline` }, n.name);
}

function shareChip(n) {
  const on = window.BaseApp.sharing();
  const live = on && n && n.online;
  return h('button', { class: `share${!on ? ' viewer' : live ? ' on' : ' off'}`, onclick: () => share(n, !on),
    title: on ? "Stop sharing this phone's files: a viewer only" : "Share this phone's files in base" },
  here(), h('span', { class: 'state' }, !on ? ' · viewer' : live ? ' · sharing' : ' · starting'));
}

async function share(n, on) {
  // the hub's word first: it tells the phone's node at each connection, and a node told "no" stops at once
  if (n) { try { await api('POST', `/api/nodes/${encodeURIComponent(n.name)}/share`, { on }); } catch (e) { /* an older hub */ } }
  window.BaseApp.share(on); // the app asks for what it lacks (the token, Android's permission to all files), then starts
  if (!on) toast("This phone is a viewer only: its files are not shared", 4000);
  setTimeout(poll, 1500);
}

// the plan's limits as /usage shows them (the week, Fable's week, the 5-hour one), asked of Anthropic every few
// minutes; else the 5-hour and weekly use Claude Code's status line last gave (no per-model limit there); close to a
// limit, it stands out
function limits(ov) {
  const when = (t) => new Date(t * 1000).toLocaleString([], { weekday: 'short', hour: '2-digit', minute: '2-digit' });
  let list = [];
  let at = null;
  if (ov.plan && ov.plan.windows && ov.plan.windows.length) {
    list = ov.plan.windows.map((w) => ({ label: w.label, pct: Math.round(w.percent), resets: w.resets_at, hot: w.severity && w.severity !== 'normal' }));
    at = ov.plan.at;
  } else if (ov.limits && ov.limits.windows) {
    list = [['five_hour', '5h'], ['seven_day', 'week']].filter(([k]) => ov.limits.windows[k])
      .map(([k, label]) => ({ label, pct: Math.round(ov.limits.windows[k].used_percentage), resets: ov.limits.windows[k].resets_at }));
    at = ov.limits.at;
  }
  if (!list.length) return null;
  return h('span', { class: 'limits', title: `As of ${at ? when(at) : '?'}` }, ...list.map((w) =>
    h('span', { class: `lim${w.pct >= 80 || w.hot ? ' high' : ''}`, title: `${w.label}: ${w.pct}% used${w.resets ? `, resets ${when(w.resets)}` : ''}` },
      `${w.label} ${w.pct}%`)));
}

// this page's version of the site, from its own address (/static/v<version>/js/app.js): a newer one on the hub is
// offered once, as a reload (the page keeps running the scripts it loaded until then)
const WEB = (import.meta.url.match(/\/static\/v([0-9a-f]+)\//) || [])[1];
let offered = false;
function offerReload(web) {
  if (!WEB || !web || web === WEB || offered) return;
  offered = true;
  document.body.append(h('div', { class: 'update' }, 'base was updated.',
    h('button', { class: 'primary', onclick: () => location.reload() }, 'Reload'),
    h('button', { onclick: (e) => e.target.parentElement.remove() }, 'Later')));
}

let failing = false;
async function poll() {
  try {
    state.overview = await api('GET', '/api/overview');
    if (failing) toast('base is back');
    failing = false;
    offerReload(state.overview.web);
    header();
    if (current && current.view.update) current.view.update(state.overview);
  } catch (e) {
    if (e.code === 'network' && !failing) {
      failing = true;
      document.getElementById('nodes').replaceChildren(h('span', { class: 'off' }, 'base unreachable'));
    }
  }
}

document.getElementById('tabs').addEventListener('click', (e) => {
  const b = e.target.closest('button');
  if (!b || !b.dataset.tab) return;
  remember(); // the open tab's address now: a view may have changed it without a hashchange
  const tab = b.dataset.tab;
  location.hash = tab !== parse().tab && last[tab] ? last[tab] : '#' + tab;
});

// the theme's icon, drawn: the ☾ and ☀ characters sit off-centre in most fonts
const MOON = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M20.4 13.3A8.5 8.5 0 1 1 10.7 3.6 7 7 0 0 0 20.4 13.3z"/></svg>';
const SUN = '<svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="4.5"/><path fill="none" stroke="currentColor" '
  + 'stroke-width="2" stroke-linecap="round" d="M19 12h2.5M2.5 12H5M12 19v2.5M12 2.5V5M16.95 16.95l1.77 1.77M5.28 5.28l1.77 1.77'
  + 'M7.05 16.95l-1.77 1.77M18.72 5.28l-1.77 1.77"/></svg>';
const isDark = () => {
  const r = document.documentElement;
  return r.dataset.theme ? r.dataset.theme === 'dark' : !matchMedia('(prefers-color-scheme: light)').matches;
};
const themeIcon = () => {
  document.getElementById('theme').innerHTML = isDark() ? MOON : SUN;
  // the phone's status bar in base installed as an app: the top bar's colour, for the theme now in use
  const bar = document.querySelector('meta[name="theme-color"]');
  const head = getComputedStyle(document.documentElement).getPropertyValue('--head').trim();
  if (bar && head) bar.content = head;
  if (head && window.BaseApp && window.BaseApp.bars) window.BaseApp.bars(head); // the Android app's own bars
};
themeIcon();
matchMedia('(prefers-color-scheme: light)').addEventListener('change', themeIcon); // a phone turning dark at night
document.getElementById('theme').addEventListener('click', () => {
  const root = document.documentElement;
  root.dataset.theme = isDark() ? 'light' : 'dark';
  try { localStorage.setItem('base-theme', root.dataset.theme); } catch (err) { /* kept for this page only */ }
  themeIcon();
});

window.addEventListener('hashchange', route);
document.addEventListener('visibilitychange', () => { if (document.visibilityState === 'visible') poll(); });
setInterval(() => { if (document.visibilityState === 'visible') poll(); }, 8000);

(async () => {
  await poll();
  if (!state.overview) {
    main.replaceChildren(h('div', { class: 'empty' }, 'base is unreachable. Retrying…'));
    while (!state.overview) { await new Promise((r) => setTimeout(r, 4000)); await poll(); }
  }
  route();
})();
