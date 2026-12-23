"""Доставка тревог владельцу: внешняя команда из config.alert_delivery.

Команда — argv без shell, текст в stdin (utf-8), код 0 — доставлено. Сеть и Meta здесь не трогаем:
команда сама решает, куда слать. Всё, что уходит в команду, проходит scrub (секреты вырезаются).
Состояние — data_dir/delivery.json: {ключ: {"delivered": iso|null (открытая тревога, о которой сообщили),
"sent_at": iso последней отправки по ключу (пол 1 ч; переживает gone), "fp": отпечаток последней отправки,
"seen_fp": {роль: отпечаток, который роль видела в прошлый раз}, "sev": макс. важность, "ts", "fail_at",
"gone": владелец проверил, что тревоги нет, "owners": роли-владельцы ["auto"|"guard"], "seen": iso, "once"}}.
Запасная копия (без data_dir): alert_delivery.fallback_state_dir или /dev/shm/metaexec-<пользователь>.
Замок delivery.lock. Каждая тревога — своя попытка; общий бюджет на запуск (alert_delivery.budget_sec).
Правила доставки — в deliver (ТЗ R9): 24 ч — только для открытой тревоги с той же причиной; после gone,
«Восстановилось» и alert-close память об отправке удаляется; пол 1 ч против мигания; смена причины — сразу.
"""
import fcntl
import hashlib
import json
import os
import pwd
import re
import signal
import stat
import subprocess
import time
from datetime import datetime, timedelta

DEFAULT_TIMEOUT = 30                 # секунд на одну отправку, если в config не указано
DEFAULT_BUDGET = 120                 # секунд на весь запуск доставки, если в config не указано
STATE_NAME = "delivery.json"
LOCK_NAME = "delivery.lock"
REMIND = timedelta(hours=24)         # открытая тревога с той же причиной напоминает раз в сутки
FLOOR = timedelta(hours=1)           # пол между сообщениями по ключу при повторном появлении после gone/восстановления
NO_STATE_HOURS = (9, 21)             # без состояния (ни data_dir, ни запасная папка) — только в эти часы UTC
PURGE = timedelta(days=30)           # запись ключа, которого давно не видели, удаляется (подтверждённая пропажа — раньше)
HIDE = "[скрыто]"
REMIND_PREFIX = "напоминание: "
PROBE_TEXT = "metaexec: проверка доставки тревог (пробное сообщение, состояние не меняется)"
# важность: 3 — обе группы ACTIVE; 2 — ничего не крутится, отказ, сверка; 1 — сбои и ожидание; 0 — справочные
SEV = {"both_active": 3,
       "guard_none": 2, "guard_rejected": 2, "none_active": 2, "replace_alarm": 2, "sverka": 2, "auto_lock": 2,
       "guard_unread": 1, "guard_review": 1, "guard_settle": 1, "fail": 1, "stale": 1, "deferred": 1,
       "paperclip": 1, "no_accept": 1, "denied": 2,
       "spend_cap": 1, "error": 1, "nometa": 1,
       "srok": 0, "human_budget": 0}
