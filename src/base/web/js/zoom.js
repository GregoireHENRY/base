// An image on the whole screen, zoomed by base itself (on a phone, full screen, it would not zoom).
// The page's own zoom cannot do it: Chrome locks it in full screen, and the Android app's web view has none. Two
// fingers pinch it, one drags it once zoomed, a double tap zooms in where it is (or back out); on a computer, the
// wheel zooms where the mouse is, a drag pans, a double click toggles.

const MAX = 8;

// box: the area that takes the gestures; el: what is zoomed. Returns what undoes it all.
export function zoomable(box, el) {
  let s = 1;
  let tx = 0;
  let ty = 0;
  const down = new Map(); // pointer id -> where it is
  let start = null; // the gesture's start: { s, tx, ty, mid, dist, at }
  let lastTap = null;
  box.classList.add('zoomable');
  el.style.transformOrigin = '0 0';
  const draggable = el.draggable;
  el.draggable = false; // a mouse drag pans it, not the browser's drag and drop

  const apply = () => {
    if (s <= 1.01) { s = 1; tx = 0; ty = 0; }
    el.style.transform = s === 1 ? '' : `translate(${tx}px, ${ty}px) scale(${s})`;
  };
  // where the element sits unzoomed, on the screen
  const base = () => {
    const r = el.getBoundingClientRect();
    return { x: r.left - tx, y: r.top - ty };
  };
  // to scale k, the point p of the screen staying where it is
  const zoomAt = (k, p) => {
    const b = base();
    const u = { x: (p.x - b.x - tx) / s, y: (p.y - b.y - ty) / s };
    s = Math.min(MAX, Math.max(1, k));
    tx = p.x - b.x - u.x * s;
    ty = p.y - b.y - u.y * s;
    apply();
  };
  const two = () => {
    const [a, b] = [...down.values()];
    return { mid: { x: (a.x + b.x) / 2, y: (a.y + b.y) / 2 }, dist: Math.hypot(a.x - b.x, a.y - b.y) || 1 };
  };

  const onDown = (e) => {
    try { box.setPointerCapture(e.pointerId); } catch (x) { /* a pointer already gone: the gesture goes on */ }
    down.set(e.pointerId, { x: e.clientX, y: e.clientY });
    start = down.size === 2 ? { s, tx, ty, ...two() } : { s, tx, ty, p: { x: e.clientX, y: e.clientY }, at: Date.now() };
  };
  const onMove = (e) => {
    if (!down.has(e.pointerId)) return;
    down.set(e.pointerId, { x: e.clientX, y: e.clientY });
    if (down.size === 2 && start && start.dist) { // a pinch: the point between the fingers follows them
      const now = two();
      const b = base();
      const u = { x: (start.mid.x - b.x - start.tx) / start.s, y: (start.mid.y - b.y - start.ty) / start.s };
      s = Math.min(MAX, Math.max(1, start.s * now.dist / start.dist));
      tx = now.mid.x - b.x - u.x * s;
      ty = now.mid.y - b.y - u.y * s;
      apply();
    } else if (down.size === 1 && start && start.p && s > 1) { // a drag, once zoomed
      tx = start.tx + e.clientX - start.p.x;
      ty = start.ty + e.clientY - start.p.y;
      apply();
    }
  };
  const onUp = (e) => {
    if (!down.has(e.pointerId)) return;
    const p = { x: e.clientX, y: e.clientY };
    const tap = down.size === 1 && start && start.p && Math.hypot(p.x - start.p.x, p.y - start.p.y) < 10
      && Date.now() - start.at < 350;
    down.delete(e.pointerId);
    if (down.size === 1) { // one finger left after a pinch: it drags from here
      const [q] = down.values();
      start = { s, tx, ty, p: q, at: 0 };
      return;
    }
    start = null;
    if (!tap) return;
    if (lastTap && Date.now() - lastTap.at < 320 && Math.hypot(p.x - lastTap.x, p.y - lastTap.y) < 30) {
      if (s > 1) { s = 1; apply(); } else zoomAt(2.5, p);
      lastTap = null;
    } else lastTap = { ...p, at: Date.now() };
  };
  const onWheel = (e) => {
    e.preventDefault();
    zoomAt(s * Math.exp(-e.deltaY * 0.0015), { x: e.clientX, y: e.clientY });
  };

  box.addEventListener('pointerdown', onDown);
  box.addEventListener('pointermove', onMove);
  box.addEventListener('pointerup', onUp);
  box.addEventListener('pointercancel', onUp);
  box.addEventListener('wheel', onWheel, { passive: false });
  return () => {
    box.removeEventListener('pointerdown', onDown);
    box.removeEventListener('pointermove', onMove);
    box.removeEventListener('pointerup', onUp);
    box.removeEventListener('pointercancel', onUp);
    box.removeEventListener('wheel', onWheel);
    box.classList.remove('zoomable');
    el.style.transform = '';
    el.style.transformOrigin = '';
    el.draggable = draggable;
  };
}
