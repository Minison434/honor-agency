"""ТЗ раздел 3, ПЕРЕБОР часть B2: STOP, allow_replace=false, внутренняя ошибка, чередование причин.
Причина × 5 расписаний × 14 суток. Инвариант — ZarBase.check_outcome (исход к T0+50 ч, ровно одно «Заявка r1:», 0 POST)."""
from tests.zayavka_base import SCHEDULES, ZarBase

CAUSES = ("stop", "no_allow", "internal", "alt",)


def _mk(cause, sched):
    def test(self):
        self.play(cause, sched)
        self.check_outcome(cause, sched)
    test.__doc__ = "{} × {}".format(cause, sched)
    return test


class Perebor_b2(ZarBase):
    pass


for _c in CAUSES:
    for _s in SCHEDULES:
        setattr(Perebor_b2, "test_{}_{}".format(_c, _s), _mk(_c, _s))
