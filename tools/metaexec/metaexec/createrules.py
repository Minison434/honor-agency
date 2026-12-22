"""Правила создания и копирования групп (create_adset, copy_adset).

Чистые функции: без сети, без журнала. Любое нарушение = Refusal, запись не делается.
Нормализация прочитанного и сравнение с планом — только то, что перечислено здесь.
"""

import copy
import hashlib
import json
import re

from metaexec.errors import Refusal

PUBLISHER_PLATFORMS = ("facebook", "instagram", "messenger", "threads")
TARGETING_KEYS = frozenset({
    "geo_locations", "excluded_geo_locations", "age_min", "age_max", "genders",
    "publisher_platforms", "facebook_positions", "instagram_positions",
    "messenger_positions", "threads_positions", "device_platforms", "locales",
    "targeting_automation", "flexible_spec", "interests", "behaviors", "custom_audiences",
    "excluded_custom_audiences", "exclusions", "brand_safety_content_filter_levels",
    "user_os", "user_device", "wireless_carrier", "targeting_relaxation_types",
})
GEO_KEYS = frozenset({"countries", "cities", "regions", "zips", "location_types"})
GEO_ITEM_LISTS = ("cities", "regions", "zips")
INTEREST_KEYS = ("interests", "behaviors")
PROMO_KEYS = frozenset({"pixel_id", "custom_event_type", "page_id", "smart_pse_enabled"})
BILLING_EVENTS = ("IMPRESSIONS", "THRUPLAY", "LINK_CLICKS")
BID_STRATEGIES = ("LOWEST_COST_WITHOUT_CAP", "LOWEST_COST_WITH_BID_CAP", "COST_CAP")
GOAL_TABLE = {
    "OUTCOME_AWARENESS": ("REACH", "IMPRESSIONS", "AD_RECALL_LIFT", "THRUPLAY"),
    "OUTCOME_TRAFFIC": ("LINK_CLICKS", "LANDING_PAGE_VIEWS", "IMPRESSIONS", "REACH",
                        "VISIT_INSTAGRAM_PROFILE", "PROFILE_VISIT", "CONVERSATIONS"),
    "OUTCOME_ENGAGEMENT": ("CONVERSATIONS", "THRUPLAY", "POST_ENGAGEMENT", "PAGE_LIKES",
                           "LINK_CLICKS", "IMPRESSIONS", "REACH", "LANDING_PAGE_VIEWS",
                           "OFFSITE_CONVERSIONS", "EVENT_RESPONSES"),
    "OUTCOME_LEADS": ("LEAD_GENERATION", "QUALITY_LEAD", "OFFSITE_CONVERSIONS",
                      "CONVERSATIONS", "LINK_CLICKS", "LANDING_PAGE_VIEWS", "QUALITY_CALL",
                      "REACH", "IMPRESSIONS"),
    "OUTCOME_SALES": ("OFFSITE_CONVERSIONS", "VALUE", "CONVERSATIONS", "LINK_CLICKS",
                      "LANDING_PAGE_VIEWS", "IMPRESSIONS", "REACH"),
}
EU_COUNTRIES = frozenset({
    "AT", "BE", "BG", "HR", "CY", "CZ", "DK", "EE", "FI", "FR", "DE", "GR", "HU", "IE",
    "IT", "LV", "LT", "LU", "MT", "NL", "PL", "PT", "RO", "SK", "SI", "ES", "SE"})
DSA_TERRITORIES = EU_COUNTRIES | frozenset({"AX", "GF", "GP", "MQ", "YT", "RE", "MF"})
PLAN_FIELDS = ("name", "campaign_id", "targeting", "daily_budget", "promoted_object",
               "optimization_goal", "billing_event", "bid_strategy", "bid_amount",
               "destination_type", "attribution_spec", "dsa_beneficiary", "dsa_payor")
