// Запуск: node tests/live.test.mjs. Проверяет проверку снимка (normalize), плашку свежести (ageInfo),
// номера этажей (floorNumbers) и то, что ES5-часть лёгкой версии не содержит новых конструкций.
import { normalize, ageInfo, floorNumbers, asksByProject, splitRef, modeFromName, heroSummary, askCards, liveQuestions, moreQuestions, shortName, clipWords } from '../js3d/live.js';
import { derive, counts } from '../js3d/model.js';
import { readFileSync } from 'node:fs';
let fail = 0;
const ok = (name, cond, extra = '') => { console.log(`${cond ? 'OK  ' : 'FAIL'} ${name} ${extra}`); if (!cond) fail++; };
const NOW = Date.parse('2026-12-22T12:00:00+02:00');
const iso = (msAgo) => new Date(NOW - msAgo).toISOString();
const MIN = 60000;

// базовый снимок
const base = () => ({
  generatedAt: iso(0), doneToday: 4, public: false,
  projects: [{ id: 'p1', name: 'Проект А', short: 'А', mode: 'run', lead: 'Лид', accent: '#e2512a', archived: false }],
  people: [{ id: 'lead', role: 'Тимлид', kit: 'teamlead', manager: true }, { id: 'b1', role: 'Байер', kit: 'buyer' }],
  tasks: [{ id: 'b1@p1', project: 'p1', person: 'b1', state: 'working', title: 'Задача', detail: '', last: '', since: 'час' }],
  decisions: [{ id: 'd1', task: 'b1@p1', title: 'Да?', why: 'Почему', since: 'час', yes: { label: 'Да', task: 'x', last: 'y' }, no: { label: 'Нет', task: 'x', last: 'y' } }],
});

// --- normalize: мусор и пустое
ok('normalize(null) -> null', normalize(null) === null);
ok('normalize("строка") -> null', normalize('строка') === null);
ok('normalize([]) -> null', normalize([]) === null);
ok('нет projects -> null', normalize({ generatedAt: iso(0), people: [] }) === null);
ok('projects не массив -> null', normalize({ generatedAt: iso(0), projects: {} }) === null);
ok('нет generatedAt -> null', normalize({ projects: [] }) === null);
ok('generatedAt мусор -> null', normalize({ generatedAt: 'вчера', projects: [] }) === null);
const empty = normalize({ generatedAt: iso(0), projects: [] });
ok('состояние blocked проходит белый список', (() => { const n = normalize({ generatedAt: iso(0), projects: [{ id: 'p1', name: 'А' }], people: [{ id: 'b1', role: 'Байер', kit: 'buyer' }], tasks: [{ id: 'b1@p1', project: 'p1', person: 'b1', state: 'blocked', title: 'Ждёт', detail: 'Блокеров: 2' }] }); return !!n && n.data.tasks.length === 1 && n.data.tasks[0].state === 'blocked'; })());
ok('пустая компания валидна', empty !== null && empty.data.projects.length === 0);
ok('пустая компания: есть менеджер', empty && empty.data.people.length === 1 && empty.data.people[0].manager === true);
const b = normalize(base());
ok('базовый снимок разбирается', b !== null && b.data.tasks.length === 1 && b.data.decisions.length === 1);
ok('doneToday переносится', b && b.meta.doneToday === 4);
ok('decisions сохраняют yes/no', b && b.data.decisions[0].yes.label === 'Да');

