#!/usr/bin/env python3
"""Снимок задач Paperclip -> data.json и data.js для страницы башни.

Только stdlib, python3.9+, работает на Windows. Ключ API никогда не печатается
и не пишется в файлы. Поля Paperclip, которых нет в ТЗ, помечены «допущение».

CLI: snapshot.py [--env ФАЙЛ] [--out ПАПКА] [--public]
"""
import argparse
import datetime
import hashlib
import json
import os
import re
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TIMEOUT = 20
ENV_KEYS = ('PAPERCLIP_API_URL', 'PAPERCLIP_API_KEY', 'PAPERCLIP_COMPANY_ID')
ISSUE_STATUSES = ('backlog', 'todo', 'in_progress', 'in_review', 'done', 'blocked', 'cancelled')
MAX_PEOPLE_PER_FLOOR = 11
PALETTE = ['#e2512a', '#2f6f8f', '#c2557a', '#3a9a8a', '#d2a23a', '#c46a45', '#7a5ca8', '#4f8a3c']
NO_PROJECT_ID = 'pnone'  # допущение: id синтетического этажа «Без проекта»
NO_PROJECT_NAME = 'Без проекта'
MANAGER_ID = 'lead'  # синтетический менеджер из ТЗ
DECISION_WHY = 'Ждёт ответа владельца'
RANK = {'waiting': 0, 'error': 1, 'working': 2, 'blocked': 3}
# сутки («Закрыто сегодня», since, generatedAt) — по Киеву, не по часам машины
KYIV_ZONE = 'Europe/Kyiv'
KYIV_ZONE_ALT = 'Europe/Kiev'

# kit -> слова для поиска в имени/title (порядок важен; ё приводится к е)
KIT_WORDS = [
    ('teamlead', ['тимлид', 'teamlead', 'team lead']),
    ('strategist', ['стратег', 'strategist']),
    ('buyer', ['байер', 'buyer']),
    ('reports', ['аналитик отчет', 'reports']),
    ('designer', ['дизайнер', 'designer']),
    ('copywriter', ['копирайтер', 'copywriter']),
    ('creatives', ['аналитик креатив', 'creatives']),
    ('intel', ['разведчик', 'intel']),
    ('scout', ['скаут', 'scout']),
    ('presale', ['пресейл', 'presale']),
    # допущение: «Сторож кабинетов» из demo.json тоже guard
    ('guard', ['охран', 'guard', 'сторож']),
]
KIT_RU = {
    'teamlead': 'Тимлид', 'strategist': 'Стратег', 'buyer': 'Байер',
    'reports': 'Аналитик отчётов', 'designer': 'Дизайнер', 'copywriter': 'Копирайтер',
    'creatives': 'Аналитик креативов', 'intel': 'Аналитик-разведчик', 'scout': 'Скаут заявок',
    'presale': 'Пресейл', 'guard': 'Сторож кабинетов',
}

_COLOR_RE = re.compile(r'#[0-9a-fA-F]{6}')
_CTRL_RE = re.compile('[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\u200b-\u200f\u2028\u2029\ufeff\ue000\ue001]')
_DATE_RE = re.compile(r'\b\d{4}-\d{2}-\d{2}\b|\b\d{1,2}\.\d{1,2}\.\d{4}\b')
_PLACE_RE = re.compile('\ue000([a-j]+)\ue001')
_URL_RE = re.compile(r'(?:https?://|www\.)\S+', re.I)
_EMAIL_RE = re.compile(r'[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}')
_UUID_RE = re.compile(r'[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}')
_TOKEN_RE = re.compile(r'\b(?:sk|pcp)[-_][A-Za-z0-9_\-]{6,}')
_MIX_RE = re.compile(r'[A-Za-z0-9_\-]{24,}')
_PHONE_RE = re.compile(r'\+?\d(?:[ ().\-]?\d){6,}')


class SnapError(Exception):
    """Ошибка для человека. Текст не содержит ключа API."""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Редиректы не ходим: ключ не должен уйти на другой хост."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_OPENER = urllib.request.build_opener(_NoRedirect)


# ---------- разбор входа ----------

