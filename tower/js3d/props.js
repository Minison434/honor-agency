// Вещи крупного плана: монитор с экраном, клавиатура, мышь, кресло, растения, кружка, лампа, бумаги, рамы на стене.
// Всё собрано кодом из гладких тел (скругления, тела вращения, изогнутые листья) и рисуется на открытом этаже
// вместо макетных примитивов: один вызов на вид вещи (instancing). У каждой вершины свой вид материала:
// пластик, дерево, ткань, металл, керамика, лист, экран, печать. Экраны и бумаги берут картинку из общего атласа.
import * as THREE from 'three';
import { RoundedBoxGeometry } from 'three/examples/jsm/geometries/RoundedBoxGeometry.js';
import { rng, canvasTex } from './util.js';

export const K = { paint: 0, wood: 1, fabric: 2, metal: 3, gloss: 4, leaf: 5, screen: 6, print: 7, glow: 8 };

/* ---------- сборщик: тела складываются в одну сетку ---------- */
class Mesher {
  constructor() { this.pos = []; this.nor = []; this.uv = []; this.col = []; this.prop = []; this.idx = []; }
  // o: p положение, r поворот (Эйлер YXZ), s масштаб, c цвет, k вид материала, t красится ли цветом экземпляра, hdr яркость
  add(geo, o = {}) {
    const m = new THREE.Matrix4().compose(new THREE.Vector3(...(o.p || [0, 0, 0])), new THREE.Quaternion().setFromEuler(new THREE.Euler(...(o.r || [0, 0, 0]), 'YXZ')), typeof o.s === 'number' ? new THREE.Vector3(o.s, o.s, o.s) : new THREE.Vector3(...(o.s || [1, 1, 1])));
    const nm = new THREE.Matrix3().getNormalMatrix(m), c = new THREE.Color(o.c ?? 0xffffff).multiplyScalar(o.hdr || 1), base = this.pos.length / 3;
    const P = geo.attributes.position, N = geo.attributes.normal, U = geo.attributes.uv, v = new THREE.Vector3();
    for (let i = 0; i < P.count; i++) {
      v.fromBufferAttribute(P, i).applyMatrix4(m); this.pos.push(v.x, v.y, v.z);
      v.fromBufferAttribute(N, i).applyMatrix3(nm).normalize(); this.nor.push(v.x, v.y, v.z);
      if (U && o.uv) this.uv.push(U.getX(i), U.getY(i)); else this.uv.push(0, 0);
      this.col.push(c.r, c.g, c.b); this.prop.push(o.k || 0, o.t ? 1 : 0);
    }
    if (geo.index) for (let i = 0; i < geo.index.count; i++) this.idx.push(geo.index.getX(i) + base);
    else for (let i = 0; i < P.count; i++) this.idx.push(base + i);
    return this;
  }
  build() {
    const g = new THREE.BufferGeometry();
    g.setAttribute('position', new THREE.Float32BufferAttribute(this.pos, 3));
    g.setAttribute('normal', new THREE.Float32BufferAttribute(this.nor, 3));
    g.setAttribute('uv', new THREE.Float32BufferAttribute(this.uv, 2));
    g.setAttribute('color', new THREE.Float32BufferAttribute(this.col, 3));
    g.setAttribute('aProp', new THREE.Float32BufferAttribute(this.prop, 2));
    g.setIndex(this.idx);
    g.computeBoundingSphere();
    return g;
  }
}
const rb = (w, h, d, r = 0.01, seg = 2) => new RoundedBoxGeometry(w, h, d, seg, Math.min(r, w / 2 - 1e-4, h / 2 - 1e-4, d / 2 - 1e-4));
const cyl = (r0, r1, h, seg = 20) => new THREE.CylinderGeometry(r0, r1, h, seg);
const lathe = (pts, seg = 28) => { const g = new THREE.LatheGeometry(pts.map(([x, y]) => new THREE.Vector2(x, y)), seg); g.computeVertexNormals(); return g; };
const quad = (w, h) => new THREE.PlaneGeometry(w, h);

// Лист: вытянутая пластина с заострённым концом, прогибом по длине и складкой вдоль жилки. Двусторонний.
function leafGeo(len, wid, bend, fold, nu = 7) {
  const pos = [], idx = [];
  let y = 0, z = 0;
  for (let i = 0; i <= nu; i++) {
    const t = i / nu, w = wid * Math.pow(Math.sin(Math.PI * Math.min(1, t * 0.97 + 0.03)), 0.8) * (1 - 0.25 * t), a = bend * t * t;
    if (i) { y += (len / nu) * Math.cos(a); z += (len / nu) * Math.sin(a); }
    pos.push(-w, y, z + fold * w, 0, y, z, w, y, z + fold * w);
    if (i) { const b = i * 3, p = b - 3; idx.push(p, p + 1, b, p + 1, b + 1, b, p + 1, p + 2, b + 1, p + 2, b + 2, b + 1); }
  }
  const front = new THREE.BufferGeometry();
  front.setAttribute('position', new THREE.Float32BufferAttribute(pos, 3)); front.setIndex(idx); front.computeVertexNormals();
  const n = pos.length / 3, P = [...pos, ...pos], N = [...front.attributes.normal.array, ...Array.from(front.attributes.normal.array, (v) => -v)], I = [...idx];
  for (let i = 0; i < idx.length; i += 3) I.push(idx[i] + n, idx[i + 2] + n, idx[i + 1] + n);
  const g = new THREE.BufferGeometry();
  g.setAttribute('position', new THREE.Float32BufferAttribute(P, 3)); g.setAttribute('normal', new THREE.Float32BufferAttribute(N, 3)); g.setIndex(I);
  return g;
}
// гнутая трубка по точкам
function tube(pts, r, seg = 8) { return new THREE.TubeGeometry(new THREE.CatmullRomCurve3(pts.map((p) => new THREE.Vector3(...p))), pts.length * 4, r, seg, false); }
// поворот, который ставит ось +y вдоль направления dir, как Эйлер YXZ
function aimY(dir) { const e = new THREE.Euler().setFromQuaternion(new THREE.Quaternion().setFromUnitVectors(new THREE.Vector3(0, 1, 0), new THREE.Vector3(...dir).normalize()), 'YXZ'); return [e.x, e.y, e.z]; }

export const CONSOLE_TOP = 1.06, ROUND_TOP = 1.025; // высота верха пульта и круглого стола: опора для рук
const INK = 0x1d1f23, STEEL = 0x9a9fa6, POT = 0xe4ddd0, LEAF = [0x2f6b3f, 0x3f7d48, 0x4c8a4f, 0x2a5d3a];

