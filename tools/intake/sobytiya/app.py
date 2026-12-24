"""Запуск: чтение сводок, отбор новых событий, пределы, создание задач."""

import argparse
import json
import os
import re
import sys
from datetime import datetime, timedelta, timezone

from . import paperclip, sources, state, tasks
from .sources import KYIV
from .text import clean

OPEN = ("todo", "in_progress", "in_review", "blocked")
MARK_RE = re.compile(r"^sobytie:(\S+)$", re.MULTILINE)
ROLES = ("teamlead", "strateg", "bayer", "analitik")
NUMBERS = ("stale_hours", "daily_limit", "daily_per_client", "max_open")
SOURCES = ("trevogi", "prosby", "sroki")
UPTIME_FILE = "/proc/uptime"
MAILBOX_FILE = "pochta-prosby.md"  # рабочая почта и доска владельца: только просьбы
MAILBOX_STALE_HOURS = 14  # по умолчанию для mailbox: ночью файл не обновляется 10 ч
MIN_UPTIME = 2 * 3600  # ПК только включили: сводка ещё не успела обновиться
SLEEP_GAP = 3600  # запусков не было дольше часа: ПК спал, а uptime сна не видит
GONE_FOR = timedelta(hours=24)
HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class ConfigError(Exception):
    pass


def load_config(path):
    try:
        with open(path, encoding="utf-8") as fh:
            cfg = json.load(fh)
    except (OSError, ValueError) as e:
        raise ConfigError(f"config не читается ({type(e).__name__}): {path}")
    if not isinstance(cfg, dict):
        raise ConfigError("config: корень должен быть объектом")
    for k in ("api", "key_file", "company_id", "inbox_dir", "sroki_file", "state_file"):
        if not isinstance(cfg.get(k), str) or not cfg[k]:
            raise ConfigError(f"config: нет строки {k}")
    if not isinstance(cfg.get("live", False), bool):
        raise ConfigError("config: live должен быть true или false")
    for k in NUMBERS:
        if type(cfg.get(k)) is not int or cfg[k] < 0:
            raise ConfigError(f"config: {k} должно быть целым числом")
    agents = cfg.get("agents")
    if not isinstance(agents, dict) or not all(isinstance(agents.get(r), str) and agents[r] for r in ROLES):
        raise ConfigError("config: agents: нужны " + ", ".join(ROLES))
    clients = cfg.get("clients")
    if not isinstance(clients, dict) or not clients:
        raise ConfigError("config: нет clients")
    for name, c in clients.items():
        if not isinstance(c, dict) or c.get("mode") not in tasks.MODES \
                or not isinstance(c.get("dir"), str) or not c["dir"] \
                or not isinstance(c.get("project_id", ""), str) \
                or not isinstance(c.get("enabled", True), bool):
            raise ConfigError(f"config: клиент {name}: нужны mode (из списка), dir; "
                              "project_id строка, enabled true/false")
        if not isinstance(c.get("mailbox", False), bool) \
                or "stale_hours" in c and (type(c["stale_hours"]) is not int or c["stale_hours"] < 0):
            raise ConfigError(f"config: клиент {name}: mailbox true/false, stale_hours целое >= 0")
    switches = cfg.setdefault("sources", {})
    if not isinstance(switches, dict) or set(switches) - set(SOURCES) \
            or not all(isinstance(v, bool) for v in switches.values()):
        raise ConfigError("config: sources: только trevogi, prosby, sroki со значениями true/false")
    for name in SOURCES:
        switches.setdefault(name, True)
    base = os.path.dirname(os.path.abspath(path))
    cfg["state_file"] = os.path.join(base, cfg["state_file"])
    cfg["key_file"] = os.path.join(base, os.path.expanduser(cfg["key_file"]))
    cfg["inbox_dir"] = os.path.join(base, cfg["inbox_dir"])
    return cfg


def enabled(cfg, client):
    return client in cfg["clients"] and cfg["clients"][client].get("enabled", True)


def _hours(cfg, client):
    """Порог старости файлов клиента: свой stale_hours, для mailbox 14, иначе общий."""
    c = cfg["clients"][client]
    if "stale_hours" in c:
        return c["stale_hours"]
    return MAILBOX_STALE_HOURS if c.get("mailbox", False) else cfg["stale_hours"]


