// The 3D viewer of Files: OBJ, STL, PLY and GLB meshes, read by a worker (meshparse.js) and drawn with WebGL2.
// Turned with a finger or the mouse (drag), zoomed (pinch, wheel), moved (two fingers, right drag), reset (double
// click). A mesh lit from the eye, both faces, smooth or flat; GLB with its colours and textures.
import { h, size } from './ui.js';

export const MESH = /\.(obj|stl|ply|glb)$/i;
const BIG = 60 * 1024 * 1024; // larger: loaded on demand (a phone, a slow line)
let live = null; // the one viewer shown: stopped when another opens or Files closes

export function stop() {
  if (!live) return;
  const v = live;
  live = null;
  v.stopped = true;
  v.worker?.terminate();
  v.ro?.disconnect();
  cancelAnimationFrame(v.raf);
  v.gl?.getExtension('WEBGL_lose_context')?.loseContext();
}

export function meshView(f, url) {
  stop();
  const canvas = h('canvas', { class: 'gl' });
  const status = h('span', { class: 'muted small' }, 'Loading…');
  const v = { canvas, status, stopped: false, up: upOf(f.name), flat: false };
  live = v;
  const bar = h('div', { class: 'meshbar' }, status);
  v.bar = bar;
  const box = h('div', { class: 'mesh' }, canvas, bar);
  if (f.size > BIG) {
    status.replaceChildren(`${size(f.size)} to bring and draw: `, h('button', { onclick: () => load(v, f, url) }, 'Show it'));
  } else load(v, f, url);
  return box;
}

function upOf(name) {
  const ext = name.toLowerCase().split('.').pop();
  try { return localStorage.getItem(`base-mesh-up:${ext}`) || (ext === 'stl' || ext === 'ply' ? 'z' : 'y'); } catch (e) { return 'y'; }
}

async function load(v, f, url) {
  try {
    const r = await fetch(url, { credentials: 'same-origin' });
    if (!r.ok) throw new Error(`could not bring the file (${r.status})`);
    const total = Number(r.headers.get('Content-Length')) || f.size;
    const reader = r.body.getReader();
    const parts = [];
    let got = 0;
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      if (v.stopped) { reader.cancel(); return; }
      parts.push(value);
      got += value.length;
      v.status.textContent = `Bringing it: ${Math.round((100 * got) / total)}% of ${size(total)}`;
    }
    const buf = new Uint8Array(got);
    let o = 0;
    for (const p of parts) { buf.set(p, o); o += p.length; }
    v.status.textContent = 'Reading the mesh…';
    const worker = new Worker(new URL('./meshparse.js', import.meta.url));
    v.worker = worker;
    worker.onmessage = (e) => {
      worker.terminate();
      v.worker = null;
      if (v.stopped) return;
      if (e.data.error) v.status.textContent = e.data.error;
      else show(v, e.data.mesh, f);
    };
    worker.onerror = (e) => { v.status.textContent = `Could not read it: ${e.message || 'the reader failed'}`; };
    worker.postMessage({ name: f.name, buffer: buf.buffer }, [buf.buffer]);
  } catch (e) {
    v.status.textContent = e.message;
  }
}

const VS = `#version 300 es
layout(location=0) in vec3 aPos;
layout(location=1) in vec3 aNormal;
layout(location=2) in vec2 aUv;
layout(location=3) in vec3 aColor;
uniform mat4 uProj, uView;
uniform float uPoint;
out vec3 vPos; out vec3 vNormal; out vec2 vUv; out vec3 vColor;
void main() {
  vec4 p = uView * vec4(aPos, 1.0);
  vPos = p.xyz; vNormal = mat3(uView) * aNormal; vUv = aUv; vColor = aColor;
  gl_Position = uProj * p;
  gl_PointSize = uPoint;
}`;

