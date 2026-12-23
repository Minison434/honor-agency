// Подробные люди открытого этажа: цельные сетки со скелетом (Quaternius, CC0, см. vendor/MODELS.md).
// Набор vendor/models/people.pack.json вшит в страницу. Человек собирается из частей (голова, корпус, ноги, обувь)
// и перекрашивается под роль; гранёная исходная сетка сглаживается (js3d/subdiv.js). Позу задаёт тот же простой
// скелет, что и у дальних фигур (interior.js, Person): его повороты переносятся на кости модели, стоящим и
// идущим добавляется клип из набора (стойка, шаг). Один человек это один вызов отрисовки.
import * as THREE from 'three';
import PACK from '../vendor/models/people.pack.json';
import { loop, finish } from './subdiv.js';

// кто из каких частей собран; h: рост относительно исходной модели (она около 1,86 м)
export const MODELS = {
  owner: { sex: 'm', head: 'suit', body: 'suit', legs: 'suit', feet: 'suit', h: 0.95 },
  manager: { sex: 'f', head: 'bob', body: 'suit', legs: 'suit', feet: 'suit', h: 0.92 },
  teamlead: { sex: 'm', head: 'suit', body: 'hoodie', legs: 'suit', feet: 'casual', h: 0.95 },
  strategist: { sex: 'm', noMouth: true, head: 'elder', body: 'suit', legs: 'suit', feet: 'suit', h: 0.93 },
  buyer: { sex: 'f', head: 'dark', body: 'suit', legs: 'suit', feet: 'suit', h: 0.93 },
  reports: { sex: 'f', head: 'long', body: 'casual', legs: 'casual', feet: 'casual', h: 0.91 },
  designer: { sex: 'f', head: 'updo', body: 'dress', legs: 'dress', feet: 'flats', h: 0.92 },
  copywriter: { sex: 'm', head: 'casual', body: 'casual', legs: 'casual', feet: 'casual', h: 0.94 },
  creatives: { sex: 'f', head: 'bob', body: 'casual', legs: 'suit', feet: 'flats', h: 0.9 },
  scout: { sex: 'm', noMouth: true, head: 'beard', body: 'shirt', legs: 'cargo', feet: 'boots', h: 0.96 },
  presale: { sex: 'm', head: 'short', body: 'suit', legs: 'suit', feet: 'suit', h: 0.96 },
  intel: { sex: 'm', head: 'hoodie', body: 'hoodie', legs: 'casual', feet: 'casual', h: 0.93 },
  guard: { sex: 'f', head: 'crop', body: 'suit', legs: 'suit', feet: 'suit', h: 0.94 },
};
// главный материал одежды в каждой части: он красится в цвет роли, остальные остаются как в модели
const MAIN = {
  'm.body.suit': 'Suit', 'm.body.casual': 'LightBrown', 'm.body.hoodie': 'Purple', 'm.body.shirt': 'Green',
  'f.body.suit': 'Black', 'f.body.casual': 'White', 'f.body.dress': 'LimeGreen',
  'm.feet.suit': 'Black', 'm.feet.casual': 'Red_Dark', 'm.feet.boots': 'Grey', 'f.feet.suit': 'Black', 'f.feet.casual': 'Grey', 'f.feet.flats': 'Red',
};
const BROW = { 'f.head.bob': ['Hair_Brown'], 'f.head.dark': ['Black'] }, EYE = ['Eye', 'Brown'];
const KIND = { skin: 0, cloth: 1, hair: 2, eye: 3, shoe: 4 };

let BIN = null;
function bin() {
  if (BIN) return BIN;
  const s = atob(PACK.bin);
  BIN = new Uint8Array(s.length);
  for (let i = 0; i < s.length; i++) BIN[i] = s.charCodeAt(i);
  return BIN;
}

// цвет и вид материала части под роль. c: { top, bottom, hair, skin, shoes } числами 0xRRGGBB
function paint(sex, part, name, mat, c) {
  const col = new THREE.Color(), key = `${sex}.${part}.${name}`;
  const skin = () => col.set(c.skin);
  if (mat.startsWith('Skin')) { skin(); if (mat !== 'Skin') col.multiplyScalar(0.82); return [col, KIND.skin]; }
  if (part === 'head') {
    if (EYE.includes(mat)) return [col.set(0x1a120d), KIND.eye, true];
    if (mat === 'Eyebrows' || (BROW[key] || []).includes(mat)) return [col.set(c.hair).multiplyScalar(0.55), KIND.eye];
    col.set(c.hair); if (mat === 'Blue') col.offsetHSL(0, 0, 0.05);
    return [col, KIND.hair];
  }
  if (part === 'body') {
    if (mat === MAIN[key]) return [col.set(c.top), KIND.cloth];
    if (mat === 'White') return [col.set(0xe6e2d8), KIND.cloth];
    if (mat === 'Tie') return [col.set(c.tie ?? c.bottom), KIND.cloth];
    if (mat === 'LightGreen') return [col.set(c.top).lerp(new THREE.Color(0xffffff), 0.18), KIND.cloth];
    return [col.setRGB(...PACK.mats[mat]), KIND.cloth];
  }
  if (part === 'legs') {
    if (key === 'f.legs.dress') return [col.set(c.top), KIND.cloth];
    col.set(c.bottom); if (mat === 'Brown2') col.multiplyScalar(0.8);
    return [col, KIND.cloth];
  }
  if (mat === MAIN[key]) return [col.set(c.shoes ?? 0x1b1d21), KIND.shoe];
  if (mat === 'White') return [col.set(0xd8d4ca), KIND.shoe];
  return [col.setRGB(...PACK.mats[mat]).multiplyScalar(0.8), KIND.shoe];
}

