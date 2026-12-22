"""Сроки: даты из просьб клиентов и ручных записей config, сводка на горизонт."""

import re
from datetime import date, datetime, timedelta

from honor_bridge.common import KYIV
from honor_bridge.prosby import sanitize

# "в 20-х числах", "у 10-х числах", "20х числах", "20-их числах", "в двадцатых числах"
DAY_TENS_RE = re.compile(r"(?<!\d)([123]0)-?(?:[хx]|их|ых)\s+числ", re.IGNORECASE)
DAY_WORD_RE = re.compile(r"(?<!\w)(двадцат|двадцят)\w*\s+числ", re.IGNORECASE)

# "до 25", "до 25-го", "до 25 числа", "до 25 декабря", "до 25.12", "до 25.12.2026"
UNTIL_RE = re.compile(
    r"(?<!\w)до\s+(\d{1,2})(?:\.(\d{1,2})(?:\.(\d{4}))?)?(?!\d)",
    re.IGNORECASE,
)
UNTIL_TAIL_RE = re.compile(
    r"(?:-го)?(?:[ \t]+(?:числа|числу))?(?:[ \t]+(\w+))?",
    re.IGNORECASE,
)
UNIT_RE = re.compile(
    r"[ \t]*(?:[%$€]|(?:год\w*|дн(?:і|я|ей|ів)|рок\w*|хв\w*|мин\w*|штук\w*|люд\w*|тис\w*|тыс\w*"
    r"|клієнт\w*|клиент\w*|заяв\w*|лід\w*|лид\w*|перепис\w*|відео|видео|крео\w*|фото"
    r"|варіант\w*|вариант\w*|кг|грн|usd|eur|лет|час|шт|осіб|человек|к)(?!\w))",
    re.IGNORECASE,
)
# перед "до N" стоит "з/с/от/від <число>" — это диапазон, не дата
RANGE_FROM_RE = re.compile(r"(?<!\w)(?:з|с|от|від)[ \t]+\d{1,2}(?::\d{2})?[ \t]*$", re.IGNORECASE)

MONTH_PREFIX = (
    ("січ", 1), ("лют", 2), ("берез", 3), ("квіт", 4), ("трав", 5), ("черв", 6),
    ("лип", 7), ("серп", 8), ("верес", 9), ("жовт", 10), ("листопад", 11), ("груд", 12),
    ("янв", 1), ("февр", 2), ("март", 3), ("апрел", 4), ("июн", 6), ("июл", 7),
    ("авг", 8), ("сент", 9), ("окт", 10), ("нояб", 11), ("декаб", 12),
)
MONTH_WHOLE = {"мая": 5, "май": 5}
MONTH_EN = (
    "january", "february", "march", "april", "may", "june", "july",
    "august", "september", "october", "november", "december",
)
for _i, _name in enumerate(MONTH_EN, start=1):
    MONTH_WHOLE[_name] = _i
    MONTH_WHOLE[_name[:3]] = _i

MONTH_RE = re.compile(
    r"(?<!\w)(?:(?:" + "|".join(s for s, _ in MONTH_PREFIX) + r")\w*"
    r"|(?:" + "|".join(sorted(MONTH_WHOLE, key=len, reverse=True)) + r")(?!\w))",
    re.IGNORECASE,
)
HORIZON_LIMIT_DAYS = 180


def _make(y, m, d):
    try:
        return date(y, m, d)
    except ValueError:
        return None


def _month_num(word):
    w = word.lower()
    if w in MONTH_WHOLE:
        return MONTH_WHOLE[w]
    for stem, num in MONTH_PREFIX:
        if w.startswith(stem):
            return num
    return None


def _named(msg, month, day, year=None):
    """Месяц назван: год сообщения; если дата раньше сообщения больше чем на 180 дней — год+1."""
    if year is not None:
        return _make(year, month, day)
    dt = _make(msg.year, month, day)
    if dt is None:
        return None
    if (msg - dt).days > HORIZON_LIMIT_DAYS:
        dt = _make(msg.year + 1, month, day)
    return dt


def _unnamed(msg, day):
    """Месяц не назван: месяц сообщения; если день раньше дня сообщения — следующий месяц."""
    if day < msg.day:
        month = msg.month % 12 + 1
        year = msg.year + (1 if msg.month == 12 else 0)
    else:
        month, year = msg.month, msg.year
    return _make(year, month, day)


def _months_in(text):
    out = []
    for m in MONTH_RE.finditer(text):
        num = _month_num(m.group(0))
        if num is not None:
            out.append((m.start(), m.end(), num))
    return out