def _items(x):
    """Список словарей; всё остальное пропускаем."""
    if not isinstance(x, list):
        return []
    return [i for i in x if isinstance(i, dict)]


def _sid(v):
    """id как строка; допущение: числа тоже id."""
    if isinstance(v, bool):
        return None
    if isinstance(v, str):
        s = v.strip()
        return s or None
    if isinstance(v, int):
        return str(v)
    return None


def _lower(v):
    return v.strip().lower() if isinstance(v, str) else ''


def _norm(text):
    return text.lower().replace('ё', 'е')


def _h(raw):
    return hashlib.sha1(raw.encode('utf-8')).hexdigest()


def _pid(prefix, raw):
    return prefix + _h(raw)[:10]


def _parse_ts(v):
    """Время как aware datetime. Допущение: без часового пояса — UTC; числа — epoch (сек или мс)."""
    if isinstance(v, bool):
        return None
    try:
        if isinstance(v, (int, float)):
            x = float(v)
            if x > 1e11:
                x /= 1000.0
            return datetime.datetime.fromtimestamp(x, datetime.timezone.utc)
        if isinstance(v, str) and v.strip():
            s = v.strip()
            if s[-1:] in ('Z', 'z'):
                s = s[:-1] + '+00:00'
            d = datetime.datetime.fromisoformat(s)
            if d.tzinfo is None:
                d = d.replace(tzinfo=datetime.timezone.utc)
            return d
    except (ValueError, OverflowError, OSError):
        return None
    return None


def _load_zone():
    """zoneinfo Киева; None, если базы поясов нет (Windows без tzdata) — тогда формула EET."""
    try:
        import zoneinfo
    except ImportError:
        return None
    for name in (KYIV_ZONE, KYIV_ZONE_ALT):
        try:
            return zoneinfo.ZoneInfo(name)
        except Exception:  # нет базы или нет такой зоны
            continue
    return None


_ZONE = _load_zone()


def _last_sunday(year, month):
    nxt = datetime.date(year + (month == 12), month % 12 + 1, 1)
    d = nxt - datetime.timedelta(days=1)
    while d.weekday() != 6:
        d -= datetime.timedelta(days=1)
    return d


def _eet_offset(utc):
    """Запасная формула Киева: EET +2, летом +3 с последнего вс марта 01:00 UTC до последнего вс октября 01:00 UTC."""
    utc_tz = datetime.timezone.utc
    start = datetime.datetime.combine(_last_sunday(utc.year, 3), datetime.time(1), tzinfo=utc_tz)
    end = datetime.datetime.combine(_last_sunday(utc.year, 10), datetime.time(1), tzinfo=utc_tz)
    return datetime.timedelta(hours=3 if start <= utc < end else 2)


def _to_kyiv(d):
    """Киевское время (aware). Naive считается UTC, как в _parse_ts. Не зависит от TZ машины."""
    if d.tzinfo is None:
        d = d.replace(tzinfo=datetime.timezone.utc)
    utc = d.astimezone(datetime.timezone.utc)
    if _ZONE is not None:
        return utc.astimezone(_ZONE)
    return utc.astimezone(datetime.timezone(_eet_offset(utc)))


def _ts(d):
    return d.timestamp() if d is not None else 0.0


def _since(d, today):
    """«с ЧЧ:ММ» если сегодня по Киеву, иначе «с ДД.ММ»; нет даты — пусто."""
    if d is None:
        return ''
    loc = _to_kyiv(d)
    if loc.date() == today:
        return 'с ' + loc.strftime('%H:%M')
    return 'с ' + loc.strftime('%d.%m')


def _classify(name, title):
    """kit по имени, потом по title; не опознан = reports."""
    for text in (name, title):
        t = _norm(text) if isinstance(text, str) else ''
        if not t:
            continue
        for kit, words in KIT_WORDS:
            if any(w in t for w in words):
                return kit
    return 'reports'


def _short(name):
    """Короткое имя для плашки этажа: часть до « — » или до скобки, целиком, регистр как есть."""
    s = ' '.join(name.split())
    m = re.search(r' [—–-] | ?\(', s)
    out = s[:m.start()].rstrip(' ,;:') if m and m.start() > 0 else s
    return out or s