// Лицо. В исходной модели глаз это тёмная плашка, брови сведены. Плашки глаз убираются (вместо них рисуются свои:
// белок, радужка, зрачок, блик), брови получают свои метки и спокойный наклон, под носом находится место для рта.
// m: сшитая сетка до сглаживания, nHead: сколько граней в голове (она идёт первой).
function faceOf(m, tags, nHead, M) {
  const P = m.pos, par = new Map(), find = (a) => { while (par.get(a) !== a) { par.set(a, par.get(par.get(a))); a = par.get(a); } return a; };
  const fs = []; // части лица ищутся среди тёмного материала глаз и материала волос: у части голов брови сделаны волосами
  for (let f = 0; f < nHead; f++) if (tags[m.tag[f]][1] === KIND.eye || tags[m.tag[f]][1] === KIND.hair) { fs.push(f); for (let j = 0; j < 3; j++) { const v = m.idx[f * 3 + j]; if (!par.has(v)) par.set(v, v); } }
  for (const f of fs) { const a = find(m.idx[f * 3]); par.set(find(m.idx[f * 3 + 1]), a); par.set(find(m.idx[f * 3 + 2]), a); }
  const comps = new Map();
  for (const f of fs) { const r = find(m.idx[f * 3]); let c = comps.get(r); if (!c) comps.set(r, (c = { faces: [], verts: new Set() })); c.faces.push(f); for (let j = 0; j < 3; j++) c.verts.add(m.idx[f * 3 + j]); }
  const out = { eyes: [], brows: [], mouth: null }, drop = new Set();
  const list = [...comps.values()].map((c) => {
    let x0 = 1e9, x1 = -1e9, y0 = 1e9, y1 = -1e9, z1 = -1e9;
    for (const v of c.verts) { x0 = Math.min(x0, P[v * 3]); x1 = Math.max(x1, P[v * 3]); y0 = Math.min(y0, P[v * 3 + 1]); y1 = Math.max(y1, P[v * 3 + 1]); z1 = Math.max(z1, P[v * 3 + 2]); }
    return Object.assign(c, { cx: (x0 + x1) / 2, cy: (y0 + y1) / 2, w: x1 - x0, h: y1 - y0, z: z1, side: x0 + x1 > 0 ? 1 : -1 });
  });
  for (const c of list) c.kind = tags[m.tag[c.faces[0]]][1];
  if (globalThis.__faceDbg) console.log(M.head, list.filter((c) => c.w < 0.09).map((c) => `${c.kind === KIND.hair ? 'волосы ' : ''}${c.faces.length}f cx${c.cx.toFixed(3)} cy${c.cy.toFixed(3)} w${c.w.toFixed(3)} h${c.h.toFixed(3)}`).join(' | '));
  for (const side of [1, -1]) {
    // глаз: нижняя из тёмных плашек своей стороны; брови: небольшие части прямо над глазом
    const eye = list.filter((c) => c.kind === KIND.eye && c.side === side && Math.abs(c.cx) > 0.008 && c.w < 0.05).sort((a, b) => a.cy - b.cy)[0];
    if (!eye) continue;
    out.eyes.push({ cx: eye.cx, cy: eye.cy, z: eye.z, w: eye.w, h: eye.h, side });
    for (const f of eye.faces) drop.add(f);
    for (const b of list) {
      if (b === eye || b.side !== side || b.w > 0.08 || b.h > 0.03 || Math.abs(b.cx - eye.cx) > 0.025 || b.cy < eye.cy + 0.004 || b.cy > eye.cy + 0.04) continue;
      // бровь: своя метка и спокойный наклон (наружный конец чуть ниже внутреннего)
      const t = tags.length; tags.push([tags[m.tag[b.faces[0]]][0], KIND.eye]);
      for (const f of b.faces) m.tag[f] = t;
      let sx = 0, sy = 0, sxx = 0, sxy = 0, n = 0;
      for (const v of b.verts) { const x = Math.abs(P[v * 3]), y = P[v * 3 + 1]; sx += x; sy += y; sxx += x * x; sxy += x * y; n++; }
      const slope = (n * sxy - sx * sy) / (n * sxx - sx * sx || 1), th = (Math.atan(-0.14) - Math.atan(slope)) * side, cs = Math.cos(th), sn = Math.sin(th);
      for (const v of b.verts) { const x = P[v * 3] - b.cx, y = P[v * 3 + 1] - b.cy; P[v * 3] = b.cx + x * cs - y * sn; P[v * 3 + 1] = b.cy + x * sn + y * cs + 0.0025; }
      out.brows.push({ tag: t, side });
    }
  }
  if (drop.size) {
    // плашки глаз из сетки убираются
    let w = 0;
    for (let f = 0; f < m.tag.length; f++) { if (drop.has(f)) continue; m.idx[w * 3] = m.idx[f * 3]; m.idx[w * 3 + 1] = m.idx[f * 3 + 1]; m.idx[w * 3 + 2] = m.idx[f * 3 + 2]; m.tag[w] = m.tag[f]; w++; }
    m.idx = m.idx.slice(0, w * 3); m.tag = m.tag.slice(0, w);
    nHead -= drop.size;
  }
  if (out.eyes.length === 2 && !M.noMouth) {
    // рот: дуга под носом, глубину даёт сама поверхность лица (луч вдоль z по граням кожи головы)
    const d = Math.abs(out.eyes[0].cx - out.eyes[1].cx), ey = (out.eyes[0].cy + out.eyes[1].cy) / 2, my = ey - d * (M.mouthY ?? 1.02), hw = d * 0.34;
    const hit = (x, y) => {
      let best = -1e9;
      for (let f = 0; f < nHead; f++) {
        if (tags[m.tag[f]][1] !== KIND.skin) continue;
        const a = m.idx[f * 3] * 3, b = m.idx[f * 3 + 1] * 3, c = m.idx[f * 3 + 2] * 3;
        const d0 = (P[b + 1] - P[c + 1]) * (P[a] - P[c]) + (P[c] - P[b]) * (P[a + 1] - P[c + 1]); if (Math.abs(d0) < 1e-12) continue;
        const u = ((P[b + 1] - P[c + 1]) * (x - P[c]) + (P[c] - P[b]) * (y - P[c + 1])) / d0, v = ((P[c + 1] - P[a + 1]) * (x - P[c]) + (P[a] - P[c]) * (y - P[c + 1])) / d0;
        if (u < -1e-4 || v < -1e-4 || u + v > 1.0001) continue;
        best = Math.max(best, u * P[a + 2] + v * P[b + 2] + (1 - u - v) * P[c + 2]);
      }
      return best;
    };
    const pts = [];
    for (let i = 0; i <= 8; i++) { const x = (i / 8 - 0.5) * 2 * hw, z = hit(x, my); if (z > -1e8) pts.push([x, my, z + 0.0016]); }
    if (pts.length === 9) out.mouth = pts;
  }
  return out;
}

