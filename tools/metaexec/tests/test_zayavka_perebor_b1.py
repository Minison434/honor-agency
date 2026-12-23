"""ТЗ раздел 3, ПЕРЕБОР часть B1: вне окна, дневной лимит, 7 дней, открытая тревога.
Причина × 5 расписаний × 14 суток. Инвариант — ZarBase.check_outcome (исход к T0+50 ч, ровно одно «Заявка r1:», 0 POST)."""
from tests.zayavka_base import SCHEDULES, ZarBase

CAUSES = ("window", "daily", "week", "open_alert",)


def _mk(cause, sched):
    def test(self):
        self.play(cause, sched)
        self.check_outcome(cause, sched)
    test.__doc__ = "{} × {}".format(cause, sched)
    return test


class Perebor_b1(ZarBase):
    pass


for _c in CAUSES:
    for _s in SCHEDULES:
        setattr(Perebor_b1, "test_{}_{}".format(_c, _s), _mk(_c, _s))
