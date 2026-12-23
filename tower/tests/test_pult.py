"""Тесты сервера пульта на ложном Paperclip. python3 -m unittest tests.test_pult (сеть только 127.0.0.1)."""
import contextlib
import http.client
import io
import json
import os
import shutil
import sys
import tempfile
import threading
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
import fake_paperclip as F  # noqa: E402
from server import __main__ as cli, config, digest, proverka, store  # noqa: E402

BASE = '/dev/shm/pult' if os.path.isdir('/dev/shm') else None
if BASE:
    os.makedirs(BASE, exist_ok=True)

ROUTES_GET = ('/', '/honor-tower-3d.html', '/lite.html', '/pult-lite.js', '/data.js', '/api/state', '/api/issue/is-q',
              '/api/file/fl-1?issue=is-q', '/api/nothing', '/../server/config.py')
ROUTES_POST = ('/api/answer', '/api/issue', '/api/comment', '/api/return', '/api/cancel', '/api/priority', '/api/upload', '/api/x')


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix='t-', dir=BASE)
        self.err = io.StringIO()
        self.redir = contextlib.redirect_stderr(self.err)
        self.redir.__enter__()
        self.fake, self.fs, self.ps, self.cfg = F.stand(self.dir)
        self.port = self.ps.server_address[1]
        self.host = 'localhost:%d' % self.port
        self.cookie = self.csrf = None
        self.seen = []  # всё, что сервер отдал наружу
        self.n = 0

    def tearDown(self):
        for s in (self.ps, self.fs):
            s.shutdown()
            s.server_close()
        self.redir.__exit__(None, None, None)
        shutil.rmtree(self.dir)

    def req(self, method, path, body=None, headers=None, auth=True):
        h = {'Host': self.host}
        if method == 'POST':
            h['Origin'] = 'http://' + self.host
            h['Content-Type'] = 'application/json'
        if auth and self.cookie:
            h['Cookie'] = 'pult_session=' + self.cookie
            if self.csrf:
                h['X-Pult-CSRF'] = self.csrf
        h.update(headers or {})
        h = {k: v for k, v in h.items() if v is not None}
        if isinstance(body, dict):
            body = json.dumps(body).encode()
        c = http.client.HTTPConnection('127.0.0.1', self.port, timeout=10)
        c.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
        for k, v in h.items():
            c.putheader(k, v)
        if method == 'POST':
            c.putheader('Content-Length', str(len(body or b'')))
        c.endheaders(body if method == 'POST' else None)
        r = c.getresponse()
        data = r.read()
        self.seen.append(data + str(r.getheaders()).encode())
        out = data
        if r.getheader('Content-Type', '').startswith('application/json'):
            out = json.loads(data)
        res = (r.status, out, dict(r.getheaders()))
        c.close()
        return res

    def login(self):
        token = self.ps.app.auth.new_link()
        st, _, h = self.req('POST', '/api/login', {'token': token}, auth=False)
        self.assertEqual(st, 200)
        self.cookie = h['Set-Cookie'].split(';')[0].split('=', 1)[1]
        self.csrf = self.state()['csrf']
        return token, h['Set-Cookie']

    def state(self):
        self.ps.app.state.invalidate()
        st, body, _ = self.req('GET', '/api/state')
        self.assertEqual(st, 200, body)
        return body

    def ask(self, aid):
        return next(a for a in self.state()['asks'] if a['id'] == aid)

    def key(self):
        self.n += 1
        return 'key-%08d' % self.n

    def answer(self, aid='in-1', key=None, **kw):
        a = self.ask(aid)
        body = {'key': key or self.key(), 'ask': aid, 'issue': a['issue'], 'version': a['version']}
        body.update(kw or {'answers': [{'questionId': 'qa', 'optionIds': ['o2']}]})
        return body


