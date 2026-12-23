"""Сужающие исправления targeting: чистая логика build/check_schema и отказы записи.

Запись targeting и enhancements_off инструмент не делает: проверяется отказ до сети.
"""

import copy
import unittest
from datetime import timedelta

from metaexec import fixes as X
from metaexec.errors import Refusal
from tests.fakemeta import FakeMeta
from tests.test_executor import ACC, ACC_W, NOW, Base, budget, make_cfg, make_prop, rename

ADSET = "2001"
BASE = {
    "geo_locations": {"countries": ["US", "CA"], "cities": [{"key": "2420"}]},
    "age_min": 18,
    "age_max": 65,
    "publisher_platforms": ["facebook", "instagram", "audience_network"],
    "facebook_positions": ["feed"],
    "instagram_positions": ["stream"],
    "audience_network_positions": ["classic"],
    "device_platforms": ["mobile"],
    "targeting_automation": {"advantage_audience": 0},
}
EXP = copy.deepcopy(BASE)
EXP["targeting_automation"] = {"advantage_audience": 1}
EXP["targeting_relaxation_types"] = {"lookalike": 1, "custom_audience": 1}
EXP["targeting_optimization"] = "expansion_all"


def act(typ, frm, to, oid=ADSET, obj="adset"):
    return {"type": typ, "object": obj, "object_id": oid, "from": frm, "to": to}


def diff_keys(a, b):
    return {k for k in set(a) | set(b) if X.canon(a.get(k)) != X.canon(b.get(k))}


# типы: (исходный targeting, действие, ожидаемый targeting, ожидаемые отличающиеся ключи,
#        плохой from, расширение)
CASES = {}


def _age_expected():
    e = copy.deepcopy(BASE)
    e["age_min"], e["age_max"] = 25, 45
    return e


def _place_expected():
    e = copy.deepcopy(BASE)
    e["publisher_platforms"] = ["facebook", "instagram"]
    e.pop("audience_network_positions")
    return e


WA_BASE = copy.deepcopy(BASE)
WA_BASE["publisher_platforms"] = ["facebook", "instagram", "audience_network", "whatsapp"]
WA_BASE["whatsapp_positions"] = ["whatsapp_position"]


def _place_wa_expected():
    e = copy.deepcopy(WA_BASE)
    e["publisher_platforms"] = ["facebook", "instagram", "whatsapp"]
    e.pop("audience_network_positions")
    return e


def _exp_expected():
    e = copy.deepcopy(EXP)
    e["targeting_automation"] = {"advantage_audience": 0}
    e["targeting_relaxation_types"] = {"lookalike": 0, "custom_audience": 0}
    e["targeting_optimization"] = "none"
    return e


def _geo_expected():
    e = copy.deepcopy(BASE)
    e["geo_locations"]["countries"] = ["US"]
    return e


CASES["targeting_age"] = dict(
    base=BASE,
    action=act("targeting_age", {"age_min": 18, "age_max": 65}, {"age_min": 25, "age_max": 45}),
    expected=_age_expected(), keys={"age_min", "age_max"},
    bad_from=act("targeting_age", {"age_min": 20, "age_max": 65}, {"age_min": 25, "age_max": 45}),
    widen=act("targeting_age", {"age_min": 18, "age_max": 45}, {"age_min": 18, "age_max": 65}))
CASES["placements_exclude"] = dict(
    base=WA_BASE,
    action=act("placements_exclude", ["facebook", "instagram", "audience_network", "whatsapp"],
               ["facebook", "instagram", "whatsapp"]),
    expected=_place_wa_expected(), keys={"publisher_platforms", "audience_network_positions"},
    bad_from=act("placements_exclude", ["facebook", "instagram"], ["facebook"]),
    widen=act("placements_exclude", ["facebook", "instagram"],
              ["facebook", "instagram", "messenger"]))
