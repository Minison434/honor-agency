import copy
import json
import unittest

from metaguard import checks as C

DATES = {
    "yesterday": {"since": "2026-12-20", "until": "2026-12-20"},
    "last7": {"since": "2026-12-14", "until": "2026-12-20"},
    "prev7": {"since": "2026-12-07", "until": "2026-12-13"},
    "today": {"since": "2026-12-21", "until": "2026-12-21"},
}
L7 = "14.12.2026–20.12.2026"
P7 = "07.12.2026–13.12.2026"


def bundle(**kw):
    b = {
        "currency": "USD", "dates": DATES, "campaigns": [], "adsets": [], "ads": [],
        "bad_ads": [], "insights": {}, "breakdowns": {"age": None, "country": None, "platform": None},
        "pixel_events": {},
    }
    b.update(kw)
    return b


def adset(i, name="as1", status="ACTIVE", **kw):
    d = {"id": i, "name": name, "campaign_id": "c1", "effective_status": status}
    d.update(kw)
    return d


def campaign(i, name="camp1", status="ACTIVE", **kw):
    d = {"id": i, "name": name, "effective_status": status}
    d.update(kw)
    return d


def ad(i, adset_id="as1", status="ACTIVE", **kw):
    d = {"id": i, "name": f"ad{i}", "adset_id": adset_id, "campaign_id": "c1", "effective_status": status,
         "creative": {}}
    d.update(kw)
    return d


def age_rows(*pairs, adset_id="as1"):
    return [{"adset_id": adset_id, "age": a, "spend": str(s), "impressions": "100"} for a, s in pairs]


def checks_named(recs, name):
    return [r for r in recs if r["check"] == name]


def live_targeting():
    return {"age_min": 21, "age_max": 65, "age_range": [21, 40],
            "targeting_automation": {"advantage_audience": 1}}


class AdvantageTest(unittest.TestCase):
    def test_live_example_alarm_with_76_percent(self):
        rows = age_rows(("25-34", 14), ("35-44", 10), ("45-54", 30), ("55-64", 30), ("65+", 16))
        b = bundle(adsets=[adset("as1", targeting=live_targeting())],
                   breakdowns={"age": rows, "country": None, "platform": None})
        recs = C.check_advantage(b)
        self.assertEqual(len(recs), 1)
        r = recs[0]
        self.assertEqual(r["severity"], "alarm")
        self.assertIn("76%", r["fact"])
        self.assertIn("76.00 USD из 100.00 USD", r["fact"])
        self.assertIn(L7, r["fact"])
        self.assertIn("advantage_audience=1", r["fact"])
        self.assertIn("age_range 21–40", r["fact"])
        self.assertIn("жёсткий age_max 65", r["fact"])

    def test_no_breakdown_says_no_data(self):
        b = bundle(adsets=[adset("as1", targeting=live_targeting())])
        r = C.check_advantage(b)[0]
        self.assertIn("расход по возрастам: нет данных", r["fact"])

    def test_soft_only_alarm_without_advantage(self):
        t = {"age_range": [21, 40]}
        recs = C.check_advantage(bundle(adsets=[adset("as1", targeting=t)]))
        self.assertEqual(len(recs), 1)
        self.assertEqual(recs[0]["severity"], "alarm")
        self.assertIn("advantage_audience не задан", recs[0]["fact"])
        self.assertIn("age_max не задан", recs[0]["fact"])

    def test_silent_when_no_advantage_and_hard_age_max(self):
        t = {"age_range": [21, 40], "age_max": 40}
        self.assertEqual(C.check_advantage(bundle(adsets=[adset("as1", targeting=t)])), [])

    def test_silent_when_advantage_zero_no_range(self):
        t = {"targeting_automation": {"advantage_audience": 0}}
        self.assertEqual(C.check_advantage(bundle(adsets=[adset("as1", targeting=t)])), [])

    def test_paused_adset_ignored(self):
        b = bundle(adsets=[adset("as1", status="PAUSED", targeting=live_targeting())])
        self.assertEqual(C.check_advantage(b), [])

    def test_none_and_empty_inputs(self):
        self.assertEqual(C.check_advantage(bundle(adsets=None)), [])
        self.assertEqual(C.check_advantage(bundle(adsets=[])), [])


