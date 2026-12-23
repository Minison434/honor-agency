"""Журнал действий: append-only JSONL, fsync, блокировка, STOP-файлы."""

import contextlib
import fcntl
import hashlib
import json
import os
import time
from datetime import datetime, timezone

from metaexec.errors import Refusal

FILE_NAME = "journal.jsonl"
HEAD_NAME = "journal.head"
LOCK_NAME = "lock"
ACTION_EVENTS = ("intent", "done", "failed")
CREATE_TYPES = ("create_campaign", "create_adset", "copy_adset")
RESOLVED_EVENTS = ("resolved_done", "resolved_failed")
LOCK_STEP = 0.1  # пауза между попытками взять замок при ожидании, с


def _now_iso():
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _chain_step(prev, raw):
    """h_n = sha256(h_{n-1} в байтах + строка_n без перевода строки), hex."""
    return _sha(prev.encode("utf-8") + raw)


def _chain(lines):
    """Голова цепочки для списка сырых строк (без перевода строки). Пустой журнал — ''."""
    h = ""
    for raw in lines:
        h = _chain_step(h, raw)
    return h


def _fsync_dir(path):
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


class JournalBusy(Refusal):
    """Замок журнала занят другим процессом (после ожидания wait секунд). Не сжигает заявку."""


class Journal:
    def __init__(self, data_dir, wait=0):
        self.data_dir = data_dir
        self.wait = wait  # сколько секунд ждать занятый замок (0 — сразу JournalBusy)
        self.path = os.path.join(data_dir, FILE_NAME)
        self.head_path = os.path.join(data_dir, HEAD_NAME)
        self._depth = 0  # сколько раз этот экземпляр держит замок (lock реентерабельный)
        os.makedirs(data_dir, exist_ok=True)

    # --- голова журнала: count и sha256 последней строки ---

    def _read_head(self):
        try:
            with open(self.head_path, "rb") as f:
                obj = json.loads(f.read().decode("utf-8"))
        except (OSError, ValueError):
            raise Refusal("журнал повреждён: head не читается") from None
        count = obj.get("count") if isinstance(obj, dict) else None
        last = obj.get("last") if isinstance(obj, dict) else None
        if (not isinstance(count, int) or isinstance(count, bool) or count < 0
                or not isinstance(last, str)):
            raise Refusal("журнал повреждён: head не разбирается")
        return count, last

    def _write_head(self, count, last):
        data = json.dumps({"count": count, "last": last}).encode("utf-8")
        tmp = self.head_path + ".tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, self.head_path)
        _fsync_dir(self.data_dir)

    def _lines(self):
        """Сырые строки журнала (bytes без перевода строки) после проверки головы.

        Журнала и головы нет — пустой список. Любое расхождение = Refusal.
        """
        have_file = os.path.exists(self.path)
        have_head = os.path.exists(self.head_path)
        if not have_file and not have_head:
            return []
        if not have_head:
            raise Refusal("журнал повреждён: head удалён")
        count, last = self._read_head()
        if not have_file:
            raise Refusal("журнал повреждён: файл журнала пропал")
        try:
            with open(self.path, "rb") as f:
                data = f.read()
        except OSError:
            raise Refusal("журнал повреждён: не удалось прочитать файл") from None
        if data and not data.endswith(b"\n"):
            raise Refusal("журнал повреждён: последняя строка без перевода строки")
        lines = data.split(b"\n")[:-1]
        if len(lines) != count:
            raise Refusal("журнал повреждён: записей {}, в head {}".format(len(lines), count))
        if last != _chain(lines):
            raise Refusal("журнал повреждён: хэш последней записи не совпал с head")
        return lines

    def init(self):
        """Создаёт пустой журнал и head. Повторно не запускается: если что-то уже есть — отказ."""
        if os.path.exists(self.path) or os.path.exists(self.head_path):
            raise Refusal("журнал уже есть: journal-init повторно не запускается")
        try:
            fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            raise Refusal("журнал уже есть: journal-init повторно не запускается") from None
        os.fsync(fd)
        os.close(fd)
        self._write_head(0, "")
        _fsync_dir(self.data_dir)

    def require_initialized(self):
        """Живой путь: журнал и head на месте и целы. Вызывать под lock до фабрики графа."""
        if not os.path.exists(self.head_path):
            if os.path.exists(self.path):
                raise Refusal("журнал повреждён: head удалён, journal-init не запускать")
            raise Refusal("журнал не инициализирован: journal-init")
        self.records()

    def records(self):
        out = []
        for n, raw in enumerate(self._lines(), 1):
            try:
                obj = json.loads(raw.decode("utf-8"))
            except ValueError:
                raise Refusal("журнал повреждён: строка {} не разбирается".format(n)) from None
            if not isinstance(obj, dict):
                raise Refusal("журнал повреждён: строка {} не объект".format(n))
            out.append(obj)
        return out

    def append(self, rec):
        if self._depth:  # замок уже держит этот экземпляр
            return self._append(rec)
        with self.lock():  # чужой замок — Refusal
            return self._append(rec)

    def _append(self, rec):
        if not isinstance(rec, dict):
            raise Refusal("журнал: запись должна быть объектом")
        rec = dict(rec)
        if "ts" not in rec:
            rec["ts"] = _now_iso()
        line = (json.dumps(rec, ensure_ascii=False) + "\n").encode("utf-8")
        lines = self._lines()
        prev = _chain(lines)
        created = not os.path.exists(self.path)
        fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        with os.fdopen(fd, "ab") as f:
            f.write(line)
            f.flush()
            os.fsync(f.fileno())
        if created:
            _fsync_dir(self.data_dir)
        self._write_head(len(lines) + 1, _chain_step(prev, line[:-1]))

    def _backup(self, stamp):
        """Копии журнала и head рядом, 0600, fsync. Уже есть такая = Refusal. Возвращает пути."""
        out = []
        for src, name in ((self.path, FILE_NAME), (self.head_path, HEAD_NAME)):
            dst = os.path.join(self.data_dir, "{}.bak-{}".format(name, stamp))
            try:
                with open(src, "rb") as f:
                    data = f.read()
                fd = os.open(dst, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            except OSError:
                raise Refusal("journal-repair: резервная копия не создана") from None
            with os.fdopen(fd, "wb") as f:
                os.fchmod(f.fileno(), 0o600)
                f.write(data)
                f.flush()
                os.fsync(f.fileno())
            out.append(dst)
        _fsync_dir(self.data_dir)
        return out

    def repair_extra_line(self, stamp):
        """Ремонт двух случаев; любое другое расхождение = Refusal, ничего не меняется.

        1) Лишняя целая строка: в файле на одну целую строку больше, чем в head. Цепочка
           первых count строк совпадает с head.last, лишняя строка разбирается в объект.
           Head пишется на count+1, строка остаётся в журнале.
        2) Оборванный хвост: последняя строка без перевода строки, целые строки (до неё)
           — ровно count и совпадают с head.last. Хвост отрезается, head не меняется.
        Перед изменением копии журнала и head: journal.jsonl.bak-<stamp>, journal.head.bak-<stamp>.
        Возвращает (kind, cut_bytes, backup_paths), kind = 'line' | 'fragment'. Вызывать под lock.
        """
        if not os.path.exists(self.head_path):
            raise Refusal("journal-repair: head нет, ремонт невозможен")
        if not os.path.exists(self.path):
            raise Refusal("journal-repair: файла журнала нет, ремонт невозможен")
        count, last = self._read_head()
        try:
            with open(self.path, "rb") as f:
                data = f.read()
        except OSError:
            raise Refusal("journal-repair: журнал не читается") from None
        if data.endswith(b"\n"):
            lines = data.split(b"\n")[:-1]
            if len(lines) == count:
                raise Refusal("journal-repair: журнал и head совпадают, чинить нечего")
            if len(lines) != count + 1:
                raise Refusal("journal-repair: лишних строк {}, а нужна ровно одна".format(
                    len(lines) - count))
            if _chain(lines[:count]) != last:
                raise Refusal("journal-repair: строки до head не совпадают с его хэшем, правка строк")
            extra = lines[count]
            try:
                obj = json.loads(extra.decode("utf-8"))
            except ValueError:
                raise Refusal("journal-repair: лишняя строка не разбирается") from None
            if not isinstance(obj, dict):
                raise Refusal("journal-repair: лишняя строка не объект")
            backups = self._backup(stamp)
            self._write_head(count + 1, _chain(lines))
            return "line", extra, backups
        if not data:
            if count == 0:
                raise Refusal("journal-repair: журнал и head совпадают, чинить нечего")
            raise Refusal("journal-repair: журнал пуст, а в head записей {}".format(count))
        cut = data.rfind(b"\n") + 1
        whole, fragment = data[:cut], data[cut:]
        lines = whole.split(b"\n")[:-1] if whole else []
        if len(lines) != count:
            raise Refusal("journal-repair: оборванная строка и целых строк {}, а в head {}: "
                          "ремонт не делаю".format(len(lines), count))
        if _chain(lines) != last:
            raise Refusal("journal-repair: строки до head не совпадают с его хэшем, правка строк")
        backups = self._backup(stamp)
        fd = os.open(self.path, os.O_WRONLY)
        try:
            os.ftruncate(fd, len(whole))
            os.fsync(fd)
        finally:
            os.close(fd)
        return "fragment", fragment, backups

    @contextlib.contextmanager
    def lock(self):
        """Замок журнала. Повторный вход в том же экземпляре — без второго flock.
        Чужой экземпляр (или процесс), который держит замок, — Refusal."""
        if self._depth:
            self._depth += 1
            try:
                yield self
            finally:
                self._depth -= 1
            return
        path = os.path.join(self.data_dir, LOCK_NAME)
        fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            deadline = time.monotonic() + self.wait
            while True:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except OSError:
                    if time.monotonic() >= deadline:
                        raise JournalBusy("журнал занят: другой процесс держит блокировку") from None
                    time.sleep(LOCK_STEP)
            self._depth = 1
            try:
                yield self
            finally:
                self._depth = 0
                fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)

    def stopped(self, client):
        if not client or "/" in client or "\\" in client or client in (".", ".."):
            return True  # сомнительное имя клиента: считаем остановленным
        if os.path.exists(os.path.join(self.data_dir, "STOP")):
            return True
        return os.path.exists(os.path.join(self.data_dir, "STOP." + client))

    def records_for_proposal(self, pid):
        return [r for r in self.records() if r.get("proposal") == pid]

    def last_record(self, action_id, event):
        found = None
        for r in self.records():
            if r.get("action_id") == action_id and r.get("event") == event:
                found = r
        return found

    def action_status(self, action_id):
        found = None
        for r in self.records():
            if r.get("action_id") == action_id and r.get("event") in ACTION_EVENTS:
                found = r
        return found["event"] if found else None

    def owned_ids(self, account):
        """Объекты, которые наши. Для действий с resolved_* — только created с response (id из ответа Meta)."""
        recs = self.records()
        resolved = {r.get("action_id") for r in recs
                    if r.get("event") in RESOLVED_EVENTS}
        out = set()
        for r in recs:
            if (r.get("type") not in CREATE_TYPES or r.get("account") != account
                    or r.get("object_id") is None):
                continue
            ev = r.get("event")
            if r.get("action_id") in resolved:
                if ev == "created" and r.get("response") is not None:
                    out.add(r["object_id"])
            elif ev in ("created", "done"):
                out.add(r["object_id"])
        return out

    def pending_creates(self, account):
        """[(action_id, proposal)]: созданы (created), но ещё не done и не failed."""
        created, closed = {}, set()
        for r in self.records():
            if r.get("account") != account:
                continue
            aid = r.get("action_id")
            if r.get("event") == "created" and r.get("type") in CREATE_TYPES:
                created[aid] = r.get("proposal")
            elif r.get("event") in ("done", "failed") or r.get("event") in RESOLVED_EVENTS:
                closed.add(aid)
        return [(aid, pid) for aid, pid in created.items() if aid not in closed]

    def today_keys(self, account, now, types=None):
        """Ключи действий за сутки (UTC): action_id для intent; при types=None ещё (action_id,
        "rollback") для rollback_intent откатов любого типа (П6, приёмка отката)."""
        day = now.astimezone(timezone.utc).date()
        keys = set()
        for r in self.records():
            ev = r.get("event")
            if r.get("account") != account:
                continue
            if ev == "intent":
                if types is not None and r.get("type") not in types:
                    continue
                key = r.get("action_id")
            elif ev == "replace_start":  # замена группы считается и в общем, и в create-счётчике
                key = r.get("action_id")
            elif ev == "rollback_intent" and types is None:
                key = (r.get("action_id"), "rollback")
            else:
                continue
            try:
                ts = datetime.fromisoformat(r["ts"])
            except (KeyError, TypeError, ValueError):
                raise Refusal("журнал повреждён: нет корректного ts") from None
            if ts.tzinfo is None:
                raise Refusal("журнал повреждён: ts без часового пояса")
            if ts.astimezone(timezone.utc).date() == day:
                keys.add(key)
        return keys

    def count_today(self, account, now, types=None):
        return len(self.today_keys(account, now, types))

    def latest_after(self, object_id):
        found = None
        for r in self.records():
            if (r.get("event") in ("done", "rollback_done")
                    and r.get("object_id") == object_id and r.get("after")):
                found = r["after"]
        return found