def _mode(name):
    """Режим проекта по названию: «наблюдение» = watch. Нет сведений = пусто (страница режим не показывает)."""
    return 'watch' if 'наблюд' in (name if isinstance(name, str) else '').lower() else ''


def _clean(text, limit):
    """Текст для вывода: без управляющих, почта/телефон/URL/токены/UUID вырезаются, даты не трогаем."""
    if not isinstance(text, str):
        return ''
    s = text.replace('\t', ' ').replace('\n', ' ').replace('\r', ' ')
    s = _CTRL_RE.sub('', s)
    dates = []

    def keep_date(m):
        dates.append(m.group(0))
        return '\ue000' + ''.join(chr(97 + int(c)) for c in str(len(dates) - 1)) + '\ue001'

    def mix(m):
        t = m.group(0)
        if re.search(r'[A-Za-z]', t) and re.search(r'\d', t):
            return '[вырезано]'
        return t

    s = _DATE_RE.sub(keep_date, s)
    s = _URL_RE.sub('[ссылка]', s)
    s = _EMAIL_RE.sub('[почта]', s)
    s = _UUID_RE.sub('[вырезано]', s)
    s = _TOKEN_RE.sub('[вырезано]', s)
    s = _MIX_RE.sub(mix, s)
    s = _PHONE_RE.sub('[номер]', s)
    s = _PLACE_RE.sub(lambda m: dates[int(''.join(str(ord(c) - 97) for c in m.group(1)))], s)
    s = re.sub(r'\s+', ' ', s).strip()
    return s[:limit]


def _responder_name(v):
    """responder может быть строкой или объектом: берём первое непустое name/label/type."""
    if isinstance(v, dict):
        for k in ('name', 'label', 'type'):
            if isinstance(v.get(k), str) and v[k].strip():
                return v[k]
        return ''
    return v


def _board_asks(it):
    """Ждёт владельца: в reviewAttention.paths есть kind=interaction и responder=Board (без регистра).
    Любой мусор в этих полях — «не ждёт»."""
    ra = it.get('reviewAttention')
    paths = ra.get('paths') if isinstance(ra, dict) else None
    if not isinstance(paths, list):
        return False
    for p in paths:
        if not isinstance(p, dict) or _lower(p.get('kind')) != 'interaction':
            continue
        if _lower(_responder_name(p.get('responder'))) == 'board':
            return True
    return False


MAX_QUESTIONS = 20
MAX_OPTIONS = 8
_QNUM_RE = re.compile(r'^\s*\d{1,2}[.)]\s+')


def _questions(interactions):
    """Вопросы владельцу из ответа GET /issues/{id}/interactions.
    Берём только status=pending и только payload.questions[]: prompt (без номера «1. » в начале),
    options[].label и пометку recommended. helpText, описания и тексты писем не берём.
    Допущение о форме: recommended — true у варианта либо id/value/label варианта в поле recommended вопроса."""
    if isinstance(interactions, dict):
        interactions = next((interactions[k] for k in ('interactions', 'data', 'items')
                             if isinstance(interactions.get(k), list)), None)
    out = []
    for it in _items(interactions):
        if _lower(it.get('status')) != 'pending':
            continue
        payload = it.get('payload')
        for q in _items(payload.get('questions') if isinstance(payload, dict) else None):
            raw = q.get('prompt')
            prompt = _clean(_QNUM_RE.sub('', raw), 300) if isinstance(raw, str) else ''
            if not prompt or len(out) >= MAX_QUESTIONS:
                continue
            rec = q.get('recommended')
            opts = []
            for o in _items(q.get('options'))[:MAX_OPTIONS]:
                label = _clean(o.get('label'), 160)
                if not label:
                    continue
                item = {'label': label}
                if o.get('recommended') is True or (
                        isinstance(rec, str) and rec and rec in (o.get('id'), o.get('value'), o.get('label'))):
                    item['recommended'] = True
                opts.append(item)
            out.append({'prompt': prompt, 'options': opts})
    return out


def _blockers_n(it):
    # допущение о форме: blockerAttention — объект с целым unresolvedBlockerCount; других полей не берём
    ba = it.get('blockerAttention')
    n = ba.get('unresolvedBlockerCount') if isinstance(ba, dict) else None
    if isinstance(n, bool) or not isinstance(n, int):
        return 0
    return max(n, 0)


