// Интерьеры отделов и люди. В общем виде башни вся мебель и фигуры собраны из пяти примитивов и рисуются
// несколькими вызовами на блок (instancing). На открытом этаже вместо макетных вещей и фигур встают подробные:
// люди со скелетом (people.js) и вещи крупного плана (props.js); макетные записи с пометкой lod прячутся. У каждого предмета есть группа: 0 общая комната,
// 1..n рабочее место агента. По группам идёт свет в общем виде башни.
import * as THREE from 'three';
import { RoundedBoxGeometry } from 'three/examples/jsm/geometries/RoundedBoxGeometry.js';
import { rng } from './util.js';
import { layout, pathTo } from './layout.js';
import { Rig, MODELS, warm } from './people.js';
import { K, CELLS, CASTS, KEYBOARD, CONSOLE_TOP, ROUND_TOP, cellRect, propGeometry, propMaterial } from './props.js';

const GEO = {
  box: new THREE.BoxGeometry(1, 1, 1),
  rbox: new RoundedBoxGeometry(1, 1, 1, 2, 0.16),
  cyl: new THREE.CylinderGeometry(0.5, 0.5, 1, 14),
  sph: new THREE.SphereGeometry(0.5, 14, 9),
  cap: new THREE.CapsuleGeometry(0.5, 1, 3, 10),
};
const WHITE = new THREE.Color(0.9, 0.895, 0.88);
const C = {
  oak: 0xc9a274, oakD: 0xa9824f, walnut: 0x6b4a33, plaster: 0xe2ddd3, boucle: 0xe9e3d6, fabric: 0xb7b2a8, ink: 0x25272b,
  steel: 0x8d9298, verm: 0xe2512a, vermD: 0xb93a1c, sage: 0x8fa58a, terra: 0xc46a45, blue: 0x2f4a6b, mustard: 0xd2a23a,
  leaf: 0x3f6b46, pot: 0xd9d2c4, paper: 0xf6f3ec, cork: 0x8a6a4a, skin: 0xd9b89e, skin2: 0xb98a68, skin3: 0xe6cdb6,
};
// вид материала записи по цвету: дерево, металл, лист; ткань и глянец задаются явно (o.mat)
const WOODS = new Set([0xc9a274, 0xa9824f, 0x6b4a33, 0x8a6a4a, 0xcfa978]), METALS = new Set([0x25272b, 0x8d9298, 0x2b3038, 0x1b1d21]), LEAVES = new Set([0x3f6b46, 0x4f7d52]);
function matOf(color, o) {
  const h = typeof color === 'number' ? color : -1;
  return WOODS.has(h) ? K.wood : METALS.has(h) ? K.metal : LEAVES.has(h) ? K.leaf : o.round ? K.fabric : K.paint;
}
const v3 = new THREE.Vector3();
const invG = new THREE.Matrix4(), clamp01 = (v) => Math.max(0, Math.min(1, v));
const tmpM = new THREE.Matrix4(), tmpQ = new THREE.Quaternion(), tmpE = new THREE.Euler(), tmpS = new THREE.Vector3(), tmpC = new THREE.Color();

export class Kit {
  constructor(block, patchRoom) {
    this.block = block; this.patchRoom = patchRoom;
    this.recs = { box: [], rbox: [], cyl: [], sph: [], cap: [], gbox: [], gsph: [] };
    this.props = {}; this.propMeshes = []; this.propMat = null;
    this.people = []; this.meshes = [];
    this.detail = false; this.smooth = 1; this.amount = [];
  }
  // Подробные люди (js3d/people.js) вместо фигур из примитивов: только на открытом этаже.
  // smooth: шагов сглаживания сетки (0 на слабой ступени). Скелеты создаются при первом включении.
  setDetail(on, smooth = 1) {
    if (on) this.smooth = smooth;
    if (on === this.detail) return false;
    let built = false;
    this.detail = on;
    if (on && !this.propMat) { this.buildProps(); built = true; }
    for (const m of this.propMeshes) m.visible = on;
    for (const p of this.people) {
      if (on && !p.rig && MODELS[p.kind]) {
        p.rig = new Rig(p.kind, p.look);
        p.rig.uniforms.uTint.value = this.amount[p.g] ?? 1;
        this.block.group.add(p.rig.root); built = true;
      }
      const use = on && !!p.rig;
      p.detail = use;
      if (p.rig) p.rig.root.visible = use;
      for (const r of p.body) r.show = !use;
      const hand = use ? p.rig.hand : p.n.haR;
      p.mug.node = hand; for (const r of p.sign) r.node = hand;
    }
    return built;
  }
  dropRigs() {
    for (const p of this.people) if (p.rig) { p.rig.dispose(); p.rig = null; p.detail = false; }
  }
  _m(p, s, o = {}) {
    tmpE.set(o.rx || 0, o.ry || 0, o.rz || 0, 'YXZ');
    return new THREE.Matrix4().compose(p, tmpQ.setFromEuler(tmpE), tmpS.set(s[0], s[1], s[2]));
  }
  add(shape, g, p, s, color, o = {}) {
    const rec = { m: this._m(p, s, o), c: new THREE.Color(color), g, node: o.node || null, show: true, hdr: o.hdr || 1, front: !!o.front, open: !!o.open, lod: !!o.lod, mat: o.mat ?? matOf(color, o) };
    if (o.hdr) rec.c.multiplyScalar(o.hdr);
    this.recs[shape].push(rec);
    return rec;
  }
  box(g, p, s, c, o) { return this.add(o && o.round ? 'rbox' : 'box', g, p, s, c, o); }
  cyl(g, p, r, h, c, o) { return this.add('cyl', g, p, [r * 2, h, r * 2], c, o); }
  sph(g, p, s, c, o) { return this.add('sph', g, p, typeof s === 'number' ? [s, s, s] : s, c, o); }
  glow(g, p, s, c, hdr = 2, o = {}) { return this.add(o.sph ? 'gsph' : 'gbox', g, p, s, c, { ...o, hdr }); }
  // вещь крупного плана (props.js): рисуется только на открытом этаже. o: ry, rx, s, tint, cell
  prop(type, g, p, o = {}) {
    const sc = o.s ?? 1, rec = { m: this._m(p, typeof sc === 'number' ? [sc, sc, sc] : sc, o), c: new THREE.Color(o.tint ?? 0xffffff), g, cell: o.cell ?? 0 };
    (this.props[type] || (this.props[type] = [])).push(rec);
    return rec;
  }
  buildProps() {
    this.propMat = propMaterial({ uWhite: { value: 0 }, uGlow: this.block.uni.uGlow });
    for (const [type, list] of Object.entries(this.props)) {
      const base = propGeometry(type), geo = new THREE.BufferGeometry();
      for (const k in base.attributes) geo.setAttribute(k, base.attributes[k]);
      geo.setIndex(base.index); geo.boundingSphere = base.boundingSphere;
      geo.setAttribute('aTint', new THREE.InstancedBufferAttribute(new Float32Array(list.length * 4).fill(1), 4));
      const cells = new Float32Array(list.length * 4);
      list.forEach((r, i) => { r.shown = r.cell; cells.set(cellRect(r.cell), i * 4); });
      geo.setAttribute('aCell', new THREE.InstancedBufferAttribute(cells, 4));
      const mesh = new THREE.InstancedMesh(geo, this.propMat, list.length);
      list.forEach((r, i) => mesh.setMatrixAt(i, r.m));
      mesh.castShadow = CASTS.has(type); mesh.receiveShadow = true; mesh.frustumCulled = false;
      mesh.userData = { list };
      this.block.group.add(mesh);
      this.propMeshes.push(mesh);
    }
    this.tintProps();
  }
  tintProps() {
    for (const mesh of this.propMeshes) {
      const a = mesh.geometry.attributes.aTint;
      mesh.userData.list.forEach((r, i) => a.setXYZW(i, r.c.r, r.c.g, r.c.b, this.amount[r.g] ?? 1));
      a.needsUpdate = true;
      // экран того, кто без дела, показывает заставку
      const c = mesh.geometry.attributes.aCell;
      mesh.userData.list.forEach((r, i) => { const want = r.saver ? CELLS.saver : r.cell; if (r.shown !== want) { r.shown = want; c.set(cellRect(want), i * 4); c.needsUpdate = true; } });
    }
  }
  dropProps() {
    for (const m of this.propMeshes) { m.removeFromParent(); m.geometry.dispose(); m.dispose(); }
    if (this.propMat) this.propMat.dispose();
    this.propMeshes = []; this.propMat = null;
  }
  // кружка в руке подробного человека
  build() {
    const { block } = this;
    const std = this.patchRoom(new THREE.MeshStandardMaterial({ roughness: 0.86, metalness: 0 }), { uGlow: block.uni.uGlow, uWhite: { value: 0 } });
    const basic = new THREE.MeshBasicMaterial();
    for (const [shape, list] of Object.entries(this.recs)) {
      if (!list.length) continue;
      const isGlow = shape[0] === 'g';
      const geo = GEO[isGlow ? (shape === 'gsph' ? 'sph' : 'box') : shape].clone();
      const mesh = new THREE.InstancedMesh(geo, isGlow ? basic : std, list.length);
      if (!isGlow) {
        geo.setAttribute('aGlow', new THREE.InstancedBufferAttribute(new Float32Array(list.length * 3), 3));
        geo.setAttribute('aMat', new THREE.InstancedBufferAttribute(Float32Array.from(list, (r) => r.mat), 1));
        mesh.castShadow = true; mesh.receiveShadow = true;
      }
      mesh.instanceColor = new THREE.InstancedBufferAttribute(new Float32Array(list.length * 3).fill(1), 3);
      // предметы open видны только на раскрытом этаже: в башне их нет
      list.forEach((r, i) => { if (r.open) { r.hid = true; mesh.setMatrixAt(i, tmpM.makeScale(0, 0, 0)); } else mesh.setMatrixAt(i, r.m); });
      mesh.frustumCulled = false;
      mesh.userData = { list, isGlow };
      block.group.add(mesh);
      this.meshes.push(mesh);
    }
    this.tint([]);
  }
  dispose() {
    this.dropRigs(); this.dropProps();
    for (const m of this.meshes) { this.block.group.remove(m); m.geometry.dispose(); m.dispose(); }
    if (this.meshes[0]) for (const m of new Set(this.meshes.map((x) => x.material))) m.dispose();
    this.meshes = []; this.people = [];
  }
  // amount[g]: 0 без цвета, 1 полный цвет (этаж всегда в цвете, осталось для совместимости)
  tint(amount) {
    this.amount = amount;
    for (const p of this.people) if (p.rig) p.rig.uniforms.uTint.value = amount[p.g] ?? 1;
    this.tintProps();
    for (const mesh of this.meshes) {
      const { list, isGlow } = mesh.userData;
      list.forEach((r, i) => {
        const a = amount[r.g] ?? 1;
        tmpC.copy(WHITE).lerp(r.c, isGlow ? a * a : a);
        mesh.setColorAt(i, tmpC);
      });
      mesh.instanceColor.needsUpdate = true;
    }
  }
  // light[g]: цвет собственного свечения в общем виде башни
  light(colors) {
    for (const mesh of this.meshes) {
      const { list, isGlow } = mesh.userData;
      if (isGlow) continue;
      const a = mesh.geometry.attributes.aGlow;
      list.forEach((r, i) => { const c = colors[r.g] || colors[0]; a.setXYZ(i, c.r, c.g, c.b); });
      a.needsUpdate = true;
    }
  }
  update(t, eye = null) {
    // кто ждёт ответа: остальные время от времени на него смотрят
    const waiters = this.people.filter((p) => p.state === 'waiting' && !p.walk);
    for (const p of this.people) {
      p.gaze = null;
      let best = 81;
      for (const w of waiters) { if (w === p) continue; const d = w.seat.distanceToSquared(p.seat); if (d < best) { best = d; p.gaze = w.seat; } }
      p.update(t);
      if (p.detail) {
        // сглаженная сетка только у тех, кто рядом с камерой
        if (eye) { v3.copy(p.root.position).applyMatrix4(this.block.group.matrixWorld); p.rig.lod(this.smooth > 0 && v3.distanceToSquared(eye) < (p.rig.hi ? 49 : 36)); }
        p.rig.pose(p, t); p.mug.show = false; // у подробных людей кружка стоит на столе, в руке её нет
      }
    }
    if (this.detail) invG.copy(this.block.group.matrixWorld).invert();
    for (const mesh of this.meshes) {
      const { list } = mesh.userData;
      let dirty = false;
      list.forEach((r, i) => {
        if (r.front || r.open || r.lod) { const hide = r.front ? !!this.hideFront : r.open ? !this.hideFront : this.detail; if (r.hid !== hide) { r.hid = hide; mesh.setMatrixAt(i, hide ? tmpM.makeScale(0, 0, 0) : r.m); dirty = true; } return; }
        if (!r.node) return;
        if (!r.show) tmpM.makeScale(0, 0, 0);
        else if (r.node.parent && r.node.parent.isBone) tmpM.multiplyMatrices(invG, r.node.matrixWorld).multiply(r.m); // предмет в руке подробной модели
        else tmpM.multiplyMatrices(r.node.matrixWorld, r.m);
        mesh.setMatrixAt(i, tmpM); dirty = true;
      });
      if (dirty) mesh.instanceMatrix.needsUpdate = true;
    }
  }
}

