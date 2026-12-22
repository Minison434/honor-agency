"""Фикс 6 (пагинация get_all) и фикс 7 (preflight fail-closed). Без сети."""

import copy
import unittest

from metaexec.graph import GraphError
from metaexec.preflight import exit_code
from tests.test_graph import make_graph
from tests.test_preflight import (
    ADSET_ID, GOOD_ADSET, GOOD_AD, GOOD_EXPECT, GOOD_STATS, FakeGraph, run, results)

GOOD_LINK = "https://shop.example.ru/offer?utm_source=a&utm_medium=b&utm_campaign=c"


def page(data, after=None, has_next=False):
    p = {"data": data}
    if after is not None or has_next:
        paging = {}
        if after is not None:
            paging["cursors"] = {"after": after}
        if has_next:
            paging["next"] = "https://graph.facebook.com/next"
        p["paging"] = paging
    return p


def ad_with(**creative):
    ad = copy.deepcopy(GOOD_AD)
    ad["creative"].update(creative)
    return ad


def check(ad, expect=None):
    return run(FakeGraph(GOOD_ADSET, [ad], GOOD_STATS), expect)


def oss_link(link):
    return {"link_data": {"link": link}}


class GetAllPagingTests(unittest.TestCase):
    def test_empty_first_page_with_next_goes_on(self):
        items = [page([], after="A", has_next=True), page([{"id": 2}])]
        g, opener, _ = make_graph(items, allow_post=False)
        out = g.get_all("act/ads")
        self.assertEqual(out, [{"id": 2}])
        self.assertEqual(len(opener.calls), 2)

    def test_empty_page_with_next_without_cursor_is_error(self):
        items = [{"data": [], "paging": {"next": "https://x"}}]
        g, _, _ = make_graph(items, allow_post=False)
        with self.assertRaises(GraphError):
            g.get_all("act/ads")

    def test_data_missing_is_error(self):
        g, _, _ = make_graph([{"paging": {}}], allow_post=False)
        with self.assertRaises(GraphError):
            g.get_all("act/ads")

    def test_data_not_list_is_error(self):
        g, _, _ = make_graph([{"data": {"id": 1}}], allow_post=False)
        with self.assertRaises(GraphError):
            g.get_all("act/ads")

    def test_response_not_dict_is_error(self):
        g, _, _ = make_graph([[{"id": 1}]], allow_post=False)
        with self.assertRaises(GraphError):
            g.get_all("act/ads")

    def test_same_cursor_twice_is_error_after_two_calls(self):
        same = page([{"id": 1}], after="A", has_next=True)
        g, opener, _ = make_graph([same, same, same, same], allow_post=False)
        with self.assertRaises(GraphError):
            g.get_all("act/ads")
        self.assertEqual(len(opener.calls), 2)

    def test_empty_pages_over_max_pages_is_error(self):
        items = [page([], after=c, has_next=True) for c in ("A", "B", "C")]
        g, opener, _ = make_graph(items, allow_post=False)
        with self.assertRaises(GraphError):
            g.get_all("act/ads", max_pages=2)
        self.assertEqual(len(opener.calls), 2)

    def test_last_empty_page_without_next_ends(self):
        items = [page([{"id": 1}], after="A", has_next=True), page([])]
        g, _, _ = make_graph(items, allow_post=False)
        self.assertEqual(g.get_all("act/ads"), [{"id": 1}])


class PreflightLinkSafetyTests(unittest.TestCase):
    """Фикс 7a: спорные ссылки — unchecked, не ok."""

    def expect_good(self):
        exp = dict(GOOD_EXPECT)
        exp["domain"] = "good.com"
        exp["path"] = None
        return exp

    def link_result(self, link):
        ad = ad_with(object_story_spec=oss_link(link))
        return results(check(ad, self.expect_good()), "ссылка")

    def test_backslash_trick_not_ok(self):
        link = "https://evil.com\\@good.com/offer?utm_source=a&utm_medium=b&utm_campaign=c"
        self.assertEqual(self.link_result(link), ["unchecked"])

    def test_at_in_netloc_not_ok(self):
        link = "https://good.com@good.com/offer?utm_source=a&utm_medium=b&utm_campaign=c"
        self.assertEqual(self.link_result(link), ["unchecked"])

    def test_space_in_link_not_ok(self):
        link = "https://good.com/offer?x=1 y&utm_source=a&utm_medium=b&utm_campaign=c"
        self.assertEqual(self.link_result(link), ["unchecked"])

    def test_control_char_in_link_not_ok(self):
        link = "https://good.com/offer?utm_source=a&utm_medium=b&utm_campaign=c&z=\t1"
        self.assertEqual(self.link_result(link), ["unchecked"])

    def test_non_ascii_link_not_ok(self):
        link = "https://good.com/оффер?utm_source=a&utm_medium=b&utm_campaign=c"
        self.assertEqual(self.link_result(link), ["unchecked"])

    def test_clean_link_still_ok(self):
        self.assertEqual(self.link_result(
            "https://good.com/offer?utm_source=a&utm_medium=b&utm_campaign=c"), ["ok"])


