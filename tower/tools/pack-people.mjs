// Собирает vendor/models/people.pack.json из исходных моделей Quaternius (CC0, см. vendor/MODELS.md).
// Запуск: node tools/pack-people.mjs <папка с men/*.gltf и women/*.gltf>
// Исходники считаются недоверенными: читается только JSON и встроенные буферы data:, внешние ссылки,
// картинки и расширения glTF отклоняются. В набор идут только нужные части (голова, корпус, ноги, обувь),
// оружие и рюкзаки не берутся. Вершины сшиты по положению и записаны числами по 16 бит, веса по 8 бит.
import { readFileSync, writeFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import * as THREE from '../vendor/three/build/three.module.js';
import { weld } from '../js3d/subdiv.js';

const root = dirname(dirname(fileURLToPath(import.meta.url)));
const src = process.argv[2];
if (!src) { console.error('нужна папка с исходными моделями'); process.exit(1); }

// что берём: [пол, файл, часть (суффикс узла), имя в наборе, материалы, которые выкидываем]
const WANT = [
  ['m', 'men/Suit.gltf', 'Head', 'suit', []], ['m', 'men/Suit.gltf', 'Body', 'suit', []], ['m', 'men/Suit.gltf', 'Legs', 'suit', []], ['m', 'men/Suit.gltf', 'Feet', 'suit', []],
  ['m', 'men/Casual_2.gltf', 'Head', 'casual', []], ['m', 'men/Casual_2.gltf', 'Body', 'casual', []], ['m', 'men/Casual_2.gltf', 'Legs', 'casual', []], ['m', 'men/Casual_2.gltf', 'Feet', 'casual', []],
  ['m', 'men/Casual_Hoodie.gltf', 'Head', 'hoodie', []], ['m', 'men/Casual_Hoodie.gltf', 'Body', 'hoodie', []],
  ['m', 'men/Adventurer.gltf', 'Head', 'beard', []], ['m', 'men/Adventurer.gltf', 'Body', 'shirt', []], ['m', 'men/Adventurer.gltf', 'Legs', 'cargo', []], ['m', 'men/Adventurer.gltf', 'Feet', 'boots', []],
  ['m', 'men/King.gltf', 'Head', 'elder', ['Gold']], ['m', 'men/Beach.gltf', 'Head', 'short', ['Earrings']],
  ['f', 'women/Suit.gltf', 'Head', 'bob', []], ['f', 'women/Suit.gltf', 'Body', 'suit', []], ['f', 'women/Suit.gltf', 'Legs', 'suit', []], ['f', 'women/Suit.gltf', 'Feet', 'suit', []],
  ['f', 'women/Casual.gltf', 'Body', 'casual', []], ['f', 'women/Casual.gltf', 'Legs', 'casual', []], ['f', 'women/Casual.gltf', 'Feet', 'casual', []],
  ['f', 'women/Formal.gltf', 'Head', 'updo', []], ['f', 'women/Formal.gltf', 'Body', 'dress', []], ['f', 'women/Formal.gltf', 'Legs', 'dress', []], ['f', 'women/Formal.gltf', 'Feet', 'flats', []],
  ['f', 'women/SciFi.gltf', 'Head', 'dark', []], ['f', 'women/Soldier.gltf', 'Head', 'long', []], ['f', 'women/Adventurer.gltf', 'Head', 'crop', []],
];
const CLIPS = { walk: 'Walk', idle: 'Idle_Neutral' };
const FPS = 24;

const cache = new Map();
function load(file) {
  if (cache.has(file)) return cache.get(file);
  const g = JSON.parse(readFileSync(join(src, file), 'utf8'));
  if (g.images?.length || g.textures?.length || g.extensionsUsed?.length || g.extensionsRequired?.length) throw new Error(file + ': картинки или расширения не ждали');
  const bufs = g.buffers.map((b) => {
    if (typeof b.uri !== 'string' || !b.uri.startsWith('data:application/octet-stream;base64,')) throw new Error(file + ': внешний буфер');
    const buf = Buffer.from(b.uri.slice(b.uri.indexOf(',') + 1), 'base64');
    if (buf.length !== b.byteLength) throw new Error(file + ': длина буфера не сходится');
    return buf;
  });
  const TYPES = { SCALAR: 1, VEC2: 2, VEC3: 3, VEC4: 4, MAT4: 16 }, CT = { 5120: Int8Array, 5121: Uint8Array, 5122: Int16Array, 5123: Uint16Array, 5125: Uint32Array, 5126: Float32Array };
  const acc = (i) => {
    const a = g.accessors[i], bv = g.bufferViews[a.bufferView], n = TYPES[a.type], T = CT[a.componentType];
    if (!T || !n || a.sparse) throw new Error(file + ': неизвестный вид данных');
    const buf = bufs[bv.buffer], start = (bv.byteOffset || 0) + (a.byteOffset || 0), stride = bv.byteStride || n * T.BYTES_PER_ELEMENT;
    if (start + (a.count - 1) * stride + n * T.BYTES_PER_ELEMENT > buf.length) throw new Error(file + ': выход за буфер');
    const out = new T(a.count * n), dv = new DataView(buf.buffer, buf.byteOffset, buf.length);
    const rd = { 5120: 'getInt8', 5121: 'getUint8', 5122: 'getInt16', 5123: 'getUint16', 5125: 'getUint32', 5126: 'getFloat32' }[a.componentType];
    for (let k = 0; k < a.count; k++) for (let j = 0; j < n; j++) out[k * n + j] = dv[rd](start + k * stride + j * T.BYTES_PER_ELEMENT, true);
    return { data: out, n, count: a.count, norm: !!a.normalized, ct: a.componentType };
  };
  const r = { g, acc };
  cache.set(file, r);
  return r;
}

const chunks = []; let off = 0;
function put(arr) { // всё кладётся с чётного смещения
  const b = Buffer.from(arr.buffer, arr.byteOffset, arr.byteLength), o = off;
  chunks.push(b); off += b.length;
  if (off % 4) { const pad = 4 - (off % 4); chunks.push(Buffer.alloc(pad)); off += pad; }
  return o;
}

const rigs = {}, clips = {}, parts = {}, mats = {};
function rigOf(sex, file) {
  if (rigs[sex]) return rigs[sex];
  const { g, acc } = load(file), skin = g.skins[0], ibm = acc(skin.inverseBindMatrices).data;
  const names = skin.joints.map((j) => g.nodes[j].name), parentOf = new Map();
  g.nodes.forEach((n, i) => (n.children || []).forEach((c) => parentOf.set(c, i)));
  const parent = skin.joints.map((j) => skin.joints.indexOf(parentOf.get(j)));
  parent.forEach((p, i) => { if (p >= i) throw new Error('кости не по порядку'); });
  // поза привязки в пространстве сетки: обратная к матрице привязки
  const bind = [];
  for (let i = 0; i < names.length; i++) bind.push(...new THREE.Matrix4().fromArray(ibm, i * 16).invert().elements.map((v) => Math.round(v * 1e5) / 1e5));
  rigs[sex] = { names, parent, bind };
  // клипы: поворот каждой кости и смещение там, где оно есть; кадры с равным шагом
  clips[sex] = {};
  for (const [key, name] of Object.entries(CLIPS)) {
    const a = g.animations.find((x) => x.name === name);
    if (!a) throw new Error('нет клипа ' + name);
    const tr = {}; let dur = 0;
    for (const ch of a.channels) {
      const j = skin.joints.indexOf(ch.target.node); if (j < 0) continue;
      const s = a.samplers[ch.sampler], t = acc(s.input).data, v = acc(s.output);
      if (s.interpolation === 'CUBICSPLINE') throw new Error('сплайны не ждали');
      (tr[j] || (tr[j] = {}))[ch.target.path] = { t, v: v.data, n: v.n, step: s.interpolation === 'STEP' };
      dur = Math.max(dur, t[t.length - 1]);
    }
    const n = Math.round(dur * FPS), q = new Int16Array(n * names.length * 4);
    const sample = (c, time, out) => {
      const { t, v, n: k } = c; let i = 0; while (i < t.length - 2 && t[i + 1] <= time) i++;
      const f = t.length < 2 ? 0 : Math.min(1, Math.max(0, (time - t[i]) / (t[i + 1] - t[i] || 1)));
      if (k === 4) { const a0 = new THREE.Quaternion().fromArray(v, i * 4), b0 = new THREE.Quaternion().fromArray(v, Math.min(i + 1, t.length - 1) * 4); a0.slerp(b0, f).toArray(out); } else for (let j = 0; j < k; j++) out[j] = v[i * k + j] + (v[Math.min(i + 1, t.length - 1) * k + j] - v[i * k + j]) * f;
    };
    // кости, у которых в клипе есть смещение (таз, стопы на ИК, плечи): пишем его тоже
    const tb = Object.keys(tr).map(Number).filter((j) => tr[j].translation).sort((x, y) => x - y), pos = new Float32Array(n * tb.length * 3);
    for (let fr = 0; fr < n; fr++) {
      const time = (fr / n) * dur, o = [];
      for (let j = 0; j < names.length; j++) {
        const node = g.nodes[skin.joints[j]];
        if (tr[j]?.rotation) sample(tr[j].rotation, time, o); else { const r = node.rotation || [0, 0, 0, 1]; o[0] = r[0]; o[1] = r[1]; o[2] = r[2]; o[3] = r[3]; }
        for (let c = 0; c < 4; c++) q[(fr * names.length + j) * 4 + c] = Math.round(o[c] * 32767);
      }
      tb.forEach((j, k) => { const p = []; sample(tr[j].translation, time, p); pos.set(p, (fr * tb.length + k) * 3); });
    }
    clips[sex][key] = { n, dur: Math.round(dur * 1000) / 1000, q: put(q), tb, tr: put(pos) };
  }
  return rigs[sex];
}

for (const [sex, file, part, name, drop] of WANT) {
  const { g, acc } = load(file), rig = rigOf(sex, file);
  const node = g.nodes.find((n) => n.mesh != null && new RegExp('_(' + part + (part === 'Legs' ? '|Pants' : '') + ')$').test(n.name));
  if (!node) throw new Error(`${file}: нет части ${part}`);
  if (node.translation || node.rotation || node.scale) throw new Error('у части своё смещение');
  const skin = g.skins[node.skin];
  if (skin.joints.map((j) => g.nodes[j].name).join() !== rig.names.join()) throw new Error(`${file}: другой скелет`);
  const pos = [], idx = [], J = [], W = [], tag = []; let base = 0;
  const local = [];
  for (const pr of g.meshes[node.mesh].primitives) {
    const mn = g.materials[pr.material].name;
    if (drop.includes(mn)) continue;
    const col = g.materials[pr.material].pbrMetallicRoughness.baseColorFactor.slice(0, 3).map((v) => Math.round(v * 1e4) / 1e4);
    if (!mats[mn]) mats[mn] = col;
    let t = local.indexOf(mn); if (t < 0) { t = local.length; local.push(mn); }
    const p = acc(pr.attributes.POSITION), jj = acc(pr.attributes.JOINTS_0), ww = acc(pr.attributes.WEIGHTS_0), ix = acc(pr.indices);
    const wk = ww.ct === 5126 ? 1 : ww.ct === 5121 ? 1 / 255 : 1 / 65535;
    for (let v = 0; v < p.count; v++) { pos.push(p.data[v * 3], p.data[v * 3 + 1], p.data[v * 3 + 2]); for (let c = 0; c < 4; c++) { J.push(jj.data[v * 4 + c]); W.push(ww.data[v * 4 + c] * wk); } }
    for (let k = 0; k < ix.count; k++) idx.push(ix.data[k] + base);
    for (let k = 0; k < ix.count / 3; k++) tag.push(t);
    base += p.count;
  }
  const m = weld({ pos: new Float32Array(pos), idx: new Uint32Array(idx), joints: new Uint8Array(J), weights: new Float32Array(W), tag: new Uint16Array(tag) });
  const nv = m.pos.length / 3, nt = m.idx.length / 3;
  if (nv > 65535) throw new Error('слишком много вершин');
  const lo = [1e9, 1e9, 1e9], hi = [-1e9, -1e9, -1e9];
  for (let v = 0; v < nv; v++) for (let c = 0; c < 3; c++) { lo[c] = Math.min(lo[c], m.pos[v * 3 + c]); hi[c] = Math.max(hi[c], m.pos[v * 3 + c]); }
  const qp = new Uint16Array(nv * 3), qw = new Uint8Array(nv * 4);
  for (let v = 0; v < nv; v++) {
    for (let c = 0; c < 3; c++) qp[v * 3 + c] = Math.round(((m.pos[v * 3 + c] - lo[c]) / (hi[c] - lo[c] || 1)) * 65535);
    let s = 0; for (let c = 0; c < 4; c++) s += m.weights[v * 4 + c];
    for (let c = 0; c < 4; c++) qw[v * 4 + c] = Math.round((m.weights[v * 4 + c] / (s || 1)) * 255);
  }
  parts[`${sex}.${part.toLowerCase()}.${name}`] = {
    mats: local, v: nv, t: nt, lo: lo.map((v) => Math.round(v * 1e5) / 1e5), hi: hi.map((v) => Math.round(v * 1e5) / 1e5),
    pos: put(qp), joints: put(m.joints), weights: put(qw), idx: put(new Uint16Array(m.idx)), tag: put(new Uint8Array(m.tag)),
  };
  console.log(`${sex}.${part.toLowerCase()}.${name}: вершин ${nv}, граней ${nt}, материалы ${local.join(' ')}`);
}
const bin = Buffer.concat(chunks);
const out = { v: 1, fps: FPS, rigs, clips, mats, parts, bin: bin.toString('base64') };
const file = join(root, 'vendor/models/people.pack.json');
writeFileSync(file, JSON.stringify(out));
console.log(`vendor/models/people.pack.json: ${(JSON.stringify(out).length / 1024).toFixed(0)} КБ (данные ${(bin.length / 1024).toFixed(0)} КБ), частей ${Object.keys(parts).length}`);
