"""Точка входа: сбор по всем кабинетам, проверки, запись файлов.

Запуск: python3 -m metaguard.main --config config.json --token <файл> --out <папка>
Только чтение: в Graph уходят только GET-запросы, наружу ничего не отправляется.
"""

import argparse
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime, timezone

from metaguard import checks, collect, graph, report

MASK = "***"
MODES = {"full": "чинить нам", "observe": "сообщить владельцу"}
WATCH_ACTION = "только наблюдаем"
SECTION_TYPES = (("campaign", "campaigns"), ("adset", "adsets"), ("ad", "ads"))
NO_DATA = "нет данных"
DAY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
PERIODS = collect.PERIODS
LEVELS = collect.LEVELS


class ConfigError(Exception):
    pass


def _load_config(path):
    try:
        with open(path, "r", encoding="utf-8") as f:
            cfg = json.load(f)
    except (OSError, UnicodeDecodeError):
        raise ConfigError("не удалось прочитать config.json") from None
    except ValueError:
        raise ConfigError("config.json: некорректный JSON") from None
    if not isinstance(cfg, dict) or not isinstance(cfg.get("api_version"), str):
        raise ConfigError("config.json: нет api_version")
    accounts = cfg.get("accounts")
    if not isinstance(accounts, list) or not accounts:
        raise ConfigError("config.json: нет списка accounts")
    keys = set()
    for acc in accounts:
        if not isinstance(acc, dict):
            raise ConfigError("config.json: кабинет не объект")
        for field in ("key", "id", "currency"):
            if not isinstance(acc.get(field), str) or not acc.get(field):
                raise ConfigError(f"config.json: у кабинета нет поля {field}")
        if acc["key"] in keys:
            raise ConfigError("config.json: повторяется key кабинета")
        keys.add(acc["key"])
        if acc.get("timezone") is not None and not isinstance(acc.get("timezone"), str):
            raise ConfigError("config.json: timezone должен быть строкой или null")
        if acc.get("mode") not in MODES:
            raise ConfigError("config.json: mode должен быть full или observe")
        if not isinstance(acc.get("etalons", {}), dict):
            raise ConfigError("config.json: etalons должен быть объектом")
        if not isinstance(acc.get("watch_only", False), bool):
            raise ConfigError("config.json: watch_only должен быть true или false")
        acc.setdefault("etalons", {})
        acc.setdefault("watch_only", False)
    return cfg


def _mask(text, token):
    if token:
        text = text.replace(token, MASK)
    return text


AFTER_RUN_TIMEOUT = 120


def _after_run_argv(cfg):
    """Необязательный хук after_run из config.json: список argv или None."""
    if "after_run" not in cfg:
        return None
    argv = cfg["after_run"]
    if isinstance(argv, list) and argv and all(isinstance(a, str) and a for a in argv):
        return argv
    print("after_run: неверный формат, пропущен", file=sys.stderr)
    return None


def _run_after(argv, token):
    """Запуск хука без shell. Ошибка не меняет код выхода, видна одной строкой в stderr."""
    try:
        res = subprocess.run(argv, timeout=AFTER_RUN_TIMEOUT, stdin=subprocess.DEVNULL)
        if res.returncode == 0:
            return
        msg = f"код {res.returncode}"
    except Exception as e:  # noqa: BLE001 - любая ошибка хука только в stderr
        msg = type(e).__name__
    print(_mask(f"after_run: {msg}", token), file=sys.stderr)


def _atomic_write(path, text):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    os.replace(tmp, path)


def _amt(v):
    try:
        return int(v) / 100
    except (TypeError, ValueError):
        return None


def _or_nd(x):
    return NO_DATA if x is None else x


def _levels_or_nd(x):
    return NO_DATA if not x else x


def _budgets(items):
    if items is None:
        return NO_DATA
    out = []
    for it in items:
        if not isinstance(it, dict):
            out.append(it)
            continue
        c = dict(it)
        c["daily_budget_amount"] = _amt(it.get("daily_budget"))
        c["lifetime_budget_amount"] = _amt(it.get("lifetime_budget"))
        out.append(c)
    return out


def _no_creative(items):
    if items is None:
        return NO_DATA
    out = []
    for it in items:
        if isinstance(it, dict):
            it = {k: v for k, v in it.items() if k != "creative"}
        out.append(it)
    return out


def _results_block(bundle):
    cur = bundle.get("currency")
    adsets = report.results_by_adset(bundle)
    by_type = {}
    for r in adsets:
        if r["results"] is None:
            continue
        slot = by_type.setdefault(r["label"], {"action": r["action"], "results": 0.0, "spend": 0.0})
        slot["results"] += r["results"]
        slot["spend"] += r["spend"]
    for slot in by_type.values():
        slot["cost"] = slot["spend"] / slot["results"] if slot["results"] > 0 else None
    return {"currency": cur, "by_type": by_type or NO_DATA, "by_adset": adsets}


