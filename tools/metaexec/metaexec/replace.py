"""Замена группы вместо правки targeting: копия с новым targeting, сверка, пауза старой,
включение новой. Если что-то не сходится — остановка или РАЗБОР, без угадывания.

Правило включения (ТЗ): ACTIVE (новой, старой, объявлений) шлётся ТОЛЬКО в запуске, который сам
начал замену (сам записал replace_start). Новая группа включается только если в этом запуске
пауза старой подтверждена нашим 2xx и живым GET. Повторный запуск (replace_start уже есть, итога
нет) ничего не включает и не копирует: только читает; при обеих ACTIVE и давности старта <= 1 ч
ставит на паузу свою новую; потом replace_review.

Замена идёт только в первый час суток кабинета (окно, local hour == 0 по timezone_name).

Всё состояние — в журнале (записи replace_*, type=replace_adset). Каждый POST идёт ПОСЛЕ записи
*_intent.

Коды: 0 — готово, 1 — РАЗБОР или откат, 2 — ТРЕВОГА. Refusal — остановка без записи (код 3).
"""
import copy
import os
import time
from datetime import datetime, time as dtime, timedelta
from zoneinfo import ZoneInfo

from metaexec import executor as E
from metaexec import fixes as X
from metaexec import manual as M
from metaexec import proposal as P
from metaexec.config import get_client, require_writable
from metaexec.errors import Refusal
from metaexec.graph import GraphError
from metaexec.journal import CREATE_TYPES

TYPE = "replace_adset"
ACTIVE = "ACTIVE"
PAUSED = "PAUSED"
WINDOW = timedelta(days=7)          # 1 замена на группу за 168 ч (только замены с активацией)
REPEAT_HOUR = timedelta(hours=1)    # повтор: пауза своей новой только в первый час после старта
LIMIT_WAIT = timedelta(seconds=180)  # ожидание объявлений (модерация) и активности копии
POLL = 5                             # сек между чтениями при ожидании
MAX_ADS = 3                          # async-копии не делаем
EXIT_OK, EXIT_REVIEW, EXIT_ALARM = 0, 1, 2
EXIT_WAIT = 4                         # сторож ждёт: тревоги нет, незавершённая проверка
ALIVE_NAME = "auto.alive"              # отметка живой авто-очереди (время последнего запуска)
ALIVE_MAX = timedelta(minutes=30)      # новая замена с live — только если отметка не старше этого
TERMINAL = ("replace_done", "replace_rolled_back", "replace_review")
GROUP_FIELDS = E.FIELDS["adset"] + (",end_time,start_time,pacing_type,daily_min_spend_target,"
                                    "daily_spend_cap,frequency_control_specs,adset_schedule")
CAMP_FIELDS = "id,account_id,name,objective,status,effective_status,daily_budget,lifetime_budget"
AD_FIELDS = "id,name,status,effective_status,source_ad_id,creative{id,effective_object_story_id}"
COPY_LIST_FIELDS = "id,name,campaign_id,source_adset_id,created_time"
ACT_FIELDS = "event_time,event_type,actor_id,object_id"
ACT_TYPE = "create_ad_set"
WITH_ISSUES = "WITH_ISSUES"
# POST активации: эти исходы НЕИЗВЕСТНЫ (не отказ, откат старой не делаем)
UNKNOWN_HTTP = frozenset({408, 429})
UNKNOWN_META = frozenset({1, 2, 4, 17, 32, 613, 80004})
ALERT_OPEN = "replace_alert_open"
ALERT_CLOSE = "replace_alert_close"
ALERT_UPDATE = "replace_alert_update"
ALERT_NAME = "OWNER-ALERT-{}.md"
GUARD_RUN = "replace_guard_running"   # сторож видит: замена крутится (сброс серии, подавление)
GUARD_FAIL = "replace_guard_fail"     # сторож не смог прочитать Meta (серия сбоев)
GUARD_REVIEW = "replace_guard_review" # сторож видит: новая на модерации (серия ожидания)
# Виды тревоги, которые НЕ блокируют новые замены кабинета: не говорят о двойном расходе или стоящей рекламе
NONBLOCKING_KINDS = frozenset({"human_budget", "srok", "spend_cap"})
# Причина тревоги по виду (guard_* — отдельно, см. cause_of)
CAUSE_OF = {"sverka": "sverka", "srok": "sverka", "human_budget": "sverka", "replace_alarm": "alarm",
            "fail": "meta", "stale": "meta", "both_active": "watch", "none_active": "watch",
            "spend_cap": "cap"}
WINDOW_MARK = "вне окна"
WINDOW_FIELDS = "timezone_name,zoneinfo"
# объявления новой группы: допустимые effective_status (у старой ACTIVE); PENDING/IN_PROCESS — ждём
ADS_OK = frozenset({"ACTIVE", "ADSET_PAUSED", "CAMPAIGN_PAUSED", "PREAPPROVED"})
ADS_WAIT = frozenset({"PENDING_REVIEW", "IN_PROCESS"})
# поля группы, которые после замены меняются сами (не сверяем); start_time, end_time,
# adset_schedule, pacing_type сверяются
NEW_SKIP = frozenset({"id", "name", "status", "effective_status", "updated_time", "targeting"})
OLD_SKIP = frozenset({"updated_time", "effective_status"})
# ожидание группы после копии и записи targeting: выход из IN_PROCESS и два одинаковых чтения
SETTLE_LIMIT = timedelta(seconds=180)
SETTLE_GAP = 25   # сек между двумя чтениями: поздняя правка Meta приходит через 17–20 с
SETTLE_POLL = 5   # сек между чтениями, пока IN_PROCESS
# добавки, которые Meta дописывает на GET (факты живой пробы); в expected их нет — снимаются
META_LOC = ["frequently_in", "home", "recent"]   # geo_locations.location_types (точно)
META_EXCL_LOC = ["home", "recent"]               # excluded_geo_locations.location_types (точно)
META_CITY_FIELDS = ("country", "distance_unit", "name", "region", "region_id")  # у городов, любые значения
META_AGE_UNKNOWN = False                          # user_age_unknown (точно)


class _Review(Exception):
    """РАЗБОР: замена стоит, новую не включать, старую не трогать. Пишется replace_review."""


class _Alarm(Exception):
    """ТРЕВОГА: replace_alarm, код 2. Замена не конец, повтор не продолжит (только читает)."""


def _digits(account):
    return account[len("act_"):]


def _recs(journal, aid):
    return [r for r in journal.records() if r.get("type") == TYPE and r.get("action_id") == aid]


def _has(rs, ev):
    return any(r.get("event") == ev for r in rs)


def _last(rs, ev):
    found = None
    for r in rs:
        if r.get("event") == ev:
            found = r
    return found


def _terminal(rs):
    return any(r.get("event") in TERMINAL for r in rs)


def _new_id(rs):
    rec = _last(rs, "replace_copied")
    return str(rec["object_id"]) if rec is not None and rec.get("object_id") else None


def _groups(rs):
    """Группы, которых касается замена: старая и новая (если уже создана)."""
    out = set()
    st = _last(rs, "replace_start")
    if st is not None and st.get("object_id"):
        out.add(str(st["object_id"]))
    new = _new_id(rs)
    if new:
        out.add(new)
    return out


def _by_aid(recs):
    by = {}
    for r in recs:
        if r.get("type") == TYPE:
            by.setdefault(r.get("action_id"), []).append(r)
    return by


def busy_ids(recs):
    """Группы в незавершённой замене (не done/rolled_back/review): их нельзя трогать другими путями."""
    out = set()
    for rs in _by_aid(recs).values():
        if _has(rs, "replace_start") and not _terminal(rs):
            out |= _groups(rs)
    return out


