"""Независимая проверка (rev10), пункты П.1, П.2, П.6а, П.6б: закрытая заявка не заменяется, причина отказа,
полный диск, битый auto.seen. Обвязка — tests/zayavka_base.py (AQ.run_once, настоящая доставка, FakePaperclip).
"""
import contextlib
import errno
import os
from datetime import timedelta
from unittest import mock

from metaexec import aqueue as AQUEUE
from metaexec import autoqueue as AQ
from metaexec import inbox as IB
from metaexec import notify as N
from metaexec import replace as R
from tests.fakemeta import FakeFactory
from tests.test_executor import NOW
from tests.test_replace import Died
from tests.zayavka_base import ZarBase

H = timedelta(hours=1)
M = timedelta(minutes=1)
D = timedelta(days=1)


class KillSim(BaseException):
    """Имитация kill: не Exception, его не глотает ни одна обработка ошибок."""


def make_exc(kind):
    if kind == "enospc":
        return OSError(errno.ENOSPC, "No space left on device")
    return KillSim("kill")


class R7Base(ZarBase):
    def msgs(self):
        return [m for m in self.sent_all() if m.startswith("Заявка r1:")]

    def posts_n(self):
        return len(self.posts())

    def run_safe(self, now, pc):
        """Запуск; KillSim возвращаем как 'kill', обычные ошибки запуска остаются в self.exc."""
        try:
            self.go(now, pc=pc)
        except KillSim:
            return "kill"
        return "ok"

    def point_patches(self, point, kind):
        """Сбой на точке: outcome — запись исхода, seen — auto.seen, send — доставка, sent — отметка sent."""
        real_append = AQUEUE.append

        def app(data_dir, rec):
            hit = (point == "outcome" and rec.get("k") == "outcome" and rec.get("id") == "r1") or \
                  (point == "sent" and rec.get("k") == "sent")
            if hit:
                raise make_exc(kind)
            return real_append(data_dir, rec)

        def seen(*a, **k):
            raise make_exc(kind)

        def deliver(*a, **k):
            raise make_exc(kind)

        patches = [mock.patch.object(AQUEUE, "append", side_effect=app)]
        if point == "seen":
            patches.append(mock.patch.object(IB, "_append_seen", side_effect=seen))
        if point == "send":
            patches.append(mock.patch.object(N, "deliver", side_effect=deliver))
        return patches

    def run_with_point(self, now, pc, point, kind):
        patches = self.point_patches(point, kind)
        with contextlib.ExitStack() as st:
            for p in patches:
                st.enter_context(p)
            return self.run_safe(now, pc)

    def nopc(self, t):
        return self.pc(t, comments=[])

    def okpc(self, t):
        return self.pc(t)


class ClosedPairTests(R7Base):
    """П.1: закрытый исход (id, sha) — заявка закрыта навсегда, в любом файле учёта."""

    def test_done_then_seen_deleted_no_replay(self):
        self.put_r1(NOW)
        self.go(NOW, pc=self.okpc(NOW))
        self.assertEqual(self.events().count("replace_done"), 1, self.events())
        n = self.posts_n()
        os.remove(os.path.join(self.data, "auto.seen"))
        self.go(NOW + 10 * M, pc=self.okpc(NOW + 10 * M))
        self.go(NOW + 60 * H, pc=self.okpc(NOW + 60 * H))
        self.assertEqual(self.posts_n(), n, "после ГОТОВО и удалённого auto.seen замена пошла снова")
        self.assertEqual(len(self.msgs()), 1, self.msgs())
        self.assertIn("замена сделана", self.msgs()[0])

    def test_one_seen_line_lost_no_replay(self):
        self.put_r1(NOW)
        self.go(NOW, pc=self.okpc(NOW))
        n = self.posts_n()
        with open(os.path.join(self.data, "auto.seen"), "w", encoding="utf-8") as f:
            f.write("")
        self.go(NOW + 10 * M, pc=self.okpc(NOW + 10 * M))
        self.assertEqual(self.posts_n(), n, "потеря строки auto.seen вернула замену")

    def test_refused_then_seen_deleted_then_fresh_acceptance(self):
        self.put_r1(NOW)
        self.go(NOW, pc=self.nopc(NOW))
        self.go(NOW + 51 * H, pc=self.nopc(NOW + 51 * H))
        os.remove(os.path.join(self.data, "auto.seen"))
        self.go(NOW + 52 * H, pc=self.okpc(NOW + 52 * H))
        self.go(NOW + 3 * D, pc=self.okpc(NOW + 3 * D))
        self.assertEqual(self.posts_n(), 0, "закрытый ОТКАЗ заменён после свежей приёмки")
        self.assertEqual(len(self.msgs()), 1, self.msgs())
        self.assertIn("не выполнена", self.msgs()[0])

    def test_same_pair_after_other_sha_stays_closed(self):
        """A закрыта, потом B открыта, потом снова A — A не открывается (учёт по паре, любой исход)."""
        a = [{"k": "seen", "id": "x", "sha": "A", "at": NOW.isoformat()},
             {"k": "outcome", "id": "x", "sha": "A", "status": "ОТКАЗ", "text": "t", "at": NOW.isoformat()},
             {"k": "seen", "id": "x", "sha": "B", "at": NOW.isoformat()},
             {"k": "seen", "id": "x", "sha": "A", "at": NOW.isoformat()}]
        st = AQ.AQUEUE.states(a)
        self.assertEqual(st["x"]["sha"], "B", st)
        self.assertNotIn("A", st["x"]["shas"], "закрытая пара A снова открылась: {}".format(st))

    def test_refused_outcome_then_new_run_with_seen_failing(self):
        """s1: ОТКАЗ записан, auto.seen падает ENOSPC; свежая приёмка — замены нет, сообщение одно."""
        self.put_r1(NOW)
        self.go(NOW, pc=self.nopc(NOW))
        with mock.patch.object(IB, "_append_seen", side_effect=OSError(errno.ENOSPC, "No space")):
            self.go(NOW + 51 * H, pc=self.nopc(NOW + 51 * H))
        self.go(NOW + 60 * H, pc=self.okpc(NOW + 60 * H))
        self.go(NOW + 61 * H, pc=self.okpc(NOW + 61 * H))
        self.assertEqual(self.posts_n(), 0, "ОТКАЗ из учёта, но замена пошла")
        self.assertEqual(len(self.msgs()), 1, self.msgs())
        self.assertIn("не выполнена", self.msgs()[0])


