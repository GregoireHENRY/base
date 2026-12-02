// A task, in a panel over the page: its status, text, subtasks, comments (sent to its agent if asked), history.
import { h, api, since, when, sym, toast, labels, statuses, state, sendOnEnter, chatOf, openAt } from './ui.js';

let overlay = null;
let onChange = null;

export function close() {
  if (overlay) overlay.remove();
  overlay = null;
  document.removeEventListener('keydown', escClose);
}

function escClose(e) { if (e.key === 'Escape') close(); }

export async function openTask(id, changed) {
  onChange = changed || null;
  let t;
  try {
    t = await api('GET', `/api/tasks/${id}`);
  } catch (e) {
    toast(e.message);
    return;
  }
  draw(t);
}

export function newTask(project, changed, parent) {
  onChange = changed || null;
  const projects = (state.overview?.projects || []).map((p) => p.id);
  const title = h('input', { type: 'text', placeholder: 'Title', required: true });
  const sel = h('select', {}, ...[...new Set([project, ...projects].filter(Boolean))].map((p) =>
    h('option', { value: p, selected: p === project }, p)));
  const free = h('input', { type: 'text', placeholder: 'or a new project id', pattern: '[a-z0-9][a-z0-9_-]*' });
  const status = h('select', {}, ...statuses().map((s) => h('option', { value: s, selected: s === 'todo' }, labels()[s] || s)));
  const body = h('textarea', { placeholder: 'Details (Markdown)', rows: 6 });
  const save = async () => {
    const p = free.value.trim() || sel.value;
    if (!title.value.trim() || !p) { toast('A title and a project'); return; }
    try {
      const r = await api('POST', '/api/tasks', { project: p, title: title.value, body: body.value, status: status.value, parent });
      changed && changed();
      openTask(r.id, changed);
    } catch (e) { toast(e.message); }
  };
  sendOnEnter(body, save);
  shell(h('div', { class: 'page form' },
    h('h1', {}, parent ? `New subtask of #${parent}` : 'New task'),
    title, h('div', { class: 'form' }, sel, free), status, body,
    h('div', { class: 'actions' }, h('button', { class: 'primary', onclick: save }, 'Create'), h('button', { onclick: close }, 'Cancel'))));
  title.focus();
}

function shell(content, bar) {
  close();
  // a link into the site (a file in Files) opens its page: the panel would hide it
  overlay = h('div', { class: 'overlay', onclick: (e) => { if (e.target === overlay || e.target.closest('a[href^="#"]')) close(); } },
    h('div', { class: 'drawer' }, h('div', { class: 'bar' }, h('button', { onclick: close }, '✕ Close'), bar || null), content));
  document.body.append(overlay);
  document.addEventListener('keydown', escClose);
}

async function link(t, other, btn) {
  btn.disabled = true;
  btn.textContent = 'Linking…'; // its agents are told first: a few seconds
  try {
    const r = await api('POST', `/api/tasks/${t.id}/links`, { other });
    toast([`Linked #${t.id} and #${other}`, r.told.length ? `told ${r.told.join(' and ')}` : null,
      r.warning ? `not told: ${r.warning}` : null].filter(Boolean).join('; '), 7000);
    onChange && onChange();
    draw(r.task);
  } catch (e) {
    toast(e.message);
    btn.disabled = false;
    btn.textContent = 'Link';
  }
}

async function unlink(t, other) {
  try {
    const r = await api('DELETE', `/api/tasks/${t.id}/links/${other}`);
    onChange && onChange();
    draw(r.task);
  } catch (e) { toast(e.message); }
}

async function patch(t, fields) {
  try {
    const nt = await api('PATCH', `/api/tasks/${t.id}`, fields);
    onChange && onChange();
    draw(nt);
  } catch (e) { toast(e.message); }
}

// once at a time: an answer or a comment sent to the agent comes back once it has started on it, a few seconds, and
// a second press meanwhile would send it twice
let sending = false;

async function send(t, kind, text) {
  if (sending) return;
  sending = true;
  const buttons = [...(overlay?.querySelectorAll('.form .actions button') || [])];
  for (const b of buttons) b.disabled = true;
  try {
    const r = await api('POST', `/api/tasks/${t.id}/comments`, { kind, body: text, send: kind === 'comment-send' });
    if (r.warning) toast(`Saved, but not delivered: ${r.warning}`, 6000);
    else if (r.sent) toast(`Sent to ${r.sent}`);
    onChange && onChange();
    draw(r.task);
  } catch (e) {
    toast(e.message);
    for (const b of buttons) b.disabled = false;
  } finally { sending = false; }
}

