// Agents: every session on every computer, and one chat at a time read turn by turn: your prompt, then the agent's
// answers, what it did in between folded away (Q&A) or one foldable line per step, as the Claude app shows it
// (Conversation). A turn still running says so, with what it does now. A live session in a herdr pane takes a reply
// from the box at the bottom: typed, quoting paragraphs of the agent's texts (each with its own answer, all sent
// together), with images pasted or picked.
import { h, api, ago, since, when, iso, sym, go, toast, state, plain, qs, SESSION_LABEL, sendOnEnter, foldHead, isFolded, toggleFold, ordered, mover, shrink, handoff } from './ui.js';

export const full = true;
let root = null;
let sel = null; // { node, id, sub }
let mode = 'results';
let past = {}; // node -> past sessions, once asked for
const showHidden = new Set(); // computers whose past sessions put out of sight are shown anyway
let view = null; // the open transcript
let refresh = null;
let ticker = null;
let seenStatus = null; // the open session's status when its chat was last drawn
let selText = ''; // the agent's text selected in the chat, to quote
const drafts = {}; // node/id -> { quotes: [{ text, reply }], text, images: [{ url, path }] }
const openSteps = new Set(); // steps unfolded, kept open across refreshes
const stepCache = new Map(); // step id -> its input and output, once finished

const MODES = [['results', 'Q&A'], ['full', 'Conversation']]; // Q&A was Answers
// turns not opened by you: what woke the agent after its turn had ended
const OTHER = { peer: 'A message from another session:', notification: 'A background task finished:' };
const BLOCKS = new Set(['P', 'PRE', 'BLOCKQUOTE', 'TABLE', 'H1', 'H2', 'H3', 'H4', 'H5', 'H6']);

export function mount(el, args) {
  root = el;
  try { mode = localStorage.getItem('base-agents-mode') || 'results'; } catch (e) { /* default */ }
  if (!MODES.some(([m]) => m === mode)) mode = 'full'; // the texts-only view became the steps' one
  let shut = false;
  try { shut = localStorage.getItem('base-agents-list') === 'hidden'; } catch (e) { /* shown */ }
  root.append(h('div', { class: `split${shut ? ' shut' : ''}` }, h('div', { class: 'list' }), h('div', { class: 'detail' })));
  route(args);
}

// the list of sessions hidden, the chat taking the whole width (on a computer: a phone shows one or the other anyway);
// remembered in this browser
function shutList(shut) {
  root.querySelector('.split').classList.toggle('shut', shut);
  try { localStorage.setItem('base-agents-list', shut ? 'hidden' : 'shown'); } catch (e) { /* for this page only */ }
}

export function route(args) {
  // #agents/<node>/<session>/at:<time>: a moment of it to show, from a comment
  const at = args[2] && args[2].startsWith('at:') ? Number(args[2].slice(3)) : null;
  moment = at || null;
  sel = args.length >= 2 ? { node: args[0], id: args[1], sub: at ? null : args[2] || null } : null;
  root.querySelector('.split').classList.toggle('open', !!sel);
  drawList();
  openChat();
}

export function update() {
  if (!root) return;
  drawList();
  drawHeader();
  const s = session();
  if (sel && view && s && s.status !== seenStatus) loadTurns(); // it finished, started, or waits for you
}

export function unmount() { root = null; clearTimeout(refresh); clearInterval(ticker); ticker = null; }

function session() {
  return sel && state.overview.sessions.find((s) => s.node === sel.node && s.id === sel.id);
}

function drawList() {
  const list = root.querySelector('.list');
  const ov = state.overview;
  const out = [
    h('button', { class: 'unfold', title: 'Show the sessions', onclick: () => shutList(false) }, '›'),
    h('div', { class: 'listbar' }, h('span', {}, 'Sessions'),
      h('button', { title: 'Hide the sessions: the chat takes the whole width (this browser remembers it)', onclick: () => shutList(true) }, '‹ Hide')),
  ];
  // the computers in the order chosen in this browser (work's first at work, home's at home)
  const nodes = ordered('nodes', ov.nodes, (n) => n.name);
  const names = nodes.map((n) => n.name);
  for (const n of nodes) {
    const these = ov.sessions.filter((s) => s.node === n.name);
    // each computer's sessions fold away, past ones too (the personal ones out of sight at work)
    const key = `node:${n.name}`;
    out.push(h('div', { class: 'grouphead' },
      foldHead(key, `${n.name} · ${n.online ? 'online' : `offline${n.seen ? `, seen ${since(n.seen)}` : ''}`}`, these.length, drawList),
      mover('nodes', names, n.name, drawList)));
    if (isFolded(key)) continue;
    for (const s of these) out.push(row(s));
    if (!these.length) out.push(h('div', { class: 'empty small' }, 'No live session.'));
    if (past[n.name]) {
      // the ended ones (live ones are above), those put out of sight shown on demand: no heading over nothing
      const live = new Set(these.map((s) => s.id));
      const ended = past[n.name].filter((p) => !live.has(p.id));
      const out_ = ended.filter((p) => p.hidden).length;
      const shown = ended.filter((p) => !p.hidden || showHidden.has(n.name));
      if (shown.length || out_) out.push(h('div', { class: 'group' }, `${n.name} · past sessions`));
      for (const p of shown) out.push(pastRow(n.name, p));
      if (out_) {
        out.push(h('div', { style: 'padding:4px 10px 10px' }, h('button', { onclick: () => {
          if (!showHidden.delete(n.name)) showHidden.add(n.name);
          drawList();
        } }, showHidden.has(n.name) ? 'Out of sight again' : `Show the ${out_} put out of sight`)));
      }
    } else if (n.online) {
      out.push(h('div', { style: 'padding:4px 10px 10px' }, h('button', { onclick: () => loadPast(n.name) }, 'Past sessions')));
    }
  }
  const scroll = list.scrollTop;
  list.replaceChildren(...out);
  list.scrollTop = scroll;
}

// a live session: its name alone (its project's beside it was a useless second name), its context and
// when it last moved, then what it is doing; folded, that last line goes (this browser remembers it)
function row(s) {
  const on = sel && sel.node === s.node && sel.id === s.id;
  const key = `session:${s.node}/${s.id}`;
  const shut = isFolded(key);
  return h('div', { class: `row session${on ? ' sel' : ''}${shut ? ' shut' : ''}`, onclick: () => go('agents', s.node, s.id) },
    sym(s.status), h('div', { class: 'title' }, s.title || s.name || s.id.slice(0, 8)),
    h('div', { class: 'meta' }, `${s.ctx ? `ctx ${Math.round(s.ctx)}% · ` : ''}${ago(s.at)}`),
    h('button', { class: 'fold-one', 'aria-expanded': shut ? 'false' : 'true',
      title: shut ? 'Unfold: what it is doing' : 'Fold: its name, context and time only (this browser remembers it)',
      onclick: (e) => { e.stopPropagation(); toggleFold(key); drawList(); } }, shut ? '▸' : '▾'),
    h('div', { class: 'text' }, `${SESSION_LABEL[s.status] || s.status}${s.said ? ' — ' + plain(s.said) : ''}`));
}

// an ended session: × puts it out of sight on every device; its transcript stays
function pastRow(node, p) {
  const on = sel && sel.node === node && sel.id === p.id;
  return h('div', { class: `row session${on ? ' sel' : ''}${p.hidden ? ' gone' : ''}`, onclick: () => go('agents', node, p.id) },
    h('span', { class: 'st muted' }, '·'), h('div', { class: 'title' }, p.title || p.asked || p.id.slice(0, 8)),
    h('div', { class: 'meta' }, ago(p.mtime)),
    h('button', { class: 'fold-one', title: p.hidden ? 'Back in the list' : 'Out of the list, on every device (its conversation stays)',
      onclick: async (e) => {
        e.stopPropagation();
        try {
          p.hidden = (await api('POST', `/api/agents/${encodeURIComponent(node)}/${p.id}/hide`, { hidden: !p.hidden })).hidden;
          drawList();
        } catch (err) { toast(err.message); }
      } }, p.hidden ? '↺' : '×'),
    h('div', { class: 'text' }, plain(p.said)));
}