class CrashPointTests(R7Base):
    """П.1: сбой (ENOSPC и kill) в каждой точке между исходом, seen, отправкой и отметкой sent."""

    POINTS = ("outcome", "seen", "send", "sent")
    KINDS = ("enospc", "kill")

    def _refuse_case(self, point, kind):
        self.put_r1(NOW)
        self.go(NOW, pc=self.nopc(NOW))
        self.run_with_point(NOW + 51 * H, self.nopc(NOW + 51 * H), point, kind)
        after_fail = self.posts_n()
        for t in (NOW + 52 * H, NOW + 60 * H, NOW + 3 * D, NOW + 3 * D + 10 * M):
            self.go(t, pc=self.okpc(t))
        self.assertEqual(self.posts_n(), after_fail, "замена после ОТКАЗ ({} {})".format(point, kind))
        self.assertEqual(after_fail, 0)
        m = self.msgs()
        self.assertEqual(len(m), 1, "сообщений заявки {} ({} {}): {}".format(len(m), point, kind, m))
        self.assertIn("не выполнена", m[0])
        self.assertFalse([s for s in self.sent_all() if "замена сделана" in s])

    def _done_case(self, point, kind):
        self.put_r1(NOW)
        self.run_with_point(NOW, self.okpc(NOW), point, kind)
        after_fail = self.posts_n()
        for t in (NOW + 10 * M, NOW + 60 * H, NOW + 3 * D):
            self.go(t, pc=self.okpc(t))
        self.assertEqual(self.posts_n(), after_fail, "новый POST после ГОТОВО ({} {})".format(point, kind))
        m = self.msgs()
        self.assertEqual(len(m), 1, "сообщений заявки {} ({} {}): {}".format(len(m), point, kind, m))
        self.assertIn("замена сделана", m[0])
        self.assertFalse([s for s in self.sent_all() if "не выполнена" in s])


def _matrix(point, kind, side):
    def case(self):
        getattr(self, side)(point, kind)
    return case


for _p in CrashPointTests.POINTS:
    for _k in CrashPointTests.KINDS:
        setattr(CrashPointTests, "test_refuse_{}_{}".format(_p, _k), _matrix(_p, _k, "_refuse_case"))
        setattr(CrashPointTests, "test_done_{}_{}".format(_p, _k), _matrix(_p, _k, "_done_case"))