def _metrics_account(acc, bundle, extra, action):
    dates = bundle.get("dates") or {}
    insights = bundle.get("insights") or {}
    cur = bundle.get("currency")
    periods = {}
    for period in PERIODS:
        d = dates.get(period) or {}
        p = {"since": d.get("since"), "until": d.get("until")}
        if period == "today":
            p["partial"] = True
        p["currency"] = cur
        per = insights.get(period) or {}
        p["levels"] = {lv: _levels_or_nd(per.get(lv)) for lv in LEVELS}
        periods[period] = p
    daily = (extra or {}).get("daily") or {}
    bd = bundle.get("breakdowns") or {}
    pix = bundle.get("pixel_events") or {}
    return {
        "account_id": acc["id"], "currency": cur, "timezone": bundle.get("timezone"),
        "mode": acc["mode"], "action": action, "errors": bundle.get("errors") or [],
        "periods": periods,
        "daily": {lv: _levels_or_nd(daily.get(lv)) for lv in LEVELS},
        "breakdowns": {k: _or_nd(bd.get(k)) for k in ("age", "country", "platform")},
        "campaigns": _budgets(bundle.get("campaigns")),
        "adsets": _budgets(bundle.get("adsets")),
        "ads": _no_creative(bundle.get("ads")),
        "bad_ads": _or_nd(bundle.get("bad_ads")),
        "pixel_events": {pid: _or_nd(v) for pid, v in pix.items()},
        "results": _results_block(bundle),
    }


def _load_prev(out, today, key):
    """Прошлый снимок кабинета: первая папка раньше today, где есть непустой types_ok."""
    try:
        names = os.listdir(out)
    except OSError:
        return None
    days = sorted((n for n in names if DAY_RE.match(n) and n < today), reverse=True)
    for day in days:
        try:
            with open(os.path.join(out, day, "snapshot.json"), "r", encoding="utf-8") as f:
                data = json.load(f)
            acc = data["accounts"][key]
            if isinstance(acc, dict) and acc.get("types_ok"):
                return acc
        except Exception:  # noqa: BLE001 - битый или чужой файл пропускаем
            continue
    return None


def _finding(check, sev, otype, oid, oname, fact, etalon):
    return {"check": check, "severity": sev, "object_type": otype,
            "object_id": oid, "object_name": oname, "fact": fact, "etalon": etalon}


def _config_findings(acc, bundle):
    out = []
    cur_cfg, cur_resp = acc["currency"], bundle.get("currency")
    if cur_resp != cur_cfg:
        out.append(_finding("config", "alarm", "account", acc["id"], acc["key"],
                            f"валюта в ответе {cur_resp}, в конфиге {cur_cfg}",
                            f"валюта {cur_cfg}"))
    tz_cfg, tz_resp = acc.get("timezone"), bundle.get("timezone")
    tz_unknown = bool(bundle.get("tz_unknown"))
    if tz_unknown:
        out.append(_finding("config", "warn", "account", acc["id"], acc["key"],
                            f"пояс кабинета {tz_resp or '(пусто)'} неизвестен, даты посчитаны по UTC", ""))
    if tz_cfg is None:
        out.append(_finding("config", "info", "account", acc["id"], acc["key"],
                            f"пояс в конфиге не задан, у кабинета {tz_resp}", ""))
    elif not tz_unknown and collect.canon_tz(tz_cfg) != collect.canon_tz(tz_resp):
        out.append(_finding("config", "alarm", "account", acc["id"], acc["key"],
                            f"пояс в конфиге {tz_cfg}, у кабинета {tz_resp}",
                            f"пояс {tz_cfg}"))
    return out


def _action(acc):
    if acc.get("watch_only"):
        return WATCH_ACTION
    return MODES[acc["mode"]]


