// Files: the shared folders of every computer. Folders listed; Markdown shown rendered (with its own images), other
// text as is; images, PDFs, 3D meshes (OBJ, STL, PLY, GLB), FITS images, tables (CSV, TSV), JSON as a tree, audio,
// video, fonts, and HTML (sandboxed: no script) in the page. Text files are edited in place: a save refuses to
// overwrite a file changed meanwhile, and the computer keeps a copy of what each save replaces.
import { h, api, ago, since, size, go, toast, state, qs, rawUrl, copyText, IMAGE, PDF } from './ui.js';
import { MESH, meshView, stop as stopMesh } from './mesh.js';
import { pdfView, stop as stopPdf } from './pdf.js';
import { AUDIO, FITS, FONT, HTML, JSONX, TABLE, VIDEO, fitsView, fontView, jsonView, tableView } from './viewers.js';
import { feedbackFor } from './results.js';
import { zoomable } from './zoom.js';
import { Shell, coarse } from './shell.js';

let root = null;
let sel = { node: null, root: null, path: '' };
let roots = {};
let editing = null;
let source = false;
let showHidden = false;
let picking = false; // selecting several, to move or delete them together
const picked = new Set(); // their names, in the folder shown
let anchor = null; // the row a Shift-click's run starts from
let shown = null; // the folder listed: { d, names, again }
let menuBox = null; // a right-click's menu, while open
// the file clicked shows beside its folder, as usable as on its own page: on the right half, or the bottom half of a
// phone held upright: { key: computer|shared folder|folder, name }, kept when coming back to that folder
let peek = null;
let peekTicket = 0; // a quick run of clicks or ↓ shows only the last one
let inPeek = false; // the last click was in that half: the keys are its own then
// the terminal opened from this page, in that half too: { node, shell, shown }; kept while the page
// goes elsewhere, its shell running on its computer, hidden while a file is shown there
let tm = null;
let wantTerm = false; // Terminal clicked on a file's own page: opened once its folder is listed
let reloadTimer = 0;
const README = /^readme(\.(md|markdown|txt|rst))?$/i;
const keyOf = (dir) => `${sel.node}|${sel.root}|${dir}`;

// a folder's order, by a click on a column's head: name, size or date changed, then the same head again
// for the other way; folders first whatever the order; remembered by this browser. Sorted in place, so the keys, a
// Shift-click's run and the file beside the folder follow the order shown.
const ORDER = 'base-files-order';
const FIRST = { name: 1, size: -1, mtime: -1 }; // a first click: A to Z, the largest, the newest first
let order = { by: 'name', dir: 1 };
try {
  const o = JSON.parse(localStorage.getItem(ORDER) || 'null');
  if (o && FIRST[o.by] && (o.dir === 1 || o.dir === -1)) order = o;
} catch (e) { /* the default */ }
const byName = (a, b) => a.name.localeCompare(b.name, undefined, { numeric: true, sensitivity: 'base' });

function sortEntries(es) {
  es.sort((a, b) => {
    const dirs = (b.kind === 'dir') - (a.kind === 'dir');
    if (dirs) return dirs;
    if (order.by === 'name') return order.dir * byName(a, b);
    const c = order.by === 'size' ? (a.size ?? -1) - (b.size ?? -1) : (a.mtime ?? 0) - (b.mtime ?? 0);
    return c ? order.dir * c : byName(a, b);
  });
}

export function mount(el, args) {
  root = el;
  route(args);
}

export function route(args) {
  if (editing && editing.dirty && !confirm('Leave without saving?')) {
    history.back();
    return;
  }
  editing = null;
  picking = false; // a selection belongs to the folder it was made in
  picked.clear();
  anchor = null;
  shown = null;
  closeMenu();
  fsEnd();
  const online = state.overview.nodes.filter((n) => n.online && n.sharing !== false).map((n) => n.name);
  sel = { node: args[0] || online[0] || state.overview.nodes[0]?.name || null, root: args[1] || null, path: args.slice(2).join('/') };
  draw();
}

export function unmount() { fsEnd(); root = null; stopMesh(); stopPdf(); }

function here(node, rt, path) {
  go('files', node, rt, ...(path ? path.split('/') : []));
}

async function draw() {
  fsEnd();
  stopMesh();
  stopPdf();
  root.classList.remove('full');
  if (!sel.node) { root.replaceChildren(h('div', { class: 'empty' }, 'No computer is connected yet.')); return; }
  if (!roots[sel.node]) {
    try { roots[sel.node] = (await api('GET', `/api/files/${encodeURIComponent(sel.node)}/roots`)).roots; } catch (e) {
      root.replaceChildren(bar([]), h('div', { class: 'empty err' }, e.message));
      return;
    }
  }
  if (!sel.root) { sel.root = roots[sel.node][0]?.name; }
  const base = `/api/files/${encodeURIComponent(sel.node)}`;
  root.replaceChildren(bar(roots[sel.node]), h('div', { class: 'viewer' }, h('div', { class: 'muted' }, 'Loading…')));
  // a folder or a file? try the folder first
  try {
    const d = await api('GET', `${base}/list?${qs({ root: sel.root, path: sel.path, hidden: showHidden ? 1 : null })}`);
    // the page's height, each half scrolling on its own
    root.classList.add('full');
    root.querySelector('.viewer').replaceWith(h('div', { class: 'twin' }, listing(d), h('div', { class: 'peek' })));
    const kept = peek && peek.key === keyOf(d.path) && d.entries.some((e) => e.name === peek.name);
    const first = kept ? peek.name : d.entries.find((e) => e.kind !== 'dir' && README.test(e.name))?.name;
    if (wantTerm) { wantTerm = false; terminalClicked(); } else if (tm && tm.node === sel.node && tm.shown) showTerm();
    else if (first) look(d, first); else idle();
    return;
  } catch (e) {
    if (e.code !== 'not_dir') { root.querySelector('.viewer').replaceWith(h('div', { class: 'viewer err' }, e.message)); return; }
  }
  try {
    const f = await api('GET', `${base}/read?${qs({ root: sel.root, path: sel.path })}`);
    root.querySelector('.viewer').replaceWith(viewer(f));
  } catch (e) { root.querySelector('.viewer').replaceWith(h('div', { class: 'viewer err' }, e.message)); }
}