class PreflightStructureTests(unittest.TestCase):
    """Фикс 7b/7c: рекурсивный сбор ссылок, неизвестные ключи, нет spec."""

    def test_template_child_attachment_bad_is_error(self):
        oss = {"template_data": {"child_attachments": [
            {"link": "https://evil.com/offer?utm_source=a&utm_medium=b&utm_campaign=c"}]}}
        rows = check(ad_with(object_story_spec=oss))
        self.assertEqual(results(rows, "ссылка"), ["error"])

    def test_template_child_attachment_good_is_ok(self):
        oss = {"template_data": {"child_attachments": [{"link": GOOD_LINK}]}}
        rows = check(ad_with(object_story_spec=oss))
        self.assertEqual(results(rows, "ссылка"), ["ok"])

    def test_photo_call_to_action_bad_is_error(self):
        oss = {"photo_data": {
            "url": "https://cdn.example.ru/img.jpg",
            "call_to_action": {"type": "SHOP_NOW", "value": {
                "link": "https://evil.com/offer?utm_source=a&utm_medium=b&utm_campaign=c"}}}}
        rows = check(ad_with(object_story_spec=oss))
        self.assertEqual(results(rows, "ссылка"), ["error"])

    def test_photo_image_url_is_not_link_and_cta_good_is_ok(self):
        oss = {"photo_data": {
            "url": "https://evil-cdn.com/img.jpg",
            "image_url": "https://evil-cdn.com/img2.jpg",
            "call_to_action": {"type": "SHOP_NOW", "value": {"link": GOOD_LINK}}}}
        rows = check(ad_with(object_story_spec=oss))
        self.assertEqual(results(rows, "ссылка"), ["ok"])

    def test_deeplink_under_nested_dict_is_error(self):
        oss = {"link_data": {"link": GOOD_LINK,
                             "app_link": {"deeplink_url": "https://evil.com/x"}}}
        rows = check(ad_with(object_story_spec=oss))
        self.assertEqual(results(rows, "ссылка"), ["error"])

    def test_http_string_under_unknown_asset_key_is_error(self):
        afs = {"bodies": [{"text": "hi"}], "extra": {"bar": "https://evil.com/x"}}
        ad = ad_with(object_story_spec=None, asset_feed_spec=afs)
        self.assertEqual(results(check(ad), "ссылка"), ["error"])

    def test_unknown_top_level_oss_key_is_unchecked(self):
        oss = dict(oss_link(GOOD_LINK))
        oss["weird_spec"] = {"x": 1}
        rows = check(ad_with(object_story_spec=oss))
        self.assertEqual(results(rows, "ссылка"), ["unchecked"])

    def test_only_link_url_without_specs_is_unchecked(self):
        ad = ad_with(object_story_spec=None, link_url=GOOD_LINK)
        self.assertEqual(results(check(ad), "ссылка"), ["unchecked"])

    def test_bad_link_beats_unchecked(self):
        oss = {"link_data": {"link": "https://evil.com/x"}, "weird_spec": {}}
        rows = check(ad_with(object_story_spec=oss))
        self.assertEqual(results(rows, "ссылка"), ["error"])

    def test_non_string_link_value_is_unchecked(self):
        oss = {"link_data": {"link": [GOOD_LINK]}}
        rows = check(ad_with(object_story_spec=oss))
        self.assertEqual(results(rows, "ссылка"), ["unchecked"])


