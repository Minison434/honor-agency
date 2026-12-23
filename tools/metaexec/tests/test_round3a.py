"""ТЗ round3a: сверки только читают (кроме паузы своей новой при двух ACTIVE), сроки меток,
тревоги с alert-close и alerts, отметка auto.alive для новой замены, замок журнала.
Каждый тест падает на 92ee223."""
import contextlib
import io
import json
from unittest import mock
import os
import unittest
from datetime import timedelta

from metaexec import autoqueue as AQ
from metaexec import cli
from metaexec import replace as R
from metaexec.errors import Refusal
from metaexec.journal import Journal
from tests.fakemeta import FakeFactory
from tests.fakepaperclip import FakePaperclip, approve_ok
from tests.test_autoqueue import AutoBase
from tests.test_executor import NOW
from tests.test_replace import Died, EventCrashJournal


class R3Base(AutoBase):
    def done_replace(self):
        obj, h = self.req_obj()
        self.put("r1.json", obj)
        from tests.fakepaperclip import good_comments, good_issue
        from metaexec import executor as E
        pc = FakePaperclip(issue=good_issue(description="metaexec: acme r1"),
                           comments=good_comments(h))
        self.assertEqual(self.run_aq(pc=pc), 0, self.lines)
        done = [r for r in self.journal.records() if r.get("event") == "replace_done"][-1]
        new = AQ._by_action(self.journal)["r1#1"]
        return E._ts_of(done), R._new_id(new)

    def marks(self):
        return [(r.get("request") or {}).get("mark") for r in self.journal.records()
                if r.get("action_id") == "r1#1" and r.get("event") == "replace_recheck"]

    def crash_after_pause_old(self):
        from metaexec import executor as E
        obj, h = self.req_obj()
        prop = obj["proposal"]
        jr = EventCrashJournal(self.data, "replace_old_paused")
        with self.assertRaises(Died):
            R.run(prop, h, self.cfg(), jr, FakeFactory(self.meta), True, NOW,
                  out=lambda x: None, approve=approve_ok, clock=self.ft.clock_for(NOW),
                  sleep=self.ft.sleep)
        rec = [r for r in self.journal.records() if r.get("event") == "replace_pause_old_intent"][-1]
        return E._ts_of(rec)

    def run_no_token(self, now):
        self.lines = []
        return AQ.run_once(self.cfg(), None, self.key, paperclip_opener=FakePaperclip(),
                           opener=self.opener, now=now, out=self.lines.append,
                           clock=self.ft.clock_for(now), sleep=self.ft.sleep, graph_factory=None)

    def both_active(self, new):
        self.meta.objs["2100"]["status"] = "ACTIVE"
        self.meta.objs[new]["status"] = "ACTIVE"

    def alerts_open(self, aid="r1#1"):
        return [r for r in self.journal.records()
                if r.get("action_id") == aid and r.get("event") in ("replace_alert_open", "replace_alert_close")]


