"""Очередь заявок для агентов: заявка в папке -> manual plan или manual check -> результат.

Агент кладёт <id>.json в requests_dir. Команда `queue --once` (другой пользователь) забирает
заявку, делает manual plan (запись manual_plan с accepted_by="queue", это НЕ приёмка) или
manual check (только GET) и пишет <id>.md и <id>.json в results_dir.
Этот модуль читает Meta только через ReadGraph (GET), без записи и без apply/rollback.
"""

import fcntl
import hashlib
import json
import os
import re
import stat

from metaexec import aqueue as AQUEUE
from metaexec import manual as MN
from metaexec import names as N
from metaexec import proposal as P
from metaexec.config import access_expired
from metaexec.errors import Refusal
from metaexec.graph import GraphError, ReadGraph, read_token
from metaexec.journal import Journal

REQUEST_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}\.json$")
SEEN_NAME = "queue.seen"
LOCK_NAME = "queue.lock"
SEEN_STATES = ("started", "done", "retry", "unsent")
PENDING_NAME = "queue.pending"
RESULT_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}(?:-povtor-[0-9a-f]{8})?$")
MAX_REQUEST = 65536
MAX_RESULT = 200 * 1024
MAX_LINE = 500
PLAN_KEYS = frozenset({"id", "kind", "proposal"})
CHECK_KEYS = frozenset({"id", "kind", "client", "plan_id"})
CANCEL_KEYS = frozenset({"id", "kind", "client", "plan_id", "reason"})
MAX_REASON = 500
SAVED_LINE = "ответ {} не записан в results, сохранён в queue.pending; запуск остановлен, следующие заявки не начаты"
LOST_LINE = "ответ {} не записан в results и не сохранён; запуск остановлен, следующие заявки не начаты"
RECOVER_STUCK = "в queue.pending нет готового ответа для {}: запуск остановлен, проверьте папку вручную"

FIRST_LINE = ("ВНИМАНИЕ: до отправки человеку инструкцию должен принять Тимлид в Paperclip "
              "(задача {}). Запись из очереди приёмкой не является.")
SENT_RU = "После этого сообщите агенту: он пришлёт заявку check с plan_id {}"
SENT_UK = "Після цього повідомте агенту: він пришле заявку check з plan_id {}"
RU_OLD = re.compile(r"^После этого выполните: manual check \S+$")
UK_OLD = re.compile(r"^Після цього виконайте: manual check \S+$")

ST_RECORDED = "ЗАПИСАНО В ЖУРНАЛ"
ST_MATCH, ST_WAIT, ST_REVIEW = "СОВПАЛО", "ЕЩЁ НЕ СДЕЛАНО", "РАЗБОР"
ST_CLOSED, ST_BACK = "ЗАКРЫТО", "ВОЗВРАЩЕНО"
ST_REFUSED, ST_INTERRUPTED = "ОТКАЗ", "ПРЕРВАНО"
RANK = {ST_MATCH: 1, ST_CLOSED: 2, ST_BACK: 3, ST_WAIT: 4, ST_REVIEW: 5}
NO_PLAN = MN.NO_PLAN
INTERRUPTED_LINE = "прервано, проверьте вручную, пришлите заявку с новым id"
POVTOR_LINE = "повтор id с другим содержимым: старый результат не перезаписан, нужен новый id"

_URL_RE = re.compile(r"https?://\S+")
_ACCESS_RE = re.compile(r"access_token=\S*")
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+")
_PHONE_RE = re.compile(r"\+[0-9][0-9 ()-]{5,}[0-9]")
_FENCE_RE = re.compile(r"`{3,}|\"{3}")


class _Later(Exception):
    """Лимит Meta или бюджет запросов: запуск останавливается, заявка не помечается готовой."""


class _Exhausted(Exception):
    """Исчерпан бюджет HTTP-запросов за запуск."""


