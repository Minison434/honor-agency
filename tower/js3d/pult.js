// Пульт: вопросы, задачи и постановка задач прямо в башне. Работает, только когда страницу отдаёт сервер пульта
// (его data.js ставит window.HONOR_PULT). Без сервера ничего не делает.
// Всё, что пришло от агентов и клиентов, вставляется только как текст (textContent); разметка разбирается строго.
const POLL = 5000;
const STATUS = { backlog: 'отложена', todo: 'ждёт очереди', in_progress: 'в работе', in_review: 'на проверке', blocked: 'заблокирована', done: 'сделана', cancelled: 'отменена' };
const PRIO = { critical: 'горит', high: 'срочно', medium: 'обычная', low: 'не срочно' };

let host = null, state = null, csrf = '', online = true, floorCtx = null, seenAsks = null, okAt = '';
const drafts = new Map(); // ключ -> черновик владельца: переживает любые обновления
const views = new Map(); // ключ -> готовый узел: пока содержимое то же, узел не пересоздаётся
const keys = new Map(); // тело запроса -> ключ повтора
const flash = new Map(); // вопрос -> сообщение под ним

export const pultOn = () => !!window.HONOR_PULT;


/* ---------- DOM ---------- */
function el(tag, attrs, ...kids) {
  const e = document.createElement(tag);
  for (const k in attrs || {}) {
    const v = attrs[k];
    if (v === false || v === null || v === undefined) continue;
    if (k.startsWith('on')) e.addEventListener(k.slice(2), v);
    else if (k === 'class') e.className = v;
    else e.setAttribute(k, v === true ? '' : v);
  }
  for (const c of kids.flat()) if (c !== null && c !== undefined && c !== false) e.append(c);
  return e;
}
// Ставит узлы в нужном порядке, не трогая те, что уже на месте: набранный текст и курсор не слетают.
function place(box, nodes) {
  for (const n of [...box.childNodes]) if (!nodes.includes(n)) n.remove();
  nodes.forEach((n, i) => { if (box.childNodes[i] !== n) box.insertBefore(n, box.childNodes[i] || null); });
}
function keyed(key, sig, make) {
  const hit = views.get(key);
  if (hit && hit.sig === sig) return hit.node;
  const node = make();
  views.set(key, { sig, node });
  return node;
}
// Курсор переживает обновление. Башня при смене состава этажа на кадр переключает остановку на соседа: узел с курсором
// на это время уходит со страницы. Запоминаем его и возвращаем курсор, когда он снова на месте.
let held = null;
function hold() {
  const a = document.activeElement;
  if (a && a !== document.body && a.closest('#phero, #pcard, #pdlg')) held = a;
}
function unhold() {
  if (!held) return;
  if (document.activeElement === document.body) { if (held.isConnected) held.focus({ preventScroll: true }); }
  else if (document.activeElement !== held) held = null; // владелец сам перешёл в другое место
}
function draft(key, init) { if (!drafts.has(key)) drafts.set(key, init()); return drafts.get(key); }