class OutsideTest(unittest.TestCase):
    def test_age_outside_alarm(self):
        rows = age_rows(("25-34", 90), ("45-54", 10))
        b = bundle(adsets=[adset("as1")], breakdowns={"age": rows, "country": None, "platform": None})
        recs = C.check_outside(b, {"as1": {"age_min": 21, "age_max": 40}})
        self.assertEqual(len(recs), 1)
        self.assertEqual(recs[0]["check"], "outside_age")
        self.assertEqual(recs[0]["severity"], "alarm")
        self.assertIn("10%", recs[0]["fact"])

    def test_exactly_5_percent_silent(self):
        rows = age_rows(("25-34", 95), ("45-54", 5))
        b = bundle(adsets=[adset("as1")], breakdowns={"age": rows, "country": None, "platform": None})
        self.assertEqual(C.check_outside(b, {"as1": {"age_min": 21, "age_max": 40}}), [])

    def test_5_1_percent_alarm(self):
        rows = age_rows(("25-34", 94.9), ("45-54", 5.1))
        b = bundle(adsets=[adset("as1")], breakdowns={"age": rows, "country": None, "platform": None})
        recs = C.check_outside(b, {"as1": {"age_min": 21, "age_max": 40}})
        self.assertEqual([r["severity"] for r in recs], ["alarm"])

    def test_partial_bucket_not_violation(self):
        rows = age_rows(("25-34", 90), ("35-44", 10))
        b = bundle(adsets=[adset("as1")], breakdowns={"age": rows, "country": None, "platform": None})
        recs = C.check_outside(b, {"as1": {"age_min": 21, "age_max": 40}})
        self.assertFalse([r for r in recs if r["severity"] == "alarm"])
        self.assertEqual(len(recs), 1)
        self.assertEqual(recs[0]["severity"], "info")
        self.assertIn("частично: 35-44 — 10.00 USD, не считается", recs[0]["fact"])

    def test_partial_small_silent(self):
        rows = age_rows(("25-34", 96), ("35-44", 4))
        b = bundle(adsets=[adset("as1")], breakdowns={"age": rows, "country": None, "platform": None})
        self.assertEqual(C.check_outside(b, {"as1": {"age_min": 21, "age_max": 40}}), [])

    def test_etalon_missing_uses_settings_warn_with_note(self):
        t = {"age_range": [25, 30]}
        rows = age_rows(("25-34", 60), ("45-54", 40))
        b = bundle(adsets=[adset("as1", targeting=t)],
                   breakdowns={"age": rows, "country": None, "platform": None})
        recs = C.check_outside(b, {})
        alarms = [r for r in recs if r["check"] == "outside_age"]
        self.assertEqual(len(alarms), 1)
        self.assertEqual(alarms[0]["severity"], "warn")
        self.assertIn("эталон не задан, сравнение с настройкой группы", alarms[0]["fact"])
        self.assertIn("эталон не задан, сравнение с настройкой группы", alarms[0]["etalon"])

    def test_settings_default_age_18_65_silent_for_65plus(self):
        rows = age_rows(("13-17", 0), ("65+", 50), ("25-34", 50))
        b = bundle(adsets=[adset("as1", targeting={})],
                   breakdowns={"age": rows, "country": None, "platform": None})
        self.assertEqual(C.check_outside(b, {}), [])

    def test_unknown_bucket_neither_violation_nor_partial(self):
        rows = age_rows(("unknown", 50), ("25-34", 50))
        b = bundle(adsets=[adset("as1")], breakdowns={"age": rows, "country": None, "platform": None})
        self.assertEqual(C.check_outside(b, {"as1": {"age_min": 21, "age_max": 40}}), [])

    def test_65plus_outside_when_max_below_65(self):
        rows = age_rows(("25-34", 90), ("65+", 10))
        b = bundle(adsets=[adset("as1")], breakdowns={"age": rows, "country": None, "platform": None})
        recs = C.check_outside(b, {"as1": {"age_min": 21, "age_max": 40}})
        self.assertEqual(recs[0]["severity"], "alarm")

    def test_65plus_inside_when_range_reaches_65(self):
        rows = age_rows(("65+", 100))
        b = bundle(adsets=[adset("as1")], breakdowns={"age": rows, "country": None, "platform": None})
        self.assertEqual(C.check_outside(b, {"as1": {"age_min": 21, "age_max": 65}}), [])

    def test_geo_outside_alarm(self):
        rows = [{"adset_id": "as1", "country": "UA", "spend": "90"}, {"adset_id": "as1", "country": "PL", "spend": "10"}]
        b = bundle(adsets=[adset("as1")], breakdowns={"age": None, "country": rows, "platform": None})
        recs = C.check_outside(b, {"as1": {"countries": ["UA"]}})
        self.assertEqual(recs[0]["check"], "outside_geo")
        self.assertEqual(recs[0]["severity"], "alarm")
        self.assertIn("10%", recs[0]["fact"])

    def test_geo_unknown_not_counted_silent(self):
        rows = [{"adset_id": "as1", "country": "UA", "spend": "90"}, {"adset_id": "as1", "country": "unknown", "spend": "10"}]
        b = bundle(adsets=[adset("as1")], breakdowns={"age": None, "country": rows, "platform": None})
        self.assertEqual(C.check_outside(b, {"as1": {"countries": ["UA"]}}), [])

    def test_geo_settings_no_etalon_warn(self):
        t = {"geo_locations": {"countries": ["UA"]}}
        rows = [{"adset_id": "as1", "country": "PL", "spend": "10"}, {"adset_id": "as1", "country": "UA", "spend": "90"}]
        b = bundle(adsets=[adset("as1", targeting=t)], breakdowns={"age": None, "country": rows, "platform": None})
        recs = C.check_outside(b, {})
        self.assertEqual(recs[0]["severity"], "warn")
        self.assertIn("эталон не задан", recs[0]["etalon"])

    def test_geo_settings_country_groups_not_compared(self):
        t = {"geo_locations": {"countries": ["UA"], "country_groups": ["eu"]}}
        rows = [{"adset_id": "as1", "country": "PL", "spend": "100"}]
        b = bundle(adsets=[adset("as1", targeting=t)], breakdowns={"age": None, "country": rows, "platform": None})
        self.assertEqual(C.check_outside(b, {}), [])

    def test_platform_instagram_feed_vs_stream_not_violation(self):
        rows = [{"adset_id": "as1", "publisher_platform": "instagram", "platform_position": "feed", "spend": "100"}]
        b = bundle(adsets=[adset("as1")], breakdowns={"age": None, "country": None, "platform": rows})
        et = {"as1": {"platforms": {"instagram": ["stream", "story", "reels"], "facebook": []}}}
        self.assertEqual(C.check_outside(b, et), [])

    def test_platform_position_outside_alarm(self):
        rows = [
            {"adset_id": "as1", "publisher_platform": "instagram", "platform_position": "instagram_explore", "spend": "10"},
            {"adset_id": "as1", "publisher_platform": "instagram", "platform_position": "feed", "spend": "90"},
        ]
        b = bundle(adsets=[adset("as1")], breakdowns={"age": None, "country": None, "platform": rows})
        et = {"as1": {"platforms": {"instagram": ["stream"]}}}
        recs = C.check_outside(b, et)
        self.assertEqual(recs[0]["check"], "outside_platform")
        self.assertEqual(recs[0]["severity"], "alarm")

    def test_platform_not_in_etalon_alarm(self):
        rows = [{"adset_id": "as1", "publisher_platform": "messenger", "platform_position": "messenger_stories", "spend": "10"},
                {"adset_id": "as1", "publisher_platform": "facebook", "platform_position": "feed", "spend": "90"}]
        b = bundle(adsets=[adset("as1")], breakdowns={"age": None, "country": None, "platform": rows})
        recs = C.check_outside(b, {"as1": {"platforms": {"facebook": []}}})
        self.assertEqual(recs[0]["severity"], "alarm")

    def test_platform_unrecognized_not_violation(self):
        rows = [{"adset_id": "as1", "publisher_platform": "instagram", "platform_position": "xyz", "spend": "100"}]
        b = bundle(adsets=[adset("as1")], breakdowns={"age": None, "country": None, "platform": rows})
        self.assertEqual(C.check_outside(b, {"as1": {"platforms": {"instagram": ["stream"]}}}), [])

    def test_platform_settings_warn(self):
        t = {"publisher_platforms": ["facebook"], "facebook_positions": ["feed"]}
        rows = [{"adset_id": "as1", "publisher_platform": "facebook", "platform_position": "search", "spend": "10"},
                {"adset_id": "as1", "publisher_platform": "facebook", "platform_position": "feed", "spend": "90"}]
        b = bundle(adsets=[adset("as1", targeting=t)], breakdowns={"age": None, "country": None, "platform": rows})
        recs = C.check_outside(b, {})
        self.assertEqual(recs[0]["severity"], "warn")

    def test_breakdown_none_silent_and_empty_rows(self):
        b = bundle(adsets=[adset("as1")])
        self.assertEqual(C.check_outside(b, {"as1": {"age_min": 21, "age_max": 40}}), [])
        b = bundle(adsets=[adset("as1")], breakdowns={"age": [], "country": [], "platform": []})
        self.assertEqual(C.check_outside(b, {"as1": {"age_min": 21, "age_max": 40}}), [])

    def test_zero_total_silent(self):
        rows = age_rows(("45-54", 0), ("25-34", 0))
        b = bundle(adsets=[adset("as1")], breakdowns={"age": rows, "country": None, "platform": None})
        self.assertEqual(C.check_outside(b, {"as1": {"age_min": 21, "age_max": 40}}), [])


