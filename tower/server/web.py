"""HTTP пульта: вход по одноразовой ссылке, сеанс, проверки Host, Origin и CSRF, башня и API."""
import base64
import hashlib
import hmac
import http.cookies
import http.server
import json
import os
import re
import sys
import urllib.parse

from . import actions, config, paperclip, state, store
from .snap import snapshot as S

COOKIE = 'pult_session'
MAX_JSON = 256 * 1024
MAX_UPLOAD = 20 * 1024 * 1024
WRITES = ('answer', 'issue', 'comment', 'return', 'cancel', 'priority')
SCRIPT_RE = re.compile(r'<script[^>]*>(.*?)</script>', re.S)

LOGIN_JS = '''var t=location.hash.slice(1),m=document.getElementById('m');history.replaceState(null,'','/login');
if(!t)m.textContent='Откройте ссылку входа из файла на рабочем столе.';else fetch('/api/login',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({token:t})}).then(function(r){return r.json().then(function(j){if(r.ok)location.replace('/');else m.textContent=j.message})}).catch(function(){m.textContent='Нет связи с пультом.'});'''
PAGE = ('<!doctype html><html lang="ru"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
        '<title>Пульт агентства</title><style>body{font:20px/1.5 "Segoe UI",Arial,sans-serif;background:#12151c;color:#f2efe8;'
        'text-align:center;padding:18vh 24px}</style></head><body><h1>Пульт агентства</h1><p id="m">%s</p>%s</body></html>')


def csp_for(html):
    hashes = ' '.join("'sha256-%s'" % base64.b64encode(hashlib.sha256(m.encode('utf-8')).digest()).decode()
                      for m in SCRIPT_RE.findall(html) if m.strip())
    return ("default-src 'none'; script-src 'self' %s; style-src 'unsafe-inline'; img-src 'self' data: blob:; "
            "font-src data:; connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'" % hashes)


class App:
    def __init__(self, cfg):
        store.ensure_dir(cfg['state_dir'])
        self.cfg = cfg
        self.auth = store.Auth(cfg['state_dir'])
        self.client = paperclip.Client(cfg)
        self.state = state.State(self.client, cfg)
        self.actions = actions.Actions(cfg, self.client, self.state)
        self.pages = {}

    def page(self, name):
        path = os.path.join(self.cfg['dist_dir'], name)
        mtime = os.stat(path).st_mtime
        if self.pages.get(name, (None,))[0] != mtime:
            with open(path, 'rb') as f:
                raw = f.read()
            self.pages[name] = (mtime, raw, csp_for(raw.decode('utf-8')))
        return self.pages[name][1:]


