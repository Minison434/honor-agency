"""Авто-очередь замен: заявки replace из папки, приёмка только Paperclip.

Выключена по умолчанию: нужен блок config "auto_queue". Без allow_replace true незавершённые замены из журнала доводятся, новые заявки не берутся; если незавершённых нет — отказ до токена и сети.
Заявка: <id>.json = {"id", "kind": "replace", "proposal": {...}}; id = имя файла без .json.
Каждый запуск (один замок data_dir/auto.lock):
  0. открытые тревоги журнала: есть — печать «ВЛАДЕЛЬЦУ: <id>», код 2, без ключей, токенов и сети.
     Тревоги без Meta: 3 неудачных чтения подряд или 2 часа без удачного чтения после метки/паузы старой.
  1. продолжить все незавершённые замены из журнала (replace_start без done/rolled_back/review)
     через replace.resume — даже если файла заявки уже нет; ошибка одной не мешает другим;
  2. сверки и наблюдение по журналу. Пишут в Meta только пауза СВОЕЙ новой группы при двух ACTIVE
     (и при всех запретах — только тревога). Расхождение, просрочка метки, DISAPPROVED/WITH_ISSUES —
     тревога (replace_alert_open), закрывает человек: alert-close.
  3. отметка data_dir/auto.alive (нужна новой замене с live);
  4. новые заявки по одной, не больше max_per_run. Нет приёмки в Paperclip (или Paperclip недоступен):
     ничего не пишется в Meta и журнал, результат «ЖДЁТ ПРИЁМКИ», заявка пробуется снова.
Замену делает только replace.run; этот модуль решает, что брать, и пишет результаты.
Все записи журнала — под journal.lock(); занятый журнал откладывает действие, не роняет запуск.
"""

import errno
import fcntl
import hashlib
import json
import os
import re
import stat
import time
import types
from datetime import datetime, time as dtime, timedelta, timezone
from zoneinfo import ZoneInfo

from metaexec import approval as A
from metaexec import executor as E
from metaexec import inbox as IB
from metaexec import money as M
from metaexec import notify as N
from metaexec import proposal as P
from metaexec import replace as R
from metaexec import aqueue as AQUEUE
from metaexec import texts as TX
from metaexec.config import access_expired, get_client, require_writable
from metaexec.errors import Refusal
from metaexec.graph import GraphError, Graph, read_token
from metaexec.journal import Journal, JournalBusy

LOCK_NAME = "auto.lock"
LOCK_WAIT = 3                         # секунды ждать занятый journal.lock (новая заявка не сгорает)
SEEN_NAME = "auto.seen"
RUN_NAME = "auto.run"                 # время начала последнего запуска (alerts --json: поле new)
MAX_AGE = timedelta(days=7)                  # охват сторожа: последняя запись пары моложе 7 суток (_covered)
REQUEST_KEYS = frozenset({"id", "kind", "proposal"})
KIND = "replace"
ST_WAIT = "ЖДЁТ ПРИЁМКИ"
ST_LATER = "ОТЛОЖЕНО"
ST_REFUSED = "ОТКАЗ"
ST_ALARM = "ТРЕВОГА"
ST_OK, ST_ROLLED, ST_REVIEW = "ГОТОВО", "ОТКАТ", "РАЗБОР"
OUTCOME = {"replace_done": ST_OK, "replace_rolled_back": ST_ROLLED, "replace_review": ST_REVIEW,
           "replace_alarm": ST_ALARM}
RECHECK_EVENT = "replace_recheck"
RECHECK_MARKS = (("5m", timedelta(minutes=5)), ("1h", timedelta(hours=1)), ("24h", timedelta(hours=24)))
# метка действует до этого срока от replace_done (просроченная — только чтение и тревога)
VALID_UNTIL = {"5m": timedelta(minutes=30), "1h": timedelta(hours=3), "24h": timedelta(hours=36)}
OWNER_WINDOW = timedelta(hours=48)    # наблюдение: замены с паузой старой не старше 48 ч
OWNER_QUIET = timedelta(minutes=30)   # ни одна не ACTIVE столько после паузы старой — тревога
OWNER_START_PAUSE = timedelta(hours=1)  # две ACTIVE: пауза своей новой только в первый час от старта
STALE = timedelta(hours=2)            # без удачного чтения столько после метки/паузы — тревога
SYS_FAIL_WAIT = timedelta(hours=2)    # Meta не читается столько от первого сбоя — тревога (п.10 плана)
SYS_FAIL_BUSY = timedelta(minutes=60)  # то же, если замена незавершённая или начата за последние 6 часов
BUSY_WINDOW = timedelta(hours=6)
ALERT_OPEN = "replace_alert_open"
ALERT_CLOSE = "replace_alert_close"
ALERT_UPDATE = "replace_alert_update"
GUARD_RUN = "replace_guard_running"   # сторож видит: замена крутится (подавление снимается)
GUARD_KIND = "guard_"                 # вид тревоги сторожа: guard_none / guard_unread
GUARD_OFF = frozenset({"PAUSED", "CAMPAIGN_PAUSED", "ADSET_PAUSED", "DISAPPROVED", "ARCHIVED", "DELETED"})
GUARD_TRANSIENT = frozenset({"IN_PROCESS", "PENDING_REVIEW", "PREAPPROVED"})
SETTLE_EFF = frozenset({"ADSET_PAUSED", "CAMPAIGN_PAUSED"})  # объявление ACTIVE, но Meta ещё не обновила
REJECTED, REVIEW = "rejected", "review"          # состояния пары сверх running/none/unread
SETTLE = "settle"                                # Meta ещё не обновила объявления после паузы старой
ACCOUNT_OFF = frozenset({2, 3, 7, 8, 100, 101})  # account_status: кабинет отключён/долг
GUARD_ACC_FIELDS = "account_status,spend_cap,amount_spent,currency"  # единицы: см. money.minor_factor
GUARD_GROUP_FIELDS = "lifetime_budget,budget_remaining"   # end_time уже в GROUP_FIELDS замены
GUARD_CAMP_FIELDS = "stop_time,lifetime_budget,budget_remaining,spend_cap"
GUARD_SELF = frozenset({GUARD_KIND + "unread", GUARD_KIND + "review", GUARD_KIND + "settle"})  # самозакрытие
GUARD_HOLD = GUARD_SELF                          # открытая тревога с таким видом держит пару в охвате
OWNER_CAUSES = frozenset({"watch", "alarm", "sverka", "meta"})  # причины, которые гасят наблюдение владельца
HUMAN_OPS = frozenset({"update_ad_set_run_status", "update_campaign_run_status"})  # вкл/выкл человеком
HUMAN_BUDGET_OPS = frozenset({"update_ad_set_budget", "update_campaign_budget"})
BUDGET_FIELDS = frozenset({"daily_budget", "lifetime_budget"})  # расхождение бюджета новой (G2)
READ_RETRIES, READ_RETRY_SEC = 2, 5             # повтор при unread
REVIEW_WAIT = timedelta(minutes=30)             # ожидание модерации у Meta до тревоги
GUARD_OK_NAME = "guard.ok"                       # пульс: время последнего удачного прохода guard --once
AUTO_OK_NAME = "auto.ok"                         # пульс авто-очереди: последний проход до конца, Meta читается
PULSE_FUTURE = timedelta(minutes=5)              # пульс из будущего дальше этого — код 1
DEFERRED_NAME = "auto.deferred.json"             # служебное: только ключ Paperclip (PC_KEY); причины — в учёте
KEY_WAIT = timedelta(hours=6)                    # ключ Paperclip не читается столько — системная тревога
PC_KEY = "_paperclip_key"                        # служебная запись: ключ Paperclip не читается
PC_KEY_TEXT = "не могу узнать, принята ли работа: ключ Paperclip не читается: "
PAPERCLIP_TEXT = "не могу узнать, принята ли работа: "
ACC_DENIED, ACC_UNAVAILABLE, ACC_NONE = "denied", "unavailable", "no_accept"  # исходы приёмки
CAP_KEY = "_cap"                                 # ключ в info чтения пары: текст превышения лимита (spend_cap)
CAP_CAUSE = "cap"
CAP_KIND = "spend_cap"
CAP_HUMAN_WAIT = timedelta(hours=24)             # закрыл человек (alert-close без cause): не открывать заново
NOMETA_NAME = "auto.nometa"                     # счётчик запусков без чтения Meta
LOCK_INFO_NAME = "auto.lock.info"               # {"pid","since"}: кто держит auto.lock
GUARD_LOCK_NAME = "guard.lock"                  # замок guard --once (auto.lock не берёт)
AUTO_LOCK_ALERT = "OWNER-ALERT-auto-lock.md"
AUTO_LOCK_MAX = timedelta(minutes=30)
RUNNING, NONE, UNREAD = "running", "none", "unread"
TOKEN_CODES = frozenset({None, 1, 2, 4, 10, 17, 32, 102, 190, 613, 80004})  # ошибка токена/Graph: заявка ждёт
CHECK_FAILED = "replace_check_failed"
WATCH_READ = "replace_watch_read"
READ_OK = (RECHECK_EVENT, WATCH_READ)
NOT_TOUCH = frozenset({RECHECK_EVENT, WATCH_READ, CHECK_FAILED, ALERT_OPEN, ALERT_CLOSE,
                       ALERT_UPDATE, GUARD_RUN, R.GUARD_FAIL, R.GUARD_REVIEW})  # события, которые не считаются работой с парой
BAD_STATUS = frozenset({"DISAPPROVED", "WITH_ISSUES"})
BASE_KEYS = ("action_id", "proposal", "hash", "client", "account", "author", "accepted_by", "type")
ALERT_NAME = R.ALERT_NAME
OWNER_LINE = "ВЛАДЕЛЬЦУ: {}"
SROK_TEXT = "срок сверки истёк: метка {} после replace_done, только чтение, в Meta не пишу"


def _by_action(journal):
    """action_id -> записи замены по порядку журнала."""
    out = {}
    for r in journal.records():
        if r.get("type") == R.TYPE:
            out.setdefault(r.get("action_id"), []).append(r)
    return out


def _unfinished(journal):
    """(aid, proposal_id, record) для замен с replace_start и без терминального события."""
    recs = [r for r in journal.records() if r.get("type") == R.TYPE]
    out = {}
    for r in recs:
        aid = r.get("action_id")
        if r.get("event") == "replace_start":
            out[aid] = r
    done = {r.get("action_id") for r in recs if r.get("event") in R.TERMINAL}
    return [(aid, st["request"]["proposal"]["id"], st) for aid, st in out.items() if aid not in done]


def _last_rec(rs, event):
    found = None
    for r in rs:
        if r.get("event") == event:
            found = r
    return found


def _marks_left(rs):
    """Метки сверки, ещё не записанные, у замены с replace_done (иначе [])."""
    if _last_rec(rs, "replace_done") is None:
        return []
    got = {(r.get("request") or {}).get("mark") for r in rs if r.get("event") == RECHECK_EVENT}
    return [m for m, _ in RECHECK_MARKS if m not in got]


def _due_marks(rs, now):
    """Метки, которые уже наступили (от времени replace_done) и ещё не записаны."""
    done = _last_rec(rs, "replace_done")
    if done is None:
        return []
    t0 = E._ts_of(done)
    left = _marks_left(rs)
    return [m for m, d in RECHECK_MARKS if m in left and now - t0 >= d]


def _owner_candidate(rs, now):
    """Замена без replace_done, с паузой старой не старше 48 ч, и тревоги после этой паузы ещё не было."""
    if _last_rec(rs, "replace_done") is not None:
        return False
    po = _last_rec(rs, "replace_pause_old_intent")
    if po is None:
        return False
    t = E._ts_of(po)
    if now - t > OWNER_WINDOW:
        return False
    return not any(r.get("event") == ALERT_OPEN and R.cause_of((r.get("request") or {}).get("kind")) in OWNER_CAUSES
                   and E._ts_of(r) >= t for r in rs)


def _cause(rs, cause):
    """(replace_alert_open, вид) открытой причины cause замены или (None, None)."""
    for c, rec, view in R.open_alerts_of(rs):
        if c == cause:
            return rec, view
    return None, None


def _open_record(rs):
    """Первая открытая причина замены (replace_alert_open) или None."""
    return R.open_record(rs)


def _open_view(rs, rec):
    """Вид открытой причины: последний replace_alert_update своей причины, иначе сама запись."""
    for _c, r, view in R.open_alerts_of(rs):
        if r is rec:
            return view
    return rec


def _open_alerts(journal):
    """[(action_id, replace_alert_open, вид)] по открытым причинам тревог журнала; вид — с учётом update."""
    out = []
    for aid, rs in _by_action(journal).items():
        for _c, rec, view in R.open_alerts_of(rs):
            out.append((aid, rec, view))
    return out


def _closes(r, causes):
    """Закрытие тревоги, которое касается причин causes: без cause закрывает все."""
    if r.get("event") != ALERT_CLOSE:
        return False
    cause = (r.get("request") or {}).get("cause")
    return cause is None or cause in causes


def _fail_since(rs):
    """Время первого неудачного чтения серии (после последней удачи или закрытия причины meta) или None."""
    since = None
    for r in rs:
        ev = r.get("event")
        if ev in READ_OK or _closes(r, ("meta",)):
            since = None
        elif ev == CHECK_FAILED and since is None:
            since = E._ts_of(r)
    return since


def _fail_wait(busy):
    """Сколько Meta может не читаться до тревоги: 60 минут при замене в работе, иначе 2 часа."""
    return SYS_FAIL_BUSY if busy else SYS_FAIL_WAIT


def _pair_busy(rs, now):
    """Замена пары незавершённая или начата за последние 6 часов."""
    st = _last_rec(rs, "replace_start")
    if st is None:
        return False
    if now - E._ts_of(st) <= BUSY_WINDOW:
        return True
    return not any(r.get("event") in R.TERMINAL for r in rs)


def _ok_after(rs, t):
    return any(r.get("event") in READ_OK and E._ts_of(r) > t for r in rs)


def _guard_alert_since(rs, t):
    """Открывалась ли после t тревога причины guard (открытая или закрытая человеком): none_active не нужна."""
    return any(r.get("event") == ALERT_OPEN and R.cause_of((r.get("request") or {}).get("kind")) == "guard"
               and E._ts_of(r) >= t for r in rs)


