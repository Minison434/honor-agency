// Главный модуль 3D-версии: состояние, свет, камера-режиссёр, интерфейс, демо-жизнь.
import * as THREE from 'three';
import { makePlan } from './plan.js';
import { buildSky, skyUniforms, SUN } from './sky.js';
import { buildTower, buildSlice, PULL } from './tower.js';
import { furnish, warmPeople } from './interior.js';
import { createPeriod, liveLimit, plan as framePlan } from './pace.js';
import { createStage } from './stage.js';
import { clamp, lerp, smooth, ease, esc } from './util.js';
import DEMO from '../demo/demo.json';
import { derive, counts, applyEvent as modelEvent, decide as modelDecide, decisionOf, MODE_LABEL, STATE_LABEL } from './model.js';
import { normalize, ageInfo, asksByProject, splitRef, heroSummary, askCards, moreQuestions, clipWords } from './live.js';
import { pultOn, initPult, pultFloor } from './pult.js';

const $ = (s, r = document) => r.querySelector(s);
const params = new URLSearchParams(location.search);
const reduced = matchMedia('(prefers-reduced-motion: reduce)');
const narrow = matchMedia('(max-width: 860px)');

const glyph = (st) => {
  const r = 5;
  const b = st === 'working' ? `<circle class="gl gl-working" r="${r}"/>`
    : st === 'waiting' ? `<path class="gl gl-waiting" d="M0,${-r - 1.5}L${r + 1.5},0L0,${r + 1.5}L${-r - 1.5},0Z"/>`
    : st === 'error' ? `<path class="gl gl-error" d="M${-r},${-r}L${r},${r}M${r},${-r}L${-r},${r}"/>`
    : st === 'queued' ? `<circle class="gl gl-idle" r="${r - 1}"/><circle class="gl gl-dot" r="1.6"/>`
    : `<circle class="gl gl-idle" r="${r - 1}"/>`;
  return `<svg class="g" viewBox="-9 -9 18 18" width="18" height="18" aria-hidden="true">${b}</svg>`;
};
const ARROW = {
  up: '<svg viewBox="0 0 14 14" width="14" height="14" aria-hidden="true"><path d="M7,12V2M2.5,6.5L7,2l4.5,4.5" fill="none" stroke="currentColor" stroke-width="1.6"/></svg>',
  down: '<svg viewBox="0 0 14 14" width="14" height="14" aria-hidden="true"><path d="M7,2v10M2.5,7.5L7,12l4.5-4.5" fill="none" stroke="currentColor" stroke-width="1.6"/></svg>',
  right: '<svg viewBox="0 0 16 12" width="16" height="12" aria-hidden="true"><path d="M10,1l5,5-5,5M15,6H1" fill="none" stroke="currentColor" stroke-width="1.6"/></svg>',
  left: '<svg viewBox="0 0 16 12" width="16" height="12" aria-hidden="true"><path d="M6,1L1,6l5,5M1,6h14" fill="none" stroke="currentColor" stroke-width="1.6"/></svg>',
};
const plural = (n, a, b, c) => { const m = n % 100, k = n % 10; return m > 10 && m < 20 ? c : k === 1 ? a : k > 1 && k < 5 ? b : c; };

/* ---------- состояние ---------- */
// Этаж = проект. Этажи и люди на них выводятся из данных (model.js) заново после каждого изменения.
const data = JSON.parse(JSON.stringify(DEMO));
// Живые данные: window.HONOR_DATA из data.js рядом со страницей. Есть и валидны — режим live, демо выключено.
const POLL_MS = 30000;
const boot = normalize(window.HONOR_DATA);
let LIVE = !!boot, meta = boot ? boot.meta : null, snapSig = boot ? JSON.stringify([boot.data, boot.meta.doneToday]) : null;
if (boot) { data.projects = boot.data.projects; data.people = boot.data.people; data.tasks = boot.data.tasks; data.decisions = boot.data.decisions; }
// проверочные наборы: ?projects=3 или 20 (сколько этажей), ?all=1 (все роли на первом проекте); в live игнорируются
if (params.has('projects') && !LIVE) {
  const n = Number(params.get('projects')), base = data.projects.slice();
  data.projects = base.slice(0, n);
  for (let i = base.length; i < n; i++) data.projects.push({ ...base[i % base.length], id: 'demo' + i, name: `Демо-проект ${i + 1}`, short: `Демо ${i + 1}` });
  const ids = new Set(data.projects.map((p) => p.id));
  data.tasks = data.tasks.filter((t) => ids.has(t.project));
  for (let i = base.length; i < n; i += 3) data.tasks.push({ id: 'demo-t' + i, project: 'demo' + i, person: data.people[1 + (i % 9)].id, state: 'working', title: 'Демо-задача', detail: '', last: '', since: '' });
  data.decisions = data.decisions.filter((d) => data.tasks.some((t) => t.id === d.task));
  data.timeline.events = [];
}
if (params.has('all') && !LIVE) for (const p of data.people) if (!p.manager && !data.tasks.some((t) => t.project === data.projects[0].id && t.person === p.id)) data.tasks.push({ id: 'all-' + p.id, project: data.projects[0].id, person: p.id, state: 'queued', title: 'Проверочная задача', detail: '', last: '', since: '' });
const S = {
  floors: [], agents: new Map(), floorOf: new Map(), ghosts: {}, arrive: {}, leave: {},
  sel: '', mode: 'hero', floor: null, k: 0, tf: 0, p: 0, pT: 0, stop: 0, time: 0,
};
const WALK = 5; // секунд от лифта до места
function remodel() {
  S.floors = derive(data); S.agents.clear(); S.floorOf.clear();
  for (const fl of S.floors) for (const a of fl.agents) { S.agents.set(a.id, a); S.floorOf.set(a.id, fl); }
}
remodel();
S.sel = (S.floors.find((f) => !f.hall) || S.floors[0]).id;
function fixSel() { if (!B.has(S.sel)) S.sel = (S.floors.find((f) => !f.hall) || S.floors[0]).id; }
const floorById = (id) => S.floors.find((f) => f.id === id);
const label = (a) => (a.kit === 'owner' ? (data.decisions.length ? `на столе решений: ${data.decisions.length}` : 'стол чист') : STATE_LABEL[a.state]);

/* ---------- сцена ---------- */
const app = $('#app'), canvas = $('#gl');
let plan = makePlan(S.floors);
const ext = new THREE.Scene(), focus = new THREE.Scene();
focus.userData.active = false;
const camera = new THREE.PerspectiveCamera(30, 1, 0.3, 9000);
const sky = buildSky();
ext.add(sky.group);
let tower = buildTower(plan, S.floors);
ext.add(tower.stat);
const slice = buildSlice();
ext.add(slice);
let B = tower.blocks;
const sign = (fl) => fl.agents.map((a) => a.id).join() + (fl.agents.some((a) => a.state === 'working' || a.state === 'waiting' || a.state === 'error') ? '!' : '') + (fl.hall ? '#' + data.decisions.length : '');
// Место закрепляется за человеком, пока он на этаже: соседи не пересаживаются, когда кто-то пришёл или ушёл.
function seats(b) {
  const m = b.seatOf || (b.seatOf = new Map()), staff = b.fl.agents.filter((a) => !a.manager && a.kit !== 'owner'), ids = new Set(staff.map((a) => a.id));
  for (const id of [...m.keys()]) if (!ids.has(id)) m.delete(id);
  for (const a of staff) { if (!m.has(a.id)) { let i = 0; const used = new Set(m.values()); while (used.has(i)) i++; m.set(a.id, i); } a.seat = m.get(a.id); }
}
function prepBlocks() { for (const b of B.values()) { seats(b); furnish(b, tower.patchRoom, { asks: data.decisions.length }); b.sig = sign(b.fl); } }
prepBlocks();
const num = (id) => B.get(id).lvl.n;

// Свет. В обеих сценах одинаковый набор источников, чтобы шейдеры не пересобирались при переносе блока.
function lights(scene) {
  const hemi = new THREE.HemisphereLight(0x9aa6d8, 0x4a4038, 1);
  const sun = new THREE.DirectionalLight(0xffdcc0, 1);
  sun.position.copy(SUN).multiplyScalar(-200).setY(60);
  const key = new THREE.DirectionalLight(0xffffff, 0);
  key.castShadow = true;
  key.shadow.mapSize.set(16, 16);
  key.shadow.autoUpdate = false;
  const p1 = new THREE.PointLight(0xffd2a0, 0, 16, 1.6), p2 = new THREE.PointLight(0xffd2a0, 0, 16, 1.6);
  scene.add(hemi, sun, key, key.target, p1, p2);
  return { hemi, sun, key, p1, p2 };
}
const LE = lights(ext), LF = lights(focus);
LE.hemi.intensity = 1.2; LE.sun.intensity = 2.2;
LF.key.shadow.autoUpdate = false; // тень обновляется только когда меняется свет или этаж
let shKey = '';
LF.key.shadow.bias = -0.0003; LF.key.shadow.normalBias = 0.03; LF.key.shadow.radius = 4;
const catcher = new THREE.Mesh(new THREE.PlaneGeometry(90, 70).rotateX(-Math.PI / 2), new THREE.ShadowMaterial({ opacity: 0.22, transparent: true }));
catcher.receiveShadow = true;
focus.add(catcher);

