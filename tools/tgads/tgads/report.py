"""Текстовый отчёт. Цифры только из кода: решения из rules.evaluate, без 0 вместо «нет данных»."""
import os
from datetime import datetime

from . import journal, rules

NO_DATA = "нет данных"
_WRAP_ERRORS = ("вход слетел", "не тот кабинет")


def _eur(cents):
    if cents is None:
        return NO_DATA
    return f"€{cents / 100:.2f}"


def _fmt_ts(dt, zone):
    return dt.astimezone(zone).strftime("%d.%m.%Y %H:%M")


def _latest(snapshots):
    if not snapshots:
        return None
    return max(snapshots, key=lambda s: datetime.fromisoformat(s["ts"]))


def _find_row(snapshot, ad_id):
    if snapshot is None:
        return None
    for row in snapshot["ads"]:
        if row["ad_id"] == ad_id:
            return row
    return None


def _warnings(snapshots, records, config, now, state, res, stop_present):
    out = []
    zone = now.tzinfo
    observe = set(config["observe"])
    ad_ids = {int(k) for k in config["ads"]}
    latest = _latest(snapshots)

    if state is None:
        out.append("состояние сбора не записано")
    elif not state.get("ok"):
        err = state.get("error") or "неизвестная ошибка"
        out.append(err if err in _WRAP_ERRORS else f"ошибка сбора: {err}")

    if latest is None:
        out.append("снимков нет")
    else:
        age = now - datetime.fromisoformat(latest["ts"])
        if age.total_seconds() > config["stale_hours"] * 3600:
            out.append(f"данные старше {config['stale_hours']} ч (снимок {_fmt_ts(datetime.fromisoformat(latest['ts']), zone)})")

    for w in res["warnings"]:
        if w not in out:
            out.append(w)

    if latest is not None:
        for row in latest["ads"]:
            if row["status"] == "Declined" and (row["ad_id"] in ad_ids or row["ad_id"] in observe):
                msg = f"объявление {row['ad_id']}: Declined"
                if msg not in out:
                    out.append(msg)
        present = {row["ad_id"] for row in latest["ads"]}
        for ad_id in sorted(ad_ids - present):
            out.append(f"объявление {ad_id} из конфига нет в таблице")
        for err in latest.get("errors", []):
            out.append(f"ошибка разбора строки: {err}")

    for rec in journal.unresolved(records):
        out.append(f"неразрешённая операция {rec.get('op_id')} ({rec.get('action')} {rec.get('ad_id')}): проверить руками")

    bad = journal.unparsed_lines(records)
    if bad:
        out.append("журнал: неразобранные строки " + ", ".join(str(n) for n in bad) + " (add запрещён всем объявлениям)")

    if stop_present:
        out.append("файл STOP: автоматика остановлена")
    return out


_ACTION_TEXT = {"hold": "ждать", "stop": "остановить"}


def _action_text(d):
    if d["action"] == "add":
        return f"добавить €{d['amount_cents'] / 100:g}"
    return _ACTION_TEXT.get(d["action"], d["action"])


def _ad_block(d, applied):
    lines = [f"{d['name']} (id {d['ad_id']})"]
    lines.append(f"  статус: {d['status'] or NO_DATA}")
    lines.append(f"  расход: {_eur(d['spent_cents'])}")
    lines.append(f"  новые действия: {d['new_actions'] if d['new_actions'] is not None else NO_DATA}")
    lines.append(f"  цена действия: {_eur(d['price_cents'])}")
    lines.append(f"  остаток: {_eur(d['remaining_cents'])}")
    lines.append(f"  решение: {_action_text(d)} — {d['reason']}")
    if applied is not None:
        lines.append(f"  применение: {applied['outcome']}: {applied['detail']}")
    return lines


def _totals(decisions, res, config, balance):
    m = len(decisions)
    lines = []
    spent_known = [d for d in decisions if d["spent_cents"] is not None]
    if spent_known:
        lines.append(f"расход: {_eur(sum(d['spent_cents'] for d in spent_known))} (по {len(spent_known)} из {m})")
    else:
        lines.append(f"расход: {NO_DATA}")

    na_known = [d for d in decisions if d["new_actions"] is not None]
    if na_known:
        lines.append(f"новые действия: {sum(d['new_actions'] for d in na_known)} (по {len(na_known)} из {m})")
    else:
        lines.append(f"новые действия: {NO_DATA}")

    both = [d for d in decisions if d["spent_cents"] is not None and d["new_actions"] is not None]
    acts = sum(d["new_actions"] for d in both)
    if acts > 0:
        spent = sum(d["spent_cents"] for d in both)
        lines.append(f"средняя цена действия: {_eur(round(spent / acts))} (по {len(both)} из {m})")
    else:
        lines.append(f"средняя цена действия: {NO_DATA}")

    lines.append(f"внесено в тест {_eur(res['deposited_total_cents'])} из потолка {_eur(config['cap_cents'])}")
    lines.append(f"баланс счёта: {_eur(balance)}")
    return lines


def build_report(snapshots, records, config, now, state, results, stop_present, decisions=None):
    """Текст отчёта на русском. decisions — готовые решения из run (иначе пересчёт через rules)."""
    if now.tzinfo is None:
        raise ValueError("now без таймзоны")
    zone = now.tzinfo
    res = rules.evaluate(snapshots, records, config, now)
    if decisions is None:
        decisions = res["decisions"]
    latest = _latest(snapshots)
    applied = {}
    for r in results or []:
        applied[r["ad_id"]] = r

    lines = [f"Отчёт tgads на {_fmt_ts(now, zone)} (Киев)"]
    data_time = _fmt_ts(datetime.fromisoformat(latest["ts"]), zone) if latest else NO_DATA
    lines.append(f"Данные от: {data_time}")
    lines.append("")

    lines.append("Предупреждения:")
    warns = _warnings(snapshots, records, config, now, state, res, stop_present)
    if warns:
        lines.extend(f"- {w}" for w in warns)
    else:
        lines.append("- нет")
    lines.append("")

    lines.append("Объявления:")
    for d in decisions:
        lines.extend(_ad_block(d, applied.get(d["ad_id"])))
    lines.append("")

    lines.append("Итоги:")
    balance = latest["balance_cents"] if latest else None
    lines.extend(_totals(decisions, res, config, balance))
    lines.append("")

    lines.append("Наблюдение:")
    obs_rows = []
    if latest is not None:
        for ad_id in config["observe"]:
            row = _find_row(latest, ad_id)
            if row is None:
                continue
            obs_rows.append(
                f"- {ad_id}: статус {row['status']}, показы {row['views'] if row['views'] is not None else NO_DATA}, "
                f"действия {row['actions'] if row['actions'] is not None else NO_DATA}, остаток {_eur(row['remaining_cents'])}"
            )
    if obs_rows:
        lines.extend(obs_rows)
    else:
        lines.append(f"- {NO_DATA}")
    return "\n".join(lines) + "\n"


def write_report(home, text, now):
    """report.txt и reports/report-YYYYMMDD.txt (дата по Киеву из now)."""
    os.makedirs(os.path.join(home, "reports"), exist_ok=True)
    paths = [
        os.path.join(home, "report.txt"),
        os.path.join(home, "reports", f"report-{now.strftime('%Y%m%d')}.txt"),
    ]
    for path in paths:
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    return paths
