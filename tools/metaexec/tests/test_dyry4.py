"""Дыры сторожа, пачка 4 (ТЗ): только тесты, на 822d387 падают.

1 — отложенная заявка: код 200 на чтении старой группы — тревога сразу; прочие — после 6 запусков и 6 часов;
2 — guard-status: пульс из будущего, auto.ok, pulse_max_age_min;
3 — доставка: новая причина под открытой тревогой уходит в тот же запуск; повторы не шлются;
4 — spend_cap: тревога вместо guard_none (spend_units_confirmed false), JPY без копеек, spend-units;
5 — доставка: зависшая тревога не режет вторую, budget_sec, alert-test;
6 — полный диск: run_guard и run_once без трейсбека, код 2, доставка с текстом сбоя.
"""
import builtins
import contextlib
import errno
import io
import json
import os
import sys
import unittest
from datetime import timedelta
from unittest import mock

from metaexec import texts as TX
from metaexec import autoqueue as AQ
from metaexec import cli
from metaexec import replace as R
from metaexec.graph import GraphError
from tests.test_dyry1 import DyryBase
from tests.test_dyry3 import DeliveryBase
from tests.fakepaperclip import FakePaperclip, accept_comment, good_issue
from tests.test_executor import NOW

SCRIPT2 = """import sys, time
text = sys.stdin.read()
with open(sys.argv[1], 'a', encoding='utf-8') as f:
    f.write(text.replace('\\n', ' | ') + '\\n')
if 'HANGME' in text:
    time.sleep(30)
if 'SLEEPME' in text:
    time.sleep(1.5)
if 'FAILME' in text:
    sys.exit(1)
"""

ENOSPC_TEXT = "No space left on device"


