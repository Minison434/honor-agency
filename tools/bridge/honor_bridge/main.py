"""Точка входа: читает данные сторожа и переписку, пишет файлы клиентов и сводку.

Наружу ничего не шлёт. Пишет в out_dir каждого клиента (по умолчанию inbox_dir/<key>/guard/),
в inbox_dir/_svodka/ и в state_dir.

Шаг сначала собирает данные, потом пишет файл. Сбой записи не теряет данные: они идут в сводку,
а клиент получает строку «НЕ ПРОВЕРЕНО» (unchecked).
"""

import argparse
import json
import os
import re
import stat
import sys
from datetime import datetime, timedelta, timezone

from . import cifry, guard, prosby, sroki, svodka
from .common import KYIV, write_text

DAY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
EMPTY_PERIODS = "нет данных"
REQUIRED_PATHS = ("metaguard_dir", "inbox_dir", "state_dir")
MISSING = (FileNotFoundError, NotADirectoryError)
UNCHECKED_NO_DATA = "нет данных сторожа"
UNCHECKED_BAD_DATA = "свежие данные сторожа не читаются"
UNCHECKED_NO_CLIENT = "клиента нет в данных сторожа"
UNCHECKED_COLLECT = "сторож собрал не всё"


class ConfigError(Exception):
    pass


def _str_list(v):
    return isinstance(v, list) and all(isinstance(x, str) and x.strip() for x in v)


def load_config(path):
    """Читает и проверяет config. Текст ошибки без содержимого файла."""
    try:
        with open(path, encoding="utf-8") as fh:
            cfg = json.load(fh)
    except (OSError, ValueError):
        raise ConfigError("config: файл не читается или не JSON")
    if not isinstance(cfg, dict):
        raise ConfigError("config: корень должен быть объектом")
    for k in REQUIRED_PATHS:
        if not isinstance(cfg.get(k), str) or not cfg[k].strip():
            raise ConfigError(f"config: нет строки {k}")
    if "asr_dir" in cfg and (not isinstance(cfg["asr_dir"], str) or not cfg["asr_dir"].strip()):
        raise ConfigError("config: asr_dir должен быть строкой")
    clients = cfg.get("clients")
    if not isinstance(clients, list):
        raise ConfigError("config: нет списка clients")
    for c in clients:
        key = c.get("key") if isinstance(c, dict) else None
        if not isinstance(key, str) or not key.strip() or not isinstance(c.get("mode"), str):
            raise ConfigError("config: у клиента нет key или mode")
        if key in (".", "..") or "/" in key or "\\" in key:
            raise ConfigError("config: недопустимый key клиента")
        if "out_dir" in c and (not isinstance(c["out_dir"], str) or not c["out_dir"].strip()):
            raise ConfigError("config: недопустимый out_dir клиента")
        for k in ("extra_chats", "keywords", "mention_chats"):
            if k in c and not _str_list(c[k]):
                raise ConfigError(f"config: {k} клиента — список строк")
    return cfg


def _load_json(path):
    """(dict или None, 'ok' | 'missing' | 'bad')."""
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except MISSING:
        return None, "missing"
    except (OSError, ValueError):
        return None, "bad"
    if isinstance(data, dict):
        return data, "ok"
    return None, "bad"


def _read_svodka(path):
    """(текст, 'ok' | 'missing' | 'bad'). Нет файла — пустой текст без ошибки."""
    try:
        with open(path, encoding="utf-8") as fh:
            return fh.read(), "ok"
    except MISSING:
        return "", "missing"
    except (OSError, ValueError):
        return "", "bad"


