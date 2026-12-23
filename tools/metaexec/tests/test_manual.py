"""Ручной план и сверка (manual): targeting и enhancements_off. Записи в Meta нет никогда."""

import copy
import unittest

from metaexec import manual as MN
from metaexec.errors import Refusal
from metaexec.executor import resolve
from tests.fakemeta import FakeFactory, FakeGraph
from tests.fakepaperclip import FakePaperclip, accept_comment, approve_denied, approve_ok
from tests.test_cli import CliBase
from tests.test_cli import make_cfg as cli_make_cfg
from tests.test_cli import make_prop as cli_make_prop
from tests.test_executor import ACC, NOW, make_cfg, make_prop
from tests.test_fixes import ADSET, BASE, CASES, EXP, FixBase

SHA = "c" * 64
AD_ID = "3001"
CR_ID = "4001"
GROUP_SETTINGS = {"status": "ACTIVE", "daily_budget": "300", "lifetime_budget": "0",
                  "start_time": None, "end_time": None, "adset_schedule": None,
                  "optimization_goal": "LINK_CLICKS"}


def ad_obj(cfs, cma):
    return {"id": AD_ID, "account_id": "1", "name": "Ad A", "adset_id": "2001",
            "creative": {"id": CR_ID, "degrees_of_freedom_spec": {"creative_features_spec": cfs},
                         "contextual_multi_ads": cma}}


ENH_ON = {"standard_enhancements": {"enroll_status": "OPT_IN"},
          "image_touchups": {"enroll_status": "OPT_OUT"}}
CMA_ON = {"enroll_status": "OPT_IN"}


class EnhGraph(FakeGraph):
    """Граф, который отдаёт объявление с creative (FakeMeta такие поля не умеет)."""

    def get(self, path, params=None):
        fields = str((params or {}).get("fields", ""))
        if "creative" in fields and path in self.meta.enh_ads:
            self.meta.calls.append(("GET", path, dict(params or {})))
            return copy.deepcopy(self.meta.enh_ads[path])
        return super().get(path, params)


class EnhFactory(FakeFactory):
    def __call__(self, allow_post):
        self.calls.append(allow_post)
        return EnhGraph(self.meta, allow_post)


class ManualBase(FixBase):
    def plan_call(self, prop, record=False, approve=approve_ok, hash_given=None, factory=None,
                  cfg=None):
        if record and hash_given is None:
            hash_given = SHA
        return MN.plan(prop, SHA, cfg or self.cfg, self.journal, factory or self.factory, NOW,
                       out=self.out, record=record, approve=approve, hash_given=hash_given)

    def check_call(self, aid, back=False, close=False, reason=None, factory=None):
        return MN.check(aid, self.cfg, self.journal, factory or self.factory, NOW, out=self.out,
                        back=back, close=close, reason=reason)

    def tg_case(self, typ):
        c = CASES[typ]
        self.fresh_case(c)
        prop, h = self.case_prop([c["action"]])
        return c, prop, h

    def human(self, targeting):
        self.meta.objs[ADSET]["targeting"] = copy.deepcopy(targeting)

    def recs(self, aid, event=None):
        return [r for r in self.events(aid) if event is None or r.get("event") == event]

    def text(self):
        return "\n".join(self.lines)

    def no_writes(self):
        self.assertEqual(self.meta.post_attempts, 0)
        self.assertTrue(all(c is False for c in self.factory.calls))


