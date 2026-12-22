from tgads.rules import evaluate
from tests.helpers import (
    NOW, FRESH_TS, SINCE, ad_cfg, add_done, decision, make_config, op, row, snap,
)

NAME = "Demo / 1 / v 1 / all"


def run(ads, rows, records=(), balance=10000, ts=FRESH_TS, **over):
    cfg = make_config(ads=ads, **over)
    snaps = [snap(rows, balance=balance, ts=ts)] if rows is not None else []
    return evaluate(snaps, list(records), cfg, NOW)


def one(deposited=600, base_actions=10, since=SINCE, name=NAME):
    return {"47": ad_cfg(name, base_actions=base_actions, deposited=deposited, since=since)}


# --- stop -------------------------------------------------------------------

def test_stop_spent_600_zero_actions():
    res = run(one(600), [row(actions=10, remaining=0)])
    d = decision(res, 47)
    assert d["action"] == "stop"
    assert d["spent_cents"] == 600
    assert d["new_actions"] == 0
    assert d["amount_cents"] == 0


def test_hold_spent_599_zero_actions():
    res = run(one(600), [row(actions=10, remaining=1)])
    d = decision(res, 47)
    assert d["action"] == "hold"
    assert d["spent_cents"] == 599
    assert d["reason"] == "мало расхода без действий"


def test_stop_only_active_and_in_review():
    for status in ("Active", "In Review"):
        d = decision(run(one(600), [row(actions=10, remaining=0, status=status)]), 47)
        assert d["action"] == "stop", status


def test_on_hold_and_stopped_never_touched():
    for status in ("On Hold", "Stopped"):
        d = decision(run(one(600), [row(actions=10, remaining=0, status=status)]), 47)
        assert d["action"] == "hold", status
        assert d["reason"] == "остановлено, не трогаем", status


# --- add: price ---------------------------------------------------------------

def test_add_price_400_one_action():
    res = run(one(600), [row(actions=11, remaining=200)])
    d = decision(res, 47)
    assert d["action"] == "add"
    assert d["amount_cents"] == 600
    assert d["price_cents"] == 400
    assert d["new_actions"] == 1


def test_hold_price_401_one_action():
    res = run(one(600), [row(actions=11, remaining=199)])
    d = decision(res, 47)
    assert d["action"] == "hold"
    assert d["spent_cents"] == 401
    assert d["reason"] == "цена выше €4"


def test_add_price_exactly_400_two_actions():
    res = run(one(1000), [row(actions=12, remaining=200)])
    d = decision(res, 47)
    assert d["spent_cents"] == 800
    assert d["price_cents"] == 400
    assert d["action"] == "add"


def test_hold_no_spend_with_actions():
    d = decision(run(one(600), [row(actions=11, remaining=600)]), 47)
    assert d["action"] == "hold"
    assert d["reason"] == "нет расхода"


def test_hold_small_spend_no_actions():
    d = decision(run(one(600), [row(actions=10, remaining=500)]), 47)
    assert d["action"] == "hold"
    assert d["reason"] == "мало расхода без действий"


def test_hold_actions_below_base_is_no_data():
    d = decision(run(one(600), [row(actions=9, remaining=200)]), 47)
    assert d["action"] == "hold"
    assert d["new_actions"] is None
    assert d["reason"] == "нет данных"


def test_on_hold_not_added():
    d = decision(run(one(600), [row(actions=11, remaining=200, status="On Hold")]), 47)
    assert d["action"] == "hold"
    assert d["reason"] == "остановлено, не трогаем"


def test_hold_add_status_in_review():
    d = decision(run(one(600), [row(actions=11, remaining=200, status="In Review")]), 47)
    assert d["action"] == "hold"
    assert d["reason"] == "статус In Review"


def test_fields_filled_for_add():
    d = decision(run(one(600), [row(views=12000, actions=11, remaining=200)]), 47)
    assert d["new_views"] == 12000 - 10000
    assert d["remaining_cents"] == 200
    assert d["status"] == "Active"
    assert d["deposited_cents"] == 600
    assert d["name"] == NAME


# --- cap and ordering ---------------------------------------------------------

