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
    "campaign": COMMON | {"daily_budget", "objective", "lifetime_budget"},
    "adset": COMMON | {"daily_budget", "campaign_id"} | set(ADSET_EXTRA),
    "ad": COMMON | {"campaign_id", "adset_id"},
}
LIST_KIND = {"campaigns": "campaign", "adsets": "adset", "ads": "ad"}


class FakeMeta:
    """Память кабинета act_1 (и чужих). Поля — как у Graph, None не отдаются."""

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

    def get(self, path, params=None):
        self._maybe_fail_get()
        self.calls.append(("GET", path, dict(params or {})))
        if path not in self.objs:
            raise GraphError(100, "объект {} не найден".format(path))
        return self._project(self.objs[path], self.kind[path], self._fields(params))

    def get_all(self, path, params=None):
        self._maybe_fail_get()
        self.calls.append(("GET_ALL", path, dict(params or {})))
        acc, _, edge = path.partition("/")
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
        params = dict(params or {})
        self.calls.append(("POST", path, params))
        self.posts += 1
        fault = self._take_fault()
        if fault is not None and not fault["applied"]:
            raise self._err(fault)
        result = self._apply(path, params)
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
            for key in ADSET_EXTRA:
                if key in params:
                    obj[key] = copy.deepcopy(params[key])
            if "daily_budget" in params:
                obj["daily_budget"] = str(params["daily_budget"])
        if kind == "campaign":
            obj["objective"] = str(params.get("objective", "OUTCOME_TRAFFIC"))
            if "daily_budget" in params:
                obj["daily_budget"] = str(params["daily_budget"])
        self.objs[nid] = obj
        self.kind[nid] = kind
        return nid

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
            return {"copied_adset_id": nid}
        if path not in self.objs:
            raise GraphError(100, "объект {} не найден".format(path))
        obj = self.objs[path]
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