class _Bad(Exception):
    """Файл заявки не принимается: симлинк, FIFO, папка, хардлинк, размер."""


class _Stop(Exception):
    """Ответ не записан на диск: запуск останавливается, код выхода 2."""


def clean(text, secrets=()):
    """Всё, что уходит в результат: без управляющих и невидимых символов, ссылок, токенов,
    email и телефонов; строка не длиннее MAX_LINE; тройные кавычки и ``` обезврежены."""
    s = "" if text is None else str(text)
    for sec in secrets:
        if sec:
            s = s.replace(sec, "***")
    s = s.replace("\r", " ").replace("\n", " ").replace("\t", " ")
    s = "".join("" if N.bad_chars(ch) else ch for ch in s)
    s = _URL_RE.sub("<url>", s)
    s = _ACCESS_RE.sub("access_token=***", s)
    s = _EMAIL_RE.sub("<email>", s)
    s = _PHONE_RE.sub("<phone>", s)
    s = _FENCE_RE.sub("'''", s)
    if len(s) > MAX_LINE:
        s = s[:MAX_LINE - 3] + "..."
    return s


def _cap(lines):
    """Строки результата не больше трети лимита: и .md, и .json (с экранированием) уложатся в 200 КБ."""
    out, total = [], 0
    for ln in lines:
        size = len(ln.encode("utf-8")) + 1
        if total + size > MAX_RESULT // 3:
            out.append("[обрезано: результат больше лимита]")
            break
        out.append(ln)
        total += size
    return out


def _instr_fix(line, pid):
    """Строка инструкции человеку -> указание агенту прислать check с plan_id."""
    if RU_OLD.match(line):
        return SENT_RU.format(pid)
    if UK_OLD.match(line):
        return SENT_UK.format(pid)
    return line


def _action_status(state, code):
    if state == MN.WAIT:
        return ST_WAIT
    if state == MN.REVIEW:
        return ST_REVIEW
    if state == MN.MATCH:
        return ST_MATCH if code == 0 else ST_REVIEW
    if state == MN.CLOSED:
        return ST_CLOSED
    if state == MN.BACK:
        return ST_BACK if code == 0 else ST_REVIEW
    return ST_REVIEW


def _queue_approve(prop, sha, now):
    """Приёмка для очереди: только метка в журнале. Приёмкой не является (см. FIRST_LINE)."""
    return "queue"


# ---------- чтение и схема заявки ----------

def _no_dup(pairs):
    out = {}
    for key, val in pairs:
        if key in out:
            raise Refusal("заявка: повторяющийся ключ «{}»".format(key))
        out[key] = val
    return out


def _parse(raw):
    try:
        text = raw.decode("utf-8")
        return json.loads(text, object_pairs_hook=_no_dup)
    except Refusal:
        raise
    except (ValueError, RecursionError):
        raise Refusal("заявка: не JSON в UTF-8") from None


def _schema(obj, stem):
    if not isinstance(obj, dict):
        raise Refusal("заявка: ожидался объект JSON")
    kind = obj.get("kind")
    if kind not in ("plan", "check", "cancel"):
        if isinstance(kind, str):
            raise Refusal("вид «{}» не принимается: очередь берёт только plan, check и cancel; "
                          "apply, rollback, resolve, create, close, back делает человек".format(kind))
        raise Refusal("заявка: нет поля kind (plan, check или cancel)")
    want = {"plan": PLAN_KEYS, "check": CHECK_KEYS, "cancel": CANCEL_KEYS}[kind]
    extra = set(obj) - want
    if extra:
        raise Refusal("заявка {}: лишние ключи: {}".format(kind, ", ".join(sorted(extra))))
    missing = want - set(obj)
    if missing:
        raise Refusal("заявка {}: отсутствуют ключи: {}".format(kind, ", ".join(sorted(missing))))
    if obj["id"] != stem:
        raise Refusal("id должен равняться имени файла без .json")
    if kind == "plan":
        if not isinstance(obj["proposal"], dict):
            raise Refusal("proposal: ожидался объект")
    elif kind == "check":
        if not isinstance(obj["client"], str) or not isinstance(obj["plan_id"], str) \
                or not obj["plan_id"]:
            raise Refusal("check: client и plan_id — непустые строки")
    else:
        if not isinstance(obj["client"], str) or not isinstance(obj["plan_id"], str) \
                or not obj["plan_id"]:
            raise Refusal("cancel: client и plan_id — непустые строки")
        reason = obj["reason"]
        if not isinstance(reason, str) or not reason.strip() or len(reason.strip()) > MAX_REASON:
            raise Refusal("cancel: reason — непустая строка не длиннее {} символов".format(MAX_REASON))
        if N.bad_chars(reason.strip()):
            raise Refusal("cancel: в reason запрещённые символы")


