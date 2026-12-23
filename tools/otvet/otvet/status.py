"""status.md рядом с config.json. Без текстов, имён и сырых id."""

import os
from datetime import timedelta

from .journal import parse_ts

DENIED_TEXT = "Meta не разрешает отвечать посторонним, нужна проверка приложения"
DENIED_HINT = "удалите data/denied после проверки"
FILE = "status.md"


def count_needs(records, now):
    """Нужен человек: unknown/failed или intent без исхода, за 7 дней, не снятые rate."""
    state = {}
    for rec in records:
        ev = rec["event"]
        mid = rec.get("mid")
        if ev == "intent":
            state[mid] = ("pending", parse_ts(rec["ts"]))
        elif ev == "sent":
            state[mid] = ("ok", parse_ts(rec["ts"]))
        elif ev in ("failed", "unknown"):
            state[mid] = ("bad", parse_ts(rec["ts"]))
        elif ev == "rate":
            state.pop(mid, None)
    return sum(1 for kind, ts in state.values()
               if kind in ("pending", "bad") and now - ts <= timedelta(days=7))


def count_sent_day(records, now):
    return sum(1 for rec in records
               if rec["event"] == "sent" and now - parse_ts(rec["ts"]) < timedelta(hours=24))


def build(live, records, now, waiting, stop, denied, pause_until):
    lines = [
        "# honor-otvet статус",
        "обновлено: {}".format(now.isoformat(timespec="seconds")),
        "live: {}".format("on" if live else "off"),
        "отправлено за 24 часа: {}".format(count_sent_day(records, now)),
        "ждёт человека: {}".format("не считали" if waiting is None else waiting),
        "нужен человек: {}".format(count_needs(records, now)),
    ]
    if pause_until is not None:
        lines.append("пауза до: {}".format(pause_until.isoformat(timespec="seconds")))
    if stop:
        lines.append("STOP: остановлено файлом STOP (live выключен)")
    if denied:
        lines.append(DENIED_TEXT)
        lines.append(DENIED_HINT)
    return "\n".join(lines) + "\n"


def write(cfg_dir, text):
    path = os.path.join(cfg_dir, FILE)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)
