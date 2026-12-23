"""Дыры 1 и 3 сторожа.

Дыра 1: чтение Meta сторожа идёт вне замка журнала; занятый замок откладывает заявку, а не сжигает её.
Дыра 3: замена, которая кончилась РАЗБОРОМ, охвачена сторожем без срока давности.
"""
import unittest
from datetime import timedelta
from unittest import mock

from metaexec import autoqueue as AQ
from metaexec import replace as R
from metaexec.errors import Refusal
from metaexec.journal import Journal
from tests.fakemeta import FakeFactory
from tests.fakepaperclip import approve_ok
from tests.test_executor import NOW
from tests.test_storozh import StorozhBase


def lock_free(data):
    """Получается ли замок журнала прямо сейчас (другой экземпляр)."""
    try:
        with Journal(data).lock():
            return True
    except Refusal:
        return False


class DyryBase(StorozhBase):
    def done(self):
        h = self.put_r1()
        self.assertEqual(self.run_aq(pc=self.pc(h)), 0, self.lines)
        return h

    def set_group(self, gid, status):
        self.meta.objs[gid]["status"] = status
        self.meta.objs[gid]["effective_status"] = status

    def kinds(self):
        return [a["kind"] for a in AQ.list_alerts(self.journal, self.data, self.res)]

    def guard_kinds(self):
        return [k for k in self.kinds() if str(k).startswith("guard_")]


class BusyLockTests(DyryBase):
    """Дыра 1: занятый замок журнала не сжигает новую заявку; сторож читает Meta без замка."""

    def test_busy_lock_postpones_new_request_then_done(self):
        self.fresh()
        h = self.put_r1()
        with mock.patch.object(AQ, "LOCK_WAIT", 0.2, create=True), Journal(self.data).lock():
            rc = self.run_aq(pc=self.pc(h))
        self.assertEqual(rc, 0, self.lines)
        self.assertIn("r1: ОТЛОЖЕНО", self.lines)
        self.assertNotIn("r1: ОТКАЗ", self.lines)
        self.assertFalse(any(v == "done" for (stem, _sha), v in self.seen().items() if stem == "r1"))
        self.assertEqual(self.events(), [])  # ничего не начато, журнал пуст
        rc = self.run_aq(pc=self.pc(h), now=NOW + timedelta(minutes=1))
        self.assertEqual(rc, 0, self.lines)
        self.assertIn("r1: ГОТОВО", self.lines)

    def test_guard_reads_meta_without_journal_lock(self):
        self.fresh()
        self.done()
        probes = []
        orig = AQ._Ctx._live

        def live(ctx, aid, rs, by_act, now):
            probes.append(lock_free(self.data))
            return orig(ctx, aid, rs, by_act, now)

        with mock.patch.object(AQ._Ctx, "_live", live):
            self.run_aq(now=NOW + timedelta(minutes=6))
        self.assertTrue(probes, self.lines)
        self.assertEqual(probes, [True] * len(probes))

    def test_pair_changed_during_read_postpones_guard(self):
        self.fresh()
        self.done()
        self.set_group(self.new_group(), "PAUSED")
        self.set_group("2100", "PAUSED")  # без изменений журнала тревога guard_none открылась бы
        orig = AQ._Ctx._live

        def live(ctx, aid, rs, by_act, now):
            got = orig(ctx, aid, rs, by_act, now)
            ctx.journal._append({"type": R.TYPE, "action_id": aid, "event": "replace_recheck",
                                 "note": "тест: запись во время чтения"})
            return got

        with mock.patch.object(AQ._Ctx, "_live", live):
            rc = self.run_aq(now=NOW + timedelta(minutes=6))
        self.assertEqual(self.guard_kinds(), [], self.lines)
        self.assertTrue(any("пара изменилась за время чтения, сторож отложен" in x
                            for x in self.lines), self.lines)
        self.assertEqual(rc, 4, self.lines)


class RazborCoverTests(DyryBase):
    """Дыра 3: РАЗБОР (408 на включении новой, обе группы PAUSED) не теряет охват через 7 суток."""

    def test_razbor_eight_days_later_alarms(self):
        """Ручная замена (без очереди и сторожа) кончилась РАЗБОРОМ; очередь впервые запущена через 8 суток."""
        self.fresh()
        obj, h = self.req_obj("r1")
        prop = obj["proposal"]
        new_status = lambda p, pr: (pr.get("status") == "ACTIVE" and self.meta.kind.get(p) == "adset"
                                    and p != "2100")
        self.meta.rules.append((new_status, "err_before"))  # включение новой: ответ потерян
        R.run(prop, h, self.cfg(), self.journal, FakeFactory(self.meta), True, NOW,
              out=lambda x: None, approve=approve_ok, clock=self.ft.clock_for(NOW),
              sleep=self.ft.sleep)
        self.assertEqual(self.events()[-1], "replace_review")
        self.assertEqual(self.meta.objs["2100"]["status"], "PAUSED")
        self.assertEqual(self.meta.objs[self.new_group()]["status"], "PAUSED")
        rc = self.run_aq(now=NOW + timedelta(days=8))
        self.assertEqual(rc, 2, self.lines)
        self.assertIn("guard_none", self.guard_kinds(), self.lines)


if __name__ == "__main__":
    unittest.main()
