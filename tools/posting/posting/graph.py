"""Клиент Graph API. Один вызов = один HTTP-запрос. POST никогда не повторяется внутри клиента.

Токен — только заголовок Authorization: Bearer. В URL и теле токена нет.
"""

import json
import os
import re
import secrets
import urllib.error
import urllib.parse
import urllib.request

from posting.config import Refusal

RATE_CODES = {4, 17, 32, 613, 80001, 80002}
RATE_SUBCODES = {2207042, 2207051}
TOKEN_CODES = {190, 200, 10}
UNKNOWN_CODES = {1, 2}
PAUSE_SUBCODE = 2207042
PAUSE_SUBCODE_MINUTES = 360
DEFAULT_PAUSE_MINUTES = 60
NUMERIC_ID_RE = re.compile(r"^[0-9]+$")
_URL_RE = re.compile(r"https?://\S+")
MASK = "***"


class GraphError(Exception):
    """kind: rate | token | definitive | ambiguous. Текст уже очищен от токенов."""

    def __init__(self, kind, msg="", code=None, subcode=None, retry_minutes=None):
        super().__init__(msg)
        self.kind = kind
        self.msg = msg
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


def clean(text, known):
    text = str(text)
    for secret in known:
        if secret:
            text = text.replace(secret, MASK)
    return _URL_RE.sub("<url>", text)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_OPENER = urllib.request.build_opener(_NoRedirect)


def default_opener(req, timeout):
    return _OPENER.open(req, timeout=timeout)


def fetch_public(url, timeout=60):
    """Скачивание публичного файла (base_url) БЕЗ токена. Редиректы запрещены."""
    if not url.startswith("https://"):
        raise ValueError("только https")
    req = urllib.request.Request(url, method="GET")
    resp = _OPENER.open(req, timeout=timeout)
    try:
        return resp.read()
    finally:
        resp.close()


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


def _multipart(fields, file):
    name, filename, data = file
    boundary = "posting" + secrets.token_hex(16)
    out = []
    for key, val in fields.items():
        out.append('--{}\r\nContent-Disposition: form-data; name="{}"\r\n\r\n'
                   .format(boundary, key).encode("utf-8"))
        out.append(val.encode("utf-8"))
        out.append(b"\r\n")
    out.append('--{}\r\nContent-Disposition: form-data; name="{}"; filename="{}"\r\n'
               'Content-Type: image/jpeg\r\n\r\n'.format(boundary, name, filename).encode("utf-8"))
    out.append(data)
    out.append(b"\r\n")
    out.append("--{}--\r\n".format(boundary).encode("utf-8"))
    return b"".join(out), "multipart/form-data; boundary=" + boundary


class Graph:
    def __init__(self, token, api_version, page_id, ig_user_id,
                 base="https://graph.facebook.com", timeout=60, opener=None):
        self._token = token
        self._known = [token]
        self._version = api_version
        self._page_id = page_id
        self._ig_user_id = ig_user_id
        self._base = base.rstrip("/")
        self._timeout = timeout
        self._opener = opener or default_opener

    def use_page_token(self, page_token):
        """Page token только в памяти; дальше все вызовы с ним."""
        self._token = page_token
        self._known.append(page_token)

    def _clean(self, text):
        return clean(text, self._known)

    def _headers(self):
        return {"Authorization": "Bearer " + self._token}

    def _get_allowed(self, path):
        if path in (self._page_id, self._page_id + "/feed", self._ig_user_id + "/media"):
            return True
        return NUMERIC_ID_RE.match(path) is not None   # одиночный id контейнера/фото

    def _post_allowed(self, path):
        return path in (self._page_id + "/photos", self._ig_user_id + "/media",
                        self._ig_user_id + "/media_publish")

    def get(self, path, params=None):
        if not self._get_allowed(path):
            raise ValueError("путь GET не разрешён")
        url = "{}/{}/{}".format(self._base, self._version, path)
        if params:
            url += "?" + urllib.parse.urlencode(params)
        req = urllib.request.Request(url, method="GET", headers=self._headers())
        return self._send(req)

    def post(self, path, fields=None, file=None):
        if not self._post_allowed(path):
            raise ValueError("путь POST не разрешён")
        fields = dict(fields or {})
        headers = self._headers()
        if file is not None:
            body, ctype = _multipart(fields, file)
        else:
            body = urllib.parse.urlencode(fields).encode("utf-8")
            ctype = "application/x-www-form-urlencoded"
        headers["Content-Type"] = ctype
        url = "{}/{}/{}".format(self._base, self._version, path)
        req = urllib.request.Request(url, data=body, method="POST", headers=headers)
        return self._send(req)

    def _send(self, req):
        try:
            resp = self._opener(req, self._timeout)
        except urllib.error.HTTPError as e:
            raise self._http_error(e) from None
        except Exception:
            raise GraphError("ambiguous", "сеть или таймаут, результат неизвестен") from None
        try:
            raw = resp.read()
            headers = resp.headers
        except Exception:
            raise GraphError("ambiguous", "обрыв ответа, результат неизвестен") from None
        finally:
            resp.close()
        try:
            obj = json.loads(raw)
        except ValueError:
            raise GraphError("ambiguous", "ответ не JSON, результат неизвестен") from None
        if not isinstance(obj, dict):
            raise GraphError("ambiguous", "неожиданный формат ответа")
        if "error" in obj:
            err = obj["error"] if isinstance(obj["error"], dict) else None
            raise self._classify(200, err, headers)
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
        return self._classify(e.code, err, e.headers)

    def _classify(self, status, err, headers):
        code = _int(err.get("code")) if err else None
        sub = _int(err.get("error_subcode")) if err else None
        msg = self._clean(err.get("message", "")) if err else ""
        if status == 429 or code in RATE_CODES or sub in RATE_SUBCODES:
            retry = PAUSE_SUBCODE_MINUTES if sub == PAUSE_SUBCODE else _retry_minutes(headers)
            return GraphError("rate", msg, code, sub, retry)
        if code in TOKEN_CODES:
            return GraphError("token", msg, code, sub)
        if err is not None and 400 <= status <= 499 and code not in UNKNOWN_CODES:
            return GraphError("definitive", msg, code, sub)
        return GraphError("ambiguous", msg, code, sub)


def pause_minutes(e):
    if e.subcode == PAUSE_SUBCODE:
        return PAUSE_SUBCODE_MINUTES
    return e.retry_minutes or DEFAULT_PAUSE_MINUTES