/* ---------- люди: макетные фигуры на простом скелете ---------- */

const LOOKS = {
  owner: { top: 0x2b333d, bottom: 0x1c2128, hair: 0x9a9892, skin: 'skin' },
  manager: { top: 0x2c6c70, bottom: 0x232a33, hair: 0x2b2019, skin: 'skin3', bun: true },
  teamlead: { top: 0xa8452e, bottom: 0x262c35, hair: 0x15171a, skin: 'skin2' },
  strategist: { top: 0x33527a, bottom: 0x20262f, hair: 0x9a9892, skin: 'skin' },
  buyer: { top: 0xece7dc, bottom: 0x27303b, hair: 0x15171a, skin: 'skin2' },
  reports: { top: 0x2f5d4f, bottom: 0x232a33, hair: 0x6d4a2e, skin: 'skin3', bun: true },
  designer: { top: 0x23262b, bottom: 0x4a5560, hair: 0x7d3320, skin: 'skin', cap: 0xd2a23a },
  copywriter: { top: 0x8a2f3a, bottom: 0x2a2f38, hair: 0x6d4a2e, skin: 'skin' },
  creatives: { top: 0x66753a, bottom: 0x262c35, hair: 0x15171a, skin: 'skin2' },
  scout: { top: 0x8a6a3a, bottom: 0x2a3530, hair: 0x6d4a2e, skin: 'skin' },
  presale: { top: 0x1f3250, bottom: 0x1c2128, hair: 0x2b2019, skin: 'skin3' },
  intel: { top: 0x4d463a, bottom: 0x1e2126, hair: 0x15171a, skin: 'skin2', cap: 0x2a2620 },
  guard: { top: 0x22384f, bottom: 0x1c2128, hair: 0x15171a, skin: 'skin2', cap: 0x16263a },
  bot: { top: 0xb6c0c8, bottom: 0x7a8791, hair: 0xb6c0c8, skin: 'steel', robot: true },
};
const SKIN3D = { skin: 0xd6a283, skin2: 0xa9744f, skin3: 0xdba480 }; // кожа подробных людей: насыщеннее, чем у макетных фигур
const lookOf = (kind) => { const L = LOOKS[kind] || LOOKS.copywriter; return { top: L.top, bottom: L.bottom, hair: L.hair, skin: SKIN3D[L.skin] ?? SKIN3D.skin, shoes: L.shoes, tie: L.tie }; };
// заранее строит сетки подробных людей, по одной за вызов; true, когда готовы все
export const warmPeople = (smooth) => warm(Object.keys(MODELS).filter((k) => LOOKS[k]).map((k) => [k, lookOf(k)]), smooth);
const HOLD_Y = 1.07; // высота сложенных рук у пояса, м (для модели роста 1)
const SEATED = new Set(['copywriter', 'buyer', 'reports', 'strategist', 'intel', 'teamlead']);
const WORK = { designer: 'draw', creatives: 'point', scout: 'look', presale: 'phone', guard: 'hold', owner: 'behind' };