const stage = createStage(canvas, {
  ext, focus, camera, forceTier: params.has('q') ? Number(params.get('q')) : null,
  classic: params.has('classic'), // запасной выход: прежнее поведение без чёткого кадра покоя и без подъёма ступени
  onTier: (t) => {
    sky.dome.material.uniforms.uOct.value = t.oct; skyUniforms.uRefl.value = t.refl;
    const sh = t.shadow || 16;
    if (LF.key.shadow.mapSize.x !== sh) { LF.key.shadow.mapSize.set(sh, sh); LF.key.shadow.map?.dispose(); LF.key.shadow.map = null; }
    LF.key.castShadow = LE.key.castShadow = t.shadow > 0; // набор источников в обеих сценах одинаковый
    shKey = '';
  },
  onSlow: () => hint(SLOW_HINT),
});
const SLOW_HINT = 'Башня идёт медленно. <a href="lite.html">Лёгкая версия</a>';
// подсказка внизу: программный рендер или слишком медленно даже на нижней ступени
function hint(html) {
  const el = $('#hint'); if (!el || el.dataset.off) return;
  el.innerHTML = html + ' <button type="button" aria-label="Скрыть подсказку">Скрыть</button>';
  el.hidden = false;
  el.querySelector('button').onclick = () => { el.hidden = true; el.dataset.off = 1; };
}

/* ---------- свет по состояниям ---------- */
const PAPERW = new THREE.Color(0.86, 0.855, 0.84);
const WARM = new THREE.Color(1.0, 0.7, 0.42), RED = new THREE.Color(1.0, 0.2, 0.1), CITRON = new THREE.Color(0.80, 1.0, 0.22);
const bayColor = (st) => (st === 'working' ? WARM.clone().multiplyScalar(1.1) : st === 'waiting' ? WARM.clone() : st === 'queued' ? WARM.clone().multiplyScalar(0.5) : st === 'idle' || st === 'blocked' ? WARM.clone().multiplyScalar(0.16) : st === 'error' ? WARM.clone().multiplyScalar(0.3).lerp(RED, 0.35) : WARM.clone().multiplyScalar(0.3));
const vis = (a) => (a.kit === 'owner' ? (data.decisions.length ? 'working' : 'queued') : a.state);

function paintBlock(b) {
  const ag = b.fl.agents.filter((a) => b.places[a.id]), cols = b.fl.agents.map((a) => bayColor(vis(a)));
  const mean = cols.reduce((s, c) => s.add(c), new THREE.Color(0, 0, 0)).multiplyScalar(1 / cols.length);
  b.kit.light([mean, ...cols]);
  ag.forEach((a, i) => {
    const pl = b.places[a.id];
    pl.person.state = a.kit === 'owner' ? 'working' : a.state;
    if (pl.screen?.twin) { pl.screen.twin.saver = a.state === 'idle'; pl.screen.twin.c.set(a.state === 'error' ? 0xff5a48 : a.state === 'blocked' ? 0x5a6068 : a.state === 'waiting' ? 0xf2ff8a : 0xffffff); } // экран настоящего монитора: без дела заставка
    if (pl.screen) pl.screen.c.set(a.state === 'error' ? 0xb3261a : a.state === 'idle' || a.state === 'blocked' ? 0x10161b : a.state === 'waiting' ? 0xd8f24a : 0x2a6f86).multiplyScalar(a.state === 'idle' || a.state === 'blocked' ? 1 : 1.6);
  });
  // пятна света на полу
  const g = b.pools.getContext('2d'), w = b.pools.width, h = b.pools.height;
  g.globalCompositeOperation = 'source-over';
  g.fillStyle = `rgb(${Math.round(mean.r * 70)},${Math.round(mean.g * 70)},${Math.round(mean.b * 70)})`;
  g.fillRect(0, 0, w, h);
  g.globalCompositeOperation = 'lighter';
  ag.forEach((a, i) => {
    const [u, d] = b.places[a.id].spot, x = (u / b.W) * w, y = h - (d / b.D) * h, c = bayColor(vis(a));
    const gr = g.createRadialGradient(x, y, 0, x, y, w * 0.2);
    gr.addColorStop(0, `rgba(${Math.round(c.r * 255)},${Math.round(c.g * 255)},${Math.round(c.b * 255)},.95)`);
    gr.addColorStop(1, 'rgba(0,0,0,0)');
    g.fillStyle = gr; g.fillRect(0, 0, w, h);
  });
  b.poolTex.needsUpdate = true;
  b.ask = b.fl.hall ? 0 : ag.filter((a) => a.state === 'waiting').length;
  b.err = ag.filter((a) => a.state === 'error').length;
  b.lit = mean;
  const busy = b.fl.agents.filter((a) => a.state === 'working' || a.state === 'waiting' || a.state === 'error').length;
  b.live = b.fl.hall ? 0.85 : 0.2 + 0.8 * Math.min(1, busy / 3); // пустой проект заметно тише оживлённого
  b.dirtyTint = true;
}
const paintAll = () => { for (const b of B.values()) paintBlock(b); };

/* ---------- камера ---------- */
const V3 = (x, y, z) => new THREE.Vector3(x, y, z);
const orbit = { az: 0.6, el: -0.12, vaz: 0, vel: 0, drag: false, idle: 0 };
const pose = { pos: V3(0, 0, 0), tgt: V3(0, 0, 0), fov: 30 }, pA = { pos: V3(0, 0, 0), tgt: V3(0, 0, 0), fov: 30 }, pB = { pos: V3(0, 0, 0), tgt: V3(0, 0, 0), fov: 30 };
const dirOf = (az, el) => V3(Math.sin(az) * Math.cos(el), Math.sin(el), Math.cos(az) * Math.cos(el));
const aspect = () => camera.aspect;

function heroPose(out) {
  const H = plan.height + 11, m = narrow.matches;
  const d = Math.max((H / 2) / Math.tan(THREE.MathUtils.degToRad(15)) / (m ? 0.82 : 1.0), 34 / (2 * Math.tan(THREE.MathUtils.degToRad(15)) * aspect()));
  const sway = 0; // в покое камера стоит: кадры рисуются только когда что-то меняется
  out.tgt.set(0.4, H * 0.5 - 0.5, 0.6);
  out.pos.copy(out.tgt).addScaledVector(dirOf(orbit.az + sway, orbit.el), d);
  out.fov = 30;
  return out;
}
function isoPose(b, p, out) {
  const m = narrow.matches;
  const az = lerp(0.66, 0.5, p), el = lerp(0.62, 0.5, p), fov = 17;
  const d = (b.W * 1.42) / (2 * Math.tan(THREE.MathUtils.degToRad(fov / 2)) * Math.min(aspect(), 1.7)) * (m ? 0.92 : 1);
  out.tgt.set(b.center.x + (m ? 0 : 0), b.fy + 0.8, b.box.z1 - b.D / 2 + PULL);
  out.pos.copy(out.tgt).addScaledVector(dirOf(az, el), d);
  out.fov = fov;
  return out;
}
function stopPose(b, i, out) {
  const a = floorById(b.id).agents[i], pl = b.places[a.id] || Object.values(b.places)[0];
  out.pos.copy(pl.eyeV); out.pos.z += PULL;
  out.tgt.copy(pl.lookV); out.tgt.z += PULL;
  // угол подбирается так, чтобы фигура занимала свою долю высоты кадра: на телефоне верхнюю половину над карточкой
  // ждёт: рука с табличкой выше головы, кадр берётся выше и шире
  const wk = pl.person.waitK || 0, h = pl.h * (1 + 0.36 * wk);
  out.tgt.y += pl.h * 0.17 * wk;
  out.fov = clamp(THREE.MathUtils.radToDeg(2 * Math.atan(h / (narrow.matches ? 0.36 : 0.66) / (2 * out.pos.distanceTo(out.tgt)))), 30, narrow.matches ? 98 : 80);
  if (!narrow.matches) {
    // слева карточка: человек стоит правее середины кадра
    const sh = Math.tan(THREE.MathUtils.degToRad(out.fov / 2)) * out.pos.distanceTo(out.tgt) * camera.aspect * 0.2;
    q1.subVectors(out.tgt, out.pos).cross(camera.up).normalize();
    out.pos.addScaledVector(q1, -sh); out.tgt.addScaledVector(q1, -sh);
  }
  return out;
}
function floorPose(b, p, out) {
  const n = floorById(b.id).agents.length;
  if (p <= 1) return isoPose(b, p, out);
  const seg = Math.min(Math.floor(p), n), f = ease(clamp(p - seg));
  const get = (s, o) => (s <= 1 ? isoPose(b, 1, o) : stopPose(b, s - 2, o));
  get(seg, pA); get(Math.min(seg + 1, n + 1), pB);
  out.pos.lerpVectors(pA.pos, pB.pos, f); out.tgt.lerpVectors(pA.tgt, pB.tgt, f); out.fov = lerp(pA.fov, pB.fov, f);
  if (seg === 1) out.pos.y += Math.sin(f * Math.PI) * 1.5; // спуск внутрь дугой, не сквозь стол
  return out;
}
const heroP = { pos: V3(0, 0, 0), tgt: V3(0, 0, 0), fov: 30 }, floorP = { pos: V3(0, 0, 0), tgt: V3(0, 0, 0), fov: 30 }, ctrl = V3(0, 0, 0), q1 = V3(0, 0, 0), q2 = V3(0, 0, 0);

