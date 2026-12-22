"""Сегодняшняя сводка для владельца: одна страница, не больше 40 строк.

Обязательные строки (заголовки клиентов, «НЕ ПРОВЕРЕНО», раздел «Ждёт ответа», первые
ждущие просьбы и строка «остальные») не пропадают ни на одной ступени сокращения и при
обрезке. Пропадают только новости и хвост списка ждущих.
"""

from datetime import timedelta

from .common import KYIV
from .guard import CHECK_NAMES

MAX_LINES = 40
MAX_ERRORS = 5
MAX_ITEMS = 3
ITEM_LEN = 160
REQ_LEN = 100
WAIT_SHOWN = 8
WAIT_REQUIRED = 5
SROKI_DAYS = 3
SROKI_SHOWN = 5
TRUNC_MARK = "… обрезано, подробности в папках guard"
UNCHECKED_PREFIX = "- НЕ ПРОВЕРЕНО: "
VOICE_LINE = "- голосовых без текста: {n} (см. prosby.md)"
UNCLEAR_TAG = " [проект уточнить]"
WAIT_HEAD = "## Ждёт ответа: {n}"
WAIT_NONE = "## Ждёт ответа: нет"
WAIT_MORE = "- и ещё {n}, см. prosby.md"
OTHER_LINE = "- остальные просьбы (наши писали после или ответили): {m}"
ASIDE_LINE = "- без обращения к нам: {n} (см. prosby.md)"
SHARED_LINE = "- просьбы в общем чате {name}: см. prosby.md"

# (max_items, compact): полный вид -> сокращённый -> компактный
STAGES = (
    (MAX_ITEMS, False),
    (1, False),
    (0, True),
)


def _one(s):
    """Перевод строки в пробел, по краям пробелы убрать."""
    return " ".join(str(s).splitlines()).strip()


def _cut(s, n):
    s = _one(s)
    return s if len(s) <= n else s[: n - 1] + "…"


def _pct(x):
    return f"{x:+.0f}%"


def _deviations(data, deviation_pct):
    """Список фраз об отклонениях за 7 дней, по модулю больше порога."""
    if not isinstance(data, dict):
        return []
    out = []
    spend = data.get("spend")
    if isinstance(spend, dict) and spend.get("change") is not None:
        if abs(spend["change"]) > deviation_pct:
            out.append(f"расход {_pct(spend['change'])}")
    costs = data.get("costs")
    if isinstance(costs, dict):
        for label, rec in costs.items():
            if not isinstance(rec, dict) or rec.get("change") is None:
                continue
            if abs(rec["change"]) > deviation_pct:
                out.append(f"цена {label} {_pct(rec['change'])}")
    return out


def _files_suffix(c):
    out = c.get("out")
    return f" · файлы: {str(out).rstrip('/')}/" if out else ""


def _is_shared(r):
    return r.get("shared_with") is not None


def _shared_name(r):
    """«чат (a/b)» для просьбы из общего чата."""
    return f"{_one(r['chat'])} ({'/'.join(r['shared_with'])})"


def _req_key(r, client_key):
    """Ключ для дедупликации: один и тот же файл chat.md и номер сообщения."""
    if r.get("src") is not None and r.get("idx") is not None:
        return ("src", r["src"], r["idx"])
    return ("own", client_key, r["chat"], r["dt"], r["author"], r["text"])


def _main(c):
    """Просьбы клиента для счётчиков и ждущих: bucket main (нет ключа bucket — main)."""
    return [r for r in c.get("requests") or [] if r.get("bucket", "main") == "main"]


def _aside_count(clients):
    """Переписка без обращения к нам без повторов по ключу дедупа."""
    return len({_req_key(r, c["key"]) for c in clients for r in c.get("requests") or []
                if r.get("bucket") == "aside"})


def _text_groups(clients):
    """Текстовые просьбы всех клиентов без повторов: [[(client_key, запись), ...], ...]."""
    groups, order = {}, []
    for c in clients:
        for r in _main(c):
            if r.get("voice_only"):
                continue
            k = _req_key(r, c["key"])
            if k not in groups:
                groups[k] = []
                order.append(k)
            groups[k].append((c["key"], r))
    return [groups[k] for k in order]