def uptime():
    """Секунды с включения ПК или None."""
    try:
        with open(UPTIME_FILE, encoding="ascii") as fh:
            return float(fh.read().split()[0])
    except (OSError, ValueError, IndexError):
        return None


def track_alarms(st, events, fresh, now):
    """Тревога ушла на 24 ч и вернулась: новый номер повтора, то есть новое событие."""
    present = {(e.path, e.base) for e in events if e.kind == "trevogi"}
    for base, rec in st["alarms"].items():
        if rec["path"] not in fresh:
            continue  # по старому или пропавшему файлу судить нельзя
        if (rec["path"], base) not in present:
            rec["gone_since"] = rec["gone_since"] or now.isoformat(timespec="seconds")
            continue
        if rec["gone_since"] and now - datetime.fromisoformat(rec["gone_since"]) >= GONE_FOR:
            rec["n"] += 1
        rec["gone_since"] = ""
    for e in events:
        n = st["alarms"].get(e.base, {}).get("n", 0)
        if n:
            e.key = f"{e.base}.{n}"


def mark_seen(st, event, now):
    st["seen"][event.key] = now.isoformat(timespec="seconds")
    st["queue"].pop(event.key, None)
    if event.kind == "trevogi":
        st["alarms"].setdefault(event.base, {"path": event.path, "gone_since": "", "n": 0})


def collect(cfg, now):
    """Читает все файлы. Возвращает (events, unchecked_keys, stale_paths, fresh, notes, errors)."""
    today = now.astimezone(KYIV).date()
    inbox = cfg["inbox_dir"]
    events, unchecked, stale, fresh, notes, errors = [], set(), {}, set(), [], []
    switches = cfg["sources"]
    if not os.path.isdir(inbox):
        return events, unchecked, stale, fresh, notes, [f"нет папки {inbox}"]

    def read(path):
        try:
            res = sources.read_file(path)
        except OSError as e:
            errors.append(f"не читается ({type(e).__name__}): {path}")
            return None
        if res is None:
            notes.append(f"нет файла: {path}")
        return res

    res = read(os.path.join(inbox, cfg["sroki_file"])) if switches["sroki"] else None
    if res:
        for e in sources.parse_sroki(res[0], os.path.join(inbox, cfg["sroki_file"]), today):
            if enabled(cfg, e.client):
                events.append(e)
            elif e.client not in cfg["clients"]:
                notes.append(f"срок клиента, которого нет в config, пропущен: {e.client}")
    for client, c in cfg["clients"].items():
        if not enabled(cfg, client):
            continue
        mailbox = c.get("mailbox", False)
        names = (MAILBOX_FILE,) if mailbox else ("trevogi.md", "prosby.md")
        for name in names:
            if not mailbox and not switches[name[:-3]]:  # у почты свой выключатель: enabled
                continue
            path = os.path.join(inbox, c["dir"], name)
            res = read(path)
            if not res:
                continue
            lines, mtime = res
            day = sources.data_day(lines) if name == "trevogi.md" else None
            if sources.is_stale(mtime, day, now, _hours(cfg, client)):
                stale[path] = client
            elif name == "trevogi.md" and lines[0].startswith("# Тревоги:"):
                fresh.add(path)
            if name == "trevogi.md":
                for e, is_unchecked in sources.parse_trevogi(lines, client, path):
                    events.append(e)
                    if is_unchecked:
                        unchecked.add(e.key)
            else:
                events.extend(sources.parse_prosby(lines, client, path, today))
    return events, unchecked, stale, fresh, notes, errors


def _ours(issues):
    """[(задача, ключи)] для задач, в описании которых есть наши метки."""
    out = []
    for issue in issues:
        keys = MARK_RE.findall(str(issue.get("description") or ""))
        if keys:
            out.append((issue, keys))
    return out


def _kyiv_day(stamp):
    try:
        dt = datetime.fromisoformat(str(stamp))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(KYIV).date()


