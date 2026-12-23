"""Пять правок проверки: имена test_p1_..test_p5_. Каждый пункт падает на 916ad24.

p1 from перед каждой записью; p2 пространства id планов; p3 креатив и группа в enhancements;
p4 имена из Meta в инструкции; p5 настройки группы в manual check и срок клиента при приёмке.
Охранные тесты помечены «охранный». Сети нет.
"""

import copy
import unittest
from datetime import datetime, timezone

from metaexec import manual as MN
from metaexec.cli import _journal_client
from metaexec.errors import Refusal
from metaexec.executor import resolve
from tests.test_executor import ACC, NOW, Base, budget, create_adset, make_prop, rename
from tests.test_fixes import ADSET, BASE, CASES
from tests.test_manual import (AD_ID, CMA_ON, CR_ID, ENH_ON, GROUP_SETTINGS, SHA, EnhFactory,
                               ManualBase, ad_obj)


def hook_post(meta, fn):
    """После каждого POST в FakeMeta вызывает fn(path, params): имитирует человека между записями."""
    orig = meta.post

    def post(path, params=None):
        res = orig(path, params)
        fn(path, dict(params or {}))
        return res
    meta.post = post


def stopped_notes(events):
    return [r["note"] for r in events if r.get("event") == "stopped"]


# ---------- п.1: from перед каждой записью ----------

class P1Tests(Base):
    def human_once(self, change):
        """Человек меняет объект один раз — сразу после записи переименования кампании 1001."""
        fired = []

        def fn(path, params):
            if not fired and path == "1001" and "name" in params:
                fired.append(path)
                change()
        hook_post(self.meta, fn)

    def test_p1_budget_changed_between_writes_stops(self):
        prop, h = make_prop([rename(), budget()])
        self.human_once(lambda: self.meta.objs["1001"].update(daily_budget="100"))
        with self.assertRaisesRegex(Refusal, r"выполнено: p1#1; не выполнено: p1#2"):
            self.apply(prop, h)
        self.assertEqual(self.meta.objs["1001"]["name"], "Camp A2")
        self.assertEqual([c for c in self.meta.calls
                          if c[0] == "POST" and "daily_budget" in c[2]], [])
        notes = stopped_notes(self.events("p1#2"))
        self.assertEqual(len(notes), 1)
        self.assertIn("бюджет 100 не равен from 500", notes[0])
        self.assertIn("выполнено: p1#1; не выполнено: p1#2", notes[0])
        with self.assertRaisesRegex(Refusal, "не недоведено"):
            resolve("p1#2", "failed", "проверка", h, self.cfg, self.journal, NOW, out=self.out)

    def test_p1_name_taken_between_writes_stops(self):
        prop, h = make_prop([rename(), create_adset()])
        self.human_once(lambda: self.meta.add("adset", "7777", "Set X", campaign_id="1004"))
        with self.assertRaisesRegex(Refusal, r"выполнено: p1#1; не выполнено: p1#2"):
            self.apply(prop, h)
        self.assertEqual([c for c in self.meta.calls
                          if c[0] == "POST" and c[1] == ACC + "/adsets"], [])
        self.assertIn("имя «Set X» уже занято", stopped_notes(self.events("p1#2"))[0])

    def test_p1_etalon_changed_between_writes_stops(self):
        prop, h = make_prop([rename(), create_adset()])
        self.human_once(lambda: self.meta.objs["500"].update(daily_budget="400"))
        with self.assertRaisesRegex(Refusal, r"выполнено: p1#1; не выполнено: p1#2"):
            self.apply(prop, h)
        self.assertEqual([c for c in self.meta.calls
                          if c[0] == "POST" and c[1] == ACC + "/adsets"], [])
        self.assertIn("план элемента изменился", stopped_notes(self.events("p1#2"))[0])

    def test_p1_stopped_does_not_block_rerun_rollback(self):
        prop, h = make_prop([rename(), budget()])
        self.human_once(lambda: self.meta.objs["1001"].update(daily_budget="100"))
        with self.assertRaises(Refusal):
            self.apply(prop, h)
        self.meta.objs["1001"]["daily_budget"] = "500"  # человек вернул бюджет
        self.apply(prop, h)  # повтор: rename уже done, budget доводится
        self.assertEqual(self.meta.objs["1001"]["daily_budget"], "600")
        self.assertEqual(self.journal.action_status("p1#2"), "done")
        self.rollback("p1#1")
        self.assertEqual(self.meta.objs["1001"]["name"], "Camp A")


# ---------- п.2: пространства id ----------

