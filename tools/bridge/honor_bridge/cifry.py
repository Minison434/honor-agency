"""Цифры клиента: вчера, 7 дней, предыдущие 7 дней, цены за результат."""

import csv
import math
import os
from datetime import date, timedelta

MESSAGING = "onsite_conversion.messaging_conversation_started_7d"
LPV = "landing_page_view"
LEAD = "lead"
PERIODS = ("yesterday", "last7", "prev7")
PERIOD_TITLE = {"yesterday": "Вчера", "last7": "7 дней", "prev7": "Пред. 7 дней"}
CSV_ACTIONS = {
    "lpv": "a_landing_page_view",
    "messaging": "a_onsite_conversion.messaging_conversation_started_7d",
    "lead": "a_lead",
}


def _parse_day(s):
    try:
        return date.fromisoformat(str(s).strip()[:10])
    except (ValueError, TypeError):
        return None


def _num(x):
    if x is None:
        return 0.0
    s = str(x).strip()
    if not s:
        return 0.0
    try:
        return float(s)
    except ValueError:
        return 0.0


def _default_dates(name, today):
    if name == "yesterday":
        return today - timedelta(days=1), today - timedelta(days=1)
    if name == "last7":
        return today - timedelta(days=7), today - timedelta(days=1)
    return today - timedelta(days=14), today - timedelta(days=8)


def _period_dates(periods, name, today):
    p = periods.get(name) if isinstance(periods, dict) else None
    if isinstance(p, dict):
        since = _parse_day(p.get("since"))
        until = _parse_day(p.get("until"))
        if since and until:
            return since, until
    return _default_dates(name, today)


def _row_for(periods, name):
    """Строка уровня account за период или None (нет строки / 'нет данных')."""
    p = periods.get(name) if isinstance(periods, dict) else None
    if not isinstance(p, dict):
        return None
    levels = p.get("levels")
    if not isinstance(levels, dict):
        return None
    acc = levels.get("account")
    if isinstance(acc, list) and acc and isinstance(acc[0], dict):
        return acc[0]
    return None


def _action(row, atype):
    for a in row.get("actions") or []:
        if isinstance(a, dict) and a.get("action_type") == atype:
            return _num(a.get("value"))
    return 0.0


def _metrics_from_row(row):
    return {
        "spend": _num(row.get("spend")),
        "impressions": _num(row.get("impressions")),
        "clicks": _num(row.get("inline_link_clicks")),
        "lpv": _action(row, LPV),
        "messaging": _action(row, MESSAGING),
        "lead": _action(row, LEAD),
    }


def _load_csv(csv_path):
    """Список (дата, строка) из CSV; файла нет — пустой список."""
    if not csv_path or not os.path.isfile(csv_path):
        return []
    out = []
    with open(csv_path, encoding="utf-8", newline="") as fh:
        for row in csv.DictReader(fh):
            d = _parse_day(row.get("date_start"))
            if d is not None:
                out.append((d, row))
    return out


def _csv_metrics(rows, since, until):
    """Сумма строк периода из CSV или None, если строк в периоде нет."""
    if not rows:
        return None
    max_day = max(d for d, _ in rows)
    if max_day < until:
        return None
    period_rows = [r for d, r in rows if since <= d <= until]
    if not period_rows:
        return None
    m = {"spend": 0.0, "impressions": 0.0, "clicks": 0.0, "lpv": 0.0, "messaging": 0.0, "lead": 0.0}
    for r in period_rows:
        m["spend"] += _num(r.get("spend"))
        m["impressions"] += _num(r.get("impressions"))
        m["clicks"] += _num(r.get("inline_link_clicks"))
        for k, col in CSV_ACTIONS.items():
            m[k] += _num(r.get(col))
    return m


def _div(a, b):
    if a is None or b is None or b == 0:
        return None
    return a / b


def _pct(last, prev):
    if last is None or prev is None or prev == 0:
        return None
    return (last - prev) / prev * 100


def _money(x):
    return "нет данных" if x is None else f"{x:.2f}"


def _count(x):
    return "нет данных" if x is None else f"{int(round(x))}"


def _change(x):
    return "нет данных" if x is None else f"{x:+.1f}%"


def _fmt_date(d):
    return d.strftime("%d.%m.%Y")


# action из metrics -> название нашей строки таблицы и ключ значения
BY_TYPE_ROW = {
    MESSAGING: ("Цена переписки", "cpl_msg"),
    LEAD: ("Цена лида", "cpl_lead"),
    "offsite_conversion.fb_pixel_lead": ("Цена лида", "cpl_lead"),
    LPV: ("Цена LPV", "cpl_lpv"),
}
FB_LEAD = "offsite_conversion.fb_pixel_lead"
FB_LEAD_NOTE = " Сторож считает лиды пикселя, здесь все лиды Meta."


def _float_or_none(x):
    if isinstance(x, bool) or not isinstance(x, (int, float, str)):
        return None
    try:
        v = float(x)
    except ValueError:
        return None
    if math.isnan(v) or math.isinf(v):
        return None
    return v


def _by_type(metrics_acc):
    res = metrics_acc.get("results") if isinstance(metrics_acc, dict) else None
    return res.get("by_type") if isinstance(res, dict) else None


