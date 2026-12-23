"""Поддельный Meta Graph для тестов executor: память, без сети, без токена."""

import copy
import io
import json
import urllib.error
import urllib.parse

from metaexec.graph import GraphError

ADSET_EXTRA = {
    "lifetime_budget": "0",
    "targeting": {"geo_locations": {"countries": ["US"]},
                  "age_min": 18, "age_max": 65,
                  "publisher_platforms": ["facebook"],
                  "targeting_automation": {"advantage_audience": 0}},
    "optimization_goal": "LINK_CLICKS",
    "billing_event": "IMPRESSIONS",
    "promoted_object": {"pixel_id": "111", "custom_event_type": "PURCHASE"},
    "bid_strategy": "LOWEST_COST_WITHOUT_CAP",
    "bid_amount": None,
    "destination_type": "WEBSITE",
    "attribution_spec": [{"event_type": "CLICK_THROUGH", "window_days": 1}],
    "dsa_beneficiary": None,
    "dsa_payor": None,
}
COMMON = {"id", "account_id", "name", "status", "effective_status", "updated_time"}
SCHEMA = {
    "campaign": COMMON | {"daily_budget", "objective", "lifetime_budget", "stop_time",
                          "budget_remaining", "spend_cap"},
    "adset": (COMMON | {"daily_budget", "campaign_id", "start_time", "end_time", "adset_schedule",
                        "pacing_type", "daily_min_spend_target", "daily_spend_cap",
                        "frequency_control_specs", "source_adset_id", "created_time",
                        "lifetime_budget", "budget_remaining"}
              | set(ADSET_EXTRA)),
    "ad": COMMON | {"campaign_id", "adset_id", "source_ad_id", "creative"},
}
# поля группы, которые копия наследует от источника (если есть)
COPIED_EXTRA = ("pacing_type", "daily_min_spend_target", "daily_spend_cap",
                "frequency_control_specs", "end_time", "start_time")
LIST_KIND = {"campaigns": "campaign", "adsets": "adset", "ads": "ad"}
# как Meta дописывает targeting при записи (факты живой пробы): location_types, поля городов,
# user_age_unknown=false; порядок городов меняет
META_VIEW_CITY = {"country": "UA", "distance_unit": "mile", "name": "Город", "region": "Регион",
                  "region_id": "0"}


def meta_view(t):
    geo = t.get("geo_locations")
    if isinstance(geo, dict):
        geo.setdefault("location_types", ["frequently_in", "home", "recent"])
        geo_cities = geo.get("cities")
        if isinstance(geo_cities, list):
            geo["cities"] = list(reversed(geo_cities))
            for c in geo["cities"]:
                for k, v in META_VIEW_CITY.items():
                    c.setdefault(k, v)
    excl = t.get("excluded_geo_locations")
    if isinstance(excl, dict):
        excl.setdefault("location_types", ["home", "recent"])
        for c in excl.get("cities") or []:
            for k, v in META_VIEW_CITY.items():
                c.setdefault(k, v)
    t.setdefault("user_age_unknown", False)
    return t


