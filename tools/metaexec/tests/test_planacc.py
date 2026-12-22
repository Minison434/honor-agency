"""Приёмка покрывает план: строка «принято sha256:<файл> plan:<план>» для создания и копирования.

Сети нет: поддельный Paperclip и поддельный Graph. Простые действия — формат не меняется.
"""

import unittest

from metaexec.approval import Accepted
from metaexec.errors import Refusal
from metaexec.executor import _Run
from metaexec.graph import GraphError
from tests.fakemeta import FakeMeta, plan_hash_for
from tests.fakepaperclip import accept_comment
from tests.test_approval import SHA, _Base, base_prop
from tests.test_executor import ACC, NOW, Base, copy_adset, create_adset, make_prop

PLAN = "cd" * 32


def create_prop():
    return make_prop([create_adset()])[0]


class PlanLineApprovalTests(_Base):
    def test_create_line_without_plan_denied(self):
        self.assertDenied("без plan-hash", prop=create_prop())

    def test_copy_line_without_plan_denied(self):
        prop = make_prop([copy_adset()])[0]
        self.assertDenied("без plan-hash", prop=prop)

    def test_create_line_with_plan_accepted_and_plan_returned(self):
        c = accept_comment(SHA, body="принято sha256:{} plan:{}".format(SHA, PLAN))
        who = self.check_with(comments=[c], prop=create_prop())
        self.assertTrue(who.startswith("paperclip:HON-42:"))
        self.assertEqual(who.plan, PLAN)
        self.assertIsInstance(who, Accepted)

    def test_create_line_bad_plan_format_denied(self):
        for plan in ("XYZ", PLAN.upper(), PLAN[:-1]):
            with self.subTest(plan=plan):
                c = accept_comment(SHA, body="принято sha256:{} plan:{}".format(SHA, plan))
                self.assertDenied("нет комментария", comments=[c], prop=create_prop())

    def test_simple_line_with_plan_denied(self):
        c = accept_comment(SHA, body="принято sha256:{} plan:{}".format(SHA, PLAN))
        self.assertDenied("нет комментария", comments=[c], prop=base_prop())

    def test_simple_line_unchanged_plan_none(self):
        who = self.check_with()
        self.assertIsNone(who.plan)
        self.assertEqual(who, "paperclip:HON-42:" + who.split(":")[-1])


class PlanAcceptedExecutionTests(Base):
    def test_dry_run_prints_ready_accept_line(self):
        prop, h = make_prop([create_adset()])
        self.apply(prop, h, live=False)
        plan = [x[len("план sha256: "):] for x in self.lines if x.startswith("план sha256: ")]
        self.assertEqual(len(plan), 1)
        self.assertIn("принято sha256:{} plan:{}".format(h, plan[0]), self.lines)

    def test_plan_changed_after_acceptance_refused_before_post(self):
        prop, h = make_prop([create_adset()])
        old = plan_hash_for(prop, h, self.cfg, self.journal, self.factory, NOW)
        acc = Accepted("paperclip:HON-42:c1")
        acc.plan = old
        self.meta.objs["500"]["daily_budget"] = "400"  # эталон поменяли после «принято»
        new = plan_hash_for(prop, h, self.cfg, self.journal, self.factory, NOW)
        self.assertNotEqual(old, new)
        with self.assertRaisesRegex(Refusal, "план изменился после приёмки"):
            self.apply(prop, h, approve=lambda p, s, n: acc, plan_hash=new)
        self.assertEqual(self.meta.posts, 0)
        self.assertEqual(self.journal.records(), [])

    def test_plan_matching_acceptance_runs(self):
        prop, h = make_prop([create_adset()])
        digest = plan_hash_for(prop, h, self.cfg, self.journal, self.factory, NOW)
        acc = Accepted("paperclip:HON-42:c1")
        acc.plan = digest
        self.assertEqual(self.apply(prop, h, approve=lambda p, s, n: acc, plan_hash=digest), 1)

    def test_plan_mismatch_refused_even_with_matching_cli_plan_hash(self):
        # Дыра: приёмка по старому плану, runner делает свежий dry-run и
        # передаёт его же в --plan-hash. Должно быть отказом, не проведением.
        prop, h = make_prop([create_adset()])
        acc = Accepted("paperclip:HON-42:c1")
        acc.plan = "ef" * 32
        digest = plan_hash_for(prop, h, self.cfg, self.journal, self.factory, NOW)
        self.assertNotEqual(acc.plan, digest)
        with self.assertRaisesRegex(Refusal, "план изменился после приёмки"):
            self.apply(prop, h, approve=lambda p, s, n: acc, plan_hash=digest)
        self.assertEqual(self.meta.posts, 0)

    def test_repeat_after_partial_copy_not_broken_by_accepted_plan(self):
        # Повтор: созданная копия уже изменила план; строку первого прогона не сверяем,
        # работает --plan-hash, как раньше.
        prop, h = make_prop([copy_adset()])
        self.meta.arm(definitive=True, applied=False, skip=1)
        with self.assertRaises(Refusal):
            self.apply(prop, h)
        acc = Accepted("paperclip:HON-42:c1")
        acc.plan = "00" * 32
        self.assertEqual(self.apply(prop, h, approve=lambda p, s, n: acc), 1)
        self.assertEqual(self.journal.records()[-1]["event"], "done")


