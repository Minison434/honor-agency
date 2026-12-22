# ТОЛЬКО ЧТЕНИЕ. Единственный разрешённый POST — создание async-отчёта insights (POST /act_x/insights). Никаких DELETE и прочих методов записи.
"""Сбор выгрузок Meta (Graph v23.0): структура рекламного кабинета, daily-инсайты, креативы, диалоги страницы.

Запуск от пользователя honor: python3 meta_collect.py
Токен: TOKEN_FILE (одна строка). Выгрузки: OUT_ROOT/<client>/meta/.
Клиенты и токен-алерт: CONFIG_FILE (config.json рядом со скриптом, META_CONFIG).
"""
import calendar
import csv
import http.client
import json
import logging
import argparse
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import deque
from datetime import date, datetime, timedelta, timezone

TOKEN_FILE = os.path.expanduser(os.environ.get("META_TOKEN_FILE", "~/meta.token"))
OUT_ROOT = os.environ.get("META_OUT_ROOT", "/srv/honor-inbox")
LOG_FILE = os.path.expanduser(os.environ.get("META_LOG_FILE", "~/meta_collect.log"))
STATUS_FILE = os.environ.get("META_STATUS_FILE", "/srv/honor-inbox/inbox_status.txt")
CONFIG_FILE = os.environ.get("META_CONFIG", os.path.join(os.path.dirname(os.path.abspath(__file__)), "config.json"))

GRAPH = "https://graph.facebook.com/v23.0/"
HTTP_TIMEOUT = 60
RETRY_CODES = (4, 17, 32, 613, 80004)
CHUNK_RATE_CODES = RETRY_CODES + (80000,)  # 80000 — лимит Ads Insights, только в кусочном пути
MAX_RETRIES = 5
RETRY_PAUSE = 60
USAGE_LIMIT = 90
ASYNC_TIMEOUT = 20 * 60
ASYNC_POLL = 30
MAX_IMAGE_BYTES = 20 * 1024 * 1024
INCREMENT_DAYS = 30
CHUNK_DAYS = 90
CONV_DAYS = 365
# пауза между кабинетами одного клиента (секунды)
MAIN_ACT_PAUSE = 30
# бюджет времени одного прогона (секунды) и код выхода «досбрано не всё»
TOTAL_BUDGET = 150 * 60
EXIT_PARTIAL = 3

# ---------- кусочный сбор insights (кабинеты из chunked_acts) ----------
PIECE_DAYS = 7
FIRST_DAYS = 90
MAX_MONTHS = 37
FLOOR_MARGIN_DAYS = 2
PAGE_LIMITS = (500, 100, 25)
SPLIT_PAUSE = 20
RATE_PAUSE = 300
MAX_RATE_WAIT = 900
MAX_RATE_RETRIES = 3
INSIGHTS_BUDGET = 45 * 60
MAX_FAILED_DAYS = 5
TEMP_CODES = (1, 2, -2)
TOO_OLD_CODE = 3018
USAGE_KEYS = ("call_count", "total_cputime", "total_time", "acc_id_util_pct", "app_id_util_pct")
USAGE_HEADERS = ("x-business-use-case-usage", "x-app-usage", "x-ad-account-usage", "x-fb-ads-insights-throttle")
BUDGET_MSG = "бюджет времени, продолжит следующий запуск"
RATE_MSG = "лимит Meta, продолжит следующий запуск"
DAY_FILTER = [{"field": "ad.impressions", "operator": "GREATER_THAN", "value": 0}]
DAY_FILE_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})\.json$")

# Клиенты, TOKEN_ALERT_CLIENT и STATUS_TAG заполняет apply_config() из config.json (см. main).
CLIENTS = {}
TOKEN_ALERT_CLIENT = None
STATUS_TAG = None
STATUS_TAG_RUN = "meta collect:"
ACT_STATE_FILE = "activities_state.json"
BACKFILL_FILE = "backfill.json"
ACT_FIELDS = "event_type,event_time,actor_name,object_id,object_name,object_type,translated_event_type,extra_data"
ACT_LIMIT = 100
ACT_SINCE_DEFAULT = "2026-01-01"
ACT_SINCE_OVERLAP_DAYS = 2
ACT_COLUMNS = [
    "event_time", "event_type", "translated_event_type", "actor_name", "object_type",
    "object_id", "object_name", "extra_data",
]

# Общий список effective_status для campaigns/adsets/ads. Живая проба: отвергается только DELETED.
STATUSES = [
    "ACTIVE", "PAUSED", "ARCHIVED", "PENDING_REVIEW", "DISAPPROVED", "PREAPPROVED",
    "PENDING_BILLING_INFO", "CAMPAIGN_PAUSED", "ADSET_PAUSED", "IN_PROCESS", "WITH_ISSUES",
]
CREATIVE_FIELDS = (
    "id,name,title,body,object_story_spec,image_url,thumbnail_url,instagram_permalink_url,"
    "effective_object_story_id,effective_instagram_media_id,video_id"
)
STRUCT_FIELDS = {
    "campaigns": "id,name,status,effective_status,objective,daily_budget,lifetime_budget,created_time,updated_time",
    "adsets": ("id,name,status,effective_status,campaign_id,daily_budget,lifetime_budget,"
               "optimization_goal,targeting,created_time,updated_time"),
    "ads": ("id,name,status,effective_status,adset_id,campaign_id,created_time,updated_time,"
            "creative{" + CREATIVE_FIELDS + "}"),
}
# Урезанный набор при ошибке полного (предположение, см. отчёт).
STRUCT_FIELDS_REDUCED = {
    "campaigns": "id,name,status,effective_status",
    "adsets": "id,name,status,effective_status,campaign_id",
    "ads": "id,name,status,effective_status,adset_id,campaign_id",
}
INSIGHT_FIELDS = (
    "date_start,campaign_name,adset_name,ad_id,ad_name,spend,impressions,reach,frequency,"
    "clicks,inline_link_clicks,ctr,cpc,cpm,actions,cost_per_action_type"
)
BASE_COLUMNS = [
    "date_start", "campaign_name", "adset_name", "ad_id", "ad_name", "spend", "impressions",
    "reach", "frequency", "clicks", "inline_link_clicks", "ctr", "cpc", "cpm",
]
CONV_LIST_FIELDS = "id,updated_time,participants,message_count"
CONV_LIST_LIMIT = 10
MSG_LIMIT = 50
MSG_FIELDS = "message,from,created_time,attachments{mime_type,name,size,image_data}"
MSG_FIELDS_NO_ATTACHMENTS = "message,from,created_time"
SHRINK_RETRIES = 5
CONV_PLATFORMS = ("messenger", "instagram")
CONV_INDEX_COLUMNS = ["conversation_id", "platform", "participant_name", "first_date", "last_date", "messages_count"]
COUNT_KEYS = ("campaigns", "adsets", "ads", "insight_fetched", "creatives_new", "conv_messenger", "conv_instagram",
              "activities")

log = logging.getLogger("meta_collect")
_SECRETS = set()


# ---------- чистые функции ----------