// --- мусорные элементы не роняют
const junk = base();
junk.projects = [null, 5, 'x', [1], { id: 'p1', name: 'дубль' }, { id: '../etc', name: 'плохой id' }, { id: 'p2', mode: 'hack', accent: 'red', archived: 'yes', name: 'Б' }];
junk.people = [null, { id: 'b1', role: 'Дубль', kit: 'buyer' }, { id: 'hk', role: 'X', kit: 'hacker' }, { id: 'lead2', manager: true, role: 'M1', kit: 'teamlead' }, { id: 'lead3', manager: true, role: 'M2' }];
junk.tasks = [null, { id: 't1', project: 'p1', person: 'b1', state: 'hacked' }, { id: 't2', project: 'nope', person: 'b1', state: 'working' }, { id: 't3', project: 'p1', person: 'nope', state: 'working' }, { id: 'b1@p1', project: 'p1', person: 'b1', state: 'working' }, { id: 't4', project: 'p2', person: 'hk', state: 'queued', title: { evil: 1 } }];
junk.decisions = [null, { id: 'dx', task: 'missing' }, { id: 'd1', task: 'b1@p1' }];
const j = normalize(junk);
ok('мусор не роняет normalize', j !== null);
ok('дубль проекта отброшен', j && j.data.projects.filter((p) => p.id === 'p1').length === 1);
ok('плохой id проекта отброшен', j && !j.data.projects.some((p) => p.id === '../etc'));
ok('mode мусор -> пусто (режим не подписываем)', j && j.data.projects.find((p) => p.id === 'p2').mode === '');
{ const n = normalize({ generatedAt: iso(0), projects: [{ id: 'a', name: 'ORBITA — наблюдение (другой ИИ)', mode: 'run' }, { id: 'b', name: 'Продажи', mode: 'launch' }, { id: 'c', name: 'Без режима' }] });
  ok('«наблюдение» в названии -> watch, даже если в данных run', n.data.projects[0].mode === 'watch');
  ok('режим из данных сохраняется', n.data.projects[1].mode === 'launch');
  ok('нет режима -> пусто', n.data.projects[2].mode === ''); }
ok('accent мусор -> #e2512a', j && j.data.projects.find((p) => p.id === 'p2').accent === '#e2512a');
ok('archived только true', j && j.data.projects.find((p) => p.id === 'p2').archived === false);
ok('дубль человека отброшен', j && j.data.people.filter((p) => p.id === 'b1').length === 1);
ok('kit мусор -> reports', j && j.data.people.find((p) => p.id === 'hk').kit === 'reports');
ok('ровно один manager', j && j.data.people.filter((p) => p.manager).length === 1 && j.data.people.find((p) => p.id === 'lead2').manager);
ok('второй manager снят', j && j.data.people.find((p) => p.id === 'lead3').manager === false);
ok('state мусор -> задача выброшена', j && !j.data.tasks.some((t) => t.id === 't1'));
ok('несуществующий проект -> задача выброшена', j && !j.data.tasks.some((t) => t.id === 't2'));
ok('несуществующий человек -> задача выброшена', j && !j.data.tasks.some((t) => t.id === 't3'));
ok('дубль задачи отброшен', j && j.data.tasks.filter((t) => t.id === 'b1@p1').length === 1);
ok('объект вместо строки -> пустая строка', j && j.data.tasks.find((t) => t.id === 't4').title === '');
ok('решение без задачи выброшено', j && !j.data.decisions.some((d) => d.id === 'dx'));
ok('решение без yes/no ок', j && j.data.decisions.length === 1 && j.data.decisions[0].yes === undefined);
const long = base(); long.tasks[0].title = 'я'.repeat(500);
ok('строка обрезается до 200', normalize(long).data.tasks[0].title.length === 200);
const inj = base(); inj.tasks[0].title = '<img src=x onerror=alert(1)>';
ok('инъекция остаётся строкой (экранирует рендер)', normalize(inj).data.tasks[0].title === '<img src=x onerror=alert(1)>');
const pr = base(); pr.projects = [{ id: '__proto__', name: 'P' }, { id: 'constructor', name: 'C' }];
pr.tasks = [{ id: 'x', project: 'constructor', person: 'b1', state: 'working' }];
const prn = normalize(pr);
ok('id из служебных имён не ломают карту', prn && prn.data.projects.length === 2 && prn.data.tasks.length === 1);

