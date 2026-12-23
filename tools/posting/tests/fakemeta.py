"""Поддельный Graph на 127.0.0.1 для тестов. Без сети наружу, токены — фиктивные."""

import json
import os
import re
import stat
import threading
from datetime import timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

SYS_TOKEN = "SYS-TOKEN-000000000abcdef"
PAGE_TOKEN = "PAGE-TOKEN-fedcba000000000"
PAGE_ID = "100000000000001"
IG_ID = "100000000000002"
FAULT_MODES = ("drop_before", "drop_after", "http400", "http500", "rate", "rate6h", "token")
KINDS = ("token", "feed", "fb_photos", "tmp_photo", "images", "ig_list", "ig_media",
         "status", "ig_publish")


class Clock:
    def __init__(self, now):
        self.now = now

    def __call__(self):
        return self.now


def make_jpeg(width, height, comps=3, tag=b"x"):
    """Минимальный JPEG: SOI, COM с меткой, SOF0, SOS с байтами сжатия (с FF00), EOI."""
    comp = b"".join(bytes([i + 1, 0x11, 0]) for i in range(comps))
    body = bytes([8, height >> 8, height & 0xFF, width >> 8, width & 0xFF, comps]) + comp
    sof = b"\xff\xc0" + (len(body) + 2).to_bytes(2, "big") + body
    com = b"\xff\xfe" + (len(tag) + 2).to_bytes(2, "big") + tag
    sos_body = bytes([1, 1, 0, 0, 0x3F, 0])
    sos = b"\xff\xda" + (len(sos_body) + 2).to_bytes(2, "big") + sos_body
    scan = b"\x12\xff\x00\x34\xff\xd0\x56"
    return b"\xff\xd8" + com + sof + sos + scan + b"\xff\xd9"


def write_private(path, text):
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    os.chmod(path, stat.S_IRUSR | stat.S_IWUSR)


def parse_form(body, ctype):
    """Поля формы (str) и файлы (bytes) из multipart или x-www-form-urlencoded."""
    fields, files = {}, {}
    if (ctype or "").startswith("multipart/form-data"):
        m = re.search(r"boundary=(.+)", ctype)
        boundary = m.group(1).strip('"').encode("ascii")
        for part in body.split(b"--" + boundary):
            if part.strip() in (b"", b"--"):
                continue
            if part.startswith(b"\r\n"):
                part = part[2:]
            head, _, content = part.partition(b"\r\n\r\n")
            if content.endswith(b"\r\n"):
                content = content[:-2]
            name = re.search(rb'name="([^"]+)"', head)
            if not name:
                continue
            key = name.group(1).decode("ascii")
            if b"filename=" in head:
                files[key] = content
            else:
                fields[key] = content.decode("utf-8")
    elif body:
        fields = {k: v[0] for k, v in parse_qs(body.decode("utf-8")).items()}
    return fields, files


