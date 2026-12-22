"""Конфиг metaexec: строгая проверка, без догадок."""

import json
import os
import re

from metaexec.errors import Refusal

TOP_KEYS = {"api_version", "live", "allow_budget", "daily_limit",
            "daily_create_limit", "data_dir", "approvers", "clients"}
# Необязательные ключи верхнего уровня: ID компании и Тимлида в Paperclip для приёмки.
# Без них приёмка через Paperclip отказывает (approval.py).
OPTIONAL_TOP_KEYS = {"paperclip_company_id", "paperclip_teamlead_id"}
CLIENT_KEYS = {"account", "mode", "protected", "etalon_create_adsets", "etalon_copy_adsets",
               "budget_caps", "preflight"}
CLIENT_OPTIONAL_KEYS = {"max_adset_budget", "create_rules"}
RULE_KEYS = {"age_min", "age_max", "countries", "pixel_ids", "events", "require_pixel",
             "banned_interests"}
PROTECTED_KEYS = {"name", "id"}
PREFLIGHT_KEYS = {"domain", "path", "utm", "banned_interests", "event",
                  "pixel_id", "age_min", "age_max", "genders", "countries"}
MODES = ("full", "watch_only")

_API_VERSION_RE = re.compile(r"v[0-9]+\.[0-9]+")
_ACCOUNT_RE = re.compile(r"act_[0-9]+")
_DIGITS_RE = re.compile(r"[0-9]+")
_COUNTRY_RE = re.compile(r"[A-Z]{2}")
_UUID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")


def _is_int(value):
    return isinstance(value, int) and not isinstance(value, bool)


def _is_str(value):
    return isinstance(value, str)


def _no_dup_pairs(pairs):
    out = {}
    for key, val in pairs:
        if key in out:
            raise Refusal("конфиг: повторяющийся ключ «{}»".format(key))
        out[key] = val
    return out


def _check_keys(obj, allowed, where):
    if not isinstance(obj, dict):
        raise Refusal("{}: ожидался объект".format(where))
    extra = set(obj) - allowed
    if extra:
        raise Refusal("{}: лишние ключи: {}".format(where, ", ".join(sorted(extra))))
    missing = allowed - set(obj)
    if missing:
        raise Refusal("{}: отсутствуют ключи: {}".format(where, ", ".join(sorted(missing))))


def _str_list(value, where):
    if not isinstance(value, list) or not all(_is_str(x) for x in value):
        raise Refusal("{}: ожидался список строк".format(where))
    return value


def validate_preflight(d):
    """Проверяет блок preflight клиента. Все ключи необязательны, лишние = отказ."""
    if not isinstance(d, dict):
        raise Refusal("preflight: ожидался объект")
    extra = set(d) - PREFLIGHT_KEYS
    if extra:
        raise Refusal("preflight: лишние ключи: {}".format(", ".join(sorted(extra))))
    for key in ("domain", "path", "event"):
        if key in d and not _is_str(d[key]):
            raise Refusal("preflight.{}: ожидалась строка".format(key))
    for key in ("utm", "banned_interests"):
        if key in d:
            _str_list(d[key], "preflight." + key)
    if "pixel_id" in d:
        pid = d["pixel_id"]
        if not _is_str(pid) or (pid != "" and not _DIGITS_RE.fullmatch(pid)):
            raise Refusal("preflight.pixel_id: строка цифр или пустая строка")
    for key in ("age_min", "age_max"):
        if key in d and not _is_int(d[key]):
            raise Refusal("preflight.{}: ожидалось целое число".format(key))
    if "genders" in d:
        g = d["genders"]
        if not isinstance(g, list) or not all(_is_int(x) and x in (1, 2) for x in g):
            raise Refusal("preflight.genders: список из чисел 1 или 2")
    if "countries" in d:
        c = d["countries"]
        if not isinstance(c, list) or not all(
                _is_str(x) and _COUNTRY_RE.fullmatch(x) for x in c):
            raise Refusal("preflight.countries: список кодов из двух заглавных букв")
    return d


def _validate_rules(rules, where):
    """create_rules: ровно эти ключи, типы строгие."""
    _check_keys(rules, RULE_KEYS, where + ": create_rules")
    for key in ("age_min", "age_max"):
        if not _is_int(rules[key]):
            raise Refusal("{}: create_rules.{} — целое число".format(where, key))
    cc = rules["countries"]
    if not isinstance(cc, list) or not cc or not all(
            _is_str(x) and _COUNTRY_RE.fullmatch(x) for x in cc):
        raise Refusal("{}: create_rules.countries — непустой список кодов из двух заглавных букв"
                      .format(where))
    pids = rules["pixel_ids"]
    if not isinstance(pids, list) or not all(_is_str(x) and _DIGITS_RE.fullmatch(x) for x in pids):
        raise Refusal("{}: create_rules.pixel_ids — список строк цифр".format(where))
    _str_list(rules["events"], where + ": create_rules.events")
    if not isinstance(rules["require_pixel"], bool):
        raise Refusal("{}: create_rules.require_pixel — true или false".format(where))
    _str_list(rules["banned_interests"], where + ": create_rules.banned_interests")