const FS = `#version 300 es
precision highp float;
in vec3 vPos; in vec3 vNormal; in vec2 vUv; in vec3 vColor;
uniform vec4 uBase; uniform sampler2D uTex;
uniform bool uTextured, uSmooth, uUnlit; uniform float uCutoff;
out vec4 color;
void main() {
  vec4 c = uBase * vec4(vColor, 1.0);
  if (uTextured) c *= texture(uTex, vUv);
  if (c.a < uCutoff) discard;
  if (uUnlit) { color = vec4(c.rgb, 1.0); return; }
  vec3 n = uSmooth ? normalize(vNormal) : normalize(cross(dFdx(vPos), dFdy(vPos)));
  vec3 eye = normalize(-vPos);
  if (dot(n, eye) < 0.0) n = -n; // both faces lit: meshes are not always closed, nor wound one way
  float head = dot(n, eye); // from the eye: nothing is ever in the dark
  float key = max(dot(n, normalize(vec3(-0.45, 0.65, 0.6))), 0.0); // from the upper left: the relief shows
  color = vec4(c.rgb * (0.1 + 0.45 * head + 0.55 * key), 1.0);
}`;

function show(v, mesh, f) {
  const gl = v.canvas.getContext('webgl2', { antialias: true });
  if (!gl) { v.status.textContent = 'This browser cannot draw 3D (no WebGL2).'; return; }
  v.gl = gl;
  const prog = program(gl);
  const u = (n) => gl.getUniformLocation(prog, n);
  const U = { proj: u('uProj'), view: u('uView'), point: u('uPoint'), base: u('uBase'), tex: u('uTex'), textured: u('uTextured'), smooth: u('uSmooth'), unlit: u('uUnlit'), cutoff: u('uCutoff') };
  const textures = mesh.images.map(() => null);
  mesh.images.forEach((im, i) => {
    createImageBitmap(new Blob([im.bytes], { type: im.mime })).then((bmp) => {
      if (v.stopped) return;
      const t = gl.createTexture();
      gl.bindTexture(gl.TEXTURE_2D, t);
      gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA, gl.UNSIGNED_BYTE, bmp);
      gl.generateMipmap(gl.TEXTURE_2D);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR_MIPMAP_LINEAR);
      textures[i] = t;
      draw();
    }).catch(() => {});
  });
  const parts = mesh.parts.map((p) => {
    const vao = gl.createVertexArray();
    gl.bindVertexArray(vao);
    const attr = (loc, data, n, fallback) => {
      if (!data) { gl.disableVertexAttribArray(loc); gl.vertexAttrib4f(loc, ...fallback); return; }
      gl.bindBuffer(gl.ARRAY_BUFFER, gl.createBuffer());
      gl.bufferData(gl.ARRAY_BUFFER, data, gl.STATIC_DRAW);
      gl.enableVertexAttribArray(loc);
      gl.vertexAttribPointer(loc, n, gl.FLOAT, false, 0, 0);
    };
    attr(0, p.position, 3);
    attr(1, p.normal, 3, [0, 0, 1, 0]);
    attr(2, p.uv, 2, [0, 0, 0, 0]);
    attr(3, p.color, 3, [1, 1, 1, 1]);
    if (p.index) {
      gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER, gl.createBuffer());
      gl.bufferData(gl.ELEMENT_ARRAY_BUFFER, p.index, gl.STATIC_DRAW);
    }
    gl.bindVertexArray(null);
    return { vao, count: p.index ? p.index.length : p.position.length / 3, indexed: !!p.index, normals: !!p.normal, points: !!p.points,
      base: p.base, texture: p.texture ?? null, cutoff: p.cutoff ?? -1, unlit: !!p.unlit, uv: !!p.uv };
  });

  const b = mesh.box;
  const center = [(b[0] + b[3]) / 2, (b[1] + b[4]) / 2, (b[2] + b[5]) / 2];
  const radius = Math.max(1e-9, Math.hypot(b[3] - b[0], b[4] - b[1], b[5] - b[2]) / 2);
  const cam = {};
  const reset = () => Object.assign(cam, { yaw: 0.6, pitch: 0.35, dist: radius * 2.8, target: [...center] });
  reset();

  const eyeOf = () => {
    const cp = Math.cos(cam.pitch), sp = Math.sin(cam.pitch), cy = Math.cos(cam.yaw), sy = Math.sin(cam.yaw);
    const d = v.up === 'z' ? [cp * cy, cp * sy, sp] : [cp * sy, sp, cp * cy];
    return [cam.target[0] + d[0] * cam.dist, cam.target[1] + d[1] * cam.dist, cam.target[2] + d[2] * cam.dist];
  };

  function draw() {
    if (v.stopped || v.raf) return;
    v.raf = requestAnimationFrame(() => {
      v.raf = 0;
      const w = v.canvas.width, ht = v.canvas.height;
      gl.viewport(0, 0, w, ht);
      const dark = getComputedStyle(document.documentElement).colorScheme !== 'light';
      gl.clearColor(...(dark ? [0.094, 0.098, 0.11, 1] : [1, 1, 1, 1]));
      gl.clear(gl.COLOR_BUFFER_BIT | gl.DEPTH_BUFFER_BIT);
      gl.enable(gl.DEPTH_TEST);
      gl.useProgram(prog);
      const near = Math.max(cam.dist - radius * 1.5, cam.dist * 0.002, radius * 1e-4);
      gl.uniformMatrix4fv(U.proj, false, perspective(0.8, w / Math.max(1, ht), near, cam.dist + radius * 3));
      gl.uniformMatrix4fv(U.view, false, lookAt(eyeOf(), cam.target, v.up === 'z' ? [0, 0, 1] : [0, 1, 0]));
      gl.uniform1f(U.point, Math.max(1.5, devicePixelRatio * 1.5));
      for (const p of parts) {
        const tex = p.texture != null && p.uv ? textures[p.texture] : null;
        gl.uniform4fv(U.base, p.base);
        gl.uniform1i(U.textured, tex ? 1 : 0);
        if (tex) { gl.activeTexture(gl.TEXTURE0); gl.bindTexture(gl.TEXTURE_2D, tex); gl.uniform1i(U.tex, 0); }
        gl.uniform1i(U.smooth, p.normals && !v.flat ? 1 : 0);
        gl.uniform1i(U.unlit, p.unlit || p.points ? 1 : 0);
        gl.uniform1f(U.cutoff, p.cutoff);
        gl.bindVertexArray(p.vao);
        if (p.points) gl.drawArrays(gl.POINTS, 0, p.count);
        else if (p.indexed) gl.drawElements(gl.TRIANGLES, p.count, gl.UNSIGNED_INT, 0);
        else gl.drawArrays(gl.TRIANGLES, 0, p.count);
      }
      gl.bindVertexArray(null);
    });
  }

  // the canvas at the screen's resolution
  v.ro = new ResizeObserver(() => {
    const r = v.canvas.getBoundingClientRect();
    v.canvas.width = Math.max(1, Math.round(r.width * devicePixelRatio));
    v.canvas.height = Math.max(1, Math.round(r.height * devicePixelRatio));
    draw();
  });
  v.ro.observe(v.canvas);

  // turning, zooming, moving: one pointer turns (or moves, with the right button or Shift), two pinch and move
  const pointers = new Map();
  let pinch = null;
  const pan = (dx, dy) => {
    const e = eyeOf();
    const f3 = norm(sub(cam.target, e));
    const right = norm(cross(f3, v.up === 'z' ? [0, 0, 1] : [0, 1, 0]));
    const up = cross(right, f3);
    const k = (cam.dist * 1.1) / Math.max(1, v.canvas.clientHeight);
    for (let i = 0; i < 3; i++) cam.target[i] += (-right[i] * dx + up[i] * dy) * k;
  };
  v.canvas.addEventListener('contextmenu', (e) => e.preventDefault());
  v.canvas.addEventListener('pointerdown', (e) => {
    v.canvas.setPointerCapture(e.pointerId);
    pointers.set(e.pointerId, { x: e.clientX, y: e.clientY, pan: e.button === 2 || e.button === 1 || e.shiftKey });
    pinch = null;
  });
  v.canvas.addEventListener('pointermove', (e) => {
    const p = pointers.get(e.pointerId);
    if (!p) return;
    const dx = e.clientX - p.x, dy = e.clientY - p.y;
    p.x = e.clientX; p.y = e.clientY;
    if (pointers.size === 1) {
      if (p.pan) pan(dx, dy);
      else {
        cam.yaw -= dx * 0.008;
        cam.pitch = Math.max(-1.55, Math.min(1.55, cam.pitch + dy * 0.008));
      }
    } else if (pointers.size === 2) {
      const [a, c] = [...pointers.values()];
      const d = Math.hypot(a.x - c.x, a.y - c.y), mx = (a.x + c.x) / 2, my = (a.y + c.y) / 2;
      if (pinch) {
        cam.dist = Math.max(radius * 0.01, Math.min(radius * 50, cam.dist * (pinch.d / Math.max(1, d))));
        pan(mx - pinch.mx, my - pinch.my);
      }
      pinch = { d, mx, my };
    }
    draw();
  });
  const up = (e) => { pointers.delete(e.pointerId); pinch = null; };
  v.canvas.addEventListener('pointerup', up);
  v.canvas.addEventListener('pointercancel', up);
  v.canvas.addEventListener('wheel', (e) => {
    e.preventDefault();
    cam.dist = Math.max(radius * 0.01, Math.min(radius * 50, cam.dist * Math.exp(e.deltaY * 0.0012)));
    draw();
  }, { passive: false });
  v.canvas.addEventListener('dblclick', () => { reset(); draw(); });

  const fmt = (n) => Math.round(n).toLocaleString();
  const dims = [b[3] - b[0], b[4] - b[1], b[5] - b[2]].map((x) => Number(x.toPrecision(4))).join(' × ');
  const flatBtn = h('button', { title: 'Smooth (the normals) or flat (each facet) shading' }, 'Flat');
  flatBtn.addEventListener('click', () => { v.flat = !v.flat; flatBtn.textContent = v.flat ? 'Smooth' : 'Flat'; draw(); });
  const upBtn = h('button', { title: 'Which axis points up' }, `${v.up.toUpperCase()} up`);
  upBtn.addEventListener('click', () => {
    v.up = v.up === 'z' ? 'y' : 'z';
    upBtn.textContent = `${v.up.toUpperCase()} up`;
    try { localStorage.setItem(`base-mesh-up:${f.name.toLowerCase().split('.').pop()}`, v.up); } catch (e) { /* this page only */ }
    draw();
  });
  v.status.textContent = `${fmt(mesh.stats.triangles)} triangles · ${fmt(mesh.stats.vertices)} vertices · ${dims}`;
  v.bar.append(h('span', { class: 'grow' }),
    h('button', { title: 'The whole mesh again (or double click)', onclick: () => { reset(); draw(); } }, 'Reset'),
    parts.some((p) => p.normals) ? flatBtn : null, upBtn);
  draw();
}

