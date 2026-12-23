"""Исполнитель предложений Meta Ads и откат.

Любое сомнение или неожиданный ответ = Refusal, запись не делается.
Фабрика графа вызывается только после всех офлайн-проверок.
"""

import hashlib
import os
import pwd
import re
import time
from datetime import datetime, timedelta, timezone

from metaexec import createrules as C
from metaexec import fixes as X
from metaexec import names as N
from metaexec import proposal as P
from metaexec.approval import Denied, Unavailable
from metaexec.config import access_expired, get_client, require_writable
from metaexec.errors import Refusal
from metaexec.graph import RETRY_CODES, GraphError
from metaexec.journal import CREATE_TYPES

ACTIVE = "ACTIVE"
PAUSED = "PAUSED"
CANCEL_SUFFIX = " [отменено]"
LIST_LIMIT = 100
ROLLBACK_TYPES = ("rename", "budget", "create_campaign", "create_adset", "copy_adset")
CREATED_KIND = {"create_campaign": "campaign", "create_adset": "adset", "copy_adset": "adset"}
EDGE_OF = {"campaign": "campaigns", "adset": "adsets", "ad": "ads"}
CREATE_NAME_TYPES = ("create_campaign", "create_adset", "copy_adset")
CREATE_ADSET_TYPES = ("create_adset", "copy_adset")
FIELDS = {
    "campaign": ("id,account_id,name,status,effective_status,updated_time,daily_budget,objective,"
                 "lifetime_budget"),
    "adset": ("id,account_id,name,status,effective_status,updated_time,daily_budget,campaign_id,"
              "optimization_goal,lifetime_budget,targeting,promoted_object,billing_event,"
              "bid_strategy,bid_amount,destination_type,attribution_spec,dsa_beneficiary,"
              "dsa_payor"),
    "ad": "id,account_id,name,status,effective_status,updated_time,campaign_id,adset_id",
}
# поле, по которому отличается тип объекта: без него ответ — не того типа
TYPE_MARK = {"campaign": "objective", "adset": "optimization_goal", "ad": "adset_id"}
BUDGET_WINDOW = timedelta(hours=72)
ETALON_FIELDS = ("account_id,name,campaign_id,targeting,optimization_goal,billing_event,"
                 "promoted_object,daily_budget,lifetime_budget,bid_strategy,bid_amount,"
                 "destination_type,attribution_spec,dsa_beneficiary,dsa_payor")
ID_KEYS = ("object_id", "campaign_id", "source_adset_id", "etalon_adset_id")
_DIGITS = re.compile(r"[0-9]{1,30}")
RESOLVE_EVENT = {"done": "resolved_done", "failed": "resolved_failed"}
REASON_MAX = 500
RECONCILE_WAIT = timedelta(minutes=10)
PARENT_FIELD = {"adsets": "campaign_id", "ads": "adset_id"}
DEAD_STATUSES = ("DELETED", "ARCHIVED")


def marker(aid, prop_hash):
    """Метка создаваемого объекта: остаётся в имени, по ней ищем после обрыва."""
    return " [mx {} {}]".format(aid, prop_hash[:8])


# ---------- общие помощники ----------

def _ts(now):
    return now.astimezone(timezone.utc).isoformat()


def _check_now(now):
    if not isinstance(now, datetime) or now.tzinfo is None or now.utcoffset() is None:
        raise Refusal("now: нужно время с часовым поясом")


def _live_flag(cfg, live):
    if not isinstance(live, bool):
        raise Refusal("live: нужно true или false")
    if live and cfg.get("live") is not True:
        raise Refusal("live-запуск запрещён: в конфиге live не true")
    return live


def _read(fn, *args):
    try:
        return fn(*args)
    except GraphError as e:
        raise Refusal("ошибка чтения из Graph: {}".format(e.message)) from None


def _int_or_none(value):
    if value is None or value == "" or isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _ts_of(rec):
    try:
        ts = datetime.fromisoformat(rec["ts"])
    except (KeyError, TypeError, ValueError):
        raise Refusal("журнал: у intent нет корректного ts") from None
    if ts.tzinfo is None:
        raise Refusal("журнал: у intent ts без часового пояса")
    return ts


def _kind_of(act):
    if act["type"] in CREATED_KIND:
        return CREATED_KIND[act["type"]]
    return act["object"]


def _refs(act):
    """Список (роль, id, тип объекта): всё, что действие трогает или читает."""
    typ = act["type"]
    if typ in ("rename", "pause", "budget", "enhancements_off") or typ in X.TARGETING_FIXES:
        return [("object", act["object_id"], act["object"])]
    if typ == "create_adset":
        return [("campaign", act["campaign_id"], "campaign"),
                ("etalon", act["etalon_adset_id"], "adset")]
    if typ == "copy_adset":
        return [("source", act["source_adset_id"], "adset"),
                ("campaign", act["campaign_id"], "campaign")]
    return []


def _all_ids(act):
    return [act[key] for key in ID_KEYS if key in act]


def _describe(act):
    typ = act["type"]
    if typ == "rename":
        return "rename {} {}: «{}» → «{}»".format(act["object"], act["object_id"],
                                                  act["from"], act["to"])
    if typ == "pause":
        return "pause {} {}".format(act["object"], act["object_id"])
    if typ == "budget":
        return "budget {} {}: {} → {}".format(act["object"], act["object_id"],
                                              act["from"], act["to"])
    if typ in X.FIX_TYPES:
        return "{} {} {}: {} → {}".format(typ, act["object"], act["object_id"],
                                          X.canon(act["from"]), X.canon(act["to"]))
    if typ == "create_campaign":
        return "create_campaign «{}» ({})".format(act["name"], act["objective"])
    if typ == "create_adset":
        return "create_adset «{}» в кампании {} по эталону {}".format(
            act["name"], act["campaign_id"], act["etalon_adset_id"])
    return "copy_adset «{}» из группы {} в кампанию {}".format(
        act["name"], act["source_adset_id"], act["campaign_id"])


def _snap(graph, account, oid, kind):
    """Снимок объекта. Проверяет, что id совпал и объект из нашего кабинета."""
    snap = _read(graph.get, oid, {"fields": FIELDS[kind]})
    if not isinstance(snap, dict) or str(snap.get("id")) != oid:
        raise Refusal("объект {} не вернулся из Graph".format(oid))
    if str(snap.get("account_id")) != account[len("act_"):]:
        raise Refusal("объект {} не принадлежит кабинету {}".format(oid, account))
    if TYPE_MARK[kind] not in snap:
        raise Refusal("объект {} не того типа (ожидали {})".format(oid, kind))
    return snap


def _record(base, now, event, kind, oid, before, request, response, after, note=""):
    rec = dict(base)
    rec.update({"ts": _ts(now), "event": event, "object": kind, "object_id": oid,
                "before": before, "request": request, "response": response,
                "after": after, "note": note})
    return rec


def _emit(journal, live, rec):
    if live:
        journal.append(rec)


# ---------- офлайн-проверки предложения ----------

def _check_budget(act, cfg, client, where):
    if cfg.get("allow_budget") is not True:
        raise Refusal("{}: бюджетные действия выключены (allow_budget)".format(where))
    cap = client["budget_caps"].get(act["object_id"])
    if cap is None:
        raise Refusal("{}: нет потолка бюджета для id {} в budget_caps".format(
            where, act["object_id"]))
    if act["to"] > cap:
        raise Refusal("{}: новый бюджет {} выше потолка {}".format(where, act["to"], cap))
    if abs(act["to"] - act["from"]) * 5 > act["from"]:
        raise Refusal("{}: изменение бюджета больше 20%".format(where))


def _need_ids(client, live):
    """live: у защищённых объектов должны быть вписаны id. Вызывается до фабрики графа."""
    if live and any(not item["id"] for item in client["protected"]):
        raise Refusal("в config у защищённого объекта не вписан id: впишите id в config "
                      "(dry-run покажет найденные)")


AGE_EXPANSION_MSG = ("выключение advantage audience и сужение возраста одной группы нельзя делать "
                     "одним предложением. Сначала отдельное предложение audience_expansion_off, "
                     "затем preflight: если в targeting остался age_range, возраст задать вручную "
                     "в Ads Manager; иначе новое предложение targeting_age")




