import copy
import json
import os
import shutil
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

from metaexec.errors import Refusal
from metaexec.proposal import load_proposal, validate_proposal

CREATED = "2026-12-22T09:00:00+00:00"
NOW = datetime(2026, 12, 22, 10, 0, 0, tzinfo=timezone.utc)


def base_prop():
    return {
        "id": "p-1.a_2",
        "client": "acme",
        "account": "act_000000000000001",
        "created": CREATED,
        "author": "bot",
        "issue": "HON-1",
        "accepted": None,
        "reason": "причина",
        "expected": "ожидание",
        "actions": [{"type": "pause", "object": "ad", "object_id": "1"}],
    }


def with_actions(*acts):
    p = base_prop()
    p["actions"] = list(acts)
    return p


def accepted(by="teamlead", at="2026-12-22T09:30:00Z"):
    return {"by": by, "at": at}


class SchemaTests(unittest.TestCase):
    def assertRefused(self, prop, pattern=None):
        if pattern:
            with self.assertRaisesRegex(Refusal, pattern):
                validate_proposal(prop)
        else:
            with self.assertRaises(Refusal):
                validate_proposal(prop)

    def test_valid_base(self):
        validate_proposal(base_prop())

    def test_top_keys_exact(self):
        p = base_prop()
        p["extra"] = 1
        self.assertRefused(p, "лишние")
        p = base_prop()
        del p["reason"]
        self.assertRefused(p, "отсутствуют")

    def test_id_pattern(self):
        for bad in ["", "a" * 61, "a b", "тест", "a/b", "a\n"]:
            p = base_prop()
            p["id"] = bad
            self.assertRefused(p)
        p = base_prop()
        p["id"] = "a" * 60
        validate_proposal(p)

    def test_client_account_created_author(self):
        cases = [
            ("client", ""), ("client", None),
            ("account", "000000000000001"), ("account", "act_x"),
            ("created", "2026-12-22T09:00:00"), ("created", "2026-12-22"),
            ("created", "22.12.2026 09:00"), ("author", " "), ("author", 1),
        ]
        for key, val in cases:
            with self.subTest(key=key, val=val):
                p = base_prop()
                p[key] = val
                self.assertRefused(p)

    def test_created_z_and_offset_ok(self):
        p = base_prop()
        p["created"] = "2026-12-22T09:00:00.123Z"
        validate_proposal(p)
        p["created"] = "2026-12-22T12:00:00+03:00"
        validate_proposal(p)

    def test_accepted_shape(self):
        p = base_prop()
        p["accepted"] = {"by": "teamlead"}
        self.assertRefused(p, "отсутствуют")
        p["accepted"] = {"by": "teamlead", "at": "2026-12-22T09:30:00", }
        self.assertRefused(p)
        p["accepted"] = {"by": "teamlead", "at": "2026-12-22T09:30:00Z", "x": 1}
        self.assertRefused(p, "лишние")
        p["accepted"] = "yes"
        self.assertRefused(p)
        p["accepted"] = accepted()
        validate_proposal(p)

    def test_reason_expected_nonempty(self):
        for key in ("reason", "expected"):
            p = base_prop()
            p[key] = "  "
            self.assertRefused(p)

    def test_actions_count(self):
        p = base_prop()
        p["actions"] = []
        self.assertRefused(p)
        p["actions"] = [{"type": "pause", "object": "ad", "object_id": str(i)}
                        for i in range(21)]
        self.assertRefused(p)
        p["actions"] = [{"type": "pause", "object": "ad", "object_id": str(i)}
                        for i in range(20)]
        validate_proposal(p)

    def test_forbidden_types_always_refused(self):
        for typ in ["activate", "enable", "unpause", "delete", "archive",
                    "payment", "billing", "role", "pixel", "set_status", "create_ad"]:
            with self.subTest(typ=typ):
                with self.assertRaisesRegex(Refusal, "запрещено всегда"):
                    validate_proposal(with_actions({"type": typ, "object": "ad",
                                                    "object_id": "1"}))

    def test_unknown_type_refused(self):
        with self.assertRaisesRegex(Refusal, "неизвестный тип"):
            validate_proposal(with_actions({"type": "frobnicate"}))
        with self.assertRaises(Refusal):
            validate_proposal(with_actions({"object_id": "1"}))

    def test_action_keys_exact(self):
        self.assertRefused(with_actions({"type": "pause", "object": "ad",
                                         "object_id": "1", "x": 1}), "лишние")
        self.assertRefused(with_actions({"type": "pause", "object": "ad"}),
                           "отсутствуют")

    def test_pause_and_object_enum(self):
        self.assertRefused(with_actions({"type": "pause", "object": "account",
                                         "object_id": "1"}))
        self.assertRefused(with_actions({"type": "pause", "object": "ad",
                                         "object_id": "x"}))
        self.assertRefused(with_actions({"type": "pause", "object": "ad",
                                         "object_id": "1" * 31}))
        validate_proposal(with_actions({"type": "pause", "object": "campaign",
                                        "object_id": "1"}))

    def test_rename_rules(self):
        ok = {"type": "rename", "object": "adset", "object_id": "5",
              "from": "Старое", "to": "Новое"}
        validate_proposal(with_actions(ok))
        same = dict(ok, to="Старое")
        self.assertRefused(with_actions(same), "одинаков")
        self.assertRefused(with_actions(dict(ok, to=" Новое")), "пробелы")
        self.assertRefused(with_actions(dict(ok, to="")), "непустая")
        self.assertRefused(with_actions(dict(ok, to="a\tb")), "управляющ")
        self.assertRefused(with_actions(dict(ok, to="я" * 201)), "200")
        self.assertRefused(with_actions(dict(ok, object="adset_x")))

    def test_rename_from_may_have_edge_spaces(self):
        ok = {"type": "rename", "object": "ad", "object_id": "5",
              "from": "  Старое  ", "to": "Новое"}
        validate_proposal(with_actions(ok))
        self.assertRefused(with_actions(dict(ok, **{"from": "   "})))

    def test_create_campaign(self):
        act = {"type": "create_campaign", "name": "Кампания", "objective": "OUTCOME_LEADS"}
        validate_proposal(with_actions(act))
        self.assertRefused(with_actions(dict(act, objective="OUTCOME_X")))
        self.assertRefused(with_actions(dict(act, name="x\n")))

    def test_create_adset_and_copy(self):
        cs = {"type": "create_adset", "name": "Адсет", "campaign_id": "1",
              "etalon_adset_id": "2"}
        validate_proposal(with_actions(cs))
        self.assertRefused(with_actions(dict(cs, campaign_id="c")))
        cp = {"type": "copy_adset", "name": "Копия", "source_adset_id": "2",
              "campaign_id": "1"}
        validate_proposal(with_actions(cp))
        self.assertRefused(with_actions(dict(cp, source_adset_id="")))

    def test_budget(self):
        b = {"type": "budget", "object": "campaign", "object_id": "1", "from": 100, "to": 200}
        validate_proposal(with_actions(b))
        self.assertRefused(with_actions(dict(b, object="ad")))
        self.assertRefused(with_actions(dict(b, to=0)))
        self.assertRefused(with_actions(dict(b, **{"from": True})))
        self.assertRefused(with_actions(dict(b, to="200")))

    def test_duplicate_create_names(self):
        a = {"type": "create_campaign", "name": "Same", "objective": "OUTCOME_LEADS"}
        b = {"type": "copy_adset", "name": "Same", "source_adset_id": "1", "campaign_id": "2"}
        self.assertRefused(with_actions(a, b), "дубль")

    def test_duplicate_type_object_id(self):
        a = {"type": "pause", "object": "ad", "object_id": "7"}
        b = {"type": "pause", "object": "adset", "object_id": "7"}
        self.assertRefused(with_actions(a, b), "два действия")
        c = {"type": "budget", "object": "campaign", "object_id": "7", "from": 1, "to": 2}
        validate_proposal(with_actions(a, c))

    def test_duplicate_keys_in_file_refused(self):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        path = os.path.join(d, "p.json")
        with open(path, "w", encoding="utf-8") as f:
            f.write('{"id": "a", "id": "b"}')
        with self.assertRaisesRegex(Refusal, "повторяющийся"):
            load_proposal(path)


class LoadProposalTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)

    def test_load_and_hash_stable(self):
        p = base_prop()
        path = os.path.join(self.dir, "p.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(p, f, ensure_ascii=False, indent=2)
        prop, h = load_proposal(path)
        self.assertEqual(prop, p)
        self.assertEqual(len(h), 64)
        self.assertEqual(load_proposal(path)[1], h)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(p, f, ensure_ascii=False, sort_keys=True)
        self.assertNotEqual(load_proposal(path)[1], h)

    def test_bad_json_and_missing(self):
        path = os.path.join(self.dir, "bad.json")
        with open(path, "w", encoding="utf-8") as f:
            f.write("{oops")
        with self.assertRaises(Refusal):
            load_proposal(path)
        with self.assertRaises(Refusal):
            load_proposal(os.path.join(self.dir, "none.json"))


class IssueKeyTests(unittest.TestCase):
    def assertRefused(self, p, text=None):
        if text is None:
            with self.assertRaises(Refusal):
                validate_proposal(p)
        else:
            with self.assertRaisesRegex(Refusal, text):
                validate_proposal(p)

    def test_issue_required(self):
        p = base_prop()
        del p["issue"]
        self.assertRefused(p, "отсутствуют ключи: issue")

    def test_issue_format(self):
        for bad in ("HON-", "hon-1", "HON-1000000000", "HON-1\n", "HON-1 ", "ISS-1", 1, None):
            with self.subTest(bad=bad):
                p = base_prop()
                p["issue"] = bad
                self.assertRefused(p, "issue")

    def test_issue_ok(self):
        for good in ("HON-1", "HON-100000000"):
            with self.subTest(good=good):
                p = base_prop()
                p["issue"] = good
                validate_proposal(p)

    def test_accepted_optional(self):
        p = base_prop()
        del p["accepted"]
        validate_proposal(p)
        p["accepted"] = None
        validate_proposal(p)
        p["accepted"] = accepted()
        validate_proposal(p)

    def test_unknown_key_refused(self):
        p = base_prop()
        p["accepted_by"] = "teamlead"
        self.assertRefused(p, "лишние")


if __name__ == "__main__":
    unittest.main()
