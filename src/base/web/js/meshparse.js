// The 3D viewer's file reader, in a worker so that a big mesh never freezes the page: OBJ, STL (binary or text), PLY
// (text or binary) and GLB (binary glTF 2.0) read into flat arrays the viewer draws as they are. A classic worker
// script, not a module: it imports nothing.
'use strict';

self.onmessage = (e) => {
  const { name, buffer } = e.data;
  try {
    const ext = name.toLowerCase().split('.').pop();
    const read = { obj, stl, ply, glb }[ext];
    if (!read) throw new Error('not a mesh this viewer reads');
    const mesh = read(buffer);
    mesh.box = box(mesh.parts);
    mesh.stats = {
      vertices: mesh.parts.reduce((n, p) => n + p.position.length / 3, 0),
      triangles: mesh.parts.reduce((n, p) => n + (p.index ? p.index.length : p.position.length / 3) / 3, 0),
    };
    const transfer = [];
    for (const p of mesh.parts) for (const k of ['position', 'normal', 'uv', 'color', 'index']) if (p[k]) transfer.push(p[k].buffer);
    for (const im of mesh.images) transfer.push(im.bytes.buffer);
    self.postMessage({ mesh }, transfer);
  } catch (err) {
    self.postMessage({ error: String((err && err.message) || err) });
  }
};

function box(parts) {
  const b = [Infinity, Infinity, Infinity, -Infinity, -Infinity, -Infinity];
  for (const p of parts) {
    const a = p.position;
    for (let i = 0; i < a.length; i += 3) {
      for (let c = 0; c < 3; c++) {
        const v = a[i + c];
        if (v < b[c]) b[c] = v;
        if (v > b[c + 3]) b[c + 3] = v;
      }
    }
  }
  return b;
}

// growing typed arrays: a mesh's size is not known before it is read
function grow(a, need) {
  if (need <= a.length) return a;
  const b = new a.constructor(Math.max(need, a.length * 2));
  b.set(a);
  return b;
}

// smooth normals for an indexed mesh: each vertex's faces, weighted by their area
function normals(pos, index) {
  const n = new Float32Array(pos.length);
  for (let t = 0; t < index.length; t += 3) {
    const a = index[t] * 3, b = index[t + 1] * 3, c = index[t + 2] * 3;
    const ux = pos[b] - pos[a], uy = pos[b + 1] - pos[a + 1], uz = pos[b + 2] - pos[a + 2];
    const vx = pos[c] - pos[a], vy = pos[c + 1] - pos[a + 1], vz = pos[c + 2] - pos[a + 2];
    const x = uy * vz - uz * vy, y = uz * vx - ux * vz, z = ux * vy - uy * vx;
    for (const k of [a, b, c]) { n[k] += x; n[k + 1] += y; n[k + 2] += z; }
  }
  for (let i = 0; i < n.length; i += 3) {
    const l = Math.hypot(n[i], n[i + 1], n[i + 2]) || 1;
    n[i] /= l; n[i + 1] /= l; n[i + 2] /= l;
  }
  return n;
}

// numbers read straight from the bytes (no strings): a 200 MB OBJ is millions of them
function scanner(s) {
  const r = { p: 0 };
  r.space = () => { while (s[r.p] === 32 || s[r.p] === 9 || s[r.p] === 13) r.p++; };
  r.eol = () => { r.space(); return r.p >= s.length || s[r.p] === 10; };
  r.isNum = () => { r.space(); const c = s[r.p]; return (c >= 48 && c <= 57) || c === 45 || c === 43 || c === 46; };
  r.num = () => {
    r.space();
    let neg = false;
    let c = s[r.p];
    if (c === 45) { neg = true; c = s[++r.p]; } else if (c === 43) c = s[++r.p];
    let v = 0;
    while (c >= 48 && c <= 57) { v = v * 10 + (c - 48); c = s[++r.p]; }
    if (c === 46) {
      let f = 0.1;
      c = s[++r.p];
      while (c >= 48 && c <= 57) { v += (c - 48) * f; f *= 0.1; c = s[++r.p]; }
    }
    if (c === 101 || c === 69) {
      c = s[++r.p];
      let eneg = false;
      if (c === 45) { eneg = true; c = s[++r.p]; } else if (c === 43) c = s[++r.p];
      let e = 0;
      while (c >= 48 && c <= 57) { e = e * 10 + (c - 48); c = s[++r.p]; }
      v *= Math.pow(10, eneg ? -e : e);
    }
    return neg ? -v : v;
  };
  r.skip = () => { while (r.p < s.length && s[r.p] !== 10) r.p++; r.p++; }; // to the next line
  r.word = () => { r.space(); const a = r.p; while (r.p < s.length && s[r.p] > 32) r.p++; return String.fromCharCode(...s.subarray(a, Math.min(r.p, a + 64))); };
  return r;
}