def _meta_of(obj):
    """Вид заявки и поля для шапки результата. Из не разобранного файла — пусто."""
    if not isinstance(obj, dict):
        return {"kind": None}
    kind = obj.get("kind")
    if kind == "plan":
        prop = obj.get("proposal") if isinstance(obj.get("proposal"), dict) else {}
        return {"kind": "plan", "issue": prop.get("issue"), "pid": prop.get("id")}
    if kind in ("check", "cancel"):
        return {"kind": kind, "plan_id": obj.get("plan_id"), "client": obj.get("client")}
    return {"kind": None}


def _read_request(dfd, name):
    try:
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=dfd)
    except OSError:
        raise _Bad("файл заявки не открыт (симлинк или недоступен)") from None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise _Bad("файл заявки не обычный (папка, FIFO или устройство)")
        if st.st_nlink != 1:
            raise _Bad("хардлинк на файл заявки запрещён")
        if st.st_size > MAX_REQUEST:
            raise _Bad("заявка больше 64 КБ")
        chunks, total = [], 0
        while total <= MAX_REQUEST:
            chunk = os.read(fd, MAX_REQUEST + 1 - total)
            if not chunk:
                break
            chunks.append(chunk)
            total += len(chunk)
        if total > MAX_REQUEST:
            raise _Bad("заявка больше 64 КБ")
        return b"".join(chunks)
    finally:
        os.close(fd)


# ---------- журнал очереди: queue.seen ----------

def _seen_line(raw):
    """(id, sha, state) из строки auto.seen или None, если строка битая."""
    try:
        rec = json.loads(raw.decode("utf-8"))
    except ValueError:
        return None
    if not (isinstance(rec, dict) and set(rec) == {"id", "sha", "state"}
            and isinstance(rec["id"], str) and isinstance(rec["sha"], str)
            and rec["state"] in SEEN_STATES):
        return None
    return rec["id"], rec["sha"], rec["state"]


def _read_seen(path):
    try:
        with open(path, "rb") as f:
            data = f.read()
    except FileNotFoundError:
        return {}
    states = {}
    for n, raw in enumerate(data.split(b"\n"), 1):
        if not raw:
            continue
        rec = _seen_line(raw)
        if rec is None:
            raise Refusal("{} повреждён: строка {}".format(os.path.basename(path), n))
        states[(rec[0], rec[1])] = rec[2]
    return states


def read_seen_lenient(path):
    """auto.seen без падения: (states по валидным строкам, bad). bad — текст отказа о битой строке или None.
    Ошибка чтения файла (не битая строка) — наверх, как раньше."""
    try:
        return _read_seen(path), None
    except Refusal as e:
        states = {}
        with open(path, "rb") as f:
            data = f.read()
        for raw in data.split(b"\n"):
            rec = _seen_line(raw) if raw else None
            if rec is not None:
                states[(rec[0], rec[1])] = rec[2]
        return states, str(e)


