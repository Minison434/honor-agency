"""Правила создания и копирования групп: каждое правило отказа = 0 POST."""

import copy
import unittest

from metaexec import createrules as C
from metaexec.errors import Refusal
from tests.fakemeta import plan_hash_for
from tests.test_executor import (NOW, Base, copy_adset, create_adset, make_cfg, make_prop,
                                 rename)


def _set(meta, oid, key, value):
    if value is None:
        meta.objs[oid].pop(key, None)
    else:
        meta.objs[oid][key] = copy.deepcopy(value)


def _tg(meta, **kw):
    """Меняет targeting эталона 500: ключ со значением None удаляет ключ."""
    tg = copy.deepcopy(meta.objs["500"]["targeting"])
    for key, val in kw.items():
        if val is None:
            tg.pop(key, None)
        else:
            tg[key] = val
    meta.objs["500"]["targeting"] = tg


class CreateRulesTests(Base):
    def refuse(self, regex, actions=None, cfg=None):
        """Правило отказа: Refusal по regex и ни одного POST."""
        prop, h = make_prop(actions or [create_adset()])
        with self.assertRaisesRegex(Refusal, regex):
            self.apply(prop, h, cfg=cfg)
        self.assertEqual(self.meta.posts, 0)

    def ok(self, actions=None, cfg=None):
        prop, h = make_prop(actions or [create_adset()])
        self.assertEqual(self.apply(prop, h, cfg=cfg), 1)
        return prop

    # --- пункт 1: targeting и эталон ---

    def test_no_targeting_automation_refused(self):
        _tg(self.meta, targeting_automation=None)
        self.refuse("targeting_automation")

    def test_targeting_automation_one_refused(self):
        _tg(self.meta, targeting_automation={"advantage_audience": 1})
        self.refuse("targeting_automation")

    def test_targeting_automation_extra_key_refused(self):
        _tg(self.meta, targeting_automation={"advantage_audience": 0, "x": 0})
        self.refuse("targeting_automation")

    def test_publisher_audience_network_refused(self):
        _tg(self.meta, publisher_platforms=["facebook", "audience_network"])
        self.refuse("publisher_platforms")

    def test_publisher_empty_refused(self):
        _tg(self.meta, publisher_platforms=[])
        self.refuse("publisher_platforms")

    def test_publisher_missing_refused(self):
        _tg(self.meta, publisher_platforms=None)
        self.refuse("publisher_platforms")

    def test_targeting_audience_network_positions_refused(self):
        _tg(self.meta, audience_network_positions=["classic"])
        self.refuse("лишние ключи")

    def test_targeting_age_range_refused(self):
        _tg(self.meta, age_range=[18, 24])
        self.refuse("лишние ключи")

    def test_age_min_below_rule_refused(self):
        _tg(self.meta, age_min=13)
        self.refuse("возраст")

    def test_age_max_above_rule_refused(self):
        _tg(self.meta, age_max=70)
        self.refuse("возраст")

    def test_age_not_int_refused(self):
        _tg(self.meta, age_min=True)
        self.refuse("целыми")

    def test_age_string_refused_at_etalon(self):
        _tg(self.meta, age_max="65")
        self.refuse("целыми")

    def test_etalon_not_in_create_list_refused(self):
        cfg = make_cfg(self.data_dir)
        cfg["clients"]["acme"]["etalon_create_adsets"] = []
        self.refuse("etalon_create_adsets", cfg=cfg)

    def test_copy_source_not_in_copy_list_refused(self):
        cfg = make_cfg(self.data_dir)
        cfg["clients"]["acme"]["etalon_copy_adsets"] = []
        self.refuse("etalon_copy_adsets", actions=[copy_adset()], cfg=cfg)

    # --- пункт 1: гео ---

    def test_country_not_in_rules_refused(self):
        _tg(self.meta, geo_locations={"countries": ["DE"]})
        self.refuse("не в countries правила")

    def test_geo_country_groups_refused(self):
        _tg(self.meta, geo_locations={"countries": ["US"], "country_groups": ["eu"]})
        self.refuse("гео: лишние ключи")

    def test_geo_city_without_country_refused(self):
        _tg(self.meta, geo_locations={"cities": [{"key": "1", "name": "NY"}]})
        self.refuse("страна не в countries правила")

    def test_geo_city_foreign_country_refused(self):
        _tg(self.meta, geo_locations={"cities": [{"key": "1", "country": "DE"}]})
        self.refuse("страна не в countries правила")

    def test_geo_empty_refused(self):
        _tg(self.meta, geo_locations={})
        self.refuse("нет страны")

    def test_geo_missing_refused(self):
        _tg(self.meta, geo_locations=None)
        self.refuse("нет geo_locations")

    # --- пункт 1: интересы ---

    def test_interest_without_name_refused(self):
        _tg(self.meta, interests=[{"id": "6003"}])
        self.refuse("без name")

    def test_banned_interest_from_rules_refused(self):
        _tg(self.meta, interests=[{"id": "1", "name": "ExampleINTEREST tips"}])
        cfg = make_cfg(self.data_dir)
        cfg["clients"]["acme"]["create_rules"]["banned_interests"] = ["exampleinterest"]
        self.refuse("запрещённое", cfg=cfg)

    def test_banned_interest_from_preflight_refused(self):
        _tg(self.meta, interests=[{"id": "1", "name": "ПримерИнтерес в IT"}])
        cfg = make_cfg(self.data_dir)
        cfg["clients"]["acme"]["preflight"] = {"banned_interests": ["примеринтерес"]}
        self.refuse("запрещённое", cfg=cfg)

    def test_flexible_spec_nested_banned_refused(self):
        _tg(self.meta, flexible_spec=[{"behaviors": [{"id": "2", "name": "ExampleInterest"}]}])
        cfg = make_cfg(self.data_dir)
        cfg["clients"]["acme"]["create_rules"]["banned_interests"] = ["exampleinterest"]
        self.refuse("запрещённое", cfg=cfg)

    def test_flexible_spec_element_without_name_refused(self):
        _tg(self.meta, flexible_spec=[{"interests": [{"id": "9"}]}])
        self.refuse("без name")

    # --- пункт 1: бюджеты ---

    def test_lifetime_budget_refused(self):
        _set(self.meta, "500", "lifetime_budget", "500")
        self.refuse("lifetime_budget")

    def test_daily_budget_missing_refused(self):
        _set(self.meta, "500", "daily_budget", None)
        self.refuse("daily_budget")

    def test_daily_budget_zero_refused(self):
        _set(self.meta, "500", "daily_budget", "0")
        self.refuse("daily_budget")

    def test_daily_budget_above_max_refused(self):
        _set(self.meta, "500", "daily_budget", "1001")
        self.refuse("max_adset_budget")

    def test_missing_max_adset_budget_refused(self):
        cfg = make_cfg(self.data_dir)
        del cfg["clients"]["acme"]["max_adset_budget"]
        self.refuse("max_adset_budget", cfg=cfg)

    def test_missing_create_rules_refused(self):
        cfg = make_cfg(self.data_dir)
        del cfg["clients"]["acme"]["create_rules"]
        self.refuse("create_rules", actions=[copy_adset()], cfg=cfg)

    # --- пункт 1: promoted_object и оптимизация ---

    def test_promoted_extra_key_refused(self):
        _set(self.meta, "500", "promoted_object", {"pixel_id": "111", "custom_event_type": "PURCHASE",
                                                  "custom_conversion_id": "5"})
        self.refuse("promoted_object: лишние ключи")

    def test_pixel_not_in_rules_refused(self):
        _set(self.meta, "500", "promoted_object", {"pixel_id": "222", "custom_event_type": "PURCHASE"})
        self.refuse("pixel_ids")

    def test_event_not_in_rules_refused(self):
        _set(self.meta, "500", "promoted_object", {"pixel_id": "111", "custom_event_type": "LEAD"})
        self.refuse("events")

    def test_custom_event_without_pixel_refused(self):
        _set(self.meta, "500", "promoted_object", {"custom_event_type": "PURCHASE"})
        self.refuse("без pixel_id")

    def test_require_pixel_without_pixel_refused(self):
        _set(self.meta, "500", "promoted_object", {"page_id": "9"})
        self.refuse("require_pixel")

    def test_billing_event_not_allowed_refused(self):
        _set(self.meta, "500", "billing_event", "PURCHASE")
        self.refuse("billing_event")

    def test_bid_strategy_not_allowed_refused(self):
        _set(self.meta, "500", "bid_strategy", "LOWEST_COST_WITH_MIN_ROAS")
        self.refuse("bid_strategy")

    def test_cbo_target_campaign_refused(self):
        self.meta.objs["1004"]["daily_budget"] = "500"
        self.refuse("CBO")

    def test_target_campaign_objective_differs_refused(self):
        self.meta.objs["1004"]["objective"] = "OUTCOME_SALES"
        self.refuse("objective")

    def test_app_promotion_objective_refused(self):
        self.meta.objs["1001"]["objective"] = "APP_PROMOTION"
        self.meta.objs["1004"]["objective"] = "APP_PROMOTION"
        _set(self.meta, "500", "optimization_goal", "APP_INSTALLS")
        self.refuse("optimization_goal")

    def test_goal_not_in_table_refused(self):
        _set(self.meta, "500", "optimization_goal", "OFFSITE_CONVERSIONS")
        self.refuse("optimization_goal")

    # --- пункт 5: DSA ---

    def test_eu_geo_without_dsa_refused(self):
        _tg(self.meta, geo_locations={"countries": ["US", "FR"]})
        cfg = make_cfg(self.data_dir)
        cfg["clients"]["acme"]["create_rules"]["countries"] = ["US", "FR"]
        self.refuse("dsa_beneficiary", cfg=cfg)

    def test_eu_territory_city_without_dsa_refused(self):
        _tg(self.meta, geo_locations={"countries": ["US"], "cities": [{"key": "1", "country": "RE"}]})
        cfg = make_cfg(self.data_dir)
        cfg["clients"]["acme"]["create_rules"]["countries"] = ["US", "RE"]
        self.refuse("dsa_beneficiary", cfg=cfg)

    def test_eu_geo_with_dsa_creates_and_sends_dsa(self):
        _tg(self.meta, geo_locations={"countries": ["US", "FR"]})
        _set(self.meta, "500", "dsa_beneficiary", "Some Co")
        _set(self.meta, "500", "dsa_payor", "Some Co")
        cfg = make_cfg(self.data_dir)
        cfg["clients"]["acme"]["create_rules"]["countries"] = ["US", "FR"]
        self.ok(cfg=cfg)
        nid = self.names("Set X")[0]
        self.assertEqual(self.meta.objs[nid]["dsa_beneficiary"], "Some Co")
        self.assertEqual(self.meta.objs[nid]["dsa_payor"], "Some Co")

    def test_copy_source_eu_without_dsa_refused(self):
        _tg(self.meta, geo_locations={"countries": ["US", "DE"]})
        cfg = make_cfg(self.data_dir)
        cfg["clients"]["acme"]["create_rules"]["countries"] = ["US", "DE"]
        self.refuse("dsa_beneficiary", actions=[copy_adset()], cfg=cfg)

    # --- пункт 1: защита и повторы ---

    def test_protected_etalon_campaign_refused(self):
        cfg = make_cfg(self.data_dir, acme_protected=[{"name": "Camp A", "id": "1001"}])
        self.refuse("защищ", cfg=cfg)

    def test_copy_source_rule_violation_refused(self):
        _tg(self.meta, publisher_platforms=["threads", "audience_network"])
        self.refuse("publisher_platforms", actions=[copy_adset()])

    def test_rename_untouched_by_new_rules(self):
        prop, h = make_prop([rename()])
        self.assertEqual(self.apply(prop, h), 1)
        self.assertEqual(self.meta.posts, 1)

    def test_relaxation_lookalike_one_refused(self):
        _tg(self.meta, targeting_relaxation_types={"lookalike": 1})
        self.refuse("targeting_relaxation_types")

    def test_relaxation_not_dict_refused(self):
        _tg(self.meta, targeting_relaxation_types=[0])
        self.refuse("targeting_relaxation_types")

    def test_relaxation_all_zero_creates(self):
        _tg(self.meta, targeting_relaxation_types={"lookalike": 0, "custom_audience": 0})
        self.ok()