def iso(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%S+0000")


class Base2(DeliveryBase):
    """Скрипт доставки, который пишет текст, зависает на HANGME, спит на SLEEPME, падает на FAILME."""

    def setUp(self):
        super().setUp()
        with open(self.script, "w", encoding="utf-8") as f:
            f.write(SCRIPT2)

    def dcfg2(self, timeout=5, budget=None):
        c = self.cfg()
        d = {"command": [sys.executable, self.script, self.log, "ok"], "timeout_sec": timeout}
        if budget is not None:
            d["budget_sec"] = budget
        c["alert_delivery"] = d
        return c

    def sent_with(self, *parts):
        return [s for s in self.sent() if all(p in s for p in parts)]

    def pc_at(self, h, when):
        """Приёмка, свежая на момент запуска: фикстура приёмки старше 48 ч даёт «ЖДЁТ ПРИЁМКИ» (не отсрочка)."""
        at = when.strftime("%Y-%m-%dT%H:%M:%S.000Z")
        return FakePaperclip(issue=good_issue(description="metaexec: acme r1"),
                             comments=[accept_comment(h, at=at)])

    def inject(self, code, msg):
        """Чтение старой группы 2100 падает с кодом Meta. Снять: uninject()."""
        orig_get, orig_all = self.meta.get, self.meta.get_all

        def get(path, params=None):
            if path.startswith("2100"):
                raise GraphError(code, msg)
            return orig_get(path, params)

        def get_all(path, params=None):
            if path.startswith("2100"):
                raise GraphError(code, msg)
            return orig_all(path, params)

        self.meta.get = get
        self.meta.get_all = get_all

    def uninject(self):
        self.meta.__dict__.pop("get", None)
        self.meta.__dict__.pop("get_all", None)

    def item(self, kind, minutes, reason, action="r1#1"):
        return {"id": "r1", "action_id": action, "kind": kind, "ts": iso(NOW + timedelta(minutes=minutes)),
                "reason": reason, "groups": ["2100"], "new": False}

    def run_items(self, items, minutes, cfg=None):
        """Запуск доставки с заданным списком открытых тревог (list_alerts подменён)."""
        self.items = items

        # Тест движка доставки: в тексте видны вид и причина (в проде текст — TX.alert, без причины).
        def alert_text(ident, kind, reason=None, groups=None):
            return "Реклама по заявке {}: {} {}".format(ident, kind, reason or "")
        with mock.patch.object(AQ, "list_alerts", lambda *a, **k: [dict(i) for i in self.items]), \
                mock.patch.object(TX, "alert", alert_text):
            return self.run_aq(cfg=cfg or self.dcfg2(), now=NOW + timedelta(minutes=minutes))


class DeferredTests(Base2):
    """1: ожидание заявки (ТЗ «заявка не молчит»): тревоги по заявке нет ни при каком коде; срок 50 ч от
    первого замеченного шага даёт один исход «Заявка r1: не выполнена за 50 ч, причина: ...»."""

    def test_rights_codes_wait_then_one_outcome_at_deadline(self):
        for code in (10, 102, 190, 200, 250):
            with self.subTest(code=code):
                self.fresh()
                h = self.put_r1()
                self.inject(code, "тест: нет прав на группу 2100")
                rc = self.run_aq(cfg=self.dcfg2(), pc=self.pc(h), now=NOW)
                self.assertEqual(rc, 0, self.lines)
                self.assertIn("r1: ОТЛОЖЕНО", self.lines)
                self.assertEqual(self.events(), [], "заявка не должна стартовать")
                self.assertEqual(self.kinds(), [], self.lines)
                self.assertEqual(self.sent(), [])
                self.run_aq(cfg=self.dcfg2(), pc=self.pc(h), now=NOW + timedelta(hours=50))
                msgs = [m for m in self.sent() if m.startswith("Заявка r1:")]
                self.assertEqual(len(msgs), 1, self.sent())
                self.assertIn("не выполнена за 50 ч, причина: токен или права", msgs[0])
                self.uninject()

    def test_other_code_quiet_on_first_run(self):
        self.fresh()
        h = self.put_r1()
        self.inject(1, "тест: сеть")
        rc = self.run_aq(cfg=self.dcfg2(), pc=self.pc(h), now=NOW)
        self.assertEqual(rc, 0, self.lines)
        self.assertEqual(self.kinds(), [], self.lines)
        self.assertEqual(self.sent(), [])

    def test_other_code_one_outcome_only_after_deadline(self):
        self.fresh()
        h = self.put_r1()
        self.inject(1, "тест: сеть")
        for d in range(3):  # 0, 24 и 48 ч — срок 50 ч ещё не прошёл
            self.run_aq(cfg=self.dcfg2(), pc=self.pc_at(h, NOW + timedelta(days=d)), now=NOW + timedelta(days=d))
            # исхода заявки до срока нет; системная тревога «Автомат: Meta не отвечает» — через 2 часа (п.10 части 2)
            self.assertEqual([m for m in self.sent() if m.startswith("Заявка r1:")], [], self.lines)
        self.assertLessEqual(len([m for m in self.sent() if m.startswith("Автомат:")]), 1, self.sent())
        self.run_aq(cfg=self.dcfg2(), pc=self.pc_at(h, NOW + timedelta(days=3)), now=NOW + timedelta(days=3))
        msgs = [m for m in self.sent() if m.startswith("Заявка r1:")]
        self.assertEqual(len(msgs), 1, self.sent())
        self.assertIn("сеть или сбой Meta", msgs[0])

    def test_six_quick_runs_without_six_hours_no_alarm(self):
        self.fresh()
        h = self.put_r1()
        self.inject(1, "тест: сеть")
        for k in range(7):  # 7 запусков за 6 минут
            self.run_aq(cfg=self.dcfg2(), pc=self.pc(h), now=NOW + timedelta(minutes=k))
        self.assertEqual(self.kinds(), [], self.lines)

    def test_error_gone_request_goes_without_alarm(self):
        self.fresh()
        h = self.put_r1()
        self.inject(200, "тест: нет прав на группу 2100")
        self.assertEqual(self.run_aq(cfg=self.dcfg2(), pc=self.pc(h), now=NOW), 0, self.lines)
        self.uninject()
        rc = self.run_aq(cfg=self.dcfg2(), pc=self.pc(h), now=NOW + timedelta(minutes=1))
        self.assertEqual(rc, 0, self.lines)
        self.assertIn("replace_done", self.events(), self.lines)
        self.assertNotIn("ОТКАЗ", self.lines, self.lines)
        self.assertEqual(self.kinds(), [], self.lines)


class PulseTests(DeliveryBase):
    """2: guard-status — пульс из будущего, auto.ok, pulse_max_age_min."""

    def status(self, now, extra=None):
        c = self.cfg()
        c.update(extra or {})
        path = os.path.join(self.dir, "config.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(c, f, ensure_ascii=False)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = cli.main(["--config", path, "guard-status"], opener=self.opener, now=now, paperclip_opener=None)
        return rc, buf.getvalue()

    def stamp(self, name, when):
        with open(os.path.join(self.data, name), "w", encoding="utf-8") as f:
            f.write(iso(when) + "\n")

    def test_future_pulse_over_five_minutes_is_code_one(self):
        self.fresh()
        self.stamp("guard.ok", NOW + timedelta(hours=1))
        self.stamp("auto.ok", NOW)
        rc, text = self.status(NOW)
        self.assertEqual(rc, 1, text)
        self.assertIn("будущ", text)

    def test_future_pulse_within_five_minutes_is_fine(self):
        self.fresh()
        self.stamp("guard.ok", NOW + timedelta(minutes=3))
        self.stamp("auto.ok", NOW)
        rc, text = self.status(NOW)
        self.assertEqual(rc, 0, text)
        self.assertNotIn("будущ", text)

    def test_auto_queue_without_auto_ok_is_code_one(self):
        self.fresh()
        self.stamp("guard.ok", NOW)
        rc, text = self.status(NOW)
        self.assertEqual(rc, 1, text)

    def test_old_auto_ok_is_code_one(self):
        self.fresh()
        self.stamp("guard.ok", NOW)
        self.stamp("auto.ok", NOW - timedelta(minutes=40))
        rc, text = self.status(NOW)
        self.assertEqual(rc, 1, text)

    def test_successful_auto_queue_pass_writes_auto_ok(self):
        self.fresh()
        h = self.put_r1()
        self.assertEqual(self.run_aq(pc=self.pc(h)), 0, self.lines)
        self.assertTrue(os.path.exists(os.path.join(self.data, "auto.ok")))

    def test_pulse_max_age_config_is_used(self):
        self.fresh()
        self.stamp("guard.ok", NOW - timedelta(minutes=40))
        self.stamp("auto.ok", NOW - timedelta(minutes=40))
        rc, text = self.status(NOW, {"pulse_max_age_min": {"guard": 60, "auto_queue": 60}})
        self.assertEqual(rc, 0, text)


class SpendTests(DyryBase):
    """4: spend_cap без spend_units_confirmed — тревога spend_cap, не блокирует; JPY без копеек."""

    def alerts(self):
        return AQ.list_alerts(self.journal, self.data, self.res)

    def test_account_cap_exhausted_is_spend_cap_alert_with_raw_numbers(self):
        self.fresh()
        self.done()
        self.meta.spend_cap, self.meta.amount_spent = 1000, 1000
        rc = self.run_aq(now=NOW + timedelta(minutes=1))
        self.assertEqual(rc, 2, self.lines)
        self.assertEqual(self.kinds(), ["spend_cap"], self.lines)
        reason = self.alerts()[0]["reason"]
        self.assertIn("amount_spent 1000", reason)
        self.assertIn("spend_cap 1000", reason)

    def test_spend_cap_alert_does_not_block_new_request(self):
        self.fresh()
        self.done()
        self.meta.spend_cap, self.meta.amount_spent = 1000, 1000
        self.run_aq(now=NOW + timedelta(minutes=1))
        self.assertEqual(self.kinds(), ["spend_cap"], self.lines)
        self.assertIsNone(R.alert_blocker(self.journal.records(), "act_1"))

    def test_spend_cap_alert_self_closes_when_lifted(self):
        self.fresh()
        self.done()
        self.meta.spend_cap, self.meta.amount_spent = 1000, 1000
        self.run_aq(now=NOW + timedelta(minutes=1))
        self.assertEqual(self.kinds(), ["spend_cap"], self.lines)
        self.meta.amount_spent = 10
        rc = self.run_aq(now=NOW + timedelta(minutes=2))
        self.assertEqual(rc, 0, self.lines)
        self.assertEqual(self.kinds(), [], self.lines)

    def test_spend_units_confirmed_true_keeps_guard_none(self):
        self.fresh()
        self.done()
        self.meta.spend_cap, self.meta.amount_spent = 1000, 1000
        rc = self.run_aq(cfg=self.cfg(spend_units_confirmed=True), now=NOW + timedelta(minutes=1))
        self.assertEqual(rc, 2, self.lines)
        self.assertEqual(self.kinds(), ["guard_none"], self.lines)

    def test_jpy_campaign_500_of_1000_not_exhausted(self):
        self.fresh()
        self.done()
        self.meta.currency = "JPY"
        self.meta.objs["1005"]["spend_cap"] = 1000
        self.meta.insights["1005"] = ["500"]
        rc = self.run_aq(now=NOW + timedelta(minutes=1))
        self.assertEqual(rc, 0, self.lines)
        self.assertEqual(self.kinds(), [], self.lines)

    def test_jpy_campaign_1000_of_1000_exhausted(self):
        self.fresh()
        self.done()
        self.meta.currency = "JPY"
        self.meta.objs["1005"]["spend_cap"] = 1000
        self.meta.insights["1005"] = ["1000"]
        self.run_aq(now=NOW + timedelta(minutes=1))
        self.assertEqual(self.kinds(), ["spend_cap"], self.lines)


class SpendUnitsCmdTests(DyryBase):
    """4: spend-units — только GET, печатает сырые суммы и вывод о единицах."""

    def units(self):
        path = os.path.join(self.dir, "config.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(self.cfg(), f, ensure_ascii=False)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = cli.main(["--config", path, "--token-file", self.token, "spend-units", "--account", "act_1"],
                          opener=self.opener, now=NOW, paperclip_opener=None)
        return rc, buf.getvalue()

    def test_minor_units(self):
        self.fresh()
        self.meta.spend_cap, self.meta.amount_spent = 100000, 5000
        self.meta.account_insights = ["30.00", "20.00"]
        rc, text = self.units()
        self.assertEqual(rc, 0, text)
        self.assertIn("5000", text)
        self.assertIn("100000", text)
        self.assertIn("минорн", text)
        self.assertNotIn("не определено", text)
        self.assertEqual(self.meta.post_attempts, 0)
        self.assertTrue(all(c[0] in ("GET", "GET_ALL") for c in self.meta.calls), self.meta.calls)
        self.assertTrue(any(c[0] == "GET_ALL" and c[1] == "act_1/insights" and c[2].get("date_preset") == "maximum"
                            for c in self.meta.calls), self.meta.calls)

    def test_major_units(self):
        self.fresh()
        self.meta.spend_cap, self.meta.amount_spent = 100000, 50
        self.meta.account_insights = ["50"]
        rc, text = self.units()
        self.assertEqual(rc, 0, text)
        self.assertIn("основн", text)
        self.assertNotIn("минорн", text)

    def test_undefined_units(self):
        self.fresh()
        self.meta.spend_cap, self.meta.amount_spent = 100000, 77
        self.meta.account_insights = ["50"]
        rc, text = self.units()
        self.assertEqual(rc, 0, text)
        self.assertIn("не определено", text)


class AlertDeliveryTests(Base2):
    """3 и 5: доставка — новая причина сразу, повторы не шлются; зависшая тревога не режет вторую."""

    def test_same_cause_new_reason_sent_in_next_run(self):
        self.fresh()
        self.run_items([self.item("sverka", 0, "тест: расхождение в группе 2100")], 1)
        self.assertEqual(len(self.sent_with("sverka")), 1, self.sent())
        self.run_items([self.item("sverka", 0, "тест: расхождение в группе 2100 и в группе 2200")], 2)
        self.assertEqual(len(self.sent_with("группе 2200")), 1, self.sent())

    def test_other_cause_under_sent_alert_goes_in_next_run(self):
        self.fresh()
        self.run_items([self.item("sverka", 0, "тест: расхождение")], 1)
        self.run_items([self.item("sverka", 0, "тест: расхождение"),
                        self.item("guard_unread", 2, "тест: пара не прочитана")], 2)
        self.assertEqual(len(self.sent_with("guard_unread")), 1, self.sent())

    def test_downgrade_guard_unread_to_guard_none_sent_at_once(self):
        self.fresh()
        self.run_items([self.item("guard_unread", 0, "тест: не прочитано")], 1)
        self.run_items([self.item("guard_none", 0, "тест: ни одна группа не крутится")], 2)
        self.assertEqual(len(self.sent_with("guard_none")), 1, self.sent())

    def test_same_cause_new_numbers_not_resent(self):
        self.fresh()
        self.run_items([self.item("sverka", 0, "тест: расхождение 3 группы")], 1)
        self.run_items([self.item("sverka", 30, "тест: расхождение 4 группы")], 61)
        self.assertEqual(len(self.sent_with("sverka")), 1, self.sent())

    def test_oscillation_one_send_per_content(self):
        self.fresh()
        a = self.item("sverka", 0, "тест: расхождение A")
        b = self.item("guard_unread", 5, "тест: пара B")
        for m, it in zip(range(1, 5), [a, b, a, b]):
            self.run_items([it], m)
        self.assertEqual(len(self.sent_with("расхождение A")), 1, self.sent())
        self.assertEqual(len(self.sent_with("пара B")), 1, self.sent())

    def test_hanging_first_alert_does_not_block_second(self):
        self.fresh()
        items = [self.item("sverka", 0, "HANGME тест: зависла"), self.item("guard_unread", 1, "тест: обычная")]
        self.run_items(items, 1, cfg=self.dcfg2(timeout=1))
        self.assertEqual(len(self.sent_with("обычная")), 1, self.sent())

    def test_failed_alert_retried_last_next_run(self):
        self.fresh()
        self.run_items([self.item("sverka", 0, "FAILME тест: упала")], 1)
        self.run_items([self.item("sverka", 0, "FAILME тест: упала"),
                        self.item("guard_unread", 2, "тест: новая")], 2)
        lines = self.sent()
        new_at = [i for i, s in enumerate(lines) if "новая" in s]
        failed_at = [i for i, s in enumerate(lines) if "упала" in s]
        self.assertTrue(new_at, lines)
        self.assertEqual(len(failed_at), 2, lines)
        self.assertLess(new_at[0], failed_at[-1], lines)

    def test_budget_bounds_total_send_time(self):
        self.fresh()
        items = [self.item("sverka", 0, "SLEEPME тест: раз"), self.item("guard_unread", 0, "SLEEPME тест: два"),
                 self.item("guard_none", 0, "SLEEPME тест: три")]
        self.run_items(items, 1, cfg=self.dcfg2(timeout=5, budget=2))
        attempts = len(self.sent())
        self.assertGreaterEqual(attempts, 1, self.sent())
        self.assertLessEqual(attempts, 2, self.sent())


class AlertTestCmdTests(Base2):
    """5: alert-test — проба через настроенную команду."""

    def run_cli(self, cfg):
        path = os.path.join(self.dir, "config.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = cli.main(["--config", path, "alert-test"], opener=self.opener, now=NOW, paperclip_opener=None)
        return rc

    def test_ok_sends_probe_and_code_zero(self):
        self.fresh()
        rc = self.run_cli(self.dcfg2())
        self.assertEqual(rc, 0)
        self.assertTrue(self.sent_with("проверка"), self.sent())

    def test_command_failure_is_code_one(self):
        self.fresh()
        c = self.cfg()
        c["alert_delivery"] = {"command": [sys.executable, "-c", "import sys; sys.exit(1)"], "timeout_sec": 5}
        self.assertEqual(self.run_cli(c), 1)

    def test_no_delivery_configured_is_code_one(self):
        self.fresh()
        self.assertEqual(self.run_cli(self.cfg()), 1)


class DiskFullTests(Base2):
    """6: полный диск — подмена записей ENOSPC; нет трейсбека, код 2, доставка с текстом сбоя."""

    def full_disk(self):
        """Записи в data_dir и results_dir падают ENOSPC; остальное (запуск команды доставки) — как есть."""
        real_open, real_os_open, real_replace = builtins.open, os.open, os.replace
        roots = (self.data, self.res)

        def inside(p):
            return isinstance(p, (str, bytes, os.PathLike)) and any(
                os.fsdecode(os.fspath(p)).startswith(r) for r in roots)

        def fopen(file, mode="r", *a, **kw):
            if any(ch in mode for ch in "wax+") and inside(file):
                raise OSError(errno.ENOSPC, ENOSPC_TEXT)
            return real_open(file, mode, *a, **kw)

        def fos_open(path, flags, *a, **kw):
            if inside(path) and flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_APPEND):
                raise OSError(errno.ENOSPC, ENOSPC_TEXT)
            return real_os_open(path, flags, *a, **kw)

        def freplace(src, dst, *a, **kw):
            if inside(dst):
                raise OSError(errno.ENOSPC, ENOSPC_TEXT)
            return real_replace(src, dst, *a, **kw)

        return mock.patch.object(builtins, "open", fopen), mock.patch.object(os, "open", fos_open), \
            mock.patch.object(os, "replace", freplace)

    def test_run_guard_full_disk_code_two_and_delivered(self):
        self.fresh()
        p1, p2, p3 = self.full_disk()
        with p1, p2, p3:
            rc = AQ.run_guard(self.dcfg2(), self.token, self.opener, now=NOW, out=self.lines.append)
        self.assertEqual(rc, 2, self.lines)
        self.assertTrue(self.sent_with("Автомат:"), self.sent())

    def test_run_once_full_disk_code_two_and_delivered(self):
        self.fresh()
        p1, p2, p3 = self.full_disk()
        with p1, p2, p3:
            rc = self.run_aq(cfg=self.dcfg2(), now=NOW)
        self.assertEqual(rc, 2, self.lines)
        self.assertTrue(self.sent_with("Автомат:"), self.sent())
        self.assertTrue(any(ENOSPC_TEXT in l or "диска" in l for l in self.lines), self.lines)


if __name__ == "__main__":
    unittest.main()


class Pack4Tests(Base2):
    """Правки после приёмки доставки и отсрочек: fail_at — последний сбой; guard-status — fail_at
    у доставленной тревоги недоставлено; вернувшаяся тревога ждёт час; sweep — итог замены; cap — охват."""

    def status(self, now, max_age=30):
        path = os.path.join(self.dir, "config.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(self.dcfg2(), f, ensure_ascii=False)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = cli.main(["--config", path, "guard-status", "--max-age", str(max_age)],
                          opener=self.opener, now=now, paperclip_opener=None)
        return rc, buf.getvalue()

    def write_ok(self, when):
        for name in ("guard.ok", "auto.ok"):
            with open(os.path.join(self.data, name), "w", encoding="utf-8") as f:
                f.write(when.isoformat() + "\n")

    def test_fail_at_is_last_failure_so_failing_alerts_alternate(self):
        self.fresh()
        items = [self.item("sverka", 0, "SLEEPME FAILME тест A"),
                 self.item("guard_unread", 0, "SLEEPME FAILME тест B")]
        for m in (1, 2, 3, 4):
            self.run_items(items, m, cfg=self.dcfg2(timeout=5, budget=1))
        self.assertEqual(len(self.sent_with("тест A")), 2, self.sent())
        self.assertEqual(len(self.sent_with("тест B")), 2, self.sent())

    def test_delivered_entry_with_fail_at_counts_undelivered(self):
        self.fresh()
        self.done()
        self.open_cause(6, "sverka", "тест")
        self.run_aq(cfg=self.dcfg2(), now=NOW + timedelta(minutes=7))
        st = self.state_now()
        keys = [k for k in st if k.startswith("alert|r1#1|sverka")]
        self.assertEqual(len(keys), 1, st)
        self.assertIsNotNone(st[keys[0]]["delivered"], st)
        st[keys[0]]["fail_at"] = iso(NOW + timedelta(minutes=8))
        with open(self.state, "w", encoding="utf-8") as f:
            json.dump(st, f, ensure_ascii=False)
        self.write_ok(NOW + timedelta(minutes=9))
        rc, text = self.status(NOW + timedelta(minutes=10))
        self.assertEqual(rc, 1, text)
        self.assertIn("недоставлено 1", text)

    def test_returned_alert_waits_an_hour_after_last_send(self):
        self.fresh()
        self.run_items([self.item("sverka", 0, "тест: G")], 1)
        self.assertEqual(len(self.sent_with("тест: G")), 1, self.sent())
        self.run_items([], 10)
        self.run_items([self.item("sverka", 0, "тест: G")], 30)
        self.assertEqual(len(self.sent_with("тест: G")), 1, self.sent())
        self.run_items([self.item("sverka", 0, "тест: G")], 70)
        self.assertEqual(len(self.sent_with("тест: G")), 2, self.sent())  # R9: пол 1 ч от отправки (1 мин) прошёл
        self.run_items([self.item("sverka", 0, "тест: G")], 1442)
        self.assertEqual(len(self.sent_with("тест: G")), 2, self.sent())  # та же причина: напоминание — с 70 мин + сутки

    def test_sweep_drops_reason_when_request_has_outcome(self):
        """Причины живут в учёте (auto.queue.jsonl, П.2 rev10), в auto.deferred.json остаётся только ключ
        Paperclip: старые причины по id уходят при любом исходе и при открытой заявке (меняли: раньше открытая
        заявка держала причину в deferred — два механизма запрещены)."""
        import types
        from metaexec import aqueue as AQUEUE
        for name, rec, kept in (
                ("done", {"k": "outcome", "id": "r1", "sha": "x", "status": "ГОТОВО", "text": "t",
                          "at": iso(NOW)}, False),
                ("open", {"k": "seen", "id": "r1", "sha": "x", "at": iso(NOW)}, False)):
            with self.subTest(case=name):
                os.remove(os.path.join(self.data, AQUEUE.QUEUE_NAME)) if os.path.exists(
                    os.path.join(self.data, AQUEUE.QUEUE_NAME)) else None
                AQUEUE.append(self.data, rec)
                AQ._write_deferred(self.data, {"r1": {"sha": "x", "reason": "тест", "at": iso(NOW)}})
                ctx = types.SimpleNamespace(cfg={"data_dir": self.data})
                AQ._sweep_deferred(ctx)
                self.assertEqual("r1" in AQ._read_deferred(self.data), kept)

    def test_open_cap_alert_keeps_pair_covered_without_term(self):
        self.fresh()
        self.done()
        self.open_cause(6, "spend_cap", "тест: лимит")
        rs = AQ._by_action(self.journal)["r1#1"]
        self.assertTrue(AQ._covered(rs, NOW + timedelta(days=8)))
