"""Командная строка metaexec.

python3 -m metaexec --config config.json --token-file <файл> <команда>

Команды: journal-init, journal-repair, apply, rollback, resolve, preflight, sverka. По умолчанию dry-run (без --live).
Коды выхода: 0 успех; 1 ошибки в preflight или изменения вне журнала в sverka;
2 preflight: есть «не проверено» без ошибок; 3 отказ, любая ошибка, argparse.
"""

import argparse
import json
import sys
from datetime import datetime, timezone

from metaexec import approval as A
from metaexec import proposal as P
from metaexec import sverka as S
from metaexec.approval import Denied
from metaexec.config import get_client, load_config, validate_preflight
from metaexec.errors import Refusal
from metaexec.executor import apply_proposal, journal_repair, resolve, rollback
from metaexec.graph import Graph, GraphError, read_token
from metaexec.journal import Journal
from metaexec.preflight import exit_code, format_table, run_preflight

EXIT_OK = 0
EXIT_FOUND = 1
EXIT_UNCHECKED = 2
EXIT_REFUSAL = 3


def build_parser():
    p = argparse.ArgumentParser(prog="metaexec")
    p.add_argument("--config", required=True, help="путь к config.json")
    p.add_argument("--token-file", help="файл с токеном Meta (не нужен для sverka)")
    sub = p.add_subparsers(dest="cmd", required=True)

    a = sub.add_parser("apply", help="исполнить принятое предложение")
    a.add_argument("proposal", help="файл предложения .json")
    a.add_argument("--live", action="store_true", help="писать в Meta (иначе dry-run)")
    a.add_argument("--hash", help="sha256 файла из dry-run (обязателен с --live)")
    a.add_argument("--plan-hash", dest="plan_hash",
                   help="план sha256 из dry-run (обязателен с --live, если есть создающие действия)")
    a.add_argument("--paperclip-key-file", help="файл с ключом Paperclip (первое слово, права 600)")
    a.add_argument("--owner-ok", action="store_true",
                   help="приёмка владельцем в терминале (с --live и --hash, без Paperclip)")

    r = sub.add_parser("rollback", help="откатить одно выполненное действие")
    r.add_argument("action_id", help="например p1#1")
    r.add_argument("--live", action="store_true", help="писать в Meta (иначе dry-run)")

    rs = sub.add_parser("resolve", help="ручное закрытие недоведённого действия, без сети")
    rs.add_argument("action_id", help="например p1#1")
    rs.add_argument("--as", dest="as_", required=True, help="done или failed")
    rs.add_argument("--reason", required=True, help="причина, обязательна")
    rs.add_argument("--hash", required=True, help="sha256 предложения из журнала (поле hash)")

    pf = sub.add_parser("preflight", help="проверка групп, только чтение")
    pf.add_argument("--client", required=True)
    pf.add_argument("--adset", action="append", required=True, help="id группы, можно несколько")
    pf.add_argument("--expect", help="файл json, заменяет блок preflight клиента")

    sub.add_parser("journal-init", help="создать пустой журнал и head (один раз, без токена)")

    jr = sub.add_parser("journal-repair", help="принять одну лишнюю целую строку журнала, без сети")
    jr.add_argument("--reason", required=True, help="причина, обязательна")

    sv = sub.add_parser("sverka", help="выгрузка активности против журнала, только чтение")
    sv.add_argument("--client", required=True)
    sv.add_argument("--activities", required=True, help="csv выгрузки активности")
    sv.add_argument("--since", help="YYYY-MM-DD")
    return p


def _load_expect(path):
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, UnicodeDecodeError, ValueError):
        raise Refusal("expect: не удалось прочитать JSON {}".format(path)) from None
    validate_preflight(data)
    return data


def _graph_factory(cfg, token_file, opener):
    def factory(allow_post):
        token = read_token(token_file)
        return Graph(token, version=cfg["api_version"], allow_post=allow_post, opener=opener)
    return factory


def _need_token(args):
    if not args.token_file:
        raise Refusal("нужен --token-file")


def _run_sverka(args, cfg):
    client = get_client(cfg, args.client)
    acts = S.load_activities(args.activities)
    records = Journal(cfg["data_dir"]).records()
    rows = S.outside_journal(acts, records, client["account"], since=args.since)
    print(S.format_report(rows))
    return EXIT_FOUND if rows else EXIT_OK


def _run_preflight(args, cfg, opener, now):
    client = dict(get_client(cfg, args.client))
    if args.expect:
        client["preflight"] = _load_expect(args.expect)
    _need_token(args)
    graph = _graph_factory(cfg, args.token_file, opener)(False)
    expect = client.get("preflight", {})
    rows = []
    for adset in args.adset:
        rows.extend(run_preflight(graph, client, expect, adset, now))
    print(format_table(rows))
    return exit_code(rows)


def _confirm_lines(prop, sha, path):
    print("sha256: {}".format(sha))
    print("задача: {}".format(prop["issue"]))
    print("автор: {}".format(prop["author"]))
    print("файл: {}".format(path))