class EnhancementsTest(unittest.TestCase):
    def test_opt_in_creative_features_alarm(self):
        cr = {"degrees_of_freedom_spec": {"creative_features_spec": {
            "standard_enhancements": {"enroll_status": "OPT_IN"},
            "text_optimizations": {"enroll_status": "OPT_OUT"}}}, "contextual_multi_ads": {"enroll_status": "OPT_OUT"}}
        recs = C.check_enhancements(bundle(ads=[ad("a1", creative=cr)]))
        self.assertEqual(len(recs), 1)
        self.assertEqual(recs[0]["severity"], "alarm")
        self.assertIn("standard_enhancements", recs[0]["fact"])
        self.assertNotIn("text_optimizations", recs[0]["fact"])

    def test_opt_in_multi_ads_alarm(self):
        cr = {"contextual_multi_ads": {"enroll_status": "OPT_IN"}, "degrees_of_freedom_spec": {"creative_features_spec": {}}}
        recs = C.check_enhancements(bundle(ads=[ad("a1", creative=cr)]))
        self.assertEqual([r["severity"] for r in recs], ["alarm"])

    def test_opt_out_silent(self):
        cr = {"contextual_multi_ads": {"enroll_status": "OPT_OUT"},
              "degrees_of_freedom_spec": {"creative_features_spec": {"x": {"enroll_status": "OPT_OUT"}}}}
        self.assertEqual(C.check_enhancements(bundle(ads=[ad("a1", creative=cr)])), [])

    def test_missing_fields_unknown_single_info(self):
        recs = C.check_enhancements(bundle(ads=[ad("a1"), ad("a2")]))
        self.assertEqual(len(recs), 1)
        self.assertEqual(recs[0]["severity"], "info")
        self.assertEqual(recs[0]["object_type"], "account")
        self.assertIn("автоулучшения у 2 объявлений, multi-advertiser ads у 2 объявлений", recs[0]["fact"])

    def test_ads_none_silent(self):
        self.assertEqual(C.check_enhancements(bundle(ads=None)), [])


class StatusAndUnknownPlatformTest(unittest.TestCase):
    def test_with_issues_adset_is_checked(self):
        rows = age_rows(("55-64", 100))
        b = bundle(adsets=[adset("as1", status="WITH_ISSUES", targeting={})],
                   breakdowns={"age": rows, "country": None, "platform": None})
        recs = C.check_outside(b, {"as1": {"age_min": 21, "age_max": 40}})
        self.assertEqual(len(recs), 1)
        self.assertEqual(recs[0]["check"], "outside_age")

    def test_platform_unknown_or_empty_not_violation(self):
        rows = [
            {"adset_id": "as1", "publisher_platform": "unknown", "platform_position": "x", "spend": "100"},
            {"adset_id": "as1", "publisher_platform": "", "platform_position": "", "spend": "100"},
        ]
        b = bundle(adsets=[adset("as1")], breakdowns={"age": None, "country": None, "platform": rows})
        self.assertEqual(C.check_outside(b, {"as1": {"platforms": {"instagram": ["stream"]}}}), [])


class PlacementsTest(unittest.TestCase):
    def test_no_publisher_platforms_info_without_etalon(self):
        recs = C.check_placements(bundle(adsets=[adset("as1", targeting={})]), {})
        self.assertEqual(recs[0]["check"], "placements")
        self.assertEqual(recs[0]["severity"], "info")
        self.assertIn("площадки не заданы явно (автоплейсмент)", recs[0]["fact"])

    def test_autoplacement_without_etalon_info(self):
        recs = C.check_placements(bundle(adsets=[adset("as1", targeting={})]), {"as1": {"age_min": 21}})
        self.assertEqual(recs[0]["severity"], "info")

    def test_autoplacement_with_etalon_platforms_warn(self):
        recs = C.check_placements(bundle(adsets=[adset("as1", targeting={})]),
                                  {"as1": {"platforms": {"instagram": ["stream"]}}})
        self.assertEqual(recs[0]["severity"], "warn")

    def test_publisher_platforms_set_no_warn(self):
        t = {"publisher_platforms": ["facebook"]}
        self.assertEqual(C.check_placements(bundle(adsets=[adset("as1", targeting=t)]), {}), [])

    def test_audience_network_spend_alarm(self):
        rows = [{"adset_id": "as1", "publisher_platform": "audience_network", "spend": "3.50"}]
        b = bundle(adsets=[adset("as1", targeting={"publisher_platforms": ["facebook"]})],
                   breakdowns={"age": None, "country": None, "platform": rows})
        recs = [r for r in C.check_placements(b, {}) if r["check"] == "audience_network"]
        self.assertEqual(recs[0]["severity"], "alarm")
        self.assertIn("3.50 USD", recs[0]["fact"])

    def test_audience_network_wanted_info(self):
        rows = [{"adset_id": "as1", "publisher_platform": "audience_network", "spend": "3.50"}]
        b = bundle(adsets=[adset("as1", targeting={"publisher_platforms": ["audience_network"]})],
                   breakdowns={"age": None, "country": None, "platform": rows})
        recs = [r for r in C.check_placements(b, {}) if r["check"] == "audience_network"]
        self.assertEqual(recs[0]["severity"], "info")

    def test_audience_network_in_etalon_info(self):
        rows = [{"adset_id": "as1", "publisher_platform": "audience_network", "spend": "3.50"}]
        b = bundle(adsets=[adset("as1", targeting={"publisher_platforms": ["facebook"]})],
                   breakdowns={"age": None, "country": None, "platform": rows})
        recs = [r for r in C.check_placements(b, {"as1": {"platforms": {"audience_network": []}}})
                if r["check"] == "audience_network"]
        self.assertEqual(recs[0]["severity"], "info")

    def test_audience_network_zero_silent(self):
        rows = [{"adset_id": "as1", "publisher_platform": "audience_network", "spend": "0"}]
        b = bundle(adsets=[adset("as1", targeting={"publisher_platforms": ["facebook"]})],
                   breakdowns={"age": None, "country": None, "platform": rows})
        self.assertEqual([r for r in C.check_placements(b, {}) if r["check"] == "audience_network"], [])


