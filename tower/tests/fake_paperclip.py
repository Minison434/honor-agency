"""Ложный Paperclip для тестов пульта: только 127.0.0.1, всё в памяти, тексты и имена выдуманы.

`python3 tests/fake_paperclip.py ПАПКА` поднимает ложный Paperclip и настоящий пульт, печатает JSON с адресом и
ссылкой входа и работает, пока не закроют stdin (для проверки в браузере)."""
import datetime
import http.server
import json
import os
import re
import sys
import threading

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
KEY = 'pcp_fake_owner_key_0123456789abcdef'
COMPANY = '00000000-0000-0000-0000-000000000002'
LEAD = '00000000-0000-0000-0000-000000000001'

LONG = ('Мы подготовили три варианта рекламной кампании для пекарни «Тёплый колос» на январь. '
        'Первый вариант делает ставку на доставку завтраков в офисы рядом, второй на семейные выходные '
        'с мастер-классом по булочкам, третий на скидку для постоянных гостей по карте. Бюджет у всех '
        'одинаковый, разница в аудитории и в том, что придётся готовить на кухне.\n\nБез ответа мы не '
        'начнём макеты, и запуск сдвинется на неделю.')

DIGEST = '''Что накопилось за три дня. Отвечайте по пунктам.

## 1. Поднять дневной бюджет цветочной лавки на четверть: да / нет
Заявки дешевеют вторую неделю, есть запас.

## 2. Отключить объявление с пионами: да / нет
Показы есть, заявок нет.

## 3. Написать владельцу мастерской велосипедов о весеннем пакете: да / нет

## Для сведения
Отчёты ушли вовремя.
'''


def now(minutes=0):
    return (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(minutes=minutes)).isoformat()


