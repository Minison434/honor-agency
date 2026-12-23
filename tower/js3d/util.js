// Мелкие помощники: сборщик геометрии из прямоугольников, случайность, холсты-текстуры.
import * as THREE from 'three';

export function rng(seed) {
  let a = seed >>> 0;
  return () => {
    a = (a + 0x6d2b79f5) >>> 0;
    let t = a;
    t = Math.imul(t ^ (t >>> 15), t | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}
export const clamp = (v, a = 0, b = 1) => Math.max(a, Math.min(b, v));
export const lerp = (a, b, t) => a + (b - a) * t;
export const smooth = (a, b, v) => { const t = clamp((v - a) / (b - a)); return t * t * (3 - 2 * t); };
export const ease = (t) => (t < 0.5 ? 4 * t * t * t : 1 - Math.pow(-2 * t + 2, 3) / 2);
export const esc = (s) => String(s ?? '')
  .replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]))
  .replace(/(\d) (?=\d{3}|грн|%|мин|ч )/g, '$1\u00a0');

export class Geo {
  constructor() { this.p = []; this.n = []; this.u = []; this.a = []; this.i = []; }
  quad(a, b, c, d, n, uv = [0, 0, 1, 0, 1, 1, 0, 1], aux = null) {
    const k = this.p.length / 3;
    this.p.push(...a, ...b, ...c, ...d);
    for (let j = 0; j < 4; j++) { this.n.push(...n); if (aux) this.a.push(...aux); }
    this.u.push(...uv);
    this.i.push(k, k + 1, k + 2, k, k + 2, k + 3);
    return this;
  }
  // skip: строка из букв граней, которые не нужны: f b l r t d
  box(x0, x1, y0, y1, z0, z1, s = 0.25, skip = '') {
    const w = (x1 - x0) * s, h = (y1 - y0) * s, d = (z1 - z0) * s;
    if (!skip.includes('f')) this.quad([x0, y0, z1], [x1, y0, z1], [x1, y1, z1], [x0, y1, z1], [0, 0, 1], [0, 0, w, 0, w, h, 0, h]);
    if (!skip.includes('b')) this.quad([x1, y0, z0], [x0, y0, z0], [x0, y1, z0], [x1, y1, z0], [0, 0, -1], [0, 0, w, 0, w, h, 0, h]);
    if (!skip.includes('r')) this.quad([x1, y0, z1], [x1, y0, z0], [x1, y1, z0], [x1, y1, z1], [1, 0, 0], [0, 0, d, 0, d, h, 0, h]);
    if (!skip.includes('l')) this.quad([x0, y0, z0], [x0, y0, z1], [x0, y1, z1], [x0, y1, z0], [-1, 0, 0], [0, 0, d, 0, d, h, 0, h]);
    if (!skip.includes('t')) this.quad([x0, y1, z1], [x1, y1, z1], [x1, y1, z0], [x0, y1, z0], [0, 1, 0], [0, 0, w, 0, w, d, 0, d]);
    if (!skip.includes('d')) this.quad([x0, y0, z0], [x1, y0, z0], [x1, y0, z1], [x0, y0, z1], [0, -1, 0], [0, 0, w, 0, w, d, 0, d]);
    return this;
  }
  build() {
    const g = new THREE.BufferGeometry();
    g.setAttribute('position', new THREE.Float32BufferAttribute(this.p, 3));
    g.setAttribute('normal', new THREE.Float32BufferAttribute(this.n, 3));
    g.setAttribute('uv', new THREE.Float32BufferAttribute(this.u, 2));
    if (this.a.length) g.setAttribute('aux', new THREE.Float32BufferAttribute(this.a, 4));
    g.setIndex(this.i);
    g.computeBoundingSphere();
    return g;
  }
}

export function canvasTex(w, h, draw, { repeat = false, srgb = true } = {}) {
  const c = document.createElement('canvas');
  c.width = w; c.height = h;
  draw(c.getContext('2d'), w, h);
  const t = new THREE.CanvasTexture(c);
  if (srgb) t.colorSpace = THREE.SRGBColorSpace;
  if (repeat) t.wrapS = t.wrapT = THREE.RepeatWrapping;
  t.anisotropy = 8; // three сам ограничит тем, что умеет видеокарта
  return t;
}

// Бетон: светлый, с пятнами и следами опалубки.
export const concreteTex = () => canvasTex(256, 256, (g, w, h) => {
  const r = rng(7);
  g.fillStyle = '#c9c5bd'; g.fillRect(0, 0, w, h);
  for (let i = 0; i < 2600; i++) { const v = 150 + r() * 80; g.fillStyle = `rgba(${v},${v},${v - 6},${0.05 + r() * 0.08})`; g.fillRect(r() * w, r() * h, 1 + r() * 3, 1 + r() * 3); }
  for (let i = 0; i < 30; i++) { g.fillStyle = `rgba(90,90,96,${0.03 + r() * 0.05})`; const x = r() * w; g.fillRect(x, r() * h, 2 + r() * 5, 20 + r() * 90); }
  g.strokeStyle = 'rgba(70,70,74,.18)'; g.lineWidth = 1;
  for (let y = 0; y < h; y += 64) { g.beginPath(); g.moveTo(0, y + 0.5); g.lineTo(w, y + 0.5); g.stroke(); }
}, { repeat: true });

// Дубовые доски.
export const oakTex = () => canvasTex(512, 512, (g, w, h) => {
  const r = rng(21);
  const pw = 64;
  for (let x = 0; x < w; x += pw) {
    let y = -r() * 200;
    while (y < h) {
      const len = 150 + r() * 200, t = r();
      g.fillStyle = `rgb(${196 + t * 26},${160 + t * 26},${112 + t * 24})`;
      g.fillRect(x, y, pw, len);
      for (let k = 0; k < 16; k++) { g.fillStyle = `rgba(120,84,48,${0.04 + r() * 0.07})`; g.fillRect(x + r() * pw, y, 1 + r() * 1.5, len); }
      g.fillStyle = 'rgba(70,46,26,.45)'; g.fillRect(x, y + len - 1, pw, 1.5);
      y += len;
    }
    g.fillStyle = 'rgba(70,46,26,.4)'; g.fillRect(x, 0, 1.2, h);
  }
}, { repeat: true });

export const glowTex = () => canvasTex(128, 128, (g, w, h) => {
  const gr = g.createRadialGradient(w / 2, h / 2, 0, w / 2, h / 2, w / 2);
  gr.addColorStop(0, 'rgba(255,255,255,1)'); gr.addColorStop(0.5, 'rgba(255,255,255,.35)'); gr.addColorStop(1, 'rgba(255,255,255,0)');
  g.fillStyle = gr; g.fillRect(0, 0, w, h);
}, { srgb: false });
