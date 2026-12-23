// Проверка чёткого кадра покоя и подъёма ступени (js3d/stage.js) в настоящем браузере по CDP.
// Запуск: node tests/still.mjs   (нужен dist/ и Chrome headless shell; рендер программный, без видеокарты)
// Выход: 0 — все проверки OK; 1 — есть FAIL или исключение страницы.
// Скорость на настоящей видеокарте этот тест не меряет: времена кадра для подъёма ступени подаются числами.
import { mkdtempSync, copyFileSync, readFileSync, existsSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join, dirname, resolve } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { spawn } from 'node:child_process';

// путь к headless Chromium: переменная CHROME, иначе chrome-headless-shell из PATH
const CHROME = process.env.CHROME || 'chrome-headless-shell';
const REPO = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const TOTAL_MS = 22 * 60 * 1000;
// Допуск сшивки: плитки против того же кадра одной плиткой (он повторяется бит в бит, проверено).
// У плиток другая матрица проекции, поэтому на краях тонких деталей отдельные пиксели получают другое покрытие
// сглаживания; замерено 0,01% пикселей на башне и 0,03% на этаже. Допуск: пикселей с разницей больше 2/255
// не больше DIFF_SHARE по кадру, средняя разница не больше MEAN_MAX. Настоящий шов (свечение, виньетка, сдвиг)
// менял бы почти все пиксели вдоль линии стыка, поэтому отдельно: на линиях стыка таких пикселей не больше SEAM_SHARE.
const DIFF_SHARE = 0.001, MEAN_MAX = 0.03, SEAM_SHARE = 0.02;

let fails = 0, exc = 0;
const T0 = Date.now();
const check = (name, ok, extra = '') => { name = `${String(Math.round((Date.now() - T0) / 1000)).padStart(3)}с ${name}`; if (ok) console.log('OK   ' + name + (extra ? '  [' + extra + ']' : '')); else { fails++; console.log('FAIL ' + name + (extra ? ': ' + extra : '')); } };
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const tmp = mkdtempSync(join(tmpdir(), 'still-'));
let child = null, done = false;
const cleanup = () => { if (child && child.exitCode === null) child.kill('SIGKILL'); child = null; try { rmSync(tmp, { recursive: true, force: true }); } catch {} };
setTimeout(() => { if (done) return; console.log('FAIL общий таймаут'); cleanup(); process.exit(1); }, TOTAL_MS);