export class Person {
  constructor(kit, g, kind, pos, ry, walk = null) {
    this.walk = walk; this.seat = pos.clone(); this.ry = ry;
    if (walk) walk.pts = [...walk.pts, pos.clone()];
    this.kind = kind; this.seated = SEATED.has(kind); this.state = 'working'; this.ph = pos.x * 1.7 + pos.z;
    const L = LOOKS[kind] || LOOKS.copywriter;
    this.g = g; this.body = []; this.rig = null; this.detail = false; this.gaze = null;
    this.look = lookOf(kind);
    const N = (parent, x, y, z) => { const o = new THREE.Object3D(); o.position.set(x, y, z); parent.add(o); return o; };
    const root = this.root = new THREE.Object3D();
    root.position.copy(pos); root.rotation.y = ry;
    const pelvis = this.pelvis = N(root, 0, this.seated ? 0.56 : 0.92, 0);
    const spine = this.spine = N(pelvis, 0, 0.04, 0);
    const head = this.head = N(spine, 0, 0.6, 0);
    const n = this.n = { shR: N(spine, 0.2, 0.5, 0), shL: N(spine, -0.2, 0.5, 0), hipR: N(pelvis, 0.095, -0.02, 0), hipL: N(pelvis, -0.095, -0.02, 0) };
    n.elR = N(n.shR, 0, -0.3, 0); n.elL = N(n.shL, 0, -0.3, 0); n.knR = N(n.hipR, 0, -0.44, 0); n.knL = N(n.hipL, 0, -0.44, 0);
    n.haR = N(n.elR, 0, -0.28, 0);
    const skin = C[L.skin] ?? C.skin, V = (x, y, z) => new THREE.Vector3(x, y, z);
    const part = (shape, node, p, s, c, o = {}) => { const r = kit.add(shape, g, p, s, c, { ...o, node }); this.body.push(r); return r; };
    part('cap', spine, V(0, 0.27, 0), [0.36, 0.28, 0.22], L.top);
    part('sph', pelvis, V(0, 0, 0), [0.33, 0.22, 0.23], L.bottom);
    const dark = new THREE.Color(L.top).multiplyScalar(0.8), lite = new THREE.Color(L.top).lerp(new THREE.Color(0xffffff), 0.55);
    part('cyl', spine, V(0, 0.09, 0), [0.375, 0.17, 0.245], dark);
    part('cyl', spine, V(0, 0.5, 0.01), [0.15, 0.05, 0.15], L.robot ? L.top : lite);
    part('rbox', spine, V(0, 0.33, 0.105), [0.05, 0.3, 0.02], dark);
    part('cyl', spine, V(0, 0.53, 0), [0.1, 0.1, 0.1], skin);
    if (L.robot) {
      part('rbox', head, V(0, 0.1, 0), [0.26, 0.22, 0.22], 0xcfd6dc);
      this.body.push(kit.add('gbox', g, V(0, 0.11, 0.112), [0.16, 0.05, 0.01], 0x7fe0f0, { node: head, hdr: 2.2 }));
      part('cyl', head, V(0, 0.28, 0), [0.015, 0.14, 0.015], 0x8d9298);
    } else {
      part('sph', head, V(0, 0.1, 0), [0.2, 0.23, 0.21], skin);
      part('sph', head, V(0, 0.15, -0.04), [0.212, 0.19, 0.2], L.hair);
      if (L.bun) part('sph', head, V(0, 0.2, -0.11), [0.1, 0.1, 0.1], L.hair);
      if (L.cap) part('sph', head, V(0, 0.2, -0.035), [0.2, 0.09, 0.2], L.cap);
    }
    for (const s of ['R', 'L']) {
      part('cap', n['sh' + s], V(0, -0.15, 0), [0.092, 0.155, 0.092], L.top);
      part('sph', n['sh' + s], V(0, 0, 0), [0.135, 0.12, 0.15], L.top);
      part('cyl', n['el' + s], V(0, -0.02, 0), [0.088, 0.07, 0.088], L.top);
      part('cap', n['el' + s], V(0, -0.13, 0), [0.074, 0.14, 0.074], L.robot ? L.top : skin);
      part('sph', n['el' + s], V(0, -0.285, 0), [0.085, 0.095, 0.07], skin);
      part('cap', n['hip' + s], V(0, -0.22, 0), [0.145, 0.23, 0.145], L.bottom);
      part('cap', n['kn' + s], V(0, -0.2, 0), [0.108, 0.215, 0.108], L.bottom);
      part('rbox', n['kn' + s], V(0, -0.43, 0.055), [0.095, 0.07, 0.25], 0x1b1d21);
    }
    // предметы в руке: кружка (отдых) и светящаяся табличка (ждёт «да»)
    this.mug = kit.add('cyl', g, V(0, -0.06, 0.06), [0.075, 0.09, 0.075], C.paper, { rx: -1.4, node: n.haR });
    this.sign = [
      kit.add('cyl', g, V(0, -0.2, 0), [0.02, 0.32, 0.02], C.ink, { node: n.haR }),
      kit.add('gbox', g, V(0, -0.48, 0), [0.3, 0.3, 0.02], 0xd8f24a, { node: n.haR, hdr: 2.4, rz: Math.PI / 4 }),
    ];
    // планшет: спокойное занятие стоящего без дела (rest === 'tablet'), держит двумя руками перед собой
    this.tab = kind === 'creatives' ? [
      kit.add('rbox', g, V(0, 1.1, 0.3), [0.27, 0.19, 0.012], 0x1b1d21, { node: root, rx: 0.64, mat: K.metal }),
      kit.add('gbox', g, V(0, 1.1 + 0.6 * 0.0068, 0.3 - 0.8 * 0.0068), [0.245, 0.165, 0.002], 0x9fd6e6, { node: root, rx: 0.64, hdr: 1.3 }),
    ] : [];
    this.rest = null; this.waitK = 0; this.lastT = 0;
    kit.people.push(this);
    this.update(0);
  }
  update(t) {
    const { n, spine, head, pelvis } = this, st = this.state, ph = this.ph;
    const s = (f, a = 1) => Math.sin(t * f + ph) * a;
    for (const k in n) n[k].rotation.set(0, 0, 0);
    spine.rotation.set(0, 0, 0); head.rotation.set(0, 0, 0);
    this.walking = false; this.typing = false; this.curl = null; this.wrist = null; this.reach = null; this.free = false; pelvis.position.x = 0;
    this.root.scale.setScalar(1); this.root.position.copy(this.seat); this.root.rotation.y = this.ry;
    pelvis.position.set(0, this.seated ? 0.56 : 0.92, 0);
    if (this.walk) {
      // идёт от лифта к месту или обратно: ломаная из четырёх точек, шаг ногами, руки в такт
      const w = this.walk; let q = (t - w.t0) / w.dur; if (w.out) q = 1 - q;
      if (q >= 1 && !w.out) this.walk = null;
      else if (q <= 0) { this.root.scale.setScalar(0); this.mug.show = false; for (const r of this.sign) r.show = false; for (const r of this.tab) r.show = false; this.root.updateMatrixWorld(true); return; }
      else {
        const pts = w.pts, L = [0]; for (let i = 1; i < pts.length; i++) L.push(L[i - 1] + pts[i].distanceTo(pts[i - 1]));
        const at = Math.min(q, 1) * L[L.length - 1]; let i = 1; while (i < pts.length - 1 && L[i] < at) i++;
        const f = (at - L[i - 1]) / Math.max(L[i] - L[i - 1], 1e-3);
        this.root.position.lerpVectors(pts[i - 1], pts[i], f);
        const dx = (pts[i].x - pts[i - 1].x) * (w.out ? -1 : 1), dz = (pts[i].z - pts[i - 1].z) * (w.out ? -1 : 1);
        this.root.rotation.y = Math.atan2(dx, dz);
        pelvis.position.y = 0.92 + Math.abs(Math.sin(t * 7)) * 0.02;
        const sw = Math.sin(t * 7) * 0.55;
        n.hipR.rotation.x = -sw; n.hipL.rotation.x = sw; n.knR.rotation.x = Math.max(0, sw) * 0.9; n.knL.rotation.x = Math.max(0, -sw) * 0.9;
        n.shR.rotation.x = sw * 0.6; n.shL.rotation.x = -sw * 0.6; n.elR.rotation.x = n.elL.rotation.x = -0.25;
        this.mug.show = false; for (const r of this.sign) r.show = false; for (const r of this.tab) r.show = false;
        this.walking = true;
        this.root.updateMatrixWorld(true); return;
      }
    }
    if (this.seated) { n.hipR.rotation.x = n.hipL.rotation.x = -1.5; n.knR.rotation.x = n.knL.rotation.x = 1.5; n.hipR.rotation.z = 0.06; n.hipL.rotation.z = -0.06; }
    let pose = st === 'waiting' ? 'wait' : st === 'error' ? 'panic' : st === 'idle' || st === 'queued' ? (this.seated ? 'sitIdle' : 'standIdle') : (WORK[this.kind] || (this.seated ? 'type' : 'standIdle'));
    spine.rotation.x = s(0.9, 0.012);
    const R = n.shR.rotation, Lr = n.shL.rotation, eR = n.elR.rotation, eL = n.elL.rotation;
    if (pose === 'type') { R.x = Lr.x = -0.55; eR.x = -1.15 + s(9, 0.05); eL.x = -1.15 - s(9, 0.05); head.rotation.x = 0.14; spine.rotation.x += 0.06; }
    else if (pose === 'sitIdle') { spine.rotation.x = -0.16; R.x = -0.3; eR.x = -1.15; Lr.x = -0.3; eL.x = -1.2; head.rotation.y = s(0.35, 0.32) - (this.lookY || 0) * 1.5; head.rotation.x = 0.1; } // без дела смотрит по сторонам, чаще в сторону прохода
    else if (pose === 'draw') { R.x = -1.25 + s(1.7, 0.16); R.z = 0.12 + s(1.1, 0.1); eR.x = -0.45 + s(2.3, 0.12); Lr.x = 0.06; eL.x = -0.2; head.rotation.x = 0.05; spine.rotation.y = s(0.6, 0.05); }
    else if (pose === 'point') { R.x = -1.3 + s(0.8, 0.07); R.z = 0.25; eR.x = -0.2; Lr.x = -0.3; eL.x = -1.5; head.rotation.x = -0.08 + s(1.3, 0.04); }
    else if (pose === 'wait') { R.x = -2.85 + s(2.1, 0.05); R.z = 0.18 + s(2.1, 0.09); eR.x = -0.12; Lr.z = -0.45; eL.x = -1.2; head.rotation.y = s(0.5, 0.25); }
    else if (pose === 'panic') { R.x = Lr.x = -2.55; R.z = -0.28; Lr.z = 0.28; eR.x = eL.x = -2.05; head.rotation.x = 0.3; spine.rotation.x = 0.14 + s(1.5, 0.05); spine.rotation.z = s(0.9, 0.04); }
    else if (pose === 'hold') { R.x = Lr.x = -0.55; eR.x = eL.x = -1.3; head.rotation.x = 0.24; head.rotation.y = (this.faceY || 0) * 0.5; spine.rotation.y = (this.faceY || 0) * 0.3 + s(0.4, 0.04); }
    else if (pose === 'look') { R.x = Lr.x = -1.05; eR.x = eL.x = -2.2; R.z = -0.12; Lr.z = 0.12; spine.rotation.y = s(0.3, 0.3); }
    else if (pose === 'phone') { R.x = -0.7; R.z = 0.3; eR.x = -2.4; Lr.z = -0.4; eL.x = -1.1; spine.rotation.y = s(0.45, 0.12); }
    else if (pose === 'behind') { R.x = Lr.x = 0.4; eR.x = eL.x = -0.5; R.z = -0.2; Lr.z = 0.2; head.rotation.y = s(0.22, 0.2); }
    else if (this.rest === 'tablet') { R.x = Lr.x = -0.4; eR.x = eL.x = -1.3; R.z = -0.15; Lr.z = 0.15; head.rotation.x = 0.3; head.rotation.y = s(0.25, 0.08); }
    else if (this.rest === 'clasp') { R.x = Lr.x = -0.15; eR.x = eL.x = -0.55; R.z = -0.28; Lr.z = 0.28; pelvis.position.x = s(0.45, 0.012); head.rotation.y = s(0.3, 0.3); }
    else if (this.rest === 'table') { R.x = Lr.x = -0.5; eR.x = eL.x = -0.9; head.rotation.x = 0.16; head.rotation.y = (this.faceY || 0) + s(0.3, 0.18); spine.rotation.y = (this.faceY || 0) * 0.3; } // у стола: корпус и голова чуть к проходу
    else { R.x = -0.5; eR.x = -1.75; Lr.x = 0.05; eL.x = -0.15; pelvis.position.x = s(0.45, 0.02); head.rotation.y = s(0.3, 0.3); }
    // для подробной модели: кисти и пальцы
    const grip = { R: 0.25, L: 0.25 };
    if (pose === 'type') { this.typing = true; eR.y = -1.35; eL.y = 1.35; head.rotation.y += this.lookY || 0; }
    else if (pose === 'sitIdle' || pose === 'standIdle') { grip.R = 0.85; if (pose === 'sitIdle') eL.y = 1.2; }
    else if (pose === 'wait' || pose === 'draw') grip.R = 1;
    else if (pose === 'hold') { eR.y = -1.2; eL.y = 1.2; }
    else if (pose === 'phone') grip.R = 0.7;
    this.curl = grip;
    // взгляд на того, кто ждёт: свободные смотрят подолгу, занятые поглядывают
    if (this.gaze && pose !== 'wait' && pose !== 'panic') {
      const busy = !(pose === 'sitIdle' || pose === 'standIdle'), w = clamp01((Math.sin(t * 0.31 + ph * 1.7) - (busy ? 0.72 : -0.1)) * 5);
      if (w > 0) {
        let yaw = Math.atan2(this.gaze.x - this.seat.x, this.gaze.z - this.seat.z) - this.ry - spine.rotation.y;
        yaw = Math.atan2(Math.sin(yaw), Math.cos(yaw));
        const e = w * w * (3 - 2 * w);
        head.rotation.y += (Math.max(-1.15, Math.min(1.15, yaw)) - head.rotation.y) * e; head.rotation.x *= 1 - 0.7 * e;
      }
    }
    // подробная модель: кисти сидящего лежат на клавиатуре (без дела и когда ждёт левая) или печатают; стоящий без дела держит руки свободно
    if (this.support && this.support.kb) {
      const kz = this.support.kb.z0 + 0.075, drift = (f, a2) => Math.sin(t * f + ph * 3) * a2;
      if (pose === 'type') this.reach = { R: { x: 0.1 + drift(0.7, 0.022), z: kz + drift(1.1, 0.008), toe: 0.2, pitch: 0.04 }, L: { x: -0.1 + drift(0.53, 0.022), z: kz - drift(0.9, 0.008), toe: 0.2, pitch: 0.04 } };
      else if (pose === 'sitIdle') { this.reach = { R: { x: 0.115, z: kz - 0.005, toe: 0.3, pitch: -0.1 }, L: { x: -0.115, z: kz - 0.005, toe: 0.3, pitch: -0.1 } }; grip.R = grip.L = 0.2; }
      else if (pose === 'wait') { this.reach = { L: { x: -0.115, z: kz - 0.005, toe: 0.3, pitch: -0.1 } }; grip.L = 0.2; }
    }
    else if (this.standSup && (pose === 'standIdle' || pose === 'hold' || pose === 'wait')) {
      // стоящий у стола или пульта: ладони лежат на его краю, у работающего сторожа пальцы на пульте
      const z = this.standSup.edge + 0.15, work = pose === 'hold';
      this.support = this.standSup; this.typing = work;
      this.reach = { L: { x: -0.17, z, toe: 0.25, pitch: work ? 0.04 : -0.03 } };
      if (pose !== 'wait') this.reach.R = { x: 0.17, z, toe: 0.25, pitch: work ? 0.04 : -0.03 };
      grip.L = 0.2; if (pose !== 'wait') grip.R = 0.2;
    } else if (pose === 'standIdle' && this.rest === 'clasp') {
      // руки сложены перед собой: правая кисть поверх левой у пояса
      const y = HOLD_Y * (this.rig ? this.rig.scale : 1);
      const z = this.claspZ || 0;
      this.reach = { R: { pos: [0.085, y + 0.012, 0.172 + z], dir: [-0.82, -0.52, 0.1], palm: [0.1, 0.25, -1] }, L: { pos: [-0.085, y, 0.15 + z], dir: [0.82, -0.52, 0.1], palm: [-0.1, 0.25, -1] } };
      grip.R = grip.L = 0.32;
    } else if (pose === 'standIdle' && this.rest === 'tablet') {
      // планшет в двух руках: пальцы снизу, большой палец сверху
      this.reach = { R: { pos: [0.165, 1.045, 0.215], dir: [-0.55, 0.42, 0.72], palm: [-0.5, 0.75, -0.42] }, L: { pos: [-0.165, 1.045, 0.215], dir: [0.55, 0.42, 0.72], palm: [0.5, 0.75, -0.42] } };
      grip.R = grip.L = 0.3;
    } else if (pose === 'standIdle') { this.free = true; grip.R = 0.3; }
    if (this.standSup && !this.reach) this.support = null;
    for (const r of this.tab) r.show = pose === 'standIdle' && this.rest === 'tablet';
    // ждёт: камера остановки отъезжает, чтобы рука с табличкой вошла в кадр (плавно)
    { const dt = Math.max(0, Math.min(0.1, t - this.lastT)); this.lastT = t; this.waitK += ((pose === 'wait' ? 1 : 0) - this.waitK) * Math.min(1, dt * 6); }
    this.mood = pose === 'wait' ? 'wait' : pose === 'panic' ? 'error' : pose === 'sitIdle' || pose === 'standIdle' || pose === 'behind' ? 'calm' : 'focus';
    this.mug.show = (pose === 'standIdle' && !this.rest) || pose === 'sitIdle';
    for (const r of this.sign) r.show = pose === 'wait';
    this.root.updateMatrixWorld(true);
  }
}

