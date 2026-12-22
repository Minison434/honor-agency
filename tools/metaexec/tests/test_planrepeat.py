"""Повтор сверяет план с приёмкой: отметка в intent первого создания, хэш item по action_id.

Сети нет: поддельный Graph (FakeMeta), поддельный Paperclip (Accepted).
"""

import shutil
import tempfile
import unittest
from unittest import mock

from metaexec.approval import Accepted
from metaexec.errors import Refusal
from metaexec.executor import _check_repeat_plan, _Run
from metaexec.journal import Journal
from tests.fakemeta import FakeMeta, plan_hash_for
from tests.test_executor import NOW, Base, create_adset, make_prop


def two_creates():
    return [create_adset("Set A", cid="1004"), create_adset("Set B", cid="1004")]


class RepeatPlanTests(Base):
    def first_run_second_fails(self, prop, h, digest):
        """Первое создание прошло; второе упало до записи intent (как refusal до POST)."""
        acc = Accepted("paperclip:HON-42:c1")
        acc.plan = digest
        orig = _Run.execute
        seen = []

        def flaky(run_self, base, act, snaps, intent, before=None):
            seen.append(base["action_id"])
            if len(seen) == 2:
                raise Refusal("упало до записи")
            return orig(run_self, base, act, snaps, intent, before=before)

        with mock.patch.object(_Run, "execute", flaky):
            with self.assertRaisesRegex(Refusal, "упало до записи"):
                self.apply(prop, h, approve=lambda p, s, n: acc, plan_hash=digest)
        return acc

    def test_mark_written_in_first_create_intent_only(self):
        prop, h = make_prop(two_creates())
        digest = plan_hash_for(prop, h, self.cfg, self.journal, self.factory, NOW)
        self.first_run_second_fails(prop, h, digest)
        marked = [r for r in self.journal.records() if "plan_check" in r]
        self.assertEqual(len(marked), 1)
        self.assertEqual(marked[0]["event"], "intent")
        self.assertEqual(marked[0]["action_id"], "p1#1")
        self.assertEqual(marked[0]["plan_check"]["plan"], digest)
        self.assertEqual(sorted(marked[0]["plan_check"]["items"]), ["p1#1", "p1#2"])

    def test_etalon_changed_before_repeat_refused_without_post(self):
        prop, h = make_prop(two_creates())
        digest = plan_hash_for(prop, h, self.cfg, self.journal, self.factory, NOW)
        self.first_run_second_fails(prop, h, digest)
        self.meta.objs["500"]["daily_budget"] = "400"  # эталон второго поменяли после приёмки
        fresh = plan_hash_for(prop, h, self.cfg, self.journal, self.factory, NOW)
        self.assertNotEqual(digest, fresh)
        acc = Accepted("paperclip:HON-42:c1")
        acc.plan = digest
        posts, recs = self.meta.posts, len(self.journal.records())
        with self.assertRaisesRegex(Refusal, "план изменился после приёмки"):
            self.apply(prop, h, approve=lambda p, s, n: acc, plan_hash=fresh)
        self.assertEqual(self.meta.posts, posts)
        self.assertEqual(len(self.journal.records()), recs)
        self.assertEqual(self.names("Set B"), [])

    def test_repeat_unchanged_completes_second_create(self):
        prop, h = make_prop(two_creates())
        digest = plan_hash_for(prop, h, self.cfg, self.journal, self.factory, NOW)
        self.first_run_second_fails(prop, h, digest)
        acc = Accepted("paperclip:HON-42:c1")
        acc.plan = digest  # та же строка приёмки; common-план сверяется с записанным
        self.assertEqual(self.apply(prop, h, approve=lambda p, s, n: acc), 1)
        self.assertEqual(self.events("p1#2")[-1]["event"], "done")
        self.assertEqual(len(self.names("Set B")), 1)

    def test_repeat_with_other_accepted_plan_refused(self):
        prop, h = make_prop(two_creates())
        digest = plan_hash_for(prop, h, self.cfg, self.journal, self.factory, NOW)
        self.first_run_second_fails(prop, h, digest)
        acc = Accepted("paperclip:HON-42:c1")
        acc.plan = "ab" * 32
        posts = self.meta.posts
        with self.assertRaisesRegex(Refusal, "план изменился после приёмки"):
            self.apply(prop, h, approve=lambda p, s, n: acc)
        self.assertEqual(self.meta.posts, posts)

    def test_repeat_without_mark_refused(self):
        recs = [{"hash": "h", "event": "done", "action_id": "p1#1"}]
        with self.assertRaisesRegex(Refusal, "нет отметки приёмки плана"):
            _check_repeat_plan(recs, "h", "p1", "aa", {"p1#2": "x"})

    def test_repeat_item_hash_mismatch_names_action(self):
        recs = [{"hash": "h", "event": "intent", "action_id": "p1#1",
                 "plan_check": {"plan": "aa", "items": {"p1#2": "x"}}}]
        with self.assertRaisesRegex(Refusal, "действие p1#2 не совпало"):
            _check_repeat_plan(recs, "h", "p1", "aa", {"p1#2": "y"})
        _check_repeat_plan(recs, "h", "p1", "aa", {"p1#2": "x"})  # совпало: без отказа


class ResumeAlarmTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.journal = Journal(self.dir + "/data")
        self.journal.init()
        self.lines = []
        self.meta = FakeMeta("act_1")

    def run_for(self):
        act = create_adset("Set X")
        prop, ph = make_prop([act])
        run = _Run(prop, ph, self.journal, self.meta, NOW, self.lines.append, True)
        return act, run, run.base("p1#1", "create_adset")

    def test_foreign_account_active_group_loud_alarm_no_pause(self):
        act, run, base = self.run_for()
        self.meta.add("adset", "7201", "Set X" + run.mark(base), account="act_9",
                      status="ACTIVE")
        with self.assertRaisesRegex(Refusal, "неизвестно"):
            run.resume(base, act, "7201", {"path": "x", "params": {}}, None)
        self.assertIn("ПРОВЕРЬ РУКАМИ: группа 7201 может быть включена (действие p1#1)",
                      self.lines)
        self.assertEqual(self.meta.objs["7201"]["status"], "ACTIVE")
        self.assertFalse([c for c in self.meta.calls if c[0] == "POST"])
        self.assertEqual(self.journal.records()[-1]["event"], "unknown")

    def test_foreign_account_paused_no_alarm(self):
        act, run, base = self.run_for()
        self.meta.add("adset", "7202", "Set X" + run.mark(base), account="act_9",
                      status="PAUSED")
        with self.assertRaisesRegex(Refusal, "неизвестно"):
            run.resume(base, act, "7202", {"path": "x", "params": {}}, None)
        self.assertFalse([x for x in self.lines if "ПРОВЕРЬ" in x])


if __name__ == "__main__":
    unittest.main()