class PlanTests(Base):
    def test_dry_run_prints_plan_and_hash(self):
        prop, h = make_prop([create_adset()])
        self.assertEqual(self.apply(prop, h, live=False), 1)
        text = "\n".join(self.lines)
        self.assertIn("план sha256: ", text)
        for word in ("имя: Set X", "кампания: 1004", "бюджет в день: 300", "гео: countries",
                     "возраст: 18-65", "интересы:", "площадки: facebook", "пиксель: 111",
                     "событие: PURCHASE", "цель: LINK_CLICKS", "billing: IMPRESSIONS",
                     "dsa: beneficiary"):
            self.assertIn(word, text)
        self.assertEqual(self.meta.posts, 0)

    def test_dry_run_shows_flexible_and_exclusions(self):
        _tg(self.meta,
            flexible_spec=[{"interests": [{"id": "77", "name": "FlexInterestXYZ"}]}],
            exclusions={"interests": [{"id": "78", "name": "ExcludedInterestXYZ"}]})
        prop, h = make_prop([create_adset()])
        self.assertEqual(self.apply(prop, h, live=False), 1)
        text = "\n".join(self.lines)
        self.assertIn("FlexInterestXYZ", text)
        self.assertIn("ExcludedInterestXYZ", text)
        self.assertIn("targeting целиком: ", text)
        self.assertEqual(self.meta.posts, 0)

    def test_live_without_plan_hash_refused_before_post(self):
        prop, h = make_prop([create_adset()])
        with self.assertRaisesRegex(Refusal, "--plan-hash"):
            self.apply(prop, h, plan_hash=None)
        self.assertEqual(self.meta.posts, 0)

    def test_live_wrong_plan_hash_refused_before_post(self):
        prop, h = make_prop([create_adset()])
        with self.assertRaisesRegex(Refusal, "эталон или план изменился"):
            self.apply(prop, h, plan_hash="0" * 64)
        self.assertEqual(self.meta.posts, 0)

    def test_etalon_changed_after_dry_run_refused(self):
        prop, h = make_prop([create_adset()])
        digest = plan_hash_for(prop, h, self.cfg, self.journal, self.factory, NOW)
        _set(self.meta, "500", "daily_budget", "299")
        with self.assertRaisesRegex(Refusal, "эталон или план изменился"):
            self.apply(prop, h, plan_hash=digest)
        self.assertEqual(self.meta.posts, 0)

    def test_hash_needed_only_for_creating_actions(self):
        prop, h = make_prop([rename()])
        self.assertEqual(self.apply(prop, h, plan_hash=None), 1)

    def test_live_creates_paused_with_plan_fields(self):
        prop, h = make_prop([create_adset()])
        self.assertEqual(self.apply(prop, h), 1)
        nid = self.names("Set X")[0]
        obj = self.meta.objs[nid]
        self.assertEqual(obj["status"], "PAUSED")
        self.assertEqual(obj["campaign_id"], "1004")
        self.assertEqual(obj["daily_budget"], "300")
        self.assertEqual(obj["targeting"]["targeting_automation"], {"advantage_audience": 0})