def _tens_month(text, start, end, months):
    before = [x for x in months if x[1] <= start]
    if before:
        return before[-1][2]
    after = [x for x in months if x[0] >= end]
    if after:
        return after[0][2]
    return None


def extract_dates(text, msg_date):
    """Даты из текста: «в 20-х числах», «до N» / «до DD.MM». Без дублей, в порядке появления."""
    text = str(text)
    months = _months_in(text)
    found = []  # (позиция, дата)

    for m in DAY_TENS_RE.finditer(text):
        found.append((m.start(), int(m.group(1)), m.start(), m.end()))
    for m in DAY_WORD_RE.finditer(text):
        found.append((m.start(), 20, m.start(), m.end()))

    dates = []
    for pos, day, start, end in sorted(found, key=lambda x: x[0]):
        month = _tens_month(text, start, end, months)
        d = _named(msg_date, month, day) if month is not None else _unnamed(msg_date, day)
        if d is not None:
            dates.append((pos, d))

    for m in UNTIL_RE.finditer(text):
        pos = m.start()
        if RANGE_FROM_RE.search(text[:pos]):
            continue
        if m.group(2) is not None:
            day, mo = int(m.group(1)), int(m.group(2))
            if not 1 <= day <= 31 or not 1 <= mo <= 12:
                continue
            year = int(m.group(3)) if m.group(3) else None
            d = _named(msg_date, mo, day, year)
        else:
            day = int(m.group(1))
            if not 1 <= day <= 31:
                continue
            tail = text[m.end():]
            if UNIT_RE.match(tail):
                continue
            if re.match(r"[.,:]\d", tail):
                continue
            if re.match(r"-(?!го)", tail):
                continue
            tm = UNTIL_TAIL_RE.match(tail)
            word = tm.group(1) if tm else None
            month = _month_num(word) if word else None
            if month is not None:
                d = _named(msg_date, month, day)
            else:
                d = _unnamed(msg_date, day)
        if d is not None:
            dates.append((pos, d))

    result = []
    for _, d in sorted(dates, key=lambda x: x[0]):
        if d not in result:
            result.append(d)
    return result


def _manual_items(manual, today, end):
    items = []
    for el in manual or []:
        if not isinstance(el, dict):
            continue
        client, text = el.get("client"), el.get("text")
        if not isinstance(client, str) or not isinstance(text, str):
            continue
        if not client.strip() or not text.strip():
            continue
        if "date" in el:
            try:
                d = datetime.strptime(str(el["date"]), "%Y-%m-%d").date()
            except ValueError:
                continue
            if today <= d <= end:
                items.append({"date": d, "client": client, "text": text, "source": None})
        elif "day_of_month" in el:
            dom = el["day_of_month"]
            if isinstance(dom, bool) or not isinstance(dom, int) or not 1 <= dom <= 31:
                continue
            y, m = today.year, today.month
            while (y, m) <= (end.year, end.month):
                d = _make(y, m, dom)
                if d is not None and today <= d <= end:
                    items.append({"date": d, "client": client, "text": text, "source": None})
                m += 1
                if m > 12:
                    m, y = 1, y + 1
    return items


def _found_items(found_messages, today, end):
    items = []
    for msg in found_messages or []:
        client, chat = msg.get("client"), msg.get("chat")
        author, dt, text = msg.get("author"), msg.get("dt"), msg.get("text")
        if not isinstance(client, str) or not isinstance(text, str) or not isinstance(dt, datetime):
            continue
        local = dt.astimezone(KYIV)
        for d in extract_dates(text, local.date()):
            if today <= d <= end:
                items.append({
                    "date": d,
                    "client": client,
                    "text": "проверить: " + ("(проект уточнить) " if msg.get("unclear") else "")
                            + sanitize(text)[:200],
                    "source": f"{chat}, {author}, {local:%d.%m}",
                })
    return items


def build_sroki(manual, found_messages, today, horizon):
    """Сводка сроков на horizon дней. Возвращает (markdown, items)."""
    end = today + timedelta(days=horizon)
    raw = _manual_items(manual, today, end) + _found_items(found_messages, today, end)

    seen = set()
    items = []
    for it in sorted(raw, key=lambda x: x["date"]):
        key = (it["date"], it["client"], it["text"])
        if key in seen:
            continue
        seen.add(key)
        items.append(it)

    lines = [f"# Сроки на {horizon} дней", ""]
    if not items:
        lines.append("Сроков нет.")
    for it in items:
        line = f"- {it['date']:%d.%m} · {it['client']} · {it['text']}"
        if it["source"]:
            line += f" ({it['source']})"
        lines.append(line)
    return "\n".join(lines) + "\n", items