/* ---------- безопасная разметка: заголовки, списки, цитаты, жирный, ссылки только https ---------- */
function inline(parent, s) {
  const re = /\*\*([^*]+)\*\*|\[([^\]\n]*)\]\((https:\/\/[^\s)]+)\)|(https:\/\/[^\s<>()"']+)/g;
  let at = 0, m;
  while ((m = re.exec(s))) {
    parent.append(s.slice(at, m.index));
    at = re.lastIndex;
    if (m[1]) { parent.append(el('strong', null, m[1])); continue; }
    let url = null;
    try { url = new URL(m[3] || m[4]); } catch { /* не адрес */ }
    if (!url || url.protocol !== 'https:') { parent.append(m[0]); continue; }
    const text = m[2] || m[4];
    parent.append(el('a', { href: url.href, target: '_blank', rel: 'noopener noreferrer' }, text), el('span', { class: 'p-host' }, ` (${url.host})`));
  }
  parent.append(s.slice(at));
}
export function md(text) {
  const box = el('div', { class: 'p-md' });
  let list = null, para = null, quote = null;
  for (const raw of String(text || '').split('\n')) {
    const line = raw.trimEnd();
    let m;
    if (!line.trim()) { list = para = quote = null; continue; }
    if ((m = line.match(/^#{1,6}\s+(.*)$/))) { list = para = quote = null; const h = el('h4'); inline(h, m[1]); box.append(h); continue; }
    if ((m = line.match(/^\s*(?:([-*•])|(\d{1,3})[.)])\s+(.*)$/))) {
      const tag = m[2] ? 'OL' : 'UL';
      para = quote = null;
      if (!list || list.tagName !== tag) { list = el(tag.toLowerCase(), m[2] ? { start: m[2] } : null); box.append(list); }
      const li = el('li'); inline(li, m[3]); list.append(li); continue;
    }
    if ((m = line.match(/^>\s?(.*)$/))) {
      list = para = null;
      if (!quote) { quote = el('blockquote'); box.append(quote); } else quote.append(el('br'));
      inline(quote, m[1]); continue;
    }
    list = quote = null;
    if (!para) { para = el('p'); box.append(para); } else para.append(el('br'));
    inline(para, line);
  }
  return box;
}

/* ---------- связь ---------- */
async function call(url, opts = {}) {
  const stop = new AbortController(), t = setTimeout(() => stop.abort(), 30000);
  try {
    const r = await fetch(url, { ...opts, signal: stop.signal, headers: { ...(opts.headers || {}), ...(opts.method ? { 'X-Pult-CSRF': csrf } : {}) } });
    const body = await r.json().catch(() => ({}));
    return { status: r.status, body };
  } catch {
    return { status: 0, body: { error: 'net', message: 'Нет связи с пультом. Ваш текст на месте, нажмите ещё раз: второй раз не отправится.' } };
  } finally { clearTimeout(t); }
}
const newKey = () => Array.from(crypto.getRandomValues(new Uint8Array(16)), (b) => b.toString(16).padStart(2, '0')).join('');
// Ключ повтора держится, пока тело запроса то же: повторное нажатие после обрыва не даст второго ответа или задачи.
async function send(name, body) {
  const sig = name + JSON.stringify(body);
  if (!keys.has(sig)) keys.set(sig, newKey());
  const r = await call('/api/' + name, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ ...body, key: keys.get(sig) }) });
  if (r.status === 200) keys.delete(sig);
  if (r.status === 409) keys.delete(sig);
  return r;
}
const why = (r) => r.body.message || 'Не получилось. Попробуйте ещё раз.';

let timer = 0, busy = false;
async function refresh() {
  clearTimeout(timer);
  if (busy) { timer = setTimeout(refresh, 500); return; }
  busy = true;
  try {
    const r = await call('/api/state');
    if (r.status === 200 && r.body.pult) {
      online = true; state = r.body; csrf = state.csrf;
      okAt = new Date().toLocaleTimeString('ru-RU', { hour: '2-digit', minute: '2-digit' });
      banner('');
      hold();
      host.apply(state.tower);
      notify();
      render();
      unhold();
    } else {
      online = false;
      banner(r.status === 401 ? 'Вход истёк. Откройте новую ссылку входа из файла на рабочем столе.'
        : `Нет связи с агентством.${okAt ? ` Показано то, что было в ${okAt}.` : ''} Ваш текст не пропадёт, пробую снова.`);
    }
  } catch (e) {
    console.error(e);
  } finally { busy = false; timer = setTimeout(refresh, POLL); }
}

function banner(text) {
  const b = document.getElementById('pbar');
  if (b.textContent !== text) b.textContent = text;
  b.hidden = !text;
}

/* ---------- новый вопрос: счётчик во вкладке и звук по желанию ---------- */
const soundOn = () => { try { return localStorage.getItem('pult-sound') === '1'; } catch { return false; } };
function beep() {
  try {
    const ac = new AudioContext(), o = ac.createOscillator(), g = ac.createGain();
    o.frequency.value = 880; g.gain.value = 0.08; o.connect(g).connect(ac.destination); o.start(); o.stop(ac.currentTime + 0.25);
    o.onended = () => ac.close();
  } catch { /* браузер не дал играть звук */ }
}
const openAsks = () => (state ? state.asks.filter((a) => !a.sent) : []);
function notify() {
  const now = openAsks().map((a) => a.id + a.version), n = now.length;
  document.title = (n ? `(${n}) ` : '') + 'Honor Agency. Башня';
  if (seenAsks && now.some((x) => !seenAsks.has(x))) {
    if (soundOn()) beep();
    host.say('Новый вопрос к вам');
  }
  seenAsks = new Set(now);
}

/* ---------- вопрос ---------- */
const fileLinks = (files, issue) => (files.length ? el('ul', { class: 'p-files' }, files.map((f) => el('li', null,
  el('a', { href: `/api/file/${f.id}?issue=${issue}`, target: '_blank', rel: 'noopener' }, f.name),
  el('span', null, `${f.size ? ` ${Math.max(1, Math.round(f.size / 1024))} КБ` : ''}${f.show ? ' · откроется' : ' · скачается'}`)))) : null);