def _check_static(prop, cfg, client, owned):
    direct = {p["id"] for p in client["protected"] if p["id"]}
    if any(a["type"] in CREATE_ADSET_TYPES for a in prop["actions"]):
        if client.get("max_adset_budget") is None:
            raise Refusal("в config клиента нет max_adset_budget: создание и копия групп запрещены")
        if client.get("create_rules") is None:
            raise Refusal("в config клиента нет create_rules: создание и копия групп запрещены")
    for n, act in enumerate(prop["actions"], 1):
        where = "действие #{}".format(n)
        for oid in _all_ids(act):
            if oid in direct:
                raise Refusal("{}: id {} защищён (protected)".format(where, oid))
        typ = act["type"]
        if typ == "rename":
            _check_similar_name(act["to"], client, where)
        elif typ in CREATE_NAME_TYPES:
            _check_similar_name(act["name"], client, where)
        if typ == "budget":
            _check_budget(act, cfg, client, where)
        elif typ == "pause":
            if act["object_id"] not in owned:
                raise Refusal("{}: пауза только для объектов, созданных нами (id {})".format(
                    where, act["object_id"]))
        elif typ == "copy_adset":
            if act["source_adset_id"] not in client["etalon_copy_adsets"]:
                raise Refusal("{}: источник копии {} не в etalon_copy_adsets".format(
                    where, act["source_adset_id"]))
        elif typ == "create_adset":
            if act["etalon_adset_id"] not in client["etalon_create_adsets"]:
                raise Refusal("{}: эталон {} не в etalon_create_adsets".format(
                    where, act["etalon_adset_id"]))

def _check_similar_name(name, client, where):
    for item in client["protected"]:
        if N.similar(item["name"], name):
            raise Refusal("{}: имя «{}» похоже на защищённое «{}»".format(
                where, name, item["name"]))


def _statuses(recs, prop, ph):
    """Статус каждого действия по журналу: None | intent | created | done. Лишнее = Refusal."""
    pid = prop["id"]
    for r in recs:
        if isinstance(r.get("event"), str) and r["event"].startswith("resolved_"):
            raise Refusal("предложение {}: действие {} закрыто вручную, нужен новый id".format(
                pid, r.get("action_id")))
    for r in recs:
        if r.get("hash") != ph:
            raise Refusal("предложение {}: в журнале запись с другим хэшем (файл изменён), "
                          "нужен новый id".format(pid))
        if r.get("account") != prop["account"] or r.get("client") != prop["client"]:
            raise Refusal("предложение {}: в журнале другой кабинет или клиент".format(pid))
        ev = r.get("event")
        if ev == "failed":
            raise Refusal("предложение {}: в журнале есть failed, нужен новый id".format(pid))
        if ev == "unknown":
            raise Refusal("предложение {}: действие {} неизвестно, ручной разбор в Ads Manager, "
                          "повторный запуск запрещён".format(pid, r.get("action_id")))
        if isinstance(ev, str) and ev.startswith("rollback"):
            raise Refusal("по предложению {} был откат, нужен новый id".format(pid))
    st = {i: None for i in range(1, len(prop["actions"]) + 1)}
    names = {"{}#{}".format(pid, i): i for i in st}
    rank = {None: 0, "intent": 1, "created": 2, "done": 3}
    for r in recs:
        i = names.get(r.get("action_id"))
        ev = r.get("event")
        if i is not None and ev in ("intent", "created", "done") and rank[ev] > rank[st[i]]:
            st[i] = ev
    return st


def _protected_set(graph, account, client, out=print, live=False, parents=None):
    """Все id, которые нельзя трогать: защищённые объекты, похожие по имени, и их дочерние.

    parents (множество, если передано): родители защищённых потомков — кампания и группа
    защищённого объявления, кампания защищённой группы. В результат не входят.
    """
    prot = client["protected"]
    if not prot:
        return set()
    _need_ids(client, live)
    camps = _read(graph.get_all, account + "/campaigns",
                  {"fields": "id,name", "limit": LIST_LIMIT})
    groups = _read(graph.get_all, account + "/adsets",
                   {"fields": "id,name,campaign_id", "limit": LIST_LIMIT})
    ads = _read(graph.get_all, account + "/ads",
                {"fields": "id,name,adset_id,campaign_id", "limit": LIST_LIMIT})
    camp_ids = {str(x.get("id")) for x in camps}
    group_ids = {str(x.get("id")) for x in groups}
    ad_ids = {str(x.get("id")) for x in ads}
    everything = camp_ids | group_ids | ad_ids
    real = {}
    for kind, items in (("campaign", camps), ("adset", groups), ("ad", ads)):
        for x in items:
            real[str(x.get("id"))] = (kind, str(x.get("name") or ""))
    p_camps, p_groups, p_ads = set(), set(), set()
    for item in prot:
        pid = item["id"]
        if pid:
            if pid not in everything:
                raise Refusal("защищённый id {} («{}») не найден в кабинете {} — "
                              "проверьте id в config".format(pid, item["name"], account))
            if pid in camp_ids:
                p_camps.add(pid)
            elif pid in group_ids:
                p_groups.add(pid)
            else:
                p_ads.add(pid)
            kind, nm = real[pid]
            out("защищённое «{}»: id {}, тип {}, в кабинете «{}»".format(
                item["name"], pid, kind, nm))
    for item in prot:
        if item["id"]:
            continue  # защищает только id из config; имя существующих объектов не защищает
        hits = []
        for kind, items, bucket in (("campaign", camps, p_camps), ("adset", groups, p_groups)):
            for x in items:
                nm = str(x.get("name") or "")
                if N.similar(item["name"], nm):
                    oid = str(x.get("id"))
                    bucket.add(oid)
                    hits.append((kind, oid, nm))
        if not hits:
            raise Refusal("защищённый объект «{}» не найден в кабинете {} — "
                          "впишите id в config".format(item["name"], account))
        for kind, oid, nm in hits:
            out("защищённое «{}»: найдено {} {} «{}» — впишите id в config (dry-run: "
                "считаем защищённым)".format(item["name"], kind, oid, nm))
    result = p_camps | p_groups | p_ads
    for g in groups:
        if str(g.get("campaign_id")) in p_camps:
            result.add(str(g.get("id")))
    for a in ads:
        if str(a.get("campaign_id")) in p_camps or str(a.get("adset_id")) in p_groups:
            result.add(str(a.get("id")))
    if parents is not None:
        group_by_id = {str(g.get("id")): g for g in groups}
        ad_by_id = {str(a.get("id")): a for a in ads}
        for oid in p_ads:
            a = ad_by_id.get(oid)
            if a is None or not a.get("adset_id") or not a.get("campaign_id"):
                raise Refusal("защищённое объявление {} в кабинете {}: не удалось прочитать "
                              "группу или кампанию, действие запрещено".format(oid, account))
            parents.add(str(a["adset_id"]))
            parents.add(str(a["campaign_id"]))
        for oid in p_groups:
            g = group_by_id.get(oid)
            if g is None or not g.get("campaign_id"):
                raise Refusal("защищённая группа {} в кабинете {}: не удалось прочитать "
                              "кампанию, действие запрещено".format(oid, account))
            parents.add(str(g["campaign_id"]))
    return result


class _Guard:
    """Обёртка графа: перед каждой записью (post) проверяет срок разового клиента по clock()."""

    def __init__(self, graph, client_key, client, clock):
        self._graph = graph
        self._key = client_key
        self._client = client
        self._clock = clock

    def post(self, path, params=None):
        if access_expired(self._key, self._client, self._clock()):
            raise Refusal("клиент «{}»: доступ по разовому заказу закончился {}, запись запрещена"
                          .format(self._key, self._client["access_until"]))
        return self._graph.post(path, params)

    def __getattr__(self, name):
        return getattr(self._graph, name)


def _default_clock(now):
    """Часы по умолчанию: now плюс прошедшее с начала вызова (time.monotonic)."""
    t0 = time.monotonic()
    return lambda: now + timedelta(seconds=time.monotonic() - t0)


# ---------- исполнение предложения ----------