// Сетка человека: части склеены в одну, сглажены, у вершины цвет и вид материала.
const geoCache = new Map();
export function personGeometry(kind, c, smooth = 1) {
  const M = MODELS[kind], key = [kind, smooth, c.top, c.bottom, c.hair, c.skin, c.shoes, c.tie].join();
  if (geoCache.has(key)) return geoCache.get(key);
  const B = bin(), tags = []; // tags[i] = [цвет, вид]
  let nv = 0, nt = 0;
  const list = ['head', 'body', 'legs', 'feet'].map((part) => { const p = PACK.parts[`${M.sex}.${part}.${M[part]}`]; nv += p.v; nt += p.t; return [part, p]; });
  const pos = new Float32Array(nv * 3), joints = new Uint8Array(nv * 4), weights = new Float32Array(nv * 4), idx = new Uint32Array(nt * 3), tag = new Uint16Array(nt);
  let vo = 0, to = 0;
  for (const [part, p] of list) {
    const qp = new Uint16Array(B.buffer, p.pos, p.v * 3), qi = new Uint16Array(B.buffer, p.idx, p.t * 3);
    for (let v = 0; v < p.v; v++) for (let k = 0; k < 3; k++) pos[(vo + v) * 3 + k] = p.lo[k] + (qp[v * 3 + k] / 65535) * (p.hi[k] - p.lo[k]);
    joints.set(B.subarray(p.joints, p.joints + p.v * 4), vo * 4);
    for (let i = 0; i < p.v * 4; i++) weights[vo * 4 + i] = B[p.weights + i] / 255;
    for (let i = 0; i < p.t * 3; i++) idx[to * 3 + i] = qi[i] + vo;
    const base = tags.length;
    for (const m of p.mats) tags.push(paint(M.sex, part, M[part], m, c));
    for (let i = 0; i < p.t; i++) tag[to + i] = base + B[p.tag + i];
    vo += p.v; to += p.t;
  }
  let m = { pos, idx, joints, weights, tag };
  const face = faceOf(m, tags, list[0][1].t, M);
  for (let i = 0; i < smooth; i++) m = loop(m, (t) => tags[t][1] === KIND.eye); // брови не сглаживаем: съёжатся
  const f = finish(m), n0 = f.pos.length / 3;
  const P = Array.from(f.pos), N = Array.from(f.nor), J = Array.from(f.joints), W = Array.from(f.weights), I = Array.from(f.idx), col = [], kinds = [], fa = [];
  for (let v = 0; v < n0; v++) { const [cc, k] = tags[f.tag[v]]; col.push(cc.r, cc.g, cc.b); kinds.push(k); fa.push(0, 0, 0, 0); }
  // брови: поворот вокруг своей середины задаёт шейдер (мимика)
  for (const b of face.brows) {
    let cx = 0, cy = 0, c = 0;
    for (let v = 0; v < n0; v++) if (f.tag[v] === b.tag) { cx += P[v * 3]; cy += P[v * 3 + 1]; c++; }
    for (let v = 0; v < n0; v++) if (f.tag[v] === b.tag) { fa[v * 4] = P[v * 3] - cx / c; fa[v * 4 + 1] = P[v * 3 + 1] - cy / c; fa[v * 4 + 2] = b.side; fa[v * 4 + 3] = 1; }
  }
  // свои глаза и рот поверх лица: плоские слои на кости головы
  const hj = PACK.rigs[M.sex].names.indexOf('Head');
  const vert = (x, y, z, nx, nz, c, kind, a) => { P.push(x, y, z); N.push(nx, 0, nz); J.push(hj, 0, 0, 0); W.push(1, 0, 0, 0); col.push(c.r, c.g, c.b); kinds.push(kind); fa.push(...a); return P.length / 3 - 1; };
  const disc = (e, ox, oy, rx, ry, dz, hex, type, seg = 18) => {
    // слой глаза: эллипс, чуть довёрнутый наружу по форме лица
    const c = new THREE.Color(hex), sn = Math.sin(e.side * 0.3), cs = Math.cos(e.side * 0.3);
    const at = (x, y) => vert(e.cx + x * cs + dz * sn, e.cy + y, e.z + dz * cs - x * sn, sn, cs, c, KIND.eye, [0, y, e.side, type]);
    const c0 = at(ox, oy); let prev = at(ox + rx, oy);
    for (let i = 1; i <= seg; i++) { const a2 = (i / seg) * Math.PI * 2, cur = at(ox + Math.cos(a2) * rx, oy + Math.sin(a2) * ry); I.push(c0, prev, cur); prev = cur; }
  };
  for (const e of face.eyes) {
    const rx = Math.min(0.019, Math.max(0.0135, e.w * 0.56)), ry = rx * 0.6;
    disc(e, 0, 0, rx * 1.13, ry * 1.16, 0.0006, 0x24170f, 3);
    disc(e, 0, 0, rx, ry, 0.0012, 0xf4f0e9, 3);
    disc(e, 0, 0, ry * 0.93, ry * 0.93, 0.0018, c.eyes ?? 0x4a2e1c, 2, 14);
    disc(e, 0, 0, ry * 0.45, ry * 0.45, 0.0023, 0x0b0806, 2, 10);
    disc(e, ry * 0.3, ry * 0.34, ry * 0.17, ry * 0.17, 0.0028, 0xffffff, 2, 8);
  }
  if (face.mouth) {
    const cm = new THREE.Color(0x7d3d36), mp = face.mouth, th = 0.0026;
    let prev = null;
    mp.forEach(([x, y, z], i) => {
      const xn = (i / (mp.length - 1)) * 2 - 1, taper = 0.35 + 0.65 * (1 - xn * xn);
      const a2 = vert(x, y + th * taper, z, 0, 1, cm, KIND.cloth, [xn, 0, 0, 4]), b2 = vert(x, y - th * taper, z, 0, 1, cm, KIND.cloth, [xn, 0, 0, 4]);
      if (prev) I.push(prev[0], prev[1], a2, prev[1], b2, a2);
      prev = [a2, b2];
    });
  }
  const n = P.length / 3;
  const g = new THREE.BufferGeometry();
  g.setAttribute('position', new THREE.BufferAttribute(new Float32Array(P), 3));
  g.setAttribute('normal', new THREE.BufferAttribute(new Float32Array(N), 3));
  g.setAttribute('color', new THREE.BufferAttribute(new Float32Array(col), 3));
  g.setAttribute('aKind', new THREE.BufferAttribute(new Float32Array(kinds), 1));
  g.setAttribute('aFace', new THREE.BufferAttribute(new Float32Array(fa), 4));
  g.setAttribute('skinIndex', new THREE.BufferAttribute(new Uint16Array(J), 4));
  g.setAttribute('skinWeight', new THREE.BufferAttribute(new Float32Array(W), 4));
  g.setIndex(new THREE.BufferAttribute(n > 65535 ? new Uint32Array(I) : new Uint16Array(I), 1));
  g.computeBoundingSphere();
  geoCache.set(key, g);
  return g;
}

