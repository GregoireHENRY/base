// Projects: each one's state as its agents report it, its tasks, sessions and repositories at a glance; one project
// in full with its links (sim.example.com, pipeline.example.com...), latest results and papers.
import { h, api, ago, since, when, sym, go, toast, labels, plain, rawUrl, IMAGE, PDF, size, foldHead, isFolded, toggleFold,
  ordered, mover } from './ui.js';

let root = null;
let data = null;
let id = null;

export function mount(el, args) {
  root = el;
  route(args);
}

export function route(args) {
  id = args[0] || null;
  load();
}

export function unmount() { root = null; }

async function load() {
  try {
    data = await api('GET', '/api/projects');
  } catch (e) { toast(e.message); return; }
  if (root) id ? drawOne() : drawAll();
}

function counts(p) {
  const L = labels();
  return h('div', { class: 'counts' }, ...['input', 'doing', 'blocked', 'todo', 'review'].filter((s) => p.counts[s]).map((s) =>
    h('span', { class: `tag${s === 'input' ? ' dark' : s === 'blocked' ? ' warn' : ''}` }, `${p.counts[s]} ${L[s].toLowerCase()}`)));
}

function repoLine(r) {
  const bits = [];
  if (r.local_only) bits.push('no remote');
  else if (r.unpushed) bits.push(`↑${r.unpushed} not pushed`);
  if (r.behind) bits.push(`↓${r.behind}`);
  if (r.changed) bits.push(`✎${r.changed} changed`);
  if (r.untracked) bits.push(`?${r.untracked} new`);
  return `${r.node}: ${r.branch || '?'}${bits.length ? ' · ' + bits.join(' · ') : ' · clean, pushed'}`;
}

function drawAll() {
  const byArea = {};
  for (const p of data.projects) (byArea[p.area] ||= []).push(p);
  const out = [h('div', { class: 'bar' }, h('span', { class: 'note' }, 'Projects come from projects.toml on the hub; agents add the others as they report.'))];
  const known = ['work', 'personal', 'unlisted', ...Object.keys(byArea).filter((a) => !['work', 'personal', 'unlisted'].includes(a))]
    .filter((a) => byArea[a]);
  // the areas, and the projects in each, in the order chosen in this browser (as the day's focus goes)
  const areas = ordered('areas', known, (a) => a);
  for (const area of areas) {
    const key = `area:${area}`; // an area folds away, personal projects at work
    out.push(h('div', { class: 'grouphead' }, foldHead(key, area, byArea[area].length, drawAll), mover('areas', areas, area, drawAll)));
    if (isFolded(key)) continue;
    const ps = ordered(`projects:${area}`, byArea[area], (p) => p.id);
    const ids = ps.map((p) => p.id);
    out.push(h('div', { class: 'cards' }, ...ps.map((p) => card(p, area, ids))));
  }
  root.replaceChildren(...out);
}

// a project's card: renamed (in projects.toml), moved among its area's, or folded to its name (this browser
// remembers those two)
function card(p, area, ids) {
  const key = `project:${p.id}`;
  const shut = isFolded(key);
  const rep = p.reports[0];
  const head = h('div', { class: 'name' },
    h('span', { class: 'grow' }, p.name, ' ', p.links.site ? h('span', { class: 'muted small' }, new URL(p.links.site).host) : null),
    p.area !== 'unlisted' ? h('button', { class: 'fold-one', title: 'Rename it (in projects.toml)', onclick: (e) => { e.stopPropagation(); rename(p); } }, '✎') : null,
    mover(`projects:${area}`, ids, p.id, drawAll),
    h('button', { class: 'fold-one', title: shut ? 'Unfold' : 'Fold: its name only (this browser remembers it)',
      onclick: (e) => { e.stopPropagation(); toggleFold(key); drawAll(); } }, shut ? '▸' : '▾'));
  if (shut) return h('div', { class: 'pcard shut', onclick: () => go('projects', p.id) }, head);
  return h('div', { class: 'pcard', onclick: () => go('projects', p.id) },
    head,
    p.about ? h('div', { class: 'muted small' }, p.about) : null,
    counts(p),
    p.sessions.length ? h('div', { class: 'small' }, ...p.sessions.map((s) => h('span', { style: 'margin-right:10px' }, sym(s.status), ' ', s.title || s.name || s.id.slice(0, 8)))) : null,
    rep ? h('div', { class: `report${rep.blocked ? ' blocked' : ''}` }, h('div', { class: 'muted small' }, `${rep.agent} · ${since(rep.at)}`), rep.summary) : null,
    ...p.repos.map((r) => h('div', { class: 'muted small mono' }, repoLine(r))));
}

async function rename(p) {
  const name = (prompt(`A new name for ${p.name} (its id, ${p.id}, stays):`, p.name) || '').trim();
  if (!name || name === p.name) return;
  try {
    await api('PATCH', `/api/projects/${encodeURIComponent(p.id)}`, { name });
    toast(`Now ${name}`);
    load();
  } catch (e) { toast(e.message, 6000); }
}