async function loadPast(node) {
  try {
    past[node] = (await api('GET', `/api/agents/${encodeURIComponent(node)}/history`)).sessions;
    const live = new Set(state.overview.sessions.filter((s) => s.node === node).map((s) => s.id));
    if (!past[node].some((p) => !live.has(p.id))) toast(`No past session on ${node}: only the live ones`, 4000);
    drawList();
  } catch (e) { toast(e.message); }
}

// a live session ended from here: its herdr pane closed, Claude Code with it; its conversation stays (past sessions)
async function endSession(s) {
  const name = s.title || s.name || s.id.slice(0, 8);
  if (!confirm(`End ${name}? Its Claude Code stops and its herdr pane closes. Its conversation stays: it shows among the past sessions.`)) return;
  try {
    await api('POST', `/api/agents/${encodeURIComponent(s.node)}/${s.id}/end`);
    toast(`${name} ended`, 4000);
    delete past[s.node]; // read again when asked: it is one of them now
    go('agents');
  } catch (e) { toast(e.message, 6000); }
}

// a session given to a project (projects.toml's agents), or back to its folder's
async function assign(s, project) {
  const agent = s.name || s.title;
  try {
    await api('POST', '/api/projects/assign', { agent, project: project || null });
    toast(project ? `${agent} is in ${project} now` : `${agent}: its folder's project again`, 4000);
  } catch (e) { toast(e.message, 6000); }
}

// a session's settings, switched from base: its permission mode (Shift+Tab, read back from its screen), its model
// and effort (/model, /effort typed in); what it is on, from its status line or else its transcript (the newest of
// its replies and of what /model and /effort printed there)
const MODE_NAMES = { default: 'manual', auto: 'auto', plan: 'plan', acceptEdits: 'accept edits', bypassPermissions: 'bypass', dontAsk: "don't ask" };
const MODEL_ALIASES = ['fable', 'opus', 'sonnet', 'haiku'];
const EFFORT_LEVELS = ['low', 'medium', 'high', 'xhigh', 'max'];
const modeNow = {}; // session id -> the mode its screen showed after a switch from here
// session id -> { model, effort }: { value, at, busy }, sent from here and not yet what the session says. Shown, with
// "…", rather than what it said before (Opus picked, it went back to Fable): its word comes some
// seconds later, or once its turn ends when it works. Still not said after that long idle: it did not take.
const asked = {};
const GRACE = 30000;

const aliasOf = (name) => MODEL_ALIASES.find((a) => String(name || '').toLowerCase().includes(a)) || null;

// a select: what the session is on (or what was just asked of it, with "…"); a value base does not offer, shown but
// not to pick; none known, a blank saying so, not its first value (Fable, low) as if the session said that
function control(values, current, pick, title, { pending = false, blank = null } = {}) {
  const box = h('select', { class: `ctl${pending ? ' pending' : ''}`, title: pending ? `${title}: ${current} sent, not taken yet` : title },
    !current && blank ? h('option', { value: '', selected: true, disabled: true }, `${blank} ?`) : null,
    current && !values.includes(current) ? h('option', { value: current, selected: true, disabled: true }, current) : null,
    ...values.map((v) => h('option', { value: v, selected: v === current }, v === current && pending ? `${v} …` : v)));
  box.addEventListener('change', () => { box.blur(); pick(box.value); }); // let the header redraw it at once
  return box;
}

// what the page shows for a setting: what the session says, unless asked of it since and not said yet
function shown(s, k, said) {
  const p = (asked[s.id] || {})[k];
  if (!p) return { value: said, pending: false };
  if (p.value === said) { // it took
    delete asked[s.id][k];
    return { value: said, pending: false };
  }
  if (s.status === 'working' || s.status === 'input') p.busy = Date.now();
  // an older node reads only the last reply: it says the switch with the next one, so no "did not take" there
  if (nodeCan(s.node, 'sessions.switched') && Date.now() - Math.max(p.at, p.busy || 0) > GRACE) {
    delete asked[s.id][k];
    toast(`${s.title || s.name || 'The session'} still says ${said || 'nothing'}: /${k} ${p.value} did not take`, 8000);
    return { value: said, pending: false };
  }
  return { value: p.value, pending: true };
}

async function switchMode(s, m) {
  toast(`Switching to ${m}…`);
  try {
    const r = await api('POST', `/api/agents/${encodeURIComponent(s.node)}/${s.id}/mode`, { mode: m });
    modeNow[s.id] = r.mode;
    toast(r.reached ? `Mode: ${r.mode}` : `Still ${r.mode}: ${m} did not come up`, 5000);
  } catch (e) { toast(e.message, 6000); }
  drawHeader();
}

async function setting(s, name, value) {
  const mine = { value, at: Date.now() };
  asked[s.id] = { ...asked[s.id], [name]: mine }; // shown at once, not what it said before while it is typed in
  drawHeader();
  try {
    await api('POST', `/api/agents/${encodeURIComponent(s.node)}/${s.id}/command`, { name, value });
    mine.at = Date.now();
    toast(`/${name} ${value} sent${s.status === 'working' ? ': it applies when the session reads it' : ''}`, 5000);
  } catch (e) {
    if (asked[s.id][name] === mine) delete asked[s.id][name];
    toast(e.code === 'agent_blocked' ? 'It is waiting at a question or an approval: answer it from Screen' : e.message, 6000);
  }
  drawHeader();
}

function settings(s) {
  if (!s || sel.sub || !s.pane || s.status === 'offline') return null;
  const mode = modeNow[s.id] || MODE_NAMES[s.mode] || s.mode || 'manual';
  // the status line's model, else its transcript's (an older node: model_id, its last reply's); an alias matched in
  // each in turn, not in both at once: "fable" first found in a stale reply's id outvoted the status line's Opus
  const model = shown(s, 'model', aliasOf(s.model) || aliasOf(s.model_id));
  const effort = shown(s, 'effort', s.effort || null);
  return [
    control(['manual', 'auto', 'plan', 'accept edits'], mode, (m) => switchMode(s, m), 'Permission mode (Shift+Tab in the terminal)'),
    control(MODEL_ALIASES, model.value, (m) => setting(s, 'model', m), `Model${s.model ? `: ${s.model}` : ''} (/model)`,
      { pending: model.pending, blank: 'model' }),
    control(EFFORT_LEVELS, effort.value, (e) => setting(s, 'effort', e), 'Effort (/effort)', { pending: effort.pending, blank: 'effort' }),
  ];
}

// whether a computer's node does this: an older one does not, and its button stays away
function nodeCan(node, feature) {
  const n = state.overview.nodes.find((x) => x.name === node);
  return !!(n && (n.features || []).includes(feature));
}

// the session's project, chosen here (to separate things): its name put in that project's agents in
// projects.toml, or taken out of them all (its folder's project again)
function projectPick(s) {
  const listed = state.overview.projects || [];
  const known = listed.some((p) => p.id === s.project);
  const pick = h('select', { title: "Its project: this session's name among the project's agents in projects.toml",
    onchange: () => assign(s, pick.value) },
  h('option', { value: '' }, known ? "project: its folder's" : `project: ${s.project} (its folder)`),
  ...listed.map((p) => h('option', { value: p.id }, `project: ${p.name}`)));
  pick.value = known ? s.project : '';
  return pick;
}

