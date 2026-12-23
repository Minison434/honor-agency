// Проверка подробных людей без браузера: набор моделей, сглаживание сеток, позы скелета, размер страницы.
// Запуск: node tests/people.test.mjs [путь к esbuild] (или переменная ESBUILD)
import { execFileSync } from 'node:child_process';
import { readFileSync, existsSync, mkdtempSync, rmSync, statSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';

const root = dirname(dirname(fileURLToPath(import.meta.url)));
const esbuild = process.argv[2] || process.env.ESBUILD || 'esbuild';
let fail = 0;
const ok = (name, cond, extra = '') => { console.log(`${cond ? 'OK  ' : 'FAIL'} ${name} ${extra}`); if (!cond) fail++; };

const tmp = mkdtempSync(join(tmpdir(), 'honor-people-'));
const entry = join(tmp, 'entry.mjs');
execFileSync(esbuild, ['--bundle', '--format=esm', '--platform=node', '--loader:.json=json', `--alias:three=${join(root, 'vendor/three/build/three.module.js')}`,
  `--alias:three/examples/jsm=${join(root, 'vendor/three/examples/jsm')}`, `--outfile=${entry}`, '--log-level=warning'], {
  input: `export * as THREE from 'three'; export { Kit, Person, station, camFor, frame } from '${join(root, 'js3d/interior.js')}'; export { MODELS, MOODS, personGeometry, Rig, supportY } from '${join(root, 'js3d/people.js')}';
    export { weld, loop, finish } from '${join(root, 'js3d/subdiv.js')}'; export { propGeometry, PROP_TYPES, KEYBOARD, CONSOLE_TOP, ROUND_TOP, CELLS } from '${join(root, 'js3d/props.js')}';`,
  cwd: root,
});
const { THREE, Kit, Person, station, camFor, frame, MODELS, MOODS, personGeometry, Rig, supportY, loop, finish, propGeometry, PROP_TYPES, KEYBOARD, CONSOLE_TOP, ROUND_TOP, CELLS } = await import(pathToFileURL(entry).href);
rmSync(tmp, { recursive: true, force: true });

globalThis.__faceDbg = process.env.FACE_DBG === '1';
// набор
const PACK = JSON.parse(readFileSync(join(root, 'vendor/models/people.pack.json'), 'utf8'));
const kinds = Object.keys(MODELS);
ok('в наборе есть все части всех ролей', kinds.every((k) => ['head', 'body', 'legs', 'feet'].every((p) => PACK.parts[`${MODELS[k].sex}.${p}.${MODELS[k][p]}`])));
ok('в наборе нет лишних частей', Object.keys(PACK.parts).every((key) => kinds.some((k) => { const [s, p, n] = key.split('.'); return MODELS[k].sex === s && MODELS[k][p] === n; })), Object.keys(PACK.parts).length + ' частей');
ok('мужчины и женщины: есть и те, и другие', kinds.some((k) => MODELS[k].sex === 'm') && kinds.some((k) => MODELS[k].sex === 'f'));
const eleven = ['teamlead', 'strategist', 'buyer', 'reports', 'designer', 'copywriter', 'creatives', 'scout', 'presale', 'intel', 'guard'];
const sig = (k) => [MODELS[k].sex, MODELS[k].head, MODELS[k].body, MODELS[k].legs].join();
ok('11 ролей: у каждой своя модель', eleven.every((k) => MODELS[k]) && new Set(eleven.map(sig)).size === 11);
ok('у 11 ролей разные головы хотя бы у десяти', new Set(eleven.map((k) => MODELS[k].sex + MODELS[k].head)).size >= 10);
ok('клипы стойки и шага есть для обоих скелетов', ['m', 'f'].every((s) => PACK.clips[s].walk && PACK.clips[s].idle));
const md = readFileSync(join(root, 'vendor/MODELS.md'), 'utf8'), tool = readFileSync(join(root, 'tools/pack-people.mjs'), 'utf8');
const files = [...new Set([...tool.matchAll(/'((?:men|women)\/[A-Za-z_0-9]+\.gltf)'/g)].map((m) => m[1]))];
ok('каждый исходный файл записан в vendor/MODELS.md', files.length > 0 && files.every((f) => md.includes(f)), files.length + ' файлов');
ok('лицензия CC0 записана и лежит рядом', /CC0/.test(md) && /CC0 1\.0/.test(readFileSync(join(root, 'vendor/models/LICENSE-Quaternius-men.txt'), 'utf8')));

// сетки
const look = { top: 0xa8452e, bottom: 0x262c35, hair: 0x15171a, skin: 0xd6a283 };
let bad = 0, grew = true, tall = true;
for (const k of kinds) {
  const g0 = personGeometry(k, look, 0), g1 = personGeometry(k, look, 1);
  for (const g of [g0, g1]) {
    for (const a of ['position', 'normal', 'color', 'skinWeight']) for (const v of g.attributes[a].array) if (!Number.isFinite(v)) bad++;
    const w = g.attributes.skinWeight.array;
    for (let i = 0; i < w.length; i += 4) if (Math.abs(w[i] + w[i + 1] + w[i + 2] + w[i + 3] - 1) > 0.03) bad++;
    for (const i of g.index.array) if (i >= g.attributes.position.count) bad++;
  }
  if (g1.index.count < g0.index.count * 3.85 || g1.index.count > g0.index.count * 4) grew = false; // слои глаз и рта не делятся
  g1.computeBoundingBox();
  if (g1.boundingBox.max.y < 1.6 || g1.boundingBox.max.y > 2.0 || g1.boundingBox.min.y < -0.05) tall = false;
}
ok('сетки всех ролей без NaN, веса костей в сумме 1, индексы в пределах', bad === 0, 'плохих значений ' + bad);
ok('сглаживание даёт вчетверо больше граней', grew);
ok('рост исходных сеток человеческий (1,6–2,0 м до масштаба)', tall);
const one = personGeometry('teamlead', look, 0);
ok('один человек: не больше 12 тыс. треугольников вдали и 45 тыс. вблизи', one.index.count / 3 < 12000 && personGeometry('teamlead', look, 1).index.count / 3 < 45000, `${one.index.count / 3} и ${personGeometry('teamlead', look, 1).index.count / 3}`);
// подразделение: тетраэдр остаётся замкнутым
{
  const m = { pos: new Float32Array([0, 0, 0, 1, 0, 0, 0, 1, 0, 0, 0, 1]), idx: new Uint32Array([0, 2, 1, 0, 1, 3, 1, 2, 3, 0, 3, 2]), joints: new Uint8Array(16), weights: new Float32Array(16).map((v, i) => (i % 4 ? 0 : 1)), tag: new Uint16Array(4) };
  const s = loop(m), edges = new Map();
  for (let i = 0; i < s.idx.length; i += 3) for (let j = 0; j < 3; j++) { const a = s.idx[i + j], b = s.idx[i + (j + 1) % 3], key = Math.min(a, b) + '_' + Math.max(a, b); edges.set(key, (edges.get(key) || 0) + 1); }
  ok('подразделение: 16 граней, каждое ребро общее ровно для двух', s.idx.length === 48 && [...edges.values()].every((n) => n === 2) && finish(s).pos.length / 3 === 10);
}

// позы
const group = new THREE.Group(), kit = new Kit({ group, uni: { uGlow: { value: 0 }, uWhite: { value: 0 } } }, (m) => m);
const people = eleven.concat('owner').map((k, i) => new Person(kit, i + 1, k, new THREE.Vector3(i * 2, 0, 0), 0.3 * i));
const v = new THREE.Vector3();
let nan = 0, feet = 0, heads = 0, hands = 0, moved = 0;
const snap = (r) => r.bones.map((b) => b.quaternion.toArray().join()).join(';');
for (const p of people) {
  p.rig = new Rig(p.kind, p.look); p.detail = true;
  const D = p.rig.D;
  for (const st of ['working', 'waiting', 'error', 'idle', 'queued', 'blocked']) {
    p.state = st;
    const seen = new Set();
    for (const t of [0.4, 1.7, 3.1, 9.9]) {
      p.update(t); p.rig.pose(p, t);
      for (const b of p.rig.bones) for (const x of [...b.quaternion.toArray(), ...b.position.toArray()]) if (!Number.isFinite(x)) nan++;
      seen.add(snap(p.rig));
      const y = (name) => p.rig.bones[D.id(name)].getWorldPosition(v).y;
      const head = y('Head');
      if (p.seated ? head < 0.95 || head > 1.45 : head < 1.3 || head > 1.8) heads++;
      for (const f of ['Foot.L', 'Foot.R']) { const fy = y(f); if (fy < -0.06 || fy > 0.3) feet++; }
      for (const h of ['Wrist.L', 'Wrist.R']) { const hy = y(h); if (hy < 0.3 || hy > 2.3) hands++; }
    }
    if (seen.size < 2) moved++;
  }
}
ok('позы: во всех состояниях у всех ролей нет NaN', nan === 0, 'плохих ' + nan);
ok('позы: голова на человеческой высоте (сидя 0,95–1,45 м, стоя 1,3–1,8 м)', heads === 0, 'мимо ' + heads);
ok('позы: стопы у пола, сидящим их ставит код', feet === 0, 'мимо ' + feet);
ok('позы: кисти не под полом и не под потолком', hands === 0, 'мимо ' + hands);
ok('поза живая: в каждом состоянии кости двигаются со временем', moved === 0, 'застывших ' + moved);
// разные состояния дают разные позы
{
  const p = people[0], poses = new Set();
  for (const st of ['working', 'waiting', 'error', 'idle']) { p.state = st; p.update(2); p.rig.pose(p, 2); poses.add(snap(p.rig)); }
  ok('работает, ждёт, ошибка и «на месте» выглядят по-разному', poses.size === 4);
}
// ходьба: клип шага, человек идёт по пути
{
  const p = new Person(kit, 20, 'copywriter', new THREE.Vector3(5, 0, 5), 0, { t0: 0, dur: 5, out: false, pts: [new THREE.Vector3(0, 0, 0), new THREE.Vector3(5, 0, 0)] });
  p.rig = new Rig(p.kind, p.look); p.detail = true;
  p.update(1); p.rig.pose(p, 1); const a = snap(p.rig), x1 = p.rig.root.position.x;
  p.update(1.4); p.rig.pose(p, 1.4);
  ok('идущий: клип шага и движение по пути', p.walking && a !== snap(p.rig) && p.rig.root.position.x > x1);
  p.update(6); p.rig.pose(p, 6);
  ok('дошёл: садится на место', !p.walking && p.rig.root.position.distanceTo(new THREE.Vector3(5, 0, 5)) < 1e-6);
}

// руки: кисти сидящих на опоре (клавиатура, стол), кружка отдельно от рук. Положение вершин считается как на экране: по костям и весам.
{
  const g2 = new THREE.Group(), block = { group: g2, uni: { uGlow: { value: 0 }, uWhite: { value: 0 } }, P: (u, y, d) => new THREE.Vector3(u, y, d) };
  const kit2 = new Kit(block, (m) => m), seated = ['teamlead', 'strategist', 'buyer', 'reports', 'copywriter', 'intel'];
  const kb = propGeometry('keyboard'); kb.computeBoundingBox();
  ok('опора: верх клавиш в расчёте совпадает с моделью клавиатуры (до 2 мм)', Math.abs(kb.boundingBox.max.y - KEYBOARD.far) < 0.002 && Math.abs(kb.boundingBox.max.x * 2 - KEYBOARD.w) < 0.02, `модель ${kb.boundingBox.max.y.toFixed(4)}, расчёт ${KEYBOARD.far}`);
  const rows = [];
  let worstHi = -1, worstLo = 1, worstArm = 1, mugNear = 1, cases = 0, nomug = 0;
  seated.forEach((kind, i) => {
    // место целиком, как на этаже: стол, клавиатура, вещи роли; через одного в другую сторону и с проходом с другой стороны
    const p = station(kit2, i + 1, block, { kit: kind }, { u: i * 3, d: 1, face: i % 2 ? 1 : -1, row: 'f' }, 0xe2512a, null, i % 3 ? 1 : -1).person;
    p.rig = new Rig(p.kind, p.look); p.detail = true;
    const D = p.rig.D, geo = p.rig.mesh.geometry, si = geo.attributes.skinIndex, sw = geo.attributes.skinWeight, sets = { R: [], L: [] }, arms = { R: [], L: [] };
    for (let n = 0; n < si.count; n++) {
      let b = 0, w = -1;
      for (let j = 0; j < 4; j++) if (sw.getComponent(n, j) > w) { w = sw.getComponent(n, j); b = si.getComponent(n, j); }
      for (const k of ['R', 'L']) { if (D.arm[k].set.includes(b)) sets[k].push(n); else if (b === D.arm[k].el) arms[k].push(n); }
    }
    // кружки этого стола: ось и радиус с ручкой
    const mugs = (kit2.props.mug || []).map((r) => ({ p: new THREE.Vector3().setFromMatrixPosition(r.m) })).filter((m) => m.p.distanceTo(p.seat) < 1.6);
    const inv = new THREE.Matrix4(), w = new THREE.Vector3();
    let hi = -1, lo = 1, arm = 1, mug = 1;
    for (const [st, hands] of [['idle', 'RL'], ['working', 'RL'], ['waiting', 'L']]) {
      p.state = st;
      for (let n = 0; n < 12; n++) {
        const t = 0.37 + n * 0.731;
        p.update(t); p.rig.pose(p, t); p.rig.mesh.skeleton.update();
        inv.copy(p.root.matrixWorld).invert();
        for (const k of hands) {
          let gap = 1e9, deep = 1e9;
          for (const n2 of sets[k]) {
            p.rig.mesh.getVertexPosition(n2, w).applyMatrix4(p.rig.mesh.matrixWorld);
            for (const m of mugs) if (w.y < m.p.y + 0.1) mug = Math.min(mug, Math.hypot(w.x - m.p.x, w.z - m.p.z) - 0.07);
            w.applyMatrix4(inv);
            const y = supportY(p.support, w.x, w.z); if (y < -1e8) continue;
            gap = Math.min(gap, w.y - y);
          }
          for (const n2 of arms[k]) {
            p.rig.mesh.getVertexPosition(n2, w).applyMatrix4(p.rig.mesh.matrixWorld).applyMatrix4(inv);
            const y = supportY(p.support, w.x, w.z); if (y > -1e8) deep = Math.min(deep, w.y - y);
          }
          hi = Math.max(hi, gap); lo = Math.min(lo, gap); arm = Math.min(arm, deep); cases++;
        }
      }
    }
    if (!mugs.length) nomug++;
    rows.push(`${kind} ${(lo * 1000).toFixed(1)}..${(hi * 1000).toFixed(1)} мм, предплечье ${(arm * 1000).toFixed(1)} мм, до кружки ${(mug * 1000).toFixed(0)} мм`);
    worstHi = Math.max(worstHi, hi); worstLo = Math.min(worstLo, lo); worstArm = Math.min(worstArm, arm); mugNear = Math.min(mugNear, mug);
  });
  console.log('     зазор между низом кисти и опорой: ' + rows.join('; '));
  ok('руки: у всех сидящих (без дела, печатает, ждёт) низ кисти не выше 1,5 см над опорой', worstHi <= 0.015, `самый большой зазор ${(worstHi * 1000).toFixed(1)} мм, случаев ${cases}`);
  ok('руки: кисть не глубже 0,5 см в столе или клавиатуре', worstLo >= -0.005, `самое глубокое ${(worstLo * 1000).toFixed(1)} мм`);
  ok('руки: предплечье не глубже 0,5 см в столе', worstArm >= -0.005, `самое глубокое ${(worstArm * 1000).toFixed(1)} мм`);
  ok('кружка: стоит на столе у каждого сидящего и не пересекает кисть', nomug === 0 && mugNear > 0, `ближе всего ${(mugNear * 1000).toFixed(0)} мм, столов без кружки ${nomug}`);
  // стоящие: кружки в руке нет, руки без дела свободны
  const st = new Person(kit2, 9, 'designer', new THREE.Vector3(30, 0, 0), 0); st.rig = new Rig(st.kind, st.look); st.detail = true; st.state = 'idle'; st.update(1);
  ok('стоящий без дела: руки свободны, кружку в руке подробной модели не рисуем', st.free === true && !/handMug/.test(readFileSync(join(root, 'js3d/interior.js'), 'utf8')));
}

// лица: свои глаза (белок, радужка, зрачок), брови с мимикой, рот
{
  const lum = (c, i) => 0.3 * c.getX(i) + 0.59 * c.getY(i) + 0.11 * c.getZ(i);
  let noEyes = [], noBrows = [], noMouth = [], dark = 0;
  for (const k of kinds) {
    const g = personGeometry(k, look, 0), F = g.attributes.aFace, C2 = g.attributes.color, n = { L: { white: 0, iris: 0, brow: 0 }, R: { white: 0, iris: 0, brow: 0 } };
    let mouth = 0, whiteLum = 0, pupilLum = 1;
    for (let i = 0; i < F.count; i++) {
      const w = F.getW(i), sd = F.getZ(i) > 0 ? 'L' : 'R';
      if (w === 3) { n[sd].white++; whiteLum = Math.max(whiteLum, lum(C2, i)); } else if (w === 2) { n[sd].iris++; pupilLum = Math.min(pupilLum, lum(C2, i)); } else if (w === 1) n[sd].brow++; else if (w === 4) mouth++;
    }
    if (!(n.L.white && n.R.white && n.L.iris && n.R.iris && whiteLum > 0.8 && pupilLum < 0.1)) noEyes.push(k);
    if (!(n.L.brow && n.R.brow)) noBrows.push(k);
    if (!mouth && !MODELS[k].noMouth) noMouth.push(k);
    // прежних тёмных плашек глаз нет: у вида «глаз» остались только брови и новые слои
    const K2 = g.attributes.aKind; const P2 = g.attributes.position; for (let i = 0; i < F.count; i++) if (K2.getX(i) === 3 && F.getW(i) === 0 && P2.getY(i) > 1.62) dark++; // ниже лица вид «глаз» носит чёрная лента на шее
  }
  ok('лица: у всех ролей глаза с белком и зрачком с обеих сторон', noEyes.length === 0, noEyes.join());
  ok('лица: брови отдельные с обеих сторон, ими управляет мимика', noBrows.length === 0, noBrows.join());
  ok('лица: рот есть у всех, кроме бородатых', noMouth.length === 0, noMouth.join());
  ok('лица: тёмных плашек вместо глаз не осталось', dark === 0, 'вершин ' + dark);
  ok('мимика: спокоен, сосредоточен, ждёт, ошибка различаются; брови нигде не сведены (наклон не больше нуля)', new Set(Object.values(MOODS).map(String)).size === 4 && ['calm', 'focus', 'wait', 'error'].every((m) => MOODS[m] && MOODS[m][0] <= 0) && MOODS.error[2] < 0 && MOODS.calm[2] > 0);
  const p = new Person(kit, 30, 'copywriter', new THREE.Vector3(40, 0, 0), 0), moods = {};
  for (const [st, m] of [['working', 'focus'], ['waiting', 'wait'], ['error', 'error'], ['idle', 'calm']]) { p.state = st; p.update(1); moods[st] = p.mood === m; }
  ok('мимика идёт от состояния человека', Object.values(moods).every(Boolean), JSON.stringify(moods));
  const sk = new THREE.Color(p.look.skin), hsl = sk.getHSL({});
  ok('кожа копирайтера тёплая, не бледная', hsl.s > 0.4 && hsl.l < 0.72, `насыщенность ${hsl.s.toFixed(2)}, светлота ${hsl.l.toFixed(2)}`);
}

// камера остановки: три четверти спереди со стороны прохода, выше глаз; стоящие: занятие с опорой, руки не висят
{
  const g3 = new THREE.Group(), block = { group: g3, uni: { uGlow: { value: 0 }, uWhite: { value: 0 } }, P: (u, y, d) => new THREE.Vector3(u, y, d) };
  const kit3 = new Kit(block, (m) => m), rowsC = [], rowsS = [];
  let badCam = 0, hang = 0, off = 0, worstHi = -1, worstLo = 1;
  eleven.forEach((kind, i) => {
    const slot = { u: i * 4, d: 1, face: i % 2 ? 1 : -1, row: 'f' }, sx = i % 3 ? 1 : -1, ry = slot.face > 0 ? Math.PI / 2 : -Math.PI / 2;
    const p = station(kit3, i + 1, block, { kit: kind }, slot, 0xe2512a, null, sx).person, cam = camFor(p, frame(block, slot.u, slot.d, ry), sx);
    // угол между взглядом человека и направлением на камеру, в плане
    const fx = Math.sin(p.ry), fz = Math.cos(p.ry), dx = cam.eyeV.x - p.seat.x, dz = cam.eyeV.z - p.seat.z, ang = Math.acos((fx * dx + fz * dz) / Math.hypot(dx, dz)) * 180 / Math.PI;
    const lim = p.rest === 'table' ? 75 : 55; // у стола и пульта человек стоит к ним лицом, к камере повёрнуты корпус и голова
    if (!(ang >= 25 && ang <= lim) || cam.eyeV.y < p.seat.y + 1.4) badCam++;
    rowsC.push(`${kind} ${ang.toFixed(0)}°`);
    if (p.seated) return;
    p.rig = new Rig(p.kind, p.look); p.detail = true;
    const D = p.rig.D, w = new THREE.Vector3(), inv = new THREE.Matrix4(), geo = p.rig.mesh.geometry, si = geo.attributes.skinIndex, sw = geo.attributes.skinWeight, sets = { R: [], L: [] };
    for (let n = 0; n < si.count; n++) { let b = 0, ww = -1; for (let j = 0; j < 4; j++) if (sw.getComponent(n, j) > ww) { ww = sw.getComponent(n, j); b = si.getComponent(n, j); } for (const k of ['R', 'L']) if (D.arm[k].set.includes(b)) sets[k].push(n); }
    let minY = 9, err = 0, hi = -1, lo = 1;
    for (const st of p.rest === 'table' ? ['idle', 'working', 'waiting'] : ['idle']) {
      if (st === 'working' && kind !== 'guard') continue;
      p.state = st;
      for (let n = 0; n < 8; n++) {
        const t = 0.4 + n * 0.83; p.update(t); p.rig.pose(p, t); p.rig.mesh.skeleton.update(); inv.copy(p.root.matrixWorld).invert();
        for (const k of ['R', 'L']) {
          const r = p.reach && p.reach[k]; if (st === 'waiting' && k === 'R') continue;
          p.rig.bones[D.arm[k].wr].getWorldPosition(w).applyMatrix4(inv); minY = Math.min(minY, w.y);
          if (r && r.pos) err = Math.max(err, Math.hypot(w.x - r.pos[0], w.y - r.pos[1], w.z - r.pos[2]));
          if (r && !r.pos) { let gap = 1e9; for (const n2 of sets[k]) { p.rig.mesh.getVertexPosition(n2, w).applyMatrix4(p.rig.mesh.matrixWorld).applyMatrix4(inv); const y = supportY(p.support, w.x, w.z); if (y > -1e8) gap = Math.min(gap, w.y - y); } hi = Math.max(hi, gap); lo = Math.min(lo, gap); }
          if (!r) hang++;
        }
      }
    }
    if (minY < 0.85) hang++;
    if (err > 0.012) off++;
    worstHi = Math.max(worstHi, hi); worstLo = Math.min(worstLo, hi < 0 ? 1 : lo);
    rowsS.push(`${kind}: ${p.rest}, запястья не ниже ${minY.toFixed(2)} м` + (hi >= 0 ? `, зазор над опорой ${(lo * 1000).toFixed(1)}..${(hi * 1000).toFixed(1)} мм` : `, мимо цели ${(err * 1000).toFixed(1)} мм`));
  });
  console.log('     угол камеры к взгляду: ' + rowsC.join(', '));
  console.log('     стоящие: ' + rowsS.join('; '));
  ok('камера остановки у всех 11 ролей: три четверти спереди (25–55°, у стола и пульта до 75°), выше глаз', badCam === 0, 'мимо ' + badCam);
  ok('стоящие без дела: у каждого занятие, обе руки при деле, запястья не ниже 0,85 м (не висят)', hang === 0, 'мимо ' + hang);
  ok('стоящие: сложенные руки и планшет: запястье приходит в цель точнее 12 мм', off === 0, 'мимо ' + off);
  ok('стоящие у стола и пульта: низ кисти от -5 до +15 мм над опорой', worstHi >= 0 && worstHi <= 0.015 && worstLo >= -0.005, `${(worstLo * 1000).toFixed(1)}..${(worstHi * 1000).toFixed(1)} мм`);
  const cons = propGeometry('console'), tbl = propGeometry('roundTable'); cons.computeBoundingBox(); tbl.computeBoundingBox();
  ok('опора стоящих совпадает с моделями: верх пульта и круглого стола', Math.abs(tbl.boundingBox.max.y - (ROUND_TOP + 0.066 + 0.016)) < 0.002 && CONSOLE_TOP === 1.06, `стол с булавками ${tbl.boundingBox.max.y.toFixed(3)}`);
  const src = readFileSync(join(root, 'js3d/interior.js'), 'utf8');
  ok('мятая бумага лежит в корзине, белых шаров на полу нет; мольберт, доски, пульт и стол есть настоящими вещами', !/k\.sph\(g, f\(x, 0\.05, z\), 0\.09, C\.paper\)/.test(src) && ['bin', 'easel', 'board', 'console', 'roundTable'].every((t) => PROP_TYPES.includes(t) && src.includes(`k.prop('${t}'`)));
  ok('экран без дела показывает заставку, а не гаснет', CELLS.saver > 0 && /r\.saver \? CELLS\.saver : r\.cell/.test(src) && /twin\.saver = a\.state === 'idle'/.test(readFileSync(join(root, 'js3d/app.js'), 'utf8')));
}

// вещи
const tris = Object.fromEntries(PROP_TYPES.map((t) => [t, propGeometry(t).index.count / 3]));
ok('вещи крупного плана: монитор, клавиатура, мышь, кресло, растения, кружка, лампа, бумаги, рама', ['monitor', 'keyboard', 'mouse', 'chair', 'plantBig', 'plantSmall', 'mug', 'lamp', 'papers', 'frame'].every((t) => tris[t] > 50));
ok('вещи лёгкие: ни одна не тяжелее 4 тыс. треугольников', Object.values(tris).every((n) => n <= 4000), JSON.stringify(tris));
let pbad = 0; for (const t of PROP_TYPES) for (const x of propGeometry(t).attributes.position.array) if (!Number.isFinite(x)) pbad++;
ok('вещи без NaN', pbad === 0);

// исходники: древесный рисунок только у дерева, сторож состояний на месте
const tower = readFileSync(join(root, 'js3d/tower.js'), 'utf8'), app = readFileSync(join(root, 'js3d/app.js'), 'utf8');
ok('рисунок дерева в комнате включается только видом материала «дерево»', /float grain = RK\(1\.\)/.test(tower) && !/vRoomP\*vec3\(170/.test(tower));
ok('?classic и нижняя ступень оставляют простые фигуры, ?people переключает вручную', /!stage\.classic && stage\.stats\.tierN < 3/.test(app) && /params\.get\('people'\)/.test(app));

// страница
const html = join(root, 'dist/honor-tower-3d.html'), lite = join(root, 'dist/lite.html');
if (existsSync(html)) {
  ok('страница меньше 8 МБ', statSync(html).size < 8 * 1048576, (statSync(html).size / 1048576).toFixed(2) + ' МБ');
  ok('lite.html не тяжелее прежней (47 167 байт)', statSync(lite).size <= 47167, statSync(lite).size + ' байт');
  ok('страница не ходит в сеть за моделями', !/https?:\/\/[^"' ]+\.(glb|gltf|bin)/.test(readFileSync(html, 'utf8')));
} else ok('dist собран', false, 'нет dist/honor-tower-3d.html: сначала node build.mjs');
console.log(fail ? `ИТОГ: провалов ${fail}` : 'ИТОГ: все проверки OK');
process.exit(fail ? 1 : 0);