def _append_seen(path, rid, sha, state):
    data = (json.dumps({"id": rid, "sha": sha, "state": state}, ensure_ascii=False)
            + "\n").encode("utf-8")
    created = not os.path.exists(path)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    try:
        while data:
            data = data[os.write(fd, data):]
        os.fsync(fd)
    finally:
        os.close(fd)
    if created:
        AQUEUE.fsync_dir(os.path.dirname(path) or ".")


# ---------- результат ----------

def _atomic_write(path, data):
    d, base = os.path.split(path)
    tmp = os.path.join(d, ".{}.tmp-{}".format(base, os.urandom(6).hex()))
    fd = os.open(tmp, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o640)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _write_pair(results_dir, name, md, js):
    _atomic_write(os.path.join(results_dir, name + ".json"), js.encode("utf-8"))
    _atomic_write(os.path.join(results_dir, name + ".md"), md.encode("utf-8"))


def _has_result(results_dir, stem):
    return (os.path.exists(os.path.join(results_dir, stem + ".md"))
            or os.path.exists(os.path.join(results_dir, stem + ".json")))


# ---------- Graph только для чтения, бюджет запросов ----------

class _Budget:
    def __init__(self, limit):
        self.limit = limit
        self.used = 0
        self.graphs = []

    def limit_hit(self):
        return any(g.limit_hit for g in self.graphs)


class CountingGraph(ReadGraph):
    """Только GET; без повторов (max_retries=0); каждый HTTP-запрос (и страница) считается."""

    def __init__(self, token, version, budget, opener=None):
        super().__init__(token, version=version, opener=opener, max_retries=0)
        self._budget = budget
        budget.graphs.append(self)

    def _call(self, url):
        if self._budget.used >= self._budget.limit:
            raise _Exhausted()
        self._budget.used += 1
        return super()._call(url)


