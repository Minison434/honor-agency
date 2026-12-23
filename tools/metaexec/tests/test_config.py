import copy
import json
import os
import shutil
import tempfile
import unittest
from datetime import datetime, timezone

from metaexec.config import (get_client, load_config, require_writable,
                             validate_preflight)
from metaexec.errors import Refusal

NOW_T = datetime(2026, 12, 22, 12, 0, tzinfo=timezone.utc)
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


RULES = {"age_min": 18, "age_max": 65, "countries": ["US"], "pixel_ids": ["111"],
         "events": ["PURCHASE"], "require_pixel": True, "banned_interests": []}


def base_cfg():
    return {
        "api_version": "v23.0", "live": False, "allow_budget": False,
        "daily_limit": 10, "daily_create_limit": 3, "data_dir": "data",
        "approvers": ["teamlead"],
        "clients": {
            "acme": {"account": "act_1", "mode": "full",
                    "protected": [{"name": "Demo Dir", "id": ""}],
                    "etalon_create_adsets": ["123"], "etalon_copy_adsets": ["123"], "budget_caps": {"55": 1000},
                    "preflight": {"domain": "x.ru", "genders": [1, 2],
                                  "countries": ["RU"], "pixel_id": "",
                                  "age_min": 18, "age_max": 65}},
            "wat": {"account": "act_2", "mode": "watch_only", "protected": [],
                    "etalon_create_adsets": [], "etalon_copy_adsets": [], "budget_caps": {}, "preflight": {}},
        },
    }


class ConfigTestBase(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)

    def write(self, obj, name="config.json"):
        path = os.path.join(self.dir, name)
        with open(path, "w", encoding="utf-8") as f:
            f.write(obj if isinstance(obj, str) else json.dumps(obj))
        return path

    def load_mut(self, fn):
        cfg = base_cfg()
        fn(cfg)
        return load_config(self.write(cfg))