function drawHeader() {
  const detail = root.querySelector('.detail');
  const bar = detail.querySelector('.bar');
  if (!sel || !bar) return;
  if (bar.contains(document.activeElement) && document.activeElement.tagName === 'SELECT') return; // being picked
  const s = session();
  const facts = s ? [s.ctx ? `ctx ${Math.round(s.ctx)}%` : null, s.remote ? 'RC on' : 'RC off'].filter(Boolean).join(' · ') : '';
  const name = s ? s.title || s.name || s.id.slice(0, 8) : (view && (view.title || view.name)) || sel.id.slice(0, 8);
  const alias = s && s.name && s.name !== name ? ` · ${s.name}` : '';  // the name sessions and projects.toml use
  bar.replaceChildren(
    h('button', { class: 'back', onclick: () => go('agents') }, '←'),
    h('span', { class: 'note', style: 'color:var(--ink)' }, s ? sym(s.status) : null, ' ', name,
      sel.sub ? ` › subagent ${sel.sub.slice(0, 8)}` : '', ' ', h('span', { class: 'muted' }, `${sel.node}${alias}${s ? ' · ' + (SESSION_LABEL[s.status] || s.status) : ' · not live'}`)),
    h('span', { class: 'seg' }, ...MODES.map(([m, label]) => h('button', { class: m === mode ? 'on' : '', onclick: () => setMode(m) }, label))),
    h('span', { class: 'seg' },
      h('button', { title: 'Your question before (Alt+↑)', onclick: () => jump(-1) }, '↑'),
      h('button', { title: 'Your question after (Alt+↓)', onclick: () => jump(1) }, '↓'),
      h('button', { title: 'Every question you asked here', onclick: () => questionList() }, 'Questions')),
    h('button', { onclick: () => subagents() }, 'Subagents'),
    s && s.pane ? h('button', { onclick: () => screen() }, 'Screen') : null,
    s && !sel.sub && (s.name || s.title) ? projectPick(s) : null,
    s && s.pane && !sel.sub && nodeCan(s.node, 'sessions.close')
      ? h('button', { title: 'Its Claude Code stops, its herdr pane closes (its conversation stays)', onclick: () => endSession(s) }, 'End') : null,
    sel.sub ? h('button', { onclick: () => go('agents', sel.node, sel.id) }, 'Back to session') : null,
    // on the far right: what it uses, and what it is set to
    h('span', { class: 'grow' }),
    facts ? h('span', { class: 'note' }, facts) : null,
    settings(s));
}

function setMode(m) {
  mode = m;
  try { localStorage.setItem('base-agents-mode', m); } catch (e) { /* this page only */ }
  openChat();
}

async function openChat() {
  clearTimeout(refresh);
  clearInterval(ticker);
  view = null;
  const detail = root.querySelector('.detail');
  if (!sel) {
    detail.replaceChildren(h('div', { class: 'empty' }, 'Pick a session.'));
    return;
  }
  const s = session();
  if (s && s.status === 'done') {
    const item = state.overview.inbox.find((i) => i.kind === 'agent_done' && i.session === s.id);
    if (item) api('POST', '/api/seen', { key: item.key }).catch(() => {});
  }
  detail.replaceChildren(h('div', { class: 'bar' }), h('div', { class: 'chat' }, h('div', { class: 'muted' }, 'Reading the transcript… (a long one takes a few seconds the first time)')));
  drawHeader();
  await loadTurns();
  if (moment) seek();
}

let moment = null; // a moment to show (seconds), from a task's or a result's comment

// the turn a moment fell in, scrolled to and lit: with your words, the turn that holds them (your prompt, or a
// message of yours while it worked), the nearest in time if several do (a short "yes"); else the last turn begun by
// then. Older turns read, fifty at a time, until the moment is passed (ten reads at most).
const flat = (s) => String(s || '').replace(/\s+/g, ' ').trim();

async function seek() {
  const target = moment;
  const want = flat(handoff.text).slice(0, 60);
  moment = null;
  handoff.text = null;
  const holds = (t) => [t.prompt && t.prompt.text, ...t.items.filter((it) => it.t === 'user').map((it) => it.text)]
    .some((s) => s && flat(s).includes(want));
  const off = (t) => Math.abs((iso(t.at) ?? 0) - target);
  for (let page = 0; page < 10 && view && root; page++) {
    const said = want ? view.turns.filter(holds).sort((a, b) => off(a) - off(b))[0] : null;
    const begun = view.turns.filter((t) => iso(t.at) != null && iso(t.at) <= target + 1);
    // your words may be in an older page as long as this one starts after the moment, give or take a clock's minutes
    const older = view.start > 0 && (!view.turns.length || iso(view.turns[0].at) > target - (want ? 300 : 0));
    if (said || !older) {
      const t = said || (begun.length ? begun[begun.length - 1] : view.turns[0]);
      // Q&A leaves some turns out (another session's message, nothing for you): the nearest one shown before it
      const el = t && [...root.querySelectorAll('.detail .turn')].filter((x) => Number(x.dataset.i) <= t.i).pop();
      if (!el) { toast('That moment is not shown here: Conversation shows every turn'); return; }
      el.scrollIntoView({ block: 'start' });
      el.classList.add('flash');
      setTimeout(() => el.classList.remove('flash'), 2600);
      return;
    }
    await loadTurns(view.start, 50);
  }
  if (view && root) toast('That moment is further back than base reads at once: Load older');
}

async function loadTurns(before, limit = 15) {
  const detail = root?.querySelector('.detail');
  if (!detail || !sel) return;
  const key = `${sel.node}/${sel.id}/${sel.sub || ''}/${mode}`;
  // Q&A is drawn from the turn's texts (answersOf): asked of any node, whatever its version
  const q = new URLSearchParams({ mode: mode === 'results' ? 'conversation' : mode, limit });
  if (before != null) q.set('before', before);
  if (sel.sub) q.set('sub', sel.sub);
  let v;
  try {
    v = await api('GET', `/api/agents/${encodeURIComponent(sel.node)}/${sel.id}/transcript?${q}`);
  } catch (e) {
    // what is shown stays (base restarting, a moment's error), with a word; the chat tries again by itself
    const chat = detail.querySelector('.chat');
    if (view && chat && chat.querySelector('.turn')) toast(e.message, 5000);
    else chat?.replaceChildren(h('div', { class: 'err' }, e.message));
    if (before == null) { clearTimeout(refresh); refresh = setTimeout(() => loadTurns(), 6000); }
    return;
  }
  if (!root || !sel || key !== `${sel.node}/${sel.id}/${sel.sub || ''}/${mode}`) return; // moved on meanwhile
  if (mode === 'results') for (const t of v.turns) t.items = answersOf(t.items);
  const s = session();
  const status = s ? s.status : null;
  if (before == null && view && view.key === key && v.size === view.size && v.total === view.total && status === seenStatus) {
    drawPending(); // its own corner only: a message still not started shows Press Enter (STUCK_AFTER)
    schedule(s);
    return; // nothing new: the page stays as it is (an open step, a selection, where it is scrolled)
  }
  if (before != null && view) v.turns = v.turns.concat(view.turns);
  else if (view && view.key === key && view.start < v.start) {
    // a fresh read is the last fifteen turns: the older ones shown stay (as your message came in, the window moved
    // on, the turns above went, and what you were reading slid away)
    v.turns = view.turns.filter((t) => t.i < v.start).concat(v.turns);
    v.start = view.start;
  }
  v.key = key;
  view = v;
  seenStatus = status;
  const chat = detail.querySelector('.chat');
  const atBottom = !chat || detail.scrollHeight - detail.scrollTop - detail.clientHeight < 80;
  // what you are reading, read up the chat: the first turn not above the pane, and where it starts in it
  const paneTop = detail.getBoundingClientRect().top;
  const anchor = !atBottom && chat ? [...chat.querySelectorAll('.turn')].find((x) => x.getBoundingClientRect().bottom > paneTop) : null;
  const anchorAt = anchor ? anchor.getBoundingClientRect().top - paneTop : 0;
  const turns = h('div', { class: 'chat' },
    v.start > 0 ? h('button', { onclick: () => loadTurns(v.start) }, `Load older (${v.start} more)`) : null,
    ...v.turns.map((t, i) => turn(t, i === v.turns.length - 1)),
    !v.turns.length ? h('div', { class: 'empty' }, 'Nothing yet.') : null);
  chat.replaceWith(turns);
  quoting(turns);
  drawPending();
  drawHeader();
  drawReply();
  if (before == null && atBottom) detail.scrollTop = detail.scrollHeight;
  else if (before == null && anchor) { // the same turn back at the same height, whatever changed above or below
    const again = turns.querySelector(`.turn[data-i="${anchor.dataset.i}"]`);
    if (again) detail.scrollTop += again.getBoundingClientRect().top - paneTop - anchorAt;
  }
  clearInterval(ticker);
  ticker = turns.querySelector('.working') ? setInterval(tick, 1000) : null;
  tick();
  schedule(s);
}

function schedule(s) {
  clearTimeout(refresh);
  if (sel && !sel.sub && s && ['working', 'input'].includes(s.status)) refresh = setTimeout(refreshTail, 5000);
}

