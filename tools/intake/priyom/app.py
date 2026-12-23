"""Запуск приёма.

Порядок без потерь и дублей: срез на диск, затем «в пути» в состояние, затем POST, затем метки.
Оборвалось: на следующем запуске метка priyom:<ключ> ищется в Paperclip. Нашлась: метки чатов
записываются. Не нашлась: ничего не создано, собираем заново.
"""

import argparse
import json
import os
import re
import sys
from datetime import datetime, timezone

from sobytiya import app as base
from sobytiya import paperclip, state
from sobytiya.sources import KYIV

from . import chats, marks, texts

MARK_RE = re.compile(r"^priyom:(\S+)$", re.MULTILINE)
NUMBERS = ("daily_limit", "daily_per_client", "quiet_minutes", "max_wait_minutes", "context",
           "new_chat_hours")


def load_config(path):
    cfg = base.load_config(path)
    p = cfg.get("priyom")
    if not isinstance(p, dict):
        raise base.ConfigError("config: нет раздела priyom")
    for k in ("state_file", "honor_dir"):
        if not isinstance(p.get(k), str) or not p[k]:
            raise base.ConfigError(f"config: priyom: нет строки {k}")
    for k in NUMBERS:
        if type(p.get(k)) is not int or p[k] < 0:
            raise base.ConfigError(f"config: priyom: {k} должно быть целым числом")
    if not isinstance(p.get("live", False), bool):
        raise base.ConfigError("config: priyom: live должен быть true или false")
    names = p.get("our_names")
    if not isinstance(names, list) or not all(isinstance(n, str) for n in names):
        raise base.ConfigError("config: priyom: our_names это список строк")
    lists = p.get("chats")
    if not isinstance(lists, dict):
        raise base.ConfigError("config: priyom: нет chats")
    for client, items in lists.items():
        if client not in cfg["clients"] or not isinstance(items, list) or not all(
                isinstance(c, str) and c and not os.path.isabs(c) and ".." not in c.split("/")
                for c in items):
            raise base.ConfigError(f"config: priyom: chats.{client}: клиент из clients, "
                                   "пути чатов внутри inbox_dir")
    here = os.path.dirname(os.path.abspath(path))
    p["state_file"] = os.path.join(here, p["state_file"])
    p["honor_path"] = os.path.join(here, os.path.expanduser(p["honor_dir"]))
    p["asr_dir"] = os.path.join(here, p["asr_dir"]) if p.get("asr_dir") else ""
    return cfg


def empty():
    return {"version": 1, "chats": {}, "day": {"date": "", "tasks": {}}, "inflight": {}}


def load_state(path):
    try:
        with open(path, encoding="utf-8") as fh:
            st = json.load(fh)
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as e:
        raise state.StateError(f"состояние не читается ({type(e).__name__}): {path}. Файл не тронут.")
    ok = (isinstance(st, dict) and st.get("version") == 1
          and isinstance(st.get("chats"), dict)
          and all(isinstance(c, dict) and type(c.get("mark")) is int
                  and isinstance(c.get("known"), dict) and isinstance(c.get("voice"), dict)
                  for c in st["chats"].values())
          and isinstance(st.get("day"), dict) and isinstance(st["day"].get("date"), str)
          and isinstance(st["day"].get("tasks"), dict)
          and isinstance(st.get("inflight"), dict)
          and all(isinstance(f, dict) and isinstance(f.get("key"), str)
                  and isinstance(f.get("issue"), str) and isinstance(f.get("commit"), dict)
                  for f in st["inflight"].values()))
    if not ok:
        raise state.StateError(f"состояние битое: {path}. Файл не тронут.")
    return st


def each_chat(cfg, out, errors):
    """(клиент, путь чата из config, сообщения) для всех чатов белого списка."""
    p = cfg["priyom"]
    for client, items in p["chats"].items():
        if not base.enabled(cfg, client):
            out(f"клиент {client} выключен в config (enabled: false)")
            continue
        for chat in items:
            try:
                msgs = chats.read_chat(os.path.join(cfg["inbox_dir"], chat), p["asr_dir"])
            except chats.ChatError as e:
                errors.append(str(e))
                continue
            if msgs is None:
                out(f"нет messages.jsonl: {chat}")
                continue
            yield client, chat, msgs


def accept_current(cfg, now, hours, dry, out):
    p = cfg["priyom"]
    st = load_state(p["state_file"]) or empty()
    errors, n = [], 0
    for client, chat, msgs in each_chat(cfg, out, errors):
        st["chats"][f"{client}|{chat}"] = marks.initial(msgs, now, hours)
        st["inflight"].pop(client, None)
        n += 1
    for err in errors:
        out("ОШИБКА: " + err)
    if not dry:
        state.save(p["state_file"], st)
    out(f"принято чатов: {n}, последние {hours} ч оставлены новыми" + (" (пробно)" if dry else ""))
    return 1 if errors else 0