// Скелет: поза привязки, цели для переноса позы с простого скелета, клипы.
const rigCache = {};
const DOWN = new THREE.Vector3(0, -1, 0);
function rigData(sex) {
  if (rigCache[sex]) return rigCache[sex];
  const R = PACK.rigs[sex], n = R.names.length, B = bin();
  const W = [], inv = [], wq = [], wp = [], lp = [], lq = [], ls = [], s = new THREE.Vector3();
  for (let i = 0; i < n; i++) {
    const m = new THREE.Matrix4().fromArray(R.bind, i * 16);
    W.push(m); inv.push(m.clone().invert());
    const p = new THREE.Vector3(), q = new THREE.Quaternion();
    m.decompose(p, q, s); wp.push(p); wq.push(q);
    const l = R.parent[i] < 0 ? m.clone() : inv[R.parent[i]].clone().multiply(m), a = new THREE.Vector3(), b = new THREE.Quaternion(), c = new THREE.Vector3();
    l.decompose(a, b, c); lp.push(a); lq.push(b); ls.push(c);
  }
  const id = (name) => R.names.indexOf(name);
  // сторона +x модели это «R» простого скелета (он смотрит вдоль +z, плечо R стоит на +x)
  const plus = wp[id('UpperArm.L')].x > 0 ? 'L' : 'R', minus = plus === 'L' ? 'R' : 'L';
  const side = { R: plus, L: minus };
  // цель кости: как она должна стоять, когда простой скелет в покое (руки и ноги вниз)
  const aim = (bone, child) => new THREE.Quaternion().setFromUnitVectors(wp[id(child)].clone().sub(wp[id(bone)]).normalize(), DOWN).multiply(wq[id(bone)]);
  const map = {};
  for (const k of ['R', 'L']) {
    const sfx = '.' + side[k];
    map['sh' + k] = [id('UpperArm' + sfx), aim('UpperArm' + sfx, 'LowerArm' + sfx)];
    map['el' + k] = [id('LowerArm' + sfx), aim('LowerArm' + sfx, 'Wrist' + sfx)];
    map['hip' + k] = [id('UpperLeg' + sfx), aim('UpperLeg' + sfx, 'LowerLeg' + sfx)];
    map['kn' + k] = [id('LowerLeg' + sfx), aim('LowerLeg' + sfx, 'Foot' + sfx)];
    map['wr' + k] = [id('Wrist' + sfx), aim('LowerArm' + sfx, 'Wrist' + sfx).multiply(wq[id('LowerArm' + sfx)].clone().invert()).multiply(wq[id('Wrist' + sfx)])];
  }
  // пальцы: ось сгиба в осях самой кости (в позе привязки пальцы вытянуты вдоль x, ладонь вниз)
  const fingers = { R: [], L: [] };
  for (const k of ['R', 'L']) for (const f of ['Index', 'Middle', 'Ring', 'Pinky']) for (let j = 1; j <= 3; j++) {
    const i = id(f + j + '.' + side[k]); if (i < 0) continue;
    fingers[k].push([i, new THREE.Vector3(0, 0, k === 'R' ? -1 : 1).applyQuaternion(wq[i].clone().invert()), j, 'IMRP'.indexOf(f[0])]);
  }
  for (const k of ['R', 'L']) for (let j = 1; j <= 2; j++) {
    const i = id('Thumb' + j + '.' + side[k]); if (i >= 0) fingers[k].push([i, new THREE.Vector3(0, k === 'R' ? 1 : -1, 0).applyQuaternion(wq[i].clone().invert()), j, 4]);
  }
  // руки для постановки кисти на опору: длины костей и кости кисти (запястье первым, родители раньше детей)
  const arm = {};
  for (const k of ['R', 'L']) {
    const sh = map['sh' + k][0], el = map['el' + k][0], wr = map['wr' + k][0], set = [wr];
    for (let i = 0; i < n; i++) if (i !== wr && set.includes(R.parent[i])) set.push(i);
    arm[k] = { sh, el, wr, set, l1: wp[el].distanceTo(wp[sh]), l2: wp[wr].distanceTo(wp[el]), a2: lp[wr].clone().normalize(), rel: wq[el].clone().invert().multiply(wq[wr]).invert(), tip: id('Middle4.' + side[k]) };
  }
  const clips = {};
  for (const [name, c] of Object.entries(PACK.clips[sex])) clips[name] = { n: c.n, dur: c.dur, q: new Int16Array(B.buffer, c.q, c.n * n * 4), tb: c.tb, tr: new Float32Array(B.buffer, c.tr, c.n * c.tb.length * 3) };
  // стопы в модели висят на корне (их вела обратная кинематика): сидящему ставим их по голени сами
  const feet = [];
  for (const sfx of ['.L', '.R']) for (const b of ['Foot', 'PT']) {
    const i = id(b + sfx), ll = id('LowerLeg' + sfx), iq = wq[ll].clone().invert();
    feet.push([i, ll, iq.clone().multiply(wq[i]), wp[i].clone().sub(wp[ll]).applyQuaternion(iq)]);
  }
  return (rigCache[sex] = { n, names: R.names, parent: R.parent, inv, wq, wp, lp, lq, ls, map, fingers, clips, feet, arm, id, hips: id('Hips'), body: id('Body'), torso: id('Torso'), head: id('Head'), neck: id('Neck'), chest: id('Chest'), hand: id('Wrist.' + plus), legY: wp[id('UpperLeg.' + plus)].y });
}