def test_cap_three_adds_then_hold():
    ads = {
        "11": ad_cfg("A11", deposited=1000),
        "24": ad_cfg("A24", deposited=1000),
        "39": ad_cfg("A39", deposited=800),
        "47": ad_cfg("A47", deposited=801),
    }
    rows = [row(ad_id=int(k), name=v["name"], actions=11, remaining=v["deposited_cents"] - 400)
            for k, v in ads.items()]
    res = run(ads, rows)
    assert res["deposited_total_cents"] == 3601
    assert [decision(res, i)["action"] for i in (11, 24, 39, 47)] == ["add", "add", "add", "hold"]
    assert decision(res, 47)["reason"] == "потолок депозита"


def test_cap_exactly_6000_allowed():
    res = run(one(5400), [row(actions=11, remaining=5000)])
    d = decision(res, 47)
    assert d["spent_cents"] == 400
    assert d["action"] == "add"


def test_cap_blocks_when_total_would_exceed():
    ads = {"47": ad_cfg("A47", deposited=5401)}
    res = run(ads, [row(actions=11, remaining=5001, name="A47")])
    d = decision(res, 47)
    assert d["action"] == "hold"
    assert d["reason"] == "потолок депозита"


def test_candidates_sorted_by_price_lower_wins():
    ads = {
        "47": ad_cfg("A47", deposited=2700),
        "39": ad_cfg("A39", deposited=2700),
    }
    rows = [
        row(ad_id=47, name="A47", actions=11, remaining=2400),  # spent 300
        row(ad_id=39, name="A39", actions=11, remaining=2500),  # spent 200
    ]
    res = run(ads, rows)
    assert res["deposited_total_cents"] == 5400
    assert decision(res, 39)["action"] == "add"
    assert decision(res, 47)["action"] == "hold"
    assert decision(res, 47)["reason"] == "потолок депозита"


# --- journal interaction ------------------------------------------------------

def test_added_today_hold():
    recs = add_done("a", 47, "2026-12-22T09:00:00+02:00")
    d = decision(run(one(600), [row(actions=11, remaining=800)], recs), 47)
    assert d["action"] == "hold"
    assert d["reason"] == "уже добавляли сегодня"
    assert d["deposited_cents"] == 1200


def test_added_yesterday_allowed_and_spend_includes_journal():
    recs = add_done("a", 47, "2026-12-21T09:00:00+02:00")
    d = decision(run(one(600), [row(actions=11, remaining=800)], recs), 47)
    assert d["deposited_cents"] == 1200
    assert d["spent_cents"] == 400
    assert d["action"] == "add"


def test_added_today_utc_midnight_boundary():
    # 2026-12-21 23:30 UTC = 2026-12-22 01:30 Киев -> сегодня
    recs = add_done("a", 47, "2026-12-21T23:30:00+00:00")
    d = decision(run(one(600), [row(actions=11, remaining=800)], recs), 47)
    assert d["reason"] == "уже добавляли сегодня"


def test_unknown_op_holds_and_counts_in_cap():
    ads = {"47": ad_cfg("A47", deposited=600), "39": ad_cfg("A39", deposited=4800)}
    rows = [
        row(ad_id=47, name="A47", actions=11, remaining=300),  # spent 300, цена 300
        row(ad_id=39, name="A39", actions=10, remaining=0),
    ]
    recs = [op("u1", 39, "intent", "2026-12-22T08:00:00+02:00"),
            op("u1", 39, "unknown", "2026-12-22T08:00:05+02:00")]
    res = run(ads, rows, recs)
    d39 = decision(res, 39)
    assert d39["action"] == "hold"
    assert d39["reason"] == "проверить руками"
    assert d39["deposited_cents"] == 5400
    assert res["deposited_total_cents"] == 6000
    d47 = decision(res, 47)
    assert d47["action"] == "hold"
    assert d47["reason"] == "потолок депозита"
    assert any("неразрешённая" in w for w in res["warnings"])


def test_resolved_false_not_counted_in_deposit():
    recs = [op("r", 47, "intent", "2026-12-22T08:00:00+02:00"),
            op("r", 47, "resolved", "2026-12-22T08:01:00+02:00", happened=False)]
    d = decision(run(one(600), [row(actions=11, remaining=200)], recs), 47)
    assert d["deposited_cents"] == 600
    assert d["action"] == "add"


# --- data holds ---------------------------------------------------------------

def test_money_in_since_null_hold():
    d = decision(run(one(600, since=None), [row(actions=11, remaining=0)]), 47)
    assert d["action"] == "hold"
    assert d["reason"] == "деньги не подтверждены"
    assert d["spent_cents"] is None
    assert d["price_cents"] is None
    assert d["new_actions"] == 1


