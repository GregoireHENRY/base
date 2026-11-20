// Git: every repository on every computer: what is not pushed, what is not committed; its commits, each with its
// diff. Read-only: base never fetches, commits or pushes. "Pushed" is as of the repository's last fetch.
import { h, api, ago, since, when, go, toast, state, qs } from './ui.js';

export const full = true;
let root = null;
let repos = {}; // node -> { online, at, repos }
let filter = 'attention';
let sel = null; // { node, root, path, commit }
let log = null;

export function mount(el, args) {
  root = el;
  try { filter = localStorage.getItem('base-git-filter') || 'attention'; } catch (e) { /* default */ }
  root.append(h('div', { class: 'split' }, h('div', { class: 'list' }), h('div', { class: 'detail' })));
  load().then(() => route(args));
}

export function route(args) {
  // #git/node/root/path.../@commit
  if (args.length >= 2) {
    const last = args[args.length - 1];
    const commit = last.startsWith('@') ? last.slice(1) : null;
    const rest = commit ? args.slice(2, -1) : args.slice(2);
    sel = { node: args[0], root: args[1], path: rest.join('/'), commit };
  } else sel = null;
  root.querySelector('.split').classList.toggle('open', !!sel);
  drawList();
  drawDetail();
}

export function unmount() { root = null; }

async function load() {
  try { repos = (await api('GET', '/api/git')).nodes; } catch (e) { toast(e.message); }
}

async function refresh() {
  const nodes = state.overview.nodes.filter((n) => n.online);
  toast('Looking at every repository…');
  await Promise.all(nodes.map((n) => api('POST', `/api/git/${encodeURIComponent(n.name)}/refresh`).catch((e) => toast(`${n.name}: ${e.message}`))));
  await load();
  drawList();
  toast('Up to date');
}

function needs(r) { return r.unpushed > 0 || r.changed > 0 || r.untracked > 0 || r.conflicts > 0 || r.behind > 0 || r.local_only; }

function sym(r) {
  if (r.error) return '!';
  if (r.conflicts) return '✗';
  if (r.local_only) return '⌂';
  if (r.unpushed) return '↑';
  if (r.changed || r.untracked) return '✎';
  if (r.behind) return '↓';
  return '✓';
}

function line(r) {
  const bits = [];
  if (r.local_only) bits.push('no remote');
  else if (r.unpushed) bits.push(`↑${r.unpushed} not pushed`);
  if (r.behind) bits.push(`↓${r.behind} behind`);
  if (r.changed) bits.push(`✎${r.changed} changed`);
  if (r.untracked) bits.push(`?${r.untracked} new`);
  if (r.conflicts) bits.push(`✗${r.conflicts} conflicts`);
  return bits.join(' · ') || 'clean and pushed';
}

function drawList() {
  const list = root.querySelector('.list');
  const setFilter = (f) => { filter = f; try { localStorage.setItem('base-git-filter', f); } catch (e) { /* page only */ } drawList(); };
  const out = [h('div', { class: 'bar' },
    h('span', { class: 'seg' }, ...[['attention', 'Needs attention'], ['all', 'All']].map(([f, l]) => h('button', { class: f === filter ? 'on' : '', onclick: () => setFilter(f) }, l))),
    h('span', { class: 'grow' }), h('button', { onclick: refresh, title: 'Look again at every repository now' }, '↻'))];
  for (const [node, d] of Object.entries(repos)) {
    const these = d.repos.filter((r) => filter === 'all' || needs(r));
    out.push(h('div', { class: 'group' }, `${node} · ${d.online ? '' : 'offline · '}${these.length}/${d.repos.length} · looked ${since(d.at)}`));
    for (const r of these.sort((a, b) => (b.last?.at || 0) - (a.last?.at || 0))) {
      const on = sel && sel.node === node && sel.root === r.root && sel.path === r.path;
      out.push(h('div', { class: `row${on ? ' sel' : ''}`, onclick: () => go('git', node, r.root, ...r.path.split('/').filter(Boolean)) },
        h('span', { class: 'st' }, sym(r)), h('div', { class: 'title' }, r.path || r.root, ' ', h('span', { class: 'muted small' }, r.branch || '')),
        h('div', { class: 'meta' }, r.last ? ago(r.last.at) : ''),
        h('div', { class: 'text' }, r.error ? r.error : `${line(r)}${r.last ? ' — ' + r.last.subject : ''}`)));
    }
  }
  if (!Object.keys(repos).length) out.push(h('div', { class: 'empty' }, 'No computer has sent its repositories yet.'));
  list.replaceChildren(...out);
}