class FakeMeta:
    """Память кабинета act_1 (и чужих). Поля — как у Graph, None не отдаются."""

    dead = False  # True: токен мёртв, get/get_all/post бросают GraphError 190
    account_status = 1  # поле account_status кабинета; None — Meta не отдаёт поле
    spend_cap = None      # поле кабинета spend_cap (минорные единицы); None — Meta не отдаёт поле
    amount_spent = None   # поле кабинета amount_spent; None — не отдаёт (единицы не подтверждены)
    currency = None       # поле кабинета currency (код валюты, напр. JPY); None — не отдаёт
    net = False  # True: сеть недоступна, get/get_all/post бросают GraphError(None, «сетевая ошибка»)

    def __init__(self, account="act_1"):
        self.account = account
        self.objs = {}
        self.kind = {}
        self.calls = []
        self.posts = 0            # POST, дошедшие до «сервера»
        self.post_attempts = 0    # попытки POST через FakeGraph (включая запрещённые)
        self._seq = 5000
        self._tick = 0
        self._armed = None
        self._fail_get_after_post = False
        self._get_fail_pending = False
        self.force_status = None  # если задан, новые объекты создаются с этим статусом
        # Meta «изменила лишнее»: функция(targeting) -> targeting, применяется после записи targeting
        self.mutate_targeting = None
        # частичный ответ: после POST targeting не приходит в следующем чтении
        self.partial_targeting_after_post = False
        self._partial_pending = False
        # ручка копии: функция(meta, src_id, new_id), меняет созданную копию (тесты)
        self.copy_hook = None
        # Meta дописывает targeting при записи (meta_view), порядок городов меняет
        self.meta_view = False
        # сколько GET группы после копии и после записи targeting отдают IN_PROCESS
        self.inproc_reads = 0
        # часовой пояс кабинета (окно первого часа: 12:00 UTC = 00:00 здесь), id нашего пользователя
        self.tz = "Etc/GMT-12"
        self.me_id = "900"
        # активности кабинета: create_ad_set по созданным группам; act_skip — не писать,
        # act_actor — чужой actor, act_delay — сколько запросов активностей вернут пусто
        self.acts = []
        # insights кампании (edge /insights, fields=spend): camp id -> список строк spend
        self.insights = {}
        self.account_insights = []  # insights кабинета (edge /insights): строки spend
        self.act_skip = False
        self.act_actor = None
        self.act_delay = 0
        # created_time новых групп (ISO с +0000)
        self.created_at = "2026-12-22T12:59:59+0000"

    # --- наполнение ---

    def _stamp(self):
        self._tick += 1
        h, rest = divmod(self._tick, 3600)
        m, s = divmod(rest, 60)
        return "2026-12-22T{:02d}:{:02d}:{:02d}+0000".format(10 + h, m, s)

    def add(self, kind, oid, name, account=None, status="ACTIVE", daily_budget=None,
            campaign_id=None, adset_id=None):
        acc = (account or self.account)[len("act_"):]
        obj = {"id": oid, "account_id": acc, "name": name, "status": status,
               "effective_status": status, "updated_time": self._stamp()}
        if kind == "campaign":
            obj["objective"] = "OUTCOME_TRAFFIC"
        if kind in ("campaign", "adset"):
            obj["daily_budget"] = None if daily_budget is None else str(daily_budget)
        if kind == "adset":
            obj["campaign_id"] = campaign_id
            obj.update(copy.deepcopy(ADSET_EXTRA))
        if kind == "ad":
            obj["campaign_id"] = campaign_id
            obj["adset_id"] = adset_id
        self.objs[oid] = obj
        self.kind[oid] = kind
        return oid

    # --- сбои ---

    def arm(self, definitive=False, applied=False, skip=0):
        """Следующий POST (после skip пропущенных) падает. applied=True: сначала применить."""
        self._armed = {"definitive": definitive, "applied": applied, "skip": skip}

    def fail_get_after_post(self):
        """Первый GET после следующего успешного POST падает."""
        self._fail_get_after_post = True

    def _take_fault(self):
        if self._armed is None:
            return None
        if self._armed["skip"] > 0:
            self._armed["skip"] -= 1
            return None
        fault, self._armed = self._armed, None
        return fault

    def _err(self, fault):
        code = 100 if fault["definitive"] else 2
        return GraphError(code, "сбой Graph (applied={})".format(fault["applied"]),
                          definitive=fault["definitive"])

    def _maybe_fail_get(self):
        if self._get_fail_pending:
            self._get_fail_pending = False
            raise GraphError(2, "сбой чтения после записи", definitive=True)

    # --- чтение ---

    def _fields(self, params):
        return [f for f in str((params or {}).get("fields", "")).split(",") if f]

    def _project(self, obj, kind, fields):
        out = {}
        for f in fields:
            if f not in SCHEMA[kind]:
                raise GraphError(100, "поле «{}» недоступно для типа {}".format(f, kind))
            val = obj.get(f)
            if val is not None:
                out[f] = val
        return out

    def _dead_check(self):
        if self.dead:
            raise GraphError(190, "токен недействителен")
        if self.net:
            raise GraphError(None, "сетевая ошибка")

    def get(self, path, params=None):
        self._dead_check()
        self._maybe_fail_get()
        self.calls.append(("GET", path, dict(params or {})))
        if path == "me":
            return {f: {"id": self.me_id}[f] for f in self._fields(params) if f == "id"}
        if path == self.account:
            out = {f: {"timezone_name": self.tz}[f] for f in self._fields(params)
                   if f == "timezone_name" and self.tz}
            if "account_status" in self._fields(params) and self.account_status is not None:
                out["account_status"] = self.account_status
            if "currency" in self._fields(params) and self.currency is not None:
                out["currency"] = self.currency
            for f in ("spend_cap", "amount_spent"):
                if f in self._fields(params) and getattr(self, f) is not None:
                    out[f] = str(getattr(self, f))
            return out
        if path not in self.objs:
            raise GraphError(100, "объект {} не найден".format(path))
        fields = self._fields(params)
        out = self._project(self._view(path), self.kind[path], fields)
        if self._partial_pending and "targeting" in fields:
            out.pop("targeting", None)
            self._partial_pending = False
        return out

    def _view(self, oid):
        """Копия объекта, как его отдаёт GET. IN_PROCESS по счётчику; в конце — поздняя правка
        updated_time (содержимое не меняется)."""
        obj = self.objs[oid]
        view = dict(obj)
        if self.kind[oid] == "adset":
            left = obj.get("_inproc", 0)
            if left > 0:
                view["effective_status"] = "IN_PROCESS"
                obj["_inproc"] = left - 1
                if left == 1:
                    obj["updated_time"] = self._stamp()
        return view

    def get_all(self, path, params=None):
        self._dead_check()
        self._maybe_fail_get()
        self.calls.append(("GET_ALL", path, dict(params or {})))
        acc, _, edge = path.partition("/")
        if acc == self.account and edge == "activities":
            if self.act_delay > 0:
                self.act_delay -= 1
                return []
            fields = self._fields(params)
            return [{f: a[f] for f in fields if f in a} for a in self.acts]
        if edge == "ads" and acc != self.account and self.kind.get(acc) == "adset":
            # объявления группы: creative и source_ad_id отдаются целиком
            out = []
            for oid, obj in self.objs.items():
                if self.kind[oid] == "ad" and obj.get("adset_id") == acc:
                    out.append(copy.deepcopy(obj))
            return out
        if acc == self.account and edge == "insights":
            return [{"spend": s} for s in self.account_insights]
        if edge == "insights" and self.kind.get(acc) == "campaign":
            return [{"spend": s} for s in self.insights.get(acc, [])]
        if acc != self.account or edge not in LIST_KIND:
            raise GraphError(100, "неизвестная выборка {}".format(path))
        kind = LIST_KIND[edge]
        fields = self._fields(params)
        digits = self.account[len("act_"):]
        out = []
        for oid, obj in self.objs.items():
            if self.kind[oid] == kind and obj["account_id"] == digits:
                out.append(self._project(obj, kind, fields))
        return out

    # --- запись ---

    def post(self, path, params=None):
        self._dead_check()
        params = dict(params or {})
        self.calls.append(("POST", path, params))
        self.posts += 1
        fault = self._take_fault()
        if fault is not None and not fault["applied"]:
            raise self._err(fault)
        result = self._apply(path, params)
        if self.partial_targeting_after_post and "targeting" in params:
            self._partial_pending = True
        if fault is not None:
            raise self._err(fault)
        if self._fail_get_after_post:
            self._fail_get_after_post = False
            self._get_fail_pending = True
        return result

    def _new(self, kind, params, copy_of=None):
        self._seq += 1
        nid = str(self._seq)
        status = self.force_status or str(params.get("status", "PAUSED"))
        obj = {"id": nid, "account_id": self.account[len("act_"):],
               "name": str(params["name"]), "status": status,
               "effective_status": status, "updated_time": self._stamp()}
        if kind == "adset":
            obj["campaign_id"] = str(params["campaign_id"])
            if copy_of is not None:
                src = self.objs[copy_of]
                obj["daily_budget"] = src.get("daily_budget")
                obj.update(copy.deepcopy({k: v for k, v in src.items() if k in ADSET_EXTRA}))
                for k in COPIED_EXTRA:
                    if k in src:
                        obj[k] = copy.deepcopy(src[k])
                obj["source_adset_id"] = copy_of
            for key in ADSET_EXTRA:
                if key in params:
                    obj[key] = copy.deepcopy(params[key])
            if "daily_budget" in params:
                obj["daily_budget"] = str(params["daily_budget"])
        if kind == "campaign":
            obj["objective"] = str(params.get("objective", "OUTCOME_TRAFFIC"))
            if "daily_budget" in params:
                obj["daily_budget"] = str(params["daily_budget"])
        if kind == "adset":
            obj["created_time"] = self.created_at
            if not self.act_skip:
                self.acts.append({"event_time": self._stamp(), "event_type": "create_ad_set",
                                  "actor_id": self.act_actor or self.me_id, "object_id": nid})
        self.objs[nid] = obj
        self.kind[nid] = kind
        return nid

    def _copy_ads(self, src, nid, campaign_id):
        """Глубокая копия: объявления новой группы PAUSED, с source_ad_id и тем же креативом."""
        for oid in [o for o in list(self.objs) if self.kind[o] == "ad"
                    and self.objs[o].get("adset_id") == src]:
            src_ad = self.objs[oid]
            self._seq += 1
            new_ad = {"id": str(self._seq), "account_id": self.account[len("act_"):],
                      "name": src_ad["name"], "status": "PAUSED",
                      "updated_time": self._stamp(), "campaign_id": str(campaign_id),
                      "adset_id": nid, "source_ad_id": oid, "effective_status": "ADSET_PAUSED",
                      "creative": copy.deepcopy(src_ad.get("creative"))}
            self.objs[new_ad["id"]] = new_ad
            self.kind[new_ad["id"]] = "ad"

    def _apply(self, path, params):
        if path == self.account + "/campaigns":
            return {"id": self._new("campaign", params)}
        if path == self.account + "/adsets":
            return {"id": self._new("adset", params)}
        if path.endswith("/copies"):
            src = path[: -len("/copies")]
            if self.kind.get(src) != "adset":
                raise GraphError(100, "источник копии не группа")
            suffix = str((params.get("rename_options") or {}).get("rename_suffix", ""))
            name = self.objs[src]["name"] + suffix
            nid = self._new("adset", {"name": name, "campaign_id": params.get("campaign_id"),
                                      "status": "PAUSED"}, copy_of=src)
            self.objs[nid]["_inproc"] = self.inproc_reads
            if params.get("deep_copy") is True:
                self._copy_ads(src, nid, params.get("campaign_id"))
                if self.copy_hook is not None:
                    self.copy_hook(self, src, nid)
            return {"copied_adset_id": nid}
        if path not in self.objs:
            raise GraphError(100, "объект {} не найден".format(path))
        obj = self.objs[path]
        if "targeting" in params:
            obj["targeting"] = copy.deepcopy(params["targeting"])  # полная замена
            if self.meta_view:  # Meta дописывает при записи (факты: user_age_unknown, location_types)
                obj["targeting"] = meta_view(obj["targeting"])
            obj["_inproc"] = self.inproc_reads
            if self.mutate_targeting is not None:
                obj["targeting"] = self.mutate_targeting(copy.deepcopy(obj["targeting"]))
        for key in ("name", "status", "daily_budget"):
            if key in params:
                obj[key] = str(params[key])
                if key == "status":
                    obj["effective_status"] = obj["status"]
        obj["updated_time"] = self._stamp()
        return {"success": True}