const FLOOR_DY = -0.005; // сдвиг общего плана этажа по вертикали: подпись теперь в углу, этаж стоит по центру
const DBG = params.has('cam') ? params.get('cam').split(',').map(Number) : null; // отладочная камера: x,y,z,tx,ty,tz,fov
/* ---------- кадр ---------- */
let lastTint = '', shT = 0;
// ?people=0 простые фигуры всегда, ?people=1 подробные даже при ?classic и на нижней ступени
const PEOPLE = params.get('people');
const LAST_TIER = 3; // нижняя ступень: простые фигуры, на этаже люди не двигаются
const peopleOn = () => (PEOPLE === '0' ? false : PEOPLE === '1' ? true : !stage.classic && stage.stats.tierN < 3);
const peopleSmooth = () => (stage.stats.tierN <= 1 ? 1 : 0);
const walkingNow = () => { for (const m of [S.arrive, S.leave]) for (const id in m) if (S.time - m[id] < WALK + 0.3) return true; return false; };
function update(dt, all = false) {
  S.time += dt; S.fn = (S.fn || 0) + 1;
  for (const id in S.leave) if (S.time - S.leave[id] > WALK) { sync(); break; }
  skyUniforms.uTime.value = S.time;
  // перелёт
  if (S.mode === 'flying') { S.tf = Math.min(1, S.tf + dt / (reduced.matches ? 0.01 : 2.7)); if (S.tf >= 1) S.mode = 'floor'; }
  if (S.mode === 'returning') { S.tf = Math.max(0, S.tf - dt / (reduced.matches ? 0.01 : 1.9)); if (S.tf <= 0) leaveDone(); }
  const k = S.k = S.mode === 'hero' ? 0 : ease(S.tf);
  S.p += (S.pT - S.p) * (1 - Math.exp(-dt * (reduced.matches ? 60 : 3.6)));
  if (Math.abs(S.pT - S.p) < 0.0008) S.p = S.pT;
  const p = S.p;

  // выбранный этаж и срез
  const sb = B.get(S.sel);
  const sy = sb.lvl.y + sb.lvl.h * 0.5;
  slice.position.y += (sy - slice.position.y) * (1 - Math.exp(-dt * 7));
  S.settling = Math.abs(sy - slice.position.y) > 0.004;
  const u = slice.material.uniforms;
  u.uBox.value.lerp(new THREE.Vector4(sb.box.x0 - sb.box.bl, sb.box.x1 + sb.box.br, sb.box.z0, sb.box.z1 + sb.box.bf), 1 - Math.exp(-dt * 7));
  u.uH.value += (sb.lvl.h + 1.1 - u.uH.value) * (1 - Math.exp(-dt * 7));
  u.uK.value = (1 - k) * (0.8 + 0.2 * Math.sin(S.time * 1.6));

  // блоки: свечение, сигналы
  const walk0 = smooth(0.3, 0.9, S.p);
  const pulse = 0.72 + 0.28 * Math.sin(S.time * 2.1), blink = Math.sin(S.time * 7) > 0 ? 1 : 0.25;
  let bi = 0;
  for (const b of B.values()) {
    const isF = b.id === S.floor;
    b.uni.uGlow.value = (isF ? 1 - k : 1) * (b.id === S.sel && !isF ? 2.1 : 1.6) * (b.live ?? 1);
    if (b.ask) b.ledMat.color.copy(CITRON).multiplyScalar(3.2 * pulse);
    else if (b.err) b.ledMat.color.copy(RED).multiplyScalar(3.4 * blink);
    else b.ledMat.color.setRGB(0.02, 0.02, 0.02);
    b.led.visible = !!(b.ask || b.err) || isF;
    const wc = b.washMat.color.copy(b.lit).multiplyScalar(0.9 * (b.live ?? 1));
    if (b.ask) wc.lerp(CITRON, 0.55).multiplyScalar(0.8 + 0.5 * pulse);
    else if (b.err) wc.lerp(RED, 0.5).multiplyScalar(blink);
    if (isF) { wc.multiplyScalar(1 - k); b.ledMat.color.multiplyScalar(1 - k * (1 - walk0)).lerp(PAPERW, k * (1 - walk0)); }
    // люди на закрытых этажах видны точками: их позы обновляются реже и по очереди
    // подробные люди только на открытом этаже, когда он уже выдвинут; на нижней ступени и при ?classic остаются простые фигуры
    if (b.kit.setDetail(isF && k > 0.3 && peopleOn(), peopleSmooth())) stage.hiccup();
    if (isF || (S.fn + (bi++)) % 6 === 0 || dt === 0 || all) b.kit.update(S.time, camera.position);
  }

  // раскрытый этаж
  const fb = S.floor && B.get(S.floor);
  const walk = smooth(1.15, 1.8, p);
  if (fb) {
    fb.group.position.z = PULL * ease(clamp(k * 1.4));
    const open = k * (1 - smooth(1.45, 1.95, p));
    fb.lidMat.opacity = 1 - open; fb.lineMat.opacity = 1 - open; fb.lid.visible = fb.lines.visible = open < 0.995;
    fb.glassMat.uniforms.uAlpha.value = 1 - open; fb.glass.visible = open < 0.995;
    fb.back.visible = k < 0.6;
    fb.kit.hideFront = open > 0.5;
    fb.railMat.transparent = true; fb.railMat.opacity = 1 - 0.88 * open;
    const quiet = (1 - (fb.live ?? 1)) * k * smooth(0.3, 0.9, p) * (1 - walk); // тихий этаж чуть темнее
    stage.veil.uColor.value.setRGB(0.88, 0.85, 0.8).multiplyScalar(1 - 0.3 * quiet);
    fb.uni.uWhite.value = smooth(0.45, 1, k) * (1 - smooth(0.25, 0.85, p));
    fb.floorMat.emissiveIntensity = 1.6 * (1 - k);
    fb.railMat.color.copy(fb.railCol).lerp(PAPERW, fb.uni.uWhite.value);
    // цвет возвращается по группам: сначала те, кто работает
    const amt = [1 - k * (1 - smooth(0.3, 0.9, p))];
    fb.fl.agents.forEach((a, i) => { const st = a.state === 'working' || a.state === 'waiting' ? 0.04 : 0.42; amt.push(1 - k * (1 - smooth(st, st + 0.5, p))); });
    const key = amt.map((v) => v.toFixed(3)).join();
    if (key !== lastTint || fb.dirtyTint) { fb.kit.tint(amt); lastTint = key; fb.dirtyTint = false; }
    // общий план: ровный тёплый свет, на остановке у человека он становится мягким светом комнаты
    LF.hemi.intensity = lerp(LE.hemi.intensity, lerp(1.55, 0.95 * (0.86 + 0.14 * (fb.live ?? 1)), walk), k);
    LF.hemi.color.set(0x9aa6d8).lerp(new THREE.Color(lerp(1, 0.95, walk), lerp(0.96, 0.93, walk), lerp(0.9, 0.92, walk)), k);
    LF.hemi.groundColor.set(0x4a4038).lerp(new THREE.Color(0.8, 0.77, 0.73), k);
    LF.sun.intensity = LE.sun.intensity * (1 - k);
    LF.sun.position.copy(LE.sun.position);
    LF.key.intensity = k * lerp(2.3, 4.2 * (0.66 + 0.34 * (fb.live ?? 1)), walk); // у человека на тихом этаже лицо не темнее, чем на оживлённом, заметно тише только общий план // на пустом этаже свет приглушён
    fb.lineMat.color.setRGB(2.6, 2.1, 1.5).multiplyScalar(lerp(1, 0.5, walk * k));
    LF.key.color.setRGB(1, lerp(0.9, 0.8, walk), lerp(0.74, 0.6, walk)); // у человека мягкий тёплый свет из окна, без оранжевой заливки
    LF.key.intensity *= 1 - 0.6 * quiet; LF.hemi.intensity *= 1 - 0.5 * quiet;
    // Тень. На общем плане карта теней накрывает весь этаж, у человека сжимается до участка вокруг него:
    // точка карты из 3 см становится меньше сантиметра, полосы и ступени на полу и стене уходят.
    // Сдвиг по нормали считается от размера точки карты.
    const half = lerp(15, 4.6, walk);
    LF.key.target.position.set(fb.center.x, fb.fy, fb.box.z1 - fb.D / 2 + PULL);
    if (walk > 0) { q1.set(floorP.tgt.x, fb.fy, clamp(floorP.tgt.z, fb.box.z1 - fb.D + PULL, fb.box.z1 + PULL)); LF.key.target.position.lerp(q1, walk); }
    LF.key.position.copy(LF.key.target.position).add(V3(lerp(-9, -9, walk), lerp(22, 11, walk), lerp(12, 13, walk)));
    const sc = LF.key.shadow.camera, sh = half * 0.74;
    sc.left = -half; sc.right = half; sc.top = sh; sc.bottom = -sh; sc.near = 2; sc.far = 50; sc.updateProjectionMatrix();
    LF.key.shadow.normalBias = Math.max(0.006, ((2 * half) / LF.key.shadow.mapSize.x) * 1.6);
    if (LF.key.castShadow) {
      const key = [fb.id, fb.sig, k.toFixed(3), walk.toFixed(3), walk > 0 ? p.toFixed(2) : 0, fb.kit.hideFront ? 1 : 0].join('|');
      if (S.shHot > 0) S.shHot--;
      const alive = fb.kit.detail && stage.stats.tierN < LAST_TIER && Math.abs(S.time - shT) > (stage.stats.tierN < 1 ? 0.012 : 0.03); // подробные люди двигаются: тень идёт за ними (на верхней ступени каждый кадр, ниже до 30 раз в секунду
      if ((key !== shKey || S.shHot > 0 || walkingNow() || alive) && (stage.stats.tierN < 2 || S.fn % 3 === 0 || dt === 0 || all)) { LF.key.shadow.needsUpdate = true; shKey = key; shT = S.time; }
    }
    LF.p1.intensity = LF.p2.intensity = k * walk * 9 * (fb.live ?? 1);
    LF.p1.position.copy(fb.P(fb.W * 0.28, fb.H - 0.5, fb.D * 0.5)); LF.p1.position.z += PULL;
    LF.p2.position.copy(fb.P(fb.W * 0.72, fb.H - 0.5, fb.D * 0.5)); LF.p2.position.z += PULL;
    catcher.position.set(fb.center.x, fb.lvl.y - 0.02, fb.center.z + PULL);
    catcher.material.opacity = 0.24 * k * (1 - walk);
    catcher.visible = catcher.material.opacity > 0.004 && LF.key.castShadow;
  }
  stage.veil.uAlpha.value = smooth(0.5, 1, k) * (1 - walk); // пелена приходит в конце перелёта, этаж и башня видны всю дорогу
  tower.stat.visible = k < 0.999;
  ext.userData.covered = !!fb && stage.veil.uAlpha.value > 0.998; // окружение целиком под пеленой
  slice.visible = k < 0.9;

  // камера
  heroPose(heroP);
  if (fb) {
    floorPose(fb, p, floorP);
    ctrl.set(fb.center.x + 2, fb.center.y + 3, fb.box.z1 + 34);
    q1.lerpVectors(heroP.pos, ctrl, k); q2.lerpVectors(ctrl, floorP.pos, k);
    pose.pos.lerpVectors(q1, q2, k); pose.tgt.lerpVectors(heroP.tgt, floorP.tgt, ease(k)); pose.fov = lerp(heroP.fov, floorP.fov, k);
  } else { pose.pos.copy(heroP.pos); pose.tgt.copy(heroP.tgt); pose.fov = heroP.fov; }
  if (DBG) { pose.pos.set(DBG[0], DBG[1], DBG[2]); pose.tgt.set(DBG[3], DBG[4], DBG[5]); pose.fov = DBG[6] || 30; }
  camera.position.copy(pose.pos); camera.lookAt(pose.tgt);
  camera.fov = pose.fov; camera.updateProjectionMatrix();
  // башня чуть правее центра, слева место под заголовок; на телефоне выше центра
  const sh = DBG ? 0 : (1 - k);
  const cw = canvas.clientWidth || 1, mid = (40 + Math.min(430, cw * 0.34) + 150 + cw - 376) / 2; // между заголовком с подписями этажей и карточкой
  camera.projectionMatrix.elements[8] = narrow.matches ? 0 : -(2 * mid / cw - 1) * sh;
  const atStop = fb ? k * walk * smooth(1.6, 2, p) : 0;
  if (!narrow.matches && fb && !DBG) camera.projectionMatrix.elements[8] -= 0.44 * atStop; // человек в правой свободной половине, карточка слева
  camera.projectionMatrix.elements[9] = narrow.matches ? lerp(lerp(-0.14, -0.34, 1 - sh), -0.5, atStop) : lerp(0, FLOOR_DY, k * (1 - walk)) - 0.1 * atStop;
  camera.projectionMatrixInverse.copy(camera.projectionMatrix).invert();

  // остановка под камерой
  const st = Math.round(p);
  if (S.mode !== 'hero' && st !== S.stop) { S.stop = st; renderFloorUI(); }
  app.dataset.phase = S.mode === 'hero' ? 'hero' : k < 0.55 ? 'fly' : p < 1.4 ? 'model' : 'walk';
  placeMarks();
  placeTags();
}