class Fake:
    def __init__(self):
        self.lock = threading.RLock()
        self.n = 0
        self.log = []          # (метод, путь, тело) всех записей
        self.auth_seen = set()
        self.down = False
        self.bare_list = False  # список задач без описаний
        self.lose = 0          # столько записей выполнить, но ответить 500 (обрыв после отправки)
        self.reject = 0        # код отказа на любую запись
        self.agents = [
            {'id': LEAD, 'name': 'Тимлид', 'status': 'idle'},
            {'id': 'ag-strategist', 'name': 'Стратег', 'status': 'idle'},
            {'id': 'ag-designer', 'name': 'Дизайнер', 'status': 'idle'},
            {'id': 'ag-buyer', 'name': 'Байер', 'status': 'idle'},
        ]
        self.projects = [{'id': 'pr-bread', 'name': 'Тёплый колос', 'status': 'active'},
                         {'id': 'pr-flowers', 'name': 'Цветочная лавка', 'status': 'active'}]
        self.issues, self.inters, self.comments, self.files, self.blobs = {}, {}, {}, {}, {}

    def seed(self):
        self.add('is-q', title='Какую кампанию запускаем в январе', status='in_review', projectId='pr-bread',
                 assigneeAgentId='ag-strategist', createdByAgentId='ag-strategist',
                 reviewAttention={'paths': [{'kind': 'interaction', 'responder': 'Board'}]})
        self.inters['is-q'] = [{'id': 'in-1', 'kind': 'ask_user_questions', 'status': 'pending', 'createdByAgentId': 'ag-strategist',
                                'payload': {'questions': [{'id': 'qa', 'prompt': LONG, 'helpText': 'Можно выбрать только один вариант.',
                                                           'selectionMode': 'single', 'required': True, 'allowOther': True,
                                                           'options': [{'id': 'o1', 'label': 'Завтраки в офисы'},
                                                                       {'id': 'o2', 'label': 'Семейные выходные', 'recommended': True},
                                                                       {'id': 'o3', 'label': 'Карта постоянного гостя'}]}]}}]
        self.add_file('is-q', 'fl-1', 'план-января.pdf', b'%PDF-1.4 fake')
        self.add_file('is-q', 'fl-2', 'макет.docx', b'PK fake docx')
        self.add('is-d', title='Дайджест за три дня', status='todo', assigneeUserId='owner-user',
                 createdByAgentId='ag-strategist', description=DIGEST, updatedAt=now(20))
        self.add('is-c', title='Можно ли отправить смету', status='in_review', projectId='pr-flowers',
                 assigneeAgentId='ag-buyer', updatedAt=now(30),
                 reviewAttention={'paths': [{'kind': 'interaction', 'responder': 'Board'}]})
        self.inters['is-c'] = [{'id': 'in-2', 'kind': 'request_confirmation', 'status': 'pending',
                                'payload': {'prompt': 'Отправить смету клиенту сегодня?', 'detailsMarkdown': 'Смета на **март**.'}}]
        self.add('is-w', title='Подобрать фото букетов', status='in_progress', projectId='pr-flowers', assigneeAgentId='ag-designer', updatedAt=now(40))
        self.add('is-t', title='Проверить ставки', status='todo', projectId='pr-bread', assigneeAgentId='ag-buyer', updatedAt=now(50), priority='high')
        self.comments['is-w'] = [{'id': 'cm-1', 'authorAgentId': 'ag-designer', 'createdAt': now(15), 'body': 'Отобрал **двенадцать** снимков.'}]
        return self

    def add_review(self, iid='is-r'):
        """Приёмка: этап проверки, где проверяющий владелец."""
        owner = {'type': 'user', 'userId': 'owner-user'}
        self.add(iid, title='Макет листовки для пекарни', status='in_review', projectId='pr-bread', assigneeUserId='owner-user',
                 createdByAgentId='ag-designer', description='Листовка А5, две стороны.',
                 executionPolicy={'stages': [{'id': 'st-1', 'type': 'approval', 'participants': [owner]}]},
                 executionState={'status': 'pending', 'currentStageId': 'st-1', 'currentParticipant': owner})
        self.comments[iid] = [{'id': 'cm-r', 'authorAgentId': 'ag-designer', 'createdAt': now(5), 'body': 'Сделал **два** варианта лицевой стороны.'}]

    def add(self, iid, **kw):
        self.issues[iid] = dict({'id': iid, 'companyId': COMPANY, 'identifier': 'HON-%d' % (len(self.issues) + 1),
                                 'priority': 'medium', 'createdAt': now(120), 'updatedAt': now(10)}, **kw)

    def add_file(self, iid, fid, name, data):
        self.files.setdefault(iid, []).append({'id': fid, 'originalFilename': name, 'byteSize': len(data)})
        self.blobs[fid] = data

    def writes(self, pattern):
        return [w for w in self.log if re.search(pattern, w[0] + ' ' + w[1])]

    def handle(self, method, path, body, raw, ctype):
        """-> (код, объект или bytes)."""
        if method == 'GET':
            m = re.match(r'^/api/companies/%s/(agents|projects)$' % COMPANY, path)
            if m:
                return 200, getattr(self, m.group(1))
            if path == '/api/companies/%s/issues' % COMPANY:
                return 200, [{k: v for k, v in i.items() if not (self.bare_list and k == 'description')} for i in self.issues.values()]
            m = re.match(r'^/api/issues/([\w-]+)(/comments|/interactions|/attachments)?$', path)
            if m and m.group(1) in self.issues:
                iid, what = m.group(1), m.group(2)
                if not what:
                    return 200, self.issues[iid]
                return 200, {'/comments': self.comments, '/interactions': self.inters, '/attachments': self.files}[what].get(iid, [])
            m = re.match(r'^/api/attachments/([\w-]+)/content$', path)
            if m and m.group(1) in self.blobs:
                return 200, self.blobs[m.group(1)]
            return 404, {'error': 'not found'}
        if self.reject:
            return self.reject, {'error': 'no'}
        self.log.append((method, path, body if body is not None else raw))
        self.n += 1
        if method == 'POST' and path == '/api/companies/%s/issues' % COMPANY:
            iid = 'is-new-%d' % self.n
            self.add(iid, updatedAt=now(), **body)
            return 201, self.issues[iid]
        m = re.match(r'^/api/companies/%s/issues/([\w-]+)/attachments$' % COMPANY, path)
        if m and method == 'POST':
            boundary = ctype.split('boundary=')[1].encode()
            part = raw.split(b'--' + boundary)[1]
            head, data = part.split(b'\r\n\r\n', 1)
            name = re.search(rb'filename="([^"]*)"', head).group(1).decode()
            self.add_file(m.group(1), 'fl-new-%d' % self.n, name, data[:-2])
            return 201, {}
        m = re.match(r'^/api/issues/([\w-]+)/interactions/([\w-]+)/(respond|accept|reject)$', path)
        if m and method == 'POST':
            it = next((x for x in self.inters.get(m.group(1), []) if x['id'] == m.group(2)), None)
            if not it or it['status'] != 'pending':
                return 409, {'error': 'resolved'}
            it['status'] = 'answered' if m.group(3) == 'respond' else m.group(3) + 'ed'
            self.issues[m.group(1)].pop('reviewAttention', None)
            return 200, it
        m = re.match(r'^/api/issues/([\w-]+)/interactions$', path)
        if m and method == 'POST' and m.group(1) in self.issues:
            it = dict(body, id='in-new-%d' % self.n, status='pending')
            self.inters.setdefault(m.group(1), []).append(it)
            return 201, it
        m = re.match(r'^/api/issues/([\w-]+)/comments$', path)
        if m and method == 'POST' and m.group(1) in self.issues:
            c = {'id': 'cm-%d' % self.n, 'authorUserId': 'owner-user', 'createdAt': now(), 'body': body['body']}
            self.comments.setdefault(m.group(1), []).append(c)
            return 201, c
        m = re.match(r'^/api/issues/([\w-]+)$', path)
        if m and method == 'PATCH' and m.group(1) in self.issues:
            body = dict(body)
            said = body.pop('comment', None)
            if said:
                self.comments.setdefault(m.group(1), []).append({'id': 'cm-%d' % self.n, 'authorUserId': 'owner-user', 'createdAt': now(), 'body': said})
            if 'status' in body and body['status'] != 'in_review' and 'executionState' in self.issues[m.group(1)]:
                self.issues[m.group(1)].update(executionState=None, assigneeUserId=None)
            self.issues[m.group(1)].update(body, updatedAt=now())
            return 200, self.issues[m.group(1)]
        return 404, {'error': 'not found'}


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def go(self):
        f = self.server.fake
        raw = self.rfile.read(int(self.headers.get('Content-Length') or 0))
        ctype = self.headers.get('Content-Type', '')
        body = json.loads(raw) if ctype.startswith('application/json') else None
        with f.lock:
            f.auth_seen.add(self.headers.get('Authorization'))
            if f.down:
                code, out = 503, {'error': 'down ' + KEY}
            elif self.headers.get('Authorization') != 'Bearer ' + KEY:
                code, out = 401, {'error': 'auth'}
            else:
                code, out = f.handle(self.command, self.path.split('?')[0], body, raw, ctype)
                if self.command != 'GET' and f.lose and code < 300:
                    f.lose -= 1
                    code, out = 500, {'error': 'lost'}
        data = out if isinstance(out, bytes) else json.dumps(out, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    do_GET = do_POST = do_PATCH = go


def serve(server):
    threading.Thread(target=server.serve_forever, kwargs={'poll_interval': 0.05}, daemon=True).start()
    return server


def stand(folder, fake=None):
    """Ложный Paperclip + настоящий пульт в папке folder. -> (fake, fake_server, pult_server, cfg)."""
    sys.path.insert(0, REPO)
    from server import config, web
    fake = fake or Fake().seed()
    fs = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    fs.daemon_threads = True
    fs.fake = fake
    serve(fs)
    keyfile = os.path.join(folder, 'key')
    fd = os.open(keyfile, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    os.write(fd, (KEY + '\n').encode())
    os.close(fd)
    path = os.path.join(folder, 'config.json')
    with open(path, 'w') as f:
        json.dump({'paperclip_url': 'http://127.0.0.1:%d/api' % fs.server_address[1], 'company_id': COMPANY,
                   'key_file': keyfile, 'owner_user_id': 'owner-user', 'state_dir': os.path.join(folder, 'state'), 'port': 0}, f)
    cfg = config.load(path)
    ps = serve(web.Server(cfg))
    return fake, fs, ps, cfg


if __name__ == '__main__':
    fake, fs, ps, cfg = stand(sys.argv[1])
    port = ps.server_address[1]
    token = ps.app.auth.new_link()
    print(json.dumps({'url': 'http://localhost:%d' % port, 'link': 'http://localhost:%d/login#%s' % (port, token),
                      'fake': 'http://127.0.0.1:%d' % fs.server_address[1]}), flush=True)
    for cmd in sys.stdin:  # управление из теста: down / up / dump
        cmd = cmd.strip()
        if cmd in ('down', 'up'):
            fake.down = cmd == 'down'
            ps.app.state.invalidate()
            print(json.dumps({'ok': cmd}), flush=True)
        elif cmd == 'xss':
            evil = '<img src=x onerror="window.__xss=1"> [жми](javascript:window.__xss=2) https://example.org/a?b=1 http://plain.example'
            with fake.lock:
                fake.issues['is-w'].update(title='<img src=x onerror="window.__xss=3">Фото', description='## Заголовок\n' + evil)
                fake.comments['is-w'].append({'id': 'cm-evil', 'authorAgentId': 'ag-designer', 'createdAt': now(), 'body': evil})
            ps.app.state.invalidate()
            print(json.dumps({'ok': cmd}), flush=True)
        elif cmd in ('review', 'again'):
            with fake.lock:
                if cmd == 'review':
                    fake.add_review()
                else:
                    fake.inters['is-q'][0]['status'] = 'pending'
                    fake.issues['is-q']['reviewAttention'] = {'paths': [{'kind': 'interaction', 'responder': 'Board'}]}
            ps.app.state.invalidate()
            print(json.dumps({'ok': cmd}), flush=True)
        elif cmd == 'staff':  # на этаже появляется ещё один человек: порядок мест меняется
            with fake.lock:
                fake.add('is-s', title='Свести план недели', status='in_progress', projectId='pr-bread', assigneeAgentId='ag-strategist')
            ps.app.state.invalidate()
            print(json.dumps({'ok': cmd}), flush=True)
        elif cmd == 'dump':
            print(json.dumps({'log': [[w[0], w[1], w[2] if isinstance(w[2], (dict, type(None))) else '<файл>'] for w in fake.log]},
                             ensure_ascii=False), flush=True)