CASES["audience_expansion_off"] = dict(
    base=EXP,
    action=act("audience_expansion_off",
               {"advantage_audience": 1, "lookalike": 1, "custom_audience": 1,
                "targeting_optimization": "expansion_all"},
               {"advantage_audience": 0, "lookalike": 0, "custom_audience": 0,
                "targeting_optimization": "none"}),
    expected=_exp_expected(),
    keys={"targeting_automation", "targeting_relaxation_types", "targeting_optimization"},
    bad_from=act("audience_expansion_off",
                 {"advantage_audience": None, "lookalike": 1, "custom_audience": 1,
                  "targeting_optimization": "expansion_all"},
                 {"advantage_audience": 0, "lookalike": 0, "custom_audience": 0,
                  "targeting_optimization": "none"}),
    widen=act("audience_expansion_off", {"lookalike": 1}, {"lookalike": 1}))
CASES["geo_exclude"] = dict(
    base=BASE,
    action=act("geo_exclude", {"countries": ["US", "CA"], "cities": ["2420"]},
               {"countries": ["US"], "cities": ["2420"]}),
    expected=_geo_expected(), keys={"geo_locations"},
    bad_from=act("geo_exclude", {"countries": ["US"], "cities": ["2420"]},
                 {"countries": [], "cities": ["2420"]}),
    widen=act("geo_exclude", {"countries": ["US"], "cities": ["2420"]},
              {"countries": ["US", "MX"], "cities": ["2420"]}))


class FixBase(Base):
    def setUp(self):
        super().setUp()
        self.meta.objs[ADSET]["targeting"] = copy.deepcopy(BASE)

    def set_t(self, t, goal=None):
        self.meta.objs[ADSET]["targeting"] = copy.deepcopy(t)
        if goal is not None:
            self.meta.objs[ADSET]["optimization_goal"] = goal

    def posts(self):
        return [c for c in self.meta.calls if c[0] == "POST"]

    def fresh_case(self, c):
        self.meta.objs[ADSET]["targeting"] = copy.deepcopy(c["base"])
        self.meta.posts = 0
        self.meta.calls = []

    def run_case(self, typ):
        c = CASES[typ]
        self.fresh_case(c)
        prop, h = self.case_prop([c["action"]])
        return c, prop, h

    def assertNoPost(self, before=0):
        self.assertEqual(self.meta.posts, before)

    def live_t(self):
        return self.meta.objs[ADSET]["targeting"]

    def case_prop(self, actions, pid="p1"):
        return make_prop(actions, pid=pid)



class FixBuildTests(FixBase):
    """Чистая логика build(): ожидаемый targeting, отказы по схеме и from."""

    def test_build_matches_expected(self):
        for typ, c in CASES.items():
            with self.subTest(typ=typ):
                new = X.build(c["action"], copy.deepcopy(c["base"]), None, "тест")
                self.assertEqual(X.canon(new), X.canon(c["expected"]))

    def test_bad_from_and_widen_refused(self):
        for typ, c in CASES.items():
            with self.subTest(typ=typ):
                with self.assertRaises(Refusal):
                    X.build(c["bad_from"], copy.deepcopy(c["base"]), None, "тест")
                with self.assertRaises(Refusal):
                    X.build(c["widen"], copy.deepcopy(c["base"]), None, "тест")

    def test_lookalike_off_refused_for_conversion_goal(self):
        c = CASES["audience_expansion_off"]
        with self.assertRaisesRegex(Refusal, "lookalike не отключается"):
            X.build(c["action"], copy.deepcopy(c["base"]), "OFFSITE_CONVERSIONS", "тест")

    def test_geo_inside_country_schema_refused_with_hint(self):
        a = act("geo_exclude", {"countries": ["US"], "cities": ["2420"], "regions": []},
                {"countries": ["US"], "cities": []})
        with self.assertRaisesRegex(Refusal, "внутри страны не поддерживается"):
            X.check_schema(a, "тест")

    def test_age_refused_with_age_range_or_advantage_on(self):
        c = CASES["targeting_age"]
        t = copy.deepcopy(c["base"])
        t["age_range"] = {"age_min": 18, "age_max": 65}
        with self.assertRaisesRegex(Refusal, "age_range"):
            X.build(c["action"], t, None, "тест")
        t2 = copy.deepcopy(c["base"])
        t2["targeting_automation"]["advantage_audience"] = 1
        with self.assertRaisesRegex(Refusal, "сначала audience_expansion_off"):
            X.build(c["action"], t2, None, "тест")

    def test_geo_last_target_refused(self):
        t = {"geo_locations": {"countries": ["US"]}, "age_min": 18, "age_max": 65,
             "targeting_automation": {"advantage_audience": 0}}
        a = act("geo_exclude", {"countries": ["US"], "cities": []},
                {"countries": [], "cities": []})
        with self.assertRaisesRegex(Refusal, "последнюю гео-цель"):
            X.build(a, t, None, "тест")

    def test_enhancements_off_refused_in_build(self):
        a = {"type": "enhancements_off", "object": "ad", "object_id": "3001",
             "from": ["standard_enhancements"], "to": []}
        with self.assertRaisesRegex(Refusal, "инструмент в Meta не пишет"):
            X.build(a, copy.deepcopy(BASE), None, "тест")


