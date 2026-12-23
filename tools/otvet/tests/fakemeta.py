"""Фейковый Graph API на 127.0.0.1 и помощники для тестов. Внешних адресов нет."""

import json
import os
import stat
import threading
import urllib.parse
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PAGE = "100000000000001"
OUR_ID = "5555"
OUR_NAME = "example_agency"
USER_TOKEN = "USER-TOKEN-FAKE-0001"
PAGE_TOKEN = "PAGE-TOKEN-FAKE-0002"
T0 = datetime(2026, 12, 22, 12, 0, 0, tzinfo=timezone.utc)
HOUR = timedelta(hours=1)
MIN = timedelta(minutes=1)
CFG_KEYS_NOTE = "config"

# поведение POST: (статус, тело, заголовки); тело str — сырой текст, dict — JSON
BEHAVIOUR = {
    "ok": (200, {"recipient_id": "111", "message_id": "mid.sent.1"}, {}),
    "ok_nomid": (200, {"recipient_id": "111"}, {}),
    "e500": (500, "server error", {}),
    "nonjson": (200, "<html>", {}),
    "429": (429, {"error": {"code": 4, "message": "too many"}}, {}),
    "rate_hdr": (429, {"error": {"code": 4, "message": "too many"}}, {
        "X-Business-Use-Case-Usage": json.dumps({"1": [{"estimated_time_to_regain_access": 30}]})}),
    "613": (400, {"error": {"code": 613, "message": "calls"}}, {}),
    "10w": (400, {"error": {"message": "window", "code": 10, "error_subcode": 2534022}}, {}),
    "10": (400, {"error": {"message": "not allowed", "code": 10}}, {}),
    "200e": (200, {"error": {"code": 200, "message": "perm"}}, {}),
    "3": (400, {"error": {"code": 3, "message": "capability"}}, {}),
    "190": (401, {"error": {"code": 190, "message": "token"}}, {}),
    "400x": (400, {"error": {"code": 100, "message": "bad param"}}, {}),
    "code1": (400, {"error": {"code": 1, "message": "unknown"}}, {}),
    "302": (302, "", {"Location": "http://127.0.0.1:9/elsewhere"}),
    "drop_before": None,
    "drop_after": "processed",
}


def fmt(dt):
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+0000")


def msg(mid, t, text, who="111", name="client", ours=False):
    if ours:
        frm = {"id": OUR_ID, "username": OUR_NAME}
    else:
        frm = {"id": who, "username": name}
    return {"id": mid, "created_time": fmt(t), "from": frm, "message": text}


def conv(cid, messages):
    return {"id": cid, "updated_time": fmt(T0), "messages": {"data": list(messages)}}


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"

    def log_message(self, *args):
        pass

    def _reply(self, status, body, headers):
        if isinstance(body, (dict, list)):
            raw = json.dumps(body).encode("utf-8")
            ctype = "application/json"
        else:
            raw = body.encode("utf-8")
            ctype = "text/plain"
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(raw)))
        for k, v in headers.items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(raw)

    def _dispatch(self, method):
        srv = self.server.fake
        parts = urllib.parse.urlsplit(self.path)
        rest = parts.path
        if rest.startswith("/v27.0/"):
            rest = rest[len("/v27.0/"):]
        query = {k: v[0] for k, v in urllib.parse.parse_qs(parts.query).items()}
        length = int(self.headers.get("Content-Length") or 0)
        raw_body = self.rfile.read(length) if length else b""
        body = None
        if raw_body:
            try:
                body = json.loads(raw_body.decode("utf-8"))
            except ValueError:
                body = raw_body.decode("utf-8", "replace")
        rec = {"method": method, "path": rest, "query": query,
               "auth": self.headers.get("Authorization"), "body": body,
               "raw_url": self.path}
        with srv.lock:
            srv.requests.append(rec)
        if srv.hook is not None:
            srv.hook(srv, method, rest)
        if method == "GET" and rest == PAGE:
            return self._reply(200, {"access_token": PAGE_TOKEN,
                                     "instagram_business_account": srv.ig_account}, {})
        if method == "GET" and rest == PAGE + "/conversations":
            return self._conversations(srv, query)
        if method == "GET":
            c = srv.convs.get(rest)
            if c is None:
                return self._reply(404, {"error": {"code": 100, "message": "no object"}}, {})
            return self._reply(200, c, {})
        if method == "POST" and rest == PAGE + "/messages":
            beh = srv.behaviour.pop(0) if srv.behaviour else "ok"
            if beh == "drop_before":
                return None
            srv.processed.append(body)
            if beh == "drop_after":
                return None
            status, out, headers = BEHAVIOUR[beh]
            if beh == "302":
                headers = {"Location": "http://127.0.0.1:%d/v27.0/elsewhere"
                           % self.server.server_address[1]}
            return self._reply(status, out, headers)
        return self._reply(404, {"error": {"code": 100, "message": "unknown route"}}, {})

    def _conversations(self, srv, query):
        if srv.conv_hook is not None:
            res = srv.conv_hook(query)
            if res is not None:
                return self._reply(res[0], res[1], {})
        items = list(srv.convs.values())
        size = srv.page_size or len(items) or 1
        start = int(query.get("after", "0"))
        chunk = items[start:start + size]
        paging = {}
        if start + size < len(items):
            paging = {"cursors": {"before": "b", "after": str(start + size)},
                      "next": "http://127.0.0.1:9/never-requested"}
        return self._reply(200, {"data": chunk, "paging": paging}, {})

    def do_GET(self):
        self._dispatch("GET")

    def do_POST(self):
        self._dispatch("POST")


