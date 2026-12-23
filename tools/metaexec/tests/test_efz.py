"""Перепроверка после приёмки (E), короткие окна сверки (Z), откат мимо дневного лимита (I).

Тесты должны падать на 6904bd2 (охранные): проверяют новое поведение.
"""

import os
from datetime import timedelta

from metaexec.errors import Refusal
from metaexec.journal import CREATE_TYPES
from metaexec.sverka import format_report, outside_journal
from tests.test_executor import ACC, NOW, Base, budget, make_cfg, make_prop, rename
from tests.test_sverka import act, jrec


def _approve_then(action, result="teamlead"):
    """Приёмка: сначала action (правка объекта, STOP, защита, часы), потом пройдена."""
    def approve(*args):
        action()
        return result
    return approve


class EditDuringApprovalTests(Base):
    def setUp(self):
        super().setUp()
        self.cfg["clients"]["acme"].update(type="one_off", access_until="2026-12-22T13:00:00+00:00")

    def _clock_after_approve(self, new_now):
        state = {"t": NOW}

        def clock():
            return state["t"]

        def move():
            state["t"] = new_now
        return clock, move

    def test_e_edit_inside_approve_refused(self):
        # rename: объект меняют в приёмке -> откат отказывает, 0 POST, rollback_intent нет
        self.applied([rename()])
        posts = self.meta.posts
        approve = _approve_then(lambda: self.meta.objs["1001"].update(name="Camp Edited"))
        with self.assertRaises(Refusal):
            self.rollback("p1#1", approve=approve)
        self.assertEqual(self.meta.posts, posts)
        self.assertNotIn("rollback_intent", [r["event"] for r in self.events("p1#1")])

        # budget: то же самое для бюджета
        prop, h = make_prop([budget()], pid="p2")
        self.apply(prop, h)
        posts = self.meta.posts
        approve = _approve_then(lambda: self.meta.objs["1001"].update(daily_budget=777))
        with self.assertRaises(Refusal):
            self.rollback("p2#1", approve=approve)
        self.assertEqual(self.meta.posts, posts)
        self.assertNotIn("rollback_intent", [r["event"] for r in self.events("p2#1")])

    def test_e_expiry_during_approval_rollback(self):
        self.applied([rename()])
        clock, move = self._clock_after_approve(NOW + timedelta(hours=2))
        posts = self.meta.posts
        with self.assertRaisesRegex(Refusal, "доступ"):
            self.rollback("p1#1", approve=_approve_then(move), clock=clock)
        self.assertEqual(self.meta.posts, posts)
        self.assertNotIn("rollback_intent", [r["event"] for r in self.events("p1#1")])

    def test_e_expiry_during_approval_apply(self):
        prop, h = make_prop([rename()])
        clock, move = self._clock_after_approve(NOW + timedelta(hours=2))
        posts = self.meta.posts
        with self.assertRaisesRegex(Refusal, "доступ"):
            self.apply(prop, h, approve=_approve_then(move), clock=clock)
        self.assertEqual(self.meta.posts, posts)
        self.assertEqual(self.events("p1#1"), [])

    def test_e_stop_during_approval(self):
        self.applied([rename()])
        stop = os.path.join(self.data_dir, "STOP")
        posts = self.meta.posts
        with self.assertRaisesRegex(Refusal, "STOP"):
            self.rollback("p1#1", approve=_approve_then(lambda: open(stop, "w").close()))
        self.assertEqual(self.meta.posts, posts)
        self.assertNotIn("rollback_intent", [r["event"] for r in self.events("p1#1")])
        os.remove(stop)

        prop, h = make_prop([rename(oid="1002", frm="Demo Dir", to="Demo Dir 2")], pid="p2")
        self.cfg["clients"]["acme"]["protected"] = []
        with self.assertRaisesRegex(Refusal, "STOP"):
            self.apply(prop, h, approve=_approve_then(lambda: open(stop, "w").close()))
        self.assertEqual(self.meta.posts, posts)
        self.assertEqual(self.events("p2#1"), [])
        os.remove(stop)

    def test_e_protected_during_approval(self):
        self.applied([rename()])
        posts = self.meta.posts

        def protect():
            self.cfg["clients"]["acme"]["protected"].append({"name": "Camp A2", "id": "1001"})
        with self.assertRaisesRegex(Refusal, "защищён"):
            self.rollback("p1#1", approve=_approve_then(protect))
        self.assertEqual(self.meta.posts, posts)
        self.assertNotIn("rollback_intent", [r["event"] for r in self.events("p1#1")])

    def test_e_ts_from_clock(self):
        prop, h = make_prop([rename()])
        fixed = NOW + timedelta(seconds=7)
        self.apply(prop, h, clock=lambda: fixed)
        ts = {r["event"]: r["ts"] for r in self.events("p1#1")}
        self.assertEqual(ts["intent"], "2026-12-22T12:00:07+00:00")
        self.assertEqual(ts["done"], "2026-12-22T12:00:07+00:00")


