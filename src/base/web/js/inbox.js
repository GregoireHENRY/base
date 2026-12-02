// The inbox: what needs you now, first what waits for you (agents at a question or an approval, questions asked
// through base, blockers), then what to review (tasks, finished sessions), then new results. Its History (#inbox/
// history): everything it ever showed, as it was then, dismissed or not.
import { h, api, ago, since, hm, dayOf, sym, go, toast, state, plain, rawUrl, IMAGE, sendOnEnter } from './ui.js';
import { openTask } from './task.js';
import { feedbackFor } from './results.js';

let root = null;
let open = new Set(); // rows whose answer box or screen is open: kept across redraws
let mode = 'now'; // or 'history'
let past = null; // the history once read: { items, more }

export function mount(el, args) {
  root = el;
  route(args);
}

export function route(args) {
  mode = args && args[0] === 'history' ? 'history' : 'now';
  if (mode === 'history') loadPast(); else draw();
}

export function update() { if (root && mode === 'now' && !root.querySelector('textarea:focus')) draw(); }

export function unmount() { root = null; }

function bar() {
  return h('div', { class: 'bar' }, h('span', { class: 'seg' },
    h('button', { class: mode === 'now' ? 'on' : '', onclick: () => go('inbox') }, 'Inbox'),
    h('button', { class: mode === 'history' ? 'on' : '', onclick: () => go('inbox', 'history'),
      title: 'Everything the inbox showed, as it was then: dismissed or dealt with too' }, 'History')));
}

async function dismiss(key) {
  try { await api('POST', '/api/seen', { key }); } catch (e) { toast(e.message); }
  const ov = state.overview;
  ov.inbox = ov.inbox.filter((i) => i.key !== key);
  draw();
}

const GROUPS = [
  ['Needs you', ['device', 'agent_input', 'task_input', 'blocked']],
  ['To review', ['task_review', 'agent_done']],
  ['New results', ['result']],
];

function draw() {
  const items = state.overview.inbox;
  const page = h('div', { class: 'page' });
  if (!items.length) page.append(h('div', { class: 'empty' }, 'Nothing needs you. ', h('a', { href: '#agents' }, 'Agents'), ' · ', h('a', { href: '#board' }, 'Board')));
  for (const [name, kinds] of GROUPS) {
    const these = items.filter((i) => kinds.includes(i.kind));
    if (!these.length) continue;
    page.append(h('div', { class: 'group' }, `${name} · ${these.length}`), h('div', { class: 'rows' }, these.map(row)));
  }
  root.replaceChildren(bar(), page);
}

async function loadPast(older) {
  try {
    const last = older && past && past.items.length ? past.items[past.items.length - 1].at : null;
    const r = await api('GET', `/api/inbox/history${last ? `?before=${last}` : ''}`);
    past = last ? { items: past.items.concat(r.items), more: r.more } : r;
  } catch (e) {
    toast(e.message);
    past = past || { items: [], more: false };
  }
  if (root && mode === 'history') drawPast();
}

function drawPast() {
  const page = h('div', { class: 'page' });
  if (!past.items.length) page.append(h('div', { class: 'empty' }, 'Nothing yet: what comes to the inbox is kept here, dismissed or not.'));
  let day = '';
  let rows = null;
  for (const i of past.items) {
    if (dayOf(i.at) !== day) {
      day = dayOf(i.at);
      rows = h('div', { class: 'rows' });
      page.append(h('div', { class: 'group' }, day), rows);
    }
    rows.append(pastRow(i));
  }
  if (past.more) page.append(h('div', { class: 'actions', style: 'padding:10px' }, h('button', { onclick: () => loadPast(true) }, 'Older')));
  root.replaceChildren(bar(), page);
}

function stateOf(i) {
  if (i.current) return 'in the inbox';
  if (i.kind === 'result' && i.comments) return `answered (${i.comments})`;
  if (i.dismissed) return `dismissed ${since(i.dismissed)}`;
  return i.kind.startsWith('task_') ? 'dealt with' : 'gone from the inbox';
}

