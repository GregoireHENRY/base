// Files' viewers beyond text, images and PDFs: FITS images (stretched, the value under the pointer, the header),
// tables (CSV, TSV), JSON as a tree, fonts as a sample. The 3D meshes are in mesh.js.
import { h } from './ui.js';

export const FITS = /\.(fits?|fts)$/i;
export const TABLE = /\.(csv|tsv)$/i;
export const JSONX = /\.(json|geojson)$/i;
export const AUDIO = /\.(mp3|wav|ogg|oga|flac|m4a|aac|opus)$/i;
export const VIDEO = /\.(mp4|webm|mov|m4v|ogv)$/i;
export const HTML = /\.html?$/i;
export const FONT = /\.(ttf|otf|woff2?)$/i;

// FITS: the primary image (or the first IMAGE extension), first plane, row 1 at the bottom as FITS has it
export function fitsView(f, url) {
  const box = h('div', { class: 'fits' }, h('div', { class: 'muted small' }, 'Loading…'));
  (async () => {
    const r = await fetch(url, { credentials: 'same-origin' });
    if (!r.ok) throw new Error(`could not bring the file (${r.status})`);
    const img = readFits(await r.arrayBuffer());
    const canvas = h('canvas', { width: img.w, height: img.h });
    const readout = h('span', { class: 'muted small mono' }, '');
    let stretch = 'pct';
    const paint = () => {
      const [lo, hi] = limits(img.data, stretch);
      const out = canvas.getContext('2d').createImageData(img.w, img.h);
      const span = hi - lo || 1;
      const logk = Math.log1p(1000);
      for (let y = 0; y < img.h; y++) {
        for (let x = 0; x < img.w; x++) {
          const v = img.data[y * img.w + x];
          const o = ((img.h - 1 - y) * img.w + x) * 4;
          if (!Number.isFinite(v)) { out.data[o + 3] = 0; continue; }
          let t = Math.min(1, Math.max(0, (v - lo) / span));
          if (stretch === 'log') t = Math.log1p(1000 * t) / logk;
          const g = Math.round(t * 255);
          out.data[o] = g; out.data[o + 1] = g; out.data[o + 2] = g; out.data[o + 3] = 255;
        }
      }
      canvas.getContext('2d').putImageData(out, 0, 0);
    };
    canvas.addEventListener('pointermove', (e) => {
      const r2 = canvas.getBoundingClientRect();
      const x = Math.floor(((e.clientX - r2.left) / r2.width) * img.w);
      const yTop = Math.floor(((e.clientY - r2.top) / r2.height) * img.h);
      const y = img.h - 1 - yTop;
      if (x < 0 || y < 0 || x >= img.w || y >= img.h) return;
      readout.textContent = `x ${x + 1}  y ${y + 1}  value ${Number(img.data[y * img.w + x].toPrecision(7))}`;
    });
    const buttons = [['pct', 'Linear 0.5–99.5%'], ['minmax', 'Min–max'], ['log', 'Log']].map(([k, label]) => {
      const b = h('button', { class: k === stretch ? 'on' : '' }, label);
      b.addEventListener('click', () => {
        stretch = k;
        for (const o of buttons) o.classList.toggle('on', o === b);
        paint();
      });
      return b;
    });
    const cards = h('details', { class: 'fitshead' }, h('summary', {}, `Header (${img.cards.length} cards)`),
      h('table', { class: 'csv' }, ...img.cards.map(([k, val, c]) => h('tr', {}, h('td', { class: 'mono' }, k), h('td', { class: 'mono' }, val), h('td', { class: 'muted' }, c)))));
    box.replaceChildren(
      h('div', { class: 'meshbar' }, h('span', { class: 'muted small' }, `${img.w} × ${img.h}${img.planes > 1 ? ` (plane 1 of ${img.planes})` : ''} · BITPIX ${img.bitpix}`),
        h('span', { class: 'seg' }, ...buttons), readout),
      canvas, cards);
    paint();
  })().catch((e) => box.replaceChildren(h('div', { class: 'err' }, e.message)));
  return box;
}