def _public_title(state, kind):
    if state == 'error':
        return 'Ошибка в задаче'
    if state == 'blocked':
        return 'Задача заблокирована'
    if kind == 'review':
        return 'Проверяет задачу'
    if state == 'waiting':
        return 'Ждёт решения'
    return 'Задача в работе'


# ---------- сборка выхода (чистая функция) ----------

def build(agents, projects, issues, now, public=False, interactions=None):
    """Строит выход. agents/projects/issues — списки словарей Paperclip (допущение по полям).
    interactions — словарь {id задачи: ответ /issues/{id}/interactions} или функция id -> ответ.
    Спрашивается только для задач, ждущих Board, и никогда при public."""
    if interactions is None or public:
        ask = lambda iid: None
    elif callable(interactions):
        ask = interactions
    else:
        ask = interactions.get
    today = _to_kyiv(now).date()

    # агенты. допущение: role = name (до 40), если name пуст — title, иначе «Агент»
    raw_agents = {}
    for a in _items(agents):
        raw = _sid(a.get('id'))
        if raw is None or raw in raw_agents:
            continue
        name_src = a['name'] if isinstance(a.get('name'), str) else ''
        title_src = a['title'] if isinstance(a.get('title'), str) else ''
        status = _lower(a.get('status'))
        role = _clean(name_src or title_src, 40) or 'Агент'
        raw_agents[raw] = {
            'pid': _pid('a', raw),
            'role': role,
            'kit': _classify(name_src, title_src),
            'status': status,
            'terminated': status == 'terminated',
            # допущение: ceo — поле role у агента Paperclip
            'ceo': _lower(a.get('role')) == 'ceo',
            'sort': (role.lower(), raw),
        }

    # менеджер: тимлид, иначе ceo (живые), иначе синтетический.
    # допущение: уволенные менеджером не становятся
    live = sorted((r for r in raw_agents.values() if not r['terminated']), key=lambda r: r['sort'])
    mgr = next((r for r in live if r['kit'] == 'teamlead'), None)
    if mgr is None:
        mgr = next((r for r in live if r['ceo']), None)
    if mgr is None:
        mgr = {'pid': MANAGER_ID, 'role': 'Тимлид', 'kit': 'teamlead', 'status': '',
               'terminated': False, 'ceo': False, 'sort': ('тимлид', '')}
    # допущение: менеджер всегда kit teamlead
    mgr = dict(mgr, kit='teamlead')
    MGR = mgr['pid']
    people_info = {r['pid']: r for r in raw_agents.values()}
    people_info[MGR] = mgr

    # проекты
    proj_map = {}
    for p in _items(projects):
        raw = _sid(p.get('id'))
        if raw is None or raw in proj_map:
            continue
        status = _lower(p.get('status'))
        color = p.get('color')
        if not (isinstance(color, str) and _COLOR_RE.fullmatch(color)):
            color = None
        proj_map[raw] = {
            'pid': _pid('p', raw),
            'raw': raw,
            'name': _clean(p.get('name'), 140) or 'Проект',
            # допущение: архив = непустой archivedAt
            'active': not p.get('archivedAt') and status not in ('completed', 'cancelled'),
            'color': color,
        }

    def owner_person(agent, creator):
        for raw in (agent, creator):
            if raw is not None and raw in raw_agents:
                return raw_agents[raw]['pid']
        return MGR

    # задачи
    recs = []
    done = 0
    unknown = 0
    for it in _items(issues):
        if it.get('hiddenAt'):
            continue
        st = _lower(it.get('status'))
        if st not in ISSUE_STATUSES:
            unknown += 1
            continue
        if st == 'done':
            # допущение: дата закрытия = completedAt, иначе updatedAt
            d = _parse_ts(it.get('completedAt')) or _parse_ts(it.get('updatedAt'))
            if d is not None and _to_kyiv(d).date() == today:
                done += 1
            continue
        iid = _sid(it.get('id'))
        if iid is None or st in ('backlog', 'cancelled'):
            continue
        user = _sid(it.get('assigneeUserId'))
        agent = _sid(it.get('assigneeAgentId'))
        creator = _sid(it.get('createdByAgentId'))
        # ждёт владельца по reviewAttention (правило 1); у таких задач assigneeUserId пустой
        board = st in ('in_review', 'todo', 'in_progress', 'blocked') and _board_asks(it)
        if st == 'todo' and user is None and not board:
            continue
        proj_raw = _sid(it.get('projectId'))
        proj_key = proj_raw if proj_raw in proj_map else None
        title = _clean(it.get('title'), 140) or 'Задача'
        updated = _parse_ts(it.get('updatedAt'))
        started = _parse_ts(it.get('startedAt'))
        blockers = 0
        if board:
            kind, state = 'wait', 'waiting'
            person = owner_person(agent, creator)
            since_dt = updated
        elif st == 'in_review' and user is None:
            kind, state, person = 'review', 'working', MGR
            title = _clean('Проверяет: ' + title, 140)
            since_dt = updated
        elif st == 'blocked' and user is None:
            # правило 2: blocked без Board и без assigneeUserId — на этаже исполнителя, без решения
            kind, state = 'blocked', 'blocked'
            person = owner_person(agent, creator)
            since_dt = updated
            blockers = _blockers_n(it)
        elif user is not None:
            kind, state = 'wait', 'waiting'
            person = owner_person(agent, creator)
            since_dt = updated
        elif st == 'in_progress' and agent in raw_agents:
            kind = 'working'
            state = 'error' if raw_agents[agent]['status'] == 'error' else 'working'
            person = raw_agents[agent]['pid']
            # допущение: since задачи — startedAt, иначе updatedAt
            since_dt = started or updated
        else:
            # допущение: in_progress без агента и без владельца не показываем (вопрос в отчёте)
            continue
        recs.append({'iid': iid, 'kind': kind, 'state': state, 'person': person, 'blockers': blockers, 'board': board,
                     'proj': proj_key, 'title': title, 'updated': updated, 'since_dt': since_dt})

    # группы: этаж + человек
    by_proj = {}
    for r in recs:
        pk = proj_map[r['proj']]['pid'] if r['proj'] is not None else NO_PROJECT_ID
        by_proj.setdefault(pk, {}).setdefault(r['person'], []).append(r)

    kept = []  # (pk, person, state, main, rs)
    for pk, persons in by_proj.items():
        items = []
        for person, rs in persons.items():
            state = min((r['state'] for r in rs), key=lambda s: RANK[s])
            cands = [r for r in rs if r['state'] == state]
            main = max(cands, key=lambda r: (_ts(r['updated']), r['iid']))
            items.append((person, state, main, rs))
        mgr_items = [x for x in items if x[0] == MGR]
        # допущение: лимит 11 без менеджера; сначала waiting, потом error, потом working; свежее раньше
        others = sorted((x for x in items if x[0] != MGR),
                        key=lambda x: (RANK[x[1]], -_ts(x[2]['updated']), x[0]))
        for x in mgr_items + others[:MAX_PEOPLE_PER_FLOOR]:
            kept.append((pk,) + x)

    used = {k[0] for k in kept}
    plist = [p for p in proj_map.values() if p['active'] or p['pid'] in used]
    plist.sort(key=lambda p: (p['name'], p['raw']))
    order = [{'pid': p['pid'], 'name': p['name'], 'color': p['color']} for p in plist]
    if NO_PROJECT_ID in used:
        order.append({'pid': NO_PROJECT_ID, 'name': NO_PROJECT_NAME, 'color': None})
    pindex = {p['pid']: i for i, p in enumerate(order)}
    out_projects = []
    for i, p in enumerate(order):
        name = 'Проект %d' % (i + 1) if public else p['name']
        out_projects.append({
            'id': p['pid'], 'name': name, 'short': _short(name), 'lead': '',
            'accent': p['color'] or PALETTE[i % len(PALETTE)],
        })
        # режим в Paperclip не хранится: берём только явное «наблюдение» из названия, иначе не пишем вовсе
        mode = '' if public else _mode(p['name'])
        if mode:
            out_projects[-1]['mode'] = mode

    kept.sort(key=lambda k: (pindex[k[0]], k[1] != MGR, RANK[k[2]], k[1]))
    tasks_out = []
    dec = []
    for pk, person, state, main, rs in kept:
        tid = '%s@%s' % (person, pk)
        title = _public_title(state, main['kind']) if public else main['title']
        parts = []
        if main['kind'] == 'blocked' and main['blockers']:
            parts.append('Блокеров: %d' % main['blockers'])
        if len(rs) > 1:
            parts.append('Ещё задач: %d' % (len(rs) - 1))
        tasks_out.append({
            'id': tid, 'project': pk, 'person': person, 'state': state, 'title': title,
            'detail': ' · '.join(parts),
            'last': '', 'since': _since(main['since_dt'], today),
        })
        for r in rs:
            if r['kind'] != 'wait':
                continue
            d = {
                'id': 'd' + _h(r['iid'])[:10], 'task': tid,
                'title': 'Ждёт решения' if public else r['title'],
                'why': DECISION_WHY, 'since': _since(r['updated'], today),
            }
            qs = _questions(ask(r['iid'])) if r['board'] and not public else []
            if qs:
                d['questions'] = qs
            dec.append((-_ts(r['updated']), r['iid'], d))
    dec.sort(key=lambda x: (x[0], x[1]))
    decisions_out = [d for _, _, d in dec]

    # люди: менеджер, все живые агенты и уволенные с показанными задачами
    person_ids = {MGR} | {k[1] for k in kept}
    person_ids |= {r['pid'] for r in raw_agents.values() if not r['terminated']}
    people_out = []
    for pid in person_ids:
        info = people_info[pid]
        item = {'id': pid, 'role': KIT_RU.get(info['kit'], 'Агент') if public else info['role'],
                'kit': info['kit']}
        if pid == MGR:
            item['manager'] = True
        people_out.append(item)
    people_out.sort(key=lambda x: (not x.get('manager', False), x['role'].lower(), x['id']))

    return {
        'generatedAt': _to_kyiv(now).isoformat(timespec='seconds'),
        'doneToday': done,
        'unknown': unknown,
        'public': bool(public),
        'projects': out_projects,
        'people': people_out,
        'tasks': tasks_out,
        'decisions': decisions_out,
    }


