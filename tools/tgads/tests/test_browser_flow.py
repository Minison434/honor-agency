"""Реальный headless chromium против фейкового кабинета на 127.0.0.1."""
import csv
import glob
import json
import os
from datetime import timedelta
from fcntl import LOCK_EX, LOCK_NB, flock

import pytest

from tgads import journal, rules
from tgads.apply import apply_all
from tgads.browser import CabinetError, LoginLost, ProfileMissing, WrongCabinet, goto, open_context, read_budget
from tgads.collect import HISTORY_COLUMNS, collect, load_snapshots
from tgads.__main__ import main
from tgads.report import build_report
from tests.helpers import NOW, ad_cfg, make_config

NAME = "Demo / 1 / v 1 / all"
NOW2 = NOW + timedelta(hours=1)


def make_cfg(cab, ads=None, **over):
    base = {"base_url": cab.base_url, "scroll_pause_ms": 30, "settle_ms": 30, "headless": True}
    base.update(over)
    if ads is None:
        ads = {"47": ad_cfg(NAME, base_views=10000, base_actions=10, deposited=600)}
    return make_config(ads=ads, **base)


def jpath(home):
    return os.path.join(home, "journal.jsonl")


def run_collect(home, cfg, now=NOW):
    with open_context(home, cfg) as page:
        return collect(page, cfg, home, now)


def run_apply(home, cfg, decisions, live, now=NOW):
    with open_context(home, cfg) as page:
        return apply_all(page, cfg, home, decisions, live, now)


def decide(home, cfg, now=NOW):
    res = rules.evaluate(load_snapshots(home), journal.read(jpath(home)), cfg, now)
    return [d for d in res["decisions"] if d["action"] in ("add", "stop")]


def state(home):
    with open(os.path.join(home, "state.json"), encoding="utf-8") as f:
        return json.load(f)


