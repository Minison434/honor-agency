"""Сторож замены: перебор обрывов, точечные случаи тревог, отложенные заявки, dead-токен, очередь при отказе.

«Крутится» считается независимо от кода — по meta.objs (см. running()).
"""
import contextlib
import fcntl
import io
import json
import os
import unittest
from datetime import timedelta
from unittest import mock

from metaexec import autoqueue as AQ
from metaexec import cli
from metaexec import replace as R
from metaexec.errors import Refusal
from metaexec.journal import Journal
from tests.fakemeta import FakeFactory
from tests.fakepaperclip import FakePaperclip, approve_ok, good_comments, good_issue
from tests.test_autoqueue import AutoBase
from tests.test_executor import NOW
from tests.test_replace import Died, EventCrashJournal

DELAYS = (timedelta(minutes=1), timedelta(hours=49), timedelta(days=6))
ACCEPT_OK = mock.patch.object(AQ._Ctx, "accept", lambda self, prop, ph: "teamlead")  # приёмка без Paperclip
NO_GUARD = mock.patch.object(AQ._Ctx, "guard_all", lambda self, results: None)


def _is_replace(rec):
    return rec.get("type") == R.TYPE and rec.get("event") != "replace_guard_running"


def _active(o):
    return o.get("status") == "ACTIVE" and o.get("effective_status") == "ACTIVE"


