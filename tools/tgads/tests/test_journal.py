import json
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from tgads import journal
from tgads.journal import JournalError
from tests.helpers import KYIV, NOW, add_done, op

UTC = ZoneInfo("UTC")


def test_append_and_read_roundtrip(tmp_path):
    p = tmp_path / "j.jsonl"
    journal.append(str(p), {"op_id": "a", "ad_id": 47, "phase": "intent", "note": "кириллица ок"})
    journal.append(str(p), {"op_id": "a", "ad_id": 47, "phase": "done"})
    recs = journal.read(str(p))
    assert [r["phase"] for r in recs] == ["intent", "done"]
    assert recs[0]["note"] == "кириллица ок"
    lines = p.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2
    assert all(json.loads(x) for x in lines)


def test_read_missing_file(tmp_path):
    assert journal.read(str(tmp_path / "none.jsonl")) == []


def test_read_corrupt_line_becomes_unparsed(tmp_path):
    p = tmp_path / "j.jsonl"
    p.write_text('{"op_id": "a", "phase": "intent"}\n{"op_id": "b", "pha\n', encoding="utf-8")
    recs = journal.read(str(p))
    assert recs[1] == {"unparsed": 2}
    assert recs[0]["op_id"] == "a"
    assert p.read_text(encoding="utf-8").endswith('{"op_id": "b", "pha\n')


def test_read_non_object_becomes_unparsed(tmp_path):
    p = tmp_path / "j.jsonl"
    p.write_text("[1,2]\n", encoding="utf-8")
    assert journal.read(str(p)) == [{"unparsed": 1}]


def test_unresolved_intent_only():
    recs = [op("x", 47, "intent", "2026-12-22T09:00:00+02:00")]
    un = journal.unresolved(recs)
    assert [r["op_id"] for r in un] == ["x"]


def test_unresolved_intent_and_unknown():
    recs = [op("x", 47, "intent", "2026-12-22T09:00:00+02:00"),
            op("x", 47, "unknown", "2026-12-22T09:00:05+02:00")]
    assert [r["phase"] for r in journal.unresolved(recs)] == ["intent"]


def test_unresolved_closed_by_done_or_resolved():
    ts = "2026-12-22T09:00:00+02:00"
    assert journal.unresolved(add_done("x", 47, ts)) == []
    recs = [op("y", 47, "intent", ts), op("y", 47, "resolved", ts, happened=False)]
    assert journal.unresolved(recs) == []


def test_added_cents_done_counts_once():
    recs = add_done("x", 47, "2026-12-20T09:00:00+02:00")
    recs.append(op("x", 47, "done", "2026-12-20T09:00:01+02:00"))  # повтор не удваивает
    assert journal.added_cents(recs, 47) == 600


def test_added_cents_resolved_true_counts():
    recs = [op("x", 47, "intent", "2026-12-20T09:00:00+02:00"),
            op("x", 47, "resolved", "2026-12-20T09:05:00+02:00", happened=True)]
    assert journal.added_cents(recs, 47) == 600


def test_added_cents_resolved_false_not_counted():
    recs = [op("x", 47, "intent", "2026-12-20T09:00:00+02:00"),
            op("x", 47, "resolved", "2026-12-20T09:05:00+02:00", happened=False)]
    assert journal.added_cents(recs, 47) == 0


def test_added_cents_unknown_counts_conservatively():
    recs = [op("x", 47, "intent", "2026-12-20T09:00:00+02:00"),
            op("x", 47, "unknown", "2026-12-20T09:00:05+02:00")]
    assert journal.added_cents(recs, 47) == 600


def test_added_cents_dry_run_not_counted():
    recs = [op("x", 47, "dry_run", "2026-12-20T09:00:00+02:00")]
    assert journal.added_cents(recs, 47) == 0


