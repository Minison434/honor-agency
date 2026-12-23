// Проверка ритма кадров (js3d/pace.js) числами, без браузера: на экранах 60–240 Гц живая сцена рисуется каждый кадр
// монитора ровным шагом, не реже 50 раз в секунду, без пропусков через один.
// Запуск: node tests/pace.test.mjs
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { createPeriod, liveLimit, plan, LIVE_FPS } from '../js3d/pace.js';

const root = dirname(dirname(fileURLToPath(import.meta.url)));
let fail = 0;
const ok = (name, cond, extra = '') => { console.log(`${cond ? 'OK  ' : 'FAIL'} ${name} ${extra}`); if (!cond) fail++; };
let seed = 7; const rnd = () => ((seed = (seed * 1103515245 + 12345) & 0x7fffffff) / 0x7fffffff);

// Вызовы requestAnimationFrame с дрожанием до ±1,5 мс; cost: сколько мс занимает отрисовка (кадр не успел: следующий вызов позже)
function run(hz, args, { cost = 0, frames = 1200, jitter = 1.5 } = {}) {
  const T = 1000 / hz, mon = createPeriod(), gaps = [];
  let now = 0, prev = 0, lastDraw = -1e9, busyTo = 0, k = 0;
  for (let i = 0; i < frames; i++) {
    k++; let t = k * T; while (t < busyTo) { k++; t = k * T; }
    now = t + (rnd() * 2 - 1) * Math.min(jitter, T * 0.2);
    const period = mon.feed(now - prev); prev = now;
    const todo = plan({ since: now - lastDraw, period, ...args });
    if (todo === 'draw') { if (i > 200) gaps.push(now - lastDraw); lastDraw = now; busyTo = now + cost; }
  }
  const s = gaps.slice().sort((a, b) => a - b), med = s[s.length >> 1];
  return { period: mon.value, n: gaps.length, max: s[s.length - 1], min: s[0], med, doubles: gaps.filter((g) => g > med * 1.6).length };
}
const live = { alive: true, focus: true };
for (const hz of [60, 75, 100, 120, 144, 165]) {
  const r = run(hz, live);
  ok(`${hz} Гц, живая сцена: кадр каждый вызов, шаг не реже 1/${LIVE_FPS} с, пропусков через один нет`, r.max <= 1000 / LIVE_FPS && r.doubles === 0 && Math.abs(r.med - 1000 / hz) < 0.6, `шаг ${r.min.toFixed(1)}..${r.max.toFixed(1)} мс, середина ${r.med.toFixed(1)}`);
}
{
  const r = run(240, live);
  ok('240 Гц: рисуется через кадр, ровно 120 раз в секунду', r.doubles === 0 && Math.abs(r.med - 1000 / 120) < 0.6 && r.max < 11, `шаг ${r.min.toFixed(1)}..${r.max.toFixed(1)} мс`);
}
{
  // прежнее правило «не чаще раза в 15,5 мс» на 75 Гц давало 37,5 к/с, а на 60 Гц с дрожанием теряло кадры
  const old = (hz) => { const T = 1000 / hz; let last = -1e9, n = 0, lost = 0; for (let i = 1; i < 2000; i++) { const now = i * T + (rnd() * 2 - 1) * 1.5; if (now - last < 15.5) { lost++; continue; } last = now; n++; } return lost / 2000; };
  ok('сверка с прежним правилом: оно пропускало кадры на 60 и 75 Гц, новое нет', old(60) > 0.02 && old(75) > 0.4 && run(75, live).doubles === 0, `прежнее теряло ${(old(60) * 100).toFixed(0)}% на 60 Гц и ${(old(75) * 100).toFixed(0)}% на 75 Гц`);
}
{
  const r = run(60, { alive: true, focus: false });
  ok('окно не в фокусе: живая сцена не чаще 30 раз в секунду и ровно', r.min >= 28 && r.max < 37 && r.doubles === 0, `шаг ${r.min.toFixed(1)}..${r.max.toFixed(1)} мс`);
}
ok('в движении и по разовому заказу кадр рисуется сразу', plan({ since: 1, period: 16.7, moving: true }) === 'draw' && plan({ since: 1, period: 16.7, once: true }) === 'draw');
ok('покой без движения: чёткий кадр покоя, если он есть', plan({ since: 500, period: 16.7, sharp: true }) === 'still' && plan({ since: 500, period: 16.7, sharp: true, frozen: true }) === 'still');
ok('люди двигаются: кадр покоя не используется', plan({ since: 16, period: 16.7, alive: true, sharp: true }) === 'draw');
ok('нижняя ступень на этаже (время стоит): редких кадров нет вовсе, люди не дёргаются', plan({ since: 5000, period: 16.7, frozen: true }) === 'skip');
ok('покой без чёткого кадра: редкие кадры 12 в секунду, без фокуса 4', plan({ since: 70, period: 16.7 }) === 'skip' && plan({ since: 82, period: 16.7 }) === 'draw' && plan({ since: 200, period: 16.7, focus: false }) === 'skip');
// шаг монитора: медленная отрисовка его не удлиняет
{
  const r = run(60, live, { cost: 30, frames: 600 }), m = createPeriod();
  for (let i = 0; i < 100; i++) m.feed(16.7);
  for (let i = 0; i < 400; i++) m.feed(33.4);
  ok('шаг монитора держится при медленной отрисовке (после 6,7 с по 30 к/с не больше 25 мс)', m.value < 25, `${m.value.toFixed(1)} мс; при кадре 30 мс с самого начала оценка ${r.period.toFixed(1)} мс`);
  const o = createPeriod(); for (let i = 0; i < 200; i++) o.feed(i % 7 === 0 ? 4 : i % 11 === 0 ? 50 : 16.7);
  ok('редкие короткие и длинные промежутки шаг не сбивают', Math.abs(o.value - 16.7) < 0.2, `${o.value.toFixed(2)} мс`);
}
ok('порог живой сцены: 20 мс на 60–144 Гц, шаг экрана с запасом на 30 Гц', Math.abs(liveLimit(16.7) - 20.875) < 0.01 && liveLimit(6.9) === 20 && Math.abs(liveLimit(33.3) - 41.6) < 0.1 && liveLimit(0) > 20);
// исходники: цикл берёт решение из pace.js, прежних редких кадров у живой сцены нет
const app = readFileSync(join(root, 'js3d/app.js'), 'utf8');
ok('app.js: решение о кадре из pace.js, прежнего потолка 15,5 мс и таблицы AMBIENT нет', /framePlan\(\{/.test(app) && !/since < 15\.5/.test(app) && !/AMBIENT/.test(app));
ok('app.js: на нижней ступени люди стоят (время сцены не идёт), на этаже и при сигналах сцена живая', /tierN >= LAST_TIER && !walking/.test(app) && /function aliveNow/.test(app) && /liveLimit\(period\)/.test(app));
console.log(fail ? `ИТОГ: провалов ${fail}` : 'ИТОГ: все проверки OK');
process.exit(fail ? 1 : 0);