function readFits(buf) {
  const dv = new DataView(buf);
  const text = (o, n) => String.fromCharCode(...new Uint8Array(buf, o, n));
  let off = 0;
  for (let hdu = 0; hdu < 8 && off + 2880 <= buf.byteLength; hdu++) {
    const cards = [];
    const kv = {};
    let end = false;
    while (!end && off + 2880 <= buf.byteLength) {
      for (let i = 0; i < 36; i++) {
        const card = text(off + i * 80, 80);
        const key = card.slice(0, 8).trim();
        if (key === 'END') { end = true; break; }
        if (!key) continue;
        let val = '', comment = '';
        if (card.slice(8, 10) === '= ') {
          const rest = card.slice(10);
          const m = rest.match(/^\s*('(?:[^']|'')*')\s*(?:\/(.*))?$/) || rest.match(/^\s*([^/]*?)\s*(?:\/(.*))?$/);
          val = (m ? m[1] : rest).trim();
          comment = m && m[2] ? m[2].trim() : '';
          kv[key] = val.startsWith("'") ? val.slice(1, -1).replace(/''/g, "'").trim() : val;
        } else comment = card.slice(8).trim();
        cards.push([key, val, comment]);
      }
      off += 2880;
    }
    const bitpix = Number(kv.BITPIX), naxis = Number(kv.NAXIS || 0);
    const dims = Array.from({ length: naxis }, (_, i) => Number(kv[`NAXIS${i + 1}`]));
    const count = naxis ? dims.reduce((a, b) => a * b, 1) : 0;
    const bytes = (Math.abs(bitpix) / 8) * (Number(kv.GCOUNT) || 1) * ((Number(kv.PCOUNT) || 0) + count);
    const isImage = naxis >= 2 && (hdu === 0 || kv.XTENSION === 'IMAGE');
    if (isImage) {
      const w = dims[0], ht = dims[1];
      const n = w * ht;
      const data = new Float64Array(n);
      const scale = Number(kv.BSCALE || 1), zero = Number(kv.BZERO || 0);
      const blank = kv.BLANK != null ? Number(kv.BLANK) : null;
      const get = { 8: (i) => dv.getUint8(off + i), 16: (i) => dv.getInt16(off + i * 2), 32: (i) => dv.getInt32(off + i * 4),
        64: (i) => Number(dv.getBigInt64(off + i * 8)), '-32': (i) => dv.getFloat32(off + i * 4), '-64': (i) => dv.getFloat64(off + i * 8) }[bitpix];
      if (!get) throw new Error(`BITPIX ${bitpix} is not a FITS image type`);
      if (off + (Math.abs(bitpix) / 8) * n > buf.byteLength) throw new Error('the file is shorter than its header says');
      for (let i = 0; i < n; i++) {
        const raw = get(i);
        data[i] = blank != null && bitpix > 0 && raw === blank ? NaN : raw * scale + zero;
      }
      return { w, h: ht, planes: dims.slice(2).reduce((a, b) => a * b, 1), bitpix, data, cards };
    }
    off += Math.ceil(bytes / 2880) * 2880;
  }
  throw new Error('no image in this FITS file');
}

function limits(data, how) {
  const sample = [];
  const step = Math.max(1, Math.floor(data.length / 200000));
  for (let i = 0; i < data.length; i += step) if (Number.isFinite(data[i])) sample.push(data[i]);
  if (!sample.length) return [0, 1];
  sample.sort((a, b) => a - b);
  if (how === 'minmax' || how === 'log') return [sample[0], sample[sample.length - 1]];
  const at = (q) => sample[Math.min(sample.length - 1, Math.floor(q * sample.length))];
  return [at(0.005), at(0.995)];
}