// an item as the inbox showed it, its text whole (an agent's message is kept to 300 characters: Read has it all)
function pastRow(i) {
  const where = [i.project, i.name, i.node].filter(Boolean).join(' · ');
  const acts = h('div', { class: 'acts', onclick: (e) => e.stopPropagation() });
  const extra = h('div', { class: 'acts', onclick: (e) => e.stopPropagation() });
  const t = i.task || {};
  let title = '';
  let onclick = null;
  let text = i.text || '';
  if (i.kind === 'device') {
    title = `A new device asked to log in: ${i.device.name}`;
    text = `${i.text}, code ${i.device.code}`;
    acts.append(h('button', { onclick: () => go('activity') }, 'Devices'));
  } else if (i.kind === 'agent_input' || i.kind === 'agent_done') {
    title = `${i.name || 'An agent'} ${i.kind === 'agent_done' ? 'finished' : 'waited for you'}`;
    onclick = () => go('agents', i.node, i.session);
    acts.append(h('button', { onclick }, 'Read'));
    if (i.untold) text = 'From before the inbox kept its messages: Read opens the session.';
  } else if (i.kind === 'task_input' || i.kind === 'task_review') {
    title = i.kind === 'task_review' ? `To review: ${t.title}` : t.title;
    onclick = () => openTask(t.id);
    acts.append(h('button', { onclick }, 'Open task'));
  } else if (i.kind === 'blocked') {
    title = `${i.name || 'An agent'} was blocked`;
    onclick = () => go('projects', i.project);
    acts.append(h('button', { onclick }, 'Project'));
  } else if (i.kind === 'result') {
    const d = i.data || {};
    title = i.text;
    text = d.note || '';
    onclick = () => { if (d.root) go('files', d.node, d.root, ...d.rel.split('/')); else if (d.url) window.open(d.url, '_blank', 'noopener'); };
    const talk = h('div', { style: 'width:100%' });
    acts.append(h('button', { onclick }, 'Open'), h('button', { onclick: () => toggleFeedback(i, `past:${i.log}`, talk, false, () => loadPast()) },
      i.comments ? `Comment (${i.comments})` : 'Comment'));
    extra.append(talk);
  }
  acts.prepend(h('span', { class: 'muted small', style: 'padding:0 8px 0 0' }, stateOf(i)));
  return h('div', { class: `row${i.kind.startsWith('task_') ? '' : ' whole'}`, onclick },
    sym(i.kind), h('div', { class: 'title' }, title), h('div', { class: 'meta' }, hm(i.at)),
    h('div', { class: 'text' }, where ? `${where}${text ? ' — ' : ''}` : '', plain(text)), extra, acts);
}

function key(i) { return i.key || `${i.kind}:${i.node || ''}:${i.session || ''}:${i.task ? i.task.id : ''}`; }