class P2Tests(ManualBase):
    def manual_rec(self, h, pid="p1", aid="p1#1"):
        self.journal.append({"ts": "2026-12-22T10:00:00+00:00", "event": "manual_plan",
                             "action_id": aid, "proposal": pid, "hash": h, "client": "acme",
                             "account": ACC, "author": "bot", "accepted_by": None,
                             "type": "targeting_age", "object": "adset", "object_id": ADSET,
                             "before": {"targeting": copy.deepcopy(BASE)},
                             "request": {"expected": {}}, "response": None, "after": None,
                             "note": ""})

    def test_p2_manual_plan_refused_when_id_used_by_tool(self):
        self.applied([rename()])  # p1#1 выполнен инструментом
        self.meta.post_attempts = 0
        prop, _ = make_prop([CASES["targeting_age"]["action"]], pid="p1")
        with self.assertRaisesRegex(Refusal, "id занят"):
            self.plan_call(prop)
        with self.assertRaisesRegex(Refusal, "id занят"):
            self.plan_call(prop, record=True)
        self.assertEqual([r for r in self.journal.records() if r["event"].startswith("manual_")],
                         [])
        self.assertEqual(self.meta.post_attempts, 0)

    def test_p2_manual_plan_refused_when_manual_other_hash(self):
        self.manual_rec("d" * 64)
        prop, _ = make_prop([CASES["targeting_age"]["action"]], pid="p1")
        with self.assertRaisesRegex(Refusal, "другим хэшем"):
            self.plan_call(prop)
        with self.assertRaisesRegex(Refusal, "другим хэшем"):
            self.plan_call(prop, record=True)
        self.assertEqual(self.meta.post_attempts, 0)

    def test_p2_apply_refused_before_approval_and_network(self):
        self.manual_rec(SHA)
        prop, h = make_prop([rename()])
        called = []

        def approve(p, s, n):
            called.append(1)
            return "teamlead"
        with self.assertRaisesRegex(Refusal, "manual_"):
            self.apply(prop, h, live=True, plan_hash=None, approve=approve)
        self.assertEqual(called, [])
        self.assertEqual(self.meta.calls, [])

    def test_p2_rollback_ignores_manual_records(self):
        self.applied([rename()])
        self.manual_rec("d" * 64)  # другой хэш, тот же action_id
        self.rollback("p1#1")
        self.assertEqual(self.meta.objs["1001"]["name"], "Camp A")
        self.assertEqual(self.events("p1#1")[-1]["event"], "rollback_done")

    def test_p2_resolve_ignores_manual_records(self):
        prop, h = make_prop([rename()])
        self.journal.append({"ts": "2026-12-22T10:00:00+00:00", "event": "intent",
                             "action_id": "p1#1", "proposal": "p1", "hash": h, "client": "acme",
                             "account": ACC, "author": "bot", "accepted_by": "teamlead",
                             "type": "rename", "object": "campaign", "object_id": "1001",
                             "before": {"name": "Camp A"}, "request": None, "response": None,
                             "after": None, "note": ""})
        self.manual_rec("d" * 64)
        resolve("p1#1", "failed", "закрыто руками", h, self.cfg, self.journal, NOW,
                out=self.out)
        self.assertEqual(self.events("p1#1")[-1]["event"], "resolved_failed")

    def test_p2_cli_client_lookup_splits_manual(self):
        self.manual_rec(SHA)
        cfg = {"data_dir": self.data_dir}
        self.assertIsNone(_journal_client(cfg, "p1#1"))
        self.assertEqual(_journal_client(cfg, "p1#1", manual=True), "acme")


# ---------- п.3: креатив и группа объявления ----------

class EnhBase(ManualBase):
    OFF = ({"standard_enhancements": {"enroll_status": "OPT_OUT"},
            "image_touchups": {"enroll_status": "OPT_OUT"}}, {"enroll_status": "OPT_OUT"})

    def setUp(self):
        super().setUp()
        self.factory = EnhFactory(self.meta)
        self.meta.enh_ads = {AD_ID: ad_obj(ENH_ON, CMA_ON)}
        self.enh_act = {"type": "enhancements_off", "object": "ad", "object_id": AD_ID,
                        "from": ["contextual_multi_ads", "standard_enhancements"], "to": []}

    def set_ad(self, cfs, cma, cid=CR_ID, adset="2001"):
        ad = ad_obj(cfs, cma)
        ad["creative"]["id"] = cid
        ad["adset_id"] = adset
        self.meta.enh_ads[AD_ID] = ad

    def enh_plan(self):
        prop, _ = self.case_prop([self.enh_act])
        self.plan_call(prop, record=True)
        self.lines.clear()