class _Run:
    """Обработка заявок одного запуска: клиенты только из config, объекты проверяет manual."""

    def __init__(self, cfg, token_file, opener, now, budget, out):
        self.cfg = cfg
        self.token_file = token_file
        self.opener = opener
        self.now = now
        self.budget = budget
        self.out = out
        self.secrets = []
        self.partial = []
        self.journal = Journal(cfg["data_dir"])

    def clean(self, text):
        return clean(text, self.secrets)

    def client(self, key):
        clients = self.cfg["clients"]
        if not isinstance(key, str) or key not in clients:
            raise Refusal("клиент не найден в config")
        return clients[key]

    def _token(self, client):
        if client.get("type") == "one_off":
            path = client["token_file"]
        else:
            if not self.token_file:
                raise Refusal("нужен --token-file")
            path = self.token_file
        tok = read_token(path)
        if tok not in self.secrets:
            self.secrets.append(tok)
        return tok

    def _factory(self, client):
        def make(allow_post):
            if allow_post:
                raise Refusal("очередь не пишет в Meta")
            return CountingGraph(self._token(client), version=self.cfg["api_version"],
                                 budget=self.budget, opener=self.opener)
        return make

    def _plan(self, obj):
        prop = obj["proposal"]
        P.validate_proposal(prop)
        psha = P._hash(prop)
        client = self.client(prop["client"])
        if client["mode"] != "full":
            raise Refusal("клиент «{}»: только наблюдаем, планы правок не принимаются".format(prop["client"]))
        if access_expired(prop["client"], client, self.now):
            raise Refusal("клиент «{}»: доступ по разовому заказу закончился {}, чтение из Meta "
                          "запрещено".format(prop["client"], client["access_until"]))
        MN.plan(prop, psha, self.cfg, self.journal, self._factory(client), self.now,
                out=self.partial.append, record=True, approve=_queue_approve, hash_given=psha)
        return {"status": ST_RECORDED, "lines": self.partial, "actions": []}

    def _check(self, obj):
        key, pid = obj["client"], obj["plan_id"]
        client = self.client(key)
        recs = [r for r in self.journal.records()
                if r.get("event") == "manual_plan" and r.get("proposal") == pid]
        if not recs or any(r.get("client") != key for r in recs):
            raise Refusal(NO_PLAN)
        if access_expired(key, client, self.now):
            raise Refusal("клиент «{}»: доступ по разовому заказу закончился {}, чтение из Meta "
                          "запрещено".format(key, client["access_until"]))
        factory = self._factory(client)
        actions = []
        for rec in recs:
            aid = rec["action_id"]
            code = MN.check(aid, self.cfg, self.journal, factory, self.now,
                            out=self.partial.append)
            rs = [r for r in self.journal.records()
                  if r.get("action_id") == aid and r.get("event") in MN.EVENTS]
            actions.append((aid, _action_status(MN._state(rs), code)))
        status = max((s for _, s in actions), key=RANK.get)
        return {"status": status, "lines": self.partial, "actions": actions}

    def run_cancel(self, obj):
        """Отмена плана из очереди: только журнал, Meta и токен не трогаются."""
        self.partial = []
        try:
            ids = MN.cancel_queue_plan(self.journal, self.now, obj["plan_id"], obj["client"],
                                       obj["reason"].strip(), out=self.partial.append)
        except Refusal as e:
            return {"status": ST_REFUSED, "lines": self.partial + [str(e)], "actions": []}
        return {"status": ST_CLOSED, "lines": self.partial, "actions": [(a, ST_CLOSED) for a in ids]}

    def run_request(self, obj):
        """Возвращает {status, lines, actions}. Бросает _Later, если лимит Meta или бюджет."""
        self.partial = []
        start = self.budget.used
        res, err, exhausted = None, None, False
        try:
            res = self._plan(obj) if obj["kind"] == "plan" else self._check(obj)
        except _Exhausted:
            exhausted = True
        except Refusal as e:
            err = str(e)
        except GraphError as e:
            err = e.message
        except Exception as e:
            err = "внутренняя ошибка: {}".format(type(e).__name__)
        if self.budget.limit_hit():
            raise _Later()
        if exhausted:
            if start > 0:
                raise _Later()
            err = "запрос не уместился в лимит HTTP-запросов за запуск"
        if res is None:
            return {"status": ST_REFUSED, "lines": self.partial + [err], "actions": []}
        return res

    def render(self, stem, meta, res):
        """Возвращает (md, json) текст результата. Всё через clean()."""
        status = res["status"]
        lines = [self.clean(x) for x in res["lines"]]
        if meta["kind"] == "plan":
            pid = meta["pid"]
            if isinstance(pid, str):
                lines = [_instr_fix(x, self.clean(pid)) for x in lines]
            issue = meta["issue"] if isinstance(meta["issue"], str) else "не указана"
            first = FIRST_LINE.format(self.clean(issue))
            head = [first, "заявка plan: " + self.clean(stem), "статус: " + status]
            lines = _cap(lines)
            data = {"id": stem, "kind": "plan", "status": status, "first_line": first,
                    "lines": lines}
        elif meta["kind"] in ("check", "cancel"):
            kind = meta["kind"]
            plan_id = meta["plan_id"] if isinstance(meta["plan_id"], str) else ""
            client = meta["client"] if isinstance(meta["client"], str) else ""
            acts = [(self.clean(a), s) for a, s in res["actions"]]
            head = ["заявка {}: ".format(kind) + self.clean(stem), "plan_id: " + self.clean(plan_id),
                    "клиент: " + self.clean(client), "статус: " + status]
            head += ["  {}: {}".format(a, s) for a, s in acts]
            lines = _cap(lines)
            data = {"id": stem, "kind": kind, "status": status,
                    "plan_id": self.clean(plan_id), "client": self.clean(client),
                    "actions": [{"action_id": a, "status": s} for a, s in acts],
                    "lines": lines}
        else:
            head = ["заявка: " + self.clean(stem), "статус: " + status]
            lines = _cap(lines)
            data = {"id": stem, "kind": "неизвестен", "status": status, "lines": lines}
        md = "\n".join(head) + "\n\n```\n" + "\n".join(lines) + "\n```\n"
        js = json.dumps(data, ensure_ascii=False, indent=1) + "\n"
        return md, js