function row(i) {
  const k = key(i);
  const where = [i.project, i.name, i.node].filter(Boolean).join(' · ');
  const acts = h('div', { class: 'acts', onclick: (e) => e.stopPropagation() });
  const extra = h('div', { class: 'acts', onclick: (e) => e.stopPropagation() });
  let title = '';
  let onclick = null;
  if (i.kind === 'device') { // a new device asks to log in: in only once allowed here
    const d = i.device;
    title = `A new device asks to log in: ${d.name}`;
    extra.append(h('div', { class: 'small', style: 'width:100%' }, 'Allow it only if it is yours and shows the code ',
      h('b', { class: 'mono' }, d.code), '. Not yours: refuse it, and make a new key (someone has this one).'),
    h('div', { class: 'muted small', style: 'width:100%;overflow-wrap:anywhere' }, d.agent));
    acts.append(h('button', { class: 'primary', onclick: () => decide(i, true) }, 'Allow'),
      h('button', { onclick: () => decide(i, false) }, 'Refuse'));
  } else if (i.kind === 'agent_input') {
    title = `${i.name || 'An agent'} is waiting for you`;
    onclick = () => go('agents', i.node, i.session);
    acts.append(h('button', { onclick }, 'Open chat'), h('button', { onclick: () => toggleScreen(i, k, extra) }, 'Screen'));
    if (open.has(k)) toggleScreen(i, k, extra, true);
  } else if (i.kind === 'task_input' && i.task.asked === false) {
    // a step only you can take, left by its agent: done, not answered; a note goes from the task
    title = i.task.title;
    onclick = () => openTask(i.task.id);
    const done = h('button', { class: 'primary', onclick: async () => {
      if (done.disabled) return;
      done.disabled = true;
      try {
        await api('POST', `/api/tasks/${i.task.id}/comments`, { kind: 'done', body: '' });
        toast('Done');
        state.overview.inbox = state.overview.inbox.filter((x) => x !== i);
        draw();
      } catch (e) {
        toast(e.message);
        done.disabled = false;
      }
    } }, 'Done');
    extra.append(h('div', { class: 'muted small', style: 'width:100%' },
      `${i.task.agent || 'An agent'} left you a step to take, not a question: do it, then press Done.`));
    acts.append(done, h('button', { onclick }, 'Open task'));
  } else if (i.kind === 'task_input') {
    title = i.task.title;
    onclick = () => openTask(i.task.id);
    const ta = h('textarea', { rows: 2, placeholder: i.task.agent ? `Your answer to ${i.task.agent}` : 'Your answer' });
    const btn = h('button', { class: 'primary', onclick: () => answer() }, 'Answer');
    const answer = async () => {
      if (!ta.value.trim() || btn.disabled) return; // once: the hub answers when the agent has started on it
      btn.disabled = true;
      btn.textContent = 'Sending…';
      try {
        const r = await api('POST', `/api/tasks/${i.task.id}/comments`, { kind: 'answer', body: ta.value });
        toast(r.warning ? `Saved, not delivered: ${r.warning}` : r.sent ? `Sent to ${r.sent}` : 'Saved');
        state.overview.inbox = state.overview.inbox.filter((x) => x !== i);
        draw();
      } catch (e) {
        toast(e.message);
        btn.disabled = false;
        btn.textContent = 'Answer';
      }
    };
    sendOnEnter(ta, answer);
    extra.append(h('div', { class: 'form', style: 'width:100%' }, ta, h('div', { class: 'actions' },
      btn, h('button', { onclick }, 'Open task'))));
  } else if (i.kind === 'blocked') {
    title = `${i.name || 'An agent'} is blocked`;
    onclick = () => go('projects', i.project);
    acts.append(h('button', { onclick }, 'Project'), h('button', { onclick: () => dismiss(i.key) }, 'Dismiss'));
  } else if (i.kind === 'task_review') {
    // work its agent handed over as finished, shown by what it says it did (the hub's text): Approve accepts it, to
    // Done, telling no one; changes are asked from the task (its plan above a bare Approve left unclear whether it
    // approved the plan or the work)
    title = i.task.title;
    onclick = () => openTask(i.task.id);
    const who = i.task.agent;
    extra.append(h('div', { class: 'muted small', style: 'width:100%' }, who
      ? `${who} handed it over as finished. Approve if it is right: it goes to Done, and ${who} is not told. If not, Open it and ask for changes.`
      : 'Approve if it is right: it goes to Done.'));
    acts.append(h('button', { class: 'primary', onclick: async () => {
      try { await api('POST', `/api/tasks/${i.task.id}/comments`, { kind: 'approve', body: '' }); toast('Done'); state.overview.inbox = state.overview.inbox.filter((x) => x !== i); draw(); } catch (e) { toast(e.message); }
    } }, 'Approve: done'), h('button', { onclick }, 'Open'));
  } else if (i.kind === 'agent_done') {
    title = `${i.name || 'An agent'} finished`;
    onclick = () => { dismiss(i.key); go('agents', i.node, i.session); };
    acts.append(h('button', { onclick }, 'Read'), h('button', { onclick: () => dismiss(i.key) }, 'Dismiss'));
  } else if (i.kind === 'result') {
    title = i.text;
    const d = i.data || {};
    onclick = () => { if (d.root) go('files', d.node, d.root, ...d.rel.split('/')); else if (d.url) window.open(d.url, '_blank', 'noopener'); };
    if (d.root && d.rel != null && IMAGE.test(d.rel)) {
      // its picture opens it, as Open does (a tap on it did nothing, the clicks around being kept
      // from the row for its buttons and its comment box)
      extra.append(h('img', { src: rawUrl(d.node, d.root, d.rel), style: 'max-width:100%;max-height:220px;background:#fff;cursor:pointer',
        loading: 'lazy', title: 'Open it', onclick }));
    }
    const talk = h('div', { style: 'width:100%' });
    acts.append(...[h('button', { onclick }, 'Open'),
      i.id ? h('button', { onclick: () => toggleFeedback(i, k, talk) }, 'Comment') : null, // a hub from before: none
      h('button', { onclick: () => dismiss(i.key) }, 'Dismiss')].filter(Boolean));
    if (d.note) extra.prepend(h('div', { class: 'muted small', style: 'width:100%' }, d.note));
    extra.append(talk);
    if (open.has(k)) toggleFeedback(i, k, talk, true);
  }
  const text = i.kind === 'result' ? '' : i.text;
  return h('div', { class: 'row', onclick },
    sym(i.kind), h('div', { class: 'title' }, title), h('div', { class: 'meta' }, ago(i.at)),
    h('div', { class: 'text' }, where ? `${where}${text ? ' — ' : ''}` : '', plain(text)), extra, acts);
}

