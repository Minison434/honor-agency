"""Конфиг metaexec: строгая проверка, без догадок."""

import json
import os
import re

from metaexec.errors import Refusal
from metaexec.proposal import _parse_iso

TOP_KEYS = {"api_version", "live", "allow_budget", "daily_limit",
            "daily_create_limit", "data_dir", "approvers", "clients"}
# Необязательные ключи верхнего уровня: ID компании и Тимлида в Paperclip для приёмки.
# Без них приёмка через Paperclip отказывает (approval.py).
OPTIONAL_TOP_KEYS = {"paperclip_company_id", "paperclip_teamlead_id"}
TOP_OPTIONAL_KEYS = {"allow_replace", "auto_clients", "test_accounts", "alert_delivery", "pulse_max_age_min",
                     "spend_units_confirmed"}  # необязательные, по умолчанию выключено
AUTO_QUEUE_KEYS = {"requests_dir", "results_dir", "max_per_run"}  # блок auto_queue, необязательный
CLIENT_KEYS = {"account", "mode", "protected", "etalon_create_adsets", "etalon_copy_adsets",
               "budget_caps", "preflight"}
CLIENT_OPTIONAL_KEYS = {"max_adset_budget", "create_rules", "type", "access_until", "token_file"}
CLIENT_TYPES = ("one_off",)
RULE_KEYS = {"age_min", "age_max", "countries", "pixel_ids", "events", "require_pixel",
             "banned_interests"}
PROTECTED_KEYS = {"name", "id"}
PREFLIGHT_KEYS = {"domain", "path", "utm", "banned_interests", "event",
                  "pixel_id", "age_min", "age_max", "genders", "countries"}
MODES = ("full", "watch_only")
QUEUE_KEYS = {"requests_dir", "results_dir", "max_per_run", "max_graph_requests"}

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


def _validate_type(c, where):
    """type=one_off: нужны access_until (ISO 8601 с поясом) и token_file. Без type — этих ключей нет."""
    if "type" not in c:
        if "access_until" in c or "token_file" in c:
            raise Refusal("{}: access_until и token_file допустимы только при type one_off".format(where))
        return
    if c["type"] not in CLIENT_TYPES:
        raise Refusal("{}: type допустим только one_off".format(where))
    if "access_until" not in c:
        raise Refusal("{}: при type one_off нужен access_until".format(where))
    _parse_iso(c["access_until"], where + ": access_until")
    if not _is_str(c.get("token_file")) or not c["token_file"]:
        raise Refusal("{}: при type one_off нужен token_file (непустая строка)".format(where))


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
    _validate_type(c, where)
    if not isinstance(c["budget_caps"], dict):
        raise Refusal("{}: budget_caps должен быть объектом".format(where))
    for k, v in c["budget_caps"].items():
        if not _DIGITS_RE.fullmatch(k):
            raise Refusal("{}: budget_caps — ключ должен быть строкой цифр".format(where))
        if not _is_int(v) or v <= 0:
            raise Refusal("{}: budget_caps[{}] — целое число больше 0".format(where, k))
    validate_preflight(c["preflight"])


def _queue_path(value, cfg_dir, where):
    if not _is_str(value) or not value:
        raise Refusal("{}: строка пути".format(where))
    p = value if os.path.isabs(value) else os.path.join(cfg_dir, value)
    p = os.path.normpath(p)
    if not os.path.isdir(p):
        raise Refusal("{}: папка не существует: {}".format(where, p))
    return p


def _validate_queue(raw_queue, cfg_dir, data_dir):
    """Блок queue: ровно четыре ключа; три папки существуют, различны и не вложены друг в друга."""
    _check_keys(raw_queue, QUEUE_KEYS, "конфиг: queue")
    out = {}
    for key in ("requests_dir", "results_dir"):
        out[key] = _queue_path(raw_queue[key], cfg_dir, "конфиг: queue." + key)
    for key in ("max_per_run", "max_graph_requests"):
        if not _is_int(raw_queue[key]) or raw_queue[key] <= 0:
            raise Refusal("конфиг: queue.{} — целое число больше 0".format(key))
        out[key] = raw_queue[key]
    out["data_dir"] = _queue_path(data_dir, cfg_dir, "конфиг: data_dir для queue")
    real = {k: os.path.realpath(out[k]) for k in ("requests_dir", "results_dir", "data_dir")}
    names = list(real)
    for i, a in enumerate(names):
        for b in names[i + 1:]:
            pa, pb = real[a], real[b]
            if pa == pb or os.path.commonpath([pa, pb]) in (pa, pb):
                raise Refusal("конфиг: queue: папки {} и {} совпадают или вложены друг в друга"
                              .format(a, b))
    return out