function askView(ask, ctx) {
  const sig = JSON.stringify([ask.version, ask.sent, ask.files.map((f) => f.id), ask.who, ask.projectName, flash.get(ask.id) || '']);
  return keyed(`ask:${ctx}:${ask.id}`, sig, () => buildAsk(ask));
}
function buildAsk(ask) {
  const d = draft(`ask:${ask.id}`, () => ({ pick: {}, text: {}, version: ask.version }));
  if (d.version !== ask.version) { d.pick = {}; d.version = ask.version; } // вопрос другой: выбор заново, набранный текст остаётся
  const msg = el('p', { class: 'p-msg', role: 'status' }, flash.get(ask.id) || '');
  const root = el('article', { class: 'p-ask', 'data-ask': ask.id },
    el('h3', null, ask.title),
    el('p', { class: 'p-meta' }, `${ask.who} · ${ask.projectName} · ${ask.since}`),
    ask.intro ? md(ask.intro) : null, fileLinks(ask.files, ask.issue));
  if (ask.sent) { root.append(el('p', { class: 'p-note' }, 'Ваш ответ отправлен комментарием. Ждём, пока агент закроет вопрос.')); return root; }

  const submit = async (payload) => {
    if (root.dataset.busy) return;
    root.dataset.busy = '1';
    root.querySelectorAll('button').forEach((b) => { b.disabled = true; });
    msg.textContent = 'Отправляю…';
    const r = await send('answer', { ask: ask.id, issue: ask.issue, version: ask.version, ...payload });
    delete root.dataset.busy;
    root.querySelectorAll('button').forEach((b) => { b.disabled = false; });
    if (r.status === 200) {
      drafts.delete(`ask:${ask.id}`); flash.delete(ask.id);
      msg.textContent = 'Ответ отправлен.';
      root.querySelectorAll('button, textarea').forEach((b) => { b.disabled = true; });
      host.say('Ответ отправлен');
      toast('Ответ отправлен.');
      if (dlg.open && dlgKind === 'ask:' + ask.id) dlg.close();
    } else {
      msg.textContent = why(r);
      if (r.status === 409) { flash.set(ask.id, why(r)); toast(why(r)); }
    }
    refresh();
  };
  const area = (k, label, hidden) => {
    const t = el('textarea', { rows: 3, 'aria-label': label, placeholder: label, oninput: () => { d.text[k] = t.value; }, hidden });
    t.value = d.text[k] || '';
    return t;
  };
  const primary = (label, fn) => el('button', { type: 'button', class: 'p-btn p-btn--go', onclick: fn }, label);
  const sendAll = (...kids) => el('div', { class: 'p-send' }, kids); // при длинном вопросе кнопка отправки всегда под рукой
  // кнопка выбора: одна из группы (или несколько), состояние видно и с клавиатуры
  const choice = (label, on, fn, note) => el('button', { type: 'button', class: 'p-btn p-opt', 'aria-pressed': String(on), onclick: fn }, el('span', null, label), note || null);

  if (ask.type === 'questions') {
    const one = ask.questions.length === 1 && !ask.questions[0].multi;
    const collect = () => ask.questions.map((q) => {
      const ids = (d.pick[q.id] || []).filter((x) => x !== '_own');
      const own = (d.pick[q.id] || []).includes('_own') || !q.options.length || q.options.some((o) => o.free && ids.includes(o.id));
      const other = own ? (d.text[q.id] || '').trim() : '';
      return ids.length || other ? { questionId: q.id, optionIds: ids, ...(other ? { otherText: other } : {}) } : null;
    }).filter(Boolean);
    const go = () => submit({ answers: collect() });
    let needSend = false;
    ask.questions.forEach((q, n) => {
      const picked = () => d.pick[q.id] || [];
      const free = q.options.some((o) => o.free);
      const box = el('div', { class: 'p-opts', role: 'group' });
      const own = q.allowOther || free || !q.options.length
        ? area(q.id, 'Ваш ответ своими словами', q.options.length && !picked().includes('_own') && !q.options.some((o) => o.free && picked().includes(o.id))) : null;
      const sendOwn = own && one ? primary('Отправить свой ответ', go) : null;
      const paint = () => {
        [...box.children].forEach((b) => b.setAttribute('aria-pressed', String(picked().includes(b.dataset.id))));
        if (own) own.hidden = !!q.options.length && !picked().includes('_own') && !q.options.some((o) => o.free && picked().includes(o.id));
        if (sendOwn) sendOwn.hidden = own.hidden;
      };
      const tap = (id, isFree) => {
        const cur = picked();
        if (q.multi) d.pick[q.id] = cur.includes(id) ? cur.filter((x) => x !== id) : [...cur, id];
        else d.pick[q.id] = [id];
        paint();
        if (id === '_own' || isFree) own.focus();
        else if (one) go(); // один вопрос: ответ одним нажатием
      };
      for (const o of q.options) {
        const b = choice(o.label, picked().includes(o.id), () => tap(o.id, o.free), o.recommended ? el('i', null, 'советуем') : null);
        b.dataset.id = o.id;
        if (o.help) b.append(el('small', null, o.help));
        box.append(b);
      }
      if (q.allowOther && q.options.length) { const b = choice('Своё', picked().includes('_own'), () => tap('_own', false)); b.dataset.id = '_own'; box.append(b); }
      root.append(el('div', { class: 'p-q' },
        el('div', { class: 'p-prompt' }, ask.questions.length > 1 ? el('b', null, `${n + 1}.`) : null, md(q.prompt)),
        q.help ? el('p', { class: 'p-help' }, q.help) : null,
        q.multi ? el('p', { class: 'p-help' }, 'Можно выбрать несколько.') : null,
        box, own));
      if (sendOwn) { sendOwn.hidden = own.hidden; root.append(sendOwn); }
      if (!one) needSend = true;
    });
    if (needSend) root.append(sendAll(primary('Отправить ответы', go)));
  } else if (ask.type === 'confirm') {
    root.append(el('div', { class: 'p-prompt' }, md(ask.text)), area('reason', 'Пояснение, если «нет» (не обязательно)'),
      el('div', { class: 'p-opts' },
        el('button', { type: 'button', class: 'p-btn p-btn--go', onclick: () => submit({ decision: 'accept' }) }, ask.yes),
        el('button', { type: 'button', class: 'p-btn', onclick: () => submit({ decision: 'reject', text: (d.text.reason || '').trim() }) }, ask.no)));
  } else if (ask.type === 'digest') {
    const one = ask.items.length === 1;
    const go = () => {
      const items = {};
      for (const it of ask.items) if (d.pick[it.n]) items[it.n] = { choice: d.pick[it.n], text: d.pick[it.n] === 'own' ? (d.text[it.n] || '').trim() : '' };
      submit({ items });
    };
    const left = el('p', { class: 'p-help' });
    const count = () => { const need = ask.items.filter((i) => i.yesno); left.textContent = `Выбрано ${need.filter((i) => d.pick[i.n]).length} из ${need.length}.`; };
    for (const it of ask.items) {
      const box = el('div', { class: 'p-opts p-opts--row', role: 'group', 'aria-label': `Пункт ${it.n}` });
      const own = area(it.n, `Свой ответ на пункт ${it.n}`, d.pick[it.n] !== 'own');
      const sendOwn = one ? primary('Отправить свой ответ', go) : null;
      for (const [v, label] of it.yesno ? [['yes', 'Да'], ['no', 'Нет'], ['own', 'Своё']] : [['own', 'Своё']]) {
        const b = choice(label, d.pick[it.n] === v, () => {
          d.pick[it.n] = v;
          [...box.children].forEach((x) => x.setAttribute('aria-pressed', String(x.dataset.v === v)));
          own.hidden = v !== 'own';
          if (sendOwn) sendOwn.hidden = v !== 'own';
          count();
          if (v === 'own') own.focus(); else if (one) go();
        });
        b.dataset.v = v;
        box.append(b);
      }
      root.append(el('div', { class: 'p-q' }, el('div', { class: 'p-prompt' }, el('b', null, `${it.n}.`), md(it.title)), it.body ? md(it.body) : null, box, own));
      if (sendOwn) { sendOwn.hidden = d.pick[it.n] !== 'own'; root.append(sendOwn); }
    }
    if (ask.outro) root.append(md(ask.outro));
    if (!one) { count(); root.append(sendAll(primary('Отправить ответы', go), left)); }
  } else if (ask.type === 'review') {
    const back = () => {
      const t = (d.text.note || '').trim();
      if (!t) { msg.textContent = 'Напишите, что переделать.'; note.focus(); return; }
      submit({ decision: 'reject', text: t });
    };
    const note = area('note', 'Замечание: обязательно, если возвращаете');
    root.append(el('p', { class: 'p-prompt' }, el('b', null, ask.work)), ask.text ? md(ask.text) : null,
      ...(ask.result ? [el('h4', null, 'Что сделано'), md(ask.result)] : []), note,
      el('div', { class: 'p-opts p-opts--row' },
        el('button', { type: 'button', class: 'p-btn p-btn--go', onclick: () => submit({ decision: 'accept', text: (d.text.note || '').trim() }) }, 'Принять'),
        el('button', { type: 'button', class: 'p-btn', onclick: back }, 'Вернуть')));
  } else {
    root.append(el('div', { class: 'p-prompt' }, md(ask.text)), area('text', 'Ваш ответ'), primary('Отправить ответ', () => submit({ text: (d.text.text || '').trim() })));
  }
  root.append(msg);
  return root;
}