class PreflightEnhancementTests(unittest.TestCase):
    """Фикс 7d: автоулучшения."""

    def enh(self, cfs, cma):
        ad = ad_with(degrees_of_freedom_spec={"creative_features_spec": cfs},
                     contextual_multi_ads=cma)
        return results(check(ad), "автоулучшения")

    def test_empty_creative_features_spec_unchecked(self):
        self.assertEqual(self.enh({}, {"enroll_status": "OPT_OUT"}), ["unchecked"])

    def test_default_opt_in_status_unchecked(self):
        self.assertEqual(self.enh({"standard_enhancements": {"enroll_status": "DEFAULT_OPT_IN"}},
                                  {"enroll_status": "OPT_OUT"}), ["unchecked"])

    def test_non_dict_feature_value_unchecked(self):
        self.assertEqual(self.enh({"standard_enhancements": "OPT_IN"},
                                  {"enroll_status": "OPT_OUT"}), ["unchecked"])

    def test_contextual_default_status_unchecked(self):
        self.assertEqual(self.enh({"standard_enhancements": {"enroll_status": "OPT_OUT"}},
                                  {"enroll_status": "DEFAULT_OPT_IN"}), ["unchecked"])

    def test_opt_in_is_error(self):
        self.assertEqual(self.enh({"standard_enhancements": {"enroll_status": "OPT_IN"}},
                                  {"enroll_status": "OPT_OUT"}), ["error"])
        self.assertEqual(self.enh({"standard_enhancements": {"enroll_status": "OPT_OUT"}},
                                  {"enroll_status": "OPT_IN"}), ["error"])


class PreflightInterestTests(unittest.TestCase):
    """Фикс 7e: интересы в неизвестных ключах."""

    def interests(self, targeting_patch, expect=None):
        adset = copy.deepcopy(GOOD_ADSET)
        adset["targeting"].update(targeting_patch)
        rows = run(FakeGraph(adset, [copy.deepcopy(GOOD_AD)], GOOD_STATS), expect)
        return rows

    def test_banned_in_flexible_unknown_key_is_error(self):
        rows = self.interests({"flexible_spec": [
            {"user_adclusters": [{"name": "ExampleInterest"}]}]})
        self.assertEqual(results(rows, "интересы"), ["error"])

    def test_banned_in_targeting_unknown_key_is_error(self):
        rows = self.interests({"user_adclusters": [{"name": "ExampleInterest"}]})
        self.assertEqual(results(rows, "интересы"), ["error"])

    def test_unknown_key_without_banned_hit_is_unchecked(self):
        rows = self.interests({"flexible_spec": [
            {"user_adclusters": [{"name": "Gardening"}]}]})
        self.assertEqual(results(rows, "интересы"), ["unchecked"])

    def test_unknown_targeting_key_without_hit_is_unchecked(self):
        rows = self.interests({"some_new_key": 1})
        self.assertEqual(results(rows, "интересы"), ["unchecked"])


class PreflightPixelTests(unittest.TestCase):
    """Фикс 7f: пиксель и событие — ok только при обоих ожиданиях."""

    def pixel(self, expect):
        return results(run(FakeGraph(GOOD_ADSET, [GOOD_AD], GOOD_STATS), expect),
                       "пиксель и событие")

    def test_only_pixel_expected_matching_is_unchecked(self):
        exp = {"pixel_id": "999"}
        self.assertEqual(self.pixel(exp), ["unchecked"])

    def test_only_event_expected_matching_is_unchecked(self):
        exp = {"event": "PURCHASE"}
        self.assertEqual(self.pixel(exp), ["unchecked"])

    def test_both_expected_matching_is_ok(self):
        self.assertEqual(self.pixel({"pixel_id": "999", "event": "PURCHASE"}), ["ok"])


class PreflightPlatformTests(unittest.TestCase):
    """Публикаторы: пустой или неизвестная площадка — не ok."""

    def platforms(self, pp):
        adset = copy.deepcopy(GOOD_ADSET)
        adset["targeting"]["publisher_platforms"] = pp
        return results(run(FakeGraph(adset, [copy.deepcopy(GOOD_AD)], GOOD_STATS)),
                       "Audience Network")

    def test_empty_platforms_unchecked(self):
        self.assertEqual(self.platforms([]), ["unchecked"])

    def test_unknown_platform_unchecked(self):
        self.assertEqual(self.platforms(["facebook", "tiktok"]), ["unchecked"])

    def test_known_platforms_ok(self):
        self.assertEqual(self.platforms(["facebook", "instagram", "threads"]), ["ok"])


class PreflightGenderRegressionTests(unittest.TestCase):
    """Пол с неизвестным значением уже был unchecked; тест фиксирует это."""

    def test_unknown_gender_value_unchecked(self):
        adset = copy.deepcopy(GOOD_ADSET)
        adset["targeting"]["genders"] = [2, 3]
        rows = run(FakeGraph(adset, [copy.deepcopy(GOOD_AD)], GOOD_STATS))
        self.assertEqual(results(rows, "пол"), ["unchecked"])
        self.assertNotEqual(exit_code(rows), 0)


if __name__ == "__main__":
    unittest.main()
