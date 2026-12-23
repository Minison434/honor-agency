// Проверка сцены башни по CDP: снимки и поведение живых данных.
// Запуск: node tests/shots.mjs <папка-вывода>   (нужен dist/, Chrome headless shell, WebSocket в node)
// Выход: 0 — все проверки OK; 1 — есть FAIL или исключение страницы.
import { mkdtempSync, mkdirSync, copyFileSync, writeFileSync, readFileSync, existsSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join, dirname, resolve } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { spawn, spawnSync } from 'node:child_process';

// путь к headless Chromium: переменная CHROME, иначе chrome-headless-shell из PATH
const CHROME = process.env.CHROME || 'chrome-headless-shell';
const REPO = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const SNAP = join(REPO, 'tools', 'snapshot.py');
const TOTAL_MS = 4 * 60 * 1000;
const READY_MS = 90 * 1000;
const LITE_GAP = `(() => { const out = []; document.querySelectorAll('.agents li').forEach((li) => { const st = li.querySelector('.st'), role = li.querySelector('.role'); if (!st || !role) return; const r = document.createRange(); r.selectNodeContents(st); const rs = Array.from(r.getClientRects()); const right = rs.length ? Math.max(...rs.map((x) => x.right)) : st.getBoundingClientRect().right; out.push({ right: Math.round(right), roleLeft: Math.round(role.getBoundingClientRect().left) }); }); return out; })()`;

const outDir = process.argv[2];
if (!outDir) {
  console.error('Использование: node tests/shots.mjs <папка-вывода>');
  process.exit(1);
}
if (typeof WebSocket !== 'function') {
  console.error('Нет глобального WebSocket: запускать с --experimental-websocket');
  process.exit(1);
}
mkdirSync(outDir, { recursive: true });

let fails = 0;
let excCount = 0;
const check = (name, ok, extra = '') => {
  if (ok) console.log('OK   ' + name);
  else {
    fails++;
    console.log('FAIL ' + name + (extra ? ': ' + extra : ''));
  }
};
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

// ---------- поддельные данные API ----------
const AGENTS = [
  { id: 'A-LEAD', name: 'Тимлид', role: '', title: '', status: 'idle' },
  { id: 'A-STR', name: 'Стратег', role: '', title: '', status: 'idle' },
  { id: 'A-BUY', name: 'Байер', role: '', title: '', status: 'idle' },
  { id: 'A-DES', name: 'Дизайнер', role: '', title: '', status: 'idle' },
  { id: 'A-COP', name: 'Копирайтер', role: '', title: '', status: 'idle' },
  { id: 'A-ANA', name: 'Аналитик отчётов', role: '', title: '', status: 'idle' },
];
const PROJECTS = [
  { id: 'P1', name: 'Альфа', status: 'active', color: '#2f6f8f' },
  { id: 'P2', name: 'Бета', status: 'active', color: '#2f6f8f' },
  { id: 'P3', name: 'Гамма', status: 'active', color: '#2f6f8f' }, // без задач
  { id: 'P4', name: 'Дельта', status: 'active', color: '#2f6f8f' }, // появляется во втором снимке
];

function issues(nowMs, withP4) {
  const at = (m) => new Date(nowMs - m * 60000).toISOString();
  const list = [
    { id: 'I-1', title: 'Стратегия канала', status: 'in_progress', projectId: 'P1', assigneeAgentId: 'A-STR', startedAt: at(10), updatedAt: at(5) },
    { id: 'I-2', title: 'Закупка медиа', status: 'in_progress', projectId: 'P2', assigneeAgentId: 'A-BUY', startedAt: at(20), updatedAt: at(3) },
    { id: 'I-3', title: 'Отчёт за неделю', status: 'in_review', projectId: 'P1', updatedAt: at(7) },
    { id: 'I-4', title: '<img src=x onerror=window.__xss=1>Согласовать бюджет', status: 'todo', projectId: 'P2', assigneeUserId: 'U-OWNER', updatedAt: at(2) },
    { id: 'I-5', title: 'Сдано сегодня', status: 'done', projectId: 'P1', completedAt: at(1), updatedAt: at(1) },
  ];
  if (withP4) list.push({ id: 'I-6', title: 'Макет поверхности', status: 'in_progress', projectId: 'P4', assigneeAgentId: 'A-DES', startedAt: at(4), updatedAt: at(1) });
  return list;
}