async function refreshTail() {
  if (!root || !sel) return;
  const chat = root.querySelector('.detail .chat');
  const s = getSelection();
  if (chat && s && !s.isCollapsed && chat.contains(s.anchorNode)) { // being selected, to quote: wait
    refresh = setTimeout(refreshTail, 5000);
    return;
  }
  await loadTurns();
}

// A turn's items as Q&A shows them: your words and the agent's, in their order, without what it did in between
// (Conversation has the steps). Every text of the agent's: one written in the middle of its work answers you too
// (of the eight messages sent during one turn only the last answer showed, then only the last before each of yours,
// which lost the token you had asked for). With its questions and its recaps.
function answersOf(items) {
  return items.filter((it) => ['text', 'user', 'peer', 'ask', 'recap'].includes(it.t));
}

function turn(t, last) {
  const s = session();
  const running = last && !sel.sub && s && s.status === 'working' && !t.ms;
  const p = t.prompt || {};
  let polled = false;
  if (last && !sel.sub && s && s.status === 'input' && s.pane) { // the question it waits on: answered from here
    const ask = [...t.items].reverse().find((x) => x.t === 'ask');
    if (ask && !ask.answer && ask.qs && ask.qs.length) { ask.live = true; polled = true; }
  }
  // Q&A keeps to you and the agent: what another session or a background task said stays in Conversation, its
  // answer stays
  const others = mode === 'results' && OTHER[p.kind];
  // the answer is the turn's last text; while it runs, that is only what it said so far, in its place among the steps
  const items = t.items.filter((it) => !(mode === 'results' && it.t === 'peer')
    && (running || !(it.t === 'text' && mode !== 'results' && it.text === t.final)));
  if (others && !t.final && !items.length && !running) return null;
  // in Q&A the last text is already in its place among the others: not repeated below
  const inline = mode === 'results' && items.some((it) => it.t === 'text' && it.text === t.final);
  let answer = null;
  if (t.final && !inline && !running) answer = h('div', { class: 'answer md', html: t.final_html });
  else if (t.final && !inline && mode === 'results') answer = [h('div', { class: 'so-far' }, 'So far (not finished):'), h('div', { class: 'answer md running', html: t.final_html })];
  return h('div', { class: 'turn', dataset: { i: t.i } },
    h('div', { class: 'when' }, h('span', {}, when(iso(t.at))), t.steps ? h('span', {}, `${t.steps} step${t.steps > 1 ? 's' : ''}`) : null,
      t.ms ? h('span', {}, duration(t.ms)) : null),
    p.kind === 'none' || others ? null : h('div', { class: `prompt${p.kind === 'command' ? ' command' : ''}${OTHER[p.kind] ? ' other' : ''}${p.kind === 'user' || p.kind === 'command' ? ' mine' : ''}` },
      p.kind === 'task' ? h('div', { class: 'muted small' }, 'Task given to this subagent:') : null,
      OTHER[p.kind] ? h('div', { class: 'muted small' }, p.kind === 'peer' && p.from ? `A message from ${p.from}:` : OTHER[p.kind]) : null,
      p.html ? h('div', { class: 'qt md', html: p.html }) : h('span', { class: 'qt' }, p.text || ''),
      p.images ? h('div', { class: 'muted small' }, `${p.images} image(s)`) : null),
    ...grouped(items).map((it) => (it.t === 'group' ? group(it) : item(it))),
    answer,
    running ? working(t)
      : last && !sel.sub && s && s.status === 'input' ? waiting(s, polled) : null);
}

// it waits on you: a question (its options as buttons above, when the transcript has it) or an approval (which the
// transcript never has): its screen, here and kept current, with the keys its dialogs take
const KEY_LABELS = { enter: 'Enter', esc: 'Esc', tab: 'Tab', up: '↑', down: '↓' };

function waiting(s, polled) {
  if (polled || !s.pane) {
    return h('div', { class: 'waiting' }, polled ? 'Waiting for your answer, above.' : 'Waiting for you: a question or an approval.');
  }
  const shot = h('pre', { class: 'screen' }, 'Reading its screen…');
  const look = async () => {
    try { shot.textContent = (await api('GET', `/api/agents/${encodeURIComponent(s.node)}/${s.id}/screen?lines=30`)).text; } catch (e) { shot.textContent = e.message; }
  };
  const press = async (keys) => {
    try {
      await api('POST', `/api/agents/${encodeURIComponent(s.node)}/${s.id}/keys`, { keys });
      await new Promise((ok) => setTimeout(ok, 700));
      await look();
    } catch (e) { toast(e.message, 6000); }
  };
  look();
  const every = setInterval(() => { if (!document.contains(shot)) clearInterval(every); else look(); }, 3000);
  return h('div', { class: 'item ask poll' },
    h('b', {}, 'Waiting for you: a question or an approval. Its screen, and its keys:'),
    h('div', { class: 'opts' }, ...['1', '2', '3', '4', 'enter', 'esc', 'tab', 'up', 'down'].map((k) =>
      h('button', { onclick: () => press([k]) }, KEY_LABELS[k] || k)), h('button', { title: 'Read its screen again', onclick: look }, '↻')),
    shot);
}

// moving from question to question: your prompts and the messages you sent while it worked
function questions() {
  return [...(root?.querySelectorAll('.detail .chat .prompt:not(.other), .detail .chat .item.user') || [])];
}

function flash(el) {
  el.classList.remove('flash');
  void el.offsetWidth; // restarts the animation
  el.classList.add('flash');
}

// a question brought just under the bar; where the reading line is, for the next jump (the last ones, near the
// end of the chat, cannot come up that far: hence stepping from the last one gone to, rather than from the line)
let lastJump = null; // { i, text, scroll, at }: the question by its rank and words, which a chat drawn again keeps

function readingLine(detail) {
  return detail.querySelector('.bar').getBoundingClientRect().bottom + 8;
}

function goTo(el) {
  const detail = root.querySelector('.detail');
  const delta = el.getBoundingClientRect().top - readingLine(detail);
  const scroll = Math.max(0, Math.min(detail.scrollTop + delta, detail.scrollHeight - detail.clientHeight));
  detail.scrollTo({ top: scroll, behavior: 'smooth' });
  lastJump = { i: questions().indexOf(el), text: el.textContent, scroll, at: Date.now() };
  flash(el);
}

// where the last jump went, among the questions now (the chat may have been drawn again since)
function lastIndex(qs) {
  if (!lastJump) return -1;
  if (qs[lastJump.i] && qs[lastJump.i].textContent === lastJump.text) return lastJump.i;
  return qs.findIndex((q) => q.textContent === lastJump.text);
}

// the question before (dir -1) or after (1): one step from the last one gone to if the page was not scrolled since,
// else from the reading line; past the first loaded one, older turns first; past the last, the end of the chat
async function jump(dir) {
  const detail = root?.querySelector('.detail');
  const qs = questions();
  if (!detail || !qs.length) return;
  let i;
  const from = lastIndex(qs);
  // clicks in a row (the page still gliding to the last one) or nothing scrolled since: one step from the last one
  if (from >= 0 && (Date.now() - lastJump.at < 2000 || Math.abs(detail.scrollTop - lastJump.scroll) < 4)) {
    i = from + dir;
  } else {
    const tops = qs.map((q) => q.getBoundingClientRect().top - readingLine(detail));
    i = dir > 0 ? tops.findIndex((t) => t > 4) : tops.findLastIndex((t) => t < -4);
    if (dir > 0 && i < 0) i = qs.length;
  }
  if (i >= 0 && i < qs.length) { goTo(qs[i]); return; }
  if (dir > 0) {
    lastJump = null;
    detail.scrollTo({ top: detail.scrollHeight, behavior: 'smooth' });
    return;
  }
  if (view && view.start > 0) {
    const had = qs.length;
    await loadTurns(view.start);
    const now = questions();
    if (now.length > had) goTo(now[now.length - had - 1]);
  }
}