/* ---------- мебель ---------- */

// Локальная система рабочего места: смещения в метрах от точки (u, d) на полу, с поворотом.
export function frame(block, u, d, ry = 0) {
  const o = block.P(u, 0, d), c = Math.cos(ry), s = Math.sin(ry);
  const f = (x, y, z) => new THREE.Vector3(o.x + x * c + z * s, o.y + y, o.z - x * s + z * c);
  f.ry = ry;
  return f;
}
function desk(k, g, f, { w = 1.5, dp = 0.75, top = C.oak, legs = C.ink, h = 0.74 } = {}) {
  k.box(g, f(0, h, 0), [w, 0.045, dp], top, { ry: f.ry, round: true });
  for (const [x, z] of [[-1, -1], [1, -1], [-1, 1], [1, 1]]) k.box(g, f(x * (w / 2 - 0.08), h / 2, z * (dp / 2 - 0.08)), [0.045, h, 0.045], legs, { ry: f.ry });
}
function chair(k, g, f, col = C.fabric, ry = 0, fwd = 0) {
  const o = { ry: f.ry, round: true, lod: true };
  k.box(g, f(0, 0.47, 0), [0.48, 0.08, 0.46], col, o);
  k.box(g, f(0, 0.78, -0.22), [0.46, 0.5, 0.07], col, o);
  k.cyl(g, f(0, 0.25, 0), 0.03, 0.4, C.ink, { lod: true });
  k.cyl(g, f(0, 0.03, 0), 0.26, 0.03, C.ink, { lod: true });
  k.prop('chair', g, f(0, 0, fwd), { ry, tint: col });
}
// монитор: вблизи настоящий, с картинкой cell на экране; yaw: доворот к человеку и камере
function monitor(k, g, f, x, z, { w = 0.6, h = 0.36, col = 0x2a5d70, y = 0.74, cell = CELLS.chart, yaw = 0, s = 1 } = {}) {
  const o = { ry: f.ry + yaw, lod: true };
  k.cyl(g, f(x, y + 0.1, z), 0.018, 0.2, C.ink, { lod: true });
  k.box(g, f(x, y + 0.012, z), [0.2, 0.015, 0.14], C.ink, o);
  k.box(g, f(x, y + 0.2 + h / 2, z), [w, h, 0.025], C.ink, o);
  const scr = k.glow(g, f(x, y + 0.2 + h / 2, z - 0.014 * Math.cos(yaw)), [w - 0.04, h - 0.04, 0.004], col, 1.5, o);
  scr.twin = k.prop('monitor', g, f(x, y + 0.022, z), { ry: f.ry + yaw, cell, s });
  return scr;
}
function plant(k, g, p, hgt = 1.5, seed = 1) {
  const r = rng(seed), o = { lod: true };
  k.cyl(g, new THREE.Vector3(p.x, p.y + 0.2, p.z), 0.19, 0.4, C.pot, o);
  for (let i = 0; i < 9; i++) {
    const a = (i / 9) * Math.PI * 2 + r(), tilt = 0.35 + r() * 0.6, len = hgt * (0.55 + r() * 0.45);
    const dir = new THREE.Vector3(Math.cos(a) * Math.sin(tilt), Math.cos(tilt), Math.sin(a) * Math.sin(tilt));
    k.sph(g, new THREE.Vector3(p.x, p.y + 0.4, p.z).addScaledVector(dir, len * 0.5), [0.2 + r() * 0.1, len, 0.035], i % 3 ? C.leaf : 0x4f7d52, { ry: -a + Math.PI / 2, rz: 0, rx: tilt, lod: true });
  }
  k.prop('plantBig', g, p, { ry: seed, s: hgt / 1.5 });
}
function books(k, g, block, u0, u1, h, d, seed) {
  const r = rng(seed), cols = [0xd9d2c4, 0x8fa58a, 0x2f4a6b, 0xc46a45, 0xf0ede7, 0x6b4a33, 0xd2a23a, 0x9aa3a8];
  let u = u0;
  while (u < u1) {
    if (r() < 0.16) { u += 0.12 + r() * 0.25; continue; }
    const w = 0.03 + r() * 0.045, hh = 0.2 + r() * 0.1;
    k.box(g, block.P(u + w / 2, h + hh / 2, d), [w, hh, 0.17], cols[Math.floor(r() * cols.length)]);
    u += w + 0.004;
  }
}
const SCREENS = { teamlead: CELLS.board, strategist: CELLS.table, buyer: CELLS.chart, reports: CELLS.chart, copywriter: CELLS.doc, intel: CELLS.code };
// sx: с какой стороны от человека проход (там стоит камера остановки): монитор сдвинут от неё и довёрнут к ней
export function seatedPlace(k, g, block, kind, u, d, ry, screen = 0x2a5d70, opt = {}) {
  const f = frame(block, u, d, ry), sx = opt.sx || 1;
  desk(k, g, f, opt.desk);
  // стул стоит со стороны -z стола, человек смотрит на стол (+z в своей системе)
  const cf = frame(block, u, d, ry);
  chair(k, g, Object.assign((x, y, z) => cf(x, y, z - 0.62), { ry: ry + Math.PI }), opt.chair ?? C.blue, ry, 0.1);
  const scr = monitor(k, g, f, -sx * 0.14, 0.2, { col: screen, cell: SCREENS[kind] ?? CELLS.chart, yaw: -sx * 0.5 });
  k.box(g, f(0.05, 0.775, -0.14), [0.42, 0.018, 0.14], C.ink, { ry, lod: true });
  k.prop('keyboard', g, f(0, 0.763, -0.16), { ry: ry + Math.PI });
  k.prop('mouse', g, f(sx * 0.36, 0.763, -0.15), { ry: ry + Math.PI });
  const p = new Person(k, g, kind, cf(0, 0, -0.56), ry, opt.walk);
  p.lookY = -sx * 0.22; // голова чуть к экрану
  // опора для кистей в осях человека: стол (верх, ближний край, полуширина) и клавиатура
  const dk = { w: 1.5, dp: 0.75, h: 0.74, ...(opt.desk || {}) }, top = dk.h + 0.0225, kz = 0.56 - 0.16;
  p.support = { desk: top, edge: 0.56 - dk.dp / 2, half: dk.w / 2, kb: { x0: -KEYBOARD.w / 2, x1: KEYBOARD.w / 2, z0: kz - KEYBOARD.d / 2, z1: kz + KEYBOARD.d / 2, y0: 0.763 + KEYBOARD.near, y1: 0.763 + KEYBOARD.far } };
  return { f, person: p, screen: scr };
}