async function drawDetail() {
  const detail = root.querySelector('.detail');
  if (!sel) { detail.replaceChildren(h('div', { class: 'empty' }, 'Pick a repository.')); return; }
  const base = `/api/git/${encodeURIComponent(sel.node)}`;
  const where = { root: sel.root, path: sel.path };
  const back = h('button', { class: 'back', onclick: () => go('git') }, '←');
  if (sel.commit) return drawCommit(detail, base, where, back);
  detail.replaceChildren(h('div', { class: 'bar' }, back, h('span', { class: 'note' }, 'Loading…')));
  let st;
  try {
    [st, log] = await Promise.all([api('GET', `${base}/status?${qs(where)}`), api('GET', `${base}/log?${qs({ ...where, limit: 60 })}`)]);
  } catch (e) { detail.replaceChildren(h('div', { class: 'bar' }, back), h('div', { class: 'empty err' }, e.message)); return; }
  const remotes = st.remotes.map((r) => `${r.name}: ${r.url}`).join(' · ');
  const rows = log.commits.map((c) => h('div', { class: 'row commit', onclick: () => go('git', sel.node, sel.root, ...sel.path.split('/').filter(Boolean), '@' + c.hash) },
    h('span', { class: 'st', title: c.pushed ? 'pushed' : 'not pushed' }, log.local_only ? '·' : c.pushed ? '✓' : '↑'),
    h('div', { class: 'title' }, c.subject), h('div', { class: 'meta' }, ago(c.at)),
    h('div', { class: 'text' }, h('span', { class: 'h' }, c.short), ` · ${c.author}${c.refs ? ' · ' + c.refs : ''}`)));
  const more = log.more ? h('button', { onclick: async () => {
    try {
      const next = await api('GET', `${base}/log?${qs({ ...where, skip: log.commits.length, limit: 100 })}`);
      log.commits.push(...next.commits); log.more = next.more; drawDetail();
    } catch (e) { toast(e.message); }
  } }, 'More commits') : null;
  const dirty = st.changed || st.untracked ? h('div', { class: 'row', onclick: () => go('git', sel.node, sel.root, ...sel.path.split('/').filter(Boolean), '@working') },
    h('span', { class: 'st st-input' }, '✎'), h('div', { class: 'title' }, 'Not committed'), h('div', { class: 'meta' }, ''),
    h('div', { class: 'text' }, `${st.changed} changed, ${st.untracked} new file(s)`)) : null;
  detail.replaceChildren(
    h('div', { class: 'bar' }, back, h('span', { class: 'note', style: 'color:var(--ink)' }, `${sel.node} · ${sel.path || sel.root}`),
      h('span', { class: 'note' }, `${st.branch || '?'}${st.upstream ? ' → ' + st.upstream : ''}`)),
    h('div', { class: 'page' },
      h('div', {}, h('b', {}, line(st))),
      h('div', { class: 'muted small' }, remotes || 'No remote', st.fetched ? ` · fetched ${since(st.fetched)}` : ' · never fetched'),
      h('div', { class: 'rows', style: 'margin-top:8px' }, dirty, ...rows), more));
}

function diffLines(patch) {
  return h('div', { class: 'diff' }, ...patch.split('\n').map((l) => {
    const cls = l.startsWith('diff --git') ? 'file' : l.startsWith('@@') ? 'hunk' : l.startsWith('+') && !l.startsWith('+++') ? 'add'
      : l.startsWith('-') && !l.startsWith('---') ? 'del' : '';
    return h('div', { class: cls }, l || ' ');
  }));
}

async function drawCommit(detail, base, where, back) {
  detail.replaceChildren(h('div', { class: 'bar' }, back, h('span', { class: 'note' }, 'Loading…')));
  const up = h('button', { onclick: () => go('git', sel.node, sel.root, ...sel.path.split('/').filter(Boolean)) }, '↑ Commits');
  try {
    if (sel.commit === 'working') {
      const d = await api('GET', `${base}/diff?${qs(where)}`);
      detail.replaceChildren(h('div', { class: 'bar' }, back, up, h('span', { class: 'note' }, 'Not committed')),
        h('div', { class: 'page' }, files(d.files),
          d.untracked.length ? h('div', {}, h('h3', {}, `New files (${d.untracked_total})`), h('pre', { class: 'mono small' }, d.untracked.join('\n'))) : null),
        diffLines(d.patch), d.truncated ? h('div', { class: 'empty' }, 'Diff cut: too long.') : null);
      return;
    }
    const c = await api('GET', `${base}/show?${qs({ ...where, commit: sel.commit })}`);
    detail.replaceChildren(h('div', { class: 'bar' }, back, up, h('span', { class: 'note mono' }, c.hash.slice(0, 12)),
      h('span', { class: 'note' }, c.local_only ? 'no remote' : c.pushed ? '✓ pushed' : '↑ not pushed')),
    h('div', { class: 'page' }, h('pre', { class: 'md', style: 'white-space:pre-wrap;font-family:inherit;font-size:13px' }, c.message),
      h('div', { class: 'muted small' }, `${c.author} · ${when(c.at)}${c.refs ? ' · ' + c.refs : ''}`), files(c.files)),
    diffLines(c.patch), c.truncated ? h('div', { class: 'empty' }, 'Diff cut: too long.') : null);
  } catch (e) { detail.replaceChildren(h('div', { class: 'bar' }, back, up), h('div', { class: 'empty err' }, e.message)); }
}

function files(list) {
  return h('table', { class: 'files', style: 'margin-top:8px' }, ...list.map((f) => h('tr', {},
    h('td', { class: 'mono' }, f.path), h('td', { class: 'n' }, f.added == null ? 'bin' : `+${f.added}`), h('td', { class: 'n' }, f.deleted == null ? '' : `−${f.deleted}`))));
}