class PixelTest(unittest.TestCase):
    def lead_adset(self, **kw):
        po = {"pixel_id": "p1", "custom_event_type": "LEAD"}
        return adset("as1", optimization_goal="OFFSITE_CONVERSIONS", promoted_object=po, **kw)

    def test_only_pageview_alarm(self):
        b = bundle(adsets=[self.lead_adset()], pixel_events={"p1": {"PageView": 5}}, ads=[ad("ad1")])
        recs = C.check_pixel(b)
        self.assertEqual(len(recs), 1)
        self.assertEqual(recs[0]["severity"], "alarm")
        self.assertIn("поймал 0 Lead", recs[0]["fact"])
        self.assertIn("PageView 5", recs[0]["fact"])
        self.assertIn(L7, recs[0]["fact"])

    def test_no_events_at_all_alarm(self):
        b = bundle(adsets=[self.lead_adset()], pixel_events={"p1": {}}, ads=[ad("ad1")])
        recs = C.check_pixel(b)
        self.assertEqual(recs[0]["severity"], "alarm")
        self.assertIn("событий нет", recs[0]["fact"])

    def test_lead_present_silent(self):
        b = bundle(adsets=[self.lead_adset()], pixel_events={"p1": {"Lead": 3}})
        self.assertEqual(C.check_pixel(b), [])

    def test_custom_conversion_info(self):
        po = {"pixel_id": "p1", "custom_event_type": "LEAD", "custom_conversion_id": "99"}
        b = bundle(adsets=[adset("as1", optimization_goal="VALUE", promoted_object=po)], pixel_events={"p1": {}})
        recs = C.check_pixel(b)
        self.assertEqual(recs[0]["severity"], "info")
        self.assertIn("не сопоставлено, не проверено", recs[0]["fact"])

    def test_unknown_type_info(self):
        po = {"pixel_id": "p1", "custom_event_type": "OTHER"}
        b = bundle(adsets=[adset("as1", optimization_goal="VALUE", promoted_object=po)], pixel_events={"p1": {}})
        self.assertEqual(C.check_pixel(b)[0]["severity"], "info")

    def test_no_pixel_data_info(self):
        b = bundle(adsets=[self.lead_adset()], pixel_events={})
        recs = C.check_pixel(b)
        self.assertEqual(recs[0]["severity"], "info")
        self.assertIn("нет данных по пикселю", recs[0]["fact"])

    def test_pixel_events_none_silent(self):
        b = bundle(adsets=[self.lead_adset()], pixel_events=None)
        self.assertEqual(C.check_pixel(b), [])

    def test_other_goal_silent(self):
        b = bundle(adsets=[adset("as1", optimization_goal="LINK_CLICKS", promoted_object={"pixel_id": "p1"})],
                   pixel_events={"p1": {}})
        self.assertEqual(C.check_pixel(b), [])


def insights_campaign(last=None, prev=None, yday=None):
    return {"last7": {"campaign": last}, "prev7": {"campaign": prev}, "yesterday": {"campaign": yday}}


def crow(cid, spend=None, impressions=None, frequency=None):
    r = {"campaign_id": cid}
    if spend is not None:
        r["spend"] = str(spend)
    if impressions is not None:
        r["impressions"] = str(impressions)
    if frequency is not None:
        r["frequency"] = str(frequency)
    return r


PREV_DAYS = ["2026-12-07", "2026-12-08", "2026-12-09", "2026-12-10", "2026-12-11", "2026-12-12", "2026-12-13"]
LAST_DAYS = ["2026-12-14", "2026-12-15", "2026-12-16", "2026-12-17", "2026-12-18", "2026-12-19", "2026-12-20"]


def drow(day, spend, impressions=100, cid="c1"):
    return {"campaign_id": cid, "date_start": day, "spend": str(spend), "impressions": str(impressions)}


def days_rows(dates, spend, impressions=100, cid="c1"):
    return [drow(d, spend, impressions, cid) for d in dates]


class SpendChangeTest(unittest.TestCase):
    def run_campaign(self, rows):
        b = bundle(campaigns=[campaign("c1")], daily={"campaign": rows})
        return [r for r in C.check_spend_change(b) if r["object_type"] == "campaign"]

    def test_plus_50_silent(self):
        rows = days_rows(PREV_DAYS[:4], 100) + days_rows(LAST_DAYS[:4], 150)
        self.assertEqual(self.run_campaign(rows), [])

    def test_minus_50_silent(self):
        rows = days_rows(PREV_DAYS[:4], 100) + days_rows(LAST_DAYS[:4], 50)
        self.assertEqual(self.run_campaign(rows), [])

    def test_plus_51_alarm(self):
        rows = days_rows(PREV_DAYS[:4], 100) + days_rows(LAST_DAYS[:4], 151)
        recs = self.run_campaign(rows)
        self.assertEqual(recs[0]["severity"], "alarm")
        self.assertIn("средний расход за день с показами: 151.00 USD за " + L7 + " (дней: 4)", recs[0]["fact"])
        self.assertIn("было 100.00 USD за " + P7 + " (дней: 4)", recs[0]["fact"])
        self.assertIn("+51%", recs[0]["fact"])

    def test_minus_51_alarm(self):
        rows = days_rows(PREV_DAYS[:4], 100) + days_rows(LAST_DAYS[:4], 49)
        self.assertEqual(self.run_campaign(rows)[0]["severity"], "alarm")

    def test_average_counts_only_days_with_impressions(self):
        prev = days_rows(PREV_DAYS[:4], 100) + days_rows(PREV_DAYS[4:], 900, impressions=0)
        last = days_rows(LAST_DAYS[:4], 150) + days_rows(LAST_DAYS[4:], 0, impressions=0)
        self.assertEqual(self.run_campaign(prev + last), [])

    def test_new_campaign_info_not_alarm(self):
        rows = days_rows(PREV_DAYS[:3], 100) + days_rows(LAST_DAYS[:4], 500)
        recs = self.run_campaign(rows)
        self.assertEqual(len(recs), 1)
        self.assertEqual(recs[0]["severity"], "info")
        self.assertIn("новая кампания: дней с показами за " + P7 + " — 3, сравнивать рано", recs[0]["fact"])

    def test_prev_four_days_last_none_warn(self):
        rows = days_rows(PREV_DAYS[:4], 40)
        recs = self.run_campaign(rows)
        self.assertEqual(recs[0]["severity"], "warn")
        self.assertIn("был расход 40.00 USD в день, за " + L7 + " показов нет", recs[0]["fact"])

    def test_prev_short_last_none_silent(self):
        self.assertEqual(self.run_campaign(days_rows(PREV_DAYS[:3], 40)), [])

    def test_prev_avg_zero_silent(self):
        rows = days_rows(PREV_DAYS[:4], 0) + days_rows(LAST_DAYS[:4], 150)
        self.assertEqual(self.run_campaign(rows), [])

    def test_level_none_silent(self):
        b = bundle(campaigns=[campaign("c1")], daily={"campaign": None})
        self.assertEqual(C.check_spend_change(b), [])

    def test_paused_campaign_ignored(self):
        b = bundle(campaigns=[campaign("c1", status="PAUSED")],
                   daily={"campaign": days_rows(PREV_DAYS[:4], 40)})
        self.assertEqual([r for r in C.check_spend_change(b) if r["object_type"] == "campaign"], [])

    def test_account_level_alarm(self):
        rows = [{"date_start": d, "spend": "100", "impressions": "10"} for d in PREV_DAYS[:4]]
        rows += [{"date_start": d, "spend": "200", "impressions": "10"} for d in LAST_DAYS[:4]]
        recs = C.check_spend_change(bundle(daily={"account": rows}))
        self.assertEqual(recs[0]["object_type"], "account")
        self.assertEqual(recs[0]["object_id"], "")
        self.assertEqual(recs[0]["severity"], "alarm")

    def test_account_short_history_info(self):
        rows = [{"date_start": d, "spend": "100", "impressions": "10"} for d in PREV_DAYS[:2]]
        rows += [{"date_start": d, "spend": "200", "impressions": "10"} for d in LAST_DAYS[:4]]
        recs = C.check_spend_change(bundle(daily={"account": rows}))
        self.assertEqual(recs[0]["severity"], "info")
        self.assertIn("мало дней для сравнения", recs[0]["fact"])