// a new device let in, or refused
async function decide(i, yes) {
  const d = i.device;
  if (yes && !confirm(`Let "${d.name}" in? It will see and do all you can in base, terminals included. Its screen must show ${d.code}.`)) return;
  try {
    await api('POST', `/api/devices/${d.id}/${yes ? 'allow' : 'revoke'}`);
    toast(yes ? `${d.name} is in: its page goes on by itself` : `${d.name} refused`);
    state.overview.inbox = state.overview.inbox.filter((x) => x !== i);
    draw();
  } catch (e) { toast(e.message, 6000); }
}

// your feedback on a result, to the agent that posted it; delivered, the result leaves the inbox
async function toggleFeedback(i, k, box, keep, sent) {
  if (!keep && open.has(k)) { open.delete(k); box.replaceChildren(); return; }
  open.add(k);
  if (!box.firstChild) box.append(h('div', { class: 'muted small' }, 'Loading…'));
  try {
    box.replaceChildren(await feedbackFor(i.id, () => {
      open.delete(k);
      if (sent) { sent(); return; }
      state.overview.inbox = state.overview.inbox.filter((x) => x.key !== i.key);
      draw();
    }));
    if (!keep) box.querySelector('textarea')?.focus();
  } catch (e) { box.replaceChildren(h('div', { class: 'err small' }, e.message)); }
}

async function toggleScreen(i, k, box, keep) {
  if (!keep && open.has(k)) { open.delete(k); box.replaceChildren(); return; }
  open.add(k);
  box.replaceChildren(h('div', { class: 'muted small' }, 'Reading the screen…'));
  try {
    const r = await api('GET', `/api/agents/${encodeURIComponent(i.node)}/${i.session}/screen?lines=40`);
    const press = async (keys) => {
      try {
        await api('POST', `/api/agents/${encodeURIComponent(i.node)}/${i.session}/keys`, { keys });
        toast(`Pressed ${keys.join(' ')}`);
        setTimeout(() => toggleScreen(i, k, box, true), 1200);
      } catch (e) { toast(e.message); }
    };
    box.replaceChildren(h('div', { style: 'width:100%' },
      h('pre', { class: 'screen' }, r.text),
      h('div', { class: 'actions', style: 'display:flex;flex-wrap:wrap' },
        h('span', { class: 'muted small', style: 'padding:0 6px' }, 'Press:'),
        ...['1', '2', '3', 'enter', 'esc', 'up', 'down'].map((kk) => h('button', { onclick: () => press([kk]) }, kk)),
        h('button', { onclick: () => toggleScreen(i, k, box, true) }, '↻'))));
  } catch (e) {
    box.replaceChildren(h('div', { class: 'err small' }, e.message));
  }
}