/* ---------- вещи. Начало координат на опоре (пол или стол), человек сидит со стороны -z ---------- */
const MAKE = {
  // монитор 24": экран смотрит в -z
  monitor() {
    const m = new Mesher(), W = 0.56, H = 0.33;
    m.add(rb(0.24, 0.012, 0.17, 0.006), { p: [0, 0.006, 0.02], c: 0x2a2c31, k: K.metal });
    m.add(rb(0.045, 0.2, 0.018, 0.006), { p: [0, 0.1, 0.045], c: 0x2a2c31, k: K.metal, r: [-0.12, 0, 0] });
    m.add(rb(0.1, 0.1, 0.03, 0.008), { p: [0, 0.27, 0.028], c: 0x23252a, k: K.paint });
    m.add(rb(W, H, 0.022, 0.008), { p: [0, 0.19 + H / 2, 0], c: 0x17181b, k: K.paint });
    m.add(quad(W - 0.018, H - 0.03), { p: [0, 0.19 + H / 2 + 0.006, -0.0115], r: [0, Math.PI, 0], k: K.screen, uv: true, t: 1 });
    m.add(rb(0.03, 0.004, 0.002, 0.001), { p: [0, 0.19 + 0.011, -0.0118], c: 0x8a8d92, k: K.metal });
    return m.build();
  },
  keyboard() {
    const m = new Mesher();
    m.add(rb(0.44, 0.012, 0.14, 0.006), { p: [0, 0.008, 0], c: 0xc9ccd1, k: K.metal, r: [0.05, 0, 0] });
    const rows = [9, 12, 13, 14, 14]; // ряд с пробелом ближний к человеку (+z) и самый низкий
    rows.forEach((n, r) => {
      const z = 0.052 - r * 0.026, y = 0.0165 + (0.052 - z) * 0.05 + 0.003;
      let x = -0.207;
      for (let i = 0; i < n; i++) {
        let w = 0.0255;
        if (r === 0) w = i === 4 ? 0.15 : 0.031; else if (i === 0 || i === n - 1) w = (0.414 - (n - 2) * 0.0295) / 2 - 0.004;
        m.add(new THREE.BoxGeometry(w, 0.006, 0.021), { p: [x + w / 2, y, z], c: (r + i) % 9 === 3 || (r === 0 && i === 4) ? 0x3a3d43 : 0x2b2d32, k: K.paint });
        x += w + 0.004;
      }
    });
    return m.build();
  },
  mouse() {
    const m = new Mesher(), g = new THREE.SphereGeometry(0.5, 18, 10, 0, Math.PI * 2, 0, Math.PI / 2);
    m.add(rb(0.24, 0.003, 0.2, 0.0014, 1), { p: [0, 0.0015, 0], c: 0x30343b, k: K.fabric });
    m.add(g, { p: [0.01, 0.003, 0.005], s: [0.06, 0.07, 0.105], c: 0x202226, k: K.gloss });
    m.add(rb(0.008, 0.004, 0.018, 0.002, 1), { p: [0.01, 0.0355, 0.025], c: 0x6a6e75, k: K.metal });
    return m.build();
  },
  // рабочее кресло: спинка со стороны -z, обивка красится цветом экземпляра
  chair() {
    const m = new Mesher();
    for (let i = 0; i < 5; i++) {
      const a = (i / 5) * Math.PI * 2 + 0.3, c = Math.cos(a), s = Math.sin(a);
      m.add(rb(0.05, 0.028, 0.3, 0.012, 1), { p: [s * 0.15, 0.075, c * 0.15], r: [0.08, a, 0], c: 0x25272c, k: K.metal });
      m.add(new THREE.SphereGeometry(0.03, 8, 6), { p: [s * 0.3, 0.03, c * 0.3], s: [0.8, 1, 1], c: 0x17181b, k: K.gloss });
    }
    m.add(cyl(0.045, 0.055, 0.05, 12), { p: [0, 0.09, 0], c: 0x25272c, k: K.metal });
    m.add(cyl(0.022, 0.022, 0.26, 10), { p: [0, 0.24, 0], c: 0xaab0b6, k: K.metal });
    m.add(cyl(0.035, 0.03, 0.09, 10), { p: [0, 0.375, 0], c: 0x25272c, k: K.metal });
    m.add(rb(0.3, 0.03, 0.3, 0.012, 1), { p: [0, 0.425, -0.01], c: 0x202226, k: K.paint });
    m.add(rb(0.5, 0.085, 0.48, 0.04, 3), { p: [0, 0.475, 0.01], c: 0xffffff, k: K.fabric, t: 1 });
    // спинка: гнутая подушка на кронштейне
    const back = rb(0.46, 0.56, 0.07, 0.035, 4), P = back.attributes.position;
    for (let i = 0; i < P.count; i++) { const x = P.getX(i), y = P.getY(i); P.setZ(i, P.getZ(i) + x * x * 0.75 - y * 0.1 + Math.max(0, -y - 0.05) * 0.25); }
    back.computeVertexNormals();
    m.add(back, { p: [0, 0.84, -0.24], c: 0xffffff, k: K.fabric, t: 1 });
    m.add(rb(0.07, 0.34, 0.03, 0.012, 1), { p: [0, 0.6, -0.245], r: [0.1, 0, 0], c: 0x202226, k: K.paint });
    m.add(rb(0.07, 0.03, 0.22, 0.012, 1), { p: [0, 0.435, -0.15], c: 0x202226, k: K.paint });
    for (const s of [-1, 1]) {
      m.add(rb(0.03, 0.2, 0.04, 0.01, 1), { p: [s * 0.27, 0.56, -0.04], c: 0x202226, k: K.paint });
      m.add(rb(0.03, 0.03, 0.1, 0.01, 1), { p: [s * 0.255, 0.46, -0.04], r: [0, 0, 0], s: [1.6, 1, 1], c: 0x202226, k: K.paint });
      m.add(rb(0.06, 0.028, 0.26, 0.012, 1), { p: [s * 0.27, 0.67, 0], c: 0x2b2d32, k: K.fabric });
    }
    return m.build();
  },
  // растение в напольном кашпо: стволы и листья по спирали
  plantBig() {
    const m = new Mesher(), r = rng(5);
    m.add(lathe([[0, 0], [0.15, 0], [0.165, 0.02], [0.2, 0.36], [0.205, 0.4], [0.185, 0.4], [0.18, 0.37], [0, 0.37]]), { c: POT, k: K.gloss });
    m.add(cyl(0.18, 0.18, 0.01, 24), { p: [0, 0.372, 0], c: 0x3a2c22, k: K.paint });
    for (let s = 0; s < 3; s++) {
      const a0 = s * 2.2 + 0.4, lean = 0.1 + s * 0.09, h = 1.15 - s * 0.26, pts = [];
      for (let i = 0; i <= 5; i++) { const t = i / 5; pts.push([Math.cos(a0) * lean * t * t * 1.4 + Math.cos(a0) * 0.03, 0.37 + h * t, Math.sin(a0) * lean * t * t * 1.4 + Math.sin(a0) * 0.03]); }
      m.add(tube(pts, 0.011 - s * 0.002, 6), { c: 0x5b4a32, k: K.wood });
      const n = 11 - s * 2;
      for (let i = 0; i < n; i++) {
        const t = 0.28 + (i / (n - 1)) * 0.72, k = Math.min(4, Math.floor(t * 5)), f = t * 5 - k, p0 = pts[k], p1 = pts[Math.min(5, k + 1)];
        const p = [p0[0] + (p1[0] - p0[0]) * f, p0[1] + (p1[1] - p0[1]) * f, p0[2] + (p1[2] - p0[2]) * f];
        const az = i * 2.4 + s + r() * 0.5, up = 0.25 + 0.75 * t - r() * 0.2, len = (0.3 - 0.1 * t) * (0.85 + r() * 0.3);
        const dir = [Math.cos(az) * Math.cos(up), Math.sin(up), Math.sin(az) * Math.cos(up)], e = new THREE.Euler(...aimY(dir), 'YXZ');
        const q = new THREE.Quaternion().setFromEuler(e).multiply(new THREE.Quaternion().setFromAxisAngle(new THREE.Vector3(0, 1, 0), Math.atan2(-dir[0], -dir[2]) - e.y + Math.PI));
        const e2 = new THREE.Euler().setFromQuaternion(q, 'YXZ');
        m.add(leafGeo(len, len * 0.27, 0.9 + r() * 0.5, 0.22), { p, r: [e2.x, e2.y, e2.z], c: LEAF[(i + s) % 4], k: K.leaf });
      }
    }
    return m.build();
  },
  // настольное растение: розетка листьев в небольшом горшке
  plantSmall() {
    const m = new Mesher(), r = rng(11);
    m.add(lathe([[0, 0], [0.045, 0], [0.05, 0.008], [0.068, 0.105], [0.071, 0.118], [0.06, 0.118], [0.058, 0.105], [0, 0.105]], 22), { c: 0xcf8f6a, k: K.paint });
    m.add(lathe([[0, 0], [0.075, 0], [0.08, 0.006], [0.06, 0.012], [0, 0.012]], 22), { p: [0, -0.001, 0], c: 0xcf8f6a, k: K.paint });
    m.add(cyl(0.059, 0.059, 0.006, 18), { p: [0, 0.106, 0], c: 0x3a2c22, k: K.paint });
    for (let i = 0; i < 17; i++) {
      const az = i * 2.4, ring = i / 16, up = 1.35 - ring * 1.0 + r() * 0.15, len = 0.1 + ring * 0.09 + r() * 0.02;
      const dir = [Math.cos(az) * Math.cos(up), Math.sin(up), Math.sin(az) * Math.cos(up)], e = new THREE.Euler(...aimY(dir), 'YXZ');
      const q = new THREE.Quaternion().setFromEuler(e), z = new THREE.Vector3(0, 0, 1).applyQuaternion(q);
      // лист лицом вверх: доворот вокруг своей оси, чтобы прогиб шёл вниз
      const want = new THREE.Vector3(0, -1, 0).projectOnPlane(new THREE.Vector3(...dir)).normalize(), tw = Math.atan2(new THREE.Vector3().crossVectors(z, want).dot(new THREE.Vector3(...dir)), z.dot(want));
      q.multiply(new THREE.Quaternion().setFromAxisAngle(new THREE.Vector3(0, 1, 0), tw));
      const e2 = new THREE.Euler().setFromQuaternion(q, 'YXZ');
      m.add(leafGeo(len, len * 0.3, 0.8 + ring * 0.8, 0.25, 6), { p: [Math.cos(az) * 0.012, 0.108, Math.sin(az) * 0.012], r: [e2.x, e2.y, e2.z], c: LEAF[i % 4], k: K.leaf });
    }
    return m.build();
  },
  // кружка: ручка со стороны +x, красится цветом экземпляра
  mug() {
    const m = new Mesher();
    m.add(lathe([[0, 0], [0.034, 0], [0.038, 0.004], [0.04, 0.09], [0.039, 0.094], [0.036, 0.094], [0.0355, 0.012], [0, 0.01]], 24), { c: 0xffffff, k: K.gloss, t: 1 });
    m.add(new THREE.TorusGeometry(0.024, 0.006, 8, 16, Math.PI * 1.15), { p: [0.04, 0.05, 0], r: [0, 0, -Math.PI * 0.575], c: 0xffffff, k: K.gloss, t: 1 });
    m.add(cyl(0.0352, 0.0352, 0.002, 20), { p: [0, 0.078, 0], c: 0x3b2417, k: K.gloss });
    return m.build();
  },
  // настольная лампа: плафон смотрит на стол в сторону -x
  lamp() {
    const m = new Mesher();
    m.add(lathe([[0, 0], [0.075, 0], [0.08, 0.006], [0.074, 0.014], [0.02, 0.02], [0, 0.02]], 24), { c: 0x25272c, k: K.metal });
    m.add(tube([[0, 0.018, 0], [0.02, 0.2, 0], [0.05, 0.36, 0], [0.03, 0.45, 0], [-0.06, 0.49, 0], [-0.13, 0.475, 0]], 0.007, 8), { c: 0xb08a4a, k: K.metal });
    const shade = lathe([[0.022, 0], [0.03, 0.012], [0.075, 0.1], [0.078, 0.102], [0.07, 0.096], [0.026, 0.008]], 24);
    m.add(shade, { p: [-0.125, 0.48, 0], r: [0, 0, 2.55], c: 0x2d5a5e, k: K.gloss });
    m.add(new THREE.SphereGeometry(0.03, 14, 10), { p: [-0.165, 0.42, 0], c: 0xffe2b0, k: K.glow, hdr: 3.2 });
    return m.build();
  },
  // стопка бумаг, сверху лист с текстом; рядом ручка
  papers() {
    const m = new Mesher();
    for (let i = 0; i < 5; i++) m.add(rb(0.21, 0.0016, 0.297, 0.0006, 1), { p: [i * 0.003 - 0.004, 0.001 + i * 0.0018, (i % 2) * 0.004], r: [0, (i - 2) * 0.035, 0], c: 0xf4f1ea, k: K.paint });
    m.add(quad(0.287, 0.2), { p: [0.008, 0.0102, 0], r: [-Math.PI / 2, 0.07, Math.PI / 2], k: K.print, uv: true });
    m.add(cyl(0.0045, 0.0045, 0.14, 10), { p: [0.15, 0.0045, 0.03], r: [Math.PI / 2, 0.5, 0], c: 0x25272c, k: K.gloss });
    m.add(cyl(0.0045, 0.001, 0.014, 10), { p: [0.15 + Math.sin(0.5) * 0.077, 0.0045, 0.03 + Math.cos(0.5) * 0.077], r: [Math.PI / 2, 0.5, 0], c: 0xb08a4a, k: K.metal });
    return m.build();
  },
  // блокнот на пружине
  notebook() {
    const m = new Mesher();
    m.add(rb(0.15, 0.012, 0.21, 0.003, 1), { p: [0, 0.006, 0], c: 0xffffff, k: K.fabric, t: 1 });
    m.add(rb(0.142, 0.002, 0.2, 0.0008, 1), { p: [0.003, 0.0125, 0], c: 0xf4f1ea, k: K.paint });
    for (let i = 0; i < 12; i++) m.add(new THREE.TorusGeometry(0.006, 0.001, 5, 10), { p: [-0.072, 0.008, -0.088 + i * 0.016], r: [0, Math.PI / 2, 0], c: STEEL, k: K.metal });
    return m.build();
  },
  // картина в раме на стене: рама и паспарту, плоскость картинки смотрит в -z
  frame() {
    const m = new Mesher(), W = 0.62, H = 0.82, f = 0.028;
    m.add(rb(W, f, 0.03, 0.004, 1), { p: [0, H / 2 - f / 2, 0], c: 0xffffff, k: K.wood, t: 1 });
    m.add(rb(W, f, 0.03, 0.004, 1), { p: [0, -H / 2 + f / 2, 0], c: 0xffffff, k: K.wood, t: 1 });
    for (const s of [-1, 1]) m.add(rb(f, H, 0.03, 0.004, 1), { p: [s * (W / 2 - f / 2), 0, 0], c: 0xffffff, k: K.wood, t: 1 });
    m.add(rb(W - 0.02, H - 0.02, 0.008, 0.001, 1), { p: [0, 0, 0.006], c: 0xf4f1ea, k: K.paint });
    m.add(quad(W - 0.17, H - 0.21), { p: [0, 0, 0.0015], r: [0, Math.PI, 0], k: K.print, uv: true });
    return m.build();
  },
  // мольберт: холст смотрит в -z (к человеку), начало координат на полу под холстом
  easel() {
    const m = new Mesher(), WOOD = 0xb98a56, a = 0.17, n = [0, Math.sin(a), -Math.cos(a)];
    for (const x of [-0.36, 0.36]) m.add(rb(0.045, 2.0, 0.035, 0.008, 1), { p: [x, 0.985, 0.05], r: [a, 0, 0], c: WOOD, k: K.wood });
    m.add(rb(0.045, 1.9, 0.035, 0.008, 1), { p: [0, 0.92, 0.5], r: [-0.3, 0, 0], c: WOOD, k: K.wood });
    m.add(rb(0.8, 0.04, 0.03, 0.006, 1), { p: [0, 0.45, -0.03], c: WOOD, k: K.wood });
    m.add(rb(0.92, 0.035, 0.1, 0.008, 1), { p: [0, 0.95, -0.085], c: WOOD, k: K.wood });
    m.add(rb(0.035, 0.03, 0.5, 0.006, 1), { p: [0, 1.5, 0.3], r: [0.35, 0, 0], c: WOOD, k: K.wood });
    m.add(rb(0.14, 0.05, 0.05, 0.008, 1), { p: [0, 1.76, 0.17], c: WOOD, k: K.wood });
    // холст на подрамнике и рисунок на нём
    const cy = 1.34, cz = 0.045;
    m.add(rb(1.08, 0.74, 0.03, 0.004, 1), { p: [0, cy, cz], r: [a, 0, 0], c: 0xf4f1ea, k: K.fabric });
    m.add(quad(1.03, 0.69), { p: [0, cy + n[1] * 0.0165, cz + n[2] * 0.0165], r: [-a, Math.PI, 0], k: K.print, uv: true });
    // карандаши и ластик на полке
    for (let i = 0; i < 3; i++) m.add(cyl(0.005, 0.005, 0.15, 8), { p: [-0.3 + i * 0.03, 0.974, -0.1 + i * 0.012], r: [0, 0.2 * i, Math.PI / 2], c: [0xe2512a, 0xd2a23a, 0x2f4a6b][i], k: K.gloss });
    m.add(rb(0.05, 0.016, 0.025, 0.004, 1), { p: [0.3, 0.976, -0.1], c: 0xe9e3d6, k: K.fabric });
    return m.build();
  },
  // доска на стойках 1,5 x 1 м: поле смотрит в -z, цвет поля красится экземпляром, на поле лист из атласа
  board() {
    const m = new Mesher(), W = 1.5, H = 1.0, cy = 1.45;
    for (const s of [-1, 1]) {
      m.add(rb(0.035, 1.95, 0.035, 0.008, 1), { p: [s * (W / 2 - 0.06), 0.985, 0.035], c: 0x2a2c31, k: K.metal });
      m.add(rb(0.05, 0.025, 0.5, 0.01, 1), { p: [s * (W / 2 - 0.06), 0.0125, 0.035], c: 0x2a2c31, k: K.metal });
      m.add(rb(0.026, H + 0.03, 0.04, 0.006, 1), { p: [s * (W / 2), cy, 0], c: STEEL, k: K.metal });
    }
    for (const s of [-1, 1]) m.add(rb(W + 0.026, 0.026, 0.04, 0.006, 1), { p: [0, cy + s * (H / 2 + 0.002), 0], c: STEEL, k: K.metal });
    m.add(rb(W, H, 0.022, 0.003, 1), { p: [0, cy, 0.002], c: 0xffffff, k: K.fabric, t: 1 });
    m.add(quad(W - 0.1, H - 0.1), { p: [0, cy, -0.0105], r: [0, Math.PI, 0], k: K.print, uv: true });
    m.add(rb(W * 0.7, 0.014, 0.07, 0.004, 1), { p: [0, cy - H / 2 - 0.02, -0.04], c: STEEL, k: K.metal });
    for (let i = 0; i < 3; i++) m.add(cyl(0.008, 0.008, 0.12, 8), { p: [-0.3 + i * 0.16, cy - H / 2 - 0.005, -0.045], r: [0, 0, Math.PI / 2], c: [0x1d1f23, 0xe2512a, 0x2f4a6b][i], k: K.gloss });
    return m.build();
  },
  // пульт сторожа: тумба с ровным верхом (высота CONSOLE_TOP), наклонный экран смотрит на человека (-z) и вверх
  console() {
    const m = new Mesher(), a = 0.5, n = [0, Math.sin(a), -Math.cos(a)], sy = 1.37, sz = 0.11;
    m.add(rb(1.0, 1.0, 0.42, 0.03), { p: [0, 0.5, 0.01], c: 0x2b3038, k: K.metal });
    m.add(rb(0.94, 0.05, 0.36, 0.01, 1), { p: [0, 0.04, -0.01], c: 0x17181b, k: K.paint });
    m.add(rb(1.06, 0.04, 0.5, 0.012), { p: [0, CONSOLE_TOP - 0.02, 0], c: 0x3a3f47, k: K.metal });
    m.add(rb(0.9, 0.5, 0.05, 0.012), { p: [0, sy, sz], r: [a, 0, 0], c: 0x17181b, k: K.paint });
    m.add(quad(0.84, 0.44), { p: [0, sy + n[1] * 0.0262, sz + n[2] * 0.0262], r: [-a, Math.PI, 0], k: K.screen, uv: true, t: 1 });
    m.add(rb(0.12, 0.34, 0.08, 0.02), { p: [0, 1.2, 0.19], c: 0x2a2c31, k: K.metal });
    // ряд огней и решётка на передней стенке
    for (let i = 0; i < 4; i++) m.add(rb(0.1, 0.035, 0.012, 0.005, 1), { p: [-0.33 + i * 0.22, 0.86, -0.203], c: i === 1 ? 0xd8f24a : 0x7fe0f0, k: K.glow, hdr: 2 });
    for (let i = 0; i < 6; i++) m.add(rb(0.7, 0.012, 0.01, 0.003, 1), { p: [0, 0.3 + i * 0.05, -0.202], c: 0x17181b, k: K.paint });
    return m.build();
  },
  // круглый стол скаута с картой в столешнице (верх на высоте ROUND_TOP)
  roundTable() {
    const m = new Mesher();
    m.add(lathe([[0, 0], [0.3, 0], [0.31, 0.012], [0.28, 0.03], [0.06, 0.05], [0, 0.05]], 32), { c: 0x25272c, k: K.metal });
    m.add(cyl(0.04, 0.05, 0.93, 16), { p: [0, 0.51, 0], c: 0x2a2c31, k: K.metal });
    m.add(lathe([[0, ROUND_TOP - 0.05], [0.47, ROUND_TOP - 0.05], [0.5, ROUND_TOP - 0.035], [0.5, ROUND_TOP - 0.012], [0.488, ROUND_TOP], [0, ROUND_TOP]], 48), { c: 0x6b4a33, k: K.wood });
    m.add(new THREE.CircleGeometry(0.36, 40), { p: [0, ROUND_TOP + 0.0012, 0], r: [-Math.PI / 2, 0, 0], k: K.screen, uv: true, t: 1 });
    m.add(new THREE.RingGeometry(0.36, 0.385, 40), { p: [0, ROUND_TOP + 0.001, 0], r: [-Math.PI / 2, 0, 0], c: 0x17181b, k: K.paint });
    for (const [x, z] of [[-0.2, 0.12], [0.15, 0.2], [0.22, -0.02]]) { m.add(cyl(0.004, 0.004, 0.06, 8), { p: [x, ROUND_TOP + 0.03, z], c: STEEL, k: K.metal }); m.add(new THREE.SphereGeometry(0.016, 12, 8), { p: [x, ROUND_TOP + 0.066, z], c: 0xe2512a, k: K.gloss }); }
    return m.build();
  },
  // корзина для бумаг с мятыми листами: внутри и один рядом на полу
  bin() {
    const m = new Mesher(), r = rng(31);
    m.add(lathe([[0, 0], [0.105, 0], [0.11, 0.006], [0.135, 0.3], [0.14, 0.305], [0.132, 0.305], [0.106, 0.012], [0, 0.012]], 28), { c: 0x3a3f47, k: K.metal });
    const ball = (x, y, z, rad) => {
      const g = new THREE.IcosahedronGeometry(rad, 1), P = g.attributes.position, seen = new Map();
      for (let i = 0; i < P.count; i++) {
        const key = [P.getX(i), P.getY(i), P.getZ(i)].map((v) => Math.round(v * 1e4)).join();
        if (!seen.has(key)) seen.set(key, 0.72 + r() * 0.5);
        const f = seen.get(key); P.setXYZ(i, P.getX(i) * f, P.getY(i) * f, P.getZ(i) * f);
      }
      g.computeVertexNormals();
      m.add(g, { p: [x, y, z], r: [r() * 3, r() * 3, 0], c: 0xf1ede4, k: K.paint });
    };
    ball(-0.03, 0.27, 0.02, 0.055); ball(0.05, 0.29, -0.03, 0.05); ball(0.0, 0.3, 0.06, 0.045); ball(0.24, 0.045, 0.1, 0.05);
    return m.build();
  },
  // настенные часы (стрелки стоят: демо без секунд)
  clock() {
    const m = new Mesher();
    m.add(lathe([[0, -0.02], [0.17, -0.02], [0.18, -0.012], [0.18, 0.012], [0.165, 0.02], [0.16, 0.006], [0, 0.006]], 28), { r: [-Math.PI / 2, 0, 0], c: 0x25272c, k: K.metal });
    m.add(cyl(0.16, 0.16, 0.002, 28), { p: [0, 0, -0.007], r: [Math.PI / 2, 0, 0], c: 0xf4f1ea, k: K.paint });
    for (let i = 0; i < 12; i++) { const a = (i / 12) * Math.PI * 2; m.add(rb(0.006, i % 3 ? 0.014 : 0.03, 0.002, 0.0008, 1), { p: [Math.sin(a) * 0.135, Math.cos(a) * 0.135, -0.009], r: [0, 0, -a], c: INK, k: K.paint }); }
    m.add(rb(0.009, 0.085, 0.002, 0.0008, 1), { p: [-0.028, 0.03, -0.011], r: [0, 0, 0.75], c: INK, k: K.paint });
    m.add(rb(0.006, 0.125, 0.002, 0.0008, 1), { p: [0.035, 0.045, -0.012], r: [0, 0, -0.65], c: INK, k: K.paint });
    m.add(cyl(0.01, 0.01, 0.006, 12), { p: [0, 0, -0.012], r: [Math.PI / 2, 0, 0], c: 0xc2410c, k: K.gloss });
    return m.build();
  },
  // книги стопкой и подставка под карандаши: мелочи, чтобы стол не был пустым
  pens() {
    const m = new Mesher(), r = rng(3);
    m.add(lathe([[0, 0], [0.036, 0], [0.038, 0.004], [0.038, 0.1], [0.034, 0.1], [0.034, 0.008], [0, 0.008]], 20), { c: 0xffffff, k: K.metal, t: 1 });
    for (let i = 0; i < 5; i++) { const a = i * 1.3, l = 0.14 + r() * 0.04; m.add(cyl(0.004, 0.004, l, 6), { p: [Math.cos(a) * 0.015, 0.03 + l / 2, Math.sin(a) * 0.015], r: [Math.cos(a) * 0.14, 0, -Math.sin(a) * 0.14 + 0.05], c: [0xc2410c, 0x2f4a6b, 0xd2a23a, 0x25272c, 0x3f7d48][i], k: K.paint }); }
    return m.build();
  },
  phone() {
    const m = new Mesher();
    m.add(rb(0.072, 0.008, 0.15, 0.004, 2), { p: [0, 0.004, 0], c: 0x17181b, k: K.gloss });
    return m.build();
  },
};
const geos = {};
export function propGeometry(type) { return geos[type] || (geos[type] = MAKE[type]()); }
export const PROP_TYPES = Object.keys(MAKE);
// кто отбрасывает тень: плоское на столе (клавиатура, бумаги, телефон) в карту теней не идёт
// верх клавиш клавиатуры над столом: у ближнего к человеку края и у дальнего (для постановки рук)
export const KEYBOARD = { w: 0.44, d: 0.14, near: 0.0216, far: 0.0286 };
export const CASTS = new Set(['monitor', 'chair', 'plantBig', 'plantSmall', 'mug', 'lamp', 'pens', 'frame', 'clock', 'easel', 'board', 'console', 'roundTable', 'bin']);