// --- ageInfo
const a0 = ageInfo(iso(0), NOW);
ok('0 мин: только что, не stale', a0.text === 'обновлено только что' && a0.stale === false);
ok('будущее время: только что', ageInfo(iso(-5 * MIN), NOW).text === 'обновлено только что');
const a3 = ageInfo(iso(3 * MIN), NOW);
ok('3 минуты', a3.text === 'обновлено 3 минуты назад' && a3.stale === false, a3.text);
const a11 = ageInfo(iso(11 * MIN), NOW);
ok('11 минут: stale', a11.stale === true && a11.text === 'данные устарели: обновлено 11 минут назад', a11.text);
const a25 = ageInfo(iso(25 * MIN), NOW);
ok('25 минут: данные устарели', a25.text === 'данные устарели: обновлено 25 минут назад', a25.text);
ok('10 минут ровно: не stale', ageInfo(iso(10 * MIN), NOW).stale === false);
ok('21 минута', ageInfo(iso(21 * MIN), NOW).text === 'данные устарели: обновлено 21 минуту назад');
ok('1 час', ageInfo(iso(60 * MIN), NOW).text === 'данные устарели: обновлено 1 час назад');
ok('2 часа', ageInfo(iso(2 * 60 * MIN), NOW).text === 'данные устарели: обновлено 2 часа назад');
ok('5 часов', ageInfo(iso(5 * 60 * MIN), NOW).text === 'данные устарели: обновлено 5 часов назад');
ok('1 день', ageInfo(iso(24 * 60 * MIN), NOW).text === 'данные устарели: обновлено 1 день назад');
ok('3 дня', ageInfo(iso(3 * 24 * 60 * MIN), NOW).text === 'данные устарели: обновлено 3 дня назад');
ok('мусор времени: stale', ageInfo('не дата', NOW).stale === true);

// --- floorNumbers: руками. floors[0] = зал, дальше проекты сверху вниз
const fl = (n) => { const out = [{ id: 'hall' }]; for (let i = 1; i <= n; i++) out.push({ id: 'p' + i }); return out; };
const f3 = floorNumbers(fl(3));
ok('3 проекта (4 этажа, gap 3): p3=2, p2=6, p1=10, hall=14', f3.p3 === 2 && f3.p2 === 6 && f3.p1 === 10 && f3.hall === 14, JSON.stringify(f3));
const f11 = floorNumbers(fl(11));
ok('11 проектов (12 этажей, gap 2): hall=35', f11.hall === 35 && f11.p11 === 2, `hall=${f11.hall}`);
const f12 = floorNumbers(fl(12));
ok('12 проектов (13 этажей, gap 1): hall=26', f12.hall === 26 && f12.p12 === 2, `hall=${f12.hall}`);
const f20 = floorNumbers(fl(20));
ok('20 проектов (21 этаж, gap 1): hall=42, p20=2', f20.hall === 42 && f20.p20 === 2, `hall=${f20.hall}`);
ok('только зал: hall=2', floorNumbers([{ id: 'hall' }]).hall === 2);

// --- режим проекта: из данных или из названия, иначе пусто
ok('режим: «наблюдение» в названии -> watch', modeFromName('ORBITA — наблюдение (другой ИИ)') === 'watch');
ok('режим: нет сведений -> пусто', modeFromName('Продажи агентства') === '' && modeFromName(null) === '');
{
  const s = base();
  s.projects = [{ id: 'p1', name: 'ORBITA — наблюдение (другой ИИ)' }, { id: 'p2', name: 'Продажи агентства' }, { id: 'p3', name: 'Икс — наблюдение', mode: 'launch' }];
  s.tasks = []; s.decisions = [];
  const m = Object.fromEntries(normalize(s).data.projects.map((p) => [p.id, p.mode]));
  ok('normalize: «наблюдение» в названии важнее режима из данных', m.p1 === 'watch' && m.p2 === '' && m.p3 === 'watch', JSON.stringify(m));
}

