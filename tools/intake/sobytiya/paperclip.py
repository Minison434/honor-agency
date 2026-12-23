"""Клиент API Paperclip. Только http://127.0.0.1, без редиректов и прокси.

Ключ и тела ответов никуда не выводятся.
"""

import http.client
import json
import os
import re
import stat
from urllib.parse import urlsplit

TIMEOUT = 15


class ApiError(Exception):
    def __init__(self, text, status=0):
        super().__init__(text)
        self.status = status


def read_key(path):
    try:
        with open(path, "rb") as fh:
            st = os.fstat(fh.fileno())
            if not stat.S_ISREG(st.st_mode):
                raise ApiError("файл ключа не обычный файл")
            if stat.S_IMODE(st.st_mode) & ~0o600:
                raise ApiError(f"права файла ключа шире 0600: {path}")
            raw = fh.read(4096)
    except OSError as e:
        raise ApiError(f"файл ключа не читается ({type(e).__name__}): {path}")
    key = raw.decode("ascii", errors="replace").strip()
    if not re.fullmatch(r"[\x21-\x7e]+", key):
        raise ApiError("файл ключа пуст или содержит лишние символы")
    return key


class Paperclip:
    def __init__(self, api, company, key, timeout=TIMEOUT):
        url = urlsplit(api)
        if url.scheme != "http" or url.hostname != "127.0.0.1" or url.username or url.password \
                or url.query or url.fragment or not url.port:
            raise ApiError("адрес API должен быть вида http://127.0.0.1:ПОРТ/api")
        self.port = url.port
        self.base = url.path.rstrip("/")
        self.path = f"{self.base}/companies/{company}/issues"
        self._key = key
        self.timeout = timeout

    def _call(self, method, path, body=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=self.timeout)
        headers = {"Authorization": f"Bearer {self._key}", "Accept": "application/json"}
        data = None
        if body is not None:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        try:
            conn.request(method, path, data, headers)
            resp = conn.getresponse()
            payload = resp.read()
            status = resp.status
        except (OSError, http.client.HTTPException) as e:
            raise ApiError(f"{method}: нет ответа Paperclip ({type(e).__name__})")
        finally:
            conn.close()
        if not 200 <= status < 300:
            raise ApiError(f"{method}: Paperclip ответил {status}", status)
        try:
            return json.loads(payload)
        except ValueError:
            raise ApiError(f"{method}: ответ не JSON")

    def issues(self):
        res = self._call("GET", self.path + "?limit=200")
        if not isinstance(res, list) or not all(isinstance(i, dict) for i in res):
            raise ApiError("GET: ожидался список задач")
        return res

    def create(self, issue):
        res = self._call("POST", self.path, issue)
        if not isinstance(res, dict) or not res.get("id"):
            raise ApiError("POST: в ответе нет id задачи")
        return str(res["id"])

    def _issue(self, issue_id):
        if not re.fullmatch(r"[A-Za-z0-9_-]+", issue_id):
            raise ApiError("странный id задачи")
        return f"{self.base}/issues/{issue_id}/comments"

    def comments(self, issue_id):
        res = self._call("GET", self._issue(issue_id) + "?order=desc&limit=500")
        if isinstance(res, dict):
            res = next((res[k] for k in ("comments", "items", "data") if k in res), None)
        if not isinstance(res, list) or not all(isinstance(c, dict) for c in res):
            raise ApiError("GET: ожидался список комментариев")
        return res

    def comment(self, issue_id, body):
        self._call("POST", self._issue(issue_id), {"body": body})