function bar(rs) {
  const nodes = state.overview.nodes;
  const parts = sel.path ? sel.path.split('/') : [];
  const crumbs = h('span', { class: 'crumbs' }, h('a', { onclick: () => here(sel.node, sel.root, '') }, sel.root || ''),
    ...parts.flatMap((p, i) => ['/', h('wbr'), h('a', { onclick: () => here(sel.node, sel.root, parts.slice(0, i + 1).join('/')) }, p)]));
  return h('div', { class: 'bar' },
    h('span', { class: 'seg' }, ...nodes.map((n) => h('button', { class: n.name === sel.node ? 'on' : '',
      title: n.sharing === false ? 'not sharing its files (a viewer only)' : n.online ? 'online' : 'offline',
      onclick: () => { sel.root = null; here(n.name, null, ''); } }, n.name, n.sharing === false ? ' (viewer)' : n.online ? '' : ' (off)'))),
    rs.length > 1 ? h('span', { class: 'chips' }, ...rs.map((r) => h('button', { class: `chip${r.name === sel.root ? ' on' : ''}`, title: r.path,
      onclick: () => here(sel.node, r.name, '') }, r.name))) : null,
    crumbs, h('span', { class: 'grow' }), termButton(),
    h('button', { class: showHidden ? 'on' : '', title: 'Files whose name starts with a dot', onclick: () => { showHidden = !showHidden; draw(); } },
      showHidden ? 'Hide hidden' : 'Show hidden'));
}

// Terminal: where the computer's node has it (a newer base), even off there, to say how to turn it on
function termButton() {
  const n = state.overview.nodes.find((x) => x.name === sel.node);
  if (!n || !(n.features || []).includes('terminal') || n.sharing === false) return null;
  return h('button', { class: `termbtn${tm && tm.node === sel.node && tm.shown ? ' on' : ''}`,
    title: n.terminal ? `A shell on ${sel.node}, in the folder shown, beside it` : `Off on ${sel.node}: its node.toml turns it on`,
    onclick: terminalClicked }, 'Terminal');
}

function termButtonOn() {
  root?.querySelector('.termbtn')?.classList.toggle('on', !!(tm && tm.node === sel.node && tm.shown));
}

function terminalClicked() {
  const n = state.overview.nodes.find((x) => x.name === sel.node);
  if (!n) return;
  if (!n.terminal) {
    toast(`The terminal is off on ${n.name}: [terminal] enabled = true in its node.toml turns it on, once its node restarts`, 8000);
    return;
  }
  if (tm && tm.node === n.name && tm.shell.ended === null) { // this page's: shown, or hidden
    if (!root.querySelector('.peek')) { tm.shown = true; here(sel.node, sel.root, dirOf(sel.path)); return; }
    if (tm.shown) hideTerm(); else showTerm();
    return;
  }
  if (!n.online) { toast(`${n.name} is offline`); return; }
  if (!root.querySelector('.peek')) { wantTerm = true; here(sel.node, sel.root, dirOf(sel.path)); return; } // a file's page
  const folder = shown ? shown.d.path : sel.path;
  // left running by a page gone (reloaded, a phone asleep): back to it, or a new one here, as you choose
  const left = (n.terminals || []).filter((x) => !x.ended && !x.watched);
  if (left.length) chooseTerm(n, left, folder); else openTerm(n.name, { root: sel.root, path: folder });
}

function chooseTerm(n, left, folder) {
  const pane = root.querySelector('.peek');
  showNothingBeside();
  const home = n.home || '';
  const short = (p) => (home && p && p.toLowerCase().startsWith(home.toLowerCase()) ? `~${p.slice(home.length)}` : p);
  pane.replaceChildren(h('div', { class: 'pv' },
    h('div', { class: 'bar' }, h('span', { class: 'note', style: 'color:var(--ink)' }, 'Terminal'), h('span', { class: 'grow' }),
      h('button', { onclick: () => idle() }, 'Cancel')),
    h('div', { class: 'viewer termleft' },
      h('p', { class: 'muted' }, `Still running on ${n.name}, shown by no page:`),
      ...left.slice().reverse().map((x) => h('div', { class: 'line' },
        h('span', {}, `${x.shell} in ${short(x.cwd)}`, h('span', { class: 'muted' }, ` · opened ${since(x.started)}`)),
        h('button', { onclick: () => openTerm(n.name, { id: x.id }) }, 'Back to it'))),
      h('p', {}, h('button', { class: 'primary', onclick: () => openTerm(n.name, { root: sel.root, path: folder }) },
        `A new one in ${folder ? folder.split('/').pop() : sel.root}`)))));
}

