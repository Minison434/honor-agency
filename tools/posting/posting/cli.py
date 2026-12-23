"""Команды: check, approve, run --once, status. main(argv, deps) возвращает код выхода."""

import argparse
import json
import os
import sys
import time
from datetime import datetime, timezone

from posting import journal as journal_mod
from posting import publisher, status
from posting.config import Refusal, load_config
from posting.plan import APPROVE_KEYS, approval_state, gap_warnings, load_plan

GRAPH_BASE = "https://graph.facebook.com"


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        raise Refusal("ошибка использования: " + message)


def default_deps():
    return {
        "graph_base": GRAPH_BASE,
        "now": lambda: datetime.now(timezone.utc),
        "sleep": time.sleep,
        "input": input,
        "isatty": sys.stdin.isatty,
        "out": lambda line: print(line),
        "fetch": publisher.default_fetch,
        "opener": None,
        "after_append": None,
    }


def build_parser():
    p = _Parser(prog="posting")
    p.add_argument("--config", default="config.json", help="путь к config.json")
    sub = p.add_subparsers(dest="cmd")
    sub.required = True
    sub.add_parser("check", help="проверка без сети")
    ap = sub.add_parser("approve", help="ручное утверждение плана (только tty)")
    ap.add_argument("--by", default=None, help="имя утверждающего")
    rn = sub.add_parser("run", help="проход публикации")
    rn.add_argument("--once", action="store_true", help="один проход")
    sub.add_parser("status", help="состояние из журнала, без сети")
    return p


def _reuse_lines(plan, records):
    """Строки про повторный id. records = None — журнал не читается: []."""
    if records is None:
        return []
    return publisher.reuse_lines(plan, records)


def print_plan(cfg, plan, out):
    out("План: {} постов, plan_sha256: {}".format(len(plan.posts), plan.sha256))
    for post in plan.posts:
        out("- {} | {} | {} | файл {} ({}x{})".format(
            post.id, post.time.strftime("%Y-%m-%d %H:%M"), ",".join(post.platforms),
            post.file, post.width, post.height))
        out("  подпись: " + post.caption.replace("\n", "\n           "))
    state, info = approval_state(cfg, plan)
    if state == "ok":
        out("утверждение: есть ({}, {})".format(info["approved_at"], info["approved_by"]))
    elif state == "mismatch":
        out("утверждение: approve.json относится к другому плану")
        out("  plan_sha256 в approve.json: {}".format(info))
        out("  plan_sha256 фактический:    {}".format(plan.sha256))
    else:
        out("утверждение: нет (approve.json не создан)")
    for a, b in gap_warnings(plan):
        out("ВНИМАНИЕ: посты {} и {} ближе 3 часов друг к другу".format(a, b))
    records = _records_or_none(cfg)
    if records is None:
        out("ВНИМАНИЕ: журнал не читается, проверка повторных id не выполнена")
    for line in _reuse_lines(plan, records):
        out(line)


def cmd_check(args, d):
    cfg = load_config(args.config)
    plan = load_plan(cfg)
    print_plan(cfg, plan, d["out"])
    return 0


def cmd_approve(args, d):
    if not d["isatty"]():
        raise Refusal("approve: нужен терминал (stdin не tty)")
    cfg = load_config(args.config)
    plan = load_plan(cfg)
    print_plan(cfg, plan, d["out"])
    answer = d["input"]("Введите первые 8 символов plan_sha256: ")
    if answer.strip() != plan.sha256[:8]:
        raise Refusal("не совпало, approve.json не записан")
    rec = {
        "plan_sha256": plan.sha256,
        "approved_at": d["now"]().astimezone(timezone.utc).isoformat(timespec="seconds"),
        "approved_by": args.by or "не указан",
    }
    assert set(rec) == set(APPROVE_KEYS)
    status.atomic_write(os.path.join(cfg.plan_dir, "approve.json"),
                        json.dumps(rec, ensure_ascii=False, indent=2) + "\n")
    d["out"]("approve.json записан")
    return 0


def _records_or_none(cfg):
    try:
        return journal_mod.Journal(cfg.data_dir, now=None).records()
    except Refusal:
        return None


def _plan_reuse_lines(cfg, records):
    """Для run: план читаем заново (без сети). Не читается — []."""
    try:
        plan = load_plan(cfg)
    except Refusal:
        return []
    return _reuse_lines(plan, records)


def cmd_run(args, d):
    if not args.once:
        raise Refusal("run: нужен флаг --once")
    cfg = load_config(args.config)
    with journal_mod.lock(cfg.data_dir) as got:
        if not got:
            return 0
        mode = "live" if cfg.live else "сухой режим (live: false)"
        try:
            code, text, mode = publisher.run_once(cfg, d)
        except Refusal as e:
            code, text = 1, "отказ: {}".format(e)
        records = None
        try:
            records = journal_mod.Journal(cfg.data_dir, now=d["now"]).records()
        except Refusal:
            records = None
        warnings = _plan_reuse_lines(cfg, records)
        for line in warnings:
            d["out"](line)
        status.atomic_write(os.path.join(cfg.dir, "status.md"),
                            status.render(d["now"](), mode, text, records, warnings))
        d["out"]("итог: " + text)
        return code


def cmd_status(args, d):
    cfg = load_config(args.config)
    text = status.render(d["now"](), None, None, _records_or_none(cfg))
    d["out"](text.rstrip("\n"))
    return 0


def main(argv=None, deps=None):
    argv = sys.argv[1:] if argv is None else list(argv)
    d = default_deps()
    if deps:
        d.update(deps)
    try:
        args = build_parser().parse_args(argv)
        handler = {"check": cmd_check, "approve": cmd_approve,
                   "run": cmd_run, "status": cmd_status}[args.cmd]
        return handler(args, d)
    except Refusal as e:
        print("ОТКАЗ: {}".format(e), file=sys.stderr)
        return 1