_CARD = re.compile(r"(?<!\d)(?:\d[ -]?){12,18}\d(?!\d)")
_IBAN = re.compile(r"\b[A-Z]{2}\d{2}(?:[ ]?[A-Z0-9]){11,30}\b")


def mask_secrets(text):
    """Скрыть номера карт и IBAN: агентам они не нужны."""
    text = _IBAN.sub("[IBAN скрыт]", text or "")
    return _CARD.sub("[номер скрыт]", text)


_TOKEN_RE = re.compile(r"access_token=[^&\s'\"]+")


def mask_token_in_url(text):
    return _TOKEN_RE.sub("access_token=***", text or "")


def register_secret(value):
    if value:
        _SECRETS.add(value)


def scrub(text, token=None):
    out = mask_token_in_url(str(text or ""))
    for s in ({token} if token else set()) | _SECRETS:
        if s:
            out = out.replace(s, "***")
    return out


def safe_id(value):
    return re.sub(r"[^A-Za-z0-9_-]", "_", str(value))


def date_chunks(since, until, span=CHUNK_DAYS):
    """Непересекающиеся отрезки [since, until] (даты ISO YYYY-MM-DD), включительно, по span дней."""
    start = date.fromisoformat(since)
    end = date.fromisoformat(until)
    out = []
    while start <= end:
        chunk_end = min(start + timedelta(days=span - 1), end)
        out.append((start.isoformat(), chunk_end.isoformat()))
        start = chunk_end + timedelta(days=1)
    return out


def flatten_actions(row):
    """Колонки a_<action_type> из actions и cpa_<action_type> из cost_per_action_type."""
    out = {}
    for a in row.get("actions") or []:
        t = a.get("action_type")
        if t:
            out["a_" + t] = a.get("value", "")
    for a in row.get("cost_per_action_type") or []:
        t = a.get("action_type")
        if t:
            out["cpa_" + t] = a.get("value", "")
    return out


def insight_row(raw):
    row = {c: raw.get(c, "") for c in BASE_COLUMNS}
    row.update(flatten_actions(raw))
    return row


def csv_header(rows):
    extra = set()
    for r in rows:
        extra.update(k for k in r if k is not None and k not in BASE_COLUMNS)
    return BASE_COLUMNS + sorted(extra)


def merge_rows(existing, new, cutoff):
    """Оставить старые строки с date_start < cutoff, добавить новые, отсортировать по date_start, ad_id."""
    merged = [r for r in existing if (r.get("date_start") or "") < cutoff] + list(new)
    merged.sort(key=lambda r: (r.get("date_start") or "", str(r.get("ad_id") or "")))
    return merged


def parse_graph_time(value):
    if not value:
        return None
    try:
        return datetime.strptime(value, "%Y-%m-%dT%H:%M:%S%z")
    except ValueError:
        return None


def is_recent(created, cutoff):
    t = parse_graph_time(created)
    return t is None or t >= cutoff


def find_page(pages, handle):
    for p in pages:
        ig = p.get("instagram_business_account") or {}
        if ig.get("username") == handle:
            return p
    for p in pages:
        if p.get("name") == handle:
            return p
    return None


def encode_params(params):
    out = {}
    for k, v in (params or {}).items():
        if isinstance(v, (list, dict)):
            out[k] = json.dumps(v, ensure_ascii=False, separators=(",", ":"))
        else:
            out[k] = v
    return out


def build_url(path_or_url, params=None, token=None):
    url = path_or_url if path_or_url.startswith("http") else GRAPH + path_or_url.lstrip("/")
    query = encode_params(params)
    if token and "access_token=" not in url:
        query["access_token"] = token
    if query:
        url += ("&" if "?" in url else "?") + urllib.parse.urlencode(query)
    return url


def _has_high_usage(node):
    if isinstance(node, dict):
        for k in ("call_count", "total_time"):
            v = node.get(k)
            if isinstance(v, (int, float)) and not isinstance(v, bool) and v > USAGE_LIMIT:
                return True
        return any(_has_high_usage(v) for v in node.values())
    if isinstance(node, list):
        return any(_has_high_usage(v) for v in node)
    return False


def usage_high(headers):
    for name in ("x-business-use-case-usage", "x-app-usage"):
        raw = headers.get(name)
        if not raw:
            continue
        try:
            data = json.loads(raw)
        except ValueError:
            continue
        if _has_high_usage(data):
            return True
    return False


def find_error_code(data):
    err = data.get("error") if isinstance(data, dict) else None
    if isinstance(err, dict):
        return err.get("code")
    return None


def atomic_write_text(path, text):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(tmp, path)


def write_csv(path, header, rows):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=header, restval="", extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)
    os.replace(tmp, path)