def run(cfg, now, dry, out):
    """Один проход. st сохраняется только при dry=False."""
    today = now.astimezone(KYIV).date()
    st = state.load(cfg["state_file"])
    if st is None:
        if not dry:
            out("нет состояния. Первый запуск: python3 -m sobytiya --prinyat-tekushchee")
            return 1
        out("нет состояния: всё нынешнее считается новым")
        st = state.empty()

    last = st.get("last_run")
    if last and (now - datetime.fromisoformat(last)).total_seconds() > SLEEP_GAP:
        st["woke_at"] = now.isoformat(timespec="seconds")
    st["last_run"] = now.isoformat(timespec="seconds")

    def save():
        if not dry:
            state.save(cfg["state_file"], st)

    events, unchecked, stale, fresh, notes, errors = collect(cfg, now)
    track_alarms(st, events, fresh, now)
    for note in notes:
        out(note)
    for err in errors:
        out("ОШИБКА: " + err)

    # отбор новых
    pending = {}
    if cfg["sources"]["sroki"]:  # сроки, не влезшие в предел раньше
        for key, q in st["queue"].items():
            pending[key] = sources.Event("sroki", q["client"], key, q["line"], q["path"], q["day"])
    for e in events:
        if e.key in st["seen"] or e.key in unchecked:
            continue
        if e.kind != "sroki" and e.path in stale:
            continue
        pending[e.key] = e
    pending = {k: e for k, e in pending.items() if enabled(cfg, e.client)}
    for client in cfg["clients"]:
        if not enabled(cfg, client):
            out(f"клиент {client} выключен в config (enabled: false)")

    stale_paths = list(stale)
    for p in stale_paths:
        out(f"старые данные: {p}")
    need_stale = bool(stale_paths) and st["stale_day"] != today.isoformat()
    up = uptime()
    if up is not None and st.get("woke_at"):
        up = min(up, (now - datetime.fromisoformat(st["woke_at"])).total_seconds())
    if need_stale and up is not None and up <= MIN_UPTIME:
        out("ПК включён или проснулся меньше 2 ч назад: про старую сводку пока не пишем")
        need_stale = False

    for e in pending.values():  # очередь сроков пишется до сети: не потеряется при сбое
        if e.kind == "sroki":
            st["queue"][e.key] = {"client": e.client, "line": e.line, "path": e.path, "day": e.day}
    save()

    api = None
    try:
        api = paperclip.Paperclip(cfg["api"], cfg["company_id"], paperclip.read_key(cfg["key_file"]))
        issues = api.issues() if pending or need_stale else []
    except paperclip.ApiError as e:
        out(f"ОШИБКА: {e}")
        if not dry:
            return 1
        errors.append(str(e))
        issues = []

    ours = _ours(issues)
    known = {k for _, keys in ours for k in keys}

    for key in list(pending):
        if key in known:
            out(f"задача уже есть в Paperclip: {key}")
            mark_seen(st, pending.pop(key), now)
    stale_key = f"-:stale:{today.isoformat()}"
    if need_stale and stale_key in known:
        st["stale_day"] = today.isoformat()
        need_stale = False

    # счётчики за сутки: из состояния и из Paperclip (на случай сбоя после POST)
    if st["day"]["date"] != today.isoformat():
        st["day"] = {"date": today.isoformat(), "tasks": {}}
    created = st["day"]["tasks"]  # id задачи -> клиент
    for issue, keys in ours:
        if _kyiv_day(issue.get("createdAt")) == today:
            created.setdefault(str(issue.get("id")), keys[0].split(":", 1)[0])
    open_count = sum(1 for issue, _ in ours if issue.get("status") in OPEN)
    save()

    groups = []
    if need_stale:
        groups.append((tasks.STALE_KIND, "-", []))
    for kind in tasks.KINDS:
        for client in cfg["clients"]:
            found = [e for e in pending.values() if e.kind == kind and e.client == client]
            if found:
                groups.append((kind, client, found))

    failed = False
    made = 0
    for kind, client, found in groups:
        if open_count > cfg["max_open"]:
            out(f"открытых задач {open_count}, больше {cfg['max_open']}: новые не создаются")
            break
        if len(created) >= cfg["daily_limit"]:
            out(f"предел за сутки ({cfg['daily_limit']}): остальное ждёт")
            break
        if client != "-" and sum(1 for c in created.values() if c == client) >= cfg["daily_per_client"]:
            out(f"предел на клиента {client}: {kind} ждёт")
            continue
        if kind == tasks.STALE_KIND:
            hours = min(_hours(cfg, stale[p]) for p in stale_paths)  # самый строгий из устаревших
            title, priority, description = tasks.build_stale(stale_paths, hours, today, stale_key)
            agent, project = cfg["agents"]["teamlead"], ""
        else:
            c = cfg["clients"][client]
            title, priority, description = tasks.build(kind, client, c["mode"], found, today,
                                                       mailbox=c.get("mailbox", False))
            agent, project = cfg["agents"][tasks.assignee(kind, c["mode"])], c.get("project_id", "")
        issue = {
            "title": clean(title), "description": description, "status": "todo",
            "priority": priority, "assigneeAgentId": agent,
        }
        if kind != tasks.STALE_KIND:  # там исполнитель и проверяющий был бы один
            issue["executionPolicy"] = {
                "mode": "normal", "maxReviewRounds": 2,
                "stages": [{"type": "review", "participants": [
                    {"type": "agent", "agentId": cfg["agents"]["teamlead"]}]}],
            }
        if project:
            issue["projectId"] = project
        if dry:
            out(f"--- БЫЛА БЫ СОЗДАНА: {issue['title']} (исполнитель {agent}, {priority})")
            out(description)
            issue_id = f"dry-{made}"
        else:
            try:
                issue_id = api.create(issue)
            except paperclip.ApiError as e:
                out(f"ОШИБКА: {e}: {issue['title']}")
                failed = True
                continue
            out(f"создана задача: {issue['title']}")
        made += 1
        created[issue_id] = client
        open_count += 1
        if kind == tasks.STALE_KIND:
            st["stale_day"] = today.isoformat()
        for e in found:
            mark_seen(st, e, now)
        save()

    out(f"готово: задач {made}, режим {'пробный' if dry else 'боевой'}")
    return 1 if failed or errors else 0


