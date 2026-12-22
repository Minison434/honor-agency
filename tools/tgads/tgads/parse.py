"""Разбор текстов кабинета. Деньги — целые центы, без float."""
import re
from decimal import Decimal

STATUSES = ("Active", "Stopped", "On Hold", "In Review", "Declined")

_MONEY_RE = re.compile(r"\d+(?:\.\d{1,5})?")
_BALANCE_RE = re.compile(r"Budget:\s*€\s*([\d,]+(?:\.\d+)?)")
_AD_ID_RE = re.compile(r"/account/ad/(\d+)")


def parse_money(text):
    """'€1,234.56' -> 123456; '€4.88432' -> 488 (центы режутся вниз); '€0.00' -> 0.

    0-5 знаков после точки. 6+ знаков или мусор/пусто/'–' -> None. Без float.
    """
    if not isinstance(text, str):
        return None
    cleaned = re.sub(r"[\s,€]", "", text)
    if not _MONEY_RE.fullmatch(cleaned):
        return None
    return int(Decimal(cleaned) * 100)


def parse_int(text):
    """'12,000' -> 12000; '0' -> 0; '–'/пусто -> None."""
    if not isinstance(text, str):
        return None
    cleaned = re.sub(r"[\s,]", "", text)
    if not cleaned.isdigit():
        return None
    return int(cleaned)


def parse_balance(text):
    """Центы баланса из строки 'Budget: €...' или None."""
    m = _BALANCE_RE.search(text or "")
    if not m:
        return None
    return parse_money(m.group(1))


def parse_row(text, href):
    """innerText строки таблицы + href -> dict объявления. Нет id/статуса/даты -> ValueError."""
    m = _AD_ID_RE.search(href or "")
    if not m:
        raise ValueError(f"нет ad_id в href: {href!r}")
    ad_id = int(m.group(1))

    tokens = [t.strip() for t in re.split(r"[\n\t]+", text or "")]
    tokens = [t for t in tokens if t]
    if len(tokens) < 6:
        raise ValueError(f"мало токенов в строке: {len(tokens)}")

    name = tokens[0]
    link = tokens[1]
    views = parse_int(tokens[2])
    actions = parse_int(tokens[3])
    cpm_cents = parse_money(tokens[4])
    remaining_cents = parse_money(tokens[5])

    i = 6
    daily_cents = None
    if i < len(tokens) and tokens[i].startswith("€"):
        daily_cents = parse_money(tokens[i])
        i += 1

    j = next((k for k in range(i, len(tokens)) if tokens[k] in STATUSES), None)
    if j is None:
        raise ValueError("нет статуса в строке")
    goal = " / ".join(tokens[i:j])

    if j + 1 >= len(tokens):
        raise ValueError("нет даты в строке")
    status = tokens[j]
    date = tokens[j + 1]

    return {
        "ad_id": ad_id,
        "name": name,
        "link": link,
        "views": views,
        "actions": actions,
        "cpm_cents": cpm_cents,
        "remaining_cents": remaining_cents,
        "daily_cents": daily_cents,
        "goal": goal,
        "status": status,
        "date": date,
    }
