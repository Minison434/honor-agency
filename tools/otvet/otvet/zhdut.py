"""zhdut: кто ждёт ответа и кому обещали гайд. ТОЛЬКО ЧТЕНИЕ.

Ходит в Meta только GET-запросами (ReadOnlyGraph). POST и send_message здесь не работают.
Не трогает live и STOP. Не создаёт data/denied и data/pause_until.
Состояние data/zhdut.json, вывод data/zhdut-out.json. Тексты сообщений в состояние,
журнал и stderr не пишутся.
"""

import contextlib
import fcntl
import json
import os
import re
import secrets
import sys
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from . import journal as jn
from .config import Refusal, load_config
from .engine import _read_pause, parse_conv
from .graph import DEFAULT_BASE, NUMERIC_RE, Graph, GraphError, read_token
from .match import load_rules, normalize

STATE_FILE = "zhdut.json"
OUT_FILE = "zhdut-out.json"
LOCK_FILE = "zhdut.lock"
WINDOW = timedelta(days=7)
DAY = timedelta(hours=24)
URGENT = timedelta(hours=4)
MAX_PAGES = 200
KYIV = ZoneInfo("Europe/Kyiv")
TIME_FMT = "%Y-%m-%dT%H:%M:%S%z"
DATE_FMT = "%d.%m.%Y %H:%M"
PREVIEW_LEN = 80
PAGE_FIELDS = "access_token,instagram_business_account{id,username}"
# уровни полей диалога: при ошибке 100 — следующий уровень (без link, затем без вложений)
CONV_FIELDS = (
    "updated_time,link,messages.limit(20){id,created_time,from,message,attachments,shares,story}",
    "updated_time,messages.limit(20){id,created_time,from,message,attachments,shares,story}",
    "updated_time,messages.limit(20){id,created_time,from,message}",
)
ERROR_PREFIX = "не смог прочитать Meta: "
NO_NAME = "без ника"

_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_PHONE_RE = re.compile(r"\+?\(?\d[\d\s().\-]*\d")
_NEWLINE_RE = re.compile(r"\r\n|\r|\n")

_KIND_TEXT = {
    "rate": "лимит Meta, попробуйте позже",
    "token": "токен не подходит (код 190)",
    "denied": "Meta не разрешает доступ",
    "definitive": "Meta отказала в запросе",
    "ambiguous": "ответ Meta не разобран или запрос не прошёл",
}


class ZhdutError(Exception):
    """Ошибка чтения: текст без токенов и тел ответов."""


class OutputError(Exception):
    """Не записали результат (outbox, out-файл). Состояние не сохраняем."""


class ReadOnlyGraph(Graph):
    """Клиент без пути к отправке: только GET."""

    def post(self, path, body):
        raise RuntimeError("zhdut: POST запрещён")

    def send_message(self, igsid, text):
        raise RuntimeError("zhdut: отправка запрещена")

    def _send(self, req):
        if req.get_method() != "GET":
            raise RuntimeError("zhdut: не-GET запрос запрещён")
        return super()._send(req)


# ---------- файлы ----------

def _fsync_dir(path):
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _atomic_write(path, data, mode=0o600):
    tmp = path + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    try:
        os.fchmod(fd, mode)
        view = memoryview(data)
        while view:
            view = view[os.write(fd, view):]
        os.fsync(fd)
    finally:
        os.close(fd)
    os.replace(tmp, path)
    _fsync_dir(os.path.dirname(path))


@contextlib.contextmanager
def _lock(data_dir):
    """Yield True — замок взят. Занят — False (тихий выход)."""
    os.makedirs(data_dir, exist_ok=True)
    fd = os.open(os.path.join(data_dir, LOCK_FILE), os.O_RDWR | os.O_CREAT, 0o600)
    got = False
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        got = True
    except OSError:
        got = False
    try:
        yield got
    finally:
        if got:
            fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def _empty_state():
    return {"shown": {}, "names": {}, "guide": {}, "forgotten": {},
            "unparsed_shown": 0, "last_error": None}


