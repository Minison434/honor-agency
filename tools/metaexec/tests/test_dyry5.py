"""Пачка 5 (ТЗ «заявка не молчит», переписано под правила раздела 2–3):
срок 50 ч от первого замеченного шага; без приёмки, при сбоях Paperclip, при отсрочках (окно, дневной
лимит, неизвестная причина) — тишина до срока, потом ровно один исход «Заявка r1: ...»; явный отказ —
ОТКАЗ сразу; недельный лимит дольше срока — ОТКАЗ сразу; ключ Paperclip нечитаем — тревога через 6 ч.
Старые проверки «тревога paperclip / no_accept / deferred / denied, напоминания, waiting-алерты,
auto.held, AGE_LINE» удалены вместе с механизмом (список в отчёте к коммиту).
Приёмка — настоящий путь через FakePaperclip (без подмены accept).
"""
import contextlib
import io
import json
import os
import sys
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

from metaexec import cli
from metaexec import replace as R
from metaexec.errors import Refusal
from tests.fakepaperclip import FakePaperclip, accept_comment, good_issue
from tests.test_dyry4 import Base2
from tests.test_executor import NOW

PC_DOWN_HTTP = dict(status=500)
DEADLINE = timedelta(hours=50)
REFUSED_NO_ACCEPT = "не выполнена за 50 ч, причина: приёмки нет"


def at_str(when):
    return when.strftime("%Y-%m-%dT%H:%M:%S.000Z")