def _todo_task(issues, client):
    for issue in issues:
        if issue.get("status") == "todo" and any(
                k.startswith(client + ":") for k in MARK_RE.findall(str(issue.get("description") or ""))):
            return str(issue.get("id"))
    return ""


def _sent(api, issues, flight):
    """id задачи, если отправка из прошлого запуска дошла, иначе None."""
    marker = flight["key"]
    if flight["issue"]:
        try:
            found = api.comments(flight["issue"])
        except paperclip.ApiError as e:
            if e.status == 404:
                return None
            raise
        hit = any(marker in MARK_RE.findall(str(c.get("body") or "")) for c in found)
        return flight["issue"] if hit else None
    for issue in issues:
        if marker in MARK_RE.findall(str(issue.get("description") or "")):
            return str(issue.get("id"))
    return None


def run(cfg, now, dry, out):
    p = cfg["priyom"]
    today = now.astimezone(KYIV).date()
    st = load_state(p["state_file"])
    if st is None:
        if not dry:
            out("нет состояния. Первый запуск: python3 -m priyom --prinyat-tekushchee [--hvost N]")
            return 1
        out(f"нет состояния: пробуем по последним {p['new_chat_hours']} ч")
        st = empty()

    def save():
        if not dry:
            state.save(p["state_file"], st)

    errors = []
    found = {}  # клиент -> [(чат, сообщения, отобранное)]
    for client, chat, msgs in each_chat(cfg, out, errors):
        cs = st["chats"].get(f"{client}|{chat}")
        if cs is None:  # чат впервые: не вываливаем всю историю
            cs = st["chats"][f"{client}|{chat}"] = marks.initial(msgs, now, p["new_chat_hours"])
            out(f"новый чат: {chat}, берём последние {p['new_chat_hours']} ч")
        found.setdefault(client, []).append((chat, msgs, cs))
    save()

    api, issues = None, []
    try:
        api = paperclip.Paperclip(cfg["api"], cfg["company_id"], paperclip.read_key(cfg["key_file"]))
        if found or st["inflight"]:
            issues = api.issues()
    except paperclip.ApiError as e:
        out(f"ОШИБКА: {e}")
        if not dry:
            return 1
        errors.append(str(e))

    if st["day"]["date"] != today.isoformat():
        st["day"] = {"date": today.isoformat(), "tasks": {}}
    created = st["day"]["tasks"]  # id задачи -> клиент
    for issue in issues:
        keys = MARK_RE.findall(str(issue.get("description") or ""))
        if keys and base._kyiv_day(issue.get("createdAt")) == today:
            created.setdefault(str(issue.get("id")), keys[0].split(":", 1)[0])

    def commit(client, data):
        for chat, one in data.items():
            cs = st["chats"].get(f"{client}|{chat}")
            if cs is not None:
                marks.apply(cs, one)

    blocked = set()  # не знаем, дошла ли прошлая отправка: клиента не трогаем
    for client, flight in list(st["inflight"].items()):
        if dry:
            break
        try:
            issue_id = _sent(api, issues, flight)
        except paperclip.ApiError as e:
            errors.append(str(e))
            blocked.add(client)
            continue
        if issue_id is not None:
            out(f"прошлая отправка по {client} дошла, отмечаю прочитанным")
            commit(client, flight["commit"])
            if not flight["issue"]:
                created.setdefault(issue_id, client)
        del st["inflight"][client]
        save()

    ours = {n.strip().casefold() for n in p["our_names"]}
    made = 0
    for client, items in found.items():
        if client in blocked:
            continue
        batches = []
        for chat, msgs, cs in items:
            picked = marks.pending(msgs, cs)
            if marks.ready(msgs, picked, now, p["quiet_minutes"], p["max_wait_minutes"]):
                batches.append((chat, msgs, picked))
            elif marks.count(picked):
                out(f"{chat}: ещё пишут, ждём")
        if not batches:
            continue
        total = sum(marks.count(b[2]) for b in batches)
        target = _todo_task(issues, client)
        if not target:
            if len(created) >= p["daily_limit"]:
                out(f"{client}: предел задач за сутки ({p['daily_limit']}), копим")
                continue
            if sum(1 for c in created.values() if c == client) >= p["daily_per_client"]:
                out(f"{client}: предел задач на клиента за сутки ({p['daily_per_client']}), копим")
                continue
        c = cfg["clients"][client]
        key = texts.batch_key(client, batches)
        content = texts.build_slice(client, batches, ours, p["context"], now)
        folder = os.path.join(p["honor_path"], client, "01_priyom")
        path = os.path.join(folder, "<дата-время>.md") if dry else texts.write_slice(folder, now, content)
        shown = path.replace(p["honor_path"], p["honor_dir"].rstrip("/"), 1)
        if target:
            body = texts.comment(total, shown, key)
        else:
            body = texts.description(client, total, shown, p["honor_dir"].rstrip("/"),
                                     c["mode"] == base.tasks.WATCH, cfg["agents"], key)
        if dry:
            what = f"КОММЕНТАРИЙ к {target}" if target else f"ЗАДАЧА {texts.title(client, total, now)}"
            out(f"--- БЫЛО БЫ: {what}\n{body}\n--- СРЕЗ\n{content}")
            made += 1
            continue
        data = {chat: marks.commit_data(picked, now) for chat, _, picked in batches}
        st["inflight"][client] = {"key": key, "issue": target, "commit": data}
        save()
        try:
            if target:
                api.comment(target, body)
                out(f"{client}: дописал в задачу приёма ({total})")
            else:
                issue = {
                    "title": texts.title(client, total, now), "description": body, "status": "todo",
                    "priority": "high", "assigneeAgentId": cfg["agents"]["strateg"],
                    "executionPolicy": {
                        "mode": "normal", "maxReviewRounds": 2,
                        "stages": [{"type": "review", "participants": [
                            {"type": "agent", "agentId": cfg["agents"]["teamlead"]}]}],
                    },
                }
                if c.get("project_id"):
                    issue["projectId"] = c["project_id"]
                created[api.create(issue)] = client
                out(f"{client}: создана задача приёма ({total})")
        except paperclip.ApiError as e:
            errors.append(f"{client}: {e}")
            continue  # inflight остаётся, разберёмся в следующий запуск
        made += 1
        commit(client, data)
        del st["inflight"][client]
        save()

    save()
    for err in errors:
        out("ОШИБКА: " + err)
    out(f"готово: подано {made}, режим {'пробный' if dry else 'боевой'}")
    return 1 if errors else 0