class FakeGraph:
    """Граф-обёртка: как настоящий Graph, POST запрещён при allow_post=False."""

    def __init__(self, meta, allow_post):
        self.meta = meta
        self.allow_post = allow_post

    def get(self, path, params=None):
        return self.meta.get(path, params)

    def get_all(self, path, params=None):
        return self.meta.get_all(path, params)

    def post(self, path, params=None):
        self.meta.post_attempts += 1
        if not self.allow_post:
            raise GraphError(None, "запись в Graph API выключена (allow_post=False)",
                             definitive=True)
        return self.meta.post(path, params)


class FakeFactory:
    """graph_factory для executor: считает вызовы и отдаёт FakeGraph."""

    def __init__(self, meta):
        self.meta = meta
        self.calls = []

    def __call__(self, allow_post):
        self.calls.append(allow_post)
        return FakeGraph(self.meta, allow_post)


def _form(text):
    """Тело POST: вложенные значения (dict/list) Graph шлёт JSON-строкой — разбираем так же."""
    out = {}
    for key, val in urllib.parse.parse_qsl(text):
        if val[:1] in ("{", "["):
            val = json.loads(val)
        out[key] = val
    return out


class FakeOpener:
    """Подмена сетевого opener у настоящего Graph: разбирает URL и тело, отвечает из FakeMeta."""

    def __init__(self, meta):
        self.meta = meta
        self.requests = []

    def __call__(self, req, timeout):
        u = urllib.parse.urlparse(req.full_url)
        rest = u.path.split("/", 2)[2]
        method = req.get_method()
        self.requests.append((method, rest))
        try:
            if method == "GET":
                params = dict(urllib.parse.parse_qsl(u.query))
                if "/" in rest:
                    body = {"data": self.meta.get_all(rest, params)}
                else:
                    body = self.meta.get(rest, params)
            else:
                params = _form(req.data.decode("ascii"))
                body = self.meta.post(rest, params)
        except GraphError as e:
            err = json.dumps({"error": {"code": e.code or 100, "message": e.message}})
            raise urllib.error.HTTPError(req.full_url, 400, "error", {},
                                         io.BytesIO(err.encode("utf-8")))
        return io.BytesIO(json.dumps(body).encode("utf-8"))