def _unclear_tag(copies):
    """Метка «проект уточнить»: нет только когда ровно одна копия с unclear=False."""
    clear = sum(1 for _, r in copies if not r.get("unclear"))
    return clear != 1


def _voice_groups(clients):
    """Ждущие голосовые без текста: [(последняя запись чата, клиент, его записи чата)].

    Чат — по src (общий чат один раз). Берётся, только если статус последней голосовой waiting.
    """
    groups, order = {}, []
    for c in clients:
        for r in _main(c):
            if not r.get("voice_only"):
                continue
            k = ("src", r["src"]) if r.get("src") is not None else ("own", c["key"], r["chat"])
            if k not in groups:
                groups[k] = []
                order.append(k)
            groups[k].append((c["key"], r))
    out = []
    for k in order:
        items = groups[k]
        first = items[0][0]
        mine = [r for ck, r in items if ck == first]
        last = max(mine, key=lambda r: (r["dt"], r.get("idx", 0)))
        if last.get("status") == "waiting":
            out.append((last, first, mine))
    out.sort(key=lambda g: g[0]["dt"])
    return out


def _wait_rows(clients):
    """Ждущие строки: (K, [(строка, обязательная)], число остальных).

    Сначала тексты, свежие первыми (меньше часов ожидания — выше; обязательные — первые WAIT_REQUIRED),
    потом голосовые по чатам по тому же правилу.
    K — число ждущих текстовых просьб без повторов.
    """
    texts = _text_groups(clients)
    waiting = [g for g in texts if g[0][1].get("status") == "waiting"]
    other = len(texts) - len(waiting)
    waiting.sort(key=lambda g: g[0][1]["dt"], reverse=True)
    waiting.sort(key=lambda g: g[0][1].get("wait_hours") or 0)
    rows = []
    for i, copies in enumerate(waiting):
        ck, r = copies[0]
        who = _shared_name(r) if _is_shared(r) else f"{ck} · {_one(r['chat'])}"
        tag = UNCLEAR_TAG if _unclear_tag(copies) else ""
        hours = r.get("wait_hours") or 0
        line = f"- {hours} ч · {who} · {_one(r['author'])}: {_cut(r['text'], REQ_LEN)}{tag}"
        rows.append((line, i < WAIT_REQUIRED))
    voices = _voice_groups(clients)
    voices.sort(key=lambda g: g[0]["dt"], reverse=True)
    voices.sort(key=lambda g: g[0].get("wait_hours") or 0)
    for last, ck, mine in voices:
        who = _shared_name(last) if _is_shared(last) else f"{ck} · {_one(last['chat'])}"
        hours = last.get("wait_hours") or 0
        rows.append((f"- {hours} ч · {who}: голосовых без текста: {len(mine)}", False))
    return len(waiting), rows, other


def _wait_lines(clients, hidden):
    """Раздел «Ждёт ответа»: [(строка, обязательная, 'w' для ждущей строки или None)].

    Показано не больше WAIT_SHOWN ждущих строк; hidden — сколько ждущих строк не показано (N в строке «и ещё»).
    """
    k, rows, other = _wait_rows(clients)
    lines = []
    if not rows:
        lines.append((WAIT_NONE, True, None))
    else:
        lines.append((WAIT_HEAD.format(n=k), True, None))
        lines += [(text, req, "w") for text, req in rows[:WAIT_SHOWN]]
        if hidden:
            lines.append((WAIT_MORE.format(n=hidden), True, None))
    if other:
        lines.append((OTHER_LINE.format(m=other), True, None))
    aside = _aside_count(clients)
    if aside:
        lines.append((ASIDE_LINE.format(n=aside), True, None))
    return lines


