"""Метки прочитанного по чатам и отбор того, что ещё не подано.

Метка чата: mark (последний поданный id), known {id: [хэш, начало текста]} для последних KNOWN
сообщений (чтобы видеть правки и удаления), voice {id: время} для голосовых без расшифровки.
"""

from datetime import datetime, timedelta

from .chats import one_line

KNOWN = 500
PREVIEW = 200
VOICE_DAYS = 14  # asr_new.py старше не расшифровывает
GONE = "-"


def preview(m):
    return one_line(m.text)[:PREVIEW]


def initial(msgs, now, hours):
    """Всё старше now - hours считаем прочитанным."""
    border = now - timedelta(hours=hours)
    seen = [m for m in msgs if m.dt <= border]
    return {"mark": seen[-1].id if seen else 0,
            "known": {str(m.id): [m.hash, preview(m)] for m in seen[-KNOWN:]},
            "voice": {}}


def pending(msgs, st):
    """{new, edited, deleted, heard}: что из чата ещё не подано."""
    known, mark = st["known"], st["mark"]
    low = min((int(k) for k in known), default=None)
    present = {m.id for m in msgs}
    new = [m for m in msgs
           if str(m.id) not in known and (m.id > mark or (low is not None and m.id >= low))]
    edited = [(m, known[str(m.id)][1]) for m in msgs
              if str(m.id) in known and known[str(m.id)][0] != m.hash]
    deleted = [(int(k), v[1]) for k, v in known.items()
               if v[0] != GONE and msgs and int(k) not in present and int(k) >= msgs[0].id]
    heard = [m for m in msgs if str(m.id) in st["voice"] and m.transcript]
    return {"new": new, "edited": edited, "deleted": sorted(deleted), "heard": heard}


def count(p):
    return sum(len(v) for v in p.values())


def ready(msgs, p, now, quiet, max_wait):
    """Чат «договорил»: тихо quiet минут, но не дольше max_wait от первого нового."""
    if not count(p):
        return False
    if not msgs or now - max(m.dt for m in msgs) >= timedelta(minutes=quiet):
        return True
    return bool(p["new"]) and now - min(m.dt for m in p["new"]) >= timedelta(minutes=max_wait)


def commit_data(p, now):
    """Что записать в метки после удачной подачи (кладётся в состояние до отправки)."""
    known = {str(m.id): [m.hash, preview(m)] for m in p["new"]}
    known.update({str(m.id): [m.hash, preview(m)] for m, _ in p["edited"]})
    known.update({str(i): [GONE, text] for i, text in p["deleted"]})
    return {"mark": max((m.id for m in p["new"]), default=0), "known": known,
            "voice_add": {str(m.id): m.dt.isoformat() for m in p["new"] if m.voice and not m.transcript},
            "voice_del": [str(m.id) for m in p["heard"]], "at": now.isoformat()}


def apply(st, data):
    st["mark"] = max(st["mark"], data["mark"])
    st["known"].update(data["known"])
    for key in sorted(st["known"], key=int)[:-KNOWN]:
        del st["known"][key]
    st["voice"].update(data["voice_add"])
    for key in data["voice_del"]:
        st["voice"].pop(key, None)
    border = datetime.fromisoformat(data["at"]) - timedelta(days=VOICE_DAYS)
    for key, stamp in list(st["voice"].items()):
        if datetime.fromisoformat(stamp) < border:
            del st["voice"][key]