function openTerm(node, where) {
  if (tm) tm.shell.close(); // another computer's, or ended: let go of (one running keeps running there)
  const shell = new Shell(node, where, {
    home: state.overview.nodes.find((x) => x.name === node)?.home,
    onOutput: folderMayChange,
    onHide: () => hideTerm(),
    onClosed: () => { if (tm && tm.shell === shell) { tm = null; idle(); termButtonOn(); } },
  });
  tm = { node, shell, shown: false };
  showTerm();
}

// nothing of a file beside the folder any more (the terminal, or its choice, takes that half)
function showNothingBeside() {
  peek = null;
  peekTicket += 1;
  for (const tr of root.querySelectorAll('.listing tr.current')) tr.classList.remove('current');
  fsEnd();
  stopMesh();
  stopPdf();
  root.querySelector('.twin')?.classList.remove('idle');
}

function showTerm() {
  const pane = root?.querySelector('.peek');
  if (!pane || !tm) return;
  showNothingBeside();
  pane.replaceChildren(tm.shell.panel);
  tm.shown = true;
  termButtonOn();
  requestAnimationFrame(() => {
    if (!tm || !tm.shell.panel.isConnected) return;
    tm.shell.start();
    if (!coarse) tm.shell.t.focus();
  });
}

function hideTerm() {
  if (!tm) return;
  tm.shown = false;
  tm.shell.panel.classList.remove('tfull');
  idle();
  termButtonOn();
}

// what the shell printed after something typed may have changed the folder listed (a zip unzipped): listed again
// once it is quiet, kept as it is when nothing changed; a program drawing on its own (top) lists nothing again
function folderMayChange() {
  if (!tm || Date.now() - tm.shell.lastTyped > 60000) return;
  clearTimeout(reloadTimer);
  reloadTimer = setTimeout(reloadFolder, 600);
}

async function reloadFolder() {
  const was = shown;
  if (!root || !was || !tm || tm.node !== sel.node) return;
  try {
    const d = await api('GET', `/api/files/${encodeURIComponent(sel.node)}/list?${qs({ root: sel.root, path: was.d.path, hidden: showHidden ? 1 : null })}`);
    const sig = (x) => x.entries.map((e) => `${e.name}|${e.size}|${e.mtime}`).sort().join('/');
    if (!root || shown !== was || sig(d) === sig(was.d)) return;
    const old = root.querySelector('.listing');
    if (!old) return;
    const top = old.scrollTop;
    const fresh = listing(d);
    old.replaceWith(fresh);
    fresh.scrollTop = top;
  } catch (e) { /* the next output tries again */ }
}

// a folder: its entries, and what can be done in it when its computer lets base write (a new file or folder, files
// sent from this device, one entry renamed or deleted, or several selected, then moved or deleted together)
function listing(d) {
  sortEntries(d.entries);
  const names = d.entries.map((e) => e.name);
  for (const n of [...picked]) if (!names.includes(n)) picked.delete(n);
  const again = () => { // the same folder, not read again, scrolled as it was
    const old = root?.querySelector('.listing');
    if (!old) return;
    const top = old.scrollTop;
    const fresh = listing(d);
    old.replaceWith(fresh);
    fresh.scrollTop = top;
  };
  shown = { d, names, again };
  const toggle = (n) => { if (picked.has(n)) picked.delete(n); else picked.add(n); again(); };
  // as in a file manager: Ctrl (Cmd) adds or takes one out, Shift the run from the last one clicked
  const click = (ev, e, i) => {
    if (ev.ctrlKey || ev.metaKey) { picking = true; anchor = i; toggle(e.name); return; }
    if (ev.shiftKey) {
      picking = true;
      const a = anchor ?? i;
      for (let k = Math.min(a, i); k <= Math.max(a, i); k++) picked.add(names[k]);
      anchor = a;
      again();
      return;
    }
    if (picking) { anchor = i; toggle(e.name); return; }
    if (e.kind !== 'dir' && root.querySelector('.peek')) { anchor = i; look(d, e.name); return; } // beside the folder
    here(sel.node, sel.root, join(d.path, e.name));
  };
  const key = keyOf(d.path);
  const rows = d.entries.map((e, i) => {
    const on = picked.has(e.name);
    const current = peek && peek.key === key && peek.name === e.name;
    return h('tr', { class: `click${on ? ' picked' : ''}${current ? ' current' : ''}`, dataset: { name: e.name },
      onclick: (ev) => click(ev, e, i),
      ondblclick: (ev) => { // a double click opens a file on its own page, full size
        if (e.kind !== 'dir' && !picking && !(ev.ctrlKey || ev.metaKey || ev.shiftKey)) here(sel.node, sel.root, join(d.path, e.name));
      },
      onmousedown: (ev) => { if (ev.shiftKey || ev.ctrlKey || ev.metaKey) ev.preventDefault(); }, // no text selected
      oncontextmenu: (ev) => { ev.preventDefault(); menu(ev, d, e, i); } },
      h('td', {}, e.kind === 'dir' ? '▸ ' : '', e.name, e.link ? ' ↪' : ''),
      h('td', { class: 'n' }, e.kind === 'dir' ? '' : size(e.size)), h('td', { class: 'n' }, e.mtime ? ago(e.mtime) : ''),
      d.writable && !picking ? h('td', { class: 'acts' },
        h('button', { title: 'Rename', onclick: (ev) => { ev.stopPropagation(); renameIt(d.path, e.name); } }, '✎'),
        h('button', { title: "Delete (into base's trash on this computer, a month)", onclick: (ev) => { ev.stopPropagation(); removeThem(d.path, [e.name]); } }, '✕')) : null);
  });
  const head = (by, label, cls) => h('th', { class: `${cls || ''}${order.by === by ? ' on' : ''}`,
    title: order.by === by ? 'The other way' : `By ${label.toLowerCase()}`,
    onclick: () => {
      order = order.by === by ? { by, dir: -order.dir } : { by, dir: FIRST[by] };
      try { localStorage.setItem(ORDER, JSON.stringify(order)); } catch (e) { /* for this page only */ }
      again();
    } }, label, order.by === by ? (order.dir > 0 ? ' ▴' : ' ▾') : '');
  const heads = d.entries.length ? h('thead', {}, h('tr', {}, head('name', 'Name'), head('size', 'Size', 'n'),
    head('mtime', 'Changed', 'n'), d.writable && !picking ? h('th', {}) : null)) : null;
  const up = d.path ? h('tr', { class: 'click', onclick: () => here(sel.node, sel.root, dirOf(d.path)) },
    h('td', {}, '▴ ..'), h('td', {}), h('td', {}), d.writable && !picking ? h('td', {}) : null) : null;
  const send = h('input', { type: 'file', multiple: true, hidden: true });
  send.addEventListener('change', () => { const fs = [...send.files]; send.value = ''; if (fs.length) upload(d.path, fs); });
  let tools = null;
  if (picking) {
    tools = h('div', { class: 'filebar' }, h('span', { class: 'note' }, `${picked.size} selected`),
      h('button', { onclick: () => { names.forEach((n) => picked.add(n)); again(); } }, 'All'),
      picked.size ? h('button', { onclick: () => moveThem(d.path, [...picked]) }, 'Move to…') : null,
      picked.size ? h('button', { onclick: () => removeThem(d.path, [...picked]) }, 'Delete') : null,
      h('button', { onclick: () => { picking = false; picked.clear(); again(); } }, 'Cancel'));
  } else if (d.writable) {
    tools = h('div', { class: 'filebar' },
      h('button', { title: 'A new text file, here', onclick: () => {
        const name = (prompt('New file name (in this folder):') || '').trim();
        if (name && !name.includes('/')) openEditor({ root: sel.root, path: join(d.path, name), name, text: '', mtime_ns: null, isNew: true });
      } }, '+ File'),
      h('button', { title: 'A new folder, here', onclick: () => newFolder(d.path) }, '+ Folder'),
      h('button', { title: 'Send files from this device into this folder (10 MB each at most)', onclick: () => send.click() }, 'Upload'), send,
      names.length ? h('button', { title: 'Pick several, to move or delete them together', onclick: () => { picking = true; again(); } }, 'Select') : null);
  }
  return h('div', { class: 'viewer listing' }, tools,
    h('table', { class: 'files' }, heads, up, ...rows),
    d.truncated ? h('div', { class: 'muted small' }, 'Too many entries: the list is cut.') : null,
    !d.entries.length ? h('div', { class: 'empty' }, 'Empty folder.') : null);
}

