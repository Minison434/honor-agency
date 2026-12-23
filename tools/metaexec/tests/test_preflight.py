"""Тесты preflight: фейковый граф, без сети. Post вызывать нельзя."""

import copy
import unittest
from datetime import datetime, timezone

from metaexec.errors import Refusal
from metaexec.graph import GraphError
from metaexec.preflight import enhancements_block, exit_code, format_table, run_preflight

NOW = datetime(2026, 12, 22, 10, 0, tzinfo=timezone.utc)
ACC_CFG = {"account": "act_123", "mode": "full"}
ADSET_ID = "111"

GOOD_ADSET = {
    "id": ADSET_ID, "account_id": "123", "name": "Группа Б",
    "effective_status": "ACTIVE", "optimization_goal": "OFFSITE_CONVERSIONS",
    "promoted_object": {"pixel_id": "999", "custom_event_type": "PURCHASE"},
    "targeting": {
        "publisher_platforms": ["facebook", "instagram"],
        "flexible_spec": [{"interests": [{"name": "Gardening"}]}],
        "age_min": 25, "age_max": 45, "genders": [2],
        "geo_locations": {"countries": ["RU"], "location_types": ["home"]},
        "targeting_automation": {"advantage_audience": 0},
    },
}

GOOD_AD = {
    "id": "1", "name": "Объявление А", "effective_status": "ACTIVE",
    "creative": {
        "object_story_spec": {"link_data": {
            "link": "https://shop.example.ru/offer/x?utm_source=a&utm_medium=b&utm_campaign=c"}},
        "degrees_of_freedom_spec": {"creative_features_spec": {
            "standard_enhancements": {"enroll_status": "OPT_OUT"}}},
        "contextual_multi_ads": {"enroll_status": "OPT_OUT"},
    },
}

GOOD_EXPECT = {
    "domain": "shop.example.ru", "path": "/offer", "banned_interests": ["ExampleInterest"],
    "event": "PURCHASE", "pixel_id": "999", "age_min": 25, "age_max": 45,
    "genders": [2], "countries": ["RU"],
}

GOOD_STATS = [{"data": [{"value": "Purchase", "count": "4"}]}]


def bad_adset():
    a = copy.deepcopy(GOOD_ADSET)
    a["promoted_object"] = {"pixel_id": "999", "custom_event_type": "LEAD"}
    a["targeting"] = {
        "publisher_platforms": ["facebook", "audience_network"],
        "flexible_spec": [{"interests": [{"name": "ExampleInterest"}]}],
        "age_min": 18, "age_max": 65, "genders": [1],
        "geo_locations": {"countries": ["US"], "cities": [{"key": "1"}]},
        "targeting_automation": {"advantage_audience": 1},
    }
    return a


def bad_ad():
    return {
        "id": "2", "name": "Плохое", "effective_status": "DISAPPROVED",
        "creative": {
            "object_story_spec": {"link_data": {"link": "https://evil-domain.com/offer"}},
            "degrees_of_freedom_spec": {"creative_features_spec": {
                "standard_enhancements": {"enroll_status": "OPT_IN"}}},
            "contextual_multi_ads": {"enroll_status": "OPT_OUT"},
        },
    }


class FakeGraph:
    def __init__(self, adset, ads, stats=None, stats_error=None, account_id=None):
        self.adset = adset
        self.ads = ads
        self.stats = stats
        self.stats_error = stats_error
        self.calls = []

    def get(self, path, params=None):
        self.calls.append(("get", path, params))
        if path != ADSET_ID:
            raise AssertionError("неожиданный путь " + path)
        if isinstance(self.adset, Exception):
            raise self.adset
        return copy.deepcopy(self.adset)

    def get_all(self, path, params=None):
        self.calls.append(("get_all", path, params))
        if path == "{}/ads".format(ADSET_ID):
            if isinstance(self.ads, Exception):
                raise self.ads
            return copy.deepcopy(self.ads)
        if path.endswith("/stats"):
            if self.stats_error is not None:
                raise self.stats_error
            return copy.deepcopy(self.stats)
        raise AssertionError("неожиданный путь " + path)

    def post(self, *a, **kw):
        raise AssertionError("preflight не должен вызывать post")


def run(graph, expect=None, cfg=None):
    return run_preflight(graph, cfg or ACC_CFG, GOOD_EXPECT if expect is None else expect,
                         ADSET_ID, NOW)


def results(rows, check):
    return [r["result"] for r in rows if r["check"] == check]