/* ---------- переходы ---------- */
// Остановки этажа: 1 общий план в цвете, 2.. люди. Нулевой (белый макет) больше нет.
function enter(id, stop = 1, quick = false) {
  if (!B.has(id)) return;
  if (S.floor && S.floor !== id) leaveDone();
  S.sel = id; S.floor = id;
  const b = B.get(id);
  stop = clamp(stop, 1, floorById(id).agents.length + 1);
  focus.add(b.group); focus.userData.active = true;
  S.mode = quick || reduced.matches ? 'floor' : 'flying';
  if (quick || reduced.matches) { S.tf = 1; S.p = S.pT = stop; flash(); } else { S.tf = Math.max(S.tf, 0); S.p = 1; S.pT = stop; }
  S.stop = -1;
  app.dataset.mode = 'floor';
  renderAll();
  const fl = floorById(id);
  say(`Этаж ${num(id)}, ${fl.name}. Прокрутка ведёт по рабочим местам, Esc возвращает к башне.`);
  history.replaceState(null, '', `#/${id}${stop > 1 ? '/' + fl.agents[stop - 2].id : ''}`);
}
function leave() {
  if (!S.floor) return;
  history.replaceState(null, '', '#/');
  if (reduced.matches) { flash(); S.tf = 0; leaveDone(); return; }
  S.mode = 'returning'; S.pT = Math.min(S.pT, 1);
  history.replaceState(null, '', '#/'); // адрес сразу показывает башню, не дожидаясь конца возврата
  if (S.p > 1.3) { flash(); S.p = 1; }
  app.dataset.mode = 'hero';
  renderAll();
}
function leaveDone() {
  const b = B.get(S.floor);
  if (b) {
    b.group.position.z = 0; tower.stat.add(b.group);
    b.lidMat.opacity = 1; b.lineMat.opacity = 1; b.lineMat.color.setRGB(2.6, 2.1, 1.5); b.lid.visible = b.lines.visible = b.glass.visible = b.back.visible = true;
    b.glassMat.uniforms.uAlpha.value = 1; b.uni.uWhite.value = 0; b.railMat.color.copy(b.railCol); b.railMat.opacity = 1; b.kit.hideFront = false; b.floorMat.emissiveIntensity = 1.6; b.kit.tint([]);
  }
  lastTint = '';
  focus.userData.active = false;
  S.floor = null; S.mode = 'hero'; S.tf = 0; S.p = S.pT = 0; S.stop = 0;
  app.dataset.mode = 'hero';
  history.replaceState(null, '', '#/');
  renderAll();
  say('Вся башня');
}
function flash() { const c = $('#curtain'); c.classList.remove('go'); void c.offsetWidth; c.classList.add('go'); }
function goStop(i) {
  if (!S.floor) return;
  S.pT = clamp(i, 1, floorById(S.floor).agents.length + 1);
}
function select(id) { if (S.sel === id || !B.has(id)) return; S.sel = id; wake(300); renderCard(); renderMarks(); }
function step(dir) { const ids = S.floors.map((f) => f.id), i = ids.indexOf(S.sel); select(ids[clamp(i + dir, 0, ids.length - 1)]); }

/* ---------- интерфейс ---------- */
const say = (t) => { const l = $('#live'); l.textContent = ''; requestAnimationFrame(() => { l.textContent = t; }); };
const working = () => [...S.agents.values()].filter((a) => a.kit !== 'owner' && a.state === 'working').length;