class P3Tests(EnhBase):
    def test_p3_plan_writes_creative_group_and_settings(self):
        self.enh_plan()
        plan = self.recs("p1#1", "manual_plan")[0]
        self.assertEqual(plan["before"]["creative_id"], CR_ID)
        self.assertEqual(plan["before"]["adset_id"], "2001")
        self.assertEqual(plan["before"]["settings"], GROUP_SETTINGS)

    def test_p3_plan_refused_without_creative_id(self):
        self.meta.enh_ads[AD_ID]["creative"].pop("id")
        prop, _ = self.case_prop([self.enh_act])
        with self.assertRaisesRegex(Refusal, "нет id креатива"):
            self.plan_call(prop, record=True)
        self.assertEqual(self.journal.records(), [])

    def test_p3_other_adset_is_review(self):
        self.enh_plan()
        self.set_ad(*self.OFF, adset="2002")
        self.assertEqual(self.check_call("p1#1"), 1)
        self.assertIn("РАЗБОР p1#1", self.text())
        self.assertIn("группа объявления другая: было 2001, стало 2002", self.text())
        self.assertEqual(self.recs("p1#1", "manual_review")[-1]["event"], "manual_review")
        self.assertEqual(self.recs("p1#1", "manual_match"), [])

    def test_p3_other_creative_not_auto_matched(self):
        self.enh_plan()
        self.set_ad(*self.OFF, cid="4999")
        self.assertEqual(self.check_call("p1#1"), 1)
        text = self.text()
        self.assertIn("креатив в объявлении новый: было 4001, стало 4999", text)
        self.assertIn("проверьте глазами", text)
        self.assertIn("РАЗБОР p1#1", text)
        self.assertNotIn("состояние совпало", text)
        self.assertEqual(self.recs("p1#1", "manual_match"), [])
        self.assertEqual(self.recs("p1#1", "manual_back"), [])

    def test_p3_matched_then_creative_changed_no_match_no_back(self):
        self.enh_plan()
        self.set_ad(*self.OFF)
        self.assertEqual(self.check_call("p1#1"), 0)
        self.set_ad(*self.OFF, cid="4999")
        self.lines.clear()
        self.assertEqual(self.check_call("p1#1"), 1)
        self.assertNotIn("совпадает", self.text())
        self.assertIn("креатив в объявлении новый", self.text())
        self.set_ad(ENH_ON, CMA_ON, cid="4999")
        self.assertEqual(self.check_call("p1#1", back=True), 1)
        self.assertIn("РАЗБОР p1#1", self.text())
        self.assertEqual(self.recs("p1#1", "manual_back"), [])
        self.no_writes()

    def test_p3_default_is_not_opt_out(self):  # охранный
        self.enh_plan()
        self.set_ad({"standard_enhancements": {"enroll_status": "DEFAULT"},
                     "image_touchups": {"enroll_status": "DEFAULT"}},
                    {"enroll_status": "DEFAULT"})
        self.assertEqual(self.check_call("p1#1"), 1)
        self.assertEqual(self.recs("p1#1", "manual_match"), [])
        self.no_writes()


# ---------- п.4: имена из Meta в инструкции ----------

class P4Tests(ManualBase):
    def geo_prop(self):
        c = CASES["geo_exclude"]
        self.fresh_case(c)
        prop, _ = self.case_prop([c["action"]])
        return c, prop

    def test_p4_geo_names_in_change_line_and_block(self):
        c, prop = self.geo_prop()
        t = copy.deepcopy(c["base"])
        t["geo_locations"]["cities"] = [{"key": "2420", "name": "Kyiv"}]
        t["geo_locations"]["regions"] = [{"key": "3", "name": "Ile-de-France"}]
        self.human(t)
        self.plan_call(prop)
        text = self.text()
        self.assertIn("остающиеся города: Kyiv (key 2420)", text)
        self.assertIn("Убираемые города: нет", text)
        self.assertIn("Сейчас в группе, не менять:", text)
        self.assertIn("  - Kyiv (key 2420)", text)
        self.assertIn("  - Ile-de-France (key 3)", text)
        self.assertIn("Зараз у групі, не змінювати:", text)

    def test_p4_missing_name_says_check_key(self):
        c, prop = self.geo_prop()
        self.plan_call(prop)
        text = self.text()
        self.assertIn("имя не получено, сверить ключ 2420", text)
        self.assertIn("ім'я не отримано, звірити ключ 2420", text)

    def test_p4_interests_and_audiences_on_any_depth(self):
        c = CASES["targeting_age"]
        self.fresh_case(c)
        t = copy.deepcopy(c["base"])
        t["flexible_spec"] = [{"interests": [{"id": "6003", "name": "Cooking"}]}]
        t["custom_audiences"] = [{"id": "777", "name": "Buyers"}]
        t["excluded_custom_audiences"] = [{"id": "888"}]
        t["exclusions"] = {"behaviors": [{"id": "6100", "name": "Travelers"}]}
        self.human(t)
        prop, _ = self.case_prop([c["action"]])
        self.plan_call(prop)
        text = self.text()
        self.assertIn("Cooking (id 6003)", text)
        self.assertIn("Buyers (id 777)", text)
        self.assertIn("Travelers (id 6100)", text)
        self.assertIn("имя не получено, сверить id 888", text)
        self.assertIn("ім'я не отримано, звірити id 888", text)