/* ---------- атлас картинок: экраны, бумага, картины ---------- */
export const CELLS = { board: 0, chart: 1, doc: 2, table: 3, code: 4, feed: 5, paper: 6, art1: 7, art2: 8, art3: 9, map: 10, mail: 11, saver: 12, mood: 13, funnel: 14, dash: 15, sketch: 16, plan: 17 };
const COLS = 3, ROWS = 6, CW = 512, CH = 340;
let atlas = null;
export function atlasTex() {
  if (atlas) return atlas;
  atlas = canvasTex(COLS * CW, 2048, (g) => {
    const r = rng(77), F = (px, w = 600) => `${w} ${px}px "Golos Text", system-ui, sans-serif`;
    const cell = (i, draw) => { g.save(); g.translate((i % COLS) * CW, Math.floor(i / COLS) * CH); g.beginPath(); g.rect(0, 0, CW, CH); g.clip(); draw(); g.restore(); };
    const bar = (title, bg = '#f4f1ea', ink = '#1d1f23') => { g.fillStyle = bg; g.fillRect(0, 0, CW, CH); g.fillStyle = ink; g.fillRect(0, 0, CW, 30); g.fillStyle = '#f4f1ea'; g.font = F(15); g.fillText(title, 14, 20); for (let i = 0; i < 3; i++) { g.fillStyle = ['#e2512a', '#d2a23a', '#8fa58a'][i]; g.beginPath(); g.arc(CW - 20 - i * 18, 15, 5, 0, 7); g.fill(); } };
    const lines = (x, y, w, n, lh = 14, col = '#8d9298') => { g.fillStyle = col; for (let i = 0; i < n; i++) g.fillRect(x, y + i * lh, w * (i === n - 1 ? 0.55 : 0.8 + r() * 0.2), 5); };
    // доска задач
    cell(CELLS.board, () => { bar('Задачи проекта'); ['Очередь', 'В работе', 'Проверка', 'Готово'].forEach((t, c) => { const x = 14 + c * 124; g.fillStyle = '#e4dfd4'; g.fillRect(x, 42, 114, 286); g.fillStyle = '#1d1f23'; g.font = F(13, 700); g.fillText(t, x + 8, 60); for (let i = 0; i < 2 + ((c * 7) % 3); i++) { g.fillStyle = '#fbfaf6'; g.fillRect(x + 6, 70 + i * 62, 102, 54); g.fillStyle = ['#e2512a', '#2f4a6b', '#d2a23a', '#8fa58a'][(c + i) % 4]; g.fillRect(x + 6, 70 + i * 62, 4, 54); lines(x + 16, 82 + i * 62, 80, 3, 12); } }); });
    // графики
    cell(CELLS.chart, () => { bar('Отчёт за неделю', '#fbfaf6'); g.fillStyle = '#1d1f23'; g.font = F(26, 700); g.fillText('CTR 2,4 %', 20, 72); g.font = F(13); g.fillStyle = '#6b7076'; g.fillText('клики · показы · заявки', 20, 92); g.strokeStyle = '#d9d4c8'; g.lineWidth = 1; for (let i = 0; i < 5; i++) { g.beginPath(); g.moveTo(20, 120 + i * 44); g.lineTo(330, 120 + i * 44); g.stroke(); } g.strokeStyle = '#e2512a'; g.lineWidth = 4; g.beginPath(); let y = 260; for (let i = 0; i <= 12; i++) { y += (r() - 0.62) * 34; y = Math.max(130, Math.min(290, y)); g[i ? 'lineTo' : 'moveTo'](20 + i * 25.8, y); } g.stroke(); for (let i = 0; i < 6; i++) { const h = 40 + r() * 150; g.fillStyle = i === 4 ? '#e2512a' : '#2f4a6b'; g.fillRect(352 + i * 25, 296 - h, 17, h); } });
    // текст
    cell(CELLS.doc, () => { bar('Текст объявления', '#fbfaf6'); g.fillStyle = '#1d1f23'; g.font = F(24, 700); g.fillText('Кофе, который ждут', 40, 78); lines(40, 100, 420, 5, 17, '#5c6066'); g.fillStyle = '#fff1c4'; g.fillRect(36, 196, 300, 20); lines(40, 203, 420, 6, 17, '#5c6066'); g.fillStyle = '#e2512a'; g.fillRect(382, 290, 3, 22); });
    // таблица
    cell(CELLS.table, () => { bar('План на квартал', '#fbfaf6'); g.fillStyle = '#e4dfd4'; g.fillRect(14, 40, 484, 24); g.fillStyle = '#1d1f23'; g.font = F(12, 700); ['Канал', 'Бюджет', 'Цель', 'Факт'].forEach((t, i) => g.fillText(t, 24 + i * 122, 57)); for (let j = 0; j < 9; j++) { g.fillStyle = j % 2 ? '#f4f1ea' : '#fbfaf6'; g.fillRect(14, 66 + j * 29, 484, 28); for (let i = 0; i < 4; i++) { g.fillStyle = i === 3 ? (r() > 0.4 ? '#4c8a4f' : '#e2512a') : '#8d9298'; g.fillRect(24 + i * 122, 77 + j * 29, 36 + r() * 56, 6); } } });
    // код
    cell(CELLS.code, () => { bar('разведка · журнал', '#14171c', '#0c0e11'); for (let j = 0; j < 19; j++) { let x = 16 + (j % 5 === 2 ? 22 : j % 5 === 3 ? 44 : 0); const n = 2 + Math.floor(r() * 4); for (let i = 0; i < n; i++) { const w = 22 + r() * 80; g.fillStyle = ['#7fe0f0', '#d8f24a', '#9aa3a8', '#e2a06a', '#9aa3a8'][Math.floor(r() * 5)]; g.fillRect(x, 44 + j * 15, w, 6); x += w + 9; } } });
    // лента объявлений
    cell(CELLS.feed, () => { bar('Объявления', '#fbfaf6'); for (let i = 0; i < 3; i++) { const x = 16 + i * 164; g.fillStyle = '#e4dfd4'; g.fillRect(x, 44, 152, 284); g.fillStyle = ['#2f4a6b', '#c46a45', '#8fa58a'][i]; g.fillRect(x + 8, 52, 136, 120); g.fillStyle = 'rgba(255,255,255,.85)'; g.beginPath(); g.arc(x + 76 + (i - 1) * 20, 112, 30, 0, 7); g.fill(); lines(x + 10, 188, 130, 4, 14, '#5c6066'); g.fillStyle = '#1d1f23'; g.fillRect(x + 10, 292, 70, 22); } });
    // лист бумаги (книжный, повёрнут в ячейке)
    cell(CELLS.paper, () => { g.fillStyle = '#f7f5ef'; g.fillRect(0, 0, CW, CH); g.translate(CW, 0); g.rotate(Math.PI / 2); g.fillStyle = '#1d1f23'; g.font = F(24, 700); g.fillText('Бриф', 30, 56); lines(30, 80, 280, 6, 17, '#6b7076'); g.fillStyle = '#e2512a'; g.fillRect(30, 200, 80, 5); lines(30, 222, 280, 8, 17, '#6b7076'); lines(30, 380, 280, 6, 17, '#6b7076'); });
    // картины: простые композиции в цветах агентства
    cell(CELLS.art1, () => { g.fillStyle = '#efe9dc'; g.fillRect(0, 0, CW, CH); g.fillStyle = '#c2410c'; g.beginPath(); g.arc(190, 190, 120, 0, 7); g.fill(); g.fillStyle = '#1d1f23'; g.fillRect(250, 40, 190, 260); g.fillStyle = '#d2a23a'; g.fillRect(60, 250, 300, 26); });
    cell(CELLS.art2, () => { g.fillStyle = '#243a4f'; g.fillRect(0, 0, CW, CH); for (let i = 0; i < 6; i++) { g.strokeStyle = i % 2 ? '#efe9dc' : '#d2a23a'; g.lineWidth = 10; g.beginPath(); g.arc(256, 380, 70 + i * 44, Math.PI, Math.PI * 2); g.stroke(); } g.fillStyle = '#e2512a'; g.beginPath(); g.arc(400, 80, 34, 0, 7); g.fill(); });
    cell(CELLS.art3, () => { g.fillStyle = '#e9e3d6'; g.fillRect(0, 0, CW, CH); g.fillStyle = '#8fa58a'; g.beginPath(); g.moveTo(0, 340); g.lineTo(150, 120); g.lineTo(280, 250); g.lineTo(380, 150); g.lineTo(512, 340); g.fill(); g.fillStyle = '#2f4a6b'; g.beginPath(); g.moveTo(120, 340); g.lineTo(300, 190); g.lineTo(512, 310); g.lineTo(512, 340); g.fill(); g.fillStyle = '#d2a23a'; g.beginPath(); g.arc(110, 80, 36, 0, 7); g.fill(); });
    // карта
    cell(CELLS.map, () => { bar('Карта точек', '#dfe6e3'); g.strokeStyle = '#f7f5ef'; g.lineWidth = 9; for (let i = 0; i < 7; i++) { g.beginPath(); g.moveTo(r() * 512, 30); g.lineTo(r() * 512, 340); g.stroke(); g.beginPath(); g.moveTo(0, 40 + r() * 290); g.lineTo(512, 40 + r() * 290); g.stroke(); } for (let i = 0; i < 9; i++) { g.fillStyle = i % 3 ? '#2f4a6b' : '#e2512a'; g.beginPath(); g.arc(40 + r() * 430, 60 + r() * 250, 8, 0, 7); g.fill(); } });
    // почта
    cell(CELLS.mail, () => { bar('Письма', '#fbfaf6'); for (let j = 0; j < 7; j++) { g.fillStyle = j === 1 ? '#fff1c4' : j % 2 ? '#f4f1ea' : '#fbfaf6'; g.fillRect(14, 40 + j * 41, 484, 39); g.fillStyle = ['#2f4a6b', '#c46a45', '#8fa58a', '#d2a23a'][j % 4]; g.beginPath(); g.arc(36, 60 + j * 41, 11, 0, 7); g.fill(); g.fillStyle = '#1d1f23'; g.fillRect(58, 50 + j * 41, 90 + r() * 60, 6); g.fillStyle = '#8d9298'; g.fillRect(58, 64 + j * 41, 250 + r() * 150, 5); } });
    // заставка: экран того, кто без дела
    cell(CELLS.saver, () => { const gr = g.createLinearGradient(0, 0, CW, CH); gr.addColorStop(0, '#16263a'); gr.addColorStop(1, '#3a2a3c'); g.fillStyle = gr; g.fillRect(0, 0, CW, CH); for (let i = 0; i < 5; i++) { g.strokeStyle = `rgba(240,232,214,${0.10 + i * 0.05})`; g.lineWidth = 3; g.beginPath(); g.arc(256, 170, 40 + i * 34, 0, 7); g.stroke(); } g.fillStyle = '#f4f1ea'; g.font = F(54, 700); g.textAlign = 'center'; g.fillText('HA', 256, 188); g.font = F(15); g.fillStyle = 'rgba(244,241,234,.75)'; g.fillText('HONOR AGENCY', 256, 300); g.textAlign = 'left'; });
    // доска настроения: карточки, образцы цвета, заметки
    cell(CELLS.mood, () => { g.fillStyle = '#e8dcc6'; g.fillRect(0, 0, CW, CH); const cols = ['#c2410c', '#8fa58a', '#d2a23a', '#2f4a6b', '#f7f5ef', '#c46a45']; for (let i = 0; i < 10; i++) { const x = 18 + (i % 5) * 98, y = 22 + Math.floor(i / 5) * 160, w = 82, h = 100 + ((i * 37) % 40); g.save(); g.translate(x + w / 2, y + h / 2); g.rotate((r() - 0.5) * 0.12); g.fillStyle = 'rgba(0,0,0,.18)'; g.fillRect(-w / 2 + 3, -h / 2 + 4, w, h); g.fillStyle = '#fbfaf6'; g.fillRect(-w / 2, -h / 2, w, h); g.fillStyle = cols[i % 6]; g.fillRect(-w / 2 + 6, -h / 2 + 6, w - 12, h * 0.55); g.fillStyle = '#8d9298'; for (let j = 0; j < 3; j++) g.fillRect(-w / 2 + 8, -h / 2 + h * 0.66 + j * 10, (w - 16) * (j === 2 ? 0.5 : 1), 4); g.fillStyle = '#e2512a'; g.beginPath(); g.arc(0, -h / 2 + 3, 4, 0, 7); g.fill(); g.restore(); } });
    // воронка продаж
    cell(CELLS.funnel, () => { g.fillStyle = '#fbfaf6'; g.fillRect(0, 0, CW, CH); g.fillStyle = '#1d1f23'; g.font = F(24, 700); g.fillText('Воронка', 24, 44); const st = [['Показы', 1, '#2f4a6b'], ['Клики', 0.72, '#4b6a8c'], ['Заявки', 0.46, '#d2a23a'], ['Сделки', 0.24, '#e2512a']]; st.forEach(([t, k, c], i) => { const y = 70 + i * 64, w = 300 * k; g.fillStyle = c; g.beginPath(); g.moveTo(190 - w / 2, y); g.lineTo(190 + w / 2, y); g.lineTo(190 + w * 0.36, y + 54); g.lineTo(190 - w * 0.36, y + 54); g.fill(); g.fillStyle = '#1d1f23'; g.font = F(17, 700); g.fillText(t, 380, y + 24); g.fillStyle = '#6b7076'; g.font = F(14); g.fillText(['48 000', '1 150', '96', '21'][i], 380, y + 44); }); });
    // пульт сторожа: состояние кабинетов
    cell(CELLS.dash, () => { bar('Кабинеты · доступы', '#14171c', '#0c0e11'); for (let i = 0; i < 12; i++) { const x = 16 + (i % 4) * 122, y = 44 + Math.floor(i / 4) * 96; g.fillStyle = '#1d232b'; g.fillRect(x, y, 112, 86); g.fillStyle = i === 5 ? '#d8f24a' : i === 9 ? '#e2512a' : '#7fe0f0'; g.beginPath(); g.arc(x + 16, y + 18, 6, 0, 7); g.fill(); g.fillStyle = '#9aa3a8'; g.fillRect(x + 30, y + 14, 60 + r() * 14, 6); g.fillStyle = '#39424d'; for (let j = 0; j < 3; j++) g.fillRect(x + 10, y + 38 + j * 14, 92 * (0.5 + r() * 0.5), 6); } });
    // набросок баннера на холсте
    cell(CELLS.sketch, () => { g.fillStyle = '#f7f5ef'; g.fillRect(0, 0, CW, CH); g.fillStyle = '#c2410c'; g.beginPath(); g.arc(150, 170, 96, 0, 7); g.fill(); g.fillStyle = '#243a4f'; g.fillRect(250, 60, 210, 130); g.fillStyle = '#d2a23a'; g.fillRect(250, 204, 130, 26); g.fillStyle = '#1d1f23'; g.font = F(30, 700); g.fillText('Кофе', 264, 116); g.fillStyle = '#f7f5ef'; g.fillText('ждут', 264, 156); g.strokeStyle = '#8d9298'; g.lineWidth = 2; g.setLineDash([8, 6]); g.strokeRect(26, 30, 460, 280); g.setLineDash([]); lines(250, 250, 200, 3, 14, '#8d9298'); });
    // план стратега: дорожки по неделям
    cell(CELLS.plan, () => { g.fillStyle = '#fbfaf6'; g.fillRect(0, 0, CW, CH); g.fillStyle = '#1d1f23'; g.font = F(22, 700); g.fillText('План запуска', 20, 38); for (let i = 0; i <= 6; i++) { g.fillStyle = '#e4dfd4'; g.fillRect(110 + i * 64, 56, 2, 270); } ['Аудит', 'Гипотезы', 'Креативы', 'Запуск', 'Отчёт'].forEach((t, i) => { const y = 70 + i * 52; g.fillStyle = '#5c6066'; g.font = F(14); g.fillText(t, 20, y + 22); g.fillStyle = ['#2f4a6b', '#8fa58a', '#d2a23a', '#e2512a', '#243a4f'][i]; g.fillRect(112 + i * 70, y + 6, 120 + ((i * 53) % 60), 26); }); });
  });
  atlas.flipY = false; // ячейки считаются от левого верхнего угла холста
  atlas.generateMipmaps = true; atlas.minFilter = THREE.LinearMipmapLinearFilter;
  return atlas;
}
export const cellRect = (i) => [(i % COLS) / COLS, (Math.floor(i / COLS) * CH) / 2048, 1 / COLS, CH / 2048];

