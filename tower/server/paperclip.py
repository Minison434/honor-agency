"""Запросы к Paperclip. Ключ берётся из файла и наружу из этого модуля не выходит: в ошибках только код ответа."""
import json
import secrets
import urllib.error
import urllib.parse
import urllib.request

from . import config
from .snap import snapshot

TIMEOUT = 15
MAX_FILE = 50 * 1024 * 1024


class Down(Exception):
    """Нет связи, таймаут или 5xx: неизвестно, дошла ли запись."""


class Rejected(Exception):
    """Paperclip ответил отказом (3xx/4xx): запись не сделана."""

    def __init__(self, code):
        super().__init__('HTTP %d' % code)
        self.code = code


def q(s):
    return urllib.parse.quote(str(s), safe='')


class Client:
    def __init__(self, cfg):
        self.cfg = cfg
        self.base = cfg['paperclip_url'].rstrip('/')
        self.company = cfg['company_id']

    def _open(self, method, path, data=None, ctype=None):
        headers = {'Authorization': 'Bearer ' + config.read_key(self.cfg), 'Accept': 'application/json'}
        if ctype:
            headers['Content-Type'] = ctype
        req = urllib.request.Request(self.base + path, data=data, method=method, headers=headers)
        try:
            with snapshot._OPENER.open(req, timeout=TIMEOUT) as resp:
                return resp.read(MAX_FILE + 1), resp.headers.get('Content-Type', '')
        except urllib.error.HTTPError as e:
            e.close()
            if e.code >= 500:
                raise Down('HTTP %d' % e.code) from None
            raise Rejected(e.code) from None
        except Exception as e:  # текст исключения не берём: в нём может быть адрес
            raise Down(type(e).__name__) from None

    def _json(self, method, path, body=None):
        data = None if body is None else json.dumps(body, ensure_ascii=False).encode('utf-8')
        raw, _ = self._open(method, path, data, 'application/json' if data is not None else None)
        if not raw.strip():
            return {}
        try:
            return json.loads(raw.decode('utf-8'))
        except (UnicodeDecodeError, ValueError):
            raise Down('ответ не JSON') from None

    def _list(self, path):
        d = self._json('GET', path)
        if isinstance(d, dict):
            d = next((d[k] for k in ('data', 'items', 'issues', 'comments', 'interactions', 'attachments')
                      if isinstance(d.get(k), list)), None)
        if not isinstance(d, list):
            raise Down('неожиданный тип ответа')
        return [x for x in d if isinstance(x, dict)]

    def agents(self):
        return self._list('/companies/%s/agents' % q(self.company))

    def projects(self):
        return self._list('/companies/%s/projects' % q(self.company))

    def issues(self):
        return self._list('/companies/%s/issues?limit=1000' % q(self.company))

    def issue(self, iid):
        return self._json('GET', '/issues/%s' % q(iid))

    def comments(self, iid):
        return self._list('/issues/%s/comments' % q(iid))

    def interactions(self, iid):
        return self._list('/issues/%s/interactions' % q(iid))

    def attachments(self, iid):
        return self._list('/issues/%s/attachments' % q(iid))

    def add_interaction(self, iid, body):
        return self._json('POST', '/issues/%s/interactions' % q(iid), body)

    def respond(self, iid, inter, body):
        return self._json('POST', '/issues/%s/interactions/%s/respond' % (q(iid), q(inter)), body)

    def accept(self, iid, inter):
        return self._json('POST', '/issues/%s/interactions/%s/accept' % (q(iid), q(inter)), {})

    def reject(self, iid, inter, reason):
        return self._json('POST', '/issues/%s/interactions/%s/reject' % (q(iid), q(inter)), {'reason': reason})

    def add_comment(self, iid, text):
        return self._json('POST', '/issues/%s/comments' % q(iid), {'body': text})

    def patch(self, iid, body):
        return self._json('PATCH', '/issues/%s' % q(iid), body)

    def create(self, body):
        return self._json('POST', '/companies/%s/issues' % q(self.company), body)

    def download(self, attachment_id):
        raw, _ = self._open('GET', '/attachments/%s/content' % q(attachment_id))
        if len(raw) > MAX_FILE:
            raise Rejected(413)
        return raw

    def attach(self, iid, name, data):
        mark = '----pult' + secrets.token_hex(16)
        safe = name.replace('"', "'").replace('\r', ' ').replace('\n', ' ')
        body = (('--%s\r\nContent-Disposition: form-data; name="file"; filename="%s"\r\n'
                 'Content-Type: %s\r\n\r\n') % (mark, safe, content_type(safe))).encode('utf-8')
        body += data + ('\r\n--%s--\r\n' % mark).encode('ascii')
        self._open('POST', '/companies/%s/issues/%s/attachments' % (q(self.company), q(iid)), body,
                   'multipart/form-data; boundary=' + mark)


TYPES = {
    'png': 'image/png', 'jpg': 'image/jpeg', 'jpeg': 'image/jpeg', 'gif': 'image/gif', 'webp': 'image/webp',
    'pdf': 'application/pdf', 'txt': 'text/plain', 'md': 'text/markdown', 'csv': 'text/csv',
    'docx': 'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
    'xlsx': 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
}


def content_type(name):
    return TYPES.get(name.rsplit('.', 1)[-1].lower() if '.' in name else '', 'application/octet-stream')