class LoadConfigTests(ConfigTestBase):
    def test_test_accounts_default_empty_and_listed(self):
        self.assertEqual(load_config(self.write(base_cfg()))["test_accounts"], [])

        def fn(c):
            c["test_accounts"] = ["act_111"]
        self.assertEqual(self.load_mut(fn)["test_accounts"], ["act_111"])

    def test_test_accounts_bad_refused(self):
        for bad in ("act_1", ["123"], ["act_x"], "act_1", [""]):
            def fn(c, bad=bad):
                c["test_accounts"] = bad
            with self.assertRaises(Refusal):
                self.load_mut(fn)

    def test_valid_loads_and_resolves_data_dir(self):
        cfg = load_config(self.write(base_cfg()))
        self.assertEqual(cfg["data_dir"], os.path.join(self.dir, "data"))
        self.assertTrue(os.path.isabs(cfg["data_dir"]))

    def test_absolute_data_dir_kept(self):
        def fn(c):
            c["data_dir"] = "/abs/path"
        self.assertEqual(self.load_mut(fn)["data_dir"], "/abs/path")

    def test_shipped_config_loads_and_is_safe(self):
        cfg = load_config(os.path.join(ROOT, "config.example.json"))
        self.assertIs(cfg["live"], False)
        self.assertIs(cfg["allow_budget"], False)
        self.assertEqual(cfg["approvers"], ["teamlead", "owner"])
        self.assertEqual(cfg["clients"]["stretch"]["account"], "act_000000000000001")
        self.assertEqual(cfg["clients"]["stretch"]["mode"], "full")
        self.assertEqual(cfg["clients"]["coffee"]["mode"], "full")
        for key in ("bikes", "school", "bakery", "9primers"):
            self.assertEqual(cfg["clients"][key]["mode"], "watch_only", key)
        bad = ["ExampleInterest"]
        self.assertEqual(cfg["clients"]["school"]["preflight"]["banned_interests"], bad)
        self.assertEqual(cfg["clients"]["9primers"]["preflight"]["banned_interests"], bad)
        self.assertEqual(cfg["clients"]["stretch"]["protected"],
                         [{"name": "Main Camp", "id": "900000000000000001"},
                          {"name": "Bravo Main", "id": "900000000000000002"}])

    def test_missing_file_refused(self):
        with self.assertRaises(Refusal):
            load_config(os.path.join(self.dir, "nope.json"))

    def test_bad_json_refused(self):
        with self.assertRaises(Refusal):
            load_config(self.write("{not json"))

    def test_duplicate_key_refused(self):
        text = '{"api_version": "v23.0", "api_version": "v23.0"}'
        with self.assertRaisesRegex(Refusal, "повторяющийся"):
            load_config(self.write(text))

    def test_top_level_extra_and_missing_keys(self):
        with self.assertRaisesRegex(Refusal, "лишние"):
            self.load_mut(lambda c: c.update(extra=1))
        with self.assertRaisesRegex(Refusal, "отсутствуют"):
            self.load_mut(lambda c: c.pop("live"))

    def test_top_level_types(self):
        cases = [
            lambda c: c.update(api_version="23.0"),
            lambda c: c.update(api_version=23),
            lambda c: c.update(live=1),
            lambda c: c.update(allow_budget="false"),
            lambda c: c.update(daily_limit=True),
            lambda c: c.update(daily_limit=-1),
            lambda c: c.update(daily_create_limit="3"),
            lambda c: c.update(data_dir=5),
            lambda c: c.update(approvers=[]),
            lambda c: c.update(approvers=[""]),
            lambda c: c.update(approvers="teamlead"),
            lambda c: c.update(clients={}),
            lambda c: c.update(clients=[]),
        ]
        for fn in cases:
            with self.subTest(case=fn):
                with self.assertRaises(Refusal):
                    self.load_mut(fn)

    def test_client_shape_errors(self):
        cases = [
            lambda c: c["clients"]["acme"].update(account="000000000000001"),
            lambda c: c["clients"]["acme"].update(account="act_12x"),
            lambda c: c["clients"]["acme"].update(mode="read"),
            lambda c: c["clients"]["acme"].update(extra=[]),
            lambda c: c["clients"]["acme"].pop("budget_caps"),
            lambda c: c["clients"]["acme"].update(protected=[{"name": "", "id": ""}]),
            lambda c: c["clients"]["acme"].update(protected=[{"name": "a", "id": "x1"}]),
            lambda c: c["clients"]["acme"].update(protected=[{"name": "a"}]),
            lambda c: c["clients"]["acme"].update(etalon_create_adsets=[123]),
            lambda c: c["clients"]["acme"].update(etalon_copy_adsets=["12a"]),
            lambda c: c["clients"]["acme"].update(etalon_adsets=["123"]),
            lambda c: c["clients"]["acme"].update(max_adset_budget=0),
            lambda c: c["clients"]["acme"].update(max_adset_budget=True),
            lambda c: c["clients"]["acme"].update(create_rules={"age_min": 18}),
            lambda c: c["clients"]["acme"].update(create_rules=dict(RULES, extra=1)),
            lambda c: c["clients"]["acme"].update(create_rules=dict(RULES, countries=[])),
            lambda c: c["clients"]["acme"].update(create_rules=dict(RULES, pixel_ids=[111])),
            lambda c: c["clients"]["acme"].update(create_rules=dict(RULES, require_pixel="yes")),
            lambda c: c["clients"]["acme"].update(budget_caps={"55": 0}),
            lambda c: c["clients"]["acme"].update(budget_caps={"55": True}),
            lambda c: c["clients"]["acme"].update(budget_caps={"x": 5}),
            lambda c: c["clients"]["acme"].update(preflight={"bogus": 1}),
            lambda c: c["clients"]["acme"].update(preflight=[]),
        ]
        for fn in cases:
            with self.subTest(case=fn):
                with self.assertRaises(Refusal):
                    self.load_mut(fn)

    def test_non_text_unreadable_refused(self):
        path = os.path.join(self.dir, "bin.json")
        with open(path, "wb") as f:
            f.write(b"\xff\xfe\x00bad")
        with self.assertRaises(Refusal):
            load_config(path)


class PreflightTests(unittest.TestCase):
    def test_empty_and_full_valid(self):
        self.assertEqual(validate_preflight({}), {})
        d = {"domain": "a.ru", "path": "/x", "utm": ["a"], "banned_interests": ["b"],
             "event": "Lead", "pixel_id": "123", "age_min": 18, "age_max": 65,
             "genders": [2], "countries": ["UA", "RU"]}
        self.assertEqual(validate_preflight(d), d)
        self.assertEqual(validate_preflight({"pixel_id": ""}), {"pixel_id": ""})

    def test_invalid_values(self):
        bad = [
            {"extra": 1}, {"domain": 1}, {"path": None}, {"event": []},
            {"utm": "a"}, {"utm": [1]}, {"banned_interests": "x"},
            {"pixel_id": "12a"}, {"pixel_id": 12}, {"age_min": "18"},
            {"age_max": True}, {"genders": [3]}, {"genders": [True]},
            {"genders": "1"}, {"countries": ["ru"]}, {"countries": ["RUS"]},
            {"countries": [""]}, {"countries": "RU"},
        ]
        for d in bad:
            with self.subTest(d=d):
                with self.assertRaises(Refusal):
                    validate_preflight(d)

    def test_not_dict(self):
        with self.assertRaises(Refusal):
            validate_preflight([])


