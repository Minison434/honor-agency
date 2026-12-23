"""Предложение изменений: строгая схема, хэш, проверка приёмки."""

import hashlib
import json
import re
import unicodedata
from datetime import datetime

from metaexec import fixes as X
from metaexec import names as N
from metaexec.errors import Refusal

PROPOSAL_KEYS = {"id", "client", "account", "created", "author", "accepted",
                 "reason", "expected", "actions", "issue"}
# accepted необязательный и ничего не доказывает: приёмка — в approval.py (Paperclip)
REQUIRED_KEYS = PROPOSAL_KEYS - {"accepted"}
ACCEPTED_KEYS = {"by", "at"}
OBJECTS = ("campaign", "adset", "ad")
OBJECTIVES = {"OUTCOME_AWARENESS", "OUTCOME_TRAFFIC", "OUTCOME_ENGAGEMENT",
              "OUTCOME_LEADS", "OUTCOME_SALES", "OUTCOME_APP_PROMOTION"}
FORBIDDEN_TYPES = {"activate", "enable", "unpause", "delete", "archive",
                   "payment", "billing", "role", "pixel", "set_status", "create_ad"}
ACTION_KEYS = {
    "rename": {"type", "object", "object_id", "from", "to"},
    "pause": {"type", "object", "object_id"},
    "create_campaign": {"type", "name", "objective"},
    "create_adset": {"type", "name", "campaign_id", "etalon_adset_id"},
    "copy_adset": {"type", "name", "source_adset_id", "campaign_id"},
    "budget": {"type", "object", "object_id", "from", "to"},
    "replace_adset": {"type", "object", "object_id", "fix"},
}
for _fix in X.FIX_TYPES:
    ACTION_KEYS[_fix] = {"type", "object", "object_id", "from", "to"}
MAX_STR = 200
MAX_ACTIONS = 20

_ID_RE = re.compile(r"[A-Za-z0-9._-]{1,60}")
_ACCOUNT_RE = re.compile(r"act_[0-9]+")
_ISSUE_RE = re.compile(r"HON-[0-9]{1,9}")
_OBJ_ID_RE = re.compile(r"[0-9]{1,30}")
_ISO_RE = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}(:[0-9]{2}(\.[0-9]{1,6})?)?"
    r"(Z|z|[+-][0-9]{2}:[0-9]{2})")


def _is_int(value):
    return isinstance(value, int) and not isinstance(value, bool)


def _is_str(value):
    return isinstance(value, str)


def _no_dup_pairs(pairs):
    out = {}
    for key, val in pairs:
        if key in out:
            raise Refusal("предложение: повторяющийся ключ «{}»".format(key))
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


def _parse_iso(value, where):
    if not _is_str(value) or not _ISO_RE.fullmatch(value):
        raise Refusal("{}: нужна дата ISO 8601 с часовым поясом".format(where))
    text = value[:-1] + "+00:00" if value[-1] in "Zz" else value
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        raise Refusal("{}: некорректная дата".format(where)) from None
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise Refusal("{}: нет часового пояса".format(where))
    return dt


def _clean_text(value, where, max_len=MAX_STR, edge_spaces=False, strict=True):
    if not _is_str(value) or not value.strip():
        raise Refusal("{}: непустая строка".format(where))
    if any(unicodedata.category(ch) == "Cc" for ch in value):
        raise Refusal("{}: управляющие символы недопустимы".format(where))
    if strict and N.bad_chars(value):
        raise Refusal("{}: невидимые или запрещённые символы недопустимы".format(where))
    if len(value) > max_len:
        raise Refusal("{}: длиннее {} символов".format(where, max_len))
    if not edge_spaces and value != value.strip():
        raise Refusal("{}: пробелы по краям недопустимы".format(where))


def _new_name(value, where):
    """Новое имя (name, to): без двойных пробелов. from не проверяем."""
    _clean_text(value, where)
    if "  " in value:
        raise Refusal("{}: двойные пробелы в новом имени недопустимы".format(where))


def _obj_id(value, where):
    if not _is_str(value) or not _OBJ_ID_RE.fullmatch(value):
        raise Refusal("{}: id — строка цифр (до 30)".format(where))


def _pos_int(value, where):
    if not _is_int(value) or value <= 0:
        raise Refusal("{}: целое число больше 0".format(where))