class TestAccess(Base):
    def test_no_session_401_everywhere(self):
        for p in ROUTES_GET:
            st, body, _ = self.req('GET', p, auth=False)
            self.assertEqual(st, 401, p)
            self.assertNotIn(b'HONOR_DATA', body if isinstance(body, bytes) else b'')
        for p in ROUTES_POST:
            st, _, _ = self.req('POST', p, {'key': 'x' * 10, 'issue': 'is-q', 'text': 'я владелец'}, auth=False)
            self.assertEqual(st, 401, p)
            st, _, _ = self.req('POST', p, {}, headers={'Cookie': 'pult_session=guess', 'X-Pult-CSRF': 'guess'}, auth=False)
            self.assertEqual(st, 401, p)
        self.assertEqual(self.fake.log, [])

    def test_foreign_host_and_origin(self):
        self.login()
        for host in ('evil.example', 'localhost:%d.evil.example' % self.port, '0.0.0.0:%d' % self.port, 'localhost', None):
            self.assertEqual(self.req('GET', '/api/state', headers={'Host': host})[0], 403, host)
        body = {'key': self.key(), 'text': 'сделать'}
        for origin in ('http://evil.example', 'null', 'http://localhost:3000', None):
            self.assertEqual(self.req('POST', '/api/issue', body, headers={'Origin': origin})[0], 403, origin)
        self.assertEqual(self.req('GET', '/api/state', headers={'Origin': 'http://evil.example'})[0], 403)
        self.assertEqual(self.fake.log, [])

    def test_csrf(self):
        self.login()
        body = {'key': self.key(), 'text': 'сделать'}
        for bad in (None, '', 'x' * 64):
            self.assertEqual(self.req('POST', '/api/issue', body, headers={'X-Pult-CSRF': bad})[0], 403)
        self.assertEqual(self.fake.log, [])
        self.assertEqual(self.req('POST', '/api/issue', body)[0], 200)

    def test_link_once_and_cookie(self):
        token, cookie = self.login()
        for part in ('HttpOnly', 'SameSite=Strict', 'Max-Age=7776000', 'Path=/'):
            self.assertIn(part, cookie)
        self.assertEqual(self.req('POST', '/api/login', {'token': token}, auth=False)[0], 401)

    def test_expired_link(self):
        token = self.ps.app.auth.new_link(ttl=-1)
        self.assertEqual(self.req('POST', '/api/login', {'token': token}, auth=False)[0], 401)

    def test_guessing_limited(self):
        good = self.ps.app.auth.new_link()
        codes = [self.req('POST', '/api/login', {'token': 'guess%d' % i}, auth=False)[0] for i in range(14)]
        self.assertEqual(codes[:10], [401] * 10)
        self.assertEqual(set(codes[10:]), {429})
        self.assertEqual(self.req('POST', '/api/login', {'token': good}, auth=False)[0], 429)
        fresh = self.ps.app.auth.new_link()  # новая ссылка от владельца снимает запрет
        self.assertEqual(self.req('POST', '/api/login', {'token': fresh}, auth=False)[0], 200)

    def test_revoke_and_link_command(self):
        self.login()
        out = io.StringIO()
        path = os.path.join(self.dir, 'config.json')
        with contextlib.redirect_stdout(out):
            self.assertEqual(cli.main(['link', '--config', path]), 0)
        link_file = os.path.join(self.cfg['state_dir'], 'login-link.txt')
        self.assertEqual(os.stat(link_file).st_mode & 0o777, 0o600)
        with open(link_file) as f:
            token = f.read().strip().split('#')[1]
        self.assertNotIn(token, out.getvalue())
        with open(os.path.join(self.cfg['state_dir'], 'auth.json')) as f:
            raw = f.read()
        self.assertNotIn(token, raw)
        self.assertNotIn(self.cookie, raw)
        with contextlib.redirect_stdout(out):
            cli.main(['revoke', '--config', path])
        self.assertEqual(self.req('GET', '/api/state')[0], 401)

    def test_csp_and_headers(self):
        self.login()
        st, _, h = self.req('GET', '/')
        self.assertEqual(st, 200)
        csp = h['Content-Security-Policy']
        self.assertIn("default-src 'none'", csp)
        self.assertIn('sha256-', csp)
        self.assertNotIn("'unsafe-inline' 'sha", csp)
        self.assertNotIn("script-src 'self' 'unsafe", csp)
        self.assertEqual(h['X-Content-Type-Options'], 'nosniff')