def _stale_reason(rs, now):
    """(kind, причина) — тревога без Meta: неудачи подряд или долгое отсутствие чтения; иначе None."""
    if R.cause_open(rs, "meta"):
        return None
    _rec, gview = _cause(rs, "guard")
    if _rec is not None and (gview.get("request") or {}).get("kind") == GUARD_KIND + UNREAD:
        return None
    since = _fail_since(rs)
    if since is not None and now - since >= _fail_wait(_pair_busy(rs, now)):
        return "fail", "Meta не читается дольше порога (сверка или наблюдение)"
    close = None
    for r in rs:
        if _closes(r, ("meta",)):
            close = r
    ct = E._ts_of(close) if close is not None else None
    done = _last_rec(rs, "replace_done")
    if done is not None:
        t0 = E._ts_of(done)
        due = [t0 + d for m, d in RECHECK_MARKS if m in _marks_left(rs) and now >= t0 + d]
        if due:
            ref = min(due)
            if ct is not None and ct > ref:
                ref = ct
            if now - ref > STALE and not _ok_after(rs, ref):
                return "stale", "нет удачного чтения сверки больше 2 часов после метки"
        return None
    po = _last_rec(rs, "replace_pause_old_intent")
    if po is not None and _owner_candidate(rs, now):
        ref = E._ts_of(po)
        if ct is not None and ct > ref:
            ref = ct
        if now - ref > STALE and not _ok_after(rs, ref):
            return "stale", "нет удачного чтения наблюдения больше 2 часов после паузы старой"
    return None


def _event(journal, rs, now, event, oid, note="", request=None):
    """Запись события замены (база — из первой записи замены). Под замком журнала."""
    first = rs[0]
    base = {k: first[k] for k in BASE_KEYS if k in first}
    journal.append(E._record(base, now, event, "adset", oid, None, request, None, None, note))


def _write_alert(results, pid, aid, kind, reason, groups, rs=None):
    """Файл владельцу: все открытые причины замены (rs — журнал замены; без rs — только эта причина)."""
    if not results:  # без results_dir файл не пишем (тревога в журнале остаётся)
        return
    items = R.alert_items(rs, kind, reason) if rs is not None else [(kind, reason)]
    R.write_alert_items(results, pid, aid, items, groups)


def _sync_file(journal, results, pid):
    """Файл владельцу по открытым причинам замены: пересоздать со всеми или убрать, если причин не осталось."""
    if not results:
        return
    mine = [(aid, rec, view) for aid, rec, view in _open_alerts(journal) if rec["proposal"] == pid]
    try:
        if mine:
            items = [((v.get("request") or {}).get("kind"), v.get("note")) for _a, _r, v in mine]
            groups = sorted({g for _a, _r, v in mine for g in ((v.get("request") or {}).get("groups") or [])})
            R.write_alert_items(results, pid, mine[0][0], items, groups)
        else:
            os.remove(os.path.join(results, ALERT_NAME.format(pid)))
    except OSError:
        pass


def _atomic_write(path, text):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)






def _auto_run_time(data_dir):
    if not data_dir:
        return None
    try:
        with open(os.path.join(data_dir, RUN_NAME), encoding="utf-8") as f:
            return datetime.fromisoformat(f.read().strip())
    except (OSError, ValueError, TypeError):
        return None


def _is_new(ts, run_at):
    """Тревога открыта (или обновлена) в этом запуске или позже; нет времени запуска — новая."""
    if run_at is None:
        return True
    try:
        return datetime.fromisoformat(ts) >= run_at
    except (TypeError, ValueError):
        return True


def _open_alert(journal, rs, now, aid, kind, reason, groups, results, out):
    """Открыть причину тревоги (под замком журнала): запись и файл со всеми причинами. Причина уже
    открыта — ничего не делаем. Печать «ВЛАДЕЛЬЦУ» — в конце запуска."""
    if R.cause_open(rs, R.cause_of(kind)):
        return
    _event(journal, rs, now, ALERT_OPEN, groups[0] if groups else None, note=reason,
           request={"kind": kind, "groups": groups, "results_dir": results})
    _write_alert(results, rs[0]["proposal"], aid, kind, reason, groups, _by_action(journal).get(aid) or rs)


def _report_open(alerts, out):
    """Открытые тревоги: файл пересоздать, если пропал (со всеми причинами); печать ВЛАДЕЛЬЦУ по замене; код 2."""
    by_pid = {}
    for aid, rec, view in alerts:
        by_pid.setdefault(rec["proposal"], []).append((aid, view))
    for pid, items in by_pid.items():
        aid = items[0][0]
        results = (items[0][1].get("request") or {}).get("results_dir")
        if results and not os.path.exists(os.path.join(results, ALERT_NAME.format(pid))):
            try:
                R.write_alert_items(results, pid, aid,
                                    [((v.get("request") or {}).get("kind"), v.get("note")) for _a, v in items],
                                    sorted({g for _a, v in items for g in ((v.get("request") or {}).get("groups") or [])}))
            except OSError:
                pass
        out(OWNER_LINE.format(pid))
    return R.EXIT_ALARM


def _stale_all(journal, now, results, out):
    """Тревоги без Meta по журналу. Под замком журнала."""
    for aid, rs in _by_action(journal).items():
        if not rs:
            continue
        got = _stale_reason(rs, now)
        if got is None:
            continue
        kind, reason = got
        _open_alert(journal, rs, now, aid, kind, reason, sorted(R._groups(rs)), results, out)


def parse_request(raw, stem):
    """(obj, err). Схема заявки: ровно id/kind/proposal, id = имя файла, proposal — одно replace_adset."""
    try:
        obj = IB._parse(raw)
    except Refusal as e:
        return None, str(e)
    if not isinstance(obj, dict):
        return None, "заявка: ожидался объект JSON"
    if set(obj) != REQUEST_KEYS:
        extra = set(obj) - REQUEST_KEYS
        missing = REQUEST_KEYS - set(obj)
        return None, "заявка: лишние ключи {} / отсутствуют {}".format(
            ", ".join(sorted(extra)), ", ".join(sorted(missing)))
    if obj["id"] != stem:
        return None, "id должен равняться имени файла без .json"
    if obj["kind"] != KIND:
        return None, "вид «{}» не принимается: только replace".format(obj["kind"])
    prop = obj["proposal"]
    if not isinstance(prop, dict):
        return None, "proposal: ожидался объект"
    if prop.get("id") != stem:
        return None, "proposal.id должен равняться имени файла без .json"
    try:
        P.validate_proposal(prop)
    except Exception:
        return None, "proposal не проходит проверку предложения"
    if not R.is_replace_prop(prop) or len(prop["actions"]) != 1:
        return None, "в proposal нужно ровно одно действие replace_adset"
    return obj, None





def _suppressed(rs):
    """Подавление: последняя из записей «закрыто с confirmed_off» и «крутится» — закрытие."""
    last = None
    for r in rs:
        ev = r.get("event")
        if ev == GUARD_RUN:
            last = "run"
        elif ev == ALERT_CLOSE and (r.get("request") or {}).get("confirmed_off") is True:
            last = "close"
    return last == "close"


def _covered(rs, now):
    """Охват сторожа: замена с РАЗБОРОМ или без итога — без срока давности; последняя запись работы
    с парой моложе 7 дней; или есть серия сбоев/ожидания; или открыта тревога guard_unread."""
    st = _last_rec(rs, "replace_start")
    if st is not None:
        if _last_rec(rs, "replace_review") is not None or _last_rec(rs, "replace_alarm") is not None:
            return True
        if _last_rec(rs, "replace_done") is None and _last_rec(rs, "replace_rolled_back") is None:
            return True
    last = None
    for r in rs:
        if r.get("event") not in NOT_TOUCH:
            last = E._ts_of(r)
    if last is not None and now - last <= MAX_AGE:
        return True
    if R.guard_series(rs, R.GUARD_FAIL) or R.guard_series(rs, R.GUARD_REVIEW):
        return True
    if any(c == CAP_CAUSE for c, _r, _v in R.open_alerts_of(rs)):
        return True  # открытый лимит расходов держит пару без срока, пока не закроется сторожем
    return any(c == "guard" and (v.get("request") or {}).get("kind") in GUARD_HOLD
               for c, _r, v in R.open_alerts_of(rs))


def _was_running(before):
    """Крутилась ли старая до замены. Нет — только если явно выключено; всё прочее — крутилась."""
    if not isinstance(before, dict):
        return True
    g, c, ads = before.get("group"), before.get("campaign"), before.get("ads")
    if isinstance(g, dict) and g.get("effective_status") in GUARD_OFF:
        return False
    if isinstance(c, dict) and (c.get("effective_status") in GUARD_OFF or c.get("status") in GUARD_OFF):
        return False
    if isinstance(ads, list) and ads and all(
            isinstance(a, dict) and (a.get("effective_status") in GUARD_OFF or a.get("status") in GUARD_OFF)
            for a in ads):
        return False
    return True


def _cands(aid, rs, by_act):
    """Старая и новая группы пары и новые группы более поздних замен, чья старая группа уже в списке."""
    st = _last_rec(rs, "replace_start")
    cands = {str(st["object_id"])}
    new = R._new_id(rs)
    if new:
        cands.add(new)
    t0 = E._ts_of(st)
    changed = True
    while changed:
        changed = False
        for aid2, rs2 in by_act.items():
            st2 = _last_rec(rs2, "replace_start")
            new2 = R._new_id(rs2)
            if aid2 == aid or st2 is None or not new2 or new2 in cands:
                continue
            if str(st2["object_id"]) in cands and E._ts_of(st2) > t0:
                cands.add(new2)
                changed = True
    return cands


class _RO:
    """Для чтения R._read_group/_read_campaign/_read_ads: граф и кабинет замены. Только GET."""

    def __init__(self, graph, account):
        self.graph = graph
        self.account = account


class _GraphSpy:
    """Обёртка графа: при GraphError запоминает её в spy и отдаёт дальше (для отложенной заявки)."""

    def __init__(self, graph, spy):
        self._graph = graph
        self._spy = spy

    def _call(self, name, *args, **kwargs):
        try:
            return getattr(self._graph, name)(*args, **kwargs)
        except GraphError as e:
            self._spy["err"] = e
            raise

    def get(self, *args, **kwargs):
        return self._call("get", *args, **kwargs)

    def get_all(self, *args, **kwargs):
        return self._call("get_all", *args, **kwargs)

    def post(self, *args, **kwargs):
        return self._call("post", *args, **kwargs)


def _why(e):
    return IB.clean(str(getattr(e, "message", e)))


def _past(text, now):
    """Время из Graph в прошлом относительно now. Не разобрано — не в прошлом."""
    try:
        t = R._parse_time(text)
    except ValueError:
        return False
    return t is not None and t.tzinfo is not None and t <= now


def _num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _ended(g, c, now):
    """Срок или бюджет кончился (группа или кампания): не крутится. Дневной бюджет Meta явного признака
    исчерпания не даёт — не гадаем, его тут нет."""
    if _past(g.get("end_time"), now) or _past(c.get("stop_time"), now):
        return True
    for obj in (g, c):
        lt, rem = _num(obj.get("lifetime_budget")), _num(obj.get("budget_remaining"))
        if lt is not None and lt > 0 and rem == 0:
            return True
    return False


def _future(text, now):
    """Время из Graph в будущем относительно now. Не разобрано — не в будущем."""
    try:
        t = R._parse_time(text)
    except ValueError:
        return False
    return t is not None and t.tzinfo is not None and t > now


def _camp_spent_out(ro, camp_id, c, factor):
    """Лимит расходов кампании: spend_cap>0 и сумма insights spend*factor >= spend_cap (минорные единицы).
    factor — money.minor_factor по валюте кабинета. Возвращает (исчерпан, сумма spend, spend_cap)."""
    cap = _num(c.get("spend_cap"))
    if cap is None or cap <= 0:
        return False, None, cap
    rows = E._read(ro.graph.get_all, str(camp_id) + "/insights", {"fields": "spend", "date_preset": "maximum"})
    spent = sum(_num(r.get("spend")) or 0 for r in rows if isinstance(r, dict))
    return round(spent * factor) >= cap, spent, cap


def _cand_read(ro, gid, camp_hint, now, units):
    """(state, info) для одной группы: группа, её кампания и объявления. Ошибка — исключение.
    units — {"confirmed", "factor", "currency"}: при неподтверждённых единицах превышение лимита
    кампании не меняет состояние, а кладёт текст в info["cap"] (тревога spend_cap)."""
    g = R._read_group(ro, gid)
    g.update(E._read(ro.graph.get, gid, {"fields": GUARD_GROUP_FIELDS}))
    camp_id = g.get("campaign_id") or camp_hint
    if not camp_id:
        raise Refusal("кампания группы {} не найдена".format(gid))
    c = R._read_campaign(ro, camp_id)
    c.update(E._read(ro.graph.get, camp_id, {"fields": GUARD_CAMP_FIELDS}))
    ads = R._read_ads(ro, gid)
    cap_out, spent, cap = _camp_spent_out(ro, camp_id, c, units["factor"])
    confirmed = units["confirmed"]
    ended = _ended(g, c, now) or (cap_out and confirmed)
    g_on = g.get("status") == R.ACTIVE
    future = g_on and _future(g.get("start_time"), now)  # ACTIVE со стартом в будущем: не крутится и не на проверке
    ad_on = any(a.get("effective_status") == R.ACTIVE for a in ads)
    ads_bad = any(a.get("status") == R.ACTIVE and a.get("effective_status") in BAD_STATUS for a in ads)
    ads_trans = any(a.get("status") == R.ACTIVE and a.get("effective_status") in GUARD_TRANSIENT
                    for a in ads)
    ads_settle = any(a.get("status") == R.ACTIVE and a.get("effective_status") in SETTLE_EFF for a in ads)
    g_eff = g.get("effective_status")
    camp_on = c.get("status") == R.ACTIVE and c.get("effective_status") == R.ACTIVE
    running = not ended and not future and g_on and g_eff == R.ACTIVE and camp_on and ad_on
    rejected = g_on and (g_eff in BAD_STATUS or ads_bad)
    review = (not ended and not future and g_on and c.get("status") == R.ACTIVE
              and (g_eff in GUARD_TRANSIENT or (g_eff == R.ACTIVE and ads_trans)))
    settle = (not ended and not future and g_on and g_eff == R.ACTIVE and camp_on and not ad_on
              and ads_settle)
    if rejected:
        state = REJECTED
    elif running:
        state = RUNNING
    elif review:
        state = REVIEW
    elif settle:
        state = SETTLE
    else:
        state = NONE
    info = {"status": g.get("status"), "effective_status": g_eff,
            "campaign": "{}/{}".format(c.get("status"), c.get("effective_status")),
            "ads_active": sum(1 for a in ads if a.get("effective_status") == R.ACTIVE),
            "camp": str(camp_id), "camp_status": c.get("status")}
    notes = []
    if future:
        notes.append("start_time в будущем: {}".format(g.get("start_time")))
    if cap_out:
        notes.append("лимит расходов кампании исчерпан")
    if notes:
        info["note"] = "; ".join(notes)
    if cap_out and not confirmed:
        info["cap"] = ("лимит расходов кампании {} исчерпан: insights spend {}, spend_cap {}, валюта {}, "
                       "единицы не подтверждены").format(camp_id, spent, cap, units["currency"] or "—")
    return state, info