def _validate_client(key, c):
    where = "клиент «{}»".format(key)
    if not isinstance(c, dict):
        raise Refusal("{}: ожидался объект".format(where))
    extra = set(c) - CLIENT_KEYS - CLIENT_OPTIONAL_KEYS
    if extra:
        raise Refusal("{}: лишние ключи: {}".format(where, ", ".join(sorted(extra))))
    missing = CLIENT_KEYS - set(c)
    if missing:
        raise Refusal("{}: отсутствуют ключи: {}".format(where, ", ".join(sorted(missing))))
    if not _is_str(c["account"]) or not _ACCOUNT_RE.fullmatch(c["account"]):
        raise Refusal("{}: account должен быть вида act_<цифры>".format(where))
    if c["mode"] not in MODES:
        raise Refusal("{}: mode должен быть full или watch_only".format(where))
    if not isinstance(c["protected"], list):
        raise Refusal("{}: protected должен быть списком".format(where))
    for i, item in enumerate(c["protected"]):
        _check_keys(item, PROTECTED_KEYS, "{}: protected[{}]".format(where, i))
        if not _is_str(item["name"]) or not item["name"]:
            raise Refusal("{}: protected[{}].name — непустая строка".format(where, i))
        pid = item["id"]
        if not _is_str(pid) or (pid != "" and not _DIGITS_RE.fullmatch(pid)):
            raise Refusal("{}: protected[{}].id — строка цифр или пустая строка".format(where, i))
    for key in ("etalon_create_adsets", "etalon_copy_adsets"):
        if not isinstance(c[key], list):
            raise Refusal("{}: {} должен быть списком".format(where, key))
        for x in c[key]:
            if not _is_str(x) or not _DIGITS_RE.fullmatch(x):
                raise Refusal("{}: {} — строки цифр".format(where, key))
    if "max_adset_budget" in c:
        mb = c["max_adset_budget"]
        if not _is_int(mb) or mb <= 0:
            raise Refusal("{}: max_adset_budget — целое число больше 0".format(where))
    if "create_rules" in c:
        _validate_rules(c["create_rules"], where)
    if not isinstance(c["budget_caps"], dict):
        raise Refusal("{}: budget_caps должен быть объектом".format(where))
    for k, v in c["budget_caps"].items():
        if not _DIGITS_RE.fullmatch(k):
            raise Refusal("{}: budget_caps — ключ должен быть строкой цифр".format(where))
        if not _is_int(v) or v <= 0:
            raise Refusal("{}: budget_caps[{}] — целое число больше 0".format(where, k))
    validate_preflight(c["preflight"])


def load_config(path):
    """Читает config.json. Любая ошибка = Refusal. data_dir делается абсолютным."""
    try:
        with open(path, "r", encoding="utf-8") as f:
            text = f.read()
    except (OSError, UnicodeDecodeError):
        raise Refusal("конфиг: не удалось прочитать файл {}".format(path)) from None
    try:
        raw = json.loads(text, object_pairs_hook=_no_dup_pairs)
    except Refusal:
        raise
    except ValueError:
        raise Refusal("конфиг: битый JSON") from None
    if not isinstance(raw, dict):
        raise Refusal("конфиг: ожидался объект")
    extra = set(raw) - TOP_KEYS - OPTIONAL_TOP_KEYS
    if extra:
        raise Refusal("конфиг: лишние ключи: {}".format(", ".join(sorted(extra))))
    missing = TOP_KEYS - set(raw)
    if missing:
        raise Refusal("конфиг: отсутствуют ключи: {}".format(", ".join(sorted(missing))))
    for key in OPTIONAL_TOP_KEYS:
        if key in raw and (not _is_str(raw[key]) or not _UUID_RE.fullmatch(raw[key])):
            raise Refusal("конфиг: {}: строка вида UUID (xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx)"
                          .format(key))
    if not _is_str(raw["api_version"]) or not _API_VERSION_RE.fullmatch(raw["api_version"]):
        raise Refusal("конфиг: api_version должен быть вида vNN.N")
    for key in ("live", "allow_budget"):
        if not isinstance(raw[key], bool):
            raise Refusal("конфиг: {} должен быть true или false".format(key))
    for key in ("daily_limit", "daily_create_limit"):
        if not _is_int(raw[key]) or raw[key] < 0:
            raise Refusal("конфиг: {} — целое число не меньше 0".format(key))
    if not _is_str(raw["data_dir"]):
        raise Refusal("конфиг: data_dir должен быть строкой")
    appr = raw["approvers"]
    if not isinstance(appr, list) or not appr or not all(_is_str(x) and x for x in appr):
        raise Refusal("конфиг: approvers — непустой список непустых строк")
    clients = raw["clients"]
    if not isinstance(clients, dict) or not clients:
        raise Refusal("конфиг: clients — непустой объект")
    seen = {}
    for key, c in clients.items():
        if not _is_str(key) or not key:
            raise Refusal("конфиг: ключ клиента должен быть непустой строкой")
        _validate_client(key, c)
        digits = int(c["account"][len("act_"):])
        if digits in seen:
            raise Refusal("конфиг: кабинет {} указан у двух клиентов: «{}» и «{}»".format(
                c["account"], seen[digits], key))
        seen[digits] = key
    data_dir = raw["data_dir"]
    if not os.path.isabs(data_dir):
        data_dir = os.path.join(os.path.dirname(os.path.abspath(path)), data_dir)
    raw["data_dir"] = os.path.normpath(data_dir)
    return raw


def get_client(cfg, client_key):
    clients = cfg.get("clients", {})
    if client_key not in clients:
        raise Refusal("неизвестный клиент «{}»".format(client_key))
    return clients[client_key]


def require_writable(cfg, client_key, account):
    """Право на запись: клиент известен, кабинет совпадает, режим full."""
    client = get_client(cfg, client_key)
    if account != client["account"]:
        raise Refusal("кабинет {} не принадлежит клиенту «{}» (ожидался {})".format(
            account, client_key, client["account"]))
    if client["mode"] != "full":
        raise Refusal("клиент «{}» в режиме watch_only: запись запрещена".format(client_key))
    return client
