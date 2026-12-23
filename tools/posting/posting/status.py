"""status.md и атомарная запись файлов. Без токенов, подписей, approved_by и тел ответов."""

import os
from datetime import datetime
from zoneinfo import ZoneInfo

KYIV = ZoneInfo("Europe/Kyiv")
LABEL = {
    "intent": "в процессе",
    "container": "в процессе",
    "publish_intent": "в процессе",
    "done": "опубликовано",
    "failed": "ошибка, повтор",
    "blocked": "заблокировано",
    "skipped": "пропущено",
}


def atomic_write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(text.encode("utf-8"))
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def kyiv(dt):
    return dt.astimezone(KYIV).strftime("%Y-%m-%d %H:%M")


def render(now, mode, text, records, warnings=()):
    """records = None — журнал не читается. warnings — строки «нужен человек» (повтор id)."""
    lines = [
        "# Статус posting",
        "",
        "Запуск: {} (Киев)".format(kyiv(now)),
        "Режим: {}".format(mode or "—"),
        "Итог: {}".format(text or "—"),
        "",
        "## Посты",
        "",
    ]
    if records is None:
        lines.append("журнал не читается")
        records = []
    elif not records:
        lines.append("записей нет")
    else:
        lines.append("| пост | площадка | состояние | время (Киев) | код |")
        lines.append("| --- | --- | --- | --- | --- |")
        last = {}
        for r in records:
            last[(r.get("post"), r.get("platform"))] = r
        for (post, plat), r in last.items():
            when = r.get("ts", "")
            try:
                when = kyiv(datetime.fromisoformat(when))
            except ValueError:
                when = ""
            code = r.get("code") if r.get("code") is not None else r.get("subcode")
            if code is None and r["event"] in ("failed", "blocked", "skipped"):
                code = r.get("reason")
            lines.append("| {} | {} | {} | {} | {} |".format(
                post, plat, LABEL.get(r["event"], r["event"]), when,
                "" if code is None else code))
    lines += ["", "## Нужен человек", ""]
    human = ["- " + w for w in warnings]
    if records:
        last = {}
        for r in records:
            last[(r.get("post"), r.get("platform"))] = r
        for (post, plat), r in last.items():
            if r["event"] in ("blocked", "skipped"):
                human.append("- {} {}: {}".format(post, plat, r.get("reason", "")))
    lines += human if human else ["нет"]
    return "\n".join(lines) + "\n"