class PreflightGoodTest(unittest.TestCase):
    def test_good_campaign_all_ok_and_exit_0(self):
        g = FakeGraph(GOOD_ADSET, [GOOD_AD], GOOD_STATS)
        rows = run(g)
        self.assertTrue(rows)
        for r in rows:
            self.assertEqual(r["result"], "ok", r)
        self.assertEqual(exit_code(rows), 0)

    def test_no_post_called(self):
        g = FakeGraph(GOOD_ADSET, [GOOD_AD], GOOD_STATS)
        run(g)
        self.assertTrue(all(c[0] == "get" or c[0] == "get_all" for c in g.calls))

    def test_adset_fields_and_ads_fields_requested(self):
        g = FakeGraph(GOOD_ADSET, [GOOD_AD], GOOD_STATS)
        run(g)
        self.assertEqual(g.calls[0][1], ADSET_ID)
        self.assertIn("promoted_object", g.calls[0][2]["fields"])
        ads_call = [c for c in g.calls if c[1].endswith("/ads")][0]
        self.assertIn("degrees_of_freedom_spec", ads_call[2]["fields"])

    def test_stats_flat_format_also_ok(self):
        flat = [{"value": "Purchase", "count": 4}]
        rows = run(FakeGraph(GOOD_ADSET, [GOOD_AD], flat))
        self.assertEqual(results(rows, "событие за 3 дня"), ["ok"])


class PreflightBadTest(unittest.TestCase):
    def setUp(self):
        self.rows = run(FakeGraph(bad_adset(), [bad_ad()], [{"data": []}]))

    def test_bad_campaign_checks_are_error(self):
        for check in ("ссылка", "UTM", "Audience Network", "интересы",
                      "пиксель и событие", "событие за 3 дня", "расширение аудитории",
                      "возраст", "пол", "гео", "автоулучшения", "статус объявления"):
            self.assertIn("error", results(self.rows, check), check)
            self.assertNotIn("ok", results(self.rows, check), check)
        self.assertEqual(exit_code(self.rows), 1)

    def test_bad_link_detail_mentions_domain(self):
        det = [r["detail"] for r in self.rows if r["check"] == "ссылка"][0]
        self.assertIn("evil-domain.com", det)

    def test_interest_detail_lists_all_names(self):
        det = [r["detail"] for r in self.rows if r["check"] == "интересы"][0]
        self.assertIn("ExampleInterest", det)

    def test_no_events_error(self):
        self.assertEqual(results(self.rows, "событие за 3 дня"), ["error"])

    def test_disapproved_ad_error(self):
        self.assertEqual(results(self.rows, "статус объявления"), ["error"])


class EnhancementsBlockTest(unittest.TestCase):
    def test_no_on_no_unknown_no_block(self):
        rows = run(FakeGraph(GOOD_ADSET, [GOOD_AD], GOOD_STATS))
        self.assertEqual(enhancements_block(rows), "")

    def test_opt_in_keys_listed_per_ad(self):
        ad = copy.deepcopy(GOOD_AD)
        ad["creative"]["degrees_of_freedom_spec"]["creative_features_spec"]["text_optimizations"] = {
            "enroll_status": "OPT_IN"}
        ad["creative"]["contextual_multi_ads"] = {"enroll_status": "OPT_IN"}
        rows = run(FakeGraph(GOOD_ADSET, [ad], GOOD_STATS))
        block = enhancements_block(rows)
        self.assertEqual(block.splitlines(), [
            "Автоулучшения: выключить вручную (названия из API)",
            "ad 1 Объявление А: text_optimizations, contextual_multi_ads"])

    def test_bad_ad_opt_in_in_block(self):
        rows = run(FakeGraph(bad_adset(), [bad_ad()], [{"data": []}]))
        block = enhancements_block(rows)
        self.assertIn("ad 2 Плохое: standard_enhancements", block)
        self.assertNotIn("Проверить вручную", block)

    def test_unknown_listed_in_manual_subblock(self):
        ad = copy.deepcopy(GOOD_AD)
        del ad["creative"]["degrees_of_freedom_spec"]
        rows = run(FakeGraph(GOOD_ADSET, [ad], GOOD_STATS))
        block = enhancements_block(rows)
        self.assertEqual(block.splitlines()[0], "Проверить вручную (данных нет)")
        self.assertIn("ad 1 Объявление А: нет данных", block)
        self.assertNotIn("выключить вручную", block)

    def test_both_blocks_separated(self):
        bad = copy.deepcopy(GOOD_AD)
        bad["id"] = "5"
        bad["creative"]["degrees_of_freedom_spec"]["creative_features_spec"]["x"] = {
            "enroll_status": "OPT_IN"}
        unk = copy.deepcopy(GOOD_AD)
        unk["id"] = "6"
        del unk["creative"]["degrees_of_freedom_spec"]
        rows = run(FakeGraph(GOOD_ADSET, [bad, unk], GOOD_STATS))
        block = enhancements_block(rows)
        self.assertIn("ad 5 Объявление А: x", block)
        self.assertIn("\n\nПроверить вручную (данных нет)\n", block)
        self.assertIn("ad 6 Объявление А: нет данных", block)