class DivergeTests(Base):
    """Созданное не совпало с планом: diverged, done не пишется, повтор запрещён."""

    def mutate_after_post(self, fn):
        orig = self.meta.post

        def post(path, params=None):
            res = orig(path, params)
            if path.endswith("/adsets") or path.endswith("/copies"):
                fn(self.meta.objs[res.get("id") or res.get("copied_adset_id")])
            return res
        self.meta.post = post

    def events(self, aid):
        return [r["event"] for r in self.journal.records() if r.get("action_id") == aid]

    def test_extra_targeting_key_diverges(self):
        self.mutate_after_post(lambda o: o["targeting"].update(custom_audiences=[{"id": "7"}]))
        prop, h = make_prop([create_adset()])
        with self.assertRaisesRegex(Refusal, "расхождением"):
            self.apply(prop, h)
        self.assertIn("diverged", self.events("p1#1"))
        self.assertNotIn("done", self.events("p1#1"))
        self.assertEqual(self.meta.posts, 1)

    def test_repeat_after_diverged_refused_without_post(self):
        self.mutate_after_post(lambda o: o["targeting"].update(custom_audiences=[{"id": "7"}]))
        prop, h = make_prop([create_adset()])
        with self.assertRaises(Refusal):
            self.apply(prop, h)
        with self.assertRaisesRegex(Refusal, "расхождением"):
            self.apply(prop, h)
        self.assertEqual(self.meta.posts, 1)

    def test_cabinet_blocked_for_other_proposal_after_diverged(self):
        self.mutate_after_post(lambda o: o["targeting"].update(custom_audiences=[{"id": "7"}]))
        prop, h = make_prop([create_adset()])
        with self.assertRaises(Refusal):
            self.apply(prop, h)
        other, oh = make_prop([rename()], pid="p2")
        with self.assertRaisesRegex(Refusal, "сначала доведите"):
            self.apply(other, oh)
        self.assertEqual(self.meta.posts, 1)

    def test_rollback_refused_after_diverged(self):
        from tests.test_executor import rollback
        self.mutate_after_post(lambda o: o["targeting"].update(custom_audiences=[{"id": "7"}]))
        prop, h = make_prop([create_adset()])
        with self.assertRaises(Refusal):
            self.apply(prop, h)
        with self.assertRaises(Refusal):
            rollback("p1#1", self.cfg, self.journal, self.factory, True, NOW,
                     out=self.out)
        self.assertEqual(self.meta.posts, 1)

    def test_bad_daily_budget_after_post_diverges(self):
        self.mutate_after_post(lambda o: o.update(daily_budget="5000"))
        prop, h = make_prop([create_adset()])
        with self.assertRaisesRegex(Refusal, "расхождением"):
            self.apply(prop, h)
        self.assertIn("diverged", self.events("p1#1"))

    def test_string_budget_and_age_are_normal(self):
        def fn(o):
            o["daily_budget"] = "300"
            o["targeting"]["age_min"] = "18"
        self.mutate_after_post(fn)
        prop, h = make_prop([create_adset()])
        self.assertEqual(self.apply(prop, h), 1)
        self.assertIn("done", self.events("p1#1"))

    def test_location_types_added_is_normal(self):
        def fn(o):
            o["targeting"]["geo_locations"]["location_types"] = ["home", "recent"]
        self.mutate_after_post(fn)
        prop, h = make_prop([create_adset()])
        self.assertEqual(self.apply(prop, h), 1)

    def test_smart_pse_false_added_is_normal(self):
        self.mutate_after_post(lambda o: o["promoted_object"].update(smart_pse_enabled=False))
        prop, h = make_prop([create_adset()])
        self.assertEqual(self.apply(prop, h), 1)

    def test_bid_strategy_appeared_is_normal(self):
        _set(self.meta, "500", "bid_strategy", None)
        self.mutate_after_post(lambda o: o.update(bid_strategy="LOWEST_COST_WITHOUT_CAP"))
        prop, h = make_prop([create_adset()])
        self.assertEqual(self.apply(prop, h), 1)

    def test_interest_names_localized_by_id_is_normal(self):
        _tg(self.meta, interests=[{"id": "6003", "name": "Fitness"}])

        def fn(o):
            o["targeting"]["interests"] = [{"id": "6003", "name": "Фитнес"}]
        self.mutate_after_post(fn)
        prop, h = make_prop([create_adset()])
        self.assertEqual(self.apply(prop, h), 1)

    def test_resolve_closes_diverged_and_blocks_rerun(self):
        from metaexec.executor import resolve
        self.mutate_after_post(lambda o: o["targeting"].update(custom_audiences=[{"id": "7"}]))
        prop, h = make_prop([create_adset()])
        with self.assertRaises(Refusal):
            self.apply(prop, h)
        resolve("p1#1", "done", "проверил в Ads Manager", h, self.cfg, self.journal, NOW,
                out=self.out)
        self.assertIn("resolved_done", self.events("p1#1"))
        with self.assertRaises(Refusal):
            self.apply(prop, h)
        self.assertEqual(self.meta.posts, 1)

    def test_copy_eu_dsa_missing_after_copy_diverges(self):
        _tg(self.meta, geo_locations={"countries": ["US", "FR"]})
        _set(self.meta, "500", "dsa_beneficiary", "Some Co")
        _set(self.meta, "500", "dsa_payor", "Some Co")
        cfg = make_cfg(self.data_dir)
        cfg["clients"]["acme"]["create_rules"]["countries"] = ["US", "FR"]
        self.mutate_after_post(lambda o: o.update(dsa_payor=None))
        prop, h = make_prop([copy_adset()])
        with self.assertRaisesRegex(Refusal, "расхождением"):
            self.apply(prop, h, cfg=cfg)
        self.assertIn("diverged", self.events("p1#1"))


if __name__ == "__main__":
    unittest.main()