def test_added_cents_ignores_stop_and_other_ads():
    recs = [op("s", 47, "intent", "2026-12-20T09:00:00+02:00", action="stop", amount=0),
            op("s", 47, "done", "2026-12-20T09:00:01+02:00", action="stop", amount=0)]
    recs += add_done("z", 39, "2026-12-20T09:00:00+02:00")
    assert journal.added_cents(recs, 47) == 0
    assert journal.added_cents(recs, 39) == 600


def test_added_cents_sums_several_ops():
    recs = add_done("a", 47, "2026-12-19T09:00:00+02:00") + add_done("b", 47, "2026-12-20T09:00:00+02:00")
    assert journal.added_cents(recs, 47) == 1200


def test_added_today_same_day_kyiv():
    recs = add_done("a", 47, "2026-12-22T09:00:00+02:00")
    assert journal.added_today(recs, 47, NOW, "Europe/Kyiv") is True


def test_added_today_previous_day_allowed():
    recs = add_done("a", 47, "2026-12-21T09:00:00+02:00")
    assert journal.added_today(recs, 47, NOW, "Europe/Kyiv") is False


def test_added_today_utc_vs_kyiv_midnight():
    # 2026-12-21 23:30 UTC = 2026-12-22 01:30 по Киеву -> сегодня по Киеву
    recs = add_done("a", 47, "2026-12-21T23:30:00+00:00")
    assert journal.added_today(recs, 47, NOW, "Europe/Kyiv") is True
    # в UTC это уже другие сутки относительно now, но правило — календарная дата в tz
    assert journal.added_today(recs, 47, NOW, UTC) is False


def test_added_today_before_kyiv_midnight():
    # 2026-12-21 21:30 UTC = 2026-12-21 23:30 по Киеву -> вчера по Киеву
    recs = add_done("a", 47, "2026-12-21T21:30:00+00:00")
    assert journal.added_today(recs, 47, NOW, "Europe/Kyiv") is False


def test_added_today_resolved_false_ignored():
    recs = [op("a", 47, "intent", "2026-12-22T09:00:00+02:00"),
            op("a", 47, "resolved", "2026-12-22T09:01:00+02:00", happened=False)]
    assert journal.added_today(recs, 47, NOW, "Europe/Kyiv") is False


def test_added_today_unknown_counts():
    recs = [op("a", 47, "intent", "2026-12-22T09:00:00+02:00"),
            op("a", 47, "unknown", "2026-12-22T09:00:01+02:00")]
    assert journal.added_today(recs, 47, NOW, "Europe/Kyiv") is True


def test_added_today_other_ad_ignored():
    recs = add_done("a", 39, "2026-12-22T09:00:00+02:00")
    assert journal.added_today(recs, 47, NOW, "Europe/Kyiv") is False


def test_naive_timestamp_rejected():
    recs = add_done("a", 47, "2026-12-22T09:00:00")
    with pytest.raises(JournalError):
        journal.added_cents(recs, 47)


# --- чужие записи (старый ручной формат) ------------------------------------

def _old(ad_id=47, ts=None, date=None, **extra):
    rec = {"op_id": f"old-{ad_id}-{ts or date}", "ad_id": ad_id, "amount_cents": 600, "note": "ручная"}
    if ts is not None:
        rec["ts"] = ts
    if date is not None:
        rec["date"] = date
    rec.update(extra)
    return rec


def _blocked(records, ad_id=47, now=NOW):
    return journal.add_blocked_by_foreign(records, ad_id, now, "Europe/Kyiv")


def test_foreign_today_kyiv_with_tz_blocks():
    assert _blocked([_old(ts="2026-12-22T09:00:00+02:00")])


def test_foreign_yesterday_does_not_block():
    assert not _blocked([_old(ts="2026-12-21T09:00:00+02:00")])


def test_foreign_other_ad_does_not_block():
    assert not _blocked([_old(ad_id=39, ts="2026-12-22T09:00:00+02:00")])


def test_foreign_other_ad_as_digit_string_does_not_block():
    assert not _blocked([_old(ad_id="39", ts="2026-12-22T09:00:00+02:00")])