async function drawOne() {
  const p = data.projects.find((x) => x.id === id);
  if (!p) { root.replaceChildren(h('div', { class: 'empty' }, 'No such project. ', h('a', { href: '#projects' }, 'All projects'))); return; }
  const L = labels();
  const links = Object.entries(p.links).map(([k, url]) => h('a', { class: 'btn', href: url, target: '_blank', rel: 'noopener noreferrer' }, `${k} ↗`));
  const results = h('div', {}, h('div', { class: 'muted small' }, p.results.length ? 'Looking…' : 'No results patterns in projects.toml.'));
  const papers = h('div', {}, h('div', { class: 'muted small' }, p.papers.length ? 'Looking…' : 'No papers patterns in projects.toml.'));
  const activity = h('div', {});
  root.replaceChildren(
    h('div', { class: 'bar' }, h('button', { onclick: () => go('projects') }, '← Projects'), ...links,
      h('button', { onclick: () => go('board', p.id) }, 'Board'),
      p.area !== 'unlisted' ? h('button', { title: 'Rename it (in projects.toml)', onclick: () => rename(p) }, 'Rename') : null,
      h('span', { class: 'grow' })),
    h('div', { class: 'page' },
      h('h1', {}, p.name), p.about ? h('div', { class: 'muted' }, p.about) : null, counts(p),
      h('h2', {}, 'What the agents say'),
      p.reports.length ? p.reports.map((r) => h('div', { class: `report${r.blocked ? ' blocked' : ''}` },
        h('div', { class: 'muted small' }, `${r.agent} · ${r.node} · ${when(r.at)}`), h('div', {}, r.summary),
        r.doing ? h('div', { class: 'small' }, h('b', {}, 'Doing: '), r.doing) : null,
        r.next ? h('div', { class: 'small' }, h('b', {}, 'Next: '), r.next) : null,
        r.blocked ? h('div', { class: 'small err' }, h('b', {}, 'Blocked: '), r.blocked) : null))
        : h('div', { class: 'muted small' }, 'No report yet.'),
      h('h2', {}, 'Sessions'),
      p.sessions.length ? h('div', { class: 'rows' }, ...p.sessions.map((s) => h('div', { class: 'row', onclick: () => go('agents', s.node, s.id) },
        sym(s.status), h('div', { class: 'title' }, s.title || s.name || s.id.slice(0, 8)), h('div', { class: 'meta' }, `${s.node} · ${ago(s.at)}`),
        h('div', { class: 'text' }, plain(s.said)))))
        : h('div', { class: 'muted small' }, 'No live session.'),
      h('h2', {}, 'Repositories'),
      p.repos.length ? p.repos.map((r) => h('div', { class: 'row', onclick: () => go('git', r.node, r.root, ...r.path.split('/')) },
        h('span', { class: 'st' }, '⎇'), h('div', { class: 'title mono' }, repoLine(r)),
        h('div', { class: 'meta' }, r.last ? ago(r.last.at) : ''), h('div', { class: 'text' }, r.last ? r.last.subject : '')))
        : h('div', { class: 'muted small' }, 'None found under the project\'s paths.'),
      h('h2', {}, 'Latest results'), results,
      h('h2', {}, 'Papers'), papers,
      h('h2', {}, 'Activity'), activity));
  files(p, 'results', results);
  files(p, 'papers', papers);
  try {
    const ev = (await api('GET', `/api/events?project=${encodeURIComponent(p.id)}&limit=40`)).events;
    activity.replaceChildren(...(ev.length ? ev.map((e) => h('div', { class: 'small' },
      h('span', { class: 'muted' }, `${when(e.at)} · ${e.actor} · ${e.kind.replace('_', ' ')}`), e.body ? ` — ${e.body}` : '',
      e.data && e.data.to ? ` (${L[e.data.from] || e.data.from} → ${L[e.data.to] || e.data.to})` : '')) : [h('div', { class: 'muted small' }, 'Nothing yet.')]));
  } catch (e) { activity.replaceChildren(h('div', { class: 'err small' }, e.message)); }
}

async function files(p, kind, box) {
  if (!p[kind].length) return;
  try {
    const r = await api('GET', `/api/projects/${encodeURIComponent(p.id)}/files?kind=${kind}`);
    const errs = Object.entries(r.errors).map(([n, e]) => h('div', { class: 'err small' }, `${n}: ${e}`));
    if (!r.items.length) { box.replaceChildren(...errs, h('div', { class: 'muted small' }, 'Nothing found (or the computers holding it are offline).')); return; }
    const open = (f) => go('files', f.node, f.root, ...f.path.split('/'));
    if (kind === 'results') {
      box.replaceChildren(...errs, h('div', { class: 'thumbs' }, ...r.items.map((f) => h('div', { class: 'thumb', onclick: () => open(f), title: f.path },
        IMAGE.test(f.name) ? h('img', { src: rawUrl(f.node, f.root, f.path, false, f.mtime), loading: 'lazy', alt: f.name })
          : h('div', { style: 'height:120px;display:flex;align-items:center;justify-content:center' }, PDF.test(f.name) ? 'PDF' : f.name.split('.').pop()),
        h('div', { class: 'c' }, `${f.rel} · ${ago(f.mtime)}`)))));
    } else {
      box.replaceChildren(...errs, h('table', { class: 'files' }, ...r.items.map((f) => h('tr', { class: 'click', onclick: () => open(f) },
        h('td', {}, f.rel), h('td', { class: 'n' }, f.node), h('td', { class: 'n' }, size(f.size)), h('td', { class: 'n' }, ago(f.mtime))))));
    }
  } catch (e) { box.replaceChildren(h('div', { class: 'err small' }, e.message)); }
}
