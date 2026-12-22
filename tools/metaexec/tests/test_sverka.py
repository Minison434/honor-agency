"""Тесты сверки выгрузки с журналом. Файлы — во временной папке."""

import os
import shutil
import tempfile
import unittest
from datetime import date

from metaexec.errors import Refusal
from metaexec.sverka import format_report, load_activities, outside_journal

ACC = "act_1"
HEADER = ("event_time,event_type,translated_event_type,actor_name,object_type,"
          "object_id,object_name,extra_data\n")

INTENT_TS = "2026-12-21T10:00:00+00:00"
DONE_TS = "2026-12-21T10:00:02+00:00"


def jrec(event, action_id, **kw):
    base = {"event": event, "action_id": action_id, "account": ACC,
            "type": "rename", "object_id": "555", "ts": INTENT_TS}
    base.update(kw)
    return base


def act(event_type="campaign name", event_time="2026-12-21T10:00:30+0000",
        object_id="555", actor="Иван", name="Кампания", extra="SECRET"):
    return {"event_time": event_time, "event_type": event_type,
            "translated_event_type": "t", "actor_name": actor, "object_type": "campaign",
            "object_id": object_id, "object_name": name, "extra_data": extra}


def rename_done(ts_done=DONE_TS, **kw):
    return [jrec("intent", "a1", **kw), jrec("done", "a1", ts=ts_done, **kw)]


class SverkaTestBase(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)

    def write_csv(self, body, header=HEADER):
        path = os.path.join(self.dir, "act.csv")
        with open(path, "w", encoding="utf-8", newline="") as f:
            f.write(header + body)
        return path