function questionList() {
  const detail = root.querySelector('.detail');
  const open = detail.querySelector('.qlist');
  if (open) { open.remove(); return; }
  const qs = questions();
  const bar = detail.querySelector('.bar');
  const list = h('div', { class: 'qlist' },
    h('div', { class: 'muted small qhead' }, qs.length ? `${qs.length} question${qs.length > 1 ? 's' : ''} you asked here` : 'No question loaded.',
      view && view.start > 0 ? h('button', { onclick: async () => { list.remove(); await loadTurns(view.start); questionList(); } }, 'Older ones too') : null),
    ...qs.map((q, i) => h('div', { class: 'qrow', onclick: () => {
      list.remove();
      const now = questions(); // the chat may have been drawn again meanwhile (a session at work)
      const same = now.find((x) => x.textContent === q.textContent) || now[i];
      if (same) goTo(same);
    } },
      h('span', { class: 'muted' }, `${i + 1}`), h('span', { class: 'q' }, `${q.classList.contains('user') ? '↳ ' : ''}${((q.querySelector('.qt') || q).textContent || '').trim().split('\n')[0]}`))));
  list.style.top = `${bar.offsetHeight}px`;
  bar.after(list);
}

document.addEventListener('keydown', (e) => {
  if (!root || !sel || !e.altKey || (e.key !== 'ArrowUp' && e.key !== 'ArrowDown')) return;
  if (e.target.closest && e.target.closest('textarea, input')) return;
  e.preventDefault();
  jump(e.key === 'ArrowUp' ? -1 : 1);
});

// still running: a moving line, how long it has been at it, and what it does now
function working(t) {
  const now = !t.last ? '' : t.last.t === 'tool' ? `${t.last.name}: ${t.last.s}` : 'writing';
  return h('div', { class: 'working' }, h('div', { class: 'track' }),
    h('div', { class: 'what' }, 'Working for ', h('span', { class: 'elapsed', dataset: { since: t.at } }),
      t.steps ? ` · ${t.steps} step${t.steps > 1 ? 's' : ''}` : '', now ? ` · now: ${now}` : ''));
}

function tick() {
  for (const el of root?.querySelectorAll('.working .elapsed') || []) el.textContent = duration(Date.now() - Date.parse(el.dataset.since));
}

function duration(ms) {
  const s = Math.max(0, Math.round(ms / 1000));
  if (s < 60) return `${s} s`;
  const m = Math.floor(s / 60);
  if (m < 60) return `${m} min ${String(s % 60).padStart(2, '0')} s`;
  return `${Math.floor(m / 60)} h ${String(m % 60).padStart(2, '0')} min`;
}

function item(it) {
  switch (it.t) {
    case 'text': return h('div', { class: mode === 'results' ? 'answer md' : 'item md', html: it.html }); // Q&A: an answer
    case 'tool': return step(it);
    case 'user': return h('div', { class: 'item user mine' }, h('div', { class: 'muted small' }, 'Sent while it worked:'), it.html ? h('div', { class: 'qt md', html: it.html }) : h('span', { class: 'qt' }, it.text));
    case 'peer': return it.html ? h('div', { class: 'item peer md', html: it.html }) : h('div', { class: 'item peer' }, it.text);
    case 'ask': return it.live && it.qs && it.qs.length ? poll(it) : h('div', { class: 'item ask' }, h('b', {}, 'Asked you: '), it.text,
      it.answer ? h('div', { class: 'a' }, 'Answer: ', it.answer) : null);
    case 'note': return h('div', { class: 'item note' }, it.text);
    case 'recap': return h('div', { class: 'item recap' }, h('div', { class: 'muted small' }, 'Recap'), h('div', { class: 'md', html: it.html }));
    case 'summary': return h('details', { class: 'item summary' }, h('summary', {}, 'Summary of the earlier conversation'), h('div', { class: 'md', html: it.html }));
    default: return null;
  }
}

// the steps between two texts, merged: a file's edits as one line where the first was ("Edit ×4
// …/agents.js", unfolding into each), its reads gone when it was edited (it was read to be edited), its other reads
// as one line; the same command again right after itself, merged too
const EDITS = new Set(['Edit', 'Write', 'MultiEdit', 'NotebookEdit']);
const READS = new Set(['Read', 'NotebookRead']);

function grouped(items) {
  const out = [];
  let run = [];
  const flush = () => { out.push(...merged(run)); run = []; };
  for (const it of items) {
    if (it.t === 'tool') run.push(it);
    else { flush(); out.push(it); }
  }
  flush();
  return out;
}

function merged(run) {
  const edited = new Set(run.filter((it) => EDITS.has(it.name)).map((it) => it.s));
  const out = [];
  const files = new Map();
  for (const it of run) {
    const edit = EDITS.has(it.name);
    const read = READS.has(it.name);
    if (read && edited.has(it.s)) continue;
    if ((edit || read) && it.s) {
      const key = `${edit ? 'edit' : 'read'}:${it.s}`;
      if (files.has(key)) files.get(key).steps.push(it);
      else { const g = { t: 'group', s: it.s, file: true, steps: [it] }; files.set(key, g); out.push(g); }
      continue;
    }
    const last = out[out.length - 1];
    if (last && !last.file && last.s === it.s && last.steps[0].name === it.name) last.steps.push(it);
    else out.push({ t: 'group', s: it.s, steps: [it] });
  }
  return out.map((g) => (g.steps.length === 1 ? g.steps[0] : g));
}

function group(g) {
  const names = [...new Set(g.steps.map((x) => x.name))].join(', ');
  const key = `group:${g.steps[0].id || g.s}`;
  const d = h('details', { class: `item step many${g.steps.some((x) => x.err) ? ' err' : ''}` },
    h('summary', { title: g.s }, h('span', { class: 'tname' }, `${names} ×${g.steps.length}`), g.s),
    h('div', { class: 'substeps' }, ...g.steps.map(step)));
  d.addEventListener('toggle', () => { if (d.open) openSteps.add(key); else openSteps.delete(key); });
  if (openSteps.has(key)) d.open = true;
  return d;
}

// a question the session waits on, answered from here: an option's button presses its number in the session's
// dialog, as at its keyboard; its screen, read after each key, shows what that did (several questions come one after
// the other: the one its dialog shows is the one to answer, the others greyed until then)
function poll(it) {
  const s = session();
  const shot = h('pre', { class: 'screen', hidden: true });
  let boxes = [];
  const look = async () => {
    try {
      const r = await api('GET', `/api/agents/${encodeURIComponent(s.node)}/${s.id}/screen?lines=30`);
      shot.textContent = r.text;
      shot.hidden = false;
      const on = it.qs.map((q) => r.text.includes(q.q.slice(0, 40)));
      if (on.some(Boolean)) boxes.forEach((b, i) => b.classList.toggle('off', !on[i]));
    } catch (e) { toast(e.message); }
  };
  const press = async (keys) => {
    try {
      await api('POST', `/api/agents/${encodeURIComponent(s.node)}/${s.id}/keys`, { keys });
      await new Promise((ok) => setTimeout(ok, 700));
      await look();
    } catch (e) { toast(e.message, 6000); }
  };
  boxes = it.qs.map((q) => h('div', { class: 'pq' },
    q.header ? h('span', { class: 'tag' }, q.header) : null, h('div', { class: 'qq' }, q.q),
    h('div', { class: 'opts' }, ...q.options.map((o, i) => h('button', { title: o.about || '', onclick: () => press([String(i + 1)]) }, `${i + 1}. ${o.label}`))),
    q.multi ? h('div', { class: 'muted small' }, 'Several can be picked, then Enter.') : null));
  look();
  return h('div', { class: 'item ask poll' }, h('b', {}, 'It asks you:'), ...boxes,
    h('div', { class: 'opts' }, h('button', { onclick: () => press(['enter']) }, 'Enter'), h('button', { onclick: () => press(['tab']) }, 'Tab'),
      h('button', { onclick: () => press(['esc']) }, 'Esc'), h('button', { title: 'Read its screen again', onclick: look }, '↻')),
    h('div', { class: 'muted small' }, 'Each button presses that key in the session; its screen, below, shows what it did.'), shot);
}