# ---------- п.5: настройки группы и срок клиента ----------

class P5Tests(ManualBase):
    def plan_tg(self):
        c, prop, _ = self.tg_case("targeting_age")
        self.plan_call(prop, record=True)
        self.lines.clear()
        return c

    def test_p5_plan_writes_settings(self):
        self.plan_tg()
        self.assertEqual(self.recs("p1#1", "manual_plan")[0]["before"]["settings"],
                         GROUP_SETTINGS)

    def test_p5_match_but_status_changed_exit_1(self):
        c = self.plan_tg()
        self.human(c["expected"])
        self.meta.objs[ADSET]["status"] = "PAUSED"
        self.assertEqual(self.check_call("p1#1"), 1)
        self.assertIn("настройки совпали, но изменилось ещё: status ACTIVE -> PAUSED",
                      self.text())
        self.assertIn("status ACTIVE -> PAUSED", self.recs("p1#1", "manual_match")[-1]["note"])
        self.meta.objs[ADSET]["status"] = "ACTIVE"
        self.lines.clear()
        self.assertEqual(self.check_call("p1#1"), 0)
        self.assertIn("сейчас совпадает с планом", self.text())

    def test_p5_undone_lists_settings_changes(self):
        self.plan_tg()
        self.meta.objs[ADSET]["status"] = "PAUSED"
        self.assertEqual(self.check_call("p1#1"), 1)
        self.assertIn("ещё не сделано", self.text())
        self.assertIn("status ACTIVE -> PAUSED", self.text())

    def test_p5_back_with_settings_changed_exit_1(self):
        c = self.plan_tg()
        self.human(c["expected"])
        self.assertEqual(self.check_call("p1#1"), 0)
        self.human(c["base"])
        self.meta.objs[ADSET]["daily_budget"] = "400"
        self.lines.clear()
        self.assertEqual(self.check_call("p1#1", back=True), 1)
        self.assertIn("настройки совпали, но изменилось ещё: daily_budget 300 -> 400",
                      self.text())
        self.assertIn("daily_budget 300 -> 400", self.recs("p1#1", "manual_back")[-1]["note"])

    def test_p5_old_record_without_settings(self):
        c, prop, _ = self.tg_case("targeting_age")
        self.journal.append({"ts": "2026-12-22T10:00:00+00:00", "event": "manual_plan",
                             "action_id": "p1#1", "proposal": "p1", "hash": SHA,
                             "client": "acme", "account": ACC, "author": "bot",
                             "accepted_by": None, "type": "targeting_age", "object": "adset",
                             "object_id": ADSET, "before": {"targeting": copy.deepcopy(BASE)},
                             "request": {"expected": c["expected"]}, "response": None,
                             "after": None, "note": ""})
        self.human(c["expected"])
        self.assertEqual(self.check_call("p1#1"), 0)
        self.assertIn("настройки на момент плана не записаны", self.text())

    def test_p5_client_expired_during_approval_no_get(self):
        c, prop, _ = self.tg_case("targeting_age")
        self.cfg["clients"]["acme"].update(type="one_off",
                                          access_until="2026-12-22T13:00:00+00:00")
        clock_now = [NOW]

        def approve(p, s, n):
            clock_now[0] = datetime(2026, 12, 22, 14, 0, tzinfo=timezone.utc)
            return "teamlead"
        with self.assertRaisesRegex(Refusal, "доступ по разовому заказу закончился"):
            MN.plan(prop, SHA, self.cfg, self.journal, self.factory, NOW, out=self.out,
                    record=True, approve=approve, hash_given=SHA, clock=lambda: clock_now[0])
        self.assertEqual(self.factory.calls, [])
        self.assertEqual(self.meta.calls, [])
        self.assertEqual(self.journal.records(), [])


if __name__ == "__main__":
    unittest.main()