def status(cfg, now, out):
    p = cfg["priyom"]
    st = load_state(p["state_file"])
    out(f"live: {'да' if p.get('live') else 'нет (пробный режим)'}")
    if st is None:
        out("состояния нет: нужен --prinyat-tekushchee")
        return 0
    today = now.astimezone(KYIV).date().isoformat()
    n = len(st["day"]["tasks"]) if st["day"]["date"] == today else 0
    out(f"чатов с меткой: {len(st['chats'])}")
    out(f"задач приёма за сегодня: {n} из {p['daily_limit']}")
    out(f"голосовых без расшифровки: {sum(len(c['voice']) for c in st['chats'].values())}")
    out(f"отправок без подтверждения: {len(st['inflight'])}")
    return 0


def main(argv=None, now=None):
    parser = argparse.ArgumentParser(prog="priyom")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--once", action="store_true", help="один проход")
    mode.add_argument("--status", action="store_true")
    mode.add_argument("--prinyat-tekushchee", action="store_true", help="всё нынешнее прочитано")
    parser.add_argument("--hvost", type=int, default=0, help="последние N часов считать новыми")
    parser.add_argument("--dry-run", action="store_true", help="ничего не создавать и не писать")
    parser.add_argument("--config", default=os.path.join(base.HERE, "config.json"))
    try:
        args = parser.parse_args(argv)
    except SystemExit as e:
        return 0 if e.code == 0 else 1
    if args.hvost < 0 or not (args.once or args.status or args.prinyat_tekushchee or args.dry_run):
        parser.print_usage()
        return 1
    now = now or datetime.now(timezone.utc)

    def out(line):
        print(line, flush=True)

    try:
        cfg = load_config(args.config)
        if args.status:
            return status(cfg, now, out)
        dry = args.dry_run or (not args.prinyat_tekushchee and not cfg["priyom"].get("live", False))

        def act():
            if args.prinyat_tekushchee:
                return accept_current(cfg, now, args.hvost, dry, out)
            return run(cfg, now, dry, out)

        if dry:
            return act()
        with state.lock(cfg["priyom"]["state_file"]):
            return act()
    except (base.ConfigError, state.StateError) as e:
        out(f"ОШИБКА: {e}")
        return 1
    except Exception as e:  # текст исключения не печатаем
        out(f"ОШИБКА: {type(e).__name__}")
        return 1
