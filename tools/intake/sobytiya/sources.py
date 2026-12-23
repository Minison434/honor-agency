"""Разбор файлов honor-bridge: trevogi.md, prosby.md, sroki.md.

Формат взят из honor_bridge/guard.py, prosby.py, sroki.py. Файлы делятся только по '\\n':
прочие «переносы строк» внутри чужого текста не должны создавать новые строки.
"""

import hashlib
import os
import re
import stat
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from .text import clean, norm, short

KYIV = ZoneInfo("Europe/Kyiv")
MAX_BYTES = 2 * 1024 * 1024

ALARM_RE = re.compile(
    r"^- (?P<status>новая|продолжается с \S+|не проверена с \S+) · (?P<sev>[^·]+?)"
    r" · (?P<check>[^·]+?) · (?P<rest>.*)$",
    re.IGNORECASE,
)
ALARM_DATE_RE = re.compile(r"^# Тревоги: .*\(данные сторожа (\d{2}\.\d{2}\.\d{4})\)")
SECTION_RE = re.compile(r"не удалось получить (.+?):")
# Начала всех фактов из honor-metaguard (metaguard/checks.py, main.py). Имя объекта само может
# содержать «: » («Promo: зима»), поэтому факт ищется по своему началу.
FACT_RE = re.compile(
    r": (?=advantage_audience|расход |нарушения нет|настройку меняли |включены у |неизвестно: "
    r"|площадки не заданы|Audience Network: |событие не сопоставлено|нет данных по пикселю "
    r"|группа учится на |новая кампания: |мало дней для сравнения|был расход |средний расход "
    r"|показов за |в активной группе |объявление отклонено|ошибки: |частота \d|новый среди активных"
    r"|больше не среди активных|[A-Za-z_][\w.\[\]]*: было |валюта |пояс |не удалось получить )"
)
ASK_RE = re.compile(
    r"^- (?P<time>\d{2}\.\d{2} \d{2}:\d{2}) · (?P<chat>.+?) · (?P<author>.+?): .*"
    r" — ЖДЁТ ОТВЕТА \d+ ч$"
)
VOICE_RE = re.compile(
    r"^- (?P<chat>.+?): голосовых без текста: \d+, последнее (?P<time>\d{2}\.\d{2} \d{2}:\d{2})"
    r".* — ЖДЁТ ОТВЕТА \d+ ч$"
)
SROK_RE = re.compile(r"^- (?P<day>\d{2}\.\d{2}) · (?P<client>[^·]+?) · (?P<text>.*)$")


@dataclass
class Event:
    kind: str  # sroki | prosby | trevogi
    client: str
    key: str
    line: str  # уже очищенная и обрезанная
    path: str
    day: str = ""  # для сроков: ГГГГ-ММ-ДД
    base: str = ""  # для тревог: ключ без номера повтора


def make_key(client, kind, *parts):
    raw = "\0".join(norm(p) for p in parts)
    return f"{client}:{kind}:{hashlib.sha256(raw.encode('utf-8')).hexdigest()[:20]}"


def read_file(path, limit=MAX_BYTES):
    """(список строк, время изменения) или None, если файла нет. Симлинки не читаем."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except (FileNotFoundError, NotADirectoryError):
        return None
    with os.fdopen(fd, "rb") as fh:
        st = os.fstat(fh.fileno())
        if not stat.S_ISREG(st.st_mode):
            raise OSError("not a regular file")
        data = fh.read(limit + 1)
    if len(data) > limit:
        raise OSError("file too big")
    lines = [ln.rstrip("\r") for ln in data.decode("utf-8", errors="replace").split("\n")]
    return lines, datetime.fromtimestamp(st.st_mtime, timezone.utc)


def is_stale(mtime, data_day, now, hours):
    """Старше порога по времени файла или по дате данных (считаем от конца того дня по Киеву)."""
    limit = timedelta(hours=hours)
    if now - mtime > limit:
        return True
    if data_day is None:
        return False
    end = datetime.combine(data_day + timedelta(days=1), time(), KYIV)
    return now - end > limit


def data_day(lines):
    m = ALARM_DATE_RE.match(lines[0]) if lines else None
    if not m:
        return None
    try:
        return datetime.strptime(m.group(1), "%d.%m.%Y").date()
    except ValueError:
        return None


def split_object(rest):
    """(объект, факт). Незнакомый факт: объект вся строка без чисел, чтобы разные не склеились."""
    m = FACT_RE.search(rest)
    if m:
        return rest[:m.start()], rest[m.end():]
    return re.sub(r"\d+", "#", rest), rest


def parse_trevogi(lines, client, path):
    """[(Event, не_проверена)]. Разделы «Ушли» и «Из сводки сторожа» не читаются."""
    out = []
    section = ""
    for raw in lines:
        if raw.startswith("## "):
            section = raw[3:].strip()
            if section == "Из сводки сторожа":
                break
            continue
        if section not in ("Новые", "Продолжаются", "Не проверены"):
            continue
        m = ALARM_RE.match(raw)
        if not m:
            continue
        check = m["check"].strip()
        obj, fact = split_object(m["rest"])
        found = SECTION_RE.search(fact) if check == "ошибка сбора" else None
        key = make_key(client, "trevogi", clean(check), clean(obj),
                       clean(found.group(1)) if found else "")
        event = Event("trevogi", client, key, short(clean(raw)), path, base=key)
        out.append((event, m["status"].casefold().startswith("не проверена")))
    return out


def _year_of(stamp, today):
    """Год для «ДД.ММ ЧЧ:ММ» из прошлого: этот, а если выходит будущее, то прошлый."""
    day, month = int(stamp[0:2]), int(stamp[3:5])
    try:
        future = date(today.year, month, day) > today + timedelta(days=1)
    except ValueError:  # 29.02 в невисокосный год или мусор вместо даты
        future = True
    return today.year - 1 if future else today.year


def parse_prosby(lines, client, path, today):
    out = []
    for raw in lines:
        if raw.startswith("## "):
            break  # дальше переписка без обращения и «не похоже на просьбу»
        m = ASK_RE.match(raw)
        author = None
        if m:
            author = m["author"]
        else:
            m = VOICE_RE.match(raw)
            if not m:
                continue
        stamp = m["time"]
        key = make_key(client, "prosby", clean(m["chat"]),
                       clean(author) if author else "\x01voice",
                       f"{_year_of(stamp, today)} {stamp}")
        out.append(Event("prosby", client, key, short(clean(raw)), path))
    return out


def parse_sroki(lines, path, today):
    """Сроки на сегодня и завтра."""
    wanted = {f"{d:%d.%m}": d for d in (today, today + timedelta(days=1))}
    out = []
    for raw in lines:
        m = SROK_RE.match(raw)
        if not m or m["day"] not in wanted:
            continue
        client = m["client"].strip()
        day = wanted[m["day"]].isoformat()
        key = make_key(client, "sroki", day, clean(m["text"]))
        out.append(Event("sroki", clean(client), key, short(clean(raw)), path, day))
    return out
