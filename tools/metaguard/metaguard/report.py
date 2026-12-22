"""Сводка по кабинетам (русский текст) и расчёт результатов по группам."""

import re
from datetime import timezone

from metaguard import checks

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

MESSAGING = "onsite_conversion.messaging_conversation_started_7d"
PIXEL_TYPES = {
    "LEAD": ("offsite_conversion.fb_pixel_lead", "лиды с пикселя"),
    "PURCHASE": ("offsite_conversion.fb_pixel_purchase", "покупки с пикселя"),
    "COMPLETE_REGISTRATION": ("offsite_conversion.fb_pixel_complete_registration", "регистрации с пикселя"),
}
GOAL_TYPES = {
    "LEAD_GENERATION": ("lead", "лиды"),
    "QUALITY_LEAD": ("lead", "лиды"),
    "LINK_CLICKS": ("link_click", "клики по ссылке"),
    "LANDING_PAGE_VIEWS": ("landing_page_view", "просмотры лендинга"),
}
NO_DATA = "нет данных"
PROFILE_GOALS = ("PROFILE_VISIT", "VISIT_INSTAGRAM_PROFILE")
PROFILE_LABEL = "визиты в профиль"
PROFILE_NOTE = "цель: визиты в профиль, переписки Meta не считает"
WATCH_TAIL = " — проверить завтра"


def _one(s):
    return re.sub(r"[\r\n]+", " ", str(s))


def _d(s):
    try:
        y, m, d = str(s).split("-")
        return f"{d}.{m}.{y}"
    except ValueError:
        return str(s)


def _range(bundle, key):
    dates = (bundle.get("dates") or {}).get(key) or {}
    if not dates.get("since") or not dates.get("until"):
        return NO_DATA
    return f"{_d(dates['since'])}–{_d(dates['until'])}"


def _num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return 0.0


def _fmt_num(v):
    if float(v).is_integer():
        return str(int(v))
    return f"{v:g}"


def _goal_type(adset):
    goal = adset.get("optimization_goal")
    if goal == "CONVERSATIONS":
        return (MESSAGING, "переписки")
    if goal in ("OFFSITE_CONVERSIONS", "VALUE"):
        cet = (adset.get("promoted_object") or {}).get("custom_event_type")
        return PIXEL_TYPES.get(cet)
    return GOAL_TYPES.get(goal)


def _rows(bundle, period, level):
    per = (bundle.get("insights") or {}).get(period) or {}
    rows = per.get(level)
    return rows if isinstance(rows, list) else None


def results_by_adset(bundle):
    """Результаты активных групп за last7: список словарей по каждой группе."""
    out = []
    rows = _rows(bundle, "last7", "adset")
    for a in bundle.get("adsets") or []:
        if not isinstance(a, dict) or a.get("effective_status") not in checks.ACTIVE:
            continue
        rec = {"adset_id": a.get("id"), "adset_name": a.get("name"),
               "action": None, "label": None, "results": None, "spend": None, "cost": None}
        if a.get("optimization_goal") in PROFILE_GOALS:
            rec["label"] = PROFILE_LABEL
            out.append(rec)
            continue
        typ = _goal_type(a)
        row = None
        if rows is not None:
            row = next((r for r in rows if isinstance(r, dict) and r.get("adset_id") == a.get("id")), None)
        if typ is not None and row is not None:
            action, label = typ
            rec["action"], rec["label"] = action, label
            total = 0.0
            for act in row.get("actions") or []:
                if isinstance(act, dict) and act.get("action_type") == action:
                    total += _num(act.get("value"))
            rec["results"] = total
            rec["spend"] = _num(row.get("spend"))
            rec["cost"] = rec["spend"] / total if total > 0 else None
        elif typ is not None:
            rec["action"], rec["label"] = typ
        out.append(rec)
    return out


def _spend_sum(rows):
    if not rows:
        return None
    return sum(_num(r.get("spend")) for r in rows if isinstance(r, dict))


def _money(x, cur):
    return f"{x:.2f} {cur}"


# Порядок проверок внутри одной серьёзности; collect всегда первым, остальные — в порядке появления.
PRIORITY = ["collect", "config", "pixel_no_events", "disapproved", "advantage", "audience_network",
            "outside_age", "outside_geo", "outside_platform", "enhancements", "spend_change", "no_impressions"]


def _signals(findings, key):
    """Список (check, строка) по группам alarm/warn в порядке показа."""
    groups = {}
    order = []
    for f in findings:
        if f.get("severity") not in ("alarm", "warn"):
            continue
        k = (f.get("check"), f.get("severity"))
        if k not in groups:
            groups[k] = []
            order.append(k)
        groups[k].append(f)
    def rank(k):
        idx = PRIORITY.index(k[0]) if k[0] in PRIORITY else len(PRIORITY)
        return (0 if k[0] == "collect" else 1, 0 if k[1] == "alarm" else 1, idx)
    order.sort(key=rank)
    out = []
    for k in order:
        items = groups[k]
        first = items[0]
        prefix = "ТРЕВОГА" if k[1] == "alarm" else "ВНИМАНИЕ"
        name = CHECK_NAMES.get(k[0], k[0])
        obj = _one(first.get("object_name") or key)
        if k[0] == "enhancements":
            count = len(first.get("items") or [])
        else:
            count = len(items)
        out.append((k[0], f"{prefix}: {name} ({count}): {obj}: {_one(first.get('fact'))}"))
    return out


