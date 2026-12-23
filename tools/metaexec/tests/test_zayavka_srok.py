"""ТЗ раздел 2 (срок) и раздел 3 (T0, статусы, новый sha): T0 = первый seen, срок 50 ч.

Все проверки — через ZarBase.go (run_once) и настоящую доставку; приёмка — FakePaperclip.
"""
import hashlib
import os
from datetime import timedelta

from metaexec import inbox as IB
from metaexec import autoqueue as AQ
from tests.zayavka_base import ZarBase
from tests.test_executor import NOW

H = timedelta(hours=1)


class SrokTests(ZarBase):
    def r1_count(self, pid="r1"):
        return len([s for s in self.sent_all() if s.startswith("Заявка {}:".format(pid))])

    def test_touch_does_not_move_t0(self):
        self.put_req("r1", NOW)
        self.go(NOW, pc=self.pc(NOW, comments=[]))
        os.utime(os.path.join(self.req, "r1.json"), ((NOW + 10 * H).timestamp(),) * 2)
        self.go(NOW + 51 * H, pc=self.pc(NOW + 51 * H, comments=[]))
        self.assertEqual(self.r1_count(), 1, "touch сдвинул срок: " + repr(self.sent_all()))

    def test_new_sha_does_not_move_t0(self):
        self.put_req("r1", NOW)
        self.go(NOW, pc=self.pc(NOW, comments=[]))
        self.put_req("r1", NOW + 10 * H, to={"age_min": 30, "age_max": 50})
        self.go(NOW + 51 * H, pc=self.pc(NOW + 51 * H, comments=[]))
        self.assertEqual(self.r1_count(), 1, "новый sha сдвинул срок: " + repr(self.sent_all()))

    def test_restart_keeps_t0(self):
        self.put_req("r1", NOW)
        self.go(NOW, pc=self.pc(NOW, comments=[]))
        self.go(NOW + 5 * H, pc=self.pc(NOW + 5 * H, comments=[]))
        self.go(NOW + 51 * H, pc=self.pc(NOW + 51 * H, comments=[]))
        self.assertEqual(self.r1_count(), 1, "перезапуск сбросил срок: " + repr(self.sent_all()))

    def test_reason_change_keeps_t0(self):
        self.put_req("r1", NOW)
        self.go(NOW, pc=self.pc(NOW, comments=[]))
        self.inject(100)
        self.go(NOW + 5 * H, pc=self.pc(NOW + 5 * H, comments=[]))
        self.go(NOW + 51 * H, pc=self.pc(NOW + 51 * H, comments=[]))
        self.uninject()
        self.assertEqual(self.r1_count(), 1, "смена причины сдвинула срок: " + repr(self.sent_all()))

    def test_clock_back_keeps_t0(self):
        self.put_req("r1", NOW)
        self.go(NOW, pc=self.pc(NOW, comments=[]))
        self.go(NOW - 2 * H, pc=self.pc(NOW - 2 * H, comments=[]))
        self.go(NOW + 51 * H, pc=self.pc(NOW + 51 * H, comments=[]))
        self.assertEqual(self.r1_count(), 1, "часы назад сдвинули срок: " + repr(self.sent_all()))

    def test_three_requests_max_one_each_gets_deadline(self):
        for pid in ("r1", "r2", "r3"):
            self.put_req(pid, NOW)
        for k in range(0, 81):
            t = NOW + k * H
            self.go(t, pc=self.pc(t, comments=[]))
        for pid in ("r1", "r2", "r3"):
            self.assertEqual(self.r1_count(pid), 1,
                             "{}: срока/исхода нет или дубль: {}".format(pid, self.sent_all()))

    def test_done_gives_one_message_then_same_sha_ignored(self):
        self.put_r1(NOW)
        self.go(NOW, pc=self.pc(NOW))
        for k in range(1, 6):
            self.go(NOW + k * H, pc=self.pc(NOW + k * H, comments=[]))
        self.assertEqual(self.r1_count(), 1, self.sent_all())
        self.assertIn("замена сделана", self.sent_r1()[0])

    def test_refused_gives_one_message_no_post(self):
        self.put_r1(NOW)
        pc = self.pc(NOW)
        pc.issue["executionState"]["lastDecisionOutcome"] = "rejected"
        self.go(NOW, pc=pc)
        self.go(NOW + H, pc=self.pc(NOW + H, comments=[]))
        self.assertEqual(self.r1_count(), 1, self.sent_all())
        self.assertIn("не выполнена", self.sent_r1()[0])
        self.assertEqual(len(self.posts()), 0)

    def test_removed_file_gives_one_message(self):
        self.put_r1(NOW)
        self.go(NOW, pc=self.pc(NOW, comments=[]))
        os.remove(os.path.join(self.req, "r1.json"))
        self.go(NOW + H, pc=self.pc(NOW + H, comments=[]))
        self.go(NOW + 2 * H, pc=self.pc(NOW + 2 * H, comments=[]))
        self.assertEqual(self.r1_count(), 1, self.sent_all())
        self.assertIn("убрана", self.sent_r1()[0])

    def test_new_sha_after_done_is_new_request(self):
        self.put_r1(NOW)
        self.go(NOW, pc=self.pc(NOW))
        self.put_req("r1", NOW + 2 * H, to={"age_min": 30, "age_max": 50})
        self.go(NOW + 3 * H, pc=self.pc(NOW + 3 * H))  # новой заявке — своя приёмка
        self.assertEqual(self.r1_count(), 2, "новый sha после исхода должен дать новую заявку: "
                         + repr(self.sent_all()))
        # по id замена уже сделана: новая версия не делается, владельцу — отказ с новым номером
        self.assertIn("новым номером", self.sent_r1()[1], repr(self.sent_all()))

    def test_old_done_in_auto_seen_not_sent(self):
        self.put_r1(NOW)
        with open(os.path.join(self.req, "r1.json"), "rb") as f:
            file_sha = hashlib.sha256(f.read()).hexdigest()  # в auto.seen — sha файла заявки
        IB._append_seen(os.path.join(self.data, AQ.SEEN_NAME), "r1", file_sha, "done")
        self.go(NOW, pc=self.pc(NOW))
        self.go(NOW + H, pc=self.pc(NOW + H))
        self.assertEqual(self.sent_r1(), [], "старый done из auto.seen разослан: " + repr(self.sent_all()))