// Пишет data.js тем же путём, что tools/snapshot.py: build() + _render() + _write_atomic().
function writeData(dir, projects, issueList, nowMs) {
  const py = [
    'import datetime, json, os, sys',
    'sys.path.insert(0, os.path.dirname(os.path.abspath(sys.argv[1])))',
    'import snapshot as s',
    'd = json.load(sys.stdin)',
    "now = datetime.datetime.fromtimestamp(d['now'] / 1000).astimezone()",
    "out = s.build(d['agents'], d['projects'], d['issues'], now)",
    "s._write_atomic(os.path.join(sys.argv[2], 'data.js'), 'window.HONOR_DATA=' + s._render(out) + ';\\n')",
  ].join('\n');
  const r = spawnSync('python3', ['-B', '-c', py, SNAP, dir], {
    input: JSON.stringify({ agents: AGENTS, projects, issues: issueList, now: nowMs }),
    encoding: 'utf8',
  });
  if (r.status !== 0) throw new Error('snapshot: ' + (r.stderr || '').slice(0, 400));
}

// ---------- запуск и CDP ----------
const tmp = mkdtempSync(join(tmpdir(), 'dannye-shots-'));
let child = null;
let finished = false;

function cleanup() {
  if (child && child.exitCode === null && child.signalCode === null) child.kill('SIGKILL');
  child = null;
  try { rmSync(tmp, { recursive: true, force: true }); } catch {}
}

const watchdog = setTimeout(() => {
  if (finished) return;
  console.log('FAIL общий таймаут 4 мин');
  cleanup();
  process.exit(1);
}, TOTAL_MS);

async function launch() {
  const profile = join(tmp, 'profile');
  child = spawn(CHROME, [
    '--remote-debugging-port=0',
    '--user-data-dir=' + profile,
    '--use-angle=swiftshader',
    '--enable-unsafe-swiftshader',
    '--no-sandbox',
    '--window-size=1440,900',
    '--no-first-run',
    'about:blank',
  ], { stdio: 'ignore' });
  const portFile = join(profile, 'DevToolsActivePort');
  const end = Date.now() + 20000;
  while (!existsSync(portFile)) {
    if (Date.now() > end) throw new Error('Chrome не выдал DevToolsActivePort');
    await sleep(100);
  }
  const [port, path] = readFileSync(portFile, 'utf8').split('\n');
  const ws = new WebSocket('ws://127.0.0.1:' + port.trim() + path.trim());
  await new Promise((res, rej) => { ws.onopen = res; ws.onerror = () => rej(new Error('ws: нет соединения с Chrome')); });

  let id = 0;
  const pending = new Map();
  const listeners = [];
  ws.onmessage = (ev) => {
    const m = JSON.parse(ev.data);
    if (m.id && pending.has(m.id)) {
      const p = pending.get(m.id);
      pending.delete(m.id);
      if (m.error) p.rej(new Error(m.error.message));
      else p.res(m.result);
    } else if (m.method) for (const l of listeners) l(m);
  };
  const send = (method, params = {}, sessionId) => new Promise((res, rej) => {
    const i = ++id;
    pending.set(i, { res, rej });
    const msg = { id: i, method, params };
    if (sessionId) msg.sessionId = sessionId;
    ws.send(JSON.stringify(msg));
  });
  return { ws, send, listeners };
}

