// Живые данные: проверка снимка из data.js (window.HONOR_DATA), номера этажей и плашка «обновлено N минут назад».
// Старый JS (ES5), без зависимостей: этот же файл вставляется в лёгкую версию, как model.js.
// Всё, что пришло из снимка, проверяется здесь: мусор отбрасывается, страница не падает.
export var LIVE_KITS = ['teamlead', 'strategist', 'buyer', 'reports', 'designer', 'copywriter', 'creatives', 'scout', 'presale', 'intel', 'guard'];
export var LIVE_MODES = ['run', 'watch', 'launch'];
export var LIVE_STATES = ['working', 'queued', 'waiting', 'error', 'blocked'];
var LIVE_ID_RE = /^[A-Za-z0-9@_-]{1,80}$/;
var LIVE_ACCENT_RE = /^#[0-9a-fA-F]{6}$/;

function liveIsObj(v) { return !!v && typeof v === 'object' && !Array.isArray(v); }
function liveStr(v) { return typeof v === 'string' || typeof v === 'number' ? String(v).slice(0, 200) : ''; }
function liveId(v) { return typeof v === 'string' && LIVE_ID_RE.test(v) ? v : null; }
function liveIn(list, v) { return typeof v === 'string' && list.indexOf(v) >= 0 ? v : null; }
function livePlural(n, a, b, c) { var m = n % 100, k = n % 10; return m > 10 && m < 20 ? c : k === 1 ? a : k > 1 && k < 5 ? b : c; }
// Режим этажа: «наблюдение» в названии проекта значит watch, иначе режим из данных; нет ни того ни другого: пусто,
// и подпись режима не показывается (раньше подставлялось «ведём», и проект под наблюдением выглядел как наш).
function liveMode(mode, name) {
  return modeFromName(name) || liveIn(LIVE_MODES, mode) || '';
}
function liveOption(o) { return { label: liveStr(o.label), task: liveStr(o.task), last: liveStr(o.last) }; }

// Короткое имя проекта для плашки и хлебных крошек: часть названия до « — » или до скобки, целиком и в регистре данных.
// «ORBITA — наблюдение (другой ИИ)» -> «ORBITA». Полное название остаётся в карточке этажа.
export function shortName(name) {
  var s = liveStr(name).replace(/\s+/g, ' ').replace(/^ | $/g, ''), cut = s.search(/ [—–-] | ?\(/);
  var out = cut > 0 ? s.slice(0, cut).replace(/[\s,;:]+$/, '') : s;
  return out || s;
}
// Для узкого экрана: не длиннее max знаков, обрезка только по границе слова, в конце многоточие. Первое слово не режется никогда.
export function clipWords(text, max) {
  var s = liveStr(text), words, out, i;
  if (s.length <= max) return s;
  words = s.split(' '); out = words[0];
  for (i = 1; i < words.length && (out + ' ' + words[i]).length <= max - 1; i++) out += ' ' + words[i];
  return out === s ? s : out.replace(/[\s,;:.—–-]+$/, '') + '…';
}

// Режим проекта, когда в данных его нет: «наблюдение» в названии значит watch. Других сведений нет, режим пустой и не показывается.
export function modeFromName(name) { return /наблюд/i.test(liveStr(name)) ? 'watch' : ''; }

// Вопросы владельцу из снимка: prompt (номер «1. » в начале убираем) и варианты с пометкой recommended. Мусор отбрасывается.
function liveText(v, n) { return typeof v === 'string' ? v.replace(/\s+/g, ' ').replace(/^ | $/g, '').slice(0, n) : ''; }
export function liveQuestions(v) {
  var out = [], i, j, q, o, opts, p, l;
  if (!Array.isArray(v)) return out;
  for (i = 0; i < v.length && out.length < 20; i++) {
    q = v[i];
    if (!liveIsObj(q)) continue;
    p = liveText(liveText(q.prompt, 400).replace(/^\d{1,2}[.)]\s+/, ''), 300);
    if (!p) continue;
    opts = [];
    if (Array.isArray(q.options)) for (j = 0; j < q.options.length && opts.length < 8; j++) {
      o = q.options[j];
      l = liveIsObj(o) ? liveText(o.label, 160) : '';
      if (l) opts.push({ label: l, recommended: o.recommended === true });
    }
    out.push({ prompt: p, options: opts });
  }
  return out;
}

