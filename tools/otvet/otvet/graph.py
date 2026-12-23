"""Клиент Graph API. Один вызов = один HTTP-запрос. POST никогда не повторяется.

Токен — только заголовок Authorization: Bearer. В URL и теле токена нет.
Редиректы запрещены. Тексты ответов и токены в ошибках не печатаются.
"""

import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request

from .config import Refusal

RATE_CODES = {4, 17, 32, 613, 80001, 80002}
WINDOW_SUBCODES = {2534022, 2018278}
DENIED_CODES = {10, 200, 3}
TOKEN_CODE = 190
UNKNOWN_CODES = {1, 2}
DEFAULT_PAUSE_MINUTES = 60
CONV_ID_RE = re.compile(r"^[A-Za-z0-9_=-]+$")
NUMERIC_RE = re.compile(r"^[0-9]+$")
MAX_PAGES = 5
CONV_LIST_FIELDS = "updated_time,messages.limit(20){id,created_time,from,message}"
CONV_FIELDS = "messages.limit(20){id,created_time,from,message}"
DEFAULT_BASE = "https://graph.facebook.com"


class GraphError(Exception):
    """kind: rate | token | denied | definitive | ambiguous. Текст ответа не храним."""

    def __init__(self, kind, code=None, subcode=None, retry_minutes=None):
        super().__init__(kind)
        self.kind = kind
        self.code = code
        self.subcode = subcode
        self.retry_minutes = retry_minutes


def read_token(path):
    try:
        st = os.stat(path)
    except OSError:
        raise Refusal("файл токена не найден") from None
    if st.st_mode & 0o077:
        raise Refusal("файл токена доступен группе или всем (нужно chmod 600)")
    try:
        with open(path, "r", encoding="utf-8") as f:
            text = f.read()
    except (OSError, UnicodeDecodeError):
        raise Refusal("файл токена не читается") from None
    token = text.strip()
    if not token or any(ch.isspace() for ch in token):
        raise Refusal("файл токена пуст или содержит лишние пробелы")
    return token


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_OPENER = urllib.request.build_opener(_NoRedirect)


def default_opener(req, timeout):
    return _OPENER.open(req, timeout=timeout)


def _int(value):
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _find_minutes(node):
    best = None
    if isinstance(node, dict):
        for key, val in node.items():
            if key == "estimated_time_to_regain_access":
                v = _int(val)
                if v is not None and v > 0 and (best is None or v > best):
                    best = v
            else:
                sub = _find_minutes(val)
                if sub is not None and (best is None or sub > best):
                    best = sub
    elif isinstance(node, list):
        for val in node:
            sub = _find_minutes(val)
            if sub is not None and (best is None or sub > best):
                best = sub
    return best


def _retry_minutes(headers):
    try:
        raw = headers.get("X-Business-Use-Case-Usage")
    except Exception:
        return None
    if not raw:
        return None
    try:
        return _find_minutes(json.loads(raw))
    except ValueError:
        return None


def _classify(status, err, headers):
    code = _int(err.get("code")) if err else None
    sub = _int(err.get("error_subcode")) if err else None
    if status == 429 or code in RATE_CODES:
        return GraphError("rate", code, sub, _retry_minutes(headers))
    if code == 10 and sub in WINDOW_SUBCODES:
        return GraphError("definitive", code, sub)
    if code in DENIED_CODES:
        return GraphError("denied", code, sub)
    if code == TOKEN_CODE:
        return GraphError("token", code, sub)
    if err is not None and 400 <= status <= 499 and code not in UNKNOWN_CODES:
        return GraphError("definitive", code, sub)
    return GraphError("ambiguous", code, sub)


def pause_minutes(e):
    return e.retry_minutes or DEFAULT_PAUSE_MINUTES


class Graph:
    def __init__(self, token, api_version, page_id, base=DEFAULT_BASE, timeout=60, opener=None):
        self._token = token
        self._version = api_version
        self._page_id = page_id
        self._base = base.rstrip("/")
        self._timeout = timeout
        self._opener = opener or default_opener

    def use_page_token(self, page_token):
        self._token = page_token

    def _headers(self):
        return {"Authorization": "Bearer " + self._token}

    def _url(self, path):
        return "{}/{}/{}".format(self._base, self._version, path)

    def _get_allowed(self, path):
        if path == self._page_id or path == self._page_id + "/conversations":
            return True
        return CONV_ID_RE.match(path) is not None

    def get(self, path, params=None):
        if not self._get_allowed(path):
            raise ValueError("путь GET не разрешён")
        url = self._url(path)
        if params:
            url += "?" + urllib.parse.urlencode(params)
        req = urllib.request.Request(url, method="GET", headers=self._headers())
        return self._send(req)

    def post(self, path, body):
        if path != self._page_id + "/messages":
            raise ValueError("путь POST не разрешён")
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers = self._headers()
        headers["Content-Type"] = "application/json"
        req = urllib.request.Request(self._url(path), data=data, method="POST", headers=headers)
        return self._send(req)

    def _send(self, req):
        try:
            resp = self._opener(req, self._timeout)
        except urllib.error.HTTPError as e:
            raise self._http_error(e) from None
        except Exception:
            raise GraphError("ambiguous") from None
        try:
            raw = resp.read()
            headers = resp.headers
        except Exception:
            raise GraphError("ambiguous") from None
        finally:
            resp.close()
        try:
            obj = json.loads(raw)
        except ValueError:
            raise GraphError("ambiguous") from None
        if not isinstance(obj, dict):
            raise GraphError("ambiguous")
        if "error" in obj:
            err = obj["error"] if isinstance(obj["error"], dict) else None
            raise _classify(200, err, headers)
        return obj

    def _http_error(self, e):
        try:
            raw = e.read()
        except Exception:
            raw = b""
        err = None
        try:
            obj = json.loads(raw)
            if isinstance(obj, dict) and isinstance(obj.get("error"), dict):
                err = obj["error"]
        except ValueError:
            err = None
        return _classify(e.code, err, e.headers)

    def get_page_token(self):
        obj = self.get(self._page_id, {"fields": "access_token"})
        tok = obj.get("access_token")
        if not isinstance(tok, str) or not tok or any(ch.isspace() for ch in tok):
            raise GraphError("ambiguous")
        return tok

    def list_conversations(self):
        """До MAX_PAGES страниц; следующая — только по paging.cursors.after."""
        out = []
        cursor = None
        for _ in range(MAX_PAGES):
            params = {"platform": "instagram", "fields": CONV_LIST_FIELDS}
            if cursor is not None:
                params["after"] = cursor
            obj = self.get(self._page_id + "/conversations", params)
            data = obj.get("data")
            if not isinstance(data, list):
                raise GraphError("ambiguous")
            out.extend(data)
            paging = obj.get("paging")
            if not isinstance(paging, dict) or "next" not in paging:
                break
            cursors = paging.get("cursors")
            cursor = cursors.get("after") if isinstance(cursors, dict) else None
            if not isinstance(cursor, str) or not cursor:
                break
        return out

    def get_conversation(self, conv_id):
        if CONV_ID_RE.match(conv_id) is None:
            raise ValueError("плохой id диалога")
        return self.get(conv_id, {"fields": CONV_FIELDS})

    def send_message(self, igsid, text):
        if NUMERIC_RE.match(igsid) is None:
            raise ValueError("плохой IGSID")
        return self.post(self._page_id + "/messages",
                         {"recipient": {"id": igsid}, "message": {"text": text}})
