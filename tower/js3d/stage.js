// Рендер: два прохода сцены (окружение и раскрытый этаж), бумажная шторка между ними,
// свечение, тональная кривая. В движении качество снижается само по измеренному времени кадра; вверх идёт
// осторожно, на одну ступень и только при устойчивом запасе. В покое кадр дорисовывается плитками в родном
// разрешении экрана (createStill ниже). Параметр ?classic возвращает прежнее поведение: без того и другого.
import * as THREE from 'three';
import { EffectComposer } from 'three/examples/jsm/postprocessing/EffectComposer.js';
import { RenderPass } from 'three/examples/jsm/postprocessing/RenderPass.js';
import { UnrealBloomPass } from 'three/examples/jsm/postprocessing/UnrealBloomPass.js';
import { OutputPass } from 'three/examples/jsm/postprocessing/OutputPass.js';
import { Pass, FullScreenQuad } from 'three/examples/jsm/postprocessing/Pass.js';

class VeilPass extends Pass {
  constructor() {
    super();
    this.needsSwap = false;
    this.material = new THREE.ShaderMaterial({
      transparent: true, depthTest: false, depthWrite: false,
      // uRect: какую часть всего кадра занимает цель (x, y, ширина, высота в долях); виньетка считается по всему кадру
      uniforms: { uAlpha: { value: 0 }, uColor: { value: new THREE.Color(0.86, 0.85, 0.82) }, uRect: { value: new THREE.Vector4(0, 0, 1, 1) } },
      vertexShader: `uniform vec4 uRect; varying vec2 vUv; void main(){ vUv = uRect.xy + uv*uRect.zw; gl_Position = vec4(position.xy, 0., 1.); }`,
      fragmentShader: `uniform float uAlpha; uniform vec3 uColor; varying vec2 vUv;
        void main(){ float v = length(vUv-.5); gl_FragColor = vec4(uColor*(1.-0.16*smoothstep(0.25,0.8,v)), uAlpha); }`,
    });
    this.fsq = new FullScreenQuad(this.material);
  }
  render(renderer, writeBuffer, readBuffer) {
    if (this.material.uniforms.uAlpha.value < 0.002 && !this.cover) return;
    renderer.setRenderTarget(this.renderToScreen ? null : readBuffer);
    if (this.cover) renderer.clear(true, true, false);
    const ac = renderer.autoClear;
    renderer.autoClear = false;
    this.fsq.render(renderer);
    renderer.autoClear = ac;
  }
}

// Ступени качества. px: потолок пикселей рендера, от размера экрана он не зависит (надписи HTML остаются чёткими).
// Верхняя ступень доходит до родного размера экрана 3440x1440; при ?classic она прежняя (2560x1440).
const TOP_CLASSIC = { px: 2560 * 1440, dpr: 1.5 };
export const STILL_MAX_PX = 3840 * 2160; // потолок чёткого кадра покоя, около 8,3 Мп
export const TIERS = [
  { name: 'высокое', px: 3440 * 1440, dpr: 2, samples: 4, bloom: true, shadow: 2048, oct: 5, refl: 1, live: 1 },
  { name: 'среднее', px: 1920 * 1080, dpr: 1, samples: 2, bloom: true, shadow: 1024, oct: 4, refl: 1, live: 1 },
  { name: 'низкое', px: 1280 * 720, dpr: 1, samples: 0, bloom: false, shadow: 1024, oct: 3, refl: 1, live: 3 },
  { name: 'минимум', px: 960 * 540, dpr: 1, samples: 0, bloom: false, shadow: 0, oct: 2, refl: 0, live: 0 },
];
const LAST = TIERS.length - 1;

