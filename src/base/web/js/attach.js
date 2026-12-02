// Files that go with a message to an agent, in its chat's reply box or a result's feedback (a PDF, not only
// images): picked, pasted, or dropped on the box. Each goes at once to the computer the agent runs on, and the
// message names it by its path there (@path), which Claude Code opens: an image made smaller (shrink), anything else
// (a PDF, a deck, a table) as it is, under its own name, in pieces, a request to the hub being at most 16 MB.
import { h, api, shrink, base64, size, toast, state } from './ui.js';

const IMAGE = /^image\/(png|jpeg|gif|webp)$/; // what a computer keeps as an image; another (an SVG...) goes as a file
const PIECE = 6 * 1024 * 1024; // 8 MB once in base64
const MOST = 64 * 1024 * 1024; // as a computer takes it (ATTACH_MAX, node/client.py)
const AT_ONCE = 10;

// whether the computer takes any file: an older base takes images only
function takesFiles(node) {
  const n = ((state.overview && state.overview.nodes) || []).find((x) => x.name === node);
  return !!(n && (n.features || []).includes('sessions.attach'));
}

// files into a message's list ([{ name, size, image, url: an image's picture, path once on the computer, done: 0..1 }]),
// each sent to the computer; draw() after each change
export async function attach(node, files, list, draw) {
  for (const f of files.slice(0, AT_ONCE)) {
    const image = IMAGE.test(f.type);
    if (!image && !takesFiles(node)) { toast(`${node} runs an older base: it takes images only until it is updated`, 6000); continue; }
    if (!image && f.size > MOST) { toast(`${f.name}: larger than ${MOST / 2 ** 20} MB, not sent`, 6000); continue; }
    const it = { name: f.name || 'file', size: f.size, image, url: image ? URL.createObjectURL(f) : null, path: null, done: 0 };
    list.push(it);
    draw();
    try {
      it.path = image ? (await api('POST', `/api/agents/${encodeURIComponent(node)}/image`, { data: await shrink(f) })).path
        : await send(node, f, it, draw);
    } catch (e) {
      drop(list, it);
      toast(e.code === 'unknown' ? `${node} runs an older base: it cannot take this yet` : `${it.name}: ${e.message}`, 6000);
    }
    draw();
  }
  if (files.length > AT_ONCE) toast(`${AT_ONCE} files at a time: the others were left out`, 5000);
}

// a file that is no image, piece by piece; its path on the computer
async function send(node, f, it, draw) {
  let part = '';
  for (let offset = 0; ;) {
    const piece = f.slice(offset, offset + PIECE);
    const last = offset + piece.size >= f.size;
    const r = await api('POST', `/api/agents/${encodeURIComponent(node)}/attach`,
      { name: f.name, data: await base64(piece), offset, last, part });
    if (last) return r.path;
    offset += piece.size;
    part = r.part;
    it.done = offset / f.size;
    draw();
  }
}

export function drop(list, it) {
  const i = list.indexOf(it);
  if (i >= 0) list.splice(i, 1);
  if (it.url) URL.revokeObjectURL(it.url);
}

// the message's files, above its box: an image's picture, a file's name and size; greyed until it is on the computer
export function chips(list, draw) {
  if (!list.length) return null;
  return h('div', { class: 'thumbs' }, ...list.map((it) => h('span', {
    class: `thumb${it.path ? '' : ' up'}${it.image ? '' : ' file'}`,
    title: it.path ? it.name : `${it.name}: on its way to the computer…`,
  },
  it.image ? h('img', { src: it.url, alt: it.name })
    : h('span', { class: 'fname' }, h('span', { class: 'n' }, it.name),
      h('small', {}, it.path ? size(it.size) : `${size(it.size)} · ${Math.round(it.done * 100)}%`)),
  h('button', { class: 'x', title: 'Take it out', onclick: () => { drop(list, it); draw(); } }, '×'))));
}

// the files pasted in a box (a screenshot, a file copied), its text pasted as it is
export function pasted(e) {
  const files = [...(e.clipboardData?.files || [])];
  if (files.length) e.preventDefault();
  return files;
}

const dragsFiles = (e) => [...(e.dataTransfer?.types || [])].includes('Files');

// Files dragged over el (a chat, a result's feedback) go to its message: it says so while they are over it
// (.dropping), and takes them when dropped (onFiles), if it can (can(), else they are refused as anywhere else).
// Its highlight ends a moment after the drag stops coming over it (dragover comes every 350 ms at most while it is
// over): not on each dragleave, which also comes from moving between its children, nor counting them, as a chat
// drawn again under the pointer loses some.
export function dropZone(el, onFiles, can = () => true) {
  let timer = null;
  const off = () => { clearTimeout(timer); el.classList.remove('dropping'); };
  el.addEventListener('dragover', (e) => {
    if (!dragsFiles(e) || !can()) return;
    e.preventDefault();
    e.dataTransfer.dropEffect = 'copy';
    el.classList.add('dropping');
    clearTimeout(timer);
    timer = setTimeout(off, 700);
  });
  el.addEventListener('dragleave', (e) => { if (e.relatedTarget && !el.contains(e.relatedTarget)) off(); });
  el.addEventListener('drop', (e) => {
    if (!dragsFiles(e) || !can()) return;
    e.preventDefault();
    off();
    const files = [...e.dataTransfer.files];
    if (files.length) onFiles(files);
  });
}

// A file dropped where nothing takes it would open in place of base, the page lost: refused anywhere else
addEventListener('dragover', (e) => {
  if (!dragsFiles(e) || e.defaultPrevented) return;
  e.preventDefault();
  e.dataTransfer.dropEffect = 'none';
});
addEventListener('drop', (e) => { if (dragsFiles(e) && !e.defaultPrevented) e.preventDefault(); });
