"""Командная строка metaexec.

python3 -m metaexec --config config.json --token-file <файл> <команда>

Команды: journal-init, journal-repair, apply, rollback, resolve, preflight, sverka, manual plan/check,
queue --once (заявки агентов из папки, см. metaexec/inbox.py).
targeting и enhancements_off инструмент в Meta не пишет: только manual plan/check (руками в Ads Manager).
По умолчанию dry-run (без --live).
Коды выхода: 0 успех; 1 ошибки в preflight или изменения вне журнала в sverka;
2 preflight: есть «не проверено» без ошибок; 3 отказ, любая ошибка, argparse.
"""

import argparse
import json
import sys
from datetime import datetime, timezone

from metaexec import approval as A
from metaexec import autoqueue as AQ
from metaexec import inbox as IB
from metaexec import manual as MN
from metaexec import money as M
from metaexec import notify as N
from metaexec import proposal as P
from metaexec import replace as R
from metaexec import sverka as S
from metaexec.approval import Denied
from metaexec.config import access_expired, get_client, load_config, validate_preflight
from metaexec.errors import Refusal
from metaexec.executor import apply_proposal, is_manual, journal_repair, resolve, rollback
from metaexec.graph import Graph, GraphError, read_token
from metaexec.journal import Journal
from metaexec.preflight import enhancements_block, exit_code, format_table, run_preflight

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
    r.add_argument("--plan-hash", dest="plan_hash",
                   help="план отката sha256 из dry-run (обязателен с --live)")
    r.add_argument("--owner-ok", action="store_true",
                   help="приёмка владельцем в терминале (обязателен с --live)")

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

    rp = sub.add_parser("replace", help="замена группы вместо правки targeting (allow_replace)")
    rp.add_argument("proposal", help="файл предложения .json с действием replace_adset")
    rp.add_argument("--live", action="store_true", help="писать в Meta (иначе только GET и план)")
    rp.add_argument("--hash", help="sha256 файла из dry-run (обязателен с --live)")
    rp.add_argument("--paperclip-key-file", help="файл с ключом Paperclip (первое слово, права 600)")
    rp.add_argument("--owner-ok", action="store_true", help="приёмка владельцем в терминале")

    jr = sub.add_parser("journal-repair", help="принять одну лишнюю целую строку журнала, без сети")
    jr.add_argument("--reason", required=True, help="причина, обязательна")

    mn = sub.add_parser("manual", help="ручной план и сверка правок targeting/enhancements_off, только чтение Meta")
    msub = mn.add_subparsers(dest="mcmd", required=True)
    mp = msub.add_parser("plan", help="план ручной правки; с --record пишет manual_plan")
    mp.add_argument("proposal", help="файл предложения .json")
    mp.add_argument("--record", action="store_true", help="записать manual_plan в журнал")
    mp.add_argument("--hash", help="sha256 файла предложения (обязателен с --record)")
    mp.add_argument("--paperclip-key-file", help="файл с ключом Paperclip (первое слово, права 600)")
    mp.add_argument("--owner-ok", action="store_true", help="приёмка владельцем в терминале")
    mc = msub.add_parser("check", help="сверка живого состояния с планом, только GET")
    mc.add_argument("action_id", help="например p1#1")
    mc.add_argument("--back", action="store_true", help="подтвердить возврат к состоянию до плана")
    mc.add_argument("--close", action="store_true", help="закрыть вручную (нужен --reason)")
    mc.add_argument("--reason", help="причина для --close")

    qu = sub.add_parser("queue", help="очередь заявок агентов: plan и check, только чтение Meta")
    qu.add_argument("--once", action="store_true", required=True,
                    help="обработать папку заявок один раз и выйти")

    aq = sub.add_parser("auto-queue", help="авто-очередь замен: только приёмка Paperclip (auto_queue в config)")
    aq.add_argument("--once", action="store_true", required=True,
                    help="обработать папку заявок один раз и выйти (продолжить незавершённые замены)")
    aq.add_argument("--paperclip-key-file", required=True, help="файл с ключом Paperclip (первое слово, права 600)")

    gd = sub.add_parser("guard", help="сторож замен: только GET в Meta, без записей и без auto.lock")
    gd.add_argument("--once", action="store_true", required=True,
                    help="проверить пары один раз и выйти: 0 штатно, 2 тревога, 4 ожидание")
    al = sub.add_parser("alerts", help="открытые тревоги замен (только чтение журнала, без сети)")
    al.add_argument("--json", action="store_true", help="список в JSON")
    gs = sub.add_parser("guard-status", help="пульс сторожа и недоставленные тревоги (только чтение, без сети)")
    gs.add_argument("--max-age", type=int, default=None,
                    help="пульс старше стольких минут — код 1 (перекрывает оба порога config; по умолчанию из config, 30)")
    sub.add_parser("alert-test", help="пробное сообщение владельцу через alert_delivery (состояние не пишет)")
    su = sub.add_parser("spend-units", help="единицы сумм кабинета: только GET, конфиг не меняет")
    su.add_argument("--account", required=True, help="кабинет act_<цифры>")
    ac = sub.add_parser("alert-close", help="закрыть открытую тревогу замены (без сети)")
    ac.add_argument("action_id", help="action_id замены, например <id>#1")
    ac.add_argument("--reason", required=True, help="что проверено и что сделано")
    ac.add_argument("--confirm-none-running", action="store_true",
                    help="закрыть, если живое состояние «не крутится» или не прочитано (после проверки в Ads Manager)")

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