# поля, которые сравниваем после создания (name и campaign_id тоже)
WATCHED = PLAN_FIELDS
# поля снимка эталона в хэш плана (имя эталона в хэш не входит)
SNAP_KEYS = tuple(k for k in PLAN_FIELDS if k != "name") + ("lifetime_budget",)
# списки, где порядок не важен
ORDER_FREE = frozenset({"publisher_platforms", "facebook_positions", "instagram_positions",
                        "messenger_positions", "threads_positions", "device_platforms",
                        "countries", "locales", "genders"})
_INT = re.compile(r"[0-9]{1,30}")


def _fail(where, text):
    raise Refusal("{}: {}".format(where, text))


def present(value):
    return value not in (None, "", [], {})


def to_int(value):
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and _INT.fullmatch(value):
        return int(value)
    return None


def _is_zero(value):
    return not isinstance(value, bool) and to_int(value) == 0


def normalize_read(obj):
    """Безобидная нормализация прочитанного: строка↔целое для daily_budget, bid_amount, age.

    Возвращает копию; остальное не трогает.
    """
    out = copy.deepcopy(obj)
    for key in ("daily_budget", "bid_amount"):
        if key in out and to_int(out[key]) is not None:
            out[key] = to_int(out[key])
    tg = out.get("targeting")
    if isinstance(tg, dict):
        for key in ("age_min", "age_max"):
            if key in tg and to_int(tg[key]) is not None:
                tg[key] = to_int(tg[key])
    return out


def dsa_needed(targeting):
    return bool(geo_countries(targeting) & DSA_TERRITORIES)


def geo_countries(targeting):
    geo = targeting.get("geo_locations") if isinstance(targeting, dict) else None
    out = set()
    if not isinstance(geo, dict):
        return out
    for c in geo.get("countries") or []:
        out.add(c)
    for key in GEO_ITEM_LISTS:
        for item in geo.get(key) or []:
            if isinstance(item, dict) and item.get("country"):
                out.add(item["country"])
    return out


def _check_geo(geo, rules, where):
    if not isinstance(geo, dict):
        _fail(where, "нет geo_locations")
    extra = set(geo) - GEO_KEYS
    if extra:
        _fail(where, "гео: лишние ключи {}".format(", ".join(sorted(extra))))
    countries = geo.get("countries", [])
    if not isinstance(countries, list):
        _fail(where, "гео: countries — список")
    lists = {}
    for key in GEO_ITEM_LISTS:
        val = geo.get(key, [])
        if not isinstance(val, list):
            _fail(where, "гео: {} — список".format(key))
        lists[key] = val
    if not countries and not any(lists.values()):
        _fail(where, "гео: нет страны, города, региона или zip")
    for c in countries:
        if c not in rules["countries"]:
            _fail(where, "страна {} не в countries правила".format(c))
    for key in GEO_ITEM_LISTS:
        for item in lists[key]:
            if not isinstance(item, dict) or item.get("country") not in rules["countries"]:
                _fail(where, "гео {}: страна не в countries правила".format(key))


def _collect_named(items, out, where, key):
    if not isinstance(items, list):
        _fail(where, "{} — список".format(key))
    for item in items:
        if not isinstance(item, dict) or not isinstance(item.get("name"), str) or not item["name"]:
            _fail(where, "интерес в {} без name".format(key))
        out.append(item["name"])


def _walk_spec(node, out, where):
    if isinstance(node, list):
        for x in node:
            if isinstance(x, (list, dict)):
                _walk_spec(x, out, where)
            else:
                _fail(where, "flexible_spec: скалярный элемент в списке")
    elif isinstance(node, dict):
        if "name" in node or "id" in node:
            if not isinstance(node.get("name"), str) or not node["name"]:
                _fail(where, "интерес в flexible_spec без name")
            out.append(node["name"])
            return
        for v in node.values():
            if isinstance(v, (list, dict)):
                _walk_spec(v, out, where)