class ZSverkaWindowTests(Base):
    def test_z_late_resolve_does_not_hide(self):
        recs = [jrec("intent", "a1", ts="2026-12-21T10:00:00+00:00"),
                jrec("done", "a1", ts="2026-12-22T10:00:00+00:00")]
        foreign = act(event_time="2026-12-21T11:00:00+0000", actor="Чужой")
        out = outside_journal([foreign], recs, ACC)
        self.assertEqual(out, [foreign])
        self.assertIn("Чужой", format_report(out))

    def test_z_target_always_reported(self):
        recs = [jrec("intent", "t1", type="targeting_age"),
                jrec("done", "t1", type="targeting_age")]
        target_row = act(event_type="adset targeting_age", actor="Иван")
        self.assertEqual(outside_journal([target_row], recs, ACC), [target_row])
        create = [jrec("intent", "c1", type="create_adset", object_id=None),
                  jrec("done", "c1", type="create_adset", object_id="555")]
        inside_create = act(event_type="adset target_spec", actor="Иван")
        out = outside_journal([inside_create], create, ACC)
        self.assertEqual(out, [inside_create])
        report = format_report(out)
        self.assertIn("Иван", report)
        self.assertIn("сверить человеку", report)

    def test_z_rollback_done_without_response(self):
        base = [jrec("intent", "a1", ts="2026-12-21T10:00:00+00:00"),
                jrec("done", "a1", ts="2026-12-21T10:00:02+00:00"),
                jrec("rollback_intent", "a1", ts="2026-12-21T10:00:00+00:00")]
        late = act(event_time="2026-12-21T10:20:03+0000")
        no_resp = base + [jrec("rollback_done", "a1", ts="2026-12-21T10:20:01+00:00",
                               response=None)]
        self.assertEqual(outside_journal([late], no_resp, ACC), [late])
        with_resp = base + [jrec("rollback_done", "a1", ts="2026-12-21T10:20:01+00:00",
                                 response={"success": True})]
        self.assertEqual(outside_journal([late], with_resp, ACC), [])


class IgnoreRollbackLimitTests(Base):
    def test_i_apply_still_sees_rollbacks(self):
        cfg = make_cfg(self.data_dir, daily_limit=2)
        self.applied([rename()])
        self.rollback("p1#1", cfg=cfg)
        self.assertEqual(self.journal.count_today(ACC, NOW), 2)
        prop, h = make_prop([rename(oid="1001", frm="Camp A", to="Camp B")], pid="p2")
        with self.assertRaisesRegex(Refusal, "дневной лимит"):
            self.apply(prop, h, cfg=cfg)
        self.assertEqual(self.events("p2#1"), [])
        self.assertEqual(self.journal.count_today(ACC, NOW, CREATE_TYPES), 0)