class StorozhBase(AutoBase):
    def fresh(self):
        self.setUp()  # новое окружение: журнал, кабинет, файлы, токен
        self.ctx_error = None

    def put_r1(self):
        obj, h = self.req_obj("r1")
        self.put("r1.json", obj, mtime=NOW.timestamp())
        return h

    def pc(self, h):
        return FakePaperclip(issue=good_issue(description="metaexec: acme r1"), comments=good_comments(h))

    def new_group(self):
        c = self.copies()
        return c[0] if c else None

    def ads_of(self, gid):
        return [o for o, obj in self.meta.objs.items() if self.meta.kind[o] == "ad"
                and obj.get("adset_id") == gid]

    def running(self):
        """Крутится ли замена по meta.objs: группа (старая или новая) ACTIVE, кампания 1005 ACTIVE,
        у группы есть объявление с effective_status ACTIVE."""
        objs = self.meta.objs
        if not _active(objs["1005"]):
            return False
        for g in ["2100", self.new_group()]:
            if g is None or not _active(objs[g]):
                continue
            if any(_active(objs[a]) for a in self.ads_of(g)):
                return True
        return False

    def breakage(self, kind):
        """Поломка после обрыва. None — неприменима (новой группы ещё нет или не ACTIVE)."""
        if kind == "dead":
            self.meta.dead = True
            return True
        if kind == "disabled":
            self.meta.account_status = 2
            return True
        new = self.new_group()
        if new is None:
            return None
        if kind == "review5" or kind == "review40":
            if not _active(self.meta.objs[new]):
                return None
            for a in self.ads_of(new):
                self.meta.objs[a]["effective_status"] = "PENDING_REVIEW"
            return True
        if kind.startswith("net"):
            self.meta.net = True
            kind = "off"
        if kind == "off":
            for f in ("status", "effective_status"):
                self.meta.objs[new][f] = "PAUSED"
        elif kind == "rejected":
            for a in self.ads_of(new):
                self.meta.objs[a]["effective_status"] = "DISAPPROVED"
        return True

    def clean_counts(self):
        """Чистый прогон r1: N — записи журнала replace_adset (без сторожа), M — POST."""
        self.fresh()
        h = self.put_r1()
        self.assertEqual(self.run_aq(pc=self.pc(h)), 0, self.lines)
        n = sum(1 for r in self.journal.records() if _is_replace(r))
        return n, len(self.posts())

    def crash_run(self, how, k, h):
        """Прогон r1, который умирает ПОСЛЕ k-го события журнала (how='rec') или k-го POST ('post')."""
        seen = [0]
        orig_append = Journal.append
        orig_post = self.meta.post

        def app(j, rec):
            orig_append(j, rec)
            if _is_replace(rec):
                seen[0] += 1
                if seen[0] == k:
                    raise Died()

        def post(path, params=None):
            res = orig_post(path, params)
            seen[0] += 1
            if seen[0] == k:
                raise Died()
            return res

        if how == "rec":
            patch = mock.patch.object(Journal, "append", app)
        else:
            patch = mock.patch.object(self.meta, "post", post)
        with patch:
            with self.assertRaises(Died):
                self.run_aq(pc=self.pc(h))

    def sweep(self, breakage, guard=True):
        """Перебор: обрыв × задержка × поломка. Возвращает список провалов (пусто — всё верно)."""
        n, m = self.clean_counts()
        points = [("rec", k) for k in range(1, n + 1)] + [("post", k) for k in range(1, m + 1)]
        failures = []
        ctx = contextlib.nullcontext() if guard else NO_GUARD
        with ctx:
            for how, k in points:
                for delay in DELAYS:
                    self.fresh()
                    h = self.put_r1()
                    self.crash_run(how, k, h)
                    if self.breakage(breakage) is None:
                        continue
                    bad = self.check_case(breakage, h, NOW + delay)
                    if bad:
                        failures.append(("{} k={} delay={} {}".format(how, k, delay, breakage), bad))
        return failures

    def outcome_closed(self):
        """Исход заявки записан (срок 50 ч, отказ, ГОТОВО) или замена начата больше 6 ч (overdue):
        код 2 в запуске законен — сообщение уже в очереди."""
        from metaexec import aqueue as AQUEUE
        return any(r.get("k") in ("outcome", "overdue") for r in AQUEUE.read(self.data))

    def guard_kinds(self):
        return [a["kind"] for a in AQ.list_alerts(self.journal, self.data, self.res)
                if str(a.get("kind") or "").startswith("guard_")]

    def others(self):
        """Тревоги не сторожа (stale, recheck, fail): пре-существующие правила, тоже алярм владельцу."""
        return [a for a in AQ.list_alerts(self.journal, self.data, self.res)
                if not str(a.get("kind") or "").startswith("guard_")]

    def final(self, rc, want, kind=""):
        """Проверка после последнего запуска кейса: тревога (код 2, список, файл) или её отсутствие.
        Вид сторожа обязателен, если нет других тревог владельцу (они могут сработать раньше)."""
        alerts = AQ.list_alerts(self.journal, self.data, self.res)
        guard = self.guard_kinds()
        file_ok = os.path.exists(os.path.join(self.res, "OWNER-ALERT-r1.md"))
        if want:
            if rc != 2 or not alerts or not file_ok:
                return "rc={} alerts={} file={}".format(rc, len(alerts), file_ok)
            if kind and kind not in guard and not self.others():
                return "нет вида {}: {}".format(kind, guard)
            return ""
        if guard:
            return "ложная тревога {}".format(guard)
        return ""

    def check_case(self, breakage, h, t):
        """Прогоны после поломки и проверка. Пусто — верно, иначе текст провала."""
        want = self.meta.dead or not self.running()
        if breakage == "dead":  # без сети: запуски через час, тревога — на третьем (2 ч от первого сбоя)
            # вид не проверяем: при просроченных метках раньше сработает stale (2 ч без удачного чтения)
            for i in range(3):
                rc = self.run_aq(pc=self.pc(h), now=t + timedelta(minutes=61 * i))
            return self.final(rc, True)
        if breakage == "disabled":  # кабинет отключён: всегда тревога
            rc = self.run_aq(pc=self.pc(h), now=t)
            return self.final(rc, True, "guard_none")
        if breakage in ("net1", "net2", "net3"):
            N = int(breakage[3:])
            gap = 30 if N == 2 else 61  # N=3: тревога на третьем запуске (2 ч или 60 мин при замене в работе)
            for i in range(N):
                rc = self.run_aq(pc=self.pc(h), now=t + timedelta(minutes=gap * i))
                if N < 3 and (self.guard_kinds() or (rc != 4 and not self.others() and not self.outcome_closed())):
                    return "сеть, запуск {}: rc={} тревоги={}".format(i + 1, rc, self.guard_kinds())
            if N == 3:
                return self.final(rc, True, "guard_unread")
            self.meta.net = False  # сеть вернулась: следующий запуск обязан дать итог
            rc = self.run_aq(pc=self.pc(h), now=t + timedelta(minutes=gap * N))
            return self.final(rc, want)
        if breakage in ("review5", "review40"):
            gap = timedelta(minutes=5 if breakage == "review5" else 40)
            self.run_aq(pc=self.pc(h), now=t)
            rc = self.run_aq(pc=self.pc(h), now=t + gap)
            if self.running():
                return self.final(rc, False)
            anchor = t  # точка отсчёта: пауза старой (если замена не закончена) или первая запись review
            po = [r for r in self.journal.records() if r.get("event") == "replace_pause_old_intent"]
            if po and "replace_done" not in self.events():
                anchor = AQ.E._ts_of(po[-1])
            late = t + gap - anchor > AQ.REVIEW_WAIT
            if not late:
                if self.guard_kinds() or (rc != 4 and not self.others()):
                    return "rc={} тревоги={}".format(rc, self.guard_kinds())
                return ""
            return self.final(rc, True, "guard_review")
        return self.final(self.run_aq(pc=self.pc(h), now=t), want)

    def assert_sweep(self, breakage):
        failures = self.sweep(breakage)
        self.assertEqual(failures, [])