def interest_names(targeting):
    names = []
    for key in INTEREST_KEYS:
        if key in targeting:
            _collect_named(targeting[key], names, "targeting", key)
    if "flexible_spec" in targeting:
        _walk_spec(targeting["flexible_spec"], names, "targeting.flexible_spec")
    return names


def _check_budget(ad, max_budget, where):
    lt = ad.get("lifetime_budget")
    if present(lt) and to_int(lt) != 0:
        _fail(where, "lifetime_budget задан, нужен пусто или 0")
    db = to_int(ad.get("daily_budget"))
    if db is None or db <= 0:
        _fail(where, "daily_budget — целое больше 0")
    if max_budget is None:
        _fail(where, "нет max_adset_budget в config")
    if db > max_budget:
        _fail(where, "daily_budget {} выше max_adset_budget {}".format(db, max_budget))


def _check_promoted(po, rules, where):
    if po is None:
        po = {}
    if not isinstance(po, dict):
        _fail(where, "promoted_object — объект")
    extra = set(po) - PROMO_KEYS
    if extra:
        _fail(where, "promoted_object: лишние ключи {}".format(", ".join(sorted(extra))))
    pid = po.get("pixel_id")
    event = po.get("custom_event_type")
    if present(pid):
        if str(pid) not in rules["pixel_ids"]:
            _fail(where, "пиксель {} не в pixel_ids правила".format(pid))
        if not present(event) or event not in rules["events"]:
            _fail(where, "custom_event_type не в events правила")
    else:
        if present(event):
            _fail(where, "custom_event_type без pixel_id")
        if rules["require_pixel"]:
            _fail(where, "нет pixel_id, а require_pixel = true")


def check_adset(ad, rules, banned, max_budget, where):
    """Правила эталона/источника и прочитанной группы. ad — уже normalize_read."""
    if rules is None:
        _fail(where, "нет create_rules в config")
    tg = ad.get("targeting")
    if not isinstance(tg, dict):
        _fail(where, "нет targeting")
    auto = tg.get("targeting_automation")
    if not (isinstance(auto, dict) and set(auto) == {"advantage_audience"}
            and _is_zero(auto["advantage_audience"])):
        _fail(where, "targeting_automation должен быть ровно {advantage_audience: 0}")
    extra = set(tg) - TARGETING_KEYS
    if extra:
        _fail(where, "targeting: лишние ключи {}".format(", ".join(sorted(extra))))
    pubs = tg.get("publisher_platforms")
    if not isinstance(pubs, list) or not pubs or any(p not in PUBLISHER_PLATFORMS for p in pubs):
        _fail(where, "publisher_platforms — непустой список из facebook/instagram/messenger/threads")
    a_min, a_max = tg.get("age_min"), tg.get("age_max")
    if not (isinstance(a_min, int) and not isinstance(a_min, bool)
            and isinstance(a_max, int) and not isinstance(a_max, bool)):
        _fail(where, "age_min и age_max должны быть целыми")
    if a_min < rules["age_min"] or a_max > rules["age_max"]:
        _fail(where, "возраст {}-{} вне правила {}-{}".format(
            a_min, a_max, rules["age_min"], rules["age_max"]))
    if "targeting_relaxation_types" in tg:
        relax = tg["targeting_relaxation_types"]
        if not isinstance(relax, dict) or not all(_is_zero(v) for v in relax.values()):
            _fail(where, "targeting_relaxation_types — объект, каждое значение 0")
    _check_geo(tg.get("geo_locations"), rules, where)
    for name in interest_names(tg):
        for b in banned:
            if str(b).casefold() in name.casefold():
                _fail(where, "интерес «{}» содержит запрещённое «{}»".format(name, b))
    _check_budget(ad, max_budget, where)
    _check_promoted(ad.get("promoted_object"), rules, where)
    if ad.get("billing_event") not in BILLING_EVENTS:
        _fail(where, "billing_event не из IMPRESSIONS/THRUPLAY/LINK_CLICKS")
    bid = ad.get("bid_strategy")
    if present(bid) and bid not in BID_STRATEGIES:
        _fail(where, "bid_strategy {} не разрешена".format(bid))