class PreflightLinkTest(unittest.TestCase):
    def check_link(self, link, expect_result):
        ad = copy.deepcopy(GOOD_AD)
        ad["creative"]["object_story_spec"]["link_data"]["link"] = link
        rows = run(FakeGraph(GOOD_ADSET, [ad], GOOD_STATS))
        self.assertEqual(results(rows, "ссылка"), [expect_result], link)

    def test_lookalike_domains_error(self):
        for link in ("https://evil-domain.com/offer/x?utm_source=a&utm_medium=b&utm_campaign=c",
                     "https://shop.example.ru.evil.com/offer?utm_source=a&utm_medium=b&utm_campaign=c",
                     "https://shop.example.ru@evil.com/offer?utm_source=a&utm_medium=b&utm_campaign=c",
                     "https://xshop.example.ru/offer?utm_source=a&utm_medium=b&utm_campaign=c"):
            self.check_link(link, "error")

    def test_www_and_http_ok(self):
        self.check_link("https://www.shop.example.ru/offer?utm_source=a&utm_medium=b&utm_campaign=c",
                        "ok")
        self.check_link("http://shop.example.ru/offer?utm_source=a&utm_medium=b&utm_campaign=c",
                        "ok")

    def test_bad_scheme_error(self):
        self.check_link("ftp://shop.example.ru/offer?utm_source=a&utm_medium=b&utm_campaign=c",
                        "error")

    def test_path_segment_boundary(self):
        base = "https://shop.example.ru{}?utm_source=a&utm_medium=b&utm_campaign=c"
        self.check_link(base.format("/offers"), "error")
        self.check_link(base.format("/offer"), "ok")
        self.check_link(base.format("/offer/sub"), "ok")
        self.check_link(base.format("/offer/"), "ok")

    def test_several_links_one_bad_is_error(self):
        ad = copy.deepcopy(GOOD_AD)
        ad["creative"]["asset_feed_spec"] = {"link_urls": [
            {"website_url": "https://shop.example.ru/offer?utm_source=a&utm_medium=b&utm_campaign=c"},
            {"website_url": "https://evil.com/offer?utm_source=a&utm_medium=b&utm_campaign=c"}]}
        rows = run(FakeGraph(GOOD_ADSET, [ad], GOOD_STATS))
        self.assertEqual(results(rows, "ссылка"), ["error"])

    def test_no_links_unchecked(self):
        ad = copy.deepcopy(GOOD_AD)
        ad["creative"] = {"degrees_of_freedom_spec": {"creative_features_spec": {}},
                          "contextual_multi_ads": {"enroll_status": "OPT_OUT"}}
        rows = run(FakeGraph(GOOD_ADSET, [ad], GOOD_STATS))
        self.assertEqual(results(rows, "ссылка"), ["unchecked"])
        self.assertEqual(results(rows, "UTM"), ["unchecked"])

    def test_no_domain_in_expect_unchecked_with_links_shown(self):
        exp = dict(GOOD_EXPECT)
        del exp["domain"]
        rows = run(FakeGraph(GOOD_ADSET, [GOOD_AD], GOOD_STATS), exp)
        self.assertEqual(results(rows, "ссылка"), ["unchecked"])
        det = [r["detail"] for r in rows if r["check"] == "ссылка"][0]
        self.assertIn("shop.example.ru", det)

    def test_url_tags_satisfy_utm(self):
        ad = copy.deepcopy(GOOD_AD)
        ad["creative"]["object_story_spec"]["link_data"]["link"] = "https://shop.example.ru/offer"
        ad["creative"]["url_tags"] = "utm_source=a&utm_medium=b&utm_campaign=c"
        rows = run(FakeGraph(GOOD_ADSET, [ad], GOOD_STATS))
        self.assertEqual(results(rows, "UTM"), ["ok"])

    def test_utm_missing_error(self):
        ad = copy.deepcopy(GOOD_AD)
        ad["creative"]["object_story_spec"]["link_data"]["link"] = "https://shop.example.ru/offer?utm_source=a"
        rows = run(FakeGraph(GOOD_ADSET, [ad], GOOD_STATS))
        self.assertEqual(results(rows, "UTM"), ["error"])

    def test_empty_utm_value_is_missing(self):
        ad = copy.deepcopy(GOOD_AD)
        ad["creative"]["object_story_spec"]["link_data"]["link"] = "https://shop.example.ru/offer?utm_source=&utm_medium=b&utm_campaign=c"
        rows = run(FakeGraph(GOOD_ADSET, [ad], GOOD_STATS))
        self.assertEqual(results(rows, "UTM"), ["error"])