def _brief(gid, info):
    if "error" in info:
        return "{} не прочитана ({})".format(gid, info["error"])
    text = "{} status {}, effective {}, кампания {}, активных объявлений {}".format(
        gid, info["status"], info["effective_status"], info["campaign"], info["ads_active"])
    return text + ("; " + info["note"] if info.get("note") else "")


def _activities(graph, account):
    """Активности кабинета (только чтение). Ошибка чтения — исключение."""
    return E._read(graph.get_all, account + "/activities", {"fields": R.ACT_FIELDS, "limit": E.LIST_LIMIT})


def _me(graph):
    """id нашего пользователя или None: не получен — человека не определяем."""
    try:
        return str(E._read(graph.get, "me", {"fields": "id"}).get("id") or "") or None
    except Refusal:
        return None


def _human_act(acts, me, objs, ops, after=None):
    """Самая новая активность из ops по объектам objs (по одному объекту). Человек — actor не пустой,
    не «0» и не me. Возвращает (actor, время) или None; after — только активности позже этого времени."""
    if me is None:
        return None
    for oid in objs:
        best = None
        for a in acts:
            if a.get("event_type") not in ops or str(a.get("object_id")) != str(oid):
                continue
            t = R._parse_time(a.get("event_time"))
            if t is not None and (best is None or t > best[0]):
                best = (t, a)
        if best is None or (after is not None and best[0] <= after):
            continue
        actor = str(best[1].get("actor_id") or "")
        if actor not in ("", "0", me):
            return actor, best[1].get("event_time")
    return None


def _human_off_note(ro, account, infos):
    """G1: группа или кампания PAUSED, и её самая новая активность выключения — человек. Текст или ''."""
    paused = []
    for gid, info in infos.items():
        if info.get("status") == "PAUSED":
            paused.append(gid)
        if info.get("camp_status") == "PAUSED" and info.get("camp"):
            paused.append(info["camp"])
    if not paused:
        return ""
    try:
        me = _me(ro.graph)
        acts = _activities(ro.graph, account)
    except Exception:
        return ""
    got = _human_act(acts, me, paused, HUMAN_OPS)
    if got is None:
        return ""
    return ("; выключил человек (actor {}, {}), не инструмент: включите в Ads Manager или закройте "
            "alert-close --confirm-none-running").format(got[0], got[1])


def _read_once(aid, rs, by_act, cfg, make, now):
    """Одно живое чтение пары (только GET). Превышение лимита при неподтверждённых единицах — в
    info[CAP_KEY] (состояние пары не меняется). Остальное — _read_core."""
    capbox = []
    state, infos, reason = _read_core(aid, rs, by_act, cfg, make, now, capbox)
    if capbox:
        infos = dict(infos)
        infos[CAP_KEY] = capbox[0]
    return state, infos, reason


def _read_core(aid, rs, by_act, cfg, make, now, capbox):
    """Порядок: rejected, running, unread, review, none. capbox — список для текста превышения."""
    st = _last_rec(rs, "replace_start")
    if st is None:
        return UNREAD, {}, "замена не начата"
    try:
        if cfg is None:
            raise Refusal("нет config")
        client = cfg.get("clients", {}).get(st.get("client"))
        if client is None:
            raise Refusal("клиент «{}» не найден в config".format(st.get("client")))
        if access_expired(st.get("client"), client, now):
            raise Refusal("срок разового клиента «{}» вышел".format(st.get("client")))
        if make is None:
            raise Refusal("нет фабрики чтения Meta")
        ro = _RO(make(False), st["account"])
        acc = E._read(ro.graph.get, st["account"], {"fields": GUARD_ACC_FIELDS})
    except Exception as e:
        return UNREAD, {}, "Meta не прочитана: " + _why(e)
    code = acc.get("account_status")
    if code is None:
        note = "account_status Meta не отдала; "
    elif code in ACCOUNT_OFF:
        return NONE, {}, "кабинет отключён/долг: account_status={}".format(code)
    else:
        note = ""
    cap, spent = _num(acc.get("spend_cap")), _num(acc.get("amount_spent"))
    confirmed = cfg.get("spend_units_confirmed") is True
    if cap is not None and cap > 0 and spent is not None and spent >= cap:
        if confirmed:
            return NONE, {}, ("лимит расходов кабинета исчерпан (amount_spent {}, spend_cap {})").format(
                acc.get("amount_spent"), acc.get("spend_cap"))
        capbox.append("лимит расходов кабинета исчерпан: amount_spent {}, spend_cap {}, валюта {}, единицы не "
                      "подтверждены".format(acc.get("amount_spent"), acc.get("spend_cap"),
                                            acc.get("currency") or "—"))
    units = {"confirmed": confirmed, "factor": M.minor_factor(acc.get("currency")),
             "currency": acc.get("currency")}
    camp_hint = (st.get("request") or {}).get("campaign")
    cands = sorted(_cands(aid, rs, by_act))
    states, infos = {}, {}
    for gid in cands:
        try:
            state, info = _cand_read(ro, gid, camp_hint, now, units)
        except Exception as e:
            state, info = UNREAD, {"error": _why(e)}
        states[gid], infos[gid] = state, info
    for gid in cands:
        if infos[gid].get("cap"):
            capbox.append(infos[gid].pop("cap"))
    vals = set(states.values())
    if REJECTED in vals:
        return REJECTED, infos, note + "отклонено Meta: " + _groups_text(infos)
    if RUNNING in vals:
        return RUNNING, infos, note + "крутится: " + _groups_text(infos)
    bad = [g for g in cands if states[g] == UNREAD]
    if bad:
        return UNREAD, infos, note + "не прочитано: " + ", ".join(bad) + "; " + _groups_text(infos)
    if REVIEW in vals:
        return REVIEW, infos, note + "на проверке у Meta: " + _groups_text(infos)
    if SETTLE in vals:
        return SETTLE, infos, note + "Meta не обновила объявления после паузы: " + _groups_text(infos)
    return NONE, infos, (note + "ни одна группа не крутится: " + _groups_text(infos)
                         + _human_off_note(ro, st["account"], infos))


def _read_state(aid, rs, by_act, cfg, make, now, clock, sleep, retries=READ_RETRIES):
    """Живое состояние пары, только чтение: (state, info, reason). state — running, rejected, review,
    none, unread. При unread повтор до retries раз с паузой READ_RETRY_SEC."""
    for n in range(retries + 1):
        res = _read_once(aid, rs, by_act, cfg, make, now)
        if res[0] != UNREAD or n == retries:
            return res
        sleep(READ_RETRY_SEC)


def _groups_text(info):
    return "; ".join(_brief(g, i) for g, i in sorted(info.items())) or "нет данных"