def check_dsa(ad, where):
    if dsa_needed(ad.get("targeting") or {}):
        for key in ("dsa_beneficiary", "dsa_payor"):
            if not present(ad.get(key)):
                _fail(where, "гео в ЕС, у эталона нет dsa_beneficiary/dsa_payor")


def check_campaign(camp, etalon_objective, goal, where):
    """Целевая кампания: без бюджета на уровне кампании, та же цель, что у эталона."""
    if present(camp.get("daily_budget")) or present(camp.get("lifetime_budget")):
        _fail(where, "целевая кампания с бюджетом на уровне кампании (CBO) — отказ")
    objective = camp.get("objective")
    if objective != etalon_objective:
        _fail(where, "objective кампании {} не равен objective эталона {}".format(
            objective, etalon_objective))
    allowed = GOAL_TABLE.get(objective)
    if allowed is None or goal not in allowed:
        _fail(where, "optimization_goal {} не допускается для {}".format(goal, objective))


def problem(fn, *args):
    """Текст нарушения или None: для проверки прочитанного после создания."""
    try:
        fn(*args)
    except Refusal as err:
        return str(err)
    return None


def build_plan(ad, name, campaign_id):
    """Ожидаемые поля новой группы из нормализованного эталона/источника."""
    plan = {"name": name, "campaign_id": str(campaign_id)}
    for key in PLAN_FIELDS:
        if key in ("name", "campaign_id"):
            continue
        val = ad.get(key)
        if not present(val):
            continue
        plan[key] = copy.deepcopy(val)
    if "daily_budget" in plan:
        plan["daily_budget"] = to_int(plan["daily_budget"])
    if "bid_amount" in plan:
        if to_int(plan["bid_amount"]) == 0:
            del plan["bid_amount"]
        else:
            plan["bid_amount"] = to_int(plan["bid_amount"]) or plan["bid_amount"]
    return plan


def snapshot(ext, etalon_camp):
    out = {k: copy.deepcopy(ext.get(k)) for k in SNAP_KEYS}
    out["etalon_objective"] = etalon_camp.get("objective")
    return out


def campaign_snapshot(camp):
    return {"objective": camp.get("objective"), "daily_budget": camp.get("daily_budget"),
            "lifetime_budget": camp.get("lifetime_budget")}


def _norm(key, v):
    if v is None:
        return None
    if isinstance(v, dict):
        return {str(k): _norm(k, x) for k, x in v.items() if present(x)}
    if isinstance(v, list):
        if v and all(isinstance(x, dict) and "id" in x for x in v):
            return sorted(str(x["id"]) for x in v)
        items = [_norm(key, x) for x in v]
        if key in ORDER_FREE:
            return sorted(json.dumps(x, sort_keys=True) for x in items)
        return items
    return str(v)


def _pair(key, want, have):
    """Приведение пары к сравнимому виду: только перечисленные безобидные отличия."""
    if key == "targeting":
        want = dict(want or {})
        have = copy.deepcopy(have or {})
        wg, hg = want.get("geo_locations"), have.get("geo_locations")
        if (isinstance(wg, dict) and isinstance(hg, dict) and "location_types" not in wg
                and hg.get("location_types") == ["home", "recent"]):
            del hg["location_types"]
    elif key == "promoted_object":
        want = dict(want or {})
        have = copy.deepcopy(have or {})
        if ("smart_pse_enabled" not in want
                and str(have.get("smart_pse_enabled")).lower() == "false"):
            del have["smart_pse_enabled"]
    elif key == "bid_strategy":
        if want is None and have == "LOWEST_COST_WITHOUT_CAP":
            have = None
    elif key == "bid_amount":
        if to_int(want) == 0 or want in (None, ""):
            want = None
        if to_int(have) == 0 or have in (None, ""):
            have = None
    return want, have