EDIT_TZ = "Europe/Kyiv"
EDIT_AT = "2026-12-18T14:03:11+0200"


def age_day(day, age, spend, adset_id="as1"):
    return {"adset_id": adset_id, "date_start": day, "age": age, "spend": str(spend), "impressions": "1"}


class AgeEditTest(unittest.TestCase):
    """Правка группы внутри last7: расход вне возраста по дням после правки."""
    ETALON = {"as1": {"age_min": 21, "age_max": 40}}

    def run_age(self, updated, daily, whole=None):
        whole = whole if whole is not None else age_rows(("25-34", 90), ("45-54", 10))
        b = bundle(adsets=[adset("as1", updated_time=updated)], tz_effective=EDIT_TZ,
                   breakdowns={"age": whole, "country": None, "platform": None, "age_daily": daily})
        return [r for r in C.check_outside(b, self.ETALON) if r["check"] == "outside_age"]

    def test_edit_inside_clean_after_is_info(self):
        daily = [age_day("2026-12-14", "45-54", 10), age_day("2026-12-18", "45-54", 10),
                 age_day("2026-12-19", "25-34", 50), age_day("2026-12-20", "25-34", 50)]
        recs = self.run_age(EDIT_AT, daily)
        self.assertEqual([r["severity"] for r in recs], ["info"])
        self.assertIn("настройку меняли 18.12.2026, после неё (19.12.2026–20.12.2026) расход вне 21–40: 0%", recs[0]["fact"])
        self.assertIn("за весь период 10%", recs[0]["fact"])

    def test_edit_inside_violation_after_is_alarm(self):
        daily = [age_day("2026-12-19", "45-54", 50), age_day("2026-12-20", "25-34", 50)]
        recs = self.run_age(EDIT_AT, daily)
        self.assertEqual(recs[0]["severity"], "alarm")
        self.assertIn("настройку меняли 18.12.2026, после неё (19.12.2026–20.12.2026) расход вне 21–40: 50% "
                      "(50.00 USD из 100.00 USD)", recs[0]["fact"])

    def test_edit_yesterday_is_warn_check_tomorrow(self):
        recs = self.run_age("2026-12-20T10:00:00+0200", [])
        self.assertEqual(recs[0]["severity"], "warn")
        self.assertIn("настройку меняли 20.12.2026, полных дней после неё ещё нет — проверить завтра", recs[0]["fact"])
        self.assertIn("за весь период " + L7 + " вне 21–40: 10%", recs[0]["fact"])

    def test_edit_before_period_as_before(self):
        daily = [age_day("2026-12-19", "45-54", 50)]
        recs = self.run_age("2026-12-10T10:00:00+0200", daily)
        self.assertEqual(recs[0]["severity"], "alarm")
        self.assertNotIn("настройку меняли", recs[0]["fact"])

    def test_no_age_daily_is_warn_with_note(self):
        recs = self.run_age(EDIT_AT, None)
        self.assertEqual(recs[0]["severity"], "warn")
        self.assertIn("настройку меняли 18.12.2026, разбивки по дням нет — проверить завтра", recs[0]["fact"])

    def test_after_edit_no_spend_is_info(self):
        daily = [age_day("2026-12-19", "45-54", 0), age_day("2026-12-20", "25-34", 0)]
        recs = self.run_age(EDIT_AT, daily)
        self.assertEqual(recs[0]["severity"], "info")
        self.assertIn("настройку меняли 18.12.2026, после неё расхода нет", recs[0]["fact"])

    def test_whole_period_within_limit_unchanged(self):
        whole = age_rows(("25-34", 96), ("45-54", 4))
        self.assertEqual(self.run_age(EDIT_AT, [age_day("2026-12-19", "45-54", 50)], whole=whole), [])

    def test_no_updated_time_as_before(self):
        b = bundle(adsets=[adset("as1")], tz_effective=EDIT_TZ,
                   breakdowns={"age": age_rows(("25-34", 90), ("45-54", 10)), "country": None,
                               "platform": None, "age_daily": None})
        recs = C.check_outside(b, self.ETALON)
        self.assertEqual([r["severity"] for r in recs], ["alarm"])

    def test_age_note_warn_edit_no_breakdown(self):
        t = {"age_range": [25, 30]}
        b = bundle(adsets=[adset("as1", targeting=t, updated_time=EDIT_AT)], tz_effective=EDIT_TZ,
                   breakdowns={"age": age_rows(("25-34", 60), ("45-54", 40)), "country": None,
                               "platform": None, "age_daily": None})
        recs = C.check_outside(b, {})
        self.assertEqual(recs[0]["severity"], "warn")
        self.assertIn("эталон не задан, сравнение с настройкой группы", recs[0]["fact"])
        self.assertIn("разбивки по дням нет", recs[0]["fact"])

    def test_advantage_note_when_edit_inside(self):
        b = bundle(adsets=[adset("as1", targeting=live_targeting(), updated_time=EDIT_AT)],
                   tz_effective=EDIT_TZ,
                   breakdowns={"age": age_rows(("45-54", 100)), "country": None, "platform": None})
        r = C.check_advantage(b)[0]
        self.assertEqual(r["severity"], "alarm")
        self.assertTrue(r["fact"].endswith("; настройку меняли 18.12.2026, цифра за весь период"))

    def test_advantage_no_note_when_edit_before(self):
        b = bundle(adsets=[adset("as1", targeting=live_targeting(), updated_time="2026-12-10T10:00:00+0200")],
                   tz_effective=EDIT_TZ,
                   breakdowns={"age": age_rows(("45-54", 100)), "country": None, "platform": None})
        r = C.check_advantage(b)[0]
        self.assertNotIn("настройку меняли", r["fact"])


