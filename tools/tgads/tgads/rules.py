"""Решения автоматики. Чистая функция: ничего не читает и не пишет."""
from datetime import datetime, timedelta

from . import journal

STOP_STATUSES = ("Active", "In Review")
ADD_STATUSES = ("Active",)
HOLD_STOPPED_STATUSES = ("On Hold", "Stopped")
HOLD_STOPPED_REASON = "остановлено, не трогаем"
JOURNAL_BLOCK_REASON = "в журнале есть запись о внесении за сегодня или неразобранная"


def _ts(text):
    dt = datetime.fromisoformat(text)
    if dt.tzinfo is None:
        raise ValueError(f"ts без таймзоны: {text}")
    return dt


def _find(snapshot, ad_id):
    if snapshot is None:
        return None
    for row in snapshot["ads"]:
        if row["ad_id"] == ad_id:
            return row
    return None


def _unexplained_growth(snaps, ad_id, since, ops):
    """Соседние снимки >= since: остаток вырос больше, чем add-операции между ними."""
    seq = []
    for ts, snapshot in snaps:
        if ts < since:
            continue
        row = _find(snapshot, ad_id)
        if row is None or row["remaining_cents"] is None:
            continue
        seq.append((ts, row["remaining_cents"]))
    for (prev_ts, prev_rem), (cur_ts, cur_rem) in zip(seq, seq[1:]):
        growth = cur_rem - prev_rem
        if growth <= 0:
            continue
        added = sum(
            op["amount_cents"] for op in ops
            if op["counted"] and prev_ts <= op["ts"] < cur_ts
        )
        if growth > added:
            return True
    return False


def _evaluate_ad(key, acfg, snaps, cur_ts, cur, records, config, now, unresolved, observe):
    """Возвращает (decision, warnings, candidate_price|None)."""
    ad_id = int(key)
    warns = []
    ops = journal.add_ops(records, ad_id)
    deposited = acfg["deposited_cents"] + sum(op["amount_cents"] for op in ops if op["counted"])
    d = {
        "ad_id": ad_id,
        "action": "hold",
        "reason": "",
        "spent_cents": None,
        "new_actions": None,
        "new_views": None,
        "price_cents": None,
        "deposited_cents": deposited,
        "remaining_cents": None,
        "status": None,
        "name": acfg["name"],
        "amount_cents": 0,
    }

    def hold(reason):
        d["action"] = "hold"
        d["reason"] = reason
        d["amount_cents"] = 0
        return d, warns, None

    # 1. наблюдение
    if str(ad_id) in observe:
        return hold("только наблюдение")

    # 2. нет данных
    row = _find(cur, ad_id)
    if row is None:
        return hold("нет данных")

    d["status"] = row["status"]
    d["remaining_cents"] = row["remaining_cents"]
    if row["actions"] is not None:
        na = row["actions"] - acfg["base_actions"]
        d["new_actions"] = na if na >= 0 else None
    if row["views"] is not None:
        d["new_views"] = row["views"] - acfg["base_views"]
    na = d["new_actions"]

    rem = row["remaining_cents"]
    spent = deposited - rem if rem is not None and deposited - rem >= 0 else None
    price = round(spent / na) if spent is not None and spent > 0 and na is not None and na > 0 else None
    d["spent_cents"] = spent
    d["price_cents"] = price

    # 3. имя не совпадает
    if row["name"].strip() != acfg["name"].strip():
        warns.append(f"ad {ad_id}: имя в снимке «{row['name']}» не совпадает с конфигом")
        return hold("имя не совпадает с конфигом")

    # 4. отклонено
    if row["status"] == "Declined":
        warns.append(f"ad {ad_id}: объявление отклонено (Declined)")
        return hold("объявление отклонено")

    # 4а. остановлено (On Hold / Stopped): ни add, ни stop
    if row["status"] in HOLD_STOPPED_STATUSES:
        # расход не считаем, если деньги не подтверждены, снимка нет или добавка новее снимка
        if (
            acfg["money_in_since"] is None
            or cur_ts is None
            or any(op["counted"] and op["ts"] >= cur_ts for op in ops)
        ):
            d["spent_cents"] = None
            d["price_cents"] = None
        return hold(HOLD_STOPPED_REASON)

    # 5. неразрешённая операция
    if any(str(r.get("ad_id")) == str(ad_id) for r in unresolved):
        warns.append(f"ad {ad_id}: есть неразрешённая операция в журнале")
        return hold("проверить руками")

    # 6. деньги не подтверждены
    if acfg["money_in_since"] is None:
        d["spent_cents"] = None
        d["price_cents"] = None
        return hold("деньги не подтверждены")

    # 7. данные устарели
    if cur_ts is None or now - cur_ts > timedelta(hours=config["stale_hours"]):
        warns.append(f"ad {ad_id}: данные устарели")
        return hold("данные устарели")

    # 7а. добавка новее снимка: остаток в снимке до добавки, расход неизвестен
    if any(op["counted"] and op["ts"] >= cur_ts for op in ops):
        d["spent_cents"] = None
        d["price_cents"] = None
        return hold("после добавки нет свежего снимка")

    # 8. расход не определён
    if spent is None:
        warns.append(f"ad {ad_id}: расход не определён (остаток или расход некорректны)")
        return hold("расход не определён")

    # 9. остаток вырос мимо журнала
    since = _ts(acfg["money_in_since"])
    if _unexplained_growth(snaps, ad_id, since, ops):
        warns.append(f"ad {ad_id}: остаток вырос мимо журнала")
        return hold("остаток вырос мимо журнала")

    # A. остановка
    if spent >= config["spend_threshold_cents"] and na == 0:
        status = row["status"]
        if status in STOP_STATUSES:
            d["action"] = "stop"
            d["reason"] = f"расход €{spent / 100:.2f} без новых действий"
            return d, warns, None
        return hold(f"статус {status}")

    # B. кандидат на добавление
    max_price = config["max_price_cents"]
    if na is None:
        return hold("нет данных")
    if na == 0:
        return hold("мало расхода без действий")
    if spent <= 0:
        return hold("нет расхода")
    if spent > max_price * na:
        return hold(f"цена выше €{max_price / 100:g}")
    return d, warns, price