const join = (dir, name) => (dir ? `${dir}/${name}` : name);
const dirOf = (path) => path.split('/').slice(0, -1).join('/');

// where an entry is on its computer, written as that computer writes paths ("Copy file path" in the right-click
// menu), to paste in a terminal, an agent's message or an app there: its shared folder's place, then the path in it
function pathThere(rel) {
  const top = (roots[sel.node] || []).find((r) => r.name === sel.root)?.path;
  if (!top) return null;
  const sep = /^([A-Za-z]:|\\\\)/.test(top) ? '\\' : '/'; // C:\… or \\server\share: Windows
  return rel ? top.replace(/[\\/]+$/, '') + sep + rel.split('/').join(sep) : top;
}

async function copyPaths(rels) {
  const paths = rels.map(pathThere);
  if (!paths.length || paths.some((p) => !p)) { toast(`Where ${sel.root} is on ${sel.node} is not known here`); return; }
  const text = paths.join('\n');
  if (await copyText(text)) { toast(paths.length > 1 ? `${paths.length} paths copied` : `Copied: ${text}`); return; }
  // refused: shown to be copied by hand, several on the one line a prompt has, quoted as Windows' "Copy as path" does
  prompt('Not copied (this browser refused it): select it and copy it', paths.length > 1 ? paths.map((p) => `"${p}"`).join(' ') : text);
}

// a file of the folder shown, on the right half: the viewer of its own page, as usable (a mesh turned, a PDF scrolled,
// a video played); a folder is only named there (Enter or a click opens it)
async function look(d, name) {
  const pane = root?.querySelector('.peek');
  if (!pane) return;
  peek = { key: keyOf(d.path), name };
  if (tm && tm.shown) { // the file takes the terminal's place: it keeps running, Terminal shows it again
    tm.shown = false;
    tm.shell.panel.classList.remove('tfull');
    termButtonOn();
  }
  for (const tr of root.querySelectorAll('.listing tr[data-name]')) {
    const on = tr.dataset.name === name;
    tr.classList.toggle('current', on);
    if (on) tr.scrollIntoView({ block: 'nearest' });
  }
  fsEnd();
  stopMesh();
  stopPdf();
  root.querySelector('.twin')?.classList.remove('idle');
  const ticket = ++peekTicket;
  if (d.entries.find((e) => e.name === name)?.kind === 'dir') { idle(`▸ ${name}: a folder. Enter, or a click, opens it.`); return; }
  pane.replaceChildren(h('div', { class: 'empty' }, 'Loading…'));
  try {
    const f = await api('GET', `/api/files/${encodeURIComponent(sel.node)}/read?${qs({ root: sel.root, path: join(d.path, name) })}`);
    if (ticket !== peekTicket || !pane.isConnected) return;
    pane.replaceChildren(viewer(f, () => look(d, name)));
  } catch (e) {
    if (ticket === peekTicket && pane.isConnected) pane.replaceChildren(h('div', { class: 'empty err' }, e.message));
  }
}

