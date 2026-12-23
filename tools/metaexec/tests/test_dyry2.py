"""Дыры сторожа, пачка 2: тревоги по причинам, самозакрытие, лимиты расходов, start_time, settle, человек.

A — несколько причин тревоги на одну замену; B — сверка открывает sverka, сторож её не трогает;
C — guard_review самозакрывается; D — start_time в будущем; E — spend_cap; F — settle;
G — человек (активности кабинета); H — блокировка новых замен по причине.
"""
import os
import unittest
from datetime import timedelta

from metaexec import autoqueue as AQ
from metaexec import replace as R
from metaexec.journal import Journal
from tests.fakemeta import FakeFactory
from tests.test_dyry1 import DyryBase
from tests.test_executor import NOW

ALERT = "OWNER-ALERT-r1.md"


def iso(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%S+0000")


class Dyry2Base(DyryBase):
    def alerts(self):
        return AQ.list_alerts(self.journal, self.data, self.res)

    def path(self):
        return os.path.join(self.res, ALERT)

    def text(self):
        with open(self.path(), encoding="utf-8") as f:
            return f.read()

    def set_ads(self, gid, field, value):
        for a in self.ads_of(gid):
            self.meta.objs[a][field] = value

    def act(self, minutes, event_type, actor, obj):
        self.meta.acts.append({"event_time": iso(NOW + timedelta(minutes=minutes)),
                               "event_type": event_type, "actor_id": actor, "object_id": obj})

    def budget_x10(self, gid):
        base = float(self.meta.objs[gid].get("daily_budget") or 100)
        self.meta.objs[gid]["daily_budget"] = str(int(base) * 10)

    def open_cause(self, minutes, kind, reason):
        rs = AQ._by_action(self.journal)["r1#1"]
        AQ._open_alert(self.journal, rs, NOW + timedelta(minutes=minutes), "r1#1", kind, reason,
                       ["2100"], self.res, lambda x: None)


class CausesTests(Dyry2Base):
    """A: две причины на одну замену: файл содержит обе, закрытие по причине убирает только её."""

    def test_two_causes_file_and_partial_close(self):
        self.fresh()
        self.done()
        self.meta.net = True
        # тревога сторожа — через 2 часа от первого сбоя (п.10 части 2): первый сбой на 1-й минуте, последний — за 2 ч
        for i in (1, 61, 122):
            self.run_aq(now=NOW + timedelta(minutes=i))
        self.assertEqual(self.kinds(), ["guard_unread"], self.lines)
        self.open_cause(4, "sverka", "тест: вторая причина")
        self.assertEqual(sorted(self.kinds()), ["guard_unread", "sverka"], self.lines)
        self.assertIn("guard_unread", self.text())
        self.assertIn("sverka", self.text())
        self.meta.net = False
        self.run_aq(now=NOW + timedelta(minutes=5))  # сторож видит RUNNING и закрывает только guard
        self.assertEqual(self.kinds(), ["sverka"], self.lines)
        self.assertTrue(os.path.exists(self.path()))
        self.assertIn("sverka", self.text())
        self.assertNotIn("guard_unread", self.text())
        AQ.close_alert(self.journal, NOW + timedelta(minutes=6), "r1#1", "проверил вручную",
                       cfg=self.cfg(), factory=FakeFactory(self.meta))
        self.assertEqual(self.kinds(), [], self.lines)
        self.assertFalse(os.path.exists(self.path()))


class SverkaRecheckTests(Dyry2Base):
    """B: сверка находит бюджет новой (x10), открывает sverka; самозакрытие guard её не трогает."""

    def test_sverka_by_recheck_survives_guard_self_close(self):
        self.fresh()
        self.done()
        self.meta.net = True
        # тревога сторожа — через 2 часа от первого сбоя (п.10 части 2): первый сбой на 1-й минуте, последний — за 2 ч
        for i in (1, 61, 122):
            self.run_aq(now=NOW + timedelta(minutes=i))
        self.assertEqual(self.kinds(), ["guard_unread"], self.lines)
        self.meta.net = False
        self.budget_x10(self.new_group())
        rc = self.run_aq(now=NOW + timedelta(days=1, hours=1))  # метки 5 мин, 1 ч, 24 ч уже due
        self.assertEqual(rc, 2, self.lines)
        self.assertEqual(self.kinds(), ["sverka"], self.lines)
        self.assertTrue(os.path.exists(self.path()))
        closes = [r for r in self.journal.records() if r.get("event") == "replace_alert_close"]
        self.assertEqual(closes[-1]["request"].get("cause"), "guard", closes)
        self.assertEqual(self.guard_kinds(), [], self.lines)


class SelfCloseReviewTests(Dyry2Base):
    """C: guard_review самозакрывается, когда Meta одобрила и группа крутится."""

    def test_guard_review_closes_when_approved(self):
        self.fresh()
        self.done()
        new = self.new_group()
        self.assertEqual(self.run_aq(now=NOW + timedelta(minutes=6)), 0, self.lines)  # метка 5 мин записана
        self.set_group(new, "ACTIVE")
        self.set_group("2100", "PAUSED")
        self.set_ads(new, "effective_status", "PENDING_REVIEW")
        self.assertEqual(self.run_aq(now=NOW + timedelta(minutes=7)), 4, self.lines)
        self.assertEqual(self.run_aq(now=NOW + timedelta(minutes=40)), 2, self.lines)
        self.assertEqual(self.kinds(), ["guard_review"], self.lines)
        self.set_ads(new, "effective_status", "ACTIVE")
        rc = self.run_aq(now=NOW + timedelta(minutes=41))
        self.assertEqual(rc, 0, self.lines)
        self.assertEqual(self.kinds(), [], self.lines)
        self.assertFalse(os.path.exists(self.path()))


class StartTimeTests(Dyry2Base):
    """D: группа ACTIVE со start_time в будущем — не крутится и не на проверке: состояние none."""

    def test_start_time_in_future_is_none_with_text(self):
        self.fresh()
        self.done()
        self.meta.objs[self.new_group()]["start_time"] = "2026-12-23T10:00:00+0000"
        rc = self.run_aq(now=NOW + timedelta(minutes=1))
        self.assertEqual(rc, 2, self.lines)
        self.assertEqual(self.kinds(), ["guard_none"], self.lines)
        self.assertIn("start_time в будущем: 2026-12-23T10:00:00+0000", self.alerts()[0]["reason"])


class SpendCapTests(Dyry2Base):
    """E: spend_cap кабинета и кампании. Единицы кабинета и insights не подтверждены (см. autoqueue)."""

    def test_account_cap_exhausted_is_none(self):
        self.fresh()
        self.done()
        self.meta.spend_cap, self.meta.amount_spent = 1000, 1000
        rc = self.run_aq(cfg=self.cfg(spend_units_confirmed=True), now=NOW + timedelta(minutes=1))  # единицы подтверждены
        self.assertEqual(rc, 2, self.lines)
        self.assertEqual(self.kinds(), ["guard_none"], self.lines)
        self.assertIn("лимит расходов кабинета исчерпан", self.alerts()[0]["reason"])

    def test_account_cap_not_reached_is_running(self):
        self.fresh()
        self.done()
        self.meta.spend_cap, self.meta.amount_spent = 1000, 999
        rc = self.run_aq(now=NOW + timedelta(minutes=1))
        self.assertEqual(rc, 0, self.lines)
        self.assertEqual(self.kinds(), [], self.lines)

    def test_campaign_cap_exhausted_is_none(self):
        self.fresh()
        self.done()
        self.meta.objs["1005"]["spend_cap"] = 10000  # минорные единицы: 100.00
        self.meta.insights["1005"] = ["60.00", "40.00"]
        rc = self.run_aq(cfg=self.cfg(spend_units_confirmed=True), now=NOW + timedelta(minutes=1))
        self.assertEqual(rc, 2, self.lines)
        self.assertEqual(self.kinds(), ["guard_none"], self.lines)
        self.assertIn("лимит расходов кампании исчерпан", self.alerts()[0]["reason"])

    def test_campaign_cap_not_reached_is_running(self):
        self.fresh()
        self.done()
        self.meta.objs["1005"]["spend_cap"] = 10000
        self.meta.insights["1005"] = ["60.00"]
        rc = self.run_aq(now=NOW + timedelta(minutes=1))
        self.assertEqual(rc, 0, self.lines)
        self.assertEqual(self.kinds(), [], self.lines)


class SettleTests(Dyry2Base):
    """F: Meta ещё не обновила объявления после паузы старой: settle ждёт как review, потом тревога."""

    def setup_settle(self):
        self.fresh()
        self.done()
        self.assertEqual(self.run_aq(now=NOW + timedelta(minutes=6)), 0, self.lines)  # метка 5 мин записана
        new = self.new_group()
        self.set_ads(new, "effective_status", "ADSET_PAUSED")
        return new

    def test_settle_quiet_then_alarm_after_thirty_minutes(self):
        self.setup_settle()
        self.assertEqual(self.run_aq(now=NOW + timedelta(minutes=7)), 4, self.lines)
        self.assertEqual(self.kinds(), [], self.lines)
        self.assertEqual(self.run_aq(now=NOW + timedelta(minutes=40)), 2, self.lines)
        self.assertEqual(self.kinds(), ["guard_settle"], self.lines)

    def test_settle_active_before_deadline_no_alarm(self):
        new = self.setup_settle()
        self.assertEqual(self.run_aq(now=NOW + timedelta(minutes=7)), 4, self.lines)
        self.set_ads(new, "effective_status", "ACTIVE")
        self.assertEqual(self.run_aq(now=NOW + timedelta(minutes=10)), 0, self.lines)
        self.assertEqual(self.kinds(), [], self.lines)

    def test_settle_alarm_self_closes_when_active(self):
        new = self.setup_settle()
        self.run_aq(now=NOW + timedelta(minutes=7))
        self.assertEqual(self.run_aq(now=NOW + timedelta(minutes=40)), 2, self.lines)
        self.set_ads(new, "effective_status", "ACTIVE")
        self.assertEqual(self.run_aq(now=NOW + timedelta(minutes=41)), 0, self.lines)
        self.assertEqual(self.kinds(), [], self.lines)


class HumanTests(Dyry2Base):
    """G: активности кабинета. Наш actor (me = 900) — не человек; пустой и «0» — не человек."""

    def test_g1_human_paused_group_named_in_alarm(self):
        self.fresh()
        self.done()
        new = self.new_group()
        self.set_group(new, "PAUSED")
        self.set_group("2100", "PAUSED")
        self.act(2, "update_ad_set_run_status", "777", new)
        rc = self.run_aq(now=NOW + timedelta(minutes=3))
        self.assertEqual(rc, 2, self.lines)
        self.assertEqual(self.kinds(), ["guard_none"], self.lines)
        reason = self.alerts()[0]["reason"]
        self.assertIn("выключил человек (actor 777", reason)
        self.assertIn("--confirm-none-running", reason)

    def test_g1_own_actor_keeps_plain_text(self):
        self.fresh()
        self.done()
        new = self.new_group()
        self.set_group(new, "PAUSED")
        self.set_group("2100", "PAUSED")
        self.act(2, "update_ad_set_run_status", "900", new)  # наш пользователь (me)
        self.run_aq(now=NOW + timedelta(minutes=3))
        self.assertEqual(self.kinds(), ["guard_none"], self.lines)
        self.assertNotIn("выключил человек", self.alerts()[0]["reason"])

    def test_g2_human_budget_kind(self):
        self.fresh()
        self.done()
        new = self.new_group()
        self.budget_x10(new)
        self.act(2, "update_ad_set_budget", "777", new)
        rc = self.run_aq(now=NOW + timedelta(minutes=6))
        self.assertEqual(rc, 2, self.lines)
        self.assertEqual(self.kinds(), ["human_budget"], self.lines)
        self.assertIn("бюджет поменял человек (actor 777", self.alerts()[0]["reason"])

    def test_g2_without_activity_is_sverka(self):
        self.fresh()
        self.done()
        self.budget_x10(self.new_group())
        rc = self.run_aq(now=NOW + timedelta(minutes=6))
        self.assertEqual(rc, 2, self.lines)
        self.assertEqual(self.kinds(), ["sverka"], self.lines)


class BlockTests(Dyry2Base):
    """H: human_budget и srok не блокируют новые замены; sverka и guard_none — блокируют."""

    def test_human_budget_does_not_block_new_request(self):
        self.fresh()
        self.done()
        self.open_cause(1, "human_budget", "тест: бюджет поменял человек")
        self.assertIsNone(R.alert_blocker(self.journal.records(), "act_1"))

    def test_sverka_blocks_new_request(self):
        self.fresh()
        self.done()
        self.open_cause(1, "sverka", "тест: расхождение")
        self.assertEqual(R.alert_blocker(self.journal.records(), "act_1"), "r1")

    def test_guard_none_blocks_new_request(self):
        self.fresh()
        self.done()
        self.open_cause(1, "guard_none", "тест: ни одна группа не крутится")
        self.assertEqual(R.alert_blocker(self.journal.records(), "act_1"), "r1")


if __name__ == "__main__":
    unittest.main()