def write_config(home, cfg):
    with open(os.path.join(home, "config.json"), "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False)


# --- collect ---------------------------------------------------------------

def test_collect_loads_all_rows_by_scroll(cab, home):
    for i in range(1, 8):
        cab.add_ad(i, name=f"N{i}", remaining_cents=100 * i)
    cfg = make_cfg(cab, ads={})
    snap = run_collect(home, cfg)
    assert sorted(a["ad_id"] for a in snap["ads"]) == list(range(1, 8))
    assert snap["errors"] == []
    assert len(glob.glob(os.path.join(home, "snapshots", "*.json"))) == 1
    assert state(home) == {"ts": NOW.isoformat(), "ok": True}


def test_snapshot_fields(cab, home):
    cab.add_ad(47, remaining_cents=200)
    snap = run_collect(home, make_cfg(cab))
    assert snap["ts"] == NOW.isoformat()
    assert snap["balance_cents"] == 30000
    row = snap["ads"][0]
    assert row["ad_id"] == 47 and row["name"] == NAME
    assert row["views"] == 12000 and row["actions"] == 11
    assert row["cpm_cents"] == 76 and row["remaining_cents"] == 200
    assert row["status"] == "Active"


def test_history_csv(cab, home):
    cab.add_ad(47, remaining_cents=0, daily_cents=100)
    cab.add_ad(39, name="B", remaining_cents=601, daily_cents=None)
    cfg = make_cfg(cab)
    run_collect(home, cfg, NOW)
    run_collect(home, cfg, NOW2)
    with open(os.path.join(home, "history.csv"), encoding="utf-8", newline="") as f:
        rows = list(csv.reader(f))
    assert rows[0] == HISTORY_COLUMNS
    assert len(rows) == 5
    assert sum(1 for r in rows if r == HISTORY_COLUMNS) == 1
    # строки идут по возрастанию ad_id: 39 раньше 47
    other = rows[1]
    assert other[1] == "39" and other[7] == ""
    first = rows[2]
    assert first[1] == "47" and first[5] == "0.76" and first[6] == "0.00"
    assert first[7] == "1.00" and first[9] == "300.00"


def test_zero_ads_is_cabinet_error(cab, home):
    cfg = make_cfg(cab, ads={})
    with pytest.raises(CabinetError):
        run_collect(home, cfg)
    assert state(home)["ok"] is False
    assert state(home)["error"] == "в таблице нет объявлений"


def test_broken_row_goes_to_errors(cab, home):
    cab.add_ad(1, name="A")
    cab.add_ad(2, name="B", status="")
    snap = run_collect(home, make_cfg(cab, ads={}))
    assert [a["ad_id"] for a in snap["ads"]] == [1]
    assert len(snap["errors"]) == 1


def test_login_lost(cab, home):
    cab.add_ad(47)
    cab.mode = "logged_out"
    with pytest.raises(LoginLost):
        run_collect(home, make_cfg(cab))
    assert state(home) == {"ts": NOW.isoformat(), "ok": False, "error": "вход слетел"}
    assert load_snapshots(home) == []


def test_wrong_cabinet(cab, home):
    cab.add_ad(47)
    cab.mode = "other_cabinet"
    with pytest.raises(WrongCabinet):
        run_collect(home, make_cfg(cab))
    assert state(home)["error"] == "не тот кабинет"


def test_choose_account_selects_cabinet(cab, home):
    cab.add_ad(47)
    cab.mode = "choose"
    snap = run_collect(home, make_cfg(cab))
    assert [a["ad_id"] for a in snap["ads"]] == [47]
    assert state(home)["ok"] is True


def test_choose_account_without_cabinet(cab, home):
    cab.add_ad(47)
    cab.mode = "choose_no_cabinet"
    with pytest.raises(WrongCabinet):
        run_collect(home, make_cfg(cab))


def test_profile_missing_not_created(cab, tmp_path):
    h = tmp_path / "nohome"
    h.mkdir()
    with pytest.raises(ProfileMissing):
        with open_context(str(h), make_cfg(cab)):
            pass
    assert not (h / "profile").exists()


# --- apply: add ------------------------------------------------------------

def test_live_add_one_post_done_and_no_repeat_same_day(cab, home):
    cab.add_ad(47, actions=11, remaining_cents=200)
    cfg = make_cfg(cab, live=True)
    run_collect(home, cfg, NOW)
    decs = decide(home, cfg, NOW)
    assert [d["action"] for d in decs] == ["add"]
    res = run_apply(home, cfg, decs, live=True, now=NOW)
    assert res[0]["outcome"] == "done", res
    assert len(cab.posts) == 1
    assert cab.posts[0]["path"] == "/account/ad/47/budget"
    assert cab.posts[0]["form"]["amount"] == "6"
    assert cab.ads[47]["remaining_cents"] == 800
    phases = [r["phase"] for r in journal.read(jpath(home))]
    assert phases == ["intent", "done"]

    # повторный запуск в тот же день ничего не добавляет
    run_collect(home, cfg, NOW2)
    assert decide(home, cfg, NOW2) == []
    assert len(cab.posts) == 1


def test_dry_run_no_post(cab, home):
    cab.add_ad(47, actions=11, remaining_cents=200)
    cfg = make_cfg(cab, live=False)
    run_collect(home, cfg, NOW)
    decs = decide(home, cfg, NOW)
    res = run_apply(home, cfg, decs, live=True, now=NOW)
    assert res[0]["outcome"] == "dry_run"
    res = run_apply(home, make_cfg(cab, live=True) | {"live": False}, decs, live=True, now=NOW)
    assert res[0]["outcome"] == "dry_run"
    assert cab.posts == []
    recs = journal.read(jpath(home))
    assert [r["phase"] for r in recs] == ["dry_run", "dry_run"]


def test_stop_file_no_post(cab, home):
    cab.add_ad(47, actions=11, remaining_cents=200)
    cfg = make_cfg(cab, live=True)
    run_collect(home, cfg, NOW)
    decs = decide(home, cfg, NOW)
    open(os.path.join(home, "STOP"), "w").close()
    res = run_apply(home, cfg, decs, live=True, now=NOW)
    assert res[0]["outcome"] == "aborted" and res[0]["detail"] == "STOP"
    assert cab.posts == []


def test_post_ignored_is_unknown_and_second_run_does_not_click(cab, home):
    cab.add_ad(47, actions=11, remaining_cents=200)
    cfg = make_cfg(cab, live=True)
    run_collect(home, cfg, NOW)
    decs = decide(home, cfg, NOW)
    cab.mode = "post_ignored"
    res = run_apply(home, cfg, decs, live=True, now=NOW)
    assert res[0]["outcome"] == "unknown"
    assert len(cab.posts) == 1
    assert cab.ads[47]["remaining_cents"] == 200

    recs = journal.read(jpath(home))
    op_id = journal.unresolved(recs)[0]["op_id"]

    # второй запуск: решение не add, старый decision не применяется
    cab.mode = "ok"
    run_collect(home, cfg, NOW2)
    assert decide(home, cfg, NOW2) == []
    res2 = run_apply(home, cfg, decs, live=True, now=NOW2)
    assert res2[0]["outcome"] == "aborted"
    assert len(cab.posts) == 1

    report = build_report(load_snapshots(home), journal.read(jpath(home)), cfg, NOW2, state(home), [], False)
    assert "проверить руками" in report
    assert op_id in report


def test_post_500_is_unknown(cab, home):
    cab.add_ad(47, actions=11, remaining_cents=200)
    cfg = make_cfg(cab, live=True)
    run_collect(home, cfg, NOW)
    decs = decide(home, cfg, NOW)
    cab.mode = "post_500"
    res = run_apply(home, cfg, decs, live=True, now=NOW)
    assert res[0]["outcome"] == "unknown"
    assert len(cab.posts) == 1


def test_name_mismatch_aborted_no_post(cab, home):
    cab.add_ad(47, name="Другое имя", actions=11, remaining_cents=200)
    cfg = make_cfg(cab, live=True)
    dec = {"ad_id": 47, "action": "add", "amount_cents": 600, "remaining_cents": 200, "reason": "x"}
    res = run_apply(home, cfg, [dec], live=True, now=NOW)
    assert res[0]["outcome"] == "aborted"
    assert res[0]["detail"] == "имя не совпало с конфигом"
    assert cab.posts == []


def test_remaining_grew_aborted_no_post(cab, home):
    cab.add_ad(47, actions=11, remaining_cents=300)
    cfg = make_cfg(cab, live=True)
    dec = {"ad_id": 47, "action": "add", "amount_cents": 600, "remaining_cents": 200, "reason": "x"}
    res = run_apply(home, cfg, [dec], live=True, now=NOW)
    assert res[0]["outcome"] == "aborted"
    assert "остаток" in res[0]["detail"]
    assert cab.posts == []


# --- apply: stop -----------------------------------------------------------

def test_live_stop_done(cab, home):
    cab.add_ad(47, actions=10, remaining_cents=0)
    cfg = make_cfg(cab, live=True)
    run_collect(home, cfg, NOW)
    decs = decide(home, cfg, NOW)
    assert [d["action"] for d in decs] == ["stop"]
    res = run_apply(home, cfg, decs, live=True, now=NOW)
    assert res[0]["outcome"] == "done", res
    assert len(cab.posts) == 1
    assert cab.posts[0]["path"] == "/account/ad/47/active"
    assert cab.posts[0]["form"]["active"] == "0"
    assert cab.ads[47]["active"] == "0"


# --- resolve / lock / run --------------------------------------------------

def test_resolve_yes_and_no(cab, home):
    cfg = make_cfg(cab)
    write_config(home, cfg)
    for op, happened in (("op1", "yes"), ("op2", "no")):
        journal.append(jpath(home), {
            "op_id": op, "phase": "intent", "ts": NOW.isoformat(), "ad_id": 47,
            "action": "add", "amount_cents": 600, "before": 200, "after": None, "reason": "",
        })
        assert main(["--home", home, "resolve", "--op", op, "--happened", happened]) == 0
    recs = journal.read(jpath(home))
    resolved = {r["op_id"]: r["happened"] for r in recs if r["phase"] == "resolved"}
    assert resolved == {"op1": True, "op2": False}
    assert journal.unresolved(recs) == []


def test_resolve_unknown_op_fails(cab, home):
    write_config(home, make_cfg(cab))
    assert main(["--home", home, "resolve", "--op", "nope", "--happened", "yes"]) == 2


def test_busy_lock_exit_2(cab, home):
    write_config(home, make_cfg(cab))
    fh = open(os.path.join(home, "tgads.lock"), "a+")
    flock(fh.fileno(), LOCK_EX | LOCK_NB)
    try:
        assert main(["--home", home, "run"]) == 2
    finally:
        fh.close()


def test_run_login_lost_writes_report_exit_2(cab, home):
    cab.add_ad(47)
    cab.mode = "logged_out"
    write_config(home, make_cfg(cab))
    assert main(["--home", home, "run"]) == 2
    with open(os.path.join(home, "report.txt"), encoding="utf-8") as f:
        text = f.read()
    assert "вход слетел" in text
    assert os.path.exists(os.path.join(home, "reports"))


def test_run_live_add_exit_0(cab, home):
    cab.add_ad(47, actions=11, remaining_cents=200)
    write_config(home, make_cfg(cab, live=True))
    assert main(["--home", home, "run", "--live"]) == 0
    assert len(cab.posts) == 1 and cab.posts[0]["path"] == "/account/ad/47/budget"


def test_live_add_then_next_day_not_growth_hold(cab, home):
    cab.add_ad(47, actions=11, remaining_cents=200)
    cfg = make_cfg(cab, live=True)
    run_collect(home, cfg, NOW)
    decs = decide(home, cfg, NOW)
    assert [d["action"] for d in decs] == ["add"]
    res = run_apply(home, cfg, decs, live=True, now=NOW)
    assert res[0]["outcome"] == "done", res
    assert cab.ads[47]["remaining_cents"] == 800

    NEXT = NOW + timedelta(days=1)
    run_collect(home, cfg, NEXT)
    r = rules.evaluate(load_snapshots(home), journal.read(jpath(home)), cfg, NEXT)
    d = next(x for x in r["decisions"] if x["ad_id"] == 47)
    assert d["reason"] != "остаток вырос мимо журнала"
    assert not any("вырос мимо журнала" in w for w in r["warnings"])
    assert d["spent_cents"] == 400


def test_run_no_profile_overwrites_old_ok_state(cab, home):
    h = os.path.join(os.path.dirname(home), "noprofile")
    os.makedirs(h)
    with open(os.path.join(h, "state.json"), "w", encoding="utf-8") as f:
        json.dump({"ts": NOW.isoformat(), "ok": True}, f)
    write_config(h, make_cfg(cab))
    assert main(["--home", h, "run"]) == 2
    assert state(h)["ok"] is False
    assert "нет папки profile" in state(h)["error"]
    with open(os.path.join(h, "report.txt"), encoding="utf-8") as f:
        text = f.read()
    assert "ошибка сбора: нет папки profile" in text


# --- суммы бюджета, On Hold, старый журнал, граница €2 ------------------------

def test_budget_page_markup_reads_cents_down(cab, home):
    cab.add_ad(47, remaining_cents=489, budget_micro=488432)
    cfg = make_cfg(cab)
    with open_context(home, cfg) as page:
        goto(page, cfg, "/account/ad/47/budget")
        assert read_budget(page) == 488
        cab.ads[47]["budget_micro"] = 600000
        goto(page, cfg, "/account/ad/47/budget")
        assert read_budget(page) == 600
        cab.ads[47]["budget_micro"] = 650000
        goto(page, cfg, "/account/ad/47/budget")
        assert read_budget(page) == 650
        cab.ads[47]["budget_text"] = "4.123456"
        goto(page, cfg, "/account/ad/47/budget")
        with pytest.raises(CabinetError):
            read_budget(page)


def test_one_cent_tolerance_passes(cab, home):
    cab.add_ad(47, actions=11, remaining_cents=489, budget_micro=488000)
    cfg = make_cfg(cab, live=True)
    run_collect(home, cfg, NOW)
    decs = decide(home, cfg, NOW)
    assert [d["action"] for d in decs] == ["add"]
    res = run_apply(home, cfg, decs, live=True, now=NOW)
    assert res[0]["outcome"] == "done", res
    assert len(cab.posts) == 1


def test_two_cents_difference_aborted_no_post(cab, home):
    cab.add_ad(47, actions=11, remaining_cents=489, budget_micro=487000)
    cfg = make_cfg(cab, live=True)
    run_collect(home, cfg, NOW)
    decs = decide(home, cfg, NOW)
    res = run_apply(home, cfg, decs, live=True, now=NOW)
    assert res[0]["outcome"] == "aborted", res
    assert cab.posts == []
    assert journal.read(jpath(home)) == []


def test_below_cents_budget_page_199_adds(cab, home):
    cab.add_ad(47, actions=12, remaining_cents=199, budget_micro=199000)
    cfg = make_cfg(cab, live=True, add_only_below_cents=200)
    run_collect(home, cfg, NOW)
    decs = decide(home, cfg, NOW)
    assert [d["action"] for d in decs] == ["add"]
    res = run_apply(home, cfg, decs, live=True, now=NOW)
    assert res[0]["outcome"] == "done", res


def test_below_cents_budget_page_200_aborted_even_dry_run(cab, home):
    # таблица 199 (решение add), страница бюджета 200 (разница 1 цент терпима, порог — нет)
    cab.add_ad(47, actions=12, remaining_cents=199, budget_micro=200000)
    cfg = make_cfg(cab, live=True, add_only_below_cents=200)
    run_collect(home, cfg, NOW)
    decs = decide(home, cfg, NOW)
    assert [d["action"] for d in decs] == ["add"]
    res = run_apply(home, cfg, decs, live=True, now=NOW)
    assert res[0]["outcome"] == "aborted" and "не ниже €2" in res[0]["detail"], res
    res = run_apply(home, cfg | {"live": False}, decs, live=False, now=NOW)
    assert res[0]["outcome"] == "aborted", res
    assert cab.posts == []
    assert journal.read(jpath(home)) == []


def test_on_hold_never_added_or_stopped(cab, home):
    cab.add_ad(47, actions=11, remaining_cents=200, status="On Hold", active="0")
    cfg = make_cfg(cab, live=True)
    run_collect(home, cfg, NOW)
    assert decide(home, cfg, NOW) == []
    cab.add_ad(47, actions=10, remaining_cents=0, status="On Hold", active="0")
    run_collect(home, cfg, NOW)
    assert decide(home, cfg, NOW) == []
    assert cab.posts == []


def test_stop_then_status_on_hold_and_not_touched_again(cab, home):
    cab.add_ad(47, actions=10, remaining_cents=0)
    cfg = make_cfg(cab, live=True)
    run_collect(home, cfg, NOW)
    decs = decide(home, cfg, NOW)
    assert [d["action"] for d in decs] == ["stop"]
    res = run_apply(home, cfg, decs, live=True, now=NOW)
    assert res[0]["outcome"] == "done", res
    assert cab.ads[47]["status"] == "On Hold"
    assert cab.ads[47]["active"] == "0"
    run_collect(home, cfg, NOW2)
    assert decide(home, cfg, NOW2) == []
    assert len(cab.posts) == 1


def _write_journal_lines(home, lines):
    with open(jpath(home), "a", encoding="utf-8") as f:
        for line in lines:
            f.write(line + "\n")


def test_old_manual_record_today_blocks_add(cab, home):
    cab.add_ad(47, actions=11, remaining_cents=200)
    cfg = make_cfg(cab, live=True)
    _write_journal_lines(home, ['{"op_id": "old1", "ad_id": 47, "ts": "2026-12-22T08:00:00+02:00", "amount_cents": 600}'])
    run_collect(home, cfg, NOW)
    assert decide(home, cfg, NOW) == []


def test_old_manual_record_yesterday_does_not_block(cab, home):
    cab.add_ad(47, actions=11, remaining_cents=200)
    cfg = make_cfg(cab, live=True)
    _write_journal_lines(home, ['{"op_id": "old1", "ad_id": 47, "ts": "2026-12-21T08:00:00+02:00", "amount_cents": 600}'])
    run_collect(home, cfg, NOW)
    assert [d["action"] for d in decide(home, cfg, NOW)] == ["add"]


def test_unparsed_journal_line_blocks_add_not_stop(cab, home):
    cab.add_ad(47, actions=11, remaining_cents=200)
    cfg = make_cfg(cab, live=True)
    _write_journal_lines(home, ["это не json"])
    run_collect(home, cfg, NOW)
    assert decide(home, cfg, NOW) == []
    cab.add_ad(47, actions=10, remaining_cents=0)
    run_collect(home, cfg, NOW)
    assert [d["action"] for d in decide(home, cfg, NOW)] == ["stop"]
    # строка не переписана
    with open(jpath(home), encoding="utf-8") as f:
        assert f.read() == "это не json\n"