class ManualTargetingTests(ManualBase):
    def test_a_cities_still_there_not_done(self):
        c, prop, _ = self.tg_case("geo_exclude")
        self.plan_call(prop, record=True)
        self.lines.clear()
        self.assertEqual(self.check_call("p1#1"), 1)
        self.assertIn("ещё не сделано", self.text())
        self.assertEqual([r["event"] for r in self.events("p1#1")], ["manual_plan"])
        self.no_writes()

    def test_b_platforms_trimmed_back_not_confirmed(self):
        c, prop, _ = self.tg_case("placements_exclude")
        self.plan_call(prop, record=True)
        self.human(c["expected"])
        self.assertEqual(self.check_call("p1#1"), 0)
        self.assertEqual(len(self.recs("p1#1", "manual_match")), 1)
        self.human(dict(c["expected"], publisher_platforms=["facebook"]))
        self.lines.clear()
        self.assertEqual(self.check_call("p1#1", back=True), 1)
        self.assertIn("возврат не подтверждён", self.text())
        self.assertEqual(self.recs("p1#1", "manual_back"), [])
        self.human(c["base"])
        self.assertEqual(self.check_call("p1#1", back=True), 0)
        self.assertEqual(len(self.recs("p1#1", "manual_back")), 1)
        self.no_writes()

    def test_v_extra_regions_or_relaxation_review(self):
        c, prop, _ = self.tg_case("audience_expansion_off")
        self.plan_call(prop, record=True)
        self.human(dict(copy.deepcopy(c["expected"]), regions=[{"key": "3"}]))
        self.lines.clear()
        self.assertEqual(self.check_call("p1#1"), 1)
        self.assertIn("РАЗБОР", self.text())
        self.assertIn("целевая часть совпала: да", self.text())
        self.assertEqual(self.recs("p1#1", "manual_review")[-1]["event"], "manual_review")
        relax = copy.deepcopy(c["expected"])
        relax["targeting_relaxation_types"]["lookalike"] = 1
        self.human(relax)
        self.lines.clear()
        self.assertEqual(self.check_call("p1#1"), 1)
        self.assertIn("целевая часть совпала: нет", self.text())
        self.assertEqual(self.recs("p1#1", "manual_match"), [])
        self.no_writes()

    def test_g_human_did_same_match_and_rollback_refused(self):
        c, prop, _ = self.tg_case("targeting_age")
        self.plan_call(prop, record=True)
        self.human(c["expected"])
        self.assertEqual(self.check_call("p1#1"), 0)
        self.assertEqual(len(self.recs("p1#1", "manual_match")), 1)
        self.factory.calls = []
        with self.assertRaisesRegex(Refusal, "инструмент в Meta не пишет"):
            self.rollback("p1#1")
        self.assertEqual(self.factory.calls, [])
        self.assertEqual(self.meta.post_attempts, 0)

    def test_d_excluded_audience_added_review_no_post(self):
        c, prop, _ = self.tg_case("geo_exclude")
        self.plan_call(prop, record=True)
        self.human(dict(copy.deepcopy(c["expected"]), excluded_custom_audiences=[{"id": "777"}]))
        self.lines.clear()
        self.assertEqual(self.check_call("p1#1"), 1)
        self.assertIn("РАЗБОР", self.text())
        self.assertIn("excluded_custom_audiences", self.text())
        self.assertEqual(self.recs("p1#1", "manual_review")[-1]["event"], "manual_review")
        self.no_writes()

    def test_zh_null_vs_1_not_confirmed_alarm(self):
        c, prop, _ = self.tg_case("audience_expansion_off")
        self.plan_call(prop, record=True)
        self.human(copy.deepcopy(EXP))
        self.lines.clear()
        self.assertEqual(self.check_call("p1#1"), 1)
        self.assertIn("ТРЕВОГА", self.text())
        self.assertIn("advantage_audience=1", self.text())
        str_one = copy.deepcopy(EXP)
        str_one["targeting_automation"]["advantage_audience"] = "1"
        self.human(str_one)
        self.lines.clear()
        self.assertEqual(self.check_call("p1#1"), 1)
        self.assertIn("ТРЕВОГА", self.text())
        null_live = copy.deepcopy(c["expected"])
        del null_live["targeting_automation"]["advantage_audience"]
        self.human(null_live)
        self.lines.clear()
        self.assertEqual(self.check_call("p1#1"), 1)
        self.assertNotIn("ТРЕВОГА", self.text())
        self.assertEqual(self.recs("p1#1", "manual_match"), [])
        self.no_writes()

    def test_no_targeting_post_any_path(self):
        c, prop, h = self.tg_case("targeting_age")
        for live in (False, True):
            with self.subTest(live=live):
                with self.assertRaisesRegex(Refusal, "инструмент в Meta не пишет"):
                    self.apply(prop, h, live=live, plan_hash=None)
        self.plan_call(prop)
        self.plan_call(prop, record=True)
        with self.assertRaisesRegex(Refusal, "инструмент в Meta не пишет"):
            self.rollback("p1#1", live=True, plan_hash=None)
        self.assertEqual(self.check_call("p1#1"), 1)
        with self.assertRaisesRegex(Refusal, "только из СОВПАЛО или ЗАКРЫТО"):
            self.check_call("p1#1", back=True)
        with self.assertRaisesRegex(Refusal, "нужен --reason"):
            self.check_call("p1#1", close=True)
        self.assertEqual(self.check_call("p1#1", close=True, reason="проверено"), 0)
        self.assertEqual(self.check_call("p1#1", back=True), 0)
        with self.assertRaisesRegex(Refusal, "не недоведено"):
            resolve("p1#1", "done", "причина", "c" * 64, self.cfg, self.journal, NOW,
                    out=self.out)
        self.no_writes()

    def test_old_intent_targeting_closed_by_resolve_without_network(self):
        c, prop, h = self.tg_case("targeting_age")
        self.journal.append({"ts": "2026-12-22T10:00:00+00:00", "event": "intent",
                             "action_id": "p1#1", "proposal": "p1", "hash": h, "client": "acme",
                             "account": ACC, "author": "bot", "accepted_by": "teamlead",
                             "type": "targeting_age", "object": "adset", "object_id": ADSET,
                             "before": {"targeting": copy.deepcopy(BASE)},
                             "request": {"path": ADSET, "params": {"targeting": c["expected"]}},
                             "response": None, "after": None, "note": ""})
        resolve("p1#1", "failed", "старая правка, закрыта руками", h, self.cfg, self.journal,
                NOW, out=self.out)
        self.assertEqual(self.events("p1#1")[-1]["event"], "resolved_failed")
        self.assertEqual(self.factory.calls, [])
        self.assertEqual(self.meta.post_attempts, 0)

    def test_plan_preview_prints_both_languages_and_writes_nothing(self):
        c, prop, _ = self.tg_case("targeting_age")
        self.lines.clear()
        self.assertIsNone(self.plan_call(prop))
        out = self.text()
        self.assertIn("Больше ничего не менять.", out)
        self.assertIn("Більше нічого не змінювати.", out)
        self.assertIn("Название в интерфейсе может отличаться", out)
        self.assertIn("Назва в інтерфейсі може відрізнятися", out)
        self.assertIn("manual check p1#1", out)
        self.assertEqual(self.events("p1#1"), [])
        self.no_writes()

    def test_watch_only_plan_passes(self):
        c, prop, _ = self.tg_case("targeting_age")
        cfg = make_cfg(self.data_dir)
        cfg["clients"]["acme"]["mode"] = "watch_only"
        self.plan_call(prop, record=True, cfg=cfg)
        self.assertEqual(self.check_call("p1#1"), 1)
        self.no_writes()

    def test_one_off_expired_refused_before_graph(self):
        c, prop, _ = self.tg_case("targeting_age")
        self.cfg["clients"]["acme"].update(type="one_off", access_until="2026-12-22T11:00:00+00:00")
        with self.assertRaisesRegex(Refusal, "доступ по разовому заказу закончился"):
            self.plan_call(prop)
        self.assertEqual(self.factory.calls, [])

    def test_watch_only_client_check_passes(self):
        c, prop, _ = self.tg_case("targeting_age")
        self.plan_call(prop, record=True)
        self.cfg["clients"]["acme"]["mode"] = "watch_only"
        self.assertEqual(self.check_call("p1#1"), 1)

    def test_protected_object_and_parent_refused(self):
        c, prop, _ = self.tg_case("targeting_age")
        self.cfg["clients"]["acme"]["protected"] = [{"name": "Group A", "id": ADSET}]
        with self.assertRaisesRegex(Refusal, "защищён"):
            self.plan_call(prop)
        self.cfg["clients"]["acme"]["protected"] = [{"name": "Ad A", "id": AD_ID}]
        with self.assertRaisesRegex(Refusal, "содержит защищённый объект"):
            self.plan_call(prop, record=True)
        self.assertEqual(self.events("p1#1"), [])
        self.assertEqual(self.meta.posts, 0)

    def test_record_needs_hash_and_acceptance(self):
        c, prop, _ = self.tg_case("targeting_age")
        with self.assertRaisesRegex(Refusal, "приёмка"):
            self.plan_call(prop, record=True, approve=None)
        with self.assertRaisesRegex(Refusal, "приёмка не пройдена"):
            self.plan_call(prop, record=True, approve=approve_denied())
        with self.assertRaisesRegex(Refusal, "--hash"):
            self.plan_call(prop, record=True, hash_given="0" * 64)
        self.assertEqual(self.journal.records(), [])

    def test_record_twice_and_open_plan_on_object_refused(self):
        c, prop, _ = self.tg_case("targeting_age")
        self.plan_call(prop, record=True)
        with self.assertRaisesRegex(Refusal, "уже записан"):
            self.plan_call(prop, record=True)
        other, _ = make_prop([c["action"]], pid="p2")
        with self.assertRaisesRegex(Refusal, "незакрытый manual-план p1#1"):
            self.plan_call(other, record=True)

    def test_offline_refusals_no_graph(self):
        c, prop, _ = self.tg_case("targeting_age")
        mixed, _ = make_prop([c["action"], {"type": "rename", "object": "campaign",
                                            "object_id": "1001", "from": "Camp A", "to": "Camp B"}])
        with self.assertRaisesRegex(Refusal, "остальные действия отдельным предложением"):
            self.plan_call(mixed)
        twice, _ = make_prop([c["action"], c["action"]])
        with self.assertRaisesRegex(Refusal, "больше одного targeting-действия"):
            self.plan_call(twice)
        pair, _ = make_prop([CASES["targeting_age"]["action"],
                             CASES["audience_expansion_off"]["action"]])
        with self.assertRaisesRegex(Refusal, "одним предложением"):
            self.plan_call(pair)
        self.assertEqual(self.factory.calls, [])

    def test_check_without_plan_refused(self):
        with self.assertRaisesRegex(Refusal, "нет manual_plan"):
            self.check_call("p9#1")