class FakeMeta:
    def __init__(self):
        self.convs = {}
        self.page_size = None
        self.behaviour = []
        self.processed = []
        self.requests = []
        self.hook = None
        self.ig_account = {"id": OUR_ID, "username": OUR_NAME}
        self.conv_hook = None  # fn(query) -> None | (статус, тело) для списка диалогов
        self.lock = threading.Lock()
        self._httpd = None

    def add(self, c):
        self.convs[c["id"]] = c

    def start(self):
        self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self._httpd.fake = self
        t = threading.Thread(target=self._httpd.serve_forever,
                             kwargs={"poll_interval": 0.01}, daemon=True)
        t.start()
        return self

    def stop(self):
        if self._httpd is not None:
            self._httpd.shutdown()
            self._httpd.server_close()
            self._httpd = None

    @property
    def base(self):
        return "http://127.0.0.1:{}".format(self._httpd.server_address[1])

    def posts(self):
        return [r for r in self.requests if r["method"] == "POST"]

    def gets_conv(self):
        return [r for r in self.requests if r["method"] == "GET" and r["path"] in self.convs]


class Project:
    """Папка с config.json, rules.json, texts/, token (600). Тестовые тексты короткие."""

    def __init__(self, root, live=True, test_only=(), max_hour=20, max_day=100,
                 guide=False, ig_user_id=OUR_ID, analiz_text="ОТВЕТ ПО АНАЛИЗУ\n"):
        self.root = root
        self.cfg = os.path.join(root, "config.json")
        self.data = os.path.join(root, "data")
        self.token = os.path.join(root, "token")
        os.makedirs(os.path.join(root, "texts"), exist_ok=True)
        with open(self.token, "w", encoding="utf-8") as f:
            f.write(USER_TOKEN + "\n")
        os.chmod(self.token, 0o600)
        cfg = {
            "live": live,
            "api_version": "v27.0",
            "token_file": self.token,
            "data_dir": self.data,
            "rules_file": os.path.join(root, "rules.json"),
            "page_id": PAGE,
            "ig_user_id": ig_user_id,
            "ig_username": OUR_NAME,
            "test_only": list(test_only),
            "max_per_hour": max_hour,
            "max_per_day": max_day,
        }
        self.write_json(self.cfg, cfg)
        self.write_text("texts/analiz.txt", analiz_text)
        self.write_text("texts/limit.txt", "ЛИМИТ\n")
        self.write_text("texts/guide.txt", "ГАЙД\n")
        self.write_rules(guide=guide)

    def write_json(self, path, obj):
        with open(path, "w", encoding="utf-8") as f:
            json.dump(obj, f, ensure_ascii=False, indent=2)

    def write_text(self, rel, text):
        with open(os.path.join(self.root, rel), "w", encoding="utf-8") as f:
            f.write(text)

    def write_rules(self, guide=False, extra=None, skip=("не", "ні", "нет", "без")):
        rules = [
            {"id": "analiz", "enabled": True, "words": ["аналіз", "анализ", "analiz"],
             "max_words": 4, "text_file": "texts/analiz.txt", "wants_list": False},
            {"id": "limit", "enabled": False, "words": ["ліміт", "лимит", "limit"],
             "max_words": 4, "text_file": "texts/limit.txt", "wants_list": False},
            {"id": "guide", "enabled": guide, "words": ["гайд", "guide"],
             "max_words": 4, "text_file": "texts/guide.txt", "wants_list": True},
        ]
        if extra is not None:
            rules = extra
        self.write_json(os.path.join(self.root, "rules.json"),
                        {"skip_words": list(skip), "rules": rules})

    def set_cfg(self, **kw):
        with open(self.cfg, encoding="utf-8") as f:
            cfg = json.load(f)
        cfg.update(kw)
        self.write_json(self.cfg, cfg)

    def journal(self):
        path = os.path.join(self.data, "journal.jsonl")
        if not os.path.exists(path):
            return []
        with open(path, encoding="utf-8") as f:
            return [json.loads(x) for x in f.read().splitlines() if x]

    def journal_text(self):
        path = os.path.join(self.data, "journal.jsonl")
        if not os.path.exists(path):
            return ""
        with open(path, encoding="utf-8") as f:
            return f.read()

    def prime_enabled(self, ts=None):
        """Журнал: уже включено (момент включения — ts, по умолчанию T0 - 1 день)."""
        os.makedirs(self.data, exist_ok=True)
        ts = ts or (T0 - timedelta(days=1))
        self.append_raw({"event": "enabled", "ts": ts.astimezone(timezone.utc).isoformat(timespec="seconds")})

    def append_raw(self, rec):
        os.makedirs(self.data, exist_ok=True)
        path = os.path.join(self.data, "journal.jsonl")
        new = not os.path.exists(path)
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False, sort_keys=True) + "\n")
        if new:
            os.chmod(path, 0o600)

    def salt(self):
        with open(os.path.join(self.data, "salt"), encoding="utf-8") as f:
            return f.read().strip()

    def mode(self, path):
        return stat.S_IMODE(os.stat(path).st_mode)


class Clock:
    def __init__(self, t=T0):
        self.t = t

    def __call__(self):
        return self.t