/* ---------- отделы ---------- */

/* ---------- этаж проекта: общая планировка, места по ролям ---------- */

function shell(k, b) {
  const { W, D, H } = b;
  k.box(0, b.P(W / 2, H / 2, D + 0.06), [W, H, 0.12], C.plaster);
  k.box(0, b.P(W / 2, 0.05, D - 0.01), [W, 0.1, 0.02], 0xcfcac0);
  const n = Math.round(W / 2.4);
  // стойки остекления помечены front: в раскрытом макете их убираем, чтобы не закрывали людей
  for (let i = 0; i <= n; i++) k.box(0, b.P((W / n) * i, H / 2, 0.0), [0.06, H, 0.09], C.ink, { front: true });
  for (const u of [0, W]) for (let i = 1; i <= 2; i++) k.box(0, b.P(u, H / 2, (D / 3) * i), [0.09, H, 0.06], C.ink, { front: true });
  k.box(0, b.P(W / 2, H - 0.04, 0), [W, 0.08, 0.1], C.ink, { front: true });
  const s0 = 0.5, s1 = Math.min(6.3, W * 0.32);
  for (let u = s0; u < s1; u += 0.115) k.box(0, b.P(u, H / 2 - 0.05, D - 0.03), [0.055, H - 0.3, 0.05], C.oak);
  k.box(0, b.P((s0 + s1) / 2, H / 2 - 0.05, D + 0.0), [s1 - s0 + 0.1, H - 0.3, 0.02], C.oakD);
  // лифт в ядре башни: отсюда люди приходят на этаж
  k.box(0, b.P(W / 2, 1.2, D - 0.02), [1.7, 2.4, 0.08], C.ink);
  for (const x of [-0.4, 0.4]) k.box(0, b.P(W / 2 + x, 1.14, D - 0.07), [0.76, 2.2, 0.03], C.steel);
  k.glow(0, b.P(W / 2, 2.55, D - 0.06), [0.34, 0.1, 0.02], 0xffd9a0, 1.8);
  // раскрытый этаж: дерево до краёв плиты, стена с лифтом переходит в срез ядра башни, а не стоит в воздухе
  const bx = b.box, o = { open: true }, back = bx.z1 - bx.z0 + bx.bb, DECK = 0xcfa978;
  k.box(0, b.P((W + bx.br - bx.bl) / 2, 0, -bx.bf / 2), [W + bx.bl + bx.br, 0.012, bx.bf], DECK, o);
  for (const [w, u] of [[bx.bl, -bx.bl / 2], [bx.br, W + bx.br / 2]]) {
    if (w < 0.01) continue;
    k.box(0, b.P(u, 0, (D + 0.12) / 2), [w, 0.012, D + 0.12], DECK, o);
    k.box(0, b.P(u, H / 2, D + 0.06), [w, H, 0.12], C.plaster, o);
  }
  const rest = back - D - 0.12, cx = (W + bx.br - bx.bl) / 2, cw = W + bx.bl + bx.br;
  if (rest > 0.05) {
    // ядро ступенью: у стены в полную высоту, дальше ниже, чтобы срез не нависал над этажом
    const f = Math.min(1.3, rest);
    k.box(0, b.P(cx, H / 2 - 0.03, D + 0.12 + f / 2), [cw, H - 0.06, f], 0xd3cdc1, o);
    k.box(0, b.P(cx, H - 0.03, D + 0.12 + f / 2), [cw, 0.06, f], 0x63615d, o);
    if (rest - f > 0.05) {
      k.box(0, b.P(cx, H * 0.21, D + 0.12 + f + (rest - f) / 2), [cw, H * 0.42, rest - f], 0xc4beb2, o);
      k.box(0, b.P(cx, H * 0.42 + 0.02, D + 0.12 + f + (rest - f) / 2), [cw, 0.04, rest - f], 0x63615d, o);
    }
  }
}
function artwork(k, b, u, h, w, hh, col) {
  const d = b.D - 0.09;
  k.box(0, b.P(u, h, d), [w + 0.06, hh + 0.06, 0.035], C.ink);
  k.box(0, b.P(u, h, d - 0.02), [w, hh, 0.02], col);
  k.box(0, b.P(u - w * 0.08, h - hh * 0.06, d - 0.032), [w * 0.5, hh * 0.52, 0.006], new THREE.Color(col).multiplyScalar(0.72));
  k.box(0, b.P(u + w * 0.3, h + hh * 0.3, d - 0.032), [w * 0.2, hh * 0.12, 0.006], C.mustard);
}
function pendants(k, b, u, d, n = 3, g = 0, on = 1) {
  for (let i = 0; i < n; i++) {
    const uu = u + (i - (n - 1) / 2) * 0.55, drop = 1.05 + (i % 2) * 0.28;
    k.cyl(g, b.P(uu, b.H - drop / 2, d), 0.006, drop, C.ink);
    k.glow(g, b.P(uu, b.H - drop - 0.11, d), [0.24, 0.24, 0.24], on ? 0xffd9a0 : 0x8a8478, on ? 2.6 : 0.35, { sph: true });
  }
}
function shelves(k, b, u0, u1, seed) {
  const d = b.D - 0.17;
  for (let i = 0; i < 3; i++) {
    const h = 1.5 + i * 0.6;
    k.box(0, b.P((u0 + u1) / 2, h, d), [u1 - u0, 0.035, 0.3], C.oak);
    books(k, 0, b, u0 + 0.08, u1 - 0.1, h + 0.018, d, seed + i);
  }
  for (const u of [u0, u1]) k.box(0, b.P(u, 2.1, d), [0.03, 1.8, 0.3], C.oak);
}
// доска на ножках перед человеком: общая заготовка для нескольких ролей
function board(k, g, f, z, w, cols, { base = C.cork, rows = 2, per = 4, hgt = 1.0, cell = CELLS.plan } = {}) {
  const lod = true;
  k.prop('board', g, f(0, 0, z), { ry: f.ry, s: [w / 1.5, 1, 1], tint: base, cell });
  for (const x of [-w / 2 + 0.1, w / 2 - 0.1]) k.box(g, f(x, 0.85, z + 0.04), [0.04, 1.7, 0.04], C.ink, { ry: f.ry, lod });
  k.box(g, f(0, 1.45, z), [w, hgt, 0.04], base, { ry: f.ry, lod });
  const cw = (w - 0.2) / per, ch = (hgt - 0.16) / rows;
  for (let i = 0; i < rows * per; i++) k.box(g, f(-w / 2 + 0.1 + cw * ((i % per) + 0.5), 1.45 + hgt / 2 - 0.08 - ch * (Math.floor(i / per) + 0.5), z - 0.026), [cw * 0.8, ch * 0.8, 0.012], cols[i % cols.length], { ry: f.ry, lod });
}
// Место по роли. f: местная система, человек смотрит вдоль +z. Возвращает человека и главный экран.
export function station(k, g, b, a, slot, accent, walk, sx = 1) {
  const ry = slot.face > 0 ? Math.PI / 2 : -Math.PI / 2, f = frame(b, slot.u, slot.d, ry), kit = a.kit;
  const stand = (z, r = 0) => new Person(k, g, kit, f(0, 0, z), ry + r, walk);
  const side = frame(b, slot.u + slot.face * 0.1, slot.d, slot.row === 'f' ? 0 : Math.PI); // доска сидящих стоит сбоку, у окна или стены
  let person, screen = null;
  const L0 = { lod: true };
  if (kit === 'designer') {
    for (const x of [-0.34, 0.34]) k.box(g, f(x, 0.95, 0.72), [0.04, 1.95, 0.04], C.oakD, { ry, rx: 0.17, lod: true });
    k.box(g, f(0, 0.9, 1.12), [0.04, 1.8, 0.04], C.oakD, { ry, rx: -0.3, lod: true });
    k.box(g, f(0, 0.78, 0.64), [0.9, 0.04, 0.1], C.oakD, { ry, lod: true });
    k.box(g, f(0, 1.42, 0.74), [1.0, 1.25, 0.03], C.paper, { ry, rx: 0.17, lod: true });
    k.cyl(g, f(0.12, 1.62, 0.69), 0.24, 0.012, accent, { ry, rx: Math.PI / 2 + 0.17, lod: true });
    k.box(g, f(-0.2, 1.16, 0.61), [0.42, 0.3, 0.012], C.blue, { ry, rx: 0.17, rz: 0.2, lod: true });
    k.box(g, f(0.26, 1.1, 0.6), [0.2, 0.2, 0.012], C.mustard, { ry, rx: 0.17, lod: true });
    k.prop('easel', g, f(0, 0, 0.7), { ry, cell: CELLS.sketch });
    k.cyl(g, f(-0.8, 0.5, 0.1), 0.2, 0.04, C.oak); k.cyl(g, f(-0.8, 0.25, 0.1), 0.02, 0.5, C.ink);
    for (let i = 0; i < 4; i++) k.box(g, f(-0.86 + i * 0.05, 0.53, 0.06 + i * 0.03), [0.06, 0.012, 0.2], [C.verm, C.mustard, C.sage, C.blue][i], { ry: ry + i * 0.2 });
    person = stand(-0.05, sx * 0.5); person.rest = 'clasp'; person.claspZ = 0.075; // платье шире костюма
  } else if (kit === 'creatives') {
    board(k, g, f, 0.95, 1.9, [accent, C.sage, C.mustard, C.blue, C.paper, C.terra], { per: 5, cell: CELLS.mood });
    person = stand(-0.2, sx * 0.5); person.rest = 'tablet'; // подальше от доски: камера остановки видит и человека, и доску
  } else if (kit === 'scout') {
    k.cyl(g, f(0, 1.0, 0.75), 0.5, 0.05, C.walnut, L0); k.cyl(g, f(0, 0.5, 0.75), 0.04, 1.0, C.ink, L0); k.cyl(g, f(0, 0.02, 0.75), 0.3, 0.03, C.ink, L0);
    screen = k.glow(g, f(0, 1.03, 0.75), [0.8, 0.004, 0.8], 0x2a6f86, 1.4, { ry, lod: true });
    for (const [x, z] of [[-0.2, 0.6], [0.15, 0.9], [0.25, 0.62]]) k.cyl(g, f(x, 1.07, z), 0.03, 0.07, accent, L0);
    screen.twin = k.prop('roundTable', g, f(0, 0, 0.75), { ry, cell: CELLS.map });
    person = stand(0, 0); person.rest = 'table'; person.faceY = sx * 0.45;
    person.standSup = { desk: ROUND_TOP + 0.0015, edge: 0.75 - 0.44, half: 0.24 };
  } else if (kit === 'presale') {
    board(k, g, f, 0.9, 1.1, [C.paper], { base: C.paper, rows: 1, per: 1, hgt: 1.2, cell: CELLS.funnel });
    for (let i = 0; i < 4; i++) k.box(g, f(-0.3 + i * 0.2, 1.2 + i * 0.09, 0.87), [0.12, 0.3 + i * 0.18, 0.012], i === 3 ? accent : C.blue, { ry, lod: true });
    person = stand(0, sx * 0.5); person.rest = 'clasp';
  } else if (kit === 'guard') {
    k.box(g, f(0, 0.55, 0.75), [1.0, 1.1, 0.42], 0x2b3038, { ry, round: true, lod: true });
    k.box(g, f(0, 1.2, 0.7), [0.9, 0.5, 0.05], C.ink, { ry, rx: -0.5, lod: true });
    screen = k.glow(g, f(0, 1.21, 0.67), [0.82, 0.42, 0.004], 0x2a6f86, 1.5, { ry, rx: -0.5, lod: true });
    for (let i = 0; i < 4; i++) k.glow(g, f(-0.33 + i * 0.22, 0.9, 0.535), [0.1, 0.04, 0.01], i === 1 ? 0xd8f24a : 0x7fe0f0, 2, L0);
    screen.twin = k.prop('console', g, f(0, 0, 0.75), { ry, cell: CELLS.dash });
    person = stand(0.14, 0); person.rest = 'table'; person.faceY = sx * 0.5;
    person.standSup = { desk: CONSOLE_TOP, edge: 0.75 - 0.25 - 0.14, half: 0.5 };
  } else if (kit === 'owner') {
    person = stand(0);
  } else {
    const tl = kit === 'teamlead';
    const s = seatedPlace(k, g, b, kit, slot.u, slot.d, ry, 0x2a5d70, { walk, sx, chair: tl ? C.vermD : C.blue, desk: tl ? { w: 1.8, top: C.walnut, legs: C.ink } : undefined });
    person = s.person; screen = s.screen;
    const L = { lod: true };
    if (kit === 'copywriter') {
      k.box(g, f(-0.5, 0.79, -0.12), [0.24, 0.05, 0.32], C.paper, { ry: ry + 0.1, lod: true });
      k.cyl(g, f(0.6, 0.83, -0.2), 0.04, 0.1, accent, L);
      // мятые черновики: в корзине у стола (раньше белые шары лежали на полу и читались плохо)
      k.cyl(g, f(-sx * 0.95, 0.15, -0.35), 0.13, 0.3, 0x3a3f47, L);
      k.prop('bin', g, f(-sx * 0.95, 0, -0.35), { ry: ry + (sx > 0 ? 2.2 : 0.9) });
      k.prop('papers', g, f(-sx * 0.5, 0.763, -0.1), { ry: ry + Math.PI + 0.15, cell: CELLS.paper });
      k.prop('mug', g, f(sx * 0.6, 0.763, 0.05), { ry: ry + 1, tint: accent });
      k.prop('notebook', g, f(-sx * 0.45, 0.763, 0.22), { ry: ry + 0.4, tint: C.blue });
    } else if (kit === 'buyer') {
      for (const x of [-0.56, 0.72]) {
        const yw = x < 0 ? 0.45 : -0.45, o = { ry: ry + yw, lod: true };
        k.box(g, f(x, 1.12, 0.16), [0.5, 0.34, 0.025], C.ink, o); k.glow(g, f(x, 1.12, 0.145), [0.46, 0.3, 0.004], 0x33527a, 1.4, o);
        if (x * sx < 0) k.prop('monitor', g, f(x - sx * 0.14, 0.763, 0.2), { ry: ry + yw + sx * 0.2, cell: CELLS.feed, s: 0.86 }); // второй экран только с дальней от камеры стороны: ближний закрывал человека
      }
      k.prop('mug', g, f(sx * 0.62, 0.763, -0.22), { ry: ry + 2, tint: C.mustard });
      k.prop('phone', g, f(-sx * 0.4, 0.763, -0.2), { ry: ry + 0.3 });
    } else if (kit === 'reports') {
      board(k, g, side, 1.05, 1.3, [C.paper], { base: C.paper, rows: 1, per: 1, hgt: 0.9, cell: CELLS.chart });
      for (let i = 0; i < 5; i++) k.box(g, side(-0.44 + i * 0.22, 1.12 + (0.1 + i * 0.07), 1.02), [0.14, 0.2 + i * 0.14, 0.012], i === 4 ? accent : C.sage, { ry: side.ry, lod: true });
      k.prop('papers', g, f(-sx * 0.52, 0.763, -0.08), { ry: ry + Math.PI - 0.2, cell: CELLS.paper });
      k.prop('plantSmall', g, f(-sx * 0.62, 0.763, -0.2), { ry: 1, s: 0.85 });
      k.prop('pens', g, f(-sx * 0.55, 0.763, 0.24), { tint: C.sage });
      k.prop('mug', g, f(sx * 0.6, 0.763, -0.14), { ry: ry + 0.6, tint: C.sage });
    } else if (kit === 'strategist') {
      board(k, g, side, 1.05, 1.5, [C.mustard, C.paper, accent, C.paper, C.sage, C.mustard], { base: 0xe9e6df, rows: 3, per: 4, hgt: 1.0, cell: CELLS.plan });
      k.prop('notebook', g, f(-sx * 0.5, 0.763, -0.12), { ry: ry + 0.2, tint: C.walnut });
      k.prop('mug', g, f(sx * 0.6, 0.763, 0.0), { ry: ry - 1, tint: 0x33527a });
      k.prop('lamp', g, f(-sx * 0.62, 0.763, 0.26), { ry: ry + (sx > 0 ? Math.PI : 0) - sx * 0.4 });
    } else if (kit === 'intel') {
      const o = { ry: ry + 0.4, lod: true };
      k.box(g, f(-0.52, 1.1, 0.18), [0.46, 0.32, 0.025], C.ink, o); k.glow(g, f(-0.52, 1.1, 0.165), [0.42, 0.28, 0.004], 0x1d4a3a, 1.5, o);
      k.prop('monitor', g, f(sx * 0.48, 0.763, 0.16), { ry: ry - sx * 0.25, cell: CELLS.map, s: 0.86 });
      k.box(g, f(-sx * 0.6, 0.8, 0), [0.3, 0.08, 0.22], 0x2b3038, { ry, round: true, mat: K.metal });
      k.prop('phone', g, f(-sx * 0.3, 0.763, -0.2), { ry: ry - 0.4 });
      k.prop('mug', g, f(sx * 0.62, 0.763, -0.16), { ry: ry + 2.2, tint: 0x2b3038 });
    } else if (tl) {
      // место менеджера у входа: лампа над столом горит всегда, на столе бумаги, растение и мелочи
      k.cyl(g, f(-0.7, 0.77, 0.24), 0.07, 0.012, C.ink, L); k.cyl(g, f(-0.7, 0.95, 0.24), 0.008, 0.36, C.ink, L);
      k.glow(g, f(-0.64, 1.14, 0.18), [0.16, 0.05, 0.12], 0xffd9a0, 2.2, { ry, lod: true });
      k.cyl(g, f(-sx * 0.78, 0.82, -0.14), 0.06, 0.12, C.pot, L); k.sph(g, f(-sx * 0.78, 0.98, -0.14), [0.2, 0.24, 0.2], C.leaf, L);
      k.box(g, f(0.55, 0.78, -0.15), [0.3, 0.04, 0.22], C.paper, { ry: ry - 0.2, lod: true });
      k.prop('lamp', g, f(-sx * 0.72, 0.763, 0.22), { ry: ry + (sx > 0 ? Math.PI : 0) - sx * 0.5 });
      k.prop('plantSmall', g, f(-sx * 0.78, 0.763, -0.14), { ry: 2, s: 1.0 }); // с дальней от камеры стороны: стол и руки не закрывает
      k.prop('papers', g, f(sx * 0.5, 0.763, -0.14), { ry: ry + Math.PI - sx * 0.25, cell: CELLS.paper });
      k.prop('pens', g, f(-sx * 0.42, 0.763, 0.26), { tint: C.vermD });
      k.prop('phone', g, f(sx * 0.62, 0.763, 0.1), { ry: ry + 0.25 });
      k.prop('mug', g, f(-sx * 0.42, 0.763, 0.04), { ry: ry + 1.2, tint: C.vermD });
    }
  }
  return { person, screen };
}
const SPARE = [C.sage, C.blue, C.terra, C.mustard];
function spareDesk(k, b, slot, i = 0) {
  const ry = slot.face > 0 ? Math.PI / 2 : -Math.PI / 2, f = frame(b, slot.u, slot.d, ry);
  desk(k, 0, f);
  chair(k, 0, Object.assign((x, y, z) => f(x, y, z - 0.75), { ry: ry + Math.PI }), SPARE[i % SPARE.length], ry + (i % 2 ? 0.5 : -0.3));
}
// уголок у задней стены: диван, столик, ковёр
function nook(k, b, u, accent) {
  const d = b.D - 0.62, rug = new THREE.Color(accent).lerp(new THREE.Color(C.plaster), 0.45);
  k.box(0, b.P(u, 0.014, d - 0.75), [2.4, 0.02, 2.1], rug);
  k.box(0, b.P(u, 0.26, d), [1.9, 0.32, 0.8], C.sage, { round: true });
  k.box(0, b.P(u, 0.6, d + 0.32), [1.9, 0.5, 0.2], C.sage, { round: true });
  for (const s of [-1, 1]) k.box(0, b.P(u + s * 0.9, 0.46, d), [0.18, 0.32, 0.8], C.sage, { round: true });
  k.box(0, b.P(u - 0.55, 0.6, d + 0.16), [0.38, 0.34, 0.13], C.mustard, { round: true, rx: -0.25 });
  k.cyl(0, b.P(u + 0.1, 0.34, d - 1.05), 0.36, 0.05, C.walnut); k.cyl(0, b.P(u + 0.1, 0.17, d - 1.05), 0.04, 0.3, C.ink);
  k.cyl(0, b.P(u + 0.2, 0.41, d - 1.0), 0.05, 0.09, C.paper, { lod: true });
  k.prop('mug', 0, b.P(u + 0.2, 0.366, d - 1.0), { ry: 1 });
}
function lounge(k, b, u, d, accent) {
  k.box(0, b.P(u, 0.012, d - 0.2), [4.3, 0.024, 2.9], 0xd9d3c6);
  k.box(0, b.P(u, 0.24, d + 0.95), [2.5, 0.3, 0.95], C.boucle, { round: true });
  k.box(0, b.P(u, 0.56, d + 1.36), [2.5, 0.52, 0.24], C.boucle, { round: true });
  for (const s of [-1, 1]) k.box(0, b.P(u + s * 1.18, 0.46, d + 0.95), [0.2, 0.34, 0.95], C.boucle, { round: true });
  k.box(0, b.P(u - 0.8, 0.62, d + 1.18), [0.42, 0.36, 0.14], accent, { round: true, rx: -0.25 });
  k.cyl(0, b.P(u - 0.1, 0.33, d - 0.25), 0.48, 0.05, C.walnut); k.cyl(0, b.P(u - 0.1, 0.16, d - 0.25), 0.05, 0.3, C.ink);
}