/* ---------- материал вещей ---------- */
// uni: общие с этажом uWhite (макет) и uGlow (свечение в общем виде башни)
export function propMaterial(uni) {
  const m = new THREE.MeshStandardMaterial({ vertexColors: true, roughness: 0.8, metalness: 0, map: atlasTex() });
  m.onBeforeCompile = (s) => {
    Object.assign(s.uniforms, { uWhite: uni.uWhite, uGlow: uni.uGlow });
    s.vertexShader = s.vertexShader
      .replace('#include <common>', '#include <common>\nattribute vec2 aProp; attribute vec4 aTint; attribute vec4 aCell; varying vec2 vProp; varying float vAmt; varying vec3 vWp; varying vec2 vAuv;')
      .replace('#include <color_vertex>', '#include <color_vertex>\nvColor.rgb *= mix(vec3(1.), aTint.rgb, aProp.y); vProp = aProp; vAmt = aTint.a; vAuv = aCell.xy + vec2(uv.x, 1. - uv.y)*aCell.zw;')
      .replace('#include <begin_vertex>', '#include <begin_vertex>\nvWp = (modelMatrix*instanceMatrix*vec4(transformed, 1.)).xyz;');
    s.fragmentShader = s.fragmentShader
      .replace('#include <common>', `#include <common>
        uniform float uWhite; uniform float uGlow; varying vec2 vProp; varying float vAmt; varying vec3 vWp; varying vec2 vAuv;
        float ph(vec3 p){ p = fract(p*vec3(.1031,.1030,.0973)); p += dot(p, p.yxz+33.33); return fract((p.x+p.y)*p.z); }
        float pn(vec3 p){ vec3 i = floor(p), f = fract(p); f = f*f*(3.-2.*f);
          return mix(mix(mix(ph(i), ph(i+vec3(1,0,0)), f.x), mix(ph(i+vec3(0,1,0)), ph(i+vec3(1,1,0)), f.x), f.y),
                     mix(mix(ph(i+vec3(0,0,1)), ph(i+vec3(1,0,1)), f.x), mix(ph(i+vec3(0,1,1)), ph(i+vec3(1,1,1)), f.x), f.y), f.z); }
        #define KIND(a) (step(a-.5, vProp.x)*(1.-step(a+.5, vProp.x)))`)
      // картинка атласа нужна только экрану и печати, обычный map выключаем
      .replace('#include <map_fragment>', `vec3 pic = texture2D(map, vAuv).rgb;
        float kScreen = KIND(6.), kPrint = KIND(7.), kGlow = KIND(8.), kWood = KIND(1.);
        diffuseColor.rgb *= mix(vec3(1.), pic, kPrint);
        diffuseColor.rgb *= 1. + kWood*((pn(vWp*vec3(9., 9., 90.)) - .5)*.16 + (pn(vWp*vec3(40., 40., 400.)) - .5)*.07);
        diffuseColor.rgb = mix(diffuseColor.rgb, vec3(.012), kScreen);
        float live = vAmt*(1.-uWhite);
        diffuseColor.rgb = mix(vec3(0.90,0.895,0.88), diffuseColor.rgb, live);`)
      .replace('#include <roughnessmap_fragment>', `#include <roughnessmap_fragment>
        roughnessFactor = mix(roughnessFactor, .5, kWood); roughnessFactor = mix(roughnessFactor, .96, KIND(2.)); roughnessFactor = mix(roughnessFactor, .36, KIND(3.));
        roughnessFactor = mix(roughnessFactor, .22, KIND(4.)); roughnessFactor = mix(roughnessFactor, .5, KIND(5.)); roughnessFactor = mix(roughnessFactor, .3, kScreen);`)
      .replace('#include <metalnessmap_fragment>', '#include <metalnessmap_fragment>\nmetalnessFactor = mix(metalnessFactor, .55, KIND(3.));')
      .replace('#include <emissivemap_fragment>', `#include <emissivemap_fragment>
        totalEmissiveRadiance += (pic*vColor.rgb*.62*kScreen + vColor.rgb*kGlow)*live + diffuseColor.rgb*uGlow*.35;`)
      .replace('#include <opaque_fragment>', `float rimL = pow(1.-saturate(dot(normalize(vViewPosition), normal)), 3.)*KIND(5.);
        outgoingLight += (reflectedLight.directDiffuse + reflectedLight.indirectDiffuse)*rimL*.5*live;
        #include <opaque_fragment>`);
  };
  m.customProgramCacheKey = () => 'prop2';
  return m;
}
