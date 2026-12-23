"""Действия владельца. Каждое идёт с ключом повтора: двойной клик и обрыв связи не дают второго ответа или задачи."""
import json
import os
import re
import secrets

from . import digest, paperclip, state, store
from .snap import snapshot as S

KEY_RE = re.compile(r'^[A-Za-z0-9-]{8,64}$')
PRIORITIES = ('critical', 'high', 'medium', 'low')
MAX_TEXT = 20000
MAX_UPLOADS = 10


class Fail(Exception):
    def __init__(self, status, code, message, **extra):
        super().__init__(code)
        self.status = status
        self.body = dict(extra, error=code, message=message)


def bad(message):
    return Fail(400, 'bad', message)


def words(v, required=True):
    if v is None and not required:
        return ''
    if not isinstance(v, str) or (required and not v.strip()):
        raise bad('Напишите текст.')
    if len(v) > MAX_TEXT:
        raise bad('Текст слишком длинный.')
    return v.strip()


def issue_body(title, description, priority, person, lead, project, status='todo'):
    new = {'title': title, 'description': description, 'status': status, 'priority': priority, 'assigneeAgentId': person}
    if project:
        new['projectId'] = project
    if person != lead:  # сам себя Тимлид не проверяет
        new['executionPolicy'] = {'mode': 'normal', 'commentRequired': True, 'stages': [
            {'type': 'review', 'participants': [{'type': 'agent', 'agentId': lead}]}]}
    return new


class Run:
    """Один заход действия. retry: прошлый раз ответ не дошёл, перед записью проверяем, не сделано ли уже."""

    def __init__(self, key, retry):
        self.key = key
        self.retry = retry
        self.wrote = retry

    def write(self, fn, *args):
        try:
            out = fn(*args)
        except paperclip.Down:
            self.wrote = True
            raise
        self.wrote = True
        return out