// Три строки шапки для человека, который видит страницу впервые. Чистый текст, без разметки.
// asks: «Вас ждут 2 задачи, в них 8 вопросов» или «Вопросов к вам нет»; work: кто работает; done: закрыто сегодня (если число известно).
export function heroSummary(data, doneToday) {
  var n = data.decisions.length, q = 0, i, t, p, seen = {}, roles = [], asks, work;
  for (i = 0; i < n; i++) q += (data.decisions[i].questions || []).length;
  if (!n) asks = 'Вопросов к вам нет';
  else asks = 'Вас ' + livePlural(n, 'ждёт', 'ждут', 'ждут') + ' ' + n + ' ' + livePlural(n, 'задача', 'задачи', 'задач') +
    (q ? ', в ' + (n === 1 ? 'ней' : 'них') + ' ' + q + ' ' + livePlural(q, 'вопрос', 'вопроса', 'вопросов') : '');
  for (i = 0; i < data.tasks.length; i++) {
    t = data.tasks[i];
    if (t.state !== 'working' || seen[t.person]) continue;
    seen[t.person] = true;
    for (p = 0; p < data.people.length; p++) if (data.people[p].id === t.person && data.people[p].role) roles.push(data.people[p].role);
  }
  if (!roles.length) work = 'Сейчас никто не работает';
  else work = (roles.length === 1 ? 'Работает: ' : 'Работают: ') + roles.slice(0, 4).join(', ') + (roles.length > 4 ? ' и ещё ' + (roles.length - 4) : '');
  return { asks: asks, work: work, done: typeof doneToday === 'number' ? 'Сегодня закрыто задач: ' + doneToday : '', tasks: n, questions: q, working: roles.length };
}

// Карточки «ждёт вас»: проект человеческим именем, кто спросил, с какого числа ждёт, вопросы. Вопросов нет: название задачи.
export function askCards(data) {
  var out = [], i, j, d, t, proj, who;
  for (i = 0; i < data.decisions.length; i++) {
    d = data.decisions[i]; t = null; proj = ''; who = '';
    for (j = 0; j < data.tasks.length; j++) if (data.tasks[j].id === d.task) t = data.tasks[j];
    if (!t) continue;
    for (j = 0; j < data.projects.length; j++) if (data.projects[j].id === t.project) proj = data.projects[j].name;
    for (j = 0; j < data.people.length; j++) if (data.people[j].id === t.person) who = data.people[j].role;
    out.push({ id: d.id, task: d.task, floor: t.project, project: proj, who: who, since: d.since, title: d.title, questions: d.questions || [] });
  }
  return out;
}
// «ещё 3 вопроса»
export function moreQuestions(n) { return 'ещё ' + n + ' ' + livePlural(n, 'вопрос', 'вопроса', 'вопросов'); }

// Сколько решений ждёт владельца по каждому проекту (этаж = проект): { idПроекта: число }.
// Считаются сами решения, а не люди: у одного человека может ждать несколько задач.
export function asksByProject(data) {
  var out = {}, at = {}, i, t;
  for (i = 0; i < data.tasks.length; i++) at[data.tasks[i].id] = data.tasks[i].project;
  for (i = 0; i < data.decisions.length; i++) { t = at[data.decisions[i].task]; if (t) out[t] = (out[t] || 0) + 1; }
  return out;
}

