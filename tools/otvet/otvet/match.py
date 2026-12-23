"""rules.json: строгая проверка. Нормализация текста и классификация входящего."""

import re
import unicodedata
from dataclasses import dataclass

from .config import Refusal, abs_path, check_keys, parse_json

TEXT_LIMIT = 1000  # байт UTF-8, предел Meta
RULE_KEYS = ("id", "enabled", "words", "max_words", "text_file", "wants_list")
TOP_KEYS = ("skip_words", "rules")
_ID_RE = re.compile(r"^[a-z0-9-]+$")


def normalize(text):
    """NFC, casefold, ё->е, й->и, не буквы/цифры -> пробел, split."""
    if not text:
        return []
    t = unicodedata.normalize("NFC", text).casefold()
    t = t.replace("ё", "е").replace("й", "и")
    t = "".join(ch if ch.isalnum() else " " for ch in t)
    return t.split()


@dataclass(frozen=True)
class Rule:
    id: str
    enabled: bool
    words: frozenset
    max_words: int
    text_file: str
    wants_list: bool
    text: str = None
    text_bytes: int = None


@dataclass(frozen=True)
class Rules:
    skip: frozenset
    rules: tuple
    problems: tuple


def _one_token(word, where):
    if not isinstance(word, str) or not word:
        raise Refusal("rules.json: {} — непустая строка".format(where))
    toks = normalize(word)
    if len(toks) != 1:
        raise Refusal("rules.json: {} — должно быть одно слово".format(where))
    return toks[0]


def load_rules(path, cfg_dir):
    try:
        with open(path, "rb") as f:
            raw = f.read()
    except OSError:
        raise Refusal("rules.json не читается: {}".format(path)) from None
    obj = parse_json(raw, "rules.json")
    check_keys(obj, TOP_KEYS, "rules.json")
    if not isinstance(obj["skip_words"], list):
        raise Refusal("rules.json: skip_words — список")
    skip = frozenset(_one_token(w, "skip_words") for w in obj["skip_words"])
    if not isinstance(obj["rules"], list):
        raise Refusal("rules.json: rules — список")

    rules = []
    problems = []
    seen_ids = set()
    seen_words = {}
    for item in obj["rules"]:
        if not isinstance(item, dict):
            raise Refusal("rules.json: правило должно быть объектом")
        check_keys(item, RULE_KEYS, "правило")
        rid = item["id"]
        if not isinstance(rid, str) or not _ID_RE.match(rid):
            raise Refusal("rules.json: id — только a-z0-9-")
        if rid in seen_ids:
            raise Refusal("rules.json: повтор id «{}»".format(rid))
        seen_ids.add(rid)
        if not isinstance(item["enabled"], bool) or not isinstance(item["wants_list"], bool):
            raise Refusal("rules.json: {} — enabled и wants_list bool".format(rid))
        words = item["words"]
        if not isinstance(words, list) or not words:
            raise Refusal("rules.json: {} — words непустой список".format(rid))
        variants = set()
        for w in words:
            tok = _one_token(w, "words в " + rid)
            if tok in seen_words and seen_words[tok] != rid:
                raise Refusal("rules.json: слово «{}» у двух правил".format(tok))
            seen_words[tok] = rid
            variants.add(tok)
        mw = item["max_words"]
        if not isinstance(mw, int) or isinstance(mw, bool) or mw < 1:
            raise Refusal("rules.json: {} — max_words целое >= 1".format(rid))
        tf = item["text_file"]
        if not isinstance(tf, str) or not tf:
            raise Refusal("rules.json: {} — text_file строка".format(rid))
        text = None
        nbytes = None
        if item["enabled"]:
            tpath = abs_path(cfg_dir, tf)
            try:
                with open(tpath, "rb") as f:
                    data = f.read()
            except OSError:
                raise Refusal("текст {}: файл не читается".format(rid)) from None
            try:
                text = data.decode("utf-8")
            except UnicodeDecodeError:
                raise Refusal("текст {}: не UTF-8".format(rid)) from None
            if not text:
                raise Refusal("текст {}: пустой файл".format(rid))
            nbytes = len(data)
            if nbytes > TEXT_LIMIT:
                problems.append("текст {}: {} байт, предел {}".format(rid, nbytes, TEXT_LIMIT))
        rules.append(Rule(rid, item["enabled"], frozenset(variants), mw, tf,
                          item["wants_list"], text, nbytes))
    return Rules(skip, tuple(rules), tuple(problems))


def classify(text, rules):
    """Правило, если ровно одно совпало (включая выключенные), оно включено и нет стоп-слов."""
    toks = normalize(text)
    if not toks:
        return None
    matched = [r for r in rules.rules
               if len(toks) <= r.max_words and any(t in r.words for t in toks)]
    if len(matched) != 1:
        return None
    rule = matched[0]
    if not rule.enabled:
        return None
    if any(t in rules.skip for t in toks):
        return None
    return rule