// --- шапка и плашки сходятся: ждущий человек не «работает», решения стоят на этаже своего проекта
{
  // как в живом снимке: один человек ждёт владельца, по его задаче два решения
  const n = normalize({
    generatedAt: iso(MIN), doneToday: 7,
    projects: [{ id: 'pa', name: 'А' }, { id: 'pb', name: 'Продажи' }],
    people: [{ id: 'lead', role: 'Тимлид', kit: 'teamlead', manager: true }, { id: 'str', role: 'Стратег', kit: 'strategist' }, { id: 'buy', role: 'Байер', kit: 'buyer' }],
    tasks: [{ id: 'str@pb', project: 'pb', person: 'str', state: 'waiting', title: 'Т' }, { id: 'buy@pa', project: 'pa', person: 'buy', state: 'queued', title: 'Т' }],
    decisions: [{ id: 'd1', task: 'str@pb', title: 'Раз' }, { id: 'd2', task: 'str@pb', title: 'Два' }],
  });
  const c = counts(n.data), asks = asksByProject(n.data), floors = derive(n.data);
  const shownWorking = floors.reduce((k, f) => k + f.agents.filter((a) => a.state === 'working').length, 0);
  ok('никто не работает: счётчик 0 и ни одного значка «работает» на этажах', c.working === 0 && shownWorking === 0, `c=${c.working} значков=${shownWorking}`);
  ok('оба решения на этаже своего проекта', asks.pb === 2 && asks.pa === undefined, JSON.stringify(asks));
  ok('сумма по этажам = «ждут вас»', Object.values(asks).reduce((a, b) => a + b, 0) === c.asks);
  n.data.tasks[1].state = 'working';
  const c2 = counts(n.data), shown2 = derive(n.data).reduce((k, f) => k + f.agents.filter((a) => a.state === 'working').length, 0);
  ok('один работает: счётчик 1 и один значок', c2.working === 1 && shown2 === 1);
}