class SweepOffTests(StorozhBase):
    def test_sweep_off(self):
        self.assert_sweep("off")

    def test_sweep_off_without_guard_fails(self):
        self.assertNotEqual(self.sweep("off", guard=False), [])


class SweepRejectedTests(StorozhBase):
    def test_sweep_rejected(self):
        self.assert_sweep("rejected")


class SweepDeadTests(StorozhBase):
    def test_sweep_dead(self):
        self.assert_sweep("dead")

    def test_sweep_dead_without_guard_fails(self):
        self.assertNotEqual(self.sweep("dead", guard=False), [])


class SweepNewTests(StorozhBase):
    def test_sweep_net1(self):
        self.assert_sweep("net1")

    def test_sweep_net2(self):
        self.assert_sweep("net2")

    def test_sweep_net3(self):
        self.assert_sweep("net3")

    def test_sweep_review5(self):
        self.assert_sweep("review5")

    def test_sweep_review40(self):
        self.assert_sweep("review40")

    def test_sweep_disabled(self):
        self.assert_sweep("disabled")


class StorozhPointTests(StorozhBase):
    """Точечные случаи после обычной успешной замены (если не сказано иное)."""

    def done(self):
        h = self.put_r1()
        self.assertEqual(self.run_aq(pc=self.pc(h)), 0, self.lines)
        return h

    def set_group(self, gid, status):
        self.meta.objs[gid]["status"] = status
        self.meta.objs[gid]["effective_status"] = status

    def test_off_both_six_days_guard_none_no_post(self):
        self.fresh()
        self.done()
        new = self.new_group()
        self.set_group("2100", "PAUSED")
        self.set_group(new, "PAUSED")
        n = len(self.posts())
        rc = self.run_aq(now=NOW + timedelta(days=6))
        self.assertEqual(rc, 2, self.lines)
        # сверка просрочена (ТЗ B): причина sverka не была открыта, открывается srok рядом с guard_none
        self.assertEqual(sorted(a["kind"] for a in AQ.list_alerts(self.journal, self.data)),
                         ["guard_none", "srok"])
        self.assertEqual(len(self.posts()), n)

    def test_running_eight_days_after_check_no_alert(self):
        self.fresh()
        self.done()
        self.run_aq(now=NOW + timedelta(minutes=5))  # сторож: «крутится», отметка
        self.run_aq(now=NOW + timedelta(days=8))
        self.assertEqual([a for a in AQ.list_alerts(self.journal, self.data)
                          if str(a["kind"]).startswith("guard_")], [])

    def test_before_campaign_paused_no_alert(self):
        self.fresh()
        self.meta.objs["1005"]["status"] = "CAMPAIGN_PAUSED"
        self.meta.objs["1005"]["effective_status"] = "CAMPAIGN_PAUSED"
        h = self.put_r1()
        self.run_aq(pc=self.pc(h))
        starts = [r for r in self.journal.records() if r.get("event") == "replace_start"]
        self.assertTrue(starts, self.lines)
        self.assertIn("CAMPAIGN_PAUSED", json.dumps(starts[-1].get("before")))
        self.assertEqual([a for a in AQ.list_alerts(self.journal, self.data)
                          if str(a["kind"]).startswith("guard_")], [])

    def open_none_alert(self):
        self.fresh()
        obj, h = self.req_obj("r1")
        prop = obj["proposal"]
        jr = EventCrashJournal(self.data, "replace_old_paused")
        with self.assertRaises(Died):
            R.run(prop, h, self.cfg(), jr, FakeFactory(self.meta), True, NOW,
                  out=lambda x: None, approve=approve_ok, clock=self.ft.clock_for(NOW),
                  sleep=self.ft.sleep)
        t0 = NOW
        rc = self.run_aq(now=t0 + timedelta(minutes=10))
        self.assertEqual(rc, 2, self.lines)
        return t0

    def test_alert_close_needs_confirm_and_records_state(self):
        t0 = self.open_none_alert()
        fac = FakeFactory(self.meta)
        with self.assertRaises(Refusal):
            AQ.close_alert(self.journal, t0 + timedelta(hours=1), "r1#1", "проверил",
                           cfg=self.cfg(), factory=fac)
        AQ.close_alert(self.journal, t0 + timedelta(hours=1), "r1#1", "проверил", cfg=self.cfg(),
                       factory=fac, confirm_off=True)
        rec = [r for r in self.journal.records() if r.get("event") == "replace_alert_close"][-1]
        self.assertEqual(rec["request"]["live"]["state"], "none")
        self.assertIs(rec["request"]["confirmed_off"], True)
        for k in (2, 3):
            self.lines = []
            self.assertEqual(self.run_aq(now=t0 + timedelta(hours=k)), 0, self.lines)
        # включили новую — крутится, потом снова выключили — новая тревога
        new = self.new_group()
        self.set_group(new, "ACTIVE")
        for a in self.ads_of(new):
            self.meta.objs[a]["effective_status"] = "ACTIVE"
        self.run_aq(now=t0 + timedelta(hours=4))
        self.set_group(new, "PAUSED")
        self.set_group("2100", "PAUSED")
        rc = self.run_aq(now=t0 + timedelta(hours=5))
        self.assertEqual(rc, 2, self.lines)
        self.assertIn("guard_none", [a["kind"] for a in AQ.list_alerts(self.journal, self.data)])

    def test_cli_alert_close_confirm_flag(self):
        t0 = self.open_none_alert()
        path = os.path.join(self.dir, "config.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(self.cfg(), f, ensure_ascii=False)
        base = ["--config", path, "--token-file", self.token, "alert-close", "r1#1", "--reason", "проверил"]
        with contextlib.redirect_stdout(io.StringIO()):
            rc = cli.main(base, opener=self.opener, now=t0 + timedelta(hours=1))
        self.assertEqual(rc, 3)
        with contextlib.redirect_stdout(io.StringIO()):
            rc = cli.main(base + ["--confirm-none-running"], opener=self.opener,
                          now=t0 + timedelta(hours=1))
        self.assertEqual(rc, 0)

    def test_alerts_new_flag(self):
        t0 = self.open_none_alert()
        self.assertTrue(AQ.list_alerts(self.journal, self.data)[0]["new"])
        self.run_aq(now=t0 + timedelta(hours=1))
        self.assertFalse(AQ.list_alerts(self.journal, self.data)[0]["new"])

    def test_open_alert_postpones_new_request(self):
        t0 = self.open_none_alert()
        obj2, h2 = self.req_obj("r2")
        self.put("r2.json", obj2, mtime=t0.timestamp())
        n = len(self.posts())
        with ACCEPT_OK:
            rc = self.run_aq(pc=self.pc(h2), now=t0 + timedelta(hours=1))
        self.assertEqual(rc, 2, self.lines)
        self.assertIn("r2: ОТЛОЖЕНО", self.lines)
        self.assertEqual(len(self.posts()), n)
        self.assertNotIn("r2", [k[0] for k in self.seen()])
        allines = []
        for d in range(1, 10):
            with ACCEPT_OK:
                self.run_aq(pc=self.pc(h2), now=t0 + timedelta(days=d))
            allines.append(list(self.lines))
        # срок 50 ч от первого замеченного шага: ОТКАЗ один раз, замены нет (ТЗ раздел 2, п. 3–4)
        self.assertEqual(sum(1 for ls in allines for x in ls if x.startswith("r2") and "ОТКАЗ" in x), 1, allines)
        self.assertEqual(len(self.posts()), n)

    def test_dead_token_postpones_and_recovers(self):
        self.fresh()
        obj, h = self.req_obj("r1")
        self.put("r1.json", obj, mtime=NOW.timestamp())
        alive = R.alive_path(self.data)
        self.meta.dead = True
        before = open(alive, encoding="utf-8").read() if alive and os.path.exists(alive) else None
        rc = self.run_aq(pc=self.pc(h), now=NOW)  # NOW — внутри окна кабинета (00:xx)
        # код 190 — токен или права: заявка ждёт до срока 50 ч, тревоги нет (ТЗ раздел 2, п. 9–11)
        self.assertEqual(rc, 4, self.lines)
        self.assertNotIn("deferred", [a["kind"] for a in AQ.list_alerts(self.journal, self.data, self.res)])
        self.assertIn("r1: ОТЛОЖЕНО", self.lines)
        self.assertNotIn("r1", [k[0] for k in self.seen()])
        self.assertEqual(open(alive, encoding="utf-8").read() if os.path.exists(alive) else None, before)
        self.meta.dead = False
        # следующие сутки: то же окно кабинета (00:xx), свежая отметка auto.alive
        R.write_alive(self.data, NOW + timedelta(days=1))
        self.lines = []
        self.run_aq(pc=self.pc(h), now=NOW + timedelta(days=1))
        self.assertIn("r1: ГОТОВО", self.lines)
        self.assertNotIn("deferred", [a["kind"] for a in AQ.list_alerts(self.journal, self.data, self.res)])

    def test_dead_nine_days_no_refusal(self):
        """Токен мёртв 9 суток: до срока 50 ч отказа нет; на первом запуске после срока — ОТКАЗ один раз."""
        self.fresh()
        obj, h = self.req_obj("r1")
        self.put("r1.json", obj, mtime=NOW.timestamp())
        self.meta.dead = True
        allines = []
        for d in range(1, 10):
            self.run_aq(pc=self.pc(h), now=NOW + timedelta(days=d))
            allines.append(list(self.lines))
            if d < 3:  # 24 ч и 48 ч — срок 50 ч ещё не прошёл
                self.assertFalse(any(x.startswith("r1") and "ОТКАЗ" in x for x in self.lines), self.lines)
        self.assertEqual(sum(1 for ls in allines for x in ls if x.startswith("r1") and "ОТКАЗ" in x), 1, allines)

    def test_refusal_of_first_request_does_not_block_second(self):
        """r1 (старше) роняет Refusal в R.run — r2 того же запуска всё равно обрабатывается."""
        real_run = R.run
        for msg in ("открытый manual-план не закрыт", "лимит запросов исчерпан", "нужен --token-file"):
            with self.subTest(msg=msg):
                self.fresh()
                o1, h1 = self.req_obj("r1")
                o2, h2 = self.req_obj("r2")
                self.put("r1.json", o1, mtime=(NOW - timedelta(hours=2)).timestamp())
                self.put("r2.json", o2, mtime=(NOW - timedelta(hours=1)).timestamp())
                pc = FakePaperclip(issue=good_issue(description="metaexec: acme r1"),
                                   comments=good_comments(h1) + good_comments(h2))

                def fake_run(prop, *a, **kw):
                    if prop.get("id") == "r1":
                        raise Refusal(msg)
                    return real_run(prop, *a, **kw)

                with mock.patch.object(R, "run", fake_run), ACCEPT_OK:
                    self.run_aq(pc=pc, cfg=self.cfg(max_per_run=1))
                self.assertIn("r2: ГОТОВО", self.lines, self.lines)
                self.assertEqual([e for e in self.events("r2#1") if e != "replace_guard_running"][-1],
                                 "replace_done")


PAST = "2020-01-01T00:00:00+0000"


class GuardTests(StorozhBase):
    """Сторож: сбой чтения, модерация, отклонено, account_status, сроки и бюджеты, guard --once."""

    def done(self):
        h = self.put_r1()
        self.assertEqual(self.run_aq(pc=self.pc(h)), 0, self.lines)
        return h

    def set_group(self, gid, status):
        self.meta.objs[gid]["status"] = status
        self.meta.objs[gid]["effective_status"] = status

    def set_ads(self, gid, field, value):
        for a in self.ads_of(gid):
            self.meta.objs[a][field] = value

    def kinds(self):
        return [a["kind"] for a in AQ.list_alerts(self.journal, self.data, self.res)]

    def test_done_writes_no_guard_running(self):
        self.fresh()
        self.done()
        self.run_aq(now=NOW + timedelta(minutes=1))
        self.assertNotIn("replace_guard_running", self.events())

    def test_net_two_runs_wait_third_alarm_and_new_request_postponed(self):
        self.fresh()
        obj, h = self.req_obj("r1")  # незавершённая замена (как open_none_alert): новая заявка того же кабинета ждёт
        jr = EventCrashJournal(self.data, "replace_old_paused")
        with self.assertRaises(Died):
            R.run(obj["proposal"], h, self.cfg(), jr, FakeFactory(self.meta), True, NOW,
                  out=lambda x: None, approve=approve_ok, clock=self.ft.clock_for(NOW),
                  sleep=self.ft.sleep)
        self.meta.net = True
        rc = self.run_aq(now=NOW + timedelta(minutes=1))
        self.assertEqual(rc, 4, self.lines)
        self.assertEqual(self.kinds(), [])
        obj2, h2 = self.req_obj("r2")  # во втором запуске: сторож уже видит 2-й сбой
        self.put("r2.json", obj2, mtime=(NOW + timedelta(minutes=30)).timestamp())
        n = len(self.posts())
        with ACCEPT_OK:
            rc = self.run_aq(pc=self.pc(h2), now=NOW + timedelta(minutes=30))
        self.assertEqual(rc, 4, self.lines)
        self.assertIn("r2: ОТЛОЖЕНО", self.lines, self.lines)
        self.assertEqual(len(self.posts()), n)
        self.assertNotIn("r2", [k[0] for k in self.seen()])
        rc = self.run_aq(now=NOW + timedelta(minutes=61))  # замена в работе: 60 мин от первого сбоя — тревога
        self.assertEqual(rc, 2, self.lines)
        self.assertEqual(self.kinds(), ["guard_unread"])

    def test_guard_wait_refusal_text(self):
        self.fresh()
        self.done()
        self.meta.net = True
        self.run_aq(now=NOW + timedelta(minutes=1))
        recs = self.journal.records()
        self.assertEqual(R.guard_wait(recs, "act_1"), "r1")
        self.assertIsNone(R.guard_wait(recs, "act_other"))

    def test_two_runs_61_minutes_apart_alarm(self):
        self.fresh()
        self.done()
        self.meta.net = True
        self.run_aq(now=NOW + timedelta(minutes=1))
        rc = self.run_aq(now=NOW + timedelta(minutes=62))
        self.assertEqual(rc, 2, self.lines)
        self.assertEqual(self.kinds(), ["guard_unread"])

    def test_alarm_self_closes_when_reads_back_and_running(self):
        self.fresh()
        self.done()
        self.meta.net = True
        for i in (1, 61, 122):  # замена закончена (ГОТОВО) — 2 ч от первого сбоя
            self.run_aq(now=NOW + timedelta(minutes=i))
        path = os.path.join(self.res, "OWNER-ALERT-r1.md")
        self.assertTrue(os.path.exists(path))
        self.meta.net = False
        rc = self.run_aq(now=NOW + timedelta(minutes=4))
        self.assertEqual(rc, 0, self.lines)
        self.assertEqual(self.kinds(), [])
        self.assertFalse(os.path.exists(path))
        closes = [r for r in self.journal.records() if r.get("event") == "replace_alert_close"]
        self.assertEqual(closes[-1]["request"]["auto"], True)

    def test_unread_alarm_back_but_not_running_becomes_guard_none(self):
        self.fresh()
        self.done()
        self.meta.net = True
        for i in (1, 2, 3):
            self.run_aq(now=NOW + timedelta(minutes=i))
        self.meta.net = False
        self.set_group(self.new_group(), "PAUSED")
        self.set_group("2100", "PAUSED")
        rc = self.run_aq(now=NOW + timedelta(minutes=4))
        self.assertEqual(rc, 2, self.lines)
        self.assertEqual(self.kinds(), ["guard_none"])

    def test_guard_none_not_closed_when_running_again(self):
        self.fresh()
        self.done()
        new = self.new_group()
        self.set_group(new, "PAUSED")
        self.set_group("2100", "PAUSED")
        self.assertEqual(self.run_aq(now=NOW + timedelta(minutes=1)), 2, self.lines)
        self.assertEqual(self.kinds(), ["guard_none"])
        self.set_group(new, "ACTIVE")
        self.set_ads(new, "effective_status", "ACTIVE")
        rc = self.run_aq(now=NOW + timedelta(minutes=2))
        self.assertEqual(rc, 2, self.lines)
        self.assertEqual(self.kinds(), ["guard_none"])

    def test_review_waits_five_minutes_then_alarm_after_forty(self):
        self.fresh()
        self.done()
        new = self.new_group()
        self.set_group(new, "ACTIVE")
        self.set_group("2100", "PAUSED")
        self.set_ads(new, "effective_status", "PENDING_REVIEW")
        self.assertEqual(self.run_aq(now=NOW + timedelta(minutes=1)), 4, self.lines)
        self.assertEqual(self.run_aq(now=NOW + timedelta(minutes=6)), 4, self.lines)
        self.assertEqual(self.kinds(), [])
        rc = self.run_aq(now=NOW + timedelta(minutes=41))
        self.assertEqual(rc, 2, self.lines)
        self.assertEqual(self.kinds(), ["guard_review"])

    def test_rejected_statuses_alarm_at_once(self):
        for bad in ("DISAPPROVED", "WITH_ISSUES"):
            with self.subTest(status=bad):
                self.fresh()
                self.done()
                self.set_ads(self.new_group(), "effective_status", bad)
                rc = self.run_aq(now=NOW + timedelta(minutes=1))
                self.assertEqual(rc, 2, self.lines)
                self.assertEqual(self.kinds(), ["guard_rejected"])

    def test_old_not_paused_while_new_ads_pending_review(self):
        self.fresh()
        h = self.put_r1()
        orig_post = self.meta.post

        def post(path, params=None):
            res = orig_post(path, params)
            for g in self.copies():
                self.set_ads(g, "effective_status", "PENDING_REVIEW")
            return res

        with mock.patch.object(self.meta, "post", post):
            self.run_aq(pc=self.pc(h))
        self.assertEqual([c for c in self.posts() if c[1] == "2100"], [], self.lines)

    def account_run(self, status):
        self.fresh()
        self.done()
        self.meta.account_status = status
        return self.run_aq(now=NOW + timedelta(minutes=1))

    def test_account_disabled_alarm(self):
        for code in (2, 3):
            with self.subTest(code=code):
                rc = self.account_run(code)
                self.assertEqual(rc, 2, self.lines)
                self.assertEqual(self.kinds(), ["guard_none"])

    def test_account_status_missing_is_not_guessed(self):
        self.fresh()
        self.done()
        self.meta.account_status = None
        by_act = AQ._by_action(self.journal)
        state, info, reason = AQ._read_state("r1#1", by_act["r1#1"], by_act, self.cfg(),
                                             FakeFactory(self.meta), NOW, lambda: NOW, lambda s: None)
        self.assertEqual(state, "running")
        self.assertIn("account_status Meta не отдала", reason)
        self.assertEqual(self.run_aq(now=NOW + timedelta(minutes=1)), 0, self.lines)

    def test_group_end_time_past_alarm(self):
        self.fresh()
        self.done()
        self.meta.objs[self.new_group()]["end_time"] = PAST
        self.assertEqual(self.run_aq(now=NOW + timedelta(minutes=1)), 2, self.lines)
        self.assertEqual(self.kinds(), ["guard_none"])

    def test_campaign_stop_time_past_alarm(self):
        self.fresh()
        self.done()
        self.meta.objs["1005"]["stop_time"] = PAST
        self.assertEqual(self.run_aq(now=NOW + timedelta(minutes=1)), 2, self.lines)
        self.assertEqual(self.kinds(), ["guard_none"])

    def test_lifetime_budget_exhausted_alarm(self):
        self.fresh()
        self.done()
        new = self.new_group()
        self.meta.objs[new]["lifetime_budget"] = "1000"
        self.meta.objs[new]["budget_remaining"] = "0"
        self.assertEqual(self.run_aq(now=NOW + timedelta(minutes=1)), 2, self.lines)
        self.assertEqual(self.kinds(), ["guard_none"])

    def test_daily_budget_zero_remaining_no_alarm(self):
        self.fresh()
        self.done()
        new = self.new_group()
        self.meta.objs[new]["daily_budget"] = "1000"
        self.meta.objs[new]["budget_remaining"] = "0"
        self.run_aq(now=NOW + timedelta(minutes=1))
        self.assertEqual(self.kinds(), [])

    def test_old_pair_eight_days_off_no_alarm(self):
        self.fresh()
        self.done()
        self.set_group(self.new_group(), "PAUSED")
        self.set_group("2100", "PAUSED")
        self.run_aq(now=NOW + timedelta(days=8))
        self.assertEqual([k for k in self.kinds() if k.startswith("guard_")], [])

    # Журнал занят другим экземпляром: тревога только при none/rejected, unread/review — код 4.
    def busy_run(self, now):
        with Journal(self.data).lock():
            return self.run_aq(now=now)

    def owner_file(self):
        return os.path.exists(os.path.join(self.res, "OWNER-ALERT-r1.md"))

    def test_busy_net_unread_no_alarm_waits(self):
        self.fresh()
        self.done()
        self.meta.net = True
        rc = self.busy_run(NOW + timedelta(minutes=6))
        self.assertEqual(rc, 4, self.lines)
        self.assertTrue(any("журнал занят, сторож отложен" in x for x in self.lines), self.lines)
        self.assertFalse(self.owner_file())
        self.assertEqual(self.kinds(), [])

    def test_busy_review_no_alarm_waits(self):
        self.fresh()
        self.done()
        self.set_ads(self.new_group(), "effective_status", "PENDING_REVIEW")
        rc = self.busy_run(NOW + timedelta(minutes=6))
        self.assertEqual(rc, 4, self.lines)
        self.assertFalse(self.owner_file())
        self.assertEqual(self.kinds(), [])

    def test_busy_none_alarm_file_and_code_2(self):
        self.fresh()
        self.done()
        self.set_group(self.new_group(), "PAUSED")
        self.set_group("2100", "PAUSED")
        rc = self.busy_run(NOW + timedelta(minutes=6))
        self.assertEqual(rc, 2, self.lines)
        self.assertTrue(self.owner_file())

    def test_review_then_alarm_after_forty_minutes_unlocked(self):
        self.fresh()
        self.done()
        new = self.new_group()
        self.assertEqual(self.run_aq(now=NOW + timedelta(minutes=6)), 0, self.lines)
        self.set_ads(new, "effective_status", "PENDING_REVIEW")
        rc = self.run_aq(now=NOW + timedelta(minutes=7))
        self.assertEqual(rc, 4, self.lines)
        self.assertFalse(self.owner_file())
        self.assertEqual(self.kinds(), [])
        rc = self.run_aq(now=NOW + timedelta(minutes=40))
        self.assertEqual(rc, 2, self.lines)
        self.assertEqual(self.kinds(), ["guard_review"])
        self.assertTrue(self.owner_file())


class GuardCliTests(StorozhBase):
    """guard --once через cli.main: свой замок, без auto_queue, зависший auto.lock."""

    def done(self):
        h = self.put_r1()
        self.assertEqual(self.run_aq(pc=self.pc(h)), 0, self.lines)
        return h

    def guard(self, cfg, now):
        path = os.path.join(self.dir, "guard-config.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = cli.main(["--config", path, "--token-file", self.token, "guard", "--once"],
                          opener=self.opener, now=now)
        return rc, out.getvalue()

    def test_guard_runs_with_busy_auto_lock_and_no_post(self):
        self.fresh()
        self.done()
        n = len(self.posts())
        fd = os.open(os.path.join(self.data, "auto.lock"), os.O_RDWR | os.O_CREAT, 0o600)
        self.addCleanup(os.close, fd)
        fcntl.flock(fd, fcntl.LOCK_EX)
        rc, _ = self.guard(self.cfg(), NOW + timedelta(minutes=1))
        self.assertEqual(rc, 0)
        self.assertEqual(len(self.posts()), n)

    def test_guard_off_without_auto_queue_writes_file_in_data_dir(self):
        self.fresh()
        self.done()
        self.set_off()
        cfg = self.cfg()
        del cfg["auto_queue"]
        rc, _ = self.guard(cfg, NOW + timedelta(minutes=1))
        self.assertEqual(rc, 2)
        self.assertTrue(os.path.exists(os.path.join(self.data, "OWNER-ALERT-r1.md")))

    def set_off(self):
        new = self.new_group()
        for g in (new, "2100"):
            for f in ("status", "effective_status"):
                self.meta.objs[g][f] = "PAUSED"

    def write_lock_info(self, pid, since):
        with open(os.path.join(self.data, "auto.lock.info"), "w", encoding="utf-8") as f:
            json.dump({"pid": pid, "since": since.isoformat()}, f)

    def test_hung_auto_lock_40_minutes_alarm(self):
        self.fresh()
        self.done()
        self.write_lock_info(os.getpid(), NOW - timedelta(minutes=40))
        rc, out = self.guard(self.cfg(), NOW)
        self.assertEqual(rc, 2, out)
        self.assertIn("ВЛАДЕЛЬЦУ: auto-lock", out)
        self.assertTrue(os.path.exists(os.path.join(self.res, "OWNER-ALERT-auto-lock.md")))
        self.assertIn("auto_lock", [a["kind"] for a in AQ.list_alerts(self.journal, self.data, self.res)])

    def test_auto_lock_5_minutes_no_alarm(self):
        self.fresh()
        self.done()
        self.write_lock_info(os.getpid(), NOW - timedelta(minutes=5))
        rc, out = self.guard(self.cfg(), NOW)
        self.assertEqual(rc, 0, out)
        self.assertFalse(os.path.exists(os.path.join(self.res, "OWNER-ALERT-auto-lock.md")))

    def test_auto_lock_dead_pid_no_alarm(self):
        import subprocess
        self.fresh()
        self.done()
        p = subprocess.Popen(["true"])
        p.wait()
        self.write_lock_info(p.pid, NOW - timedelta(minutes=40))
        rc, out = self.guard(self.cfg(), NOW)
        self.assertEqual(rc, 0, out)
        self.assertNotIn("auto-lock", out)


if __name__ == "__main__":
    unittest.main()
