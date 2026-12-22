"""Клиент Graph API, только чтение (GET)."""

import http.client
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request

RETRY_CODES = {1, 2, 4, 17, 80004}
RATE_CODES = {4, 17, 80004}

_MASK = "***"
_URL_RE = re.compile(r"https?://\S+")


class GraphError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
        self.message = message


def read_token(path):
    try:
        with open(path, "r", encoding="utf-8") as f:
            text = f.read()
    except (OSError, UnicodeDecodeError):
        raise GraphError(None, "не удалось прочитать файл токена") from None
    parts = text.split()
    if not parts:
        raise GraphError(None, "файл токена пуст") from None
    return parts[0]


def _rep(value, token):
    if token and isinstance(value, str):
        return value.replace(token, _MASK)
    return value


def scrub(obj, token):
    if isinstance(obj, dict):
        out = {}
        for key, val in obj.items():
            if key == "paging" and isinstance(val, dict):
                val = dict(val)
                had_next = "next" in val
                val.pop("next", None)
                val.pop("previous", None)
                if had_next:
                    val["has_next"] = True
            out[_rep(key, token)] = scrub(val, token)
        return out
    if isinstance(obj, list):
        return [scrub(x, token) for x in obj]
    return _rep(obj, token)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _default_opener():
    op = urllib.request.build_opener(_NoRedirect)
    return lambda req, timeout: op.open(req, timeout=timeout)


def _is_int(value):
    return isinstance(value, int) and not isinstance(value, bool)


class Graph:
    def __init__(self, token, version="v23.0", opener=None, sleep=time.sleep,
                 max_retries=5, timeout=90):
        self._token = token
        self._version = version
        self._opener = opener if opener is not None else _default_opener()
        self._sleep = sleep
        self._max_retries = max_retries
        self._timeout = timeout

    def _clean(self, text):
        text = str(text)
        if self._token:
            text = text.replace(self._token, _MASK)
        return _URL_RE.sub("<url>", text)

    def _url(self, path, params):
        q = {}
        for key, val in (params or {}).items():
            q[key] = json.dumps(val) if isinstance(val, (dict, list)) else val
        return "https://graph.facebook.com/{}/{}?{}".format(
            self._version, path.lstrip("/"), urllib.parse.urlencode(q))

    def _classify(self, err):
        if not isinstance(err, dict):
            return ("fail", None, "неожиданный формат ошибки API")
        code = err.get("code")
        if not _is_int(code):
            code = None
        msg = err.get("message")
        msg = "" if msg is None else str(msg)
        if (code in RETRY_CODES) or (err.get("is_transient") is True):
            return ("retry", code, msg)
        return ("fail", code, msg)

    def _from_http_error(self, e):
        try:
            body = e.read()
        except Exception:
            body = b""
        try:
            obj = json.loads(body)
        except Exception:
            obj = None
        if isinstance(obj, dict) and isinstance(obj.get("error"), dict):
            return self._classify(obj["error"])
        if 500 <= e.code <= 599:
            return ("retry", None, "HTTP {}".format(e.code))
        return ("fail", None, "HTTP {}".format(e.code))

    def _call(self, url):
        """Возвращает (kind, a, b): ("ok", data, None) | ("retry"|"fail", code, msg)."""
        try:
            req = urllib.request.Request(
                url, method="GET",
                headers={"Authorization": "Bearer " + self._token})
            raw = self._opener(req, self._timeout).read()
        except urllib.error.HTTPError as e:
            return self._from_http_error(e)
        except (urllib.error.URLError, TimeoutError, ConnectionError,
                http.client.HTTPException):
            return ("retry", None, "сетевая ошибка")
        except Exception as e:
            return ("fail", None, "внутренняя ошибка: {}".format(type(e).__name__))
        try:
            obj = json.loads(raw)
        except ValueError:
            return ("retry", None, "битый JSON")
        except Exception as e:
            return ("fail", None, "внутренняя ошибка: {}".format(type(e).__name__))
        if isinstance(obj, dict) and "error" in obj:
            return self._classify(obj["error"])
        try:
            return ("ok", scrub(obj, self._token), None)
        except Exception as e:
            return ("fail", None, "внутренняя ошибка: {}".format(type(e).__name__))

    def get(self, path, params=None):
        if "://" in path:
            raise GraphError(None, "путь не должен содержать URL")
        url = self._url(path, params)
        attempt = 0
        while True:
            kind, a, b = self._call(url)
            if kind == "ok":
                return a
            if kind == "fail" or attempt >= self._max_retries:
                raise GraphError(a, self._clean(b))
            self._sleep(min(30 * 2 ** attempt, 300))
            attempt += 1

    def get_all(self, path, params=None, max_pages=500):
        base = dict(params or {})
        out = []
        after = None
        pages = 0
        while True:
            req_params = dict(base)
            if after is not None:
                req_params["after"] = after
            try:
                resp = self.get(path, req_params)
            except GraphError as e:
                lim = base.get("limit")
                if e.code == 1 and _is_int(lim) and lim > 25:
                    base["limit"] = max(lim // 2, 25)
                    continue
                raise
            pages += 1
            if not isinstance(resp, dict):
                raise GraphError(None, "неожиданный формат ответа")
            data = resp.get("data")
            if not data:
                break
            if not isinstance(data, list):
                raise GraphError(None, "поле data не список")
            out.extend(data)
            paging = resp.get("paging")
            if not isinstance(paging, dict) or not paging.get("has_next"):
                break
            cursors = paging.get("cursors")
            cur_after = cursors.get("after") if isinstance(cursors, dict) else None
            if not cur_after:
                raise GraphError(None, "has_next без cursors.after")
            if pages >= max_pages:
                raise GraphError(None, "больше {} страниц".format(max_pages))
            after = cur_after
        return out