function idle(text) {
  root?.querySelector('.twin')?.classList.add('idle'); // nothing shown: on a phone held upright, the folder takes the screen
  root?.querySelector('.peek')?.replaceChildren(h('div', { class: 'empty' }, text || 'Pick a file: it shows here, as usable as '
    + 'on its own page. ↑ ↓ go through the folder; Enter or a double click opens one on its own page.'));
}


// a right-click (a long press on a phone) on an entry: what can be done with it, or with all those selected
function menu(ev, d, e, i) {
  closeMenu();
  const path = join(d.path, e.name);
  const many = picked.size > 1 && picked.has(e.name) ? [...picked] : null;
  const items = [];
  if (many) {
    // in the order shown, not the order picked
    items.push([`Copy ${many.length} paths`, () => copyPaths(d.entries.filter((x) => picked.has(x.name)).map((x) => join(d.path, x.name)))]);
    if (d.writable) items.push([`Move ${many.length} to…`, () => moveThem(d.path, many)], [`Delete ${many.length}`, () => removeThem(d.path, many)]);
    items.push(['Unselect all', () => { picking = false; picked.clear(); shown?.again(); }]);
  } else {
    items.push(['Open', () => here(sel.node, sel.root, path)]);
    if (e.kind !== 'dir') {
      items.push(['Download', () => {
        const a = h('a', { href: rawUrl(sel.node, sel.root, path, true, e.mtime), download: e.name });
        document.body.append(a);
        a.click();
        a.remove();
      }]);
    }
    items.push([e.kind === 'dir' ? 'Copy folder path' : 'Copy file path', () => copyPaths([path])]);
    if (d.writable) {
      items.push(['Rename', () => renameIt(d.path, e.name)], ['Move to…', () => moveThem(d.path, [e.name])],
        ['Delete', () => removeThem(d.path, [e.name])]);
    }
    items.push([picked.has(e.name) ? 'Unselect' : 'Select', () => {
      picking = true;
      anchor = i;
      if (picked.has(e.name)) picked.delete(e.name); else picked.add(e.name);
      shown?.again();
    }]);
  }
  const box = h('div', { class: 'ctxmenu' }, ...items.map(([label, act]) => h('button', { onclick: () => { closeMenu(); act(); } }, label)));
  document.body.append(box);
  const r = box.getBoundingClientRect();
  box.style.left = `${Math.max(4, Math.min(ev.clientX, innerWidth - r.width - 4))}px`;
  box.style.top = `${Math.max(4, Math.min(ev.clientY, innerHeight - r.height - 4))}px`;
  menuBox = box;
}

function closeMenu() {
  menuBox?.remove();
  menuBox = null;
}

document.addEventListener('pointerdown', (ev) => { if (menuBox && !menuBox.contains(ev.target)) closeMenu(); });
document.addEventListener('pointerdown', (ev) => { inPeek = !!(ev.target.closest && ev.target.closest('.peek')); }, true);
document.addEventListener('scroll', closeMenu, true);
// keys, in a folder listed: Ctrl (Cmd) A selects all, Esc lets go of the selection (or closes the menu), Delete deletes
// it; with a file shown beside it, ↑ ↓ go through the folder and Enter opens. After a click in the file's half, the
// keys are the file's own (a video's, a table's, text selected), Esc aside.
document.addEventListener('keydown', (ev) => {
  if (!root || !shown || !root.querySelector('table.files') || (ev.target.closest && ev.target.closest('input, textarea, select'))) return;
  const beside = root.querySelector('.peek');
  if (ev.key === 'Escape') {
    if (menuBox) { closeMenu(); return; }
    if (picking || picked.size) { picking = false; picked.clear(); shown.again(); }
    return;
  }
  if (beside && (inPeek || (ev.target.closest && ev.target.closest('.peek')))) return;
  if (beside && (ev.key === 'ArrowDown' || ev.key === 'ArrowUp') && !ev.altKey && !ev.ctrlKey && !ev.metaKey && !ev.shiftKey) {
    ev.preventDefault();
    const es = shown.d.entries;
    if (!es.length) return;
    const at = peek && peek.key === keyOf(shown.d.path) ? es.findIndex((e) => e.name === peek.name) : -1;
    const step = ev.key === 'ArrowDown' ? 1 : -1;
    const i = at < 0 ? (step > 0 ? 0 : es.length - 1) : Math.max(0, Math.min(es.length - 1, at + step));
    if (i !== at) look(shown.d, es[i].name);
  } else if (beside && ev.key === 'Enter' && peek && peek.key === keyOf(shown.d.path) && !(ev.target.closest && ev.target.closest('button, a'))) {
    ev.preventDefault();
    here(sel.node, sel.root, join(shown.d.path, peek.name));
  } else if ((ev.ctrlKey || ev.metaKey) && ev.key.toLowerCase() === 'a') {
    ev.preventDefault();
    picking = true;
    shown.names.forEach((n) => picked.add(n));
    shown.again();
  } else if (ev.key === 'Delete' && picked.size && shown.d.writable) {
    removeThem(shown.d.path, [...picked]);
  }
});