def check_objects_free(prop, journal):
    """apply: действие над объектом в незавершённой замене — отказ до сети."""
    busy = busy_ids(journal.records())
    if not busy:
        return
    for n, act in enumerate(prop["actions"], 1):
        hit = set(E._all_ids(act)) & busy
        if hit:
            raise Refusal("действие #{}: объект {} в незавершённой замене группы, сначала "
                          "доведите замену".format(n, ", ".join(sorted(hit))))


def is_replace_prop(prop):
    return any(isinstance(a, dict) and a.get("type") == TYPE for a in prop.get("actions", []))


# ---------- офлайн-проверки (журнал и конфиг, без сети) ----------

def _check_id_busy(prop, ph, recs):
    pid = prop["id"]
    for r in recs:
        if r.get("proposal") != pid:
            continue
        if r.get("hash") == ph and str(r.get("event") or "").startswith("replace_"):
            continue
        raise Refusal("предложение {}: в журнале запись с другим хэшем или не замены, нужен "
                      "новый id".format(pid))


def week_until(recs, old):
    """Когда снимется «1 замена на группу за 7 дней» для группы old: старт самой поздней замены
    с активацией + WINDOW. None — замен этой группы не было. Не зависит от «сейчас»."""
    best = None
    for rs in _by_aid(recs).values():
        st = _last(rs, "replace_start")
        if st is None or not _has(rs, "replace_activate_intent"):
            continue
        if old in _groups(rs):
            ts = E._ts_of(st) + WINDOW
            best = ts if best is None or ts > best else best
    return best


def _check_new_start(prop, ph, cfg, journal, now, recs, old):
    """Для НОВОЙ замены: 7 дней (только замены с активацией), незавершённые, открытые manual-планы,
    дневные лимиты."""
    for rs in _by_aid(recs).values():
        st = _last(rs, "replace_start")
        if st is None or not _has(rs, "replace_activate_intent"):
            continue
        if old in _groups(rs) and now - E._ts_of(st) <= WINDOW:
            raise Refusal("группа {}: 1 замена на группу за 7 дней, уже была замена за последние "
                          "168 ч".format(old))
    if old in busy_ids(recs):
        raise Refusal("группа {}: есть незавершённая замена (другим предложением)".format(old))
    opened = {str(v) for v in M._open_plans(recs).values()}
    if old in opened:
        raise Refusal("группа {}: есть открытый manual-план, сначала закройте его".format(old))
    account = prop["account"]
    if len(journal.today_keys(account, now)) + 1 > cfg["daily_limit"]:
        raise Refusal("дневной лимит daily_limit ({}) исчерпан".format(cfg["daily_limit"]))
    if len(journal.today_keys(account, now, CREATE_TYPES)) + 1 > cfg["daily_create_limit"]:
        raise Refusal("дневной лимит daily_create_limit ({}) исчерпан".format(
            cfg["daily_create_limit"]))


def _offline_start(prop, cfg, journal, live, now):
    """Конфиг и STOP до токена и сети. Возвращает клиента."""
    if cfg.get("allow_replace") is not True:
        raise Refusal("замена групп выключена: в конфиге allow_replace не true")
    ckey = prop["client"]
    if ckey not in (cfg.get("auto_clients") or []):
        raise Refusal("клиент «{}» не в auto_clients: замена запрещена".format(ckey))
    client = require_writable(cfg, ckey, prop["account"], now)
    if live:
        E._need_ids(client, True)
    if journal.stopped(ckey):
        raise Refusal("остановлено: есть STOP-файл")
    old = prop["actions"][0]["object_id"]
    if old in {p["id"] for p in client["protected"] if p["id"]}:
        raise Refusal("группа {} защищена (protected)".format(old))
    return client


def clock_change_day(tz, day):
    """True — от 23:00 предыдущего дня до 00:00 следующего (по местному, с учётом fold) utcoffset
    меняется. Идём по моментам UTC (шаг минута), поэтому fold и перевод в полночь учтены."""
    t = datetime.combine(day - timedelta(days=1), dtime(23, 0), tzinfo=tz).timestamp()
    end = datetime.combine(day + timedelta(days=1), dtime(0, 0), tzinfo=tz).timestamp()
    first = datetime.fromtimestamp(t, tz).utcoffset()
    while t <= end:
        if datetime.fromtimestamp(t, tz).utcoffset() != first:
            return True
        t += 60
    return False


def cause_of(kind):
    """Причина тревоги по её виду: у одной замены открыто несколько причин, каждая закрывается отдельно."""
    k = str(kind or "")
    if k.startswith("guard_"):
        return "guard"
    return CAUSE_OF.get(k, k)


def open_alerts_of(rs):
    """[(причина, replace_alert_open, вид)] по открытым причинам замены; вид — с учётом update своей причины.
    replace_alert_close с request.cause закрывает только эту причину, без cause — все открытые."""
    cur = {}
    for r in rs:
        ev, req = r.get("event"), r.get("request") or {}
        if ev == ALERT_OPEN:
            c = cause_of(req.get("kind"))
            if c not in cur:
                cur[c] = [r, r]
        elif ev == ALERT_UPDATE:
            c = cause_of(req.get("kind"))
            if c in cur:
                cur[c][1] = r
        elif ev == ALERT_CLOSE:
            if req.get("cause") is None:
                cur = {}
            else:
                cur.pop(req.get("cause"), None)
    return [(c, rec, view) for c, (rec, view) in cur.items()]


def open_record(rs):
    """Первая открытая причина замены (replace_alert_open) или None."""
    op = open_alerts_of(rs)
    return op[0][1] if op else None


def cause_open(rs, cause):
    """Открыта ли причина cause у замены."""
    return any(c == cause for c, _, _ in open_alerts_of(rs))


def guard_series(rs, ev):
    """Записи серии ev (GUARD_FAIL или GUARD_REVIEW) после последнего сброса (GUARD_RUN или закрытия
    причины guard: ALERT_CLOSE без cause или с cause «guard»)."""
    ser = []
    for r in rs:
        e = r.get("event")
        if e == GUARD_RUN or (e == ALERT_CLOSE and (r.get("request") or {}).get("cause") in (None, "guard")):
            ser = []
        elif e == ev:
            ser.append(r)
    return ser


def guard_wait(recs, account):
    """Незавершённая проверка сторожа в кабинете (серия fail или review): id замены или None."""
    for rs in _by_aid(recs).values():
        if not rs or rs[0].get("account") != account:
            continue
        if guard_series(rs, GUARD_FAIL) or guard_series(rs, GUARD_REVIEW):
            return rs[0]["proposal"]
    return None


def alert_blocker(recs, account):
    """Открытая тревога по замене в этом кабинете, кроме NONBLOCKING_KINDS: id предложения или None."""
    for rs in _by_aid(recs).values():
        for _c, rec, view in open_alerts_of(rs):
            kind = (view.get("request") or {}).get("kind")
            if rec.get("account") == account and kind not in NONBLOCKING_KINDS:
                return rec["proposal"]
    return None


def _check_alert(prop, recs):
    """Для НОВОЙ замены с live: открытая тревога в кабинете — заявка ждёт (сначала alert-close)."""
    pid = alert_blocker(recs, prop["account"])
    if pid is not None:
        raise Refusal("открытая тревога по замене {} в кабинете: новые замены не начинаются, "
                      "заявка ждёт (сначала alert-close)".format(pid))
    gid = guard_wait(recs, prop["account"])
    if gid is not None:
        raise Refusal("незавершённая проверка сторожа по замене {}: новые замены ждут".format(gid))