export function createStage(canvas, { ext, focus, camera, forceTier = null, classic = false, onTier = () => {}, onSlow = () => {} }) {
  const tiers = classic ? TIERS.map((t, i) => (i ? t : { ...t, ...TOP_CLASSIC })) : TIERS;
  const renderer = new THREE.WebGLRenderer({ canvas, antialias: false, powerPreference: 'high-performance', stencil: false });
  renderer.toneMapping = THREE.ACESFilmicToneMapping;
  renderer.toneMappingExposure = 1.0;
  renderer.shadowMap.enabled = true;
  renderer.shadowMap.type = THREE.PCFShadowMap;
  renderer.info.autoReset = false;
  const gl = renderer.getContext();
  let gpu = '';
  try { const e = gl.getExtension('WEBGL_debug_renderer_info'); gpu = String(e ? gl.getParameter(e.UNMASKED_RENDERER_WEBGL) : gl.getParameter(gl.RENDERER)); } catch (e) {}
  const software = /swiftshader|llvmpipe|software|basic render/i.test(gpu);

  // начинаем со средней ступени: вверх сами не поднимаемся, только вниз
  let tier = clamp(forceTier ?? 1, 0, LAST);
  let composer, bloom, veil, passExt, passFocus, out, built = '', still = null, motionPr = 1;
  const size = new THREE.Vector2();

  function rebuild() {
    const t = tiers[tier];
    const w = canvas.clientWidth || 2, h = canvas.clientHeight || 2;
    const pr = Math.min(window.devicePixelRatio || 1, t.dpr, Math.sqrt(t.px / (w * h)));
    const key = [tier, w, h, pr.toFixed(4)].join();
    if (key === built) return; // цели рендера пересоздаются только при смене размера или ступени
    still?.cancel(true);
    const tierChanged = !built || Number(built.split(',')[0]) !== tier;
    built = key;
    motionPr = pr;
    renderer.setPixelRatio(pr);
    renderer.setSize(w, h, false);
    renderer.getDrawingBufferSize(size);
    composer?.dispose();
    bloom?.dispose();
    const rt = new THREE.WebGLRenderTarget(size.x, size.y, { type: THREE.HalfFloatType, samples: t.samples });
    composer = new EffectComposer(renderer, rt);
    passExt = new RenderPass(ext, camera);
    veil = veil || new VeilPass();
    passFocus = new RenderPass(focus, camera);
    passFocus.clear = false;
    passFocus.clearDepth = true;
    composer.addPass(passExt);
    composer.addPass(veil);
    composer.addPass(passFocus);
    if (t.bloom) { bloom = new UnrealBloomPass(new THREE.Vector2(size.x / 2, size.y / 2), 0.2, 0.55, 1.15); if (tier > 0) bloom.nMips = 3; composer.addPass(bloom); } else bloom = null;
    out = new OutputPass();
    out.needsSwap = false; // иначе буферы меняются местами и второй тоже занимает видеопамять
    composer.addPass(out);
    camera.aspect = w / h;
    camera.updateProjectionMatrix();
    stats.w = size.x; stats.h = size.y; stats.tier = t.name; stats.tierN = tier;
    stats.vram = estimate(t);
    still?.plan();
    if (tierChanged) onTier(t, tier);
  }
  // оценка видеопамяти под цели рендера (МБ): цвет 16 бит на канал, сглаживание, глубина, свечение, тени
  function estimate(t) {
    const px = size.x * size.y, s = Math.max(1, t.samples);
    const main = px * 8 + (t.samples ? px * 8 * s : 0) + px * 4 * s;
    const bl = t.bloom ? (px / 4) * 8 * (1 + 2 * 1.34) : 0;
    return Math.round((main + bl + t.shadow * t.shadow * 4) / 1048576);
  }

  const stats = { fps: 0, ms: 0, calls: 0, tris: 0, geo: 0, tex: 0, programs: 0, tier: '', tierN: tier, heap: 0, w: 0, h: 0, vram: 0, gpu, software, idle: false, still: '' };
  rebuild();
  if (!classic) {
    still = createStill({
      renderer, canvas, camera, stats, tiers,
      get tier() { return tier; }, get size() { return size; }, get motionPr() { return motionPr; },
      get composer() { return composer; }, get bloom() { return bloom; }, get veil() { return veil; },
      get passExt() { return passExt; }, get passFocus() { return passFocus; }, get out() { return out; }, prep,
    });
    still.plan();
  }

  // Измерение: интервал между соседними кадрами, когда рисуем подряд. Первый кадр после сборки не считается
  // (компиляция шейдеров). Кадр дольше 400 мс, два подряд дольше 250 мс или три дольше 100 мс: сразу на нижнюю
  // ступень. Шесть первых кадров с медианой хуже 45 мс или полторы секунды медленнее 30 к/с: ступень вниз.
  // На нижней ступени всё ещё медленно: предлагаем лёгкую версию.
  // Вверх (не при ?classic): четыре секунды движения подряд с запасом (среднее время кадра до 22 мс, ни одного
  // кадра дольше 28 мс) дают заявку на одну ступень. Ступень меняется в покое (settle), чтобы пересборка целей
  // не дёрнула движение. Дальше три секунды проверки: кадр дольше 120 мс или три кадра дольше 34 мс возвращают
  // прежнюю ступень, и до конца сессии вверх больше не пробуем. Любое снижение тоже закрывает путь вверх.
  let liveDrop = null, liveMin = 0;
  let ema = 0, skip = 1, probe = [], slowT = 0, told = false, head = 0, wantRise = false, noRise = classic, trial = null;
  const marks = [];
  function drop(to) {
    noRise = true; wantRise = false; trial = null; head = 0;
    if (to > LAST) to = LAST;
    if (to === tier) { if (!told) { told = true; onSlow(); } return; }
    tier = to; skip = 1; probe = []; slowT = 0; ema = 0;
    rebuild();
  }
  // Зовётся, когда движение кончилось. true: ступень поднята, нужен обычный кадр.
  function settle() {
    if (!wantRise || noRise || trial || probe || forceTier !== null || tier === 0) return false;
    wantRise = false; head = 0;
    trial = { from: tier, t: 0, slow: 0 };
    tier--; skip = 1; slowT = 0; ema = 0;
    rebuild();
    return true;
  }
  // что рисовать в этом кадре: одинаково для обычного кадра и для плиток кадра покоя
  function prep() {
    passFocus.enabled = focus.children.length > 0 && focus.userData.active;
    passExt.enabled = !ext.userData.covered; // окружение целиком под пеленой: не рисуем
    veil.cover = !passExt.enabled;
  }
  function render(dtMs, auto = true, limit = 34) {
    still?.cancel();
    renderer.info.reset();
    prep();
    composer.render();
    const now = performance.now();
    marks.push(now); while (marks.length && now - marks[0] > 1000) marks.shift();
    stats.fps = marks.length;
    stats.calls = renderer.info.render.calls; stats.tris = renderer.info.render.triangles;
    stats.geo = renderer.info.memory.geometries; stats.tex = renderer.info.memory.textures;
    stats.programs = renderer.info.programs ? renderer.info.programs.length : 0;
    stats.heap = performance.memory ? Math.round(performance.memory.usedJSHeapSize / 1048576) : 0;
    measure(dtMs, auto, limit);
  }
  // limit: дольше какого среднего времени кадра ступень понижается (34 мс в движении, 20 мс у живой сцены: 50 к/с)
  function measure(dtMs, auto = true, limit = 34) {
    if (!(dtMs > 0) || dtMs > 1500) return;
    if (skip > 0) { skip--; return; }
    ema = ema ? ema + (dtMs - ema) * 0.12 : dtMs;
    stats.ms = ema;
    if (!auto || forceTier !== null) return;
    if (probe) {
      probe.push(dtMs);
      const n = probe.length;
      if (dtMs > 400 || (n >= 2 && Math.min(probe[n - 1], probe[n - 2]) > 250) || (n >= 3 && Math.min(...probe) > 100)) return drop(LAST);
      if (probe.length >= 6) { const m = probe.slice().sort((a, b) => a - b)[3]; probe = null; if (m > 45) return drop(tier + 1); }
      return;
    }
    if (trial) {
      trial.t += dtMs;
      trial.slow = dtMs > 34 ? trial.slow + 1 : Math.max(0, trial.slow - 0.25);
      if (dtMs > 120 || trial.slow >= 3) { const to = trial.from; drop(to); probe = null; return; } // назад и больше не пробуем
      if (trial.t > 3000) trial = null;
      return;
    }
    // Живая сцена понизила ступень, а кадр быстрее не стал: дело не в весе картинки (медленный экран, браузер придержал
    // кадры, занят процессор). Ступень возвращается, порог для живой сцены поднимается до того, что есть.
    if (liveDrop && ++liveDrop.n >= 40) {
      const d = liveDrop; liveDrop = null;
      if (ema > d.ema * 0.85) { liveMin = ema * 1.3; tier = d.from; skip = 1; slowT = 0; ema = 0; rebuild(); return; }
    }
    const lim = limit < 34 ? Math.min(34, Math.max(limit, liveMin)) : limit;
    slowT = ema > lim ? slowT + dtMs : Math.max(0, slowT - dtMs * 2);
    if (ema > 100 && slowT > 600) return drop(LAST);
    if (slowT > 1500) { liveDrop = limit < 34 && ema <= 34 && tier < LAST ? { from: tier, ema, n: 0 } : null; return drop(tier + 1); }
    if (noRise || tier === 0) return;
    head = ema < 22 && dtMs < 28 ? head + dtMs : 0;
    if (head > 4000) wantRise = true;
  }
  return {
    renderer, render, stats, rebuild, settle, still, classic,
    get rise() { return { want: wantRise, closed: noRise, trial: !!trial, head }; },
    feed(dtMs, limit = 34) { skip = 0; probe = null; measure(dtMs, true, limit); }, // для проверок: время кадра числом, без рисования
    hiccup(n = 2) { skip = Math.max(skip, n); }, // разовая долгая работа (сборка сеток людей): ближайшие кадры в замер не идут
    get probing() { return forceTier === null && (skip > 0 || !!probe); },
    get veil() { return veil.material.uniforms; },
    get bloom() { return bloom; },
    get tier() { return tiers[tier]; },
    resize: rebuild,
  };
}
const clamp = (v, a, b) => Math.max(a, Math.min(b, v));

