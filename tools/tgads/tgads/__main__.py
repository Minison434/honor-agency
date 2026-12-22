"""CLI: python -m tgads --home DIR {collect|apply [--live]|report|run [--live]|resolve --op ID --happened yes|no}.

Коды выхода: 0 ок; 2 сбор не удался (вход/кабинет/профиль занят/ошибка); 3 есть unknown или неразрешённые операции.
"""
import argparse
import json
import os
import sys
from datetime import datetime
from zoneinfo import ZoneInfo

from . import journal, report, rules
from .apply import SESSION_DETAILS, apply_all
from .browser import lock, open_context
from .collect import _error_text, _write_state, collect, load_snapshots
from .config import load_config

EXIT_OK = 0
EXIT_FAIL = 2
EXIT_ATTENTION = 3


def _journal_path(home):
    return os.path.join(home, "journal.jsonl")


def _now(config):
    return datetime.now(ZoneInfo(config["timezone"]))


def _read_state(home):
    path = os.path.join(home, "state.json")
    if not os.path.exists(path):
        return None
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def _stop_present(home):
    return os.path.exists(os.path.join(home, "STOP"))


def _ops(decisions):
    return [d for d in decisions if d["action"] in ("add", "stop")]


def _apply_failed(results):
    """Сессия/кабинет/ошибка до клика -> код 2."""
    return any(
        r["outcome"] == "aborted" and (r["detail"] in SESSION_DETAILS or r["detail"].startswith("ошибка"))
        for r in results
    )


def _evaluate(home, config, now):
    return rules.evaluate(load_snapshots(home), journal.read(_journal_path(home)), config, now)


def cmd_collect(home, config, now):
    with lock(home):
        with open_context(home, config) as page:
            collect(page, config, home, now)
    print("collect: ok")
    return EXIT_OK


def cmd_apply(home, config, now, live):
    with lock(home):
        res = _evaluate(home, config, now)
        ops = _ops(res["decisions"])
        results = []
        if ops:
            with open_context(home, config) as page:
                results = apply_all(page, config, home, ops, live, now)
    for r in results:
        print(f"apply: ad {r['ad_id']} {r['action']} -> {r['outcome']}")
    return EXIT_FAIL if _apply_failed(results) else EXIT_OK


def cmd_run(home, config, now, live):
    results = []
    decisions = None
    browser_error = None
    with lock(home):
        try:
            with open_context(home, config) as page:
                collect(page, config, home, now)
                res = _evaluate(home, config, now)
                decisions = res["decisions"]
                ops = _ops(decisions)
                if ops:
                    results = apply_all(page, config, home, ops, live, now)
        except Exception as e:
            browser_error = f"{type(e).__name__}: {e}"
            _write_state(home, now.isoformat(), False, _error_text(e))
        records = journal.read(_journal_path(home))
        text = report.build_report(
            load_snapshots(home), records, config, now, _read_state(home),
            results, _stop_present(home), decisions=decisions,
        )
        report.write_report(home, text, now)

    print("run: отчёт записан")
    if browser_error is not None:
        print(f"run: сбор не удался: {browser_error}")
        return EXIT_FAIL
    if _apply_failed(results):
        return EXIT_FAIL
    return EXIT_OK


def cmd_report(home, config, now):
    res = _evaluate(home, config, now)
    records = journal.read(_journal_path(home))
    text = report.build_report(
        load_snapshots(home), records, config, now, _read_state(home),
        [], _stop_present(home), decisions=res["decisions"],
    )
    report.write_report(home, text, now)
    print("report: записан")
    return EXIT_OK


def cmd_resolve(home, config, now, op_id, happened):
    with lock(home):
        records = journal.read(_journal_path(home))
        intents = [r for r in journal.unresolved(records) if r.get("op_id") == op_id]
        if not intents:
            print(f"resolve: операции {op_id} нет среди неразрешённых")
            return EXIT_FAIL
        intent = intents[0]
        journal.append(_journal_path(home), {
            "op_id": op_id, "phase": "resolved", "ts": now.isoformat(),
            "ad_id": intent.get("ad_id"), "action": intent.get("action"),
            "amount_cents": intent.get("amount_cents"), "happened": happened,
            "reason": "ручной ответ",
        })
    print(f"resolve: {op_id} -> happened={happened}")
    return EXIT_OK


def _parser():
    p = argparse.ArgumentParser(prog="tgads")
    p.add_argument("--home", required=True)
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("collect")
    pa = sub.add_parser("apply")
    pa.add_argument("--live", action="store_true")
    pr = sub.add_parser("run")
    pr.add_argument("--live", action="store_true")
    sub.add_parser("report")
    pv = sub.add_parser("resolve")
    pv.add_argument("--op", required=True)
    pv.add_argument("--happened", required=True, choices=["yes", "no"])
    return p


def main(argv=None):
    args = _parser().parse_args(argv)
    home = args.home
    try:
        config = load_config(os.path.join(home, "config.json"))
    except Exception as e:
        print(f"ошибка config.json: {e}", file=sys.stderr)
        return EXIT_FAIL
    now = _now(config)
    try:
        if args.cmd == "collect":
            code = cmd_collect(home, config, now)
        elif args.cmd == "apply":
            code = cmd_apply(home, config, now, args.live)
        elif args.cmd == "run":
            code = cmd_run(home, config, now, args.live)
        elif args.cmd == "report":
            code = cmd_report(home, config, now)
        else:
            code = cmd_resolve(home, config, now, args.op, args.happened == "yes")
    except Exception as e:
        print(f"ошибка: {type(e).__name__}: {e}", file=sys.stderr)
        return EXIT_FAIL

    if code == EXIT_OK and journal.unresolved(journal.read(_journal_path(home))):
        print("есть неразрешённые операции: проверить руками", file=sys.stderr)
        return EXIT_ATTENTION
    return code


if __name__ == "__main__":
    sys.exit(main())