def evaluate(snapshots, records, config, now):
    if now.tzinfo is None:
        raise ValueError("now без таймзоны")
    tz = config["timezone"]
    observe = {str(x) for x in config["observe"]}

    snaps = sorted(((_ts(s["ts"]), s) for s in snapshots), key=lambda p: p[0])
    cur_ts, cur = snaps[-1] if snaps else (None, None)
    balance = cur["balance_cents"] if cur is not None else None
    unresolved = journal.unresolved(records)

    warnings = []
    decisions = []
    candidates = []
    for key, acfg in config["ads"].items():
        d, warns, price = _evaluate_ad(
            key, acfg, snaps, cur_ts, cur, records, config, now, unresolved, observe,
        )
        decisions.append(d)
        warnings.extend(warns)
        if price is not None:
            candidates.append((price, d["ad_id"], d))

    total = sum(d["deposited_cents"] for d in decisions)
    add_cents = config["add_cents"]
    cap = config["cap_cents"]
    below = config["add_only_below_cents"]

    def hold(d, reason):
        d["action"] = "hold"
        d["reason"] = reason
        d["amount_cents"] = 0

    # Баланс расходуется: каждый назначенный add уменьшает остаток для следующих кандидатов.
    free = balance
    for _price, ad_id, d in sorted(candidates, key=lambda c: (c[0], c[1])):
        if d["status"] not in ADD_STATUSES:
            hold(d, f"статус {d['status']}")
        elif below is not None and (d["remaining_cents"] is None or d["remaining_cents"] >= below):
            hold(d, f"остаток не ниже €{below / 100:g}")
        elif journal.added_today(records, ad_id, now, tz):
            hold(d, "уже добавляли сегодня")
        elif journal.add_blocked_by_foreign(records, ad_id, now, tz):
            hold(d, JOURNAL_BLOCK_REASON)
        elif total + add_cents > cap:
            hold(d, "потолок депозита")
        elif free is None:
            hold(d, "баланс не прочитан")
        elif free < add_cents:
            hold(d, "баланс меньше суммы добавления")
        else:
            d["action"] = "add"
            d["reason"] = "цена в норме, добавляем"
            d["amount_cents"] = add_cents
            total += add_cents
            free -= add_cents

    if balance is None:
        warnings.append("баланс не прочитан")
    elif balance < config["low_balance_cents"]:
        warnings.append("баланс счёта ниже €30")

    return {
        "decisions": decisions,
        "warnings": warnings,
        "deposited_total_cents": sum(d["deposited_cents"] for d in decisions),
    }