def diff_plan(plan, got):
    """Список расхождений «поле: ожидали …, получили …». Пустой список = совпало."""
    out = []
    for key in WATCHED:
        want, have = _pair(key, plan.get(key), got.get(key))
        if _norm(key, want) != _norm(key, have):
            out.append("{}: ожидали {}, получили {}".format(
                key, json.dumps(want, ensure_ascii=False, sort_keys=True, default=str),
                json.dumps(have, ensure_ascii=False, sort_keys=True, default=str)))
    return out


def plan_hash(items):
    raw = json.dumps(items, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _names(items):
    return ", ".join(x["name"] for x in items if isinstance(x, dict) and x.get("name"))


def _all_names(node, out):
    """Все name из вложенных dict/list (для exclusions)."""
    if isinstance(node, dict):
        if isinstance(node.get("name"), str) and node["name"]:
            out.append(node["name"])
        for v in node.values():
            if isinstance(v, (list, dict)):
                _all_names(v, out)
    elif isinstance(node, list):
        for x in node:
            if isinstance(x, (list, dict)):
                _all_names(x, out)


def _js(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)


def describe(plan):
    """Строки для dry-run: что именно будет создано."""
    tg = plan.get("targeting") or {}
    geo = tg.get("geo_locations") or {}
    promo = plan.get("promoted_object") or {}
    lines = ["имя: {}".format(plan.get("name")),
             "кампания: {}".format(plan.get("campaign_id")),
             "бюджет в день: {}".format(plan.get("daily_budget"))]
    parts = []
    for key in ("countries", "cities", "regions", "zips"):
        if geo.get(key):
            parts.append("{} {}".format(key, _js(geo[key])))
    lines.append("гео: " + ("; ".join(parts) if parts else "—"))
    if tg.get("excluded_geo_locations"):
        lines.append("исключённая гео: {}".format(_js(tg["excluded_geo_locations"])))
    lines.append("возраст: {}-{}".format(tg.get("age_min"), tg.get("age_max")))
    lines.append("пол: {}".format(tg.get("genders") or "все"))
    lines.append("интересы: {}".format(", ".join(interest_names(tg)) or "—"))
    excl = []
    _all_names(tg.get("exclusions") or [], excl)
    lines.append("исключения: {}".format(", ".join(excl) or "—"))
    if tg.get("excluded_custom_audiences"):
        lines.append("исключённые аудитории: {}".format(_js(tg["excluded_custom_audiences"])))
    lines.append("аудитории: {}".format(
        ", ".join(str(x.get("id", x)) for x in tg.get("custom_audiences") or []) or "—"))
    lines.append("площадки: {}".format(", ".join(tg.get("publisher_platforms") or []) or "—"))
    pos = ["{} {}".format(k, _js(tg[k])) for k in sorted(tg) if k.endswith("_positions")]
    lines.append("позиции: " + ("; ".join(pos) if pos else "—"))
    lines.append("locales: {}".format(_js(tg["locales"]) if tg.get("locales") else "—"))
    lines.append("device_platforms: {}".format(
        _js(tg["device_platforms"]) if tg.get("device_platforms") else "—"))
    lines.append("пиксель: {}; событие: {}".format(
        promo.get("pixel_id", "—"), promo.get("custom_event_type", "—")))
    lines.append("цель: {}".format(plan.get("optimization_goal", "—")))
    lines.append("billing: {}; bid: {} {}".format(
        plan.get("billing_event", "—"), plan.get("bid_strategy", "—"),
        plan.get("bid_amount", "")).rstrip())
    lines.append("dsa: beneficiary {}, payor {}".format(
        plan.get("dsa_beneficiary", "—"), plan.get("dsa_payor", "—")))
    lines.append("targeting целиком: " + _js(tg))
    return lines
