"""run --once и delete-person. Порядок шагов — по ТЗ. Сеть только через graph.Graph."""

import json
import os
from dataclasses import dataclass
from datetime import datetime, timedelta

from . import journal as jn
from . import status as st
from .config import Refusal, load_config
from .graph import (CONV_ID_RE, DEFAULT_BASE, NUMERIC_RE, Graph, GraphError,
                    pause_minutes, read_token)
from .journal import parse_ts
from .match import classify, load_rules

WINDOW = timedelta(hours=23)
DAY = timedelta(hours=24)
HOUR = timedelta(hours=1)
TIME_FMT = "%Y-%m-%dT%H:%M:%S%z"
STOP_FILE = "STOP"
DENIED_FILE = "denied"
PAUSE_FILE = "pause_until"
GUIDE_FILE = "guide_wants.jsonl"
DENIED_NOTE = (st.DENIED_TEXT + "\n" + st.DENIED_HINT)


class Halt(Exception):
    """Досрочный конец run: code — код выхода, note — что напечатать."""

    def __init__(self, code, note=""):
        super().__init__(note)
        self.code = code
        self.note = note


@dataclass
class Msg:
    mid: str
    t: datetime
    igsid: str
    text: str
    ours: bool


@dataclass
class Run:
    cfg: object
    now: object
    base: str
    journal: object
    salt: str = ""
    enable_t: object = None
    waiting: object = None
    stop: bool = False
    denied: bool = False
    pause: object = None


def _path(cfg, name):
    return os.path.join(cfg.data_dir, name)


def _stop_present(cfg):
    return (os.path.exists(os.path.join(cfg.dir, STOP_FILE))
            or os.path.exists(_path(cfg, STOP_FILE)))


def _last_toggle(records):
    last = None
    for rec in records:
        if rec["event"] in ("enabled", "disabled"):
            last = rec
    return last


