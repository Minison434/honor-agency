"""Учёт заявок авто-очереди: data_dir/auto.queue.jsonl (ТЗ «заявка не молчит», раздел 2, п. 1–3, 8).

Только дозапись (fsync) под auto.lock. Строки:
  {"k":"seen","id","sha","at"}      — заявка замечена (T0 = самый ранний seen после последнего исхода);
  {"k":"outcome","id","sha","status","text","at"} — исход (один на заявку, закрывает её);
  {"k":"overdue","id","sha","at"}   — замена идёт больше 6 часов (одно сообщение);
  {"k":"sent","key"}               — сообщение по ключу ушло владельцу;
  {"k":"reason","id","sha","cat","text","at"} — запись за каждый запуск, где заявка разбиралась (одна строка на
      помеху; записи одного запуска имеют один at): cat "blocker" — мешающая причина (при приёмке или «выключено»,
      «остановлено», «не время замены»); cat "paperclip" / "noacc" — Paperclip не отвечает / приёмки нет;
      cat "aged" — приёмка старше 48 ч; cat "accepted" — приёмка была действующей в этом запуске.
  {"k":"repeat","id","sha","at","text"} — ответ на повторную подачу закрытого номера (одно сообщение);
  {"k":"fileseen","id","sha","mt","at"} / {"k":"gone","id","sha","at"} — закрытый файл замечен с временем
      изменения mt / пропал (для повторной подачи).
Закрытая пара (id, sha) — есть исход с этой парой когда-либо: заявка закрыта навсегда (states, closed_pairs).
Целые строки при битом хвосте переписываются, файл битой строки уходит в auto.queue.jsonl.bad-<время>.
"""
import json
import os
from datetime import datetime, timedelta, timezone

from metaexec import texts as TX

QUEUE_NAME = "auto.queue.jsonl"
DEADLINE = timedelta(hours=50)      # срок от T0 (первый seen после последнего исхода)
OVERDUE = timedelta(hours=6)        # замена начата и не закончена столько — одно сообщение
LEDGER_ID = "_ledger"               # id исхода для битой строки учёта (сообщение «Автомат:»)
REASON = "reason"
REASON_CATS = ("blocker", "paperclip", "noacc", "aged", "accepted")
NOACC_TEXT = "приёмки нет"
PAPERCLIP_TEXT = "Paperclip не отвечает"


def _path(data_dir):
    return os.path.join(data_dir, QUEUE_NAME)


def _dt(value):
    try:
        t = datetime.fromisoformat(value) if isinstance(value, str) and value else None
    except (TypeError, ValueError):
        return None
    if t is not None and t.tzinfo is None:
        t = t.replace(tzinfo=timezone.utc)
    return t


def _parse_line(raw):
    """dict из строки или None (битая строка, не объект)."""
    try:
        obj = json.loads(raw)
    except (ValueError, TypeError):
        return None
    return obj if isinstance(obj, dict) else None


def read(data_dir):
    """Только чтение: записи без битых строк, файл не трогаем."""
    try:
        with open(_path(data_dir), encoding="utf-8") as f:
            lines = f.read().splitlines()
    except FileNotFoundError:
        return []
    out = []
    for line in lines:
        obj = _parse_line(line)
        if obj is not None:
            out.append(obj)
    return out


def repair(data_dir, now):
    """Под замком: битые строки (включая оборванный хвост без \\n) — файл сохраняем в .bad-<время>,
    в основной файл переписываем целые строки как были. Возвращает имя файла битой копии или None."""
    path = _path(data_dir)
    try:
        with open(path, encoding="utf-8", newline="") as f:
            text = f.read()
    except FileNotFoundError:
        return None
    parts = text.splitlines(keepends=True)
    good, bad = [], 0
    for part in parts:
        if part.endswith("\n") and _parse_line(part.rstrip("\r\n")) is not None:
            good.append(part)
        else:
            bad += 1
    if bad == 0:
        return None
    name = "{}.bad-{}".format(QUEUE_NAME, now.strftime("%Y%m%dT%H%M%S%f"))
    with open(os.path.join(data_dir, name), "w", encoding="utf-8") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write("".join(good))
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)
    return name