def alert_items(rs, kind=None, reason=None):
    """[(вид, причина)] для файла владельцу: все открытые причины замены. kind/reason — новая или
    обновлённая причина (своя причина заменяется, новая добавляется)."""
    items, seen = [], set()
    for c, _rec, view in open_alerts_of(rs):
        req = view.get("request") or {}
        k, txt = req.get("kind"), view.get("note")
        if kind is not None and c == cause_of(kind):
            k, txt = kind, reason
        items.append((k, txt))
        seen.add(c)
    if kind is not None and cause_of(kind) not in seen:
        items.append((kind, reason))
    return items


def alert_file_text(pid, aid, items, groups):
    lines = ["# Замена {}: нужно решение владельца".format(pid), ""]
    for kind, reason in items:
        lines += ["Вид: " + str(kind), "Причина: " + str(reason), ""]
    lines += [
        "Группы: " + (", ".join(groups) if groups else "—"),
        "",
        "Что сделать: проверить замену в Ads Manager и исправить руками.",
        "Закрыть тревогу после проверки: metaexec alert-close {} --reason \"...\"".format(aid),
        "Инструмент шлёт только командой alert_delivery из config (если она задана): этот файл надо читать.",
        "",
    ]
    return "\n".join(lines)


def write_alert_items(results, pid, aid, items, groups):
    """Файл владельцу: все открытые причины замены (items — [(вид, причина)])."""
    path = os.path.join(results, ALERT_NAME.format(pid))
    with open(path, "w", encoding="utf-8") as f:
        f.write(alert_file_text(pid, aid, items, groups))


def write_alert_file(results, pid, aid, kind, reason, groups):
    write_alert_items(results, pid, aid, [(kind, reason)], groups)


def _alarm_alert(ctx, note):
    """ТРЕВОГА замены: replace_alert_open (если открытой ещё нет) и файл владельцу в results_dir."""
    rs = ctx.rs()
    if cause_open(rs, "alarm"):
        return
    new = _new_id(rs)
    groups = sorted({ctx.old} | ({new} if new else set()))
    results = (ctx.cfg.get("auto_queue") or {}).get("results_dir")
    items = alert_items(rs, "replace_alarm", note)
    ctx.write(ALERT_OPEN, groups[0], note=note,
              request={"kind": "replace_alarm", "groups": groups, "results_dir": results})
    if results and ctx.live:
        try:
            write_alert_items(results, ctx.prop["id"], ctx.aid, items, groups)
        except OSError:
            pass


def _window_problem(graph, account, clock):
    """None — сейчас первый час суток кабинета. Иначе текст причины: «вне окна» (ждать) или
    отказ (нет часового пояса, неизвестная зона, Graph не ответил)."""
    try:
        acc = E._read(graph.get, account, {"fields": WINDOW_FIELDS})
    except Refusal as e:
        return "часовой пояс кабинета не прочитан: {}".format(e)
    name = acc.get("timezone_name") if isinstance(acc, dict) else None
    if not name:
        return "часовой пояс кабинета не определён (нет timezone_name): замена запрещена"
    try:
        tz = ZoneInfo(str(name))
    except Exception:
        return "неизвестный часовой пояс кабинета «{}»: замена запрещена".format(name)
    local = clock().astimezone(tz)
    if clock_change_day(tz, local.date()):
        return "вне окна: день перевода часов ({}, сейчас {:02d}:{:02d})".format(
            name, local.hour, local.minute)
    if local.hour != 0:
        return "вне окна: первый час суток кабинета, сейчас {:02d}:{:02d} ({})".format(
            local.hour, local.minute, name)
    return None


def _meta_strip(expected, got):
    """Живой targeting без добавок Meta (только для сверки НОВОЙ группы). Добавка снимается,
    если в expected такого ключа нет; если ключ в expected есть, он сверяется как обычно.
    Всё прочее остаётся в got и даёт расхождение. Аргументы не меняет."""
    if not isinstance(expected, dict) or not isinstance(got, dict):
        return got
    out = copy.deepcopy(got)
    if "user_age_unknown" not in expected and out.get("user_age_unknown") is META_AGE_UNKNOWN:
        out.pop("user_age_unknown")
    for block, const in (("geo_locations", META_LOC), ("excluded_geo_locations", META_EXCL_LOC)):
        eb, ob = expected.get(block), out.get(block)
        if not isinstance(eb, dict) or not isinstance(ob, dict):
            continue
        if "location_types" not in eb and ob.get("location_types") == const:
            ob.pop("location_types")
        ecities = {str(c.get("key")): c for c in eb.get("cities") or []
                   if isinstance(c, dict) and "key" in c}
        for city in ob.get("cities") or []:
            ec = ecities.get(str(city.get("key"))) if isinstance(city, dict) else None
            if ec is None:
                continue
            for f in META_CITY_FIELDS:
                if f not in ec:
                    city.pop(f, None)
    return out


def _meta_refusals(exp, where):
    """Отказы до любого POST по фактам Meta. exp — ожидаемый targeting после правки."""
    auto = exp.get("targeting_automation")
    if not isinstance(auto, dict) or auto.get("advantage_audience") is None:
        raise Refusal("{}: advantage_audience не задан явно, Meta молча его сбросит "
                      "(код 1870227)".format(where))
    adv = auto["advantage_audience"]
    if adv is True or str(adv) == "1":
        age = E._int_or_none(exp.get("age_max"))
        if age is None or age < 65:
            raise Refusal("{}: advantage_audience=1 при age_max меньше 65 или без age_max "
                          "(код 1870189)".format(where))
    excl = exp.get("excluded_geo_locations")
    for c in (excl.get("cities") or []) if isinstance(excl, dict) else []:
        if isinstance(c, dict) and c.get("radius") not in (None, ""):
            raise Refusal("{}: у исключённого города задан radius (код 3858788)".format(where))


# ---------- контекст и записи ----------

class _Ctx:
    def __init__(self, prop, ph, aid, cfg, journal, graph, client, live, now, out, clock,
                 accepted_by, sleep=time.sleep, window=True):
        self.prop, self.ph, self.aid = prop, ph, aid
        self.cfg, self.journal, self.graph = cfg, journal, graph
        self.client, self.live, self.now, self.out = client, live, now, out
        self.clock, self.accepted_by = clock, accepted_by
        self.sleep = sleep
        self.window = window
        self.ckey = prop["client"]
        self.account = prop["account"]
        self.old = str(prop["actions"][0]["object_id"])
        self.before = None
        self.expected = None
        self.marker = None
        self.camp = None
        self.repeat = False   # замена уже начата в журнале (повтор): только чтение и пауза своей новой
        self.note_start = ""  # предупреждения снимка (в note replace_start)

    def rs(self):
        return _recs(self.journal, self.aid)

    def base(self):
        return {"action_id": self.aid, "proposal": self.prop["id"], "hash": self.ph,
                "client": self.ckey, "account": self.account, "author": self.prop["author"],
                "accepted_by": self.accepted_by, "type": TYPE}

    def write(self, event, oid, before=None, request=None, response=None, after=None, note=""):
        if not self.live:  # dry-run: журнал не трогаем
            return
        rec = E._record(self.base(), self.clock(), event, "adset", oid, before, request,
                        response, after, note)
        self.journal.append(rec)

    def post(self, path, params):
        try:
            return self.graph.post(path, params)
        except GraphError as e:
            raise Refusal("запись в Meta не подтвердилась ({}): повторите, проверит живое "
                          "состояние".format(e.message)) from None

    def _blocked(self):
        """Что запрещает запись (None — можно). Перед КАЖДЫМ POST, кроме паузы своей новой."""
        cfg = self.cfg
        if cfg.get("allow_replace") is not True:
            return "замена групп выключена: в конфиге allow_replace не true"
        if self.ckey not in (cfg.get("auto_clients") or []):
            return "клиент «{}» не в auto_clients: замена запрещена".format(self.ckey)
        if self.journal.stopped(self.ckey):
            return "есть STOP-файл"
        try:
            require_writable(cfg, self.ckey, self.account, self.clock())
        except Refusal as e:
            return str(e)
        parents = set()
        prot = E._protected_set(self.graph, self.account, self.client, out=lambda _s: None,
                                live=self.live, parents=parents)
        camp = str(self.camp) if self.camp else ""
        if {self.old, camp} & (prot | parents):
            return "группа {} или её кампания стала защищённой".format(self.old)
        return None

    def gate(self, alarm, cur_new=None):
        why = self._blocked()
        if why is None:
            return
        if alarm:
            raise _Alarm("запись запрещена ({}): старая группа {} и новая {}, см. журнал, "
                         "разберите вручную".format(why, self.old, cur_new or "—"))
        raise Refusal("запись запрещена: " + why)