// a step: one line (what it is for), unfolded on demand into what went in and what came back
function step(it) {
  const agent = it.agent ? h('a', { href: `#agents/${encodeURIComponent(sel.node)}/${sel.id}/${it.agent}`, onclick: (e) => e.stopPropagation() }, '  open') : null;
  if (!it.id) return h('div', { class: `item tool${it.err ? ' err' : ''}`, title: it.s }, `${it.name}  ${it.s}`, agent); // a node too old to tell more
  const d = h('details', { class: `item step${it.err ? ' err' : ''}` },
    h('summary', { title: it.s }, h('span', { class: 'tname' }, it.name), it.s, agent));
  d.addEventListener('toggle', () => {
    if (!d.open) { openSteps.delete(it.id); return; }
    openSteps.add(it.id);
    if (!d.querySelector('.stepbody')) stepDetail(d, it);
  });
  if (openSteps.has(it.id)) { d.open = true; stepDetail(d, it); }
  return it.shots ? [d, shots(it)] : d;
}

// a step's images (screenshots) under its line, folded or not, as the Claude app shows them; read when they come into
// view (a long chat holds many); a tap shows one at full size
const shotsSeen = new IntersectionObserver((entries) => {
  for (const e of entries) {
    if (!e.isIntersecting) continue;
    shotsSeen.unobserve(e.target);
    e.target.load?.();
  }
}, { rootMargin: '300px' });

function shots(it) {
  const box = h('div', { class: 'shots' }, h('span', { class: 'muted small' }, `${it.shots} image${it.shots > 1 ? 's' : ''}…`));
  box.load = async () => {
    try {
      let r = stepCache.get(it.id);
      if (!r) {
        r = await api('GET', `/api/agents/${encodeURIComponent(sel.node)}/${sel.id}/step?${qs({ id: it.id, sub: sel.sub })}`);
        if (r.done) stepCache.set(it.id, r);
      }
      box.replaceChildren(...(r.images || []).map((src) => h('img', { src, alt: 'an image from this step', onclick: () => zoom(src) })));
    } catch (e) { box.replaceChildren(h('span', { class: 'muted small' }, e.message)); }
  };
  shotsSeen.observe(box);
  return box;
}

function zoom(src) {
  const over = h('div', { class: 'zoom', title: 'Close', onclick: () => over.remove() }, h('img', { src, alt: 'an image from this step' }));
  document.body.append(over);
}

async function stepDetail(d, it) {
  const box = h('div', { class: 'stepbody muted small' }, 'Loading…');
  d.append(box);
  try {
    let r = stepCache.get(it.id);
    if (!r) {
      r = await api('GET', `/api/agents/${encodeURIComponent(sel.node)}/${sel.id}/step?${qs({ id: it.id, sub: sel.sub })}`);
      if (r.done) stepCache.set(it.id, r);
    }
    box.replaceWith(stepBody(r));
  } catch (e) {
    box.textContent = e.code === 'unknown' ? 'This computer runs an older base: update it to see the steps.' : e.message;
  }
}

function stepBody(r) {
  const cmd = r.input.find(([k]) => k === 'command');
  const rest = r.input.filter(([k]) => k !== 'command' && k !== 'description');
  return h('div', { class: 'stepbody' },
    cmd ? h('pre', { class: 'code' }, cmd[1]) : null,
    rest.length ? h('div', { class: 'kv' }, ...rest.map(([k, v]) => (v.includes('\n') || v.length > 140
      ? h('div', {}, h('div', { class: 'muted' }, k), h('pre', { class: 'code' }, v))
      : h('div', {}, h('span', { class: 'muted' }, `${k}: `), v)))) : null,
    !r.done ? h('div', { class: 'muted small' }, 'Still running…')
      : r.output ? h('pre', { class: `out${r.err ? ' err' : ''}` }, r.output)
        : h('div', { class: 'muted small' }, r.err ? 'Failed, without output.' : 'No output.'),
    ...(r.images || []).map((src) => h('img', { src, alt: 'an image from this step', onclick: () => zoom(src) })));
}

// quoting: a paragraph of the agent's texts (its ↩ with a mouse, a tap on a phone) or a selection goes into the reply
function canReply() {
  const s = session();
  return !!(sel && !sel.sub && s && s.pane && s.status !== 'offline');
}

function quotables(chat) {
  const out = [];
  for (const md of chat.querySelectorAll('.answer, .item.md')) {
    for (const el of md.children) {
      if (el.tagName === 'UL' || el.tagName === 'OL') out.push(...[...el.children].filter((li) => li.tagName === 'LI'));
      else if (BLOCKS.has(el.tagName)) out.push(el);
    }
  }
  return out;
}

function quoteText(el) { return el.innerText.trim(); }

function markQuoted() {
  const chat = root?.querySelector('.detail .chat');
  if (!chat || !sel) return;
  const quoted = new Set(draft().quotes.map((q) => q.text));
  for (const el of quotables(chat)) {
    el.classList.add('q');
    el.classList.toggle('quoted', quoted.has(quoteText(el)));
  }
}

function quoting(chat) {
  if (!canReply()) return;
  markQuoted();
  const qbtn = h('button', { class: 'qbtn', hidden: true, title: 'Answer this paragraph' }, '↩');
  const selbtn = h('button', { class: 'selbtn', hidden: true }, '↩ Answer the selection');
  chat.append(qbtn, selbtn);
  let over = null;
  chat.addEventListener('mouseover', (e) => {
    const el = e.target.closest('.q');
    if (!el || el === over) return;
    over = el;
    const r = el.getBoundingClientRect();
    const c = chat.getBoundingClientRect();
    qbtn.style.top = `${r.top - c.top - 2}px`;
    qbtn.style.left = `${Math.max(0, r.right - c.left - 26)}px`;
    qbtn.textContent = el.classList.contains('quoted') ? '✓' : '↩';
    qbtn.title = el.classList.contains('quoted') ? 'Quoted: click to take it out' : 'Answer this paragraph';
    qbtn.hidden = false;
  });
  chat.addEventListener('mouseleave', () => { qbtn.hidden = true; over = null; });
  qbtn.addEventListener('click', (e) => {
    e.stopPropagation();
    if (over) toggleQuote(quoteText(over));
    qbtn.hidden = true;
    over = null;
  });
  chat.addEventListener('click', (e) => {
    // with a mouse, a click is how text gets selected: its ↩ quotes; on a phone, a tap does
    if (e.pointerType === 'mouse' || (!e.pointerType && matchMedia('(hover: hover)').matches)) return;
    if (e.target.closest('a, button, summary, .stepbody, textarea, input')) return;
    const s = getSelection();
    if (s && !s.isCollapsed) return;
    const el = e.target.closest('.q');
    if (el) toggleQuote(quoteText(el));
  });
  selbtn.addEventListener('pointerdown', (e) => e.preventDefault()); // keeps the selection
  selbtn.addEventListener('click', (e) => {
    e.stopPropagation();
    const t = selText;
    selbtn.hidden = true;
    getSelection().removeAllRanges();
    if (t) addQuote(t);
  });
}

document.addEventListener('selectionchange', () => {
  const chat = root?.querySelector('.detail .chat');
  const btn = chat?.querySelector('.selbtn');
  if (!btn) return;
  const s = getSelection();
  const r = s && !s.isCollapsed && s.rangeCount ? s.getRangeAt(0) : null;
  const at = r && (r.commonAncestorContainer.nodeType === 1 ? r.commonAncestorContainer : r.commonAncestorContainer.parentElement);
  selText = at && chat.contains(at) ? s.toString().trim() : ''; // a word, or several answers at once
  if (!selText) { btn.hidden = true; return; }
  // by where the selection ends (the finger or the mouse is there), not below all of it, which may be far off
  const end = document.createRange();
  end.setStart(s.focusNode, s.focusOffset);
  let rect = end.getBoundingClientRect();
  if (!rect.width && !rect.height) {
    const rects = r.getClientRects();
    rect = rects[rects.length - 1] || r.getBoundingClientRect();
  }
  const c = chat.getBoundingClientRect();
  btn.style.top = `${rect.bottom - c.top + 6}px`;
  btn.style.left = `${Math.max(0, Math.min(rect.left - c.left, c.width - 190))}px`;
  btn.hidden = false;
});

function addQuote(text) {
  const d = draft();
  if (!d.quotes.some((q) => q.text === text)) d.quotes.push({ text, reply: '' });
  saveDraft();
  markQuoted();
  drawReply(true, true);
}