/* ---------- «Что сделать?» ---------- */
// Выбранные файлы: список с «убрать» и кнопка. files живут в черновике и переживают обновления.
function attacher(files, changed) {
  const names = el('ul', { class: 'p-files' });
  const list = () => names.replaceChildren(...files().map((f, i) => el('li', null, el('span', null, f.file.name),
    el('button', { type: 'button', class: 'p-link', onclick: () => { files().splice(i, 1); list(); } }, 'убрать'))));
  const input = el('input', { type: 'file', multiple: true, hidden: true, onchange: () => {
    for (const f of input.files) files().push({ file: f, upload: null });
    input.value = ''; list(); changed?.();
  } });
  const button = el('button', { type: 'button', class: 'p-btn p-attach', onclick: () => input.click() }, 'Приложить файл');
  list();
  return { button, input, names, list };
}
// Отправляет на сервер ещё не отправленные файлы. null: всё готово, иначе ответ с ошибкой.
async function upload(files) {
  for (const f of files) {
    if (f.upload) continue;
    const r = await call('/api/upload?name=' + encodeURIComponent(f.file.name), { method: 'POST', headers: { 'Content-Type': 'application/octet-stream' }, body: f.file });
    if (r.status !== 200) return r;
    f.upload = r.body.upload;
  }
  return null;
}
function composer(ctx, title, preset) {
  const node = keyed(`new:${ctx}`, '1', () => buildComposer(ctx, title));
  node.fill(preset);
  return node;
}
function buildComposer(ctx, title) {
  const d = draft(`new:${ctx}`, () => ({ text: '', person: null, project: null, urgent: false, files: [] }));
  const text = el('textarea', { rows: 2, 'aria-label': title, placeholder: 'Напишите своими словами', oninput: () => { d.text = text.value; more.hidden = !d.text && !d.files.length; } });
  text.value = d.text;
  const person = el('select', { onchange: () => { d.person = person.value; } });
  const project = el('select', { onchange: () => { d.project = project.value; } });
  const urgent = el('input', { type: 'checkbox', onchange: () => { d.urgent = urgent.checked; } });
  urgent.checked = d.urgent;
  const att = attacher(() => d.files, () => { more.hidden = false; });
  const msg = el('p', { class: 'p-msg', role: 'status' });
  const button = el('button', { type: 'submit', class: 'p-btn p-btn--go' }, 'Поставить задачу');
  const more = el('div', { class: 'p-more' },
    el('div', { class: 'p-row' }, el('label', null, 'Кому', person), el('label', null, 'Проект', project)),
    el('div', { class: 'p-row' }, el('label', { class: 'p-check' }, urgent, 'Срочно'), att.button, att.input),
    att.names, button);
  more.hidden = !d.text && !d.files.length;
  const form = el('form', { class: 'p-new', onsubmit: async (e) => {
    e.preventDefault();
    if (button.disabled) return;
    if (!d.text.trim()) { msg.textContent = 'Напишите, что сделать.'; text.focus(); return; }
    button.disabled = true; msg.textContent = 'Ставлю задачу…';
    const sent = d.text;
    let r = await upload(d.files);
    if (!r) {
      r = await send('issue', { text: sent.trim(), person: person.value || null, project: project.value || null,
        priority: d.urgent ? 'high' : 'medium', uploads: d.files.map((f) => f.upload) });
    }
    button.disabled = false;
    if (r.status !== 200) { msg.textContent = why(r); return; }
    if (d.text === sent) { d.text = ''; text.value = ''; }
    d.files = []; d.urgent = false; urgent.checked = false; att.list(); more.hidden = !d.text;
    msg.replaceChildren('Задача поставлена. ', el('button', { type: 'button', class: 'p-link', onclick: () => openTask(r.body.issue) }, 'Открыть'));
    host.say('Задача поставлена');
    refresh();
  } }, el('label', { class: 'p-label' }, title), text, more, msg);
  text.addEventListener('focus', () => { more.hidden = false; });
  text.addEventListener('keydown', (e) => { if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) { e.preventDefault(); form.requestSubmit(); } });
  let filled = '';
  form.fill = (preset) => {
    if (!state) return;
    const sig = JSON.stringify([state.people, state.projects, preset]);
    if (sig === filled) return;
    filled = sig;
    const lead = state.people.find((p) => p.manager);
    person.replaceChildren(el('option', { value: '' }, 'Тимлид решит сам'), ...state.people.filter((p) => p !== lead).map((p) => el('option', { value: p.id }, p.role)));
    project.replaceChildren(el('option', { value: '' }, 'Без проекта'), ...state.projects.map((p) => el('option', { value: p.id }, p.name)));
    const set = (sel, v) => { sel.value = v || ''; if (sel.selectedIndex < 0) sel.value = ''; };
    set(person, d.person ?? preset.person); set(project, d.project ?? preset.project);
  };
  return form;
}