class TestState(Base):
    def test_full_texts_and_tower(self):
        self.login()
        s = self.state()
        self.assertEqual([a['id'] for a in s['asks']].count('in-1'), 1)
        a = self.ask('in-1')
        self.assertEqual(a['questions'][0]['prompt'], F.LONG)
        self.assertEqual([f['name'] for f in a['files']], ['план-января.pdf', 'макет.docx'])
        self.assertEqual(sorted(x['type'] for x in s['asks']), ['confirm', 'digest', 'questions'])
        self.assertEqual(len(s['issues']), 5)
        self.assertEqual(len(s['tower']['decisions']), 3)
        ids = {d['id'] for d in s['tower']['decisions']}
        self.assertEqual({x['decision'] for x in s['asks']}, ids)
        self.assertNotIn('ids', s)
        self.assertNotIn('ag-strategist', json.dumps(s))

    def test_interaction_without_board_flag_is_asked(self):
        self.login()
        self.fake.inters['is-w'] = [{'id': 'in-9', 'kind': 'ask_user_questions', 'status': 'pending',
                                     'payload': {'questions': [{'id': 'z', 'prompt': 'Какой цвет?', 'options': []}]}}]
        s = self.state()
        self.assertIn('in-9', [a['id'] for a in s['asks']])
        self.assertEqual(len(s['tower']['decisions']), 4)

    def test_unknown_kind_shown_and_answered_by_comment(self):
        self.login()
        self.fake.inters['is-c'] = [{'id': 'in-7', 'kind': 'brand_new_kind', 'status': 'pending',
                                     'payload': {'note': 'Неведомый вопрос про вывеску'}}]
        a = self.ask('in-7')
        self.assertEqual(a['type'], 'other')
        self.assertIn('Неведомый вопрос про вывеску', a['text'])
        st, _, _ = self.req('POST', '/api/answer', self.answer('in-7', text='Зелёная'))
        self.assertEqual(st, 200)
        self.assertTrue(self.ask('in-7')['sent'])
        st, body, _ = self.req('POST', '/api/answer', self.answer('in-7', text='Ещё раз'))
        self.assertEqual(st, 409)
        self.assertEqual(len(self.fake.writes('comments')), 1)

    def test_xss_stays_text(self):
        self.login()
        evil = '<img src=x onerror=alert(1)></script><script>alert(2)</script>'
        self.fake.issues['is-d'].update(title=evil, description=evil)
        st, body, h = self.req('GET', '/api/state')
        self.ps.app.state.invalidate()
        st, body, h = self.req('GET', '/api/state')
        self.assertTrue(h['Content-Type'].startswith('application/json'))
        a = next(x for x in body['asks'] if x['issue'] == 'is-d')
        self.assertEqual((a['title'], a['text']), (evil, evil))
        st, js, _ = self.req('GET', '/data.js')
        self.assertNotIn(b'<img', js)
        self.assertNotIn(b'</script', js)

    def test_down(self):
        self.login()
        self.fake.down = True
        self.ps.app.state.invalidate()
        st, body, _ = self.req('GET', '/api/state')
        self.assertEqual((st, body['error']), (503, 'offline'))
        st, js, _ = self.req('GET', '/data.js')
        self.assertEqual(st, 200)
        self.assertIn(b'"projects": []', js)
        self.assertEqual(self.req('GET', '/api/issue/is-q')[0], 503)
        st, body, _ = self.req('POST', '/api/issue', {'key': self.key(), 'text': 'сделать'})
        self.assertIn(st, (502, 503))
        self.fake.down = False
        self.assertEqual(self.req('POST', '/api/issue', {'key': 'key-%08d' % self.n, 'text': 'сделать'})[0], 200)
        self.assertEqual(len(self.fake.writes(r'POST .*/companies/.*/issues$')), 1)

    def test_key_never_leaks(self):
        self.login()
        self.fake.issues['is-d']['description'] = 'ключ ' + F.KEY
        self.fake.issues['is-d']['title'] = F.KEY
        self.fake.add_file('is-d', 'fl-k', 'env.txt', ('KEY=' + F.KEY).encode())
        self.state()
        for p in ('/data.js', '/api/issue/is-d', '/api/file/fl-k?issue=is-d', '/', '/lite.html'):
            self.assertEqual(self.req('GET', p)[0], 200, p)
        self.fake.down = True
        self.ps.app.state.invalidate()
        self.req('GET', '/api/state')
        self.req('POST', '/api/comment', {'key': self.key(), 'issue': 'is-d', 'text': 'т'})
        self.fake.down, self.fake.reject = False, 403
        self.req('POST', '/api/comment', {'key': self.key(), 'issue': 'is-d', 'text': 'т'})
        os.chmod(self.cfg['key_file'], 0o644)
        self.ps.app.state.invalidate()
        self.assertEqual(self.req('GET', '/api/state')[0], 503)
        for chunk in self.seen:
            self.assertNotIn(F.KEY.encode(), chunk)
        self.assertNotIn(F.KEY, self.err.getvalue())
        for root, _, files in os.walk(self.cfg['state_dir']):
            for name in files:
                with open(os.path.join(root, name), 'rb') as f:
                    self.assertNotIn(F.KEY.encode(), f.read(), name)