class SverkaRuleTests(R3Base):
    """Пункт 1 и 2: после done писать в Meta только при двух ACTIVE и всех условиях; сроки меток."""

    def test_both_active_allowed_pauses_own_new_and_alerts(self):
        t0, new = self.done_replace()
        self.both_active(new)
        rc = self.run_aq(now=t0 + timedelta(minutes=5))
        self.assertEqual(rc, 2, self.lines)
        self.assertEqual(self.meta.objs[new]["status"], "PAUSED")
        self.assertEqual(self.meta.objs["2100"]["status"], "ACTIVE")
        self.assertIn("replace_alert_open", [r["event"] for r in self.journal.records()])

    def test_both_active_with_stop_only_alerts(self):
        t0, new = self.done_replace()
        self.both_active(new)
        open(os.path.join(self.data, "STOP"), "w").close()
        rc = self.run_aq(now=t0 + timedelta(minutes=5))
        self.assertEqual(rc, 2, self.lines)
        self.assertEqual(self.meta.objs[new]["status"], "ACTIVE")
        self.assertIn("replace_alert_open", [r["event"] for r in self.journal.records()])

    def test_both_active_protected_old_only_alerts(self):
        t0, new = self.done_replace()
        self.both_active(new)
        c = self.cfg()
        c["clients"]["acme"]["protected"] = [{"name": "x", "id": "2100"}]
        rc = self.run_aq(cfg=c, now=t0 + timedelta(minutes=5))
        self.assertEqual(rc, 2, self.lines)
        self.assertEqual(self.meta.objs[new]["status"], "ACTIVE")

    def test_both_active_watch_only_client_only_alerts(self):
        t0, new = self.done_replace()
        self.both_active(new)
        c = self.cfg()
        c["clients"]["acme"]["mode"] = "watch_only"
        rc = self.run_aq(cfg=c, now=t0 + timedelta(minutes=5))
        self.assertEqual(rc, 2, self.lines)
        self.assertEqual(self.meta.objs[new]["status"], "ACTIVE")

    def test_both_active_live_false_only_alerts(self):
        t0, new = self.done_replace()
        self.both_active(new)
        rc = self.run_aq(cfg=self.cfg(live=False), now=t0 + timedelta(minutes=5))
        self.assertEqual(rc, 2, self.lines)
        self.assertEqual(self.meta.objs[new]["status"], "ACTIVE")

    def test_budget_change_with_old_paused_only_alerts(self):
        t0, new = self.done_replace()
        self.meta.objs[new]["daily_budget"] = 999
        n = len(self.posts())
        rc = self.run_aq(now=t0 + timedelta(minutes=5))
        self.assertEqual(rc, 2, self.lines)
        self.assertEqual(self.meta.objs[new]["status"], "ACTIVE")
        self.assertEqual(len(self.posts()), n)

    def test_disapproved_ad_of_new_group_alerts_without_pause(self):
        t0, new = self.done_replace()
        for o, obj in self.meta.objs.items():
            if self.meta.kind[o] == "ad" and str(obj.get("adset_id")) == str(new):
                obj["effective_status"] = "DISAPPROVED"
        n = len(self.posts())
        rc = self.run_aq(now=t0 + timedelta(minutes=5))
        self.assertEqual(rc, 2, self.lines)
        self.assertEqual(self.meta.objs[new]["status"], "ACTIVE")
        self.assertEqual(len(self.posts()), n)
        self.assertIn("replace_alert_open", [r["event"] for r in self.journal.records()])

    def test_expired_mark_alerts_even_when_all_match_and_writes_nothing(self):
        t0, new = self.done_replace()
        n = len(self.posts())
        rc = self.run_aq(now=t0 + timedelta(minutes=31))  # метка 5m действует до 30 минут
        self.assertEqual(rc, 2, self.lines)
        self.assertEqual(len(self.posts()), n)
        self.assertEqual(self.marks(), ["5m"])
        self.assertIn("replace_alert_open", [r["event"] for r in self.journal.records()])
        self.assertEqual(self.meta.objs[new]["status"], "ACTIVE")

    def test_expired_mark_with_both_active_does_not_pause(self):
        t0, new = self.done_replace()
        self.both_active(new)
        n = len(self.posts())
        rc = self.run_aq(now=t0 + timedelta(minutes=40))
        self.assertEqual(rc, 2, self.lines)
        self.assertEqual(len(self.posts()), n)
        self.assertEqual(self.meta.objs[new]["status"], "ACTIVE")

    def test_last_due_mark_decides_validity(self):
        t0, new = self.done_replace()
        rc = self.run_aq(now=t0 + timedelta(hours=2))  # 5m и 1h наступили; 1h действует до 3 ч
        self.assertEqual(rc, 0, self.lines)
        self.assertEqual(self.marks(), ["5m", "1h"])
        self.assertNotIn("replace_alert_open", [r["event"] for r in self.journal.records()])


