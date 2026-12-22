"""Журнал операций: JSONL, только дописывание. Деньги — целые центы."""
import json
import os
from datetime import datetime
from zoneinfo import ZoneInfo


class JournalError(Exception):
    """Битая запись нового формата (наша). Нельзя молча пропускать: это деньги."""


def _needs_newline(path):
    """Файл непуст и последний байт не перевод строки (ручная оборванная запись)."""
    if not os.path.exists(path) or os.path.getsize(path) == 0:
        return False
    with open(path, "rb") as f:
        f.seek(-1, os.SEEK_END)
        return f.read(1) != b"\n"


def append(path, record):
    line = json.dumps(record, ensure_ascii=False)
    prefix = "\n" if _needs_newline(path) else ""
    with open(path, "a", encoding="utf-8") as f:
        f.write(prefix + line + "\n")
        f.flush()
        os.fsync(f.fileno())


def read(path):
    """Записи журнала. Строка, которая не JSON или не объект, -> {"unparsed": номер_строки}.

    Файл не переписываем: битые строки остаются как есть.
    """
    if not os.path.exists(path):
        return []
    records = []
    with open(path, encoding="utf-8") as f:
        for lineno, line in enumerate(f, 1):
            text = line.strip()
            if not text:
                continue
            try:
                rec = json.loads(text)
            except json.JSONDecodeError:
                records.append({"unparsed": lineno})
                continue
            if not isinstance(rec, dict):
                records.append({"unparsed": lineno})
                continue
            records.append(rec)
    return records


def _is_id(value):
    return isinstance(value, (str, int)) and not isinstance(value, bool)


def _phase(rec):
    phase = rec.get("phase")
    return phase if isinstance(phase, str) else None


def _key(rec):
    op_id = rec.get("op_id")
    return op_id if _is_id(op_id) else None


def _group(records):
    groups = {}
    for rec in records:
        key = _key(rec)
        if key is None:
            continue
        groups.setdefault(key, []).append(rec)
    return groups


def _new_keys(records):
    """op_id записей нового формата: есть запись с phase intent или dry_run."""
    return {
        key for key, recs in _group(records).items()
        if any(_phase(r) in ("intent", "dry_run") for r in recs)
    }


def _new_groups(records):
    groups = _group(records)
    return {key: recs for key, recs in groups.items() if key in _new_keys(records)}


def _parse_ts(text):
    dt = datetime.fromisoformat(text)
    if dt.tzinfo is None:
        raise JournalError(f"ts без таймзоны: {text}")
    return dt


def _tz(tz):
    return ZoneInfo(tz) if isinstance(tz, str) else tz


def unresolved(records):
    """Intent-записи нового формата, у которых op_id не имеет ни done, ни resolved."""
    out = []
    for recs in _new_groups(records).values():
        phases = {_phase(r) for r in recs}
        if "done" in phases or "resolved" in phases:
            continue
        out.extend(r for r in recs if _phase(r) == "intent")
    return out


def add_ops(records, ad_id):
    """Add-операции объявления нового формата (по одной на op_id, dry_run не учитывается).

    counted: done -> True; есть resolved -> True, если хоть один happened не False;
    иначе (intent/unknown без разрешения) -> True (консервативно). resolved happened=false -> False.
    """
    out = []
    for recs in _new_groups(records).values():
        real = [r for r in recs if _phase(r) != "dry_run"]
        intents = [
            r for r in real
            if _phase(r) == "intent"
            and r.get("action") == "add"
            and str(r.get("ad_id")) == str(ad_id)
        ]
        if not intents:
            continue
        intent = intents[0]
        phases = {_phase(r) for r in real}
        resolved = [r for r in real if _phase(r) == "resolved"]
        if "done" in phases:
            counted = True
        elif resolved:
            counted = any(r.get("happened") is not False for r in resolved)
        else:
            counted = True
        amount = intent.get("amount_cents")
        if not isinstance(amount, int) or isinstance(amount, bool):
            raise JournalError(f"op {intent.get('op_id')}: нет amount_cents")
        out.append({
            "op_id": intent.get("op_id"),
            "ts": _parse_ts(intent["ts"]),
            "amount_cents": amount,
            "counted": counted,
        })
    return out


def added_cents(records, ad_id):
    return sum(op["amount_cents"] for op in add_ops(records, ad_id) if op["counted"])


def added_today(records, ad_id, now, tz):
    """Есть add-intent (кроме resolved happened=false) с той же календарной датой в tz, что и now."""
    if now.tzinfo is None:
        raise ValueError("now без таймзоны")
    zone = _tz(tz)
    today = now.astimezone(zone).date()
    return any(
        op["counted"] and op["ts"].astimezone(zone).date() == today
        for op in add_ops(records, ad_id)
    )


def unparsed_lines(records):
    """Номера строк журнала, которые не разобраны (не JSON или не объект)."""
    return [r["unparsed"] for r in records if "unparsed" in r]


def _explicit_other(rec, ad_id):
    """Поля ad_id/ad — целые (или строки из цифр), и все они не равны ad_id."""
    ids = []
    for field in ("ad_id", "ad"):
        value = rec.get(field)
        if isinstance(value, int) and not isinstance(value, bool):
            ids.append(value)
        elif isinstance(value, str) and value.isascii() and value.isdigit():
            ids.append(int(value))
    return bool(ids) and all(i != int(ad_id) for i in ids)


def _parsed_dates(rec):
    """Даты записи по полям ts/time/date. Нет полей или любое поле не ISO -> None."""
    present = [k for k in ("ts", "t", "time", "date") if k in rec]
    if not present:
        return None
    out = []
    for field in present:
        value = rec[field]
        if not isinstance(value, str):
            return None
        try:
            out.append(datetime.fromisoformat(value))
        except ValueError:
            return None
    return out


def _dated_other(rec, now, zone):
    """Дата записи явно не сегодня (по Киеву). Без даты/не разобрана -> False."""
    dates = _parsed_dates(rec)
    if dates is None:
        return False
    today = now.astimezone(zone).date()
    for dt in dates:
        if dt.tzinfo is not None:
            other = dt.astimezone(zone).date() != today
        else:
            other = abs((dt.date() - today).days) > 1
        if not other:
            return False
    return True


def add_blocked_by_foreign(records, ad_id, now, tz):
    """Чужие записи (не нового формата) запрещают add объявлению сегодня.

    Неразобранная строка запрещает add всем. Чужая запись не запрещает, только если явно
    другое объявление (ad_id/ad) или явно другая дата (ts/time/date). Иначе запрещает.
    """
    if now.tzinfo is None:
        raise ValueError("now без таймзоны")
    zone = _tz(tz)
    new = _new_keys(records)
    for rec in records:
        if _key(rec) is not None and _key(rec) in new:
            continue
        if "unparsed" in rec:
            return True
        if _explicit_other(rec, ad_id):
            continue
        if not _dated_other(rec, now, zone):
            return True
    return False