def read_csv_rows(path):
    with open(path, encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def chmod_tree(path):
    for root, dirs, files in os.walk(path):
        os.chmod(root, 0o755)
        for d in dirs:
            os.chmod(os.path.join(root, d), 0o755)
        for f in files:
            os.chmod(os.path.join(root, f), 0o644)


def event_key(e):
    """Ключ дедупликации события активности."""
    extra = e.get("extra_data")
    extra_s = "" if extra is None else json.dumps(extra, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return (
        str(e.get("event_time") or ""),
        str(e.get("event_type") or ""),
        str(e.get("object_id") or ""),
        str(e.get("actor_name") or ""),
        extra_s,
    )


def dedup_events(events):
    """Первое вхождение каждого ключа, порядок сохраняется."""
    seen = set()
    out = []
    for e in events:
        k = event_key(e)
        if k in seen:
            continue
        seen.add(k)
        out.append(e)
    return out


def event_sort_key(e):
    t = parse_graph_time(e.get("event_time"))
    return (t or datetime.min.replace(tzinfo=timezone.utc), event_key(e))


def since_from_events(events, default):
    """Дата since для инкремента: max(event_time) минус ACT_SINCE_OVERLAP_DAYS дней; без событий — default."""
    times = [t for t in (parse_graph_time(e.get("event_time")) for e in events) if t is not None]
    if not times:
        return default
    return (max(times) - timedelta(days=ACT_SINCE_OVERLAP_DAYS)).date().isoformat()


def activity_csv_row(e):
    row = {c: ("" if e.get(c) is None else e.get(c, "")) for c in ACT_COLUMNS if c != "extra_data"}
    extra = e.get("extra_data")
    row["extra_data"] = "" if extra is None else json.dumps(extra, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return row


def is_token_expired_text(text):
    """Признаки протухшего токена в тексте ошибки Graph: код 190, subcode 463/467, слово expired."""
    return bool(re.search(r"(?:^|[\s:(])190/|/(?:463|467)\b|expired", text or "", re.IGNORECASE))


def token_expired_line(now=None):
    now = now or datetime.now(timezone.utc)
    return f"{now.isoformat(timespec='seconds')} {STATUS_TAG} meta.token expired — нужен новый токен владельца"


def status_text(old, line, tag=None):
    """Текст статус-файла: строки без tag сохраняются, строки с tag заменяются на line (или удаляются)."""
    if tag is None:
        tag = STATUS_TAG
    kept =[ln for ln in (old or "").splitlines() if tag not in ln]
    if line:
        kept.append(line)
    return "\n".join(kept) + ("\n" if kept else "")


# ---------- бюджет времени прогона ----------

class OutOfTime(BaseException):
    """Бюджет времени прогона кончился. BaseException, чтобы `except Exception` его не глотал."""


_deadline = None


def set_deadline(value):
    """time.monotonic()-значение конца бюджета; None = без ограничения."""
    global _deadline
    _deadline = value


def check_deadline():
    if _deadline is not None and time.monotonic() >= _deadline:
        raise OutOfTime("бюджет времени прогона исчерпан")


def wait(seconds, why):
    """Пауза через time.sleep. Если пауза не влезает в бюджет — не спим, кидаем OutOfTime."""
    if _deadline is not None and time.monotonic() + seconds >= _deadline:
        raise OutOfTime(f"не хватает бюджета на паузу {seconds} с ({why})")
    if seconds >= 30:
        log.warning("жду %d с: %s", seconds, why)
    time.sleep(seconds)


# ---------- HTTP (только чтение; единственный POST в api_post_async_report) ----------

class GraphError(Exception):
    def __init__(self, message, code=None):
        super().__init__(message)
        self.code = code


def _parse_body(raw):
    try:
        return json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return None


def _send(req):
    try:
        with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as resp:
            headers = {k.lower(): v for k, v in resp.headers.items()}
            return resp.status, _parse_body(resp.read()), headers
    except urllib.error.HTTPError as e:
        headers = {k.lower(): v for k, v in e.headers.items()} if e.headers else {}
        return e.code, _parse_body(e.read()), headers


def _check(status, data, token):
    err = data.get("error") if isinstance(data, dict) else None
    if err is not None:
        if not isinstance(err, dict):
            err = {"message": err}
        text = f"{err.get('code')}/{err.get('error_subcode')}: {err.get('message')}"
        raise GraphError(scrub(text, token), err.get("code"))
    if status >= 400 or data is None:
        raise GraphError(f"HTTP {status}")
    return data


def api_get(path_or_url, params, token):
    url = build_url(path_or_url, params, token)
    attempt = 0
    while True:
        check_deadline()
        status, data, headers = _send(urllib.request.Request(url))
        code = find_error_code(data)
        if code in RETRY_CODES:
            if attempt < MAX_RETRIES:
                attempt += 1
                wait(RETRY_PAUSE * attempt, f"лимит Meta, код {code}, попытка {attempt}")
                continue
            return _check(status, data, token)
        if usage_high(headers):
            try:
                wait(RETRY_PAUSE, "usage Meta выше порога")
            except OutOfTime:
                pass  # ответ уже получен — отдаём его; следующий запрос упадёт на check_deadline
        return _check(status, data, token)


def paginate(path_or_url, params, token):
    url, p = path_or_url, params
    while True:
        page = api_get(url, p, token)
        for item in page.get("data") or []:
            yield item
        nxt = (page.get("paging") or {}).get("next")
        if not nxt:
            return
        url, p = nxt, None


def next_limit(limit):
    """Вдвое меньший limit, но не меньше 1."""
    return max(1, limit // 2)


def is_shrink_error(exc):
    """Ошибки Graph, при которых надо уменьшить объём ответа (limit)."""
    if not isinstance(exc, GraphError):
        return False
    text = str(exc)
    return exc.code in (-2, 1) or "Timeout" in text or "reduce the amount of data" in text


def get_with_shrink(path, params, token):
    """GET одной страницы. При ошибке объёма params['limit'] вдвое меньше, до SHRINK_RETRIES повторов.
    params меняется на месте, чтобы вызывающий видел использованный limit."""
    attempt = 0
    while True:
        try:
            return api_get(path, params, token)
        except GraphError as e:
            if not is_shrink_error(e) or attempt >= SHRINK_RETRIES:
                raise
            attempt += 1
            params["limit"] = next_limit(params.get("limit", 25))


def iter_pages(path, params, token):
    """Страницы GET до конца по paging.next. Если страница не грузится из-за объёма,
    запрос перестраивается с after-курсором предыдущей страницы и уменьшенным limit."""
    cur = dict(params)
    page = get_with_shrink(path, cur, token)
    while True:
        yield page
        paging = page.get("paging") or {}
        nxt = paging.get("next")
        if not nxt:
            return
        try:
            page = api_get(nxt, None, token)
        except GraphError as e:
            cursor = (paging.get("cursors") or {}).get("after")
            if not is_shrink_error(e) or not cursor:
                raise
            cur["limit"] = next_limit(cur.get("limit", 25))
            cur["after"] = cursor
            page = get_with_shrink(path, cur, token)


def api_post_async_report(path, params, token):
    """Создание async-отчёта insights. Единственная запись в этом файле."""
    body_params = encode_params(params)
    body_params["access_token"] = token
    body = urllib.parse.urlencode(body_params).encode("utf-8")
    req = urllib.request.Request(build_url(path), data=body, method="POST")
    check_deadline()
    status, data, _ = _send(req)
    return _check(status, data, token)


# ---------- этапы ----------

class ClientRun:
    def __init__(self, name, cfg, token, act=None):
        self.name = name
        self.act = act or cfg["act"]
        self.handle = cfg.get("handle")
        self.observe_only = bool(cfg.get("observe_only"))
        self.chunked = self.act in cfg.get("chunked_acts", [])
        self.token = token
        if act:
            self.meta_dir = os.path.join(OUT_ROOT, name, "meta", act)
        else:
            self.meta_dir = os.path.join(OUT_ROOT, name, "meta")
        self.errors = 0
        self.stats = {}
        self.unfinished = []
        self.token_expired = False

    def err(self, stage, msg):
        text = scrub(str(msg), self.token)
        self._write_err(stage, text)
        if self.name == TOKEN_ALERT_CLIENT and not self.token_expired and is_token_expired_text(text):
            self.token_expired = True
            self.err("token", "meta.token expired")
            write_token_status(token_expired_line())

    def _write_err(self, stage, text):
        self.errors += 1
        os.makedirs(self.meta_dir, exist_ok=True)
        line = f"{datetime.now().isoformat(timespec='seconds')}\t{self.name}\t{stage}\t{text}\n"
        with open(os.path.join(self.meta_dir, "errors.log"), "a", encoding="utf-8") as f:
            f.write(line)
        log.error("[%s] %s: %s", self.name, stage, text)


def _stage(run, name, fn, *args):
    try:
        return fn(*args)
    except OutOfTime as e:
        run.unfinished.append(name)
        run.err(name, f"не досбрано: бюджет времени ({e})")
        return None
    except Exception as e:
        if isinstance(e, GraphError) and e.code in CHUNK_RATE_CODES:
            run.unfinished.append(name)
            run.err(name, f"не досбрано: лимит Meta ({type(e).__name__}: {e})")
            return None
        run.err(name, f"{type(e).__name__}: {e}")
        return None


def write_status_line(line, tag):
    """Строка с tag в STATUS_FILE; line=None убирает строки с tag. Не роняет прогон."""
    try:
        exists = os.path.exists(STATUS_FILE)
        if line is None and not exists:
            return
        old = ""
        if exists:
            with open(STATUS_FILE, encoding="utf-8") as f:
                old = f.read()
        atomic_write_text(STATUS_FILE, status_text(old, line, tag))
        os.chmod(STATUS_FILE, 0o644)
    except OSError as e:
        log.error("inbox_status не записан: %s", e)


def write_token_status(line):
    """Строка про meta.token в STATUS_FILE; line=None убирает строку. Не роняет прогон."""
    write_status_line(line, STATUS_TAG)


def write_run_status(text):
    """Строка прогона «meta collect: не досбрано: ...» в STATUS_FILE; text=None убирает строку."""
    line = None
    if text is not None:
        line = f"{datetime.now(timezone.utc).isoformat(timespec='seconds')} {STATUS_TAG_RUN} {text}"
    write_status_line(line, STATUS_TAG_RUN)


def read_jsonl(path):
    if not os.path.exists(path):
        return []
    out = []
    with open(path, encoding="utf-8") as f:
        for raw in f:
            raw = raw.strip()
            if not raw:
                continue
            try:
                obj = json.loads(raw)
            except ValueError:
                continue
            if isinstance(obj, dict):
                out.append(obj)
    return out


def _new_progress():
    return {"events": [], "after": None}


def _act_params(since, until, after=None):
    params = {"fields": ACT_FIELDS, "limit": ACT_LIMIT, "since": since, "until": until}
    if after:
        params["after"] = after
    return params


def _walk_activities(run, params, progress):
    """Страницы activities через api_get. События копятся в progress['events'] постранично;
    progress['after'] — курсор последней полученной страницы (следующая страница идёт после него).
    OutOfTime пробрасывается, уже полученные страницы остаются в progress."""
    url, p = f"{run.act}/activities", params
    while True:
        page = api_get(url, p, run.token)
        progress["events"].extend(page.get("data") or [])
        paging = page.get("paging") or {}
        cursor = (paging.get("cursors") or {}).get("after")
        if cursor:
            progress["after"] = cursor
        if not paging.get("next"):
            return
        url, p = paging["next"], None


def _read_act_state(path):
    if not os.path.exists(path):
        return None
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def _write_act_state(path, since, until, after=None):
    """Незавершённый хвост: даты и курсор. Токен и URL сюда не пишем."""
    obj = {"since": since, "until": until}
    if after:
        obj["after"] = after
    atomic_write_text(path, json.dumps(obj, ensure_ascii=False))


def collect_activities(run, since_default=ACT_SINCE_DEFAULT):
    """Журнал активности кабинета. Первый запуск — с since_default, далее инкремент по существующему файлу.
    Сохранение постранично: при OutOfTime незавершённый хвост лежит в ACT_STATE_FILE (даты + курсор)."""
    os.makedirs(run.meta_dir, exist_ok=True)
    jpath = os.path.join(run.meta_dir, "activities.jsonl")
    cpath = os.path.join(run.meta_dir, "activities.csv")
    spath = os.path.join(run.meta_dir, ACT_STATE_FILE)
    existing = read_jsonl(jpath)
    until = date.today().isoformat()
    added = 0

    def save(events):
        nonlocal existing, added
        known = {event_key(e) for e in existing}
        fresh = [e for e in dedup_events(events) if event_key(e) not in known]
        existing = sorted(dedup_events(existing + fresh), key=event_sort_key)
        atomic_write_text(jpath, "".join(json.dumps(e, ensure_ascii=False) + "\n" for e in existing))
        write_csv(cpath, ACT_COLUMNS, [activity_csv_row(e) for e in existing])
        added += len(fresh)
        run.stats["activities"] = added

    state = _read_act_state(spath)
    if state is None:
        since = since_from_events(existing, since_default)
        progress = _new_progress()
        try:
            _walk_activities(run, _act_params(since, until), progress)
        except (OutOfTime, GraphError):
            if progress["after"]:
                save(progress["events"])
                _write_act_state(spath, since, until, progress["after"])
            raise
        save(progress["events"])
        return
    # есть незавершённый хвост прошлого запуска: сначала свежие события, потом хвост с курсора
    fresh_progress = _new_progress()
    _walk_activities(run, _act_params(since_from_events(existing, since_default), until), fresh_progress)
    save(fresh_progress["events"])
    tail = _new_progress()
    try:
        _walk_activities(run, _act_params(state["since"], state["until"], state.get("after")), tail)
    except (OutOfTime, GraphError) as e:
        if tail["after"]:
            save(tail["events"])
            _write_act_state(spath, state["since"], state["until"], tail["after"])
        elif (isinstance(e, GraphError) and e.code not in CHUNK_RATE_CODES
              and state.get("after")):
            # курсор не принят Meta — следующий запуск пройдёт хвост с начала
            _write_act_state(spath, state["since"], state["until"])
        raise
    save(tail["events"])
    os.remove(spath)


def load_page(run):
    pages = list(paginate("me/accounts",
                          {"fields": "name,id,access_token,instagram_business_account{id,username}"},
                          run.token))
    page = find_page(pages, run.handle)
    if page is None:
        run.err("pages", f"страница с handle {run.handle} не найдена")
        return None
    register_secret(page.get("access_token"))
    return page


def collect_structure(run):
    d = os.path.join(run.meta_dir, "structure")
    os.makedirs(d, exist_ok=True)
    result = {}
    for kind in ("campaigns", "adsets", "ads"):
        items = None
        try:
            items = _fetch_struct(run, kind, STRUCT_FIELDS[kind])
        except Exception as e:
            run.err(f"structure/{kind}", f"полный набор полей: {e}; повтор без effective_status")
            try:
                items = _fetch_struct(run, kind, STRUCT_FIELDS[kind], with_status=False)
            except Exception as e1:
                run.err(f"structure/{kind}", f"полный набор без effective_status: {e1}; повтор с урезанным набором")
                try:
                    items = _fetch_struct(run, kind, STRUCT_FIELDS_REDUCED[kind])
                except Exception as e2:
                    run.err(f"structure/{kind}", f"урезанный набор тоже не прошёл: {e2}; файл не перезаписан")
        if items is None:
            continue
        atomic_write_text(os.path.join(d, f"{kind}.json"), json.dumps(items, ensure_ascii=False, indent=1))
        run.stats[kind] = len(items)
        result[kind] = items
    return result


def _fetch_struct(run, kind, fields, with_status=True):
    params = {"fields": fields, "limit": 100}
    if with_status:
        params["effective_status"] = STATUSES
    return list(paginate(f"{run.act}/{kind}", params, run.token))


def fetch_created_date(run):
    data = api_get(run.act, {"fields": "created_time"}, run.token)
    return (data.get("created_time") or "")[:10]


def _insight_params(since, until):
    return {
        "fields": INSIGHT_FIELDS,
        "level": "ad",
        "time_increment": 1,
        "time_range": {"since": since, "until": until},
        "limit": 500,
    }


def run_async_insights(run, params):
    report = api_post_async_report(f"{run.act}/insights", params, run.token)
    report_id = report.get("report_run_id")
    if not report_id:
        raise GraphError("async-отчёт: нет report_run_id")
    deadline = time.monotonic() + ASYNC_TIMEOUT
    while True:
        st = api_get(str(report_id), {"fields": "async_status,async_percent_completion"}, run.token)
        status = st.get("async_status")
        if status == "Job Completed":
            break
        if status in ("Job Failed", "Job Skipped"):
            raise GraphError(f"async-отчёт: {status}")
        if time.monotonic() > deadline:
            raise GraphError("async-отчёт: таймаут 20 мин")
        wait(ASYNC_POLL, f"опрос async-отчёта {report_id}")
    return list(paginate(f"{report_id}/insights", {"limit": 500}, run.token))


def fetch_insights_chunk(run, since, until):
    params = _insight_params(since, until)
    try:
        return list(paginate(f"{run.act}/insights", params, run.token))
    except Exception as e:
        run.err("insights", f"синхронно {since}..{until}: {e}; перехожу на async")
    return run_async_insights(run, params)


def _backfill_insights(run, path, marker):
    """Дозагрузка старой истории по маркеру BACKFILL_FILE {'since','until'}: куски от новых к старым,
    после каждого куска — запись CSV и сдвиг until маркера. Ошибка куска — run.err и стоп (маркер остаётся)."""
    with open(marker, encoding="utf-8") as f:
        mark = json.load(f)
    since, until = mark["since"], mark["until"]
    for s, u in reversed(date_chunks(since, until)):
        try:
            new = [insight_row(r) for r in fetch_insights_chunk(run, s, u)]
        except Exception as e:
            run.err("insights", f"дозагрузка {s}..{u}: {type(e).__name__}: {e}")
            return
        # старые строки кроме дат этого куска + новые; cutoff выше всех дат — ничего не отбрасывается
        kept = [r for r in read_csv_rows(path) if not (s <= (r.get("date_start") or "") <= u)]
        rows = merge_rows(kept, new, "9999-12-31")
        write_csv(path, csv_header(rows), rows)
        run.stats["insight_rows"] = len(rows)
        run.stats["insight_fetched"] = run.stats.get("insight_fetched", 0) + len(new)
        left = date.fromisoformat(s) - timedelta(days=1)
        if left >= date.fromisoformat(since):
            atomic_write_text(marker, json.dumps({"since": since, "until": left.isoformat()}))
    os.remove(marker)


def collect_insights(run, today):
    if run.chunked:
        return collect_insights_chunked(run, today)
    d = os.path.join(run.meta_dir, "insights")
    os.makedirs(d, exist_ok=True)
    path = os.path.join(d, "ad_daily.csv")
    marker = os.path.join(d, BACKFILL_FILE)
    created = fetch_created_date(run)
    existing = read_csv_rows(path) if os.path.exists(path) else []
    if existing or os.path.exists(marker):
        cutoff = (today - timedelta(days=INCREMENT_DAYS)).isoformat()
        since = cutoff
    else:
        since = created
        cutoff = created
    new, got, failed = [], [], 0
    # от новых к старым: при обрыве собрана свежая часть
    try:
        for s, u in reversed(date_chunks(since, today.isoformat())):
            try:
                rows = [insight_row(r) for r in fetch_insights_chunk(run, s, u)]
            except Exception as e:
                failed += 1
                run.err("insights", f"{s}..{u}: {type(e).__name__}: {e}")
                continue
            new.extend(rows)
            got.append(s)
    except OutOfTime:
        run.stats["insight_fetched"] = len(new)
        if not existing and got and not failed:
            rows = merge_rows([], new, "")
            write_csv(path, csv_header(rows), rows)
            run.stats["insight_rows"] = len(rows)
            oldest_start = date.fromisoformat(min(got))
            until = (oldest_start - timedelta(days=1)).isoformat()
            atomic_write_text(marker, json.dumps({"since": created, "until": until}))
        raise
    run.stats["insight_fetched"] = len(new)
    if failed:
        run.err("insights", f"ошибок отрезков: {failed}; ad_daily.csv не перезаписан")
        return
    rows = merge_rows(existing, new, cutoff)
    write_csv(path, csv_header(rows), rows)
    run.stats["insight_rows"] = len(rows)
    if os.path.exists(marker):
        _backfill_insights(run, path, marker)


# ---------- кусочный insights по дням (chunked) ----------

def history_floor(today):
    """Сегодня минус MAX_MONTHS календарных месяцев (день обрезан до конца месяца) плюс FLOOR_MARGIN_DAYS."""
    idx = today.year * 12 + (today.month - 1) - MAX_MONTHS
    year, month0 = divmod(idx, 12)
    month = month0 + 1
    day = min(today.day, calendar.monthrange(year, month)[1])
    return date(year, month, day) + timedelta(days=FLOOR_MARGIN_DAYS)


def _usage_walk(node, acc):
    if isinstance(node, dict):
        for k, v in node.items():
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                if k in USAGE_KEYS:
                    acc["pct"] = max(acc["pct"], float(v))
                if k == "estimated_time_to_regain_access":
                    acc["regain"] = max(acc["regain"], float(v) * 60)
            _usage_walk(v, acc)
    elif isinstance(node, list):
        for v in node:
            _usage_walk(v, acc)


def usage_stats(headers):
    """(pct, regain_seconds) по заголовкам usage. estimated_time_to_regain_access приходит в минутах."""
    acc = {"pct": 0.0, "regain": 0.0}
    for name in USAGE_HEADERS:
        raw = headers.get(name)
        if not raw:
            continue
        try:
            data = json.loads(raw)
        except (ValueError, TypeError):
            continue
        _usage_walk(data, acc)
    return acc["pct"], acc["regain"]


def day_done(day, fetched, today):
    """fetched — дата последней выгрузки дня (None = файла нет)."""
    if fetched is None:
        return False
    return fetched == today or fetched >= day + timedelta(days=INCREMENT_DAYS)


def build_pieces(days, size=PIECE_DAYS):
    """Непрерывные куски длиной <= size из дат days: (since, until) ISO-строками, от новых к старым."""
    runs = []
    for d in sorted(set(days), reverse=True):
        if runs and (runs[-1][1] - d).days == 1:
            runs[-1][1] = d
        else:
            runs.append([d, d])
    pieces = []
    for hi, lo in runs:
        top = hi
        while top >= lo:
            bottom = max(lo, top - timedelta(days=size - 1))
            pieces.append((bottom.isoformat(), top.isoformat()))
            top = bottom - timedelta(days=1)
    return pieces


def _split_range(since, until):
    """Пополам [since, until] (даты): (новая половина, старая половина)."""
    n = (until - since).days + 1
    mid = since + timedelta(days=n // 2)
    return (mid, until), (since, mid - timedelta(days=1))


def _day_path(days_dir, day):
    return os.path.join(days_dir, day.isoformat() + ".json")


def _read_day(path):
    """{'fetched': date, 'rows': [...]} или None (нет файла / битый = день не сделан)."""
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        fetched = date.fromisoformat(data["fetched"])
        rows = data["rows"]
        if not isinstance(rows, list):
            return None
        return {"fetched": fetched, "rows": rows}
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _days_between(since, until):
    return [since + timedelta(days=i) for i in range((until - since).days + 1)]


def _ranges(days):
    """Непрерывные отрезки из отсортированных по возрастанию дат: [[since, until], ...] ISO."""
    out = []
    for d in days:
        if out and (d - out[-1][1]).days == 1:
            out[-1][1] = d
        else:
            out.append([d, d])
    return [[a.isoformat(), b.isoformat()] for a, b in out]


def _fetch_page(url, token):
    """Одна страница без повторов (не api_get). Возвращает (data, headers); при ошибке заголовки в e.headers."""
    check_deadline()
    status, data, headers = _send(urllib.request.Request(url))
    try:
        data = _check(status, data, token)
    except GraphError as e:
        e.headers = headers
        raise
    return data, headers


class _Stop(Exception):
    """Стоп этапа: текст уходит в run.err."""


def _fetch_piece(run, since, until, limit, t0):
    """Все страницы куска since..until (даты). Возвращает (rows, after): after — текст стопа, который
    наступает ПОСЛЕ сохранения куска (страниц больше нет, usage высокий). Иначе кусок не сохраняется: _Stop."""
    params = _insight_params(since.isoformat(), until.isoformat())
    params["filtering"] = DAY_FILTER
    params["limit"] = limit
    url = build_url(f"{run.act}/insights", params, run.token)
    rows = []
    while True:
        if time.monotonic() - t0 >= INSIGHTS_BUDGET:
            raise _Stop(BUDGET_MSG)
        data, headers = _fetch_page(url, run.token)
        rows.extend(insight_row(r) for r in (data.get("data") or []))
        nxt = (data.get("paging") or {}).get("next")
        pct, regain = usage_stats(headers)
        if pct > USAGE_LIMIT:
            pause = max(regain, RATE_PAUSE)
            if pause <= MAX_RATE_WAIT and time.monotonic() - t0 + pause <= INSIGHTS_BUDGET:
                wait(pause, f"usage Meta {pct:.0f}%, insights {since}..{until}")
            elif nxt:
                raise _Stop(RATE_MSG)
            else:
                return rows, RATE_MSG
        if not nxt:
            return rows, None
        url = nxt


def _split_into(queue, since, until):
    """Два куска в начало очереди; новая половина первой."""
    newer, older = _split_range(since, until)
    queue.appendleft((older[0], older[1], 0, 0))
    queue.appendleft((newer[0], newer[1], 0, 0))


def _on_temp(job, queue, since, until, li, reason):
    reason = scrub(reason, job["run"].token)
    wait(SPLIT_PAUSE, f"временная ошибка Meta, insights {since}..{until}")
    if until > since:
        log.warning("insights %s..%s: %s, делю пополам", since, until, reason)
        _split_into(queue, since, until)
        return
    li += 1
    if li < len(PAGE_LIMITS):
        queue.appendleft((since, until, li, 0))
        return
    job["run"].err("insights", f"{since}: день пропущен после {len(PAGE_LIMITS)} попыток: {reason}")
    job["streak"] += 1
    if job["streak"] >= MAX_FAILED_DAYS:
        raise _Stop(f"{MAX_FAILED_DAYS} дней подряд не собрались, стоп этапа")


def _on_graph_error(job, queue, since, until, li, rc, e):
    code = e.code
    if code == TOO_OLD_CODE:
        if until > since:
            _split_into(queue, since, until)
            return
        log.warning("insights %s: Meta отдаёт данные не старше этого дня, старые дни отброшены", since)
        queue.clear()
        job["wanted_since"] = since + timedelta(days=1)
        return
    if code in CHUNK_RATE_CODES:
        _, regain = usage_stats(getattr(e, "headers", None) or {})
        pause = max(regain, RATE_PAUSE)
        if (pause > MAX_RATE_WAIT or rc >= MAX_RATE_RETRIES
                or time.monotonic() - job["t0"] + pause > INSIGHTS_BUDGET):
            raise _Stop(f"{RATE_MSG} ({since}..{until}, код {code})")
        wait(pause, f"лимит Meta, код {code}, insights {since}..{until}")
        queue.appendleft((since, until, li, rc + 1))
        return
    if code in TEMP_CODES or code is None:
        _on_temp(job, queue, since, until, li, f"{code}: {e}")
        return
    raise _Stop(f"{since}..{until}: {e}")


def _commit_piece(job, since, until, rows):
    today = job["today"]
    groups = {}
    for r in rows:
        groups.setdefault(r.get("date_start") or "", []).append(r)
    d = since
    while d <= until:
        payload = {"fetched": today.isoformat(), "rows": groups.get(d.isoformat(), [])}
        atomic_write_text(_day_path(job["days_dir"], d), json.dumps(payload, ensure_ascii=False))
        job["fetched_map"][d] = today
        d += timedelta(days=1)
    job["fetched"] += len(rows)
    job["streak"] = 0
    if until >= job["recent_start"]:
        _save_chunked(job)
    else:
        job["old_ok"] += 1
        if job["old_ok"] % 10 == 0:
            _save_chunked(job)


def _run_queue(job):
    run, queue = job["run"], job["queue"]
    while queue:
        if time.monotonic() - job["t0"] >= INSIGHTS_BUDGET:
            raise _Stop(BUDGET_MSG)
        since, until, li, rc = queue.popleft()
        try:
            rows, after = _fetch_piece(run, since, until, PAGE_LIMITS[li], job["t0"])
        except GraphError as e:
            _on_graph_error(job, queue, since, until, li, rc, e)
            continue
        except (OSError, http.client.HTTPException) as e:
            _on_temp(job, queue, since, until, li, f"{type(e).__name__}: {e}")
            continue
        _commit_piece(job, since, until, rows)
        if after:
            raise _Stop(after)


def _coverage(job):
    today = job["today"]
    since = job["wanted_since"]
    wanted = _days_between(since, today) if since <= today else []
    fm = job["fetched_map"]
    missing = [d for d in wanted if not day_done(d, fm.get(d), today)]
    return {
        "wanted_since": since.isoformat(),
        "wanted_until": today.isoformat(),
        "days_total": len(wanted),
        "days_have": len(wanted) - len(missing),
        "missing": _ranges(missing),
        "complete": not missing,
    }


def _save_chunked(job):
    """CSV ad_daily.csv = строки старого CSV за дни без файла + строки всех файлов дней; coverage.json."""
    run, days_dir, csv_path = job["run"], job["days_dir"], job["csv_path"]
    have, new_rows = set(), []
    for name in sorted(os.listdir(days_dir)):
        m = DAY_FILE_RE.match(name)
        if not m:
            continue
        r = _read_day(os.path.join(days_dir, name))
        if r is None:
            continue
        have.add(m.group(1))
        new_rows.extend(r["rows"])
    old_exists = os.path.exists(csv_path)
    if old_exists or have:
        kept = []
        if old_exists:
            kept = [r for r in read_csv_rows(csv_path) if (r.get("date_start") or "") not in have]
        rows = merge_rows([], kept + new_rows, "")
        write_csv(csv_path, csv_header(rows), rows)
        run.stats["insight_rows"] = len(rows)
    atomic_write_text(os.path.join(job["base"], "coverage.json"),
                      json.dumps(_coverage(job), ensure_ascii=False, indent=1))


def collect_insights_chunked(run, today):
    base = os.path.join(run.meta_dir, "insights")
    days_dir = os.path.join(base, "days")
    os.makedirs(days_dir, exist_ok=True)
    t0 = time.monotonic()
    floor = history_floor(today)
    try:
        created = date.fromisoformat(fetch_created_date(run))
    except Exception as e:
        if not isinstance(e, ValueError):
            run.err("insights", f"дата создания кабинета: {type(e).__name__}: {e}; беру {floor}")
        created = floor
    start = max(floor, created)
    wanted = _days_between(start, today) if start <= today else []
    fetched_map = {}
    for d in wanted:
        r = _read_day(_day_path(days_dir, d))
        fetched_map[d] = r["fetched"] if r else None
    needed = [d for d in wanted if not day_done(d, fetched_map.get(d), today)]
    recent_start = today - timedelta(days=FIRST_DAYS - 1)
    recent = [d for d in needed if d >= recent_start]
    older = [d for d in needed if d < recent_start]
    pieces = build_pieces(recent) + build_pieces(older)
    job = {
        "run": run, "base": base, "days_dir": days_dir, "csv_path": os.path.join(base, "ad_daily.csv"),
        "today": today, "t0": t0, "recent_start": recent_start, "wanted_since": start,
        "fetched_map": fetched_map, "queue": deque((date.fromisoformat(s), date.fromisoformat(u), 0, 0)
                                                    for s, u in pieces),
        "fetched": 0, "streak": 0, "old_ok": 0,
    }
    try:
        _run_queue(job)
    except _Stop as e:
        run.err("insights", str(e))
    finally:
        _save_chunked(job)
        run.stats["insight_fetched"] = job["fetched"]
    cov = _coverage(job)
    if not cov["complete"]:
        run.err("insights", f"частично: {cov['days_total'] - cov['days_have']} дней не собрано, "
                            "продолжит следующий запуск")
        if "insights" not in run.unfinished:
            run.unfinished.append("insights")


class ImageTooLarge(Exception):
    pass


def download_image(url, dest):
    tmp = dest + ".tmp"
    total = 0
    try:
        check_deadline()
        req = urllib.request.Request(url)
        with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as resp, open(tmp, "wb") as f:
            while True:
                check_deadline()
                chunk = resp.read(64 * 1024)
                if not chunk:
                    break
                total += len(chunk)
                if total > MAX_IMAGE_BYTES:
                    raise ImageTooLarge(f"больше {MAX_IMAGE_BYTES} байт")
                f.write(chunk)
        os.replace(tmp, dest)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


def collect_creatives(run, ads):
    d = os.path.join(run.meta_dir, "creatives")
    os.makedirs(d, exist_ok=True)
    saved = 0
    for ad in ads:
        cr = ad.get("creative") or {}
        url = cr.get("image_url") or cr.get("thumbnail_url")
        if not url or not ad.get("id"):
            continue
        dest = os.path.join(d, f"{safe_id(ad['id'])}.jpg")
        if os.path.exists(dest):
            continue
        try:
            download_image(url, dest)
            saved += 1
        except Exception as e:
            run.err("creatives", f"ad {ad.get('id')}: {type(e).__name__}: {e}")
    run.stats["creatives_new"] = saved


def walk_messages(conv_id, fields, page_token, cutoff):
    """Сообщения диалога: новые→старые, до конца или до первого сообщения старше cutoff."""
    msgs = []
    params = {"fields": fields, "limit": MSG_LIMIT}
    for page in iter_pages(f"{conv_id}/messages", params, page_token):
        old = False
        for m in page.get("data") or []:
            if not is_recent(m.get("created_time"), cutoff):
                old = True
                break
            msgs.append(m)
        if old:
            break
    return msgs


def fetch_messages(run, conv_id, page_token, cutoff):
    """С attachments; если ошибка, повтор без attachments."""
    try:
        return walk_messages(conv_id, MSG_FIELDS, page_token, cutoff)
    except Exception as e:
        log.warning("[%s] сообщения %s с attachments не получены (%s: %s), повтор без attachments",
                    run.name, conv_id, type(e).__name__, scrub(str(e), run.token))
        return walk_messages(conv_id, MSG_FIELDS_NO_ATTACHMENTS, page_token, cutoff)


def participant_name(conv, own_ids):
    for p in (conv.get("participants") or {}).get("data") or []:
        if str(p.get("id")) not in own_ids:
            return p.get("name") or ""
    return ""


def save_conversation(run, conv, platform, own_ids, page_token, cutoff, out_dir):
    msgs = fetch_messages(run, conv["id"], page_token, cutoff)
    msgs.sort(key=lambda m: m.get("created_time") or "")
    lines = []
    for m in msgs:
        rec = {
            "id": m.get("id"),
            "created_time": m.get("created_time"),
            "from": m.get("from"),
            "message": mask_secrets(m.get("message") or ""),
            "attachments": m.get("attachments"),
        }
        lines.append(mask_token_in_url(json.dumps(rec, ensure_ascii=False)) + "\n")
    atomic_write_text(os.path.join(out_dir, safe_id(conv["id"]) + ".jsonl"), "".join(lines))
    dates = [m["created_time"][:10] for m in msgs if m.get("created_time")]
    return {
        "conversation_id": conv.get("id"),
        "platform": platform,
        "participant_name": participant_name(conv, own_ids),
        "first_date": min(dates) if dates else "",
        "last_date": max(dates) if dates else "",
        "messages_count": len(msgs),
    }


def collect_conversations(run, page, now):
    cutoff = now - timedelta(days=CONV_DAYS)
    page_id = str(page["id"])
    page_token = page["access_token"]
    ig = page.get("instagram_business_account") or {}
    own_ids = {str(x) for x in (page_id, ig.get("id")) if x}
    base = os.path.join(run.meta_dir, "conversations")
    index_rows = []
    for platform in CONV_PLATFORMS:
        out_dir = os.path.join(base, platform)
        os.makedirs(out_dir, exist_ok=True)
        count = 0
        listed = 0
        pages_n = 0
        params = {"platform": platform, "fields": CONV_LIST_FIELDS, "limit": CONV_LIST_LIMIT}
        try:
            stop = False
            for page_data in iter_pages(f"{page_id}/conversations", params, page_token):
                pages_n += 1
                for conv in page_data.get("data") or []:
                    listed += 1
                    # Список идёт от новых к старым: первый диалог старше порога завершает обход.
                    if not is_recent(conv.get("updated_time"), cutoff):
                        stop = True
                        break
                    try:
                        row = save_conversation(run, conv, platform, own_ids, page_token, cutoff, out_dir)
                    except Exception as e:
                        run.err(f"conversations/{platform}", f"{conv.get('id')}: {type(e).__name__}: {e}")
                        continue
                    index_rows.append(row)
                    count += 1
                if stop:
                    break
        except Exception as e:
            run.err(f"conversations/{platform}", f"{type(e).__name__}: {e}")
        run.stats["conv_" + platform] = count
        log.info("[%s] conversations/%s: страниц списка=%d, диалогов всего=%d, принято=%d",
                 run.name, platform, pages_n, listed, count)
    os.makedirs(base, exist_ok=True)
    write_csv(os.path.join(base, "index.csv"), CONV_INDEX_COLUMNS, index_rows)


def run_client(run, today, now):
    os.makedirs(run.meta_dir, exist_ok=True)
    page = None
    if not run.observe_only:
        page = _stage(run, "pages", load_page, run)
    if run.chunked:
        # большой кабинет: сначала insights, чтобы структура не съела лимит
        _stage(run, "insights", collect_insights, run, today)
        structure = _stage(run, "structure", collect_structure, run) or {}
    else:
        structure = _stage(run, "structure", collect_structure, run) or {}
        _stage(run, "insights", collect_insights, run, today)
    _stage(run, "creatives", collect_creatives, run, structure.get("ads") or [])
    if page is not None:
        _stage(run, "conversations", collect_conversations, run, page, now)
    _stage(run, "activities", collect_activities, run)
    if run.name == TOKEN_ALERT_CLIENT and not run.token_expired:
        write_token_status(None)
    _stage(run, "chmod", chmod_tree, run.meta_dir)


# ---------- служебные и вход ----------

def setup_logging():
    log.setLevel(logging.INFO)
    if not log.handlers:
        fmt = logging.Formatter("%(asctime)s %(levelname)s %(message)s")
        try:
            fh = logging.FileHandler(LOG_FILE, encoding="utf-8")
            fh.setFormatter(fmt)
            log.addHandler(fh)
        except OSError:
            pass
        sh = logging.StreamHandler(sys.stdout)
        sh.setFormatter(fmt)
        log.addHandler(sh)


def load_token(path, cache):
    """Токен из файла (одна строка), кэш по пути. Ошибка чтения или пустой файл — исключение."""
    if path not in cache:
        with open(path, encoding="utf-8") as f:
            value = f.read().strip()
        if not value:
            raise ValueError("токен пуст")
        cache[path] = value
    return cache[path]


def parse_args(argv=None):
    ap = argparse.ArgumentParser(description="Сбор данных Meta")
    ap.add_argument("--only", default=None,
                    help="только указанные клиенты через запятую (имена из CLIENTS)")
    return ap.parse_args(argv)


class ConfigError(Exception):
    """config.json нет, не читается или неверный."""


def load_config(path):
    """Читает config.json: {"token_alert_client": "<имя>", "clients": {<имя>: {act, handle, ...}}}.
    Возвращает (clients, token_alert_client). Ошибка - ConfigError."""
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except OSError as e:
        raise ConfigError(f"конфиг не прочитан ({path}): {e.strerror}")
    except ValueError as e:
        raise ConfigError(f"конфиг не JSON ({path}): {e}")
    if not isinstance(data, dict):
        raise ConfigError(f"конфиг: корень должен быть объектом ({path})")
    clients = data.get("clients")
    alert = data.get("token_alert_client")
    if not isinstance(clients, dict) or not clients:
        raise ConfigError(f"конфиг: нет непустого объекта clients ({path})")
    for name, cfg in clients.items():
        if not isinstance(cfg, dict) or not isinstance(cfg.get("act"), str):
            raise ConfigError(f"конфиг: у клиента {name} нет act ({path})")
    if not isinstance(alert, str) or not alert:
        raise ConfigError(f"конфиг: нет token_alert_client ({path})")
    return clients, alert


def apply_config(clients, alert):
    """Кладёт клиентов в CLIENTS (на месте, чтобы старые ссылки видели их), STATUS_TAG из alert-клиента."""
    global TOKEN_ALERT_CLIENT, STATUS_TAG
    CLIENTS.clear()
    CLIENTS.update(clients)
    TOKEN_ALERT_CLIENT = alert
    STATUS_TAG = f"{alert} meta:"


def select_clients(only):
    """None - все клиенты из CLIENTS. Неизвестное имя - ValueError."""
    if only is None:
        return dict(CLIENTS)
    names = [n.strip() for n in only.split(",")]
    unknown = [n for n in names if n not in CLIENTS]
    if unknown:
        raise ValueError("неизвестные клиенты: " + ", ".join(unknown))
    return {n: CLIENTS[n] for n in names}


def main(argv=None):
    args = parse_args(argv)
    try:
        cfg_clients, cfg_alert = load_config(CONFIG_FILE)
    except ConfigError as e:
        sys.stderr.write(f"{e}\n")
        return 2
    apply_config(cfg_clients, cfg_alert)
    try:
        clients = select_clients(args.only)
    except ValueError as e:
        sys.stderr.write(f"{e}\n")
        return 2
    os.umask(0o022)
    setup_logging()
    token_cache = {}
    try:
        token = load_token(TOKEN_FILE, token_cache)
    except OSError as e:
        log.error("токен не прочитан: %s", e.strerror)
        return 1
    except ValueError as e:
        log.error("%s", e)
        return 1
    register_secret(token)

    today = date.today()
    now = datetime.now(timezone.utc)
    collected = 0
    lines = []
    unfinished_all = []
    items = list(clients.items())
    total = time.monotonic() + TOTAL_BUDGET
    try:
        for i, (name, cfg) in enumerate(items):
            # клиенту — равная доля оставшегося времени (с учётом ещё не начатых клиентов)
            t = time.monotonic()
            client_deadline = t + (total - t) / (len(items) - i)
            set_deadline(client_deadline)
            path = cfg.get("token_file", TOKEN_FILE)
            try:
                client_token = load_token(path, token_cache)
            except (OSError, ValueError) as e:
                run = ClientRun(name, cfg, None)
                run.err("token", f"токен не прочитан ({path}): {type(e).__name__}: {e}")
                lines.append(f"{name}: токен не прочитан, ошибок={run.errors}")
                continue
            register_secret(client_token)
            acts = cfg.get("acts") or [None]
            for idx, act in enumerate(acts):
                if idx:
                    # пауза списывается с бюджета клиента; не влезла — пропускаем
                    set_deadline(client_deadline)
                    try:
                        wait(MAIN_ACT_PAUSE, f"пауза между кабинетами {name}")
                    except OutOfTime:
                        pass
                # кабинету — равная доля остатка клиента
                t = time.monotonic()
                set_deadline(t + (client_deadline - t) / (len(acts) - idx))
                run = ClientRun(name, cfg, client_token, act=act)
                label = f"{name}/{act}" if act else name
                try:
                    run_client(run, today, now)
                except Exception as e:
                    run.err("client", f"{type(e).__name__}: {e}")
                if run.unfinished:
                    unfinished_all.append(f"{label} ({', '.join(run.unfinished)})")
                collected += sum(run.stats.get(k, 0) for k in COUNT_KEYS)
                stats = ", ".join(f"{k}={v}" for k, v in run.stats.items())
                lines.append(f"{label}: {stats}, ошибок={run.errors}")
    finally:
        set_deadline(None)
    if unfinished_all:
        summary = "; ".join(unfinished_all)
        log.warning("не досбрано: %s", summary)
        write_run_status(f"не досбрано: {summary}")
    else:
        write_run_status(None)
    log.info("СВОДКА:\n%s\nитого новых элементов: %d", "\n".join(lines), collected)
    if collected == 0:
        return 1
    return EXIT_PARTIAL if unfinished_all else 0


if __name__ == "__main__":
    sys.exit(main())