def fsync_dir(path):
    """fsync каталога: после создания файла запись о нём должна пережить сбой питания."""
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def append(data_dir, rec):
    """Дозапись одной записи с fsync. Ошибку записи не глотаем (уйдёт в сбой диска).
    Файл создан этой записью — fsync каталога тоже."""
    path = _path(data_dir)
    created = not os.path.exists(path)
    lead = ""
    try:
        with open(path, "rb") as f:
            f.seek(0, os.SEEK_END)
            if f.tell() > 0:
                f.seek(-1, os.SEEK_END)
                if f.read(1) != b"\n":
                    lead = "\n"  # хвост без перевода строки: не склеиваем с новой записью
    except FileNotFoundError:
        pass
    line = lead + json.dumps(rec, ensure_ascii=False) + "\n"
    with open(path, "a", encoding="utf-8") as f:
        f.write(line)
        f.flush()
        os.fsync(f.fileno())
    if created:
        fsync_dir(data_dir)


def closed_pairs(recs):
    """Пары (id, sha) с исходом — когда-либо. Такая заявка закрыта навсегда (любой файл учёта)."""
    return {(r.get("id"), r.get("sha")) for r in recs
            if r.get("k") == "outcome" and isinstance(r.get("id"), str)}


def file_marks(recs):
    """Последняя отметка закрытого файла по паре (id, sha): {"k":"fileseen"|"gone", ...} (для повторной подачи)."""
    marks = {}
    for r in recs:
        if r.get("k") in ("fileseen", "gone") and isinstance(r.get("id"), str):
            marks[(r["id"], r.get("sha"))] = r
    return marks


def states(recs):
    """Состояние по id: {id: {"open", "sha", "t0", "shas", "overdue", "st_sha"}}.
    open — заявка без исхода; sha — последний замеченный; t0 — самый ранний seen после исхода;
    shas — замеченные шаги после исхода; overdue — отметка «замена больше 6 часов» есть;
    исход закрывает заявку: закрытая пара (id, sha) не открывается снова, новый sha — новая заявка."""
    st = {}
    closed = closed_pairs(recs)
    for r in recs:
        kind = r.get("k")
        pid = r.get("id")
        if not isinstance(pid, str):
            continue
        cur = st.get(pid)
        if kind == "outcome":
            st[pid] = {"open": False, "sha": r.get("sha"), "t0": None, "shas": set(), "overdue": False}
        elif kind == "overdue" and cur is not None and cur["open"]:
            cur["overdue"] = True
        elif kind == "seen":
            at = _dt(r.get("at"))
            sha = r.get("sha")
            if at is None or not isinstance(sha, str) or (pid, sha) in closed:
                continue
            if cur is None:
                cur = st[pid] = {"open": False, "sha": None, "t0": None, "shas": set(), "overdue": False}
            if not cur["open"]:
                if cur["sha"] == sha:  # тот же sha после исхода — уже сделано
                    continue
                cur.update(open=True, t0=at, shas=set(), overdue=False)
            cur["sha"] = sha
            cur["shas"].add(sha)
    return st


def sent_keys(recs):
    return {r.get("key") for r in recs if r.get("k") == "sent"}


def pending_messages(data_dir):
    """Исходы и «замена больше 6 часов» без отметки sent: [{"key","text","at"}] (только чтение)."""
    recs = read(data_dir)
    sent = sent_keys(recs)
    out = []
    for r in recs:
        if r.get("k") == "outcome":
            key = "outcome|{}|{}|{}".format(r.get("id"), r.get("sha"), r.get("at"))
        elif r.get("k") == "overdue":
            key = "overdue|{}|{}|{}".format(r.get("id"), r.get("sha"), r.get("at"))
        elif r.get("k") == "repeat":
            key = "repeat|{}|{}|{}".format(r.get("id"), r.get("sha"), r.get("at"))
        else:
            continue
        if key not in sent and isinstance(r.get("text"), str) and r["text"]:  # ТРЕВОГА: текста нет
            out.append({"key": key, "text": r["text"], "at": r.get("at")})
    return out


