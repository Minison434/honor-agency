"""Отчёт: тексты и предупреждения без браузера."""
import os
from datetime import timedelta

from tgads.report import build_report, write_report
from tests.helpers import NOW, make_config, row, snap, ad_cfg

NAME = "Demo / 1 / v 1 / all"


def cfg(**over):
    return make_config(ads={"47": ad_cfg(NAME)}, **over)


def ok_state():
    return {"ts": NOW.isoformat(), "ok": True}


def test_no_actions_price_is_no_data():
    snaps = [snap([row(actions=10, remaining=0)], balance=10000)]
    text = build_report(snaps, [], cfg(), NOW, ok_state(), [], False)
    assert "средняя цена действия: нет данных" in text
    assert "новые действия: 0 (по 1 из 1)" in text


def test_empty_data_everything_no_data():
    text = build_report([], [], cfg(), NOW, None, [], False)
    assert "нет данных" in text
    assert "баланс счёта: нет данных" in text
    assert "расход: нет данных" in text
    assert "снимков нет" in text
    assert "€0.00" not in text


def test_state_error_and_low_balance_and_declined_warnings():
    snaps = [snap([row(actions=10, remaining=0, status="Declined")], balance=1000)]
    state = {"ts": NOW.isoformat(), "ok": False, "error": "вход слетел"}
    text = build_report(snaps, [], cfg(), NOW, state, [], False)
    assert "Предупреждения:" in text
    assert "- вход слетел" in text
    assert "баланс счёта ниже €30" in text
    assert "объявление 47: Declined" in text


def test_stale_data_warning():
    old = (NOW - timedelta(hours=30)).isoformat()
    snaps = [snap([row(actions=10, remaining=0)], balance=10000, ts=old)]
    text = build_report(snaps, [], cfg(), NOW, ok_state(), [], False)
    assert "данные старше 24 ч" in text


def test_missing_ad_and_stop_file_warnings():
    snaps = [snap([row(ad_id=99, name="X", actions=10, remaining=0)], balance=10000)]
    text = build_report(snaps, [], cfg(), NOW, ok_state(), [], True)
    assert "объявление 47 из конфига нет в таблице" in text
    assert "файл STOP" in text


def test_observe_rows_shown():
    snaps = [snap([row(ad_id=12, name="O", views=100, actions=3, remaining=50, status="Active")], balance=10000)]
    text = build_report(snaps, [], cfg(), NOW, ok_state(), [], False)
    assert "- 12: статус Active, показы 100, действия 3, остаток €0.50" in text


def test_write_report_two_files(tmp_path):
    home = str(tmp_path)
    paths = write_report(home, "тест\n", NOW)
    assert os.path.exists(os.path.join(home, "report.txt"))
    assert os.path.exists(os.path.join(home, "reports", "report-20261222.txt"))
    assert len(paths) == 2


def test_decision_line_words():
    from tgads.rules import evaluate
    snaps = [snap([row(actions=10, remaining=500)])]
    text = build_report(snaps, [], cfg(), NOW, ok_state(), [], False)
    assert "решение: ждать — " in text
    assert "решение: hold" not in text
    snaps = [snap([row(actions=11, remaining=200)])]
    decs = [{
        "ad_id": 47, "action": "add", "reason": "цена в норме, добавляем", "spent_cents": 400,
        "new_actions": 1, "price_cents": 400, "remaining_cents": 200, "status": "Active",
        "name": NAME, "amount_cents": 600, "deposited_cents": 600, "new_views": 0,
    }]
    text = build_report(snaps, [], cfg(), NOW, ok_state(), [], False, decisions=decs)
    assert "решение: добавить €6 — цена в норме, добавляем" in text
    decs[0].update(action="stop", reason="расход €6.00 без новых действий")
    text = build_report(snaps, [], cfg(), NOW, ok_state(), [], False, decisions=decs)
    assert "решение: остановить — " in text


def test_unparsed_journal_lines_listed_in_warnings():
    snaps = [snap([row(actions=11, remaining=200)], balance=10000)]
    text = build_report(snaps, [{"unparsed": 3}, {"unparsed": 7}], cfg(), NOW, ok_state(), [], False)
    assert "неразобранные строки 3, 7" in text
    assert "add запрещён" in text


def test_report_does_not_crash_on_foreign_records():
    snaps = [snap([row(actions=11, remaining=200)], balance=10000)]
    recs = [{"note": "ручная"}, {"op_id": ["x"], "phase": ["y"]}, {"ad_id": None, "ts": 5}]
    text = build_report(snaps, recs, cfg(), NOW, ok_state(), [], False)
    assert "неразобранные" not in text