def _validate_auto_queue(raw_aq, cfg_dir, data_dir, queue):
    """Блок auto_queue: ровно три ключа; папки существуют, различны, не вложены друг в друга,
    в data_dir и в папки queue (если блок queue есть)."""
    _check_keys(raw_aq, AUTO_QUEUE_KEYS, "конфиг: auto_queue")
    out = {}
    for key in ("requests_dir", "results_dir"):
        out[key] = _queue_path(raw_aq[key], cfg_dir, "конфиг: auto_queue." + key)
    if not _is_int(raw_aq["max_per_run"]) or raw_aq["max_per_run"] <= 0:
        raise Refusal("конфиг: auto_queue.max_per_run — целое число больше 0")
    out["max_per_run"] = raw_aq["max_per_run"]
    out["data_dir"] = data_dir
    named = {"auto requests_dir": out["requests_dir"], "auto results_dir": out["results_dir"],
             "data_dir": data_dir}
    if queue is not None:
        named["queue requests_dir"] = queue["requests_dir"]
        named["queue results_dir"] = queue["results_dir"]
    real = {k: os.path.realpath(v) for k, v in named.items()}
    names = list(real)
    for i, a in enumerate(names):
        for b in names[i + 1:]:
            pa, pb = real[a], real[b]
            if pa == pb or os.path.commonpath([pa, pb]) in (pa, pb):
                raise Refusal("конфиг: auto_queue: папки {} и {} совпадают или вложены друг в друга"
                              .format(a, b))
    return out