class FakeMeta:
    def __init__(self, clock):
        self.clock = clock
        self.lock = threading.RLock()
        self.feed = []          # страница FB: {"id", "message", "created_time"}
        self.media = []         # IG: {"id", "caption", "timestamp"}
        self.photos = {}        # id фото -> список images
        self.containers = {}    # id контейнера -> dict
        self.received = []      # байты source, пришедшие на сервер
        self.pub = {"facebook": 0, "instagram": 0}
        self.calls = []         # (метод, путь с query)
        self.faults = {}
        self.next_seq = []      # статусы, которые отдаст GET status новому контейнеру
        self.seq = {"post": 1, "photo": 9000000, "container": 8000000, "media": 7000000}
        self.httpd = None
        self.thread = None
        self.base = None

    # --- жизненный цикл ---

    def start(self):
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self.httpd.meta = self
        self.base = "http://127.0.0.1:{}".format(self.httpd.server_address[1])
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        return self

    def stop(self):
        if self.httpd is not None:
            self.httpd.shutdown()
            self.httpd.server_close()
            self.thread.join(timeout=5)
            self.httpd = None

    # --- управление из тестов ---

    def arm(self, kind, mode):
        assert kind in KINDS and mode in FAULT_MODES
        with self.lock:
            self.faults.setdefault(kind, []).append(mode)

    def _pop(self, kind):
        lst = self.faults.get(kind)
        return lst.pop(0) if lst else None

    def methods_seen(self):
        return {c[0] for c in self.calls}

    def writes(self):
        """Число POST, дошедших до сервера (без учёта обрывов после записи)."""
        return sum(1 for c in self.calls if c[0] == "POST")

    # --- обработка запроса ---

    def _next(self, name):
        self.seq[name] += 1
        return str(self.seq[name])

    def _ts(self):
        return self.clock.now.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+0000")

    def handle(self, method, raw_path, body, ctype, auth):
        """Возвращает ("drop",) или ("send", код, объект, заголовки)."""
        parts = urlsplit(raw_path)
        query = {k: v[0] for k, v in parse_qs(parts.query).items()}
        fields, files = parse_form(body, ctype)
        with self.lock:
            self.calls.append((method, raw_path))
            route = self._route(method, parts.path, query, fields)
            if route is None:
                return ("send", 404, {"error": {"message": "unknown route", "code": 100}}, {})
            kind, fn = route
            want = SYS_TOKEN if kind == "token" else PAGE_TOKEN
            if auth != "Bearer " + want:
                return ("send", 400, {"error": {"message": "Invalid OAuth", "code": 190}}, {})
            mode = self._pop(kind)
            if mode == "drop_before":
                return ("drop",)
            if mode is not None and mode != "drop_after":
                return self._fault(mode)
            status, obj = fn(fields, files)
            if mode == "drop_after":
                return ("drop",)
            return ("send", status, obj, {})

    def _fault(self, mode):
        if mode == "http400":
            return ("send", 400, {"error": {"message": "bad request", "code": 100}}, {})
        if mode == "rate":
            hdr = {"X-Business-Use-Case-Usage": json.dumps(
                {PAGE_ID: [{"call_count": 100, "estimated_time_to_regain_access": 30}]})}
            return ("send", 429, {"error": {"message": "limit", "code": 17}}, hdr)
        if mode == "rate6h":
            return ("send", 400, {"error": {"message": "app limit", "code": 4,
                                            "error_subcode": 2207042}}, {})
        if mode == "token":
            return ("send", 400, {"error": {"message": "expired", "code": 190}}, {})
        return ("send", 500, b"internal error", {})

    def _route(self, method, path, query, fields):
        segs = path.strip("/").split("/")
        if len(segs) < 2 or segs[0] != "v27.0":
            return None
        oid = segs[1]
        sub = segs[2] if len(segs) > 2 else None
        if method == "GET" and sub is None and oid == PAGE_ID and query.get("fields") == "access_token":
            return "token", lambda f, x: (200, {"access_token": PAGE_TOKEN, "id": PAGE_ID})
        if method == "GET" and oid == PAGE_ID and sub == "feed":
            return "feed", lambda f, x: (200, {"data": [dict(i) for i in self.feed]})
        if method == "GET" and oid == IG_ID and sub == "media":
            return "ig_list", lambda f, x: (200, {"data": [dict(i) for i in self.media]})
        if method == "POST" and oid == PAGE_ID and sub == "photos":
            if fields.get("published") == "true":
                return "fb_photos", lambda f, x: self._fb_photo(f, x)
            return "tmp_photo", lambda f, x: self._tmp_photo(f, x)
        if method == "GET" and sub is None and oid in self.photos:
            return "images", lambda f, x: (200, {"images": self.photos[oid]})
        if method == "POST" and oid == IG_ID and sub == "media":
            return "ig_media", lambda f, x: self._ig_media(f, x)
        if method == "POST" and oid == IG_ID and sub == "media_publish":
            return "ig_publish", lambda f, x: self._ig_publish(f, x)
        if method == "GET" and sub is None and oid in self.containers:
            return "status", lambda f, x: self._status(oid)
        return None

    def _fb_photo(self, fields, files):
        self.received.append(files.get("source"))
        pid = "{}_{}".format(PAGE_ID, self._next("post"))
        self.feed.append({"id": pid, "message": fields.get("caption", ""),
                          "created_time": self._ts()})
        self.pub["facebook"] += 1
        return 200, {"id": self._next("photo"), "post_id": pid}

    def _tmp_photo(self, fields, files):
        self.received.append(files.get("source"))
        photo = self._next("photo")
        self.photos[photo] = [
            {"source": "https://cdn.invalid/p/{}-big.jpg".format(photo), "width": 1080, "height": 1350},
            {"source": "https://cdn.invalid/p/{}-small.jpg".format(photo), "width": 540, "height": 675},
        ]
        return 200, {"id": photo}

    def _ig_media(self, fields, files):
        cid = self._next("container")
        self.containers[cid] = {"status": "FINISHED", "seq": list(self.next_seq),
                                "caption": fields.get("caption", ""),
                                "image_url": fields.get("image_url", "")}
        return 200, {"id": cid}

    def _status(self, cid):
        c = self.containers[cid]
        if c["seq"]:
            return 200, {"status_code": c["seq"].pop(0)}
        return 200, {"status_code": c["status"]}

    def _ig_publish(self, fields, files):
        cid = fields.get("creation_id", "")
        c = self.containers.get(cid)
        if c is None:
            return 400, {"error": {"message": "no container", "code": 100}}
        if c["status"] != "FINISHED" or c["seq"]:
            return 400, {"error": {"message": "not ready", "code": 9007, "error_subcode": 2207027}}
        mid = self._next("media")
        self.media.append({"id": mid, "caption": c["caption"], "timestamp": self._ts()})
        self.pub["instagram"] += 1
        c["status"] = "PUBLISHED"
        return 200, {"id": mid}


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"

    def log_message(self, fmt, *args):
        pass

    def _go(self, method):
        n = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(n) if n else b""
        res = self.server.meta.handle(method, self.path, body,
                                      self.headers.get("Content-Type", ""),
                                      self.headers.get("Authorization", ""))
        if res[0] == "drop":
            self.close_connection = True
            return
        _, status, obj, extra = res
        data = obj if isinstance(obj, bytes) else json.dumps(obj).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        for k, v in extra.items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        self._go("GET")

    def do_POST(self):
        self._go("POST")