// Заголовок задачи: номер (HON-47) мелко рядом, если без него фраза цела (live.js splitRef); иначе строка как есть.
const askTitle = (t) => { const r = splitRef(t); return esc(r.text) + (r.ref ? ` <small class="ask__ref">${esc(r.ref)}</small>` : ''); };
// Левая колонка: три строки (что ждёт вас, кто работает, сколько закрыто) и карточки с вопросами владельцу.
// Нажатие на карточку с вопросами раскрывает все вопросы с вариантами; ответы здесь не отправляются.
let openAsk = '';
function renderHero() {
  const sum = heroSummary(data, LIVE && meta ? meta.doneToday : undefined), cards = askCards(data), shown = cards.slice(0, 4), rest = cards.length - shown.length;
  $('#hero-line').innerHTML = `<span class="hero__ask${sum.tasks ? ' is-ask' : ''}">${esc(sum.asks)}</span><span>${esc(sum.work)}</span>${sum.done ? `<span>${esc(sum.done)}</span>` : ''}`;
  $('#hero-asks').innerHTML = shown.map((c) => {
    const qs = c.questions, open = openAsk === c.id && qs.length > 0, list = open ? qs : qs.slice(0, 2), more = qs.length - list.length, hasOpts = qs.some((q) => q.options.length);
    const body = qs.length
      ? `<span class="qc__list">${list.map((q) => `<span class="qc__q">${esc(q.prompt)}</span>${open && q.options.length ? `<span class="qc__opts">${q.options.map((o) => `<span class="qc__o${o.recommended ? ' is-rec' : ''}">${esc(o.label)}${o.recommended ? ' <i>советуем</i>' : ''}</span>`).join('')}</span>` : ''}`).join('')}</span>`
      : `<span class="qc__list"><span class="qc__q">${askTitle(c.title)}</span></span>`;
    const foot = open ? '<span class="qc__more">Свернуть</span>' : more > 0 ? `<span class="qc__more">${moreQuestions(more)}, показать все</span>` : qs.length && hasOpts ? '<span class="qc__more">Показать варианты ответа</span>' : '';
    const canOpen = qs.length > 0 && (more > 0 || hasOpts || open);
    return `<li><button class="qc${open ? ' is-open' : ''}" data-act="${canOpen ? 'qopen' : 'ask'}" data-id="${esc(c.id)}"${canOpen ? ` aria-expanded="${open}"` : ''}>
      <span class="qc__p">${esc(c.project)}</span>${body}${foot}
      <span class="qc__m">Ждёт ${esc(c.since)}${c.who ? ` · спросил: ${esc(c.who)}` : ''}</span>
      ${open && LIVE ? '<span class="qc__note">Отвечать в пульте</span>' : ''}</button></li>`;
  }).join('') + (rest > 0 ? `<li class="ask-none">и ещё ${rest}</li>` : '');
}
let lastNum = '';
function renderCard() {
  const fl = floorById(S.sel), n = String(num(fl.id)).padStart(2, '0');
  const dir = Number(n) > Number(lastNum || 0) ? 'up' : 'down';
  const asks = fl.hall ? data.decisions : data.decisions.filter((d) => S.floorOf.get(d.task) === fl);
  const shownAsks = asks.slice(0, 4), restAsks = asks.length - shownAsks.length;
  const quiet = !fl.hall && fl.agents.length === 1;
  $('#card').innerHTML = `
    <div class="card__top"><span class="eyebrow">Этаж${fl.mode ? ` · <span class="mode mode--${fl.mode}">${MODE_LABEL[fl.mode]}</span>` : ''}</span><div class="card__nav"><button data-act="prev" aria-label="Этаж выше">${ARROW.up}</button><button data-act="next" aria-label="Этаж ниже">${ARROW.down}</button></div></div>
    <div class="card__num ${lastNum && lastNum !== n ? 'roll-' + dir : ''}" aria-hidden="true">${[...n].map((c, i) => `<span style="--i:${i}">${c}</span>`).join('')}</div>
    <h2 class="card__name">${esc(fl.name)}</h2>
    ${fl.lead ? `<p class="card__lead">${esc(fl.lead)}</p>` : ''}
    <ul class="card__staff">${fl.agents.map((a) => `<li>${glyph(a.kit === 'owner' ? 'idle' : a.state)}<span>${esc(a.role)}</span><em>${esc(label(a))}</em></li>`).join('')}</ul>
    <p class="card__count">На этаже ${fl.agents.length}: ${fl.hall ? 'владелец' : fl.agents.map((a) => esc(a.role)).slice(0, 3).join(', ') + (fl.agents.length > 3 ? ` и ещё ${fl.agents.length - 3}` : '')}</p>
    ${quiet ? '<p class="card__quiet">На этаже тихо: задач по проекту нет.</p>' : ''}
    ${shownAsks.map((d) => `<button class="card__ask" data-act="ask" data-id="${esc(d.id)}">${glyph('waiting')}<span>${askTitle(d.title)}</span></button>`).join('')}${restAsks > 0 ? `<p class="card__count">и ещё ${restAsks}</p>` : ''}
    <button class="card__go" data-act="enter">Открыть этаж ${ARROW.right}</button>`;
  lastNum = n;
}
// На плашке только номер этажа и, если есть, сколько решений ждёт владельца по этому этажу. Люди и их состояния — в карточке этажа.
// Зал решений числа не носит: те же решения уже посчитаны на этажах своих проектов и в шапке.
function markGlyphs(fl, asks) {
  const n = fl.hall ? 0 : asks[fl.id] || 0;
  return n ? `<span class="mark__ask" title="Ждут вашего решения: ${n}">${glyph('waiting')}<b>${n}</b></span>` : '';
}
const v = new THREE.Vector3();
function renderMarks() {
  const asks = asksByProject(data);
  $('#marks').innerHTML = S.floors.map((fl) => {
    const b = B.get(fl.id), n = fl.hall ? 0 : asks[fl.id] || 0;
    return `<button class="mark${fl.id === S.sel ? ' is-sel' : ''}${b.ask ? ' is-ask' : ''}${b.err ? ' is-err' : ''}" data-act="mark" data-floor="${esc(fl.id)}" aria-label="Этаж ${num(fl.id)}, ${esc(fl.name)}.${n ? ` Ждут вашего решения: ${n}.` : ''} Людей на этаже: ${fl.agents.length}. ${fl.agents.map((a) => esc(`${a.role}: ${label(a)}`)).join('. ')}">
      <span class="mark__n">${num(fl.id)}</span><span class="mark__t">${esc(fl.short)}</span><span class="mark__s">${esc(clipWords(fl.short, 12))}</span><span class="mark__g">${markGlyphs(fl, asks)}</span></button>`;
  }).join('');
  placeMarks(true); // новые подписи сразу на своих местах, а не в углу
}
function placeMarks(force) {
  const els = $('#marks').children;
  if ((!force && (S.mode === 'floor' || S.mode === 'flying')) || !els.length) return;
  const w = canvas.clientWidth, h = canvas.clientHeight, pts = [];
  // камера не двигалась: подписи уже на местах, вёрстку не трогаем
  const pm = camera.projectionMatrix.elements, mk = [camera.position.x.toFixed(3), camera.position.y.toFixed(3), camera.position.z.toFixed(3), camera.fov.toFixed(2), pm[8].toFixed(4), pm[9].toFixed(4), w, h, els.length].join();
  if (!force && mk === S.marksKey) return;
  S.marksKey = mk;
  S.floors.forEach((fl, i) => {
    const b = B.get(fl.id);
    v.set(b.box.x0 - b.box.bl, b.lvl.y + b.lvl.h * 0.5, b.box.z1 + b.box.bf).project(camera);
    pts.push({ i, x: (v.x * 0.5 + 0.5) * w, y: (-v.y * 0.5 + 0.5) * h });
  });
  const minX = Math.min(...pts.map((p) => p.x));
  // подписи не должны залезать на левый блок: не помещаются — имя сокращается по границе слова, потом остаётся один номер
  const box = $('#marks'), fits = () => minX - 22 - Math.max(...[...els].map((e) => e.offsetWidth)) >= $('.hero').getBoundingClientRect().right + 12;
  if (!box.classList.contains('is-none') && !fits()) { if (box.classList.contains('is-tight')) box.classList.add('is-none'); else { box.classList.add('is-tight'); if (!fits()) box.classList.add('is-none'); } }
  pts.sort((a, b) => a.y - b.y);
  const gap = Math.min(narrow.matches ? 34 : 44, Math.max(24, (h - 120) / pts.length));
  for (let i = 1; i < pts.length; i++) if (pts[i].y - pts[i - 1].y < gap) pts[i].y = pts[i - 1].y + gap;
  for (const p of pts) { const e = els[p.i]; e.style.transform = `translate(${Math.round(minX - 22)}px,${Math.round(p.y)}px) translate(-100%,-50%)`; e.style.setProperty('--lead', `${Math.max(8, Math.round(p.x - minX + 14))}px`); }
}
function renderFloorUI() {
  const b = B.get(S.floor); if (!b) return;
  const fl = floorById(S.floor), st = Math.min(Math.max(1, S.stop), fl.agents.length + 1), a = st >= 2 ? fl.agents[st - 2] : null;
  $('#crumbs').innerHTML = `<button data-act="leave" class="crumb-back">${ARROW.left} Башня <kbd>Esc</kbd></button><span>Этаж ${num(fl.id)}</span><span>${esc(fl.short)}</span>${fl.mode ? `<span>${MODE_LABEL[fl.mode]}</span>` : ''}`;
  $('#caption').innerHTML = `<p class="caption__n">Этаж ${num(fl.id)}</p><p class="caption__t">${esc(fl.name)}</p><p class="caption__h">${esc(fl.lead)}</p>`;
  const sc = $('#scard');
  if (a) {
    const d = decisionOf(data, a.id), vs = a.kit === 'owner' ? 'idle' : a.state;
    // человек ждёт владельца: вместо внутреннего названия задачи показываем сами вопросы с вариантами
    const mine = askCards(data).filter((c) => c.task === a.id), asksHtml = mine.length && !(d && !LIVE && d.yes && d.no)
      ? `<div class="scard__qs"><p class="scard__qt">${mine.some((c) => c.questions.length) ? 'Вопросы к вам' : 'Ждёт вашего ответа'}</p>${mine.map((c) => (c.questions.length ? c.questions.map((q) => `<p class="scard__q">${esc(q.prompt)}</p>${q.options.length ? `<ul class="scard__o">${q.options.map((o) => `<li${o.recommended ? ' class="is-rec"' : ''}>${esc(o.label)}${o.recommended ? ' <i>советуем</i>' : ''}</li>`).join('')}</ul>` : ''}`).join('') : `<p class="scard__q">${askTitle(c.title)}</p>`)).join('')}</div>` : '';
    const other = a.kit === 'owner' ? [] : S.floors.filter((f) => f !== fl && f.agents.some((x) => x.pid === a.pid && !(x.manager && x.state === 'idle')));
    sc.innerHTML = `<p class="eyebrow">${String(st - 1).padStart(2, '0')} · ${esc(fl.short)}</p>
      <h2>${esc(a.role)}</h2><p class="scard__state" data-state="${vs}">${glyph(vs)}${esc(label(a))}</p>
      ${a.kit === 'owner' ? '' : asksHtml || `<dl><dt>Сейчас</dt><dd>${esc(a.title)}</dd>${LIVE && !a.last ? '' : `<dt>Последний результат</dt><dd>${esc(a.last || 'пока нет')}</dd>`}</dl>`}
      ${a.detail && !asksHtml ? `<p class="scard__d">${esc(a.detail)}</p>` : ''}
      ${other.length ? `<p class="scard__d">Ещё в проектах: ${other.map((f) => esc(f.short)).join(', ')}</p>` : ''}
      ${d && LIVE ? '<p class="scard__d">Отвечать в пульте</p>' : ''}
      ${d && !LIVE && d.yes && d.no ? `<div class="decide"><p class="decide__q">${esc(d.title)}</p><p class="decide__why">${esc(d.why)}</p><div class="decide__btn"><button class="btn btn--yes" data-act="decide" data-id="${esc(d.id)}" data-v="yes">${esc(d.yes.label)}</button><button class="btn" data-act="decide" data-id="${esc(d.id)}" data-v="no">${esc(d.no.label)}</button></div></div>` : ''}
      ${a.state === 'error' && !LIVE ? `<button class="btn" data-act="retry" data-agent="${esc(a.id)}">Повторить сейчас</button>` : ''}
      ${a.kit === 'owner' ? (data.decisions.length ? `<ul class="scard__asks">${askCards(data).map((x) => `<li><button class="ask" data-act="ask" data-id="${esc(x.id)}">${glyph('waiting')}<span class="ask__q">${x.questions.length ? esc(x.questions[0].prompt) : askTitle(x.title)}</span><span class="ask__m">${esc(x.project)}${x.questions.length > 1 ? ` · ${moreQuestions(x.questions.length - 1)}` : ''}</span></button></li>`).join('')}</ul>` : '<p class="scard__d">Ничего не ждёт решения.</p>') : ''}`;
    sc.hidden = false;
    say(`${a.role}: ${label(a)}. ${a.title || ''}`);
  } else sc.hidden = true;
  pultFloor(fl, a);
  $('#stops').innerHTML = [{ t: 'Этаж' }, ...fl.agents.map((x) => ({ t: x.role, s: x.kit === 'owner' ? 'idle' : x.state }))]
    .map((x, i) => `<button class="stop${i + 1 === st ? ' is-on' : ''}${x.s === 'waiting' ? ' is-ask' : ''}${x.s === 'error' ? ' is-err' : ''}" data-act="stop" data-i="${i + 1}" aria-current="${i + 1 === st}"><i></i><span>${esc(x.t)}</span></button>`).join('');
  // подписи над людьми на общем плане: роль и состояние. Пустые столы без подписей.
  let tg = $('#ptags');
  if (!tg) { tg = document.createElement('nav'); tg.id = 'ptags'; tg.className = 'ptags'; tg.setAttribute('aria-label', 'Кто на этаже'); $('#caption').before(tg); }
  const th = fl.agents.map((x, i) => { const s = x.kit === 'owner' ? 'idle' : x.state; return `<button class="ptag" data-act="stop" data-i="${i + 2}" data-agent="${esc(x.id)}" data-state="${s}"><b>${esc(x.role)}</b><span>${esc(x.kit === 'owner' ? label(x) : TAG_LABEL[s] || STATE_LABEL[s] || '')}</span></button>`; }).join('');
  if (th !== S.tagsHtml) { tg.innerHTML = S.tagsHtml = th; S.tagsKey = ''; placeTags(); } // вёрстку меняем только при смене состава или состояний
}
const TAG_LABEL = { waiting: 'ждёт вас', idle: 'на месте' };
// Подписи стоят над головами: точка над человеком проецируется на экран. Пока камера стоит, вёрстку не трогаем.
function placeTags() {
  const tg = $('#ptags'), b = S.floor && B.get(S.floor);
  if (!tg || !b || !b.places || app.dataset.phase !== 'model') return;
  const w = canvas.clientWidth, h = canvas.clientHeight, pm = camera.projectionMatrix.elements, dz = b.group.position.z;
  const ps = [...tg.children].map((e) => { const pl = b.places[e.dataset.agent]; return pl ? pl.person.root.position : null; });
  const key = [camera.position.x.toFixed(3), camera.position.y.toFixed(3), camera.position.z.toFixed(3), camera.fov.toFixed(2), pm[8].toFixed(4), pm[9].toFixed(4), w, h, dz.toFixed(3), ...ps.map((q) => (q ? q.x.toFixed(2) + q.z.toFixed(2) : '-'))].join();
  if (key === S.tagsKey) return;
  S.tagsKey = key;
  camera.updateMatrixWorld();
  [...tg.children].forEach((e, i) => {
    const q = ps[i], pl = b.places[e.dataset.agent];
    if (!q) { e.style.display = 'none'; return; }
    v.set(q.x, q.y + pl.h + 0.35, q.z + dz).project(camera);
    e.style.display = '';
    e.style.transform = `translate(${Math.round((v.x * 0.5 + 0.5) * w)}px,${Math.round((-v.y * 0.5 + 0.5) * h)}px) translate(-50%,-100%)`;
  });
}
function renderAll() { renderHero(); renderCard(); renderMarks(); renderFloorUI(); }