def test_money_in_since_null_never_stops():
    d = decision(run(one(600, since=None), [row(actions=10, remaining=0)]), 47)
    assert d["action"] == "hold"


def test_observe_never_stop_or_add():
    ads = {"12": ad_cfg("O12", deposited=600)}
    res = run(ads, [row(ad_id=12, name="O12", actions=10, remaining=0)])
    d = decision(res, 12)
    assert d["action"] == "hold"
    assert d["reason"] == "только наблюдение"


def test_no_snapshot_hold_and_balance_warning():
    res = run(one(600), None)
    d = decision(res, 47)
    assert d["action"] == "hold"
    assert d["reason"] == "нет данных"
    assert "баланс не прочитан" in res["warnings"]


def test_ad_missing_in_snapshot_hold():
    res = run(one(600), [row(ad_id=99, name="X", actions=10, remaining=0)])
    d = decision(res, 47)
    assert d["action"] == "hold"
    assert d["reason"] == "нет данных"


def test_stale_snapshot_hold():
    res = run(one(600), [row(actions=10, remaining=0)], ts="2026-12-20T10:00:00+02:00")
    d = decision(res, 47)
    assert d["action"] == "hold"
    assert d["reason"] == "данные устарели"
    assert any("устарели" in w for w in res["warnings"])


def test_snapshot_exactly_24h_old_not_stale():
    res = run(one(600), [row(actions=10, remaining=0)], ts="2026-12-21T12:00:00+02:00")
    assert decision(res, 47)["action"] == "stop"


def test_spent_undefined_when_remaining_above_deposit():
    res = run(one(600), [row(actions=11, remaining=700)])
    d = decision(res, 47)
    assert d["action"] == "hold"
    assert d["spent_cents"] is None
    assert d["price_cents"] is None
    assert d["reason"] == "расход не определён"
    assert any("расход не определён" in w for w in res["warnings"])


def test_spent_undefined_when_remaining_none():
    res = run(one(600), [row(actions=11, remaining=None)])
    d = decision(res, 47)
    assert d["action"] == "hold"
    assert d["reason"] == "расход не определён"


def test_growth_outside_journal_hold():
    cfg_ads = one(600)
    s1 = snap([row(actions=10, remaining=300)], ts="2026-12-21T10:00:00+02:00")
    s2 = snap([row(actions=10, remaining=500)], ts=FRESH_TS)
    res = evaluate([s1, s2], [], make_config(ads=cfg_ads), NOW)
    d = decision(res, 47)
    assert d["action"] == "hold"
    assert d["reason"] == "остаток вырос мимо журнала"
    assert any("вырос мимо журнала" in w for w in res["warnings"])


def test_growth_explained_by_journal_not_held():
    cfg_ads = one(600)
    s1 = snap([row(actions=10, remaining=300)], ts="2026-12-21T10:00:00+02:00")
    s2 = snap([row(actions=10, remaining=500)], ts=FRESH_TS)
    recs = add_done("g", 47, "2026-12-22T09:00:00+02:00")
    res = evaluate([s1, s2], recs, make_config(ads=cfg_ads), NOW)
    d = decision(res, 47)
    assert d["reason"] != "остаток вырос мимо журнала"


def test_growth_before_money_in_since_ignored():
    cfg_ads = one(600, since="2026-12-21T12:00:00+02:00")
    s1 = snap([row(actions=10, remaining=300)], ts="2026-12-21T10:00:00+02:00")
    s2 = snap([row(actions=10, remaining=500)], ts=FRESH_TS)
    res = evaluate([s1, s2], [], make_config(ads=cfg_ads), NOW)
    assert decision(res, 47)["reason"] != "остаток вырос мимо журнала"


def test_declined_hold_and_warning():
    res = run(one(600), [row(actions=11, remaining=200, status="Declined")])
    d = decision(res, 47)
    assert d["action"] == "hold"
    assert d["reason"] == "объявление отклонено"
    assert any("Declined" in w for w in res["warnings"])


def test_name_mismatch_hold_and_warning():
    res = run(one(600), [row(actions=11, remaining=200, name="Другое имя")])
    d = decision(res, 47)
    assert d["action"] == "hold"
    assert d["reason"] == "имя не совпадает с конфигом"
    assert any("не совпадает" in w for w in res["warnings"])


# --- balance ------------------------------------------------------------------

def test_low_balance_warning():
    res = run(one(600), [row(actions=10, remaining=0)], balance=2999)
    assert "баланс счёта ниже €30" in res["warnings"]