// Материал людей: цвет по вершинам, у кожи, ткани, волос и обуви своя шероховатость и свой мягкий отсвет по краю.
// uTint и uWhite повторяют поведение мебели этажа: фигура белая, пока этаж показан макетом.
export function personMaterial() {
  const m = new THREE.MeshStandardMaterial({ vertexColors: true, roughness: 0.82, metalness: 0 });
  const uni = m.userData.uni = { uTint: { value: 1 }, uWhite: { value: 0 }, uBlink: { value: 0 }, uFace: { value: new THREE.Vector4(0, 0, 0.5, 0.1) }, uGaze: { value: new THREE.Vector2() } };
  m.onBeforeCompile = (s) => {
    Object.assign(s.uniforms, uni);
    s.vertexShader = s.vertexShader
      .replace('#include <common>', '#include <common>\nattribute float aKind; attribute vec4 aFace; uniform float uBlink; uniform vec4 uFace; uniform vec2 uGaze; varying float vKind;')
      .replace('#include <begin_vertex>', `#include <begin_vertex>
        vKind = aKind;
        // мимика: uFace = (наклон бровей, подъём бровей, улыбка, прищур); aFace.w: 1 бровь, 2 радужка и зрачок, 3 белок, 4 рот
        float fBrow = step(.5, aFace.w)*(1.-step(1.5, aFace.w)), fEye = step(1.5, aFace.w)*(1.-step(3.5, aFace.w)), fPup = step(1.5, aFace.w)*(1.-step(2.5, aFace.w)), fMouth = step(3.5, aFace.w);
        float ba = uFace.x*aFace.z, bc = cos(ba), bs = sin(ba);
        transformed.xy += fBrow*(vec2(aFace.x*bc - aFace.y*bs, aFace.x*bs + aFace.y*bc) - aFace.xy + vec2(0., uFace.y));
        transformed.xy += fPup*uGaze;
        transformed.y -= fEye*aFace.y*max(uBlink, uFace.w*step(0., aFace.y)); // прищур опускает только верх глаза
        transformed.y += fMouth*uFace.z*(aFace.x*aFace.x - .35)*.0045;`);
    s.fragmentShader = s.fragmentShader
      .replace('#include <common>', '#include <common>\nuniform float uTint; uniform float uWhite; varying float vKind;')
      .replace('#include <color_fragment>', '#include <color_fragment>\ndiffuseColor.rgb = mix(vec3(0.90,0.895,0.88), diffuseColor.rgb, uTint*(1.-uWhite));')
      .replace('#include <roughnessmap_fragment>', `#include <roughnessmap_fragment>
        float kSkin = 1.-step(.5, vKind), kHair = step(1.5, vKind)*(1.-step(2.5, vKind)), kEye = step(2.5, vKind)*(1.-step(3.5, vKind)), kShoe = step(3.5, vKind);
        float kCloth = 1.-kSkin-kHair-kEye-kShoe;
        roughnessFactor = mix(mix(mix(mix(roughnessFactor, .6, kSkin), .5, kHair), .25, kEye), .45, kShoe);`)
      .replace('#include <opaque_fragment>', `float rim = pow(1.-saturate(dot(normalize(vViewPosition), normal)), 3.);
        vec3 lit = reflectedLight.directDiffuse + reflectedLight.indirectDiffuse;
        outgoingLight += lit*rim*(kSkin*vec3(.55,.24,.16) + kCloth*vec3(.22) + kHair*vec3(.3,.26,.2))*uTint*(1.-uWhite);
        #include <opaque_fragment>`);
  };
  m.customProgramCacheKey = () => 'person4';
  return m;
}

const qA = new THREE.Quaternion(), qB = new THREE.Quaternion(), qC = new THREE.Quaternion(), eu = new THREE.Euler(), v1 = new THREE.Vector3(), v2 = new THREE.Vector3(), UP = new THREE.Vector3(0, 1, 0);
const nodeQ = (node, out) => out.setFromEuler(eu.copy(node.rotation));
// мимика: [наклон бровей (минус: внутренние концы вверх, взгляд мягче), подъём бровей, улыбка, прищур]
export const MOODS = { calm: [-0.1, 0.0015, 0.8, 0.05], focus: [-0.03, 0, 0.25, 0.1], wait: [-0.14, 0.004, 1, 0], error: [-0.36, 0.0045, -1.1, 0] };
const SEAT_Y = 0.6; // высота тазобедренного сустава сидящего, м