class _Run:
    def __init__(self, prop, ph, journal, graph, now, out, live, accepted_by=None, client=None,
                 no_pause=(), clock=None):
        self.prop = prop
        self.client = client
        self.no_pause = {str(x) for x in no_pause}
        self.accepted_by = accepted_by
        self.pid = prop["id"]
        self.ph = ph
        self.ckey = prop["client"]
        self.account = prop["account"]
        self.journal = journal
        self.graph = graph
        self.now = now
        self.clock = clock if clock is not None else (lambda: now)
        self.out = out
        self.live = live

    def base(self, aid, typ):
        return {"action_id": aid, "proposal": self.pid, "hash": self.ph,
                "client": self.ckey, "account": self.account,
                "author": self.prop["author"], "accepted_by": self.accepted_by,
                "type": typ}

    def write(self, base, event, kind, oid, before, request, response, after, note=""):
        if event != "intent":  # отметка приёмки плана — только в intent первого создания
            base = {k: v for k, v in base.items() if k != "plan_check"}
        _emit(self.journal, self.live, _record(base, self.clock(), event, kind, oid, before,
                                               request, response, after, note))

    def snap(self, oid, kind):
        return _snap(self.graph, self.account, oid, kind)

    def mark(self, base):
        return marker(base["action_id"], self.ph)

    def mark_name(self, base, act):
        return act["name"] + self.mark(base)

    def name_free(self, edge, name, exclude=None, parent_id=None):
        """Имя свободно в своей области: кабинет (кампании), кампания (группы), группа (объявления)."""
        field = PARENT_FIELD.get(edge)
        if field is None:
            items = self.list_items(edge, "id,name")
        else:
            if not parent_id:
                raise Refusal("не определён родитель для проверки имени «{}»".format(name))
            items = [x for x in self.list_items(edge, "id,name," + field)
                     if str(x.get(field)) == str(parent_id)]
        target = N.norm(name)
        if any(str(x.get("id")) != exclude
               and N.base_name(str(x.get("name") or "")) == target for x in items):
            raise Refusal("имя «{}» уже занято в кабинете".format(name))

    def list_items(self, edge, fields):
        return _read(self.graph.get_all, self.account + "/" + edge,
                     {"fields": fields, "limit": LIST_LIMIT})

    def etalon(self, oid):
        snap = _read(self.graph.get, oid, {"fields": ETALON_FIELDS})
        if not isinstance(snap, dict):
            raise Refusal("эталон {} не вернулся из Graph".format(oid))
        if str(snap.get("account_id")) != self.account[len("act_"):]:
            raise Refusal("эталон {} не принадлежит кабинету {}".format(oid, self.account))
        lt = snap.get("lifetime_budget")
        if lt not in (None, ""):
            value = _int_or_none(lt)
            if value is None:
                raise Refusal("эталон {}: lifetime_budget не число".format(oid))
            if value > 0:
                raise Refusal("эталон {}: lifetime_budget больше 0, такой эталон не берём".format(oid))
        return snap

    def precheck(self, act, snaps):
        typ = act["type"]
        if typ == "rename":
            name = snaps["object"].get("name")
            if name != act["from"]:
                raise Refusal("имя «{}» не совпадает с from «{}»".format(name, act["from"]))
            parent = None
            if act["object"] == "adset":
                parent = snaps["object"].get("campaign_id")
            elif act["object"] == "ad":
                parent = snaps["object"].get("adset_id")
            self.name_free(EDGE_OF[act["object"]], act["to"], exclude=act["object_id"],
                           parent_id=parent)
        elif typ == "pause":
            st = snaps["object"].get("status")
            if st == PAUSED:
                raise Refusal("объект {} уже на паузе".format(act["object_id"]))
            if st != ACTIVE:
                raise Refusal("объект {}: статус {}, пауза только из ACTIVE".format(
                    act["object_id"], st))
        elif typ == "budget":
            cur = _int_or_none(snaps["object"].get("daily_budget"))
            if cur is None:
                raise Refusal("объект {}: нет daily_budget".format(act["object_id"]))
            if cur != act["from"]:
                raise Refusal("объект {}: бюджет {} не равен from {}".format(
                    act["object_id"], cur, act["from"]))
        elif typ == "create_campaign":
            self.name_free("campaigns", act["name"])
        else:
            self.name_free("adsets", act["name"], parent_id=act["campaign_id"])
            if typ in CREATE_ADSET_TYPES:
                self.check_etalon(act, snaps)

    def check_etalon(self, act, snaps):
        """Правила эталона (create) или источника (copy) и целевой кампании — до любого POST."""
        typ = act["type"]
        where = "{} «{}»".format(typ, act["name"])
        ext_id = act["etalon_adset_id"] if typ == "create_adset" else act["source_adset_id"]
        raw = self.etalon(ext_id)
        C.check_adset(raw, self.client["create_rules"], self.banned(),
                      self.client["max_adset_budget"], where)  # возраст строкой = отказ
        ext = C.normalize_read(raw)
        ecamp_id = ext.get("campaign_id")
        if not ecamp_id:
            raise Refusal("{}: у эталона {} нет campaign_id".format(where, ext_id))
        ecamp = self.snap(str(ecamp_id), "campaign")
        rules = self.client["create_rules"]
        banned = list(rules["banned_interests"]) + list(
            (self.client.get("preflight") or {}).get("banned_interests", []))
        C.check_dsa(ext, where)
        C.check_campaign(snaps["campaign"], ecamp.get("objective"), ext.get("optimization_goal"),
                         where)
        snaps["etalon_ext"] = ext
        snaps["etalon_camp"] = ecamp

    def spec(self, base, act, snaps, n):
        """План и хэш-элемент создающего действия (без POST)."""
        typ = act["type"]
        if typ == "create_campaign":
            params = self.campaign_params(base, act)
            item = {"n": n, "type": typ, "params": params, "etalon": None, "campaign": None}
            return {"plan": None, "etalon_objective": None, "item": item}
        ext, ecamp = snaps["etalon_ext"], snaps["etalon_camp"]
        plan = C.build_plan(ext, self.mark_name(base, act), act["campaign_id"])
        item = {"n": n, "type": typ, "params": plan,
                "etalon": C.snapshot(ext, ecamp),
                "campaign": C.campaign_snapshot(snaps["campaign"])}
        return {"plan": plan, "etalon_objective": ecamp.get("objective"), "item": item}

    def post(self, base, typ, kind, oid, before, path, params):
        try:
            return self.graph.post(path, params)
        except GraphError as e:
            if e.definitive:
                self.write(base, "failed", kind, oid, before,
                           {"path": path, "params": params}, None, None, e.message)
                raise Refusal("действие {} не выполнено: {}".format(
                    base["action_id"], e.message)) from None
            raise Refusal("действие {}: неизвестно, выполнено ли, повторный запуск сначала "
                          "сверит состояние".format(base["action_id"])) from None

    def new_id(self, aid, resp, key):
        val = resp.get(key) if isinstance(resp, dict) else None
        if isinstance(val, int) and not isinstance(val, bool):
            val = str(val)
        if not isinstance(val, str) or not _DIGITS.fullmatch(val):
            raise Refusal("действие {}: в ответе Graph нет id ({}), intent оставлен".format(
                aid, key))
        return val

    def unknown(self, base, kind, oid, intent_rec, note):
        """Неизвестно, наша ли правка / что создано: запись unknown и отказ. Rollback невозможен."""
        req = intent_rec.get("request") if intent_rec else None
        before = intent_rec.get("before") if intent_rec else None
        self.write(base, "unknown", kind, oid, before, req, None, None, note)
        raise Refusal("действие {}: неизвестно, ручной разбор в Ads Manager ({}); "
                      "повторно этот файл не запускать".format(base["action_id"], note))

    def simple(self, base, typ, kind, oid, before, params, ok, intent):
        req = {"path": oid, "params": params}
        if intent:
            self.write(base, "intent", kind, oid, before, req, None, None)
        resp = self.post(base, typ, kind, oid, before, oid, params)
        after = self.snap(oid, kind)
        if not ok(after):
            raise Refusal("действие {}: после записи значение не совпало, intent оставлен".format(
                base["action_id"]))
        self.write(base, "done", kind, oid, before, req, resp, after)
        return 1

    def created(self, base, kind, nid, req, resp):
        """Сразу после POST создания/копии: объект наш. Первая запись после ответа Graph."""
        self.write(base, "created", kind, nid, None, req, resp, None)

    def _resume_snap(self, base, act, nid, req, kind):
        """Снимок созданного объекта для доведения. Сеть/retry = Refusal без записи; остальное = unknown."""
        aid = base["action_id"]

        def bad(note):
            self.unknown(base, kind, nid, {"request": req}, note)

        try:
            snap = self.graph.get(nid, {"fields": FIELDS[kind]})
        except GraphError as e:
            if e.code is None or e.code in RETRY_CODES:
                raise Refusal("действие {}: чтение {} не вышло ({}), повтор позже".format(
                    aid, nid, e.message)) from None
            bad("объект {} не читается: {}".format(nid, e.message))
        problem = self._struct_problem(nid, kind, snap)
        if problem:
            bad(problem)
        return snap

    def _read_created(self, nid, kind):
        """Чтение созданного для доведения: dict или None (ошибка GET, нет dict)."""
        try:
            snap = self.graph.get(nid, {"fields": FIELDS[kind]})
        except GraphError:
            return None
        return snap if isinstance(snap, dict) else None

    def _struct_problem(self, nid, kind, snap):
        """Текст проблемы, если объект не тот (id, кабинет, тип); иначе None."""
        if str(snap.get("id")) != nid:
            return "объект {}: в ответе другой id".format(nid)
        if str(snap.get("account_id")) != self.account[len("act_"):]:
            return "объект {} не из кабинета {}".format(nid, self.account)
        if TYPE_MARK[kind] not in snap:
            return "объект {} не того типа (ожидали {})".format(nid, kind)
        return None

    def _pause_ours(self, base, kind, nid, name):
        """Пауза объекта, созданного этим предложением. Возвращает снимок после чтения (PAUSED).

        Паузим только наш id (не protected, не эталон/источник) и только если прочитанное имя
        оканчивается нашей меткой. Иначе или если пауза не вышла / чтение не показывает PAUSED:
        громкая строка «ПРОВЕРЬ РУКАМИ» и Refusal. В dry-run ничего не делает (None).
        """
        if not self.live:  # dry-run не пишет: ни паузы, ни тревоги
            return None
        aid = base["action_id"]
        label = "группа" if kind == "adset" else "кампания"
        alarm = "ПРОВЕРЬ РУКАМИ: {} {} может быть включена (действие {})".format(label, nid, aid)
        if nid in self.no_pause or (name is not None and not str(name).endswith(self.mark(base))):
            self.out(alarm)
            raise Refusal(alarm)
        try:
            self.graph.post(nid, {"status": PAUSED})
            back = self.graph.get(nid, {"fields": FIELDS[kind]})
        except GraphError:
            self.out(alarm)
            raise Refusal(alarm) from None
        if not isinstance(back, dict) or back.get("status") != PAUSED:
            self.out(alarm)
            raise Refusal(alarm)
        return back

    def resume(self, base, act, nid, req, resp, note=""):
        """Доводит созданный объект nid до done.

        Статус не PAUSED, поля status нет или чтение упало: СНАЧАЛА пауза (своя, по метке), потом
        обычная логика: нет чтения / нет status = unknown; был не на паузе = failed.
        Неожиданное состояние (имя, кампания, DELETED/ARCHIVED, id/кабинет/тип) = unknown.
        """
        aid = base["action_id"]
        kind = _kind_of(act)

        def bad(note_text):
            self.unknown(base, kind, nid, {"request": req}, note_text)

        snap = self._read_created(nid, kind)
        if snap is not None:
            problem = self._struct_problem(nid, kind, snap)
            if problem:
                if snap.get("status") != PAUSED:  # паузу не ставим, только громкая строка
                    label = "группа" if kind == "adset" else "кампания"
                    self.out("ПРОВЕРЬ РУКАМИ: {} {} может быть включена (действие {})".format(
                        label, nid, aid))
                bad(problem)
        paused_before = snap is not None and snap.get("status") == PAUSED
        seen_dead = snap is not None and snap.get("status") in DEAD_STATUSES
        after = snap
        if not paused_before:
            name = snap.get("name") if snap is not None and "name" in snap else None
            after = self._pause_ours(base, kind, nid, name)
            problem = self._struct_problem(nid, kind, after)
            if problem:
                bad(problem)
            if snap is None:
                bad("объект {} не читался до паузы, переведён в PAUSED: проверьте вручную"
                    .format(nid))
            if "status" not in snap:
                bad("объект {}: нет поля status, переведён в PAUSED: проверьте вручную"
                    .format(nid))
        if kind == "adset" and str(after.get("campaign_id")) != str(act["campaign_id"]):
            bad("созданный не в кампании {}".format(act["campaign_id"]))
        if seen_dead or after.get("status") in DEAD_STATUSES:
            bad("созданный в статусе {}".format(snap.get("status") if seen_dead
                                                else after.get("status")))
        want = self.mark_name(base, act)
        name = str(after.get("name") or "")
        copy_fix = act["type"] == "copy_adset" and name.endswith(self.mark(base))
        if name != want and not copy_fix:
            bad("имя «{}» не совпало с ожидаемым".format(name))
        if not paused_before:
            self.write(base, "failed", kind, nid, None, req, None, None,
                       "создан не на паузе, переведён в PAUSED")
            raise Refusal("действие {}: созданный объект {} был не на паузе".format(aid, nid))
        if name != want:
            try:
                self.graph.post(nid, {"name": want})
            except GraphError as e:
                raise Refusal("действие {}: переименование копии {} не вышло ({}), "
                              "повтор доведёт".format(aid, nid, e.message)) from None
            after = self._resume_snap(base, act, nid, req, kind)
        if after.get("name") != want:
            bad("созданный {}: имя не совпало".format(nid))
        if kind == "adset" and str(after.get("campaign_id")) != str(act["campaign_id"]):
            bad("созданный не в кампании {}".format(act["campaign_id"]))
        if kind == "adset":
            self.readback(base, nid, req, resp, after)
        self.write(base, "done", kind, nid, None, req, resp, after, note)
        return 1

    def campaign_params(self, base, act):
        return {"name": self.mark_name(base, act), "objective": act["objective"],
                "status": PAUSED, "special_ad_categories": [], "buying_type": "AUCTION",
                "is_adset_budget_sharing_enabled": False}

    def banned(self):
        rules = self.client["create_rules"]
        return list(rules["banned_interests"]) + list(
            (self.client.get("preflight") or {}).get("banned_interests", []))

    def readback(self, base, nid, req, resp, after):
        """Прочитанная группа = план + те же правила. Любое расхождение: diverged, done не пишем."""
        plan = (req or {}).get("plan")
        if not isinstance(plan, dict):
            self.unknown(base, "adset", nid, {"request": req}, "в журнале нет плана")
        got = C.normalize_read(after)
        where = "созданная группа {}".format(nid)
        notes = C.diff_plan(plan, got)
        if not notes:
            rules = self.client["create_rules"]
            budget = self.client["max_adset_budget"]
            camp = self.snap(str(got.get("campaign_id")), "campaign")
            notes = [x for x in (
                C.problem(C.check_adset, got, rules, self.banned(), budget, where),
                C.problem(C.check_dsa, got, where),
                C.problem(C.check_campaign, camp, req.get("etalon_objective"),
                          got.get("optimization_goal"), where),
            ) if x]
        if notes:
            note = "; ".join(notes)
            self.write(base, "diverged", "adset", nid, None, req, resp, after, note)
            raise Refusal("действие {}: создано с расхождением ({}); статус «создано с расхождением», "
                          "done не записан, повтор запрещён: resolve или ручной разбор в Ads "
                          "Manager".format(base["action_id"], note))

    def create_campaign(self, base, act, intent):
        path = self.account + "/campaigns"
        params = self.campaign_params(base, act)
        req = {"path": path, "params": params}
        kind = "campaign"
        if intent:
            self.write(base, "intent", kind, None, None, req, None, None)
        resp = self.post(base, "create_campaign", kind, None, None, path, params)
        nid = self.new_id(base["action_id"], resp, "id")
        self.created(base, kind, nid, req, resp)
        return self.resume(base, act, nid, req, resp)

    def create_adset(self, base, act, snaps, intent):
        spec = snaps["spec"]
        plan = spec["plan"]
        params = dict(plan)
        params["status"] = PAUSED
        path = self.account + "/adsets"
        req = {"path": path, "params": params, "plan": plan,
               "etalon_objective": spec["etalon_objective"]}
        kind = "adset"
        if intent:
            self.write(base, "intent", kind, None, None, req, None, None)
        resp = self.post(base, "create_adset", kind, None, None, path, params)
        nid = self.new_id(base["action_id"], resp, "id")
        self.created(base, kind, nid, req, resp)
        return self.resume(base, act, nid, req, resp)

    def copy(self, base, act, snaps, intent):
        aid = base["action_id"]
        spec = snaps["spec"]
        path = act["source_adset_id"] + "/copies"
        params = {"campaign_id": act["campaign_id"], "deep_copy": False,
                  "status_option": PAUSED,
                  "rename_options": {"rename_strategy": "ONLY_TOP_LEVEL_RENAME",
                                     "rename_suffix": self.mark(base)}}
        req = {"path": path, "params": params, "plan": spec["plan"],
               "etalon_objective": spec["etalon_objective"]}
        if intent:
            self.write(base, "intent", "adset", None, None, req, None, None)
        resp = self.post(base, "copy_adset", "adset", None, None, path, params)
        nid = self.new_id(aid, resp, "copied_adset_id")
        self.created(base, "adset", nid, req, resp)
        return self.resume(base, act, nid, req, resp)

    def execute(self, base, act, snaps, intent, before=None):
        typ = act["type"]
        if typ == "rename":
            cur = before if before is not None else snaps["object"]
            to = act["to"]
            return self.simple(base, typ, act["object"], act["object_id"], cur,
                               {"name": to}, lambda a: a.get("name") == to, intent)
        if typ == "pause":
            cur = before if before is not None else snaps["object"]
            return self.simple(base, typ, act["object"], act["object_id"], cur,
                               {"status": PAUSED}, lambda a: a.get("status") == PAUSED,
                               intent)
        if typ == "budget":
            cur = before if before is not None else snaps["object"]
            to = act["to"]
            return self.simple(base, typ, act["object"], act["object_id"], cur,
                               {"daily_budget": to},
                               lambda a: _int_or_none(a.get("daily_budget")) == to, intent)
        if typ == "create_campaign":
            return self.create_campaign(base, act, intent)
        if typ == "create_adset":
            return self.create_adset(base, act, snaps, intent)
        return self.copy(base, act, snaps, intent)

    def reconcile(self, base, act, snaps, intent_rec):
        """Сверка после обрыва (intent без created/done): ('repeat', None, '') | ('created', id, note).

        Всё остальное — unknown + Refusal. Повторного создания после обрыва не бывает.
        """
        typ = act["type"]
        kind = _kind_of(act)
        if intent_rec is None:
            raise Refusal("внутренняя ошибка: нет intent для {}".format(base["action_id"]))
        if typ == "rename":
            name = snaps["object"].get("name")
            if name == act["from"]:
                return "repeat", None, ""
            self.unknown(base, kind, act["object_id"], intent_rec,
                         "имя «{}», не from «{}»".format(name, act["from"]))
        if typ == "pause":
            st = snaps["object"].get("status")
            if st == ACTIVE:
                return "repeat", None, ""
            self.unknown(base, kind, act["object_id"], intent_rec, "статус {}".format(st))
        if typ == "budget":
            cur = _int_or_none(snaps["object"].get("daily_budget"))
            if cur == act["from"]:
                return "repeat", None, ""
            self.unknown(base, kind, act["object_id"], intent_rec, "бюджет {}".format(cur))
        return self.reconcile_create(base, act, intent_rec)

    def reconcile_create(self, base, act, intent_rec):
        """Ищем созданный объект по метке. Ровно один, PAUSED, в нужной кампании — иначе unknown."""
        mk = self.mark(base)
        kind = _kind_of(act)
        if act["type"] == "create_campaign":
            items = self.list_items("campaigns", "id,name,status")
            hits = [x for x in items if x.get("name") == act["name"] + mk]
        elif act["type"] == "create_adset":
            items = self.list_items("adsets", "id,name,status,campaign_id")
            hits = [x for x in items if x.get("name") == act["name"] + mk]
        else:
            items = self.list_items("adsets", "id,name,status,campaign_id")
            hits = [x for x in items if str(x.get("name") or "").endswith(mk)]
        if not hits and self.now - _ts_of(intent_rec) < RECONCILE_WAIT:
            raise Refusal("действие {}: объекта с меткой пока нет, подождите 10 минут и "
                          "повторите".format(base["action_id"]))
        if len(hits) != 1:
            for x in hits:
                if x.get("status") != PAUSED:
                    self._pause_ours(base, kind, str(x.get("id")), x.get("name"))
            self.unknown(base, kind, None, intent_rec,
                         "с меткой найдено объектов: {}".format(len(hits)))
        h = hits[0]
        oid = str(h.get("id"))
        if h.get("status") != PAUSED:
            self._pause_ours(base, kind, oid, h.get("name"))
            self.unknown(base, kind, oid, intent_rec, "объект не на паузе")
        if kind == "adset" and str(h.get("campaign_id")) != str(act["campaign_id"]):
            self.unknown(base, kind, oid, intent_rec, "объект в другой кампании")
        return "created", oid, "сверка"