// Номер задачи (HON-47) в заголовке. Убираем его из строки, только если фраза без него остаётся целой:
// номер один, стоит отдельной меткой (в начале, в скобках, после запятой или тире) либо после обычного слова.
// После предлога или союза («по HON-46», «и HON-47») и при нескольких номерах строка остаётся как есть.
var LIVE_REF_RE = /[A-Z][A-Z0-9]{1,9}-[0-9]+/g;
var LIVE_REF_STOP = ['в', 'во', 'на', 'по', 'к', 'ко', 'из', 'от', 'для', 'с', 'со', 'у', 'о', 'об', 'про', 'за', 'под', 'над', 'при', 'через', 'без', 'до', 'и', 'или', 'а', 'но', 'см', 'см.', 'как', 'что', 'чем', 'не'];
export function splitRef(title) {
  var s = liveStr(title), same = { text: s, ref: '' }, m = s.match(LIVE_REF_RE), ref, i, before, after, text, w;
  if (!m || m.length !== 1) return same;
  ref = m[0]; i = s.indexOf(ref); before = s.slice(0, i); after = s.slice(i + ref.length);
  if (/[A-Za-zА-Яа-яЁё0-9_#№\/-]$/.test(before) || /^[A-Za-zА-Яа-яЁё0-9_\/-]/.test(after)) return same; // номер склеен с другим словом
  if (/[(\[]\s*$/.test(before) && /^\s*[)\]]/.test(after)) text = before.replace(/\s*[(\[]\s*$/, '') + after.replace(/^\s*[)\]]/, '');
  else if (/^\s*$/.test(before)) text = after.replace(/^\s*[:.,;—–-]?\s*/, '');
  else if (/^\s*$/.test(after) && /[:,;—–-]\s*$/.test(before)) text = before.replace(/\s*[:,;—–-]\s*$/, '');
  else {
    if (!/\s$/.test(before) || (after && !/^[\s.,;:!?)]/.test(after))) return same;
    w = before.replace(/\s+$/, '').split(/\s+/).pop().toLowerCase();
    if (!/[A-Za-zА-Яа-яЁё0-9]$/.test(w) || LIVE_REF_STOP.indexOf(w) >= 0) return same;
    text = before.replace(/\s+$/, '') + (/^\s*[.,;:!?)]/.test(after) ? after.replace(/^\s+/, '') : ' ' + after.replace(/^\s+/, ''));
  }
  text = text.replace(/\s+/g, ' ').replace(/^\s+|\s+$/g, '');
  return text ? { text: text, ref: ref } : same;
}