function fsDo(action, body) {
  return api('POST', `/api/files/${encodeURIComponent(sel.node)}/${action}`, { root: sel.root, ...body });
}

function failed(e) {
  toast(e.code === 'unknown' ? 'That computer runs an older base: update it to do this' : e.message, 6000);
}

async function newFolder(dir) {
  const name = (prompt('New folder name (in this folder):') || '').trim();
  if (!name || name.includes('/')) return;
  try { await fsDo('mkdir', { path: join(dir, name) }); draw(); } catch (e) { failed(e); }
}

async function renameIt(dir, name, open) {
  const to = (prompt(`New name for ${name}:`, name) || '').trim();
  if (!to || to === name || to.includes('/')) return;
  try {
    await fsDo('move', { path: join(dir, name), to: join(dir, to) });
    if (peek && peek.key === keyOf(dir) && peek.name === name) peek.name = to; // still shown, under its new name
    if (open) here(sel.node, sel.root, join(dir, to)); else draw();
  } catch (e) { failed(e); }
}

async function removeThem(dir, names, open) {
  const what = names.length > 1 ? `these ${names.length}` : `"${names[0]}"`;
  if (!confirm(`Delete ${what}? ${names.length > 1 ? 'They go' : 'It goes'} into base's trash on ${sel.node}, kept a month.`)) return;
  for (const n of names) {
    try { await fsDo('delete', { path: join(dir, n) }); } catch (e) { failed(e); break; }
  }
  if (peek && peek.key === keyOf(dir) && names.includes(peek.name)) peek = null;
  picking = false;
  picked.clear();
  if (open) here(sel.node, sel.root, dir); else draw();
}

async function moveThem(dir, names) {
  const to = prompt(`Move ${names.length > 1 ? `these ${names.length}` : `"${names[0]}"`} into which folder of ${sel.root}? Its path from the top (empty: the top).`, dir);
  if (to === null) return;
  const into = to.trim().replace(/^\/+|\/+$/g, '');
  if (into === dir) return;
  for (const n of names) {
    try { await fsDo('move', { path: join(dir, n), to: join(into, n) }); } catch (e) { failed(e); break; }
  }
  if (peek && peek.key === keyOf(dir) && names.includes(peek.name)) peek = null;
  picking = false;
  picked.clear();
  draw();
}

// files from this device (a phone's photos...) into the folder shown, one by one; one already there is replaced only
// when asked (its old content kept, as a save keeps it)
async function upload(dir, files) {
  let sent = 0;
  for (const f of files) {
    if (f.size > 10 * 1024 * 1024) { toast(`${f.name}: larger than 10 MB, not sent`, 6000); continue; }
    toast(`Sending ${f.name}…`);
    const data = await new Promise((ok, no) => {
      const r = new FileReader();
      r.onload = () => ok(String(r.result).split(',')[1] || '');
      r.onerror = () => no(new Error(`could not read ${f.name}`));
      r.readAsDataURL(f);
    });
    const path = join(dir, f.name);
    try {
      await fsDo('upload', { path, data });
      sent += 1;
    } catch (e) {
      if (e.code === 'exists' && confirm(`${f.name} is already there: replace it? (its old content is kept)`)) {
        try { await fsDo('upload', { path, data, replace: true }); sent += 1; } catch (e2) { failed(e2); }
      } else if (e.code !== 'exists') failed(e);
    }
  }
  if (sent) toast(sent > 1 ? `${sent} files sent` : 'Sent');
  draw();
}

// a file: its bar, then the file itself. In the half beside its folder (redraw given), its Source button redraws only
// that half, Rename and Delete stay in the folder, and Open shows it on its own page.
function viewer(f, redraw) {
  const again = redraw || draw;
  const raw = rawUrl(sel.node, f.root, f.path, false, f.mtime_ns);
  const name = f.name;
  const mesh = MESH.test(name) && !(/\.obj$/i.test(name) && f.kind === 'binary'); // a compiled .obj is no mesh
  const table = f.kind === 'text' && TABLE.test(name);
  const json = f.kind === 'text' && JSONX.test(name);
  const html = HTML.test(name) && f.kind !== 'binary';
  const full = h('button', { class: 'fsbtn', title: 'The file alone, on the whole screen (Esc ends it)', onclick: () => fullscreen(pv) }, 'Full screen');
  const tools = h('div', { class: 'bar' },
    h('span', { class: 'note', style: 'color:var(--ink)' }, name),
    h('span', { class: 'note' }, `${size(f.size)} · changed ${since(f.mtime)}`), h('span', { class: 'grow' }),
    f.html || table || json || (html && f.kind === 'text') ? h('button', { onclick: () => { source = !source; again(); } }, source ? 'Rendered' : 'Source') : null,
    f.kind === 'text' && f.writable ? h('button', { class: 'primary', onclick: () => openEditor(f) }, 'Edit') : null,
    full,
    f.writable ? h('button', { onclick: () => renameIt(dirOf(f.path), f.name, !redraw) }, 'Rename') : null,
    f.writable ? h('button', { onclick: () => removeThem(dirOf(f.path), [f.name], !redraw) }, 'Delete') : null,
    h('a', { class: 'btn', href: rawUrl(sel.node, f.root, f.path, true, f.mtime_ns) }, 'Download'),
    redraw ? h('button', { title: 'On its own page', onclick: () => here(sel.node, f.root, f.path) }, 'Open') : null);
  let body;
  if (mesh) body = meshView(f, raw);
  else if (FITS.test(name)) body = fitsView(f, raw);
  else if (IMAGE.test(name)) body = h('img', { src: raw, alt: name });
  else if (PDF.test(name)) body = navigator.pdfViewerEnabled ? h('iframe', { src: raw, title: name, class: 'pdf' }) : pdfView(f, raw);
  else if (SLIDES.test(name)) body = slidesView(f);
  else if (AUDIO.test(name)) body = h('audio', { controls: true, preload: 'metadata', src: raw });
  else if (VIDEO.test(name)) body = h('video', { controls: true, preload: 'metadata', playsinline: true, src: raw });
  else if (FONT.test(name)) body = fontView(f, raw);
  else if (html && !source) body = h('iframe', { src: raw, sandbox: '', title: name, class: 'htmlview' }); // no script, no site
  else if (table && !source) body = tableView(f.text, name);
  else if (json && !source) body = jsonView(f.text) || h('pre', { class: 'code' }, f.text);
  else if (f.kind === 'text' && f.html && !source) body = links(h('div', { class: 'md', html: f.html }), f);
  else if (f.kind === 'text') body = h('pre', { class: 'code' }, f.text);
  else if (f.kind === 'big') body = h('div', { class: 'empty' }, 'Too large to show here: download it.');
  else body = h('div', { class: 'empty' }, 'Not a text file: download it.');
  const pv = h('div', { class: 'pv' }, tools, f.results && f.results.length ? resultBar(f.results[0]) : null,
    h('div', { class: 'viewer' }, body));
  pv.prepend(fsEdge(pv, tools));
  return pv;
}