// --- вопросы владельцу и левая колонка
{
  const Q = (n) => Array.from({ length: n }, (_, i) => ({ prompt: `${i + 1}. Вопрос ${i + 1}?`, helpText: 'ТАЙНА', options: [{ label: 'Да', recommended: i === 0, description: 'ТАЙНА' }, { label: 'Нет' }, { label: '' }, null] }));
  const snap = (dec, tasks) => normalize({
    generatedAt: iso(MIN), doneToday: 7,
    projects: [{ id: 'pa', name: 'А' }, { id: 'pb', name: 'Продажи агентства' }],
    people: [{ id: 'lead', role: 'Тимлид', kit: 'teamlead', manager: true }, { id: 'str', role: 'Стратег', kit: 'strategist' }, { id: 'buy', role: 'Байер', kit: 'buyer' }, { id: 'des', role: 'Дизайнер', kit: 'designer' }],
    tasks: tasks || [{ id: 'str@pb', project: 'pb', person: 'str', state: 'waiting', title: 'Т' }],
    decisions: dec,
  });
  const n = snap([{ id: 'd1', task: 'str@pb', title: 'Раз HON-1', since: 'с 22.12', questions: Q(5) }, { id: 'd2', task: 'str@pb', title: 'Два', since: 'с 22.12', questions: Q(3) }]);
  const q = n.data.decisions[0].questions;
  ok('вопрос: номер в начале убран, лишние поля не проходят', q.length === 5 && q[0].prompt === 'Вопрос 1?' && JSON.stringify(Object.keys(q[0])) === '["prompt","options"]' && !JSON.stringify(n).includes('ТАЙНА'), JSON.stringify(q[0]));
  ok('варианты: пустые и мусор отброшены, пометка «советуем»', q[0].options.length === 2 && q[0].options[0].recommended === true && q[1].options[0].recommended === false);
  ok('вопросы: мусор -> пусто', liveQuestions('x').length === 0 && liveQuestions([null, 5, { prompt: '  ' }, { prompt: 7 }]).length === 0);
  const s = heroSummary(n.data, n.meta.doneToday);
  ok('шапка: 2 задачи, 8 вопросов', s.asks === 'Вас ждут 2 задачи, в них 8 вопросов', s.asks);
  ok('шапка: никто не работает', s.work === 'Сейчас никто не работает', s.work);
  ok('шапка: закрыто сегодня', s.done === 'Сегодня закрыто задач: 7' && heroSummary(n.data).done === '');
  ok('шапка: 1 задача, 1 вопрос', heroSummary(snap([{ id: 'd1', task: 'str@pb', title: 'Т', questions: Q(1) }]).data).asks === 'Вас ждёт 1 задача, в ней 1 вопрос');
  ok('шапка: 1 задача, 5 вопросов', heroSummary(snap([{ id: 'd1', task: 'str@pb', title: 'Т', questions: Q(5) }]).data).asks === 'Вас ждёт 1 задача, в ней 5 вопросов');
  ok('шапка: задачи без вопросов', heroSummary(snap([{ id: 'd1', task: 'str@pb', title: 'Т' }, { id: 'd2', task: 'str@pb', title: 'Т' }]).data).asks === 'Вас ждут 2 задачи');
  ok('шапка: 5 задач, 21 вопрос', heroSummary(snap([1, 2, 3, 4, 5].map((i) => ({ id: 'd' + i, task: 'str@pb', title: 'Т', questions: Q(i === 1 ? 20 : i === 2 ? 1 : 0) }))).data).asks === 'Вас ждут 5 задач, в них 21 вопрос');
  ok('шапка: вопросов нет', heroSummary(snap([]).data).asks === 'Вопросов к вам нет');
  const w = snap([], [{ id: 'des@pa', project: 'pa', person: 'des', state: 'working', title: 'Т' }, { id: 'buy@pa', project: 'pa', person: 'buy', state: 'working', title: 'Т' }, { id: 'buy@pb', project: 'pb', person: 'buy', state: 'working', title: 'Т' }, { id: 'str@pb', project: 'pb', person: 'str', state: 'queued', title: 'Т' }]);
  ok('шапка: работают двое, человек не повторяется', heroSummary(w.data).work === 'Работают: Дизайнер, Байер', heroSummary(w.data).work);
  ok('шапка: работает один', heroSummary(snap([], [{ id: 'des@pa', project: 'pa', person: 'des', state: 'working', title: 'Т' }]).data).work === 'Работает: Дизайнер');
  const cards = askCards(n.data);
  ok('карточки: проект именем, кто спросил, с какого числа', cards.length === 2 && cards[0].project === 'Продажи агентства' && cards[0].who === 'Стратег' && cards[0].since === 'с 22.12' && cards[0].questions.length === 5 && cards[0].floor === 'pb', JSON.stringify(cards[0]).slice(0, 200));
  ok('«ещё N»', moreQuestions(3) === 'ещё 3 вопроса' && moreQuestions(1) === 'ещё 1 вопрос' && moreQuestions(6) === 'ещё 6 вопросов');
}

// --- короткое имя на плашке
for (const [name, short] of [['7Studio — онбординг (запуск агентством)', '7Studio'], ['QRX — онбординг (запуск агентством)', 'QRX'], ['ORBITA — наблюдение (другой ИИ)', 'ORBITA'], ['Svitlyna — фотограф (полный цикл)', 'Svitlyna'], ['Крамничка пряничків — запуск и аналитика', 'Крамничка пряничків'], ['Продажи агентства', 'Продажи агентства'], ['Сайт (новый)', 'Сайт'], ['Сайт(новый)', 'Сайт'], ['Альфа - бета', 'Альфа'], ['Санкт-Петербург', 'Санкт-Петербург'], ['(черновик)', '(черновик)'], ['— тире в начале', '— тире в начале']])
  ok(`короткое имя: ${name}`, shortName(name) === short, shortName(name));
{
  const s = base();
  s.projects = [{ id: 'p1', name: 'Крамничка пряничків — запуск и аналитика', short: 'Крамничка прянички' }];
  s.tasks = []; s.decisions = [];
  ok('normalize: обрезанное short из старого снимка заменяется целым', normalize(s).data.projects[0].short === 'Крамничка пряничків');
}
ok('узкий экран: обрезка по границе слова', clipWords('Крамничка пряничків', 12) === 'Крамничка…' && clipWords('Продажи агентства', 12) === 'Продажи…');
ok('узкий экран: короткое и одно длинное слово не трогаем', clipWords('ORBITA', 12) === 'ORBITA' && clipWords('Сверхдлинноеназвание', 12) === 'Сверхдлинноеназвание' && clipWords('Очень длинное название проекта', 20) === 'Очень длинное…');