def _find_metaguard(metaguard_dir):
    """(found, bad). found = (день, guard, metrics, svodka_text) самой поздней папки с данными или None.

    bad — путь, который не читается: сама metaguard_dir или свежая папка, где файлы есть, но
    не читаются или битые. Тогда found может быть от более старой папки.
    """
    try:
        listing = os.listdir(metaguard_dir)
    except MISSING:
        return None, None
    except OSError:
        return None, metaguard_dir
    bad = None
    for name in sorted((n for n in listing if DAY_RE.match(n)), reverse=True):
        folder = os.path.join(metaguard_dir, name)
        guard_data, gst = _load_json(os.path.join(folder, "guard.json"))
        metrics, mst = _load_json(os.path.join(folder, "metrics.json"))
        if "bad" in (gst, mst):
            bad = bad or folder
            continue
        if gst == "missing" or mst == "missing":
            continue
        text, tst = _read_svodka(os.path.join(folder, "svodka.md"))
        if tst == "bad":
            bad = bad or folder
        return (name, guard_data, metrics, text), bad
    return None, bad


def _load_state(state_dir, errors):
    """(state, можно_писать). Нечитаемый state не перезаписываем."""
    path = os.path.join(state_dir, "state.json")
    try:
        with open(path, encoding="utf-8") as fh:
            st = json.load(fh)
    except MISSING:
        return {}, True
    except OSError as e:
        errors.append(f"state: state.json: {type(e).__name__}")
        return {}, False
    except ValueError:
        st = None
    if isinstance(st, dict):
        return st, True
    try:
        os.replace(path, path + ".broken")
    except OSError:
        pass
    errors.append("state: state.json битый, сохранён как state.json.broken")
    return {}, True


def _add(unchecked, reason):
    if reason not in unchecked:
        unchecked.append(reason)


def _fail(errors, unchecked, key, what, exc):
    """Ошибка шага: строка в errors и причина «НЕ ПРОВЕРЕНО». Текст исключения не пишем."""
    reason = f"{what}: {type(exc).__name__}"
    errors.append(f"{key}: {reason}")
    _add(unchecked, reason)


def _step(errors, unchecked, key, what, fn, *args):
    try:
        return fn(*args), True
    except Exception as e:
        _fail(errors, unchecked, key, what, e)
        return None, False


def _write(errors, unchecked, key, out, name, text):
    try:
        write_text(os.path.join(out, name), text)
    except Exception as e:
        _fail(errors, unchecked, key, f"запись {name}", e)
        return False
    return True


def _norm(name):
    return str(name).strip().casefold()


def _is_file(path):
    try:
        return stat.S_ISREG(os.stat(path).st_mode)
    except MISSING:
        return False


def _listdir(path):
    try:
        return os.listdir(path)
    except MISSING:
        return []


def _safe_mtime(path):
    """datetime mtime или None, если файла нет. Другие ошибки доступа идут наверх."""
    try:
        return datetime.fromtimestamp(os.stat(path).st_mtime, timezone.utc)
    except MISSING:
        return None


