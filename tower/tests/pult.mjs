// Проверка пульта в настоящем браузере по CDP на ложном Paperclip: вход, вопрос, ответ, задача, этаж, нет связи.
// Запуск: node tests/pult.mjs [папка-для-кадров]   (нужен dist/; рендер программный; в сеть не ходит)
import { mkdtempSync, mkdirSync, writeFileSync, readFileSync, existsSync, rmSync } from 'node:fs';
import { join, dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { spawn } from 'node:child_process';

// путь к headless Chromium: переменная CHROME, иначе chrome-headless-shell из PATH
const CHROME = process.env.CHROME || 'chrome-headless-shell';
const REPO = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const out = process.argv[2];
if (out) mkdirSync(out, { recursive: true });
let fails = 0, exc = 0;
const check = (name, ok, extra = '') => { if (ok) console.log('OK   ' + name); else { fails++; console.log('FAIL ' + name + (extra ? ': ' + extra : '')); } };
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
mkdirSync('/dev/shm/pult', { recursive: true });
const tmp = mkdtempSync('/dev/shm/pult/b-');
let chrome = null, stand = null;
const cleanup = () => { chrome?.kill('SIGKILL'); stand?.kill('SIGKILL'); try { rmSync(tmp, { recursive: true, force: true }); } catch {} };
setTimeout(() => { console.log('FAIL общий таймаут 8 мин'); cleanup(); process.exit(1); }, 8 * 60 * 1000);

async function main() {
  mkdirSync(join(tmp, 'stand'));
  stand = spawn('python3', ['-B', join(REPO, 'tests/fake_paperclip.py'), join(tmp, 'stand')], { stdio: ['pipe', 'pipe', 'ignore'] });
  const lines = [], waiting = [];
  let buf = '';
  stand.stdout.on('data', (d) => { buf += d; let i; while ((i = buf.indexOf('\n')) >= 0) { const l = JSON.parse(buf.slice(0, i)); buf = buf.slice(i + 1); waiting.length ? waiting.shift()(l) : lines.push(l); } });
  const line = () => new Promise((r) => (lines.length ? r(lines.shift()) : waiting.push(r)));
  const tell = async (cmd) => { stand.stdin.write(cmd + '\n'); return line(); };
  const info = await line();
  const writes = async () => (await tell('dump')).log;

  const profile = join(tmp, 'profile');
  chrome = spawn(CHROME, ['--remote-debugging-port=0', '--user-data-dir=' + profile, '--use-angle=swiftshader', '--enable-unsafe-swiftshader', '--no-sandbox', '--window-size=1366,800', '--no-first-run', 'about:blank'], { stdio: 'ignore' });
  const pf = join(profile, 'DevToolsActivePort'), end = Date.now() + 20000;
  while (!existsSync(pf)) { if (Date.now() > end) throw new Error('Chrome не запустился'); await sleep(100); }
  await sleep(200);
  const [port, path] = readFileSync(pf, 'utf8').split('\n');
  const ws = new WebSocket('ws://127.0.0.1:' + port.trim() + path.trim());
  await new Promise((res, rej) => { ws.onopen = res; ws.onerror = () => rej(new Error('нет соединения с Chrome')); });
  let id = 0, S = null; const pend = new Map(); let offline = false;
  ws.onmessage = (ev) => {
    const m = JSON.parse(ev.data);
    if (m.id && pend.has(m.id)) { const p = pend.get(m.id); pend.delete(m.id); m.error ? p.rej(new Error(m.error.message)) : p.res(m.result); return; }
    if (m.method === 'Runtime.exceptionThrown') { exc++; console.log('EXC  ' + (m.params.exceptionDetails.exception?.description || m.params.exceptionDetails.text).split('\n')[0]); }
    else if (m.method === 'Runtime.consoleAPICalled' && m.params.type === 'error') { exc++; console.log('EXC  console.error: ' + m.params.args.map((a) => a.value ?? a.description ?? '').join(' ').slice(0, 300)); }
    else if (m.method === 'Log.entryAdded' && m.params.entry.level === 'error' && !offline) { exc++; console.log('EXC  ' + m.params.entry.text.slice(0, 300)); }
  };
  const send = (method, params = {}, sessionId) => new Promise((res, rej) => { const i = ++id; pend.set(i, { res, rej }); ws.send(JSON.stringify({ id: i, method, params, sessionId })); });
  const { targetId } = await send('Target.createTarget', { url: 'about:blank' });
  S = (await send('Target.attachToTarget', { targetId, flatten: true })).sessionId;
  for (const d of ['Page', 'Runtime', 'Log']) await send(d + '.enable', {}, S);
  const size = (width, height, mobile = false) => send('Emulation.setDeviceMetricsOverride', { width, height, deviceScaleFactor: 1, mobile }, S);
  const js = async (expression) => { const r = await send('Runtime.evaluate', { expression, returnByValue: true, awaitPromise: true }, S); if (r.exceptionDetails) throw new Error(r.exceptionDetails.exception?.description || r.exceptionDetails.text); return r.result.value; };
  const until = async (name, expression, ms = 60000) => { const e = Date.now() + ms; for (;;) { let v = false; try { v = await js(expression); } catch { /* страница ещё грузится */ } if (v) return true; if (Date.now() > e) { check(name, false, 'не дождались'); return false; } await sleep(250); } };
  const shot = async (name) => { if (!out) return; await sleep(1500); const r = await send('Page.captureScreenshot', { format: 'png' }, S); writeFileSync(join(out, name + '.png'), Buffer.from(r.data, 'base64')); };
  const click = (sel, text = '') => js(`(() => { const b = [...document.querySelectorAll(${JSON.stringify(sel)})].find((x) => x.textContent.includes(${JSON.stringify(text)}) && x.getClientRects().length); if (!b) return false; b.click(); return true; })()`);
  const type = (sel, value) => js(`(() => { const t = [...document.querySelectorAll(${JSON.stringify(sel)})].find((x) => x.getClientRects().length); if (!t) return false; t.focus(); t.value = ${JSON.stringify(value)}; t.dispatchEvent(new Event('input', { bubbles: true })); t.dispatchEvent(new Event('change', { bubbles: true })); return true; })()`);
  const noPaperclip = async (where) => check(`нет слова Paperclip: ${where}`, !(await js('/paperclip/i.test(document.documentElement.innerText)')));

  await size(1366, 800);
  await send('Page.navigate', { url: info.link }, S);
  await until('вход и главный экран', 'window.__ready === true && document.querySelectorAll(".p-qrow").length === 3');
  check('задачи из вопросов ниже не повторяются', await js('document.querySelectorAll("#phero .p-task").length === 2 && ![...document.querySelectorAll("#phero .p-task b")].some((t) => [...document.querySelectorAll(".p-qrow b")].some((q) => q.textContent === t.textContent))'));
  check('плашка про скорость внизу и короткая', await js('(() => { const h = document.querySelector(".hint"); if (h.hidden) return true; const r = h.getBoundingClientRect(); return r.top > innerHeight - 80 && r.height < 70; })()'));
  check('счётчик вопросов во вкладке', await js('document.title.startsWith("(3)")'));
  check('демо не показано', await js('!/вымышлен|устарели/i.test(document.body.innerText)'));
  await noPaperclip('главный');
  await shot('1-glavnyi');

  // набранный текст и фокус переживают обновление
  await type('#phero textarea', 'Черновик, который нельзя потерять');
  await js('window.__node = document.querySelector("#phero textarea"), window.__tower = 1');
  await sleep(11000);
  check('черновик и фокус после обновления', await js('document.activeElement === window.__node && window.__node.value === "Черновик, который нельзя потерять"'));
  await type('#phero textarea', '');

  await click('.p-qrow', 'Какую кампанию');
  check('окно вопроса с полным текстом', await js('document.querySelector("#pdlg[open] .p-prompt")?.textContent.includes("запуск сдвинется на неделю")'));
  check('файлы вопроса', await js('[...document.querySelectorAll("#pdlg .p-files a")].map((a) => a.textContent).join() === "план-января.pdf,макет.docx"'));
  await shot('2-vopros');
  check('нажата кнопка варианта', await click('#pdlg .p-opt', 'Семейные выходные'));
  await until('вопрос исчез из списка', 'document.querySelectorAll(".p-qrow").length === 2 && !document.querySelector("#pdlg[open]")');
  check('ответ дошёл один раз', (await writes()).filter((w) => w[1].endsWith('/in-1/respond')).length === 1);

  await click('.p-qrow', 'Дайджест');
  await js('(() => { const q = document.querySelectorAll("#pdlg .p-q"); q[0].querySelector("[data-v=yes]").click(); q[1].querySelector("[data-v=no]").click(); q[2].querySelector("[data-v=own]").click(); })()');
  await type('#pdlg textarea', 'сначала позвонить');
  await sleep(6000);
  check('выбор и текст в дайджесте держатся', await js('document.querySelector("#pdlg textarea:not([hidden])")?.value === "сначала позвонить" && document.querySelectorAll("#pdlg [aria-pressed=true]").length === 3'));
  await shot('3-daidzhest');
  await click('#pdlg .p-btn--go', 'Отправить ответы');
  await until('дайджест отвечен', 'document.querySelectorAll(".p-qrow").length === 1');
  check('комментарий по пунктам', (await writes()).some((w) => w[1].endsWith('/is-d/comments') && w[2].body.startsWith('1 да, 2 нет, 3: сначала позвонить')));

  // постановка задачи
  await type('#phero textarea', 'Нарисовать вывеску для пекарни');
  await js('(() => { const s = document.querySelectorAll("#phero select"); s[0].value = [...s[0].options].find((o) => o.text === "Дизайнер").value; s[0].dispatchEvent(new Event("change")); s[1].value = [...s[1].options].find((o) => o.text === "Тёплый колос").value; s[1].dispatchEvent(new Event("change")); })()');
  await shot('4-postanovka');
  await js('(() => { const b = document.querySelector("#phero .p-new button[type=submit]"); b.click(); b.click(); })()');
  await until('задача в списке', '[...document.querySelectorAll("#phero .p-task")].some((b) => b.textContent.includes("Нарисовать вывеску"))');
  check('одна задача от двойного клика', (await writes()).filter((w) => w[0] === 'POST' && /companies\/[^/]+\/issues$/.test(w[1])).length === 1);

  // увидеть её на этаже
  const floor = await js('(() => { const m = [...document.querySelectorAll(".mark")].find((x) => x.getAttribute("aria-label").includes("Тёплый колос")); m.click(); return m.dataset.floor; })()');
  await sleep(600);
  await js(`document.querySelector('.mark[data-floor="${floor}"]').click()`);
  await until('этаж открыт', 'document.querySelector("#app").dataset.phase === "model" && [...document.querySelectorAll(".ptag")].some((p) => p.textContent.includes("Дизайнер"))', 120000);
  await shot('5-etazh');
  await click('.ptag', 'Дизайнер');
  await until('карточка дизайнера с задачей', 'document.querySelector("#app").dataset.phase === "walk" && document.querySelector("#pcard .p-name")?.textContent === "Дизайнер" && document.querySelector("#pcard").textContent.includes("Нарисовать вывеску")', 120000);
  await type('#pcard textarea', 'Текст в карточке человека');
  await sleep(7000);
  check('карточка не сбрасывается', await js('document.querySelector("#pcard textarea").value === "Текст в карточке человека" && document.activeElement === document.querySelector("#pcard textarea")'));
  await shot('6-chelovek');
  await tell('staff');
  await until('на этаже новый человек', '[...document.querySelectorAll(".ptag")].some((p) => p.textContent.includes("Стратег"))', 30000);
  await sleep(4000);
  check('смена состава этажа не сбивает карточку и курсор', await js('document.querySelector("#pcard .p-name")?.textContent === "Дизайнер" && document.querySelector("#pcard textarea").value === "Текст в карточке человека" && document.activeElement === document.querySelector("#pcard textarea")'),
    await js('JSON.stringify([document.querySelector("#pcard .p-name")?.textContent, document.querySelector("#pcard textarea")?.value, document.activeElement?.tagName])'));

  // окно задачи
  await js('document.querySelector("#pcard .crumb-back"); document.querySelector("#crumbs .crumb-back").click()');
  await until('вернулись к башне', 'document.querySelector("#app").dataset.phase === "hero"', 120000);
  await tell('xss');
  await until('новое название в списке', '[...document.querySelectorAll("#phero .p-task")].some((b) => b.textContent.includes("<img"))');
  await click('#phero .p-task', '<img');
  await until('ход работы', 'document.querySelectorAll("#pdlg .p-comment").length === 2');
  check('XSS остался текстом', await js('!window.__xss && !document.querySelector("#pdlg img, #phero img") && !document.querySelector("#pdlg a[href^=javascript], #pdlg a[href^=\'http:\']")'));
  check('https-ссылка с пометкой адреса', await js('document.querySelector("#pdlg a[href^=\'https://example.org\']")?.nextSibling.textContent === " (example.org)"'));
  await shot('7-zadacha');
  await type('#pdlg textarea', 'Сделайте светлее');
  await click('#pdlg .p-btn', 'Вернуть с замечанием');
  await until('замечание отправлено', 'document.querySelectorAll("#pdlg .p-comment").length === 3');
  // файл из окна задачи: выбираем через настоящее поле файла
  writeFileSync(join(tmp, 'kadr.txt'), 'файл из окна задачи');
  const root = (await send('DOM.getDocument', { depth: -1 }, S)).root.nodeId;
  const field = (await send('DOM.querySelector', { nodeId: root, selector: '#pdlg input[type=file]' }, S)).nodeId;
  await send('DOM.setFileInputFiles', { files: [join(tmp, 'kadr.txt')], nodeId: field }, S);
  await until('файл выбран', 'document.querySelector("#pdlg").textContent.includes("kadr.txt")', 10000);
  await click('#pdlg .p-btn', 'Отправить');
  await until('файл приложен к задаче', '[...document.querySelectorAll("#pdlg .p-files a")].some((a) => a.textContent === "kadr.txt") && document.querySelectorAll("#pdlg .p-comment").length === 4', 30000);
  check('файл дошёл', (await writes()).some((w) => w[1].endsWith('/is-w/attachments')));
  await click('.p-close');

  // приёмка
  await tell('review');
  await until('вопрос приёмки', '[...document.querySelectorAll(".p-qrow")].some((b) => b.textContent.includes("Принять работу?"))', 20000);
  await click('.p-qrow', 'Принять работу?');
  check('приёмка: две кнопки и что сделано', await js('(() => { const t = document.querySelector("#pdlg").textContent; return t.includes("Что сделано") && ["Принять", "Вернуть"].every((n) => [...document.querySelectorAll("#pdlg .p-btn")].some((b) => b.textContent === n)); })()'));
  await shot('12-priemka');
  await click('#pdlg .p-btn', 'Принять');
  await until('принято', '!document.querySelector("#pdlg[open]")', 20000);
  check('приёмка ушла статусом done', (await writes()).some((w) => w[0] === 'PATCH' && w[1].endsWith('/is-r') && w[2].status === 'done'));

  // клавиатура: Enter на строке вопроса открывает окно, Esc закрывает, башня не уезжает
  await js('document.querySelector(".p-qrow").focus()');
  await send('Input.dispatchKeyEvent', { type: 'keyDown', key: 'Enter', code: 'Enter', windowsVirtualKeyCode: 13, text: '\r' }, S);
  await send('Input.dispatchKeyEvent', { type: 'keyUp', key: 'Enter', code: 'Enter', windowsVirtualKeyCode: 13 }, S);
  await until('Enter открыл вопрос', '!!document.querySelector("#pdlg[open] .p-ask")', 10000);
  await send('Input.dispatchKeyEvent', { type: 'keyDown', key: 'Escape', code: 'Escape', windowsVirtualKeyCode: 27 }, S);
  await send('Input.dispatchKeyEvent', { type: 'keyUp', key: 'Escape', code: 'Escape', windowsVirtualKeyCode: 27 }, S);
  await until('Esc закрыл', '!document.querySelector("#pdlg[open]") && document.querySelector("#app").dataset.mode === "hero"', 10000);

  await size(1024, 700);
  await sleep(1500);
  check('1024: список и поле на экране', await js('(() => { const r = document.querySelector("#phero textarea").getBoundingClientRect(); return r.width > 250 && r.right < 1024 && r.bottom < 700 && document.documentElement.scrollWidth <= 1024; })()'));
  await shot('8-1024');
  await size(390, 800, true);
  await sleep(1500);
  check('телефон: без прокрутки вбок', await js('(() => { const h = document.querySelector(".hero"); return h.scrollWidth <= h.clientWidth + 1 && h.getBoundingClientRect().right <= 390; })()'));
  await shot('9-telefon');
  await click('.p-qrow');
  await shot('10-telefon-vopros');
  await click('.p-close');

  // лёгкая версия: те же вопросы, ответы, задачи и окно задачи
  await size(1024, 768);
  await tell('again');
  await send('Page.navigate', { url: info.url + '/lite.html' }, S);
  await until('lite: пульт', '!document.querySelector("body > .wrap")?.getClientRects().length && document.querySelectorAll(".p-qrow").length >= 2', 30000);
  await noPaperclip('lite');
  check('lite: нет пустой панели этажа, список во всю ширину', await js('!document.querySelector("#pcard").getClientRects().length && document.querySelector("#phero").getBoundingClientRect().width > 600'));
  await shot('13-lite');
  await click('.p-qrow', 'Какую кампанию');
  await shot('14-lite-vopros');
  await click('#pdlg .p-opt', 'Завтраки в офисы');
  await until('lite: ответ отправлен', '!document.querySelector("#pdlg[open]") && ![...document.querySelectorAll(".p-qrow")].some((b) => b.textContent.includes("Какую кампанию"))', 20000);
  await type('.hero textarea', 'Задача из лёгкой версии');
  await click('.hero .p-new button[type=submit]');
  await until('lite: задача в списке', '[...document.querySelectorAll(".p-task")].some((b) => b.textContent.includes("Задача из лёгкой версии"))', 20000);
  await click('.p-task', 'Задача из лёгкой версии');
  await until('lite: окно задачи', 'document.querySelector("#pdlg[open] h3")?.textContent === "Задача из лёгкой версии"', 20000);
  await shot('15-lite-zadacha');
  await click('.p-close');

  await size(1366, 800);
  await send('Page.navigate', { url: info.url + '/' }, S);
  await until('снова башня', 'window.__ready === true && !!document.querySelector("#phero textarea")');
  await type('#phero textarea', 'Не потерять без связи');
  offline = true;
  await tell('down');
  await until('плашка нет связи', '!document.querySelector("#pbar").hidden && document.querySelector("#pbar").textContent.includes("Нет связи")', 20000);
  await click('#phero .p-new button[type=submit]');
  await until('сообщение о неотправке', 'document.querySelector("#phero .p-new .p-msg").textContent.length > 10', 20000);
  check('ввод цел без связи', await js('document.querySelector("#phero textarea").value === "Не потерять без связи"'));
  await shot('11-net-svyazi');
  await tell('up');
  await until('связь вернулась', 'document.querySelector("#pbar").hidden', 20000);
  offline = false;
  check('нет исключений и ошибок страницы', exc === 0, String(exc));
}
main().catch((e) => { fails++; console.log('FAIL ' + e.message.split('\n')[0]); }).finally(() => { cleanup(); console.log(fails ? `ПРОВАЛОВ: ${fails}` : 'ВСЁ OK'); process.exit(fails ? 1 : 0); });