// Чёткий кадр покоя. Пока сцена движется, она рисуется в размере ступени и растягивается на экран. Когда
// движение кончилось, тот же кадр дорисовывается в родном разрешении экрана (не больше STILL_MAX_PX) плитками:
// одна плитка за кадр, цель рендера размером с плитку (16 бит на канал, сглаживание), готовая плитка после
// тональной кривой ложится в общий 8-битный кадр. Швов нет, потому что всё экранное считается для всего кадра:
// свечение берётся из кадра ступени (одна текстура на все плитки), виньетка пелены получает свою часть кадра,
// небо и тени от экрана не зависят. Проекция плитки это проекция кадра, сжатая до прямоугольника плитки
// (то же, что camera.setViewOffset, но сохраняет сдвиг кадра, который делает app.js). Готовый кадр подменяет
// мягкий плавно. Мелкая жизнь (люди, сигналы) мягкий кадр не возвращает: следующий чёткий кадр собирается
// в фоне во вторую цель и так же плавно сменяет прежний.
function createStill(st) {
  const { renderer, canvas, camera, stats } = st;
  const gl = renderer.getContext();
  const maxSamples = gl.getParameter(gl.MAX_SAMPLES) || 4;
  const add = new FullScreenQuad(new THREE.ShaderMaterial({
    depthTest: false, depthWrite: false, blending: THREE.AdditiveBlending, transparent: true,
    uniforms: { tMap: { value: null }, uRect: { value: new THREE.Vector4(0, 0, 1, 1) } },
    vertexShader: `uniform vec4 uRect; varying vec2 vUv; void main(){ vUv = uRect.xy + uv*uRect.zw; gl_Position = vec4(position.xy, 0., 1.); }`,
    fragmentShader: `uniform sampler2D tMap; varying vec2 vUv; void main(){ gl_FragColor = vec4(texture2D(tMap, vUv).rgb, 1.); }`,
  }));
  const blit = new FullScreenQuad(new THREE.ShaderMaterial({
    depthTest: false, depthWrite: false, transparent: true,
    uniforms: { tMap: { value: null }, uAlpha: { value: 1 } },
    vertexShader: `varying vec2 vUv; void main(){ vUv = uv; gl_Position = vec4(position.xy, 0., 1.); }`,
    fragmentShader: `uniform sampler2D tMap; uniform float uAlpha; varying vec2 vUv; void main(){ gl_FragColor = vec4(texture2D(tMap, vUv).rgb, uAlpha); }`,
  }));
  const P0 = new THREE.Matrix4(), PI0 = new THREE.Matrix4(), M = new THREE.Matrix4();
  const G = 2; // кайма плитки в пикселях: край плитки рисуется с запасом и в кадр не попадает
  let state = 'off', nW = 0, nH = 0, nPr = 1, cols = 1, rows = 1, tw = 0, th = 0, samples = 4, needed = false;
  let tile = null, acc = [null, null], shown = -1, target = 0, idx = 0, fadeT = 0, native = false, first = true, t0 = 0, buildMs = 0, grid = null;

  // размеры: родной кадр, сетка плиток, нужен ли кадр покоя вообще
  function plan() {
    const w = canvas.clientWidth || 2, h = canvas.clientHeight || 2, dpr = window.devicePixelRatio || 1;
    nPr = Math.min(dpr, Math.sqrt(STILL_MAX_PX / (w * h)));
    nW = Math.floor(w * nPr); nH = Math.floor(h * nPr);
    const t = st.tiers[st.tier];
    samples = Math.min(maxSamples, st.tier === st.tiers.length - 1 ? 4 : 8);
    // ступень уже рисует в родном размере со сглаживанием: кадр покоя ничего не добавит
    needed = !(st.size.x >= nW && st.size.y >= nH && t.samples >= 4);
    cols = grid ? grid[0] : Math.ceil(nW / 768); rows = grid ? grid[1] : Math.ceil(nH / 512);
    tw = Math.ceil(nW / cols); th = Math.ceil(nH / rows);
    const mb = ((tw + 2 * G) * (th + 2 * G) * (8 + 12 * samples) + nW * nH * 4 * 2) / 1048576;
    stats.still = needed ? `${nW}x${nH}, плитки ${cols}x${rows} по ${tw}x${th}, ~${Math.round(mb)} МБ` : 'не нужен';
    stats.stillMb = needed ? Math.round(mb) : 0;
  }
  function free() {
    tile?.dispose(); acc[0]?.dispose(); acc[1]?.dispose();
    tile = null; acc = [null, null]; shown = -1;
  }
  function alloc() {
    const pw = tw + 2 * G, ph = th + 2 * G;
    if (tile && (tile.width !== pw || tile.height !== ph || tile.samples !== samples)) { tile.dispose(); tile = null; }
    if (!tile) tile = new THREE.WebGLRenderTarget(pw, ph, { type: THREE.HalfFloatType, samples });
    const a = acc[target];
    if (a && (a.width !== nW || a.height !== nH)) { a.dispose(); acc[target] = null; }
    if (!acc[target]) {
      acc[target] = new THREE.WebGLRenderTarget(nW, nH, { depthBuffer: false, minFilter: THREE.LinearFilter, magFilter: THREE.LinearFilter, generateMipmaps: false });
      acc[target].scissorTest = true;
    }
  }
  // refresh: сцена изменилась после прошлого чёткого кадра (мелкая жизнь), экран остаётся чётким
  function begin(refresh = false) {
    plan();
    if (!needed) return false;
    first = !(refresh && shown >= 0 && native);
    target = first ? 0 : 1 - shown;
    if (first) shown = -1;
    alloc();
    st.prep();
    if (!first && st.bloom) {
      // свечению нужен свежий кадр ступени: рисуем его в цели, не на экран
      const c = st.composer, o = st.out;
      c.renderToScreen = false; o.enabled = false;
      c.render();
      c.renderToScreen = true; o.enabled = true;
    }
    idx = 0; state = 'build'; t0 = performance.now();
    stats.stillState = 'сборка';
    return true;
  }
  // одна плитка; true, когда кадр собран целиком
  function step() {
    if (state !== 'build') return state === 'fade' || state === 'on';
    const cx = idx % cols, cy = Math.floor(idx / cols), a = acc[target];
    const x = cx * tw, y = cy * th;
    const rx = (x - G) / nW, ry = (y - G) / nH, rw = (tw + 2 * G) / nW, rh = (th + 2 * G) / nH; // часть кадра в долях (с каймой), от левого нижнего угла
    P0.copy(camera.projectionMatrix); PI0.copy(camera.projectionMatrixInverse);
    // координаты экрана -1..1 сжимаются до прямоугольника плитки
    const sx = rw, sy = rh, ox = 2 * rx + rw - 1, oy = 2 * ry + rh - 1;
    M.set(1 / sx, 0, 0, -ox / sx, 0, 1 / sy, 0, -oy / sy, 0, 0, 1, 0, 0, 0, 0, 1);
    camera.projectionMatrix.premultiply(M);
    camera.projectionMatrixInverse.copy(camera.projectionMatrix).invert();
    const vu = st.veil.material.uniforms.uRect.value;
    vu.set(rx, ry, rw, rh);
    const { passExt, passFocus, veil, out } = st, ac = renderer.autoClear;
    for (const p of [passExt, veil, passFocus]) p.renderToScreen = false;
    renderer.setRenderTarget(tile);
    if (passExt.enabled) passExt.render(renderer, null, tile);
    veil.render(renderer, null, tile);
    renderer.setRenderTarget(tile);
    if (passFocus.enabled) passFocus.render(renderer, null, tile);
    if (st.bloom) {
      add.material.uniforms.tMap.value = st.bloom.renderTargetsHorizontal[0].texture;
      add.material.uniforms.uRect.value.set(rx, ry, rw, rh);
      renderer.setRenderTarget(tile);
      renderer.autoClear = false;
      add.render(renderer);
      renderer.autoClear = ac;
    }
    vu.set(0, 0, 1, 1);
    camera.projectionMatrix.copy(P0); camera.projectionMatrixInverse.copy(PI0);
    // тональная кривая и перевод в sRGB тем же проходом, что и обычный кадр; плитка встаёт на своё место
    a.viewport.set(x - G, y - G, tw + 2 * G, th + 2 * G); a.scissor.set(x, y, tw, th);
    out.renderToScreen = false;
    renderer.autoClear = false;
    out.render(renderer, a, tile);
    renderer.autoClear = ac;
    out.renderToScreen = true;
    renderer.setRenderTarget(null);
    if (++idx < cols * rows) return false;
    state = 'fade'; fadeT = 0;
    stats.stillState = 'замена';
    return true;
  }
  function draw(tex, alpha) {
    const ac = renderer.autoClear;
    blit.material.uniforms.tMap.value = tex; blit.material.uniforms.uAlpha.value = alpha;
    renderer.setRenderTarget(null);
    renderer.autoClear = false;
    blit.render(renderer);
    renderer.autoClear = ac;
  }
  // плавная замена: под низом прежний кадр (мягкий или прошлый чёткий), сверху новый
  function fade(dtMs, ms = 220) {
    if (state !== 'fade') return state === 'on';
    if (!native) { native = true; renderer.setPixelRatio(nPr); renderer.setSize(canvas.clientWidth || 2, canvas.clientHeight || 2, false); }
    fadeT = Math.min(1, fadeT + dtMs / ms);
    const k = fadeT * fadeT * (3 - 2 * fadeT);
    if (k < 1) {
      if (first) { st.out.renderToScreen = true; st.out.render(renderer, null, st.composer.readBuffer); } else draw(acc[shown].texture, 1);
    }
    draw(acc[target].texture, k >= 1 ? 1 : k);
    if (fadeT < 1) return false;
    shown = target; state = 'on';
    buildMs = performance.now() - t0; // от начала сборки до показа: по этому времени цикл выбирает паузу до следующего кадра
    stats.stillState = 'чёткий'; stats.stillW = canvas.width; stats.stillH = canvas.height; stats.stillMs = Math.round(buildMs);
    return true;
  }
  // Любое движение: сборка бросается, экран возвращается к размеру ступени (кадр сразу рисует вызвавший).
  function cancel(drop = false) {
    if (state === 'off' && !native) { if (drop) free(); return false; }
    state = 'off'; stats.stillState = '';
    if (native) { native = false; renderer.setPixelRatio(st.motionPr); renderer.setSize(canvas.clientWidth || 2, canvas.clientHeight || 2, false); }
    if (drop) free();
    return true;
  }
  // для проверок: готовый кадр как пиксели RGBA (снизу вверх)
  function read(which = shown) {
    const a = acc[which < 0 ? target : which], buf = new Uint8Array(a.width * a.height * 4);
    renderer.readRenderTargetPixels(a, 0, 0, a.width, a.height, buf);
    return { w: a.width, h: a.height, data: buf };
  }
  return {
    plan, begin, step, fade, cancel, read,
    get state() { return state; }, get needed() { return needed; }, get native() { return native; }, get buildMs() { return buildMs; },
    get tiles() { return cols * rows; }, get done() { return idx; }, get size() { return [nW, nH]; },
    set grid(g) { grid = g; plan(); },
  };
}
