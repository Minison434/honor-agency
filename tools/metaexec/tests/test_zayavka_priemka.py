"""ТЗ раздел 5 — БЕЗОПАСНОСТЬ приёмки: старая (>48 ч), отозванная более поздним комментарием Тимлида,
отсутствующая, отклонённая (rejected / changes_requested / cancelled) → замены нет, 0 POST.
Эти тесты могут проходить уже на 0b24fd6 — это нормально (защита, а не новое поведение).
Расписания: 10 мин, час, раз в сутки в окне и мимо окна, раз в 3 суток; 14 суток."""
from datetime import timedelta

from tests.fakepaperclip import FakePaperclip, accept_comment, good_issue
from tests.zayavka_base import SCHEDULES, ZarBase, at_str
from tests.test_executor import NOW

MIN = timedelta(minutes=1)
H = timedelta(hours=1)
TEAMLEAD_LATER = "вопрос по заявке, не принято"


class PriemkaTests(ZarBase):
    def _pc(self, comments, issue=None):
        return FakePaperclip(issue=issue or good_issue(description="metaexec: acme r1"), comments=comments)

    def _check_all(self, pcfn, label):
        for sched in SCHEDULES:
            with self.subTest(sched=sched):
                self.play_pc(sched, pcfn)
                self.assert_no_replacement("{}/{}".format(label, sched))

    def test_stale_accept_older_than_48h(self):
        self.put_r1(NOW)
        h = self.h1
        self._check_all(lambda t: self._pc([accept_comment(h, at=at_str(NOW - 49 * H))]),
                        "старая приёмка")

    def test_accept_revoked_by_later_teamlead_comment(self):
        self.put_r1(NOW)
        h = self.h1
        later = accept_comment(h, at=at_str(NOW - 1 * MIN), cid="c-later",
                               body=TEAMLEAD_LATER)
        acc = accept_comment(h, at=at_str(NOW - 2 * MIN))
        self._check_all(lambda t: self._pc([acc, later]), "приёмка отозвана")

    def test_no_accept_at_all(self):
        self._check_all(lambda t: self._pc([]), "нет приёмки")

    def test_rejected_decision(self):
        self.put_r1(NOW)
        h = self.h1
        for outcome in ("rejected", "changes_requested"):
            issue = good_issue(description="metaexec: acme r1")
            issue["executionState"]["lastDecisionOutcome"] = outcome
            with self.subTest(outcome=outcome):
                self._check_all(lambda t, i=issue: self._pc([accept_comment(h, at=at_str(t))], issue=i),
                                outcome)

    def test_cancelled_issue(self):
        self.put_r1(NOW)
        h = self.h1
        issue = good_issue(description="metaexec: acme r1")
        issue["status"] = "cancelled"
        self._check_all(lambda t: self._pc([accept_comment(h, at=at_str(t))], issue=issue), "cancelled")
