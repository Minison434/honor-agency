"""Клиент Graph API: GET с повторами, POST одной попыткой и только по флагу."""

import http.client
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request

RETRY_CODES = {1, 2, 4, 17, 80004}
RATE_CODES = {4, 17, 80004}
UNKNOWN_CODES = {1, 2}  # при POST: неизвестно, выполнено ли действие
# Ошибки лимита Meta: очередь останавливает запуск и не помечает заявку готовой
LIMIT_CODES = {4, 17, 32, 613, 80004}

_MASK = "***"
_URL_RE = re.compile(r"https?://\S+")


class GraphError(Exception):
    def __init__(self, code, message, definitive=True, http=None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.definitive = definitive
        self.http = http  # HTTP-статус ответа Meta, если был ответ (иначе None)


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


class ReadGraph:
    """Только чтение (GET). Здесь нет метода записи и POST-кода."""

    def __init__(self, token, version="v23.0", opener=None, sleep=time.sleep,
                 max_retries=5, timeout=90):
        self._token = token
        self._version = version
        self._opener = opener if opener is not None else _default_opener()
        self._sleep = sleep
        self._max_retries = max_retries
        self._timeout = timeout
        self.limit_hit = False  # True, если Meta вернула ошибку лимита (LIMIT_CODES)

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
                if a in LIMIT_CODES:
                    self.limit_hit = True
                raise GraphError(a, self._clean(b))
            self._sleep(min(30 * 2 ** attempt, 300))
            attempt += 1

    def get_all(self, path, params=None, max_pages=500):
        base = dict(params or {})
        out = []
        after = None
        seen = set()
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
            if not isinstance(data, list):
                raise GraphError(None, "поле data отсутствует или не список")
            out.extend(data)
            paging = resp.get("paging")
            if not isinstance(paging, dict) or not paging.get("has_next"):
                break
            cursors = paging.get("cursors")
            cur_after = cursors.get("after") if isinstance(cursors, dict) else None
            if not isinstance(cur_after, str) or not cur_after:
                raise GraphError(None, "has_next без cursors.after")
            if cur_after in seen:
                raise GraphError(None, "повтор курсора, цикл пагинации")
            if pages >= max_pages:
                raise GraphError(None, "больше {} страниц".format(max_pages))
            seen.add(cur_after)
            after = cur_after
        return out

class Graph(ReadGraph):
    """Чтение и запись. Запись — одна попытка, только при allow_post=True."""

    def __init__(self, token, version="v23.0", opener=None, sleep=time.sleep,
                 max_retries=5, timeout=90, allow_post=False):
        super().__init__(token, version=version, opener=opener, sleep=sleep,
                         max_retries=max_retries, timeout=timeout)
        self._allow_post = allow_post

    # --- запись: одна попытка, только при allow_post=True ---

    def _form(self, params):
        q = {}
        for key, val in (params or {}).items():
            if val is None:
                raise GraphError(None, "пустое значение параметра «{}»".format(key),
                                 definitive=True)
            if isinstance(val, bool):
                q[key] = "true" if val else "false"
            elif isinstance(val, (dict, list)):
                q[key] = json.dumps(val)
            else:
                q[key] = val
        return urllib.parse.urlencode(q).encode("ascii")

    def _post_api_error(self, err):
        """Возвращает (ok=False, code, msg, definitive) для ошибки из тела ответа."""
        if not isinstance(err, dict):
            return (None, "неожиданный формат ошибки API", False)
        code = err.get("code")
        if not _is_int(code):
            code = None
        msg = err.get("message")
        msg = "" if msg is None else str(msg)
        if code is None:
            return (None, msg, False)
        if code in UNKNOWN_CODES or err.get("is_transient") is True:
            return (code, msg, False)
        return (code, msg, True)

    def _post_http_error(self, e):
        try:
            body = e.read()
        except Exception:
            body = b""
        try:
            obj = json.loads(body)
        except Exception:
            obj = None
        if 500 <= e.code <= 599:
            code = None
            if isinstance(obj, dict) and isinstance(obj.get("error"), dict):
                code = self._post_api_error(obj["error"])[0]
            return (code, "HTTP {}".format(e.code), False)
        if isinstance(obj, dict) and isinstance(obj.get("error"), dict):
            return self._post_api_error(obj["error"])
        if 400 <= e.code <= 499:
            return (None, "HTTP {}".format(e.code), True)
        return (None, "HTTP {}".format(e.code), False)

    def _post_once(self, url, body):
        """Возвращает (ok, data, code, msg, definitive, http). Ровно один вызов opener."""
        try:
            req = urllib.request.Request(
                url, data=body, method="POST",
                headers={"Authorization": "Bearer " + self._token,
                         "Content-Type": "application/x-www-form-urlencoded"})
            raw = self._opener(req, self._timeout).read()
        except urllib.error.HTTPError as e:
            code, msg, definitive = self._post_http_error(e)
            return (False, None, code, msg, definitive, e.code)
        except (urllib.error.URLError, TimeoutError, ConnectionError,
                http.client.HTTPException):
            return (False, None, None, "сетевая ошибка, выполнено ли действие неизвестно", False, None)
        except Exception as e:
            return (False, None, None,
                    "внутренняя ошибка: {}, выполнено ли действие неизвестно".format(
                        type(e).__name__), False, None)
        try:
            obj = json.loads(raw)
        except ValueError:
            return (False, None, None, "битый JSON, выполнено ли действие неизвестно", False, None)
        except Exception as e:
            return (False, None, None,
                    "внутренняя ошибка: {}".format(type(e).__name__), False, None)
        if not isinstance(obj, dict):
            return (False, None, None, "неожиданный формат ответа", False, None)
        if "error" in obj:
            code, msg, definitive = self._post_api_error(obj["error"])
            return (False, None, code, msg, definitive, None)
        try:
            return (True, scrub(obj, self._token), None, None, True, None)
        except Exception as e:
            return (False, None, None,
                    "внутренняя ошибка: {}".format(type(e).__name__), False, None)

    def post(self, path, params=None):
        if not self._allow_post:
            raise GraphError(None, "запись в Graph API выключена (allow_post=False)",
                             definitive=True)
        if "://" in path:
            raise GraphError(None, "путь не должен содержать URL", definitive=True)
        body = self._form(params)
        url = "https://graph.facebook.com/{}/{}".format(self._version, path.lstrip("/"))
        ok, data, code, msg, definitive, http = self._post_once(url, body)
        if ok:
            return data
        raise GraphError(code, self._clean(msg), definitive=definitive, http=http) from None