class AlertTests(R3Base):
    """Пункт 3, 4 и 6: тревоги держат код 2, открываются без Meta, закрываются человеком."""

    def test_open_alert_checked_before_keys_and_network(self):
        t0, new = self.done_replace()
        self.meta.objs[new]["daily_budget"] = 999
        self.run_aq(now=t0 + timedelta(minutes=5))  # тревога открыта
        self.lines = []
        rc = AQ.run_once(self.cfg(), None, None, out=self.lines.append, now=t0 + timedelta(minutes=6))
        self.assertEqual(rc, 2, self.lines)
        self.assertIn("ВЛАДЕЛЬЦУ: r1", self.lines)

    def test_open_alert_returns_2_on_every_run_and_no_new_posts(self):
        t0, new = self.done_replace()
        self.meta.objs[new]["daily_budget"] = 999
        self.run_aq(now=t0 + timedelta(minutes=5))
        n = len(self.posts())
        for k in (6, 30, 120):
            self.lines = []
            self.assertEqual(self.run_aq(now=t0 + timedelta(minutes=k)), 2, self.lines)
        self.assertEqual(len(self.posts()), n)

    def test_alert_file_is_recreated_when_missing(self):
        t0, new = self.done_replace()
        self.meta.objs[new]["daily_budget"] = 999
        self.run_aq(now=t0 + timedelta(minutes=5))
        path = os.path.join(self.res, "OWNER-ALERT-r1.md")
        os.remove(path)
        self.assertEqual(self.run_aq(now=t0 + timedelta(minutes=6)), 2, self.lines)
        self.assertTrue(os.path.exists(path))

    @mock.patch.object(AQ._Ctx, "guard_all", lambda self, results: None)  # сторож заглушен (см. guard_unread ниже)
    def test_failed_reads_during_replace_alarm_after_sixty_minutes(self):
        # замена в работе (начата за 6 ч): порог слепоты 60 минут от первого сбоя (п.10 части 2)
        t0 = self.crash_after_pause_old()
        for k in (1, 30):
            self.assertEqual(self.run_no_token(t0 + timedelta(minutes=k)), 4, self.lines)
            self.assertNotIn("replace_alert_open", [r["event"] for r in self.journal.records()])
        self.assertEqual(self.run_no_token(t0 + timedelta(minutes=62)), 2, self.lines)
        self.assertIn("replace_check_failed", [r["event"] for r in self.journal.records()])
        self.assertIn("replace_alert_open", [r["event"] for r in self.journal.records()])

    def test_first_run_without_token_guard_unread_alert(self):
        t0 = self.crash_after_pause_old()
        self.assertEqual(self.run_no_token(t0 + timedelta(minutes=1)), 4, self.lines)  # первый сбой: ожидание
        self.assertEqual(self.run_no_token(t0 + timedelta(minutes=30)), 4, self.lines)
        self.assertEqual(self.run_no_token(t0 + timedelta(minutes=62)), 2, self.lines)  # 60 мин при замене: тревога
        self.assertIn("ВЛАДЕЛЬЦУ: r1", self.lines)
        self.assertEqual([a["kind"] for a in AQ.list_alerts(self.journal, self.data)], ["guard_unread"])

    def test_two_hours_without_read_open_alert_without_meta(self):
        t0 = self.crash_after_pause_old()
        self.assertEqual(self.run_no_token(t0 + timedelta(hours=2, minutes=1)), 2, self.lines)
        self.assertIn("ВЛАДЕЛЬЦУ: r1", self.lines)

    def test_alert_close_without_open_refused(self):
        t0, new = self.done_replace()
        with self.assertRaises(Refusal):
            AQ.close_alert(self.journal, NOW, "r1#1", "проверил")

    def test_alert_close_needs_reason(self):
        t0 = self.crash_after_pause_old()
        self.run_no_token(t0 + timedelta(hours=2, minutes=1))
        with self.assertRaises(Refusal):
            AQ.close_alert(self.journal, NOW, "r1#1", "   ")

    def test_alerts_cli_lists_open_without_network(self):
        t0 = self.crash_after_pause_old()
        self.run_no_token(t0 + timedelta(hours=2, minutes=1))
        path = os.path.join(self.dir, "config.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(self.cfg(), f, ensure_ascii=False)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = cli.main(["--config", path, "alerts", "--json"])
        self.assertEqual(rc, 0)
        items = json.loads(buf.getvalue())
        self.assertEqual(items[0]["id"], "r1")
        self.assertEqual(items[0]["action_id"], "r1#1")
        self.assertIn("reason", items[0])
        self.assertIn("groups", items[0])


class QueueRuleTests(R3Base):
    """Пункт 5: новая замена с live — только при работающей очереди (auto_queue и свежий auto.alive)."""

    def new_prop(self):
        return self.req_obj()

    def test_new_live_replace_without_queue_block_refused_no_posts(self):
        obj, h = self.req_obj()
        c = self.cfg()
        del c["auto_queue"]
        with self.assertRaises(Refusal):
            R.run(obj["proposal"], h, c, self.journal, FakeFactory(self.meta), True, NOW,
                  out=lambda x: None, approve=approve_ok, clock=self.ft.clock_for(NOW),
                  sleep=self.ft.sleep)
        self.assertEqual(self.posts(), [])

    def test_stale_alive_refused_no_posts(self):
        obj, h = self.req_obj()
        R.write_alive(self.data, NOW - timedelta(minutes=31))
        with self.assertRaises(Refusal):
            R.run(obj["proposal"], h, self.cfg(), self.journal, FakeFactory(self.meta), True, NOW,
                  out=lambda x: None, approve=approve_ok, clock=self.ft.clock_for(NOW),
                  sleep=self.ft.sleep)
        self.assertEqual(self.posts(), [])

    def test_probe_flag_skips_queue_check(self):
        obj, h = self.req_obj()
        c = self.cfg()
        del c["auto_queue"]
        rc = R.run(obj["proposal"], h, c, self.journal, FakeFactory(self.meta), True, NOW,
                   out=lambda x: None, approve=approve_ok, clock=self.ft.clock_for(NOW),
                   sleep=self.ft.sleep, queue_check=False)
        self.assertEqual(rc, 0)
        self.assertIn("replace_done", [r["event"] for r in self.journal.records()])


class LockRuleTests(R3Base):
    """Пункт 6: все записи журнала под замком; занятый журнал откладывает действие."""

    def test_append_refused_when_other_instance_holds_lock(self):
        j1 = Journal(self.data)
        j2 = Journal(self.data)
        with j2.lock():
            with self.assertRaises(Refusal):
                j1.append({"type": "t", "event": "e", "action_id": "z"})

    def test_lock_is_reentrant_for_same_instance(self):
        j = Journal(self.data)
        before = len(j.records())
        with j.lock():
            with j.lock():
                j.append({"type": "t", "event": "e", "action_id": "z"})
        self.assertEqual(len(j.records()), before + 1)

    def test_busy_journal_defers_sverka_no_writes(self):
        t0, new = self.done_replace()
        self.meta.objs[new]["daily_budget"] = 999
        other = Journal(self.data)
        n = len(self.posts())
        with other.lock():
            rc = self.run_aq(now=t0 + timedelta(minutes=5))
        self.assertEqual(rc, 0, self.lines)
        self.assertEqual(self.marks(), [])
        self.assertEqual(len(self.posts()), n)
        self.assertNotIn("replace_alert_open", [r["event"] for r in self.journal.records()])


if __name__ == "__main__":
    unittest.main()