class DiskFullTests(R7Base):
    """П.6а: полный диск — сообщение не чаще раза в 24 ч; здоровый запуск возвращает штамп в 0."""

    def disk_patches(self):
        def err(*a, **k):
            raise OSError(errno.ENOSPC, "No space left on device")
        return [mock.patch.object(AQ, "_write_lock_info", side_effect=err),
                mock.patch.object(AQ, "_atomic_write", side_effect=err)]

    def disk_msgs(self):
        # R8A: напоминание раз в сутки идёт с префиксом «напоминание: » — считаем и его
        return [s for s in self.sent_all() if "нет записи на диск" in s]

    def stamp(self):
        return os.path.join(self.data, "diskfull.stamp")

    def test_no_stamp_file_after_healthy_run(self):
        # R8A: штамп diskfull.stamp удалён; предел — сутки по отпечатку в delivery.json
        self.put_r1(NOW)
        self.go(NOW, pc=self.nopc(NOW))
        self.assertFalse(os.path.exists(self.stamp()), "штамп диска больше не создаётся")

    def test_hourly_three_days_three_messages(self):
        self.go(NOW, pc=self.nopc(NOW))
        ps = self.disk_patches()
        with contextlib.ExitStack() as st:
            for p in ps:
                st.enter_context(p)
            for k in range(1, 72):
                self.go(NOW + k * H, pc=self.nopc(NOW + k * H))
        self.assertEqual(len(self.disk_msgs()), 3, self.disk_msgs())

    def test_once_a_day_any_time_gets_message(self):
        self.go(NOW, pc=self.nopc(NOW))
        ps = self.disk_patches()
        with contextlib.ExitStack() as st:
            for p in ps:
                st.enter_context(p)
            for k in range(3):
                t = NOW + k * D + timedelta(hours=7, minutes=37)
                self.go(t, pc=self.nopc(t))
        self.assertEqual(len(self.disk_msgs()), 3, self.disk_msgs())


class BrokenSeenTests(R7Base):
    """П.6б: битая строка auto.seen не останавливает доведение и сторожа; останавливаются новые замены."""

    def break_seen(self):
        with open(os.path.join(self.data, "auto.seen"), "a", encoding="utf-8") as f:
            f.write("{broken\n")

    def test_new_request_not_replaced_and_no_seen_added(self):
        self.go(NOW, pc=self.nopc(NOW))  # пустой прогон: файлов нет
        self.break_seen()
        self.put_r1(NOW + H)
        self.go(NOW + H, pc=self.okpc(NOW + H))
        self.assertIsNone(self.exc, repr(self.exc))
        self.assertEqual(self.posts_n(), 0, "битый auto.seen: новая замена всё равно пошла")
        seen = [r for r in AQUEUE.read(self.data) if r.get("k") == "seen" and r.get("id") == "r1"]
        self.assertEqual(seen, [], "битый auto.seen: в учёт добавлен новый seen")
        self.assertTrue([s for s in self.sent_all() if s.startswith("Автомат:")], self.sent_all())

    def test_started_replacement_is_finished_with_message(self):
        self.put_r1(NOW)
        self.meta.die_n, self.meta.when = 4, "after"  # первый запуск рвётся посреди замены
        try:
            self.go(NOW, pc=self.okpc(NOW))
        except Died:
            pass
        self.meta.die_n = None
        self.assertIn("replace_start", self.events(), self.events())
        self.assertNotIn("replace_done", self.events())
        self.break_seen()
        for k, t in enumerate((NOW + 10 * M, NOW + H, NOW + 3 * H, NOW + 6 * H)):
            self.go(t, pc=self.okpc(t))
            self.assertIsNone(self.exc, repr(self.exc))
        outs = [r for r in AQUEUE.read(self.data) if r.get("k") == "outcome" and r.get("id") == "r1"]
        self.assertEqual(len(outs), 1, "доведение начатой замены не дошло до исхода: {}".format(self.events()))
        self.assertEqual(len(self.msgs()), 1, self.msgs())
        self.assertIn("Заявка r1:", self.msgs()[0])

    def test_open_request_refused_by_deadline_with_broken_seen(self):
        self.put_r1(NOW)
        self.go(NOW, pc=self.nopc(NOW))
        self.break_seen()
        self.go(NOW + 51 * H, pc=self.nopc(NOW + 51 * H))
        self.assertIsNone(self.exc, repr(self.exc))
        self.assertEqual(len(self.msgs()), 1, self.msgs())
        self.assertIn("не выполнена", self.msgs()[0])

    def test_guard_runs_with_broken_seen(self):
        self.put_r1(NOW)
        self.go(NOW, pc=self.okpc(NOW))  # замена пошла и дошла до ГОТОВО
        self.break_seen()
        self.lines = []
        try:
            AQ.run_guard(self.cfg_d(), self.token, self.opener, now=NOW + H, out=self.lines.append,
                         sleep=self.ft.sleep, graph_factory=FakeFactory(self.meta))
        except Exception as e:  # noqa: BLE001 — проверяется ниже
            self.fail("сторож упал при битом auto.seen: {!r}".format(e))

    def test_remind_daily_while_broken(self):
        self.break_seen()
        for k in range(72):
            t = NOW + k * H
            self.go(t, pc=self.nopc(t))
        auto = [s for s in self.sent_all() if "Автомат: новые замены не запускаются" in s]
        self.assertEqual(len(auto), 3, "напоминаний за 3 суток: {} ({})".format(len(auto), auto))


