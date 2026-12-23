"""CLI: check | run --once | status | delete-person IGSID.

main(argv, now=None, base=None): now — функция без аргументов, даёт aware datetime;
base — только для тестов (фейковый сервер на 127.0.0.1). Из config и env не берётся.
"""

import argparse
import os
from datetime import datetime, timezone

from . import engine
from . import zhdut
from . import journal as jn
from . import status as st
from .config import Refusal, load_config
from .graph import read_token
from .match import load_rules


def _check(cfg, now):
    if not cfg.ig_user_id:
        raise Refusal("заполните ig_user_id в config.json")
    rules = load_rules(cfg.rules_file, cfg.dir)
    read_token(cfg.token_file)
    jn.Journal(cfg.data_dir, now).records()
    return rules


def main(argv, now=None, base=None):
    now = now or (lambda: datetime.now(timezone.utc))
    p = argparse.ArgumentParser(prog="otvet")
    p.add_argument("--config", default="config.json", help="путь к config.json")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("check", help="проверить конфиг, правила, тексты, токен")
    run_p = sub.add_parser("run", help="один проход автоответа")
    run_p.add_argument("--once", action="store_true", required=True)
    sub.add_parser("status", help="показать status.md")
    dp = sub.add_parser("delete-person", help="забыть человека (без сети)")
    dp.add_argument("igsid")
    zh = sub.add_parser("zhdut", help="кто ждёт ответа и гайд (только чтение)")
    zh.add_argument("--outbox", default=None, metavar="DIR",
                    help="писать текст в DIR (для бота), не печатать")
    args = p.parse_args(argv)

    try:
        if args.cmd == "check":
            cfg = load_config(args.config)
            rules = _check(cfg, now)
            for prob in rules.problems:
                print(prob)
            if rules.problems:
                return 1
            print("ok")
            return 0
        if args.cmd == "run":
            return engine.run_once(args.config, now, base)
        if args.cmd == "status":
            cfg = load_config(args.config)
            path = os.path.join(cfg.dir, st.FILE)
            if not os.path.exists(path):
                print("статуса ещё нет, запустите run --once")
                return 0
            with open(path, "r", encoding="utf-8") as f:
                print(f.read(), end="")
            return 0
        if args.cmd == "zhdut":
            return zhdut.run(args.config, now, base, args.outbox)
        if args.cmd == "delete-person":
            zhdut.forget_person(args.config, args.igsid, now)
            return engine.delete_person(args.config, args.igsid, now)
    except Refusal as e:
        print("отказ: {}".format(e))
        return 1
    return 1