class Actions:
    def __init__(self, cfg, client, st):
        self.cfg = cfg
        self.client = client
        self.state = st
        self.idem = store.Idem(cfg['state_dir'])
        self.journal = store.Journal(cfg['state_dir'])
        self.uploads = os.path.join(cfg['state_dir'], 'uploads')
        store.ensure_dir(self.uploads)
        self.sent = store.JsonFile(os.path.join(cfg['state_dir'], 'sent.json'))
        st.answered = lambda ask: self.sent.read().get(ask['id']) == ask['version']

    # ---------- общее ----------

    def run(self, name, body, who):
        key = body.get('key')
        if not isinstance(key, str) or not KEY_RE.match(key):
            raise bad('Нет ключа повтора.')
        fn = {'answer': self.answer, 'issue': self.new_issue, 'comment': self.comment,
              'return': self.give_back, 'cancel': self.cancel, 'priority': self.priority}[name]
        same = store.digest(json.dumps([name, body], ensure_ascii=False, sort_keys=True))
        lock_name = 'issue:%s' % body['issue'] if isinstance(body.get('issue'), str) else 'key:' + key
        with self.idem.lock('key:' + key + '/outer'), self.idem.lock(lock_name):
            rec = self.idem.get(key)
            if rec and rec.get('body') != same:
                raise Fail(409, 'key', 'Этот ключ уже был у другого действия. Обновите страницу.')
            if rec and rec.get('state') == 'done':
                return dict(rec['result'], repeated=True)
            run = Run(key, bool(rec))
            self.idem.put(key, {'state': 'pending', 'body': same})
            note = {'who': who, 'what': name, 'issue': body.get('issue'), 'ask': body.get('ask'),
                    'shown': body.get('version'), 'key': key}
            try:
                result = fn(body, run)
            except paperclip.Down:
                if not run.wrote:
                    self.idem.drop(key)
                self.journal.add(result='обрыв', **note)
                raise Fail(502, 'down', 'Связь оборвалась. Ваш текст на месте, нажмите ещё раз: второй раз не отправится.')
            except paperclip.Rejected as e:
                if not run.wrote:
                    self.idem.drop(key)
                self.journal.add(result='отказ %d' % e.code, **note)
                raise Fail(502, 'rejected', 'Не получилось: служба задач отказала (код %d). Текст на месте.' % e.code)
            except Fail as e:
                if not run.wrote:
                    self.idem.drop(key)
                self.journal.add(result=e.body['error'], **note)
                raise
            finally:
                self.state.invalidate()
            self.idem.put(key, {'state': 'done', 'body': same, 'result': result})
            if result.get('issue'):
                note['issue'] = result['issue']
            self.journal.add(result='ок', **note)
            return result

    def own_issue(self, iid):
        """Задача только своей компании."""
        if not isinstance(iid, str) or not state.ID_RE.match(iid):
            raise Fail(404, 'notfound', 'Задача не найдена.')
        try:
            issue = self.client.issue(iid)
        except paperclip.Rejected:
            raise Fail(404, 'notfound', 'Задача не найдена.') from None
        if not isinstance(issue, dict) or issue.get('companyId') != self.cfg['company_id']:
            raise Fail(404, 'notfound', 'Задача не найдена.')
        return dict(issue, id=iid)

    def lead(self):
        agents = self.client.agents()
        ids = [state.sid(a.get('id')) for a in agents]
        if self.cfg['lead_agent_id'] and self.cfg['lead_agent_id'] in ids:
            return self.cfg['lead_agent_id']
        for a in agents:
            if S._classify(a.get('name'), a.get('title')) == 'teamlead' and S._lower(a.get('status')) != 'terminated':
                return state.sid(a.get('id'))
        raise Fail(409, 'nolead', 'Не нашёл Тимлида. Выберите сотрудника.')

    def has_mark(self, iid, run):
        m = state.mark(run.key)
        return any(m in str(c.get('body')) for c in self.client.comments(iid))

    def post_comment(self, iid, body, run):
        if run.retry and self.has_mark(iid, run):
            return
        run.write(self.client.add_comment, iid, body + '\n\n' + state.mark(run.key))

    # ---------- ответ ----------

    def answer(self, body, run):
        issue = self.own_issue(body.get('issue'))
        iid = issue['id']
        asks = state.asks_of(issue, self.client.interactions(iid), self.cfg, self.client.comments)
        ask = next((a for a in asks if a['id'] == body.get('ask')), None)
        if ask is None:
            if run.retry:
                return {'ok': True, 'issue': iid}
            raise Fail(409, 'gone', 'Этот вопрос уже закрыт: ответ не нужен.', ask=None)
        if ask['version'] != body.get('version'):
            raise Fail(409, 'changed', 'Вопрос изменился, пока вы отвечали. Ничего не отправлено: прочитайте новый.')
        if self.state.answered(ask) and not run.retry:
            raise Fail(409, 'gone', 'Вы уже отправили ответ на этот вопрос.')
        if ask['type'] == 'questions':
            run.write(self.client.respond, iid, ask['inter'], self.question_answers(ask, body.get('answers')))
        elif ask['type'] == 'confirm':
            if body.get('decision') == 'accept':
                run.write(self.client.accept, iid, ask['inter'])
            elif body.get('decision') == 'reject':
                run.write(self.client.reject, iid, ask['inter'], words(body.get('text'), False))
            else:
                raise bad('Выберите «Да» или «Нет».')
        elif ask['type'] == 'review':
            if body.get('decision') not in ('accept', 'reject'):
                raise bad('Выберите «Принять» или «Вернуть».')
            self.review(iid, body['decision'] == 'accept', words(body.get('text'), body['decision'] == 'reject'), run)
        elif ask['type'] == 'other':
            self.post_comment(iid, words(body.get('text')), run)
            with self.sent.edit() as d:
                d[ask['id']] = ask['version']
        else:
            reply = self.digest_answer(ask, body.get('items')) if ask['type'] == 'digest' else words(body.get('text'))
            self.post_comment(iid, reply, run)
            back = state.sid(issue.get('createdByAgentId')) or self.lead()
            run.write(self.client.patch, iid, {'assigneeAgentId': back, 'assigneeUserId': None, 'status': 'todo'})
        return {'ok': True, 'issue': iid}

    def review(self, iid, ok, note, run):
        """Решение на этапе проверки: статус и комментарий одним запросом."""
        run.write(self.client.patch, iid, {'status': 'done' if ok else 'in_progress',
                                           'comment': (note or 'Принято.') + '\n\n' + state.mark(run.key)})

    def digest_answer(self, ask, items):
        if not isinstance(items, dict):
            raise bad('Ответьте на пункты.')
        got = {}
        for it in ask['items']:
            a = items.get(str(it['n']))
            if not isinstance(a, dict):
                if it['yesno']:
                    raise bad('Ответьте на все пункты: пропущен пункт %d.' % it['n'])
                continue
            choice = a.get('choice')
            if choice not in (('yes', 'no', 'own') if it['yesno'] else ('own',)):
                raise bad('Непонятный ответ на пункт %d.' % it['n'])
            t = words(a.get('text'), choice == 'own')
            got[it['n']] = {'choice': choice, 'text': t}
        return digest.compose(ask['items'], got)

    def question_answers(self, ask, answers):
        if not isinstance(answers, list):
            raise bad('Нет ответа.')
        by_id = {a.get('questionId'): a for a in answers if isinstance(a, dict) and isinstance(a.get('questionId'), str)}
        if len(by_id) != len(answers) or set(by_id) - {q['id'] for q in ask['questions']}:
            raise bad('Ответ не подходит к вопросу.')
        out, summary = [], []
        for qu in ask['questions']:
            a = by_id.get(qu['id'])
            labels = {o['id']: o['label'] for o in qu['options']}
            ids = a.get('optionIds', []) if a else []
            other = words(a.get('otherText'), False) if a else ''
            if not isinstance(ids, list) or any(not isinstance(x, str) or x not in labels for x in ids) \
                    or len(set(ids)) != len(ids) or (not qu['multi'] and len(ids) > 1):
                raise bad('Ответ не подходит к вопросу.')
            free = any(o['free'] and o['id'] in ids for o in qu['options'])
            if other and not (qu['allowOther'] or free or not qu['options']):
                raise bad('Свой ответ здесь не предусмотрен.')
            if not ids and not other:
                if qu['required']:
                    raise bad('Ответьте на все вопросы.')
                continue
            item = {'questionId': qu['id'], 'optionIds': ids}
            if other:
                item['otherText'] = other
            out.append(item)
            summary.append('- %s: %s' % (state.line(qu['prompt']), '; '.join([labels[x] for x in ids] + ([other] if other else []))))
        if not out:
            raise bad('Нет ответа.')
        return {'answers': out, 'summaryMarkdown': '\n'.join(summary)}

    # ---------- задачи ----------

    def new_issue(self, body, run):
        full = words(body.get('text'))
        prio = body.get('priority') or 'medium'
        if prio not in PRIORITIES:
            raise bad('Неизвестная срочность.')
        ups = self.check_uploads(body.get('uploads'), run)
        ids = self.state.get(max_age=60)['ids']
        person = ids['agents'].get(body.get('person')) if body.get('person') else None
        project = ids['projects'].get(body.get('project')) if body.get('project') and body.get('project') != 'pnone' else None
        if body.get('person') and not person or body.get('project') not in (None, '', 'pnone') and not project:
            raise bad('Такого сотрудника или проекта уже нет. Обновите страницу.')
        lead = self.lead()
        person = person or lead
        m = state.mark(run.key)
        first = next(x for x in full.split('\n') if x.strip()).strip()
        title = first if len(first) <= 100 else first[:100].rsplit(' ', 1)[0] + '…'
        made = self.find_made(title, m) if run.retry else None
        if not made:
            res = run.write(self.client.create, issue_body(title, full + '\n\n' + m, prio, person, lead, project))
            made = state.sid(res.get('id')) if isinstance(res, dict) else None
            if not made:
                raise paperclip.Down('нет id')
        self.send_uploads(made, ups, run)
        return {'ok': True, 'issue': made}

    def find_made(self, title, m):
        """Задача, уже созданная этим ключом. В списке может не быть описания: тогда читаем саму задачу."""
        for i in self.client.issues():
            if i.get('title') != title or not state.ID_RE.match(state.sid(i.get('id')) or ''):
                continue
            desc = i.get('description')
            if desc is None:
                desc = self.client.issue(state.sid(i['id'])).get('description')
            if m in str(desc):
                return state.sid(i['id'])
        return None

    def comment(self, body, run):
        issue = self.own_issue(body.get('issue'))
        ups = self.check_uploads(body.get('uploads'), run)
        self.send_uploads(issue['id'], ups, run)
        self.post_comment(issue['id'], words(body.get('text')), run)
        return {'ok': True, 'issue': issue['id']}

    def give_back(self, body, run):
        note = words(body.get('text'))
        issue = self.own_issue(body.get('issue'))
        ups = self.check_uploads(body.get('uploads'), run)
        self.send_uploads(issue['id'], ups, run)
        if state.is_review(issue, self.cfg):
            self.review(issue['id'], False, note, run)
            return {'ok': True, 'issue': issue['id']}
        self.post_comment(issue['id'], 'Вернуть с замечанием: ' + note, run)
        change = {'status': 'todo'}
        if issue.get('assigneeUserId') or not issue.get('assigneeAgentId'):
            change.update(assigneeUserId=None, assigneeAgentId=state.sid(issue.get('assigneeAgentId'))
                          or state.sid(issue.get('createdByAgentId')) or self.lead())
        run.write(self.client.patch, issue['id'], change)
        return {'ok': True, 'issue': issue['id']}

    def cancel(self, body, run):
        issue = self.own_issue(body.get('issue'))
        if S._lower(issue.get('status')) != 'cancelled':
            run.write(self.client.patch, issue['id'], {'status': 'cancelled'})
        return {'ok': True, 'issue': issue['id']}

    def priority(self, body, run):
        if body.get('priority') not in PRIORITIES:
            raise bad('Неизвестная срочность.')
        issue = self.own_issue(body.get('issue'))
        run.write(self.client.patch, issue['id'], {'priority': body['priority']})
        return {'ok': True, 'issue': issue['id']}

    # ---------- вложения ----------

    def stage(self, name, data):
        name = os.path.basename(name.replace('\\', '/'))
        name = ''.join(c for c in name if ord(c) >= 32 and c not in '"<>')[-150:].strip() or 'файл'
        token = secrets.token_hex(16)
        fd = os.open(os.path.join(self.uploads, token), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, 'wb') as f:
            f.write(data)
        store.write_private(os.path.join(self.uploads, token + '.name'), name)
        return {'upload': token, 'name': name}

    def check_uploads(self, ups, run):
        ups = ups or []
        if not isinstance(ups, list) or len(ups) > MAX_UPLOADS or any(
                not isinstance(u, str) or not re.match(r'^[0-9a-f]{32}$', u) for u in ups):
            raise bad('Файл не принят. Приложите заново.')
        if not run.retry and any(not os.path.exists(os.path.join(self.uploads, u)) for u in ups):
            raise bad('Файл уже отправлен или не найден. Приложите заново.')
        return ups

    def send_uploads(self, iid, ups, run):
        for u in ups:
            path = os.path.join(self.uploads, u)
            if not os.path.exists(path):
                continue  # ушёл в прошлый заход
            with open(path + '.name', encoding='utf-8') as f:
                name = f.read()
            with open(path, 'rb') as f:
                data = f.read()
            run.write(self.client.attach, iid, name, data)
            os.remove(path)
            os.remove(path + '.name')
