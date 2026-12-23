"""config.json: строгая проверка ключей и значений. Любой отказ — Refusal."""

import json
import os
import re
from dataclasses import dataclass
from urllib.parse import urlsplit

KEYS = ("live", "api_version", "token_file", "plan_dir", "data_dir", "page_id",
        "ig_user_id", "ig_image_source", "base_url")
IMAGE_SOURCES = ("page_photo", "base_url")
_VERSION_RE = re.compile(r"^v[0-9]+\.[0-9]+$")
_DIGITS_RE = re.compile(r"^[0-9]*$")


class Refusal(Exception):
    """Отказ: сообщение печатаем, дальше ничего не делаем."""


def no_dup_pairs(pairs):
    out = {}
    for key, val in pairs:
        if key in out:
            raise Refusal("JSON: дублирующийся ключ «{}»".format(key))
        out[key] = val
    return out


def parse_json_strict(raw, where):
    try:
        return json.loads(raw.decode("utf-8"), object_pairs_hook=no_dup_pairs)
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


@dataclass(frozen=True)
class Config:
    path: str
    dir: str
    live: bool
    api_version: str
    token_file: str
    plan_dir: str
    data_dir: str
    page_id: str
    ig_user_id: str
    ig_image_source: str
    base_url: str


def _abs(base, p):
    p = os.path.expanduser(p)
    return os.path.normpath(p if os.path.isabs(p) else os.path.join(base, p))


def load_config(path):
    apath = os.path.abspath(path)
    try:
        with open(apath, "rb") as f:
            raw = f.read()
    except OSError:
        raise Refusal("config.json не читается: {}".format(path)) from None
    obj = parse_json_strict(raw, "config.json")
    check_keys(obj, KEYS, "config.json")
    cdir = os.path.dirname(apath)

    if not isinstance(obj["live"], bool):
        raise Refusal("config.json: live должен быть true или false")
    ver = obj["api_version"]
    if not isinstance(ver, str) or not _VERSION_RE.match(ver):
        raise Refusal("config.json: api_version вида v27.0")
    for key in ("token_file", "plan_dir", "data_dir", "ig_image_source", "base_url"):
        if not isinstance(obj[key], str):
            raise Refusal("config.json: {} должен быть строкой".format(key))
    for key in ("page_id", "ig_user_id"):
        val = obj[key]
        if not isinstance(val, str) or not _DIGITS_RE.match(val):
            raise Refusal("config.json: {} — строка из цифр (или пусто)".format(key))
    for key in ("token_file", "plan_dir", "data_dir"):
        if not obj[key]:
            raise Refusal("config.json: {} не может быть пустым".format(key))
    src = obj["ig_image_source"]
    if src not in IMAGE_SOURCES:
        raise Refusal("config.json: ig_image_source — page_photo или base_url")
    base = obj["base_url"]
    if base:
        parts = urlsplit(base)
        if parts.scheme != "https" or not parts.netloc:
            raise Refusal("config.json: base_url — только https://")
    if src == "base_url" and not base:
        raise Refusal("config.json: при ig_image_source=base_url нужен base_url")

    return Config(
        path=apath,
        dir=cdir,
        live=obj["live"],
        api_version=ver,
        token_file=_abs(cdir, obj["token_file"]),
        plan_dir=_abs(cdir, obj["plan_dir"]),
        data_dir=_abs(cdir, obj["data_dir"]),
        page_id=obj["page_id"],
        ig_user_id=obj["ig_user_id"],
        ig_image_source=src,
        base_url=base,
    )
