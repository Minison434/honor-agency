"""Тревоги клиента: новые, продолжающиеся, не проверенные, ушедшие."""

import re

from .common import fmt_day

CHECK_NAMES = {
    "collect": "ошибка сбора",
    "config": "конфиг",
    "settings_changed": "изменение настроек",
    "advantage": "advantage+ аудитория",
    "outside_age": "возраст вне эталона",
    "outside_geo": "гео вне эталона",
    "outside_platform": "площадки вне эталона",
    "enhancements": "автоулучшения",
    "placements": "площадки",
    "audience_network": "Audience Network",
    "pixel_no_events": "пиксель: нет нужных событий",
    "spend_change": "резкое изменение расхода",
    "no_impressions": "нет показов",
    "adset_no_ads": "группа без объявлений",
    "disapproved": "отклонённые объявления",
    "issues": "проблемы объектов",
    "frequency": "высокая частота",
}

SEVERITY_WORD = {"alarm": "ТРЕВОГА", "warn": "ВНИМАНИЕ"}
KEEP_DAYS = 30
_SECTION_RE = re.compile(r"не удалось получить (.+?):")


def _one(s):
    return re.sub(r"[\r\n]+", " ", str(s if s is not None else ""))


def _day_fmt(s):
    return fmt_day(s)


def finding_key(f):
    """Ключ находки: check|object_type|object_id; для collect добавляется раздел из fact."""
    key = f"{f.get('check')}|{f.get('object_type')}|{f.get('object_id')}"
    if f.get("check") == "collect":
        m = _SECTION_RE.search(str(f.get("fact") or ""))
        key += "|" + (m.group(1) if m else "")
    return key


def _merge(client, findings):
    """Одинаковые ключи объединяются: факты через '; ', severity alarm старше warn."""
    merged = {}
    order = []
    for f in findings:
        if f.get("account") != client or f.get("severity") not in ("alarm", "warn"):
            continue
        key = finding_key(f)
        fact = _one(f.get("fact"))
        if key not in merged:
            merged[key] = {
                "check": f.get("check"),
                "severity": f.get("severity"),
                "name": _one(f.get("object_name") or f.get("object_id") or ""),
                "facts": [fact],
            }
            order.append(key)
        else:
            rec = merged[key]
            rec["facts"].append(fact)
            if f.get("severity") == "alarm":
                rec["severity"] = "alarm"
    return {
        k: {
            "check": merged[k]["check"],
            "severity": merged[k]["severity"],
            "name": merged[k]["name"],
            "fact": "; ".join(merged[k]["facts"]),
        }
        for k in order
    }


def _svodka_section(svodka_text, client):
    """Строки секции клиента из сводки сторожа (без заголовка), либо None."""
    if not svodka_text:
        return None
    head = f"## {client} —"
    lines = svodka_text.splitlines()
    start = None
    for i, line in enumerate(lines):
        if line.startswith(head):
            start = i + 1
            break
    if start is None:
        return None
    body = []
    for line in lines[start:]:
        if line.startswith("## "):
            break
        body.append(line.rstrip())
    while body and not body[0].strip():
        body.pop(0)
    while body and not body[-1].strip():
        body.pop()
    return body


def _line(status, item):
    sev = SEVERITY_WORD.get(item["severity"], item["severity"])
    name = CHECK_NAMES.get(item["check"], item["check"])
    if status == "НОВАЯ":
        head = "НОВАЯ"
    elif status == "УШЛА":
        head = "УШЛА"
    else:
        head = f"{status} с {_day_fmt(item['since'])}"
    return f"- {head} · {sev} · {name} · {_one(item['name'])}: {_one(item['fact'])}"


def build_guard(client, findings, checked, data_day, state, svodka_text):
    """Возвращает (text, items). state меняется: пишется запись за data_day."""
    current = _merge(client, findings)
    uncertain = (not checked) or any(
        f.get("account") == client and f.get("check") == "collect" for f in findings
    )

    days = state.setdefault(client, {})
    past_days = [d for d in days if d < data_day]
    past = days[max(past_days)] if past_days else {}

    items = []
    stored = {}
    for key, rec in current.items():
        if key in past:
            status = "ПРОДОЛЖАЕТСЯ"
            since = past[key]["since"]
        else:
            status = "НОВАЯ"
            since = data_day
        items.append({"status": status, "since": since, "severity": rec["severity"],
                      "check": rec["check"], "name": rec["name"], "fact": rec["fact"]})
        stored[key] = {"since": since, "check": rec["check"], "severity": rec["severity"],
                       "name": rec["name"], "fact": rec["fact"]}

    for key, old in past.items():
        if key in current:
            continue
        if uncertain:
            items.append({"status": "НЕ ПРОВЕРЕНА", "since": old["since"],
                          "severity": old["severity"], "check": old["check"],
                          "name": old["name"], "fact": old["fact"]})
            stored[key] = dict(old)
        else:
            items.append({"status": "УШЛА", "since": old["since"],
                          "severity": old["severity"], "check": old["check"],
                          "name": old["name"], "fact": old["fact"]})

    days[data_day] = stored
    for d in sorted(days)[:-KEEP_DAYS]:
        del days[d]

    lines = [f"# Тревоги: {client} (данные сторожа {_day_fmt(data_day)})", ""]
    if not items:
        lines.append("Тревог нет.")
    else:
        sections = [
            ("Новые", "НОВАЯ"),
            ("Продолжаются", "ПРОДОЛЖАЕТСЯ"),
            ("Не проверены", "НЕ ПРОВЕРЕНА"),
            ("Ушли", "УШЛА"),
        ]
        for title, status in sections:
            part = [_line(status, it) for it in items if it["status"] == status]
            if not part:
                continue
            lines.append(f"## {title}")
            lines.extend(part)
            lines.append("")
    body = _svodka_section(svodka_text, client)
    if body is not None:
        lines.append("## Из сводки сторожа")
        lines.extend(body)
    text = "\n".join(lines).rstrip("\n") + "\n"
    return text, items