class ManualEnhancementTests(ManualBase):
    def setUp(self):
        super().setUp()
        self.factory = EnhFactory(self.meta)
        self.meta.enh_ads = {AD_ID: ad_obj(ENH_ON, CMA_ON)}
        self.enh_act = {"type": "enhancements_off", "object": "ad", "object_id": AD_ID,
                        "from": ["contextual_multi_ads", "standard_enhancements"], "to": []}

    def set_ad(self, cfs, cma):
        self.meta.enh_ads[AD_ID] = ad_obj(cfs, cma)

    def test_enhancements_plan_and_states(self):
        prop, _ = self.case_prop([self.enh_act])
        self.plan_call(prop, record=True)
        plan = self.recs("p1#1", "manual_plan")[0]
        self.assertEqual(plan["before"], {"enhancements": ["contextual_multi_ads", "standard_enhancements"],
                                          "creative_id": CR_ID, "adset_id": "2001",
                                          "settings": GROUP_SETTINGS})
        self.assertEqual(plan["request"], {"expected": []})
        self.lines.clear()
        self.assertEqual(self.check_call("p1#1"), 1)
        self.assertIn("ещё не сделано", self.text())
        self.set_ad({"standard_enhancements": {"enroll_status": "OPT_OUT"},
                     "image_touchups": {"enroll_status": "OPT_OUT"}},
                    {"enroll_status": "OPT_OUT"})
        self.assertEqual(self.check_call("p1#1"), 0)
        self.assertEqual(len(self.recs("p1#1", "manual_match")), 1)
        self.set_ad(ENH_ON, CMA_ON)
        self.assertEqual(self.check_call("p1#1", back=True), 0)
        self.assertEqual(len(self.recs("p1#1", "manual_back")), 1)
        self.no_writes()

    def test_enhancements_partial_and_no_data_review(self):
        prop, _ = self.case_prop([self.enh_act])
        self.plan_call(prop, record=True)
        self.set_ad({"standard_enhancements": {"enroll_status": "OPT_OUT"}}, CMA_ON)
        self.lines.clear()
        self.assertEqual(self.check_call("p1#1"), 1)
        self.assertIn("данных нет — проверьте глазами", self.text())
        self.assertEqual(self.recs("p1#1", "manual_match"), [])
        self.set_ad({}, None)
        self.lines.clear()
        self.assertEqual(self.check_call("p1#1"), 1)
        self.assertIn("данных нет — проверьте глазами", self.text())
        self.no_writes()

    def test_enhancements_protected_and_from_mismatch_refused(self):
        bad = {"type": "enhancements_off", "object": "ad", "object_id": AD_ID,
               "from": ["image_touchups"], "to": []}
        prop, _ = self.case_prop([bad])
        with self.assertRaisesRegex(Refusal, "from не совпал"):
            self.plan_call(prop)
        prop, _ = self.case_prop([self.enh_act])
        self.cfg["clients"]["acme"]["protected"] = [{"name": "Ad A", "id": AD_ID}]
        with self.assertRaisesRegex(Refusal, "защищён"):
            self.plan_call(prop)
        self.assertEqual(self.journal.records(), [])