// Точки кисти для постановки на опору: вершины, которые ведёт запястье или палец, в осях своей кости.
const probeCache = new Map();
function handProbes(kind, colors, D) {
  if (probeCache.has(kind)) return probeCache.get(kind);
  const g = personGeometry(kind, colors, 0), pos = g.attributes.position, si = g.attributes.skinIndex, sw = g.attributes.skinWeight, out = { R: [], L: [] };
  for (let v = 0; v < pos.count; v++) {
    let b = 0, w = -1;
    for (let j = 0; j < 4; j++) { const x = sw.getComponent(v, j); if (x > w) { w = x; b = si.getComponent(v, j); } }
    for (const k of ['R', 'L']) if (D.arm[k].set.includes(b)) out[k].push([b, new THREE.Vector3().fromBufferAttribute(pos, v).applyMatrix4(D.inv[b])]);
  }
  probeCache.set(kind, out);
  return out;
}
// высота опоры под точкой (метры, оси человека): клавиатура, стол или ничего
function supportY(sup, x, z) {
  const kb = sup.kb;
  if (kb && x >= kb.x0 && x <= kb.x1 && z >= kb.z0 && z <= kb.z1) return kb.y0 + (kb.y1 - kb.y0) * (z - kb.z0) / (kb.z1 - kb.z0);
  return z >= sup.edge && Math.abs(x) <= sup.half ? sup.desk : -1e9;
}
const GAP = 0.003; // зазор между кистью и опорой, м
const mA = new THREE.Matrix4(), mB = new THREE.Matrix4();
const AXZ = new THREE.Vector3(0, 0, 1), Qh = new THREE.Quaternion(), vS = new THREE.Vector3(), vT = new THREE.Vector3(), vE = new THREE.Vector3(), vD = new THREE.Vector3(), vP = new THREE.Vector3();
// угол сгиба сустава пальца: расслаблен, сжат или печатает (press 0..1: насколько палец нажал)
const fingerAngle = (fi, joint, curl, typing, press) => (fi === 4 ? 0.25 + curl * 0.3 : typing ? (joint === 1 ? 0.3 + 0.042 * press : 0.26 + 0.024 * press) : curl * (joint === 1 ? 0.9 : 1.1));