/* ---------- решения и демо-жизнь ---------- */
// После любого изменения данных: пересчитать этажи, перестроить те, где сменился состав.
// Новый человек выходит из лифта и идёт к месту, закончивший уходит к лифту и только потом исчезает.
function sync() {
  S.shHot = 12; wake(400);
  const before = new Map(S.floors.map((f) => [f.id, f]));
  remodel(); fixSel();
  const anim = !reduced.matches && !params.has('noanim');
  for (const id in S.leave) if (S.time - S.leave[id] > WALK || !anim) { delete S.leave[id]; for (const f in S.ghosts) S.ghosts[f] = S.ghosts[f].filter((a) => a.id !== id); }
  for (const id in S.arrive) if (S.time - S.arrive[id] > WALK) delete S.arrive[id];
  for (const fl of S.floors) {
    const b = B.get(fl.id); if (!b) continue;
    const old = before.get(fl.id), had = new Set(old ? old.agents.map((a) => a.id) : []), has = new Set(fl.agents.map((a) => a.id));
    if (anim && old) {
      for (const a of fl.agents) if (!had.has(a.id)) { S.arrive[a.id] = S.time; delete S.leave[a.id]; }
      for (const a of old.agents) if (!has.has(a.id)) { S.leave[a.id] = S.time; (S.ghosts[fl.id] ||= []).push(a); }
    }
    const ghosts = (S.ghosts[fl.id] || []).filter((a) => !has.has(a.id));
    // уходящие стоят в конце списка, а места считаются по прежнему составу, пока они не ушли
    b.fl = { ...fl, agents: [...fl.agents.filter((a) => !a.manager), ...ghosts, ...fl.agents.filter((a) => a.manager)] };
    seats(b);
    const sg = sign(b.fl);
    if (sg !== b.sig) { furnish(b, tower.patchRoom, { arrive: S.arrive, leave: S.leave, asks: data.decisions.length, dur: WALK }); b.sig = sg; lastTint = ''; }
    paintBlock(b);
  }
  if (S.floor) { const n = floorById(S.floor).agents.length + 1; if (S.pT > n) S.pT = n; S.stop = Math.min(Math.round(S.p), n); } // карточка остановки обновляется сразу, не дожидаясь кадра
  renderAll();
}
function decide(id, vv) {
  if (LIVE) return; // в живых данных ответ даётся через пульт (pult.js)
  const t = modelDecide(data, id, vv); if (!t) return;
  sync();
  say(`${S.agents.get(t.id).role}: ${t.last}. Осталось решений: ${data.decisions.length}`);
}
function ask(id) {
  const d = data.decisions.find((x) => x.id === id); if (!d) return;
  const fl = S.floorOf.get(d.task); if (!fl) return;
  enter(fl.id, 2 + fl.agents.findIndex((a) => a.id === d.task), true); // короткий путь без кино
}
function retry(id) {
  if (LIVE) return;
  const t = data.tasks.find((x) => x.id === id);
  if (t && t.state === 'error') { t.state = 'working'; t.detail = 'Повтор запущен вручную.'; t.since = 'только что'; sync(); }
}
function startLife() {
  if (params.has('static')) return;
  const tl = data.timeline, speed = Number(params.get('speed')) || 1;
  let t0 = performance.now(), idx = 0, loop = 0;
  setInterval(() => {
    if (LIVE) return; // в живых данных демо-жизнь не идёт
    if (document.hidden) { t0 += 500; return; }
    const t = ((performance.now() - t0) / 1000) * speed;
    let ch = false;
    while (idx < tl.events.length && tl.events[idx].t <= t) ch = modelEvent(data, tl.events[idx++], loop) || ch;
    if (t >= tl.loopSeconds) { t0 = performance.now(); idx = 0; loop++; }
    if (ch) sync();
  }, 500);
}