def test_balance_exactly_3000_no_warning():
    res = run(one(600), [row(actions=10, remaining=0)], balance=3000)
    assert "баланс счёта ниже €30" not in res["warnings"]


def test_balance_none_blocks_add():
    res = run(one(600), [row(actions=11, remaining=200)], balance=None)
    d = decision(res, 47)
    assert d["action"] == "hold"
    assert d["reason"] == "баланс не прочитан"
    assert "баланс не прочитан" in res["warnings"]


def test_balance_below_add_blocks_add():
    res = run(one(600), [row(actions=11, remaining=200)], balance=599)
    assert decision(res, 47)["action"] == "hold"


def test_deposited_total_sums_all_ads():
    ads = {"47": ad_cfg(NAME, deposited=600), "39": ad_cfg("B", deposited=601)}
    res = run(ads, [row(actions=10, remaining=0), row(ad_id=39, name="B", actions=10, remaining=601)])
    assert res["deposited_total_cents"] == 1201


def test_balance_consumed_by_adds_three_candidates_two_adds():
    # баланс 1300, add 600: первые два кандидата получают add, третий — нехватка баланса
    ads = {
        "47": ad_cfg("A", base_actions=10, deposited=600),
        "39": ad_cfg("B", base_actions=10, deposited=600),
        "24": ad_cfg("C", base_actions=10, deposited=600),
    }
    rows = [
        row(ad_id=47, name="A", actions=11, remaining=200),
        row(ad_id=39, name="B", actions=11, remaining=200),
        row(ad_id=24, name="C", actions=11, remaining=200),
    ]
    res = run(ads, rows, balance=1300)
    actions = [decision(res, i)["action"] for i in (47, 39, 24)]
    assert actions.count("add") == 2
    # равная цена: при равенстве побеждает меньший ad_id (24, 39), третий (47) — без денег
    assert decision(res, 47)["action"] == "hold"
    assert decision(res, 47)["reason"] == "баланс меньше суммы добавления"
    assert "баланс счёта ниже €30" in res["warnings"]


def test_growth_add_at_previous_snapshot_ts_explained():
    # добавка в том же ts, что и предыдущий снимок (один запуск run), не считается мимо журнала
    s1 = snap([row(actions=10, remaining=300)], ts="2026-12-22T10:00:00+02:00")
    s2 = snap([row(actions=10, remaining=900)], ts=FRESH_TS)
    recs = add_done("g", 47, "2026-12-22T10:00:00+02:00")
    res = evaluate([s1, s2], recs, make_config(ads=one(600)), NOW)
    d = decision(res, 47)
    assert d["reason"] != "остаток вырос мимо журнала"
    assert d["spent_cents"] == 300


def test_add_after_snapshot_spent_unknown():
    # снимок 11:50, добавка 11:55: старый остаток не говорит о расходе
    s1 = snap([row(actions=11, remaining=200)], ts=FRESH_TS)
    recs = add_done("a", 47, "2026-12-22T11:55:00+02:00")
    res = evaluate([s1], recs, make_config(ads=one(600)), NOW)
    d = decision(res, 47)
    assert d["action"] == "hold"
    assert d["reason"] == "после добавки нет свежего снимка"
    assert d["spent_cents"] is None
    assert d["price_cents"] is None


def test_add_then_fresh_snapshot_spent_counted():
    s1 = snap([row(actions=10, remaining=200)], ts=FRESH_TS)
    s2 = snap([row(actions=11, remaining=800)], ts="2026-12-22T11:58:00+02:00")
    recs = add_done("a", 47, "2026-12-22T11:55:00+02:00")
    res = evaluate([s1, s2], recs, make_config(ads=one(600)), NOW)
    d = decision(res, 47)
    assert d["reason"] != "после добавки нет свежего снимка"
    assert d["spent_cents"] == 400
    assert d["price_cents"] == 400


# --- add_only_below_cents -----------------------------------------------------

def test_below_cents_remaining_199_adds_200_holds():
    d = decision(run(one(600), [row(actions=12, remaining=199)], add_only_below_cents=200), 47)
    assert d["action"] == "add"
    d = decision(run(one(600), [row(actions=12, remaining=200)], add_only_below_cents=200), 47)
    assert d["action"] == "hold"
    assert d["reason"] == "остаток не ниже €2"


