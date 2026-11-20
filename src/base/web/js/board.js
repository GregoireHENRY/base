// The board: every project's tasks by status, needs you first. Written by you and by the agents (their reports).
// Its History: every task, done and deleted ones too, newest activity first, to reread.
import { h, api, ago, since, hm, dayOf, go, toast, labels, statuses, state, sym, plain } from './ui.js';
import { openTask, newTask } from './task.js';

let root = null;
let project = '';
let showDone = false;
let tasks = [];
let past = null; // the history, while shown: { tasks, more }

export function mount(el, args) {
  root = el;
  project = args[0] || '';
  load();
  if (past) loadHistory();
}

export function route(args) {
  project = args[0] || '';
  load();
  if (past) loadHistory();
}

export function update() { /* the board reloads on its own changes; the 8 s overview does not carry tasks */ }

export function unmount() { root = null; }

let timer = null;
async function load() {
  clearTimeout(timer);
  try {
    tasks = (await api('GET', `/api/tasks${project ? `?project=${encodeURIComponent(project)}` : ''}`)).tasks;
  } catch (e) { toast(e.message); }
  if (root) draw();
  timer = setTimeout(() => root && !document.querySelector('.overlay') && load(), 20000);
}

function draw() {
  const L = labels();
  const known = new Set([...(state.overview.projects || []).map((p) => p.id), ...tasks.map((t) => t.project)]);
  if (project) known.add(project);
  const chips = h('span', { class: 'chips' },
    h('button', { class: `chip${project ? '' : ' on'}`, onclick: () => go('board') }, 'All'),
    ...[...known].sort().map((p) => h('button', { class: `chip${p === project ? ' on' : ''}`, onclick: () => go('board', p) }, p)));
  const bar = h('div', { class: 'bar' }, chips, h('span', { class: 'grow' }),
    past ? null : h('button', { class: showDone ? 'on' : '', onclick: () => { showDone = !showDone; draw(); } }, showDone ? 'Hide done' : 'Show done'),
    h('button', { class: past ? 'on' : '', title: 'Every task, done and deleted ones too, newest activity first',
      onclick: () => { if (past) { past = null; draw(); } else loadHistory(); } }, 'History'),
    h('button', { class: 'primary', onclick: () => newTask(project, load) }, '+ Task'));
  if (past) { root.replaceChildren(bar, history(L)); return; }
  const top = tasks.filter((t) => !t.parent || !tasks.some((p) => p.id === t.parent));
  const cols = h('div', { class: 'cols' });
  for (const s of statuses()) {
    if (s === 'done' && !showDone) continue;
    const these = top.filter((t) => t.status === s);
    if (!these.length && ['blocked', 'review'].includes(s)) continue;
    cols.append(h('div', { class: `col ${s}` },
      h('div', { class: 'head' }, L[s] || s, h('span', { class: 'muted small' }, these.length)),
      ...these.map(card)));
  }
  root.replaceChildren(bar, tasks.length ? cols : h('div', { class: 'empty' },
    'No tasks yet. Agents add theirs as they report to base; ', h('a', { href: '#', onclick: (e) => { e.preventDefault(); newTask(project, load); } }, 'add one'), '.'));
}

async function loadHistory(older) {
  try {
    const q = new URLSearchParams({ limit: 50 });
    if (project) q.set('project', project);
    const last = older && past && past.tasks.length ? past.tasks[past.tasks.length - 1].last : null;
    if (last) q.set('before', last);
    const r = await api('GET', `/api/tasks/history?${q}`);
    past = last ? { tasks: past.tasks.concat(r.tasks), more: r.more } : r;
  } catch (e) { toast(e.message); return; }
  if (root) draw();
}

// by day, each task with where it stands and its latest comment; a click opens it whole (a deleted one to reread)
function history(L) {
  const page = h('div', { class: 'page' });
  if (!past.tasks.length) page.append(h('div', { class: 'empty' }, 'No task yet.'));
  let day = '';
  let rows = null;
  for (const t of past.tasks) {
    if (dayOf(t.last) !== day) {
      day = dayOf(t.last);
      rows = h('div', { class: 'rows' });
      page.append(h('div', { class: 'group' }, day), rows);
    }
    const where = t.deleted ? `deleted ${since(t.deleted)}` : L[t.status] || t.status;
    const said = t.latest ? `\n${t.latest.actor}: ${plain(t.latest.body)}` : '';
    rows.append(h('div', { class: 'row', onclick: () => openTask(t.id, () => loadHistory()) },
      sym(t.deleted ? 'offline' : t.status, where), h('div', { class: 'title' }, `#${t.id} ${t.title}`),
      h('div', { class: 'meta' }, hm(t.last)),
      h('div', { class: 'text' }, [project ? null : t.project, t.agent, where,
        t.ncomments ? `${t.ncomments} comment${t.ncomments > 1 ? 's' : ''}` : null].filter(Boolean).join(' · '), said)));
  }
  if (past.more) page.append(h('div', { class: 'actions', style: 'padding:10px' }, h('button', { onclick: () => loadHistory(true) }, 'Older')));
  return page;
}

function card(t) {
  const subs = tasks.filter((x) => x.parent === t.id);
  const done = subs.filter((x) => x.status === 'done').length;
  // its number first (tasks are named by it, as "tasks 1 and 5"), and the tasks linked to it
  const related = t.related || [];
  return h('div', { class: 'card', onclick: () => openTask(t.id, load) },
    h('div', { class: 't' }, h('span', { class: 'num' }, `#${t.id}`), ' ', t.title),
    h('div', { class: 'm' }, [project ? null : t.project, t.agent, ago(t.updated),
      related.length ? `linked to ${related.map((x) => `#${x}`).join(', ')}` : null].filter(Boolean).join(' · ')),
    subs.length ? h('div', { class: 'sub' }, `${done}/${subs.length} subtasks`) : null);
}
