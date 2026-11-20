// PDFs where the browser can't show one inside a page: Chrome on Android. Mozilla's PDF.js
// (vendor/pdfjs: pdfjs-dist 6.4.299, Apache-2.0, checked against jsDelivr's hashes) draws
// each page on a canvas as it comes near the view, sharp at the screen's density, and lets go of the ones far from it
// (a long PDF would fill a phone's memory); − Fit + zoom by drawing again. Computers keep their browser's own viewer
// (search, text selected), which navigator.pdfViewerEnabled says they have.
import { h } from './ui.js';

let lib = null;
let live = null; // the PDF shown

async function pdfjs() {
  if (!lib) {
    lib = await import('../vendor/pdfjs/pdf.min.mjs');
    lib.GlobalWorkerOptions.workerSrc = new URL('../vendor/pdfjs/pdf.worker.min.mjs', import.meta.url).href;
  }
  return lib;
}

export function stop() {
  if (!live) return;
  const v = live;
  live = null;
  v.stopped = true;
  v.io?.disconnect();
  v.ro?.disconnect();
  v.task?.destroy();
}

export function pdfView(f, url) {
  stop();
  const status = h('span', { class: 'muted small' }, 'Loading…');
  const pages = h('div', { class: 'pages' });
  const v = { stopped: false, zoom: 1, width: 0, slots: [], status, pages };
  live = v;
  const zoomTo = (z) => { v.zoom = Math.min(4, Math.max(0.5, z)); redraw(v); };
  const bar = h('div', { class: 'meshbar' }, status,
    h('button', { title: 'Smaller', onclick: () => zoomTo(v.zoom / 1.25) }, '−'),
    h('button', { title: 'As wide as the space', onclick: () => zoomTo(1) }, 'Fit'),
    h('button', { title: 'Larger', onclick: () => zoomTo(v.zoom * 1.25) }, '+'));
  open(v, url);
  return h('div', { class: 'pdfjs' }, bar, pages);
}

async function open(v, url) {
  try {
    const pdf = await pdfjs();
    if (v.stopped) return;
    v.task = pdf.getDocument({ url });
    v.doc = await v.task.promise;
    if (v.stopped) return;
    const first = (await v.doc.getPage(1)).getViewport({ scale: 1 });
    v.ratio = first.height / first.width;
    v.status.textContent = `${v.doc.numPages} page${v.doc.numPages > 1 ? 's' : ''}`;
    for (let n = 1; n <= v.doc.numPages; n++) {
      const slot = h('div', { class: 'page' });
      slot.dataset.n = String(n);
      v.slots.push(slot);
    }
    v.pages.replaceChildren(...v.slots);
    v.io = new IntersectionObserver((es) => {
      for (const e of es) {
        if (e.isIntersecting) draw(v, e.target);
        else if (e.target.drawn) free(e.target);
      }
    }, { rootMargin: '800px 0px' });
    // drawn once its width is known, and again when it changes (a phone turned, the window resized)
    v.ro = new ResizeObserver(() => {
      const w = v.pages.clientWidth;
      if (w && Math.abs(w - v.width) > 4) { v.width = w; redraw(v); }
    });
    v.ro.observe(v.pages);
  } catch (e) {
    if (!v.stopped) v.status.textContent = `Could not read this PDF: ${e.message || e}`;
  }
}

const widthOf = (v) => Math.floor(v.width * v.zoom);

function redraw(v) {
  if (v.stopped || !v.io || !v.width) return;
  const w = widthOf(v);
  for (const slot of v.slots) {
    slot.style.width = `${w}px`;
    slot.style.height = `${Math.round(w * (slot.ratio || v.ratio))}px`;
    v.io.unobserve(slot);
    v.io.observe(slot); // drawn again as each comes near the view
  }
}

async function draw(v, slot) {
  const w = widthOf(v);
  if (v.stopped || !w || slot.drawn === w || slot.busy) return;
  slot.busy = true;
  try {
    const page = await v.doc.getPage(Number(slot.dataset.n));
    const base = page.getViewport({ scale: 1 });
    const dpr = Math.min(window.devicePixelRatio || 1, 3);
    const vp = page.getViewport({ scale: (w / base.width) * dpr });
    const canvas = h('canvas', {});
    canvas.width = Math.floor(vp.width);
    canvas.height = Math.floor(vp.height);
    await page.render({ canvas, viewport: vp }).promise;
    if (v.stopped) return;
    slot.ratio = base.height / base.width;
    slot.style.height = `${Math.round(w * slot.ratio)}px`;
    slot.replaceChildren(canvas);
    slot.drawn = w;
  } catch (e) {
    if (!v.stopped) slot.replaceChildren(h('div', { class: 'muted small' }, `Page ${slot.dataset.n}: ${e.message || e}`));
  } finally {
    slot.busy = false;
  }
  if (!v.stopped && widthOf(v) !== w) draw(v, slot); // zoomed meanwhile
}

function free(slot) {
  slot.replaceChildren();
  slot.drawn = 0;
}