class FixSameDiffTests(unittest.TestCase):
    """same решает совпадение; diff только показывает строки."""

    def test_same_ignores_list_order_and_number_type(self):
        self.assertTrue(X.same({"a": [1, 2]}, {"a": [2, "1"]}))
        self.assertTrue(X.same({"age_min": 18}, {"age_min": "18"}))
        self.assertTrue(X.same({"a": [1, 2, 2]}, {"a": [2, "1", 2]}))
        self.assertFalse(X.same({"a": [1, 1]}, {"a": [1]}))
        self.assertFalse(X.same({"a": 1}, ["x"]))

    def test_diff_lines_for_display(self):
        self.assertEqual(X.diff({"age_min": 18}, {"age_min": 19}), ["age_min: было 18, стало 19"])
        self.assertEqual(X.diff({"a": 1}, {"a": 1, "b": 2}), ["b: было нет, стало 2"])
        self.assertEqual(X.diff({"a": 1, "b": 2}, {"a": 1}), ["b: было 2, стало нет"])
        self.assertEqual(X.diff({"a": [1, 2]}, {"a": [2, 1]}), [])


class FixUnitTests(unittest.TestCase):
    def test_canon_distinguishes_types(self):
        self.assertNotEqual(X.canon(True), X.canon(1))
        self.assertNotEqual(X.canon("1"), X.canon(1))

    def test_schema_bool_is_not_int(self):
        a = act("targeting_age", {"age_min": True, "age_max": 65}, {"age_min": 25, "age_max": 45})
        with self.assertRaisesRegex(Refusal, "целым числом"):
            X.check_schema(a, "тест")

    def test_expansion_bool_from_not_one(self):
        a = CASES["audience_expansion_off"]["action"]
        a = copy.deepcopy(a)
        a["from"]["advantage_audience"] = True
        with self.assertRaises(Refusal):
            X.check_schema(a, "тест")

    def test_build_empty_targeting_refused(self):
        with self.assertRaisesRegex(Refusal, "пуст"):
            X.build(CASES["targeting_age"]["action"], {}, None, "тест")

    def test_build_changes_one_part_only(self):
        c = CASES["targeting_age"]
        new = X.build(c["action"], copy.deepcopy(c["base"]), None, "тест")
        self.assertEqual(diff_keys(new, c["base"]), {"age_min", "age_max"})


