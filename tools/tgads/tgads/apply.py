"""Применение решений: add (пополнение бюджета) и stop (остановка). Кликать только по строгому порядку.

Никогда не повторять клик. Любое исключение после intent -> unknown.
"""
import os
import uuid

from playwright.sync_api import Error as PlaywrightError

from . import journal, rules
from .browser import (
    BrowserError, CabinetError, LoginLost, WrongCabinet, goto, read_active,
    read_balance, read_budget, read_table,
)
from .collect import load_snapshots

SESSION_DETAILS = ("вход слетел", "не тот кабинет")
UNKNOWN_HINT = "проверить руками"


def _journal_path(home):
    return os.path.join(home, "journal.jsonl")


def _stopped(home):
    return os.path.exists(os.path.join(home, "STOP"))


def _result(ad_id, action, outcome, detail):
    return {"ad_id": ad_id, "action": action, "outcome": outcome, "detail": detail}


def _amount_text(cents):
    if cents % 100 == 0:
        return str(cents // 100)
    return f"{cents / 100:.2f}"


def _settle_ms(config):
    return config.get("settle_ms", 2000)


def _wait_settle(page, config):
    try:
        page.wait_for_load_state("networkidle", timeout=10000)
    except Exception:
        pass
    page.wait_for_timeout(_settle_ms(config))


def _single(loc, what):
    if loc.count() != 1:
        raise _Abort(f"{what}: найдено {loc.count()}, нужно ровно 1")
    return loc.first


class _Abort(Exception):
    """Предусловие не выполнено до клика -> aborted."""


def _find_add_controls(page):
    forms = page.locator("form:has(input[name=amount])")
    form = _single(forms, "форма с input[name=amount]")
    buttons = form.locator("button").filter(has_text="Add to budget")
    btn = _single(buttons, "кнопка «Add to budget»")
    return form, btn


def _find_stop_controls(page):
    label = _single(page.locator('label:has(input[name=active][value="0"])'), "label с radio active=0")
    edit = page.locator("button.edit-ad-btn")
    if edit.count() == 1:
        btn = edit.first
    else:
        forms = page.locator("form:has(input[name=active])")
        form = _single(forms, "форма с input[name=active]")
        btn = _single(form.locator("button"), "кнопка сохранения в форме active")
    return label, btn


def _precheck(page, config, home, decision, live_flag, now):
    """Шаги 1-4: всё до записи intent. Возвращает (fresh_row_remaining, before, ctrl) или кидает _Abort/BrowserError."""
    ad_id = decision["ad_id"]
    action = decision["action"]
    name = config["ads"][str(ad_id)]["name"]

    # 2. страница кабинета
    goto(page, config, "/account")
    ads, errors = read_table(page, config)
    rows = [r for r in ads if r["ad_id"] == ad_id]
    if not rows:
        raise _Abort("объявления нет в таблице")
    fresh = rows[0]
    if fresh["name"].strip() != name.strip():
        raise _Abort("имя не совпало с конфигом")
    fresh_snap = {"ts": now.isoformat(), "balance_cents": read_balance(page), "ads": ads, "errors": errors}

    # 3. решение заново
    res = rules.evaluate(
        load_snapshots(home) + [fresh_snap],
        journal.read(_journal_path(home)),
        config,
        now,
    )
    fd = next((d for d in res["decisions"] if d["ad_id"] == ad_id), None)
    if fd is None:
        raise _Abort("нет решения для объявления")
    if fd["action"] != action or fd["amount_cents"] != decision["amount_cents"]:
        raise _Abort(f"решение изменилось: {fd['reason']}")
    rem_now = fresh["remaining_cents"]
    rem_dec = decision.get("remaining_cents")
    if rem_now is not None and rem_dec is not None and rem_now > rem_dec:
        raise _Abort("остаток вырос")

    if action == "add":
        goto(page, config, f"/account/ad/{ad_id}/budget")
        before = read_budget(page)
        # таблица округляет до центов, страница бюджета режет вниз: терпим ровно 1 цент
        if rem_now is None or abs(before - rem_now) > 1:
            raise _Abort("бюджет на странице не совпадает с остатком")
        if rem_dec is not None and before > rem_dec + 1:
            raise _Abort("бюджет выше решения")
        below = config["add_only_below_cents"]
        if below is not None and before >= below:
            raise _Abort(f"бюджет не ниже €{below / 100:g} по странице бюджета")
        form, btn = _find_add_controls(page)
        return {"before": before, "form": form, "btn": btn}
    # stop
    goto(page, config, f"/account/ad/{ad_id}")
    active = read_active(page)
    if active == "0":
        raise _Abort("уже остановлено")
    label, btn = _find_stop_controls(page)
    return {"before": active, "label": label, "btn": btn}


def _verify_add(page, config, ad_id, before, amount):
    tol = config["verify_tolerance_cents"]
    after = None
    for attempt in range(3):
        if attempt:
            page.wait_for_timeout(_settle_ms(config))
        goto(page, config, f"/account/ad/{ad_id}/budget")
        after = read_budget(page)
        if before + amount - tol <= after <= before + amount:
            return True, after
    return False, after


def _verify_stop(page, config, ad_id):
    value = None
    for attempt in range(3):
        if attempt:
            page.wait_for_timeout(_settle_ms(config))
        goto(page, config, f"/account/ad/{ad_id}")
        value = read_active(page)
        if value == "0":
            return True, value
    return False, value


def apply_decision(page, config, home, decision, live_flag, now):
    """Один add/stop. Возвращает {ad_id, action, outcome, detail}."""
    result, _session = _apply_one(page, config, home, decision, live_flag, now)
    return result


def _apply_one(page, config, home, decision, live_flag, now):
    """Возвращает (result, session_broken). session_broken — сессия/кабинет сломаны до клика."""
    ad_id = decision["ad_id"]
    action = decision["action"]
    live = bool(live_flag) and config["live"] is True
    amount = decision["amount_cents"] if action == "add" else 0

    if _stopped(home):
        return _result(ad_id, action, "aborted", "STOP"), False

    try:
        pre = _precheck(page, config, home, decision, live_flag, now)
    except _Abort as e:
        return _result(ad_id, action, "aborted", str(e)), False
    except LoginLost:
        return _result(ad_id, action, "aborted", "вход слетел"), True
    except WrongCabinet:
        return _result(ad_id, action, "aborted", "не тот кабинет"), True
    except (CabinetError, BrowserError, PlaywrightError) as e:
        return _result(ad_id, action, "aborted", f"ошибка: {type(e).__name__}"), True
    except Exception as e:
        return _result(ad_id, action, "aborted", f"ошибка до клика: {type(e).__name__}"), True

    before = pre["before"]

    if not live:
        journal.append(_journal_path(home), {
            "op_id": uuid.uuid4().hex, "phase": "dry_run", "ts": now.isoformat(),
            "ad_id": ad_id, "action": action, "amount_cents": amount,
            "before": before, "after": None, "reason": decision.get("reason", ""),
        })
        return _result(ad_id, action, "dry_run", decision.get("reason", "")), False

    if _stopped(home):
        return _result(ad_id, action, "aborted", "STOP"), False

    op_id = uuid.uuid4().hex
    journal.append(_journal_path(home), {
        "op_id": op_id, "phase": "intent", "ts": now.isoformat(),
        "ad_id": ad_id, "action": action, "amount_cents": amount,
        "before": before, "after": None, "reason": decision.get("reason", ""),
    })

    # дальше — только после записи intent
    try:
        if action == "add":
            pre["form"].locator("input[name=amount]").fill(_amount_text(amount))
            pre["btn"].click()
            _wait_settle(page, config)
            ok, after = _verify_add(page, config, ad_id, before, amount)
        else:
            pre["label"].click()
            if not page.locator('input[name=active][value="0"]').is_checked():
                raise RuntimeError("radio active=0 не отмечен")
            pre["btn"].click()
            _wait_settle(page, config)
            ok, after = _verify_stop(page, config, ad_id)
    except Exception as e:
        journal.append(_journal_path(home), {
            "op_id": op_id, "phase": "unknown", "ts": now.isoformat(), "ad_id": ad_id,
            "action": action, "amount_cents": amount, "before": before, "after": None,
            "reason": UNKNOWN_HINT,
        })
        return _result(ad_id, action, "unknown", f"{UNKNOWN_HINT} (op {op_id}, {type(e).__name__})"), False

    if ok:
        journal.append(_journal_path(home), {
            "op_id": op_id, "phase": "done", "ts": now.isoformat(), "ad_id": ad_id,
            "action": action, "amount_cents": amount, "before": before, "after": after,
            "reason": decision.get("reason", ""),
        })
        return _result(ad_id, action, "done", decision.get("reason", "")), False

    journal.append(_journal_path(home), {
        "op_id": op_id, "phase": "unknown", "ts": now.isoformat(), "ad_id": ad_id,
        "action": action, "amount_cents": amount, "before": before, "after": after,
        "reason": UNKNOWN_HINT,
    })
    return _result(ad_id, action, "unknown", f"{UNKNOWN_HINT} (op {op_id})"), False


def apply_all(page, config, home, decisions, live_flag, now):
    """Сначала stop, потом add. После unknown — остальные aborted. Сессия сломана — остальные aborted."""
    ops = [d for d in decisions if d["action"] in ("stop", "add")]
    ordered = [d for d in ops if d["action"] == "stop"] + [d for d in ops if d["action"] == "add"]
    results = []
    halt = None
    for d in ordered:
        if halt is not None:
            results.append(_result(d["ad_id"], d["action"], "aborted", halt))
            continue
        res, session_broken = _apply_one(page, config, home, d, live_flag, now)
        results.append(res)
        if res["outcome"] == "unknown":
            halt = "остановлено после непонятного исхода"
        elif session_broken:
            halt = res["detail"]
        elif res["outcome"] == "aborted" and res["detail"] == "STOP":
            halt = "STOP"
    return results