# ---------- окружение, сеть, запись ----------

def _load_env(path):
    try:
        with open(path, encoding='utf-8-sig') as f:
            text = f.read()
    except OSError:
        raise SnapError('нет файла окружения: %s' % path)
    env = {}
    for line in text.splitlines():
        s = line.strip()
        if not s or s.startswith('#') or '=' not in s:
            continue
        k, v = s.split('=', 1)
        k = k.strip()
        v = v.strip()
        if v[:1] in ('"', "'"):
            end = v.find(v[0], 1)
            v = v[1:end] if end > 0 else v[1:]
        elif ' #' in v:
            v = v.split(' #', 1)[0].rstrip()
        env[k] = v
    missing = [k for k in ENV_KEYS if not env.get(k)]
    if missing:
        raise SnapError('в файле окружения нет: ' + ', '.join(missing))
    return env


def _api_root(url):
    url = url.rstrip('/')
    if not re.match(r'https?://', url, re.I):
        raise SnapError('PAPERCLIP_API_URL должен начинаться с http:// или https://')
    return url if url.endswith('/api') else url + '/api'


def _get_json(root, path, key, what):
    req = urllib.request.Request(root + path, method='GET', headers={
        'Authorization': 'Bearer ' + key, 'Accept': 'application/json'})
    try:
        with _OPENER.open(req, timeout=TIMEOUT) as resp:
            body = resp.read()
    except urllib.error.HTTPError as e:
        if 300 <= e.code < 400:
            raise SnapError('%s: редирект отклонён (HTTP %d)' % (what, e.code))
        raise SnapError('%s: HTTP %d' % (what, e.code))
    except Exception as e:  # сеть/таймаут; текст исключения не печатаем, в нём может быть адрес
        raise SnapError('%s: сетевая ошибка (%s)' % (what, type(e).__name__))
    try:
        return json.loads(body.decode('utf-8'))
    except (UnicodeDecodeError, ValueError):
        raise SnapError('%s: ответ не JSON' % what)