def _group_new(new):
    """Новые тревоги по (severity, check): [(key, [items])]. alarm раньше warn, внутри PRIORITY."""
    groups = {}
    for it in new:
        groups.setdefault((it.get("severity"), it.get("check")), []).append(it)

    def rank(key):
        sev, check = key
        sev_rank = SEV_ORDER.index(sev) if sev in SEV_ORDER else len(SEV_ORDER)
        prio = PRIORITY.index(check) if check in PRIORITY else len(PRIORITY)
        return (sev_rank, prio)

    # sorted стабильна: неизвестные checks остаются в порядке появления
    return sorted(groups.items(), key=lambda kv: rank(kv[0]))


SEV_ORDER = ("alarm", "warn")
PRIORITY = ["collect", "config", "pixel_no_events", "disapproved", "advantage",
            "audience_network", "outside_age", "outside_geo", "outside_platform",
            "enhancements", "spend_change", "no_impressions"]


def _group_line(items):
    first = items[0]
    check = first.get("check")
    name = CHECK_NAMES.get(check, check)
    n = len(items)
    if n == 1:
        line = f"- новая: {name} · {first.get('name')}: {first.get('fact')}"
    else:
        line = f"- новая: {name} ({n}): {first.get('name')}: {first.get('fact')}"
    return _cut(line, ITEM_LEN)


def _pick_groups(groups, max_items):
    """Индексы показанных групп (не больше max_items) и скрытых. Отклонённые объявления показываются всегда."""
    shown = list(range(min(max_items, len(groups))))
    dis = next((i for i in range(len(shown), len(groups))
                if groups[i][0][1] == "disapproved"), None)
    if dis is not None:
        shown = shown[:-1] + [dis] if shown else [dis]
    hidden = [i for i in range(len(groups)) if i not in shown]
    return shown, hidden


def _client_lines(c, stage, deviation_pct):
    """[(строка, обязательная)] для клиента. Заголовок и «НЕ ПРОВЕРЕНО» обязательны."""
    max_items, compact = stage
    base = f"## {c['key']} — {c['mode']}"
    suffix = _files_suffix(c)
    all_reqs = _main(c)
    text_reqs = [r for r in all_reqs if not r.get("voice_only")]
    own_text = [r for r in text_reqs if not _is_shared(r)]
    own_voice = sum(1 for r in all_reqs if r.get("voice_only") and not _is_shared(r))
    shared = [r for r in all_reqs if _is_shared(r)]
    items = c.get("items") or []
    new = [it for it in items if it.get("status") == "НОВАЯ"]
    cont = [it for it in items if it.get("status") == "ПРОДОЛЖАЕТСЯ"]
    devs = _deviations(c.get("data"), deviation_pct)
    unchecked = list(c.get("unchecked") or [])
    has_news = bool(new or cont or all_reqs or devs)
    if not unchecked and not has_news:
        return [(f"{base}: без новостей{suffix}", True)]

    parts = []
    if new:
        parts.append(f"новых тревог {len(new)}")
    if cont:
        parts.append(f"продолжаются {len(cont)}")
    if text_reqs:
        parts.append(f"просьб {len(text_reqs)}")
    head = base
    if compact and parts:
        head += ": " + ", ".join(parts)
    lines = [(head + suffix, True)]
    if unchecked:
        lines.append((UNCHECKED_PREFIX + "; ".join(unchecked), True))

    news = []
    if not compact:
        groups = _group_new(new)
        shown, hidden = _pick_groups(groups, max_items)
        for i in shown:
            news.append(_group_line(groups[i][1]))
        hidden_n = sum(len(groups[i][1]) for i in hidden)
        if hidden_n:
            news.append(f"- ещё новых: {hidden_n}")
        if cont:
            news.append(f"- продолжаются: {len(cont)}")
    own_waiting = sum(1 for r in own_text if r.get("status") == "waiting")
    own_other = len(own_text) - own_waiting
    req_parts = []
    if own_waiting:
        req_parts.append(f"ждут ответа {own_waiting} (см. выше)")
    if own_other:
        req_parts.append(f"остальные {own_other}")
    if req_parts:
        news.append("- просьбы: " + ", ".join(req_parts))
    labels = {}
    for r in shared:
        labels[_shared_name(r)] = True
    news.extend(SHARED_LINE.format(name=name) for name in labels)
    if own_voice:
        news.append(VOICE_LINE.format(n=own_voice))
    if devs:
        news.append("- отклонение за 7 дней: " + ", ".join(devs))
    lines += [(line, False) for line in news]
    return lines