# --- правила создания групп для тестов ---

CREATE_RULES = {
    "age_min": 18, "age_max": 65, "countries": ["US"], "pixel_ids": ["111"],
    "events": ["PURCHASE"], "require_pixel": True, "banned_interests": [],
}


def etalon_keys(create=(), copy_ids=None, budget=None):
    """Ключи клиента для правил создания. budget задан = есть max_adset_budget и create_rules."""
    out = {"etalon_create_adsets": list(create),
           "etalon_copy_adsets": list(create if copy_ids is None else copy_ids)}
    if budget is not None:
        out["max_adset_budget"] = budget
        out["create_rules"] = copy.deepcopy(CREATE_RULES)
    return out


def plan_hash_for(prop, ph, cfg, journal, factory, now):
    """План sha256 из dry-run (ничего не пишет). None, если создающих действий нет."""
    from metaexec.executor import apply_proposal
    from metaexec.errors import Refusal
    if not any(a.get("type") in ("create_campaign", "create_adset", "copy_adset")
               for a in prop["actions"]):
        return None
    lines = []
    try:
        apply_proposal(prop, ph, cfg, journal, factory, False, now, out=lines.append)
    except Refusal:
        return None
    for line in lines:
        if line.startswith("план sha256: "):
            return line[len("план sha256: "):]
    return None