def _write_file(cfg, name, text):
    os.makedirs(cfg.data_dir, exist_ok=True)
    fd = os.open(_path(cfg, name), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(fd, text.encode("utf-8"))
        os.fsync(fd)
    finally:
        os.close(fd)


def _read_pause(cfg):
    path = _path(cfg, PAUSE_FILE)
    if not os.path.exists(path):
        return None
    try:
        with open(path, "r", encoding="utf-8") as f:
            text = f.read().strip()
    except (OSError, UnicodeDecodeError):
        raise Refusal("pause_until не читается") from None
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        raise Refusal("pause_until: плохая дата") from None


def parse_conv(conv, cfg):
    """(conv_id, [Msg] по времени). None — диалог не разбирается (считается «ждёт»)."""
    if not isinstance(conv, dict):
        return None
    conv_id = conv.get("id")
    if not isinstance(conv_id, str) or CONV_ID_RE.match(conv_id) is None:
        return None
    mo = conv.get("messages")
    data = mo.get("data") if isinstance(mo, dict) else None
    if not isinstance(data, list):
        return None
    msgs = []
    for m in data:
        if not isinstance(m, dict):
            return None
        mid = m.get("id")
        ct = m.get("created_time")
        frm = m.get("from")
        if not isinstance(mid, str) or not isinstance(ct, str) or not isinstance(frm, dict):
            return None
        fid = frm.get("id")
        if not isinstance(fid, str) or not fid:
            return None
        try:
            t = datetime.strptime(ct, TIME_FMT)
        except ValueError:
            return None
        text = m.get("message") if isinstance(m.get("message"), str) else ""
        uname = frm.get("username")
        ours = fid == cfg.ig_user_id or (isinstance(uname, str) and uname == cfg.ig_username)
        msgs.append(Msg(mid, t, fid, text, ours))
    msgs.sort(key=lambda x: x.t)
    return conv_id, msgs


def decide(msgs, rules, now, live, enable_t):
    """(Msg, Rule) для ответа или None. Самый новый кандидат должен быть классифицирован."""
    ours = [m.t for m in msgs if m.ours]
    last_out = max(ours) if ours else None
    cands = []
    for m in msgs:
        if m.ours:
            continue
        if last_out is not None and not m.t > last_out:
            continue
        if live and not m.t > enable_t:
            continue
        if now - m.t > WINDOW:
            continue
        cands.append(m)
    seen_unclassified = False
    for m in sorted(cands, key=lambda x: x.t, reverse=True):
        rule = classify(m.text, rules)
        if rule is None:
            seen_unclassified = True
            continue
        if seen_unclassified:
            return None
        return m, rule
    return None


def still_ok(msgs, trig, now):
    """Перед отправкой: нет нашего и нет входящего новее триггера, возраст <= 23 ч по текущим часам."""
    if now - trig.t > WINDOW:
        return False
    for m in msgs:
        if m.ours and m.t > trig.t:
            return False
        if not m.ours and m.t > trig.t:
            return False
    return True


def active_intents(records):
    """Незнятые intent: mid-хэш -> данные. Снимает только событие rate."""
    active = {}
    for rec in records:
        if rec["event"] == "intent":
            active[rec["mid"]] = {"person": rec["person"], "rule": rec["rule"],
                                  "t": parse_ts(rec["ts"])}
        elif rec["event"] == "rate":
            active.pop(rec.get("mid"), None)
    return active


def caps_ok(active, cfg, ph, mh, rule_id, now):
    if mh in active:
        return False
    for a in active.values():
        if a["person"] == ph and a["rule"] == rule_id and now - a["t"] < DAY:
            return False
    hour = sum(1 for a in active.values() if now - a["t"] < HOUR)
    day = sum(1 for a in active.values() if now - a["t"] < DAY)
    return hour < cfg.max_per_hour and day < cfg.max_per_day


def _check_stop(r):
    if _stop_present(r.cfg):
        last = _last_toggle(r.journal.records())
        if last is not None and last["event"] == "enabled":
            r.journal.append({"event": "disabled"})
        r.stop = True
        raise Halt(0, "STOP: остановлено, live выключен")


def _pause(r, minutes):
    until = r.now() + timedelta(minutes=minutes)
    _write_file(r.cfg, PAUSE_FILE, until.isoformat(timespec="seconds") + "\n")
    r.pause = until
    raise Halt(0, "лимит Meta: пауза до {}".format(until.isoformat(timespec="seconds")))


def _denied(r):
    _write_file(r.cfg, DENIED_FILE, r.now().isoformat(timespec="seconds") + "\n")
    r.journal.append({"event": "denied"})
    r.denied = True
    raise Halt(1, DENIED_NOTE)


def _api(r, fn):
    """Вызов чтения. rate/token/denied — конец run; остальное — None (не отправляем)."""
    try:
        return fn()
    except GraphError as e:
        if e.kind == "rate":
            _pause(r, pause_minutes(e))
        if e.kind == "denied":
            _denied(r)
        if e.kind == "token":
            raise Halt(1, "токен не подходит (код 190), проверьте файл токена")
        return None


def _add_guide(r, msg):
    cfg = r.cfg
    records = r.journal.records()
    ph = jn.hash_id(r.salt, msg.igsid)
    forgets = [parse_ts(rec["ts"]) for rec in records
               if rec["event"] == "forget" and rec.get("person") == ph]
    if forgets and msg.t < max(forgets):
        return
    path = _path(cfg, GUIDE_FILE)
    if any(e.get("igsid") == msg.igsid for e in _read_guide(path)):
        return
    line = json.dumps({"igsid": msg.igsid, "ts": r.now().isoformat(timespec="seconds")},
                      ensure_ascii=False) + "\n"
    os.makedirs(cfg.data_dir, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    try:
        os.write(fd, line.encode("utf-8"))
        os.fsync(fd)
    finally:
        os.close(fd)


def _read_guide(path):
    if not os.path.exists(path):
        return []
    out = []
    try:
        with open(path, "r", encoding="utf-8") as f:
            lines = f.read().splitlines()
    except (OSError, UnicodeDecodeError):
        raise Refusal("guide_wants.jsonl не читается") from None
    for line in lines:
        try:
            obj = json.loads(line)
        except ValueError:
            raise Refusal("guide_wants.jsonl повреждён") from None
        if not isinstance(obj, dict):
            raise Refusal("guide_wants.jsonl повреждён")
        out.append(obj)
    return out


def _remove_guide(data_dir, igsid):
    path = os.path.join(data_dir, GUIDE_FILE)
    if not os.path.exists(path):
        return
    keep = [e for e in _read_guide(path) if e.get("igsid") != igsid]
    tmp = path + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        for e in keep:
            os.write(fd, (json.dumps(e, ensure_ascii=False) + "\n").encode("utf-8"))
        os.fsync(fd)
    finally:
        os.close(fd)
    os.replace(tmp, path)
    _fsync_dir(data_dir)


def _fsync_dir(path):
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _send(r, g, rule, msg, ph, mh):
    _check_stop(r)
    r.journal.append({"event": "intent", "person": ph, "mid": mh, "rule": rule.id})
    try:
        obj = g.send_message(msg.igsid, rule.text)
        mid_out = obj.get("message_id")
        if not isinstance(mid_out, str) or not mid_out:
            raise GraphError("ambiguous")
    except GraphError as e:
        if e.kind == "rate":
            r.journal.append({"event": "rate", "mid": mh})
            _pause(r, pause_minutes(e))
        if e.kind == "denied":
            _denied(r)
        if e.kind == "token":
            raise Halt(1, "токен не подходит (код 190), проверьте файл токена")
        if e.kind == "definitive":
            r.journal.append({"event": "failed", "mid": mh})
            return False
        r.journal.append({"event": "unknown", "mid": mh})
        return False
    r.journal.append({"event": "sent", "mid": mh})
    return True


def _process(r, g, rules, conv_id, msgs):
    """True — ответ отправлен (или в live=false записан «было бы»)."""
    cfg = r.cfg
    now = r.now()
    hit = decide(msgs, rules, now, cfg.live, r.enable_t)
    if hit is None:
        return False
    msg, rule = hit
    if cfg.test_only and msg.igsid not in cfg.test_only:
        return False
    if cfg.live and rule.wants_list:
        _add_guide(r, msg)
    ph = jn.hash_id(r.salt, msg.igsid)
    mh = jn.hash_id(r.salt, msg.mid)
    if not caps_ok(active_intents(r.journal.records()), cfg, ph, mh, rule.id, now):
        return False
    if not cfg.live:
        print("было бы отправлено: {} {}".format(rule.id, ph))
        return True
    _check_stop(r)
    fresh = _api(r, lambda: g.get_conversation(conv_id))
    if fresh is None:
        return False
    parsed = parse_conv(fresh, cfg)
    if parsed is None or parsed[0] != conv_id:
        return False
    if not still_ok(parsed[1], msg, r.now()):
        return False
    return _send(r, g, rule, msg, ph, mh)


def _body(r):
    cfg = r.cfg
    _check_stop(r)                                              # шаг 2
    if not cfg.ig_user_id:                                      # шаг 3
        raise Refusal("заполните ig_user_id в config.json")
    rules = load_rules(cfg.rules_file, cfg.dir)
    if rules.problems:
        if cfg.live:
            raise Refusal("; ".join(rules.problems))
        for p in rules.problems:
            print("предупреждение: " + p)
    token = read_token(cfg.token_file)
    r.salt = jn.load_salt(cfg.data_dir)
    records = r.journal.records()
    if os.path.exists(_path(cfg, DENIED_FILE)):                 # шаг 4
        r.denied = True
        raise Halt(0, DENIED_NOTE)
    pause = _read_pause(cfg)
    if pause is not None and pause > r.now():
        r.pause = pause
        raise Halt(0, "пауза до {}".format(pause.isoformat(timespec="seconds")))
    last = _last_toggle(records)                                # шаг 5
    if cfg.live:
        if last is None or last["event"] != "enabled":
            rec = r.journal.append({"event": "enabled"})
            r.enable_t = parse_ts(rec["ts"])
        else:
            r.enable_t = parse_ts(last["ts"])
    elif last is not None and last["event"] == "enabled":
        r.journal.append({"event": "disabled"})

    g = Graph(token, cfg.api_version, cfg.page_id, base=r.base)  # шаг 6
    page_token = _api(r, g.get_page_token)
    if page_token is None:
        raise Halt(1, "не получили page token")
    g.use_page_token(page_token)
    convs = _api(r, g.list_conversations)
    if convs is None:
        raise Halt(1, "не получили список диалогов")
    r.waiting = 0
    for conv in convs:
        parsed = parse_conv(conv, cfg)
        if parsed is None:
            r.waiting += 1
            continue
        conv_id, msgs = parsed
        if not msgs or msgs[-1].ours:
            continue
        if not _process(r, g, rules, conv_id, msgs):
            r.waiting += 1


def _status(r):
    try:
        records = r.journal.records()
    except Refusal:
        return
    denied = r.denied or os.path.exists(_path(r.cfg, DENIED_FILE))
    text = st.build(r.cfg.live, records, r.now(), r.waiting, r.stop or _stop_present(r.cfg),
                    denied, r.pause)
    st.write(r.cfg.dir, text)


def run_once(cfg_path, now, base=None):
    cfg_dir = os.path.dirname(os.path.abspath(cfg_path))
    stop_cfg = os.path.exists(os.path.join(cfg_dir, STOP_FILE))
    try:
        cfg = load_config(cfg_path)
    except Refusal as e:
        if stop_cfg:
            print("STOP: стоп-файл рядом с config.json, запуск остановлен")
            return 0
        print("отказ: {}".format(e))
        return 1
    with jn.lock(cfg.data_dir) as got:
        if not got:
            return 0
        r = Run(cfg, now, base or DEFAULT_BASE, jn.Journal(cfg.data_dir, now))
        try:
            _body(r)
            code = 0
        except Halt as h:
            code = h.code
            if h.note:
                print(h.note)
        except Refusal as e:
            print("отказ: {}".format(e))
            return 1
        _status(r)
        return code


def delete_person(cfg_path, igsid, now):
    cfg = load_config(cfg_path)
    if NUMERIC_RE.match(igsid) is None:
        raise Refusal("IGSID — строка из цифр")
    with jn.lock(cfg.data_dir) as got:
        if not got:
            print("занято, повторите позже")
            return 1
        salt = jn.load_salt(cfg.data_dir)
        _remove_guide(cfg.data_dir, igsid)
        jn.Journal(cfg.data_dir, now).append(
            {"event": "forget", "person": jn.hash_id(salt, igsid)})
    print("ок")
    return 0
