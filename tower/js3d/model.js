// Модель данных: проекты, люди, задачи. Написано на старом JS без зависимостей:
// этот же файл вставляется в лёгкую версию для старых планшетов.
// Этаж = проект. На этаже стоят все, у кого есть незакрытая задача по проекту, и всегда менеджер.
export var MODE_LABEL = { run: 'ведём', watch: 'только наблюдаем', launch: 'запуск' };
export var STATE_LABEL = { working: 'работает', queued: 'в очереди', idle: 'на месте', waiting: 'ждёт вашего «да»', error: 'ошибка', blocked: 'заблокировано' };
export var MAX_ASKS = 2;

export function personOf(data, id) {
  for (var i = 0; i < data.people.length; i++) if (data.people[i].id === id) return data.people[i];
  return null;
}
export function managerOf(data) {
  for (var i = 0; i < data.people.length; i++) if (data.people[i].manager) return data.people[i];
  return data.people[0];
}
// Этажи сверху вниз: зал решений владельца, потом проекты по порядку из данных. Архивные проекты не показываем.
export function derive(data) {
  var floors = [], mgr = managerOf(data), i, j, p, t, who, list, hasMgr;
  floors.push({
    id: 'hall', hall: true, name: 'Зал решений', short: 'Зал решений', mode: '', accent: '#2f5d4f',
    lead: 'Сюда сходится всё, что ждёт вашего «да».',
    agents: [{ id: 'owner', pid: 'owner', role: 'Владелец', kit: 'owner', state: 'idle', title: '', detail: '', last: '', since: '' }]
  });
  for (i = 0; i < data.projects.length; i++) {
    p = data.projects[i];
    if (p.archived) continue;
    list = []; hasMgr = false;
    for (j = 0; j < data.tasks.length; j++) {
      t = data.tasks[j];
      if (t.project !== p.id) continue;
      who = personOf(data, t.person);
      if (!who) continue;
      if (who.id === mgr.id) hasMgr = true;
      list.push({ id: t.id, pid: who.id, role: who.role, kit: who.kit, manager: who.id === mgr.id, state: t.state, title: t.title, detail: t.detail || '', last: t.last || '', since: t.since || '' });
    }
    if (!hasMgr) list.push({ id: mgr.id + '@' + p.id, pid: mgr.id, role: mgr.role, kit: mgr.kit, manager: true, state: 'idle', title: 'Присматривает за проектом', detail: 'Открытых задач по проекту нет. Менеджер на месте и ждёт новостей.', last: '', since: '' });
    list.sort(function (a, b) { return (a.manager ? 1 : 0) - (b.manager ? 1 : 0); });
    floors.push({ id: p.id, name: p.name, short: p.short || p.name, mode: p.mode, accent: p.accent || '#e2512a', lead: p.lead || '', agents: list });
  }
  return floors;
}
// Счётчики считают людей, а не фигурки: один человек может стоять на нескольких этажах.
export function counts(data) {
  var busy = {}, n = 0, i, projects = 0, id;
  for (i = 0; i < data.tasks.length; i++) if (data.tasks[i].state === 'working') busy[data.tasks[i].person] = 1;
  for (id in busy) n++;
  for (i = 0; i < data.projects.length; i++) if (!data.projects[i].archived) projects++;
  return { projects: projects, working: n, asks: data.decisions.length };
}
export function taskOf(data, id) {
  for (var i = 0; i < data.tasks.length; i++) if (data.tasks[i].id === id) return data.tasks[i];
  return null;
}
export function decisionOf(data, taskId) {
  for (var i = 0; i < data.decisions.length; i++) if (data.decisions[i].task === taskId) return data.decisions[i];
  return null;
}
export function decide(data, id, v) {
  for (var i = 0; i < data.decisions.length; i++) if (data.decisions[i].id === id) {
    var d = data.decisions.splice(i, 1)[0], t = taskOf(data, d.task);
    if (t) { t.state = 'working'; t.title = d[v].task; t.detail = v === 'yes' ? 'Вы сказали «да». Работа идёт дальше.' : 'Вы сказали «нет». Переделывает.'; t.last = d[v].last; t.since = 'только что'; }
    return t;
  }
  return null;
}
// Событие демо-жизни: open (новая задача, человек приходит на этаж), close (задача закрыта, уходит),
// task + set (смена состояния), task + decision (нужно ваше «да»). Возвращает true, если что-то изменилось.
export function applyEvent(data, ev, loop) {
  var t, k, d;
  if (ev.once && loop > 0) return false;
  if (ev.open) {
    if (taskOf(data, ev.open.id)) return false;
    t = {}; for (k in ev.open) t[k] = ev.open[k];
    data.tasks.push(t);
    return true;
  }
  if (ev.close) {
    if (decisionOf(data, ev.close)) return false;
    for (k = 0; k < data.tasks.length; k++) if (data.tasks[k].id === ev.close) { data.tasks.splice(k, 1); return true; }
    return false;
  }
  t = taskOf(data, ev.task);
  if (!t || decisionOf(data, t.id)) return false;
  if (ev.decision) {
    if (data.decisions.length >= MAX_ASKS) return false;
    d = {}; for (k in ev.decision) d[k] = ev.decision[k];
    d.task = t.id; data.decisions.push(d); t.state = 'waiting';
  }
  if (ev.set) for (k in ev.set) t[k] = ev.set[k];
  return true;
}
