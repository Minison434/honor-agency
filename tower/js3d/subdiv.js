// Сглаживание сетки человека. Исходные модели гранёные (у каждой грани свои вершины): сначала вершины
// сшиваются по положению, потом один шаг подразделения Лупа делает из гранёной фигуры гладкую.
// Веса костей у новых вершин берутся средними от концов ребра. Цвет и вид материала остаются по граням.
// Без зависимостей: работает и в браузере, и в node (проверки).

// m: { pos: Float32Array(3n), idx: Uint32Array|Uint16Array(3t), joints: Uint8Array(4n), weights: Float32Array(4n), tag: Uint16Array(t) }
// tag: метка грани (материал). Возвращает сшитую сетку: вершина делится только там, где встречаются разные метки.
export function weld(m, eps = 1e-4) {
  const n = m.pos.length / 3, map = new Map(), topo = new Uint32Array(n), pos = [], joints = [], weights = [];
  const k = 1 / eps;
  for (let i = 0; i < n; i++) {
    const key = Math.round(m.pos[i * 3] * k) + ',' + Math.round(m.pos[i * 3 + 1] * k) + ',' + Math.round(m.pos[i * 3 + 2] * k);
    let t = map.get(key);
    if (t === undefined) {
      t = pos.length / 3; map.set(key, t);
      pos.push(m.pos[i * 3], m.pos[i * 3 + 1], m.pos[i * 3 + 2]);
      for (let j = 0; j < 4; j++) { joints.push(m.joints[i * 4 + j]); weights.push(m.weights[i * 4 + j]); }
    }
    topo[i] = t;
  }
  const idx = new Uint32Array(m.idx.length), tag = [];
  let w = 0;
  for (let f = 0; f < m.idx.length; f += 3) {
    const a = topo[m.idx[f]], b = topo[m.idx[f + 1]], c = topo[m.idx[f + 2]];
    if (a === b || b === c || a === c) continue; // вырожденная грань
    idx[w++] = a; idx[w++] = b; idx[w++] = c; tag.push(m.tag[f / 3]);
  }
  return { pos: new Float32Array(pos), idx: idx.slice(0, w), joints: new Uint8Array(joints), weights: new Float32Array(weights), tag: new Uint16Array(tag) };
}

function mixWeights(m, a, b, outJ, outW, o) {
  const acc = new Map();
  for (const v of [a, b]) for (let j = 0; j < 4; j++) { const w = m.weights[v * 4 + j]; if (w > 0) acc.set(m.joints[v * 4 + j], (acc.get(m.joints[v * 4 + j]) || 0) + w * 0.5); }
  const top = [...acc.entries()].sort((x, y) => y[1] - x[1]).slice(0, 4);
  let s = 0; for (const t of top) s += t[1];
  for (let j = 0; j < 4; j++) { outJ[o * 4 + j] = top[j] ? top[j][0] : 0; outW[o * 4 + j] = top[j] ? top[j][1] / (s || 1) : 0; }
}