// a presentation: no browser shows one, so the hub's computer makes it into PDF pages, shown as a PDF is. The
// first time takes PowerPoint some seconds, said meanwhile; the pages then take the place of that line, as a PDF's
// would be, for Full screen to fit them alike.
const SLIDES = /\.(pptx|ppt|pptm|pps|ppsx|odp)$/i;

function slidesView(f) {
  const url = `/api/files/${encodeURIComponent(sel.node)}/preview?${qs({ root: f.root, path: f.path, v: f.mtime_ns || null })}`;
  const wait = h('div', { class: 'empty' }, "Making the slides into pages on the hub's computer: the first time takes some seconds…");
  api('GET', `${url}&prepare=1`).then((r) => {
    if (!wait.isConnected) return;
    const pages = navigator.pdfViewerEnabled ? h('iframe', { src: url, title: f.name, class: 'pdf' }) : pdfView(f, url);
    // a deck PowerPoint would not open as it was (one saved on a Mac): repaired first, which may lose some of it
    if (r.repaired) wait.replaceWith(h('div', { class: 'muted small' }, 'PowerPoint had to repair this file to show it: something may be missing here. Download it to see it whole.'), pages);
    else wait.replaceWith(pages);
  }, (e) => { wait.textContent = `Not shown: ${e.message}`; });
  return wait;
}

// a file an agent posted as a result (the latest time): who, what, its note, and Comment, which opens your feedback
// to that agent (a result opened from the inbox, to iterate with the agent that made it)
function resultBar(r) {
  const talk = h('div', {});
  const label = () => (r.comments.length ? `Comment (${r.comments.length})` : 'Comment');
  const btn = h('button', { onclick: async () => {
    if (talk.firstChild) { talk.replaceChildren(); btn.textContent = label(); return; }
    talk.replaceChildren(h('div', { class: 'muted small' }, 'Loading…'));
    btn.textContent = 'Close';
    try { // with its thread: the earlier results you commented on, your words, the agent's answers
      talk.replaceChildren(await feedbackFor(r.id, (nr) => { r.comments = nr.comments; }));
      talk.querySelector('textarea')?.focus();
    } catch (e) { talk.replaceChildren(h('div', { class: 'err small' }, e.message)); }
  } }, label());
  return h('div', { class: 'resultbar' },
    h('div', { class: 'line' }, h('span', { class: 'muted small' }, `Result from ${r.agent} · ${since(r.at)}`),
      h('span', { class: 'what' }, r.title), btn),
    r.note ? h('div', { class: 'muted small' }, r.note) : null, talk);
}

// a file on the whole screen (in place of opening a PDF on its own page): the browser's bars hidden too
// where it lets a page do that (not an iPhone: there the page's own bars only), the file's bar hidden until the mouse
// reaches the top edge, or a tap on the handle there (a phone); Esc, or the bar's button, ends it
function fullscreen(pv) {
  if (pv.classList.contains('fs')) { fsOff(pv); return; }
  pv.classList.add('fs');
  pv.querySelector('.fsbtn').textContent = 'Exit full screen';
  pv.fsShow(2500);
  const img = pv.querySelector('.viewer > img'); // an image zooms there, by base's own gestures (zoom.js)
  if (img) pv.zoomOff = zoomable(pv.querySelector('.viewer'), img);
  const el = document.documentElement;
  if (el.requestFullscreen && !document.fullscreenElement) el.requestFullscreen().catch(() => {});
}

function fsOff(pv) {
  if (pv.zoomOff) { pv.zoomOff(); pv.zoomOff = null; }
  pv.classList.remove('fs', 'show');
  const b = pv.querySelector('.fsbtn');
  if (b) b.textContent = 'Full screen';
  if (document.fullscreenElement) document.exitFullscreen().catch(() => {});
}

// leaving the file (another one, another folder, the editor): full screen ends with it
function fsEnd() {
  const pv = document.querySelector('.pv.fs');
  if (pv) fsOff(pv);
}