# --- рабочая папка для тестов ---

from datetime import datetime  # noqa: E402
from zoneinfo import ZoneInfo  # noqa: E402

import hashlib  # noqa: E402

KYIV = ZoneInfo("Europe/Kyiv")
START_UTC = datetime(2026, 12, 23, 8, 0, tzinfo=timezone.utc)   # это 10:00 по Киеву


def sha(data):
    return hashlib.sha256(data).hexdigest()


def make_plan_post(root, pid="post-1", time="2026-12-23 10:00",
                   platforms=("facebook", "instagram"), caption="Текст поста #тест @кто",
                   width=1080, height=1350, tag=None):
    img = make_jpeg(width, height, tag=(tag or pid).encode("utf-8"))
    fname = pid + ".jpg"
    os.makedirs(os.path.join(root, "plan"), exist_ok=True)
    with open(os.path.join(root, "plan", fname), "wb") as f:
        f.write(img)
    return {"id": pid, "time": time, "platforms": list(platforms), "file": fname,
            "caption": caption, "sha256": sha(img),
            "caption_sha256": sha(caption.encode("utf-8"))}


def make_workspace(root, posts=None, live=True, ig_source="page_photo", base_url="",
                   page_id=PAGE_ID, ig_id=IG_ID, token_mode=0o600, approve=True,
                   plan_page_id=None):
    """Создаёт config.json, plan/, token, approve.json. Возвращает путь к config.json."""
    os.makedirs(os.path.join(root, "plan"), exist_ok=True)
    tok = os.path.join(root, "token")
    write_private(tok, SYS_TOKEN + "\n")
    os.chmod(tok, token_mode)
    cfg = {"live": live, "api_version": "v27.0", "token_file": "token",
           "plan_dir": "plan", "data_dir": "data", "page_id": page_id,
           "ig_user_id": ig_id, "ig_image_source": ig_source, "base_url": base_url}
    cfg_path = os.path.join(root, "config.json")
    write_private(cfg_path, json.dumps(cfg, ensure_ascii=False))
    if posts is None:
        posts = [make_plan_post(root)]
    plan = {"facebook_page_id": plan_page_id or PAGE_ID, "instagram_id": IG_ID, "posts": posts}
    plan_raw = json.dumps(plan, ensure_ascii=False, indent=2).encode("utf-8")
    write_private(os.path.join(root, "plan", "plan.json"), plan_raw.decode("utf-8"))
    if approve:
        approve_plan(root)
    return cfg_path


def approve_plan(root, sha_override=None):
    with open(os.path.join(root, "plan", "plan.json"), "rb") as f:
        raw = f.read()
    rec = {"plan_sha256": sha_override or sha(raw), "approved_at": "2026-12-22T10:00:00+00:00",
           "approved_by": "тест"}
    write_private(os.path.join(root, "plan", "approve.json"), json.dumps(rec))


def no_fetch(url):
    raise AssertionError("fetch не ожидался: " + url)


class Deps:
    """Набор deps для main(): сервер, часы, пустые пауза и сон, сбор вывода."""

    def __init__(self, meta, clock, **extra):
        self.out_lines = []
        self.d = {
            "graph_base": meta.base if meta else "http://127.0.0.1:1",
            "now": clock,
            "sleep": lambda s: None,
            "input": lambda prompt="": "",
            "isatty": lambda: False,
            "out": self.out_lines.append,
            "fetch": no_fetch,
            "opener": None,
            "after_append": None,
        }
        self.d.update(extra)

    def text(self):
        return "\n".join(self.out_lines)
