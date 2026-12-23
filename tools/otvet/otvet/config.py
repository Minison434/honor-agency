"""config.json: ровно нужные ключи, типы строго. Любой отказ — Refusal (выход 1)."""

import json
import os
import re
from dataclasses import dataclass

KEYS = ("live", "api_version", "token_file", "data_dir", "rules_file", "page_id",
        "ig_user_id", "ig_username", "test_only", "max_per_hour", "max_per_day")
_VERSION_RE = re.compile(r"^v[0-9]+\.[0-9]+$")
_DIGITS_RE = re.compile(r"^[0-9]+$")


class Refusal(Exception):
    """Отказ: сообщение печатаем, дальше ничего не делаем."""


def _no_dup(pairs):
    out = {}
    for key, val in pairs:
        if key in out:
            raise Refusal("JSON: дублирующийся ключ «{}»".format(key))
        out[key] = val
    return out


def parse_json(raw, where):
    """Строгий JSON: дубли ключей — отказ. Возвращает объект."""
    try:
        return json.loads(raw.decode("utf-8"), object_pairs_hook=_no_dup)
    except (ValueError, UnicodeDecodeError):
        raise Refusal("{}: не разбирается как JSON".format(where)) from None


def check_keys(obj, allowed, where):
    """Ровно эти ключи: лишние и недостающие — отказ."""
    if not isinstance(obj, dict):
        raise Refusal("{}: должен быть объектом JSON".format(where))
    extra = sorted(set(obj) - set(allowed))
    if extra:
        raise Refusal("{}: неизвестные ключи: {}".format(where, ", ".join(extra)))
    missing = sorted(set(allowed) - set(obj))
    if missing:
        raise Refusal("{}: нет ключей: {}".format(where, ", ".join(missing)))


def abs_path(base, p):
    p = os.path.expanduser(p)
    return os.path.normpath(p if os.path.isabs(p) else os.path.join(base, p))


@dataclass(frozen=True)
class Config:
    path: str
    dir: str
    live: bool
    api_version: str
    token_file: str
    data_dir: str
    rules_file: str
    page_id: str
    ig_user_id: str
    ig_username: str
    test_only: tuple
    max_per_hour: int
    max_per_day: int


def _is_int(val):
    return isinstance(val, int) and not isinstance(val, bool)


def load_config(path):
    apath = os.path.abspath(path)
    try:
        with open(apath, "rb") as f:
            raw = f.read()
    except OSError:
        raise Refusal("config.json не читается: {}".format(path)) from None
    obj = parse_json(raw, "config.json")
    check_keys(obj, KEYS, "config.json")
    cdir = os.path.dirname(apath)

    if not isinstance(obj["live"], bool):
        raise Refusal("config.json: live должен быть true или false")
    ver = obj["api_version"]
    if not isinstance(ver, str) or not _VERSION_RE.match(ver):
        raise Refusal("config.json: api_version вида v27.0")
    for key in ("token_file", "data_dir", "rules_file", "ig_username"):
        if not isinstance(obj[key], str) or not obj[key]:
            raise Refusal("config.json: {} — непустая строка".format(key))
    if not isinstance(obj["page_id"], str) or not _DIGITS_RE.match(obj["page_id"]):
        raise Refusal("config.json: page_id — строка из цифр")
    if not isinstance(obj["ig_user_id"], str) or (obj["ig_user_id"] and not _DIGITS_RE.match(obj["ig_user_id"])):
        raise Refusal("config.json: ig_user_id — строка из цифр (или пусто)")
    to = obj["test_only"]
    if not isinstance(to, list) or not all(isinstance(x, str) and _DIGITS_RE.match(x) for x in to):
        raise Refusal("config.json: test_only — список строк из цифр")
    if len(set(to)) != len(to):
        raise Refusal("config.json: test_only содержит повторы")
    for key in ("max_per_hour", "max_per_day"):
        if not _is_int(obj[key]) or obj[key] < 0:
            raise Refusal("config.json: {} — целое число не меньше 0".format(key))

    return Config(
        path=apath,
        dir=cdir,
        live=obj["live"],
        api_version=ver,
        token_file=abs_path(cdir, obj["token_file"]),
        data_dir=abs_path(cdir, obj["data_dir"]),
        rules_file=abs_path(cdir, obj["rules_file"]),
        page_id=obj["page_id"],
        ig_user_id=obj["ig_user_id"],
        ig_username=obj["ig_username"],
        test_only=tuple(to),
        max_per_hour=obj["max_per_hour"],
        max_per_day=obj["max_per_day"],
    )