def _one_off_token(args, client):
    """Разовый клиент: токен только из client["token_file"]; --token-file не передаётся."""
    if args.token_file:
        raise Refusal("у разового клиента свой token_file в config, --token-file не передавать")
    return client["token_file"]


def _token_for_client(args, client):
    if client.get("type") == "one_off":
        return _one_off_token(args, client)
    _need_token(args)
    return args.token_file


def _alert_factory(args, cfg, opener):
    """Чтение для alert-close: клиент из журнала и его токен. Нет клиента или токена — чтение даёт отказ
    (состояние «не прочитано», команда не падает)."""
    def no_read(allow_post):
        raise Refusal("нет клиента или токена для чтения Meta")
    client_key = _journal_client(cfg, args.action_id)
    if client_key is None or client_key not in cfg["clients"]:
        return no_read
    try:
        token_file = _token_for_client(args, get_client(cfg, client_key))
    except Refusal:
        return no_read
    return _graph_factory(cfg, token_file, opener)


def _journal_client(cfg, action_id, manual=False):
    """Клиент из первой записи журнала с этим action_id, или None.

    manual=False: только инструментальные записи; manual=True: только manual_* (manual check).
    """
    for rec in Journal(cfg["data_dir"]).records():
        if rec.get("action_id") == action_id and is_manual(rec) == manual:
            return rec.get("client")
    return None


def _run_sverka(args, cfg):
    client = get_client(cfg, args.client)
    acts = S.load_activities(args.activities)
    records = Journal(cfg["data_dir"]).records()
    rows = S.outside_journal(acts, records, client["account"], since=args.since)
    print(S.format_report(rows))
    return EXIT_FOUND if rows else EXIT_OK


def _run_preflight(args, cfg, opener, now):
    client = dict(get_client(cfg, args.client))
    if access_expired(args.client, client, now):
        raise Refusal("клиент «{}»: доступ по разовому заказу закончился {}, чтение из Meta запрещено"
                      .format(args.client, client["access_until"]))
    if args.expect:
        client["preflight"] = _load_expect(args.expect)
    token_file = _token_for_client(args, get_client(cfg, args.client))
    graph = _graph_factory(cfg, token_file, opener)(False)
    expect = client.get("preflight", {})
    rows = []
    for adset in args.adset:
        rows.extend(run_preflight(graph, client, expect, adset, now))
    print(format_table(rows))
    block = enhancements_block(rows)
    if block:
        print(block)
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
    token_file = _token_for_client(args, get_client(cfg, prop["client"]))
    approve = None
    if args.owner_ok:
        approve = _owner_approve(cfg, tty)
    elif args.paperclip_key_file:
        approve = _paperclip_approve(args.paperclip_key_file, cfg, paperclip_opener)
    journal = Journal(cfg["data_dir"])
    factory = _graph_factory(cfg, token_file, opener)
    apply_proposal(prop, sha, cfg, journal, factory, args.live, now, out=print, approve=approve,
                   plan_hash=getattr(args, "plan_hash", None))
    return EXIT_OK