def _check_budget_window(act, aid, journal, now):
    """Бюджет объекта не чаще раза в 3 дня: чужой budget-intent моложе окна = отказ."""
    if act["type"] != "budget":
        return
    for r in journal.records():
        if (r.get("event") != "intent" or r.get("type") != "budget"
                or str(r.get("object_id")) != str(act["object_id"])
                or r.get("action_id") == aid):
            continue
        if now - _ts_of(r) < BUDGET_WINDOW:
            raise Refusal("бюджет {}: менялся меньше 72 часов назад ({}), подождите".format(
                act["object_id"], r.get("action_id")))


def is_manual(rec):
    """Запись ручной правки (manual_plan/manual_match/...): к инструментальным действиям не относится."""
    return str(rec.get("event") or "").startswith("manual_")


def _manual_busy(journal, pid):
    if any(r.get("proposal") == pid and is_manual(r) for r in journal.records()):
        raise Refusal("предложение {}: в журнале есть ручные записи manual_* (правки targeting и "
                      "enhancements), id занят, нужен новый".format(pid))


def _ids_text(pid, idx):
    return ", ".join("{}#{}".format(pid, j) for j in sorted(idx)) or "нет"


def _recheck_write(run, act, base, i, plan_item, graph, account):
    """Перед записью: объекты действия заново из Graph, precheck заново. None | текст расхождения."""
    try:
        snaps = {role: _snap(graph, account, oid, kind) for role, oid, kind in _refs(act)}
        run.precheck(act, snaps)
        if plan_item is not None:
            spec = run.spec(base, act, snaps, i)
            if C.plan_hash([spec["item"]]) != C.plan_hash([plan_item["item"]]):
                return "план элемента изменился (эталон или кампания)"
    except Refusal as err:
        return str(err)
    return None