class _Ctx:
    def __init__(self, cfg, aq, token_file, key, paperclip_opener, opener, now, out, journal,
                 clock=None, sleep=None, graph_factory=None, direct=None):
        self.graph_factory = graph_factory
        self.clock = clock
        self.sleep = sleep
        self.cfg = cfg
        self.aq = aq
        self.token_file = token_file
        self.key = key
        self.paperclip_opener = paperclip_opener
        self.opener = opener
        self.now = now
        self.out = out
        self.journal = journal
        self.seen_path = os.path.join(cfg["data_dir"], SEEN_NAME)
        self.states, self.seen_bad = IB.read_seen_lenient(self.seen_path)  # битый auto.seen — не падаем (П.6б)
        self.finished = set()  # заявки с итогом в этом запуске: «замена больше 6 часов» им не шлём (П.4)
        self.overdue_due = []  # проверка просрочки — после доведения замен этого запуска (П.4)
        self.results = aq["results_dir"] if aq else None
        self.alarm = False
        self.owner = False  # тревога владельцу (открыта в этом запуске): код 2
        self.no_alive = False  # отметка auto.alive не обновлена (Meta не читается): код 2
        self.nometa = False  # Meta не читается в этом запуске (держит заявки)
        self.waiting = False  # сторож ждёт (сбой чтения, модерация): код 4, если нет тревог
        self.direct = direct if direct is not None else {}  # прямые тревоги запуска: ключ -> текст
        self.blind = False  # пульс guard.ok не пишем: сбой сторожа, unread, журнал занят, пара изменилась
        self.key_bad = False  # ключ Paperclip не читается: приёмку не спрашиваем, запись — PC_KEY
        self.accept_state, self.accept_msg = ACC_NONE, ""  # исход последней приёмки (см. accept)
        self.resolved = {}  # ключ тревоги -> текст «Восстановилось»: тревоги, которые закрыл сам запуск/сторож
        self.alarm_nometa = False  # тревога «Meta не читается» в этом запуске
        self.blind_seen = False  # в этом запуске заявка упёрлась в сбой Meta: отметку сбоя не снимаем
        self.blind_cause = TX.meta_cause(None)  # причина сбоя Meta для текста тревоги

    def blind_tick(self):
        """Сбой чтения Meta: отсчёт от первого сбоя; по порогу — тревога (direct nometa)."""
        due, since = _nometa_tick(self.cfg["data_dir"], self.now, _replace_busy(self.journal, self.now))
        if due:
            self.alarm_nometa = True
            self.owner = True
            self.direct["nometa"] = TX.nometa_alarm(since.strftime("%d.%m %H:%M"), self.blind_cause)
            self.out("Meta не читается дольше порога")

    def meta_seen(self):
        """Meta прочитана (группы тоже): отметка сбоя снимается; если тревога была — ключ в resolved."""
        if self.blind_seen:
            return
        if _nometa_clear(self.cfg["data_dir"]):
            self.resolved["nometa"] = TX.recovered()

    def factory(self, client_key):
        def make(allow_post):
            if self.graph_factory is not None:  # подмена для тестов; в проде не задаётся
                return self.graph_factory(allow_post)
            client = self.cfg["clients"].get(client_key)
            if client is None:
                raise Refusal("клиент не найден в config")
            if client.get("type") == "one_off":
                path = client["token_file"]
            else:
                if not self.token_file:
                    raise Refusal("нужен --token-file")
                path = self.token_file
            return Graph(read_token(path), version=self.cfg["api_version"], allow_post=allow_post,
                         opener=self.opener)
        return make

    def name_for(self, stem, sha):
        """Имя результата: stem, если у id нет готового ответа с другим содержимым, иначе с суффиксом."""
        if any(k[0] == stem and v == "done" and k[1] != sha for k, v in self.states.items()):
            return "{}-povtor-{}".format(stem, sha[:8])
        return stem

    def write(self, name, stem, status, lines, prop=None, sha=None):
        head = ["заявка replace: " + IB.clean(stem), "статус: " + status]
        if prop is not None:
            head.append("задача: " + IB.clean(str(prop.get("issue", ""))))
        body = IB._cap([IB.clean(x) for x in lines])
        md = "\n".join(head) + "\n\n```\n" + "\n".join(body) + "\n```\n"
        data = {"id": stem, "kind": KIND, "status": status, "lines": body}
        js = json.dumps(data, ensure_ascii=False, indent=1) + "\n"
        IB._write_pair(self.results, name, md, js)

    def finish(self, stem, sha, status, lines, prop=None, text=None):
        """Окончательный исход: результат, запись исхода (сообщение владельцу), отметка в auto.seen.
        Код 2 даёт всё, кроме ГОТОВО. Текст — по статусу, если не задан явно."""
        if text is None and status == ST_ALARM:
            text = ""  # тревога журнала и есть сообщение: второго текста нет, заявка закрыта
        elif text is None and status == ST_REVIEW:
            text = self._review_text(stem)  # П.4: текст по факту чтения обеих групп (только GET)
        elif text is None:
            text = {ST_OK: TX.done, ST_ROLLED: TX.rolled}.get(status, TX.refused_other)(stem)
        self.write(self.name_for(stem, sha), stem, status, lines, prop, sha)
        self.qappend({"k": "outcome", "id": stem, "sha": sha, "status": status, "text": text,
                      "at": self.now.isoformat()})
        self._remember_file(stem, sha)
        if self.seen_bad is None:
            IB._append_seen(self.seen_path, stem, sha, "done")
        self.states[(stem, sha)] = "done"
        self.finished.add(stem)
        if status != ST_OK:
            self.owner = True
        self.out("{}: {}".format(stem, status))

    def _review_text(self, pid):
        """П.4: итог РАЗБОР по факту — чтение обеих групп, только GET. Нет замены или чтение не вышло — «не прочитано»."""
        rs = _by_action(self.journal).get(pid + "#1") or []
        st = _last_rec(rs, "replace_start")
        if st is None:
            return TX.review_fact(pid, "unread")
        prop = st["request"]["proposal"]
        try:
            graph = self.factory(prop["client"])(False)
            state = review_state(graph, prop["account"], str(st["object_id"]), R._new_id(rs))
        except Exception:  # noqa: BLE001 — чтение не вышло: факт неизвестен, текст об этом
            state = "unread"
        none_alarm = any((view.get("request") or {}).get("kind") in ("guard_none", "none_active")
                         for _c, _rec, view in R.open_alerts_of(rs))  # тревога «ни одна не крутится» открыта
        return TX.review_fact(pid, state, none_alarm)

    def qappend(self, rec):
        """Запись учёта заявок (auto.queue.jsonl): дозапись с fsync; ошибка диска — наверх (сбой диска)."""
        AQUEUE.append(self.cfg["data_dir"], rec)

    def _settle(self, pid, sha, raw, oc):
        """Замена по id уже в журнале с итогом oc, а учёт не дописан. Тот же запрос (тот же хэш предложения) —
        исход журнала; новая версия с тем же id — ОТКАЗ «подайте с новым номером» (новой замены по id нет)."""
        same = False
        try:
            obj, _err = parse_request(raw, pid)
            rec = _started_rec(self.journal, pid + "#1")
            same = obj is not None and rec is not None and rec.get("hash") == P._hash(obj["proposal"])
        except Exception:  # noqa: BLE001 — без разбора запрос считаем новым: отказ, а не молчание
            same = False
        if same:
            self.finish(pid, sha, oc, ["исход из журнала"])
        else:
            self.finish(pid, sha, ST_REFUSED, ["по этому id замена уже была, новая версия не делается"],
                        text=TX.refused_repeat(pid))

    def _open(self, pid):
        ent = AQUEUE.states(AQUEUE.read(self.cfg["data_dir"])).get(pid)
        return bool(ent and ent["open"])

    def _qsha(self, pid, default):
        ent = AQUEUE.states(AQUEUE.read(self.cfg["data_dir"])).get(pid)
        return ent["sha"] if ent and ent.get("sha") else default

    def _reason(self, stem, sha, cat, phrase):
        """Причина заявки в учёт (auto.queue.jsonl), только при изменении (П.2)."""
        AQUEUE.reason_put(self.cfg["data_dir"], stem, sha, cat, phrase, self.now)

    def _reason_text(self, pid, sha):
        """Текст причины для отказа по сроку — из учёта по приоритету (П.2)."""
        return AQUEUE.reason_text(AQUEUE.read(self.cfg["data_dir"]), pid, sha)

    def closed(self, stem, sha):
        """Пара (stem, sha) закрыта исходом: в учёте или в auto.seen. Исход в учёте, а в auto.seen нет —
        дописываем done (если файл читается). Закрытая заявка не заменяется (П.1)."""
        if (stem, sha) in AQUEUE.closed_pairs(AQUEUE.read(self.cfg["data_dir"])):
            if self.states.get((stem, sha)) != "done" and self.seen_bad is None:
                IB._append_seen(self.seen_path, stem, sha, "done")
                self.states[(stem, sha)] = "done"
            return True
        return self.states.get((stem, sha)) == "done"

    def key_alarm(self, bad, err=None):
        """Ключ Paperclip не читается: первый сбой пишется в auto.deferred.json; KEY_WAIT подряд — системная
        тревога. Ключ прочитан — запись снимаем."""
        data = self.cfg["data_dir"]
        d = _read_deferred(data)
        if not bad:
            if PC_KEY in d:
                del d[PC_KEY]
                _write_deferred(data, d)
            return
        self.out(PC_KEY_TEXT + str(err))
        ent = d.get(PC_KEY) if isinstance(d.get(PC_KEY), dict) else {}
        since = _parse_dt(ent.get("since")) or self.now
        if not ent:
            d[PC_KEY] = {"since": since.isoformat()}
            _write_deferred(data, d)
        if self.now - since >= KEY_WAIT:
            self.direct["paperclip_key"] = TX.paperclip_key(since.strftime("%d.%m %H:%M"))
            self.owner = True

    def _week_of(self, raw, stem):
        """Недельный лимит группы заявки: момент снятия (после now) или None. Ошибка разбора — None."""
        if raw is None:
            return None
        try:
            obj, _err = parse_request(raw, stem)
            if obj is None:
                return None
            until = R.week_until(self.journal.records(), str(obj["proposal"]["actions"][0]["object_id"]))
        except Exception:  # noqa: BLE001 — только совет: без него срок и исходы идут как обычно
            return None
        return until if until is not None and until > self.now else None

    def flush_overdue(self):
        """П.4: «замена больше 6 часов» — после замен этого запуска; не шлём, если итог уже записан или в этом запуске."""
        for pid, e in self.overdue_due:
            if pid in self.finished or not self._open(pid):
                continue
            self._overdue(pid, e)
        self.overdue_due = []

    def _overdue(self, pid, e):
        """Замена начата и не закончена 6 ч — одно сообщение; срок на начатую замену не действует."""
        aid = pid + "#1"
        if e["overdue"] or _outcome(self.journal, aid) is not None:
            return
        rec = _started_rec(self.journal, aid)
        t = E._ts_of(rec) if rec is not None else None
        if t is None or self.now - t < AQUEUE.OVERDUE:
            return
        self.qappend({"k": "overdue", "id": pid, "sha": e["sha"], "at": self.now.isoformat(),
                      "text": TX.overdue(pid)})
        self.owner = True
        self.out("{}: замена идёт больше 6 часов".format(pid))

    def _closed_file(self, stem, sha, mt, mark):
        """Закрытый номер лежит в папке. Первый раз — молча запоминаем время изменения. Новая подача —
        файл пропадал (gone) или у него другое время изменения: один ответ «подайте с новым номером»."""
        at = self.now.isoformat()
        mt = mt.isoformat() if isinstance(mt, datetime) else str(mt)  # время изменения — строкой (учёт — JSON)
        if mark is None:
            self.qappend({"k": "fileseen", "id": stem, "sha": sha, "mt": mt, "at": at})
            return
        if mark["k"] == "fileseen" and mark.get("mt") == mt:
            return
        self.qappend({"k": "repeat", "id": stem, "sha": sha, "at": at, "text": TX.repeat_answer(stem)})
        self.qappend({"k": "fileseen", "id": stem, "sha": sha, "mt": mt, "at": at})
        self.out("{}: повторная подача закрытого номера".format(stem))

    def _remember_file(self, stem, sha):
        """Закрытие в этом запуске: файл заявки (если лежит) запоминаем с временем изменения — для повторной подачи."""
        path = os.path.join(self.cfg["auto_queue"]["requests_dir"], stem + ".json")
        try:
            mt = datetime.fromtimestamp(os.stat(path).st_mtime, timezone.utc)
        except OSError:
            return
        self.qappend({"k": "fileseen", "id": stem, "sha": sha, "mt": mt.isoformat(), "at": self.now.isoformat()})

    def _closed_gone(self, present):
        """Закрытый файл, который был на месте, пропал или заменён другим: отметка gone (повтор — по ней)."""
        marks = AQUEUE.file_marks(AQUEUE.read(self.cfg["data_dir"]))
        for (pid, sha), mark in sorted(marks.items(), key=lambda kv: str(kv[0])):
            if mark["k"] != "fileseen":
                continue
            cur = present.get(pid)
            if cur is not None and cur[0] is None:
                continue  # файл есть, но не читается: не считаем пропавшим
            if cur is not None and hashlib.sha256(cur[0]).hexdigest() == sha:
                continue
            self.qappend({"k": "gone", "id": pid, "sha": sha, "at": self.now.isoformat()})

    def intake(self, requests_dir, replace_on):
        """Учёт заявок до ключа, сети и лимитов (ТЗ раздел 2). Новый шаг файла — seen (T0 не сдвигается).
        Без замены: файла нет — «заявка убрана»; недельный лимит позже срока — «подайте после»;
        срок 50 ч от T0 — «не выполнена». Замена начата — срок не действует, через 6 ч overdue."""
        data = self.cfg["data_dir"]
        present = _present(requests_dir)
        marks = AQUEUE.file_marks(AQUEUE.read(data))
        for stem, (raw, mt) in sorted(present.items()):
            if raw is None:
                continue
            sha = hashlib.sha256(raw).hexdigest()
            if self.closed(stem, sha):  # Д: закрытый номер — молча, кроме новой подачи (ответ один раз)
                self._closed_file(stem, sha, mt, marks.get((stem, sha)))
                continue
            if _started(self.journal, stem + "#1"):
                continue
            ent = AQUEUE.states(AQUEUE.read(data)).get(stem)
            if self.seen_bad is None and (ent is None or (ent["open"] and sha not in ent["shas"])
                                          or (not ent["open"] and ent["sha"] != sha)):
                # первый замеченный шаг: T0 = этот запуск (время файла не берём: срок от первого seen)
                self.qappend({"k": "seen", "id": stem, "sha": sha, "at": self.now.isoformat()})
        self._closed_gone(present)
        for pid, e in sorted(AQUEUE.states(AQUEUE.read(data)).items()):
            if not e["open"] or e["t0"] is None:
                continue
            if pid in present and present[pid][0] is None:
                continue  # файл нечитаемый: исход даёт проход по файлам (одно сообщение)
            if _started(self.journal, pid + "#1"):
                oc = _outcome(self.journal, pid + "#1")
                if oc is not None:  # замена уже с итогом в журнале, учёт не дописан: исход сейчас
                    self._settle(pid, e["sha"], present[pid][0], oc)
                else:
                    self.overdue_due.append((pid, e))  # проверка — после доведения (П.4)
                continue
            if not replace_on:
                self._reason(pid, e["sha"], "blocker", "выключено")
            if pid not in present:
                self.finish(pid, e["sha"], ST_REFUSED, ["заявка убрана: файла нет"],
                            text=TX.refused_removed(pid))
                continue
            week = self._week_of(present[pid][0], pid)
            if week is not None and week > e["t0"] + AQUEUE.DEADLINE:
                self.finish(pid, e["sha"], ST_REFUSED, ["недельный лимит, подайте после " + week.strftime("%d.%m.%Y")],
                            text=TX.refused_week(pid, week.strftime("%d.%m.%Y")))
                continue
            if self.now >= e["t0"] + AQUEUE.DEADLINE:
                phrase = self._reason_text(pid, e["sha"])
                self.finish(pid, e["sha"], ST_REFUSED, ["срок 50 ч истёк, последняя причина: " + phrase],
                            text=TX.refused_deadline(pid, phrase))




    def resume_one(self, aid, pid, st):
        lines = []
        try:
            rc = R.resume(aid, self.cfg, self.journal, self.factory(st["request"]["proposal"]["client"]),
                          True, self.now, out=lines.append, clock=self.clock, sleep=self.sleep)
        except (Refusal, GraphError, Exception) as e:
            msg = IB.clean(str(getattr(e, "message", e)))
            if "открытая тревога" not in msg:  # тревога кабинета уже доставляется — не считаем
                self._reason(pid, self._qsha(pid, st["hash"]), "blocker", TX.reason_phrase(msg, _graph_code(None, e)))
            self.out("{}: {}".format(pid, ST_LATER))  # причина — в журнале; ведём следующий запуск
            return 0
        status = _outcome(self.journal, aid)
        if rc == R.EXIT_ALARM or status == ST_ALARM:
            self.alarm = True
            self.out("{}: {}".format(pid, ST_ALARM))
            if status == ST_ALARM and self._open(pid):  # заявка закрывается без текста (тревога журнала)
                self.finish(pid, self._qsha(pid, st["hash"]), ST_ALARM, lines)
            return R.EXIT_ALARM
        if status is None:
            self.out("{}: {}".format(pid, ST_LATER))
            return 0
        self.finish(pid, self._qsha(pid, st["hash"]), status, lines)
        return 0


    def accept(self, prop, ph):
        """Приёмка Paperclip: Accepted, либо None и исход в accept_state/accept_msg:
        ACC_DENIED (явный отказ), ACC_UNAVAILABLE (Paperclip недоступен, ключ не читается), ACC_NONE (приёмки нет).
        Ничего не пишет."""
        self.accept_state, self.accept_msg = ACC_NONE, ""
        if self.key_bad:
            self.accept_state, self.accept_msg = ACC_UNAVAILABLE, "ключ Paperclip не читается"
            return None
        try:
            client = A.Client(self.key, opener=self.paperclip_opener)
            return A.check(client, prop, ph, self.now,
                           company_id=self.cfg.get("paperclip_company_id"),
                           teamlead_id=self.cfg.get("paperclip_teamlead_id"))
        except A.Rejected as e:
            self.accept_state, self.accept_msg = ACC_DENIED, IB.clean(e.why or str(e))
        except A.Unavailable as e:
            self.accept_state, self.accept_msg = ACC_UNAVAILABLE, IB.clean(str(e))
        except Refusal as e:
            self.accept_state, self.accept_msg = ACC_NONE, IB.clean(str(e))
        return None


    def _unaccepted(self, stem, sha, prop, ph):
        """Приёмки нет (accept вернул None). Явный отказ — ОТКАЗ сразу; Paperclip недоступен или приёмки
        нет — заявка ждёт до срока с причиной."""
        state, msg = self.accept_state, self.accept_msg
        if state == ACC_DENIED:
            self.finish(stem, sha, ST_REFUSED, ["отказ приёмки: " + msg], prop,
                        text=TX.refused_accept(stem))
            return 0, True
        if state == ACC_UNAVAILABLE:
            return self.wait(stem, sha, prop, PAPERCLIP_TEXT + msg, status=ST_WAIT, cat="paperclip")
        aged = "старше 48" in msg  # приёмка была и состарилась: причина — последняя помеха до старения
        return self.wait(stem, sha, prop, "приёмки нет: " + msg, status=ST_WAIT,
                         cat="aged" if aged else "noacc")



    def _spy_factory(self, client_key, spy):
        """Фабрика графа для замены: запоминает GraphError в spy (отложенная заявка)."""
        make = self.factory(client_key)

        def wrapped(allow_post):
            try:
                g = make(allow_post)
            except GraphError as e:
                spy["err"] = e
                raise
            return _GraphSpy(g, spy)
        return wrapped

    def new_one(self, stem, raw, sha, obj, prop, ph):
        """Новая заявка с приёмкой. Возвращает (код, занимает ли лимит max_per_run).
        Отказ замены, который не сделал замену, — ожидание до срока, а не исход."""
        aid = "{}#1".format(prop["id"])
        lines = []
        acc = self.accept(prop, ph)
        if acc is None:  # приёмки нет: ждём, явный отказ — ОТКАЗ
            return self._unaccepted(stem, sha, prop, ph)
        self._reason(stem, sha, "accepted", "")
        if self.closed(stem, sha):  # П.1: закрытый исход (учёт или auto.seen) — замены нет, ни в каком случае
            return 0, False
        spy = {}
        try:
            rc = R.run(prop, ph, self.cfg, self.journal, self._spy_factory(prop["client"], spy), True,
                       self.now, out=lines.append, approve=lambda p, s, n: acc, clock=self.clock,
                       sleep=self.sleep)
        except (Refusal, GraphError) as e:
            msg = IB.clean(str(getattr(e, "message", e)))
            if _started(self.journal, aid):  # пошла: дальше ведёт resume
                self.write(self.name_for(stem, sha), stem, ST_LATER, [msg], prop, sha)
                self.out("{}: {}".format(stem, ST_LATER))
                return 0, True
            code = _graph_code(spy, e)
            if code is None and (spy.get("err") is not None or not isinstance(e, Refusal)):
                code = 0  # сеть или ответ Meta без кода: «сеть или сбой Meta» (сбой чтения — тоже слепота)
            return self.wait(stem, sha, prop, msg, code=code)
        except Exception as e:  # внутренняя ошибка: заявка ждёт до срока; запись на диск — сбой диска
            if isinstance(e, OSError):
                raise
            return self.wait(stem, sha, prop, "внутренняя ошибка: " + type(e).__name__)
        status = _outcome(self.journal, aid)
        if rc == R.EXIT_ALARM or status == ST_ALARM:
            self.alarm = True
            self.finish(stem, sha, ST_ALARM, lines, prop)  # исход без текста: тревога журнала — сообщение
            return R.EXIT_ALARM, True
        self.meta_seen()  # замена дошла до журнала: Meta читается
        if status is None:  # replace_start есть, итога нет: продолжит следующий запуск
            self.write(self.name_for(stem, sha), stem, ST_LATER, lines, prop, sha)
            self.out("{}: {}".format(stem, ST_LATER))
            return 0, True
        self.finish(stem, sha, status, lines, prop)
        return 0, True

    def wait(self, stem, sha, prop, text, code=None, status=ST_LATER, cat=None):
        """Заявка ждёт, исхода нет: последняя причина (фраза) — для текста отказа по сроку.
        Сбой Meta (токен, сеть, код Graph) — отсчёт слепоты (тревога через 2 часа)."""
        if code is not None and (code == 0 or code in TOKEN_CODES or 200 <= code < 300):
            self.blind_seen = True
            self.blind_cause = TX.meta_cause(code or None)
            self.blind_tick()
        self._reason(stem, sha, cat or "blocker", TX.reason_phrase(text, code))
        self.write(self.name_for(stem, sha), stem, status, [text], prop, sha)
        self.out("{}: {}".format(stem, status))
        return 0, False


    def _rctx(self, prop, ph, aid, st, graph):
        """Контекст замены только для чтения и своей паузы (без приёмки и записей в журнал по старту)."""
        clock = self.clock if self.clock is not None else E._default_clock(self.now)
        rc = R._Ctx(prop, ph, aid, self.cfg, self.journal, graph, None, True, self.now, self.out,
                    clock, (st or {}).get("accepted_by"), sleep=self.sleep or time.sleep,
                    window=False)
        rc.client = get_client(self.cfg, prop["client"])
        req = st["request"]
        rc.before = st["before"]
        rc.expected = req["expected"]
        rc.camp = req["campaign"]
        rc.marker = req["marker"]
        return rc

    def _gate(self, rc, old, new, valid):
        """Можно ли поставить СВОЮ новую на паузу: None — можно, иначе причина (тревога)."""
        if self.cfg.get("live") is not True:
            return "live не true"
        if not valid:
            return "срок метки истёк"
        if self.journal.stopped(rc.ckey):
            return "есть STOP-файл"
        try:
            require_writable(self.cfg, rc.ckey, rc.account, self.now)
        except Refusal as e:
            return str(e)
        camp = str(rc.camp) if rc.camp else ""
        parents = set()
        try:
            prot = E._protected_set(rc.graph, rc.account, rc.client, out=lambda _s: None, live=True,
                                    parents=parents)
        except (Refusal, GraphError):
            return "защита группы не проверена"
        if {old, camp} & (prot | parents):
            return "группа {} или её кампания защищена".format(old)
        return None

    def _pause_own(self, rc, old, new, valid):
        """Пауза своей новой при разрешении _gate. Текст для тревоги."""
        gate = self._gate(rc, old, new, valid)
        if gate is not None:
            return "пауза новой не сделана: " + gate
        try:
            R._pause_new(rc, new)
            return "новая {} поставлена на паузу".format(new)
        except (R._Alarm, Refusal, GraphError) as e:
            return "пауза новой не подтвердилась ({}): проверьте в Ads Manager".format(
                getattr(e, "message", e))

    def _fail(self, rs, now, old):
        _event(self.journal, rs, now, CHECK_FAILED, old, note="чтение Meta не удалось")

    def recheck(self, aid, rs, now):
        """Отложенная сверка новой (5 мин, 1 ч, 24 ч). Только читает; пауза своей новой — только
        при двух ACTIVE, живом разрешении и непросроченной метке. Расхождение и просрочка — тревога
        причины sverka. Метки replace_recheck пишутся ПОСЛЕДНИМИ: упала запись — метка не пройдена."""
        marks = _due_marks(rs, now)
        if not marks:
            return
        last = marks[-1]
        t0 = E._ts_of(_last_rec(rs, "replace_done"))
        valid = now - t0 <= VALID_UNTIL[last]
        st = _last_rec(rs, "replace_start")
        prop, ph = st["request"]["proposal"], st["hash"]
        pid = prop["id"]
        old = str(st["object_id"])
        try:
            rc = self._rctx(prop, ph, aid, st, self.factory(prop["client"])(True))
            new = R._new_id(rs)
            if not new:
                raise Refusal("в журнале нет новой группы")
            g_old = R._read_group(rc, old)
            g_new = R._read_group(rc, new)
            new_on = g_new.get("status") == R.ACTIVE
            mism = R._new_mismatch(rc, new, R.ACTIVE) if new_on else []
            bad = _bad_status(g_new, R._read_ads(rc, new))
        except (Refusal, GraphError):
            self._fail(rs, now, old)
            self.out("{}: сверка не прочитана, повторю в следующий запуск".format(pid))
            return
        old_on = g_old.get("status") == R.ACTIVE
        disc = []
        if old_on and new_on:
            disc.append("обе группы ACTIVE: старая {} и новая {}".format(old, new))
        if new_on and mism:
            disc.append("новая группа {} расходится с ожидаемым: {}".format(new, ", ".join(mism)))
        disc += bad
        note = ": расхождение" if disc else " без расхождений"
        if not disc and valid:
            self._marks(rc, new, marks, note)
            self.out("{}: сверка {} без расхождений".format(pid, ",".join(marks)))
            return
        groups = sorted({old, new})
        if disc:
            paused = "пауза новой не нужна"
            if old_on and new_on:
                paused = self._pause_own(rc, old, new, valid)
            reason = "; ".join(disc) + "; " + paused
            rc.write("replace_review", old, note=reason)
            self.write("{}-sverka-{}".format(pid, last), pid, ST_REVIEW, disc + [paused], prop, ph)
            kind, status = "sverka", ST_REVIEW
            human = self._human_budget(rc, rs, new, mism, disc, now)
            if human is not None:
                kind, reason = "human_budget", human
        else:
            reason = SROK_TEXT.format(last)
            self.write("{}-sverka-{}".format(pid, last), pid, ST_ALARM, [reason], prop, ph)
            kind, status = "srok", ST_ALARM
        self._recheck_alert(aid, rs, now, kind, reason, groups)
        self._marks(rc, new, marks, note)
        self.out("{}: {}".format(pid, status))

    def _marks(self, rc, new, marks, note):
        for m in marks:
            rc.write(RECHECK_EVENT, new, request={"mark": m}, note="сверка" + note)

    def _human_budget(self, rc, rs, new, mism, disc, now):
        """G2: единственное расхождение — бюджет новой, и её самая новая активность бюджета после
        replace_done сделал человек: текст причины, иначе None."""
        if len(disc) != 1 or not mism or not set(mism) <= BUDGET_FIELDS:
            return None
        t0 = E._ts_of(_last_rec(rs, "replace_done"))
        try:
            acts = _activities(rc.graph, rc.account)
            me = _me(rc.graph)
        except Refusal:
            return None
        found = [g for g in (_human_act(acts, me, [oid], HUMAN_BUDGET_OPS, after=t0)
                             for oid in [new] + ([str(rc.camp)] if rc.camp else [])) if g is not None]
        if not found:
            return None
        got = max(found, key=lambda g: R._parse_time(g[1]))
        return "бюджет поменял человек (actor {}, {}): {}".format(got[0], got[1], disc[0])

    def _recheck_alert(self, aid, rs, now, kind, reason, groups):
        """Причина sverka не открыта — открыть; открыта — replace_alert_update (если текст новый;
        в note старая причина и новая). Вид sverka не понижается до human_budget."""
        rec, view = _cause(rs, "sverka")
        self.owner = True
        if rec is None:
            _open_alert(self.journal, rs, now, aid, kind, reason, groups, self.results, self.out)
            return
        old_note = view.get("note") or ""
        if reason in old_note:
            return
        if kind == "human_budget":
            kind = (view.get("request") or {}).get("kind") or "sverka"
        note = old_note + " / " + reason
        _event(self.journal, rs, now, ALERT_UPDATE, groups[0] if groups else None, note=note,
               request={"kind": kind, "groups": groups, "results_dir": self.results})
        _write_alert(self.results, rs[0]["proposal"], aid, kind, note, groups, self._refresh(aid, rs))

    def owner_watch(self, aid, rs, now):
        """Наблюдение владельца: замена без replace_done после паузы старой (окно 48 ч)."""
        if not _owner_candidate(rs, now):
            return
        st = _last_rec(rs, "replace_start")
        po = _last_rec(rs, "replace_pause_old_intent")
        prop, ph = st["request"]["proposal"], st["hash"]
        old = str(st["object_id"])
        new = R._new_id(rs)
        try:
            rc = self._rctx(prop, ph, aid, st, self.factory(prop["client"])(True))
            g_old = R._read_group(rc, old)
            g_new = R._read_group(rc, new) if new else {}
        except (Refusal, GraphError):
            self._fail(rs, now, old)
            return  # не прочитали: повторим в следующий запуск, тревоги пока нет
        _event(self.journal, rs, now, WATCH_READ, old, note="наблюдение прочитано")
        old_on = g_old.get("status") == R.ACTIVE
        new_on = g_new.get("status") == R.ACTIVE
        if old_on and new_on:
            if now - E._ts_of(st) <= OWNER_START_PAUSE:
                paused = self._pause_own(rc, old, new, True)
            else:
                paused = "старт старше часа: пауза не делается"
            kind = "both_active"
            reason = "обе группы ACTIVE: старая {} и новая {}; {}".format(old, new, paused)
        elif (not old_on and not new_on and now - E._ts_of(po) >= OWNER_QUIET
              and not _guard_alert_since(rs, E._ts_of(po))):
            kind = "none_active"
            reason = ("ни одна группа не ACTIVE дольше 30 минут после паузы старой "
                      "(старая {}: {}, новая {}: {})".format(old, g_old.get("status"), new or "—",
                                                              g_new.get("status")))
        else:
            return
        groups = sorted({old} | ({new} if new else set()))
        if not R.cause_open(rs, "watch"):
            _open_alert(self.journal, rs, now, aid, kind, reason, groups, self.results, self.out)
            self.owner = True

    def _live(self, aid, rs, by_act, now):
        """Живое состояние пары (только чтение) через фабрику сторожа."""
        try:
            st = _last_rec(rs, "replace_start")
            make = self.factory(st["request"]["proposal"]["client"]) if st is not None else None
        except Exception:
            make = None
        clock = self.clock if self.clock is not None else E._default_clock(now)
        return _read_state(aid, rs, by_act, self.cfg, make, now, clock, self.sleep or time.sleep)

    def _guard_read(self, aid, rs, by_act, now):
        """(state, info, reason) для пары в охвате; None — не в охвате или не крутилась до замены."""
        st = _last_rec(rs, "replace_start")
        if st is None or not _covered(rs, now) or not _was_running(st.get("before")):
            return None
        return self._live(aid, rs, by_act, now)

    def _guard_pair(self, aid, rs, by_act, now, results, got):
        """Сторож одной пары (под замком журнала, по уже прочитанному got). Крутится — отметка при нужде;
        сбой чтения — серия fail; на модерации — серия review; отклонено и не крутится — тревога сразу."""
        if got is None:
            return
        state, info, reason = got
        cap = info.pop(CAP_KEY, None) if isinstance(info, dict) else None
        self._cap_step(aid, rs, by_act, now, state, cap, results)
        if state == UNREAD:
            self.blind = True
        old = str(_last_rec(rs, "replace_start")["object_id"])
        rec, _view = _cause(rs, "guard")
        if state == RUNNING:
            if rec is not None and self._self_close(aid, rs, rec, state, info, now, results):
                return
            if R.guard_series(rs, R.GUARD_FAIL) or R.guard_series(rs, R.GUARD_REVIEW) or _suppressed(rs):
                _event(self.journal, rs, now, GUARD_RUN, old, note="сторож: крутится")
            return
        if _suppressed(rs):  # закрыто с подтверждением: молчим, пока не увидим, что крутится
            return
        if state == UNREAD:
            if rec is None:
                self._unread_step(aid, rs, now, old, reason, results, by_act)
            return
        if state in (REVIEW, SETTLE):
            self._review_step(aid, rs, now, old, reason, results, by_act, settle=state == SETTLE)
            return
        # none и rejected: тревога сразу
        self.owner = True
        groups = sorted(_cands(aid, rs, by_act))
        kind = GUARD_KIND + state
        if rec is None:
            _open_alert(self.journal, rs, now, aid, kind, reason, groups, results, self.out)
            return
        if (_open_view(rs, rec).get("request") or {}).get("kind") != kind:
            _event(self.journal, rs, now, ALERT_UPDATE, groups[0] if groups else None, note=reason,
                   request={"kind": kind, "groups": groups, "results_dir": results})
            _write_alert(results, rs[0]["proposal"], aid, kind, reason, groups, rs)

    def _refresh(self, aid, rs):
        return _by_action(self.journal).get(aid) or rs

    def _cap_step(self, aid, rs, by_act, now, state, cap, results):
        """Лимит расходов при неподтверждённых единицах (spend_units_confirmed false): тревога spend_cap,
        состояние пары не меняем. Сбой чтения — ничего. Превышения нет — сторож закрывает свою причину."""
        if state == UNREAD:
            return
        rec, _view = _cause(rs, CAP_CAUSE)
        if cap is None:
            if rec is not None:
                _event(self.journal, rs, now, ALERT_CLOSE, rec.get("object_id"),
                       note="сторож: лимит расходов не превышен",
                       request={"auto": True, "cause": CAP_CAUSE, "live": {"state": state, "groups": {}},
                                "confirmed_off": False})
                _sync_file(self.journal, results, rs[0]["proposal"])
            return
        if rec is not None or _owner_closed_cap(rs, now):
            return
        self.owner = True
        _open_alert(self.journal, rs, now, aid, CAP_KIND, cap, sorted(_cands(aid, rs, by_act)), results, self.out)

    def _unread_step(self, aid, rs, now, old, reason, results, by_act):
        """Сбой чтения без открытой тревоги: одна запись серии fail в запуск; 2 часа от первого сбоя — тревога
    (60 минут, если замена в работе)."""
        ser = R.guard_series(rs, R.GUARD_FAIL)
        if not ser or E._ts_of(ser[-1]) != now:
            _event(self.journal, rs, now, R.GUARD_FAIL, old, note=reason)
            rs = self._refresh(aid, rs)
            ser = R.guard_series(rs, R.GUARD_FAIL)
        if now - E._ts_of(ser[0]) >= _fail_wait(_pair_busy(rs, now)):
            self.owner = True
            groups = sorted(_cands(aid, rs, by_act))
            _open_alert(self.journal, rs, now, aid, GUARD_KIND + UNREAD, reason, groups, results, self.out)
        else:
            self.waiting = True

    def _review_anchor(self, rs, rv):
        """Точка отсчёта ожидания модерации: пауза старой (если замена не закончена), иначе первая запись серии."""
        po = _last_rec(rs, "replace_pause_old_intent")
        if _last_rec(rs, "replace_done") is None and po is not None:
            return E._ts_of(po)
        return E._ts_of(rv[0])

    def _review_step(self, aid, rs, now, old, reason, results, by_act, settle=False):
        """Новая на модерации у Meta (или settle — Meta не обновила объявления после паузы): одна запись серии
        review в запуск; больше 30 минут — тревога. Settle отсчитывает от первой записи серии."""
        rv = R.guard_series(rs, R.GUARD_REVIEW)
        if not rv or E._ts_of(rv[-1]) != now:
            _event(self.journal, rs, now, R.GUARD_REVIEW, old, note=reason)
            rs = self._refresh(aid, rs)
            rv = R.guard_series(rs, R.GUARD_REVIEW)
        anchor = E._ts_of(rv[0]) if settle else self._review_anchor(rs, rv)
        if now - anchor <= REVIEW_WAIT:
            self.waiting = True
            return
        kind = GUARD_KIND + (SETTLE if settle else REVIEW)
        groups = sorted(_cands(aid, rs, by_act))
        rec, view = _cause(rs, "guard")
        self.owner = True
        if rec is None:
            _open_alert(self.journal, rs, now, aid, kind, reason, groups, results, self.out)
            return
        vk = (view.get("request") or {}).get("kind")
        if vk == GUARD_KIND + UNREAD or (settle and vk == GUARD_KIND + REVIEW):
            _event(self.journal, rs, now, ALERT_UPDATE, groups[0] if groups else None, note=reason,
                   request={"kind": kind, "groups": groups, "results_dir": results})
            _write_alert(results, rs[0]["proposal"], aid, kind, reason, groups, self._refresh(aid, rs))

    def _self_close(self, aid, rs, rec, live_state, info, now, results):
        """Самозакрытие причины guard: открыта тревога guard_unread, guard_review или guard_settle (и вид
        такой же), чтение вернулось и крутится. Закрывается только причина guard."""
        if (rec.get("request") or {}).get("kind") not in GUARD_SELF:
            return False
        if (_open_view(rs, rec).get("request") or {}).get("kind") not in GUARD_SELF:
            return False
        _event(self.journal, rs, now, ALERT_CLOSE, rec.get("object_id"),
               note="сторож: чтение вернулось, реклама крутится",
               request={"auto": True, "cause": "guard", "live": {"state": live_state, "groups": info},
                        "confirmed_off": False})
        _sync_file(self.journal, results, rec["proposal"])
        self.resolved[_alert_key({"kind": (_open_view(rs, rec).get("request") or {}).get("kind"),
                                  "action_id": aid})] = TX.recovered_alert(rec["proposal"])
        return True

    def _guard_error(self, aid, e):
        self.owner = True
        self.blind = True
        self.out("{}: сторож: ошибка {}".format(aid, type(e).__name__))
        self._direct_error(aid, type(e).__name__)
        self.out(OWNER_LINE.format(aid))

    def _direct_error(self, aid, reason):
        """Прямая тревога «сторож: ошибка» (доставка без записи в журнал)."""
        self.direct["error|{}".format(aid)] = TX.alert(aid, "error")

    def guard_all(self, results):
        """Сторож по всем парам в охвате. Meta читается БЕЗ замка журнала по снимку; затем под замком
        журнал перечитывается: если записи пары или набор кандидатов изменились — сторож отложен,
        иначе запись по уже прочитанному результату (второго чтения Meta нет). Только GET, без POST.
        Занятый замок после ожидания — пара без записей (_guard_busy)."""
        for aid in list(_by_action(self.journal)):
            try:
                by_act = _by_action(self.journal)
                rs = by_act.get(aid)
                if not rs:
                    continue
                got = self._guard_read(aid, rs, by_act, self.now)
                snap = _cands(aid, rs, by_act)
            except Exception as e:
                self._guard_error(aid, e)
                continue
            entered = False
            try:
                with self.journal.lock():
                    entered = True
                    by_act2 = _by_action(self.journal)
                    rs2 = by_act2.get(aid) or []
                    if rs2 != rs or _cands(aid, rs2, by_act2) != snap:
                        self.waiting = True
                        self.blind = True
                        self.out("{}: пара изменилась за время чтения, сторож отложен".format(aid))
                        continue
                    try:
                        self._guard_pair(aid, rs2, by_act2, self.now, results, got)
                    except Exception as e:
                        self._guard_error(aid, e)
            except Refusal as e:
                if entered:
                    self.owner = True
                    self.blind = True
                    self._direct_error(aid, _why(e))
                    self.out("{}: сторож: {}".format(aid, _why(e)))
                    self.out(OWNER_LINE.format(aid))
                else:
                    self._guard_busy(aid, rs, by_act, results, got)

    def _guard_busy(self, aid, rs, by_act, results, got):
        """Журнал занят: пара прочитана до замка (got), записей нет. Тревога только для терминальной пары
        без подавления и только при состоянии none или rejected: файл и печать «ВЛАДЕЛЬЦУ» (в журнал не
        пишем). unread и review — без тревоги, код 4 (ждём). Незавершённая — не тревожим."""
        self.blind = True
        if (got is None or got[0] == RUNNING or _suppressed(rs)
                or not any(r.get("event") in R.TERMINAL for r in rs)):
            self.out("{}: журнал занят, сторож отложен".format(aid))
            return
        state, _info, reason = got
        if state not in (NONE, REJECTED):
            self.waiting = True
            self.out("{}: журнал занят, сторож отложен".format(aid))
            return
        pid = rs[0]["proposal"]
        self.owner = True
        try:
            _write_alert(results, pid, aid, GUARD_KIND + state, reason, sorted(_cands(aid, rs, by_act)), rs)
        except OSError:
            pass
        self.direct["busy|{}|{}".format(pid, GUARD_KIND + state)] = TX.alert(pid, GUARD_KIND + state)
        self.out(OWNER_LINE.format(pid))

    def watch_all(self):
        """Сверки и наблюдение по журналу. Каждая замена — под замком журнала; занятый замок
        откладывает её, ошибки одной замены не мешают другим."""
        for aid in list(_by_action(self.journal)):
            try:
                with self.journal.lock():
                    rs = _by_action(self.journal).get(aid) or []
                    if not rs:
                        continue
                    self.recheck(aid, rs, self.now)
                    self.owner_watch(aid, rs, self.now)
            except Refusal:
                self.out("{}: журнал занят, сверка отложена".format(aid))
            except Exception as e:
                self.owner = True  # запись не прошла: метка не пройдена, в следующий запуск повторится
                self.out("{}: ошибка сверки: {}".format(aid, type(e).__name__))