// each comment, and where it was said in its agent's chat: a click there opens that moment (not a click on a link
// in it, nor one ending a selection)
function commentsOf(t) {
  return t.comments.map((c) => {
    const where = chatOf(c, t.node);
    return h('div', { class: `report${where ? ' jump' : ''}`, title: where ? 'Open this moment of the agent’s chat' : null,
      onclick: where ? (e) => {
        if (e.target.closest('a') || String(getSelection())) return;
        close();
        openAt(where, c.at, c.actor === 'you' ? c.body : null);
      } : null },
      h('div', { class: 'muted small' }, `${c.actor} · ${when(c.at)}${c.sent ? ` · sent to ${c.sent}` : ''}${where ? ' · in its chat ↗' : ''}`),
      h('div', { class: 'md', html: c.html }));
  });
}

// its results, each a link to its page or its file in Files (else nothing on a task to click to reach the notes or
// the slides its agent made)
function resultsOf(t) {
  return (t.results || []).map((r) => {
    const file = r.node && r.root && r.rel != null
      ? '#' + ['files', r.node, r.root, ...r.rel.split('/').filter(Boolean)].map(encodeURIComponent).join('/') : null;
    const links = [
      /^https?:\/\//i.test(r.url || '') ? h('a', { href: r.url, target: '_blank', rel: 'noopener noreferrer' }, 'Open ↗') : null,
      file ? h('a', { href: file }, 'In Files') : null,
    ].filter(Boolean);
    return h('div', { class: 'report' },
      h('div', { class: 'muted small' }, `${r.agent} · ${when(r.at)}`),
      h('div', {}, h('strong', {}, r.title), links.length ? ' · ' : null, ...links.flatMap((a, i) => (i ? [' · ', a] : [a]))),
      !links.length && r.path ? h('div', { class: 'muted small' }, r.path) : null);
  });
}

function historyOf(t, L) {
  return t.events.map((e) => h('div', { class: 'small muted' },
    `${when(e.at)} · ${e.actor} · ${e.kind.replace('_', ' ')}${e.data && e.data.to ? `: ${L[e.data.from] || e.data.from} → ${L[e.data.to] || e.data.to}` : ''}`));
}

// a task deleted from the board, as it was then, to reread: nothing to change on it any more
function drawDeleted(t) {
  shell(h('div', { class: 'page' },
    h('h1', {}, `#${t.id} ${t.title}`),
    h('div', { class: 'muted small' }, [
      h('span', { class: 'tag' }, t.project), t.agent ? h('span', { class: 'tag' }, t.agent) : null,
      `by ${t.origin} · created ${since(t.created)} · deleted ${since(t.deleted)}: kept to reread`]),
    h('h2', {}, 'Details'), h('div', { class: 'md', html: t.html || '<p class="muted">No details.</p>' }),
    t.gone.length ? [h('h2', {}, 'Its subtasks, deleted with it'), ...t.gone.map((s) => h('div', { class: 'small' }, s))] : null,
    h('h2', {}, `Comments (${t.comments.length})`), ...commentsOf(t),
    h('h2', {}, 'History'), ...historyOf(t, labels())));
}