class NoImpressionsTest(unittest.TestCase):
    def test_no_yesterday_no_last7_alarm(self):
        b = bundle(campaigns=[campaign("c1")], insights=insights_campaign(last=[], yday=[]))
        recs = C.check_no_impressions(b)
        self.assertEqual(recs[0]["severity"], "alarm")
        self.assertIn("показов за 20.12.2026–20.12.2026 нет", recs[0]["fact"])

    def test_yesterday_zero_but_last7_has_warn(self):
        b = bundle(campaigns=[campaign("c1")],
                   insights=insights_campaign(last=[crow("c1", impressions=500)], yday=[crow("c1", impressions=0)]))
        recs = C.check_no_impressions(b)
        self.assertEqual(recs[0]["severity"], "warn")

    def test_yesterday_impressions_silent(self):
        b = bundle(campaigns=[campaign("c1")],
                   insights=insights_campaign(last=[], yday=[crow("c1", impressions=7)]))
        self.assertEqual(C.check_no_impressions(b), [])

    def test_yesterday_none_silent(self):
        b = bundle(campaigns=[campaign("c1")], insights=insights_campaign(last=[], yday=None))
        self.assertEqual(C.check_no_impressions(b), [])

    def test_last7_none_warn_not_zero(self):
        b = bundle(campaigns=[campaign("c1")], insights=insights_campaign(last=None, yday=[]))
        recs = C.check_no_impressions(b)
        self.assertEqual(recs[0]["severity"], "warn")
        self.assertNotIn("показов за 14.12", recs[0]["fact"])


class EmptyAdsetsTest(unittest.TestCase):
    def test_adset_without_ads_warn(self):
        b = bundle(adsets=[adset("as1")], ads=[])
        recs = C.check_empty_adsets(b)
        self.assertEqual(recs[0]["check"], "adset_no_ads")
        self.assertEqual(recs[0]["severity"], "warn")

    def test_adset_with_ad_silent(self):
        b = bundle(adsets=[adset("as1")], ads=[ad("a1", adset_id="as1")])
        self.assertEqual(C.check_empty_adsets(b), [])

    def test_ads_none_silent(self):
        self.assertEqual(C.check_empty_adsets(bundle(adsets=[adset("as1")], ads=None)), [])


class DisapprovedTest(unittest.TestCase):
    def test_disapproved_in_active_adset_alarm(self):
        b = bundle(adsets=[adset("as1")], bad_ads=[ad("a9", status="DISAPPROVED")])
        b["bad_ads"][0]["adset_id"] = "as1"
        recs = C.check_disapproved(b)
        self.assertEqual(recs[0]["check"], "disapproved")
        self.assertEqual(recs[0]["severity"], "alarm")

    def test_adset_not_in_list_silent(self):
        b = bundle(adsets=[adset("as1")], bad_ads=[ad("a9", adset_id="zzz", status="DISAPPROVED")])
        self.assertEqual(C.check_disapproved(b), [])

    def test_adsets_none_all_count(self):
        b = bundle(adsets=None, bad_ads=[ad("a9", adset_id="zzz", status="DISAPPROVED")])
        self.assertEqual(len(C.check_disapproved(b)), 1)

    def test_with_issues_not_disapproved(self):
        b = bundle(adsets=[adset("as1")], bad_ads=[ad("a9", adset_id="as1", status="WITH_ISSUES")])
        self.assertEqual(C.check_disapproved(b), [])

    def test_bad_ads_none_silent(self):
        self.assertEqual(C.check_disapproved(bundle(bad_ads=None)), [])


class IssuesTest(unittest.TestCase):
    def test_campaign_with_issues_warn(self):
        iss = [{"error_summary": "Нет оплаты", "error_message": "Пополните баланс"}]
        b = bundle(campaigns=[campaign("c1", status="WITH_ISSUES", issues_info=iss)])
        recs = C.check_issues(b)
        self.assertEqual(recs[0]["check"], "issues")
        self.assertEqual(recs[0]["severity"], "warn")
        self.assertIn("Нет оплаты", recs[0]["fact"])
        self.assertIn("Пополните баланс", recs[0]["fact"])

    def test_empty_issues_silent(self):
        b = bundle(adsets=[adset("as1", issues_info=[])])
        self.assertEqual(C.check_issues(b), [])

    def test_bad_ad_in_active_adset_included(self):
        b = bundle(adsets=[adset("as1")],
                   bad_ads=[ad("a9", adset_id="as1", status="WITH_ISSUES",
                               issues_info=[{"error_message": "плохо"}])])
        recs = C.check_issues(b)
        self.assertEqual(len(recs), 1)
        self.assertEqual(recs[0]["object_type"], "ad")

    def test_bad_ad_in_inactive_adset_excluded(self):
        b = bundle(adsets=[adset("as1", status="PAUSED")],
                   bad_ads=[ad("a9", adset_id="as1", status="WITH_ISSUES", issues_info=[{"error_message": "x"}])])
        self.assertEqual(C.check_issues(b), [])

    def test_paused_campaign_silent(self):
        b = bundle(campaigns=[campaign("c1", status="PAUSED", issues_info=[{"error_message": "x"}])])
        self.assertEqual(C.check_issues(b), [])