def _load_state(data_dir):
    path = os.path.join(data_dir, STATE_FILE)
    state = _empty_state()
    if not os.path.exists(path):
        return state
    try:
        with open(path, "r", encoding="utf-8") as f:
            obj = json.load(f)
    except (OSError, ValueError):
        raise Refusal("zhdut.json повреждён") from None
    if not isinstance(obj, dict):
        raise Refusal("zhdut.json повреждён")
    for key in state:
        if key in obj:
            state[key] = obj[key]
    return state


def _save_state(data_dir, state):
    data = json.dumps(state, ensure_ascii=False, sort_keys=True) + "\n"
    _atomic_write(os.path.join(data_dir, STATE_FILE), data.encode("utf-8"))


def _write_outbox(outbox, text, now):
    if not os.path.isdir(outbox):
        raise OutputError("папки outbox нет")
    rnd = secrets.token_hex(6)
    stamp = now().astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    final = os.path.join(outbox, "zhdut-{}-{}.txt".format(stamp, rnd))
    tmp = os.path.join(outbox, ".zhdut-tmp-" + rnd)
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o640)
    try:
        os.fchmod(fd, 0o640)
        os.write(fd, text.encode("utf-8"))
        os.fsync(fd)
    except OSError:
        os.close(fd)
        os.unlink(tmp)
        raise
    os.close(fd)
    os.rename(tmp, final)
    _fsync_dir(outbox)


# ---------- текст ----------

def mask(text):
    """Почта и телефоны (7+ цифр) скрываются до обрезки."""
    text = _EMAIL_RE.sub("[почта]", text)

    def phone(m):
        digits = sum(1 for ch in m.group(0) if ch.isdigit())
        return "[телефон]" if digits >= 7 else m.group(0)

    return _PHONE_RE.sub(phone, text)


def _disp_name(name):
    return mask(name) if name else NO_NAME


def _username(raw):
    frm = raw.get("from") if isinstance(raw, dict) else None
    uname = frm.get("username") if isinstance(frm, dict) else None
    return uname if isinstance(uname, str) else ""


def _attach_word(raw):
    att = raw.get("attachments")
    data = att.get("data") if isinstance(att, dict) else None
    first = data[0] if isinstance(data, list) and data and isinstance(data[0], dict) else {}
    img = first.get("image_data")
    if isinstance(img, dict):
        if img.get("render_as_sticker") is True:
            return "стикер"
        return "фото"
    if first.get("video_data"):
        return "видео"
    mime = first.get("mime_type")
    name = first.get("name")
    if (isinstance(mime, str) and mime.startswith("audio/")) or \
            (isinstance(name, str) and "audio" in name.lower()):
        return "голосовое"
    if raw.get("shares"):
        return "репост"
    if raw.get("story"):
        return "ответ на сторис"
    return "вложение"


def _preview(raw, text):
    if not text.strip():
        return _attach_word(raw)
    body = _NEWLINE_RE.sub(" ", mask(text))
    return body[:PREVIEW_LEN]


def _kyiv(dt, fmt=DATE_FMT):
    return dt.astimezone(KYIV).strftime(fmt)


def _is_bare(text, rules):
    """1..max_words токенов и среди них слово какого-либо правила (включая выключенные)."""
    toks = normalize(text)
    if not toks:
        return False
    return any(len(toks) <= r.max_words and any(t in r.words for t in toks)
               for r in rules.rules)


def _has_word(text, rule):
    return rule is not None and any(t in rule.words for t in normalize(text))


def _parse_time(value):
    if not isinstance(value, str):
        return None
    try:
        return datetime.strptime(value, TIME_FMT)
    except ValueError:
        return None


# ---------- разбор ----------

def _sort_key(w):
    return (0 if w["hot"] else 1, 1 if w["expired"] else 0, w["left_minutes"])