def _apply_body(prop, ph, cfg, client, journal, graph_factory, live, now, out,
                accepted_by=None, plan_hash=None, clock=None):
    pid = prop["id"]
    account = prop["account"]
    acts = prop["actions"]
    n = len(acts)
    recs = journal.records_for_proposal(pid)
    if any(r.get("event") == "diverged" for r in recs):
        raise Refusal("предложение {}: есть созданное с расхождением, повтор запрещён; "
                      "сначала resolve".format(pid))
    st = _statuses(recs, prop, ph)
    if all(st[i] == "done" for i in st):
        raise Refusal("предложение {} уже исполнено".format(pid))
    for other_aid, other_pid in journal.pending_creates(account):
        if other_pid != pid:
            raise Refusal("сначала доведите {}: созданный объект ещё не доведён до done "
                          "(предложение {}); или закройте: resolve {}".format(
                              other_aid, other_pid, other_aid))
    new = [i for i in st if st[i] is None]
    for i in new:
        _check_budget_window(acts[i - 1], "{}#{}".format(pid, i), journal, now)
    if journal.count_today(account, now) + len(new) > cfg["daily_limit"]:
        raise Refusal("дневной лимит исчерпан для {}: новых действий {}, лимит {}".format(
            account, len(new), cfg["daily_limit"]))
    new_creates = [i for i in new if acts[i - 1]["type"] in CREATE_TYPES]
    if journal.count_today(account, now, CREATE_TYPES) + len(new_creates) > cfg["daily_create_limit"]:
        raise Refusal("дневной лимит создания исчерпан для {}: новых {}, лимит {}".format(
            account, len(new_creates), cfg["daily_create_limit"]))

    graph = _Guard(graph_factory(live), prop["client"], client,
                   clock if clock is not None else _default_clock(now))
    parents = set()
    prot = _protected_set(graph, account, client, out=out, live=live, parents=parents)
    no_pause = set(prot) | {str(x) for a in acts for _, x, _ in _refs(a) if x}
    no_pause |= {str(x) for x in client.get("etalon_create_adsets") or []}
    no_pause |= {str(x) for x in client.get("etalon_copy_adsets") or []}
    run = _Run(prop, ph, journal, graph, now, out, live, accepted_by, client=client,
               no_pause=no_pause, clock=clock)
    # Повтор: созданные объекты уже изменили план, строку приёмки с планом первого прогона
    # сверять нельзя; остаётся --plan-hash (как раньше).
    repeat = any(st[i] is not None for i in st if acts[i - 1]["type"] in CREATE_TYPES)
    todo = [i for i in range(1, n + 1) if st[i] != "done"]
    snapmap = {}
    for i in todo:
        act = acts[i - 1]
        snaps = {}
        for role, oid, kind in _refs(act):
            if oid in prot:
                raise Refusal("действие #{}: {} {} защищён, действие запрещено".format(
                    i, role, oid))
            # B: родитель защищённого потомка запрещён только там, где объект меняется
            if role == "object" and oid in parents:
                raise Refusal("действие #{}: {} {} содержит защищённый объект, действие "
                              "запрещено".format(i, role, oid))
            snaps[role] = _snap(graph, account, oid, kind)
        if (st[i] is None and act["type"] in CREATE_ADSET_TYPES
                and str(act["campaign_id"]) in parents):
            camp = snaps["campaign"]
            if (_int_or_none(camp.get("daily_budget")) or 0) > 0 or (
                    _int_or_none(camp.get("lifetime_budget")) or 0) > 0:
                out("ВНИМАНИЕ: у кампании общий бюджет: новая группа после включения человеком "
                    "будет делить его с защищённым объектом")
        if st[i] is None:
            run.precheck(act, snaps)
        snapmap[i] = snaps
    for i in todo:
        if st[i] is None and acts[i - 1]["type"] in CREATE_ADSET_TYPES:
            if str(snapmap[i]["etalon_ext"].get("campaign_id")) in prot:
                raise Refusal("действие #{}: кампания эталона защищена (protected)".format(i))

    plans = {}
    for i in todo:
        if st[i] is None and acts[i - 1]["type"] in CREATE_TYPES:
            base = run.base("{}#{}".format(pid, i), acts[i - 1]["type"])
            plans[i] = run.spec(base, acts[i - 1], snapmap[i], i)
            snapmap[i]["spec"] = plans[i]
            if plans[i]["plan"] is not None:
                for line in C.describe(plans[i]["plan"]):
                    out("  " + line)
            else:
                p = plans[i]["item"]["params"]
                for line in ("имя: {}".format(p["name"]), "цель: {}".format(p["objective"]),
                             "статус: PAUSED, бюджет на уровне кампании не задаётся"):
                    out("  " + line)
    check = None  # отметка приёмки плана для журнала: пишется в intent первого создания
    if plans:
        digest = C.plan_hash([plans[i]["item"] for i in sorted(plans)])
        out("план sha256: {}".format(digest))
        out("для приёмки Тимлидом (строка комментарием целиком):")
        out("принято sha256:{} plan:{}".format(ph, digest))
        if live:
            accepted_plan = getattr(accepted_by, "plan", None)
            if accepted_plan is not None and not repeat and accepted_plan != digest:
                raise Refusal("план изменился после приёмки: в принятой строке plan {}, сейчас "
                              "{}; повторите dry-run и примите заново".format(
                                  accepted_plan, digest))
            if plan_hash is None:
                raise Refusal("apply --live: есть создающие действия, нужен --plan-hash "
                              "<план sha256 из dry-run>")
            if plan_hash != digest:
                raise Refusal("эталон или план изменился: план sha256 {}, а --plan-hash {}; "
                              "повторите dry-run".format(digest, plan_hash))
            if accepted_plan is not None:
                items = {"{}#{}".format(pid, i): C.plan_hash([plans[i]["item"]]) for i in plans}
                if repeat:
                    _check_repeat_plan(recs, ph, pid, accepted_plan, items)
                else:
                    check = {"plan": accepted_plan, "items": items}

    ran = set()

    def guard(i, base, act, plan_item):
        """Перед каждым intent/повтором: from, статус, имя, эталон заново. Расхождение = стоп."""
        why = _recheck_write(run, act, base, i, plan_item, graph, account)
        if why is None:
            return
        done = {j for j in st if st[j] == "done"} | ran
        msg = "выполнено: {}; не выполнено: {}".format(
            _ids_text(pid, done), _ids_text(pid, [j for j in todo if j >= i]))
        refs = _refs(act)
        run.write(base, "stopped", _kind_of(act), refs[0][1] if refs else None,
                  None, None, None, None, "{}; {}".format(why, msg))
        raise Refusal("действие {} не выполнено: {} ({}); запись остановлена".format(
            base["action_id"], why, msg))

    first_create = next((i for i in todo if st[i] is None and acts[i - 1]["type"] in CREATE_TYPES),
                        None)
    prefix = "план: " if not live else ""
    count = 0
    for i in todo:
        act = acts[i - 1]
        aid = "{}#{}".format(pid, i)
        if journal.stopped(prop["client"]):
            raise Refusal("остановлено: есть STOP-файл")
        base = run.base(aid, act["type"])
        if check is not None and i == first_create:
            base["plan_check"] = check
        if st[i] is None:
            out(prefix + "#{} {}".format(i, _describe(act)))
            if live:
                guard(i, base, act, plans.get(i))
                run.execute(base, act, snapmap[i], intent=True)
        elif st[i] == "created":
            rec = journal.last_record(aid, "created")
            out(prefix + "#{} {} [доведение]".format(i, _describe(act)))
            if live:
                run.resume(base, act, rec["object_id"], rec.get("request"),
                           rec.get("response"))
        else:
            intent_rec = journal.last_record(aid, "intent")
            mode, oid, note = run.reconcile(base, act, snapmap[i], intent_rec)
            out(prefix + "#{} {} [сверка: {}]".format(i, _describe(act), mode))
            if live:
                if mode == "created":
                    req = intent_rec.get("request")
                    run.created(base, _kind_of(act), oid, req, None)
                    run.resume(base, act, oid, req, None, note=note)
                else:
                    guard(i, base, act, None)
                    run.execute(base, act, snapmap[i], intent=True,
                                before=intent_rec.get("before"))
        ran.add(i)
        count += 1
    if live:
        out("выполнено действий: {}".format(count))
    return count