class FrequencyTest(unittest.TestCase):
    def test_exactly_3_silent(self):
        b = bundle(campaigns=[campaign("c1")], insights={"last7": {"campaign": [crow("c1", frequency=3)]}})
        self.assertEqual(C.check_frequency(b), [])

    def test_3_01_warn(self):
        b = bundle(campaigns=[campaign("c1")], insights={"last7": {"campaign": [crow("c1", frequency=3.01)]}})
        recs = C.check_frequency(b)
        self.assertEqual(recs[0]["severity"], "warn")
        self.assertIn("3.01", recs[0]["fact"])

    def test_adset_level_warn(self):
        rows = [{"adset_id": "as1", "frequency": "4.2"}]
        b = bundle(adsets=[adset("as1")], insights={"last7": {"adset": rows}})
        recs = C.check_frequency(b)
        self.assertEqual(recs[0]["object_type"], "adset")

    def test_level_none_silent(self):
        b = bundle(campaigns=[campaign("c1")], insights={"last7": {"campaign": None}})
        self.assertEqual(C.check_frequency(b), [])


class NormalizeDiffTest(unittest.TestCase):
    def make(self, ages=(21, 40), img="https://x/a.png", pubs=("facebook", "instagram"), daily="1000"):
        t = {"age_range": list(ages), "publisher_platforms": list(pubs),
             "geo_locations": {"countries": ["UA", "PL"]}}
        a = adset("as1", name="A", daily_budget=daily, targeting=t)
        c = campaign("c1", objective="LEADS", picture=img)
        d = ad("a1", creative={"image_url": img, "body": "x"})
        return bundle(campaigns=[c], adsets=[a], ads=[d])

    def test_reordered_lists_and_urls_not_changes(self):
        s1 = C.normalize_settings(self.make(pubs=("facebook", "instagram"), img="https://a"))
        s2 = C.normalize_settings(self.make(pubs=("instagram", "facebook"), img="https://b"))
        self.assertEqual(json.dumps(s1, sort_keys=True), json.dumps(s2, sort_keys=True))
        self.assertEqual(C.diff_snapshots(s1, s2, {"campaign", "adset", "ad"}, "USD"), [])

    def test_url_keys_removed(self):
        s = C.normalize_settings(self.make())
        self.assertNotIn("picture", s["campaign:c1"])
        self.assertNotIn("image_url", s["ad:a1"]["creative"])

    def test_age_max_change_fact(self):
        old = C.normalize_settings(bundle(adsets=[adset("as1", targeting={"age_max": 40})]))
        new = C.normalize_settings(bundle(adsets=[adset("as1", targeting={"age_max": 65})]))
        recs = C.diff_snapshots(old, new, {"adset"}, "USD")
        self.assertEqual(len(recs), 1)
        self.assertEqual(recs[0]["check"], "settings_changed")
        self.assertEqual(recs[0]["severity"], "warn")
        self.assertEqual(recs[0]["fact"], "targeting.age_max: было 40, стало 65")

    def test_missing_field_not_set(self):
        old = C.normalize_settings(bundle(adsets=[adset("as1", targeting={})]))
        new = C.normalize_settings(bundle(adsets=[adset("as1", targeting={"age_max": 65})]))
        recs = C.diff_snapshots(old, new, {"adset"}, "USD")
        self.assertIn("targeting.age_max: было не задано, стало 65", recs[0]["fact"])

    def test_budget_in_currency(self):
        old = C.normalize_settings(self.make(daily="1000"))
        new = C.normalize_settings(self.make(daily="1500"))
        recs = C.diff_snapshots(old, new, {"adset"}, "USD")
        self.assertEqual(recs[0]["fact"], "daily_budget: было 10.00 USD, стало 15.00 USD")

    def test_new_and_gone_objects(self):
        old = C.normalize_settings(bundle(adsets=[adset("as1")]))
        new = C.normalize_settings(bundle(adsets=[adset("as2")]))
        recs = C.diff_snapshots(old, new, {"adset"}, "USD")
        by_id = {r["object_id"]: r for r in recs}
        self.assertEqual(by_id["as1"]["severity"], "warn")
        self.assertEqual(by_id["as1"]["fact"], "больше не среди активных")
        self.assertEqual(by_id["as2"]["severity"], "info")
        self.assertEqual(by_id["as2"]["fact"], "новый среди активных")

    def test_types_not_ok_skipped(self):
        old = C.normalize_settings(bundle(adsets=[adset("as1")]))
        new = C.normalize_settings(bundle(adsets=[adset("as1", targeting={"age_max": 65})]))
        self.assertEqual(C.diff_snapshots(old, new, {"campaign"}, "USD"), [])

    def test_none_lists_no_objects(self):
        self.assertEqual(C.normalize_settings(bundle(campaigns=None, adsets=None, ads=None)), {})

    def test_paused_not_in_snapshot(self):
        self.assertEqual(C.normalize_settings(bundle(adsets=[adset("as1", status="PAUSED")])), {})


class RunAllTest(unittest.TestCase):
    def test_none_and_empty_inputs_do_not_fail_or_zero(self):
        b = bundle(campaigns=None, adsets=None, ads=None, bad_ads=None, insights=None,
                   breakdowns=None, pixel_events=None)
        self.assertEqual(C.run_all(b, None), [])
        self.assertEqual(C.run_all({}, {}), [])
        b = bundle(campaigns=[], adsets=[], ads=[], bad_ads=[], insights={}, breakdowns={}, pixel_events={})
        self.assertEqual(C.run_all(b, {}), [])

    def test_none_lists_no_zero_info(self):
        b = bundle(ads=None, insights={"last7": {"campaign": None}, "prev7": {"campaign": None}})
        self.assertEqual(C.run_all(b, {}), [])

    def test_sorted_alarm_warn_info(self):
        rows = age_rows(("25-34", 90), ("45-54", 10))
        b = bundle(
            adsets=[adset("as1", targeting={"age_range": [21, 40], "age_max": 65,
                                             "targeting_automation": {"advantage_audience": 1}})],
            campaigns=[campaign("c1", status="WITH_ISSUES", issues_info=[{"error_message": "x"}])],
            ads=[ad("a1", creative={})],
            breakdowns={"age": rows, "country": None, "platform": None},
        )
        recs = C.run_all(b, {"as1": {"age_min": 21, "age_max": 40}})
        sevs = [r["severity"] for r in recs]
        self.assertEqual(sevs, sorted(sevs, key=lambda s: C.RANK[s]))
        self.assertEqual(sevs[0], "alarm")
        self.assertIn("warn", sevs)
        self.assertIn("info", sevs)