def accept_current(cfg, now, dry, out):
    st = state.load(cfg["state_file"]) or state.empty()
    events, _, _, fresh, notes, errors = collect(cfg, now)
    track_alarms(st, events, fresh, now)
    for line in notes:
        out(line)
    if errors:  # иначе непрочитанное потом всплыло бы как новое
        for err in errors:
            out("ОШИБКА: " + err)
        return 1
    for e in events:
        mark_seen(st, e, now)
    if not dry:
        state.save(cfg["state_file"], st)
    out(f"принято как увиденное без задач: {len(events)}" + (" (пробно, не записано)" if dry else ""))
    return 0


def status(cfg, now, out):
    st = state.load(cfg["state_file"])
    out(f"live: {'да' if cfg.get('live') else 'нет (пробный режим)'}")
    if st is None:
        out("состояния нет: нужен --prinyat-tekushchee")
        return 0
    today = now.astimezone(KYIV).date().isoformat()
    count = len(st["day"]["tasks"]) if st["day"]["date"] == today else 0
    out(f"увиденных событий: {len(st['seen'])}")
    out(f"задач за сегодня: {count} из {cfg['daily_limit']}")
    out(f"сроков в очереди: {len(st['queue'])}")
    out(f"последнее «сводка не обновляется»: {st['stale_day'] or 'не было'}")
    return 0


def main(argv=None, now=None):
    parser = argparse.ArgumentParser(prog="sobytiya")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--once", action="store_true", help="один проход")
    mode.add_argument("--status", action="store_true")
    mode.add_argument("--prinyat-tekushchee", action="store_true", help="всё нынешнее считать увиденным")
    parser.add_argument("--dry-run", action="store_true", help="ничего не создавать и не писать")
    parser.add_argument("--config", default=os.path.join(HERE, "config.json"))
    try:
        args = parser.parse_args(argv)
    except SystemExit as e:
        return 0 if e.code == 0 else 1
    if not (args.once or args.status or args.prinyat_tekushchee or args.dry_run):
        parser.print_usage()
        return 1
    now = now or datetime.now(timezone.utc)

    def out(line):
        print(line, flush=True)

    try:
        cfg = load_config(args.config)
        if args.status:
            return status(cfg, now, out)
        dry = args.dry_run or (not args.prinyat_tekushchee and not cfg.get("live", False))
        if dry:
            return (accept_current if args.prinyat_tekushchee else run)(cfg, now, True, out)
        with state.lock(cfg["state_file"]):
            return (accept_current if args.prinyat_tekushchee else run)(cfg, now, False, out)
    except (ConfigError, state.StateError) as e:
        out(f"ОШИБКА: {e}")
        return 1
    except Exception as e:  # текст исключения не печатаем: в нём может быть лишнее
        out(f"ОШИБКА: {type(e).__name__}")
        return 1