def _owner_closed_cap(rs, now):
    """Человек закрыл тревогу без cause (alert-close) меньше 24 часов назад: причину spend_cap не открываем."""
    for r in rs:
        req = r.get("request") or {}
        if r.get("event") != ALERT_CLOSE or req.get("cause") is not None or req.get("auto"):
            continue
        ts = E._ts_of(r)
        if ts is not None and now - CAP_HUMAN_WAIT <= ts <= now:
            return True
    return False


def _bad_status(g_new, ads):
    """Причины тревоги по effective_status новой группы и её объявлений (DISAPPROVED, WITH_ISSUES)."""
    bad = []
    if g_new.get("effective_status") in BAD_STATUS:
        bad.append("группа {}: статус {}".format(g_new.get("id"), g_new.get("effective_status")))
    for a in ads:
        if a.get("effective_status") in BAD_STATUS:
            bad.append("объявление {}: статус {}".format(a.get("id"), a.get("effective_status")))
    return bad


def _started(journal, aid):
    return any(r.get("type") == R.TYPE and r.get("action_id") == aid
               and r.get("event") == "replace_start" for r in journal.records())


def _outcome(journal, aid):
    """Статус по последнему итоговому событию замены или None."""
    status = None
    for r in journal.records():
        if r.get("type") == R.TYPE and r.get("action_id") == aid and r.get("event") in OUTCOME:
            status = OUTCOME[r["event"]]
    return status