function toggleQuote(text) {
  const d = draft();
  const i = d.quotes.findIndex((q) => q.text === text);
  if (i < 0) { addQuote(text); return; }
  d.quotes.splice(i, 1);
  saveDraft();
  markQuoted();
  drawReply(true);
}

// the reply being written, per session, kept across refreshes (and, but for its images, across reloads)
function draftKey() { return `${sel.node}/${sel.id}`; }

function draft() {
  const k = draftKey();
  if (!drafts[k]) {
    let saved = null;
    try { saved = JSON.parse(localStorage.getItem(`base-draft:${k}`) || 'null'); } catch (e) { /* none */ }
    drafts[k] = { quotes: Array.isArray(saved?.quotes) ? saved.quotes : [], text: saved?.text || '', images: [] };
  }
  return drafts[k];
}

function saveDraft() {
  const d = draft();
  try {
    if (d.quotes.length || d.text) localStorage.setItem(`base-draft:${draftKey()}`, JSON.stringify({ quotes: d.quotes, text: d.text }));
    else localStorage.removeItem(`base-draft:${draftKey()}`);
  } catch (e) { /* kept for this page only */ }
}

// Messages sent from here until the transcript has them (one sent while the agent worked showed only
// once it read it, between two of its steps): at the end of the chat, greyed, with Send now while it works. Each counts
// the copies of its words from the turn that was the last when it was sent, so an older "ok" never stands for it.
const pending = {}; // node/id -> [{ text, at, from, before }]
const PENDING_MAX = 15 * 60 * 1000; // then dropped: what never shows by then went elsewhere (a dialog, a closed pane)
const STUCK_AFTER = 12000; // a free agent starts on a message in a second or two: not by then, Press Enter is offered
const squash = (s) => String(s || '').replace(/\s+/g, ' ').trim().slice(0, 200);

function copies(v, text, from) {
  const want = squash(text);
  let n = 0;
  for (const t of v ? v.turns : []) {
    if (t.i < from) continue;
    const said = [t.prompt && t.prompt.text, ...t.items.filter((it) => it.t === 'user').map((it) => it.text)];
    for (const s of said) {
      const got = squash(s);
      if (got && want && (got === want || got.startsWith(want) || want.startsWith(got))) n += 1;
    }
  }
  return n;
}

function drawPending() {
  const chat = root?.querySelector('.detail .chat');
  if (!chat || !sel || sel.sub) return;
  const key = draftKey();
  pending[key] = (pending[key] || []).filter((p) => Date.now() - p.at < PENDING_MAX && copies(view, p.text, p.from) <= p.before);
  chat.querySelector('.pending-list')?.remove();
  if (!pending[key].length) return;
  const s = session();
  const busy = s && s.status === 'working';
  // not started though it was free (done or idle, not at a question, where Enter would answer): it may sit unsent in
  // its input box (a message with two images, its Enter lost), which one Enter sends
  const stuck = (p) => s && s.pane && ['done', 'idle'].includes(s.status) && (p.stuck || Date.now() - p.at > STUCK_AFTER);
  chat.append(h('div', { class: 'pending-list' }, ...pending[key].map((p) => h('div', { class: 'item mine pending' },
    h('div', { class: 'state muted small' }, h('span', { class: 'spin' }),
      busy ? 'Waiting for its next step: it reads this then' : stuck(p) ? 'Not started: it may sit unsent in its input box' : 'Sending…',
      busy && s.pane ? h('button', { class: 'sendnow', onclick: () => sendNow(s),
        title: 'Stop what it does now and give it this at once (Claude Code’s Send now, Ctrl+X Ctrl+S)' }, 'Send now') : null,
      stuck(p) ? h('button', { class: 'sendnow', onclick: () => pressEnter(s),
        title: 'Enter in its input box: what sits there is sent (an empty box: nothing happens)' }, 'Press Enter') : null),
    h('div', { class: 'qt' }, p.text)))));
}

async function pressEnter(s) {
  try {
    await api('POST', `/api/agents/${encodeURIComponent(s.node)}/${s.id}/keys`, { keys: ['enter'] });
    toast('Pressed Enter', 3000);
    setTimeout(() => loadTurns(), 2500);
  } catch (e) { toast(e.message, 6000); }
}

// Claude Code's own Send now (Ctrl+X Ctrl+S, as the Claude app's button): the step it is on stops, and what waits is
// given to it at once
async function sendNow(s) {
  try {
    await api('POST', `/api/agents/${encodeURIComponent(s.node)}/${s.id}/keys`, { keys: ['ctrl+x', 'ctrl+s'] });
    toast('Send now: it stops its step and reads your message', 4000);
    setTimeout(() => loadTurns(), 2500);
  } catch (e) { toast(e.message, 6000); }
}

function drawReply(force, focusLast) {
  const detail = root.querySelector('.detail');
  const s = session();
  const can = canReply();
  const remote = !can && !sel.sub && s && !s.pane && s.remote && s.status !== 'offline';
  const key = `${sel.node}/${sel.id}/${can ? 'reply' : remote ? 'remote' : 'none'}`;
  const old = detail.querySelector('.reply');
  if (old && old.dataset.key === key && !force) return; // the box stays: what is typed in it, its focus
  const active = old && old.contains(document.activeElement) ? document.activeElement : null;
  const focusAgain = active ? { role: active.dataset.role, start: active.selectionStart, end: active.selectionEnd } : null;
  old?.remove();
  if (remote) {
    detail.append(h('div', { class: 'reply', dataset: { key } }, h('div', { class: 'muted small' }, 'No herdr pane to type into on this computer: reply ',
      h('a', { href: s.remote, target: '_blank', rel: 'noopener noreferrer' }, 'in the Claude app'), '.')));
    return;
  }
  if (!can) return;
  const d = draft();
  const quotes = d.quotes.map((q, i) => {
    const ta = h('textarea', { placeholder: 'Your answer to this (or nothing)', dataset: { role: `q${i}` } });
    ta.value = q.reply;
    ta.addEventListener('input', () => { q.reply = ta.value; saveDraft(); });
    sendOnEnter(ta, send);
    return h('div', { class: 'quote' }, h('div', { class: 'qtext' }, q.text),
      h('button', { class: 'x', title: 'Take this quote out', onclick: () => toggleQuote(q.text) }, '×'), ta);
  });
  const thumbs = d.images.map((im) => h('span', { class: `thumb${im.path ? '' : ' up'}`, title: im.path ? '' : 'Sending it to the computer…' },
    h('img', { src: im.url, alt: 'an image to send' }),
    h('button', { class: 'x', title: 'Take it out', onclick: () => { d.images.splice(d.images.indexOf(im), 1); URL.revokeObjectURL(im.url); drawReply(true); } }, '×')));
  const ta = h('textarea', { dataset: { role: 'text' },
    placeholder: s.status === 'input' ? 'It is waiting at a question or an approval: see Screen' : `Reply to ${s.title || s.name || 'this session'} (⌘/Ctrl+Enter); paste an image here` });
  ta.value = d.text;
  ta.addEventListener('input', () => { d.text = ta.value; saveDraft(); fit(ta); });
  ta.addEventListener('paste', (e) => {
    const files = [...(e.clipboardData?.files || [])].filter((f) => f.type.startsWith('image/'));
    if (files.length) { e.preventDefault(); attach(files); }
  });
  sendOnEnter(ta, send);
  const pick = h('input', { type: 'file', accept: 'image/*', multiple: true, hidden: true });
  pick.addEventListener('change', () => { attach([...pick.files]); pick.value = ''; });
  const n = d.quotes.length;
  detail.append(h('div', { class: 'reply', dataset: { key } }, grip(ta),
    n ? h('div', { class: 'quotes' }, ...quotes) : null,
    thumbs.length ? h('div', { class: 'thumbs' }, ...thumbs) : null,
    ta,
    h('div', { class: 'actions' }, // the buttons only (the notes beside them were useless and took room)
      h('button', { class: 'primary', onclick: send }, n > 1 ? `Send (${n} quotes)` : 'Send'),
      h('button', { onclick: () => pick.click(), title: 'Attach an image (or paste one in the box)' }, 'Image'), pick,
      n ? h('button', { onclick: () => { d.quotes = []; saveDraft(); markQuoted(); drawReply(true); } }, 'Clear quotes') : null)));
  const box = detail.querySelector('.reply');
  fit(ta);
  const again = focusLast ? box.querySelector('.quote:last-child textarea')
    : focusAgain && box.querySelector(`textarea[data-role="${focusAgain.role}"]`);
  if (again) {
    again.focus();
    if (!focusLast && focusAgain.start != null) again.setSelectionRange(focusAgain.start, focusAgain.end);
  }
}

