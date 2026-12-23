"""Чтение Paperclip: снимок башни (тем же build() из tools/snapshot.py) плюс полные тексты вопросов и задач."""
import datetime
import hashlib
import json
import re
import threading
import time

from . import digest, paperclip
from .snap import snapshot as S

OPEN = ('backlog', 'todo', 'in_progress', 'in_review', 'blocked')
ASKABLE = ('todo', 'in_progress', 'in_review', 'blocked')
ID_RE = re.compile(r'^[A-Za-z0-9_-]{1,80}$')
MARK_RE = re.compile(r'\s*<!-- pult:[A-Za-z0-9-]+ -->')
IMAGE_TYPES = ('image/png', 'image/jpeg', 'image/gif', 'image/webp', 'application/pdf')
CACHE_SEC = 30


def mark(key):
    return '<!-- pult:%s -->' % key


def text(v, limit=40000):
    """Полный текст для владельца: без служебных меток и управляющих знаков, переводы строк остаются."""
    if not isinstance(v, str):
        return ''
    v = MARK_RE.sub('', v.replace('\r\n', '\n'))
    return ''.join(c for c in v if c in '\n\t' or ord(c) >= 32 and not 0x202a <= ord(c) <= 0x202e)[:limit].strip()


def line(v, limit=300):
    return ' '.join(text(v, limit).split())


def sid(v):
    return S._sid(v)


def _payload_strings(v, out, depth=0):
    if isinstance(v, str):
        if v.strip():
            out.append(v)
    elif depth < 5 and isinstance(v, (list, dict)):
        for k, x in (v.items() if isinstance(v, dict) else enumerate(v)):
            if k not in ('id', 'version', 'idempotencyKey'):
                _payload_strings(x, out, depth + 1)


def file_info(a):
    aid = sid(a.get('id'))
    if not aid or not ID_RE.match(aid):
        return None
    name = line(a.get('originalFilename') or a.get('filename') or a.get('name'), 200) or 'файл'
    ctype = paperclip.content_type(name)
    size = a.get('byteSize') if isinstance(a.get('byteSize'), int) else None
    return {'id': aid, 'name': name, 'size': size, 'type': ctype, 'show': ctype in IMAGE_TYPES}