# ---------- чтение живого состояния ----------

def _read_group(ctx, oid):
    snap = E._read(ctx.graph.get, oid, {"fields": GROUP_FIELDS})
    if not isinstance(snap, dict) or str(snap.get("id")) != str(oid):
        raise Refusal("группа {} не вернулась из Graph".format(oid))
    if str(snap.get("account_id")) != _digits(ctx.account):
        raise Refusal("группа {} не принадлежит кабинету {}".format(oid, ctx.account))
    if E.TYPE_MARK["adset"] not in snap:
        raise Refusal("объект {} не группа".format(oid))
    return snap


def _read_campaign(ctx, cid):
    snap = E._read(ctx.graph.get, cid, {"fields": CAMP_FIELDS})
    if not isinstance(snap, dict) or str(snap.get("id")) != str(cid):
        raise Refusal("кампания {} не вернулась из Graph".format(cid))
    if str(snap.get("account_id")) != _digits(ctx.account):
        raise Refusal("кампания {} не принадлежит кабинету {}".format(cid, ctx.account))
    if E.TYPE_MARK["campaign"] not in snap:
        raise Refusal("объект {} не кампания".format(cid))
    return snap


def _read_ads(ctx, gid):
    items = E._read(ctx.graph.get_all, str(gid) + "/ads",
                    {"fields": AD_FIELDS, "limit": E.LIST_LIMIT})
    out = []
    for a in items:
        if not isinstance(a, dict) or not a.get("id"):
            raise Refusal("у группы {} объявление без id".format(gid))
        out.append(a)
    return sorted(out, key=lambda a: str(a["id"]))


def _creative_pair(ad):
    cr = ad.get("creative") or {}
    return (str(cr.get("id") or ""), str(cr.get("effective_object_story_id") or ""))


def _ad_sig(ad):
    return (str(ad.get("id")), str(ad.get("name") or ""), str(ad.get("status")),
            str(ad.get("source_ad_id") or "")) + _creative_pair(ad)


def _map_ads(old_ads, new_ads):
    """Каждому старому объявлению — ровно одно новое. Возвращает [(old, new)] или текст расхождения."""
    if len(new_ads) != len(old_ads):
        return "объявлений в копии {}, в старой {}".format(len(new_ads), len(old_ads))
    used = set()
    pairs = []
    for a in old_ads:
        cands = [n for n in new_ads if str(n.get("source_ad_id")) == str(a["id"])]
        if not cands:
            cands = [n for n in new_ads if _creative_pair(n) == _creative_pair(a)]
        if len(cands) != 1:
            return "объявление {}: найдено соответствий {}".format(a["id"], len(cands))
        n = cands[0]
        if str(n["id"]) in used:
            return "новое объявление {} сопоставлено дважды".format(n["id"])
        used.add(str(n["id"]))
        if _creative_pair(n) != _creative_pair(a):
            return "объявление {}: креатив или story id не совпадает".format(a["id"])
        if a.get("status") not in (ACTIVE, PAUSED):
            return "объявление {}: статус {} не разбираем".format(a["id"], a.get("status"))
        pairs.append((a, n))
    return pairs


def _group_diff(before, now_snap, skip):
    keys = (set(before) | set(now_snap)) - skip
    return sorted(k for k in keys if not X.same(before.get(k), now_snap.get(k)))


def _new_mismatch(ctx, new, want):
    """Полная сверка новой группы. Список расхождений (пусто = всё сошлось)."""
    b = ctx.before
    g = _read_group(ctx, new)
    bad = []
    if str(g.get("campaign_id")) != ctx.camp:
        bad.append("campaign_id")
    if g.get("status") != want:
        bad.append("status={}".format(g.get("status")))
    if not X.same(ctx.expected, _meta_strip(ctx.expected, g.get("targeting"))):
        bad.append("targeting")
    bad += _group_diff(b["group"], g, NEW_SKIP)
    ads = _read_ads(ctx, new)
    mapped = _map_ads(b["ads"], ads)
    if isinstance(mapped, str):
        bad.append("объявления: " + mapped)
    else:
        for a, n in mapped:
            if n.get("status") != a.get("status"):
                bad.append("объявление {}: статус {} вместо {}".format(
                    n["id"], n.get("status"), a.get("status")))
    return bad


def _old_same(ctx, g, ads, ignore_status):
    skip = OLD_SKIP | ({"status"} if ignore_status else set())
    if _group_diff(ctx.before["group"], g, skip):
        return False
    return [_ad_sig(a) for a in ads] == [_ad_sig(a) for a in ctx.before["ads"]]


def _parse_time(text):
    """Время из Graph («2026-12-22T10:00:01+0000» или ISO). None — не разобрано."""
    if not text:
        return None
    for fmt in ("%Y-%m-%dT%H:%M:%S%z",):
        try:
            return datetime.strptime(str(text), fmt)
        except ValueError:
            pass
    try:
        return datetime.fromisoformat(str(text))
    except ValueError:
        return None


# ---------- шаги ----------

def _find_copies(ctx):
    """Перед копией: группы кампании, не из списка на старте, с нашей меткой или источником старой."""
    before_ids = set(ctx.before["campaign_group_ids"])
    items = E._read(ctx.graph.get_all, ctx.account + "/adsets",
                    {"fields": COPY_LIST_FIELDS, "limit": E.LIST_LIMIT})
    found = []
    for g in items:
        gid = str(g.get("id"))
        if str(g.get("campaign_id")) != ctx.camp or gid in before_ids:
            continue
        name = str(g.get("name") or "")
        if name.endswith(ctx.marker) or str(g.get("source_adset_id")) == ctx.old:
            found.append(gid)
    return found


def _candidates(ctx, rs):
    """Строгий кандидат копии (ответ потерян, повтор): источник старая, кампания та же, не из списка
    на старте, created_time не раньше replace_copy_intent. Возвращает список id."""
    intent = _last(rs, "replace_copy_intent")
    if intent is None:
        return []
    t0 = E._ts_of(intent)
    before_ids = set(ctx.before["campaign_group_ids"])
    items = E._read(ctx.graph.get_all, ctx.account + "/adsets",
                    {"fields": COPY_LIST_FIELDS, "limit": E.LIST_LIMIT})
    out = []
    for g in items:
        gid = str(g.get("id"))
        if str(g.get("source_adset_id")) != ctx.old or str(g.get("campaign_id")) != ctx.camp:
            continue
        if gid in before_ids:
            continue
        created = _parse_time(g.get("created_time"))
        if created is None or created < t0:
            continue
        out.append(gid)
    return out