function fsEdge(pv, bar) {
  const edge = h('div', { class: 'fsedge', title: 'The bar' });
  let over = false; // the mouse on the bar: it stays
  const hide = (ms) => { clearTimeout(pv.fsTimer); pv.fsTimer = setTimeout(() => { if (!over) pv.classList.remove('show'); }, ms); };
  pv.fsShow = (ms) => { pv.classList.add('show'); hide(ms); };
  edge.addEventListener('pointerenter', (ev) => { if (ev.pointerType === 'mouse') pv.fsShow(1500); });
  edge.addEventListener('pointerdown', () => pv.fsShow(5000));
  bar.addEventListener('pointerenter', (ev) => { if (ev.pointerType === 'mouse' && pv.classList.contains('fs')) { over = true; clearTimeout(pv.fsTimer); } });
  bar.addEventListener('pointerleave', (ev) => { if (ev.pointerType === 'mouse' && pv.classList.contains('fs')) { over = false; hide(700); } });
  bar.addEventListener('pointerdown', (ev) => { if (ev.pointerType !== 'mouse' && pv.classList.contains('fs')) pv.fsShow(5000); });
  return edge;
}

// the browser left full screen (its own Esc): the file too
document.addEventListener('fullscreenchange', () => {
  const pv = document.querySelector('.pv.fs');
  if (pv && !document.fullscreenElement) fsOff(pv);
});
// where the browser could not (an iPhone), Esc still ends it
document.addEventListener('keydown', (ev) => {
  const pv = document.querySelector('.pv.fs');
  if (pv && ev.key === 'Escape') { ev.stopPropagation(); fsOff(pv); }
}, true);

// a path in a note (a link, an image), from the note's folder (or the shared folder's top, with a leading /)
function resolve(f, href) {
  const parts = href.startsWith('/') ? [] : f.path.split('/').slice(0, -1);
  for (const p of decodeURIComponent(href.split('#')[0].split('?')[0]).split('/')) {
    if (p === '..') parts.pop(); else if (p && p !== '.') parts.push(p);
  }
  return parts;
}

// a note's relative links ([plan](docs/PLAN.md)) open the file they point to, here; its pictures beside it show,
// read from that computer; a picture from elsewhere is never loaded (it would tell its server the note was read)
function links(el, f) {
  for (const a of el.querySelectorAll('a[href]')) {
    const href = a.getAttribute('href');
    if (/^([a-z][a-z0-9+.-]*:|#|\/\/)/i.test(href)) { a.target = '_blank'; a.rel = 'noopener noreferrer'; continue; }
    a.href = '#' + ['files', sel.node, f.root, ...resolve(f, href)].map(encodeURIComponent).join('/');
  }
  for (const img of el.querySelectorAll('img[src]')) {
    const src = img.getAttribute('src');
    if (/^data:image\//i.test(src)) continue;
    if (/^([a-z][a-z0-9+.-]*:|\/\/)/i.test(src)) {
      img.replaceWith(h('a', { href: src, target: '_blank', rel: 'noopener noreferrer' }, `[image: ${img.alt || src}]`));
      continue;
    }
    img.src = rawUrl(sel.node, f.root, resolve(f, src).join('/'));
    img.loading = 'lazy';
  }
  return el;
}

function openEditor(f) {
  fsEnd();
  root.classList.remove('full'); // as on a file's own page, whichever half it was opened from
  editing = { dirty: false };
  const ta = h('textarea', { class: 'code', spellcheck: f.name.match(/\.(md|txt|tex)$/i) ? 'true' : 'false' }, f.text);
  const msg = h('span', { class: 'note' }, f.isNew ? 'New file' : 'Editing');
  let base = f.mtime_ns;
  const save = async () => {
    msg.textContent = 'Saving…';
    try {
      const r = await api('PUT', `/api/files/${encodeURIComponent(sel.node)}/write`, { root: f.root, path: f.path, text: ta.value, base });
      base = r.mtime_ns;
      editing.dirty = false;
      msg.textContent = `Saved ${new Date().toLocaleTimeString()}`;
      if (f.isNew) { f.isNew = false; }
    } catch (e) {
      msg.textContent = e.code === 'conflict' ? 'Changed on the computer meanwhile: not saved. Copy your text, then reload.' : e.message;
      msg.classList.add('err');
    }
  };
  ta.addEventListener('input', () => { editing.dirty = true; msg.classList.remove('err'); msg.textContent = 'Not saved'; });
  ta.addEventListener('keydown', (e) => {
    if ((e.metaKey || e.ctrlKey) && e.key === 's') { e.preventDefault(); save(); }
    if (e.key === 'Tab' && !e.shiftKey) { e.preventDefault(); ta.setRangeText('\t', ta.selectionStart, ta.selectionEnd, 'end'); }
  });
  const done = () => {
    if (editing.dirty && !confirm('Close without saving?')) return;
    editing = null;
    f.isNew ? here(sel.node, sel.root, f.path.split('/').slice(0, -1).join('/')) : draw();
  };
  root.replaceChildren(bar(roots[sel.node]), h('div', { class: 'bar' }, h('span', { class: 'note', style: 'color:var(--ink)' }, f.name), msg, h('span', { class: 'grow' }),
    h('button', { class: 'primary', onclick: save }, 'Save'), h('button', { onclick: done }, 'Close')),
  h('div', { class: 'editor' }, ta));
  ta.focus();
}

window.addEventListener('beforeunload', (e) => { if (editing && editing.dirty) { e.preventDefault(); e.returnValue = ''; } });