class ManualCliTests(CliBase):
    def setUp(self):
        super().setUp()
        self.meta.objs["2001"]["targeting"] = copy.deepcopy(BASE)
        self.prop = cli_make_prop()
        self.prop["actions"] = [{"type": "targeting_age", "object": "adset", "object_id": "2001",
                                 "from": {"age_min": 18, "age_max": 65},
                                 "to": {"age_min": 25, "age_max": 45}}]
        self.path = self.write_json("prop.json", self.prop)
        self.sha = self.sha_of(self.path)

    def test_cli_plan_record_check_and_refusals(self):
        self.assertEqual(self.run_cli("manual", "plan", self.path), 0)
        self.assertIn("Больше ничего не менять.", self.stdout)
        self.assertIn("Більше нічого не змінювати.", self.stdout)
        pc = FakePaperclip(comments=[accept_comment(self.sha)])
        self.assertEqual(self.run_cli("manual", "plan", self.path, "--record", "--hash", self.sha,
                                      "--paperclip-key-file", self.key, pc=pc), 0)
        self.assertEqual(self.run_cli("manual", "check", "p1#1"), 1)
        self.assertIn("ещё не сделано", self.stdout)
        self.meta.objs["2001"]["targeting"] = dict(BASE, age_min=25, age_max=45)
        self.assertEqual(self.run_cli("manual", "check", "p1#1"), 0)
        self.assertIn("состояние совпало с планом", self.stdout)
        self.assertEqual(self.run_cli("rollback", "p1#1"), 3)
        self.assertIn("инструмент в Meta не пишет", self.stderr)
        self.assertEqual(self.run_cli("apply", self.path), 3)
        self.assertIn("инструмент в Meta не пишет", self.stderr)
        self.assertEqual(self.meta.post_attempts, 0)
        self.assertEqual(self.posts(), [])

    def test_cli_one_off_expired_no_token_read(self):
        cfg = cli_make_cfg()
        cfg["clients"]["acme"].update(type="one_off", access_until="2026-12-22T11:00:00+00:00",
                                     token_file="/nonexistent/token-manual")
        self.write_cfg(cfg)
        self.assertEqual(self.run_cli("manual", "plan", self.path, token=False), 3)
        self.assertIn("доступ по разовому заказу закончился", self.stderr)

    def test_cli_watch_only_plan_passes(self):
        cfg = cli_make_cfg()
        cfg["clients"]["acme"]["mode"] = "watch_only"
        self.write_cfg(cfg)
        self.assertEqual(self.run_cli("manual", "plan", self.path), 0)
        self.assertEqual(self.run_cli("manual", "check", "p1#1"), 3)
        self.assertIn("нет manual_plan", self.stderr)


if __name__ == "__main__":
    unittest.main()