def _process_account(client, acc, now, out, day):
    """Возвращает запись кабинета: bundle, findings, snapshot, metrics."""
    key = acc["key"]
    try:
        bundle, extra = collect.collect_account(client, acc, now)
    except Exception as e:  # noqa: BLE001
        bundle = {"account_id": acc["id"], "failed": True,
                  "errors": [{"section": "account", "message": type(e).__name__}]}
        extra = {"daily": {}}
    action = _action(acc)
    failed = bool(bundle.get("failed"))
    findings = []
    snapshot = None
    if not failed:
        try:
            findings += _config_findings(acc, bundle)
        except Exception as e:  # noqa: BLE001
            bundle.setdefault("errors", []).append({"section": "config", "message": type(e).__name__})
        try:
            findings += checks.run_all(bundle, acc.get("etalons") or {})
        except Exception as e:  # noqa: BLE001
            bundle.setdefault("errors", []).append({"section": "checks", "message": type(e).__name__})
        types_ok = [t for t, k in SECTION_TYPES if bundle.get(k) is not None]
        objects = checks.normalize_settings(bundle)
        snapshot = {"types_ok": types_ok, "objects": objects}
        try:
            prev = _load_prev(out, day, key)
            if prev is None:
                findings.append(_finding("settings_changed", "info", "account", acc["id"], key,
                                         "первый снимок, сравнивать не с чем", ""))
            else:
                common = set(types_ok) & set(prev.get("types_ok") or [])
                findings += checks.diff_snapshots(prev.get("objects") or {}, objects, common,
                                                  bundle.get("currency"))
        except Exception as e:  # noqa: BLE001
            bundle.setdefault("errors", []).append({"section": "settings_diff", "message": type(e).__name__})
    for err in bundle.get("errors") or []:
        findings.append(_finding("collect", "alarm", "account", acc["id"], key,
                                 f"не удалось получить {err.get('section')}: {err.get('message')}", ""))
    period = (bundle.get("dates") or {}).get("last7") or {}
    period = {"since": period.get("since"), "until": period.get("until")} if period else None
    for f in findings:
        f.update(account=key, mode=acc["mode"], action=action,
                 currency=bundle.get("currency") or acc["currency"], period=period)
        if f.get("object_type") == "account":
            f["object_id"], f["object_name"] = acc["id"], key
    metrics = _metrics_account(acc, bundle, extra, action)
    return {"bundle": bundle, "findings": findings, "snapshot": snapshot,
            "metrics": metrics, "action": action, "currency": acc["currency"]}


def _fail_record(acc, action, exc_name):
    return {"bundle": {"failed": True, "errors": [{"section": "account", "message": exc_name}]},
            "findings": [], "snapshot": None, "metrics": None, "action": action,
            "currency": acc["currency"]}


def main(argv=None, opener=None, now=None, sleep=time.sleep):
    parser = argparse.ArgumentParser(prog="metaguard", description="Только чтение: сбор и сводка по кабинетам Meta")
    parser.add_argument("--config", required=True)
    parser.add_argument("--token", required=True)
    parser.add_argument("--out", required=True)
    args = parser.parse_args(argv)

    try:
        cfg = _load_config(args.config)
    except ConfigError as e:
        print(str(e), file=sys.stderr)
        return 2
    try:
        token = graph.read_token(args.token)
    except graph.GraphError as e:
        print(e.message, file=sys.stderr)
        return 2

    hook = _after_run_argv(cfg)
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    day = now.strftime("%Y-%m-%d")
    out_dir = os.path.join(args.out, day)
    client = graph.Graph(token, version=cfg["api_version"], opener=opener, sleep=sleep)

    recs = {}
    for acc in cfg["accounts"]:
        try:
            recs[acc["key"]] = _process_account(client, acc, now, args.out, day)
        except Exception as e:  # noqa: BLE001
            recs[acc["key"]] = _fail_record(acc, _action(acc), type(e).__name__)

    collected_at = now.isoformat()
    metrics_out = {"collected_at": collected_at, "accounts": {}}
    guard_out = {"collected_at": collected_at, "findings": []}
    snap_out = {"collected_at": collected_at, "accounts": {}}
    svodka_in = {}
    alarms = 0
    errors = 0
    for acc in cfg["accounts"]:
        key = acc["key"]
        rec = recs[key]
        bundle = rec["bundle"]
        errors += len(bundle.get("errors") or [])
        if rec["metrics"] is not None:
            metrics_out["accounts"][key] = rec["metrics"]
        else:
            metrics_out["accounts"][key] = {"account_id": acc["id"], "currency": acc["currency"],
                                            "mode": acc["mode"], "action": rec["action"],
                                            "errors": bundle.get("errors") or [], "periods": NO_DATA}
        guard_out["findings"] += rec["findings"]
        alarms += sum(1 for f in rec["findings"] if f.get("severity") == "alarm")
        if rec["snapshot"] is not None:
            snap_out["accounts"][key] = rec["snapshot"]
        svodka_in[key] = {"action": rec["action"], "currency": acc["currency"],
                          "watch_only": bool(acc.get("watch_only")),
                          "bundle": bundle, "findings": rec["findings"]}

    os.makedirs(out_dir, exist_ok=True)
    files = {
        "metrics.json": json.dumps(metrics_out, ensure_ascii=False, indent=2, default=str),
        "guard.json": json.dumps(guard_out, ensure_ascii=False, indent=2, default=str),
        "snapshot.json": json.dumps(snap_out, ensure_ascii=False, indent=2, default=str),
        "svodka.md": report.build_svodka(now, svodka_in),
    }
    for name, text in files.items():
        _atomic_write(os.path.join(out_dir, name), _mask(text, token))

    print(_mask(f"{out_dir} тревог: {alarms}, ошибок сбора: {errors}", token))
    if hook:
        _run_after(hook, token)
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