def _run_replace(args, cfg, opener, now, paperclip_opener=None, tty=None):
    prop, sha = P.load_proposal(args.proposal)
    if not R.is_replace_prop(prop):
        raise Refusal("replace: в предложении нет действия replace_adset")
    if args.owner_ok and args.paperclip_key_file:
        raise Refusal("--owner-ok и --paperclip-key-file вместе не используются")
    if args.live:
        if not args.hash:
            raise Refusal("replace --live: нужен --hash <sha256 из dry-run>")
        if args.hash != sha:
            raise Refusal("--hash не совпадает с sha256 файла: файл изменён после dry-run")
    elif args.owner_ok:
        raise Refusal("--owner-ok требует --live и --hash")
    token_file = _token_for_client(args, get_client(cfg, prop["client"]))
    approve = None
    if args.owner_ok:
        approve = _owner_approve(cfg, tty)
    elif args.paperclip_key_file:
        approve = _paperclip_approve(args.paperclip_key_file, cfg, paperclip_opener)
    journal = Journal(cfg["data_dir"])
    factory = _graph_factory(cfg, token_file, opener)
    return R.run(prop, sha, cfg, journal, factory, args.live, now, out=print, approve=approve)


def _run_write(args, cfg, opener, now, paperclip_opener=None, tty=None):
    if args.cmd == "apply":
        return _run_apply(args, cfg, opener, now, paperclip_opener, tty)
    client_key = _journal_client(cfg, args.action_id)
    if client_key is not None and client_key in cfg["clients"]:
        token_file = _token_for_client(args, get_client(cfg, client_key))
    else:
        _need_token(args)
        token_file = args.token_file
    journal = Journal(cfg["data_dir"])
    factory = _graph_factory(cfg, token_file, opener)
    approve = _owner_approve(cfg, tty) if getattr(args, "owner_ok", False) else None
    rollback(args.action_id, cfg, journal, factory, args.live, now, out=print,
             approve=approve, plan_hash=getattr(args, "plan_hash", None))
    return EXIT_OK


def _run_resolve(args, cfg, now):
    journal = Journal(cfg["data_dir"])
    resolve(args.action_id, args.as_, args.reason, args.hash, cfg, journal, now, out=print)
    return EXIT_OK


def _run_manual(args, cfg, opener, now, paperclip_opener=None, tty=None):
    journal = Journal(cfg["data_dir"])
    if args.mcmd == "plan":
        prop, sha = P.load_proposal(args.proposal)
        if args.owner_ok and args.paperclip_key_file:
            raise Refusal("--owner-ok и --paperclip-key-file вместе не используются")
        approve = None
        if args.owner_ok:
            approve = _owner_approve(cfg, tty)
        elif args.paperclip_key_file:
            approve = _paperclip_approve(args.paperclip_key_file, cfg, paperclip_opener)
        token_file = _token_for_client(args, get_client(cfg, prop["client"]))
        factory = _graph_factory(cfg, token_file, opener)
        MN.plan(prop, sha, cfg, journal, factory, now, out=print, record=args.record,
                approve=approve, hash_given=args.hash)
        return EXIT_OK
    key = _journal_client(cfg, args.action_id, manual=True)
    if key is None:
        raise Refusal("manual check: нет manual_plan для {}".format(args.action_id))
    token_file = _token_for_client(args, get_client(cfg, key))
    factory = _graph_factory(cfg, token_file, opener)
    return MN.check(args.action_id, cfg, journal, factory, now, out=print, back=args.back,
                    close=args.close, reason=args.reason)


def _run_journal_repair(args, cfg, now):
    journal = Journal(cfg["data_dir"])
    journal_repair(args.reason, journal, now, out=print)
    return EXIT_OK


def _run_journal_init(cfg):
    journal = Journal(cfg["data_dir"])
    journal.init()
    print("журнал создан: {}".format(journal.path))
    return EXIT_OK


def _run_alert_test(args, cfg):
    """alert-test: пробное сообщение настоящим путём (scrub, команда, таймаут). 0 — доставлено, 1 — нет."""
    conf = cfg.get("alert_delivery")
    if not conf:
        print("alert_delivery не настроен в config")
        return 1
    ok, err = N.probe(conf, N.secret_files(cfg, args.token_file, None))
    if ok:
        print("проверка доставки: ок")
        return 0
    print("проверка доставки не прошла: {}".format(err))
    return 1