class SverkaExplainedTest(SverkaTestBase):
    def test_rename_inside_window_explained(self):
        self.assertEqual(outside_journal([act()], rename_done(), ACC), [])

    def test_unexplained_row_kept(self):
        rows = [act(event_type="campaign run_status")]  # для rename — не тот тип
        out = outside_journal(rows, rename_done(), ACC)
        self.assertEqual(out, rows)

    def test_pause_explained_by_run_status(self):
        recs = [jrec("intent", "p1", type="pause"), jrec("done", "p1", type="pause")]
        self.assertEqual(outside_journal([act(event_type="campaign run_status")], recs, ACC), [])

    def test_budget_explained_by_budget(self):
        recs = [jrec("intent", "b1", type="budget"), jrec("done", "b1", type="budget")]
        self.assertEqual(outside_journal([act(event_type="adset budget")], recs, ACC), [])
        self.assertEqual(len(outside_journal([act(event_type="adset name")], recs, ACC)), 1)

    def test_create_explained_by_any_type(self):
        recs = [jrec("intent", "c1", type="create_campaign", object_id=None),
                jrec("done", "c1", type="create_campaign", object_id="777")]
        self.assertEqual(outside_journal([act(object_id="777", event_type="whatever")], recs, ACC), [])

    def test_rollback_rename_needs_name(self):
        recs = rename_done() + [jrec("rollback_intent", "a1", ts="2026-12-21T10:20:00+00:00"),
                                jrec("rollback_done", "a1", ts="2026-12-21T10:20:01+00:00")]
        self.assertEqual(outside_journal([act(event_time="2026-12-21T10:20:03+0000")], recs, ACC), [])
        bad = act(event_type="campaign run_status", event_time="2026-12-21T10:20:03+0000")
        self.assertEqual(outside_journal([bad], recs, ACC), [bad])

    def test_rollback_create_needs_name_or_run_status(self):
        recs = [jrec("intent", "c2", type="create_adset", object_id="888"),
                jrec("done", "c2", type="create_adset", object_id="888"),
                jrec("rollback_intent", "c2", type="create_adset", object_id="888",
                     ts="2026-12-21T11:00:00+00:00"),
                jrec("rollback_done", "c2", type="create_adset", object_id="888",
                     ts="2026-12-21T11:00:01+00:00")]
        ok = act(object_id="888", event_type="adset run_status", event_time="2026-12-21T11:00:02+0000")
        bad = act(object_id="888", event_type="adset budget", event_time="2026-12-21T11:00:02+0000")
        self.assertEqual(outside_journal([ok], recs, ACC), [])
        self.assertEqual(outside_journal([bad], recs, ACC), [bad])

    def test_no_done_window_is_intent_plus_10_min(self):
        recs = [jrec("intent", "n1")]
        inside = act(event_time="2026-12-21T10:09:00+0000")
        after = act(event_time="2026-12-21T10:11:00+0000")
        self.assertEqual(outside_journal([inside], recs, ACC), [])
        self.assertEqual(outside_journal([after], recs, ACC), [after])

    def test_before_intent_minus_60s_explained(self):
        early = act(event_time="2026-12-21T09:59:01+0000")
        self.assertEqual(outside_journal([early], rename_done(), ACC), [])
        too_early = act(event_time="2026-12-21T09:58:59+0000")
        self.assertEqual(outside_journal([too_early], rename_done(), ACC), [too_early])

    def test_done_plus_5_min_edge(self):
        edge = act(event_time="2026-12-21T10:05:02+0000")
        late = act(event_time="2026-12-21T10:07:03+0000")
        self.assertEqual(outside_journal([edge], rename_done(), ACC), [])
        self.assertEqual(outside_journal([late], rename_done(), ACC), [late])

    def test_colon_time_format_accepted(self):
        self.assertEqual(outside_journal([act(event_time="2026-12-21T10:00:30+00:00")],
                                         rename_done(), ACC), [])

    def test_wrong_object_unexplained(self):
        a = act(object_id="999")
        self.assertEqual(outside_journal([a], rename_done(), ACC), [a])

    def test_foreign_account_not_explained(self):
        recs = [dict(r, account="act_2") for r in rename_done()]
        a = act()
        self.assertEqual(outside_journal([a], recs, ACC), [a])

    def test_billing_skipped(self):
        a = act(event_type="ad_account_billing_charge", object_id="0")
        self.assertEqual(outside_journal([a], [], ACC), [])

    def test_broken_time_unexplained(self):
        a = act(event_time="не время")
        self.assertEqual(outside_journal([a], rename_done(), ACC), [a])

    def test_naive_time_unexplained(self):
        a = act(event_time="2026-12-21T10:00:30")
        self.assertEqual(outside_journal([a], rename_done(), ACC), [a])

    def test_since_drops_earlier_utc_date(self):
        early = act(event_time="2026-12-20T23:59:00+0000")
        late = act(event_time="2026-12-22T00:01:00+0000")
        out = outside_journal([early, late], [], ACC, since=date(2026, 12, 21))
        self.assertEqual(out, [late])

    def test_since_none_keeps_all(self):
        early = act(event_time="2026-12-20T23:59:00+0000")
        self.assertEqual(outside_journal([early], [], ACC), [early])

    def test_no_journal_all_outside(self):
        rows = [act(), act(event_time="2026-12-21T12:00:00+0000")]
        self.assertEqual(outside_journal(rows, [], ACC), rows)


class SverkaLoadTest(SverkaTestBase):
    def test_load_ok(self):
        path = self.write_csv("2026-12-21T10:00:30+0000,campaign name,t,Иван,campaign,555,К,x\n")
        rows = load_activities(path)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["actor_name"], "Иван")

    def test_missing_file_refused(self):
        with self.assertRaises(Refusal):
            load_activities(os.path.join(self.dir, "нет.csv"))

    def test_missing_required_column_refused(self):
        path = self.write_csv("", header="event_time,event_type,actor_name\n")
        with self.assertRaises(Refusal):
            load_activities(path)

    def test_bom_header_ok(self):
        path = os.path.join(self.dir, "bom.csv")
        with open(path, "w", encoding="utf-8-sig", newline="") as f:
            f.write(HEADER)
        self.assertEqual(load_activities(path), [])


class SverkaReportTest(unittest.TestCase):
    def test_empty_report(self):
        self.assertEqual(format_report([]), "изменений вне журнала нет")

    def test_report_hides_extra_data(self):
        text = format_report([act(extra="SECRET-EXTRA")])
        self.assertNotIn("SECRET-EXTRA", text)
        self.assertIn("Иван", text)
        self.assertIn("555", text)
        self.assertIn("Кампания", text)


if __name__ == "__main__":
    unittest.main()