def _keep_pending(pdir, seen_path, stem, sha, name, md, js):
    """Атомарно кладёт готовый ответ в queue.pending и помечает заявку unsent. True, если вышло."""
    try:
        os.makedirs(pdir, mode=0o700, exist_ok=True)
        _atomic_write(os.path.join(pdir, name + ".json"), js.encode("utf-8"))
        _atomic_write(os.path.join(pdir, name + ".md"), md.encode("utf-8"))
        _append_seen(seen_path, stem, sha, "unsent")
    except OSError:
        return False
    return True


def _publish(run, results_dir, seen_path, stem, sha, name, md, js):
    """Пишет пару в results. Ошибка записи: ответ в queue.pending (если есть sha), запуск — _Stop."""
    try:
        _write_pair(results_dir, name, md, js)
    except OSError:
        kept = sha is not None and _keep_pending(os.path.join(run.cfg["data_dir"], PENDING_NAME),
                                                 seen_path, stem, sha, name, md, js)
        run.out((SAVED_LINE if kept else LOST_LINE).format(name))
        raise _Stop() from None


def _finish(run, results_dir, seen_path, stem, sha, meta, res, name=None):
    md, js = run.render(stem, meta, res)
    _publish(run, results_dir, seen_path, stem, sha, name or stem, md, js)
    _append_seen(seen_path, stem, sha, "done")


def _recover(cfg, results_dir, seen_path, states, out):
    """Дописывает в results ответы из прошлого запуска (без Meta, без повторной обработки).
    Не вышло — _Stop. Имена берутся только из файлов queue.pending с белым списком."""
    unsent = [k for k, v in states.items() if v == "unsent"]
    if not unsent:
        return
    pdir = os.path.join(cfg["data_dir"], PENDING_NAME)
    try:
        names = os.listdir(pdir)
    except FileNotFoundError:
        names = []
    have = {}
    for fn in names:
        base, dot, ext = fn.rpartition(".")
        if dot and ext in ("md", "json") and RESULT_NAME_RE.fullmatch(base):
            have.setdefault(base, set()).add(ext)
    for rid, sha in unsent:
        cands = [rid, "{}-povtor-{}".format(rid, sha[:8])]
        name = next((c for c in cands if have.get(c) == {"md", "json"}), None)
        if name is None:
            out(RECOVER_STUCK.format(rid))
            raise _Stop()
        try:
            with open(os.path.join(pdir, name + ".md"), "rb") as f:
                md = f.read().decode("utf-8")
            with open(os.path.join(pdir, name + ".json"), "rb") as f:
                js = f.read().decode("utf-8")
            _write_pair(results_dir, name, md, js)
            _append_seen(seen_path, rid, sha, "done")
        except (OSError, UnicodeDecodeError):
            out(LOST_LINE.format(name))
            raise _Stop() from None
        states[(rid, sha)] = "done"
        for ext in ("md", "json"):
            try:
                os.remove(os.path.join(pdir, name + "." + ext))
            except OSError:
                pass
        out("{}: дописан из queue.pending".format(rid))


def _parse_obj(raw, stem):
    """(meta, obj, err). obj None, если файл не разобран или схема не прошла; err — причина."""
    try:
        parsed = _parse(raw)
    except Refusal as e:
        return _meta_of(None), None, str(e)
    meta = _meta_of(parsed)
    try:
        _schema(parsed, stem)
    except Refusal as e:
        return meta, None, str(e)
    return meta, parsed, None


# ---------- запуск ----------