class TestAnswer(Base):
    def test_answer_body_and_journal(self):
        self.login()
        st, body, _ = self.req('POST', '/api/answer', self.answer(answers=[{'questionId': 'qa', 'optionIds': ['o2']}]))
        self.assertEqual(st, 200, body)
        (_, path, sent), = self.fake.log
        self.assertEqual(path, '/api/issues/is-q/interactions/in-1/respond')
        self.assertEqual(sent['answers'], [{'questionId': 'qa', 'optionIds': ['o2']}])
        self.assertIn('Семейные выходные', sent['summaryMarkdown'])
        with open(os.path.join(self.cfg['state_dir'], 'journal.jsonl'), encoding='utf-8') as f:
            rec = json.loads(f.readlines()[-1])
        self.assertEqual((rec['what'], rec['issue'], rec['ask'], rec['result']), ('answer', 'is-q', 'in-1', 'ок'))
        self.assertTrue(rec['shown'] and rec['at'] and rec['who'])

    def test_bad_answers_not_sent(self):
        self.login()
        for answers in ([], [{'questionId': 'qa', 'optionIds': ['zzz']}], [{'questionId': 'qa', 'optionIds': ['o1', 'o2']}],
                        [{'questionId': 'nope', 'optionIds': ['o1']}], [{'questionId': 'qa', 'optionIds': []}], 'да'):
            st, _, _ = self.req('POST', '/api/answer', self.answer(answers=answers))
            self.assertEqual(st, 400, answers)
        self.assertEqual(self.fake.log, [])

    def test_double_click_one_answer(self):
        self.login()
        for same_key in (True, False):
            with self.subTest(same_key=same_key):
                self.fake.log.clear()
                self.fake.inters['is-q'][0]['status'] = 'pending'
                self.fake.issues['is-q']['reviewAttention'] = {'paths': [{'kind': 'interaction', 'responder': 'Board'}]}
                first = self.answer()
                bodies = [first, first if same_key else dict(first, key=self.key())]
                out = []
                ts = [threading.Thread(target=lambda b=b: out.append(self.req('POST', '/api/answer', b)[0])) for b in bodies]
                [t.start() for t in ts]
                [t.join() for t in ts]
                self.assertEqual(sorted(out), [200, 200] if same_key else [200, 409])
                self.assertEqual(len(self.fake.writes('respond')), 1)

    def test_broken_after_send(self):
        self.login()
        body = self.answer()
        self.fake.lose = 1
        st, out, _ = self.req('POST', '/api/answer', body)
        self.assertEqual((st, out['error']), (502, 'down'))
        st, out, _ = self.req('POST', '/api/answer', body)
        self.assertEqual(st, 200, out)
        self.assertEqual(len(self.fake.writes('respond')), 1)

    def test_digest_broken_after_comment(self):
        self.login()
        items = {'1': {'choice': 'yes'}, '2': {'choice': 'no', 'text': 'ждём неделю'}, '3': {'choice': 'own', 'text': 'только звонок'}}
        body = self.answer('tis-d', items=items)
        self.fake.lose = 1
        self.assertEqual(self.req('POST', '/api/answer', body)[0], 502)
        self.assertEqual(self.req('POST', '/api/answer', body)[0], 200)
        comments = self.fake.writes('comments')
        self.assertEqual(len(comments), 1)
        self.assertTrue(comments[0][2]['body'].startswith('1 да, 2 нет: ждём неделю, 3: только звонок'))
        issue = self.fake.issues['is-d']
        self.assertEqual((issue['assigneeAgentId'], issue['assigneeUserId'], issue['status']), ('ag-strategist', None, 'todo'))
        self.assertNotIn('tis-d', [a['id'] for a in self.state()['asks']])

    def test_digest_needs_all_items(self):
        self.login()
        self.assertEqual(self.req('POST', '/api/answer', self.answer('tis-d', items={'1': {'choice': 'yes'}}))[0], 400)
        self.assertEqual(self.fake.log, [])

    def test_changed_while_answering(self):
        self.login()
        body = self.answer()
        self.fake.inters['is-q'][0]['payload']['questions'][0]['prompt'] = 'Совсем другой вопрос'
        st, out, _ = self.req('POST', '/api/answer', body)
        self.assertEqual((st, out['error']), (409, 'changed'))
        self.assertEqual(self.fake.log, [])
        self.assertEqual(self.ask('in-1')['questions'][0]['prompt'], 'Совсем другой вопрос')
        self.assertEqual(self.req('POST', '/api/answer', self.answer())[0], 200)

    def test_confirm(self):
        self.login()
        st, _, _ = self.req('POST', '/api/answer', self.answer('in-2', decision='reject', text='после праздников'))
        self.assertEqual(st, 200)
        self.assertEqual(self.fake.log[-1][1:], ('/api/issues/is-c/interactions/in-2/reject', {'reason': 'после праздников'}))

    def test_key_reused_for_other_body(self):
        self.login()
        self.assertEqual(self.req('POST', '/api/issue', {'key': 'same-key-1', 'text': 'раз'})[0], 200)
        self.assertEqual(self.req('POST', '/api/issue', {'key': 'same-key-1', 'text': 'два'})[0], 409)