class StickyActiveMeta(FakeMeta):
    """POST status=PAUSED «проходит», но объект остаётся ACTIVE."""

    def post(self, path, params=None):
        if path in self.objs and (params or {}).get("status") == "PAUSED":
            self.posts += 1
            self.calls.append(("POST", path, dict(params)))
            return {"success": True}
        return super().post(path, params)


class PauseFirstTests(unittest.TestCase):
    def setUp(self):
        import tempfile
        import shutil
        from metaexec.journal import Journal
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.journal = Journal(self.dir + "/data")
        self.journal.init()
        self.lines = []

    def run_for(self, act, meta, no_pause=(), live=True):
        prop, ph = make_prop([act])
        run = _Run(prop, ph, self.journal, meta, NOW, self.lines.append, live,
                   no_pause=no_pause)
        base = run.base("p1#1", act["type"])
        return run, base

    def test_foreign_name_active_at_resume_not_paused(self):
        from tests.test_executor import create_campaign
        meta = FakeMeta("act_1")
        act = create_campaign()
        run, base = self.run_for(act, meta)
        meta.add("campaign", "7101", "Чужая кампания", status="ACTIVE")
        with self.assertRaisesRegex(Refusal, "ПРОВЕРЬ РУКАМИ: кампания 7101"):
            run.resume(base, act, "7101", {"path": "x", "params": {}}, None)
        self.assertEqual(meta.objs["7101"]["status"], "ACTIVE")
        self.assertFalse([c for c in meta.calls if c[0] == "POST"])

    def test_name_without_mark_active_not_paused(self):
        from tests.test_executor import create_campaign
        meta = FakeMeta("act_1")
        act = create_campaign()
        run, base = self.run_for(act, meta)
        meta.add("campaign", "7102", "Camp X", status="ACTIVE")  # без метки
        with self.assertRaisesRegex(Refusal, "ПРОВЕРЬ РУКАМИ"):
            run.resume(base, act, "7102", {"path": "x", "params": {}}, None)
        self.assertEqual(meta.objs["7102"]["status"], "ACTIVE")
        self.assertFalse([c for c in meta.calls if c[0] == "POST"])

    def test_own_mark_wrong_name_active_paused_then_unknown(self):
        from tests.test_executor import create_campaign
        meta = FakeMeta("act_1")
        act = create_campaign()
        run, base = self.run_for(act, meta)
        meta.add("campaign", "7103", "Other" + run.mark(base), status="ACTIVE")
        with self.assertRaisesRegex(Refusal, "неизвестно"):
            run.resume(base, act, "7103", {"path": "x", "params": {}}, None)
        self.assertEqual(meta.objs["7103"]["status"], "PAUSED")
        self.assertEqual(self.journal.records()[-1]["event"], "unknown")

    def test_get_fails_and_pause_unverified_alarms(self):
        from tests.test_executor import create_campaign
        from tests.test_fix_deadlock import NoGet
        meta = NoGet("act_1")
        act = create_campaign()
        run, base = self.run_for(act, meta)
        meta.add("campaign", "7104", "Camp X" + run.mark(base), status="ACTIVE")
        # чтение падает всегда: пауза есть (POST), проверка чтением не проходит -> громко
        with self.assertRaisesRegex(Refusal, "ПРОВЕРЬ РУКАМИ: кампания 7104"):
            run.resume(base, act, "7104", {"path": "x", "params": {}}, None)
        self.assertEqual(self.journal.records(), [])

    def test_pause_post_ok_but_still_active_alarms(self):
        from tests.test_executor import create_campaign
        meta = StickyActiveMeta("act_1")
        act = create_campaign()
        run, base = self.run_for(act, meta)
        meta.add("campaign", "7105", "Camp X" + run.mark(base), status="ACTIVE")
        with self.assertRaisesRegex(Refusal, "ПРОВЕРЬ РУКАМИ: кампания 7105"):
            run.resume(base, act, "7105", {"path": "x", "params": {}}, None)
        self.assertEqual(meta.objs["7105"]["status"], "ACTIVE")
        self.assertEqual(self.journal.records(), [])

    def test_protected_or_etalon_never_paused(self):
        from tests.test_executor import create_campaign
        meta = FakeMeta("act_1")
        act = create_campaign()
        run, base = self.run_for(act, meta, no_pause={"7106"})
        meta.add("campaign", "7106", "Camp X" + run.mark(base), status="ACTIVE")
        with self.assertRaisesRegex(Refusal, "ПРОВЕРЬ РУКАМИ: кампания 7106"):
            run.resume(base, act, "7106", {"path": "x", "params": {}}, None)
        self.assertEqual(meta.objs["7106"]["status"], "ACTIVE")
        self.assertFalse([c for c in meta.calls if c[0] == "POST"])

    def test_reconcile_by_label_pauses_each_active_then_unknown(self):
        from tests.test_executor import create_campaign
        meta = FakeMeta("act_1")
        act = create_campaign()
        run, base = self.run_for(act, meta)
        mk = run.mark(base)
        meta.add("campaign", "7107", "Camp X" + mk, status="ACTIVE")
        meta.add("campaign", "7108", "Camp X" + mk, status="PAUSED")
        meta.add("campaign", "7109", "Camp X" + mk, status="ACTIVE")
        with self.assertRaisesRegex(Refusal, "неизвестно"):
            run.reconcile_create(base, act, {"ts": NOW.isoformat()})
        self.assertEqual(meta.objs["7107"]["status"], "PAUSED")
        self.assertEqual(meta.objs["7109"]["status"], "PAUSED")
        self.assertEqual(meta.objs["7108"]["status"], "PAUSED")
        self.assertEqual(len([c for c in meta.calls if c[0] == "POST"]), 2)

    def test_dry_run_reconcile_never_posts(self):
        from tests.test_executor import create_campaign
        meta = FakeMeta("act_1")
        act = create_campaign()
        run, base = self.run_for(act, meta, live=False)
        meta.add("campaign", "7111", "Camp X" + run.mark(base), status="ACTIVE")
        with self.assertRaisesRegex(Refusal, "неизвестно"):
            run.reconcile_create(base, act, {"ts": NOW.isoformat()})
        self.assertEqual(meta.objs["7111"]["status"], "ACTIVE")
        self.assertFalse([c for c in meta.calls if c[0] == "POST"])
        self.assertFalse([x for x in self.lines if "ПРОВЕРЬ" in x])

    def test_reconcile_single_active_paused_then_unknown(self):
        from tests.test_executor import create_campaign
        meta = FakeMeta("act_1")
        act = create_campaign()
        run, base = self.run_for(act, meta)
        meta.add("campaign", "7110", "Camp X" + run.mark(base), status="ACTIVE")
        with self.assertRaisesRegex(Refusal, "неизвестно"):
            run.reconcile_create(base, act, {"ts": NOW.isoformat()})
        self.assertEqual(meta.objs["7110"]["status"], "PAUSED")


if __name__ == "__main__":
    unittest.main()