def _run_locked(cfg, q, token_file, opener, now, out):
    results = q["results_dir"]
    seen_path = os.path.join(cfg["data_dir"], SEEN_NAME)
    states = _read_seen(seen_path)
    try:
        _recover(cfg, results, seen_path, states, out)
        MN.expire_queue_plans(Journal(cfg["data_dir"]), now, out=out)
        return _process(cfg, q, token_file, opener, now, out, results, seen_path, states)
    except _Stop:
        return 2


def _process(cfg, q, token_file, opener, now, out, results, seen_path, states):
    done_ids = {k[0] for k, v in states.items() if v == "done"}
    budget = _Budget(q["max_graph_requests"])
    run = _Run(cfg, token_file, opener, now, budget, out)
    dfd = os.open(q["requests_dir"], os.O_RDONLY | os.O_DIRECTORY)
    handled = 0
    try:
        for name in sorted(os.listdir(dfd)):
            if not REQUEST_RE.fullmatch(name):
                continue
            stem = name[:-len(".json")]
            try:
                raw = _read_request(dfd, name)
            except _Bad as e:
                if not _has_result(results, stem):
                    md, js = run.render(stem, _meta_of(None),
                                        {"status": ST_REFUSED, "lines": [str(e)], "actions": []})
                    _publish(run, results, seen_path, stem, None, stem, md, js)
                    out("{}: {}".format(stem, ST_REFUSED))
                continue
            sha = hashlib.sha256(raw).hexdigest()
            st = states.get((stem, sha))
            if st == "done":
                continue
            if handled >= q["max_per_run"]:
                break
            handled += 1
            if stem in done_ids:
                meta = _parse_obj(raw, stem)[0]
                res = {"status": ST_REFUSED, "lines": [POVTOR_LINE], "actions": []}
                _finish(run, results, seen_path, stem, sha, meta, res,
                        name="{}-povtor-{}".format(stem, sha[:8]))
                states[(stem, sha)] = "done"
                out("{}: {}".format(stem, ST_REFUSED))
                continue
            if st == "started":
                meta = _parse_obj(raw, stem)[0]
                if not _has_result(results, stem):
                    res = {"status": ST_INTERRUPTED, "lines": [INTERRUPTED_LINE], "actions": []}
                    md, js = run.render(stem, meta, res)
                    _publish(run, results, seen_path, stem, sha, stem, md, js)
                _append_seen(seen_path, stem, sha, "done")
                states[(stem, sha)] = "done"
                done_ids.add(stem)
                out("{}: {}".format(stem, ST_INTERRUPTED))
                continue
            meta, obj, err = _parse_obj(raw, stem)
            if obj is None:
                res = {"status": ST_REFUSED, "lines": [err], "actions": []}
                _finish(run, results, seen_path, stem, sha, meta, res)
                out("{}: {}".format(stem, ST_REFUSED))
                continue
            _append_seen(seen_path, stem, sha, "started")
            try:
                if obj["kind"] == "cancel":
                    res = run.run_cancel(obj)
                else:
                    res = run.run_request(obj)
            except _Later:
                _append_seen(seen_path, stem, sha, "retry")
                out("{}: отложено (лимит), возьмётся в следующий раз".format(stem))
                break
            _finish(run, results, seen_path, stem, sha, meta, res)
            states[(stem, sha)] = "done"
            done_ids.add(stem)
            out("{}: {}".format(stem, res["status"]))
    finally:
        os.close(dfd)
    return 0


def run_once(cfg, token_file, opener=None, now=None, out=print):
    """Один запуск очереди. Возвращает код выхода (0). Занятый замок — сообщение и 0."""
    q = cfg.get("queue")
    if q is None:
        raise Refusal("queue: в config нет блока queue")
    lock_fd = os.open(os.path.join(cfg["data_dir"], LOCK_NAME), os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(lock_fd)
        out("очередь занята другим запуском, выход")
        return 0
    try:
        return _run_locked(cfg, q, token_file, opener, now, out)
    finally:
        os.close(lock_fd)