function text(s) {
  const n = Math.min(s.length, 4096);
  for (let i = 0; i < n; i++) if (s[i] === 0) return false;
  return true;
}

// OBJ: v (x y z, maybe r g b), f (polygons, fanned into triangles; v, v/vt, v/vt/vn, v//vn, negative = relative)
function obj(buffer) {
  const s = new Uint8Array(buffer);
  if (!text(s)) throw new Error('this .obj is not a Wavefront mesh (a compiled object file, perhaps)');
  const r = scanner(s);
  let pos = new Float32Array(1 << 16), np = 0;
  let col = null;
  let idx = new Uint32Array(1 << 16), ni = 0;
  const face = [];
  while (r.p < s.length) {
    r.space();
    const c0 = s[r.p], c1 = s[r.p + 1];
    if (c0 === 118 && (c1 === 32 || c1 === 9)) { // v
      r.p += 2;
      pos = grow(pos, np + 3);
      pos[np] = r.num(); pos[np + 1] = r.num(); pos[np + 2] = r.num();
      if (r.isNum()) {
        if (!col) col = new Float32Array(pos.length).fill(1);
        col = grow(col, np + 3);
        col[np] = r.num(); col[np + 1] = r.num(); col[np + 2] = r.num();
      }
      np += 3;
    } else if (c0 === 102 && (c1 === 32 || c1 === 9)) { // f
      r.p += 2;
      face.length = 0;
      const nv = np / 3;
      while (!r.eol()) {
        if (!r.isNum()) { r.p++; continue; }
        const v = Math.round(r.num());
        face.push(v < 0 ? nv + v : v - 1);
        while (r.p < s.length && s[r.p] > 32) r.p++; // its /vt/vn
      }
      for (let k = 1; k + 1 < face.length; k++) {
        idx = grow(idx, ni + 3);
        idx[ni++] = face[0]; idx[ni++] = face[k]; idx[ni++] = face[k + 1];
      }
    }
    r.skip();
  }
  if (!np) throw new Error('no vertex in this file');
  const nv = np / 3;
  for (let i = 0; i < ni; i++) if (idx[i] >= nv) throw new Error('a face names a vertex the file does not have');
  const position = pos.slice(0, np);
  const index = idx.slice(0, ni);
  const part = { position, index: ni ? index : null, normal: ni ? normals(position, index) : null, base: [0.78, 0.78, 0.8, 1] };
  if (col) part.color = col.slice(0, np);
  if (!ni) part.points = true;
  return { parts: [part], images: [], up: 'y' };
}

// STL: 80-byte header, count, 50 bytes per triangle; or text ("solid ... facet ... vertex x y z")
function stl(buffer) {
  const dv = new DataView(buffer);
  const n = buffer.byteLength >= 84 ? dv.getUint32(80, true) : -1;
  let position;
  if (n >= 0 && 84 + n * 50 === buffer.byteLength) {
    position = new Float32Array(n * 9);
    for (let t = 0; t < n; t++) {
      const o = 84 + t * 50 + 12;
      for (let k = 0; k < 9; k++) position[t * 9 + k] = dv.getFloat32(o + k * 4, true);
    }
  } else {
    const s = new Uint8Array(buffer);
    if (!text(s)) throw new Error('not an STL file');
    const r = scanner(s);
    let pos = new Float32Array(1 << 16), np = 0;
    while (r.p < s.length) {
      if (r.word() === 'vertex') {
        pos = grow(pos, np + 3);
        pos[np++] = r.num(); pos[np++] = r.num(); pos[np++] = r.num();
      }
      r.skip();
    }
    position = pos.slice(0, np - (np % 9));
  }
  if (!position.length) throw new Error('no triangle in this file');
  return { parts: [{ position, index: null, normal: null, base: [0.78, 0.78, 0.8, 1] }], images: [], up: 'z' };
}