def test_foreign_same_ad_as_digit_string_blocks():
    assert _blocked([_old(ad_id="47", ts="2026-12-22T09:00:00+02:00")])


def test_foreign_without_date_blocks():
    assert _blocked([{"op_id": "x", "ad_id": 47, "amount_cents": 600}])


def test_foreign_unparseable_date_blocks():
    assert _blocked([_old(date="не дата")])
    assert _blocked([_old(date=20261222)])


def test_foreign_kyiv_midnight_utc_date_differs_still_blocks():
    # 23:30 UTC 21 декабря = 01:30 по Киеву 22 декабря: сегодня по Киеву
    assert _blocked([_old(ts="2026-12-21T23:30:00+00:00")])


def test_foreign_kyiv_next_day_utc_date_same_does_not_block():
    # 22:30 UTC 22 декабря = 00:30 по Киеву 23 декабря: завтра по Киеву, не сегодня
    assert not _blocked([_old(ts="2026-12-22T22:30:00+00:00")])


def test_foreign_naive_date_one_day_diff_blocks_two_days_not():
    assert _blocked([_old(date="2026-12-21")])
    assert _blocked([_old(date="2026-12-23")])
    assert not _blocked([_old(date="2026-12-20")])
    assert not _blocked([_old(ts="2026-12-20T10:00:00")])


def test_unparsed_line_blocks_add_for_every_ad():
    recs = [{"unparsed": 3}]
    assert _blocked(recs, ad_id=47)
    assert _blocked(recs, ad_id=39)
    assert journal.unparsed_lines(recs) == [3]


def test_new_format_not_treated_as_foreign():
    recs = [{"op_id": "n1", "phase": "intent", "ad_id": 47, "action": "add", "amount_cents": 600,
             "ts": "2026-12-22T09:00:00+02:00"}]
    assert not _blocked(recs)
    assert journal.added_today(recs, 47, NOW, "Europe/Kyiv")


def test_foreign_record_with_intent_op_id_is_new_format():
    # запись с тем же op_id, что у intent — уже новый формат, а не чужая
    recs = [
        {"op_id": "n1", "phase": "intent", "ad_id": 47, "action": "add", "amount_cents": 600,
         "ts": "2025-01-01T09:00:00+02:00"},
        {"op_id": "n1", "phase": "done", "ad_id": 47, "amount_cents": 600},
    ]
    assert not _blocked(recs)


def test_readers_do_not_crash_on_foreign_records():
    weird = [
        {"unparsed": 2},
        {"ad_id": None, "amount_cents": "600"},
        {"op_id": ["список"], "phase": {"x": 1}},
        {"op_id": "a", "ts": 5, "amount_cents": "много", "phase": ["x"]},
        {"note": "без ничего"},
    ]
    assert journal.unresolved(weird) == []
    assert journal.add_ops(weird, 47) == []
    assert journal.added_cents(weird, 47) == 0
    assert journal.added_today(weird, 47, NOW, "Europe/Kyiv") is False
    assert journal.unparsed_lines(weird) == [2]
    assert _blocked(weird)


def test_append_adds_newline_after_manual_line_without_eol(tmp_path):
    p = tmp_path / "j.jsonl"
    p.write_bytes('{"op_id": "manual", "note": "ручная"}'.encode("utf-8"))
    journal.append(str(p), {"op_id": "new", "ad_id": 47, "phase": "intent"})
    recs = journal.read(str(p))
    assert recs == [
        {"op_id": "manual", "note": "ручная"},
        {"op_id": "new", "ad_id": 47, "phase": "intent"},
    ]
    assert p.read_bytes().endswith(b"\n")


def test_append_no_extra_newline_when_file_ends_with_eol(tmp_path):
    p = tmp_path / "j.jsonl"
    p.write_bytes(b'{"op_id": "manual"}\n')
    journal.append(str(p), {"op_id": "new", "phase": "intent"})
    assert p.read_text(encoding="utf-8").splitlines() == [
        '{"op_id": "manual"}',
        '{"op_id": "new", "phase": "intent"}',
    ]
