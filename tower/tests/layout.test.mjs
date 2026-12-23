// Запуск: node tests/layout.test.mjs. Проверяет, что места не пересекаются и помещаются на этаже.
import { layout, FOOT, pathTo } from '../js3d/layout.js';
import { derive, counts, applyEvent, decide } from '../js3d/model.js';
import { readFileSync } from 'node:fs';
let fail = 0;
const ok = (name, cond, extra = '') => { console.log(`${cond ? 'OK  ' : 'FAIL'} ${name} ${extra}`); if (!cond) fail++; };
for (const [W, D] of [[20.2, 6.4], [21.4, 6.4]]) for (const n of [0, 1, 2, 5, 11]) {
  const L = layout(W, D, n), all = [L.manager, ...L.people, ...L.spare];
  let cross = 0, out = 0;
  for (let i = 0; i < all.length; i++) {
    const a = all[i];
    if (a.u - FOOT.u < 0.2 || a.u + FOOT.u > W - 0.2 || a.d - FOOT.d < 0.2 || a.d + FOOT.d > D - 0.3) out++;
    for (let j = i + 1; j < all.length; j++) { const b = all[j]; if (Math.abs(a.u - b.u) < FOOT.u * 2 && Math.abs(a.d - b.d) < FOOT.d * 2) cross++; }
  }
  // проход между рядами свободен, дверь лифта не закрыта местами
  const aisleFree = all.every((a) => Math.abs(a.d - L.aisle) >= FOOT.d + 0.3), liftFree = all.every((a) => Math.abs(a.u - L.lift.u) >= FOOT.u + 0.1 || a.row === 'f');
  ok(`этаж ${W}x${D}, людей ${n}`, L.people.length === n && cross === 0 && out === 0 && aisleFree && liftFree, `мест ${all.length}, пересечений ${cross}, за стеной ${out}`);
  ok(`  путь от лифта, людей ${n}`, all.every((a) => pathTo(W, D, a).length === 4));
}
const data = JSON.parse(readFileSync(new URL('../demo/demo.json', import.meta.url)));
const fl = derive(data), c = counts(data), sizes = fl.filter((f) => !f.hall).map((f) => f.agents.length);
ok('демо: 7 проектов и зал решений', fl.length === 8 && fl[0].hall, sizes.join(','));
ok('демо: менеджер на каждом этаже, ровно один', fl.filter((f) => !f.hall).every((f) => f.agents.filter((a) => a.manager).length === 1));
ok('демо: два оживлённых (5 и 4 без менеджера), один пустой', sizes.includes(6) && sizes.includes(5) && sizes.includes(1));
ok('демо: решений не больше двух', c.asks <= 2 && c.asks === fl.reduce((s, f) => s + f.agents.filter((a) => a.state === 'waiting').length, 0), `ждут ${c.asks}`);
ok('счётчик считает людей, а не фигурки', c.working <= data.people.length && c.working < data.tasks.filter((t) => t.state === 'working').length + 1, `работают ${c.working}`);
const people = new Set(data.people.map((p) => p.id)), projects = new Set(data.projects.map((p) => p.id));
ok('ссылки задач целы', data.tasks.every((t) => people.has(t.person) && projects.has(t.project)) && data.decisions.every((d) => data.tasks.some((t) => t.id === d.task)));
let loop = 0; for (let k = 0; k < 3; k++, loop++) for (const ev of data.timeline.events) applyEvent(data, ev, loop);
ok('после трёх кругов демо-жизни данные целы', derive(data).every((f) => f.hall || f.agents.filter((a) => a.manager).length === 1) && data.decisions.length <= 2);
const d0 = data.decisions[0]; if (d0) { decide(data, d0.id, 'yes'); ok('решение «да» снимает ожидание', !data.decisions.includes(d0) && data.tasks.find((t) => t.id === d0.task).state === 'working'); }
console.log(fail ? `УПАЛО: ${fail}` : 'все проверки прошли');
process.exit(fail ? 1 : 0);