// PLY: a header of elements and their properties, then the data, as text or binary
const PLY_TYPES = {
  char: ['getInt8', 1], int8: ['getInt8', 1], uchar: ['getUint8', 1], uint8: ['getUint8', 1],
  short: ['getInt16', 2], int16: ['getInt16', 2], ushort: ['getUint16', 2], uint16: ['getUint16', 2],
  int: ['getInt32', 4], int32: ['getInt32', 4], uint: ['getUint32', 4], uint32: ['getUint32', 4],
  float: ['getFloat32', 4], float32: ['getFloat32', 4], double: ['getFloat64', 8], float64: ['getFloat64', 8],
};

function ply(buffer) {
  const s = new Uint8Array(buffer);
  const head = new TextDecoder('latin1').decode(s.subarray(0, Math.min(s.length, 65536)));
  const end = head.indexOf('end_header');
  if (!head.startsWith('ply') || end < 0) throw new Error('not a PLY file');
  let body = end + 'end_header'.length;
  while (s[body] === 13 || s[body] === 32) body++;
  body++; // its line break
  let format = 'ascii';
  const elements = [];
  for (const line of head.slice(0, end).split(/\r?\n/)) {
    const w = line.trim().split(/\s+/);
    if (w[0] === 'format') format = w[1];
    else if (w[0] === 'element') elements.push({ name: w[1], count: Number(w[2]), props: [] });
    else if (w[0] === 'property' && elements.length) {
      const props = elements[elements.length - 1].props;
      if (w[1] === 'list') props.push({ name: w[4], list: true, count: w[2], type: w[3] });
      else props.push({ name: w[2], type: w[1] });
    }
  }
  const little = format === 'binary_little_endian';
  const dv = new DataView(buffer);
  const r = scanner(s);
  r.p = body;
  let o = body;
  const value = (type) => {
    if (format === 'ascii') return r.num();
    const [get, size] = PLY_TYPES[type] || [];
    if (!get) throw new Error(`a PLY type this viewer does not know: ${type}`);
    const v = dv[get](o, little);
    o += size;
    return v;
  };
  let position = null, color = null, normal = null;
  let idx = new Uint32Array(1 << 16), ni = 0;
  for (const el of elements) {
    const names = el.props.map((p) => p.name);
    const at = (n) => names.indexOf(n);
    if (el.name === 'vertex') {
      position = new Float32Array(el.count * 3);
      const xyz = [at('x'), at('y'), at('z')];
      const rgb = [at('red'), at('green'), at('blue')].every((i) => i >= 0) ? [at('red'), at('green'), at('blue')] : null;
      const nrm = [at('nx'), at('ny'), at('nz')].every((i) => i >= 0) ? [at('nx'), at('ny'), at('nz')] : null;
      if (rgb) color = new Float32Array(el.count * 3);
      if (nrm) normal = new Float32Array(el.count * 3);
      const row = new Float64Array(el.props.length);
      for (let i = 0; i < el.count; i++) {
        for (let k = 0; k < el.props.length; k++) {
          const p = el.props[k];
          if (p.list) { const n = value(p.count); for (let j = 0; j < n; j++) value(p.type); row[k] = 0; } else row[k] = value(p.type);
          if (format === 'ascii' && k === el.props.length - 1) r.skip();
        }
        for (let c = 0; c < 3; c++) position[i * 3 + c] = row[xyz[c]];
        if (rgb) for (let c = 0; c < 3; c++) color[i * 3 + c] = /float|double/.test(el.props[rgb[c]].type) ? row[rgb[c]] : row[rgb[c]] / 255;
        if (nrm) for (let c = 0; c < 3; c++) normal[i * 3 + c] = row[nrm[c]];
      }
    } else {
      const face = el.name === 'face';
      for (let i = 0; i < el.count; i++) {
        for (const p of el.props) {
          if (!p.list) { value(p.type); continue; }
          const n = value(p.count);
          const v = [];
          for (let j = 0; j < n; j++) v.push(value(p.type));
          if (face && /vertex_ind/.test(p.name)) {
            for (let k = 1; k + 1 < v.length; k++) {
              idx = grow(idx, ni + 3);
              idx[ni++] = v[0]; idx[ni++] = v[k]; idx[ni++] = v[k + 1];
            }
          }
        }
        if (format === 'ascii') r.skip();
      }
    }
  }
  if (!position || !position.length) throw new Error('no vertex in this file');
  const index = ni ? idx.slice(0, ni) : null;
  const part = { position, index, normal: normal || (index ? normals(position, index) : null), color, base: [0.78, 0.78, 0.8, 1] };
  if (!index) part.points = true;
  return { parts: [part], images: [], up: 'z' };
}