class FixNoWriteTests(FixBase):
    """Инструмент в Meta не пишет targeting и enhancements_off: отказ до приёмки и до сети."""

    def enh_act(self):
        return {"type": "enhancements_off", "object": "ad", "object_id": "3001",
                "from": ["standard_enhancements"], "to": []}

    def test_fix_types_refused_dry_and_live_no_factory(self):
        acts = [CASES[t]["action"] for t in CASES] + [self.enh_act()]
        for a in acts:
            with self.subTest(typ=a["type"]):
                self.meta.posts = 0
                self.factory.calls = []
                prop, h = self.case_prop([a])
                with self.assertRaisesRegex(Refusal, "инструмент в Meta не пишет: используйте "
                                                     "manual plan"):
                    self.apply(prop, h, live=False)
                with self.assertRaisesRegex(Refusal, "инструмент в Meta не пишет"):
                    self.apply(prop, h, live=True, plan_hash=None)
                self.assertEqual(self.factory.calls, [])
                self.assertNoPost()
                self.assertEqual(self.events("p1#1"), [])

    def test_old_targeting_done_rollback_refused_no_factory(self):
        self.journal.append({"ts": "2026-12-22T10:00:00+00:00", "event": "done",
                             "action_id": "p1#1", "proposal": "p1", "hash": "h", "client": "acme",
                             "account": ACC, "author": "bot", "accepted_by": "teamlead",
                             "type": "targeting_age", "object": "adset", "object_id": ADSET,
                             "before": {"targeting": copy.deepcopy(BASE)},
                             "request": {"path": ADSET, "params": {"targeting": EXP}},
                             "response": None, "after": None, "note": ""})
        for live in (False, True):
            with self.subTest(live=live):
                with self.assertRaisesRegex(Refusal, "инструмент в Meta не пишет"):
                    self.rollback("p1#1", live=live, plan_hash=None)
        self.assertEqual(self.factory.calls, [])
        self.assertNoPost()


class FixRenameSafetyTests(FixBase):
    """Бывшие проверки через targeting, переведены на rename: from, защита, срок, откат."""

    def test_rename_from_mismatch_no_post(self):
        prop, h = self.case_prop([rename(oid="1001", frm="Camp Z", to="Camp Z2")])
        with self.assertRaises(Refusal):
            self.apply(prop, h, live=False)
        with self.assertRaises(Refusal):
            self.apply(prop, h)
        self.assertNoPost()
        self.assertEqual(self.events("p1#1"), [])

    def test_rename_from_changed_between_dry_run_and_write(self):
        prop, h = self.case_prop([rename()])
        self.apply(prop, h, live=False)
        self.meta.objs["1001"]["name"] = "Camp Other"
        with self.assertRaisesRegex(Refusal, "не совпадает с from"):
            self.apply(prop, h)
        self.assertNoPost()

    def test_rename_watch_only_and_protected(self):
        prop, h = make_prop([rename()], client="bikes", account=ACC_W["bikes"])
        with self.assertRaises(Refusal):
            self.apply(prop, h)
        self.assertEqual(self.factory.calls, [])
        self.cfg = make_cfg(self.data_dir, acme_protected=[{"name": "Camp A", "id": "1001"}])
        prop, h = self.case_prop([rename()])
        with self.assertRaisesRegex(Refusal, "защищён"):
            self.apply(prop, h, cfg=self.cfg, live=False)
        self.assertNoPost()

    def test_rename_one_off_expired_refused(self):
        self.cfg["clients"]["acme"].update(type="one_off", access_until="2026-12-22T11:00:00+00:00")
        prop, h = self.case_prop([rename()])
        with self.assertRaises(Refusal):
            self.apply(prop, h, live=True, plan_hash=None)
        self.assertNoPost()
        self.assertEqual(self.factory.calls, [])

    def test_rename_rollback_after_expiry_refused(self):
        self.cfg["clients"]["acme"].update(type="one_off", access_until="2026-12-22T13:00:00+00:00")
        prop, h = self.case_prop([rename()])
        self.apply(prop, h)
        posts = self.meta.posts
        with self.assertRaises(Refusal):
            self.rollback("p1#1", now=NOW + timedelta(hours=2))
        self.assertEqual(self.meta.posts, posts)

    def test_rename_rollback_refused_if_changed_by_other(self):
        prop, h = self.case_prop([rename()])
        self.apply(prop, h)
        self.meta.objs["1001"]["name"] = "Camp Other"
        posts = self.meta.posts
        with self.assertRaises(Refusal):
            self.rollback("p1#1")
        self.assertEqual(self.meta.posts, posts)