def _unchecked_tail(findings):
    """Хвост «Не проверено» для info-находок: автоулучшения кабинета и пиксель."""
    enh = pix = None
    pix_n = 0
    for f in findings:
        if f.get("severity") != "info":
            continue
        check = f.get("check")
        if check == "enhancements" and f.get("object_type") == "account":
            if enh is None:
                enh = _one(f.get("fact"))
        elif check == "pixel_no_events":
            pix_n += 1
            if pix is None:
                pix = _one(f.get("fact"))
    parts = []
    if enh is not None:
        parts.append(enh)
    if pix is not None:
        parts.append(f"{pix} (групп: {pix_n})")
    if not parts:
        return ""
    return " Не проверено: " + "; ".join(parts)


def _signal_lines(findings, key):
    sig = _signals(findings, key)
    if not sig:
        lines = ["Тревог нет."]
    elif len(sig) > 3:
        hidden = []
        for check, _ in sig[3:]:
            name = CHECK_NAMES.get(check, check)
            if name not in hidden:
                hidden.append(name)
        lines = [ln for _, ln in sig[:3]]
        lines[2] += f"; ещё: {', '.join(hidden)} (см. guard.json)"
    else:
        lines = [ln for _, ln in sig]
    tail = _unchecked_tail(findings)
    if tail:
        if not lines[-1].endswith("."):
            lines[-1] += "."
        lines[-1] += tail
    return lines


def _results_lines(bundle, adsets_res):
    dates = _range(bundle, "last7")
    has_profile = any(r["label"] == PROFILE_LABEL for r in adsets_res)
    if not any(r["results"] is not None for r in adsets_res):
        if has_profile:
            return f"Результаты за {dates}: {PROFILE_NOTE}."
        return f"Результаты за {dates}: {NO_DATA}."
    cur = bundle.get("currency") or ""
    by_label = {}
    for r in adsets_res:
        if r["results"] is None:
            continue
        slot = by_label.setdefault(r["label"], {"results": 0.0, "spend": 0.0})
        slot["results"] += r["results"]
        slot["spend"] += r["spend"]
    parts = []
    for label, slot in by_label.items():
        if slot["results"] > 0:
            parts.append(f"{label} {_fmt_num(slot['results'])} (цена {slot['spend'] / slot['results']:.2f} {cur})")
        else:
            parts.append(f"{label} {_fmt_num(slot['results'])} (цена не считается)")
    if has_profile:
        parts.append(PROFILE_NOTE)
    return f"Результаты за {dates} по счётчику Meta: " + "; ".join(parts) + "."


def _spend_line(bundle):
    cur = bundle.get("currency") or ""
    cur_rows = _rows(bundle, "last7", "account")
    prev_rows = _rows(bundle, "prev7", "account")
    yes_rows = _rows(bundle, "yesterday", "account")
    x = _spend_sum(cur_rows)
    y = _spend_sum(prev_rows)
    w = _spend_sum(yes_rows)
    x_txt = _money(x, cur) if x is not None else NO_DATA
    y_txt = _money(y, cur) if y is not None else NO_DATA
    pct = ""
    if x is not None and y is not None and y > 0:
        pct = f", {(x - y) / y * 100:+.1f}%"
    prev_range = _range(bundle, "prev7")
    yday = (bundle.get("dates") or {}).get("yesterday") or {}
    yday_d = _d(yday.get("since")) if yday.get("since") else NO_DATA
    w_txt = _money(w, cur) if w is not None else NO_DATA
    return (f"Расход {_range(bundle, 'last7')}: {x_txt} (прошлые 7 дней {prev_range}: "
            f"{y_txt}{pct}). Вчера {yday_d}: {w_txt}.")


def _today_line(bundle):
    cur = bundle.get("currency") or ""
    today = (bundle.get("dates") or {}).get("today") or {}
    day = _d(today.get("since")) if today.get("since") else NO_DATA
    x = _spend_sum(_rows(bundle, "today", "account"))
    txt = _money(x, cur) if x is not None else NO_DATA
    return f"Сегодня {day} (неполный день): {txt}."


def _account_block(key, acc, collected_at):
    bundle = acc.get("bundle") or {}
    cur = bundle.get("currency") or acc.get("currency") or ""
    head = f"## {key} — {cur} — {acc.get('action')}"
    watch = bool(acc.get("watch_only"))
    if bundle.get("failed"):
        errs = bundle.get("errors") or []
        msg = errs[0].get("message") if errs else "неизвестно"
        lines = [
            f"ТРЕВОГА: кабинет не снят: {_one(msg)}",
            "Расход: нет данных.",
            "Результаты: нет данных.",
        ]
        return [head] + [f"- {ln}" for ln in lines]
    lines = _signal_lines(acc.get("findings") or [], key)
    lines.append(_spend_line(bundle))
    lines.append(_results_lines(bundle, results_by_adset(bundle)))
    lines.append(_today_line(bundle))
    if watch:
        lines = [ln.replace(WATCH_TAIL, "") for ln in lines]
    return [head] + [f"- {_one(ln)}" for ln in lines]


def build_svodka(collected_at, accounts):
    """accounts: {key: {"action", "currency", "bundle", "findings"}}."""
    ts = collected_at.astimezone(timezone.utc).strftime("%d.%m.%Y %H:%M")
    out = [f"# Сводка по кабинетам, снято {ts} UTC", ""]
    for key, acc in accounts.items():
        out += _account_block(key, acc, collected_at)
        out.append("")
    return "\n".join(out).rstrip("\n") + "\n"