async function main() {
  const { ws, send, listeners } = await launch();
  let S = null;
  try {
    const { targetId } = await send('Target.createTarget', { url: 'about:blank' });
    const att = await send('Target.attachToTarget', { targetId, flatten: true });
    S = att.sessionId;
    await send('Page.enable', {}, S);
    await send('Runtime.enable', {}, S);
    await send('Emulation.setDeviceMetricsOverride', { width: 1440, height: 900, deviceScaleFactor: 1, mobile: false }, S);

    listeners.push((m) => {
      if (m.sessionId !== S) return;
      if (m.method === 'Runtime.exceptionThrown') {
        const d = m.params.exceptionDetails || {};
        excCount++;
        console.log('EXC  ' + ((d.exception && d.exception.description) || d.text || 'исключение').split('\n')[0]);
      } else if (m.method === 'Runtime.consoleAPICalled' && m.params.type === 'error') {
        excCount++;
        console.log('EXC  console.error: ' + m.params.args.map((a) => a.value !== undefined ? String(a.value) : (a.description || '')).join(' ').slice(0, 300));
      }
    });

    const evalp = async (expr) => {
      const r = await send('Runtime.evaluate', { expression: expr, returnByValue: true, awaitPromise: true }, S);
      if (r.exceptionDetails) throw new Error((r.exceptionDetails.exception && r.exceptionDetails.exception.description || r.exceptionDetails.text || 'eval').split('\n')[0]);
      return r.result.value;
    };
    const waitFor = async (expr, ms) => {
      const end = Date.now() + ms;
      while (Date.now() < end) {
        try { if (await evalp(expr)) return true; } catch {}
        await sleep(200);
      }
      return false;
    };
    const shot = async (name) => {
      const r = await send('Page.captureScreenshot', { format: 'png' }, S);
      writeFileSync(join(outDir, name), Buffer.from(r.data, 'base64'));
      console.log('снимок ' + join(outDir, name));
    };
    const readState = () => evalp(`(() => {
      const T = window.__tower, St = T.S, f = St.floors.find((x) => x.id === St.floor);
      const a = f ? f.agents[Math.round(St.p) - 2] : null;
      return { floor: St.floor, name: f ? f.name : null, p: St.p, person: a ? a.id : null, count: St.floors.length,
        title: (document.querySelector('.brand__demo') || {}).textContent || '' };
    })()`);

    // копии страниц
    copyFileSync(join(REPO, 'dist', 'honor-tower-3d.html'), join(tmp, 'honor-tower-3d.html'));
    copyFileSync(join(REPO, 'dist', 'lite.html'), join(tmp, 'lite.html'));

    // ---- 1. башня ----
    const now1 = Date.now();
    writeData(tmp, PROJECTS.slice(0, 3), issues(now1, false), now1);
    await send('Page.navigate', { url: pathToFileURL(join(tmp, 'honor-tower-3d.html')).href + '?manual&lite=0&q=0' }, S);
    const ready = await waitFor('window.__ready === true', READY_MS);
    check('страница готова (window.__ready)', ready);
    if (!ready) throw new Error('страница не стала готовой за 90 с');
    await evalp('(window.__tower.advance(1 / 60, 120), true)');
    await shot('1-live.png');

    // ---- 2. открываем этаж, снимок с живыми данными ----
    const fid = await evalp(`(() => { const f = window.__tower.S.floors.find((x) => !x.hall && x.agents.length >= 2); return f ? f.id : null; })()`);
    check('есть этаж проекта с людьми', !!fid);
    if (!fid) throw new Error('нет этажа проекта');
    await evalp(`(window.__tower.enter(${JSON.stringify(fid)}, 3, true), true)`);
    for (let i = 0; i < 3; i++) await evalp('(window.__tower.advance(1 / 60, 60), true)');
    const before = await readState();
    check('этаж открыт', before.floor === fid, 'открыт ' + before.floor);
    check('на остановке человек', !!before.person, 'stop p=' + before.p);

    // ---- 2b. новый снимок: 4 проекта, тот же этаж и тот же человек ----
    const now2 = Date.now();
    writeData(tmp, PROJECTS, issues(now2, true), now2);
    await evalp('(window.__tower.poll(), true)');
    const grew = await waitFor(`window.__tower.S.floors.length > ${before.count}`, 15000);
    check('этажей стало больше после опроса', grew, 'было ' + before.count);
    for (let i = 0; i < 2; i++) await evalp('(window.__tower.advance(1 / 60, 120), true)');
    const after = await readState();
    check('после опроса тот же этаж', after.floor === before.floor, 'стало ' + after.floor);
    check('после опроса тот же человек на остановке', after.person === before.person, before.person + ' -> ' + after.person);
    check('этажей выросло', after.count > before.count, before.count + ' -> ' + after.count);
    check('window.__xss не определён', (await evalp('typeof window.__xss')) === 'undefined');
    check('в DOM нет внедрённого img', (await evalp("document.querySelectorAll('img[src=\"x\"]').length")) === 0);
    check('плашка начинается с «обновлено»', after.title.startsWith('обновлено'), JSON.stringify(after.title));
    await shot('2-posle-obnovleniya.png');

    // ---- 2d. узкий экран: плашка «обновлено» не налезает на крошки ----
    await send('Emulation.setDeviceMetricsOverride', { width: 390, height: 844, deviceScaleFactor: 1, mobile: false }, S);
    await sleep(800);
    const boxes = await evalp(`(() => { const d = document.querySelector('.brand__demo'), c = document.querySelector('.crumbs'); if (!d || !c) return null; const a = d.getBoundingClientRect(), b = c.getBoundingClientRect(); return { demo: [a.left, a.top, a.right, a.bottom], crumbs: [b.left, b.top, b.right, b.bottom] }; })()`);
    check('узкий экран: есть плашка и крошки', !!boxes);
    if (boxes) {
      const [dl, dt, dr, db] = boxes.demo, [cl, ct, cr, cb] = boxes.crumbs;
      const overlap = dl < cr && dr > cl && dt < cb && db > ct;
      check('узкий экран: плашка не налезает на крошки', !overlap, JSON.stringify(boxes));
    }
    await shot('2d-posle-390.png');
    await send('Emulation.setDeviceMetricsOverride', { width: 1440, height: 900, deviceScaleFactor: 1, mobile: false }, S);

    // ---- 2c. открытый проект пропал из снимка: назад к башне ----
    const openRaw = PROJECTS.find((p) => p.name === after.name);
    const now3 = Date.now();
    const keepP = PROJECTS.filter((p) => !openRaw || p.id !== openRaw.id);
    const keepI = issues(now3, true).filter((i) => !openRaw || i.projectId !== openRaw.id);
    writeData(tmp, keepP, keepI, now3);
    await evalp('(window.__tower.poll(), true)');
    await waitFor('window.__tower.S.floor === null', 15000);
    for (let i = 0; i < 2; i++) await evalp('(window.__tower.advance(1 / 60, 120), true)');
    const back = await readState();
    check('без открытого проекта вернулись к башне', back.floor === null, 'floor=' + back.floor);

    // ---- 3. лёгкая версия, данные старше 10 минут ----
    const now4 = Date.now() - 25 * 60 * 1000;
    writeData(tmp, PROJECTS, issues(now4, true), now4);
    await send('Page.navigate', { url: pathToFileURL(join(tmp, 'lite.html')).href }, S);
    const stale = await waitFor(`(document.getElementById('stamp') || {}).textContent?.includes('данные устарели')`, 15000);
    check('lite: текст «данные устарели»', stale);
    check('lite: window.__xss не определён', (await evalp('typeof window.__xss')) === 'undefined');
    check('lite: кнопок data-d нет', (await evalp("document.querySelectorAll('[data-d]').length")) === 0);
    await sleep(300);
    await shot('3-lite-ustarelo.png');

    // ---- 4-5. лёгкая версия: 1024 и 390, подпись статуса не налезает на имя ----
    const gapCheck = async (label) => {
      const rows = await evalp(`${LITE_GAP}`);
      const bad = rows.filter((x) => x.right > x.roleLeft - 6);
      check(label + ': подпись статуса слева от имени (зазор ≥ 6px)', rows.length > 0 && bad.length === 0, JSON.stringify(bad.length ? bad : rows.slice(0, 3)));
    };
    await send('Emulation.setDeviceMetricsOverride', { width: 1024, height: 768, deviceScaleFactor: 1, mobile: false }, S);
    await sleep(400);
    await gapCheck('lite 1024');
    await shot('4-lite-1024.png');
    await send('Emulation.setDeviceMetricsOverride', { width: 390, height: 844, deviceScaleFactor: 1, mobile: false }, S);
    await sleep(400);
    await gapCheck('lite 390');
    check('lite 390: нет горизонтальной прокрутки (scrollWidth <= innerWidth)', (await evalp('document.documentElement.scrollWidth <= window.innerWidth')) === true, String(await evalp('document.documentElement.scrollWidth + " / " + window.innerWidth')));
    await shot('5-lite-390.png');
  } finally {
    try { ws.close(); } catch {}
  }
}

try {
  await main();
} catch (e) {
  fails++;
  console.log('FAIL ' + (e && e.message ? e.message : String(e)));
} finally {
  finished = true;
  clearTimeout(watchdog);
  cleanup();
}
if (excCount) console.log('исключений страницы: ' + excCount);
console.log(fails || excCount ? 'ИТОГ: есть проблемы (FAIL ' + fails + ', исключений ' + excCount + ')' : 'ИТОГ: все проверки OK');
process.exit(fails || excCount ? 1 : 0);