def _validate_action(act, n):
    where = "действие #{}".format(n)
    if not isinstance(act, dict) or not _is_str(act.get("type")):
        raise Refusal("{}: нужен объект с полем type".format(where))
    typ = act["type"]
    if typ in FORBIDDEN_TYPES:
        raise Refusal("{}: тип «{}» запрещено всегда".format(where, typ))
    if typ not in ACTION_KEYS:
        raise Refusal("{}: неизвестный тип «{}»".format(where, typ))
    _check_keys(act, ACTION_KEYS[typ], where)
    if typ == "enhancements_off":
        allowed = ("ad",)
    elif typ in X.TARGETING_FIXES or typ == "replace_adset":
        allowed = ("adset",)
    elif typ in ("rename", "pause"):
        allowed = OBJECTS
    else:
        allowed = ("campaign", "adset")
    if "object" in act and act["object"] not in allowed:
        raise Refusal("{}: недопустимый объект {!r}".format(where, act["object"]))
    if typ == "rename":
        _obj_id(act["object_id"], where)
        _clean_text(act["from"], where + ": from", edge_spaces=True, strict=False)
        _new_name(act["to"], where + ": to")
        if act["from"] == act["to"]:
            raise Refusal("{}: переименование с одинаковыми from и to".format(where))
    elif typ == "pause":
        _obj_id(act["object_id"], where)
    elif typ == "create_campaign":
        _new_name(act["name"], where + ": name")
        if act["objective"] not in OBJECTIVES:
            raise Refusal("{}: неизвестная цель {!r}".format(where, act["objective"]))
    elif typ == "create_adset":
        _new_name(act["name"], where + ": name")
        _obj_id(act["campaign_id"], where + ": campaign_id")
        _obj_id(act["etalon_adset_id"], where + ": etalon_adset_id")
    elif typ == "copy_adset":
        _new_name(act["name"], where + ": name")
        _obj_id(act["source_adset_id"], where + ": source_adset_id")
        _obj_id(act["campaign_id"], where + ": campaign_id")
    elif typ == "budget":
        _obj_id(act["object_id"], where)
        _pos_int(act["from"], where + ": from")
        _pos_int(act["to"], where + ": to")
    elif typ in X.FIX_TYPES:
        _obj_id(act["object_id"], where)
        X.check_schema(act, where)
    elif typ == "replace_adset":
        _obj_id(act["object_id"], where)
        if act["object"] != "adset":
            raise Refusal("{}: replace_adset — только object adset".format(where))
        fix = act["fix"]
        if not isinstance(fix, dict):
            raise Refusal("{}: fix — объект с type, from, to".format(where))
        _check_keys(fix, {"type", "from", "to"}, where + ": fix")
        if fix["type"] not in X.TARGETING_FIXES:
            raise Refusal("{}: fix.type — одно из исправлений targeting".format(where))
        X.check_schema({"type": fix["type"], "object": "adset", "object_id": act["object_id"],
                        "from": fix["from"], "to": fix["to"]}, where)


def _check_proposal_keys(prop):
    if not isinstance(prop, dict):
        raise Refusal("предложение: ожидался объект")
    extra = set(prop) - PROPOSAL_KEYS
    if extra:
        raise Refusal("предложение: лишние ключи: {}".format(", ".join(sorted(extra))))
    missing = REQUIRED_KEYS - set(prop)
    if missing:
        raise Refusal("предложение: отсутствуют ключи: {}".format(", ".join(sorted(missing))))


def validate_proposal(prop):
    """Строгая схема предложения. Любое нарушение = Refusal."""
    _check_proposal_keys(prop)
    if not _is_str(prop["issue"]) or not _ISSUE_RE.fullmatch(prop["issue"]):
        raise Refusal("предложение: issue — вида HON-<цифры>")
    if not _is_str(prop["id"]) or not _ID_RE.fullmatch(prop["id"]):
        raise Refusal("предложение: id — 1..60 символов A-Za-z0-9._-")
    if not _is_str(prop["client"]) or not prop["client"]:
        raise Refusal("предложение: client — непустая строка")
    if not _is_str(prop["account"]) or not _ACCOUNT_RE.fullmatch(prop["account"]):
        raise Refusal("предложение: account вида act_<цифры>")
    _parse_iso(prop["created"], "предложение: created")
    if not _is_str(prop["author"]) or not prop["author"].strip():
        raise Refusal("предложение: author — непустая строка")
    if N.bad_chars(prop["author"]):
        raise Refusal("предложение: author — невидимые или запрещённые символы")
    if prop.get("accepted") is not None:
        _check_keys(prop["accepted"], ACCEPTED_KEYS, "предложение: accepted")
        if not _is_str(prop["accepted"]["by"]) or not prop["accepted"]["by"].strip():
            raise Refusal("предложение: accepted.by — непустая строка")
        if N.bad_chars(prop["accepted"]["by"]):
            raise Refusal("предложение: accepted.by — невидимые или запрещённые символы")
        _parse_iso(prop["accepted"]["at"], "предложение: accepted.at")
    for key in ("reason", "expected"):
        if not _is_str(prop[key]) or not prop[key].strip():
            raise Refusal("предложение: {} — непустая строка".format(key))
    acts = prop["actions"]
    if not isinstance(acts, list) or not (1 <= len(acts) <= MAX_ACTIONS):
        raise Refusal("предложение: actions — список от 1 до {} действий".format(MAX_ACTIONS))
    for n, act in enumerate(acts, 1):
        _validate_action(act, n)
    if any(isinstance(a, dict) and a.get("type") == "replace_adset" for a in acts) and len(acts) != 1:
        raise Refusal("предложение: replace_adset — ровно одно действие в предложении")
    _check_duplicates(acts)


def _check_duplicates(acts):
    names = set()
    renamed = set()
    keys = set()
    for act in acts:
        if act["type"] in ("create_campaign", "create_adset", "copy_adset"):
            if act["name"] in names:
                raise Refusal("дубль имени «{}» в создающих действиях".format(act["name"]))
            names.add(act["name"])
        if act["type"] == "rename":
            target = (act["object"], N.norm(act["to"]))
            if target in renamed:
                raise Refusal("дубль имени «{}» в переименованиях".format(act["to"]))
            renamed.add(target)
        if "object_id" in act:
            key = (act["type"], act["object_id"])
            if key in keys:
                raise Refusal("два действия {} для объекта {}".format(*key))
            keys.add(key)


def _hash(prop):
    text = json.dumps(prop, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def load_proposal(path):
    """Читает файл ОДИН раз в байтах. Возвращает (prop, sha256 от этих байтов).

    Парсится те же байты, что хэшируются. Дубликаты ключей = отказ."""
    try:
        with open(path, "rb") as f:
            raw = f.read()
    except OSError:
        raise Refusal("предложение: не удалось прочитать файл {}".format(path)) from None
    sha = hashlib.sha256(raw).hexdigest()
    try:
        text = raw.decode("utf-8")
        prop = json.loads(text, object_pairs_hook=_no_dup_pairs)
    except Refusal:
        raise
    except ValueError:
        raise Refusal("предложение: битый JSON") from None
    validate_proposal(prop)
    return prop, sha

