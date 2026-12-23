"""Файлы пульта в state_dir: сеансы и одноразовые ссылки, ключи повторов, журнал действий. Всё 0600."""
import contextlib
import fcntl
import hashlib
import hmac
import json
import os
import secrets
import tempfile
import threading
import time

SESSION_DAYS = 90
LINK_TTL = 3600
FAIL_LIMIT = 10
FAIL_WINDOW = 600
IDEM_KEEP_DAYS = 14


def digest(s):
    return hashlib.sha256(s.encode('utf-8')).hexdigest()


def ensure_dir(path):
    os.makedirs(path, mode=0o700, exist_ok=True)


def write_private(path, text):
    folder = os.path.dirname(os.path.abspath(path))
    fd, tmp = tempfile.mkstemp(dir=folder, prefix='.pult-')  # mkstemp даёт 0600
    with os.fdopen(fd, 'w', encoding='utf-8') as f:
        f.write(text)
    os.replace(tmp, path)


class JsonFile:
    """JSON под flock: им пользуются и сервер, и команды link/revoke."""

    def __init__(self, path):
        self.path = path
        self.lock = threading.Lock()

    def read(self):
        try:
            with open(self.path, encoding='utf-8') as f:
                return json.load(f)
        except (OSError, ValueError):
            return {}

    @contextlib.contextmanager
    def edit(self):
        with self.lock:
            fd = os.open(self.path + '.lock', os.O_CREAT | os.O_RDWR, 0o600)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX)
                data = self.read()
                yield data
                write_private(self.path, json.dumps(data, ensure_ascii=False))
            finally:
                os.close(fd)


class Auth:
    def __init__(self, state_dir, clock=time.time):
        ensure_dir(state_dir)
        self.file = JsonFile(os.path.join(state_dir, 'auth.json'))
        self.clock = clock

    def new_link(self, ttl=LINK_TTL):
        """Новая одноразовая ссылка гасит прежние неиспользованные и сбрасывает счётчик ошибок входа."""
        token = secrets.token_urlsafe(32)
        with self.file.edit() as d:
            d['links'] = {digest(token): self.clock() + ttl}
            d['fails'] = []
        return token

    def login(self, token):
        """-> (cookie, None) или (None, 'limit' | 'bad')."""
        now = self.clock()
        with self.file.edit() as d:
            fails = [t for t in d.get('fails', []) if now - t < FAIL_WINDOW]
            d['fails'] = fails
            if len(fails) >= FAIL_LIMIT:
                return None, 'limit'
            links = d.setdefault('links', {})
            exp = links.pop(digest(token), None) if isinstance(token, str) else None
            if exp is None or exp < now:
                fails.append(now)
                return None, 'bad'
            cookie = secrets.token_urlsafe(32)
            sessions = {k: v for k, v in d.get('sessions', {}).items() if v > now}
            sessions[digest(cookie)] = now + SESSION_DAYS * 86400
            d['sessions'] = sessions
        return cookie, None

    def check(self, cookie):
        if not cookie:
            return False
        exp = self.file.read().get('sessions', {}).get(digest(cookie))
        return bool(exp and exp > self.clock())

    def revoke_all(self):
        with self.file.edit() as d:
            d['sessions'] = {}
            d['links'] = {}

    @staticmethod
    def csrf(cookie):
        return hmac.new(cookie.encode('utf-8'), b'pult-csrf', hashlib.sha256).hexdigest()


class Idem:
    """Ключ повтора -> {state: pending|done, body: хэш тела, result}. Переживает перезапуск."""

    def __init__(self, state_dir):
        self.file = JsonFile(os.path.join(state_dir, 'idem.json'))
        self.locks = {}
        self.guard = threading.Lock()

    def lock(self, name):
        with self.guard:
            return self.locks.setdefault(name, threading.Lock())

    def get(self, key):
        return self.file.read().get(key)

    def put(self, key, rec):
        now = time.time()
        with self.file.edit() as d:
            for k in [k for k, v in d.items() if now - v.get('at', now) > IDEM_KEEP_DAYS * 86400]:
                del d[k]
            d[key] = dict(rec, at=now)

    def drop(self, key):
        with self.file.edit() as d:
            d.pop(key, None)


class Journal:
    """Только дописывание: кто, что, когда, на какой вопрос, хэш показанного текста. Самих текстов нет."""

    def __init__(self, state_dir):
        self.path = os.path.join(state_dir, 'journal.jsonl')
        self.lock = threading.Lock()

    def add(self, **rec):
        line = json.dumps(dict(at=time.strftime('%Y-%m-%dT%H:%M:%S%z'), **rec), ensure_ascii=False) + '\n'
        with self.lock:
            fd = os.open(self.path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
            try:
                os.write(fd, line.encode('utf-8'))
            finally:
                os.close(fd)