// --- номер задачи в заголовке
const sr = (t) => { const r = splitRef(t); return r.text + '|' + r.ref; };
ok('номер после слова: убран', sr('Тест $300 принят: добавить к вопросам HON-47 зачёт $50 и тексты теста') === 'Тест $300 принят: добавить к вопросам зачёт $50 и тексты теста|HON-47', sr('Тест $300 принят: добавить к вопросам HON-47 зачёт $50 и тексты теста'));
ok('номер в конце после слова: убран', sr('Продажи 7 дней: получить у владельца решения по плану HON-46') === 'Продажи 7 дней: получить у владельца решения по плану|HON-46');
ok('номер в начале с двоеточием', sr('HON-12: согласовать бюджет') === 'согласовать бюджет|HON-12');
ok('номер в скобках', sr('Согласовать бюджет (HON-12)') === 'Согласовать бюджет|HON-12' && sr('Согласовать (HON-12) бюджет') === 'Согласовать бюджет|HON-12');
ok('номер в конце после запятой', sr('Согласовать бюджет, HON-12') === 'Согласовать бюджет|HON-12');
ok('перед знаком препинания', sr('Ответить на вопрос HON-9, потом закрыть') === 'Ответить на вопрос, потом закрыть|HON-9');
ok('после предлога: как есть', sr('Получить решения по HON-46') === 'Получить решения по HON-46|');
ok('после союза: как есть', sr('Закрыть план и HON-46') === 'Закрыть план и HON-46|');
ok('два номера: как есть', sr('Свести HON-46 с HON-47') === 'Свести HON-46 с HON-47|');
ok('только номер: как есть', sr('HON-46') === 'HON-46|');
ok('без номера и мусор', sr('Обычный заголовок') === 'Обычный заголовок|' && sr(null) === '|' && sr('COVID-19x тест') === 'COVID-19x тест|');

// --- лёгкая версия: ES5 без стрелок, let/const и обратных кавычек
const stripComments = (s) => s.split('\n').filter((l) => !/^\s*\/\//.test(l)).join('\n');
const liteSrc = readFileSync(new URL('../lite.src.html', import.meta.url), 'utf8');
const scripts = [...liteSrc.matchAll(/<script>([\s\S]*?)<\/script>/g)].map((m) => m[1]).join('\n');
const inserted = [readFileSync(new URL('../js3d/live.js', import.meta.url), 'utf8'), readFileSync(new URL('../js3d/model.js', import.meta.url), 'utf8')].join('\n');
for (const [name, src] of [['lite.src.html скрипт', scripts], ['js3d/live.js и model.js (вставки)', inserted]]) {
  const code = stripComments(src);
  ok(`${name}: нет =>`, !code.includes('=>'));
  ok(`${name}: нет let`, !/\blet\s/.test(code));
  ok(`${name}: нет const`, !/\bconst\s/.test(code));
  ok(`${name}: нет обратных кавычек`, !code.includes('`'));
}
ok('lite.src.html содержит /*LIVE*/', liteSrc.includes('/*LIVE*/'));

console.log(fail ? `ПРОВАЛЕНО: ${fail}` : 'все проверки прошли');
process.exitCode = fail ? 1 : 0;