class Base5(Base2):
    def go(self, now, pc, cfg=None):
        return self.run_aq(cfg=cfg or self.dcfg2(), pc=pc, now=now)

    def pc_ok(self, pid, h, now, issue=None, comments=None):
        """Приёмка свежая на момент запуска (старше 48 ч — уже «ЖДЁТ ПРИЁМКИ»)."""
        return FakePaperclip(issue=issue or good_issue(description="metaexec: acme " + pid),
                             comments=comments if comments is not None else [accept_comment(h, at=at_str(now))])

    def alerts_json(self, now):
        path = os.path.join(self.dir, "config.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(self.cfg(), f, ensure_ascii=False)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = cli.main(["--config", path, "alerts", "--json"], opener=self.opener, now=now)
        return rc, json.loads(buf.getvalue() or "[]")

    def result(self, stem="r1"):
        path = os.path.join(self.res, stem + ".md")
        if not os.path.exists(path):
            return ""
        with open(path, encoding="utf-8") as f:
            return f.read()

    def sent_count(self, *parts):
        return len(self.sent_with(*parts))

    def weekly_setup(self):
        """r1 полностью замещает группу 2100 в NOW; r2 на ту же группу подана в NOW+1 ч."""
        self.fresh()
        h1 = self.put_r1()
        self.assertEqual(self.go(NOW, self.pc_ok("r1", h1, NOW)), 0, self.lines)
        self.assertIn("replace_done", self.events())
        o2, h2 = self.req_obj("r2")
        self.put("r2.json", o2, mtime=(NOW + timedelta(hours=1)).timestamp())
        return h2

    def pc_r2(self, h2, when):
        return self.pc_ok("r2", h2, when)



    def r1_msgs(self):
        return [m for m in self.sent() if m.startswith("Заявка r1:")]


# ---------- A: Paperclip недоступен или ключ нечитаем ----------

class PaperclipDownTests(Base5):
    def test_quiet_before_deadline_no_post(self):
        self.fresh()
        self.put_r1()
        for k in range(6):  # 6 запусков за 5 часов: тишина, замены нет
            rc = self.go(NOW + timedelta(hours=k), FakePaperclip(**PC_DOWN_HTTP))
            self.assertEqual(rc, 0, self.lines)
        self.assertEqual(self.r1_msgs(), [], self.sent())
        self.assertEqual(self.posts(), [])

    def test_outcome_once_at_deadline(self):
        self.fresh()
        self.put_r1()
        for k in range(0, 61):  # каждый час, 60 часов
            self.go(NOW + timedelta(hours=k), FakePaperclip(**PC_DOWN_HTTP))
        msgs = self.r1_msgs()
        self.assertEqual(len(msgs), 1, self.sent())
        self.assertIn("не выполнена за 50 ч", msgs[0])
        self.assertIn("Paperclip не отвечает", msgs[0])
        self.assertEqual(self.posts(), [])

    def test_exception_and_bad_body_wait_not_refuse(self):
        cases = {
            "исключение opener": lambda: FakePaperclip(exc=OSError("сеть недоступна")),
            "HTTP 500 с телом": lambda: FakePaperclip(status=500),
            "нечитаемый ответ": lambda: FakePaperclip(raw="<html>не json</html>".encode("utf-8")),
        }
        for name, make in cases.items():
            with self.subTest(case=name):
                self.fresh()
                self.put_r1()
                for k in range(6):
                    self.assertEqual(self.go(NOW + timedelta(hours=k), make()), 0, self.lines)
                self.assertEqual(self.r1_msgs(), [], self.sent())
                self.assertEqual(self.posts(), [])

    def test_recovery_before_deadline_replacement_goes(self):
        self.fresh()
        self.meta.tz = "Etc/GMT-5"  # замена в 19:00 UTC = 00:00 кабинета: окно открыто
        h = self.put_r1()
        for k in range(7):
            self.go(NOW + timedelta(hours=k), FakePaperclip(**PC_DOWN_HTTP))
        when = NOW + timedelta(hours=7)
        rc = self.go(when, self.pc_ok("r1", h, when))
        self.assertEqual(rc, 0, self.lines)
        self.assertIn("replace_done", self.events(), self.lines)
        self.assertEqual(len(self.r1_msgs()), 1, self.sent())
        self.assertIn("замена сделана", self.r1_msgs()[0])

    def test_request_not_burnt_by_eight_days_of_paperclip_down_then_refused_once(self):
        self.fresh()
        self.put_r1()
        for d in range(9):
            self.go(NOW + timedelta(days=d), FakePaperclip(**PC_DOWN_HTTP))
        msgs = self.r1_msgs()
        self.assertEqual(len(msgs), 1, self.sent())  # срок 50 ч прошёл на третьи сутки — один исход
        self.assertEqual(self.posts(), [])

    def test_unreadable_key_alarm_only_after_six_hours(self):
        self.fresh()
        self.put_r1()
        with open(self.key, "w", encoding="utf-8") as f:
            f.write("")  # ключ Paperclip нечитаем
        for k in range(6):
            self.go(NOW + timedelta(hours=k), self.pc_ok("r1", "x", NOW))
        self.assertFalse([m for m in self.sent() if "ключ Paperclip не читается" in m], self.sent())
        rc = self.go(NOW + timedelta(hours=7), self.pc_ok("r1", "x", NOW))
        self.assertEqual(rc, 2, self.lines)
        self.assertTrue([m for m in self.sent() if "ключ Paperclip не читается" in m], self.sent())


# ---------- B: приёмки ещё нет ----------

class NoAcceptTests(Base5):
    def test_quiet_under_deadline(self):
        self.fresh()
        self.put_r1()
        for h in (0, 24, 47):
            rc = self.go(NOW + timedelta(hours=h), FakePaperclip())
            self.assertEqual(rc, 0, self.lines)
        self.assertEqual(self.sent(), [])
        self.assertEqual(self.posts(), [])

    def test_outcome_once_at_deadline_with_reason(self):
        self.fresh()
        self.put_r1()
        for k in range(0, 61):
            self.go(NOW + timedelta(hours=k), FakePaperclip())
        msgs = self.r1_msgs()
        self.assertEqual(len(msgs), 1, self.sent())
        self.assertIn(REFUSED_NO_ACCEPT, msgs[0])
        self.assertEqual(self.posts(), [])

    def test_accept_appears_before_deadline_replacement_goes(self):
        self.fresh()
        self.meta.tz = "Etc/GMT-5"  # окно кабинета открыто с 19:00 UTC (00:00 локально)
        h = self.put_r1()
        self.go(NOW, FakePaperclip())
        self.go(NOW + timedelta(hours=10), FakePaperclip())
        when = NOW + timedelta(hours=31)  # 19:00 UTC: приёмка до срока 50 ч — замена идёт; на 50 ч срок даёт ОТКАЗ
        self.go(when, self.pc_ok("r1", h, when))
        self.assertIn("replace_done", self.events(), self.lines)
        self.assertEqual(len(self.r1_msgs()), 1, self.sent())


# ---------- C: явный отказ ----------

def denied_issue(outcome=None, status=None):
    iss = good_issue(description="metaexec: acme r1")
    if outcome is not None:
        iss["executionState"]["lastDecisionOutcome"] = outcome
    if status is not None:
        iss["status"] = status
    return iss


class DeniedTests(Base5):
    CASES = [
        ("rejected", denied_issue(outcome="rejected")),
        ("changes_requested", denied_issue(outcome="changes_requested")),
        ("cancelled", denied_issue(status="cancelled")),
    ]

    def test_refusal_result_no_post_one_message_over_days(self):
        for name, iss in self.CASES:
            with self.subTest(case=name):
                self.fresh()
                h = self.put_r1()
                pc = lambda: self.pc_ok("r1", h, NOW, issue=iss)  # приёмка в комментарии есть, решение — отказ
                self.go(NOW, pc())
                text = self.result()
                self.assertIn("ОТКАЗ", text, self.lines)
                self.assertEqual(self.posts(), [], "замены быть не должно")
                for hh in (12, 24, 48, 96):
                    self.go(NOW + timedelta(hours=hh), pc())
                msgs = self.r1_msgs()
                self.assertEqual(len(msgs), 1, self.sent())
                self.assertIn("Paperclip отклонил приёмку", msgs[0])
                self.assertEqual(self.posts(), [])

    def test_failed_send_is_retried_until_success(self):
        self.fresh()
        h = self.put_r1()
        iss = denied_issue(outcome="rejected")
        failing = self.dcfg2()
        failing["alert_delivery"]["command"] = [sys.executable, "-c", "import sys; sys.exit(1)"]
        self.go(NOW, self.pc_ok("r1", h, NOW, issue=iss), cfg=failing)
        self.go(NOW + timedelta(hours=1), self.pc_ok("r1", h, NOW, issue=iss))
        self.assertEqual(len(self.r1_msgs()), 1, self.sent())  # первая отправка упала, вторая ушла
        self.go(NOW + timedelta(hours=30), self.pc_ok("r1", h, NOW, issue=iss))
        self.assertEqual(len(self.r1_msgs()), 1, self.sent())


# ---------- D: отсрочки до срока (окно, дневной лимит, недельный лимит) ----------

class WaitingTests(Base5):
    def test_weekly_limit_beyond_deadline_refused_at_once(self):
        h2 = self.weekly_setup()
        rc = self.go(NOW + timedelta(hours=2), self.pc_r2(h2, NOW + timedelta(hours=2)))
        self.assertEqual(rc, 2, self.lines)  # ОТКАЗ сразу, код 2 в этом запуске
        self.assertIn("ОТКАЗ", self.result("r2"), self.lines)
        msgs = [m for m in self.sent() if m.startswith("Заявка r2:")]
        self.assertEqual(len(msgs), 1, self.sent())
        self.assertIn("подайте после 29.12.2026", msgs[0].lower())

    def test_out_of_window_waits_then_replacement_goes_when_window_opens(self):
        self.fresh()
        h = self.put_r1()
        self.meta.tz = "Etc/GMT+5"  # локально 07:00 при NOW — вне окна
        rc = self.go(NOW, self.pc_ok("r1", h, NOW))
        self.assertEqual(rc, 0, self.lines)
        self.assertIn("r1: ОТЛОЖЕНО", self.lines)
        for hh in range(1, 17):  # между окнами — тихо
            when = NOW + timedelta(hours=hh)
            self.assertEqual(self.go(when, self.pc_ok("r1", h, when)), 0, self.lines)
        self.assertEqual(self.posts(), [])
        self.assertEqual(self.sent(), [])
        when = datetime(2026, 12, 23, 5, 30, tzinfo=timezone.utc)  # локально 00:30 — окно открыто
        self.go(when, self.pc_ok("r1", h, when))
        self.assertIn("replace_start", self.events(), self.lines)

    def test_daily_limit_waits_then_one_outcome_at_deadline(self):
        self.fresh()
        h = self.put_r1()
        cfg = self.dcfg2()
        cfg["daily_limit"] = 0
        for hh in range(0, 52):
            when = NOW + timedelta(hours=hh)
            self.go(when, self.pc_ok("r1", h, when), cfg=cfg)
        msgs = self.r1_msgs()
        self.assertEqual(len(msgs), 1, self.sent())
        self.assertIn("причина: дневной лимит", msgs[0])
        self.assertEqual(self.posts(), [])


# ---------- E: неизвестная причина отказа — тишина до срока, потом один исход ----------

class UnknownLaterTests(Base5):
    def test_unknown_reason_one_outcome_at_deadline(self):
        self.fresh()
        h = self.put_r1()
        with mock.patch.object(R, "run", side_effect=Refusal("обрабатывается странное")):
            for k in range(0, 52):
                when = NOW + timedelta(hours=k)
                rc = self.go(when, self.pc_ok("r1", h, when))
                if k < 50:
                    self.assertEqual(self.r1_msgs(), [], self.sent())
        msgs = self.r1_msgs()
        self.assertEqual(len(msgs), 1, self.sent())
        self.assertIn("что-то пошло не так, скажите разработчику агентства", msgs[0])


# ---------- код выхода и целостность учёта ----------

class ExitCodeTests(Base5):
    def test_refusal_run_is_alarm_next_run_is_clean(self):
        self.fresh()
        h = self.put_r1()
        iss = denied_issue(outcome="rejected")
        rc1 = self.go(NOW, self.pc_ok("r1", h, NOW, issue=iss))
        self.assertIn("ОТКАЗ", self.result(), self.lines)
        self.assertEqual(rc1, 2, self.lines)
        rc2 = self.go(NOW + timedelta(hours=1), self.pc_ok("r1", h, NOW, issue=iss))
        self.assertEqual(rc2, 0, self.lines)


class KeyUnreadableNoPulseTests(Base5):
    """Ключ Paperclip не читается — проход не успешный, auto.ok не пишем."""

    def test_unreadable_key_does_not_write_auto_ok(self):
        self.fresh()
        self.put_r1()
        with open(self.key, "w", encoding="utf-8") as f:
            f.write("")
        self.go(NOW, self.pc_ok("r1", "x", NOW))
        self.assertFalse(os.path.exists(os.path.join(self.data, "auto.ok")), self.lines)

    def test_good_key_writes_auto_ok(self):
        self.fresh()
        h = self.put_r1()
        self.go(NOW, self.pc_ok("r1", h, NOW))
        self.assertTrue(os.path.exists(os.path.join(self.data, "auto.ok")), self.lines)


if __name__ == "__main__":
    unittest.main()