def _wait_activity(ctx, new):
    """Копия создана нашим пользователем: в активностях кабинета есть create_ad_set с этим id
    и actor_id равным me. Ждём с пределом (активности опаздывают)."""
    me = E._read(ctx.graph.get, "me", {"fields": "id"})
    me_id = str(me.get("id") or "") if isinstance(me, dict) else ""
    if not me_id:
        raise _Review("копия {}: не определён наш пользователь (me), проверьте в Ads Manager".format(new))
    start = ctx.clock()
    while True:
        items = E._read(ctx.graph.get_all, ctx.account + "/activities",
                        {"fields": ACT_FIELDS, "limit": E.LIST_LIMIT})
        for a in items:
            if (a.get("event_type") == ACT_TYPE and str(a.get("object_id")) == new
                    and str(a.get("actor_id")) == me_id):
                return
        if ctx.clock() - start > LIMIT_WAIT:
            raise _Review("копия {}: нет create_ad_set от нашего пользователя в активностях кабинета"
                          .format(new))
        ctx.sleep(POLL)


def _verify_copy(ctx, new, name_check):
    """Копия — наша и как старая (все настройки, targeting тоже). name_check — имя с нашей меткой."""
    g = _read_group(ctx, new)
    if name_check and not str(g.get("name") or "").endswith(ctx.marker):
        raise _Review("копия {}: имя без нашей метки, ответ Meta не совпал с копией".format(new))
    if str(g.get("campaign_id")) != ctx.camp:
        raise _Review("копия {}: не в кампании {}".format(new, ctx.camp))
    if g.get("status") != PAUSED:
        raise _Review("копия {}: статус {} вместо PAUSED".format(new, g.get("status")))
    diff = _group_diff(ctx.before["group"], g, NEW_SKIP)
    if not X.same(ctx.before["group"].get("targeting"), g.get("targeting")):
        diff.append("targeting")
    if diff:
        raise _Review("копия {} не как старая: {}".format(new, ", ".join(sorted(diff))))
    _wait_activity(ctx, new)


def _copy(ctx):
    """Шаг 1: новая группа (первый запуск). Лишних групп быть не должно; POST — после intent."""
    found = _find_copies(ctx)
    if found:
        raise _Review("до копии в кампании уже есть группа: {}".format(", ".join(found)))
    ctx.gate(alarm=False)
    params = {"campaign_id": ctx.camp, "deep_copy": True, "status_option": PAUSED,
              "rename_options": {"rename_strategy": "ONLY_TOP_LEVEL_RENAME",
                                 "rename_suffix": ctx.marker}}
    path = ctx.old + "/copies"
    req = {"path": path, "params": params}
    ctx.write("replace_copy_intent", ctx.old, request=req)
    resp, lost = None, False
    try:
        resp = ctx.graph.post(path, params)
    except GraphError:
        lost = True  # ответ потерян или отказ: проверим по признакам
    if not lost:
        new = resp.get("copied_adset_id") if isinstance(resp, dict) else None
        if not new:
            raise _Review("ответ Meta на копию без id: проверьте в Ads Manager")
        new = str(new)
        ctx.write("replace_copied", new, request=req, response=resp)
        _verify_copy(ctx, new, name_check=True)
        return new
    cands = _candidates(ctx, ctx.rs())
    if len(cands) != 1:
        raise _Review("ответ Meta на копию потерян, подходящих групп {}: проверьте в Ads Manager"
                      .format(len(cands)))
    new = cands[0]
    ctx.write("replace_copied", new, request=req, note="ответ потерян, найдена по признакам")
    _verify_copy(ctx, new, name_check=False)
    return new


def _ads_step(ctx, new):
    """Шаг 3: статусы объявлений новой группы по старым (POST только в новые объявления)."""
    mapped = _map_ads(ctx.before["ads"], _read_ads(ctx, new))
    if isinstance(mapped, str):
        raise _Review("объявления копии: " + mapped)
    for a, n in mapped:
        if a.get("status") == ACTIVE and n.get("status") == PAUSED:
            want = ACTIVE
        elif a.get("status") == PAUSED and n.get("status") != PAUSED:
            want = PAUSED
        else:
            continue
        ctx.gate(alarm=False)
        ctx.write("replace_ad_status_intent", str(n["id"]), request={"status": want})
        ctx.post(str(n["id"]), {"status": want})


def _targeting(ctx, new):
    """Шаг 2: targeting только в новую группу, только пока она PAUSED и не активировалась."""
    g = _read_group(ctx, new)
    if g.get("status") != PAUSED or new == ctx.old:
        return
    ctx.gate(alarm=False)
    ctx.write("replace_targeting_intent", new, request={"targeting": ctx.expected})
    ctx.post(new, {"targeting": ctx.expected})


def _settle(ctx, new):
    """Ждём Meta: группа вышла из IN_PROCESS и два чтения подряд равны (updated_time не в счёт).
    Предел SETTLE_LIMIT по часам ctx.clock; не дождались — Refusal без РАЗБОРА: повторите позже."""
    start = ctx.clock()
    prev = None
    while True:
        if ctx.clock() - start > SETTLE_LIMIT:
            raise Refusal("группа {} ещё обрабатывается в Meta (IN_PROCESS или меняется): "
                          "повторите позже".format(new))
        g = _read_group(ctx, new)
        if g.get("effective_status") == "IN_PROCESS":
            prev = None
            ctx.sleep(SETTLE_POLL)
            continue
        snap = X.canon(X.norm({k: v for k, v in g.items() if k != "updated_time"}))
        if prev is not None and prev == snap:
            return
        prev = snap
        ctx.sleep(SETTLE_GAP)


def _ads_ready(ctx, new, wait):
    """Объявления новой группы (для тех, что у старой ACTIVE): effective_status из ADS_OK; из
    ADS_WAIT — ждём с пределом (wait=True); прочее или не дождались — РАЗБОР."""
    start = ctx.clock()
    while True:
        mapped = _map_ads(ctx.before["ads"], _read_ads(ctx, new))
        if isinstance(mapped, str):
            raise _Review("объявления новой группы: " + mapped)
        pending = []
        for a, n in mapped:
            if a.get("status") != ACTIVE:
                continue
            st = str(n.get("effective_status"))
            if st in ADS_OK:
                continue
            if st in ADS_WAIT:
                pending.append("{}={}".format(n["id"], st))
                continue
            raise _Review("объявление {} новой группы: effective_status {} не допускается".format(
                n["id"], st))
        if not pending:
            return
        if not wait or ctx.clock() - start > LIMIT_WAIT:
            raise _Review("объявления новой группы не готовы: {}".format(", ".join(pending)))
        ctx.sleep(POLL)


def _created_by_me(ctx, new):
    """Одно чтение активностей: create_ad_set по new от нашего пользователя."""
    me = E._read(ctx.graph.get, "me", {"fields": "id"})
    me_id = str(me.get("id") or "") if isinstance(me, dict) else ""
    if not me_id:
        return False
    items = E._read(ctx.graph.get_all, ctx.account + "/activities",
                    {"fields": ACT_FIELDS, "limit": E.LIST_LIMIT})
    return any(a.get("event_type") == ACT_TYPE and str(a.get("object_id")) == new
               and str(a.get("actor_id")) == me_id for a in items)