def _hours(delta):
    return int(delta.total_seconds() // 3600)


def _out_dir(inbox, c):
    if c.get("out_dir"):
        return os.path.join(inbox, c["out_dir"])
    return os.path.join(inbox, c["key"], "guard")


def _csv_path(inbox, key, account_id):
    direct = os.path.join(inbox, key, "meta", "insights", "ad_daily.csv")
    if _is_file(direct):
        return direct
    meta = os.path.join(inbox, key, "meta")
    acts = []
    for name in sorted(_listdir(meta)):
        if not name.startswith("act_"):
            continue
        p = os.path.join(meta, name, "insights", "ad_daily.csv")
        if _is_file(p):
            acts.append(p)
    if not acts:
        return None
    if account_id:
        want = str(account_id).removeprefix("act_")
        for p in acts:
            act = os.path.basename(os.path.dirname(os.path.dirname(p)))
            if act.removeprefix("act_") == want:
                return p
    return acts[0]


def _walk_error(err):
    if isinstance(err, MISSING):
        return
    raise err


def _chat_files(inbox, key):
    """Все chat.md под inbox/<key>/, кроме папки guard в корне клиента. Ошибка обхода — исключение."""
    root = os.path.join(inbox, key)
    try:
        if not stat.S_ISDIR(os.stat(root).st_mode):
            return []
    except MISSING:
        return []
    guard_dir = os.path.join(root, "guard")
    out = []
    for dirpath, dirnames, filenames in os.walk(root, onerror=_walk_error):
        dirnames[:] = [d for d in dirnames if os.path.join(dirpath, d) != guard_dir]
        if "chat.md" in filenames:
            out.append(os.path.join(dirpath, "chat.md"))
    return sorted(out)


def _plan_chats(inbox, c):
    """([(имя чата, путь)], ошибка обхода или None). Чаты клиента: свои и extra_chats без повторов."""
    key = c["key"]
    own, walk_exc = [], None
    try:
        own = _chat_files(inbox, key)
    except Exception as e:
        walk_exc = e
    extra = [os.path.join(inbox, p) for p in c.get("extra_chats") or []]
    paths, seen = [], set()
    for p in own + extra:
        rp = os.path.realpath(p)
        if rp in seen:
            continue
        seen.add(rp)
        paths.append(p)
    base = os.path.join(inbox, key)
    named, used = [], set()
    for p in paths:
        folder = os.path.dirname(p)
        name = os.path.basename(folder)
        if name in used:
            name = os.path.relpath(folder, base)
        used.add(name)
        named.append((name, p))
    return named, walk_exc


def _parse_plan(plan, asr_dir, key, errors, unchecked):
    """Читает каждый чат в своём try. Сбойные — в errors/unchecked, остальные остаются."""
    chats = {}
    for name, path in plan:
        try:
            chats[name] = prosby.parse_chat(path, asr_dir, os.path.basename(os.path.dirname(path)))
        except Exception as e:
            _fail(errors, unchecked, key, "просьбы", e)
    return chats


def _guard_part(key, findings, checked, data_day, state, svodka_text):
    collect = any(isinstance(f, dict) and f.get("account") == key and f.get("check") == "collect"
                  for f in findings)
    text, items = guard.build_guard(key, findings, checked, data_day, state, svodka_text)
    return text, items, collect


def _read_extra(e):
    """(имя, текст, mtime исходника) для extra_reports."""
    path, name = e["path"], e["name"]
    if not isinstance(name, str) or not name or os.sep in name or name in (".", ".."):
        raise ValueError("bad name")
    with open(path, encoding="utf-8") as fh:
        text = fh.read()
    return name, text, _safe_mtime(path)


def _build_cifry(key, inbox, acc, today, fb):
    currency = (acc.get("currency") if isinstance(acc, dict) else None) or "?"
    account_id = acc.get("account_id") if isinstance(acc, dict) else None
    csv_path = _csv_path(inbox, key, account_id)
    text, data = cifry.build_cifry(key, currency, acc, csv_path, today, fb)
    return text, data, csv_path


def _req_part(key, chats, our, ignore, since, waiting_since, hours, days, shared_names, keywords, now,
              mention_names=(), our_nicks=(), work_words=()):
    requests = prosby.find_requests(chats, our, ignore, since, shared_names, keywords, now=now,
                                    waiting_since=waiting_since, mention_chat_names=mention_names,
                                    our_nicks=our_nicks, work_words=work_words)
    return requests, prosby.render(key, requests, hours, days)


def _do_sroki_msgs(key, chats, our, ignore, since, shared_names, keywords):
    msgs = []
    for name, items in chats.items():
        for m in items:
            if m["dt"] < since:
                continue
            if _norm(m["author"]) in our or _norm(m["author"]) in ignore:
                continue
            if prosby.is_request(m["text"]):
                msgs.append({"client": key, "chat": name, "author": m["author"],
                             "dt": m["dt"], "text": m["text"],
                             "unclear": name in shared_names and prosby.is_unclear(m["text"], keywords)})
    return msgs


def _stale_lines(now, cfg, metrics, clients_info, chat_paths, extra_mtimes):
    limit = timedelta(hours=cfg.get("stale_hours", 26))
    lines = []
    collected = metrics.get("collected_at") if isinstance(metrics, dict) else None
    try:
        dt = datetime.fromisoformat(str(collected).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            raise ValueError
    except ValueError:
        dt = None
    if dt is not None and now - dt > limit:
        lines.append(f"metaguard: {_hours(now - dt)} ч назад")

    chat_times = [t for paths in chat_paths.values() for p in paths
                  if (t := _safe_mtime(p)) is not None]
    if not chat_times:
        lines.append("переписка: не найдена")
    else:
        newest = max(chat_times)
        if now - newest > limit:
            lines.append(f"переписка: {_hours(now - newest)} ч назад")

    for key, csv_path in clients_info:
        t = _safe_mtime(csv_path) if csv_path else None
        if t is not None and now - t > limit:
            lines.append(f"кабинет {key}: {_hours(now - t)} ч назад")
    for name, t in extra_mtimes:
        if t is not None and now - t > limit:
            lines.append(f"отчёт {name}: {_hours(now - t)} ч назад")
    return lines


def _run(cfg, now):
    errors = []
    inbox = cfg["inbox_dir"]
    clients = cfg["clients"]
    our = {_norm(a) for a in cfg.get("our_authors") or []}
    ignore = {_norm(a) for a in cfg.get("ignore_authors") or []}
    lookback = timedelta(hours=cfg.get("lookback_hours", 48))
    hours = cfg.get("lookback_hours", 48)
    days = cfg.get("waiting_days", 7)
    # окно ждущих не короче окна просьб
    waiting_back = max(timedelta(days=days), lookback)
    sroki_back = timedelta(days=cfg.get("sroki_lookback_days", 45))
    sroki_days = cfg.get("sroki_days", 14)
    deviation = cfg.get("deviation_pct", 30)
    asr_dir = cfg.get("asr_dir") or None
    our_nicks = list(cfg.get("our_nicks") or [])
    work_words = list(cfg.get("work_words") or [])
    today = now.astimezone(KYIV).date()

    found, bad = _find_metaguard(cfg["metaguard_dir"])
    if bad:
        errors.append(f"сторож: {bad}: не читается")
    if found is None:
        data_day, guard_data, metrics, svodka_text = None, None, None, ""
        accounts = {}
        if not bad:
            errors.append("сторож: нет данных")
    else:
        data_day, guard_data, metrics, svodka_text = found
        accounts = metrics.get("accounts")
        if not isinstance(accounts, dict):
            accounts = {}

    state, state_writable = _load_state(cfg["state_dir"], errors)

    plans = {c["key"]: _plan_chats(inbox, c) for c in clients}
    owners = {}
    for c in clients:
        for _, path in plans[c["key"]][0]:
            keys = owners.setdefault(os.path.realpath(path), [])
            if c["key"] not in keys:
                keys.append(c["key"])
    shared = {rp for rp, keys in owners.items() if len(keys) >= 2}

    svod_clients, chat_paths, clients_info, extra_mtimes, sroki_msgs = [], {}, [], [], []
    for c in clients:
        key, mode = c["key"], c["mode"]
        out = _out_dir(inbox, c)
        acc = accounts.get(key)
        periods = acc.get("periods") if isinstance(acc, dict) else None
        checked = key in accounts and periods != EMPTY_PERIODS
        unchecked = []
        rec = {"key": key, "mode": mode, "out": out, "items": [], "requests": [],
               "data": None, "unchecked": unchecked}
        if bad:
            _add(unchecked, UNCHECKED_BAD_DATA)
        elif found is None:
            _add(unchecked, UNCHECKED_NO_DATA)
        if found is not None and not checked:
            _add(unchecked, UNCHECKED_NO_CLIENT)

        if found is not None:
            findings = guard_data.get("findings") or []
            res, ok = _step(errors, unchecked, key, "тревоги", _guard_part, key, findings,
                            checked, data_day, state, svodka_text)
            if ok:
                text, items, collect = res
                rec["items"] = items
                if collect:
                    _add(unchecked, UNCHECKED_COLLECT)
                _write(errors, unchecked, key, out, "trevogi.md", text)

        for e in c.get("extra_reports") or []:
            res, ok = _step(errors, unchecked, key, "отчёт", _read_extra, e)
            if not ok:
                continue
            name, text, mtime = res
            extra_mtimes.append((name, mtime))
            _write(errors, unchecked, key, out, name, text)

        res, ok = _step(errors, unchecked, key, "цифры", _build_cifry, key, inbox, acc, today,
                        bool(c.get("fb_page_transitions", False)))
        csv_path = None
        if ok:
            text, data, csv_path = res
            rec["data"] = data
            _write(errors, unchecked, key, out, "cifry.md", text)
        clients_info.append((key, csv_path))

        plan, walk_exc = plans[key]
        chat_paths[key] = [p for _, p in plan]
        if walk_exc is not None:
            _fail(errors, unchecked, key, "просьбы", walk_exc)
        chats = _parse_plan(plan, asr_dir, key, errors, unchecked)
        shared_names = {name for name, path in plan if os.path.realpath(path) in shared}
        keywords = list(c.get("keywords") or [])
        mention_names = list(c.get("mention_chats") or [])
        res, ok = _step(errors, unchecked, key, "просьбы", _req_part, key, chats, our, ignore,
                        now - lookback, now - waiting_back, hours, days, shared_names, keywords, now,
                        mention_names, our_nicks, work_words)
        if ok:
            requests, text = res
            src_of = {name: os.path.realpath(path) for name, path in plan}
            for r in requests:
                rp = src_of[r["chat"]]
                r["src"] = rp
                r["shared_with"] = list(owners[rp]) if rp in shared else None
            rec["requests"] = requests
            _write(errors, unchecked, key, out, "prosby.md", text)
        msgs, _ = _step(errors, unchecked, key, "сроки", _do_sroki_msgs, key, chats, our, ignore,
                        now - sroki_back, shared_names, keywords)
        sroki_msgs.extend(msgs or [])
        svod_clients.append(rec)

    try:
        stale = _stale_lines(now, cfg, metrics, clients_info, chat_paths, extra_mtimes)
    except Exception as e:
        errors.append(f"_svodka: старые данные: {type(e).__name__}")
        stale = []

    svodka_dir = os.path.join(inbox, "_svodka")
    sroki_items = []
    try:
        md, sroki_items = sroki.build_sroki(cfg.get("sroki") or [], sroki_msgs, today, sroki_days)
        write_text(os.path.join(svodka_dir, "sroki.md"), md)
    except Exception as e:
        errors.append(f"_svodka: sroki: {type(e).__name__}")

    if state_writable:
        try:
            write_text(os.path.join(cfg["state_dir"], "state.json"),
                       json.dumps(state, ensure_ascii=False, indent=2) + "\n")
        except Exception as e:
            errors.append(f"state: запись: {type(e).__name__}")

    try:
        text = svodka.build_svodka(now, today, svod_clients, errors, stale, sroki_items, deviation)
        write_text(os.path.join(svodka_dir, "segodnya.md"), text)
    except Exception as e:
        errors.append(f"_svodka: segodnya: {type(e).__name__}")

    return len(clients), errors


def main(argv=None, now=None):
    parser = argparse.ArgumentParser(prog="honor-bridge")
    parser.add_argument("--config", required=True, help="путь к config.json")
    try:
        args = parser.parse_args(argv)
    except SystemExit as e:
        return int(e.code or 0)
    try:
        cfg = load_config(args.config)
    except ConfigError as e:
        print(f"honor-bridge: {e}", file=sys.stderr)
        return 2
    prosby.KEEP_WORDS.clear()
    keep = cfg.get("keep_words")
    if _str_list(keep):
        prosby.KEEP_WORDS.update(x.strip().lower() for x in keep)
    if now is None:
        now = datetime.now(timezone.utc)
    n, errors = _run(cfg, now)
    print(f"honor-bridge: клиентов {n}, ошибок {len(errors)}")
    return 1 if errors else 0