class ClientAccessTests(unittest.TestCase):
    def setUp(self):
        self.cfg = base_cfg()

    def test_get_client(self):
        self.assertEqual(get_client(self.cfg, "acme")["account"], "act_1")
        with self.assertRaisesRegex(Refusal, "неизвестный клиент"):
            get_client(self.cfg, "nobody")

    def test_require_writable_ok(self):
        self.assertEqual(require_writable(self.cfg, "acme", "act_1", NOW_T)["mode"], "full")

    def test_require_writable_unknown_client(self):
        with self.assertRaisesRegex(Refusal, "неизвестный клиент"):
            require_writable(self.cfg, "nobody", "act_1", NOW_T)

    def test_require_writable_foreign_account(self):
        with self.assertRaisesRegex(Refusal, "не принадлежит"):
            require_writable(self.cfg, "acme", "act_2", NOW_T)

    def test_require_writable_watch_only(self):
        with self.assertRaisesRegex(Refusal, "watch_only"):
            require_writable(self.cfg, "wat", "act_2", NOW_T)



class PaperclipIdsConfigTests(ConfigTestBase):
    """Необязательные paperclip_company_id / paperclip_teamlead_id: строгая проверка UUID."""

    GOOD_C = "00000000-0000-0000-0000-000000000000"
    GOOD_T = "00000000-0000-0000-0000-000000000001"

    def test_absent_is_allowed(self):
        cfg = load_config(self.write(base_cfg()))
        self.assertNotIn("paperclip_company_id", cfg)
        self.assertNotIn("paperclip_teamlead_id", cfg)

    def test_valid_uuid_kept(self):
        def fn(c):
            c["paperclip_company_id"] = self.GOOD_C
            c["paperclip_teamlead_id"] = self.GOOD_T
        cfg = self.load_mut(fn)
        self.assertEqual(cfg["paperclip_company_id"], self.GOOD_C)
        self.assertEqual(cfg["paperclip_teamlead_id"], self.GOOD_T)

    def test_bad_values_refused(self):
        bad_values = (None, "", "not-a-uuid", 123, ["x"], True,
                      "00000000-0000-0000-0000-00000000000", "00000000000000000000000000000000",
                      " 00000000-0000-0000-0000-000000000000", "00000000-0000-0000-0000-00000000000G",
                      "00000000-0000-0000-0000-0000000000000")
        for key in ("paperclip_company_id", "paperclip_teamlead_id"):
            for bad in bad_values:
                with self.subTest(key=key, bad=bad):
                    def fn(c, key=key, bad=bad):
                        c[key] = bad
                    with self.assertRaises(Refusal):
                        self.load_mut(fn)

    def test_extra_top_key_still_refused(self):
        def fn(c):
            c["paperclip_secret"] = "x"
        with self.assertRaises(Refusal):
            self.load_mut(fn)

    def test_env_like_keys_not_read(self):
        # ID не берутся из окружения: без ключей в файле приёмки нет
        old = os.environ.get("PAPERCLIP_COMPANY_ID")
        os.environ["PAPERCLIP_COMPANY_ID"] = self.GOOD_C
        try:
            cfg = load_config(self.write(base_cfg()))
        finally:
            if old is None:
                os.environ.pop("PAPERCLIP_COMPANY_ID", None)
            else:
                os.environ["PAPERCLIP_COMPANY_ID"] = old
        self.assertNotIn("paperclip_company_id", cfg)

    def test_example_ids_are_test_fixtures(self):
        from tests.fakepaperclip import COMPANY_ID, TEAMLEAD_ID
        cfg = load_config(os.path.join(ROOT, "config.example.json"))
        self.assertEqual(cfg["paperclip_company_id"], COMPANY_ID)
        self.assertEqual(cfg["paperclip_teamlead_id"], TEAMLEAD_ID)

    def test_example_is_not_live(self):
        cfg = load_config(os.path.join(ROOT, "config.example.json"))
        self.assertFalse(cfg["live"])
        self.assertFalse(cfg["allow_budget"])
        self.assertEqual(cfg["daily_limit"], 5)
        self.assertEqual(cfg["daily_create_limit"], 2)


if __name__ == "__main__":
    unittest.main()