def _validate_delivery(d):
    """alert_delivery: command — непустой список непустых строк (argv, без shell); timeout_sec — целое > 0."""
    if not isinstance(d, dict):
        raise Refusal("конфиг: alert_delivery — объект")
    extra = set(d) - {"command", "timeout_sec", "budget_sec", "fallback_state_dir"}
    if extra:
        raise Refusal("конфиг: alert_delivery: лишние ключи: {}".format(", ".join(sorted(extra))))
    cmd = d.get("command")
    if not isinstance(cmd, list) or not cmd or not all(_is_str(x) and x for x in cmd):
        raise Refusal("конфиг: alert_delivery.command — непустой список непустых строк")
    timeout = d.get("timeout_sec", 30)
    if not _is_int(timeout) or timeout <= 0:
        raise Refusal("конфиг: alert_delivery.timeout_sec — целое число больше 0")
    budget = d.get("budget_sec", 120)
    if not _is_int(budget) or budget <= 0:
        raise Refusal("конфиг: alert_delivery.budget_sec — целое число больше 0")
    out = {"command": list(cmd), "timeout_sec": timeout, "budget_sec": budget}
    fb = d.get("fallback_state_dir")
    if fb is not None:
        if not _is_str(fb) or not fb.startswith("/"):
            raise Refusal("конфиг: alert_delivery.fallback_state_dir — абсолютный путь")
        out["fallback_state_dir"] = fb
    return out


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
    cfg_dir = os.path.dirname(os.path.abspath(path))
    raw_queue = raw.pop("queue", None) if isinstance(raw, dict) else None
    raw_auto = raw.pop("auto_queue", None) if isinstance(raw, dict) else None
    optional = {}
    if isinstance(raw, dict):
        optional = {k: raw.pop(k) for k in TOP_OPTIONAL_KEYS | OPTIONAL_TOP_KEYS if k in raw}
    _check_keys(raw, TOP_KEYS, "конфиг")
    raw.update(optional)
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
    token_files = {}
    for key, c in clients.items():
        if not _is_str(key) or not key:
            raise Refusal("конфиг: ключ клиента должен быть непустой строкой")
        _validate_client(key, c)
        digits = int(c["account"][len("act_"):])
        if digits in seen:
            raise Refusal("конфиг: кабинет {} указан у двух клиентов: «{}» и «{}»".format(
                c["account"], seen[digits], key))
        seen[digits] = key
        if c.get("type") == "one_off":
            tf = c["token_file"]
            if not os.path.isabs(tf):
                tf = os.path.join(cfg_dir, tf)
            tf = os.path.normpath(tf)
            real = os.path.realpath(tf)  # П8: симлинк на тот же файл = тот же token_file
            if real in token_files:
                raise Refusal("конфиг: token_file разовых клиентов совпадает: «{}» и «{}»".format(
                    token_files[real], key))
            token_files[real] = key
            c["token_file"] = tf
    if "alert_delivery" in raw:
        raw["alert_delivery"] = _validate_delivery(raw["alert_delivery"])
    pm = raw.get("pulse_max_age_min", {"guard": 30, "auto_queue": 30})  # пульс: порог возраста, минуты
    if not isinstance(pm, dict) or set(pm) - {"guard", "auto_queue"} or not all(
            _is_int(pm.get(k, 30)) and pm.get(k, 30) > 0 for k in ("guard", "auto_queue")):
        raise Refusal("конфиг: pulse_max_age_min — объект с целыми guard и auto_queue больше 0")
    raw["pulse_max_age_min"] = {"guard": pm.get("guard", 30), "auto_queue": pm.get("auto_queue", 30)}
    if not isinstance(raw.get("spend_units_confirmed", False), bool):
        raise Refusal("конфиг: spend_units_confirmed должен быть true или false")
    raw["spend_units_confirmed"] = raw.get("spend_units_confirmed", False)
    if "allow_replace" in raw and not isinstance(raw["allow_replace"], bool):
        raise Refusal("конфиг: allow_replace должен быть true или false")
    if "auto_clients" in raw:
        ac = raw["auto_clients"]
        if not isinstance(ac, list) or not all(_is_str(x) and x for x in ac):
            raise Refusal("конфиг: auto_clients — список ключей клиентов")
        for key in ac:
            if key not in clients:
                raise Refusal("конфиг: auto_clients: клиент «{}» не найден в clients".format(key))
    ta = raw.get("test_accounts", [])  # тестовые кабинеты пробы замены; по умолчанию пусто
    if not isinstance(ta, list) or not all(_is_str(x) and _ACCOUNT_RE.fullmatch(x) for x in ta):
        raise Refusal("конфиг: test_accounts — список кабинетов вида act_<цифры>")
    raw["test_accounts"] = list(ta)
    data_dir = raw["data_dir"]
    if not os.path.isabs(data_dir):
        data_dir = os.path.join(cfg_dir, data_dir)
    raw["data_dir"] = os.path.normpath(data_dir)
    if raw_queue is not None:
        raw["queue"] = _validate_queue(raw_queue, cfg_dir, data_dir)
    if raw_auto is not None:
        raw["auto_queue"] = _validate_auto_queue(raw_auto, cfg_dir, raw["data_dir"],
                                                 raw.get("queue"))
    return raw


def get_client(cfg, client_key):
    clients = cfg.get("clients", {})
    if client_key not in clients:
        raise Refusal("неизвестный клиент «{}»".format(client_key))
    return clients[client_key]


def access_expired(client_key, client, now):
    """Срок разового клиента (type one_off) вышел: now >= access_until. Не разовый — False."""
    if client.get("type") != "one_off":
        return False
    until = _parse_iso(client["access_until"], "клиент «{}»: access_until".format(client_key))
    return now >= until


def require_writable(cfg, client_key, account, now):
    """Право на запись: клиент известен, кабинет совпадает, режим full, срок разового не вышел."""
    client = get_client(cfg, client_key)
    if account != client["account"]:
        raise Refusal("кабинет {} не принадлежит клиенту «{}» (ожидался {})".format(
            account, client_key, client["account"]))
    if client["mode"] != "full":
        raise Refusal("клиент «{}» в режиме watch_only: запись запрещена".format(client_key))
    if access_expired(client_key, client, now):
        raise Refusal("клиент «{}»: доступ по разовому заказу закончился {}, запись запрещена"
                      .format(client_key, client["access_until"]))
    return client