def _to_float(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _run_spend_units(args, cfg, opener):
    """spend-units: сырые суммы кабинета и вывод о единицах (минорные или основные). Только GET."""
    token_file = args.token_file
    if not token_file:
        for c in (cfg.get("clients") or {}).values():
            if isinstance(c, dict) and c.get("type") == "one_off" and c.get("account") == args.account:
                token_file = c["token_file"]
                break
    if not token_file:
        raise Refusal("spend-units: нужен --token-file или разовый клиент с этим кабинетом")
    graph = _graph_factory(cfg, token_file, opener)(False)
    acc = graph.get(args.account, {"fields": "amount_spent,spend_cap,currency"})
    rows = graph.get_all(args.account + "/insights", {"fields": "spend", "date_preset": "maximum"})
    amount, cap, cur = acc.get("amount_spent"), acc.get("spend_cap"), acc.get("currency")
    spent = sum(_to_float(r.get("spend")) or 0.0 for r in rows if isinstance(r, dict))
    a = _to_float(amount)
    factor = M.minor_factor(cur)

    def close(x, y):
        return abs(x - y) <= 0.02 * abs(y)
    if a is None or spent <= 0:
        verdict = "не определено: нет суммы spend или amount_spent"
    elif factor == 1:
        verdict = "не различить (валюта без копеек)" if close(a, spent) else "не определено"
    elif close(a, spent * factor):
        verdict = "amount_spent в минорных единицах"
    elif close(a, spent):
        verdict = "amount_spent в основных единицах"
    else:
        verdict = "не определено"
    print("кабинет: {}".format(args.account))
    print("amount_spent: {}".format(amount))
    print("spend_cap: {}".format(cap))
    print("currency: {}".format(cur))
    print("сумма spend (insights, maximum): {}".format(spent))
    print("вывод: {}".format(verdict))
    print("напоминание: amount_spent обнуляется при сбросе лимита, сверяйте сразу после расхода")
    return 0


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
    if args.cmd == "manual":
        return _run_manual(args, cfg, opener, now, paperclip_opener, tty)
    if args.cmd == "journal-repair":
        return _run_journal_repair(args, cfg, now)
    if args.cmd == "queue":
        return IB.run_once(cfg, args.token_file, opener=opener, now=now, out=print)
    if args.cmd == "replace":
        return _run_replace(args, cfg, opener, now, paperclip_opener, tty)
    if args.cmd == "guard":
        return AQ.run_guard(cfg, args.token_file, opener, now=now, out=print)
    if args.cmd == "guard-status":
        rc, text = AQ.guard_status(cfg, now, args.max_age)
        print(text)
        return rc
    if args.cmd == "alerts":
        try:
            items = AQ.list_alerts(Journal(cfg["data_dir"]), cfg["data_dir"],
                                   (cfg.get("auto_queue") or {}).get("results_dir"))
        except (Refusal, OSError) as e:
            items = [{"id": "journal", "kind": "journal_broken", "reason": str(e)}]
            if args.json:
                print(json.dumps(items, ensure_ascii=False, indent=1))
            else:
                print("ВЛАДЕЛЬЦУ: журнал не читается: {}".format(e))
            return 2
        items.extend(AQ.waiting_items(cfg["data_dir"]))  # законное ожидание: alarm false, код не меняет
        if args.json:
            print(json.dumps(items, ensure_ascii=False, indent=1))
        else:
            for it in items:
                if it.get("alarm") is False:
                    print("ожидание: {} до {}: {}".format(it["id"], it["until"], it["reason"]))
                else:
                    print("ВЛАДЕЛЬЦУ: {} {} {} {}".format(it["id"], it["kind"], it["ts"], it["reason"]))
        return 0
    if args.cmd == "alert-test":
        return _run_alert_test(args, cfg)
    if args.cmd == "spend-units":
        return _run_spend_units(args, cfg, opener)
    if args.cmd == "alert-close":
        pid = AQ.close_alert(Journal(cfg["data_dir"]), now, args.action_id, args.reason, cfg=cfg,
                             factory=_alert_factory(args, cfg, opener),
                             confirm_off=args.confirm_none_running)
        print("тревога закрыта: {}".format(pid))
        return 0
    if args.cmd == "auto-queue":
        return AQ.run_once(cfg, args.token_file, args.paperclip_key_file,
                           paperclip_opener=paperclip_opener, opener=opener, now=now, out=print)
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