class Handler(http.server.BaseHTTPRequestHandler):
    server_version = 'pult'
    sys_version = ''
    timeout = 30

    @property
    def app(self):
        return self.server.app

    def log_message(self, fmt, *args):  # без строки запроса и заголовков: в журнале службы только метод, путь и код
        pass

    def log_request(self, code='-', size='-'):
        if self.command == 'GET' and str(code) == '200':
            return
        path = urllib.parse.urlsplit(getattr(self, 'path', '')).path[:100]
        sys.stderr.write('%s %s %s\n' % (self.command, path.encode('unicode_escape').decode(), getattr(code, 'value', code)))

    # ---------- ответы ----------

    def scrub(self, data):
        try:
            key = config.read_key(self.app.cfg).encode('utf-8')
        except config.ConfigError:
            return data
        return data.replace(key, '[вырезано]'.encode('utf-8'))

    def send(self, status, body, ctype, csp="default-src 'none'; frame-ancestors 'none'", headers=()):
        self.send_response(status)
        for k, v in (('Content-Type', ctype), ('Content-Length', str(len(body))), ('Cache-Control', 'no-store'),
                     ('X-Content-Type-Options', 'nosniff'), ('X-Frame-Options', 'DENY'), ('Referrer-Policy', 'no-referrer'),
                     ('Cross-Origin-Resource-Policy', 'same-origin'), ('Content-Security-Policy', csp)) + tuple(headers):
            self.send_header(k, v)
        self.end_headers()
        if self.command != 'HEAD':
            self.wfile.write(body)

    def json(self, status, obj, headers=()):
        self.send(status, self.scrub(json.dumps(obj, ensure_ascii=False).encode('utf-8')),
                  'application/json; charset=utf-8', headers=headers)

    def fail(self, status, code, message, **extra):
        self.json(status, dict(extra, error=code, message=message))

    def html(self, status, message, script=''):
        page = PAGE % (message, '<script>%s</script>' % script if script else '')
        self.send(status, page.encode('utf-8'), 'text/html; charset=utf-8', csp_for(page))

    # ---------- проверки ----------

    def allowed_hosts(self):
        port = self.server.server_address[1]
        return ('localhost:%d' % port, '127.0.0.1:%d' % port)

    def cookie(self):
        try:
            jar = http.cookies.SimpleCookie(self.headers.get('Cookie', ''))
        except http.cookies.CookieError:
            return ''
        return jar[COOKIE].value if COOKIE in jar else ''

    def gate(self):
        """Host и Origin. True: можно дальше."""
        hosts = self.headers.get_all('Host') or []
        if len(hosts) != 1 or hosts[0] not in self.allowed_hosts():
            self.fail(403, 'host', 'Чужой адрес.')
            return False
        origin = self.headers.get('Origin')
        if origin is not None and origin not in ['http://' + h for h in self.allowed_hosts()] \
                or origin is None and self.command == 'POST':
            self.fail(403, 'origin', 'Запрос с чужой страницы.')
            return False
        return True

    def body(self, limit):
        try:
            n = int(self.headers.get('Content-Length', ''))
        except ValueError:
            n = -1
        if n < 0 or n > limit:
            return None
        data = self.rfile.read(n)
        return data if len(data) == n else None

    def handle_one(self):
        try:
            if not self.gate():
                self.drain()
                return
            url = urllib.parse.urlsplit(self.path)
            (self.post if self.command == 'POST' else self.get)(url.path, urllib.parse.parse_qs(url.query))
        except actions.Fail as e:
            self.json(e.status, e.body)
        except paperclip.Down:
            self.fail(503, 'offline', 'Нет связи с агентством.')
        except paperclip.Rejected as e:
            self.fail(502, 'rejected', 'Служба задач отказала (код %d).' % e.code)
        except config.ConfigError as e:
            sys.stderr.write('настройки: %s\n' % e)
            self.fail(503, 'config', 'Пульт настроен неверно. Подробности в журнале службы.')
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            pass
        except Exception as e:  # текст исключения не пишем и не отдаём: в нём могут быть данные
            sys.stderr.write('ошибка: %s\n' % type(e).__name__)
            self.fail(500, 'error', 'Ошибка пульта.')

    do_GET = do_POST = do_HEAD = handle_one

    def drain(self):
        if self.command == 'POST':
            self.body(MAX_JSON)

    # ---------- GET ----------

    def get(self, path, query):
        if path == '/login':
            return self.html(200, 'Вхожу…', LOGIN_JS)
        cookie = self.cookie()
        if not self.app.auth.check(cookie):
            if path in ('/', '/honor-tower-3d.html', '/lite.html'):
                return self.html(401, 'Нужен вход. Откройте ссылку входа из файла на рабочем столе.')
            return self.fail(401, 'auth', 'Нужен вход.')
        if path in ('/', '/honor-tower-3d.html', '/lite.html'):
            raw, csp = self.app.page('lite.html' if path == '/lite.html' else 'honor-tower-3d.html')
            if path == '/lite.html':  # пульт в лёгкой версии; сам файл lite.html без сервера остаётся прежним
                raw = raw.replace(b'</body>', b'<script src="pult-lite.js"></script>\n</body>')
            return self.send(200, raw, 'text/html; charset=utf-8', csp)
        if path == '/pult-lite.js':
            return self.send(200, self.app.page('pult-lite.js')[0], 'text/javascript; charset=utf-8')
        if path == '/data.js':
            return self.data_js()
        if path == '/api/state':
            st = dict(self.app.state.get())
            st.pop('ids')
            st['csrf'] = self.app.auth.csrf(cookie)
            return self.json(200, st)
        m = re.match(r'^/api/issue/([A-Za-z0-9_-]{1,80})$', path)
        if m:
            return self.json(200, self.issue(m.group(1)))
        m = re.match(r'^/api/file/([A-Za-z0-9_-]{1,80})$', path)
        if m:
            return self.file(m.group(1), (query.get('issue') or [''])[0])
        self.fail(404, 'notfound', 'Нет такой страницы.')

    def data_js(self):
        """Башне на старте нужны живые данные всегда: демо в пульте не показываем даже без связи."""
        try:
            tower = self.app.state.get()['tower']
        except (paperclip.Down, paperclip.Rejected):
            tower = {'generatedAt': S._to_kyiv(S.datetime.datetime.now().astimezone()).isoformat(timespec='seconds'),
                     'doneToday': 0, 'projects': [], 'people': [], 'tasks': [], 'decisions': []}
        body = ('window.HONOR_PULT=1;\nwindow.HONOR_DATA=' + S._render(tower) + ';\n').encode('utf-8')
        self.send(200, self.scrub(body), 'text/javascript; charset=utf-8')

    def issue(self, iid):
        app = self.app
        issue = app.actions.own_issue(iid)
        st = app.state.get()
        roles = {raw: next((p['role'] for p in st['people'] if p['id'] == pid), 'Агент') for pid, raw in st['ids']['agents'].items()}
        comments = []
        for c in app.client.comments(iid):
            who = 'Вы' if c.get('authorUserId') else roles.get(state.sid(c.get('authorAgentId')), 'Агент')
            comments.append({'who': who, 'at': state.line(c.get('createdAt'), 40), 'body': state.text(c.get('body'))})
        comments.sort(key=lambda c: c['at'])
        row = next((r for r in st['issues'] if r['id'] == iid), None)
        if row is None:
            row = {'id': iid, 'title': state.line(issue.get('title')), 'status': S._lower(issue.get('status')),
                   'priority': S._lower(issue.get('priority')) or 'medium', 'who': roles.get(state.sid(issue.get('assigneeAgentId')), 'Агент'),
                   'projectName': '', 'since': ''}
        files = [f for f in map(state.file_info, app.client.attachments(iid)) if f]
        return dict(row, description=state.text(issue.get('description')), comments=comments, files=files)

    def file(self, fid, iid):
        app = self.app
        app.actions.own_issue(iid)
        info = next((f for f in map(state.file_info, app.client.attachments(iid)) if f and f['id'] == fid), None)
        if not info:
            return self.fail(404, 'notfound', 'Файл не найден.')
        data = self.scrub(app.client.download(fid))
        show = info['show']
        disp = "%s; filename*=UTF-8''%s" % ('inline' if show else 'attachment', urllib.parse.quote(info['name'], safe=''))
        csp = "frame-ancestors 'none'" if info['type'] == 'application/pdf' else "default-src 'none'; sandbox"
        self.send(200, data, info['type'] if show else 'application/octet-stream', csp, (('Content-Disposition', disp),))

    # ---------- POST ----------

    def read_json(self):
        data = self.body(MAX_JSON)
        if data is None or not self.headers.get('Content-Type', '').startswith('application/json'):
            raise actions.bad('Плохой запрос.')
        try:
            obj = json.loads(data.decode('utf-8'))
        except (UnicodeDecodeError, ValueError):
            raise actions.bad('Плохой запрос.') from None
        if not isinstance(obj, dict):
            raise actions.bad('Плохой запрос.')
        return obj

    def post(self, path, query):
        if path == '/api/login':
            cookie, why = self.app.auth.login(self.read_json().get('token'))
            if why == 'limit':
                return self.fail(429, 'limit', 'Слишком много попыток. Создайте новую ссылку входа.')
            if why:
                return self.fail(401, 'auth', 'Ссылка не подходит: она одноразовая и живёт час. Создайте новую.')
            return self.json(200, {'ok': True}, (('Set-Cookie', '%s=%s; Path=/; Max-Age=%d; HttpOnly; SameSite=Strict'
                                                  % (COOKIE, cookie, store.SESSION_DAYS * 86400)),))
        cookie = self.cookie()
        if not self.app.auth.check(cookie):
            self.drain()
            return self.fail(401, 'auth', 'Нужен вход.')
        sent = self.headers.get('X-Pult-CSRF', '')
        if not hmac.compare_digest(sent.encode('utf-8', 'replace'), self.app.auth.csrf(cookie).encode()):
            self.drain()
            return self.fail(403, 'csrf', 'Страница устарела. Обновите её.')
        if path == '/api/upload':
            data = self.body(MAX_UPLOAD)
            if data is None:
                raise actions.Fail(413, 'big', 'Файл больше 20 МБ.')
            return self.json(200, self.app.actions.stage((query.get('name') or [''])[0], data))
        name = path[5:] if path.startswith('/api/') else ''
        if name not in WRITES:
            self.drain()
            return self.fail(404, 'notfound', 'Нет такой страницы.')
        body = self.read_json()
        self.json(200, self.app.actions.run(name, body, store.digest(cookie)[:8]))


class Server(http.server.ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, cfg):
        self.app = App(cfg)
        super().__init__((cfg['host'], cfg['port']), Handler)

    def handle_error(self, request, client_address):
        sys.stderr.write('обрыв соединения: %s\n' % type(sys.exc_info()[1]).__name__)