def _as_list(data, what):
    """Список, либо объект с ключом data/items/issues."""
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        for k in ('data', 'items', 'issues'):
            if isinstance(data.get(k), list):
                return data[k]
    raise SnapError('%s: неожиданный тип ответа' % what)


def _scrub(obj, key):
    if isinstance(obj, dict):
        return {k: _scrub(v, key) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_scrub(v, key) for v in obj]
    if isinstance(obj, str) and key and key in obj:
        return obj.replace(key, '[вырезано]')
    return obj


def _render(obj):
    text = json.dumps(obj, ensure_ascii=False, indent=1)
    for a, b in (('<', '\\u003c'), ('>', '\\u003e'), ('&', '\\u0026'),
                 ('\u2028', '\\u2028'), ('\u2029', '\\u2029')):
        text = text.replace(a, b)
    return text


def _write_atomic(path, text):
    folder = os.path.dirname(os.path.abspath(path))
    fd, tmp = tempfile.mkstemp(dir=folder, prefix='.snap-', suffix='.part')
    try:
        with os.fdopen(fd, 'w', encoding='utf-8', newline='\n') as f:
            f.write(text)
        for i in range(5):
            try:
                os.replace(tmp, path)
                tmp = None
                return
            except PermissionError:
                if i == 4:
                    raise
                time.sleep(0.3)
    finally:
        if tmp is not None and os.path.exists(tmp):
            os.remove(tmp)


