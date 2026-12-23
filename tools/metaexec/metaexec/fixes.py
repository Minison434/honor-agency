"""Сужающие исправления targeting группы: чистые функции, без сети.

Каждое действие меняет одну часть targeting и только сужает аудиторию.
Любое нарушение = Refusal с русским текстом.
"""

import copy
import json

from metaexec import createrules as CR
from metaexec import preflight as PF
from metaexec.errors import Refusal

TARGETING_FIXES = ("targeting_age", "placements_exclude", "audience_expansion_off", "geo_exclude")
FIX_TYPES = TARGETING_FIXES + ("enhancements_off",)
ACTION_FIELDS = {"type", "object", "object_id", "from", "to"}

PLACEMENT_PLATFORMS = ("facebook", "instagram", "threads", "messenger", "audience_network",
                       "whatsapp")
AUTO_FIVE = ("facebook", "instagram", "threads", "messenger", "audience_network")
AE_KEYS = ("advantage_audience", "lookalike", "custom_audience", "targeting_optimization")
AE_TO = {"advantage_audience": 0, "lookalike": 0, "custom_audience": 0,
         "targeting_optimization": "none"}
AE_FROM = {"advantage_audience": 1, "lookalike": 1, "custom_audience": 1,
           "targeting_optimization": "expansion_all"}
NO_LOOKALIKE_OFF_GOALS = ("OFFSITE_CONVERSIONS", "VALUE", "APP_INSTALLS",
                          "APP_INSTALLS_AND_OFFSITE_CONVERSIONS")
GEO_TARGET_KEYS = ("countries", "cities", "regions", "zips", "custom_locations",
                   "country_groups", "geo_markets", "places", "electoral_districts")
GEO_SUBSET_HINT = ("исключение внутри страны не поддерживается, сделать вручную в Ads Manager")
ADV_REQUIRED_TYPES = ("targeting_age", "placements_exclude", "geo_exclude")
ADV_MISSING_MSG = ("в targeting нет advantage_audience (Meta может считать его включённым): "
                   "сначала audience_expansion_off с \"advantage_audience\": null -> 0")
EXTRA_TOP_KEYS = frozenset(set(CR.TARGETING_KEYS) | set(PF.TARGETING_KEYS) | {
    "age_range", "whatsapp_positions", "audience_network_positions", "targeting_optimization"})
GEO_KNOWN_KEYS = frozenset(GEO_TARGET_KEYS) | {"location_types"}
AUTO_KNOWN_KEYS = frozenset({"advantage_audience", "individual_setting"})
RELAX_KNOWN_KEYS = frozenset({"lookalike", "custom_audience"})