// The reply box's height (room for a long message). It grows with what is typed, up to half the
// screen. Its top edge drags it taller or shorter, which this browser keeps; dragged back to its smallest, it fits
// what is typed again. Not the textarea's own corner: the box sits at the bottom of the screen, where that corner
// cannot be dragged down, and phones show none.
const REPLY_H = 'base-reply-h';
const REPLY_MIN = 52;

function setHeight() {
  try { return Number(localStorage.getItem(REPLY_H)) || 0; } catch (e) { return 0; }
}

function fit(ta) {
  const set = setHeight();
  if (set) { ta.style.height = `${Math.min(set, innerHeight * 0.8)}px`; return; }
  ta.style.height = 'auto';
  ta.style.height = `${Math.max(REPLY_MIN, Math.min(ta.scrollHeight + 2, innerHeight * 0.5))}px`;
}

function grip(ta) {
  const g = h('div', { class: 'grip', title: 'Drag to make the box taller or shorter (to its smallest: it fits what is typed)' });
  g.addEventListener('pointerdown', (e) => {
    e.preventDefault();
    g.setPointerCapture(e.pointerId);
    const y0 = e.clientY;
    const h0 = ta.getBoundingClientRect().height;
    const move = (ev) => { ta.style.height = `${Math.max(REPLY_MIN, Math.min(innerHeight * 0.8, h0 + y0 - ev.clientY))}px`; };
    const up = () => {
      g.removeEventListener('pointermove', move);
      g.removeEventListener('pointerup', up);
      g.removeEventListener('pointercancel', up);
      const now = Math.round(ta.getBoundingClientRect().height);
      try {
        if (now <= REPLY_MIN + 8) localStorage.removeItem(REPLY_H); else localStorage.setItem(REPLY_H, String(now));
      } catch (x) { /* for this page only */ }
      fit(ta);
    };
    g.addEventListener('pointermove', move);
    g.addEventListener('pointerup', up);
    g.addEventListener('pointercancel', up);
  });
  return g;
}

// what is sent: each quote ("> " lines) with its answer, then the rest, then the images, by their path on the computer
function compose(d) {
  const parts = d.quotes.map((q) => {
    const text = q.text.length > 8000 ? `${q.text.slice(0, 7999)}…` : q.text;
    const quoted = text.split('\n').map((l) => `> ${l}`).join('\n');
    return q.reply.trim() ? `${quoted}\n\n${q.reply.trim()}` : quoted;
  });
  if (d.text.trim()) parts.push(d.text.trim());
  if (d.images.length) parts.push(d.images.map((im) => `@${im.path}`).join('\n'));
  return parts.join('\n\n');
}

// one message on its way at a time: the hub answers once the agent has started on it, a few seconds, and a second
// press meanwhile sent it twice
let sending = false;

async function send() {
  const s = session();
  if (!s || !canReply() || sending) return;
  const d = draft();
  if (d.images.some((im) => !im.path)) { toast('An image is still on its way to the computer…'); return; }
  const text = compose(d);
  if (!text) return;
  const btn = root.querySelector('.reply .actions .primary');
  const label = btn && btn.textContent;
  sending = true;
  if (btn) { btn.disabled = true; btn.textContent = 'Sending…'; }
  try {
    const from = view && view.turns.length ? view.turns[view.turns.length - 1].i : 0;
    const r = await api('POST', `/api/agents/${encodeURIComponent(s.node)}/${s.id}/prompt`, { text }).finally(() => {
      sending = false;
      if (btn) { btn.disabled = false; btn.textContent = label; }
    });
    // its computer saw no turn start, even after one more Enter of its own (a newer node says so)
    const stuck = !!(r.result && r.result.stalled && !r.result.started);
    (pending[draftKey()] ||= []).push({ text, at: Date.now(), from, before: copies(view, text, from), stuck });
    if (stuck) toast('Typed into it, but it has not started on it: Press Enter on it below, or look at its Screen', 6000);
    setTimeout(() => loadTurns(), STUCK_AFTER + 1000); // still not in its transcript then: Press Enter shows
    for (const im of d.images) URL.revokeObjectURL(im.url);
    Object.assign(d, { quotes: [], text: '', images: [] });
    saveDraft();
    markQuoted();
    // the page stays where you read: a long answer answered a paragraph at a time sent you to the bottom
    // at each one. Read up there, it says sent; the message waits at the end of the chat.
    const detail = root.querySelector('.detail');
    const reading = detail.scrollHeight - detail.scrollTop - detail.clientHeight > 80;
    drawReply(true);
    drawPending();
    if (reading && !stuck) toast('Sent: it shows at the end of the chat', 2500);
    setTimeout(() => loadTurns(), 2500);
  } catch (e) { toast(e.code === 'agent_blocked' ? 'It is waiting at a question or an approval: answer it from Screen' : e.message, 6000); }
}

// an image pasted or picked: saved on the session's computer, where the agent opens it by its path
async function attach(files) {
  const s = session();
  if (!s) return;
  const d = draft();
  for (const f of files.filter((x) => x.type.startsWith('image/')).slice(0, 6)) {
    const im = { url: URL.createObjectURL(f), path: null };
    d.images.push(im);
    drawReply(true);
    try {
      im.path = (await api('POST', `/api/agents/${encodeURIComponent(s.node)}/image`, { data: await shrink(f) })).path;
    } catch (e) {
      d.images.splice(d.images.indexOf(im), 1);
      URL.revokeObjectURL(im.url);
      toast(e.code === 'unknown' ? 'This computer runs an older base: it cannot take images yet.' : e.message, 6000);
    }
    drawReply(true);
  }
}

async function subagents() {
  const detail = root.querySelector('.detail');
  try {
    const r = await api('GET', `/api/agents/${encodeURIComponent(sel.node)}/${sel.id}/subagents`);
    const box = h('div', { class: 'chat' }, h('h2', {}, `Subagents (${r.subagents.length})`),
      h('div', { class: 'rows' }, ...r.subagents.reverse().map((a) => h('div', { class: 'row', onclick: () => go('agents', sel.node, sel.id, a.id) },
        h('span', { class: 'st' }, '↳'), h('div', { class: 'title' }, a.prompt || a.id), h('div', { class: 'meta' }, ago(a.mtime))))),
      h('button', { onclick: () => openChat() }, 'Back to the chat'));
    clearTimeout(refresh);
    detail.querySelector('.chat').replaceWith(box);
  } catch (e) { toast(e.message); }
}

async function screen() {
  const s = session();
  const detail = root.querySelector('.detail');
  try {
    const r = await api('GET', `/api/agents/${encodeURIComponent(s.node)}/${s.id}/screen?lines=60`);
    const press = async (keys) => {
      try {
        await api('POST', `/api/agents/${encodeURIComponent(s.node)}/${s.id}/keys`, { keys });
        toast(`Pressed ${keys.join(' ')}`);
        setTimeout(screen, 1200);
      } catch (e) { toast(e.message); }
    };
    const box = h('div', { class: 'chat' },
      h('div', { class: 'muted small' }, 'The terminal as it is now. Keys go to the session: answer a question or an approval dialog.'),
      h('pre', { class: 'screen' }, r.text),
      h('div', {}, ...['1', '2', '3', 'enter', 'esc', 'up', 'down', 'tab'].map((k) => h('button', { onclick: () => press([k]) }, k)),
        h('button', { onclick: screen }, '↻'), h('button', { onclick: () => openChat() }, 'Back to the chat')));
    clearTimeout(refresh);
    view = null;
    detail.querySelector('.chat').replaceWith(box);
  } catch (e) { toast(e.message); }
}