async function main() {
  copyFileSync(join(REPO, 'dist', 'honor-tower-3d.html'), join(tmp, 'honor-tower-3d.html'));
  const profile = join(tmp, 'profile');
  child = spawn(CHROME, ['--remote-debugging-port=0', '--user-data-dir=' + profile, '--use-angle=swiftshader', '--enable-unsafe-swiftshader', '--no-sandbox', '--window-size=1600,900', '--no-first-run', 'about:blank'], { stdio: 'ignore' });
  const pf = join(profile, 'DevToolsActivePort'), end = Date.now() + 20000;
  while (!existsSync(pf)) { if (Date.now() > end) throw new Error('Chrome не выдал DevToolsActivePort'); await sleep(100); }
  await sleep(200);
  const [port, path] = readFileSync(pf, 'utf8').split('\n');
  const ws = new WebSocket('ws://127.0.0.1:' + port.trim() + path.trim());
  await new Promise((res, rej) => { ws.onopen = res; ws.onerror = () => rej(new Error('нет соединения с Chrome')); });
  let id = 0, S = null; const pend = new Map();
  ws.onmessage = (ev) => {
    const m = JSON.parse(ev.data);
    if (m.id && pend.has(m.id)) { const p = pend.get(m.id); pend.delete(m.id); m.error ? p.rej(new Error(m.error.message)) : p.res(m.result); }
    else if (m.sessionId === S && m.method === 'Runtime.exceptionThrown') { exc++; console.log('EXC  ' + ((m.params.exceptionDetails.exception || {}).description || m.params.exceptionDetails.text).split('\n')[0]); }
    else if (m.sessionId === S && m.method === 'Runtime.consoleAPICalled' && m.params.type === 'error') { exc++; console.log('EXC  console.error: ' + m.params.args.map((a) => a.value ?? a.description ?? '').join(' ').slice(0, 300)); }
  };
  const send = (method, params = {}, sessionId) => new Promise((res, rej) => { const i = ++id; pend.set(i, { res, rej }); ws.send(JSON.stringify({ id: i, method, params, sessionId })); });
  const { targetId } = await send('Target.createTarget', { url: 'about:blank' });
  S = (await send('Target.attachToTarget', { targetId, flatten: true })).sessionId;
  await send('Page.enable', {}, S); await send('Runtime.enable', {}, S);
  const ev = async (expr) => { const r = await send('Runtime.evaluate', { expression: expr, returnByValue: true, awaitPromise: true }, S); if (r.exceptionDetails) throw new Error(((r.exceptionDetails.exception || {}).description || r.exceptionDetails.text).split('\n')[0]); return r.result.value; };
  const waitFor = async (expr, ms, step = 100) => { const e = Date.now() + ms; while (Date.now() < e) { try { if (await ev(expr)) return true; } catch {} await sleep(step); } return false; };
  const open = async (query, w, h) => {
    await send('Emulation.setDeviceMetricsOverride', { width: w, height: h, deviceScaleFactor: 1, mobile: false }, S);
    await send('Page.navigate', { url: pathToFileURL(join(tmp, 'honor-tower-3d.html')).href + query }, S);
    if (!await waitFor('window.__ready === true', 90000, 300)) throw new Error('страница не готова: ' + query);
  };
  const url = pathToFileURL(join(tmp, 'honor-tower-3d.html')).href;
  void url;

  // Сравнение в странице: кадр покоя плитками против того же кадра одной плиткой, и против мягкого кадра ступени.
  const COMPARE = `(() => {
    const T = window.__tower, st = T.stage.still, c = document.querySelector('#gl'), gl = T.stage.renderer.getContext();
    T.advance(0, 1);
    const tierW = c.width, tierH = c.height;
    const soft = new Uint8Array(tierW * tierH * 4); gl.readPixels(0, 0, tierW, tierH, gl.RGBA, gl.UNSIGNED_BYTE, soft);
    const r = T.still(); const a = st.read(); const nat = [c.width, c.height];
    T.advance(0, 1); const back = [c.width, c.height];
    st.grid = [1, 1]; T.still(); const b = st.read(); st.grid = null; T.advance(0, 1);
    let max = 0, over = 0, sum = 0; const n = a.data.length;
    for (let i = 0; i < n; i++) { if ((i & 3) === 3) continue; const d = Math.abs(a.data[i] - b.data[i]); if (d > max) max = d; if (d > 2) over++; sum += d; }
    // худшая разница вдоль швов и вдали от них: шов не должен выделяться
    const [cols, rows] = [Math.ceil(a.w / 768), Math.ceil(a.h / 512)], tw = Math.ceil(a.w / cols), th = Math.ceil(a.h / rows);
    let seam = 0, seamN = 0;
    for (let y = 0; y < a.h; y++) for (let x = 0; x < a.w; x++) { if (!((x % tw < 1 || x % tw === tw - 1) && x > 0 && x < a.w - 1 || (y % th < 1 || y % th === th - 1) && y > 0 && y < a.h - 1)) continue; const i = (y * a.w + x) * 4; if (Math.max(Math.abs(a.data[i] - b.data[i]), Math.abs(a.data[i + 1] - b.data[i + 1]), Math.abs(a.data[i + 2] - b.data[i + 2])) > 2) seam++; seamN++; }
    const mean = (buf) => { const m = [0, 0, 0]; for (let i = 0; i < buf.length; i += 4) { m[0] += buf[i]; m[1] += buf[i + 1]; m[2] += buf[i + 2]; } return m.map((v) => v / (buf.length / 4)); };
    return { tier: [tierW, tierH], nat, back, tiles: r.tiles, max, over: over / (n * 0.75), mean: sum / (n * 0.75), seam: seam / Math.max(1, seamN), mSoft: mean(soft), mSharp: mean(a.data), client: [c.clientWidth, c.clientHeight], dpr: devicePixelRatio, mb: T.stage.stats.stillMb, text: T.stage.stats.still };
  })()`;
  const stitch = async (label, share = DIFF_SHARE, meanMax = MEAN_MAX, seamMax = SEAM_SHARE) => {
    const r = await ev(COMPARE);
    check(`${label}: после остановки буфер равен родному размеру`, r.nat[0] === Math.floor(r.client[0] * r.dpr) && r.nat[1] === Math.floor(r.client[1] * r.dpr), `буфер ${r.nat.join('x')}, окно ${r.client.join('x')}, ступень ${r.tier.join('x')}, ${r.text}`);
    check(`${label}: при движении буфер снова размера ступени`, r.back[0] === r.tier[0] && r.back[1] === r.tier[1], r.back.join('x'));
    check(`${label}: плитки (${r.tiles}) сшиты, как цельный кадр`, r.over <= share && r.mean <= meanMax, `пикселей с разницей >2/255: ${(r.over * 100).toFixed(4)}% (допуск ${share * 100}%), средняя разница ${r.mean.toFixed(5)}/255 (допуск ${meanMax}), наибольшая у отдельного пикселя ${r.max}`);
    check(`${label}: на линиях стыка плиток шва нет`, r.seam <= seamMax, `пикселей стыка с разницей >2/255: ${(r.seam * 100).toFixed(3)}% (допуск ${(seamMax * 100).toFixed(2)}%)`);
    const dm = Math.max(...r.mSoft.map((v, i) => Math.abs(v - r.mSharp[i])));
    check(`${label}: яркость и цвет чёткого кадра как у мягкого (среднее по каналам, допуск 1,5/255)`, dm <= 1.5, `мягкий ${r.mSoft.map((v) => v.toFixed(2))}, чёткий ${r.mSharp.map((v) => v.toFixed(2))}`);
    return r;
  };

  // node tests/still.mjs <папка> --pace: только раздел 7 (ритм кадров)
  if (!process.argv.includes('--pace')) await (async () => {
  // ---- 1. башня, ступень «минимум»: 960x540 в движении, родной кадр в покое ----
  await open('?manual&lite=0&static&q=3', 1280, 720);
  await ev('(window.__tower.advance(1 / 60, 30), true)');
  const r1 = await stitch('башня, минимум, 1280x720');
  check('минимум: в движении рендер меньше экрана', r1.tier[0] < 1280, r1.tier.join('x'));
  check('оценка памяти кадра покоя показана и меньше цельной цели', r1.mb > 0 && r1.mb < (1280 * 720 * (8 + 12 * 4)) / 1048576, `${r1.mb} МБ против ${Math.round((1280 * 720 * 56) / 1048576)} МБ у цельной цели`);

  // ---- 2. прерывание: сборка бросается на любой плитке ----
  const brk = await ev(`(() => { const T = window.__tower, st = T.stage.still, c = document.querySelector('#gl');
    st.begin(false); st.step(); st.step(); const mid = { state: st.state, done: st.done, tiles: st.tiles, w: c.width };
    T.advance(1 / 60, 1); return { mid, state: st.state, w: c.width, native: st.native }; })()`);
  check('прерывание: до движения собрано 2 плитки из ' + brk.mid.tiles + ', экран ещё размера ступени', brk.mid.state === 'build' && brk.mid.done === 2 && brk.mid.w === r1.tier[0], JSON.stringify(brk.mid));
  check('прерывание: движение бросает сборку', brk.state === 'off' && brk.w === r1.tier[0] && brk.native === false, JSON.stringify(brk));

  // ---- 3. среднее со свечением и тенями: башня и открытый этаж (пелена с виньеткой) ----
  await open('?manual&lite=0&static&q=1', 1280, 720);
  await ev('(window.__tower.advance(1 / 60, 30), true)');
  await stitch('башня, среднее со свечением');
  await ev(`(() => { const T = window.__tower, f = T.S.floors.find((x) => !x.hall && x.agents.length >= 2); T.enter(f.id, 1, true); T.advance(1 / 30, 90); return true; })()`);
  // Мягкий край тени three размывает экранным шумом (свой узор на каждый пиксель экрана), у плитки узор сдвинут.
  // Сама тень берётся из одной карты на весь кадр. Поэтому строгая сверка идёт с выключенным размытием края,
  // а с размытием проверяется, что разница мала и на стыках она не больше, чем в среднем по кадру.
  const soft = await ev(`(() => { const T = window.__tower, r = T.LF.key.shadow.radius; T.LF.key.shadow.radius = 0; return r; })()`);
  await stitch('открытый этаж, среднее, край тени без шума');
  await ev(`(window.__tower.LF.key.shadow.radius = ${soft}, true)`);
  const fl = await ev(COMPARE);
  check('открытый этаж с мягкой тенью: разница только в шуме края тени', fl.mean <= 0.5 && fl.seam <= fl.over * 4 + 0.01, `средняя разница ${fl.mean.toFixed(4)}/255 (допуск 0,5), пикселей с разницей >2/255: по кадру ${(fl.over * 100).toFixed(2)}%, на стыках ${(fl.seam * 100).toFixed(2)}%, наибольшая ${fl.max}`);
  // кадр покоя после шага мелкой жизни: второй чёткий кадр собирается, экран остаётся родного размера
  const rf = await ev(`(() => { const T = window.__tower, st = T.stage.still, c = document.querySelector('#gl'); T.still(); const w1 = c.width; T.S.time += 1; const r = T.still(true); return { w1, w2: c.width, state: st.state, native: st.native, r }; })()`);
  check('мелкая жизнь: новый чёткий кадр без возврата к мягкому', rf.w1 === 1280 && rf.w2 === 1280 && rf.state === 'on' && rf.native, JSON.stringify(rf));

  // ---- 4. настоящий цикл кадров: покой сам становится чётким, ввод возвращает размер ступени ----
  await open('?lite=0&q=3&fps', 1280, 720);
  const sharp = await waitFor(`document.querySelector('#gl').width === 1280 && /чёткий 1280x720/.test(document.querySelector('#stats').textContent)`, 240000);
  check('цикл: через паузу покоя буфер стал родным', sharp, await ev(`document.querySelector('#gl').width + ' · ' + document.querySelector('#stats').textContent.replace(/.*покой/, 'покой').slice(0, 120)`));
  await ev(`(document.body.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowDown', bubbles: true })), true)`);
  const moved = await waitFor(`document.querySelector('#gl').width === 960`, 120000, 30);
  check('цикл: ввод возвращает рендер ступени', moved, String(await ev(`document.querySelector('#gl').width`)));
  const again = await waitFor(`document.querySelector('#gl').width === 1280`, 240000);
  check('цикл: после движения кадр снова чёткий', again);

  // ---- 5. подъём ступени: времена кадра подаются числами ----
  await open('?manual&lite=0&static', 800, 450);
  const rise = await ev(`(() => { const T = window.__tower, s = T.stage, o = {};
    o.start = s.stats.tierN;
    for (let i = 0; i < 200; i++) s.feed(16.7); o.early = s.rise.want;      // 3,3 с запаса: рано
    for (let i = 0; i < 60; i++) s.feed(16.7); o.want = s.rise.want;        // больше 4 с
    o.during = s.stats.tierN;                                               // в движении ступень не меняется
    o.settled = s.settle(); o.up = s.stats.tierN; o.trial = s.rise.trial;
    s.feed(16.7); s.feed(16.7);                                             // первый кадр после пересборки не считается
    for (let i = 0; i < 3; i++) s.feed(40); o.back = s.stats.tierN; o.closed = s.rise.closed;
    for (let i = 0; i < 300; i++) s.feed(16.7); o.again = s.rise.want; o.settle2 = s.settle(); o.end = s.stats.tierN;
    return o; })()`);
  check('подъём: старт со средней ступени', rise.start === 1, JSON.stringify(rise));
  check('подъём: 3 с запаса мало, 4 с дают заявку', rise.early === false && rise.want === true);
  check('подъём: ступень меняется только в покое и на одну', rise.during === 1 && rise.settled === true && rise.up === 0 && rise.trial === true);
  check('подъём: три медленных кадра возвращают ступень', rise.back === 1 && rise.closed === true);
  check('подъём: после возврата больше не пробуем', rise.again === false && rise.settle2 === false && rise.end === 1);
  await open('?manual&lite=0&static', 800, 450);
  const keep = await ev(`(() => { const s = window.__tower.stage; for (let i = 0; i < 300; i++) s.feed(16.7); s.settle(); s.feed(16.7); for (let i = 0; i < 200; i++) s.feed(16.7); return { tier: s.stats.tierN, r: s.rise }; })()`);
  check('подъём: без просадки ступень остаётся поднятой', keep.tier === 0 && keep.r.trial === false && keep.r.closed === false, JSON.stringify(keep));
  await open('?manual&lite=0&static', 800, 450);
  const slow = await ev(`(() => { const s = window.__tower.stage; for (let i = 0; i < 300; i++) s.feed(30); return { want: s.rise.want, tier: s.stats.tierN }; })()`);
  check('подъём: 33 к/с запасом не считается', slow.want === false && slow.tier === 1, JSON.stringify(slow));

  // ---- 6. запасной выход ?classic: прежнее поведение ----
  await open('?manual&lite=0&static&classic&fps', 800, 450);
  const cl = await ev(`(() => { const T = window.__tower, s = T.stage; for (let i = 0; i < 300; i++) s.feed(16.7); return { still: s.still, want: s.rise.want, settle: s.settle(), tier: s.stats.tierN, api: T.still(), text: document.querySelector('#stats').textContent }; })()`);
  check('classic: кадра покоя и подъёма нет', cl.still === null && cl.want === false && cl.settle === false && cl.tier === 1 && cl.api === null && /classic/.test(cl.text), JSON.stringify(cl).slice(0, 200));
  await open('?manual&lite=0&static&classic&q=0', 3440, 1440);
  const top = await ev(`[document.querySelector('#gl').width, document.querySelector('#gl').height]`);
  check('classic: верхняя ступень прежняя, 2560x1440 точек', top[0] * top[1] <= 2560 * 1440 && top[0] < 3440, top.join('x'));
  await open('?manual&lite=0&static&q=0', 3440, 1440);
  const top2 = await ev(`[document.querySelector('#gl').width, document.querySelector('#gl').height, window.__tower.stage.still.needed]`);
  check('верхняя ступень: родные 3440x1440, кадр покоя не нужен', top2[0] === 3440 && top2[1] === 1440 && top2[2] === false, top2.join());

  })();

  // ---- 7. живая сцена: 50 кадров в секунду или ступень ниже; ложное понижение возвращается ----
  await open('?manual&lite=0&static', 800, 450);
  const live = await ev(`(() => { const s = window.__tower.stage, o = {};
    o.t0 = s.stats.tierN;                                                                    // дальше 2,3 с по 23 мс: 43 к/с
    for (let i = 0; i < 100; i++) s.feed(23, 20.8); o.down = s.stats.tierN;
    for (let i = 0; i < 60; i++) s.feed(15, 20.8); o.kept = s.stats.tierN;                       // стало быстрее: ступень остаётся
    return o; })()`);
  check('живая сцена: 43 к/с мало, ступень понижается на одну и остаётся, когда кадр стал быстрее', live.down === live.t0 + 1 && live.kept === live.down, JSON.stringify(live));
  await open('?manual&lite=0&static', 800, 450);
  const fake = await ev(`(() => { const s = window.__tower.stage, o = { t0: s.stats.tierN };
    for (let i = 0; i < 100; i++) s.feed(23, 20.8); o.down = s.stats.tierN;
    for (let i = 0; i < 60; i++) s.feed(23, 20.8); o.back = s.stats.tierN;                       // быстрее не стало: дело не в картинке
    for (let i = 0; i < 300; i++) s.feed(23, 20.8); o.end = s.stats.tierN;
    return o; })()`);
  check('живая сцена: понижение не помогло (медленный экран): ступень возвращается и больше не падает', fake.down === fake.t0 + 1 && fake.back === fake.t0 && fake.end === fake.t0, JSON.stringify(fake));
  await open('?manual&lite=0&static', 800, 450);
  const mv = await ev(`(() => { const s = window.__tower.stage; for (let i = 0; i < 300; i++) s.feed(23); return s.stats.tierN; })()`);
  check('в движении порог прежний: 43 к/с ступень не трогают', mv === 1, String(mv));
  // настоящий цикл, ступень «среднее»: каждый вызов кадра монитора рисуется, пропусков и кадра покоя нет
  await send('Emulation.setFocusEmulationEnabled', { enabled: true }, S);
  const pace = async (ms) => { const a = await ev(`Object.assign({}, window.__pace)`); await sleep(ms); const b = await ev(`Object.assign({}, window.__pace)`); return { raf: b.raf - a.raf, draw: b.draw - a.draw, skip: b.skip - a.skip, still: b.still - a.still }; };
  const state = () => ev(`(() => { const a = document.querySelector('#app'); return a.dataset.mode + '/' + a.dataset.phase + (document.hasFocus() ? ', в фокусе' : ', без фокуса'); })()`);
  // простые фигуры и замершее демо: программный рендер успевает несколько кадров, новые данные кадров не заказывают
  await open('?lite=0&q=1&fps&people=0&speed=0.0001', 480, 270);
  const fl = await ev(`[...document.querySelectorAll('.mark')].map((m) => m.dataset.floor).find((f) => f !== 'hall')`); // этаж проекта, не холл
  await sleep(4000);
  const h1 = await pace(10000);
  check('цикл на башне с мигающими сигналами, ступень 1: рисуется каждый кадр монитора, кадра покоя нет', h1.raf >= 2 && h1.draw === h1.raf && h1.skip === 0 && h1.still === 0, JSON.stringify(h1) + ' ' + await state());
  await open('?lite=0&q=1&fps&people=0&speed=0.0001&floor#/' + fl, 480, 270); // запрос другой: иначе сменится только якорь, без загрузки
  const on1 = await waitFor(`document.querySelector('#app').dataset.mode === 'floor' && document.querySelector('#app').dataset.phase === 'model'`, 180000);
  await sleep(4000);
  const f1 = await pace(12000);
  check('цикл на открытом этаже, ступень 1: рисуется каждый кадр монитора, без пропусков через один и без кадра покоя', on1 && f1.raf >= 2 && f1.draw === f1.raf && f1.skip === 0 && f1.still === 0, JSON.stringify(f1) + ' ' + await state());
  // нижняя ступень: люди на этаже стоят, обычных кадров между вводами нет (идёт только чёткий кадр покоя, время сцены стоит)
  await open('?lite=0&q=3&fps&speed=0.0001#/' + fl, 480, 270);
  const on3 = await waitFor(`document.querySelector('#app').dataset.mode === 'floor' && document.querySelector('#app').dataset.phase === 'model'`, 180000);
  await sleep(9000);
  const f3 = await pace(5000);
  check('цикл на открытом этаже, нижняя ступень: обычных кадров в покое нет, люди не двигаются', on3 && f3.raf > 10 && f3.draw === 0, JSON.stringify(f3) + ' ' + await state());
  try { ws.close(); } catch {}
}

try { await main(); } catch (e) { fails++; console.log('FAIL ' + (e && e.message ? e.message : String(e))); } finally { done = true; cleanup(); }
if (exc) console.log('исключений страницы: ' + exc);
console.log(fails || exc ? `ИТОГ: есть проблемы (FAIL ${fails}, исключений ${exc})` : 'ИТОГ: все проверки OK');
process.exit(fails || exc ? 1 : 0);