def close_alert(journal, now, aid, reason, cfg=None, factory=None, confirm_off=False):
    """alert-close: закрыть открытую тревогу замены (под замком журнала). Перед закрытием читает живое
    состояние пары (как сторож). Не «крутится» — только с confirm_off. Возвращает id предложения."""
    if not isinstance(reason, str) or not reason.strip():
        raise Refusal("alert-close: нужен --reason (что проверено и что сделано)")
    with journal.lock():
        by_act = _by_action(journal)
        rs = by_act.get(aid)
        if not rs:
            raise Refusal("alert-close: замена {} не найдена в журнале".format(aid))
        rec = _open_record(rs)
        if rec is None:
            raise Refusal("alert-close: у замены {} нет открытой тревоги".format(aid))
        state, info, why = _read_state(aid, rs, by_act, cfg, factory, now, E._default_clock(now),
                                       time.sleep, retries=0)
        if state != RUNNING and not confirm_off:
            raise Refusal("alert-close: живое состояние — {} ({}). Тревога остаётся открытой. Если в Ads "
                          "Manager проверили, что группы выключены, повторите с --confirm-none-running"
                          .format(state, why))
        _event(journal, rs, now, ALERT_CLOSE, rec.get("object_id"), note=reason.strip(),
               request={"live": {"state": state, "groups": info},
                        "confirmed_off": bool(confirm_off and state != RUNNING)})
        pid = rec["proposal"]
        results = (_open_view(rs, rec).get("request") or {}).get("results_dir")
        _sync_file(journal, results, pid)  # файл — со всеми оставшимися причинами; нет причин — убрать
        if cfg is not None and cfg.get("alert_delivery") and cfg.get("data_dir"):
            # пола и памяти об отправке у ключей этой замены нет: следующая тревога — сразу (под замком доставки)
            N.forget(cfg["alert_delivery"], cfg["data_dir"], "alert|{}|".format(aid))
        return pid


def _parse_dt(value):
    try:
        return datetime.fromisoformat(value) if value else None
    except (TypeError, ValueError):
        return None


def _graph_code(spy, e=None):
    """Код ошибки Graph: из spy (граф за заявку) или из самого исключения; нет — None."""
    err = (spy or {}).get("err")
    if err is None and isinstance(e, GraphError):
        err = e
    return getattr(err, "code", None)


def _read_deferred(data_dir):
    """data_dir/auto.deferred.json: {} если нет или битый."""
    try:
        with open(os.path.join(data_dir, DEFERRED_NAME), encoding="utf-8") as f:
            d = json.load(f)
    except (OSError, ValueError):
        return {}
    return d if isinstance(d, dict) else {}


def _write_deferred(data_dir, d):
    """Запись отсрочек: ошибка диска не роняет запуск (счётчик может отстать на запуск)."""
    try:
        _atomic_write(os.path.join(data_dir, DEFERRED_NAME), json.dumps(d, ensure_ascii=False, indent=1) + "\n")
    except OSError:
        pass


























def list_alerts(journal, data_dir=None, results_dir=None):
    """Открытые тревоги для alerts --json: только чтение журнала, без токена и сети.
    new — открыта или обновлена не раньше начала последнего запуска (auto.run); updated — время update.
    Файл зависшего auto.lock (в results_dir или data_dir) — элемент kind auto_lock."""
    run_at = _auto_run_time(data_dir)
    out = []
    for aid, rec, view in _open_alerts(journal):
        req = view.get("request") or {}
        item = {"id": rec["proposal"], "action_id": aid, "kind": req.get("kind"),
                "ts": rec.get("ts"), "reason": view.get("note"),
                "groups": req.get("groups") or [], "new": _is_new(view.get("ts"), run_at)}
        if view is not rec:
            item["updated"] = view.get("ts")
        out.append(item)
    for d in (results_dir, data_dir):
        path = os.path.join(d, AUTO_LOCK_ALERT) if d else None
        if path and os.path.exists(path):
            ts = datetime.fromtimestamp(os.path.getmtime(path), timezone.utc).isoformat()
            out.append({"id": "auto-lock", "action_id": None, "kind": "auto_lock", "ts": ts,
                        "reason": "зависший auto.lock: авто-очередь не отвечает больше 30 минут",
                        "groups": [], "new": _is_new(ts, run_at)})
            break
    return out


def _stale_locked(journal, now, results, out):
    """Тревоги без Meta под замком журнала; занятый замок — отложить."""
    try:
        with journal.lock():
            _stale_all(journal, now, results, out)
    except Refusal:
        out("журнал занят: проверка тревог отложена")


REFUSAL_NAME = "auto-refused.txt"  # сырая причина отказа очереди (П.5): владельцу не показываем


def _refusal_raw(results, out, raw):
    """Сырая причина отказа очереди — в out и файл результата (results_dir), владельцу — TX.auto_refused()."""
    out("отказ очереди: {}".format(raw))
    if results:
        try:
            with open(os.path.join(results, REFUSAL_NAME), "w", encoding="utf-8") as f:
                f.write(str(raw) + "\n")
        except OSError:
            pass


def review_state(graph, account, old, new):
    """П.4: состояние обеих групп по факту, только GET: old / new / none / both / unread (чтение не вышло)."""
    ctx = types.SimpleNamespace(graph=graph, account=account)
    try:
        g_old = R._read_group(ctx, old)
        g_new = R._read_group(ctx, new) if new else {}
    except Exception:  # noqa: BLE001 — не прочитали: честный текст «не прочитано»
        return "unread"
    old_on = g_old.get("status") == R.ACTIVE
    new_on = bool(new) and g_new.get("status") == R.ACTIVE
    if old_on and new_on:
        return "both"
    if old_on:
        return "old"
    if new_on:
        return "new"
    return "none"