def _own_copy(ctx, new, g):
    """Группа new — наша копия: id из ответа /copies (replace_copied с response) или однозначно
    доказанная (один кандидат после intent, имя с нашей меткой, create_ad_set от нас)."""
    rs = ctx.rs()
    rec = _last(rs, "replace_copied")
    if rec is not None and str(rec.get("object_id")) == new and rec.get("response"):
        return True
    if not str(g.get("name") or "").endswith(ctx.marker or "\0"):
        return False
    if _candidates(ctx, rs) != [new]:
        return False
    return _created_by_me(ctx, new)


def _pause_new(ctx, new):
    """Пауза СВОЕЙ новой группы. Разрешена даже при запрете записи (STOP, срок, режим).
    Чужую или не доказанную группу не трогаем: тревога."""
    g = _read_group(ctx, new)
    if g.get("status") == PAUSED:
        return
    if not _own_copy(ctx, new, g):
        raise _Alarm("группа {} не доказана как наша копия: на паузу не ставлю, проверьте в Ads "
                     "Manager".format(new))
    ctx.write("replace_pause_new_intent", new, request={"status": PAUSED})
    try:
        ctx.graph.post(new, {"status": PAUSED})
    except GraphError:
        pass  # проверим живым GET ниже
    if _read_group(ctx, new).get("status") != PAUSED:
        raise _Alarm("новая группа {} не поставилась на паузу".format(new))


def _pause_old(ctx, new):
    """Шаг 5: перед паузой старой — окно, сверка новой, объявления, запреты; пауза; живой GET.
    Новую включать можно только после replace_old_paused (подтверждённой паузы нашим 2xx и GET)."""
    if ctx.window:
        msg = _window_problem(ctx.graph, ctx.account, ctx.clock)
        if msg:
            raise _Review("{}: старую группу не трогаю".format(msg))
    g = _read_group(ctx, ctx.old)
    ads = _read_ads(ctx, ctx.old)
    if g.get("status") != ACTIVE or not _old_same(ctx, g, ads, False):
        raise _Review("старая группа изменилась до паузы: проверьте в Ads Manager")
    mism = _new_mismatch(ctx, new, PAUSED)
    if mism:
        raise _Review("новая группа {} не сходится перед паузой старой: {}".format(
            new, ", ".join(mism)))
    g_new = _read_group(ctx, new)
    if g_new.get("effective_status") == WITH_ISSUES or any(
            a.get("effective_status") == WITH_ISSUES for a in _read_ads(ctx, new)):
        raise _Review("новая группа {} или её объявление в статусе WITH_ISSUES: старую не трогаю"
                      .format(new))
    _ads_ready(ctx, new, wait=True)
    ctx.gate(alarm=False)
    ctx.write("replace_pause_old_intent", ctx.old, request={"status": PAUSED})
    try:
        ctx.graph.post(ctx.old, {"status": PAUSED})
    except GraphError as e:
        raise _Review("пауза старой: ответ Meta потерян или ошибка ({}): новую не включаю, "
                      "проверьте в Ads Manager".format(e.message))
    try:
        g2 = _read_group(ctx, ctx.old)
        ads2 = _read_ads(ctx, ctx.old)
    except Refusal as e:
        raise _Review("после паузы старой не прочитано: {}".format(e)) from None
    if g2.get("status") != PAUSED or not _old_same(ctx, g2, ads2, True):
        raise _Review("после паузы старая группа не PAUSED или изменена: новую не включаю")
    ctx.write("replace_old_paused", ctx.old, after={"status": PAUSED},
              note="подтверждено нашим 2xx и живым GET")


def _restore_old(ctx):
    """Вернуть старую в ACTIVE — только если её живое состояние равно снимку, где менялся лишь status."""
    g = _read_group(ctx, ctx.old)
    ads = _read_ads(ctx, ctx.old)
    if g.get("status") == ACTIVE and _old_same(ctx, g, ads, False):
        return
    if g.get("status") != PAUSED or not _old_same(ctx, g, ads, True):
        raise _Alarm("старая группа {} изменена, восстановление не делаю".format(ctx.old))
    ctx.gate(alarm=True, cur_new=None)
    try:
        ctx.graph.post(ctx.old, {"status": ACTIVE})
    except GraphError:
        pass
    g2 = _read_group(ctx, ctx.old)
    if g2.get("status") != ACTIVE or not _old_same(ctx, g2, _read_ads(ctx, ctx.old), False):
        raise _Alarm("старая группа {} не вернулась в ACTIVE точно по снимку".format(ctx.old))


def _rolled_back(ctx, new):
    _pause_new(ctx, new)
    _restore_old(ctx)
    ctx.write("replace_rolled_back", new, note="активация отклонена, старая возвращена")
    ctx.out("ОТКАТ: активация новой отклонена, старая группа {} возвращена в ACTIVE".format(ctx.old))
    return EXIT_REVIEW


def _clean_reject(ctx, new):
    """Активация явно отклонена и ничего не поменялось: новая PAUSED, старая как после нашей паузы."""
    try:
        g_new = _read_group(ctx, new)
        g_old = _read_group(ctx, ctx.old)
        return (g_new.get("status") == PAUSED and g_old.get("status") == PAUSED
                and _old_same(ctx, g_old, _read_ads(ctx, ctx.old), True))
    except Refusal:
        return False


def _activation_unknown(e):
    """Исход POST активации неизвестен (не отказ): сеть, 5xx, 408/429, лимиты Meta, is_transient."""
    if not e.definitive:
        return True
    if getattr(e, "http", None) in UNKNOWN_HTTP:
        return True
    if isinstance(getattr(e, "http", None), int) and e.http >= 500:
        return True
    return e.code in UNKNOWN_META


def _activate(ctx, new):
    """Шаг 6: включить новую. Явный отказ Meta и чистое состояние — откат старой (единственное
    исключение). Всё прочее после паузы старой — новую на паузу и РАЗБОР."""
    try:
        ctx.gate(alarm=False)
    except Refusal as e:
        raise _Review("перед включением новой: {}".format(e)) from None
    try:  # свежий GET старой и её объявлений прямо перед включением: PAUSED, как в снимке, бюджет тоже
        g_old = _read_group(ctx, ctx.old)
        ads_old = _read_ads(ctx, ctx.old)
    except Refusal as e:
        raise _Review("перед включением новой не прочитана старая группа: {}".format(e)) from None
    budget_same = all(g_old.get(k) == ctx.before["group"].get(k)
                      for k in ("daily_budget", "lifetime_budget"))
    if g_old.get("status") != PAUSED or not budget_same or not _old_same(ctx, g_old, ads_old, True):
        raise _Review("перед включением новой старая группа {} не PAUSED или изменена как по снимку: "
                      "новую не включаю".format(ctx.old))
    ctx.write("replace_activate_intent", new, request={"status": ACTIVE})
    try:
        ctx.graph.post(new, {"status": ACTIVE})
    except GraphError as e:
        if e.definitive and not _activation_unknown(e) and _clean_reject(ctx, new):
            return _rolled_back(ctx, new)
        raise _Review("включение новой: ответ Meta не понятен ({}): проверьте в Ads Manager"
                      .format(e.message))
    try:
        g = _read_group(ctx, new)
        go = _read_group(ctx, ctx.old)
        if go.get("status") != PAUSED:
            raise _Review("старая группа {} стала {} после включения новой".format(
                ctx.old, go.get("status")))
        if not _old_same(ctx, go, _read_ads(ctx, ctx.old), True):
            raise _Review("старая группа {} изменилась после паузы".format(ctx.old))
        if g.get("status") != ACTIVE:
            raise _Review("новая группа {} не ACTIVE после включения (статус {})".format(
                new, g.get("status")))
        mism = _new_mismatch(ctx, new, ACTIVE)
        if mism:
            raise _Review("сверка новой после включения: " + ", ".join(mism))
        _ads_ready(ctx, new, wait=True)
    except Refusal as e:
        raise _Review("проверка после включения: {}".format(e)) from None
    ctx.write("replace_done", new, after={"status": ACTIVE},
              note="новая включена, старая на паузе")
    return EXIT_OK