def _version(*parts):
    raw = json.dumps(parts, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(raw.encode('utf-8')).hexdigest()[:24]


def _questions(payload):
    out = []
    raw = payload.get('questions')
    for qu in raw if isinstance(raw, list) else []:
        if not isinstance(qu, dict) or not isinstance(qu.get('id'), str):
            continue
        rec = qu.get('recommended')
        opts = []
        for o in qu.get('options') if isinstance(qu.get('options'), list) else []:
            if not isinstance(o, dict) or not isinstance(o.get('id'), str):
                continue
            opts.append({'id': o['id'], 'label': line(o.get('label'), 1000) or o['id'],
                         'help': text(o.get('description') or o.get('helpText'), 2000),
                         'free': o.get('freeText') is True,
                         'recommended': o.get('recommended') is True or (isinstance(rec, str) and rec == o['id'])})
        out.append({'id': qu['id'], 'prompt': text(qu.get('prompt')), 'help': text(qu.get('helpText')),
                    'multi': qu.get('selectionMode') == 'multi', 'required': qu.get('required') is not False,
                    'allowOther': qu.get('allowOther') is True, 'options': opts})
    return out


def interaction_ask(issue, inter):
    """Вопрос из interaction. Неизвестный вид или пустые вопросы: показываем всё, что в нём есть, текстом."""
    payload = inter.get('payload') if isinstance(inter.get('payload'), dict) else {}
    kind = S._lower(inter.get('kind'))
    title = line(inter.get('title') or payload.get('title') or issue.get('title')) or 'Вопрос'
    a = {'id': sid(inter.get('id')), 'inter': sid(inter.get('id')), 'title': title,
         'version': _version(kind, inter.get('payload'), inter.get('title'), inter.get('summary')),
         'intro': text(inter.get('summary') or payload.get('description') or payload.get('intro'))}
    qs = _questions(payload) if kind == 'ask_user_questions' else []
    if qs:
        a.update(type='questions', questions=qs)
    elif kind in ('request_confirmation', 'suggest_tasks'):
        parts = [payload.get(k) for k in ('prompt', 'detailsMarkdown')]
        for t in payload.get('tasks') if isinstance(payload.get('tasks'), list) else []:
            if isinstance(t, dict):
                parts.append('- %s' % line(t.get('title'), 500))
        a.update(type='confirm', text=text('\n\n'.join(p for p in parts if isinstance(p, str))),
                 yes=line(payload.get('acceptLabel'), 80) or 'Да',
                 no=line(payload.get('rejectLabel'), 80) or 'Нет')
    else:
        found = []
        _payload_strings(inter.get('payload'), found)
        a.update(type='other', text=text('\n\n'.join(found)) or 'Вопрос без текста (вид: %s)' % (kind or '?'))
    return a


def owner_task_ask(issue):
    """Вопрос вторым способом: задача, назначенная владельцу, без interaction."""
    iid = sid(issue.get('id'))
    body = text(issue.get('description'))
    title = line(issue.get('title')) or 'Задача'
    a = {'id': 't' + iid, 'inter': None, 'title': title, 'intro': '',
         'version': _version('task', issue.get('title'), issue.get('description'))}
    parsed = digest.parse(body)
    if parsed:
        a.update(type='digest', intro=parsed['intro'], items=parsed['items'], outro=parsed['outro'])
    else:
        a.update(type='text', text=body)
    return a


def is_owner_task(issue, cfg):
    return S._lower(issue.get('status')) in ASKABLE and sid(issue.get('assigneeUserId')) == cfg['owner_user_id']


def _is_owner(p, cfg):
    return isinstance(p, dict) and p.get('type') == 'user' and sid(p.get('userId')) == cfg['owner_user_id']


def is_review(issue, cfg):
    """Приёмка: задача на этапе проверки, и проверяющий сейчас владелец."""
    if S._lower(issue.get('status')) != 'in_review':
        return False
    now = issue.get('executionState')
    if isinstance(now, dict):
        return S._lower(now.get('status')) in ('', 'pending') and _is_owner(now.get('currentParticipant'), cfg)
    policy = issue.get('executionPolicy')
    stages = policy.get('stages') if isinstance(policy, dict) else None
    return sid(issue.get('assigneeUserId')) == cfg['owner_user_id'] and any(
        isinstance(st, dict) and any(_is_owner(p, cfg) for p in st.get('participants') or [])
        for st in (stages if isinstance(stages, list) else []))


def review_ask(issue, comments):
    agent = [c for c in comments if c.get('authorAgentId')]
    last = text(max(agent, key=lambda c: str(c.get('createdAt')))['body']) if agent else ''
    now = issue.get('executionState') if isinstance(issue.get('executionState'), dict) else {}
    title = line(issue.get('title')) or 'Задача'
    return {'id': 'r' + sid(issue.get('id')), 'inter': None, 'type': 'review', 'title': 'Принять работу?', 'work': title,
            'intro': '', 'text': text(issue.get('description')), 'result': last,
            'version': _version('review', issue.get('title'), issue.get('description'), now.get('currentStageId'), last)}


def asks_of(issue, inters, cfg, comments):
    """Все открытые вопросы одной задачи. comments(id) нужен только для приёмки."""
    if S._lower(issue.get('status')) not in ASKABLE or issue.get('hiddenAt'):
        return []
    pend = [interaction_ask(issue, x) for x in inters
            if S._lower(x.get('status')) == 'pending' and ID_RE.match(sid(x.get('id')) or '')]
    if pend:
        return pend
    if is_review(issue, cfg):
        return [review_ask(issue, comments(sid(issue.get('id'))))]
    return [owner_task_ask(issue)] if is_owner_task(issue, cfg) else []


class State:
    def __init__(self, client, cfg):
        self.client = client
        self.cfg = cfg
        self.lock = threading.Lock()
        self.cache = {}      # (вид, задача) -> (updatedAt, когда, список)
        self.snap = None     # (когда, состояние)
        self.answered = lambda ask: False  # вопрос неизвестного вида, на который уже ответили комментарием

    def invalidate(self):
        with self.lock:
            self.snap = None
            self.cache.clear()

    def _cached(self, kind, issue, force, fetch):
        iid = sid(issue.get('id'))
        hit = self.cache.get((kind, iid))
        now = time.monotonic()
        if not force and hit and hit[0] == issue.get('updatedAt') and now - hit[1] < CACHE_SEC:
            return hit[2]
        try:
            val = fetch(iid)
        except paperclip.Rejected:
            val = []  # одна задача не отдала: остальные показываем
        self.cache[(kind, iid)] = (issue.get('updatedAt'), now, val)
        return val

    def get(self, max_age=4):
        with self.lock:
            if self.snap and time.monotonic() - self.snap[0] < max_age:
                return self.snap[1]
            st = self._build()
            self.snap = (time.monotonic(), st)
            return st

    def _build(self):
        c, cfg = self.client, self.cfg
        agents, projects, issues = c.agents(), c.projects(), c.issues()
        issues = [i for i in issues if ID_RE.match(sid(i.get('id')) or '') and not i.get('hiddenAt')]
        inters, shown = {}, []
        for i in issues:
            st = S._lower(i.get('status'))
            if st == 'in_review' and 'executionState' not in i:
                full = self._cached('f', i, False, lambda iid: [c.issue(iid)])  # в списке этапа проверки может не быть
                if full:
                    i = dict(i, executionState=full[0].get('executionState'), executionPolicy=full[0].get('executionPolicy'))
            if st in ASKABLE:
                hot = bool(i.get('assigneeUserId')) or S._board_asks(i)
                inters[sid(i['id'])] = self._cached('i', i, hot, c.interactions)
                if not hot and (is_review(i, cfg) or any(
                        S._lower(x.get('status')) == 'pending' for x in inters[sid(i['id'])])):
                    # вопрос есть, а пометки Paperclip нет: для башни это тоже «ждёт владельца»
                    i = dict(i, reviewAttention={'paths': [{'kind': 'interaction', 'responder': 'Board'}]})
            shown.append(i)
        now = datetime.datetime.now().astimezone()
        tower = S.build(agents, projects, shown, now, interactions=inters)
        today = S._to_kyiv(now).date()

        roles = {p['id']: p['role'] for p in tower['people']}
        mgr = next(p['id'] for p in tower['people'] if p.get('manager'))
        agent_ids = {S._pid('a', sid(a['id'])): sid(a['id']) for a in agents if sid(a.get('id'))}
        proj_ids = {S._pid('p', sid(p['id'])): sid(p['id']) for p in projects if sid(p.get('id'))}
        names = {S._pid('p', sid(p['id'])): line(p.get('name'), 140) for p in projects if sid(p.get('id'))}

        def person(raw):
            pid = S._pid('a', raw) if raw else None
            return pid if pid in roles else None

        rows, asks = [], []
        for i in shown:
            st = S._lower(i.get('status'))
            done_at = S._parse_ts(i.get('completedAt')) or S._parse_ts(i.get('updatedAt'))
            if st == 'done':
                if done_at is None or S._to_kyiv(done_at).date() != today:
                    continue
            elif st not in OPEN:
                continue
            iid = sid(i['id'])
            who = person(sid(i.get('assigneeAgentId'))) or person(sid(i.get('createdByAgentId'))) or mgr
            proj = S._pid('p', sid(i.get('projectId'))) if sid(i.get('projectId')) else None
            proj = proj if proj in names else 'pnone'
            mine = asks_of(i, inters.get(iid, []), cfg, lambda _: self._cached('c', i, False, c.comments))
            row = {'id': iid, 'ref': line(i.get('identifier'), 30), 'title': line(i.get('title')) or 'Задача',
                   'status': st, 'priority': S._lower(i.get('priority')) or 'medium', 'project': proj,
                   'projectName': names.get(proj, 'Без проекта'), 'person': who, 'who': roles.get(who, 'Агент'),
                   'since': S._since(S._parse_ts(i.get('startedAt')) or S._parse_ts(i.get('createdAt'))
                                     or S._parse_ts(i.get('updatedAt')), today),
                   'updated': line(i.get('updatedAt'), 40), 'waits': bool(mine)}
            rows.append(row)
            if not mine:
                continue
            files = [f for f in map(file_info, self._cached('a', i, False, c.attachments)) if f]
            for a in mine:
                asker = who
                for x in inters.get(iid, []):
                    if sid(x.get('id')) == a['inter']:
                        asker = person(sid(x.get('createdByAgentId'))) or who
                asks.append(dict(a, issue=iid, files=files, decision='d' + S._h(iid)[:10], who=roles.get(asker, 'Агент'),
                                 person=who, project=proj, projectName=row['projectName'], since=row['since'],
                                 sent=self.answered(a), updated=row['updated']))
        # Только что поставленная задача (todo) в снимок башни не входит. В пульте владелец должен увидеть её
        # на этаже сразу: сотрудник встаёт туда «в очереди».
        busy = {(t['person'], t['project']) for t in tower['tasks']}
        for r in rows:
            if r['status'] != 'todo' or (r['person'], r['project']) in busy:
                continue
            busy.add((r['person'], r['project']))
            if not any(p['id'] == r['project'] for p in tower['projects']):
                tower['projects'].append({'id': r['project'], 'name': r['projectName'], 'short': r['projectName'],
                                          'lead': '', 'accent': S.PALETTE[0]})
            tower['tasks'].append({'id': '%s@%s' % (r['person'], r['project']), 'project': r['project'],
                                   'person': r['person'], 'state': 'queued', 'title': r['title'], 'detail': '',
                                   'last': '', 'since': r['since']})
        rows.sort(key=lambda r: r['updated'], reverse=True)
        asks.sort(key=lambda a: a['updated'], reverse=True)
        return {'pult': 1, 'tower': tower, 'issues': rows, 'asks': asks,
                'people': [{'id': p['id'], 'role': p['role'], 'manager': bool(p.get('manager'))}
                           for p in tower['people'] if p['id'] in agent_ids],
                'projects': [{'id': p['id'], 'name': p['name']} for p in tower['projects'] if p['id'] in proj_ids],
                'ids': {'agents': agent_ids, 'projects': proj_ids, 'manager': mgr}}