def _end(journal, ctx, out):
    """Конец запуска: открытые тревоги — печать «ВЛАДЕЛЬЦУ» и файлы, код 2. Тревога не останавливает запуск.
    Нет тревог, но сторож ждёт (сбой чтения, модерация) — код 4."""
    ctx.flush_overdue()  # П.4: просрочка — после всех замен запуска
    alerts = _open_alerts(journal)
    if alerts:
        _report_open(alerts, out)
    if ctx.alarm:
        out("ТРЕВОГА: см. результаты с этим статусом, проверьте замену в Ads Manager")
    if ctx.alarm or ctx.owner or alerts or ctx.no_alive:
        return R.EXIT_ALARM
    if ctx.waiting:
        return R.EXIT_WAIT
    return 0



def _meta_reads(ctx):
    """Отметка auto.alive — если Meta читается: хотя бы один из auto_clients (есть в clients, не просрочен).
    Пустой auto_clients — как раньше, отметка пишется. Возвращает (ok, err): err — последняя ошибка чтения."""
    cfg = ctx.cfg
    keys = cfg.get("auto_clients") or []
    if not keys:
        return True, None
    err = None
    for key in keys:
        client = (cfg.get("clients") or {}).get(key)
        if client is None or access_expired(key, client, ctx.now):
            continue
        try:
            ctx.factory(key)(False).get(client["account"], {"fields": "timezone_name"})
            return True, None
        except Exception as e:  # noqa: BLE001 — причина для текста владельцу, не падаем
            err = e
            continue
    return False, err


def waiting_items(data_dir):
    """Заявки без исхода для alerts: очередь ожидания, alarm false, в доставку не идёт, код не меняет."""
    recs = AQUEUE.read(data_dir)
    out = []
    for w in AQUEUE.waiting(data_dir):
        out.append({"id": w["id"], "action_id": None, "kind": "waiting", "ts": w["t0"].isoformat(),
                    "until": (w["t0"] + AQUEUE.DEADLINE).isoformat(),
                    "reason": AQUEUE.reason_text(recs, w["id"], w["sha"]), "groups": [], "alarm": False})
    return out


def _locked(cfg, aq, token_file, key_file, paperclip_opener, opener, now, out, clock, sleep,
            graph_factory, replace_on=True, direct=None, resolved=None):
    # ключ читаем позже: учёт, сверки и тревоги без Meta идут и без ключа. Не задан --paperclip-key-file —
    # отказ конфигурации в конце; файл не читается — тревога ключа (системная, KEY_WAIT), без трейсбека
    key, read_err, cfg_err = None, None, None
    if not isinstance(key_file, str) or not key_file:
        cfg_err = Refusal("нужен --paperclip-key-file")
    else:
        try:
            key = A.read_key(key_file)
        except Refusal as e:
            read_err = e
    key_err = cfg_err or read_err
    _atomic_write(os.path.join(cfg["data_dir"], RUN_NAME), now.isoformat() + "\n")  # начало запуска
    journal = Journal(cfg["data_dir"], wait=LOCK_WAIT)
    ctx = _Ctx(cfg, aq, token_file, key, paperclip_opener, opener, now, out, journal, clock, sleep,
               graph_factory, direct=direct)
    if resolved is not None:
        ctx.resolved = resolved
    ctx.key_bad = key_err is not None
    if ctx.seen_bad is not None:  # П.6б: новые замены стоят, владельцу «Автомат:» (напоминание раз в сутки)
        direct["refusal"] = TX.auto_refused()
        _refusal_raw(aq["results_dir"], out, ctx.seen_bad)
    ctx.key_alarm(read_err is not None, read_err)
    bad_file = AQUEUE.repair(cfg["data_dir"], now)  # битая строка учёта: файл сохранён, владельцу — сообщение
    if bad_file is not None:
        out("очередь заявок: битая строка, файл сохранён: {}".format(bad_file))
        ctx.qappend({"k": "outcome", "id": AQUEUE.LEDGER_ID, "sha": None, "status": ST_REFUSED,
                     "text": TX.ledger_broken(), "at": now.isoformat()})
        ctx.owner = True
    ctx.intake(aq["requests_dir"], replace_on)  # учёт и срок — до ключа, сети и лимитов
    if key_err is None:
        for aid, pid, st in _unfinished(journal):
            ctx.resume_one(aid, pid, st)
    _sweep_deferred(ctx)
    ctx.watch_all()  # сверки и наблюдение владельца — и при выключенных заменах
    ctx.guard_all(aq["results_dir"])  # сторож: и без allow_replace, без ключа и без токена
    _stale_locked(journal, now, aq["results_dir"], out)  # после попытки чтения: 2 ч и 3 отказа
    if cfg_err is not None:
        raise cfg_err
    meta_ok, meta_err = _meta_reads(ctx)
    if meta_ok:
        R.write_alive(cfg["data_dir"], now)  # отметка для новой замены с live: очередь работает
    else:
        out("авто-очередь: Meta не читается (токен), отметка auto.alive не обновлена")
        ctx.nometa = True
        ctx.blind_cause = TX.meta_cause(_graph_code(None, meta_err))
        ctx.blind_tick()  # 2 часа от первого сбоя (60 минут при замене): тревога, код 2
        ctx.no_alive = ctx.no_alive or ctx.alarm_nometa
        ctx.waiting = not ctx.alarm_nometa
    if not replace_on:  # замены выключены: незавершённые доведены выше, новые заявки не берём
        out("замены выключены (allow_replace не true): новые заявки не берутся")
        if meta_ok:
            ctx.meta_seen()
        if meta_ok and key_err is None:  # проход дошёл до конца, Meta читается, ключ читается: пульс
            _write_pulse(cfg["data_dir"], AUTO_OK_NAME, now)
        return _end(journal, ctx, out)
    handled = 0
    dfd = os.open(aq["requests_dir"], os.O_RDONLY | os.O_DIRECTORY)
    try:
        entries = []
        for name in os.listdir(dfd):
            if not IB.REQUEST_RE.fullmatch(name):
                continue
            try:
                st_f = os.stat(name, dir_fd=dfd, follow_symlinks=False)
            except OSError:
                continue
            if not stat.S_ISREG(st_f.st_mode):
                continue
            entries.append((st_f.st_mtime, name, st_f))
        entries.sort(key=lambda e: (e[0], e[1]))  # порядок подачи: время файла, затем имя
        for _mt, name, _st_f in entries:
            stem = name[:-len(".json")]
            if handled >= aq["max_per_run"]:
                break
            try:
                raw = IB._read_request(dfd, name)
            except IB._Bad as e:  # нечитаемый файл: исход и одно сообщение
                bad_key = hashlib.sha256("bad|{}|{}|{}".format(
                    name, _st_f.st_size, _st_f.st_mtime_ns).encode("utf-8")).hexdigest()
                if not ctx.closed(stem, bad_key):
                    ctx.finish(stem, bad_key, ST_REFUSED, [str(e)], text=TX.refused_unreadable(stem))
                continue
            sha = hashlib.sha256(raw).hexdigest()
            if ctx.closed(stem, sha):
                continue
            try:
                obj, err = parse_request(raw, stem)
            except Exception as e:  # внутренняя ошибка разбора: заявка ждёт до срока
                if isinstance(e, OSError):
                    raise
                ctx.wait(stem, sha, None, "внутренняя ошибка: " + type(e).__name__)
                continue
            if obj is None:
                ctx.finish(stem, sha, ST_REFUSED, [err])
                continue
            prop = obj["proposal"]
            aid = "{}#1".format(prop["id"])
            if _started(journal, aid):  # уже в журнале: ведёт resume выше
                oc = _outcome(journal, aid)
                if oc is not None:  # итог есть, исхода в учёте нет (закрытых здесь уже нет)
                    ctx._settle(stem, sha, raw, oc)
                continue
            if ctx.seen_bad is not None:  # П.6б: новые замены не берём, учёт не пишем, пока auto.seen битый
                continue
            ph = P._hash(prop)
            _, counted = ctx.new_one(stem, raw, sha, obj, prop, ph)
            if counted:
                handled += 1
            if _started(journal, aid):  # появилась замена: сторож по ней до следующей заявки
                ctx.guard_all(aq["results_dir"])
    finally:
        os.close(dfd)
    if meta_ok and key_err is None:  # без ключа приёмку не проверили — проход не успешный, пульса нет
        _write_pulse(cfg["data_dir"], AUTO_OK_NAME, now)
    if meta_ok:
        ctx.meta_seen()  # в конце прохода: если заявки не упирались в сбой Meta, отметка снимается
    return _end(journal, ctx, out)





def _replace_busy(journal, now):
    """Замена в работе: есть незавершённая или начатая за последние 6 часов (для порога слепоты)."""
    if _unfinished(journal):
        return True
    return any(r.get("type") == R.TYPE and r.get("event") == "replace_start"
               and now - E._ts_of(r) <= BUSY_WINDOW for r in journal.records())


def _sweep_deferred(ctx):
    """Причины ожидания: по заявкам без открытого исхода — запись уходит. Ключ Paperclip (PC_KEY) не трогаем."""
    data = ctx.cfg["data_dir"]
    d = _read_deferred(data)
    gone = [k for k in d if k != PC_KEY]  # причины живут в учёте; здесь остаётся только ключ Paperclip
    if gone:
        for k in gone:
            del d[k]
        _write_deferred(data, d)


def _started_rec(journal, aid):
    """Запись replace_start замены или None."""
    for r in journal.records():
        if r.get("type") == R.TYPE and r.get("action_id") == aid and r.get("event") == "replace_start":
            return r
    return None


def _present(requests_dir):
    """Файлы заявок: {id: (байты или None, если не читается; время файла)}. Только обычные файлы REQUEST_RE."""
    res = {}
    dfd = os.open(requests_dir, os.O_RDONLY | os.O_DIRECTORY)
    try:
        for name in os.listdir(dfd):
            if not IB.REQUEST_RE.fullmatch(name):
                continue
            try:
                st_f = os.stat(name, dir_fd=dfd, follow_symlinks=False)
            except OSError:
                continue
            if not stat.S_ISREG(st_f.st_mode):
                continue
            mt = datetime.fromtimestamp(st_f.st_mtime, timezone.utc)
            try:
                res[name[:-len(".json")]] = (IB._read_request(dfd, name), mt)
            except (IB._Bad, OSError):
                res[name[:-len(".json")]] = (None, mt)
    finally:
        os.close(dfd)
    return res