// tables: the first 2000 rows, the first one as the header
export function tableView(text, name) {
  const sep = /\.tsv$/i.test(name) ? '\t' : guessSep(text);
  const rows = parseCsv(text, sep, 2001);
  if (!rows.length) return h('div', { class: 'empty' }, 'Empty.');
  const [head, ...body] = rows;
  const total = text.split('\n').filter((l) => l.trim()).length - 1; // close enough for the note
  return h('div', {},
    h('div', { class: 'muted small' }, `${head.length} columns${body.length >= 2000 ? `, the first 2000 of about ${total} rows` : `, ${body.length} rows`}`),
    h('div', { class: 'tablebox' }, h('table', { class: 'csv' },
      h('thead', {}, h('tr', {}, ...head.map((c) => h('th', {}, c)))),
      h('tbody', {}, ...body.map((r) => h('tr', {}, ...r.map((c) => h('td', { class: /^-?[\d.]+(e[-+]?\d+)?$/i.test(c) ? 'n' : '' }, c))))))));
}

function guessSep(text) {
  const nl = text.indexOf('\n');
  const line = text.slice(0, nl < 0 ? 2000 : nl);
  const n = (c) => line.split(c).length;
  return [',', ';', '\t'].reduce((a, b) => (n(b) > n(a) ? b : a), ',');
}

function parseCsv(text, sep, most) {
  const rows = [];
  let row = [], cell = '', quoted = false;
  for (let i = 0; i < text.length && rows.length < most; i++) {
    const c = text[i];
    if (quoted) {
      if (c === '"') { if (text[i + 1] === '"') { cell += '"'; i++; } else quoted = false; } else cell += c;
    } else if (c === '"' && cell === '') quoted = true;
    else if (c === sep) { row.push(cell); cell = ''; }
    else if (c === '\n' || c === '\r') {
      if (c === '\r' && text[i + 1] === '\n') i++;
      row.push(cell); cell = '';
      if (row.length > 1 || row[0] !== '') rows.push(row);
      row = [];
    } else cell += c;
  }
  if (cell !== '' || row.length) { row.push(cell); rows.push(row); }
  return rows;
}

// JSON as a tree: the first level open, the rest unfolded on demand (a big file never builds all its nodes)
export function jsonView(text) {
  let v;
  try { v = JSON.parse(text); } catch (e) { return null; }
  return h('div', { class: 'json' }, node(null, v, 0));
}

function node(key, v, depth) {
  const label = key == null ? null : h('span', { class: 'jk' }, `${key}: `);
  if (v === null || typeof v !== 'object') return h('div', { class: 'jl' }, label, h('span', { class: `jv ${v === null ? 'null' : typeof v}` }, JSON.stringify(v)));
  const entries = Array.isArray(v) ? v.map((x, i) => [i, x]) : Object.entries(v);
  const d = h('details', { class: 'jn' }, h('summary', {}, label, h('span', { class: 'muted' }, Array.isArray(v) ? `[${entries.length}]` : `{${entries.length}}`)));
  let filled = false;
  const fill = () => {
    if (filled) return;
    filled = true;
    d.append(h('div', { class: 'jc' }, ...entries.slice(0, 1000).map(([k, x]) => node(k, x, depth + 1)),
      entries.length > 1000 ? h('div', { class: 'muted small' }, `… and ${entries.length - 1000} more`) : null));
  };
  d.addEventListener('toggle', () => { if (d.open) fill(); });
  if (depth === 0) { d.open = true; fill(); }
  return d;
}

// a font: its name and a sample in a few sizes
let fonts = 0;
export function fontView(f, url) {
  const family = `base-font-${++fonts}`;
  const box = h('div', { class: 'fontview' }, h('div', { class: 'muted small' }, 'Loading the font…'));
  const face = new FontFace(family, `url("${url}")`);
  face.load().then(() => {
    document.fonts.add(face);
    const sample = (px, text) => { const el = h('div', { class: 'sample' }, text); el.style.fontFamily = `"${family}"`; el.style.fontSize = `${px}px`; return el; };
    box.replaceChildren(h('div', { class: 'muted small' }, f.name),
      sample(40, 'The quick brown fox jumps over the lazy dog'), sample(24, 'ABCDEFGHIJKLMNOPQRSTUVWXYZ abcdefghijklmnopqrstuvwxyz'),
      sample(18, '0123456789 !?&@#%() àéèçôñü ß Æ Ø'), sample(13, 'Pack my box with five dozen liquor jugs.'));
  }).catch(() => box.replaceChildren(h('div', { class: 'err' }, 'This browser could not read the font.')));
  return box;
}