// raw: объект из data.js. Возвращает {meta, data} или null, если снимка нет или он не разбирается.
export function normalize(raw) {
  if (!liveIsObj(raw) || !Array.isArray(raw.projects)) return null;
  if (isNaN(Date.parse(liveStr(raw.generatedAt)))) return null;
  var projects = [], pids = Object.create(null), people = [], pe = Object.create(null), mgr = null;
  var tasks = [], tids = Object.create(null), decisions = [], dids = Object.create(null);
  var i, o, id, p, person, t, d, n, mid;
  for (i = 0; i < raw.projects.length; i++) {
    o = raw.projects[i];
    if (!liveIsObj(o)) continue;
    id = liveId(o.id);
    if (!id || pids[id]) continue;
    pids[id] = true;
    projects.push({
      id: id, name: liveStr(o.name), short: shortName(o.name) || liveStr(o.short), mode: liveMode(o.mode, o.name), lead: liveStr(o.lead),
      accent: typeof o.accent === 'string' && LIVE_ACCENT_RE.test(o.accent) ? o.accent : '#e2512a', archived: o.archived === true
    });
  }
  if (Array.isArray(raw.people)) for (i = 0; i < raw.people.length; i++) {
    o = raw.people[i];
    if (!liveIsObj(o)) continue;
    id = liveId(o.id);
    if (!id || pe[id]) continue;
    pe[id] = true;
    person = { id: id, role: liveStr(o.role), kit: liveIn(LIVE_KITS, o.kit) || 'reports', manager: false };
    if (o.manager === true && !mgr) { person.manager = true; mgr = person; }
    people.push(person);
  }
  if (!mgr) {
    // у компании нет менеджера в снимке: добавляем Тимлида; если id «lead» занят, берём lead1, lead2…
    mid = 'lead'; n = 1;
    while (pe[mid]) { mid = 'lead' + n; n++; }
    mgr = { id: mid, role: 'Тимлид', kit: 'teamlead', manager: true };
    people.push(mgr);
  }
  var pmap = Object.create(null);
  for (i = 0; i < people.length; i++) pmap[people[i].id] = true;
  if (Array.isArray(raw.tasks)) for (i = 0; i < raw.tasks.length; i++) {
    o = raw.tasks[i];
    if (!liveIsObj(o)) continue;
    id = liveId(o.id);
    if (!id || tids[id]) continue;
    var project = liveId(o.project), who = liveId(o.person), state = liveIn(LIVE_STATES, o.state);
    if (!project || !pids[project] || !who || !pmap[who] || !state) continue;
    tids[id] = true;
    tasks.push({ id: id, project: project, person: who, state: state, title: liveStr(o.title), detail: liveStr(o.detail), last: liveStr(o.last), since: liveStr(o.since) });
  }
  if (Array.isArray(raw.decisions)) for (i = 0; i < raw.decisions.length; i++) {
    o = raw.decisions[i];
    if (!liveIsObj(o)) continue;
    id = liveId(o.id);
    if (!id || dids[id]) continue;
    var task = liveId(o.task);
    if (!task || !tids[task]) continue;
    dids[id] = true;
    d = { id: id, task: task, title: liveStr(o.title), why: liveStr(o.why), since: liveStr(o.since), questions: liveQuestions(o.questions) };
    if (liveIsObj(o.yes)) d.yes = liveOption(o.yes);
    if (liveIsObj(o.no)) d.no = liveOption(o.no);
    decisions.push(d);
  }
  var done = typeof raw.doneToday === 'number' && isFinite(raw.doneToday) ? Math.max(0, Math.floor(raw.doneToday)) : 0;
  return {
    meta: { generatedAt: liveStr(raw.generatedAt), doneToday: done, public: raw.public === true },
    data: { projects: projects, people: people, tasks: tasks, decisions: decisions }
  };
}

// Плашка свежести. Старше 10 минут — stale и текст «данные устарели: …».
export function ageInfo(generatedAt, nowMs) {
  var at = Date.parse(liveStr(generatedAt));
  if (isNaN(at)) return { stale: true, text: 'данные устарели: время снимка неизвестно' };
  var diff = nowMs - at, min = Math.floor(diff / 60000), h, days, text;
  if (diff < 60000) text = 'обновлено только что';
  else if (min < 60) text = 'обновлено ' + min + ' ' + livePlural(min, 'минуту', 'минуты', 'минут') + ' назад';
  else if (min < 1440) { h = Math.floor(min / 60); text = 'обновлено ' + h + ' ' + livePlural(h, 'час', 'часа', 'часов') + ' назад'; }
  else { days = Math.floor(min / 1440); text = 'обновлено ' + days + ' ' + livePlural(days, 'день', 'дня', 'дней') + ' назад'; }
  var stale = diff > 600000;
  return { stale: stale, text: stale ? 'данные устарели: ' + text : text };
}

// Номера этажей, как в makePlan (plan.js): floors[0] — зал решений, сверху вниз.
// Снизу вверх: лобби 1, первый проект 2, между проектами gap тёмных этажей.
export function floorNumbers(floors) {
  var rev = floors.slice().reverse(), gap = rev.length <= 5 ? 3 : rev.length <= 12 ? 2 : 1, out = {}, i;
  for (i = 0; i < rev.length; i++) out[rev[i].id] = 2 + i * (gap + 1);
  return out;
}