class ReasonTests(R7Base):
    """П.2: причина отказа — из учёта; «приёмки нет»/«Paperclip не отвечает» не затирают настоящую причину."""

    def fixed(self, t):
        """Приёмка одна, от NOW: истекает через 48 ч — дальше приёмки нет (как в проде)."""
        return self.pc(NOW)

    def ends(self, cfg, pcfn, sched="hour"):
        """Расписание почасово 14 суток; текст отказа — единственное «Заявка r1:» (ТЗ раздел 3)."""
        self.play_pc(sched, pcfn, cfg=cfg)
        self.assertIsNone(self.exc, repr(self.exc))
        m = self.msgs()
        self.assertEqual(len(m), 1, m)
        return m[0]

    def test_live_off(self):
        m = self.ends(self.cfg_d(live=False), self.fixed)
        self.assertIn("причина: выключено", m)

    def test_stop_file(self):
        with open(os.path.join(self.data, "STOP"), "w", encoding="utf-8") as f:
            f.write("stop\n")
        m = self.ends(self.cfg_d(), self.fixed)
        self.assertIn("причина: остановлено", m)

    def test_graph_err100(self):
        self.inject(100)
        m = self.ends(self.cfg_d(), self.fixed)
        self.uninject()
        self.assertNotIn("приёмки нет", m)
        self.assertIn("причина: сеть или сбой Meta", m)

    def test_graph_err2(self):
        self.inject(2)
        m = self.ends(self.cfg_d(), self.fixed)
        self.uninject()
        self.assertNotIn("приёмки нет", m)
        self.assertIn("причина: сеть или сбой Meta", m)

    def test_internal_error(self):
        kw, patches = self.setup_cause("internal")
        with contextlib.ExitStack() as st:
            for p in patches:
                st.enter_context(p)
            m = self.ends(self.cfg_d(), self.fixed)
        self.assertIn("причина: внутренняя ошибка", m)

    def test_daily_limit_hourly_runs(self):
        m = self.ends(self.cfg_d(daily_limit=0), self.fixed)
        self.assertIn("причина: дневной лимит", m)

    def test_never_accepted_says_no_acceptance(self):
        m = self.ends(self.cfg_d(), self.nopc)
        self.assertIn("причина: приёмки нет", m)

    def test_paperclip_never_answered(self):
        m = self.ends(self.cfg_d(), lambda t: self.pc(t, status=500))
        self.assertIn("причина: Paperclip не отвечает", m)

    def test_blocker_survives_expired_acceptance(self):
        """Приёмка была 10 ч, потом пропала (отозвана раньше 48 ч). R8B: причина — последний запуск, «приёмку отозвали»."""
        m = self.ends(self.cfg_d(live=False), lambda t: self.okpc(t) if t < NOW + 10 * H else self.nopc(t))
        self.assertIn("причина: приёмку отозвали", m)
        self.assertNotIn("приёмки нет", m)

    def test_reason_text_priority(self):
        """Чистая функция учёта: мешающая причина > Paperclip/приёмки нет; была приёмка — не «приёмки нет»."""
        rs = lambda *recs: [dict(r, k="reason", id="r1", sha="S") for r in recs]
        t = AQUEUE.reason_text
        self.assertEqual(t(rs({"cat": "noacc", "text": "приёмки нет"}), "r1", "S"), "приёмки нет")
        self.assertEqual(t(rs({"cat": "paperclip", "text": "Paperclip не отвечает"},
                              {"cat": "noacc", "text": "приёмки нет"}), "r1", "S"), "приёмки нет")
        # R8B: причина — то, что мешало на последнем запуске (записи без at — каждая запись свой запуск)
        self.assertEqual(t(rs({"cat": "blocker", "text": "выключено"},
                              {"cat": "noacc", "text": "приёмки нет"}), "r1", "S"), "приёмки нет")
        self.assertEqual(t(rs({"cat": "accepted", "text": ""}, {"cat": "noacc", "text": "приёмки нет"}),
                           "r1", "S"), AQ.TX.REVOKED)
        self.assertEqual(t(rs({"cat": "accepted", "text": ""}, {"cat": "blocker", "text": "выключено"}),
                           "r1", "S"), "выключено")
        self.assertEqual(t([], "r1", "S"), "приёмки нет")
