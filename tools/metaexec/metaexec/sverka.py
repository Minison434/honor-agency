"""Сверка выгрузки активности Meta с журналом metaexec.

Строка выгрузки, которую журнал не объясняет, — изменение вне журнала.
Только чтение: файлы и журнал не меняются.
"""

import csv
from datetime import date, datetime, timedelta, timezone

from metaexec.errors import Refusal
from metaexec.fixes import FIX_TYPES

REQUIRED_COLUMNS = ("event_time", "event_type", "object_id", "actor_name")
COLUMNS = ("event_time", "event_type", "translated_event_type", "actor_name",
           "object_type", "object_id", "object_name", "extra_data")
BILLING_PREFIX = "ad_account_billing"
CREATE_TYPES = ("create_campaign", "create_adset", "copy_adset")
BEFORE_INTENT = timedelta(seconds=60)
AFTER_DONE = timedelta(minutes=5)
NO_DONE_WINDOW = timedelta(minutes=10)
WINDOW_EVENTS = ("intent", "created", "done", "rollback_intent", "rollback_done")
TARGET_MARK = "target"


def load_activities(path):
    try:
        with open(path, "r", encoding="utf-8-sig", newline="") as f:
            reader = csv.DictReader(f)
            header = reader.fieldnames or []
            missing = [c for c in REQUIRED_COLUMNS if c not in header]
            if missing:
                raise Refusal("выгрузка: нет колонок " + ", ".join(missing))
            rows = [dict(r) for r in reader]
    except FileNotFoundError:
        raise Refusal("выгрузка не найдена: {}".format(path)) from None
    except (OSError, UnicodeDecodeError, csv.Error):
        raise Refusal("выгрузка не читается: {}".format(path)) from None
    return rows


def _parse_time(text):
    """ISO с часовым поясом, в т.ч. «+0000». Иначе None (строка вне журнала)."""
    if not isinstance(text, str) or not text:
        return None
    s = text.strip()
    if len(s) >= 5 and s[-5] in "+-" and s[-4:].isdigit():
        s = s[:-2] + ":" + s[-2:]
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        return None
    if dt.tzinfo is None:
        return None
    return dt.astimezone(timezone.utc)


def _accepts(kind, rollback, event_type):
    et = event_type
    if rollback:
        if kind == "rename":
            return "name" in et
        if kind == "budget":
            return "budget" in et
        if kind in CREATE_TYPES:
            return "name" in et or "run_status" in et
        return False  # откат pause в ТЗ не описан: вопрос владельцу
    if kind == "rename":
        return "name" in et
    if kind == "pause":
        return "run_status" in et
    if kind == "budget":
        return "budget" in et
    if kind in CREATE_TYPES:
        return True
    return False


def _windows(records, account):
    """Короткие окна у каждой записи действия: (kind, rollback, object_ids, start, end).

    intent, created, done, rollback_intent, rollback_done: [ts - BEFORE_INTENT, ts + AFTER_DONE].
    intent без done/created у действия: [ts - BEFORE_INTENT, ts + NO_DONE_WINDOW].
    rollback_done без response (сверка без запроса) окна не даёт. Targeting и enhancements
    (FIX_TYPES) окон не дают никогда. manual_* в окна не входят."""
    groups = {}
    for r in records:
        aid = r.get("action_id")
        if aid is None or r.get("event") not in WINDOW_EVENTS:
            continue
        groups.setdefault(aid, []).append(r)

    out = []
    for recs in groups.values():
        intents = [r for r in recs if r.get("event") == "intent"]
        if not intents or intents[0].get("account") != account:
            continue
        kind = intents[0].get("type")
        ids = {str(r["object_id"]) for r in recs if r.get("object_id") is not None}
        has_done = any(r.get("event") in ("done", "created") for r in recs)
        for r in recs:
            ev = r.get("event")
            rkind = r.get("type") or kind
            if rkind in FIX_TYPES:
                continue
            if ev == "rollback_done" and r.get("response") is None:
                continue
            ts = _parse_time(r.get("ts"))
            if ts is None:
                continue
            if ev == "intent" and not has_done:
                end = ts + NO_DONE_WINDOW
            else:
                end = ts + AFTER_DONE
            out.append((rkind, ev.startswith("rollback_"), ids, ts - BEFORE_INTENT, end))
    return out


def _explained(act_time, object_id, event_type, windows):
    for kind, rollback, ids, start, end in windows:
        if object_id not in ids:
            continue
        if not (start <= act_time <= end):
            continue
        if _accepts(kind, rollback, event_type):
            return True
    return False


def _to_date(since):
    if since is None:
        return None
    if isinstance(since, datetime):
        return since.astimezone(timezone.utc).date() if since.tzinfo else since.date()
    if isinstance(since, date):
        return since
    if isinstance(since, str):
        try:
            return date.fromisoformat(since)
        except ValueError:
            raise Refusal("since: ожидалась дата ГГГГ-ММ-ДД") from None
    raise Refusal("since: ожидалась дата")


def outside_journal(activities, records, account, since=None):
    """Строки выгрузки, которых журнал не объясняет."""
    since_date = _to_date(since)
    windows = _windows(records, account)
    out = []
    for act in activities:
        etype = act.get("event_type") or ""
        if etype.startswith(BILLING_PREFIX):
            continue
        if TARGET_MARK in etype:  # targeting всегда в отчёте, журналом не объясняется
            out.append(act)
            continue
        t = _parse_time(act.get("event_time"))
        if since_date is not None and t is not None and t.date() < since_date:
            continue
        if t is not None and _explained(t, str(act.get("object_id") or ""), etype, windows):
            continue
        out.append(act)
    return out


def format_report(rows):
    if not rows:
        return "изменений вне журнала нет"
    lines = []
    for r in rows:
        line = "{} | {} | {} | {} {}".format(
            r.get("event_time") or "", r.get("actor_name") or "",
            r.get("event_type") or "", r.get("object_id") or "",
            r.get("object_name") or "")
        if TARGET_MARK in (r.get("event_type") or ""):
            line += " | сверить человеку"
        lines.append(line)
    return "\n".join(lines)