ISO_RE = re.compile(r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(:\d{2})?(\.\d+)?(Z|[+-]\d{2}:?\d{2})?")
CLOCK_RE = re.compile(r"\d{1,2}:\d{2}(:\d{2})?")
PATTERNS = [
    (re.compile(r"EAA[A-Za-z0-9]{10,}"), HIDE),
    (re.compile(r"(access_token|token|key)=\S+"), r"\1=" + HIDE),
    (re.compile(r"Bearer \S+"), "Bearer " + HIDE),
    (re.compile(r"[A-Za-z0-9_-]{50,}"), HIDE),
]


def secret_files(cfg, token_file, key_file):
    """Файлы с секретами: токен, ключ Paperclip и token_file разовых клиентов."""
    files = [token_file, key_file]
    for c in (cfg.get("clients") or {}).values():
        if isinstance(c, dict) and c.get("token_file"):
            files.append(c["token_file"])
    return [f for f in files if isinstance(f, str) and f]


def scrub(text, secret_files):
    """Вырезает содержимое файлов секретов и типичные виды токенов из текста."""
    out = str(text)
    secrets = set()
    for path in secret_files or []:
        try:
            with open(path, encoding="utf-8") as f:
                s = f.read().strip()
        except (OSError, UnicodeDecodeError, TypeError):
            continue
        if s:
            secrets.add(s)
    for s in sorted(secrets, key=len, reverse=True):
        out = out.replace(s, HIDE)
    for rx, rep in PATTERNS:
        out = rx.sub(rep, out)
    return out


def severity(kind, reason=""):
    """Важность тревоги по виду (и по причине: «обе группы ACTIVE» — 3). Неизвестный вид — 1."""
    if kind == "both_active" or "обе группы ACTIVE" in str(reason or ""):
        return 3
    return SEV.get(kind, 1)


def fingerprint(kind, groups, reason):
    """Отпечаток тревоги: вид, группы и причина без дат и времени, цифры заменены на #."""
    body = CLOCK_RE.sub("", ISO_RE.sub("", str(reason or "")))
    body = re.sub(r"\d", "#", body)
    raw = json.dumps([str(kind or ""), sorted(str(g) for g in groups or []), body], ensure_ascii=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


class Budget:
    """Общий бюджет времени на запуск доставки: остаток секунд по монотонным часам."""

    def __init__(self, sec):
        self.end = time.monotonic() + float(sec)

    def left(self):
        return self.end - time.monotonic()


def alert_text(ident, kind, since, groups, reason):
    """Текст тревоги: id, вид, с какого времени, группы, причина."""
    return "metaexec: тревога {}\nвид: {}\nс: {}\nгруппы: {}\nпричина: {}".format(
        ident, kind, since, ", ".join(groups or []) or "—", reason or "—")


def _kill(proc):
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except OSError:
        pass
    proc.wait()


def _run(conf, text):
    """Одна отправка: (ok, err, timed_out). Команда — argv, без shell; таймаут убивает группу процессов."""
    timeout = conf.get("timeout_sec", DEFAULT_TIMEOUT)
    try:
        proc = subprocess.Popen(list(conf["command"]), stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, start_new_session=True)
    except OSError as e:
        return False, "команда не запустилась: {}".format(type(e).__name__), False
    try:
        proc.communicate(text.encode("utf-8"), timeout=timeout)
    except subprocess.TimeoutExpired:
        _kill(proc)
        return False, "таймаут {} с".format(timeout), True
    except OSError as e:
        _kill(proc)
        return False, "ошибка команды: {}".format(type(e).__name__), False
    if proc.returncode == 0:
        return True, "", False
    return False, "код выхода {}".format(proc.returncode), False


def send(conf, text):
    """Отправка без scrub: (ok, err). ok только при коде 0; OSError и таймаут — не ok."""
    ok, err, _timed = _run(conf, text)
    return ok, err


def send_scrubbed(conf, text, secrets):
    """Отправка текста после scrub: (ok, err, timed_out)."""
    return _run(conf, scrub(text, secrets))


def _parse(value):
    try:
        return datetime.fromisoformat(value) if value else None
    except (TypeError, ValueError):
        return None


def _load(data_dir):
    try:
        with open(os.path.join(data_dir, STATE_NAME), encoding="utf-8") as f:
            d = json.load(f)
    except (OSError, ValueError):
        return {}
    return d if isinstance(d, dict) else {}


def fallback_dir(conf):
    """Запасная папка состояния: alert_delivery.fallback_state_dir, иначе /dev/shm/metaexec-<пользователь>."""
    d = conf.get("fallback_state_dir") if isinstance(conf, dict) else None
    if isinstance(d, str) and d:
        return d
    try:
        user = pwd.getpwuid(os.getuid()).pw_name
    except (KeyError, OSError):
        user = str(os.getuid())
    return "/dev/shm/metaexec-" + user


def _fb_name(data_dir):
    """Имя файла запасного состояния: хеш data_dir, чтобы разные установки не пересекались."""
    raw = os.path.abspath(str(data_dir)).encode("utf-8")
    return "delivery-" + hashlib.sha256(raw).hexdigest()[:16] + ".json"


def _fb_dir_ok(path, create):
    """Папка — это папка (не ссылка), владелец — мы, без прав для group/other. Иначе False. create — 0700."""
    if create:
        try:
            os.mkdir(path, 0o700)
        except FileExistsError:
            pass
        except OSError:
            return False
    try:
        st = os.lstat(path)
    except OSError:
        return False
    return stat.S_ISDIR(st.st_mode) and st.st_uid == os.getuid() and not st.st_mode & 0o077


def _fb_read(conf, data_dir):
    """Запасное состояние или None (папки или файла нет, он не читается, не dict)."""
    d = fallback_dir(conf)
    if not _fb_dir_ok(d, create=False):
        return None
    try:
        fd = os.open(os.path.join(d, _fb_name(data_dir)), os.O_RDONLY | os.O_NOFOLLOW)
        with os.fdopen(fd, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _fb_write(conf, data_dir, state):
    """Атомарная запись запасного состояния (O_EXCL + O_NOFOLLOW, tmp → replace). True — записано."""
    d = fallback_dir(conf)
    if not _fb_dir_ok(d, create=True):
        return False
    final = os.path.join(d, _fb_name(data_dir))
    tmp = final + ".tmp"
    try:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(state, f, ensure_ascii=False)
        os.replace(tmp, final)
        return True
    except OSError:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        return False


def _fb_drop(conf, data_dir):
    """Запасная копия больше не нужна: состояние снова пишется в data_dir."""
    d = fallback_dir(conf)
    if not _fb_dir_ok(d, create=False):
        return
    try:
        os.unlink(os.path.join(d, _fb_name(data_dir)))
    except OSError:
        pass


class Store:
    """Состояние доставки: data_dir/delivery.json. Не пишется туда — запасная папка в памяти
    (её содержимое новее, пока оно есть, его и читаем). Обе недоступны — save даёт False."""

    def __init__(self, conf, data_dir):
        self.conf = conf
        self.data_dir = data_dir

    def load(self):
        fb = _fb_read(self.conf, self.data_dir)
        return fb if fb is not None else _load(self.data_dir)

    def save(self, state):
        path = os.path.join(self.data_dir, STATE_NAME)
        try:
            tmp = path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(state, f, ensure_ascii=False)
            os.replace(tmp, path)
        except OSError:
            return _fb_write(self.conf, self.data_dir, state)
        _fb_drop(self.conf, self.data_dir)
        return True


def _take_lock(data_dir):
    """(fd, занят). Замок не открылся — работаем без него (fd None, занят False)."""
    try:
        fd = os.open(os.path.join(data_dir, LOCK_NAME), os.O_RDWR | os.O_CREAT, 0o600)
    except OSError:
        return None, False
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(fd)
        return None, True
    return fd, False


def _send_budget(conf, text, secrets, budget):
    """Отправка в пределах бюджета: таймаут — min(timeout_sec, остаток). Бюджет кончился — None."""
    left = budget.left()
    if left <= 0:
        return None
    c = dict(conf)
    c["timeout_sec"] = min(conf.get("timeout_sec", DEFAULT_TIMEOUT), left)
    return send_scrubbed(c, text, secrets)


def _ent(state, key):
    ent = state.get(key)
    return ent if isinstance(ent, dict) else {}


def _owners(ent):
    return set(ent.get("owners") or [])


def _expired(t, now, span):
    """Отметка истекла: её нет, она из будущего (часы вернули назад) или старше span."""
    return t is None or t > now or now - t >= span


def _no_floor(el):
    """Без пола против мигания: «обе включены» и «ни одна не включена» — всегда сразу."""
    reason = str(el.get("reason") or "")
    kind = el.get("kind")
    return (kind == "both_active" or "обе группы ACTIVE" in reason or kind == "none_active"
            or (kind == "guard_none" and "ни одна группа не крутится" in reason))


def _cleared(ent, seen, sent_at, gone=False):
    """Память об отправке ключа удалена (gone, «Восстановилось», alert-close): следующее появление — новая
    тревога. sent_at (отметка последней отправки для пола 1 ч) остаётся — или ставится заново."""
    out = {"seen": seen, "owners": sorted(_owners(ent)), "delivered": None, "fp": None, "seen_fp": {},
           "fail_at": None, "sent_at": sent_at}
    if gone:
        out["gone"] = True
    return out


def deliver(conf, data_dir, elements, now, out, secrets, resolved=None, role=None, complete=False):
    """Доставка тревог. elements — словари {key, text, kind, groups, reason, sev, ts, once}.
    role — кто запускает доставку ("auto" или "guard"); complete — запуск закончил свою проверку.
    Владелец ключа — роль, которая видела его в запуске или закрыла сама. «gone» ставит только владелец,
    и только если запуск проверил условие (complete). «Восстановилось» — только если о тревоге сообщали
    и запуск сам проверил условие (закрыл тревогу).
    Правила (ТЗ R9):
    - открытая тревога с той же причиной напоминает раз в сутки (от последнего сообщения по ключу);
    - смена причины (отпечаток не совпал ни с последним отправленным, ни с тем, что эта роль видела в прошлый
      раз) — сразу; роль со своей постоянной формулировкой не шлёт по кругу;
    - после gone, «Восстановилось» или alert-close память об отправке удаляется: новое появление — новая тревога
      без «напоминание: »;
    - пол 1 ч между сообщениями по ключу при повторном появлении после gone/«Восстановилось» (отметка sent_at
      переживает gone; «Восстановилось» входит в отсчёт часа, полом само не задерживается). Придержанное не
      теряется: проблема открыта — уходит на первом запуске после часа. Тревоги «обе включены» и «ни одна
      не включена» пола не имеют;
    - once=True: после успешной отправки не повторять; неудача — повтор;
    - отметка времени из будущего считается истёкшей.
    Без состояния (ни data_dir, ни запасная папка) — отправка только в 09 и 21 UTC.
    Не роняет запуск. Занятый замок — пропуск. Падавшие — в конце, по времени первого сбоя.
    Возвращает множество ключей, которые ушли в этом запуске (и once-ключи, ушедшие раньше)."""
    delivered = set()
    if not conf:
        return delivered
    fd, busy = _take_lock(data_dir)
    if busy:
        out("доставка тревог: занята другим запуском, пропуск")
        return delivered
    store = Store(conf, data_dir)
    nostate = False

    try:
        state = store.load()
        budget = Budget(conf.get("budget_sec", DEFAULT_BUDGET))
        rk = role or ""

        def persist():
            nonlocal nostate
            nostate = not store.save(state)
            return not nostate

        def may_send():
            return not nostate or now.hour in NO_STATE_HOURS

        persist()
        keys = set(el["key"] for el in elements)
        for key, text in sorted((resolved or {}).items()):
            ent = _ent(state, key)
            if ent.get("delivered") is None:
                continue  # тревога не доходила до владельца: «Восстановилось» не нужно
            if not (complete and role):
                continue  # условие не проверено в этом запуске: «Восстановилось» не от нас
            ent = dict(ent, owners=sorted(_owners(ent) | {role}))  # закрыл сам — он и владелец ключа
            if not may_send():
                continue
            res = _send_budget(conf, text, secrets, budget)
            if res is None:
                break
            ok, err, _timed = res
            if ok:  # память об отправке удалена; отметка «Восстановилось» входит в отсчёт часа
                state[key] = _cleared(ent, now.isoformat(), now.isoformat())
                persist()
            else:
                out("доставка «Восстановилось» {} не удалась: {}".format(key, err))

        def order(el):
            ent = _ent(state, el["key"])
            failed = _parse(ent.get("fail_at"))
            if failed is None:
                return (0, -el["sev"], 0.0)
            return (1, 0, failed.timestamp())
        for el in sorted(elements, key=order):
            key = el["key"]
            ent = _ent(state, key)
            fp = fingerprint(el["kind"], el["groups"], el["reason"])
            announced = _parse(ent.get("delivered"))  # открытая тревога, о которой уже сообщили
            prev_sev = ent.get("sev", -1)
            seen_fp = dict(ent.get("seen_fp") or {})
            # сменилась причина: не та, что ушла последней, и не та, что эта роль видела в прошлый раз
            changed = fp != ent.get("fp") and fp != seen_fp.get(rk)
            seen_fp[rk] = fp
            owners = _owners(ent) | ({role} if role else set())
            base = dict(ent, owners=sorted(owners), seen=now.isoformat(), seen_fp=seen_fp, gone=False)
            if el.get("once") and announced is not None:
                delivered.add(key)  # уже ушло раньше: отметка sent в очереди всё равно должна записаться
            floor = False
            if announced is None:
                want, remind = True, False
                floor = not _no_floor(el) and not _expired(_parse(ent.get("sent_at")), now, FLOOR)
            elif el.get("once"):
                want, remind = False, False  # уже доставлено: одноразовое уведомление не повторяем
            elif el["sev"] > prev_sev or changed:
                want, remind = True, False   # смена причины или рост важности — сразу
            else:
                remind = fp == ent.get("fp") and _expired(announced, now, REMIND)
                want = remind
            if not want or floor or not may_send():
                state[key] = base
                continue
            res = _send_budget(conf, (REMIND_PREFIX if remind else "") + el["text"], secrets, budget)
            if res is None:
                state[key] = base  # бюджет кончился: не пробуем
                continue
            ok, err, _timed = res
            if ok:
                delivered.add(key)
                sent = now.isoformat()
                state[key] = {"delivered": sent, "seen": sent, "fp": fp, "seen_fp": seen_fp,
                              "sev": max(el["sev"], prev_sev), "ts": el.get("ts"), "fail_at": None,
                              "owners": sorted(owners), "sent_at": sent, "once": bool(el.get("once"))}
                persist()  # сразу после отправки: сбой до конца запуска не даст повтора (П.1)
            else:
                state[key] = dict(base, delivered=ent.get("delivered"), fail_at=now.isoformat())
                out("доставка тревоги {} не удалась: {}".format(key, err))
        for key in list(state):
            if key in keys:
                continue
            ent = state[key]
            if not isinstance(ent, dict):
                del state[key]
                continue
            if complete and role and role in _owners(ent) and ent.get("delivered") is not None \
                    and not ent.get("once"):
                # владелец проверил: тревоги в запуске нет — память об отправке удаляем, пол остаётся
                state[key] = _cleared(ent, ent.get("seen"), ent.get("sent_at"), gone=True)
                ent = state[key]
            if _expired(_parse(ent.get("seen")), now, PURGE):
                del state[key]  # очень старая запись (давно не видели): чистим
        persist()
    finally:
        if fd is not None:
            os.close(fd)
    return delivered


def forget(conf, data_dir, prefix):
    """alert-close: стереть состояние доставки ключей с префиксом (этой замены) — под замком доставки.
    Ждёт замок (запуск доставки короткий). Без конфига, без замка или без записей — ничего не делает."""
    if not conf:
        return
    try:
        fd = os.open(os.path.join(data_dir, LOCK_NAME), os.O_RDWR | os.O_CREAT, 0o600)
    except OSError:
        return
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        store = Store(conf, data_dir)
        state = store.load()
        drop = [k for k in state if str(k).startswith(prefix)]
        for k in drop:
            del state[k]
        if drop:
            store.save(state)
    except OSError:
        pass
    finally:
        os.close(fd)


def send_all(conf, texts, secrets, out):
    """Прямая отправка без состояния (сбой журнала или диска): по порядку, в пределах общего бюджета."""
    if not conf:
        return
    budget = Budget(conf.get("budget_sec", DEFAULT_BUDGET))
    for text in texts:
        res = _send_budget(conf, text, secrets, budget)
        if res is None:
            out("доставка владельцу: бюджет времени исчерпан")
            return
        ok, err, _timed = res
        if not ok:
            out("доставка владельцу не удалась: {}".format(err))


def probe(conf, secrets):
    """alert-test: пробное сообщение настоящим путём (scrub, команда, таймаут). Состояние не пишет.
    Возвращает (ok, err)."""
    ok, err, _timed = send_scrubbed(conf, PROBE_TEXT, secrets)
    return ok, err


def read_state(data_dir, conf=None):
    """Только чтение состояния (для guard-status): data_dir/delivery.json или запасная папка; {} если нет или битый.
    Файлов не создаёт."""
    return Store(conf or {}, data_dir).load()
