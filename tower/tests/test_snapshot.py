"""Тесты tools/snapshot.py. Сеть наружу не ходим: сервер только на 127.0.0.1."""
import contextlib
import datetime as dt
import http.server
import io
import json
import os
import re
import shutil
import sys
import tempfile
import threading
import time
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, 'tools'))
import snapshot as S  # noqa: E402

NOW = dt.datetime.now().astimezone()
KEY = 'pcp_testkey_abcdef0123456789XYZ'
UUID = '00000000-0000-0000-0000-000000000003'


def ago(**kw):
    return (NOW - dt.timedelta(**kw)).isoformat()


def agent(id_, name, status='idle', role='', title=''):
    return {'id': id_, 'name': name, 'role': role, 'title': title, 'status': status}


def project(id_, name, **kw):
    d = {'id': id_, 'name': name, 'status': 'active', 'color': '#2f6f8f', 'description': 'СЕКРЕТНОЕ ОПИСАНИЕ'}
    d.update(kw)
    return d


def issue(id_, status, **kw):
    d = {'id': id_, 'title': 'Задача ' + id_, 'status': status, 'projectId': 'P1',
         'updatedAt': ago(minutes=5)}
    d.update(kw)
    return d


def by_role(out, role):
    ids = [p['id'] for p in out['people'] if p['role'] == role]
    assert len(ids) == 1, (role, out['people'])
    return ids[0]


def proj_id(out, name):
    ids = [p['id'] for p in out['projects'] if p['name'] == name]
    assert len(ids) == 1, (name, out['projects'])
    return ids[0]


def load_json(path):
    with open(path, encoding='utf-8') as f:
        return json.load(f)


def read_text(path):
    with open(path, encoding='utf-8') as f:
        return f.read()


def task_of(out, person_id, project_id):
    found = [t for t in out['tasks'] if t['person'] == person_id and t['project'] == project_id]
    assert len(found) == 1, (person_id, project_id, out['tasks'])
    return found[0]


def base_data():
    agents = [
        agent('A1', 'Байер'),
        agent('A2', 'Дизайнер', status='error'),
        agent('A3', 'Тимлид'),
        agent('A4', 'Копирайтер', status='terminated'),
        agent('A5', 'Скаут заявок'),
        agent('A6', 'Пресейл', status='terminated'),
    ]
    projects = [project('P1', 'Проект один'), project('P2', 'Архив', archivedAt=ago(days=3))]
    issues = [
        issue('I1', 'in_progress', assigneeAgentId='A1'),
        issue('I2', 'in_progress', assigneeAgentId='A2'),
        issue('I3', 'in_review', assigneeAgentId='A1'),
        issue('I4', 'todo', assigneeUserId='U1', assigneeAgentId='A5', title='Ждёт бюджет'),
        issue('I5', 'blocked', assigneeAgentId='A4', title='Ждёт доступа'),
        issue('I6', 'blocked', blockedBy=['I1'], assigneeAgentId='A1'),
        issue('I7', 'backlog', assigneeUserId='U1'),
        issue('I8', 'cancelled', assigneeAgentId='A1'),
        issue('I9', 'strange', assigneeAgentId='A1'),
        issue('I10', 'done', completedAt=NOW.isoformat()),
        issue('I11', 'done', completedAt=ago(days=1)),
        issue('I12', 'strange', hiddenAt=ago(minutes=1)),
        issue('I13', 'todo', assigneeAgentId='A1'),
        issue('I14', 'in_progress', assigneeAgentId='NOPE'),
        issue('I15', 'in_progress', assigneeAgentId='A2', projectId='P9'),
        issue('I16', 'todo', assigneeUserId='U1', projectId='P2'),
    ]
    return agents, projects, issues