def test_below_cents_null_no_limit():
    d = decision(run(one(600), [row(actions=11, remaining=200)], add_only_below_cents=None), 47)
    assert d["action"] == "add"


def test_below_cents_zero_blocks_every_add():
    d = decision(run(one(600), [row(actions=11, remaining=300)], add_only_below_cents=0), 47)
    assert d["action"] == "hold"
    assert d["reason"] == "остаток не ниже €0"


def test_below_cents_does_not_block_stop():
    d = decision(run(one(600), [row(actions=10, remaining=0)], add_only_below_cents=0), 47)
    assert d["action"] == "stop"


# --- старый журнал: чужие записи ---------------------------------------------

from tgads.rules import JOURNAL_BLOCK_REASON  # noqa: E402


def _foreign(ts=None, date=None, ad_id=47):
    rec = {"op_id": f"old-{ad_id}", "ad_id": ad_id, "amount_cents": 600}
    if ts is not None:
        rec["ts"] = ts
    if date is not None:
        rec["date"] = date
    return rec


def test_foreign_today_blocks_add_with_reason():
    recs = [_foreign(ts="2026-12-22T09:00:00+02:00")]
    d = decision(run(one(600), [row(actions=11, remaining=200)], records=recs), 47)
    assert d["action"] == "hold"
    assert d["reason"] == JOURNAL_BLOCK_REASON


def test_foreign_yesterday_allows_add():
    recs = [_foreign(ts="2026-12-21T09:00:00+02:00")]
    d = decision(run(one(600), [row(actions=11, remaining=200)], records=recs), 47)
    assert d["action"] == "add"


def test_foreign_other_ad_today_allows_add():
    recs = [_foreign(ts="2026-12-22T09:00:00+02:00", ad_id=39)]
    d = decision(run(one(600), [row(actions=11, remaining=200)], records=recs), 47)
    assert d["action"] == "add"


def test_foreign_without_date_blocks_add():
    recs = [_foreign()]
    d = decision(run(one(600), [row(actions=11, remaining=200)], records=recs), 47)
    assert d["reason"] == JOURNAL_BLOCK_REASON


def test_foreign_utc_date_differs_kyiv_today_blocks():
    recs = [_foreign(ts="2026-12-21T23:30:00+00:00")]
    d = decision(run(one(600), [row(actions=11, remaining=200)], records=recs), 47)
    assert d["reason"] == JOURNAL_BLOCK_REASON


def test_unparsed_line_blocks_add_but_not_stop():
    d = decision(run(one(600), [row(actions=11, remaining=200)], records=[{"unparsed": 4}]), 47)
    assert d["action"] == "hold"
    assert d["reason"] == JOURNAL_BLOCK_REASON
    d = decision(run(one(600), [row(actions=10, remaining=0)], records=[{"unparsed": 4}]), 47)
    assert d["action"] == "stop"


def test_new_format_today_still_says_already_added():
    recs = add_done("n1", 47, "2026-12-22T09:00:00+02:00")
    d = decision(run(one(600), [row(actions=11, remaining=900)], records=recs), 47)
    assert d["reason"] == "уже добавляли сегодня"


def test_dry_run_record_is_new_format_not_foreign():
    recs = [op("d1", 47, "dry_run", "2026-12-22T09:00:00+02:00")]
    d = decision(run(one(600), [row(actions=11, remaining=200)], records=recs), 47)
    assert d["action"] == "add"


# --- остановлено: расход не выдумываем ----------------------------------------

def test_on_hold_normal_spend_still_counted():
    d = decision(run(one(600), [row(actions=10, remaining=0, status="On Hold")]), 47)
    assert d["action"] == "hold"
    assert d["reason"] == "остановлено, не трогаем"
    assert d["spent_cents"] == 600


def test_on_hold_money_in_since_null_spend_none():
    d = decision(run(one(600, since=None), [row(actions=10, remaining=0, status="On Hold")]), 47)
    assert d["reason"] == "остановлено, не трогаем"
    assert d["spent_cents"] is None
    assert d["price_cents"] is None


def test_stopped_add_after_snapshot_spend_none():
    s1 = snap([row(actions=11, remaining=200, status="Stopped")], ts=FRESH_TS)
    recs = add_done("a", 47, "2026-12-22T11:55:00+02:00")
    d = decision(evaluate([s1], recs, make_config(ads=one(600)), NOW), 47)
    assert d["reason"] == "остановлено, не трогаем"
    assert d["spent_cents"] is None
    assert d["price_cents"] is None