def waiting(data_dir):
    """Заявки без исхода: [{"id","t0","sha"}] (только чтение) — для срока и очереди alerts."""
    st = states(read(data_dir))
    return [{"id": pid, "t0": e["t0"], "sha": e["sha"]} for pid, e in sorted(st.items())
            if e["open"] and e["t0"] is not None]


def _runs(mine):
    """Записи причин одной заявки по запускам: список запусков по порядку (записи с одним at — один запуск)."""
    runs = []
    for r in mine:
        at = r.get("at")
        if runs and at is not None and runs[-1][0] == at:
            runs[-1][1].append(r)
        else:
            runs.append((at, [r]))
    return [recs for _at, recs in runs]


def _obstacle(run):
    """(cat, text) помехи запуска или None — запуск без помехи (приёмка была, замена дошла до разбора)."""
    obs = [r for r in run if r.get("cat") in ("blocker", "paperclip", "noacc", "aged")
           and isinstance(r.get("text"), str)]
    return (obs[-1]["cat"], obs[-1]["text"]) if obs else None


def _scan(runs, default):
    """С конца: последний запуск, который что-то говорит. Без помехи (приёмка была) — ACCEPTED_NO_REASON;
    «не время замены» (окно закрыто) пропускаем, ищем ближайший открытый запуск; приёмочные помехи
    (нет приёмки, Paperclip) окна не показывают — пропускаем. Ничего не нашли — default."""
    for run in reversed(runs):
        ob = _obstacle(run)
        if ob is None:
            if any(r.get("cat") == "accepted" for r in run):
                return TX.ACCEPTED_NO_REASON
            continue
        cat, text = ob
        if cat == "blocker" and text != TX.WEAK_REASON:
            return text
    return default


def reason_text(recs, pid, sha):
    """Текст причины отказа по сроку (пара id, sha): то, что мешало на ПОСЛЕДНЕМ запуске.
    Последний запуск без помехи — ACCEPTED_NO_REASON. Приёмка: отозвана раньше 48 ч — «приёмку отозвали»;
    состарилась — причина последней помехи до старения; не было ни разу — «приёмки нет» (Paperclip лежит —
    «Paperclip не отвечает»). «Не время замены» (окно закрыто) — то, что мешало в ближайшем открытом окне."""
    mine = [r for r in recs if r.get("k") == REASON and r.get("id") == pid and r.get("sha") == sha]
    runs = _runs(mine)
    if not runs:
        return NOACC_TEXT
    ever = any(r.get("cat") == "accepted" for r in mine)
    ob = _obstacle(runs[-1])
    if ob is None:
        return TX.ACCEPTED_NO_REASON
    cat, text = ob
    if cat == "paperclip":
        return PAPERCLIP_TEXT
    if cat == "noacc":
        return TX.REVOKED if ever else NOACC_TEXT
    if cat == "aged":
        return _scan(runs[:-1], TX.ACCEPTED_NO_REASON)
    if text == TX.WEAK_REASON:
        return _scan(runs[:-1], TX.WEAK_REASON)
    return text


def reason_put(data_dir, pid, sha, cat, text, now):
    """Причина заявки за запуск: одна запись на помеху (без пропуска повторов — записи задают запуски).
    Возвращает True — записано."""
    if cat not in REASON_CATS:
        raise ValueError("неизвестный вид причины: " + str(cat))
    append(data_dir, {"k": REASON, "id": pid, "sha": sha, "cat": cat, "text": text, "at": now.isoformat()})
    return True