class ClassifyAndStatuses(unittest.TestCase):
    def test_statuses_and_mapping(self):
        agents, projects, issues = base_data()
        out = S.build(agents, projects, issues, NOW)
        self.assertEqual(out['unknown'], 1)
        self.assertEqual(out['doneToday'], 1)
        # Архив попал: по нему есть показываемая задача I16; Без проекта — последним
        self.assertEqual([p['name'] for p in out['projects']], ['Архив', 'Проект один', 'Без проекта'])
        mgr = by_role(out, 'Тимлид')
        p1 = proj_id(out, 'Проект один')
        pnone = proj_id(out, 'Без проекта')
        self.assertTrue([p for p in out['people'] if p.get('manager')][0]['id'] == mgr)
        self.assertEqual(sum(1 for p in out['people'] if p.get('manager')), 1)
        self.assertEqual(task_of(out, by_role(out, 'Байер'), p1)['state'], 'working')
        self.assertEqual(task_of(out, by_role(out, 'Дизайнер'), p1)['state'], 'error')
        self.assertEqual(task_of(out, by_role(out, 'Дизайнер'), pnone)['state'], 'error')
        rev = task_of(out, mgr, p1)
        self.assertEqual(rev['state'], 'working')
        self.assertTrue(rev['title'].startswith('Проверяет: '))
        self.assertEqual(task_of(out, by_role(out, 'Скаут заявок'), p1)['state'], 'waiting')
        self.assertEqual(task_of(out, by_role(out, 'Копирайтер'), p1)['state'], 'blocked')
        # уволенный без задач в людях не попадает; уволенный с задачей (Копирайтер) попадает
        self.assertFalse(any(p['role'] == 'Пресейл' for p in out['people']))
        self.assertTrue(any(p['role'] == 'Копирайтер' for p in out['people']))
        # blocked без ожидания владельца — не решение, а состояние blocked на этаже исполнителя
        self.assertEqual(task_of(out, by_role(out, 'Копирайтер'), p1)['title'], 'Ждёт доступа')
        # не показываются: backlog, cancelled, todo без владельца, неизвестный агент
        self.assertEqual(len(out['decisions']), 2)  # I4 (todo с владельцем) и I16 (архивный проект, задача показываемая)
        self.assertEqual(sorted(d['title'] for d in out['decisions']), ['Ждёт бюджет', 'Задача I16'])
        for d in out['decisions']:
            self.assertEqual(d['why'], 'Ждёт ответа владельца')
            self.assertRegex(d['since'], r'^с \d\d:\d\d$')

    def test_merge_one_person_one_project(self):
        agents = [agent('A1', 'Байер')]
        projects = [project('P1', 'Один')]
        issues = [
            issue('W1', 'in_progress', assigneeAgentId='A1', title='Старая', updatedAt=ago(hours=2)),
            issue('W2', 'in_progress', assigneeAgentId='A1', title='Новая', updatedAt=ago(minutes=1)),
            issue('W3', 'todo', assigneeUserId='U1', assigneeAgentId='A1', title='Жду', updatedAt=ago(minutes=9)),
        ]
        out = S.build(agents, projects, issues, NOW)
        pid = by_role(out, 'Байер')
        tasks = [t for t in out['tasks'] if t['person'] == pid]
        self.assertEqual(len(tasks), 1)
        self.assertEqual(tasks[0]['state'], 'waiting')
        self.assertEqual(tasks[0]['title'], 'Жду')
        self.assertEqual(tasks[0]['detail'], 'Ещё задач: 2')

    def test_cap_11_waiting_first(self):
        agents = [agent('M', 'Тимлид')] + [agent('W%02d' % i, 'Агент %02d' % i) for i in range(12)] \
            + [agent('R%02d' % i, 'Рабочий %02d' % i) for i in range(3)]
        projects = [project('P1', 'Один')]
        issues = [issue('W%02d' % i, 'todo', assigneeUserId='U1', assigneeAgentId='W%02d' % i,
                        updatedAt=ago(hours=i + 1)) for i in range(12)]
        issues += [issue('R%02d' % i, 'in_progress', assigneeAgentId='R%02d' % i) for i in range(3)]
        out = S.build(agents, projects, issues, NOW)
        p1 = out['projects'][0]['id']
        on_floor = [t for t in out['tasks'] if t['project'] == p1 and t['person'] != by_role(out, 'Тимлид')]
        self.assertEqual(len(on_floor), 11)
        self.assertTrue(all(t['state'] == 'waiting' for t in on_floor))
        self.assertEqual(len(out['decisions']), 11)
        task_ids = {t['id'] for t in out['tasks']}
        self.assertTrue(all(d['task'] in task_ids for d in out['decisions']))

    def test_twenty_projects(self):
        agents = [agent('A1', 'Байер')]
        projects = [project('P%d' % i, 'Проект номер %d с длинным именем' % i) for i in range(20)]
        issues = [issue('I%d' % i, 'in_progress', assigneeAgentId='A1', projectId='P%d' % i) for i in range(20)]
        out = S.build(agents, projects, issues, NOW)
        self.assertEqual(len(out['projects']), 20)
        self.assertTrue(all(p['short'] == p['name'] for p in out['projects']))  # без тире и скобок имя не режется
        self.assertTrue(all(re.fullmatch(r'#[0-9a-f]{6}', p['accent']) for p in out['projects']))

    def test_empty_company(self):
        out = S.build([], [], [], NOW)
        self.assertEqual(out['projects'], [])
        self.assertEqual(out['tasks'], [])
        self.assertEqual(out['decisions'], [])
        self.assertEqual(out['people'], [{'id': 'lead', 'role': 'Тимлид', 'kit': 'teamlead', 'manager': True}])
        self.assertEqual((out['doneToday'], out['unknown']), (0, 0))

    def test_garbage_types_do_not_crash(self):
        agents = [None, 'x', {'id': ['bad']}, {'id': 'A1', 'name': 5, 'status': None}]
        projects = {'a': 1}
        issues = ['x', None, {'id': 1, 'status': None}, {'id': 'I', 'status': 'todo', 'assigneeUserId': 7},
                  {'id': 'J', 'status': 'in_progress', 'assigneeAgentId': 'A1', 'projectId': ['x'],
                   'title': None, 'updatedAt': 'не дата'}]
        out = S.build(agents, projects, issues, NOW)
        self.assertIsInstance(out['tasks'], list)
        self.assertEqual(out['projects'][0]['name'], 'Без проекта')

    def test_public_mode(self):
        agents, projects, issues = base_data()
        out = S.build(agents, projects, issues, NOW, public=True)
        self.assertTrue(out['public'])
        self.assertEqual([p['name'] for p in out['projects']], ['Проект 1', 'Проект 2', 'Проект 3'])
        self.assertEqual([p['short'] for p in out['projects']], ['Проект 1', 'Проект 2', 'Проект 3'])
        titles = {t['title'] for t in out['tasks']}
        self.assertLessEqual(titles, {'Задача в работе', 'Проверяет задачу', 'Ждёт решения', 'Ошибка в задаче',
                                      'Задача заблокирована'})
        self.assertIn('Проверяет задачу', titles)
        self.assertEqual({d['title'] for d in out['decisions']}, {'Ждёт решения'})
        roles = {p['role'] for p in out['people']}
        self.assertIn('Байер', roles)  # роль по kit: Байер
        self.assertIn('Тимлид', roles)
        self.assertNotIn('Проект один', json.dumps(out, ensure_ascii=False))

    def test_safety_no_secrets_fields_or_uuid(self):
        agents = [agent(UUID, 'boss@example.com звонит +380 00 000 00 00', title='https://x.test/a ' + KEY)]
        projects = [project(UUID, 'Тест ' + KEY, description='секрет описания')]
        issues = [issue('I1', 'in_progress', assigneeAgentId=UUID, projectId=UUID,
                        title='Срок 2026-12-22 и 22.12.2026, ссылка https://x.test/a, ключ ' + KEY + ' ' + UUID)]
        out = S.build(agents, projects, issues, NOW)
        text = json.dumps(out, ensure_ascii=False)
        self.assertNotIn('boss@', text)
        self.assertNotIn('+380', text)
        self.assertNotIn('секрет', text)
        self.assertNotIn('description', text)
        self.assertNotIn(UUID, text)
        self.assertIn('2026-12-22', text)
        self.assertIn('22.12.2026', text)
        self.assertIn('[почта]', text)
        self.assertIn('[номер]', text)
        self.assertIn('[ссылка]', text)
        scrubbed = S._scrub(out, KEY)
        self.assertNotIn(KEY, json.dumps(scrubbed, ensure_ascii=False))

    def test_clean_rules(self):
        self.assertEqual(S._clean('a\x00b\tc', 140), 'ab c')
        self.assertEqual(S._clean('x' * 300, 140), 'x' * 140)
        self.assertIn('2026-12-22', S._clean('2026-12-22', 140))
        self.assertEqual(S._clean('sk-abcdefghijk', 140), '[вырезано]')
        self.assertEqual(S._clean('pcp_abcdefgh', 140), '[вырезано]')
        self.assertEqual(S._clean('ab12cd34ef56gh78ij90kl12', 140), '[вырезано]')
        self.assertEqual(S._clean('abcdefghijklmnopqrstuvwx', 140), 'abcdefghijklmnopqrstuvwx')
        self.assertEqual(S._clean(None, 10), '')