/* ---------- списки ---------- */
function taskRow(t, ctx) {
  return keyed(`row:${ctx}:${t.id}`, JSON.stringify([t.title, t.status, t.priority, t.who, t.projectName, t.since, t.waits]), () => el('li', null,
    el('button', { type: 'button', class: 'p-item p-task' + (t.waits ? ' is-ask' : ''), onclick: () => openTask(t.id) },
      el('b', null, t.priority === 'high' || t.priority === 'critical' ? el('em', null, PRIO[t.priority]) : null, t.title),
      el('span', null, `${t.who} · ${t.projectName} · ${t.waits ? 'ждёт вас' : STATUS[t.status] || t.status}${t.since ? ' · ' + t.since : ''}`))));
}
function askRow(a) {
  const first = a.type === 'review' ? a.work : a.type === 'questions' ? a.questions[0].prompt : a.type === 'digest' ? `${a.items.length} ${a.items.length === 1 ? 'пункт' : a.items.length < 5 ? 'пункта' : 'пунктов'}: ${a.items[0].title}` : a.text;
  return keyed(`qrow:${a.id}`, JSON.stringify([a.version, a.sent, a.who, a.projectName]), () => el('li', null,
    el('button', { type: 'button', class: 'p-item p-qrow', onclick: () => openAsk(a.id) },
      el('b', null, a.title), el('span', { class: 'p-clip' }, first.replace(/[*#>]/g, '')),
      el('span', { class: 'p-foot' }, `${a.who} · ${a.projectName} · ${a.since}`, el('strong', null, a.sent ? 'Отправлено' : 'Ответить')))));
}
const h2 = (text) => keyed('h:' + text, '1', () => el('h2', null, text));
const list = (key, rows) => { const u = keyed('ul:' + key, '1', () => el('ul', { class: 'p-list' })); place(u, rows); return u; };
const empty = (key, text) => keyed('e:' + key, text, () => el('p', { class: 'p-empty' }, text));

let showDone = false;
function renderMain() {
  const asks = openAsks(), sent = state.asks.filter((a) => a.sent);
  const open = state.issues.filter((t) => t.status !== 'done' && !t.waits), done = state.issues.filter((t) => t.status === 'done');
  const sound = keyed('sound', String(soundOn()), () => el('button', { type: 'button', class: 'p-link p-sound', 'aria-pressed': String(soundOn()), onclick: () => {
    try { localStorage.setItem('pult-sound', soundOn() ? '0' : '1'); } catch { /* без памяти */ }
    if (soundOn()) beep();
    renderMain();
  } }, soundOn() ? 'Звук о новых вопросах: включён' : 'Звук о новых вопросах: выключен'));
  const nodes = [
    composer('main', 'Что сделать?', {}),
    h2(asks.length ? `Вопросы к вам: ${asks.length}` : 'Вопросов к вам нет'),
    list('asks', [...asks, ...sent].map(askRow)),
    h2(asks.length || sent.length ? `Остальные задачи: ${open.length}` : `Задачи: ${open.length}`),
    open.length ? list('tasks', open.map((t) => taskRow(t, 'main'))) : empty('tasks', asks.length || sent.length ? 'Других открытых задач нет.' : 'Открытых задач нет.'),
  ];
  if (done.length) {
    nodes.push(keyed('donebtn', `${showDone}${done.length}`, () => el('button', { type: 'button', class: 'p-link', 'aria-expanded': String(showDone), onclick: () => { showDone = !showDone; renderMain(); } }, `Сделано сегодня: ${done.length}`)));
    if (showDone) nodes.push(list('done', done.map((t) => taskRow(t, 'done'))));
  }
  nodes.push(sound);
  place(mainBox, nodes);
}
function renderFloor() {
  if (!floorCtx || !state) return;
  hold();
  const { floor, floorName, agent } = floorCtx;
  const owner = agent && agent.kit === 'owner';
  const person = agent && !owner ? state.people.find((p) => p.id === agent.pid) : null;
  const here = state.issues.filter((t) => t.status !== 'done' && !t.waits && (owner || t.project === floor) && (!person || t.person === person.id || (person.manager && t.status === 'in_review')));
  const asks = state.asks.filter((a) => owner || (agent && a.project === floor && a.person === agent.pid));
  floorBox.classList.toggle('is-over', !agent);
  const nodes = [];
  if (agent) nodes.push(keyed(`fh:${agent.id}`, agent.role + floorName, () => el('header', null, el('p', { class: 'p-meta' }, floorName), el('h2', { class: 'p-name' }, agent.role))));
  nodes.push(...asks.map((a) => askView(a, 'floor')));
  if (agent && !asks.length) nodes.push(empty('fa' + agent.id, owner ? 'Ничего не ждёт вашего ответа.' : 'Вопросов к вам нет.'));
  if (!owner) {
    const preset = { project: floor === 'hall' ? '' : floor, person: person && !person.manager ? person.id : '' };
    nodes.push(composer(agent ? `${floor}:${agent.pid}` : floor, agent ? `Что сделать? Поручить: ${agent.role}` : 'Что сделать по этому проекту?', preset));
  }
  if (agent && !owner) {
    nodes.push(h2(`Задачи: ${here.length}`));
    if (here.length) nodes.push(list('floor', here.map((t) => taskRow(t, 'floor'))));
  }
  place(floorBox, nodes);
  unhold();
}

/* ---------- окно: вопрос или задача ---------- */
let dlg = null, dlgKind = '', taskTimer = 0, mainBox = null, floorBox = null, dlgBox = null;
function show(kind, nodes) {
  dlgKind = kind;
  clearTimeout(taskTimer);
  dlgBox.replaceChildren(...nodes);
  if (!dlg.open) dlg.showModal();
  dlg.scrollTop = 0;
}
function openAsk(id) {
  const a = state.asks.find((x) => x.id === id);
  if (a) show('ask:' + id, [askView(a, 'dlg'), el('button', { type: 'button', class: 'p-link', onclick: () => openTask(a.issue) }, 'Вся задача и ход работы')]);
}
function openTask(id) {
  const head = el('div'), asks = el('div'), body = el('div'), log = el('div'), msg = el('p', { class: 'p-msg', role: 'status' }, 'Загружаю…');
  const d = draft(`task:${id}`, () => ({ text: '', files: [] }));
  const text = el('textarea', { rows: 3, 'aria-label': 'Написать по задаче', placeholder: 'Написать по задаче или замечание', oninput: () => { d.text = text.value; } });
  text.value = d.text;
  const att = attacher(() => d.files);
  let sure = false, sending = false;
  const act = async (name, extra, okText, files = []) => {
    if (sending) return;
    sending = true;
    msg.textContent = 'Отправляю…';
    let r = await upload(files);
    if (!r) r = await send(name, { issue: id, ...extra, ...(files.length ? { uploads: files.map((f) => f.upload) } : {}) });
    sending = false;
    if (r.status === 200) {
      msg.textContent = okText;
      if (files.length) { d.files = d.files.filter((f) => !files.includes(f)); att.list(); }
      host.say(okText); refresh(); load();
    } else msg.textContent = why(r);
  };
  const need = (name, okText) => () => {
    const typed = d.text.trim(), files = [...d.files];
    // только файл без слов: подписываем его названием
    const say = typed || (name === 'comment' && files.length ? 'Приложил файл: ' + files.map((f) => f.file.name).join(', ') : '');
    if (!say) { msg.textContent = 'Напишите текст.'; text.focus(); return; }
    act(name, { text: say }, okText, files).then(() => { if (msg.textContent === okText && d.text.trim() === typed) d.text = text.value = ''; });
  };
  const prio = el('select', { onchange: () => act('priority', { priority: prio.value }, 'Срочность изменена.') }, Object.keys(PRIO).map((k) => el('option', { value: k }, PRIO[k])));
  const cancel = el('button', { type: 'button', class: 'p-btn p-btn--bad', onclick: () => {
    if (!sure) { sure = true; cancel.textContent = 'Нажмите ещё раз: отменить задачу'; return; }
    sure = false; cancel.textContent = 'Отменить задачу';
    act('cancel', {}, 'Задача отменена.');
  } }, 'Отменить задачу');
  show('task:' + id, [head, asks, el('label', { class: 'p-prio' }, 'Срочность', prio), body, log, text, att.names, att.input,
    el('div', { class: 'p-row' }, att.button),
    el('div', { class: 'p-opts p-opts--row' },
      el('button', { type: 'button', class: 'p-btn p-btn--go', onclick: need('comment', 'Отправлено.') }, 'Отправить'),
      el('button', { type: 'button', class: 'p-btn', onclick: need('return', 'Возвращено с замечанием.') }, 'Вернуть с замечанием'),
      cancel), msg]);
  let sig = '';
  async function load() {
    clearTimeout(taskTimer);
    const r = await call('/api/issue/' + id);
    if (dlgKind !== 'task:' + id || !dlg.open) return;
    if (r.status === 200) {
      const t = r.body, now = JSON.stringify(t);
      if (now !== sig) {
        if (!sig) msg.textContent = '';
        sig = now;
        head.replaceChildren(el('h3', null, t.title), el('p', { class: 'p-meta' }, [`Делает: ${t.who}`, t.projectName, STATUS[t.status] || t.status, t.since].filter(Boolean).join(' · ')));
        if (document.activeElement !== prio) prio.value = t.priority;
        body.replaceChildren(...[t.description ? md(t.description) : null, fileLinks(t.files, id)].filter(Boolean));
        log.replaceChildren(el('h4', null, 'Ход работы'), ...(t.comments.length ? t.comments.map((c) => el('div', { class: 'p-comment' },
          el('p', { class: 'p-meta' }, `${c.who} · ${c.at ? new Date(c.at).toLocaleString('ru-RU', { day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit' }) : ''}`), md(c.body))) : [el('p', { class: 'p-empty' }, 'Записей пока нет.')]));
      }
      place(asks, state.asks.filter((a) => a.issue === id).map((a) => askView(a, 'task')));
    } else msg.textContent = why(r);
    taskTimer = setTimeout(load, POLL);
  }
  load();
}

let toastTimer = 0;
function toast(text) {
  const t = document.getElementById('ptoast');
  t.textContent = text; t.hidden = false;
  clearTimeout(toastTimer); toastTimer = setTimeout(() => { t.hidden = true; }, 6000);
}
function render() {
  if (!state) return;
  renderMain();
  renderFloor();
  if (dlg.open && dlgKind.startsWith('ask:')) {
    const a = state.asks.find((x) => x.id === dlgKind.slice(4));
    if (a) place(dlgBox, [askView(a, 'dlg'), dlgBox.lastChild]);
    else if (!dlgBox.querySelector('.p-gone')) dlgBox.prepend(el('p', { class: 'p-note p-gone' }, 'Этот вопрос уже закрыт.'));
  }
}
// Башня сообщает, где стоит зритель: этаж и человек на остановке (или общий план этажа).
export function pultFloor(fl, agent) {
  if (!host) return;
  floorCtx = { floor: fl.id, floorName: fl.name, agent };
  renderFloor();
}

// mount (не обязательно): куда встают списки и всё остальное; без него страница башни.
export function initPult(h, mount) {
  if (!pultOn()) return;
  host = h;
  const app = mount ? mount.app : document.getElementById('app');
  app.classList.add('is-pult');
  mainBox = el('div', { id: 'phero' });
  floorBox = el('section', { id: 'pcard', 'aria-label': 'Вопросы и задачи на этаже' });
  dlgBox = el('div', { class: 'p-dlg__in' });
  dlg = el('dialog', { id: 'pdlg' }, el('button', { type: 'button', class: 'p-close', onclick: () => dlg.close() }, 'Закрыть'), dlgBox);
  (mount ? mount.main : app.querySelector('.hero')).append(mainBox);
  app.append(floorBox, dlg, el('div', { id: 'pbar', role: 'alert', hidden: true }), el('div', { id: 'ptoast', role: 'status', hidden: true }));
  // щелчок или Tab: владелец сам уводит курсор, возвращать не надо
  addEventListener('pointerdown', () => { held = null; }, true);
  addEventListener('keydown', (e) => { if (e.key === 'Tab' || e.key === 'Escape') held = null; }, true);
  dlg.addEventListener('close', () => { dlgKind = ''; clearTimeout(taskTimer); });
  // клавиши внутри пульта не водят камеру башни
  for (const box of [mainBox, floorBox, dlg]) box.addEventListener('keydown', (e) => { if (e.key !== 'Escape' || dlg.open) e.stopPropagation(); });
  dlg.addEventListener('click', (e) => e.stopPropagation());
  refresh();
}