def _repeat(ctx, rs):
    """Повтор (replace_start есть, итога нет): ничего не включает и не копирует, targeting не пишет.
    Только читает; обе ACTIVE и старт не дальше часа — пауза своей новой. Итог — РАЗБОР."""
    new = _new_id(rs)
    if new is None:
        cands = _candidates(ctx, rs)
        if len(cands) != 1:
            raise _Review("повтор запуска: копия не найдена однозначно (подходящих групп {}), "
                          "замена не продолжается".format(len(cands)))
        new = cands[0]
    g_old = _read_group(ctx, ctx.old)
    g_new = _read_group(ctx, new)
    what = "старая {}: {}, новая {}: {}".format(ctx.old, g_old.get("status"), new,
                                               g_new.get("status"))
    st = _last(rs, "replace_start")
    if (g_old.get("status") == ACTIVE and g_new.get("status") == ACTIVE
            and ctx.clock() - E._ts_of(st) <= REPEAT_HOUR):
        _pause_new(ctx, new)
        what += "; новая поставлена на паузу"
    raise _Review("повтор запуска, замена не продолжается (включать и копировать нельзя); сейчас "
                  + what)


def _guard_double(ctx):
    """Выход с ошибкой в первом запуске: если новая ACTIVE — новую на паузу (старую не трогаем).
    True — пауза сделана. Не удалось прочитать статусы — тревога (состояние неизвестно)."""
    new = _new_id(ctx.rs())
    if not ctx.live or not new:
        return False
    try:
        g_old = _read_group(ctx, ctx.old)
        g_new = _read_group(ctx, new)
    except Refusal:
        raise _Alarm("не удалось прочитать статусы групп {} и {} на выходе: проверьте в Ads "
                     "Manager".format(ctx.old, new)) from None
    if g_new.get("status") == ACTIVE:
        _pause_new(ctx, new)  # _Alarm, если пауза не прошла
        return True
    return False


def _steps(ctx):
    rs = ctx.rs()
    if _has(rs, "replace_done"):
        ctx.out("замена уже выполнена: группа {} → {}".format(ctx.old, _new_id(rs)))
        return EXIT_OK
    if _has(rs, "replace_rolled_back"):
        ctx.out("замена откатана: нужен новый id предложения")
        return EXIT_REVIEW
    if _has(rs, "replace_review"):
        ctx.out("РАЗБОР: см. журнал (replace_review), замена стоит")
        return EXIT_REVIEW
    if ctx.repeat:
        return _repeat(ctx, rs)
    new = _copy(ctx)
    if _read_group(ctx, new).get("status") == ACTIVE:
        _pause_new(ctx, new)
        raise _Alarm("новая группа {} была ACTIVE до паузы старой: поставлена на паузу".format(new))
    _targeting(ctx, new)
    _settle(ctx, new)
    _ads_step(ctx, new)
    mism = _new_mismatch(ctx, new, PAUSED)
    if mism:
        raise _Review("сверка копии: " + ", ".join(mism))
    ctx.write("replace_verified", new, note="копия сверена с ожидаемым")
    _pause_old(ctx, new)
    return _activate(ctx, new)


def _body(ctx):
    try:
        try:
            code = _steps(ctx)
        except (_Review, _Alarm, Refusal) as e:
            if not ctx.repeat and _guard_double(ctx):
                raise _Review("старая и новая были ACTIVE: новая поставлена на паузу; "
                              + str(e)) from None
            raise
    except _Review as e:
        ctx.write("replace_review", ctx.old, note=str(e))
        ctx.out("РАЗБОР: " + str(e))
        return EXIT_REVIEW
    except _Alarm as e:
        ctx.write("replace_alarm", ctx.old, note=str(e))
        _alarm_alert(ctx, str(e))
        ctx.out("ТРЕВОГА: " + str(e))
        return EXIT_ALARM
    if code == EXIT_OK:
        ctx.out("замена готова: старая группа {} на паузе, новая включена".format(ctx.old))
    return code


def _snapshot(ctx, client, old):
    """Снимок и проверки старой группы (живой GET). Всё — до записи в журнал и до POST."""
    prot_parents = set()
    g = _read_group(ctx, old)
    if g.get("status") != ACTIVE:
        raise Refusal("старая группа {}: статус {}, замена только для ACTIVE (статус группы, "
                      "не effective_status)".format(old, g.get("status")))
    camp = g.get("campaign_id")
    if not camp:
        raise Refusal("группа {}: нет campaign_id".format(old))
    camp = str(camp)
    prot = E._protected_set(ctx.graph, ctx.account, client, out=ctx.out, live=ctx.live,
                            parents=prot_parents)
    if {old, camp} & (prot | prot_parents):
        raise Refusal("группа {} или её кампания содержит защищённое: замена запрещена".format(old))
    c = _read_campaign(ctx, camp)
    ctx.camp = camp
    for where, obj in (("группа", g), ("кампания", c)):
        raw = obj.get("lifetime_budget")
        if raw not in (None, ""):
            v = E._int_or_none(raw)
            if v is None or v > 0:
                raise Refusal("{} {}: lifetime_budget больше 0 или не число, замена запрещена"
                              .format(where, obj.get("id")))
    g_budget = E._int_or_none(g.get("daily_budget")) or 0
    c_budget = E._int_or_none(c.get("daily_budget")) or 0
    if (g_budget > 0) == (c_budget > 0):
        raise Refusal("бюджет должен быть ровно в одном месте: у группы или у кампании (CBO)")
    if c_budget > 0:
        raise Refusal("замена при CBO (daily_budget у кампании) пока не поддерживается")
    ads = _read_ads(ctx, old)
    if g.get("effective_status") == WITH_ISSUES or any(
            a.get("effective_status") == WITH_ISSUES for a in ads):
        raise Refusal("группа {} или её объявление в статусе WITH_ISSUES: замена запрещена".format(old))
    if not 1 <= len(ads) <= MAX_ADS:
        raise Refusal("объявлений в группе {}: {}, замена только для 1..{}".format(
            old, len(ads), MAX_ADS))
    for a in ads:
        if not _creative_pair(a)[0] or not _creative_pair(a)[1]:
            raise Refusal("объявление {}: нет creative.id или effective_object_story_id".format(a["id"]))
    targeting = g.get("targeting")
    if not isinstance(targeting, dict):
        raise Refusal("группа {}: нет targeting".format(old))
    if targeting.get("user_age_unknown") is False:  # Meta дописала флаг (факты живой пробы): в копии снимаем,
        targeting = {k: v for k, v in targeting.items() if k != "user_age_unknown"}  # сырая группа — в before
    fix = ctx.prop["actions"][0]["fix"]
    fixact = {"type": fix["type"], "object": "adset", "object_id": old,
              "from": fix["from"], "to": fix["to"]}
    where = "replace_adset {}".format(old)
    expected = X.build(fixact, targeting, g.get("optimization_goal"), where)
    if X.same(expected, targeting):
        raise Refusal("{}: нечего менять, ожидаемое равно текущему".format(where))
    unknown = X.unknown_fields(targeting)
    if unknown:
        raise Refusal("{}: незнакомые поля targeting: {}".format(where, ", ".join(unknown)))
    _meta_refusals(expected, where)
    if g.get("attribution_spec") is None:
        ctx.note_start = "attribution_spec: Meta не отдала у старой группы, сверить нельзя"
        ctx.out("ВНИМАНИЕ: " + ctx.note_start)
    camp_groups = sorted(str(x["id"]) for x in E._read(
        ctx.graph.get_all, ctx.account + "/adsets",
        {"fields": "id,campaign_id", "limit": E.LIST_LIMIT})
        if str(x.get("campaign_id")) == camp)
    ctx.before = {"group": g, "campaign": c, "ads": ads, "campaign_group_ids": camp_groups,
                  "statuses": {"group": g.get("status"),
                               "group_effective": g.get("effective_status"),
                               "campaign": c.get("status"),
                               "campaign_effective": c.get("effective_status")}}
    ctx.expected = expected
    return expected