class RenderAndWrite(unittest.TestCase):
    def test_escaping_title_and_no_raw_lt(self):
        agents = [agent('A1', '<b>Байер</b>')]
        projects = [project('P1', '</script><img onerror=1>')]
        issues = [issue('I1', 'in_progress', assigneeAgentId='A1', projectId='P1',
                        title='</script><img src=x onerror=alert(1)>')]
        out = S.build(agents, projects, issues, NOW)
        text = S._render(out)
        self.assertNotIn('<', text)
        self.assertNotIn('>', text)
        self.assertNotIn('&', text)
        self.assertEqual(json.loads(text)['tasks'][0]['title'].startswith('</script>'), True)
        self.assertIn('\\u003c/script\\u003e', text)

    def test_names_limits(self):
        agents = [agent('A1', 'Я' * 100)]
        out = S.build(agents, [], [], NOW)
        self.assertLessEqual(len(out['people'][1]['role']), 40)


class _Srv:
    """Локальный сервер на 127.0.0.1, отдаёт routes[path] = (код, тело, заголовки)."""

    def __init__(self, test, routes):
        self.seen = []
        seen = self.seen

        class H(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                seen.append((self.path, self.headers.get('Authorization')))
                status, body, extra = routes.get(self.path, (404, '{}', {}))
                self.send_response(status)
                for k, v in extra.items():
                    self.send_header(k, v)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(body.encode('utf-8'))

            def log_message(self, *a):
                pass

        srv = http.server.ThreadingHTTPServer(('127.0.0.1', 0), H)
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        test.addCleanup(srv.server_close)
        test.addCleanup(srv.shutdown)
        self.port = srv.server_address[1]


def _ok_routes(prefix, agents=None, projects=None, issues=None):
    j = json.dumps
    return {
        prefix + '/agents': (200, j(agents if agents is not None else []), {}),
        prefix + '/projects': (200, j(projects if projects is not None else []), {}),
        prefix + '/issues?limit=1000': (200, j(issues if issues is not None else []), {}),
    }


class MainTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='snaptest-')
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.out = os.path.join(self.tmp, 'out')

    def env_file(self, port, suffix=''):
        path = os.path.join(self.tmp, 'env' + suffix)
        with open(path, 'w', encoding='utf-8') as f:
            f.write('# комментарий\n')
            f.write('PAPERCLIP_API_URL="http://127.0.0.1:%d%s"\n' % (port, suffix and '/api' or ''))
            f.write('PAPERCLIP_API_KEY=\'%s\'  # ключ\n' % KEY)
            f.write('PAPERCLIP_COMPANY_ID=co1\n')
        return path

    def run_main(self, argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = S.main(argv)
        return code, out.getvalue(), err.getvalue()

    def test_success_writes_both_files_public(self):
        agents, projects, issues = base_data()
        srv = _Srv(self, _ok_routes('/api/companies/co1', agents, projects, issues))
        code, out, err = self.run_main(['--env', self.env_file(srv.port), '--out', self.out, '--public'])
        self.assertEqual(code, 0, err)
        self.assertNotIn(KEY, out + err)
        data = load_json(os.path.join(self.out, 'data.json'))
        js = read_text(os.path.join(self.out, 'data.js'))
        self.assertTrue(js.startswith('window.HONOR_DATA='))
        self.assertTrue(js.endswith(';\n'))
        self.assertNotIn('<', js)
        self.assertEqual(json.loads(js[len('window.HONOR_DATA='):-2]), data)
        self.assertTrue(data['public'])
        self.assertTrue(all(auth == 'Bearer ' + KEY for _, auth in srv.seen))
        self.assertEqual(sorted(p for p, _ in srv.seen), sorted([
            '/api/companies/co1/agents', '/api/companies/co1/projects', '/api/companies/co1/issues?limit=1000']))

    def test_questions_fetched_for_board_issue_only(self):
        agents, projects, _ = base_data()
        issues = [issue('X 1', 'in_review', assigneeAgentId='A1', reviewAttention=BOARD), issue('X2', 'in_review', reviewAttention=BOARD)]
        routes = _ok_routes('/api/companies/co1', agents, projects, issues)
        routes['/api/issues/X%201/interactions'] = (200, json.dumps({'interactions': [interaction(questions=QUESTIONS)]}), {})
        srv = _Srv(self, routes)  # у X2 ответа нет (404): снимок всё равно пишется
        code, out, err = self.run_main(['--env', self.env_file(srv.port), '--out', self.out])
        self.assertEqual(code, 0, err)
        self.assertIn('Вопросы не прочитаны у задач: 1', err)
        data = load_json(os.path.join(self.out, 'data.json'))
        qs = [d.get('questions') for d in data['decisions']]
        self.assertEqual(sorted(len(q) if q else 0 for q in qs), [0, 3])
        self.assertEqual(sorted(p for p, _ in srv.seen if 'interactions' in p), ['/api/issues/X%201/interactions', '/api/issues/X2/interactions'])
        self.assertTrue(all(auth == 'Bearer ' + KEY for _, auth in srv.seen))

    def test_api_suffix_not_doubled_and_empty_company(self):
        srv = _Srv(self, _ok_routes('/api/companies/co1'))
        code, out, err = self.run_main(['--env', self.env_file(srv.port, suffix='x'), '--out', self.out])
        self.assertEqual(code, 0, err)
        self.assertFalse(any('/api/api' in p for p, _ in srv.seen))
        data = load_json(os.path.join(self.out, 'data.json'))
        self.assertEqual(data['projects'], [])
        self.assertEqual(data['people'][0]['manager'], True)

    def test_twenty_projects_via_main_and_wrapped_lists(self):
        projects = {'data': [project('P%d' % i, 'Этаж %d' % i) for i in range(20)]}
        routes = _ok_routes('/api/companies/co1', agents={'items': [agent('A1', 'Байер')]})
        routes['/api/companies/co1/projects'] = (200, json.dumps(projects), {})
        srv = _Srv(self, routes)
        code, out, err = self.run_main(['--env', self.env_file(srv.port), '--out', self.out])
        self.assertEqual(code, 0, err)
        data = load_json(os.path.join(self.out, 'data.json'))
        self.assertEqual(len(data['projects']), 20)

    def test_api_error_keeps_old_files(self):
        routes = _ok_routes('/api/companies/co1')
        routes['/api/companies/co1/issues?limit=1000'] = (500, '{"error":"x"}', {})
        srv = _Srv(self, routes)
        os.makedirs(self.out)
        with open(os.path.join(self.out, 'data.js'), 'w', encoding='utf-8') as f:
            f.write('OLD')
        code, out, err = self.run_main(['--env', self.env_file(srv.port), '--out', self.out])
        self.assertEqual(code, 1)
        self.assertNotIn(KEY, out + err)
        self.assertEqual(read_text(os.path.join(self.out, 'data.js')), 'OLD')
        self.assertFalse(os.path.exists(os.path.join(self.out, 'data.json')))

    def test_redirect_not_followed(self):
        routes = {'/api/companies/co1/agents': (302, '', {'Location': 'http://127.0.0.2:9/steal'})}
        srv = _Srv(self, routes)
        code, out, err = self.run_main(['--env', self.env_file(srv.port), '--out', self.out])
        self.assertEqual(code, 1)
        self.assertNotIn(KEY, out + err)
        self.assertEqual([p for p, _ in srv.seen], ['/api/companies/co1/agents'])

    def test_bad_json_and_wrong_type(self):
        routes = _ok_routes('/api/companies/co1')
        routes['/api/companies/co1/agents'] = (200, '{не json', {})
        srv = _Srv(self, routes)
        code, out, err = self.run_main(['--env', self.env_file(srv.port), '--out', self.out])
        self.assertEqual(code, 1)
        self.assertNotIn(KEY, out + err)
        routes['/api/companies/co1/agents'] = (200, '"строка"', {})
        code, out, err = self.run_main(['--env', self.env_file(srv.port), '--out', self.out])
        self.assertEqual(code, 1)
        self.assertFalse(os.path.exists(os.path.join(self.out, 'data.js')))

    def test_missing_env_key_is_named_not_valued(self):
        path = os.path.join(self.tmp, 'envbad')
        with open(path, 'w', encoding='utf-8') as f:
            f.write('PAPERCLIP_API_KEY=%s\n' % KEY)
        code, out, err = self.run_main(['--env', path, '--out', self.out])
        self.assertEqual(code, 1)
        self.assertIn('PAPERCLIP_API_URL', err)
        self.assertNotIn(KEY, out + err)


BOARD = {'paths': [{'kind': 'interaction', 'responder': 'Board'}]}
UTC = dt.timezone.utc


def only_task(out):
    assert len(out['tasks']) == 1, out['tasks']
    return out['tasks'][0]


class OwnerAttention(unittest.TestCase):
    """Правило 1: Board interaction в reviewAttention -> waiting + решение."""

    def run_one(self, st, **kw):
        agents = [agent('A1', 'Байер'), agent('M', 'Тимлид')]
        out = S.build(agents, [project('P1', 'Один')], [issue('X1', st, **kw)], NOW)
        return out

    def test_board_waiting_on_each_of_four_statuses(self):
        for st in ('in_review', 'todo', 'in_progress', 'blocked'):
            with self.subTest(status=st):
                out = self.run_one(st, assigneeAgentId='A1', reviewAttention=BOARD)
                t = only_task(out)
                self.assertEqual(t['state'], 'waiting')
                self.assertEqual(t['person'], by_role(out, 'Байер'))
                self.assertEqual([d['task'] for d in out['decisions']], [t['id']])

    def test_board_without_owner_goes_to_manager(self):
        out = self.run_one('in_progress', reviewAttention=BOARD)
        t = only_task(out)
        self.assertEqual(t['state'], 'waiting')
        self.assertEqual(t['person'], by_role(out, 'Тимлид'))
        self.assertEqual(len(out['decisions']), 1)

    def test_board_beats_review_prefix(self):
        out = self.run_one('in_review', reviewAttention=BOARD)
        t = only_task(out)
        self.assertEqual(t['state'], 'waiting')
        self.assertEqual(t['title'], 'Задача X1')  # без «Проверяет: »

    def test_board_on_todo_without_user_is_shown(self):
        # todo без assigneeUserId обычно скрыт; с Board — показываем
        out = self.run_one('todo', assigneeAgentId='A1', reviewAttention=BOARD)
        self.assertEqual(only_task(out)['state'], 'waiting')

    def test_board_is_case_insensitive_and_responder_object(self):
        variants = [
            {'paths': [{'kind': 'INTERACTION', 'responder': 'board'}]},
            {'paths': [{'kind': 'interaction', 'responder': {'name': 'Board'}}]},
            {'paths': [{'kind': 'interaction', 'responder': {'label': ' BOARD '}}]},
            {'paths': [{'kind': 'interaction', 'responder': {'type': 'Board'}}]},
        ]
        for ra in variants:
            with self.subTest(ra=ra):
                out = self.run_one('in_progress', assigneeAgentId='A1', reviewAttention=ra)
                self.assertEqual(only_task(out)['state'], 'waiting')

    def test_other_kind_responder_or_garbage_is_not_waiting(self):
        junk = [
            {'paths': [{'kind': 'comment', 'responder': 'Board'}]},
            {'paths': [{'kind': 'interaction', 'responder': 'Agent'}]},
            {'paths': [{'kind': 'interaction', 'responder': {'name': 'Тимлид'}}]},
            {'paths': [{'kind': 'interaction', 'responder': None}]},
            {'paths': [{'kind': 'interaction', 'responder': {'type': 5}}]},
            {'paths': [{'kind': None, 'responder': 'Board'}]},
            {'paths': [None, 5, 'x', {}]},
            {'paths': 'строка'},
            {'paths': None},
            {'paths': {'kind': 'interaction', 'responder': 'Board'}},
            'строка',
            None,
            5,
            [BOARD],
        ]
        for ra in junk:
            with self.subTest(ra=ra):
                out = self.run_one('in_progress', assigneeAgentId='A1', reviewAttention=ra)
                self.assertEqual(only_task(out)['state'], 'working')
                self.assertEqual(out['decisions'], [])
        # мусор не роняет и на todo без владельца: как раньше, не показываем
        out = self.run_one('todo', reviewAttention={'paths': 'x'})
        self.assertEqual(out['tasks'], [])
        self.assertEqual(out['decisions'], [])

    def test_old_assignee_user_rule_still_works(self):
        out = self.run_one('todo', assigneeUserId='U1', assigneeAgentId='A1')
        self.assertEqual(only_task(out)['state'], 'waiting')
        self.assertEqual(len(out['decisions']), 1)

    def test_board_public_title(self):
        out = S.build([agent('A1', 'Байер')], [project('P1', 'Один')],
                      [issue('X1', 'in_review', assigneeAgentId='A1', reviewAttention=BOARD)], NOW, public=True)
        self.assertEqual(only_task(out)['title'], 'Ждёт решения')
        self.assertEqual([d['title'] for d in out['decisions']], ['Ждёт решения'])


def interaction(status='pending', **payload):
    """Поддельный ответ Paperclip GET /issues/{id}/interactions (форма по описанию, без живых данных)."""
    return {'id': 'int-1', 'kind': 'ask_user_questions', 'status': status, 'payload': payload}


QUESTIONS = [
    {'id': 'q1', 'prompt': '1. Какие цены берём?', 'helpText': 'ТАЙНЫЙ HELPTEXT', 'description': 'ТАЙНОЕ ОПИСАНИЕ',
     'options': [{'id': 'a', 'label': 'Как в прайсе', 'description': 'ТАЙНОЕ ОПИСАНИЕ', 'recommended': True},
                 {'id': 'b', 'label': 'На 10% ниже'}]},
    {'id': 'q2', 'prompt': '2) Сколько платим коллеге за приведённого клиента?', 'recommended': 'b',
     'options': [{'id': 'a', 'label': '5%'}, {'id': 'b', 'label': '10%'}]},
    {'id': 'q3', 'prompt': 'Отправляем письмо?', 'emailText': 'ТЕКСТ ПИСЬМА', 'options': 'мусор'},
    {'id': 'q4', 'prompt': '   '}, 'мусор', None,
]


class Questions(unittest.TestCase):
    """Вопросы владельцу: только у задач, ждущих Board, только pending, только prompt и варианты."""

    def build(self, interactions, public=False, **kw):
        agents = [agent('A1', 'Байер'), agent('M', 'Тимлид')]
        issues = [issue('X1', 'in_review', assigneeAgentId='A1', reviewAttention=BOARD),
                  issue('X2', 'in_progress', assigneeAgentId='A1'),
                  issue('X3', 'todo', assigneeUserId='U1', assigneeAgentId='A1')]
        return S.build(agents, [project('P1', 'Один')], issues, NOW, public=public, interactions=interactions, **kw)

    def test_prompt_options_recommended(self):
        out = self.build({'X1': [interaction(questions=QUESTIONS, title='ТАЙНЫЙ ЗАГОЛОВОК', body='ТЕКСТ ПИСЬМА'),
                                 interaction('answered', questions=[{'prompt': 'Старый вопрос?'}])]})
        d = [x for x in out['decisions'] if 'questions' in x]
        self.assertEqual(len(d), 1)
        self.assertEqual(d[0]['questions'], [
            {'prompt': 'Какие цены берём?', 'options': [{'label': 'Как в прайсе', 'recommended': True}, {'label': 'На 10% ниже'}]},
            {'prompt': 'Сколько платим коллеге за приведённого клиента?', 'options': [{'label': '5%'}, {'label': '10%', 'recommended': True}]},
            {'prompt': 'Отправляем письмо?', 'options': []},
        ])
        text = json.dumps(out, ensure_ascii=False)
        for bad in ('ТАЙН', 'ТЕКСТ ПИСЬМА', 'Старый вопрос', 'helpText'):
            self.assertNotIn(bad, text)

    def test_only_board_issues_are_asked(self):
        asked = []

        def fetch(iid):
            asked.append(iid)
            return {'interactions': [interaction(questions=QUESTIONS[:1])]}

        out = self.build(fetch)
        self.assertEqual(asked, ['X1'])  # X2 работает, X3 ждёт человека без Board: не дочитываем
        self.assertEqual(sum(1 for d in out['decisions'] if d.get('questions')), 1)

    def test_public_never_asks_and_has_no_questions(self):
        asked = []
        out = self.build(lambda iid: asked.append(iid) or [interaction(questions=QUESTIONS)], public=True)
        self.assertEqual(asked, [])
        self.assertTrue(all('questions' not in d for d in out['decisions']))
        self.assertNotIn('цены', json.dumps(out, ensure_ascii=False))

    def test_garbage_and_missing(self):
        for junk in (None, {}, {'X1': None}, {'X1': 'x'}, {'X1': [None, 5, {'status': 'pending'}, {'status': 'pending', 'payload': {'questions': 'x'}}]}):
            out = self.build(junk)
            self.assertTrue(out['decisions'])
            self.assertTrue(all('questions' not in d for d in out['decisions']), junk)

    def test_short_name(self):
        for name, short in (('7Studio — онбординг (запуск агентством)', '7Studio'), ('ORBITA — наблюдение (другой ИИ)', 'ORBITA'),
                            ('Svitlyna — фотограф (полный цикл)', 'Svitlyna'), ('Крамничка пряничків — запуск и аналитика', 'Крамничка пряничків'),
                            ('Продажи агентства', 'Продажи агентства'), ('Сайт (новый)', 'Сайт'), ('Альфа - бета', 'Альфа'), ('Санкт-Петербург', 'Санкт-Петербург'),
                            ('(черновик)', '(черновик)')):
            out = S.build([agent('M', 'Тимлид')], [project('P1', name)], [], NOW)
            self.assertEqual(out['projects'][0]['short'], short, name)

    def test_mode_from_name_only(self):
        out = S.build([agent('M', 'Тимлид')], [project('P1', 'ORBITA — наблюдение (другой ИИ)'), project('P2', 'Продажи агентства')], [], NOW)
        modes = {p['name']: p.get('mode') for p in out['projects']}
        self.assertEqual(modes, {'ORBITA — наблюдение (другой ИИ)': 'watch', 'Продажи агентства': None})
        pub = S.build([agent('M', 'Тимлид')], [project('P1', 'ORBITA — наблюдение')], [], NOW, public=True)
        self.assertTrue(all('mode' not in p for p in pub['projects']))



class BlockedState(unittest.TestCase):
    """Правило 2: blocked без Board -> state blocked на этаже исполнителя, без решения."""

    def build_one(self, **kw):
        agents = [agent('A1', 'Байер'), agent('A2', 'Дизайнер'), agent('M', 'Тимлид')]
        projects = [project('P1', 'Один')]
        return S.build(agents, projects, [issue('B1', 'blocked', **kw)], NOW)

    def test_blocked_with_blocker_count(self):
        out = self.build_one(assigneeAgentId='A1', blockerAttention={'unresolvedBlockerCount': 2, 'other': 'x'})
        t = only_task(out)
        self.assertEqual(t['state'], 'blocked')
        self.assertEqual(t['detail'], 'Блокеров: 2')
        self.assertEqual(t['person'], by_role(out, 'Байер'))
        self.assertEqual(out['decisions'], [])

    def test_blocked_without_attention(self):
        out = self.build_one(assigneeAgentId='A1')
        t = only_task(out)
        self.assertEqual((t['state'], t['detail']), ('blocked', ''))
        self.assertEqual(out['decisions'], [])

    def test_blocker_count_garbage_gives_no_detail(self):
        for ba in ({'unresolvedBlockerCount': 0}, {'unresolvedBlockerCount': -1}, {'unresolvedBlockerCount': '3'},
                   {'unresolvedBlockerCount': True}, {'unresolvedBlockerCount': 1.5}, {'x': 3}, 'строка', None, 7):
            with self.subTest(ba=ba):
                out = self.build_one(assigneeAgentId='A1', blockerAttention=ba)
                self.assertEqual(only_task(out)['detail'], '')
                self.assertEqual(only_task(out)['state'], 'blocked')

    def test_old_blocked_by_field_is_ignored(self):
        out = self.build_one(assigneeAgentId='A1', blockedBy=['X1', 'X2'])
        self.assertEqual(only_task(out)['state'], 'blocked')
        out = self.build_one(assigneeAgentId='A1', blockedBy=[])
        self.assertEqual(only_task(out)['state'], 'blocked')

    def test_blocked_with_assignee_user_waits_for_decision(self):
        out = self.build_one(assigneeAgentId='A1', assigneeUserId='U1')
        t = only_task(out)
        self.assertEqual(t['state'], 'waiting')
        self.assertEqual(t['person'], by_role(out, 'Байер'))
        self.assertEqual([d['task'] for d in out['decisions']], [t['id']])

    def test_blocked_with_assignee_user_and_blocker_count_waits(self):
        out = self.build_one(assigneeAgentId='A1', assigneeUserId='U1',
                             blockerAttention={'unresolvedBlockerCount': 2})
        self.assertEqual(only_task(out)['state'], 'waiting')
        self.assertEqual(len(out['decisions']), 1)

    def test_blocked_without_user_or_board_stays_blocked(self):
        out = self.build_one(assigneeAgentId='A1', assigneeUserId=None)
        self.assertEqual(only_task(out)['state'], 'blocked')
        self.assertEqual(out['decisions'], [])

    def test_owner_fallback_creator_then_manager(self):
        out = self.build_one(createdByAgentId='A2')
        self.assertEqual(only_task(out)['person'], by_role(out, 'Дизайнер'))
        out = self.build_one()
        self.assertEqual(only_task(out)['person'], by_role(out, 'Тимлид'))

    def test_blocked_without_known_project_goes_to_no_project(self):
        out = S.build([agent('A1', 'Байер')], [], [issue('B1', 'blocked', assigneeAgentId='A1')], NOW)
        self.assertEqual(only_task(out)['state'], 'blocked')
        self.assertEqual(out['projects'][-1]['name'], 'Без проекта')

    def test_priority_on_pair(self):
        projects = [project('P1', 'Один')]
        base = [issue('B1', 'blocked', assigneeAgentId='A1', title='Блок'),
                issue('W1', 'in_progress', assigneeAgentId='A1', title='Работа')]
        idle = [agent('A1', 'Байер', status='idle')]
        err = [agent('A1', 'Байер', status='error')]
        cases = [
            (idle, [], 'working'),
            (idle, [issue('O1', 'in_review', assigneeAgentId='A1', title='Ждёт', reviewAttention=BOARD)], 'waiting'),
            (err, [], 'error'),
        ]
        for agents, extra, want in cases:
            with self.subTest(want=want):
                out = S.build(agents, projects, base + extra, NOW)
                pid = by_role(out, 'Байер')
                self.assertEqual(task_of(out, pid, proj_id(out, 'Один'))['state'], want)
        out = S.build(idle, projects, [issue('B1', 'blocked', assigneeAgentId='A1', title='Блок')], NOW)
        self.assertEqual(only_task(out)['state'], 'blocked')
        self.assertEqual(only_task(out)['title'], 'Блок')

    def test_public_title(self):
        out = S.build([agent('A1', 'Байер')], [project('P1', 'Один')],
                      [issue('B1', 'blocked', assigneeAgentId='A1', title='Секрет')], NOW, public=True)
        self.assertEqual(only_task(out)['title'], 'Задача заблокирована')
        self.assertNotIn('Секрет', json.dumps(out, ensure_ascii=False))

    def test_blocked_detail_with_merge_and_blocker(self):
        agents = [agent('A1', 'Байер')]
        projects = [project('P1', 'Один')]
        issues = [issue('B1', 'blocked', assigneeAgentId='A1', blockerAttention={'unresolvedBlockerCount': 1}),
                  issue('B2', 'blocked', assigneeAgentId='A1', updatedAt=ago(hours=1))]
        out = S.build(agents, projects, issues, NOW)
        self.assertEqual(only_task(out)['detail'], 'Блокеров: 1 · Ещё задач: 1')


class BacklogAndAgents(unittest.TestCase):
    """Статус backlog у проекта не прячет этаж; агент в idle с in_progress — работает."""

    def test_backlog_projects_with_and_without_tasks(self):
        agents = [agent('A1', 'Байер')]
        projects = [project('P1', 'С задачей', status='backlog'), project('P2', 'Пустой', status='backlog')]
        out = S.build(agents, projects, [issue('I1', 'in_progress', assigneeAgentId='A1', projectId='P1')], NOW)
        names = [p['name'] for p in out['projects']]
        self.assertEqual(names, ['Пустой', 'С задачей'])
        self.assertEqual(task_of(out, by_role(out, 'Байер'), proj_id(out, 'С задачей'))['state'], 'working')

    def test_backlog_only_company_shows_all_floors(self):
        projects = [project('P%d' % i, 'Этаж %d' % i, status='backlog') for i in range(3)]
        out = S.build([], projects, [], NOW)
        self.assertEqual(len(out['projects']), 3)

    def test_idle_agent_with_in_progress_is_working(self):
        agents = [agent('A1', 'Байер', status='idle')]
        out = S.build(agents, [project('P1', 'Один')], [issue('I1', 'in_progress', assigneeAgentId='A1')], NOW)
        self.assertEqual(only_task(out)['state'], 'working')

    def test_idle_agent_without_tasks_has_no_floor_tasks(self):
        agents = [agent('A1', 'Байер', status='idle')]
        out = S.build(agents, [project('P1', 'Один')], [], NOW)
        self.assertEqual(out['tasks'], [])
        self.assertEqual(out['decisions'], [])


class KyivDay(unittest.TestCase):
    """Сутки по Киеву: и через zoneinfo, и через запасную формулу EET."""

    def setUp(self):
        saved = S._ZONE
        self.addCleanup(setattr, S, '_ZONE', saved)

    def use_zone(self, on):
        S._ZONE = S._load_zone() if on else None

    def test_done_near_kyiv_midnight(self):
        for on in (True, False):
            with self.subTest(zone=on):
                self.use_zone(on)
                now = dt.datetime(2026, 12, 23, 10, 0, tzinfo=UTC)
                issues = [issue('D1', 'done', completedAt='2026-12-22T22:30:00Z'),  # Киев 23-е 00:30
                          issue('D2', 'done', completedAt='2026-12-22T21:30:00Z')]  # Киев 22-е 23:30
                out = S.build([], [], issues, now)
                self.assertEqual(out['doneToday'], 1)

    def test_since_and_generated_at_in_kyiv(self):
        for on in (True, False):
            with self.subTest(zone=on):
                self.use_zone(on)
                now = dt.datetime(2026, 12, 22, 22, 0, tzinfo=UTC)  # Киев: 23-е 00:00
                out = S.build([agent('A1', 'Байер')], [project('P1', 'Один')],
                              [issue('W1', 'todo', assigneeUserId='U1', assigneeAgentId='A1',
                                     updatedAt='2026-12-22T22:30:00Z')], now)  # Киев: 23-е 00:30
                self.assertEqual(out['generatedAt'], '2026-12-23T00:00:00+02:00')
                self.assertEqual(out['decisions'][0]['since'], 'с 00:30')
                self.assertEqual(out['tasks'][0]['since'], 'с 00:30')

    def test_since_is_date_when_not_today_in_kyiv(self):
        self.use_zone(True)
        now = dt.datetime(2026, 12, 23, 10, 0, tzinfo=UTC)
        out = S.build([], [], [issue('D1', 'done', completedAt='2026-12-22T10:00:00Z')], now)
        self.assertEqual(out['doneToday'], 0)
        out = S.build([agent('A1', 'Байер')], [project('P1', 'Один')],
                      [issue('W1', 'todo', assigneeUserId='U1', assigneeAgentId='A1',
                             updatedAt='2026-12-22T10:00:00Z')], now)
        self.assertEqual(out['tasks'][0]['since'], 'с 22.12')

    def test_summer_time_fallback(self):
        self.use_zone(False)
        now = dt.datetime(2026, 7, 1, 22, 30, tzinfo=UTC)  # Киев летом UTC+3: 2 июля 01:30
        out = S.build([], [], [issue('D1', 'done', completedAt='2026-07-01T22:10:00Z')], now)
        self.assertEqual(out['generatedAt'], '2026-07-02T01:30:00+03:00')
        self.assertEqual(out['doneToday'], 1)

    def test_summer_boundary_fallback(self):
        self.use_zone(False)
        last_mar = S._last_sunday(2026, 3)
        last_oct = S._last_sunday(2026, 10)
        self.assertEqual((last_mar.day, last_oct.day), (29, 25))
        cases = [
            (dt.datetime(2026, 3, 29, 0, 59, tzinfo=UTC), '2026-03-29T02:59:00+02:00'),
            (dt.datetime(2026, 3, 29, 1, 0, tzinfo=UTC), '2026-03-29T04:00:00+03:00'),
            (dt.datetime(2026, 10, 25, 0, 59, tzinfo=UTC), '2026-10-25T03:59:00+03:00'),
            (dt.datetime(2026, 10, 25, 1, 0, tzinfo=UTC), '2026-10-25T03:00:00+02:00'),
        ]
        for now, want in cases:
            with self.subTest(now=now):
                self.assertEqual(S.build([], [], [], now)['generatedAt'], want)

    def test_fallback_matches_zoneinfo(self):
        zone = S._load_zone()
        if zone is None:
            self.skipTest('нет базы поясов Europe/Kyiv')
        start = dt.datetime(2026, 1, 1, tzinfo=UTC)
        for h in range(0, 24 * 366, 7):
            u = start + dt.timedelta(hours=h)
            with self.subTest(utc=u):
                self.assertEqual(u.astimezone(zone).utcoffset(), S._eet_offset(u))

    def test_naive_now_is_utc(self):
        self.use_zone(True)
        out = S.build([], [], [], dt.datetime(2026, 12, 22, 22, 0))
        self.assertEqual(out['generatedAt'], '2026-12-23T00:00:00+02:00')

    def test_independent_of_machine_tz(self):
        if not hasattr(time, 'tzset'):
            self.skipTest('нет tzset на этой платформе')
        old = os.environ.get('TZ')

        def restore_tz():
            if old is None:
                os.environ.pop('TZ', None)
            else:
                os.environ['TZ'] = old
            time.tzset()

        self.addCleanup(restore_tz)
        results = set()
        for tz in ('UTC', 'America/New_York', 'Asia/Tokyo'):
            os.environ['TZ'] = tz
            time.tzset()
            now = dt.datetime(2026, 12, 22, 22, 30, tzinfo=UTC)
            out = S.build([], [], [issue('D1', 'done', completedAt='2026-12-22T22:30:00Z')], now)
            results.add((out['generatedAt'], out['doneToday']))
        self.assertEqual(results, {('2026-12-23T00:30:00+02:00', 1)})


if __name__ == '__main__':
    unittest.main()