class EnhancementsOneSignalTest(unittest.TestCase):
    def test_three_ads_one_record_items_three(self):
        off = {"enroll_status": "OPT_OUT"}
        cr1 = {"degrees_of_freedom_spec": {"creative_features_spec": {
            "image_touchups": {"enroll_status": "OPT_IN"}}}, "contextual_multi_ads": off}
        cr2 = {"degrees_of_freedom_spec": {"creative_features_spec": {
            "text_optimizations": {"enroll_status": "OPT_IN"}}},
            "contextual_multi_ads": {"enroll_status": "OPT_IN"}}
        cr3 = {"degrees_of_freedom_spec": {"creative_features_spec": {
            "image_touchups": {"enroll_status": "OPT_IN"}}}, "contextual_multi_ads": off}
        recs = C.check_enhancements(bundle(ads=[ad("a1", creative=cr1), ad("a2", creative=cr2),
                                                ad("a3", creative=cr3)]))
        self.assertEqual(len(recs), 1)
        self.assertEqual(recs[0]["severity"], "alarm")
        self.assertEqual(recs[0]["object_type"], "account")
        self.assertEqual(recs[0]["object_id"], "")
        self.assertEqual(len(recs[0]["items"]), 3)
        self.assertEqual(recs[0]["items"][1]["features"], ["text_optimizations", "contextual_multi_ads"])
        self.assertEqual(recs[0]["fact"], "включены у 3 объявлений: image_touchups — 2, "
                                          "text_optimizations — 1, multi-advertiser ads — 1")

    def test_unknown_info_kept_next_to_alarm(self):
        cr = {"contextual_multi_ads": {"enroll_status": "OPT_IN"}, "degrees_of_freedom_spec": {"creative_features_spec": {}}}
        recs = C.check_enhancements(bundle(ads=[ad("a1", creative=cr), ad("a2")]))
        self.assertEqual(sorted(r["severity"] for r in recs), ["alarm", "info"])
        alarm = [r for r in recs if r["severity"] == "alarm"][0]
        self.assertEqual(len(alarm["items"]), 1)


class PlacementsShareTest(unittest.TestCase):
    def _an(self, an_spend, ig_spend, targeting=None):
        rows = [{"adset_id": "as1", "publisher_platform": "audience_network", "spend": str(an_spend)},
                {"adset_id": "as1", "publisher_platform": "instagram", "spend": str(ig_spend)}]
        t = targeting if targeting is not None else {"publisher_platforms": ["instagram"]}
        b = bundle(adsets=[adset("as1", targeting=t)],
                   breakdowns={"age": None, "country": None, "platform": rows})
        return [r for r in C.check_placements(b, {}) if r["check"] == "audience_network"]

    def test_0_9_percent_is_info_with_share(self):
        recs = self._an(0.9, 99.1)
        self.assertEqual(recs[0]["severity"], "info")
        self.assertIn("доля 0.9% расхода группы", recs[0]["fact"])

    def test_exactly_1_percent_is_alarm(self):
        recs = self._an(1.0, 99.0)
        self.assertEqual(recs[0]["severity"], "alarm")
        self.assertIn("доля 1% расхода группы", recs[0]["fact"])

    def test_share_written_even_when_wanted(self):
        recs = self._an(5.0, 5.0, targeting={"publisher_platforms": ["audience_network"]})
        self.assertEqual(recs[0]["severity"], "info")
        self.assertIn("доля 50% расхода группы", recs[0]["fact"])


class PixelNoAdsGroupTest(unittest.TestCase):
    def lead_adset(self):
        po = {"pixel_id": "p1", "custom_event_type": "LEAD"}
        return adset("as1", optimization_goal="OFFSITE_CONVERSIONS", promoted_object=po)

    def test_other_conversions_no_ads_info(self):
        b = bundle(adsets=[self.lead_adset()], ads=[], account_pixels=["p1"],
                   pixel_events={"p1": {"PageView": 5, "Purchase": 2}})
        recs = C.check_pixel(b)
        self.assertEqual(len(recs), 1)
        self.assertEqual(recs[0]["severity"], "info")
        self.assertIn("в группе нет активных объявлений", recs[0]["fact"])

    def test_only_pageview_no_ads_warn(self):
        b = bundle(adsets=[self.lead_adset()], ads=[], account_pixels=["p1"],
                   pixel_events={"p1": {"PageView": 5}})
        self.assertEqual(C.check_pixel(b)[0]["severity"], "warn")

    def test_foreign_pixel_no_ads_warn(self):
        b = bundle(adsets=[self.lead_adset()], ads=[], account_pixels=["p9"],
                   pixel_events={"p1": {"PageView": 5, "Purchase": 2}})
        recs = C.check_pixel(b)
        self.assertEqual(len(recs), 1)
        self.assertEqual(recs[0]["severity"], "warn")
        self.assertIn("пиксель не из списка пикселей кабинета", recs[0]["fact"])

    def test_foreign_pixel_with_lead_still_warn(self):
        b = bundle(adsets=[self.lead_adset()], ads=[], account_pixels=["p9"],
                   pixel_events={"p1": {"Lead": 3}})
        recs = C.check_pixel(b)
        self.assertEqual([r["severity"] for r in recs], ["warn"])

    def test_own_pixel_with_lead_silent_no_ads(self):
        b = bundle(adsets=[self.lead_adset()], ads=[], account_pixels=["p1"],
                   pixel_events={"p1": {"Lead": 3}})
        self.assertEqual(C.check_pixel(b), [])

    def test_with_active_ads_unchanged_alarm(self):
        b = bundle(adsets=[self.lead_adset()], ads=[ad("ad1")], account_pixels=["p1"],
                   pixel_events={"p1": {"PageView": 5, "Purchase": 2}})
        self.assertEqual(C.check_pixel(b)[0]["severity"], "alarm")

    def test_ads_none_stays_alarm(self):
        b = bundle(adsets=[self.lead_adset()], ads=None, account_pixels=["p1"],
                   pixel_events={"p1": {"PageView": 5, "Purchase": 2}})
        self.assertEqual(C.check_pixel(b)[0]["severity"], "alarm")

    def test_account_pixels_none_no_foreign_claim(self):
        b = bundle(adsets=[self.lead_adset()], ads=[], account_pixels=None,
                   pixel_events={"p1": {"PageView": 5, "Purchase": 2}})
        recs = C.check_pixel(b)
        self.assertEqual(recs[0]["severity"], "info")
        self.assertNotIn("не из списка", recs[0]["fact"])

if __name__ == "__main__":
    unittest.main()