def _check_repeat_plan(recs, ph, pid, accepted_plan, items):
    """Повтор с созданными: принятый план и хэш каждого ещё не созданного действия = записанным."""
    marks = [r["plan_check"] for r in recs
             if r.get("hash") == ph and isinstance(r.get("plan_check"), dict)]
    if not marks:
        raise Refusal("предложение {}: созданные действия уже начаты, а в журнале нет отметки "
                      "приёмки плана; повтор без сверки запрещён, нужен ручной разбор".format(pid))
    rec = marks[0]
    if rec.get("plan") != accepted_plan:
        raise Refusal("план изменился после приёмки: в журнале принятый план {}, в строке "
                      "приёмки {}; повторите dry-run и примите заново".format(
                          rec.get("plan"), accepted_plan))
    saved = rec.get("items") or {}
    for aid, now_h in items.items():
        if saved.get(aid) != now_h:
            raise Refusal("план изменился после приёмки: действие {} не совпало с принятым "
                          "(эталон или объекты изменились); повторите dry-run и примите заново"
                          .format(aid))


def _pending_actions(prop_hash, journal):
    """[(action_id, записи)]: действия с этим hash, где есть intent/created и нет закрытия."""
    by = {}
    for r in journal.records():
        if r.get("hash") == prop_hash:
            by.setdefault(r.get("action_id"), []).append(r)
    out = []
    for aid, rs in by.items():
        evs = {r.get("event") for r in rs}
        if not ({"intent", "created"} & evs):
            continue
        if evs & {"done", "failed", "unknown"}:
            continue
        if any(isinstance(e, str) and e.startswith("resolved_") for e in evs):
            continue
        out.append((aid, rs))
    return out


def _acceptance_fail(err, prop, prop_hash, journal, now, live, clock=None):
    """Приёмка отказала: недоведённые действия этого предложения → unknown (только live)."""
    if not live:
        pend = _pending_actions(prop_hash, journal)
    else:
        with journal.lock():
            journal.require_initialized()
            pend = _pending_actions(prop_hash, journal)
            for aid, rs in pend:
                first = rs[0]
                base = {"action_id": aid, "proposal": first.get("proposal"), "hash": prop_hash,
                        "client": first.get("client"), "account": first.get("account"),
                        "author": first.get("author"), "accepted_by": first.get("accepted_by"),
                        "type": first.get("type")}
                created = [r for r in rs if r.get("event") == "created"]
                intent = [r for r in rs if r.get("event") == "intent"]
                src = created[-1] if created else intent[-1]
                oid = created[-1].get("object_id") if created else None
                rec = _record(base, clock() if clock is not None else now, "unknown", src.get("object"), oid,
                              intent[-1].get("before") if intent else None,
                              intent[-1].get("request") if intent else None, None, None,
                              "приёмка: {}".format(err))
                journal.append(rec)
    if not pend:
        raise err
    ids = ", ".join(aid for aid, _ in pend)
    tail = "записаны unknown" if live else "dry-run, ничего не записано"
    raise Refusal("приёмка отказала ({}); недоведённые действия {} — {}: ручной разбор "
                  "в Ads Manager, затем resolve".format(err, ids, tail))


def _approve_step(prop, prop_hash, journal, now, live, out, approve, clock=None):
    """Приёмка. approve(prop, sha, now) -> accepted_by. Возвращает accepted_by или None (dry-run)."""
    if approve is None:
        if live:
            raise Refusal("apply --live: нужна приёмка (--paperclip-key-file или --owner-ok)")
        out("приёмка: не проверялась: нет --paperclip-key-file")
        return None
    if not live:
        try:
            who = approve(prop, prop_hash, now)
        except (Denied, Unavailable) as err:
            out("приёмка: НЕ пройдена: {}".format(err))
            return None
        out("приёмка: пройдена ({})".format(who))
        return who
    try:
        return approve(prop, prop_hash, now)
    except Denied as err:
        _acceptance_fail(err, prop, prop_hash, journal, now, live, clock)
    return None  # _acceptance_fail всегда бросает


def _no_write_fix(typ):
    return Refusal("действие {} инструмент в Meta не пишет: используйте manual plan".format(typ))


REPLACE_TYPE = "replace_adset"


def _no_replace_here(act):
    if act["type"] == REPLACE_TYPE:
        raise Refusal("действие replace_adset: замена группы делается командой replace, "
                      "не apply")


def is_replace_action(journal, action_id):
    """Действие принадлежит замене группы (есть записи replace_* с этим action_id)."""
    return any(r.get("type") == REPLACE_TYPE and r.get("action_id") == action_id
               for r in journal.records())


def apply_proposal(prop, prop_hash, cfg, journal, graph_factory, live, now, out=print,
                   approve=None, plan_hash=None, clock=None):
    """Исполняет принятое предложение. Возвращает число действий (dry-run: запланированных).

    approve — приёмка через Paperclip или терминал владельца; обязательна для live.
    Вызывается после офлайн-проверок и до фабрики графа (до токена Meta и запросов)."""
    live = _live_flag(cfg, live)
    _check_now(now)
    if not isinstance(prop_hash, str) or not prop_hash:
        raise Refusal("нет хэша предложения")
    P.validate_proposal(prop)
    for act in prop["actions"]:
        if act["type"] in X.FIX_TYPES:
            raise _no_write_fix(act["type"])
        _no_replace_here(act)
    from metaexec import replace as R  # ленивый импорт: replace зависит от executor
    R.check_objects_free(prop, journal)  # объект в незавершённой замене — отказ до сети
    client = require_writable(cfg, prop["client"], prop["account"], now)
    _need_ids(client, live)
    if journal.stopped(prop["client"]):
        raise Refusal("остановлено: есть STOP-файл")
    owned = journal.owned_ids(prop["account"])
    _check_static(prop, cfg, client, owned)
    if live:
        journal.require_initialized()  # офлайн: до любого запроса к Paperclip и Meta
    _manual_busy(journal, prop["id"])  # до приёмки и сети
    clock = clock if clock is not None else _default_clock(now)
    accepted_by = _approve_step(prop, prop_hash, journal, now, live, out, approve, clock)
    if live and access_expired(prop["client"], client, clock()):
        raise Refusal("клиент «{}»: доступ по разовому заказу закончился {}, запись запрещена"
                      .format(prop["client"], client["access_until"]))
    if live:
        with journal.lock():
            journal.require_initialized()
            return _apply_body(prop, prop_hash, cfg, client, journal, graph_factory,
                               live, now, out, accepted_by, plan_hash, clock)
    return _apply_body(prop, prop_hash, cfg, client, journal, graph_factory, live, now, out,
                       accepted_by, plan_hash, clock)