class PreflightUncheckedTest(unittest.TestCase):
    def test_no_expectations_unchecked_not_ok(self):
        rows = run(FakeGraph(GOOD_ADSET, [GOOD_AD], GOOD_STATS), expect={})
        self.assertNotIn("ok", results(rows, "возраст"))
        self.assertEqual(results(rows, "возраст"), ["unchecked"])
        self.assertEqual(results(rows, "пол"), ["unchecked"])
        self.assertEqual(results(rows, "гео"), ["unchecked"])
        self.assertEqual(results(rows, "интересы"), ["unchecked"])
        self.assertEqual(exit_code(rows), 2)

    def test_no_banned_list_interests_unchecked(self):
        exp = dict(GOOD_EXPECT)
        del exp["banned_interests"]
        rows = run(FakeGraph(GOOD_ADSET, [GOOD_AD], GOOD_STATS), exp)
        self.assertEqual(results(rows, "интересы"), ["unchecked"])

    def test_empty_banned_list_interests_unchecked(self):
        exp = dict(GOOD_EXPECT, banned_interests=[])
        rows = run(FakeGraph(GOOD_ADSET, [GOOD_AD], GOOD_STATS), exp)
        self.assertEqual(results(rows, "интересы"), ["unchecked"])

    def test_no_interests_with_banned_list_ok(self):
        a = copy.deepcopy(GOOD_ADSET)
        a["targeting"]["flexible_spec"] = []
        rows = run(FakeGraph(a, [GOOD_AD], GOOD_STATS))
        self.assertEqual(results(rows, "интересы"), ["ok"])
        det = [r["detail"] for r in rows if r["check"] == "интересы"][0]
        self.assertIn("интересов нет", det)

    def test_banned_casefold_substring_error(self):
        a = copy.deepcopy(GOOD_ADSET)
        a["targeting"]["flexible_spec"] = [{"behaviors": [{"name": "ExampleINTEREST tools"}]}]
        rows = run(FakeGraph(a, [GOOD_AD], GOOD_STATS))
        self.assertEqual(results(rows, "интересы"), ["error"])

    def test_unknown_event_type_unchecked(self):
        a = copy.deepcopy(GOOD_ADSET)
        a["promoted_object"]["custom_event_type"] = "OTHER"
        rows = run(FakeGraph(a, [GOOD_AD], GOOD_STATS), dict(GOOD_EXPECT, event="OTHER"))
        self.assertEqual(results(rows, "событие за 3 дня"), ["unchecked"])

    def test_stats_graph_error_unchecked(self):
        g = FakeGraph(GOOD_ADSET, [GOOD_AD], stats_error=GraphError(100, "нет доступа"))
        rows = run(g)
        self.assertEqual(results(rows, "событие за 3 дня"), ["unchecked"])

    def test_stats_bad_format_unchecked(self):
        for bad in ([{"data": "не список"}], [{"data": [{"value": "Purchase"}]}],
                    ["строка"], [{"data": [{"value": 5, "count": 1}]}]):
            rows = run(FakeGraph(GOOD_ADSET, [GOOD_AD], bad))
            self.assertEqual(results(rows, "событие за 3 дня"), ["unchecked"], bad)

    def test_no_pixel_event_is_error_not_ok(self):
        a = copy.deepcopy(GOOD_ADSET)
        a["promoted_object"] = {}
        rows = run(FakeGraph(a, [GOOD_AD], GOOD_STATS))
        self.assertEqual(results(rows, "пиксель и событие"), ["error"])
        self.assertEqual(results(rows, "событие за 3 дня"), ["unchecked"])

    def test_pixel_event_without_expectation_unchecked(self):
        exp = {"domain": "shop.example.ru", "path": "/offer"}
        rows = run(FakeGraph(GOOD_ADSET, [GOOD_AD], GOOD_STATS), exp)
        self.assertEqual(results(rows, "пиксель и событие"), ["unchecked"])

    def test_advantage_audience_absent_unchecked(self):
        a = copy.deepcopy(GOOD_ADSET)
        del a["targeting"]["targeting_automation"]
        rows = run(FakeGraph(a, [GOOD_AD], GOOD_STATS))
        self.assertEqual(results(rows, "расширение аудитории"), ["unchecked"])

    def test_no_ads_is_error(self):
        rows = run(FakeGraph(GOOD_ADSET, [], GOOD_STATS))
        self.assertEqual([r["result"] for r in rows if r["detail"] == "объявлений нет"], ["error"])
        self.assertEqual(exit_code(rows), 1)

    def test_ads_get_error_unchecked(self):
        rows = run(FakeGraph(GOOD_ADSET, GraphError(1, "упс"), GOOD_STATS))
        self.assertIn("unchecked", results(rows, "объявления"))
        self.assertNotIn("ok", results(rows, "объявления"))

    def test_adset_get_error_unchecked(self):
        rows = run(FakeGraph(GraphError(1, "упс"), [GOOD_AD], GOOD_STATS))
        self.assertEqual([r["result"] for r in rows], ["unchecked"])
        self.assertEqual(exit_code(rows), 2)

    def test_unknown_status_unchecked(self):
        ad = dict(GOOD_AD, effective_status="ARCHIVED")
        rows = run(FakeGraph(GOOD_ADSET, [ad], GOOD_STATS))
        self.assertEqual(results(rows, "статус объявления"), ["unchecked"])

    def test_no_creative_features_spec_unchecked(self):
        ad = copy.deepcopy(GOOD_AD)
        del ad["creative"]["degrees_of_freedom_spec"]
        rows = run(FakeGraph(GOOD_ADSET, [ad], GOOD_STATS))
        self.assertEqual(results(rows, "автоулучшения"), ["unchecked"])

    def test_no_contextual_multi_ads_unchecked(self):
        ad = copy.deepcopy(GOOD_AD)
        del ad["creative"]["contextual_multi_ads"]
        rows = run(FakeGraph(GOOD_ADSET, [ad], GOOD_STATS))
        self.assertEqual(results(rows, "автоулучшения"), ["unchecked"])

    def test_no_publisher_platforms_is_error_not_unchecked(self):
        a = copy.deepcopy(GOOD_ADSET)
        del a["targeting"]["publisher_platforms"]
        rows = run(FakeGraph(a, [GOOD_AD], GOOD_STATS))
        self.assertEqual(results(rows, "Audience Network"), ["error"])

    def test_targeting_not_dict_all_group_unchecked(self):
        a = copy.deepcopy(GOOD_ADSET)
        a["targeting"] = "x"
        rows = run(FakeGraph(a, [GOOD_AD], GOOD_STATS))
        for check in ("Audience Network", "интересы", "возраст", "пол", "гео"):
            self.assertEqual(results(rows, check), ["unchecked"], check)

    def test_geo_extra_keys_error(self):
        a = copy.deepcopy(GOOD_ADSET)
        a["targeting"]["geo_locations"]["regions"] = [{"key": "1"}]
        rows = run(FakeGraph(a, [GOOD_AD], GOOD_STATS))
        self.assertEqual(results(rows, "гео"), ["error"])

    def test_unexpected_type_never_ok(self):
        a = copy.deepcopy(GOOD_ADSET)
        a["targeting"]["flexible_spec"] = "не список"
        rows = run(FakeGraph(a, [GOOD_AD], GOOD_STATS))
        self.assertEqual(results(rows, "интересы"), ["unchecked"])