// Камера остановки считается от человека: стоит в проходе сбоку и чуть спереди, смотрит в середину фигуры.
// Так человек виден целиком и в три четверти, а монитор или доска его не закрывают.
// Камера остановки: три четверти спереди, со стороны прохода, чуть сверху: видны лицо и руки, монитор сбоку от линии взгляда.
export function camFor(person, f, sx) {
  const seated = person.seated, h = seated ? 1.4 : 1.85, o = f(0, 0, 0);
  const eyeV = person.seat.clone().add(f(sx * (seated ? 1.5 : 2.0), 0, seated ? 1.5 : person.rest === 'table' ? 0.8 : 0.35).sub(o)); // стоящие довёрнуты к проходу сами, а перед ними доска: камера не заходит за неё
  eyeV.y = person.seat.y + (seated ? 1.55 : 1.6);
  return { eyeV, lookV: person.seat.clone().add(f(0, 0, seated ? 0.12 : 0).sub(o)).setY(person.seat.y + h / 2 + (seated ? 0.12 : 0)), h };
}

// Собирает этаж под тех, кто на нём сейчас есть. Вызывается заново, когда состав меняется.
// arrive / leave: { idАгента: времяНачала } для прохода от лифта и обратно.
export function furnish(block, patchRoom, { arrive = {}, leave = {}, asks = 0, dur = 5 } = {}) {
  if (block.kit) block.kit.dispose();
  const k = new Kit(block, patchRoom), b = block, { W, D } = b, fl = b.fl, agents = fl.agents;
  const accent = new THREE.Color(fl.accent || '#e2512a').getHex(), places = {};
  shell(k, b);
  artwork(k, b, 3.3, 2.75, 2.0, 1.1, accent);
  plant(k, 0, b.P(0.6, 0, 0.55), 1.6, W * 7);
  plant(k, 0, b.P(W - 0.6, 0, 0.55), 1.3, W * 3);
  const V = (u, d) => b.P(u, 0, d);
  if (fl.hall) {
    // зал решений: длинный стол, на нём по светящейся табличке на каждое решение
    lounge(k, b, 4.6, 3.0, accent); shelves(k, b, W - 6.4, W - 1.6, 11); pendants(k, b, W / 2 + 3, 2.6, 5);
    const f = frame(b, W / 2 + 3, 3.9, 0);
    k.box(0, f(0, 0.76, 1.3), [4.6, 0.06, 1.2], C.walnut, { round: true });
    for (const x of [-1.9, 1.9]) k.box(0, f(x, 0.38, 1.3), [0.08, 0.74, 0.9], C.ink);
    for (let i = 0; i < asks; i++) { k.box(1, f(-1.2 + i * 1.1, 0.81, 1.2), [0.5, 0.03, 0.36], C.ink, { rx: 0 }); k.glow(1, f(-1.2 + i * 1.1, 0.83, 1.2), [0.44, 0.004, 0.3], 0xd8f24a, 1.6); }
    const person = new Person(k, 1, 'owner', f(0, 0, 0), 0);
    places.owner = { person, screen: null, ...camFor(person, f, 1), spot: [W / 2 + 3, 3.3] };
  } else {
    shelves(k, b, W - 5.6, W - 1.2, fl.id.length * 7);
    const staff = agents.filter((a) => !a.manager), seatOf = (a) => a.seat ?? staff.indexOf(a);
    const L = layout(W, D, 11), taken = new Set(staff.map(seatOf));
    const lively = agents.some((a) => a.state === 'working' || a.state === 'waiting' || a.state === 'error'); // на тихом этаже подвесы погашены
    pendants(k, b, W * 0.3, L.aisle, 2, 0, lively); pendants(k, b, W * 0.72, L.aisle, 2, 0, lively);
    L.people.filter((s, i) => !taken.has(i)).slice(0, Math.max(0, 4 - staff.length)).forEach((s, i) => spareDesk(k, b, s, i));
    if (!taken.has(10) && W >= 15) nook(k, b, 1.1 + ((W - 2.2) / 6) * 2.3, accent); // место b2 занимают последним
    agents.forEach((a, i) => {
      const g = i + 1, slot = a.manager ? L.manager : L.people[seatOf(a)];
      if (!slot) return;
      const t0 = arrive[a.id] ?? leave[a.id];
      const walk = t0 == null ? null : { t0, dur, out: leave[a.id] != null, pts: pathTo(W, D, slot).map(([u, d]) => V(u, d)) };
      const sx = (slot.row === 'f' ? 1 : -1) * slot.face; // в какую сторону от человека проход
      const st = station(k, g, b, a, slot, accent, walk, sx);
      const front = slot.row === 'f', eu = Math.min(Math.max(slot.u + slot.face * 3.0, 0.9), W - 0.9);
      // у стоящих перед доской или мольбертом камера сзади сбоку: видно и человека, и над чем он работает
      const rear = ['designer', 'creatives', 'presale', 'scout', 'guard'].includes(a.kit);
      const eye = rear ? [slot.u - slot.face * 1.9, 1.5, L.aisle + (front ? 0.55 : -0.55)] : [eu, 1.4, L.aisle + (front ? 0.5 : -0.5)];
      const look = rear ? [slot.u + slot.face * 0.45, 1.2, slot.d] : [slot.u + slot.face * 0.1, 1.08, slot.d + (front ? -0.1 : 0.1)];
      places[a.id] = { ...st, slot, ...camFor(st.person, frame(b, slot.u, slot.d, slot.face > 0 ? Math.PI / 2 : -Math.PI / 2), sx), spot: [slot.u, slot.d] };
    });
    if (L.manager) {
      pendants(k, b, L.manager.u, L.manager.d, 1, agents.findIndex((a) => a.manager) + 1);
      // стена за менеджером: три картины и часы (видны только вблизи)
      const u0 = W / 2 + 1.75, wall = D - 0.02;
      [CELLS.art1, CELLS.art2, CELLS.art3].forEach((cell, i) => k.prop('frame', 0, b.P(u0 + i * 0.86, 1.72, wall), { ry: Math.PI, cell, tint: i === 1 ? 0x2a2c31 : C.oak }));
      k.prop('clock', 0, b.P(W / 2 + 1.12, 2.3, wall), { ry: Math.PI });
    }
  }
  k.build();
  block.kit = k; block.places = places;
  return { kit: k, places };
}