# ---------- откат ----------

def _rb_plan(typ, rec, pre):
    """Что отправить в Graph для отката и как проверить результат."""
    before = rec.get("before") or {}
    if typ == "rename":
        want = before.get("name")
        if not isinstance(want, str) or not want:
            raise Refusal("откат: в before нет имени")
        return {"name": want}, (lambda a: a.get("name") == want)
    if typ == "budget":
        want = _int_or_none(before.get("daily_budget"))
        if want is None or want <= 0:
            raise Refusal("откат: в before нет бюджета")
        return {"daily_budget": want}, (lambda a: _int_or_none(a.get("daily_budget")) == want)
    name = pre.get("name")
    if not isinstance(name, str) or not name:
        raise Refusal("откат: у объекта нет имени")
    new = name + CANCEL_SUFFIX
    return ({"name": new, "status": PAUSED},
            (lambda a: a.get("name") == new and a.get("status") == PAUSED))

def _same_state(cur, snap):
    return all(cur.get(k) == snap.get(k) for k in ("name", "status", "daily_budget",
                                                   "updated_time"))

def _rb_field_matches(typ, rec, cur):
    after = rec.get("after") or {}
    if typ == "rename":
        return cur.get("name") == after.get("name")
    if typ == "budget":
        return _int_or_none(cur.get("daily_budget")) == _int_or_none(after.get("daily_budget"))
    return cur.get("name") == after.get("name") and cur.get("status") == after.get("status")

class _Rb:
    def __init__(self, rec, journal, graph, live, now, out, clock=None):
        self.rec = rec
        self.clock = clock if clock is not None else (lambda: now)
        self.journal = journal
        self.graph = graph
        self.live = live
        self.now = now
        self.out = out
        self.base = {"action_id": rec["action_id"], "proposal": rec.get("proposal"),
                     "hash": rec.get("hash"), "client": rec["client"],
                     "account": rec["account"], "author": rec.get("author"),
                     "accepted_by": rec.get("accepted_by"), "type": rec["type"]}

    def emit(self, event, kind, oid, before, request, response, after, note=""):
        _emit(self.journal, self.live, _record(self.base, self.clock(), event, kind, oid, before,
                                               request, response, after, note))

    def send(self, oid, kind, params, ok, pre):
        aid = self.rec["action_id"]
        if not self.live:
            self.out("план отката {}: {} {} {}".format(aid, self.rec["type"], oid, params))
            return
        try:
            resp = self.graph.post(oid, params)
        except GraphError as e:
            if e.definitive:
                self.emit("rollback_failed", kind, oid, pre,
                          {"path": oid, "params": params}, None, None, e.message)
                raise Refusal("откат не выполнен: {}".format(e.message)) from None
            raise Refusal("откат {}: неизвестно, выполнено ли, повторный запуск сверит "
                          "состояние".format(aid)) from None
        after = _snap(self.graph, self.rec["account"], oid, kind)
        if not ok(after):
            raise Refusal("откат {}: после записи состояние не совпало, rollback_intent "
                          "оставлен".format(aid))
        self.emit("rollback_done", kind, oid, pre, {"path": oid, "params": params},
                  resp, after)
        self.out("откат {} выполнен".format(aid))


def _rb_hash(rec, params, cur):
    """П6/А: sha256 плана отката: что уйдёт в Graph и что сейчас в Meta (через X.norm)."""
    doc = {"action_id": rec.get("action_id"), "object_id": rec.get("object_id"),
           "type": rec.get("type"), "params": X.norm(params),
           "current": X.norm({k: cur.get(k) for k in ("name", "status", "daily_budget",
                                                      "targeting")})}
    return hashlib.sha256(X.canon(doc).encode("utf-8")).hexdigest()


def _rb_gate(rec, params, cur, live, now, out, plan_hash, approve):
    """А: план и хэш для любого отката. В live — plan_hash и приёмка владельцем.
    Дневной лимит на откат не действует: откат не застревает из-за лимита."""
    aid = rec["action_id"]
    digest = _rb_hash(rec, params, cur)
    out("план отката sha256: {}".format(digest))
    out("откат {} отправит: {}".format(aid, X.canon(params)))
    if not live:
        return
    if not isinstance(plan_hash, str) or plan_hash != digest:
        raise Refusal("откат {}: --plan-hash не совпал с планом отката (sha256 {}), "
                      "повторите dry-run".format(aid, digest))
    if approve is None:
        raise Refusal("откат {}: в live нужен --owner-ok (приёмка владельцем)".format(aid))
    approve(None, digest, now)


def _rb_reverify(rec, client, graph, journal, clock, out, plan_hash, oid, kind, pre,
                 state_check):
    """После приёмки (live): STOP, срок, защита, новый снимок. План обязан совпасть с plan_hash.
    pre None — план по новому снимку; иначе по before из rollback_intent (довыполнение).
    Возвращает (снимок, params, ok)."""
    aid = rec["action_id"]
    account = rec["account"]
    if journal.stopped(rec["client"]):
        raise Refusal("остановлено: есть STOP-файл")
    if access_expired(rec["client"], client, clock()):
        raise Refusal("откат {}: клиент «{}»: доступ по разовому заказу закончился {}, откат "
                      "запрещён".format(aid, rec["client"], client["access_until"]))
    parents = set()
    prot = _protected_set(graph, account, client, out=out, live=True, parents=parents)
    if oid in prot:
        raise Refusal("объект {} защищён, откат запрещён".format(oid))
    if oid in parents:
        raise Refusal("объект {} содержит защищённый объект, действие запрещено".format(oid))
    cur = _snap(graph, account, oid, kind)
    params, ok = _rb_plan(rec.get("type"), rec, pre if pre is not None else cur)
    if _rb_hash(rec, params, cur) != plan_hash:
        raise Refusal("откат {}: объект изменился во время приёмки, повторите dry-run".format(aid))
    state_check(cur)
    return cur, params, ok

def _rollback_body(action_id, cfg, journal, graph_factory, live, now, out,
                   approve=None, plan_hash=None, clock=None):
    all_recs = [r for r in journal.records() if r.get("action_id") == action_id]
    recs = [r for r in all_recs if not is_manual(r)]
    for r in recs:
        if r.get("type") in X.FIX_TYPES:
            raise _no_write_fix(r.get("type"))
    if not recs and any(r.get("type") in X.FIX_TYPES for r in all_recs):
        raise _no_write_fix(next(r.get("type") for r in all_recs if r.get("type") in X.FIX_TYPES))
    done = [r for r in recs if r.get("event") == "done"]
    events = [r.get("event") for r in recs]
    if any(isinstance(e, str) and e.startswith("resolved_") for e in events):
        raise Refusal("откат {}: действие закрыто вручную, откат запрещён".format(action_id))
    if "unknown" in events:
        raise Refusal("откат {}: действие неизвестно, ручной разбор в Ads Manager".format(
            action_id))
    if not done:
        raise Refusal("откат: нет выполненного действия {}".format(action_id))
    if len(done) > 1:
        raise Refusal("откат: в журнале несколько done для {}".format(action_id))
    if "rollback_done" in events:
        raise Refusal("откат {} уже выполнен".format(action_id))
    if "rollback_failed" in events:
        raise Refusal("откат {} завершился ошибкой: проверить вручную".format(action_id))
    rec = done[0]
    typ = rec.get("type")
    if typ == "pause":
        raise Refusal("откат паузы = включение показа, запрещено всегда; включить вручную")
    if typ not in ROLLBACK_TYPES:
        raise Refusal("откат: неизвестный тип «{}»".format(typ))
    client = require_writable(cfg, rec.get("client"), rec.get("account"), now)
    _need_ids(client, live)
    if journal.stopped(rec["client"]):
        raise Refusal("остановлено: есть STOP-файл")
    if typ == "budget" and cfg.get("allow_budget") is not True:
        raise Refusal("бюджетные действия выключены (allow_budget)")
    account = rec["account"]
    oid = rec.get("object_id")
    kind = rec.get("object")
    if not isinstance(oid, str) or kind not in FIELDS:
        raise Refusal("откат: в журнале нет объекта")
    graph = _Guard(graph_factory(live), rec["client"], client, clock)
    parents = set()
    prot = _protected_set(graph, account, client, out=out, live=live, parents=parents)
    if oid in prot:
        raise Refusal("объект {} защищён, откат запрещён".format(oid))
    if oid in parents:
        raise Refusal("объект {} содержит защищённый объект, действие запрещено".format(oid))
    current = _snap(graph, account, oid, kind)
    rb = _Rb(rec, journal, graph, live, now, out, clock)

    pend = [r for r in recs if r.get("event") == "rollback_intent"]
    if pend:
        pre = pend[-1].get("before")
        if not isinstance(pre, dict):
            raise Refusal("откат: в rollback_intent нет before")
        params, ok = _rb_plan(typ, rec, pre)
        if ok(current):
            rb.emit("rollback_done", kind, oid, pre, None, None, current, "сверка")
            out("откат {}: уже в целевом состоянии, дописано rollback_done".format(action_id))
            return

        def pend_state(cur):
            if not _same_state(cur, pre):
                raise Refusal("объект {} не в исходном и не в целевом состоянии отката, "
                              "проверить вручную".format(oid))

        pend_state(current)
        _rb_gate(rec, params, current, live, now, out, plan_hash, approve)
        if live:
            current, params, ok = _rb_reverify(rec, client, graph, journal, clock, out,
                                               plan_hash, oid, kind, pre, pend_state)
        rb.send(oid, kind, params, ok, pre)
        return

    la = journal.latest_after(oid)

    def fresh_state(cur):
        if la is None or not _same_state(cur, la):
            raise Refusal("объект {} изменён после нашего действия".format(oid))
        if not _rb_field_matches(typ, rec, cur):
            raise Refusal("объект {}: значение поля не совпало с записью after".format(oid))

    fresh_state(current)
    params, ok = _rb_plan(typ, rec, current)
    _rb_gate(rec, params, current, live, now, out, plan_hash, approve)
    if live:
        current, params, ok = _rb_reverify(rec, client, graph, journal, clock, out, plan_hash,
                                           oid, kind, None, fresh_state)
    rb.emit("rollback_intent", kind, oid, current, {"path": oid, "params": params},
            None, None)
    rb.send(oid, kind, params, ok, current)