def _print_plan(ctx, expected):
    b = ctx.before
    ctx.out("замена: старая группа {} «{}» в кампании {}".format(
        ctx.old, b["group"].get("name"), ctx.camp))
    ctx.out("  объявлений: {}; статусы: {}".format(len(b["ads"]), b["statuses"]))
    for line in X.diff(b["group"].get("targeting"), expected):
        ctx.out("  targeting: " + line)


# ---------- вход ----------

def alive_path(data_dir):
    return os.path.join(data_dir, ALIVE_NAME)


def write_alive(data_dir, now):
    """Отметка авто-очереди: пишет авто-очередь после сверок и до новых заявок."""
    E._check_now(now)
    path = alive_path(data_dir)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(now.isoformat() + "\n")
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def _check_queue(cfg, now):
    """Новая замена с live стартует только при блоке auto_queue и свежей отметке auto.alive."""
    if not isinstance(cfg.get("auto_queue"), dict):
        raise Refusal("замена без работающей очереди не стартует: нужен блок auto_queue в config")
    try:
        with open(alive_path(cfg["data_dir"]), encoding="utf-8") as f:
            ts = datetime.fromisoformat(f.read().strip())
    except (OSError, ValueError):
        raise Refusal("замена без работающей очереди не стартует: нет отметки auto.alive") from None
    if ts.tzinfo is None:
        raise Refusal("замена без работающей очереди не стартует: auto.alive без часового пояса")
    age = now - ts
    if age < timedelta(0) or age > ALIVE_MAX:
        raise Refusal("замена без работающей очереди не стартует: отметка auto.alive старше 30 минут "
                      "или из будущего")


def _run(prop, ph, cfg, journal, graph_factory, live, now, out, approve, clock, resume_only,
         sleep=None, window=True, queue_check=True):
    live = E._live_flag(cfg, live)
    E._check_now(now)
    P.validate_proposal(prop)
    acts = prop["actions"]
    if len(acts) != 1 or acts[0]["type"] != TYPE:
        raise Refusal("replace: в предложении нужно ровно одно действие replace_adset")
    if not isinstance(ph, str) or not ph:
        raise Refusal("нет хэша предложения")
    aid = "{}#1".format(prop["id"])
    old = str(acts[0]["object_id"])
    clock = clock if clock is not None else E._default_clock(now)
    recs = journal.records()
    _check_id_busy(prop, ph, recs)
    rs = _recs(journal, aid)
    started = _has(rs, "replace_start")
    if not started and not resume_only:
        if live and queue_check:
            _check_queue(cfg, now)
        _offline_start(prop, cfg, journal, live, now)
        _check_new_start(prop, ph, cfg, journal, now, recs, old)
        if live:
            _check_alert(prop, recs)
        if window:
            msg = _window_problem(graph_factory(live), prop["account"], clock)
            if msg:
                raise Refusal(msg)
    if started:  # замена уже начата: приёмку не спрашиваем, берём из журнала
        accepted_by = _last(rs, "replace_start").get("accepted_by")
    elif not resume_only:
        accepted_by = E._approve_step(prop, ph, journal, now, live, out, approve, clock)
    else:
        accepted_by = None
    if live:
        with journal.lock():
            journal.require_initialized()
            return _locked(prop, ph, aid, old, cfg, journal, graph_factory, live, now, out,
                           clock, accepted_by, started, resume_only, sleep, window)
    return _locked(prop, ph, aid, old, cfg, journal, graph_factory, live, now, out, clock,
                   accepted_by, started, resume_only, sleep, window)


def _locked(prop, ph, aid, old, cfg, journal, graph_factory, live, now, out, clock,
            accepted_by, started, resume_only, sleep, window=True):
    if live and not started and not resume_only:
        _check_new_start(prop, ph, cfg, journal, now, journal.records(), old)  # ещё раз под lock
        _check_alert(prop, journal.records())
    client = get_client(cfg, prop["client"])
    if live:
        E._need_ids(client, True)  # защищённые без id в live: отказ до GET
    if started:
        st = _last(_recs(journal, aid), "replace_start")
        req = st["request"]
        if req.get("sha") != ph or req.get("proposal", {}).get("id") != prop["id"]:
            raise Refusal("замена уже начата с другим предложением, нужен его файл")
    graph = graph_factory(live)
    ctx = _Ctx(prop, ph, aid, cfg, journal, graph, client, live, now, out, clock, accepted_by,
               sleep=sleep or time.sleep, window=window)
    if started:
        ctx.repeat = True
        ctx.before = st["before"]
        ctx.expected = req["expected"]
        ctx.marker = req["marker"]
        ctx.camp = req["campaign"]
        if st.get("note"):
            out("из журнала: " + st["note"])
    else:
        ctx.marker = E.marker(aid, ph)
        expected = _snapshot(ctx, client, old)
        _print_plan(ctx, expected)
        ctx.write("replace_start", old, before=ctx.before, note=ctx.note_start,
                  request={"expected": expected, "marker": ctx.marker, "sha": ph,
                           "proposal": prop, "campaign": ctx.camp, "fix": prop["actions"][0]["fix"]})
    if not live:
        if started:
            out("замена в журнале: состояние см. replace_* записи, без --live ничего не пишется")
            return EXIT_OK
        out("план замены готов: без --live ничего не записано")
        return EXIT_OK
    return _body(ctx)


def run(prop, ph, cfg, journal, graph_factory, live, now, out=print, approve=None, clock=None,
        sleep=None, window=True, queue_check=True):
    """Замена группы: первый запуск или продолжение по журналу. Возвращает код 0/1/2.
    clock и sleep — часы и пауза (по умолчанию время системы); в тестах подменяются.
    window=False — без проверки окна первого часа суток (только для пробы).
    queue_check=False — без проверки живой авто-очереди (только для пробы)."""
    return _run(prop, ph, cfg, journal, graph_factory, live, now, out, approve, clock, False,
                sleep, window, queue_check)


def resume(action_id, cfg, journal, graph_factory, live, now, out=print, clock=None, sleep=None):
    """Продолжить замену по журналу без файла предложения (предложение взято из replace_start).
    По новому правилу повтор не включает и не копирует: итог — РАЗБОР (или пауза своей новой)."""
    st = None
    for r in journal.records():
        if r.get("type") == TYPE and r.get("action_id") == action_id and r.get("event") == "replace_start":
            st = r
    if st is None:
        raise Refusal("замена {} не начата: нечего продолжать".format(action_id))
    prop = st["request"]["proposal"]
    return _run(prop, st["hash"], cfg, journal, graph_factory, live, now, out, None, clock, True,
                sleep)