// GLB: a JSON chunk (scene, nodes, meshes, accessors, materials) and a binary one (the arrays, the images)
const SIZES = { SCALAR: 1, VEC2: 2, VEC3: 3, VEC4: 4, MAT2: 4, MAT3: 9, MAT4: 16 };
const COMPONENTS = {
  5120: [Int8Array, 'getInt8', 127], 5121: [Uint8Array, 'getUint8', 255], 5122: [Int16Array, 'getInt16', 32767],
  5123: [Uint16Array, 'getUint16', 65535], 5125: [Uint32Array, 'getUint32', 0], 5126: [Float32Array, 'getFloat32', 0],
};

function glb(buffer) {
  const dv = new DataView(buffer);
  if (buffer.byteLength < 20 || dv.getUint32(0, true) !== 0x46546c67) throw new Error('not a GLB file');
  let off = 12, json = null, bin = null;
  while (off + 8 <= buffer.byteLength) {
    const len = dv.getUint32(off, true), type = dv.getUint32(off + 4, true);
    if (type === 0x4e4f534a) json = JSON.parse(new TextDecoder().decode(new Uint8Array(buffer, off + 8, len)));
    else if (type === 0x004e4942) bin = new Uint8Array(buffer, off + 8, len);
    off += 8 + len;
  }
  if (!json) throw new Error('a GLB file without its JSON');
  const needs = (json.extensionsRequired || []).filter((x) => /draco|meshopt|basisu|quantization/i.test(x));
  if (needs.length) throw new Error(`compressed (${needs.join(', ')}): this viewer reads uncompressed GLB only`);

  const accessor = (i, asFloat) => {
    const a = json.accessors[i];
    const n = SIZES[a.type];
    const [T, get, max] = COMPONENTS[a.componentType];
    const out = asFloat ? new Float32Array(a.count * n) : new T(a.count * n);
    if (a.bufferView == null) return out; // all zeros (sparse accessors are not read)
    const bv = json.bufferViews[a.bufferView];
    const size = T.BYTES_PER_ELEMENT;
    const stride = bv.byteStride || n * size;
    const at = bin.byteOffset + (bv.byteOffset || 0) + (a.byteOffset || 0);
    if (stride === n * size && at % size === 0 && !(asFloat && a.normalized)) {
      out.set(new T(bin.buffer, at, a.count * n));
      return out;
    }
    const v = new DataView(bin.buffer, at);
    const norm = asFloat && a.normalized ? max : 0;
    for (let k = 0; k < a.count; k++) {
      for (let c = 0; c < n; c++) {
        const x = v[get](k * stride + c * size, true);
        out[k * n + c] = norm ? Math.max(x / norm, -1) : x;
      }
    }
    return out;
  };

  const images = [];
  const imageOf = {};
  const texture = (t) => {
    const src = t == null ? null : json.textures?.[t.index]?.source;
    if (src == null) return null;
    if (!(src in imageOf)) {
      const im = json.images[src];
      if (im.bufferView == null) return null; // an image beside the file: not read
      const bv = json.bufferViews[im.bufferView];
      images.push({ mime: im.mimeType || 'image/png', bytes: bin.slice(bv.byteOffset || 0, (bv.byteOffset || 0) + bv.byteLength) });
      imageOf[src] = images.length - 1;
    }
    return imageOf[src];
  };

  const parts = [];
  const place = (mesh, m) => {
    for (const pr of mesh.primitives || []) {
      if ((pr.mode ?? 4) !== 4 || pr.attributes.POSITION == null) continue; // triangles only
      const pos = accessor(pr.attributes.POSITION, true);
      const nrm = pr.attributes.NORMAL != null ? accessor(pr.attributes.NORMAL, true) : null;
      for (let i = 0; i < pos.length; i += 3) {
        const x = pos[i], y = pos[i + 1], z = pos[i + 2];
        pos[i] = m[0] * x + m[4] * y + m[8] * z + m[12];
        pos[i + 1] = m[1] * x + m[5] * y + m[9] * z + m[13];
        pos[i + 2] = m[2] * x + m[6] * y + m[10] * z + m[14];
        if (nrm) {
          const a = nrm[i], b = nrm[i + 1], c = nrm[i + 2];
          const nx = m[0] * a + m[4] * b + m[8] * c, ny = m[1] * a + m[5] * b + m[9] * c, nz = m[2] * a + m[6] * b + m[10] * c;
          const l = Math.hypot(nx, ny, nz) || 1;
          nrm[i] = nx / l; nrm[i + 1] = ny / l; nrm[i + 2] = nz / l;
        }
      }
      const mat = json.materials?.[pr.material] || {};
      const pbr = mat.pbrMetallicRoughness || {};
      let color = null;
      if (pr.attributes.COLOR_0 != null) {
        const c = accessor(pr.attributes.COLOR_0, true);
        const k = SIZES[json.accessors[pr.attributes.COLOR_0].type];
        color = new Float32Array((c.length / k) * 3);
        for (let i = 0, j = 0; i < c.length; i += k, j += 3) { color[j] = c[i]; color[j + 1] = c[i + 1]; color[j + 2] = c[i + 2]; }
      }
      parts.push({
        position: pos, normal: nrm, color,
        uv: pr.attributes.TEXCOORD_0 != null ? accessor(pr.attributes.TEXCOORD_0, true) : null,
        index: pr.indices != null ? Uint32Array.from(accessor(pr.indices, false)) : null,
        base: pbr.baseColorFactor || [1, 1, 1, 1],
        texture: texture(pbr.baseColorTexture),
        cutoff: mat.alphaMode === 'MASK' ? (mat.alphaCutoff ?? 0.5) : -1,
        unlit: !!mat.extensions?.KHR_materials_unlit,
      });
    }
  };

  const local = (nd) => {
    if (nd.matrix) return Float32Array.from(nd.matrix);
    const [tx, ty, tz] = nd.translation || [0, 0, 0];
    const [qx, qy, qz, qw] = nd.rotation || [0, 0, 0, 1];
    const [sx, sy, sz] = nd.scale || [1, 1, 1];
    return Float32Array.from([
      (1 - 2 * (qy * qy + qz * qz)) * sx, 2 * (qx * qy + qz * qw) * sx, 2 * (qx * qz - qy * qw) * sx, 0,
      2 * (qx * qy - qz * qw) * sy, (1 - 2 * (qx * qx + qz * qz)) * sy, 2 * (qy * qz + qx * qw) * sy, 0,
      2 * (qx * qz + qy * qw) * sz, 2 * (qy * qz - qx * qw) * sz, (1 - 2 * (qx * qx + qy * qy)) * sz, 0,
      tx, ty, tz, 1]);
  };
  const mul = (a, b) => {
    const o = new Float32Array(16);
    for (let c = 0; c < 4; c++) for (let r = 0; r < 4; r++) {
      o[c * 4 + r] = a[r] * b[c * 4] + a[4 + r] * b[c * 4 + 1] + a[8 + r] * b[c * 4 + 2] + a[12 + r] * b[c * 4 + 3];
    }
    return o;
  };
  const walk = (i, parent, depth) => {
    const nd = json.nodes[i];
    if (!nd || depth > 64) return;
    const m = mul(parent, local(nd));
    if (nd.mesh != null) place(json.meshes[nd.mesh], m);
    for (const c of nd.children || []) walk(c, m, depth + 1);
  };
  const I = Float32Array.from([1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1]);
  const scene = json.scenes?.[json.scene ?? 0];
  if (scene && json.nodes) for (const i of scene.nodes || []) walk(i, I, 0);
  else for (const m of json.meshes || []) place(m, I);
  if (!parts.length) throw new Error('no triangles in this GLB');
  return { parts, images, up: 'y' };
}
