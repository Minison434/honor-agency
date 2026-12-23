"""Дыры сторожа, пачка 3: тревоги без дублей, человек по самой новой активности, доставка тревог,
пульс guard.ok, guard-status, битый журнал в alerts.

A — none_active не открывается после закрытой guard-тревоги; B — settle обновляет review;
C — human_budget: самая новая активность группы и кампании вместе;
D — доставка (notify.send, scrub, state delivery.json, замок, таймаут, битый журнал);
E — пульс guard.ok; F — guard-status; G — alerts при битом журнале.
"""
import fcntl
import json
import os
import sys
import time
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

from metaexec import texts as TX
from metaexec import autoqueue as AQ
from metaexec import cli
from tests.fakemeta import FakeFactory
from tests.test_dyry2 import Dyry2Base
from tests.test_executor import NOW
from tests import test_storozh as TS

SCRIPT = """import sys, time
with open(sys.argv[1], 'a', encoding='utf-8') as f:
    f.write(sys.stdin.read().replace('\\n', ' | ') + '\\n')
if sys.argv[2] == 'fail':
    sys.exit(1)
if sys.argv[2] == 'sleep':
    time.sleep(30)
"""


def iso(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%S+0000")


def notify():
    from metaexec import notify as N
    return N


class OwnerWatchTests(Dyry2Base):
    """A: после закрытой человеком тревоги guard_none наблюдение владельца не открывает none_active."""

    def test_none_active_not_opened_after_guard_none_closed(self):
        t0 = TS.StorozhPointTests.open_none_alert(self)
        from tests.fakemeta import FakeFactory as FF
        AQ.close_alert(self.journal, t0 + timedelta(hours=1), "r1#1", "проверил", cfg=self.cfg(),
                       factory=FF(self.meta), confirm_off=True)
        self.lines = []
        self.run_aq(now=t0 + timedelta(hours=2))
        self.assertEqual(self.kinds(), [], self.lines)


class SettleTests(Dyry2Base):
    """B: открытая guard_review при settle дольше срока обновляется до guard_settle."""

    def test_review_open_then_settle_longer_than_deadline_updates_kind(self):
        self.fresh()
        self.done()
        new = self.new_group()
        self.assertEqual(self.run_aq(now=NOW + timedelta(minutes=6)), 0, self.lines)
        self.set_group(new, "ACTIVE")
        self.set_group("2100", "PAUSED")
        self.set_ads(new, "effective_status", "PENDING_REVIEW")
        self.assertEqual(self.run_aq(now=NOW + timedelta(minutes=7)), 4, self.lines)
        self.assertEqual(self.run_aq(now=NOW + timedelta(minutes=40)), 2, self.lines)
        self.assertEqual(self.kinds(), ["guard_review"], self.lines)
        self.set_ads(new, "effective_status", "ADSET_PAUSED")  # Meta не обновила после паузы
        self.run_aq(now=NOW + timedelta(minutes=41))
        self.assertEqual(self.kinds(), ["guard_settle"], self.lines)


class HumanBudgetNewestTests(Dyry2Base):
    """C: бюджет новой группы менял человек раньше, кампанию — позже: причина называет самую новую."""

    def test_newest_of_group_and_campaign_is_named(self):
        self.fresh()
        self.done()
        new = self.new_group()
        self.budget_x10(new)
        self.act(2, "update_ad_set_budget", "777", new)
        self.act(4, "update_campaign_budget", "888", "1005")
        rc = self.run_aq(now=NOW + timedelta(minutes=6))
        self.assertEqual(rc, 2, self.lines)
        self.assertEqual(self.kinds(), ["human_budget"], self.lines)
        self.assertIn("бюджет поменял человек (actor 888", self.alerts()[0]["reason"])


class SendTests(unittest.TestCase):
    """D: notify.send — argv без shell, текст в stdin, код 0 = успех, таймаут убивает группу."""

    def setUp(self):
        import tempfile, shutil
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.out = os.path.join(self.dir, "got.txt")
        self.script = os.path.join(self.dir, "cmd.py")
        with open(self.script, "w", encoding="utf-8") as f:
            f.write(SCRIPT)

    def conf(self, mode="ok", timeout=5):
        return {"command": [sys.executable, self.script, self.out, mode], "timeout_sec": timeout}

    def test_ok_passes_utf8_text_on_stdin(self):
        ok, err = notify().send(self.conf(), "тревога r1 ")
        self.assertTrue(ok, err)
        with open(self.out, encoding="utf-8") as f:
            self.assertIn("тревога r1 ", f.read())

    def test_exit_code_not_zero_is_not_ok(self):
        ok, err = notify().send(self.conf("fail"), "x")
        self.assertFalse(ok)
        self.assertTrue(err)

    def test_missing_program_is_not_ok(self):
        ok, err = notify().send({"command": [os.path.join(self.dir, "нет-такой-программы")]}, "x")
        self.assertFalse(ok)
        self.assertTrue(err)

    def test_timeout_kills_and_is_not_ok(self):
        t = time.monotonic()
        ok, err = notify().send(self.conf("sleep", timeout=1), "x")
        self.assertFalse(ok)
        self.assertLess(time.monotonic() - t, 10)

    def test_scrub_cuts_secret_file_content_and_patterns(self):
        secret = os.path.join(self.dir, "tok.txt")
        with open(secret, "w", encoding="utf-8") as f:
            f.write("SECRETVALUE000000789\n")
        text = "a SECRETVALUE000000789 b EAAB0000000000xyz c token=abc123 d Bearer qq9 e " + "Q" * 50
        out = notify().scrub(text, [secret])
        self.assertNotIn("SECRETVALUE000000789", out)
        self.assertNotIn("EAAB0000000000xyz", out)
        self.assertNotIn("abc123", out)
        self.assertNotIn("qq9", out)
        self.assertNotIn("Q" * 50, out)


class DeliveryBase(Dyry2Base):
    """Доставка через маленький скрипт во временной папке: пишет полученный текст в log."""

    def setUp(self):
        super().setUp()
        self.log = os.path.join(self.dir, "sent.txt")
        self.script = os.path.join(self.dir, "cmd.py")
        with open(self.script, "w", encoding="utf-8") as f:
            f.write(SCRIPT)
        self.state = os.path.join(self.data, "delivery.json")

    def dcfg(self, mode="ok", timeout=5):
        c = self.cfg()
        c["alert_delivery"] = {"command": [sys.executable, self.script, self.log, mode],
                               "timeout_sec": timeout}
        return c

    def sent(self):
        if not os.path.exists(self.log):
            return []
        with open(self.log, encoding="utf-8") as f:
            return f.read().splitlines()

    def state_now(self):
        with open(self.state, encoding="utf-8") as f:
            return json.load(f)


class DeliveryTests(DeliveryBase):
    def open_one(self):
        self.fresh()
        self.done()
        self.open_cause(6, "sverka", "тестовая причина")

    def test_open_alert_sent_once_then_recorded(self):
        self.open_one()
        self.run_aq(cfg=self.dcfg(), now=NOW + timedelta(minutes=7))
        mine = [s for s in self.sent() if TX.alert("r1", "sverka") in s]
        self.assertEqual(len(mine), 1, self.sent())
        st = self.state_now()
        keys = [k for k in st if k.startswith("alert|r1#1|sverka")]
        self.assertEqual(len(keys), 1, st)
        self.assertIsNotNone(st[keys[0]]["delivered"])
        self.run_aq(cfg=self.dcfg(), now=NOW + timedelta(minutes=8))
        self.assertEqual(len([s for s in self.sent() if TX.alert("r1", "sverka") in s]), 1)

    def test_reminder_after_a_day(self):
        self.open_one()
        self.run_aq(cfg=self.dcfg(), now=NOW + timedelta(minutes=7))
        self.run_aq(cfg=self.dcfg(), now=NOW + timedelta(days=1, minutes=8))
        mine = [s for s in self.sent() if TX.alert("r1", "sverka") in s]
        self.assertEqual(len(mine), 2, self.sent())
        self.assertIn("напоминание: ", mine[1])
        self.assertNotIn("напоминание: ", mine[0])

    def test_failed_send_is_retried_next_run(self):
        self.open_one()
        self.run_aq(cfg=self.dcfg("fail"), now=NOW + timedelta(minutes=7))
        st = self.state_now()
        key = [k for k in st if k.startswith("alert|r1#1|sverka")][0]
        self.assertIsNone(st[key]["delivered"])
        self.run_aq(cfg=self.dcfg("ok"), now=NOW + timedelta(minutes=8))
        self.assertIsNotNone(self.state_now()[key]["delivered"])

    def test_timeout_does_not_stop_next_alert(self):
        """ТЗ пачки 4: после таймаута не прерываем, каждая тревога — своя попытка (в пределах бюджета)."""
        self.open_one()
        self.open_cause(6, "fail", "вторая причина")
        t = time.monotonic()
        self.run_aq(cfg=self.dcfg("sleep", timeout=1), now=NOW + timedelta(minutes=7))
        self.assertLess(time.monotonic() - t, 20)
        # исход «Заявка r1: замена сделана» тоже уходит (один раз): считаем тревоги без него
        self.assertEqual(len([m for m in self.sent() if not m.startswith("Заявка ")]), 2, self.sent())

    def test_busy_delivery_lock_skips_sending(self):
        self.open_one()
        fd = os.open(os.path.join(self.data, "delivery.lock"), os.O_RDWR | os.O_CREAT, 0o600)
        self.addCleanup(os.close, fd)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        self.run_aq(cfg=self.dcfg(), now=NOW + timedelta(minutes=7))
        self.assertEqual(self.sent(), [])

    def test_old_unseen_keys_are_pruned(self):
        """R9: запись, которую владелец не подтверждал пропавшей, по времени не трём (чужой запуск могла
        не видеть ключ); удаляем очень старые — 30 дней без появления."""
        self.fresh()
        self.done()
        with open(self.state, "w", encoding="utf-8") as f:
            json.dump({"alert|gone|x|y": {"delivered": None, "seen": iso(NOW - timedelta(days=31))},
                       "alert|recent|x|y": {"delivered": None, "seen": iso(NOW - timedelta(hours=3))}}, f)
        self.run_aq(cfg=self.dcfg(), now=NOW + timedelta(minutes=7))
        st = self.state_now()
        self.assertNotIn("alert|gone|x|y", st)
        self.assertIn("alert|recent|x|y", st)

    def test_broken_journal_sends_owner_text_without_state(self):
        self.fresh()
        self.done()
        with open(os.path.join(self.data, "journal.jsonl"), "a", encoding="utf-8") as f:
            f.write("не json\n")
        rc = self.run_aq(cfg=self.dcfg(), now=NOW + timedelta(minutes=7))
        self.assertEqual(rc, 2, self.lines)
        self.assertTrue(any(l.startswith("ВЛАДЕЛЬЦУ: сбой") for l in self.lines), self.lines)
        self.assertTrue(any(s.startswith("Автомат:") for s in self.sent()), self.sent())  # текст по правилу ТЗ (раздел 1)
        n = len(self.sent())  # R8A: сбой журнала идёт через состояние доставки; тот же текст раньше суток не шлём
        self.run_aq(cfg=self.dcfg(), now=NOW + timedelta(minutes=17))
        self.assertEqual(len(self.sent()), n, self.sent())


class PulseTests(DeliveryBase):
    """E: guard.ok пишет только удачный проход guard --once."""

    def guard(self, now, cfg=None):
        self.lines = []
        return AQ.run_guard(cfg or self.cfg(), self.token, self.opener, now=now, out=self.lines.append,
                            clock=self.ft.clock_for(now), sleep=self.ft.sleep,
                            graph_factory=FakeFactory(self.meta))

    def test_clean_pass_writes_guard_ok(self):
        self.fresh()
        self.done()
        self.guard(NOW + timedelta(minutes=6))
        path = os.path.join(self.data, "guard.ok")
        with open(path, encoding="utf-8") as f:
            self.assertEqual(datetime.fromisoformat(f.read().strip()), NOW + timedelta(minutes=6))

    def test_unread_pair_writes_no_guard_ok(self):
        self.fresh()
        self.done()
        self.meta.net = True
        self.guard(NOW + timedelta(minutes=6))
        self.assertFalse(os.path.exists(os.path.join(self.data, "guard.ok")))

    def test_auto_queue_does_not_write_guard_ok(self):
        self.fresh()
        self.done()
        self.run_aq(now=NOW + timedelta(minutes=6))
        self.assertFalse(os.path.exists(os.path.join(self.data, "guard.ok")))


class GuardStatusTests(DeliveryBase):
    """F: guard-status только читает; код 0 — пульс свежий, журнал читается, недоставленных нет."""

    def status(self, now, delivery=False, max_age=30):
        path = os.path.join(self.dir, "config.json")
        c = self.dcfg() if delivery else self.cfg()
        with open(path, "w", encoding="utf-8") as f:
            json.dump(c, f, ensure_ascii=False)
        out, rc = [], None
        import contextlib, io
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = cli.main(["--config", path, "guard-status", "--max-age", str(max_age)],
                          opener=self.opener, now=now, paperclip_opener=None)
        return rc, buf.getvalue()

    def write_ok(self, when):
        for name in ("guard.ok", "auto.ok"):  # пульс авто-очереди нужен, если в config есть auto_queue
            with open(os.path.join(self.data, name), "w", encoding="utf-8") as f:
                f.write(when.isoformat() + "\n")

    def test_no_pulse_is_code_one_and_creates_nothing(self):
        self.fresh()
        before = sorted(os.listdir(self.data))
        rc, text = self.status(NOW)
        self.assertEqual(rc, 1, text)
        self.assertEqual(sorted(os.listdir(self.data)), before)

    def test_fresh_pulse_no_alerts_is_zero(self):
        self.fresh()
        self.write_ok(NOW)
        rc, text = self.status(NOW + timedelta(minutes=5))
        self.assertEqual(rc, 0, text)

    def test_old_pulse_is_one(self):
        self.fresh()
        self.write_ok(NOW)
        rc, text = self.status(NOW + timedelta(minutes=40))
        self.assertEqual(rc, 1, text)

    def test_open_alert_with_delivery_off_counts_undelivered(self):
        self.fresh()
        self.done()
        self.open_cause(6, "sverka", "тест")
        self.write_ok(NOW + timedelta(minutes=6))
        rc, text = self.status(NOW + timedelta(minutes=7))
        self.assertEqual(rc, 1, text)
        self.assertIn("недоставлено 1", text)


class BrokenAlertsTests(DeliveryBase):
    """G: alerts при битом журнале — строка и код 2, не трейсбек."""

    def test_alerts_broken_journal_code_two(self):
        self.fresh()
        self.done()
        with open(os.path.join(self.data, "journal.jsonl"), "a", encoding="utf-8") as f:
            f.write("не json\n")
        path = os.path.join(self.dir, "config.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(self.cfg(), f, ensure_ascii=False)
        import contextlib, io
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = cli.main(["--config", path, "alerts", "--json"], opener=self.opener, now=NOW)
        self.assertEqual(rc, 2, buf.getvalue())
        items = json.loads(buf.getvalue())
        self.assertEqual(items[0]["id"], "journal")
        self.assertEqual(items[0]["kind"], "journal_broken")


class GuardBrokenTests(DeliveryBase):
    """Битый журнал в guard --once: строка владельцу, код 2, без трейсбека и без guard.ok."""

    def test_guard_broken_journal_code_two_no_pulse(self):
        self.fresh()
        self.done()
        with open(os.path.join(self.data, "journal.jsonl"), "a", encoding="utf-8") as f:
            f.write("не json\n")
        self.lines = []
        rc = AQ.run_guard(self.dcfg(), self.token, self.opener, now=NOW + timedelta(minutes=6),
                          out=self.lines.append, clock=self.ft.clock_for(NOW), sleep=self.ft.sleep,
                          graph_factory=FakeFactory(self.meta))
        self.assertEqual(rc, 2, self.lines)
        self.assertTrue(any(l.startswith("ВЛАДЕЛЬЦУ: сбой") for l in self.lines), self.lines)
        self.assertTrue(any(s.startswith("Автомат:") for s in self.sent()), self.sent())  # текст по правилу ТЗ (раздел 1)
        self.assertFalse(os.path.exists(os.path.join(self.data, "guard.ok")))


class ConfigDeliveryTests(DeliveryBase):
    """alert_delivery в config: необязательный ключ, проверка command и timeout_sec."""

    def load(self, delivery):
        from metaexec.config import load_config
        c = self.cfg()
        if delivery is not None:
            c["alert_delivery"] = delivery
        path = os.path.join(self.dir, "config.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(c, f, ensure_ascii=False)
        return load_config(path)

    def test_absent_key_means_off(self):
        self.assertNotIn("alert_delivery", self.load(None))

    def test_default_timeout_is_thirty(self):
        from metaexec.errors import Refusal
        got = self.load({"command": ["/bin/true"]})["alert_delivery"]
        self.assertEqual(got, {"command": ["/bin/true"], "timeout_sec": 30, "budget_sec": 120})
        for bad in ({"command": []}, {"command": [""]}, {"command": "x"},
                    {"command": ["x"], "timeout_sec": 0}, {"command": ["x"], "timeout_sec": True},
                    {"command": ["x"], "лишнее": 1}):
            with self.subTest(bad=bad), self.assertRaises(Refusal):
                self.load(bad)


if __name__ == "__main__":
    unittest.main()