class PreflightAgeGenderGeoTest(unittest.TestCase):
    def one(self, mutate, check, expect=None):
        a = copy.deepcopy(GOOD_ADSET)
        mutate(a["targeting"])
        rows = run(FakeGraph(a, [GOOD_AD], GOOD_STATS), expect)
        return results(rows, check)

    def test_age_mismatch_error(self):
        self.assertEqual(self.one(lambda t: t.update(age_min=18), "возраст"), ["error"])

    def test_gender_all_when_absent_and_expect_empty_ok(self):
        def m(t):
            del t["genders"]
        self.assertEqual(self.one(m, "пол", dict(GOOD_EXPECT, genders=[])), ["ok"])

    def test_gender_mismatch_error(self):
        self.assertEqual(self.one(lambda t: t.update(genders=[1]), "пол"), ["error"])

    def test_gender_all_vs_expect_female_error(self):
        def m(t):
            del t["genders"]
        self.assertEqual(self.one(m, "пол"), ["error"])

    def test_geo_countries_mismatch_error(self):
        self.assertEqual(
            self.one(lambda t: t.update(geo_locations={"countries": ["US"]}), "гео"), ["error"])

    def test_geo_location_types_ignored(self):
        self.assertEqual(
            self.one(lambda t: t.update(geo_locations={"countries": ["RU"], "location_types": ["home"]}),
                     "гео"), ["ok"])

    def test_no_expectation_age_gender_geo_unchecked(self):
        exp = {"domain": "shop.example.ru"}
        a = copy.deepcopy(GOOD_ADSET)
        rows = run(FakeGraph(a, [GOOD_AD], GOOD_STATS), exp)
        for check in ("возраст", "пол", "гео"):
            self.assertEqual(results(rows, check), ["unchecked"], check)
        det = [r["detail"] for r in rows if r["check"] == "гео"][0]
        self.assertIn("RU", det)

    def test_expansion_flags_error(self):
        self.assertEqual(self.one(lambda t: t.update(targeting_optimization="expansion_all"),
                                  "расширение аудитории"), ["error"])
        self.assertEqual(self.one(lambda t: t.update(targeting_relaxation_types={"lookalike": 1}),
                                  "расширение аудитории"), ["error"])
        self.assertEqual(self.one(lambda t: t["targeting_automation"].update(advantage_audience=1),
                                  "расширение аудитории"), ["error"])