/* ---------- живые данные: опрос data.js и перестройка башни ---------- */
// Меш и его текстуры освобождаем, иначе каждая перестройка копит память.
function freeMesh(o) {
  if (o.geometry) o.geometry.dispose();
  const mats = Array.isArray(o.material) ? o.material : o.material ? [o.material] : [];
  for (const m of mats) {
    for (const k in m) { const v = m[k]; if (v && v.isTexture) v.dispose(); }
    if (m.uniforms) for (const k in m.uniforms) { const v = m.uniforms[k].value; if (v && v.isTexture) v.dispose(); }
    m.dispose();
  }
}
// Человек, на остановке которого стоит зритель: его id до обновления.
function stopKeep() {
  if (!S.floor || S.p < 2) return null;
  const fl = floorById(S.floor), a = fl && fl.agents[Math.round(S.p) - 2];
  return a ? a.id : null;
}
function stopRestore(keep) {
  if (!S.floor) return;
  const fl = floorById(S.floor), n = fl.agents.length + 1;
  if (keep) {
    const i = fl.agents.findIndex((a) => a.id === keep);
    if (i >= 0) S.p = S.pT = i + 2; else S.pT = 1; // человека нет: плавно к общему плану
  }
  S.p = Math.min(S.p, n); S.pT = Math.min(S.pT, n);
  S.stop = -1; // карточка остановки обновится на следующем кадре
  wake(400);
}
// Новый набор этажей: старая башня уходит и освобождается, новая строится на месте. Камера и режим остаются.
function rebuildTower() {
  const openId = S.floor;
  if (openId && B.get(openId)) { const ob = B.get(openId); ob.group.position.z = 0; tower.stat.add(ob.group); } // блок назад в башню, из focus
  for (const b of B.values()) { if (b.kit) { b.kit.meshes.forEach(freeMesh); b.kit.dispose(); } if (b.poolTex) b.poolTex.dispose(); }
  ext.remove(tower.stat);
  tower.stat.traverse(freeMesh);
  remodel();
  plan = makePlan(S.floors);
  tower = buildTower(plan, S.floors);
  B = tower.blocks;
  ext.add(tower.stat);
  prepBlocks();
  S.ghosts = {}; S.arrive = {}; S.leave = {};
  shKey = ''; lastTint = ''; S.marksKey = ''; S.shHot = 12;
  $('#marks').classList.remove('is-tight');
  paintAll();
  wake(400);
  fixSel();
  if (openId && B.has(openId)) { const nb = B.get(openId); focus.add(nb.group); S.floor = openId; }
  else if (openId) leaveDone(); // открытый этаж пропал: спокойно к башне
  renderAll();
}
function applySnapshot(d) {
  const keep = stopKeep(), was = S.floors.map((f) => f.id).join();
  data.projects = d.projects; data.people = d.people; data.tasks = d.tasks; data.decisions = d.decisions;
  if (derive(data).map((f) => f.id).join() === was) sync(); else rebuildTower();
  stopRestore(keep);
}
function stamp() {
  const el = $('.brand__demo');
  if (!el || !LIVE || !meta || pultOn()) return; // в демо подпись остаётся
  const a = ageInfo(meta.generatedAt, Date.now());
  el.textContent = a.text;
  el.classList.toggle('is-stale', a.stale);
}
function onSnapshot() {
  const n = normalize(window.HONOR_DATA);
  if (n) {
    meta = n.meta;
    const key = JSON.stringify([n.data, n.meta.doneToday]);
    if (key !== snapSig) { snapSig = key; LIVE = true; applySnapshot(n.data); }
  }
  stamp();
}
// Опрос: тег data.js с меткой времени, чтобы браузер не отдавал старый файл. Тег убираем сразу после загрузки.
function pollData() {
  if (pultOn()) return; // в пульте данные приносит pult.js
  const s = document.createElement('script');
  const done = () => s.remove();
  s.onload = () => { done(); onSnapshot(); };
  s.onerror = () => { done(); stamp(); };
  s.src = `data.js?t=${Date.now()}`;
  document.body.appendChild(s);
}

/* ---------- ввод ---------- */
const ray = new THREE.Raycaster(), ndc = new THREE.Vector2(), box3 = new THREE.Box3(), hit = new THREE.Vector3();
function pick(e) {
  const r = canvas.getBoundingClientRect();
  ndc.set(((e.clientX - r.left) / r.width) * 2 - 1, -((e.clientY - r.top) / r.height) * 2 + 1);
  ray.setFromCamera(ndc, camera);
  let best = null, bd = 1e9;
  for (const b of B.values()) {
    box3.min.set(b.box.x0 - b.box.bl, b.lvl.y - 1.2, b.box.z0); box3.max.set(b.box.x1 + b.box.br, b.lvl.y + b.lvl.h + 1.2, b.box.z1 + b.box.bf);
    if (ray.ray.intersectBox(box3, hit)) { const d = hit.distanceTo(camera.position); if (d < bd) { bd = d; best = b.id; } }
  }
  return best;
}
function bind() {
  let down = null, wheelAcc = 0, snap = 0;
  canvas.addEventListener('pointerdown', (e) => { down = { x: e.clientX, y: e.clientY, moved: false, p: S.pT }; canvas.setPointerCapture(e.pointerId); orbit.idle = 0; });
  canvas.addEventListener('pointermove', (e) => {
    orbit.idle = 0;
    if (down) {
      const dx = e.clientX - down.x, dy = e.clientY - down.y;
      if (Math.abs(dx) + Math.abs(dy) > 6) down.moved = true;
      if (S.mode === 'hero' && down.moved) {
        orbit.az = clamp(orbit.az - e.movementX * 0.004, -0.25, 1.35); orbit.el = clamp(orbit.el + e.movementY * 0.0025, -0.2, 0.32);
        orbit.vaz = -e.movementX * 0.004; orbit.vel = e.movementY * 0.0025;
      } else if (S.mode === 'floor' && e.pointerType !== 'mouse' && down.moved) { S.pT = clamp(down.p - dy / 260, 1, floorById(S.floor).agents.length + 1); clearTimeout(snap); }
    } else if (S.mode === 'hero' && e.pointerType === 'mouse') { const id = pick(e); canvas.style.cursor = id ? 'pointer' : 'grab'; if (id) select(id); }
  });
  canvas.addEventListener('pointerup', (e) => {
    const d = down; down = null;
    if (!d) return;
    if (S.mode === 'floor' && d.moved) { S.pT = Math.round(S.pT); return; }
    if (d.moved) return;
    if (S.mode === 'hero') { const id = pick(e); if (id) { if (id === S.sel || e.pointerType === 'mouse') enter(id); else select(id); } }
  });
  canvas.addEventListener('wheel', (e) => {
    e.preventDefault(); orbit.idle = 0;
    if (S.mode === 'hero') { wheelAcc += e.deltaY; if (Math.abs(wheelAcc) > 70) { step(Math.sign(wheelAcc)); wheelAcc = 0; } return; }
    if (S.mode !== 'floor') return;
    S.pT = clamp(S.pT + e.deltaY * 0.0017, 1, floorById(S.floor).agents.length + 1);
    clearTimeout(snap); snap = setTimeout(() => { S.pT = Math.round(S.pT); }, 240);
  }, { passive: false });
  document.addEventListener('keydown', (e) => {
    if (e.target.closest('input,textarea')) return;
    if (e.key === 'Escape' && S.floor) { e.preventDefault(); leave(); return; }
    if (e.key === 'i' && !e.ctrlKey && !e.metaKey) { $('#stats').hidden = !$('#stats').hidden; return; }
    const dn = e.key === 'ArrowDown' || e.key === 'PageDown', up = e.key === 'ArrowUp' || e.key === 'PageUp';
    if (!dn && !up && e.key !== 'Enter') return;
    if (e.key === 'Enter') { if (S.mode === 'hero' && (e.target === document.body || e.target === canvas)) enter(S.sel); return; }
    e.preventDefault();
    if (S.mode === 'hero') step(dn ? 1 : -1); else if (S.mode === 'floor') goStop(Math.round(S.pT) + (dn ? 1 : -1));
  });
  app.addEventListener('click', (e) => {
    const b = e.target.closest('[data-act]'); if (!b) return;
    const d = b.dataset;
    if (d.act === 'enter') enter(S.sel);
    else if (d.act === 'prev') step(-1); else if (d.act === 'next') step(1);
    else if (d.act === 'mark') { if (S.sel === d.floor) enter(d.floor); else select(d.floor); }
    else if (d.act === 'ask') ask(d.id);
    else if (d.act === 'qopen') { openAsk = openAsk === d.id ? '' : d.id; renderHero(); }
    else if (d.act === 'leave') leave();
    else if (d.act === 'stop') goStop(Number(d.i));
    else if (d.act === 'decide') decide(d.id, d.v);
    else if (d.act === 'retry') retry(d.agent);
  });
  $('#marks').addEventListener('focusin', (e) => { const m = e.target.closest('.mark'); if (m) select(m.dataset.floor); });
  $('#marks').addEventListener('pointerover', (e) => { const m = e.target.closest('.mark'); if (m && S.mode === 'hero') select(m.dataset.floor); });
  new ResizeObserver(() => { stage.resize(); wake(100); S.marksKey = ''; $('#marks').classList.remove('is-tight', 'is-none'); }).observe(canvas);
}