def _price_notes(by_type, values, currency):
    """Пояснения, почему цена сторожа (по активным группам) отличается от нашей (весь расход)."""
    if not isinstance(by_type, dict):
        return []
    total = values["last7"]["spend"]
    notes = []
    for rec in by_type.values():
        if not isinstance(rec, dict):
            continue
        action = rec.get("action")
        if not isinstance(action, str) or action not in BY_TYPE_ROW:
            continue
        label, key = BY_TYPE_ROW[action]
        cost = _float_or_none(rec.get("cost"))
        spend = _float_or_none(rec.get("spend"))
        ours = values["last7"][key]
        if cost is None or spend is None or ours is None or total is None:
            continue
        if abs(ours - cost) <= 0.01:
            continue
        note = (
            f"{label} за 7 дней: {ours:.2f} {currency} — по всему расходу кабинета ({total:.2f}). "
            f"В сводке сторожа {cost:.2f} {currency} — только по активным сейчас группам "
            f"с этой целью (расход {spend:.2f} из {total:.2f})."
        )
        if action == FB_LEAD:
            note += FB_LEAD_NOTE
        notes.append(note)
    return notes


def build_cifry(client, currency, metrics_acc, csv_path, today, fb_transitions):
    """Возвращает (text, data). today — datetime.date по Киеву; период today не используется."""
    periods_src = (metrics_acc or {}).get("periods") if isinstance(metrics_acc, dict) else None
    csv_rows = _load_csv(csv_path)

    dates = {}
    values = {}
    from_csv = []
    for name in PERIODS:
        since, until = _period_dates(periods_src, name, today)
        dates[name] = (since, until)
        row = _row_for(periods_src, name)
        if row is not None:
            m = _metrics_from_row(row)
        else:
            m = _csv_metrics(csv_rows, since, until)
            if m is not None:
                from_csv.append(PERIOD_TITLE[name])
        if m is None:
            vals = {k: None for k in ("spend", "impressions", "clicks", "lpv", "messaging", "lead")}
        else:
            vals = dict(m)
        fb = None
        if fb_transitions and vals["clicks"] is not None and vals["lpv"] is not None:
            fb = vals["clicks"] - vals["lpv"]
            if fb < 0:
                fb = None
        vals["fb"] = fb
        vals["cpl_lpv"] = _div(vals["spend"], vals["lpv"])
        vals["cpl_msg"] = _div(vals["spend"], vals["messaging"])
        vals["cpl_lead"] = _div(vals["spend"], vals["lead"])
        values[name] = vals

    rows_def = [
        ("Расход", "spend", "money"),
        ("Показы", "impressions", "count"),
        ("Клики по ссылке", "clicks", "count"),
        ("Переходы на сайт (LPV)", "lpv", "count"),
        ("Переписки", "messaging", "count"),
        ("Лиды", "lead", "count"),
        ("Цена LPV", "cpl_lpv", "money"),
        ("Цена переписки", "cpl_msg", "money"),
        ("Цена лида", "cpl_lead", "money"),
    ]
    if fb_transitions:
        rows_def.append(("Переходы на страницу Facebook", "fb", "count"))

    fmt = {"money": _money, "count": _count}
    lines = [f"# Цифры: {client}", ""]
    yd = dates["yesterday"][0]
    l7 = dates["last7"]
    p7 = dates["prev7"]
    lines.append(
        f"Валюта: {currency}. Вчера: {_fmt_date(yd)}. "
        f"7 дней: {_fmt_date(l7[0])}–{_fmt_date(l7[1])}. "
        f"Предыдущие 7: {_fmt_date(p7[0])}–{_fmt_date(p7[1])}. "
        "Сегодняшний неполный день не входит."
    )
    lines.append("")
    lines.append("| Показатель | Вчера | 7 дней | Пред. 7 дней | Изменение |")
    lines.append("|---|---|---|---|---|")
    for label, key, kind in rows_def:
        f = fmt[kind]
        yv = values["yesterday"][key]
        lv = values["last7"][key]
        pv = values["prev7"][key]
        lines.append(f"| {label} | {f(yv)} | {f(lv)} | {f(pv)} | {_change(_pct(lv, pv))} |")
    lines.extend(_price_notes(_by_type(metrics_acc), values, currency))
    if from_csv:
        lines.append("")
        lines.append(f"Из CSV-выгрузки (нет строки в metrics): {', '.join(from_csv)}.")
    text = "\n".join(lines) + "\n"

    spend_v = values["last7"]["spend"], values["prev7"]["spend"]
    data = {
        "spend": {
            "last7": spend_v[0],
            "prev7": spend_v[1],
            "change": _pct(spend_v[0], spend_v[1]),
        },
        "costs": {},
    }
    cost_map = {"LPV": "cpl_lpv", "переписка": "cpl_msg", "лид": "cpl_lead"}
    for label, key in cost_map.items():
        vals = [values[p][key] for p in PERIODS]
        if all(v is None for v in vals):
            continue
        lv = values["last7"][key]
        pv = values["prev7"][key]
        data["costs"][label] = {
            "yesterday": vals[0],
            "last7": lv,
            "prev7": pv,
            "change": _pct(lv, pv),
        }
    return text, data