def main(argv=None):
    ap = argparse.ArgumentParser(description='Снимок задач Paperclip для башни')
    ap.add_argument('--env', help='файл KEY=VALUE (по умолчанию HONOR_ENV или .env рядом с репо)')
    ap.add_argument('--out', help='папка выхода (по умолчанию <репо>/dist)')
    ap.add_argument('--public', action='store_true', help='обезличенный вариант')
    args = ap.parse_args(argv)
    env_path = args.env or os.environ.get('HONOR_ENV') or os.path.join(REPO, '.env')
    out_dir = args.out or os.path.join(REPO, 'dist')
    try:
        env = _load_env(env_path)
        key = env['PAPERCLIP_API_KEY']
        root = _api_root(env['PAPERCLIP_API_URL'])
        company = urllib.parse.quote(env['PAPERCLIP_COMPANY_ID'], safe='')
        agents = _as_list(_get_json(root, '/companies/%s/agents' % company, key, 'агенты'), 'агенты')
        projects = _as_list(_get_json(root, '/companies/%s/projects' % company, key, 'проекты'), 'проекты')
        issues = _as_list(_get_json(root, '/companies/%s/issues?limit=1000' % company, key, 'задачи'), 'задачи')
        missed = []

        def interactions(iid):
            # вопросы владельцу: одна задача не ответила — снимок всё равно пишем, у неё останется название
            try:
                return _get_json(root, '/issues/%s/interactions' % urllib.parse.quote(iid, safe=''), key, 'вопросы')
            except SnapError:
                missed.append(iid)
                return None

        data = build(agents, projects, issues, datetime.datetime.now().astimezone(), public=args.public,
                     interactions=None if args.public else interactions)
        if missed:
            print('Вопросы не прочитаны у задач: %d' % len(missed), file=sys.stderr)
    except SnapError as e:
        print('Снимок не обновлён: %s' % e, file=sys.stderr)
        return 1
    data = _scrub(data, key)
    text = _render(data)
    if key and key in text:
        text = text.replace(key, '[вырезано]')
    try:
        os.makedirs(out_dir, exist_ok=True)
        _write_atomic(os.path.join(out_dir, 'data.json'), text)
        _write_atomic(os.path.join(out_dir, 'data.js'), 'window.HONOR_DATA=' + text + ';\n')
    except OSError as e:
        print('Не записал файлы: %s' % type(e).__name__, file=sys.stderr)
        return 1
    print('Готово: этажей %d, задач %d, решений %d -> %s' % (
        len(data['projects']), len(data['tasks']), len(data['decisions']), out_dir))
    return 0


if __name__ == '__main__':
    sys.exit(main())