def _paperclip_approve(key_file, cfg, paperclip_opener):
    def approve(prop, sha, now):
        if "teamlead" not in cfg["approvers"]:
            raise Denied("teamlead нет в approvers в config")
        key = A.read_key(key_file)
        return A.check(A.Client(key, opener=paperclip_opener), prop, sha, now,
                       company_id=cfg.get("paperclip_company_id"),
                       teamlead_id=cfg.get("paperclip_teamlead_id"))
    return approve


def _open_tty():
    try:
        return open("/dev/tty", "r", encoding="utf-8")
    except OSError:
        raise Refusal("--owner-ok: нет /dev/tty") from None


def _owner_approve(cfg, tty):
    """Только человек в терминале: sha256 вводится с клавиатуры, не аргументом и не пайпом."""
    def approve(prop, sha, now):
        if "owner" not in cfg["approvers"]:
            raise Refusal("--owner-ok: «owner» нет в approvers в config")
        if not (sys.stdin.isatty() and sys.stdout.isatty()):
            raise Refusal("--owner-ok: нужен интерактивный терминал")
        dev = tty if tty is not None else _open_tty()
        try:
            if not dev.isatty():
                raise Refusal("--owner-ok: нужен терминал")
            print("введите sha256 предложения:", flush=True)
            line = dev.readline()
        except Refusal:
            raise
        except Exception:
            raise Refusal("--owner-ok: не удалось прочитать терминал") from None
        finally:
            if tty is None:
                dev.close()
        if not isinstance(line, str):
            raise Refusal("--owner-ok: хэш не введён")
        if line.endswith("\n"):
            line = line[:-1]
        if line != sha:
            raise Refusal("--owner-ok: введённый sha256 не совпал с файлом")
        return "owner:tty"
    return approve


def _run_apply(args, cfg, opener, now, paperclip_opener=None, tty=None):
    prop, sha = P.load_proposal(args.proposal)
    if args.owner_ok and args.paperclip_key_file:
        raise Refusal("--owner-ok и --paperclip-key-file вместе не используются")
    if args.live:
        if not args.hash:
            raise Refusal("apply --live: нужен --hash <sha256 из dry-run>")
        if args.hash != sha:
            raise Refusal("--hash не совпадает с sha256 файла: файл изменён после dry-run")
    else:
        if args.owner_ok:
            raise Refusal("--owner-ok требует --live и --hash")
        _confirm_lines(prop, sha, args.proposal)
    _need_token(args)
    approve = None
    if args.owner_ok:
        approve = _owner_approve(cfg, tty)
    elif args.paperclip_key_file:
        approve = _paperclip_approve(args.paperclip_key_file, cfg, paperclip_opener)
    journal = Journal(cfg["data_dir"])
    factory = _graph_factory(cfg, args.token_file, opener)
    apply_proposal(prop, sha, cfg, journal, factory, args.live, now, out=print, approve=approve,
                   plan_hash=getattr(args, "plan_hash", None))
    return EXIT_OK


def _run_write(args, cfg, opener, now, paperclip_opener=None, tty=None):
    if args.cmd == "apply":
        return _run_apply(args, cfg, opener, now, paperclip_opener, tty)
    _need_token(args)
    journal = Journal(cfg["data_dir"])
    factory = _graph_factory(cfg, args.token_file, opener)
    rollback(args.action_id, cfg, journal, factory, args.live, now, out=print)
    return EXIT_OK


def _run_resolve(args, cfg, now):
    journal = Journal(cfg["data_dir"])
    resolve(args.action_id, args.as_, args.reason, args.hash, cfg, journal, now, out=print)
    return EXIT_OK


def _run_journal_repair(args, cfg, now):
    journal = Journal(cfg["data_dir"])
    journal_repair(args.reason, journal, now, out=print)
    return EXIT_OK


def _run_journal_init(cfg):
    journal = Journal(cfg["data_dir"])
    journal.init()
    print("журнал создан: {}".format(journal.path))
    return EXIT_OK


def _dispatch(args, opener, now, paperclip_opener=None, tty=None):
    cfg = load_config(args.config)
    if args.cmd == "journal-init":
        return _run_journal_init(cfg)
    if args.cmd == "sverka":
        return _run_sverka(args, cfg)
    if args.cmd == "preflight":
        return _run_preflight(args, cfg, opener, now)
    if args.cmd == "resolve":
        return _run_resolve(args, cfg, now)
    if args.cmd == "journal-repair":
        return _run_journal_repair(args, cfg, now)
    return _run_write(args, cfg, opener, now, paperclip_opener, tty)


def main(argv=None, opener=None, now=None, paperclip_opener=None, tty=None):
    try:
        args = build_parser().parse_args(argv)
    except SystemExit as e:
        return EXIT_OK if e.code == 0 else EXIT_REFUSAL
    if now is None:
        now = datetime.now(timezone.utc)
    try:
        return _dispatch(args, opener, now, paperclip_opener, tty)
    except Refusal as e:
        print("отказ: {}".format(e), file=sys.stderr)
        return EXIT_REFUSAL
    except GraphError as e:
        print("отказ: {}".format(e.message), file=sys.stderr)
        return EXIT_REFUSAL
    except Exception as e:
        print("внутренняя ошибка: {}".format(type(e).__name__), file=sys.stderr)
        return EXIT_REFUSAL