class PreflightAdEnhancementTest(unittest.TestCase):
    def test_opt_in_error_lists_features(self):
        ad = copy.deepcopy(GOOD_AD)
        ad["creative"]["degrees_of_freedom_spec"]["creative_features_spec"]["image_touchups"] = {
            "enroll_status": "OPT_IN"}
        ad["creative"]["contextual_multi_ads"]["enroll_status"] = "OPT_IN"
        rows = run(FakeGraph(GOOD_ADSET, [ad], GOOD_STATS))
        self.assertEqual(results(rows, "автоулучшения"), ["error"])
        det = [r["detail"] for r in rows if r["check"] == "автоулучшения"][0]
        self.assertIn("image_touchups", det)
        self.assertIn("contextual_multi_ads", det)


class PreflightFormatTest(unittest.TestCase):
    def test_format_table_has_russian_results(self):
        rows = run(FakeGraph(bad_adset(), [bad_ad()], [{"data": []}]))
        text = format_table(rows)
        self.assertIn("ошибка", text)
        self.assertIn("объект", text.splitlines()[0])
        self.assertIn("пояснение", text.splitlines()[0])

    def test_exit_code_rules(self):
        self.assertEqual(exit_code([]), 2)
        self.assertEqual(exit_code([{"result": "ok"}]), 0)
        self.assertEqual(exit_code([{"result": "ok"}, {"result": "unchecked"}]), 2)
        self.assertEqual(exit_code([{"result": "unchecked"}, {"result": "error"}]), 1)


class PreflightAccountTest(unittest.TestCase):
    def test_foreign_account_refused(self):
        a = copy.deepcopy(GOOD_ADSET)
        a["account_id"] = "999"
        with self.assertRaises(Refusal):
            run(FakeGraph(a, [GOOD_AD], GOOD_STATS))

    def test_missing_account_id_refused(self):
        a = copy.deepcopy(GOOD_ADSET)
        del a["account_id"]
        with self.assertRaises(Refusal):
            run(FakeGraph(a, [GOOD_AD], GOOD_STATS))

    def test_watch_only_client_still_runs(self):
        cfg = {"account": "act_123", "mode": "watch_only"}
        rows = run(FakeGraph(GOOD_ADSET, [GOOD_AD], GOOD_STATS), cfg=cfg)
        self.assertEqual(exit_code(rows), 0)

    def test_adset_id_not_digits_refused(self):
        with self.assertRaises(Refusal):
            run_preflight(FakeGraph(GOOD_ADSET, [], []), ACC_CFG, GOOD_EXPECT,
                          "111/../x", NOW)


if __name__ == "__main__":
    unittest.main()