def canon(x):
    return json.dumps(x, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def norm(x):
    """Нормализация для сравнения targeting: bool как есть, int -> строка, списки по canon."""
    if isinstance(x, bool):
        return x
    if isinstance(x, int):
        return str(x)
    if isinstance(x, dict):
        return {k: norm(v) for k, v in x.items()}
    if isinstance(x, list):
        return sorted((norm(v) for v in x), key=canon)
    return x


def same(a, b):
    """Сравнение targeting: порядок списков и int/str для чисел не важны. Единственное решение о совпадении."""
    return canon(norm(a)) == canon(norm(b))


def diff(a, b):
    """Строки «путь: было X, стало Y» только для показа человеку. Решений по ним не принимаем."""
    out = []
    _diff(a, b, "", out)
    return out


def _diff(a, b, path, out):
    if isinstance(a, dict) and isinstance(b, dict):
        for key in sorted(set(a) | set(b), key=str):
            p = "{}.{}".format(path, key) if path else str(key)
            if key not in a:
                out.append("{}: было нет, стало {}".format(p, canon(b[key])))
            elif key not in b:
                out.append("{}: было {}, стало нет".format(p, canon(a[key])))
            else:
                _diff(a[key], b[key], p, out)
        return
    if not same(a, b):
        out.append("{}: было {}, стало {}".format(path or "targeting", canon(a), canon(b)))


def unknown_fields(targeting):
    """Пути ключей targeting, которых нет в известных нам списках (сохраняются как есть)."""
    if not isinstance(targeting, dict):
        return []
    found = [k for k in targeting if k not in EXTRA_TOP_KEYS]
    nested = (("geo_locations", GEO_KNOWN_KEYS), ("targeting_automation", AUTO_KNOWN_KEYS),
              ("targeting_relaxation_types", RELAX_KNOWN_KEYS))
    for name, known in nested:
        sub = targeting.get(name)
        if isinstance(sub, dict):
            found += ["{}.{}".format(name, k) for k in sub if k not in known]
    return sorted(found)


def _is_int(value):
    return isinstance(value, int) and not isinstance(value, bool)


def _is_str(value):
    return isinstance(value, str)


def _check_fields(act, where):
    if set(act) != ACTION_FIELDS:
        raise Refusal("{}: ключи действия {} ровно: {}".format(
            where, act.get("type"), ", ".join(sorted(ACTION_FIELDS))))


def _uniq(values):
    return len(set(canon(v) for v in values)) == len(values)


def check_schema(act, where):
    """Офлайн-проверка from/to и object. Любое нарушение = Refusal."""
    typ = act.get("type")
    if typ == "enhancements_off":
        _check_fields(act, where)
        if act.get("object") != "ad":
            raise Refusal("{}: enhancements_off — только object ad".format(where))
        frm, to = act.get("from"), act.get("to")
        if not isinstance(frm, list) or not frm or not all(
                _is_str(x) and x.strip() for x in frm):
            raise Refusal("{}: from — непустой список названий улучшений".format(where))
        if to != []:
            raise Refusal("{}: to — пустой список".format(where))
        return
    if typ not in TARGETING_FIXES:
        raise Refusal("{}: не исправление targeting".format(where))
    _check_fields(act, where)
    if act.get("object") != "adset":
        raise Refusal("{}: для {} нужен object adset".format(where, typ))
    frm, to = act["from"], act["to"]
    if typ == "targeting_age":
        _schema_age(frm, to, where)
    elif typ == "placements_exclude":
        _schema_placements(frm, to, where)
    elif typ == "audience_expansion_off":
        _schema_expansion(frm, to, where)
    else:
        _schema_geo(frm, to, where)


def _schema_age(frm, to, where):
    for name, val in (("from", frm), ("to", to)):
        if not isinstance(val, dict) or set(val) != {"age_min", "age_max"}:
            raise Refusal("{}: {} — объект с ключами age_min и age_max".format(where, name))
        if not (_is_int(val["age_min"]) and _is_int(val["age_max"])):
            raise Refusal("{}: {} — возраст целым числом".format(where, name))
        if not (13 <= val["age_min"] <= val["age_max"] <= 65):
            raise Refusal("{}: {} — нужно 13 <= min <= max <= 65".format(where, name))
    if to == frm:
        raise Refusal("{}: нечего менять, to равно from".format(where))
    if to["age_min"] < frm["age_min"] or to["age_max"] > frm["age_max"]:
        raise Refusal("{}: расширять нельзя, только сужать возраст".format(where))


def _schema_placements(frm, to, where):
    if frm is not None:
        if not isinstance(frm, list) or not _uniq(frm) or not all(
                x in PLACEMENT_PLATFORMS for x in frm):
            raise Refusal("{}: from — null или список допустимых площадок без повторов".format(where))
    if not isinstance(to, list) or not to or not _uniq(to) or not all(
            _is_str(x) and x in PLACEMENT_PLATFORMS for x in to):
        raise Refusal("{}: to — непустой список допустимых площадок без повторов".format(where))
    if set(to) == {"audience_network"}:
        raise Refusal("{}: нельзя оставить только audience_network".format(where))
    if "threads" in to and "instagram" not in to:
        raise Refusal("{}: threads в to без instagram не допускается".format(where))
    if frm is not None:
        if not set(to) <= set(frm):
            raise Refusal("{}: расширять нельзя, to должен быть из from".format(where))
        if set(to) == set(frm):
            raise Refusal("{}: нечего менять, to равно from".format(where))
    else:
        if "whatsapp" in to:
            raise Refusal("{}: whatsapp при автоплейсменте не добавляется: не подтверждено, что он входит в автоматические".format(where))
        if set(AUTO_FIVE) <= set(to):
            raise Refusal("{}: нельзя оставить все пять площадок, это не сужение".format(where))


def _schema_expansion(frm, to, where):
    for name, val in (("from", frm), ("to", to)):
        if not isinstance(val, dict) or not val or not set(val) <= set(AE_KEYS):
            raise Refusal("{}: {} — объект из ключей {}".format(where, name, ", ".join(AE_KEYS)))
    if set(frm) != set(to):
        raise Refusal("{}: from и to — одинаковый набор ключей".format(where))
    for key in to:
        if not _same_scalar(to[key], AE_TO[key]):
            raise Refusal("{}: {} в to должно быть {!r}; включать нельзя".format(
                where, key, AE_TO[key]))
        if key == "advantage_audience" and frm[key] is None:
            continue  # ключа нет в живом: автоматизация не задана
        if not _same_scalar(frm[key], AE_FROM[key]):
            raise Refusal("{}: {} в from должно быть {!r}; включать нельзя".format(
                where, key, AE_FROM[key]))


def _same_scalar(value, want):
    return canon(value) == canon(want)


def _schema_geo(frm, to, where):
    for name, val in (("from", frm), ("to", to)):
        if not isinstance(val, dict) or set(val) != {"countries", "cities"}:
            raise Refusal("{}: {} — ровно ключи countries и cities; {}".format(
                where, name, GEO_SUBSET_HINT))
        for key in ("countries", "cities"):
            lst = val[key]
            if not isinstance(lst, list) or not _uniq(lst) or not all(
                    _is_str(x) and x.strip() for x in lst):
                raise Refusal("{}: {}.{} — список строк без повторов".format(where, name, key))
    if not set(to["countries"]) <= set(frm["countries"]) or not set(to["cities"]) <= set(
            frm["cities"]):
        raise Refusal("{}: добавлять нельзя, только убирать гео-цели".format(where))
    if set(to["countries"]) == set(frm["countries"]) and set(to["cities"]) == set(frm["cities"]):
        raise Refusal("{}: нечего менять, to равно from".format(where))


def _live_geo(targeting):
    geo = targeting.get("geo_locations")
    if not isinstance(geo, dict):
        raise Refusal("geo_locations в живом targeting не найден")
    countries = geo.get("countries") or []
    cities = geo.get("cities") or []
    if not isinstance(countries, list) or not isinstance(cities, list):
        raise Refusal("geo_locations: countries и cities должны быть списками")
    for c in cities:
        if not isinstance(c, dict) or "key" not in c:
            raise Refusal("geo_locations.cities: у города нет key")
    return geo, countries, [str(c["key"]) for c in cities]


def _check_live(targeting):
    if not isinstance(targeting, dict) or not targeting:
        raise Refusal("targeting группы пуст или не объект: править нельзя")


def build(act, targeting, optimization_goal, where):
    """Новый targeting: копия живого, изменена одна часть. Любое нарушение = Refusal."""
    typ = act.get("type")
    check_schema(act, where)
    if typ not in TARGETING_FIXES:
        raise Refusal("{}: инструмент в Meta не пишет: используйте manual plan".format(typ))
    _check_live(targeting)
    if typ in ADV_REQUIRED_TYPES and "advantage_audience" not in _automation(targeting, where):
        raise Refusal("{}: {}".format(where, ADV_MISSING_MSG))
    if typ == "targeting_age":
        return _build_age(act, targeting, where)
    if typ == "placements_exclude":
        return _build_placements(act, targeting, where)
    if typ == "audience_expansion_off":
        return _build_expansion(act, targeting, optimization_goal, where)
    return _build_geo(act, targeting, where)


def _automation(targeting, where):
    auto = targeting.get("targeting_automation")
    if auto is None:
        return {}
    if not isinstance(auto, dict):
        raise Refusal("{}: targeting_automation не объект".format(where))
    return auto


def _build_age(act, targeting, where):
    frm, to = act["from"], act["to"]
    auto = _automation(targeting, where)
    if auto.get("advantage_audience") == 1:
        raise Refusal("{}: сначала audience_expansion_off (advantage_audience включён)".format(
            where))
    if "age_range" in targeting:
        raise Refusal("{}: в targeting есть age_range (подсказка возраста от advantage audience), "
                      "инструмент его не убирает. Задайте возраст вручную в Ads Manager (группа → "
                      "Аудитория → Возраст), затем снова preflight и новое предложение с from из "
                      "живого значения".format(where))
    ind = auto.get("individual_setting")
    if ind is not None:
        if not isinstance(ind, dict):
            raise Refusal("{}: individual_setting не объект".format(where))
        if "age" in ind and (not _is_int(ind["age"]) or ind["age"] != 0):
            raise Refusal("{}: individual_setting.age не 0, менять возраст нельзя".format(where))
    live = {"age_min": targeting.get("age_min"), "age_max": targeting.get("age_max")}
    if canon(live) != canon(frm):
        raise Refusal("{}: возраст в Meta {}, не from {}".format(where, canon(live), canon(frm)))
    new = copy.deepcopy(targeting)
    new["age_min"] = to["age_min"]
    new["age_max"] = to["age_max"]
    return new


def _build_placements(act, targeting, where):
    frm, to = act["from"], act["to"]
    if frm is None:
        if "publisher_platforms" in targeting:
            raise Refusal("{}: from null, а в Meta уже есть publisher_platforms".format(where))
    elif canon(targeting.get("publisher_platforms")) != canon(frm):
        raise Refusal("{}: площадки в Meta {}, не from {}".format(
            where, canon(targeting.get("publisher_platforms")), canon(frm)))
    new = copy.deepcopy(targeting)
    new["publisher_platforms"] = list(to)
    for p in PLACEMENT_PLATFORMS:
        if p not in to:
            new.pop(p + "_positions", None)
    return new


def _build_expansion(act, targeting, optimization_goal, where):
    frm, to = act["from"], act["to"]
    if "lookalike" in to and optimization_goal in NO_LOOKALIKE_OFF_GOALS:
        raise Refusal("{}: lookalike не отключается при цели {} (Meta не даёт)".format(
            where, optimization_goal))
    if "advantage_audience" not in _automation(targeting, where) and \
            "advantage_audience" not in frm:
        raise Refusal("{}: в targeting нет advantage_audience: добавьте \"advantage_audience\": null "
                      "в from и 0 в to".format(where))
    new = copy.deepcopy(targeting)
    for key in AE_KEYS:
        if key not in to:
            continue
        if key == "advantage_audience":
            auto = _automation(targeting, where)
            live = auto.get("advantage_audience")
            if canon(live) != canon(frm[key]):
                raise Refusal("{}: advantage_audience в Meta {}, не from {}".format(
                    where, canon(live), canon(frm[key])))
            new_auto = copy.deepcopy(auto)
            new_auto["advantage_audience"] = to[key]
            new["targeting_automation"] = new_auto
        elif key in ("lookalike", "custom_audience"):
            rel = targeting.get("targeting_relaxation_types")
            if rel is not None and not isinstance(rel, dict):
                raise Refusal("{}: targeting_relaxation_types не объект".format(where))
            rel = rel or {}
            live = rel.get(key)
            if canon(live) != canon(frm[key]):
                raise Refusal("{}: {} в Meta {}, не from {}".format(
                    where, key, canon(live), canon(frm[key])))
            new_rel = copy.deepcopy(new.get("targeting_relaxation_types") or {})
            new_rel[key] = to[key]
            new["targeting_relaxation_types"] = new_rel
        else:
            live = targeting.get("targeting_optimization")
            if canon(live) != canon(frm[key]):
                raise Refusal("{}: targeting_optimization в Meta {}, не from {}".format(
                    where, canon(live), canon(frm[key])))
            new["targeting_optimization"] = to[key]
    return new


def _build_geo(act, targeting, where):
    frm, to = act["from"], act["to"]
    geo, countries, cities = _live_geo(targeting)
    if set(countries) != set(frm["countries"]) or set(cities) != set(frm["cities"]):
        raise Refusal("{}: гео в Meta не совпало с from".format(where))
    rm_countries = set(frm["countries"]) - set(to["countries"])
    rm_cities = set(frm["cities"]) - set(to["cities"])
    new = copy.deepcopy(targeting)
    new_geo = new["geo_locations"]
    kept_c = [x for x in geo.get("countries") or [] if x not in rm_countries]
    kept_ci = [c for c in geo.get("cities") or [] if str(c["key"]) not in rm_cities]
    for key, kept in (("countries", kept_c), ("cities", kept_ci)):
        if kept:
            new_geo[key] = kept
        else:
            new_geo.pop(key, None)
    if not any(new_geo.get(k) for k in GEO_TARGET_KEYS):
        raise Refusal("{}: последнюю гео-цель убрать нельзя".format(where))
    return new