// Один шаг подразделения Лупа по сшитой сетке. keep(tag): грани с такой меткой не сглаживаются (глаза, брови):
// их вершины остаются на месте, чтобы мелкие детали лица не съёжились.
export function loop(m, keep = () => false) {
  const nv = m.pos.length / 3, nf = m.idx.length / 3, P = m.pos;
  const edge = new Map(), eKey = (a, b) => (a < b ? a * 2097152 + b : b * 2097152 + a);
  const hard = new Uint8Array(nv);
  for (let f = 0; f < nf; f++) {
    const k = keep(m.tag[f]);
    for (let j = 0; j < 3; j++) {
      const a = m.idx[f * 3 + j], b = m.idx[f * 3 + (j + 1) % 3], c = m.idx[f * 3 + (j + 2) % 3];
      if (k) hard[a] = 1;
      const key = eKey(a, b); let e = edge.get(key);
      if (!e) { e = { a, b, opp: [], id: 0 }; edge.set(key, e); }
      e.opp.push(c);
    }
  }
  const ne = edge.size, pos = new Float32Array((nv + ne) * 3), joints = new Uint8Array((nv + ne) * 4), weights = new Float32Array((nv + ne) * 4);
  joints.set(m.joints); weights.set(m.weights);
  // соседи старых вершин
  const sum = new Float32Array(nv * 3), cnt = new Uint16Array(nv), bsum = new Float32Array(nv * 3), bcnt = new Uint8Array(nv);
  let id = nv;
  for (const e of edge.values()) {
    e.id = id++;
    const { a, b } = e, o = e.id * 3, border = e.opp.length !== 2;
    for (let j = 0; j < 3; j++) {
      sum[a * 3 + j] += P[b * 3 + j]; sum[b * 3 + j] += P[a * 3 + j];
      if (border) { bsum[a * 3 + j] += P[b * 3 + j]; bsum[b * 3 + j] += P[a * 3 + j]; }
      pos[o + j] = border || (hard[a] && hard[b])
        ? 0.5 * (P[a * 3 + j] + P[b * 3 + j])
        : 0.375 * (P[a * 3 + j] + P[b * 3 + j]) + 0.125 * (P[e.opp[0] * 3 + j] + P[e.opp[1] * 3 + j]);
    }
    cnt[a]++; cnt[b]++; if (border) { bcnt[a]++; bcnt[b]++; }
    mixWeights(m, a, b, joints, weights, e.id);
  }
  for (let v = 0; v < nv; v++) {
    const n = cnt[v];
    for (let j = 0; j < 3; j++) {
      const p = P[v * 3 + j];
      if (hard[v] || n < 3 || bcnt[v] > 2) pos[v * 3 + j] = p;
      else if (bcnt[v] === 2) pos[v * 3 + j] = 0.75 * p + 0.125 * bsum[v * 3 + j];
      else { const beta = n === 3 ? 3 / 16 : 3 / (8 * n); pos[v * 3 + j] = (1 - n * beta) * p + beta * sum[v * 3 + j]; }
    }
  }
  const idx = new Uint32Array(nf * 12), tag = new Uint16Array(nf * 4);
  for (let f = 0; f < nf; f++) {
    const a = m.idx[f * 3], b = m.idx[f * 3 + 1], c = m.idx[f * 3 + 2];
    const ab = edge.get(eKey(a, b)).id, bc = edge.get(eKey(b, c)).id, ca = edge.get(eKey(c, a)).id;
    idx.set([a, ab, ca, ab, b, bc, ca, bc, c, ab, bc, ca], f * 12);
    tag.fill(m.tag[f], f * 4, f * 4 + 4);
  }
  return { pos, idx, joints, weights, tag };
}

// Готовые к рисованию массивы: вершина делится по меткам граней (цвет по материалу остаётся резким),
// нормали гладкие, считаются по сшитой сетке с весом по площади грани.
export function finish(m) {
  const nv = m.pos.length / 3, nf = m.idx.length / 3, P = m.pos, N = new Float32Array(nv * 3);
  for (let f = 0; f < nf; f++) {
    const a = m.idx[f * 3] * 3, b = m.idx[f * 3 + 1] * 3, c = m.idx[f * 3 + 2] * 3;
    const ux = P[b] - P[a], uy = P[b + 1] - P[a + 1], uz = P[b + 2] - P[a + 2], vx = P[c] - P[a], vy = P[c + 1] - P[a + 1], vz = P[c + 2] - P[a + 2];
    const nx = uy * vz - uz * vy, ny = uz * vx - ux * vz, nz = ux * vy - uy * vx;
    for (const o of [a, b, c]) { N[o] += nx; N[o + 1] += ny; N[o + 2] += nz; }
  }
  const map = new Map(), pos = [], nor = [], joints = [], weights = [], tags = [], idx = new Uint32Array(nf * 3);
  for (let f = 0; f < nf; f++) for (let j = 0; j < 3; j++) {
    const v = m.idx[f * 3 + j], t = m.tag[f], key = v * 4096 + t;
    let o = map.get(key);
    if (o === undefined) {
      o = pos.length / 3; map.set(key, o);
      const l = Math.hypot(N[v * 3], N[v * 3 + 1], N[v * 3 + 2]) || 1;
      pos.push(P[v * 3], P[v * 3 + 1], P[v * 3 + 2]); nor.push(N[v * 3] / l, N[v * 3 + 1] / l, N[v * 3 + 2] / l);
      for (let q = 0; q < 4; q++) { joints.push(m.joints[v * 4 + q]); weights.push(m.weights[v * 4 + q]); }
      tags.push(t);
    }
    idx[f * 3 + j] = o;
  }
  return { pos: new Float32Array(pos), nor: new Float32Array(nor), joints: new Uint8Array(joints), weights: new Float32Array(weights), tag: new Uint16Array(tags), idx };
}
