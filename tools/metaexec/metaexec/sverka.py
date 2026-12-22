"""Сверка выгрузки активности Meta с журналом metaexec.

Строка выгрузки, которую журнал не объясняет, — изменение вне журнала.
Только чтение: файлы и журнал не меняются.
"""

import csv
from datetime import date, datetime, timedelta, timezone

from metaexec.errors import Refusal

REQUIRED_COLUMNS = ("event_time", "event_type", "object_id", "actor_name")
COLUMNS = ("event_time", "event_type", "translated_event_type", "actor_name",
           "object_type", "object_id", "object_name", "extra_data")
BILLING_PREFIX = "ad_account_billing"
CREATE_TYPES = ("create_campaign", "create_adset", "copy_adset")
BEFORE_INTENT = timedelta(seconds=60)
AFTER_DONE = timedelta(minutes=5)
NO_DONE_WINDOW = timedelta(minutes=10)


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
    """Окна действий журнала: (kind, rollback, object_ids, start, end)."""
    groups = {}
    for r in records:
        aid = r.get("action_id")
        if aid is None:
            continue
        g = groups.setdefault(aid, {"intent": [], "done": [], "rollback_intent": [],
                                    "rollback_done": []})
        ev = r.get("event")
        if ev in g:
            g[ev].append(r)

    out = []
    for g in groups.values():
        intents = g["intent"]
        if not intents or intents[0].get("account") != account:
            continue
        kind = intents[0].get("type")
        ids = {str(r["object_id"]) for r in g["intent"] + g["done"]
               if r.get("object_id") is not None}
        out.append(_window(kind, False, ids, g["intent"], g["done"]))
        rb = g["rollback_intent"]
        if rb:
            rb_kind = rb[0].get("type") or kind
            out.append(_window(rb_kind, True, ids, rb, g["rollback_done"]))
    return [w for w in out if w is not None]


def _window(kind, rollback, ids, intents, dones):
    starts = [_parse_time(r.get("ts")) for r in intents]
    if not starts or any(s is None for s in starts):
        return None
    start = min(starts) - BEFORE_INTENT
    if dones:
        ends = [_parse_time(r.get("ts")) for r in dones]
        if any(e is None for e in ends):
            return None
        end = max(ends) + AFTER_DONE
    else:
        end = max(starts) + NO_DONE_WINDOW
    return (kind, rollback, ids, start, end)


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
        lines.append("{} | {} | {} | {} {}".format(
            r.get("event_time") or "", r.get("actor_name") or "",
            r.get("event_type") or "", r.get("object_id") or "",
            r.get("object_name") or ""))
    return "\n".join(lines)