export { supportY };
export class Rig {
  constructor(kind, colors) {
    const M = MODELS[kind];
    this.kind = kind; this.scale = M.h;
    const D = this.D = rigData(M.sex);
    this.bones = D.names.map((name, i) => { const b = new THREE.Bone(); b.name = name; b.position.copy(D.lp[i]); b.quaternion.copy(D.lq[i]); b.scale.copy(D.ls[i]); return b; });
    D.parent.forEach((p, i) => { if (p >= 0) this.bones[p].add(this.bones[i]); });
    this.material = personMaterial();
    this.colors = colors; this.hi = false;
    this.mesh = new THREE.SkinnedMesh(personGeometry(kind, colors, 0), this.material);
    this.mesh.castShadow = true; this.mesh.receiveShadow = true; this.mesh.frustumCulled = false;
    this.mesh.add(this.bones[0]);
    this.mesh.bind(new THREE.Skeleton(this.bones, D.inv.map((m) => m.clone())), new THREE.Matrix4());
    this.root = new THREE.Group();
    this.root.add(this.mesh);
    // опора для предмета в руке: стоит в кисти, оси как у предплечья простого скелета
    this.hand = new THREE.Object3D();
    this.hand.quaternion.copy(D.map.wrR[1]).invert();
    this.hand.scale.setScalar(1 / M.h);
    this.bones[D.hand].add(this.hand);
    this.lq = D.lq.map((q) => q.clone()); this.wq = D.wq.map((q) => q.clone()); this.wp = D.wp.map((v) => v.clone()); this.ov = new Array(D.n).fill(null);
    this.tq = {}; for (const k in D.map) this.tq[k] = new THREE.Quaternion();
    this.addT = new THREE.Quaternion(); this.addH = new THREE.Quaternion();
    this.probes = handProbes(kind, colors, D);
    this.hq = D.names.map(() => new THREE.Quaternion()); this.hp = D.names.map(() => new THREE.Vector3()); this.refQ = new Array(D.n).fill(null); this.refS = D.names.map(() => new THREE.Quaternion());
  }
  get uniforms() { return this.material.userData.uni; }
  // вблизи сглаженная сетка (вчетверо больше треугольников), дальше исходная с гладкими нормалями
  lod(hi) { if (hi === this.hi) return; this.hi = hi; this.mesh.geometry = personGeometry(this.kind, this.colors, hi ? 1 : 0); }
  sample(clip, time) {
    const D = this.D, c = D.clips[clip], n = D.n, x = (((time / c.dur) % 1) + 1) % 1 * c.n, f0 = Math.floor(x) % c.n, f1 = (f0 + 1) % c.n, k = x - Math.floor(x);
    for (let i = 0; i < n; i++) {
      const a = (f0 * n + i) * 4, b = (f1 * n + i) * 4;
      qA.set(c.q[a], c.q[a + 1], c.q[a + 2], c.q[a + 3]); qB.set(c.q[b], c.q[b + 1], c.q[b + 2], c.q[b + 3]);
      if (qA.dot(qB) < 0) qB.set(-qB.x, -qB.y, -qB.z, -qB.w);
      this.lq[i].set(qA.x + (qB.x - qA.x) * k, qA.y + (qB.y - qA.y) * k, qA.z + (qB.z - qA.z) * k, qA.w + (qB.w - qA.w) * k).normalize();
    }
    const m = c.tb.length;
    for (let j = 0; j < m; j++) { const a = (f0 * m + j) * 3, b = (f1 * m + j) * 3; this.bones[c.tb[j]].position.set(c.tr[a] + (c.tr[b] - c.tr[a]) * k, c.tr[a + 1] + (c.tr[b + 1] - c.tr[a + 1]) * k, c.tr[a + 2] + (c.tr[b + 2] - c.tr[a + 2]) * k); }
  }
  // p: Person из interior.js, уже посчитавший позу простого скелета на время t
  pose(p, t) {
    const D = this.D, { lq, wq, wp, ov, bones } = this, n = D.n, nd = p.n;
    this.root.position.copy(p.root.position); this.root.rotation.y = p.root.rotation.y;
    const hidden = p.root.scale.x === 0;
    this.root.visible = !hidden;
    if (hidden) return;
    this.root.scale.setScalar(this.scale * p.root.scale.x);
    ov.fill(null);
    const walking = !!p.walking, seated = p.seated && !walking;
    if (walking) this.sample('walk', t * 1.25 + p.ph);
    else if (seated) {
      for (let i = 0; i < n; i++) { lq[i].copy(D.lq[i]); bones[i].position.copy(D.lp[i]); }
      // таз на высоте сиденья (ноги в модели растут из кости Body)
      v1.copy(D.wp[D.body]); v1.y += SEAT_Y / this.scale - D.legY; v1.x += p.pelvis.position.x / this.scale;
      bones[D.body].position.copy(v1.applyMatrix4(D.inv[D.parent[D.body]]));
    } else this.sample('idle', t * 0.8 + p.ph * 3);
    if (!walking) {
      // повороты простого скелета в осях человека
      const sp = nodeQ(p.spine, this.addT), hd = nodeQ(p.head, qC);
      this.addH.copy(sp).multiply(hd).multiply(qA.copy(sp).invert()); // поворот головы поверх корпуса
      for (const k of ['R', 'L']) {
        const sh = this.tq['sh' + k].copy(sp).multiply(nodeQ(nd['sh' + k], qA));
        const el = this.tq['el' + k].copy(sh).multiply(nodeQ(nd['el' + k], qA));
        this.tq['wr' + k].copy(el); if (p.wrist) this.tq['wr' + k].multiply(qA.setFromEuler(eu.set(p.wrist[k][0], p.wrist[k][1], p.wrist[k][2])));
        if (!p.free) for (const j of ['sh', 'el', 'wr']) ov[D.map[j + k][0]] = this.tq[j + k].multiply(D.map[j + k][1]);
        if (seated) {
          const hip = this.tq['hip' + k].copy(nodeQ(nd['hip' + k], qA));
          this.tq['kn' + k].copy(hip).multiply(nodeQ(nd['kn' + k], qA));
          for (const j of ['hip', 'kn']) ov[D.map[j + k][0]] = this.tq[j + k].multiply(D.map[j + k][1]);
        }
        // пальцы: расслаблены, сжаты вокруг предмета или печатают
        const curl = p.curl ? p.curl[k] : 0.25, typing = !!p.typing;
        for (const [i, axis, joint, fi] of D.fingers[k]) {
          const press = typing ? Math.max(0, Math.sin(t * (9 + fi * 1.7) + p.ph + fi * 2.1 + (k === 'R' ? 0 : 1.3))) : 0;
          lq[i].copy(D.lq[i]).multiply(qA.setFromAxisAngle(axis, fingerAngle(fi, joint, curl, typing, press)));
          // высота кисти считается по нажатому пальцу: тогда кисть не прыгает в такт пальцам
          this.refQ[i] = typing ? this.refS[i].copy(D.lq[i]).multiply(qA.setFromAxisAngle(axis, fingerAngle(fi, joint, curl, true, 1))) : null;
        }
      }
    }
    // проход по костям от корня: поворот в осях человека, цели заменяют поворот из клипа
    const tI = D.torso, hI = D.head;
    for (let i = 0; i < n; i++) {
      const par = D.parent[i];
      if (par < 0) wq[i].copy(lq[i]); else wq[i].multiplyQuaternions(wq[par], lq[i]);
      let set = false;
      if (ov[i]) { wq[i].copy(ov[i]); set = true; }
      else if (!walking && i === tI) { wq[i].premultiply(this.addT); set = true; }
      else if (!walking && i === hI) { wq[i].premultiply(this.addH); set = true; }
      if (set && par >= 0) lq[i].copy(qA.copy(wq[par]).invert()).multiply(wq[i]);
      bones[i].quaternion.copy(lq[i]);
      if (par < 0) wp[i].copy(bones[i].position); else wp[i].copy(bones[i].position).applyQuaternion(wq[par]).add(wp[par]);
    }
    if (seated) for (const [i, ll, rq, rp] of D.feet) {
      const par = D.parent[i];
      wq[i].multiplyQuaternions(wq[ll], rq); wp[i].copy(rp).applyQuaternion(wq[ll]).add(wp[ll]);
      qA.copy(wq[par]).invert();
      bones[i].quaternion.copy(qA).multiply(wq[i]); bones[i].position.copy(wp[i]).sub(wp[par]).applyQuaternion(qA);
    }
    // кисти на опоре: стол и клавиатура
    if (!walking && p.reach) for (const k of ['R', 'L']) if (p.reach[k] && (p.reach[k].pos || p.support)) this.reachArm(k, p.reach[k], p.support);
    // моргание: раз в несколько секунд, у каждого в своё время
    const bl = ((t * 0.23 + p.ph * 0.37) % 1 + 1) % 1;
    this.uniforms.uBlink.value = bl < 0.035 ? 0.92 * Math.sin((bl / 0.035) * Math.PI) : 0;
    // мимика по состоянию: спокоен, сосредоточен, ждёт, ошибка; меняется плавно
    const F = MOODS[p.mood] || MOODS.calm, uf = this.uniforms.uFace.value;
    uf.x += (F[0] - uf.x) * 0.2; uf.y += (F[1] - uf.y) * 0.2; uf.z += (F[2] - uf.z) * 0.2; uf.w += (F[3] - uf.w) * 0.2;
    // взгляд: за работой зрачки смотрят на экран (он сбоку, со стороны lookY) и чуть вниз, иначе слегка гуляют
    this.uniforms.uGaze.value.set((p.typing ? Math.sign(p.lookY || 0) * 0.0026 : 0) + Math.sin(t * 0.6 + p.ph * 2.3) * (p.typing ? 0.0008 : 0.0022), (p.typing ? -0.0016 : 0) + Math.sin(t * 0.43 + p.ph) * 0.0008);
    // дыхание: грудь чуть шире на вдохе
    const br = 1 + 0.014 * Math.sin(t * 1.5 + p.ph);
    bones[D.chest].scale.set(D.ls[D.chest].x * br, D.ls[D.chest].y, D.ls[D.chest].z * (1 + (br - 1) * 1.6));
    this.root.updateMatrixWorld(true);
  }
  // Ставит кисть на опору. r: { x, z: куда приходит кончик среднего пальца (метры, оси человека), toe: доворот внутрь,
  // pitch: наклон пальцев вниз }. Кисть лежит ладонью вниз; её высота берётся по самой низкой точке кисти над столом
  // или клавиатурой, локоть находится по длинам костей.
  reachArm(k, r, sup) {
    const D = this.D, A = D.arm[k], { wq, wp, lq, bones, hq, hp } = this, sc = this.scale, sgn = k === 'R' ? 1 : -1;
    if (r.pos) {
      // кисть задана прямо: куда смотрят пальцы (dir) и ладонь (palm), где запястье (pos, метры)
      v1.set(r.dir[0], r.dir[1], r.dir[2]).normalize(); v2.set(r.palm[0], r.palm[1], r.palm[2]); v2.addScaledVector(v1, -v2.dot(v1)).normalize();
      mA.makeBasis(v1, v2, vP.crossVectors(v1, v2));
      v1.set(sgn, 0, 0); v2.set(0, -1, 0); mB.makeBasis(v1, v2, vP.crossVectors(v1, v2));
      Qh.setFromRotationMatrix(mA.multiply(mB.transpose())).multiply(D.wq[A.wr]);
      vT.set(r.pos[0] / sc, r.pos[1] / sc, r.pos[2] / sc);
      return this.solveArm(A, sgn, vT);
    }
    Qh.setFromAxisAngle(UP, -sgn * (Math.PI / 2 + r.toe)).multiply(qA.setFromAxisAngle(AXZ, -sgn * r.pitch)).multiply(D.wq[A.wr]);
    hq[A.wr].copy(Qh); hp[A.wr].set(0, 0, 0);
    for (let j = 1; j < A.set.length; j++) {
      const i = A.set[j], par = D.parent[i];
      hq[i].multiplyQuaternions(hq[par], this.refQ[i] || lq[i]); hp[i].copy(bones[i].position).applyQuaternion(hq[par]).add(hp[par]);
    }
    const wx = r.x / sc - hp[A.tip].x, wz = r.z / sc - hp[A.tip].z;
    let wy = -1e9;
    for (const [b, v] of this.probes[k]) {
      vP.copy(v).applyQuaternion(hq[b]).add(hp[b]);
      const y = supportY(sup, (wx + vP.x) * sc, (wz + vP.z) * sc);
      if (y > -1e8) wy = Math.max(wy, (y + GAP) / sc - vP.y);
    }
    if (wy < -1e8) return;
    this.solveArm(A, sgn, vT.set(wx, wy, wz));
  }
  // локоть: две кости известной длины от плеча до запястья (vT), сгиб вниз и наружу; кисть встаёт как Qh
  solveArm(A, sgn, vT) {
    const D = this.D, { wq, wp, lq, bones } = this;
    vS.copy(wp[A.sh]); vD.subVectors(vT, vS);
    const max = (A.l1 + A.l2) * 0.995;
    if (vD.length() > max) {
      const hor = Math.hypot(vD.x, vD.z), left = max * max - vD.y * vD.y;
      if (left > 0 && hor > 1e-6) { const f = Math.sqrt(left) / hor; vD.x *= f; vD.z *= f; } else vD.setLength(max);
      vT.addVectors(vS, vD);
    }
    const d = Math.max(vD.length(), Math.abs(A.l1 - A.l2) + 1e-4), a = (A.l1 * A.l1 - A.l2 * A.l2 + d * d) / (2 * d), h = Math.sqrt(Math.max(0, A.l1 * A.l1 - a * a));
    vD.normalize();
    v1.set(sgn * 0.6, -1, -0.35); v1.addScaledVector(vD, -v1.dot(vD)).normalize();
    vE.copy(vS).addScaledVector(vD, a).addScaledVector(v1, h);
    // плечо и предплечье доворачиваются из своей позы кратчайшим поворотом
    v1.subVectors(wp[A.el], wp[A.sh]).normalize(); v2.subVectors(vE, vS).normalize();
    wq[A.sh].premultiply(qA.setFromUnitVectors(v1, v2));
    v1.subVectors(wp[A.wr], wp[A.el]).normalize(); v2.subVectors(vT, vE).normalize();
    wq[A.el].premultiply(qA.setFromUnitVectors(v1, v2));
    // предплечье докручивается вдоль своей оси за кистью, чтобы запястье не перекручивалось
    qA.copy(wq[A.el]).invert().multiply(Qh).multiply(A.rel);
    const dot = qA.x * A.a2.x + qA.y * A.a2.y + qA.z * A.a2.z, sg = qA.w < 0 ? -1 : 1;
    qB.set(A.a2.x * dot * sg, A.a2.y * dot * sg, A.a2.z * dot * sg, qA.w * sg).normalize();
    qC.set(0, 0, 0, 1).slerp(qB, 0.7);
    wq[A.el].multiply(qC);
    wq[A.wr].copy(Qh);
    for (const i of [A.sh, A.el, A.wr]) { lq[i].copy(qA.copy(wq[D.parent[i]]).invert()).multiply(wq[i]); bones[i].quaternion.copy(lq[i]); }
    wp[A.el].copy(vE); wp[A.wr].copy(vT);
  }
  dispose() { this.root.removeFromParent(); this.mesh.skeleton.dispose(); this.material.dispose(); }
}

// прогрев: сетки всех ролей строятся заранее, по одной за вызов. true, когда всё готово
export function warm(looks, smooth) {
  for (let lv = 0; lv <= smooth; lv++) for (const [kind, c] of looks) {
    const key = [kind, lv, c.top, c.bottom, c.hair, c.skin, c.shoes, c.tie].join();
    if (!geoCache.has(key)) { personGeometry(kind, c, lv); return false; }
  }
  return true;
}