def rollback(action_id, cfg, journal, graph_factory, live, now, out=print,
             approve=None, plan_hash=None, clock=None):
    """Откатывает одно выполненное действие. Паузу не откатывает никогда.

    В live: plan_hash (sha256 из dry-run) и approve (приёмка владельцем). Правки targeting и
    enhancements_off откатываются только руками (см. manual)."""
    live = _live_flag(cfg, live)
    _check_now(now)
    if is_replace_action(journal, action_id):
        raise Refusal("откат замены группы не делается этой командой: см. replace")
    if not isinstance(action_id, str) or not action_id:
        raise Refusal("откат: нужен action_id")
    clock = clock if clock is not None else _default_clock(now)
    if live:
        with journal.lock():
            journal.require_initialized()
            _rollback_body(action_id, cfg, journal, graph_factory, live, now, out,
                           approve, plan_hash, clock)
        return None
    _rollback_body(action_id, cfg, journal, graph_factory, live, now, out,
                   approve, plan_hash, clock)
    return None


# ---------- ручное закрытие ----------

def _os_user():
    uid = os.getuid()
    try:
        return pwd.getpwuid(uid).pw_name
    except (KeyError, OSError):
        return str(uid)


def _resolve_check_args(action_id, as_, reason, prop_hash):
    if not isinstance(action_id, str) or not action_id:
        raise Refusal("resolve: нужен action_id")
    if as_ not in RESOLVE_EVENT:
        raise Refusal("resolve: --as только done или failed")
    if not isinstance(reason, str):
        raise Refusal("resolve: нужен --reason")
    text = reason.strip()
    if not text:
        raise Refusal("resolve: --reason пустой")
    if len(text) > REASON_MAX:
        raise Refusal("resolve: --reason длиннее {} символов".format(REASON_MAX))
    if N.bad_chars(text):
        raise Refusal("resolve: в --reason запрещённые символы")
    if not isinstance(prop_hash, str) or not prop_hash:
        raise Refusal("resolve: нужен --hash (sha256 предложения из журнала)")
    return text




def _resolve_body(action_id, as_, text, prop_hash, journal, now, out):
    all_recs = [r for r in journal.records() if r.get("action_id") == action_id]
    if not all_recs:
        raise Refusal("resolve: действие {} не найдено в журнале".format(action_id))
    recs = [r for r in all_recs if not is_manual(r)]
    if not recs:
        raise Refusal("resolve: действие {} не недоведено, закрывать нечего".format(action_id))
    if {r.get("hash") for r in recs} != {prop_hash}:
        raise Refusal("resolve: --hash не совпадает с хэшем предложения в журнале")
    events = [r.get("event") for r in recs]
    if any(isinstance(e, str) and e.startswith("resolved_") for e in events):
        raise Refusal("resolve: действие {} уже закрыто вручную".format(action_id))
    if any(e in ("done", "failed") for e in events):
        raise Refusal("resolve: действие {} уже завершено, закрывать нечего".format(action_id))
    if any(isinstance(e, str) and e.startswith("rollback") for e in events):
        raise Refusal("resolve: по действию {} был откат, закрывать нечего".format(action_id))
    if "unknown" not in events and not any(e in ("intent", "created") for e in events):
        raise Refusal("resolve: действие {} не недоведено, закрывать нечего".format(action_id))
    created = [r for r in recs if r.get("event") == "created"]
    unknown = [r for r in recs if r.get("event") == "unknown"]
    intent = [r for r in recs if r.get("event") == "intent"]
    src = created[-1] if created else (unknown[-1] if unknown else None)
    first = recs[0]
    oid = src.get("object_id") if src else None
    kind = (src or (intent[-1] if intent else first)).get("object")
    owned = any(r.get("response") is not None and r.get("object_id") is not None
                and r.get("type") in CREATE_TYPES for r in created)
    rec = {"ts": _ts(now), "event": RESOLVE_EVENT[as_], "action_id": action_id,
           "proposal": first.get("proposal"), "hash": prop_hash,
           "client": first.get("client"), "account": first.get("account"),
           "type": first.get("type"), "object": kind, "object_id": oid,
           "request": None, "response": None, "before": None, "after": None,
           "note": text, "os_user": _os_user(),
           "sudo_user": os.environ.get("SUDO_USER") or None}
    journal.append(rec)
    out("закрыто {}: {} («{}»)".format(action_id, rec["event"], text))
    out("объект: {}".format(oid or "не известен (id в журнале нет)"))
    if owned:
        out("принадлежит нам: id получен в ответе Meta на наш запрос")
    else:
        out("НЕ наш по журналу: пауза запрещена, смотреть в Ads Manager")

def resolve(action_id, as_, reason, prop_hash, cfg, journal, now, out=print):
    """Ручное закрытие недоведённого действия: resolved_done | resolved_failed. Сети нет, токен не нужен.

    Объект этим не становится нашим (см. journal.owned_ids). Правки targeting и enhancements
    закрываются так же; их состояние сверяет manual check.
    """
    _check_now(now)
    if is_replace_action(journal, action_id):
        raise Refusal("закрытие вручную действия замены группы не делается: см. replace")
    text = _resolve_check_args(action_id, as_, reason, prop_hash)
    with journal.lock():
        journal.require_initialized()
        _resolve_body(action_id, as_, text, prop_hash, journal, now, out)

# ---------- ремонт журнала ----------

def _repair_reason(reason):
    if not isinstance(reason, str):
        raise Refusal("journal-repair: нужен --reason")
    text = reason.strip()
    if not text:
        raise Refusal("journal-repair: --reason пустой")
    if len(text) > REASON_MAX:
        raise Refusal("journal-repair: --reason длиннее {} символов".format(REASON_MAX))
    if N.bad_chars(text):
        raise Refusal("journal-repair: в --reason запрещённые символы")
    return text


def journal_repair(reason, journal, now, out=print):
    """Ремонт журнала: лишняя целая строка или оборванный хвост (см. Journal.repair_extra_line).

    Только вручную, сети нет. Перед изменением — копии журнала и head.
    """
    _check_now(now)
    text = _repair_reason(reason)
    stamp = now.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    with journal.lock():
        kind, cut, backups = journal.repair_extra_line(stamp)
        cut_text = cut.decode("utf-8", errors="replace")
        rec = {"ts": _ts(now), "event": "journal_repair", "action_id": None, "proposal": None,
               "hash": None, "client": None, "account": None, "type": None, "object": None,
               "object_id": None, "request": None, "response": None, "before": None,
               "after": None, "note": text, "os_user": _os_user(),
               "sudo_user": os.environ.get("SUDO_USER") or None,
               "cut_kind": kind, "cut": cut_text}
        journal.append(rec)
    for path in backups:
        out("резервная копия: {}".format(path))
    out("журнал восстановлен: {}, записей {}".format(
        "лишняя строка принята" if kind == "line" else "оборванный хвост отрезан",
        len(journal.records())))
    out("отрезано: {}".format(cut_text))