function draw(t) {
  if (t.deleted) { drawDeleted(t); return; }
  const L = labels();
  const seg = h('span', { class: 'seg' }, ...statuses().map((s) =>
    h('button', { class: s === t.status ? 'on' : '', title: L[s], onclick: () => s !== t.status && patch(t, { status: s }) }, L[s] || s)));
  const del = h('button', { onclick: async () => {
    if (!confirm(`Delete task #${t.id} "${t.title}" and its subtasks?`)) return;
    try { await api('DELETE', `/api/tasks/${t.id}`); onChange && onChange(); close(); } catch (e) { toast(e.message); }
  } }, 'Delete');

  const title = h('h1', { title: 'Click to rename', style: 'cursor:text' }, `#${t.id} ${t.title}`);
  title.addEventListener('click', () => {
    const input = h('input', { type: 'text', value: t.title, style: 'width:100%' });
    input.addEventListener('keydown', (e) => {
      if (e.key === 'Enter') patch(t, { title: input.value.trim() || t.title });
      if (e.key === 'Escape') { e.stopPropagation(); draw(t); }
    });
    title.replaceWith(input);
    input.focus();
  });

  const body = h('div', { class: 'md', html: t.html || '<p class="muted">No details.</p>' });
  const editBody = h('button', { onclick: () => {
    const ta = h('textarea', { rows: 10 }, t.body);
    const box = h('div', { class: 'form' }, ta, h('div', { class: 'actions' },
      h('button', { class: 'primary', onclick: () => patch(t, { body: ta.value }) }, 'Save'),
      h('button', { onclick: () => draw(t) }, 'Cancel')));
    sendOnEnter(ta, () => patch(t, { body: ta.value }));
    body.replaceWith(box);
    editBody.remove();
    ta.focus();
  } }, 'Edit details');

  const subs = h('div', { class: 'rows' }, ...t.subtasks.map((s) =>
    h('div', { class: 'row', onclick: () => openTask(s.id, onChange) }, sym(s.status, L[s.status]),
      h('div', { class: 'title' }, s.title), h('div', { class: 'meta' }, L[s.status]))));

  // the tasks linked to it as related: their agents are told, and keep each other informed
  const related = h('div', { class: 'rows' }, ...(t.related || []).map((r) =>
    h('div', { class: 'row', onclick: () => openTask(r.id, onChange) }, sym(r.status, L[r.status]),
      h('div', { class: 'title' }, `#${r.id} ${r.title}`),
      h('div', { class: 'meta' }, h('button', { class: 'x', title: 'Unlink it', onclick: (e) => { e.stopPropagation(); unlink(t, r.id); } }, '×')),
      h('div', { class: 'text' }, [r.project, r.agent, L[r.status]].filter(Boolean).join(' · ')))));
  const linkIt = h('button', { onclick: async () => {
    let list = [];
    try { list = (await api('GET', '/api/tasks')).tasks; } catch (e) { toast(e.message); return; }
    const taken = new Set([t.id, ...(t.related || []).map((r) => r.id)]);
    const pick = h('select', {}, h('option', { value: '' }, 'The task to link…'),
      ...list.filter((x) => !taken.has(x.id)).sort((a, b) => a.id - b.id).map((x) => h('option', { value: x.id }, `#${x.id} ${x.title}`)));
    const go = h('button', { class: 'primary', onclick: () => pick.value && link(t, Number(pick.value), go) }, 'Link');
    linkIt.replaceWith(h('div', { class: 'form' }, pick, h('div', { class: 'actions' }, go, h('button', { onclick: () => draw(t) }, 'Cancel'))));
    pick.focus();
  } }, '+ Link a related task');

  // Needs you holds questions asked through base, answered into the agent's session, and steps only you can take,
  // put there by their agent: those are done, not answered (Answer and Comment read alike for a step, and Comment
  // kept it here)
  const step = t.status === 'input' && t.asked === false;
  const ta = h('textarea', { rows: 3, placeholder: step ? 'A note, if you like' : t.status === 'input' ? 'Your answer' : 'A comment' });
  const acts = [];
  if (step) {
    acts.push(h('button', { class: 'primary', title: t.agent ? `To Done; a note written here goes to ${t.agent}` : 'To Done',
      onclick: () => send(t, 'done', ta.value) }, 'Done'));
  } else if (t.status === 'input') {
    acts.push(h('button', { class: 'primary', title: `Typed into ${t.agent || 'its agent'}'s session`,
      onclick: () => ta.value.trim() && send(t, 'answer', ta.value) }, t.agent ? `Answer ${t.agent}` : 'Answer'));
  }
  if (t.status === 'review') {
    acts.push(h('button', { class: 'primary', onclick: () => send(t, 'approve', ta.value) }, 'Approve: done'));
    acts.push(h('button', { onclick: () => ta.value.trim() ? send(t, 'changes', ta.value) : toast('Say what to change') }, 'Ask for changes'));
  }
  acts.push(h('button', { title: 'Kept on this task, sent to no one', onclick: () => ta.value.trim() && send(t, 'comment', ta.value) }, 'Comment only'));
  if (t.agent && (t.status !== 'input' || step)) acts.push(h('button', { onclick: () => ta.value.trim() && send(t, 'comment-send', ta.value) }, `Comment and send to ${t.agent}`));
  sendOnEnter(ta, () => acts[0].click());
  // and what each verdict on work handed over as finished does (Approve could read as approving the plan)
  const why = step ? h('div', { class: 'muted small' }, `${t.agent || 'An agent'} left you a step to take, not a question: do it, then press Done.`)
    : t.status === 'review' && t.agent ? h('div', { class: 'muted small' }, `${t.agent} handed it over as finished. `
      + `Approve it if it is right: it goes to Done, and ${t.agent} is not told. If not, write what to change and press `
      + `Ask for changes: ${t.agent} gets it, and the task goes back to In progress.`)
    : null;

  const comments = commentsOf(t);
  const history = historyOf(t, L);

  shell(h('div', { class: 'page' },
    title,
    h('div', { class: 'muted small' }, [
      h('span', { class: 'tag' }, t.project), t.agent ? h('span', { class: 'tag' }, t.agent) : null,
      `by ${t.origin} · created ${since(t.created)} · changed ${since(t.updated)}`]),
    h('h2', {}, 'Details'), body, editBody,
    h('h2', {}, `Subtasks (${t.subtasks.length})`), subs,
    h('button', { onclick: () => newTask(t.project, onChange, t.id) }, '+ Subtask'),
    h('h2', {}, `Related (${(t.related || []).length})`), related, linkIt,
    (t.results || []).length ? [h('h2', {}, `Results (${t.results.length})`), ...resultsOf(t)] : null,
    h('h2', {}, `Comments (${t.comments.length})`), ...comments,
    h('div', { class: 'form' }, why, ta, h('div', { class: 'actions' }, acts)),
    h('h2', {}, 'History'), ...history), h('span', {}, seg, del));
}