def _header(today, now):
    local = now.astimezone(KYIV)
    return f"# Сегодня {today:%d.%m.%Y} (время Киев, собрано {local:%H:%M})"


def _errors_lines(errors):
    if not errors:
        return []
    lines = ["## Ошибки сбора"]
    for e in errors[:MAX_ERRORS]:
        lines.append(_cut("- " + e, ITEM_LEN))
    if len(errors) > MAX_ERRORS:
        lines.append(f"- ещё {len(errors) - MAX_ERRORS}")
    return lines


def _sroki_lines(today, sroki_items):
    end = today + timedelta(days=SROKI_DAYS)
    rows = [it for it in sroki_items or [] if today <= it["date"] <= end]
    lines = ["## Сроки на 3 дня"]
    if not rows:
        lines.append("- нет")
    for it in rows[:SROKI_SHOWN]:
        lines.append(_cut(f"- {it['date']:%d.%m} · {it['client']} · {it['text']}", ITEM_LEN))
    if len(rows) > SROKI_SHOWN:
        lines.append(f"- ещё {len(rows) - SROKI_SHOWN} (см. sroki.md)")
    return lines


def _t3(line):
    return line if len(line) == 3 else (line[0], line[1], None)


def _assemble(today, now, clients, errors, stale, sroki_items, stage, deviation_pct, wait):
    """[(строка, обязательная, вид)] целиком для одной ступени."""
    lines = [(_header(today, now), True, None)]
    lines += [(line, False, None) for line in _errors_lines(errors)]
    if stale:
        lines.append(("## Старые данные", False, None))
        lines += [("- " + _one(s), False, None) for s in stale]
    lines += wait
    lines += [(line, False, None) for line in _sroki_lines(today, sroki_items)]
    for c in clients:
        lines += [_t3(x) for x in _client_lines(c, stage, deviation_pct)]
    return lines


def _fit(lines):
    """Не больше MAX_LINES строк. Убираются необязательные строки, с конца; в конце TRUNC_MARK.

    Возвращает (строки, сколько ждущих строк выброшено).
    """
    if len(lines) <= MAX_LINES:
        return [t[0] for t in lines], 0
    kept = list(lines)
    dropped = 0
    i = len(kept) - 1
    while len(kept) > MAX_LINES - 1 and i >= 0:
        if not kept[i][1]:
            if kept[i][2] == "w":
                dropped += 1
            del kept[i]
        i -= 1
    return [t[0] for t in kept] + [TRUNC_MARK], dropped


def _pick(now, today, clients, errors, stale, sroki_items, deviation_pct, hidden):
    wait = _wait_lines(clients, hidden)
    lines = []
    for stage in STAGES:
        lines = _assemble(today, now, clients, errors, stale, sroki_items, stage, deviation_pct, wait)
        if len(lines) <= MAX_LINES:
            break
    return lines


def build_svodka(now, today, clients, errors, stale, sroki_items, deviation_pct):
    """Текст сводки. now — aware UTC, today — дата по Киеву. Не больше MAX_LINES строк.

    N в строке «и ещё» = ждущие строки, не показанные по WAIT_SHOWN, плюс выброшенные при обрезке.
    Выброс зависит от N (строка «и ещё» обязательная), поэтому пересчёт до совпадения.
    """
    _, rows, _ = _wait_rows(clients)
    base = max(0, len(rows) - WAIT_SHOWN)
    hidden = base
    for _ in range(5):
        lines = _pick(now, today, clients, errors, stale, sroki_items, deviation_pct, hidden)
        out, dropped = _fit(lines)
        if base + dropped == hidden:
            break
        hidden = base + dropped
    return "\n".join(out) + "\n"