class TestTasks(Base):
    def test_new_issue_default_lead_and_review(self):
        self.login()
        s = self.state()
        designer = next(p['id'] for p in s['people'] if p['role'] == 'Дизайнер')
        project = s['projects'][0]['id']
        self.assertEqual(self.req('POST', '/api/issue', {'key': self.key(), 'text': 'Собрать отчёт\nза декабрь'})[0], 200)
        st, out, _ = self.req('POST', '/api/issue', {'key': self.key(), 'text': 'Нарисовать баннер', 'person': designer,
                                                     'project': project, 'priority': 'high'})
        self.assertEqual(st, 200, out)
        first, second = [w[2] for w in self.fake.writes(r'POST .*/issues$')]
        self.assertEqual((first['assigneeAgentId'], first['title'], first['status']), (F.LEAD, 'Собрать отчёт', 'todo'))
        self.assertNotIn('executionPolicy', first)
        self.assertEqual((second['assigneeAgentId'], second['priority']), ('ag-designer', 'high'))
        self.assertIn(second['projectId'], ('pr-bread', 'pr-flowers'))
        self.assertEqual(second['executionPolicy']['stages'][0]['participants'][0]['agentId'], F.LEAD)
        s = self.state()
        row = next(r for r in s['issues'] if r['id'] == out['issue'])
        self.assertEqual((row['person'], row['project']), (designer, project))
        self.assertIn(designer, [t['person'] for t in s['tower']['tasks'] if t['project'] == project])

    def test_new_issue_double_and_broken(self):
        self.login()
        body = {'key': self.key(), 'text': 'Одна задача'}
        out = []
        ts = [threading.Thread(target=lambda: out.append(self.req('POST', '/api/issue', body)[0])) for _ in range(3)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        self.assertEqual(out, [200] * 3)
        body = {'key': self.key(), 'text': 'Вторая задача'}
        self.fake.lose = 1
        self.assertEqual(self.req('POST', '/api/issue', body)[0], 502)
        self.assertEqual(self.req('POST', '/api/issue', body)[0], 200)
        self.assertEqual(len(self.fake.writes(r'POST .*/issues$')), 2)

    def test_done_action_is_replayed_not_repeated(self):
        self.login()
        body = {'key': self.key(), 'text': 'Одна задача'}
        first = self.req('POST', '/api/issue', body)[1]
        self.fake.log.clear()
        self.fake.issues[first['issue']]['title'] = 'Агент переименовал'
        st, again, _ = self.req('POST', '/api/issue', body)
        self.assertEqual((st, again['issue'], again['repeated']), (200, first['issue'], True))
        self.assertEqual(self.fake.log, [])

    def test_broken_create_with_bare_list(self):
        self.login()
        self.fake.bare_list = True
        body = {'key': self.key(), 'text': 'Задача без описаний в списке'}
        self.fake.lose = 1
        self.assertEqual(self.req('POST', '/api/issue', body)[0], 502)
        self.assertEqual(self.req('POST', '/api/issue', body)[0], 200)
        self.assertEqual(len(self.fake.writes(r'POST .*/issues$')), 1)

    def test_upload_and_attach(self):
        self.login()
        st, up, _ = self.req('POST', '/api/upload?name=..%2F..%2Fetc%2Fsmeta.pdf', b'%PDF data',
                             headers={'Content-Type': 'application/octet-stream'})
        self.assertEqual((st, up['name']), (200, 'smeta.pdf'))
        st, out, _ = self.req('POST', '/api/issue', {'key': self.key(), 'text': 'С файлом', 'uploads': [up['upload']]})
        self.assertEqual(st, 200, out)
        st, det, _ = self.req('GET', '/api/issue/' + out['issue'])
        self.assertEqual([f['name'] for f in det['files']], ['smeta.pdf'])
        st, data, h = self.req('GET', '/api/file/%s?issue=%s' % (det['files'][0]['id'], out['issue']))
        self.assertEqual((data, h['Content-Type']), (b'%PDF data', 'application/pdf'))
        self.assertEqual(os.listdir(os.path.join(self.cfg['state_dir'], 'uploads')), [])
        for bad in (['../../key'], ['0' * 32]):
            self.assertEqual(self.req('POST', '/api/issue', {'key': self.key(), 'text': 'т', 'uploads': bad})[0], 400)

    def test_files_only_own_company_and_no_traversal(self):
        self.login()
        self.fake.add('is-x', title='Чужая', status='todo')
        self.fake.issues['is-x']['companyId'] = 'other-company'
        self.fake.add_file('is-x', 'fl-x', 'secret.txt', b'secret')
        self.fake.issues.pop('is-t')
        for p in ('/api/file/fl-x?issue=is-x', '/api/file/fl-x?issue=is-q', '/api/file/fl-1?issue=is-d', '/api/file/fl-1',
                  '/api/file/..%2F..%2Fkey?issue=is-q', '/api/file/../key', '/api/file/fl-1?issue=../companies',
                  '/api/issue/is-x', '/api/issue/..%2Fis-q'):
            st, body, _ = self.req('GET', p)
            self.assertEqual(st, 404, p)
        for name, extra in (('cancel', {}), ('comment', {'text': 'т'}), ('return', {'text': 'т'}), ('priority', {'priority': 'low'})):
            st, _, _ = self.req('POST', '/api/' + name, dict(extra, key=self.key(), issue='is-x'))
            self.assertEqual(st, 404, name)
        self.assertEqual(self.fake.log, [])
        st, data, h = self.req('GET', '/api/file/fl-2?issue=is-q')
        self.assertEqual((h['Content-Type'], h['Content-Disposition'].split(';')[0]), ('application/octet-stream', 'attachment'))
        st, data, h = self.req('GET', '/api/file/fl-1?issue=is-q')
        self.assertEqual(h['Content-Disposition'].split(';')[0], 'inline')

    def test_comment_return_cancel_priority(self):
        self.login()
        for name, extra in (('comment', {'text': 'Побольше зелёного'}), ('priority', {'priority': 'critical'}),
                            ('return', {'text': 'Переделать подписи'}), ('cancel', {})):
            st, out, _ = self.req('POST', '/api/' + name, dict(extra, key=self.key(), issue='is-w'))
            self.assertEqual(st, 200, out)
        i = self.fake.issues['is-w']
        self.assertEqual((i['status'], i['priority'], i['assigneeAgentId']), ('cancelled', 'critical', 'ag-designer'))
        st, det, _ = self.req('GET', '/api/issue/is-w')
        self.assertEqual([c['who'] for c in det['comments']], ['Дизайнер', 'Вы', 'Вы'])
        self.assertEqual(det['comments'][1]['body'], 'Побольше зелёного')


class TestReview(Base):
    def test_review_ask_accept_and_return(self):
        self.login()
        self.fake.add_review()
        a = self.ask('ris-r')
        self.assertEqual((a['type'], a['title'], a['work']), ('review', 'Принять работу?', 'Макет листовки для пекарни'))
        self.assertIn('два', a['result'])
        self.assertIn(a['decision'], [d['id'] for d in self.state()['tower']['decisions']])
        st, out, _ = self.req('POST', '/api/answer', self.answer('ris-r', decision='reject'))
        self.assertEqual(st, 400, out)
        self.assertEqual(self.fake.log, [])
        body = self.answer('ris-r', decision='accept')
        self.assertEqual(self.req('POST', '/api/answer', body)[0], 200)
        (method, path, sent), = self.fake.log
        self.assertEqual((method, path, sent['status']), ('PATCH', '/api/issues/is-r', 'done'))
        self.assertTrue(sent['comment'].startswith('Принято.'))
        self.assertNotIn('ris-r', [a['id'] for a in self.state()['asks']])
        self.fake.log.clear()
        self.fake.add_review('is-r2')
        st, out, _ = self.req('POST', '/api/answer', self.answer('ris-r2', decision='reject', text='Крупнее адрес'))
        self.assertEqual(st, 200, out)
        self.assertEqual(self.fake.log[0][2]['status'], 'in_progress')
        self.assertTrue(self.fake.log[0][2]['comment'].startswith('Крупнее адрес'))

    def test_new_result_means_new_question(self):
        self.login()
        self.fake.add_review()
        body = self.answer('ris-r', decision='accept')
        self.fake.comments['is-r'].append({'id': 'x', 'authorAgentId': 'ag-designer', 'createdAt': F.now(), 'body': 'Переделал.'})
        st, out, _ = self.req('POST', '/api/answer', body)
        self.assertEqual((st, out['error']), (409, 'changed'))
        self.assertEqual(self.fake.log, [])

    def test_agent_review_is_not_owner_question(self):
        self.login()
        self.fake.add_review()
        self.fake.issues['is-r'].update(assigneeUserId=None, executionState={
            'status': 'pending', 'currentParticipant': {'type': 'agent', 'agentId': F.LEAD}})
        self.assertNotIn('ris-r', [a['id'] for a in self.state()['asks']])

    def test_other_user_is_not_owner(self):
        self.login()
        self.fake.issues['is-d']['assigneeUserId'] = 'somebody'
        self.assertNotIn('tis-d', [a['id'] for a in self.state()['asks']])

    def test_owner_id_required(self):
        path = os.path.join(self.dir, 'config.json')
        with open(path) as f:
            raw = json.load(f)
        del raw['owner_user_id']
        with open(path, 'w') as f:
            json.dump(raw, f)
        self.assertRaises(config.ConfigError, config.load, path)


class TestProverka(Base):
    def run_it(self):
        out = []
        rc = proverka.run(self.cfg, out.append)
        return rc, '\n'.join(out)

    def made(self):
        return [i for i in self.fake.issues.values() if i['title'] == 'ТЕСТ, закрыть']

    def test_all_ok_and_cancelled_without_waking(self):
        before = json.dumps({k: v for k, v in self.fake.issues.items()}, sort_keys=True)
        rc, out = self.run_it()
        self.assertEqual(rc, 0, out)
        for n in range(1, 8):
            self.assertIn('[%d]' % n, out)
        self.assertNotIn(F.KEY, out)
        issue, = self.made()
        self.assertEqual(issue['status'], 'cancelled')
        create = self.fake.writes(r'POST .*/issues$')[0][2]
        self.assertEqual(create['status'], 'backlog')
        self.assertFalse([w for w in self.fake.log if isinstance(w[2], dict) and w[2].get('status') == 'todo' and w[2].get('assigneeAgentId')])
        self.assertTrue(all(w[1].startswith('/api/issues/' + issue['id']) or issue['id'] in w[1] or w[1].endswith('/issues') for w in self.fake.log))
        self.fake.issues.pop(issue['id'])
        self.assertEqual(json.dumps(self.fake.issues, sort_keys=True), before)

    def test_failure_reported_and_still_cancelled(self):
        real = self.fake.handle

        def handle(method, path, *rest):
            if method == 'POST' and path.endswith('/interactions'):
                return 400, {'error': 'no'}
            return real(method, path, *rest)

        self.fake.handle = handle
        rc, out = self.run_it()
        self.assertEqual(rc, 1)
        self.assertIn('СБОЙ     [1]', out)
        self.assertEqual(self.made()[0]['status'], 'cancelled')


class TestDigest(unittest.TestCase):
    def test_parse(self):
        p = digest.parse(F.DIGEST)
        self.assertEqual([(i['n'], i['yesno']) for i in p['items']], [(1, True), (2, True), (3, True)])
        self.assertEqual(p['items'][1]['title'], 'Отключить объявление с пионами')
        self.assertIn('три дня', p['intro'])
        self.assertIn('Отчёты ушли вовремя', p['outro'])

    def test_not_parsed(self):
        for t in ('просто текст', '## 1. Отчёт\nбез вопроса', '## 1. А: да / нет\n## 1. Б: да / нет',
                  '```\n## 1. в коде: да / нет\n```', '## 1. А: да / нет\n## Прочее\nх\n## 2. Б: да / нет', None):
            self.assertIsNone(digest.parse(t), t)


if __name__ == '__main__':
    unittest.main()