def _collect(convs, cfg, rules, salt, now, forgotten):
    """-> (waiting, guide_cands, unparsed). Тексты живут только в результате этого прохода."""
    an = next((r for r in rules.rules if r.id == "analiz"), None)
    gd = next((r for r in rules.rules if r.id == "guide"), None)
    waiting = []
    guide = {}
    unparsed = 0
    for conv in convs:
        parsed = parse_conv(conv, cfg)
        if parsed is None:
            unparsed += 1
            continue
        _, msgs = parsed
        raw = {x["id"]: x for x in conv["messages"]["data"]}
        link = conv.get("link") if isinstance(conv.get("link"), str) else None

        for m in msgs:
            if m.ours or not _has_word(m.text, gd):
                continue
            ph = jn.hash_id(salt, m.igsid)
            fg = forgotten.get(ph)
            if fg is not None and m.t <= fg:
                continue
            cur = guide.get(ph)
            if cur is None or m.t < cur["t"]:
                guide[ph] = {"t": m.t, "name": _username(raw[m.mid]), "link": link}

        ours = [m.t for m in msgs if m.ours]
        last_out = max(ours) if ours else None
        inc = [m for m in msgs if not m.ours]
        if not inc:
            continue
        newest = inc[-1]
        newer = [m for m in inc if last_out is None or m.t > last_out]
        if not newer:
            continue
        if now - newest.t > WINDOW:
            continue
        ph = jn.hash_id(salt, newest.igsid)
        fg = forgotten.get(ph)
        if fg is not None and newest.t <= fg:
            continue

        hot = False
        if an is not None and last_out is not None:
            an_times = [m.t for m in inc if _has_word(m.text, an)]
            if an_times and min(an_times) < last_out:
                hot = any(not _is_bare(m.text, rules) for m in newer)

        left = DAY - (now - newest.t)
        left_sec = left.total_seconds()
        expired = left_sec <= 0
        waiting.append({
            "ph": ph,
            "mh": jn.hash_id(salt, newest.mid),
            "name": _disp_name(_username(raw[newest.mid])),
            "preview": _preview(raw[newest.mid], newest.text),
            "time_kyiv": _kyiv(newest.t),
            "left_minutes": int(left_sec // 60),
            "hot": hot,
            "urgent": (not expired) and left < URGENT,
            "expired": expired,
            "link": link,
        })
    return waiting, guide, unparsed


def _is_old(conv, limit):
    if not isinstance(conv, dict):
        return False
    t = _parse_time(conv.get("updated_time"))
    return t is not None and t < limit


def _page_token(g, cfg):
    obj = g.get(cfg.page_id, {"fields": PAGE_FIELDS})
    ig = obj.get("instagram_business_account")
    if (not isinstance(ig, dict) or ig.get("id") != cfg.ig_user_id
            or ig.get("username") != cfg.ig_username):
        raise ZhdutError("аккаунт Instagram не совпадает с config.json")
    tok = obj.get("access_token")
    if not isinstance(tok, str) or not tok or any(ch.isspace() for ch in tok):
        raise GraphError("ambiguous")
    return tok


def _fetch(g, cfg, now):
    level = 0
    out = []
    cursor = None
    pages = 0
    limit = now() - WINDOW
    while True:
        if pages >= MAX_PAGES:
            raise ZhdutError("больше {} страниц диалогов".format(MAX_PAGES))
        params = {"platform": "instagram", "fields": CONV_FIELDS[level]}
        if cursor is not None:
            params["after"] = cursor
        try:
            obj = g.get(cfg.page_id + "/conversations", params)
        except GraphError as e:
            if e.code == 100 and level < len(CONV_FIELDS) - 1:
                level += 1
                continue
            raise
        pages += 1
        data = obj.get("data")
        if not isinstance(data, list):
            raise GraphError("ambiguous")
        out.extend(data)
        paging = obj.get("paging")
        if not isinstance(paging, dict) or "next" not in paging:
            break
        if data and all(_is_old(c, limit) for c in data):
            break
        cursors = paging.get("cursors")
        cursor = cursors.get("after") if isinstance(cursors, dict) else None
        if not isinstance(cursor, str) or not cursor:
            raise GraphError("ambiguous")
    return out


def _graph_reason(e):
    text = _KIND_TEXT.get(e.kind, _KIND_TEXT["ambiguous"])
    if e.code is not None and e.kind not in ("rate", "token"):
        text += " (код {})".format(e.code)
    return text


def _reason(e):
    if isinstance(e, GraphError):
        return _graph_reason(e)
    return str(e)


# ---------- основной проход ----------

def _run(cfg_path, now, base, outbox):
    cfg = load_config(cfg_path)
    if not cfg.ig_user_id:
        raise Refusal("заполните ig_user_id в config.json")
    rules = load_rules(cfg.rules_file, cfg.dir)
    token = read_token(cfg.token_file)
    with _lock(cfg.data_dir) as got:
        if not got:
            return None
        pause = _read_pause(cfg)
        if pause is not None and pause > now():
            raise ZhdutError("пауза Meta до {}".format(pause.isoformat(timespec="seconds")))
        salt = jn.load_salt(cfg.data_dir)
        state = _load_state(cfg.data_dir)
        forgotten = {}
        for ph, ts in state["forgotten"].items():
            forgotten[ph] = datetime.fromisoformat(ts)

        g = ReadOnlyGraph(token, cfg.api_version, cfg.page_id, base=base or DEFAULT_BASE)
        g.use_page_token(_page_token(g, cfg))
        convs = _fetch(g, cfg, now)
        waiting, guide_cands, unparsed = _collect(convs, cfg, rules, salt, now(), forgotten)
        waiting.sort(key=_sort_key)

        new_shown = {}
        new_items = []
        for w in waiting:
            prev = state["shown"].get(w["ph"])
            if prev is None or prev.get("mid") != w["mh"]:
                new_items.append(w)
                new_shown[w["ph"]] = {"mid": w["mh"], "urgent": w["urgent"]}
            elif w["urgent"] and not prev.get("urgent"):
                new_items.append(w)
                new_shown[w["ph"]] = {"mid": w["mh"], "urgent": True}
            else:
                new_shown[w["ph"]] = {"mid": prev["mid"], "urgent": bool(prev.get("urgent"))}

        guide = dict(state["guide"])
        new_guide = []
        for ph, c in guide_cands.items():
            if ph not in guide:
                guide[ph] = {"name": c["name"], "date": _kyiv(c["t"]),
                             "link": c["link"], "printed": False}
        for ph, e in guide.items():
            if not e.get("printed"):
                new_guide.append(ph)

        names = {w["ph"]: w["name"] for w in waiting}
        lines = []
        if new_items or new_guide or (unparsed > 0 and unparsed != state["unparsed_shown"]):
            lines.append("Инстаграм, новое:")
            for w in new_items:
                lines.append(_text_line(w))
            if unparsed > 0 and unparsed != state["unparsed_shown"]:
                lines.append("не разобрано диалогов: {}".format(unparsed))
            if new_guide:
                lines.append("Гайд, обещали написать:")
                for ph in new_guide:
                    e = guide[ph]
                    item = "{} — {}".format(_disp_name(e["name"]), e["date"])
                    if e["link"]:
                        item += " — " + e["link"]
                    lines.append(item)
        text = "\n".join(lines) + "\n" if lines else ""

        out = {
            "generated": now().astimezone(timezone.utc).isoformat(timespec="seconds"),
            "waiting": [_out_item(w) for w in waiting],
            "guide": [{"name": _disp_name(e["name"]), "date": e["date"], "link": e["link"]}
                      for e in guide.values()],
        }
        out_bytes = (json.dumps(out, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
        try:
            _atomic_write(os.path.join(cfg.data_dir, OUT_FILE), out_bytes)
            if text:
                if outbox is not None:
                    _write_outbox(outbox, text, now)
                else:
                    sys.stdout.write(text)
                    sys.stdout.flush()
        except OSError as e:
            raise OutputError("не записал результат: {}".format(type(e).__name__)) from None

        for ph in new_guide:
            guide[ph]["printed"] = True
        state["guide"] = guide
        state["shown"] = new_shown
        state["names"] = names
        state["unparsed_shown"] = unparsed
        state["last_error"] = None
        _save_state(cfg.data_dir, state)
        return 0


def _out_item(w):
    return {k: w[k] for k in ("name", "preview", "time_kyiv", "left_minutes",
                              "hot", "urgent", "link")}


def _text_line(w):
    flags = []
    if w["hot"]:
        flags.append("ГОРЯЧИЙ")
    if w["urgent"]:
        flags.append("СРОЧНО")
    if w["expired"]:
        left = "24 ч прошли"
    else:
        lm = w["left_minutes"]
        left = "осталось {}ч {}м".format(lm // 60, lm % 60)
    line = "{} — «{}» — {} — {}".format(w["name"], w["preview"], w["time_kyiv"], left)
    if flags:
        line = " ".join(flags) + " " + line
    return line


def _fail(cfg_path, reason, outbox, now):
    line = ERROR_PREFIX + reason
    print(line, file=sys.stderr)
    if outbox is None:
        return
    try:
        cfg = load_config(cfg_path)
    except Refusal:
        return
    with _lock(cfg.data_dir) as got:
        if not got:
            return
        try:
            state = _load_state(cfg.data_dir)
            if state["last_error"] == line:
                return
            _write_outbox(outbox, line + "\n", now)
            state["last_error"] = line
            _save_state(cfg.data_dir, state)
        except (Refusal, OSError, OutputError):
            print("не смог записать ошибку в outbox", file=sys.stderr)


def run(cfg_path, now, base=None, outbox=None):
    """Код выхода: 0 — успех (в т.ч. пусто и занято), 2 — ошибка чтения или записи."""
    try:
        code = _run(cfg_path, now, base, outbox)
    except (Refusal, ZhdutError, GraphError) as e:
        _fail(cfg_path, _reason(e), outbox, now)
        return 2
    except OutputError as e:
        print("отказ: {}".format(e), file=sys.stderr)
        return 2
    if code is None:
        return 0
    return code


def forget_person(cfg_path, igsid, now):
    """delete-person: убрать из состояния и из data/zhdut-out.json, запомнить время забвения."""
    cfg = load_config(cfg_path)
    if NUMERIC_RE.match(igsid) is None:
        raise Refusal("IGSID — строка из цифр")
    with _lock(cfg.data_dir) as got:
        if not got:
            raise Refusal("занято, повторите позже")
        salt = jn.load_salt(cfg.data_dir)
        ph = jn.hash_id(salt, igsid)
        state = _load_state(cfg.data_dir)
        disp = state["names"].pop(ph, None)
        gent = state["guide"].pop(ph, None)
        if disp is None and gent is not None:
            disp = _disp_name(gent.get("name", ""))
        state["shown"].pop(ph, None)
        state["forgotten"][ph] = now().astimezone(timezone.utc).isoformat(timespec="seconds")
        _save_state(cfg.data_dir, state)
        _drop_from_out(cfg.data_dir, disp)


def _drop_from_out(data_dir, disp):
    if disp is None:
        return
    path = os.path.join(data_dir, OUT_FILE)
    if not os.path.exists(path):
        return
    try:
        with open(path, "r", encoding="utf-8") as f:
            out = json.load(f)
    except (OSError, ValueError):
        return
    if not isinstance(out, dict):
        return
    for key in ("waiting", "guide"):
        if isinstance(out.get(key), list):
            out[key] = [x for x in out[key] if not (isinstance(x, dict) and x.get("name") == disp)]
    _atomic_write(path, (json.dumps(out, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))