def _guard_only(cfg, token_file, paperclip_opener, opener, now, out, clock, sleep, graph_factory, journal,
                direct=None):
    """Сторож без блока auto_queue: только чтение Meta и тревоги (файлы — в data_dir)."""
    lock_fd = os.open(os.path.join(cfg["data_dir"], LOCK_NAME), os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(lock_fd)
        out("авто-очередь занята другим запуском, выход")
        return
    try:
        _write_lock_info(cfg["data_dir"], now)
        ctx = _Ctx(cfg, None, token_file, None, paperclip_opener, opener, now, out, journal, clock,
                   sleep, graph_factory, direct=direct)
        ctx.guard_all(cfg["data_dir"])
    finally:
        _drop_lock_info(cfg["data_dir"])
        os.close(lock_fd)


def _guard_pending(journal, now):
    """Есть ли пары в охвате сторожа (по журналу, без сети). Охват — то же, что в _guard_read."""
    for rs in _by_action(journal).values():
        st = _last_rec(rs, "replace_start")
        if st is not None and _covered(rs, now) and _was_running(st.get("before")):
            return True
    return False


def _nometa_tick(data_dir, now, busy):
    """Время от первого сбоя чтения Meta (auto.nometa = {"since"}). Возвращает (пора тревожить, since):
    2 часа от первого сбоя, 60 минут при замене в работе."""
    path = os.path.join(data_dir, NOMETA_NAME)
    since = now
    try:
        with open(path, encoding="utf-8") as f:
            since = datetime.fromisoformat(json.load(f)["since"])
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        _atomic_write(path, json.dumps({"since": since.isoformat()}))
    return now - since >= _fail_wait(busy), since


def _nometa_clear(data_dir):
    """Meta прочитана: снимаем отметку сбоя. True — отметка была (тревога могла уйти)."""
    try:
        os.remove(os.path.join(data_dir, NOMETA_NAME))
        return True
    except OSError:
        return False


def _write_lock_info(data_dir, now):
    """После взятия auto.lock: кто держит замок и с какого времени (для guard --once)."""
    _atomic_write(os.path.join(data_dir, LOCK_INFO_NAME),
                  json.dumps({"pid": os.getpid(), "since": now.isoformat()}))


def _drop_lock_info(data_dir):
    try:
        os.remove(os.path.join(data_dir, LOCK_INFO_NAME))
    except OSError:
        pass


def _pid_alive(pid):
    if not isinstance(pid, int) or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def _hung_lock(data_dir, now):
    """(pid, since), если auto.lock держит живой процесс дольше AUTO_LOCK_MAX; иначе None."""
    try:
        with open(os.path.join(data_dir, LOCK_INFO_NAME), encoding="utf-8") as f:
            info = json.load(f)
        pid, since = int(info["pid"]), datetime.fromisoformat(info["since"])
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return None
    if _pid_alive(pid) and now - since > AUTO_LOCK_MAX:
        return pid, since
    return None


def _auto_lock_check(data_dir, results, now, out, ctx):
    """Зависший auto.lock: файл и «ВЛАДЕЛЬЦУ: auto-lock» (код 2). Нет зависания — старый файл убираем."""
    path = os.path.join(results, AUTO_LOCK_ALERT)
    hung = _hung_lock(data_dir, now)
    if hung is None:
        try:
            os.remove(path)
        except OSError:
            pass
        return
    pid, since = hung
    text = "\n".join(["# Авто-очередь: зависший auto.lock", "",
                      "pid: {}".format(pid), "с: {}".format(since.isoformat()), "",
                      "Что сделать: проверить процесс pid; если завис — остановить его руками.",
                      "Сторож сам ничего не останавливает.", ""])
    try:
        _atomic_write(path, text)
    except OSError:
        pass
    ctx.owner = True
    out(OWNER_LINE.format("auto-lock"))


def _write_pulse(data_dir, name, now):
    """Пульс: время последнего удачного прохода (guard.ok, auto.ok). Ошибка записи не роняет сторож."""
    try:
        _atomic_write(os.path.join(data_dir, name), now.isoformat() + "\n")
    except OSError:
        pass


def _write_guard_ok(data_dir, now):
    _write_pulse(data_dir, GUARD_OK_NAME, now)


def _read_pulse(data_dir, name):
    try:
        with open(os.path.join(data_dir, name), encoding="utf-8") as f:
            return datetime.fromisoformat(f.read().strip())
    except (OSError, ValueError, TypeError):
        return None


def pulse_ages(cfg):
    """Пороги возраста пульсов в минутах: config pulse_max_age_min, по умолчанию 30 каждый."""
    pm = cfg.get("pulse_max_age_min") or {}
    return {"guard": pm.get("guard", 30), "auto_queue": pm.get("auto_queue", 30)}


def _journal_broken(journal):
    """Журнал не читается: битая строка (Refusal) или ошибка диска (OSError)."""
    try:
        journal.records()
    except (Refusal, OSError):
        return True
    return False


def _alert_key(it):
    """Ключ тревоги для delivery.json: замена — alert|action_id|причина (не вид и не время);
    зависший auto.lock — свой."""
    if it["kind"] == "auto_lock":
        return "auto-lock"
    return "alert|{}|{}".format(it["action_id"], R.cause_of(it["kind"]))



def _queue_stuck(cfg):
    """Очередь стоит, а заявки есть: файлы в requests_dir или незакрытые в учёте. Сбой чтения
    requests или учёта — тоже да: не знаем, есть ли заявки, молчать нельзя."""
    aq = cfg.get("auto_queue")
    if aq is not None:
        try:
            if _present(aq["requests_dir"]):
                return True
        except OSError:
            return True
    try:
        return bool(AQUEUE.waiting(cfg["data_dir"]))
    except (Refusal, OSError):
        return True


def _direct_items(direct):
    """Прямые тревоги запуска (ключ — как в direct: вид берём из ключа) — элементы доставки."""
    items = []
    for key, text in direct.items():
        parts = str(key).split("|")
        kind = parts[2] if parts[0] == "busy" and len(parts) > 2 else parts[0]
        items.append({"key": key, "text": text, "kind": kind, "groups": [], "reason": text,
                      "sev": N.severity(kind, text), "ts": None})
    return items


def _alert_item(it):
    """Элемент доставки для открытой тревоги журнала: ключ — _alert_key."""
    return {"key": _alert_key(it),
            "text": TX.alert(it["id"], it["kind"], it["reason"], it["groups"]),
            "kind": it["kind"], "groups": it["groups"], "reason": it["reason"],
            "sev": N.severity(it["kind"], it["reason"]), "ts": it["ts"], "once": False}


def _system_item(key, text, kind):
    """Системная тревога (журнал, диск): текст — он же причина, отпечаток по тексту."""
    return {"key": key, "text": text, "kind": kind, "groups": [], "reason": text, "sev": 1, "ts": None}


def _elements(journal, cfg, direct, now):
    """Элементы доставки (словари для notify.deliver): открытые тревоги журнала, исходы заявок
    (once, пока нет отметки sent), auto.lock и прямые тревоги запуска."""
    results = (cfg.get("auto_queue") or {}).get("results_dir")
    items = [_alert_item(it) for it in list_alerts(journal, cfg["data_dir"], results)]
    for m in AQUEUE.pending_messages(cfg["data_dir"]):
        items.append({"key": m["key"], "text": m["text"], "kind": "outcome", "groups": [],
                      "reason": m["text"], "sev": 1, "ts": m["at"], "once": True})
    items.extend(_direct_items(direct))
    return items


def _guard_watching(cfg, now):
    """Сторож за рекламой работает: пульс guard.ok не старше pulse_max_age_min.guard (по умолчанию 30)."""
    t = _read_pulse(cfg["data_dir"], GUARD_OK_NAME)
    if t is None:
        return False
    return now - t <= timedelta(minutes=pulse_ages(cfg)["guard"])


def _disk_item(cfg, err, now, role):
    """Текст о диске по errno: ENOSPC/EDQUOT — нет места; прочее — не могу записать файл.
    Фраза про рекламу — только если сбойный запуск сам сторож или пульс сторожа устарел."""
    code = getattr(err, "errno", None)
    if code in (errno.ENOSPC, errno.EDQUOT):
        text = TX.disk_full()
        if role == "guard" or not _guard_watching(cfg, now):
            text += "\n" + TX.ads_unwatched()
        return _system_item("disk", text, "disk_full")
    return _system_item("disk", TX.disk_io(), "disk_io")


def _finish(cfg, journal, direct, now, out, token_file, key_file, resolved=None, role=None, complete=False):
    """Конец запуска на любом пути: доставка тревог владельцу, если alert_delivery задан.
    role — кто запускал (auto или guard); complete — запуск закончил проверку. Исходы заявок, ушедшие
    сейчас, получают отметку sent (второй раз не пойдут)."""
    conf = cfg.get("alert_delivery")
    if not conf:
        return
    try:
        elements = _elements(journal, cfg, direct, now)
    except (Refusal, OSError):
        elements = _direct_items(direct)
        complete = False  # журнал не прочитан: проверку не закончили
    rec = dict(resolved)  # «Восстановилось» — только для ключей, которые закрыл запуск (тексты — в resolved)
    sent = N.deliver(conf, cfg["data_dir"], elements, now, out, N.secret_files(cfg, token_file, key_file), rec,
                     role=role, complete=complete)
    for key in sorted(sent):
        if str(key).startswith(("outcome|", "overdue|")):
            try:
                AQUEUE.append(cfg["data_dir"], {"k": "sent", "key": key})
            except OSError:
                pass  # не записали: once в delivery.json не даст послать второй раз


def _fail(cfg, journal, what, err, out, now, token_file, key_file, role=None):
    """Сбой журнала или диска: строка владельцу и доставка через состояние (предел — сутки по отпечатку).
    Открытые тревоги — если журнал читается. Код 2. Диск — текст по errno (см. _disk_item)."""
    out("ВЛАДЕЛЬЦУ: сбой {}: {}".format(what, err))
    if what == "диска":
        elements = [_disk_item(cfg, err, now, role)]
    else:
        elements = [_system_item("journal", TX.journal_broken(), "journal")]
    if journal is not None:
        results = (cfg.get("auto_queue") or {}).get("results_dir")
        try:
            alerts = list_alerts(journal, cfg["data_dir"], results)
        except (Refusal, OSError):
            alerts = []
        for it in alerts:
            out(OWNER_LINE.format(it["id"]))
            elements.append(_alert_item(it))
    N.deliver(cfg.get("alert_delivery"), cfg["data_dir"], elements, now, out,
              N.secret_files(cfg, token_file, key_file), None, role=role, complete=False)
    return R.EXIT_ALARM


def guard_status(cfg, now, max_age_min=None):
    """guard-status: только чтение (журнал, пульсы, delivery.json), без токена и сети, файлов не создаёт.
    Пульсы: guard.ok всегда, auto.ok — если есть auto_queue. Пульс старше порога, из будущего дальше
    5 минут или нет файла — код 1. Пороги — из config (pulse_max_age_min); max_age_min (--max-age)
    перекрывает оба. Код 0 — пульсы в порядке, журнал читается и недоставленных нет."""
    data = cfg["data_dir"]
    results = (cfg.get("auto_queue") or {}).get("results_dir") or data
    ages = pulse_ages(cfg) if max_age_min is None else {"guard": max_age_min, "auto_queue": max_age_min}
    pulses = [("guard", GUARD_OK_NAME)]
    if cfg.get("auto_queue") is not None:
        pulses.append(("auto_queue", AUTO_OK_NAME))
    readable, alerts = True, []
    if not os.path.isdir(data):
        readable = False
    else:
        try:
            alerts = list_alerts(Journal(data), data, results)
        except (Refusal, OSError):
            readable = False
    if cfg.get("alert_delivery"):
        st = N.read_state(data, cfg.get("alert_delivery"))
        undelivered = 0
        for it in alerts:
            ent = st.get(_alert_key(it))
            if not isinstance(ent, dict) or ent.get("delivered") is None or ent.get("fail_at"):
                undelivered += 1  # fail_at — новое содержание под уже доставленной тревогой не ушло
        for key, ent in st.items():
            if key.startswith(("busy|", "error|", "nometa")) and isinstance(ent, dict) and ent.get("delivered") is None:
                undelivered += 1
    else:
        undelivered = len(alerts)  # доставка выключена: все открытые тревоги не доставлены
    bad, parts = False, []
    for label, name in pulses:
        ts = _read_pulse(data, name)
        limit = ages[label]
        if ts is None:
            bad = True
            parts.append("{}: нет".format(name))
            continue
        age = now - ts
        if age < -PULSE_FUTURE:
            bad = True
            parts.append("{}: {} — пульс из будущего, на {} мин вперёд".format(
                name, ts.isoformat(), int(-age.total_seconds() // 60)))
            continue
        mins = int(age.total_seconds() // 60)
        if age > timedelta(minutes=limit):
            bad = True
        parts.append("{}: {}, возраст {} мин, порог {} мин".format(name, ts.isoformat(), mins, limit))
    text = ("guard-status: {}, открытых тревог {}, недоставлено {}, журнал {}"
            .format("; ".join(parts), len(alerts), undelivered, "читается" if readable else "НЕ читается"))
    rc = 0 if not bad and readable and undelivered == 0 else 1
    return rc, text


def run_guard(cfg, token_file, opener, now=None, out=print, clock=None, sleep=None, graph_factory=None):
    """guard --once: сторож по журналу, только GET. Свой замок guard.lock; auto.lock, auto_queue и
    allow_replace не нужны. Файлы тревог — в results_dir, без блока — в data_dir.
    Коды: 0 — штатно, 2 — тревога, 4 — ожидание (замок занят или сбой чтения ждёт).
    Удачный проход пишет пульс guard.ok. Сбой журнала или диска — «ВЛАДЕЛЬЦУ: сбой», код 2."""
    if now is None:
        now = datetime.now(timezone.utc)
    E._check_now(now)
    data = cfg["data_dir"]
    results = (cfg.get("auto_queue") or {}).get("results_dir") or data
    direct = {}
    resolved = {}
    journal = None
    try:
        journal = Journal(data, wait=LOCK_WAIT)
        rc = _guard_body(cfg, opener, token_file, now, out, clock, sleep, graph_factory, journal, results,
                         direct, resolved)
    except (Refusal, OSError) as e:
        if isinstance(e, OSError) or _journal_broken(journal):
            return _fail(cfg, journal, "журнала" if isinstance(e, Refusal) else "диска", e, out, now,
                         token_file, None, role="guard")
        _finish(cfg, journal, direct, now, out, token_file, None, resolved, role="guard", complete=False)
        raise
    # EXIT_WAIT — замок занят другим сторожем: проверки не было
    _finish(cfg, journal, direct, now, out, token_file, None, resolved, role="guard",
            complete=rc != R.EXIT_WAIT)
    return rc


def _guard_body(cfg, opener, token_file, now, out, clock, sleep, graph_factory, journal, results, direct,
                resolved=None):
    data = cfg["data_dir"]
    lock_fd = os.open(os.path.join(data, GUARD_LOCK_NAME), os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(lock_fd)
        out("сторож занят другим запуском, выход")
        return R.EXIT_WAIT
    try:
        _atomic_write(os.path.join(data, RUN_NAME), now.isoformat() + "\n")
        ctx = _Ctx(cfg, None, token_file, None, None, opener, now, out, journal, clock, sleep,
                   graph_factory, direct=direct)
        if resolved is not None:
            ctx.resolved = resolved
        ctx.guard_all(results)
        _auto_lock_check(data, results, now, out, ctx)
        if not ctx.blind:
            _write_guard_ok(data, now)
        return _end(journal, ctx, out)
    finally:
        os.close(lock_fd)


def run_once(cfg, token_file, paperclip_key_file, paperclip_opener=None, opener=None, now=None,
             out=print, clock=None, sleep=None, graph_factory=None):
    """Один запуск авто-очереди. 0 — штатно, 2 — тревога. Открытая тревога не останавливает запуск:
    код 2 и строки ВЛАДЕЛЬЦУ. Отказ конфигурации при открытой тревоге — тоже код 2 (текст отказа — в out).
    Сбой журнала или диска — «ВЛАДЕЛЬЦУ: сбой», код 2, без трейсбека."""
    if now is None:
        now = datetime.now(timezone.utc)
    E._check_now(now)
    direct = {}
    resolved = {}
    journal = None
    try:
        journal = Journal(cfg["data_dir"], wait=LOCK_WAIT)
        rc = _run(cfg, token_file, paperclip_key_file, paperclip_opener, opener, now, out,
                  clock, sleep, graph_factory, journal, direct, resolved)
    except (Refusal, OSError) as e:
        if isinstance(e, OSError) or _journal_broken(journal):
            return _fail(cfg, journal, "журнала" if isinstance(e, Refusal) else "диска", e, out, now,
                         token_file, paperclip_key_file, role="auto")
        if _queue_stuck(cfg):  # очередь стоит, заявки ждут: владельцу, не молча (причина — в тексте)
            direct["refusal"] = TX.auto_refused()
            _refusal_raw((cfg.get("auto_queue") or {}).get("results_dir"), out, str(e))
        alerts = _open_alerts(journal)
        if not alerts:
            _finish(cfg, journal, direct, now, out, token_file, paperclip_key_file, resolved, role="auto")
            raise
        out("отказ: {}".format(e))
        _report_open(alerts, out)
        rc = R.EXIT_ALARM
        _finish(cfg, journal, direct, now, out, token_file, paperclip_key_file, resolved, role="auto",
                complete=False)
        return rc
    _finish(cfg, journal, direct, now, out, token_file, paperclip_key_file, resolved, role="auto", complete=True)
    return rc


def _run(cfg, token_file, paperclip_key_file, paperclip_opener, opener, now, out, clock, sleep,
         graph_factory, journal, direct=None, resolved=None):
    aq = cfg.get("auto_queue")
    if aq is None:
        if _guard_pending(journal, now):  # сторож идёт и без блока; отказ — тот же
            _guard_only(cfg, token_file, paperclip_opener, opener, now, out, clock, sleep,
                        graph_factory, journal, direct)
        raise Refusal("auto_queue: в config нет блока auto_queue (по умолчанию выключено)")
    replace_on = cfg.get("allow_replace") is True
    lock_fd = os.open(os.path.join(cfg["data_dir"], LOCK_NAME), os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(lock_fd)
        out("авто-очередь занята другим запуском, выход")
        return R.EXIT_ALARM if _open_alerts(journal) else 0
    try:
        _write_lock_info(cfg["data_dir"], now)
        return _locked(cfg, aq, token_file, paperclip_key_file, paperclip_opener, opener, now, out,
                       clock, sleep, graph_factory, replace_on, direct, resolved)
    finally:
        _drop_lock_info(cfg["data_dir"])
        os.close(lock_fd)
