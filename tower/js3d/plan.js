// План башни в метрах. X вдоль главного фасада, Y вверх, Z к зрителю.
// Этажи проектов идут из данных: новый проект, башня выросла на блок и жилые этажи под ним.
// Чем больше проектов, тем меньше жилых этажей между ними, чтобы башня не стала иглой.
import { rng, clamp } from './util.js';

export const T = 0.32; // толщина плиты
export const CORE = { x0: -4.2, x1: 4.2, z0: -3.2, z1: 2.0 };
// [x0, x1, z0, z1, высота]: каждый блок отдела сдвинут в свою сторону
const DEPT = [[-14.4, 5.8, -4.4, 6.4, 4.2], [-5.6, 14.6, -4.2, 5.4, 4.3], [-12.6, 7.6, -4.4, 7.2, 4.4], [-6.8, 13.4, -4.0, 6.0, 4.3], [-15.2, 5.0, -4.4, 5.6, 4.3]];
const TOP = [-11.8, 8.4, -4.0, 6.6, 4.9];

export function makePlan(floors) {
  const r = rng(5611);
  const levels = [];
  let y = 0, n = 1;
  const push = (l) => { l.y = y; l.n = n++; y += l.h; levels.push(l); return l; };
  const rev = [...floors].reverse();
  const shape = (i) => {
    const s = i === rev.length - 1 ? TOP : DEPT[i % DEPT.length];
    return { x0: s[0], x1: s[1], z0: s[2], z1: s[3], h: s[4], bf: 1.35, bb: 0.25, bl: 0.6, br: 1.0, id: rev[i].id };
  };
  const dark = (over, under) => {
    const h = 3.0 + Math.floor(r() * 3) * 0.15;
    const cx = -1.2 + r() * 2.4;
    let x0 = clamp(cx - 6.2 - r() * 2, -9.4, -3.4), x1 = clamp(cx + 6.2 + r() * 2, 3.4, 9.4);
    if (over) { x0 = Math.max(x0, over.x0 + 0.4); x1 = Math.min(x1, over.x1 - 0.3); }
    if (under) { x0 = Math.max(x0, under.x0 + 0.7); x1 = Math.min(x1, under.x1 - 1.2); }
    const k = r(), parts = k < 0.2 ? 1 : k < 0.72 ? 2 : 3;
    const cuts = [x0];
    for (let i = 1; i < parts; i++) cuts.push(x0 + ((x1 - x0) * (i + (r() - 0.5) * 0.5)) / parts);
    cuts.push(x1);
    const zb = -4.3 + r() * 0.6;
    const boxes = [];
    for (let i = 0; i < parts; i++) {
      let z1 = under ? 1.3 + r() * 1.5 : 1.8 + r() * 3.8;
      let bf = r() < 0.3 ? 1.2 + r() * 1.3 : 0.25 + r() * 0.5;
      if (over) { z1 = Math.min(z1, over.z1 - 0.7); bf = Math.min(bf, 0.4); }
      if (under) bf = Math.max(0.6, under.z1 - 0.3 - z1);
      boxes.push({ x0: cuts[i], x1: cuts[i + 1], z0: zb, z1, bf, bb: 0.2, bl: i === 0 ? 0.2 + r() * 0.8 : 0, br: i === parts - 1 ? 0.2 + r() * 0.9 : 0 });
    }
    return { kind: 'dark', h, boxes };
  };
  push({ kind: 'lobby', h: 5.6, boxes: [{ x0: -10.2, x1: 10.2, z0: -5.2, z1: 6.2, bf: 0.5, bb: 0.3, bl: 0.4, br: 0.4 }] });
  rev.forEach((fl, i) => {
    const top = i === rev.length - 1;
    const box = shape(i);
    push({ kind: 'dept', id: fl.id, h: box.h, box, boxes: [box] });
    const gap = rev.length <= 5 ? 3 : rev.length <= 12 ? 2 : 1;
    if (!top) for (let j = 0; j < gap; j++) push(dark(j === 0 ? box : null, j === gap - 1 ? shape(i + 1) : null));
  });
  push({ kind: 'dark', h: 3.4, boxes: [{ x0: -1.8, x1: 7.0, z0: -3.4, z1: 4.2, bf: 1.2, bb: 0.2, bl: 0.2, br: 0.7 }] });
  push({ kind: 'dark', h: 3.0, boxes: [{ x0: -7.6, x1: 2.4, z0: -3.2, z1: 2.4, bf: 0.4, bb: 0.2, bl: 0.5, br: 0.2 }] });
  push({ kind: 'dark', h: 2.6, boxes: [{ x0: -0.8, x1: 5.0, z0: -2.6, z1: 1.2, bf: 0.2, bb: 0.2, bl: 0.2, br: 0.2 }] });
  return { levels, height: y, mast: [2.4, -0.8] };
}