function program(gl) {
  const sh = (type, src) => {
    const s = gl.createShader(type);
    gl.shaderSource(s, src);
    gl.compileShader(s);
    if (!gl.getShaderParameter(s, gl.COMPILE_STATUS)) throw new Error(gl.getShaderInfoLog(s));
    return s;
  };
  const p = gl.createProgram();
  gl.attachShader(p, sh(gl.VERTEX_SHADER, VS));
  gl.attachShader(p, sh(gl.FRAGMENT_SHADER, FS));
  gl.linkProgram(p);
  if (!gl.getProgramParameter(p, gl.LINK_STATUS)) throw new Error(gl.getProgramInfoLog(p));
  return p;
}

// a little linear algebra (column-major 4×4)
function sub(a, b) { return [a[0] - b[0], a[1] - b[1], a[2] - b[2]]; }
function cross(a, b) { return [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]]; }
function norm(a) { const l = Math.hypot(...a) || 1; return [a[0] / l, a[1] / l, a[2] / l]; }

function perspective(fov, aspect, near, far) {
  const f = 1 / Math.tan(fov / 2);
  return new Float32Array([f / aspect, 0, 0, 0, 0, f, 0, 0, 0, 0, (far + near) / (near - far), -1, 0, 0, (2 * far * near) / (near - far), 0]);
}

function lookAt(eye, target, up) {
  const z = norm(sub(eye, target));
  const x = norm(cross(up, z));
  const y = cross(z, x);
  return new Float32Array([x[0], y[0], z[0], 0, x[1], y[1], z[1], 0, x[2], y[2], z[2], 0,
    -(x[0] * eye[0] + x[1] * eye[1] + x[2] * eye[2]), -(y[0] * eye[0] + y[1] * eye[1] + y[2] * eye[2]),
    -(z[0] * eye[0] + z[1] * eye[1] + z[2] * eye[2]), 1]);
}