/* ---------- цикл ---------- */
// Кадр рисуется, когда что-то меняется: камера, переход, наведение, ходьба, живые люди на открытом этаже,
// мигающие сигналы на башне. Пока что-то движется, рисуется каждый кадр монитора (на экранах быстрее 190 Гц через
// один), без своего счёта времени: шаг ровный. Вес держат разрешение и ступени: если в таком режиме машина не даёт
// 50 кадров в секунду, ступень понижается (stage.measure). На нижней ступени люди на этаже стоят неподвижно, а не
// двигаются рывками. Окно не в фокусе: 30 кадров в секунду. Вкладка скрыта: ничего.
// Покой (кроме ?classic), когда ничего не движется: через 200 мс после последнего кадра stage.still дорисовывает
// этот же кадр в родном разрешении, по плитке за кадр, и плавно подменяет мягкий. На нижней ступени и при
// «меньше движения» мелкая жизнь башни чёткость не сбрасывает: раз в секунду сцена делает шаг времени, новый чёткий
// кадр собирается в фоне и сменяет прежний.
// Любое движение (ввод, переход, ходьба на этаже, новые данные) бросает сборку и возвращает обычные кадры.
let last = 0, lastDraw = 0, wasMoving = false, raf = 0, stillAt = 0, stillTick = 0, prevRaf = 0;
const STILL_WAIT = 200, STILL_EVERY = 1000;
function stillFrame(now, frozen) {
  const st = stage.still;
  if (st.state === 'off') {
    if (now - lastDraw < STILL_WAIT) return;
    if (stage.settle()) { S.once = true; return; } // ступень поднялась: сначала обычный кадр
    if (!st.begin(false)) return;
  }
  if (st.state === 'build') { st.step(); stillTick = now; return; }
  if (st.state === 'fade') { if (st.fade(now - stillTick)) stillAt = now; stillTick = now; if (!statsEl.hidden) showStats(); return; }
  // чёткий кадр на экране: следующий шаг мелкой жизни не чаще раза в секунду и не чаще, чем четверть времени на сборку
  if (frozen || now - stillAt < Math.max(document.hasFocus() ? STILL_EVERY : 4000, st.buildMs * 4)) return;
  update(Math.min(5, (now - last) / 1000), true);
  last = now;
  st.begin(true);
}
function wake(ms = 600) { S.activeUntil = Math.max(S.activeUntil || 0, performance.now() + ms); S.once = true; }
// что движется само, без ввода: люди на открытом этаже, мигающие сигналы на башне
function aliveNow() {
  if (stage.stats.tierN >= LAST_TIER) return false;
  if (S.floor) return S.mode === 'floor';
  for (const b of B.values()) if (b.ask || b.err) return true;
  return false;
}
const statsEl = $('#stats'), screenStep = createPeriod(), paceN = { raf: 0, draw: 0, still: 0, skip: 0 };
function frame(now) {
  raf = requestAnimationFrame(frame);
  const period = screenStep.feed(now - prevRaf); prevRaf = now;
  if (document.hidden) { last = now; wasMoving = false; return; }
  const since = now - lastDraw;
  const calm = reduced.matches || params.has('static');
  const walking = !!S.floor && walkingNow();
  const moving = S.mode === 'flying' || S.mode === 'returning' || Math.abs(S.pT - S.p) > 0.001 || orbit.drag || Math.abs(orbit.vaz) > 1e-4 || Math.abs(orbit.vel) > 1e-4
    || S.settling || now < (S.activeUntil || 0) || stage.probing;
  const focus = document.hasFocus();
  const alive = !calm && (walking || aliveNow());
  // на нижней ступени люди на этаже не двигаются совсем: время сцены стоит, пока нет ввода
  const frozen = calm || (!!S.floor && stage.stats.tierN >= LAST_TIER && !walking);
  const todo = framePlan({ since, period, moving, once: S.once !== false, alive, focus, sharp: !!(stage.still && stage.still.needed), frozen, calm });
  paceN.raf++; paceN[todo]++;
  if (todo === 'skip') return;
  if (todo === 'still') { wasMoving = false; stage.stats.idle = true; return stillFrame(now, frozen); }
  if (alive && !moving && focus && S.once === false && stage.settle()) wasMoving = false; // запас по времени кадра есть: ступень вверх
  S.once = false;
  const dt = Math.min(0.1, (now - last) / 1000 || 0.016);
  last = lastDraw = now;
  orbit.idle += dt;
  if (!orbit.drag && S.mode === 'hero') { orbit.az = clamp(orbit.az + orbit.vaz, -0.25, 1.35); orbit.el = clamp(orbit.el + orbit.vel, -0.2, 0.32); orbit.vaz *= 0.92; orbit.vel *= 0.92; }
  update(reduced.matches && !moving ? 0 : dt);
  stage.stats.idle = !moving && !alive;
  // время кадра меряется только когда рисуем подряд; живая сцена без ввода должна давать 50 кадров в секунду
  const run = moving || (alive && focus);
  stage.render(run && wasMoving ? since : 0, true, moving ? 34 : liveLimit(period));
  wasMoving = run;
  if (!statsEl.hidden) showStats();
}
window.__pace = paceN; // счётчики цикла кадров для проверок
function showStats() {
  const s = stage.stats;
  statsEl.textContent = `${s.fps} к/с${s.idle ? ' (покой)' : ''} · кадр ${s.ms.toFixed(1)} мс · ступень: ${s.tier} · рендер ${s.w}x${s.h} · вызовов ${s.calls} · треугольников ${(s.tris / 1000).toFixed(0)} тыс. · шейдеров ${s.programs} · цели рендера ~${s.vram} МБ${stage.classic ? ' · classic' : ` · покой: ${s.still}${s.stillState ? ` (${s.stillState}${s.stillState === 'чёткий' ? ` ${s.stillW}x${s.stillH}, собран за ${s.stillMs} мс` : ''})` : ''}`}${s.heap ? ` · память JS ${s.heap} МБ` : ''} · ${s.gpu || 'видеокарта не названа'}${s.software ? ' (программный рендер)' : ''}`;
}

function readHash() {
  const [, f, a] = location.hash.split('/');
  if (f && B.has(f)) { const fl = floorById(f), i = fl.agents.findIndex((x) => x.id === decodeURIComponent(a || '')); enter(f, i >= 0 ? i + 2 : Number(params.get('stop')) || 0, true); }
}

paintAll();
bind();
renderAll();
statsEl.hidden = !params.has('stats') && !params.has('fps');
if (stage.stats.software && !params.has('manual')) hint(SLOW_HINT);
readHash();
if (params.has('az')) orbit.az = Number(params.get('az'));
if (params.has('el')) orbit.el = Number(params.get('el'));
startLife();
stamp();
setInterval(pollData, POLL_MS);
initPult({ say, apply: (raw) => { window.HONOR_DATA = raw; onSnapshot(); } });
for (const ev of ['pointerdown', 'wheel', 'keydown', 'click', 'focusin', 'hashchange']) addEventListener(ev, () => wake(), { passive: true });
$('#marks').addEventListener('pointerover', () => wake(900));
if (params.has('manual')) {
  // ручной шаг времени для съёмки кадров
  // проверка остановки: рамка человека на экране не задевает карточку и линию остановок и не выходит за экран
  const checkStop = () => {
    const fl = floorById(S.floor), a = fl.agents[Math.round(S.p) - 2], pl = B.get(S.floor).places[a.id], w = canvas.clientWidth, h = canvas.clientHeight;
    let x0 = 1e9, x1 = -1e9, y0 = 1e9, y1 = -1e9; const q = new THREE.Vector3();
    for (const dx of [-0.3, 0.3]) for (const dz of [-0.3, 0.3]) for (const y of [0.02, pl.h]) {
      q.copy(pl.person.seat).add(q.clone().set(dx, y, dz)); q.set(pl.person.seat.x + dx, pl.person.seat.y + y, pl.person.seat.z + dz + PULL).project(camera);
      const x = (q.x * 0.5 + 0.5) * w, yy = (-q.y * 0.5 + 0.5) * h; x0 = Math.min(x0, x); x1 = Math.max(x1, x); y0 = Math.min(y0, yy); y1 = Math.max(y1, yy);
    }
    const hit = (r) => x0 < r.right && x1 > r.left && y0 < r.bottom && y1 > r.top, c = $('#scard').getBoundingClientRect(), s = $('#stops').getBoundingClientRect();
    return { role: a.role, box: [x0, y0, x1, y1].map(Math.round), card: hit(c), stops: hit(s), out: x0 < 0 || y0 < 0 || x1 > w || y1 > h };
  };
  window.__tower = { S, LF, get B() { return B; }, data, sync, checkStop, modelEvent, enter, leave, goStop, select, stage, poll: pollData, advance(dt, n = 1) { for (let i = 0; i < n; i++) update(dt); stage.render(0, false); if (!statsEl.hidden) showStats(); return stage.stats; },
    // кадр покоя без цикла: собрать все плитки и показать (для съёмки и проверок)
    still(refresh = false) { const st = stage.still; if (!st || !st.begin(refresh)) return null; while (!st.step()); st.fade(1e6); if (!statsEl.hidden) showStats(); return { w: canvas.width, h: canvas.height, tiles: st.tiles, ms: Math.round(st.buildMs) }; } };
  update(0); stage.render(0, false); showStats();
} else {
  raf = requestAnimationFrame(frame);
  // сетки людей строятся заранее, по одной, после первых замеров скорости: открытие этажа не дёргается
  const warmUp = () => { if (!peopleOn()) return; if (stage.probing) return setTimeout(warmUp, 400); stage.hiccup(); if (!warmPeople(peopleSmooth())) setTimeout(warmUp, 120); };
  setTimeout(warmUp, 1500);
}
app.classList.add('is-ready');
window.__ready = true;
