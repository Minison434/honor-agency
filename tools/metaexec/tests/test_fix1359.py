"""Пункты 1, 3, 5, 9 после независимой проверки. Тесты этого фикса."""

import hashlib
import json
import os
import shutil
import tempfile
import unittest
from unittest import mock

from metaexec import proposal as P
from metaexec.config import load_config
from metaexec.errors import Refusal
from tests.fakemeta import etalon_keys
from tests.test_cli import CliBase
from tests.test_cli import make_cfg as cli_make_cfg
from tests.test_cli import make_prop as cli_make_prop
from tests.test_executor import Base, copy_adset, create_adset, create_campaign, make_cfg, make_prop, rename

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _names():
    from metaexec import names
    return names


def _cfg_protected(data_dir, protected):
    return make_cfg(data_dir, acme_protected=protected)


# ---------- пункт 1: защита ----------

class Fix1(Base):
    def test_live_empty_id_refused_before_factory(self):
        self.meta.add("campaign", "1003", "Other", daily_budget=1)
        cfg = _cfg_protected(self.data_dir, [{"name": "Camp A", "id": ""}])
        prop, h = make_prop([rename("1003", "Other", "Other2")])
        with self.assertRaisesRegex(Refusal, "впишите id"):
            self.apply(prop, h, cfg=cfg)
        self.assertEqual(self.factory.calls, [])
        self.assertEqual(self.meta.posts, 0)

    def test_live_rollback_empty_id_refused_before_factory(self):
        prop, h = make_prop([rename()])
        self.apply(prop, h)
        self.assertEqual(self.meta.objs["1001"]["name"], "Camp A2")
        self.factory.calls.clear()
        cfg = _cfg_protected(self.data_dir, [{"name": "Demo Dir", "id": ""}])
        with self.assertRaisesRegex(Refusal, "впишите id"):
            self.rollback("p1#1", cfg=cfg, plan_hash=None)  # без dry-run: factory до отказа не звать
        self.assertEqual(self.factory.calls, [])

    def test_dry_run_empty_id_prints_found_ids(self):
        self.meta.add("campaign", "1003", "Other", daily_budget=1)
        cfg = _cfg_protected(self.data_dir, [{"name": "Camp A", "id": ""}])
        prop, h = make_prop([rename("1003", "Other", "Other2")])
        self.apply(prop, h, live=False, cfg=cfg)
        self.assertTrue(any("1001" in line and "Camp A" in line for line in self.lines),
                        self.lines)
        self.assertEqual(self.meta.posts, 0)

    def test_dry_run_empty_id_not_found_refused(self):
        cfg = _cfg_protected(self.data_dir, [{"name": "Nope", "id": ""}])
        prop, h = make_prop([rename()])
        with self.assertRaisesRegex(Refusal, "не найден"):
            self.apply(prop, h, live=False, cfg=cfg)
        self.assertEqual(self.meta.posts, 0)

    def test_similar_campaign_not_protected_by_name(self):
        # пункт 5: имя существующих объектов больше не защищает (защита только по id)
        self.meta.add("campaign", "1003", "Demo Dir old", daily_budget=1)
        prop, h = make_prop([rename("1003", "Demo Dir old", "X")])
        self.apply(prop, h, live=False)
        self.assertEqual(self.meta.posts, 0)

    def test_similar_group_and_ad_not_protected_by_name(self):
        self.meta.add("campaign", "1003", "Other", daily_budget=1)
        self.meta.add("adset", "2003", "Demo Dir grp", campaign_id="1003")
        self.meta.add("ad", "3003", "demo\u00a0dir ad", campaign_id="1003", adset_id="2003")
        for act in (rename("2003", "Demo Dir grp", "X", obj="adset"),
                    rename("3003", "demo\u00a0dir ad", "X", obj="ad")):
            with self.subTest(oid=act["object_id"]):
                prop, h = make_prop([act])
                self.apply(prop, h, live=False)
        self.assertEqual(self.meta.posts, 0)

    def test_children_of_similar_campaign_not_protected_by_name(self):
        self.meta.add("campaign", "1003", "Demo Dir old", daily_budget=1)
        self.meta.add("adset", "2003", "Plain", campaign_id="1003")
        prop, h = make_prop([rename("2003", "Plain", "X", obj="adset")])
        self.apply(prop, h, live=False)
        self.assertEqual(self.meta.posts, 0)

    def test_unrelated_campaign_still_allowed(self):
        self.meta.add("campaign", "1003", "Other", daily_budget=1)
        prop, h = make_prop([rename("1003", "Other", "Other2")])
        self.apply(prop, h)
        self.assertEqual(self.meta.objs["1003"]["name"], "Other2")

    def test_config_json_protected_has_bravo_main_and_ids(self):
        cfg = load_config(os.path.join(REPO, "config.example.json"))
        prot = cfg["clients"]["stretch"]["protected"]
        self.assertEqual([(p["name"], p["id"]) for p in prot],
                         [("Main Camp", "900000000000000001"),
                          ("Bravo Main", "900000000000000002")])


# ---------- пункт 3: один кабинет у двух клиентов ----------

class Fix3(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)

    def client(self, acc):
        return {"account": acc, "mode": "full", "protected": [], **etalon_keys([]),
                "budget_caps": {}, "preflight": {}}

    def load(self, clients):
        cfg = cli_make_cfg()
        cfg["clients"] = clients
        path = os.path.join(self.dir, "config.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False)
        return load_config(path)

    def test_two_clients_same_account_refused(self):
        with self.assertRaisesRegex(Refusal, "кабинет"):
            self.load({"a": self.client("act_111"), "b": self.client("act_111")})

    def test_same_account_compared_by_digits(self):
        with self.assertRaisesRegex(Refusal, "кабинет"):
            self.load({"a": self.client("act_0111"), "b": self.client("act_111")})

    def test_distinct_accounts_ok(self):
        cfg = self.load({"a": self.client("act_111"), "b": self.client("act_112")})
        self.assertEqual(set(cfg["clients"]), {"a", "b"})


# ---------- пункт 5: хэш файла и подтверждение ----------

class Fix5(CliBase):
    def setUp(self):
        super().setUp()
        self.write_cfg(cli_make_cfg(live=True))

    def file_bytes(self, path):
        with open(path, "rb") as f:
            return f.read()

    def test_load_proposal_sha_is_of_file_bytes(self):
        path = self.write_json("prop.json", cli_make_prop())
        raw = self.file_bytes(path)
        prop, sha = P.load_proposal(path)
        self.assertEqual(sha, hashlib.sha256(raw).hexdigest())
        self.assertEqual(prop["id"], "p1")

    def test_load_proposal_reads_file_once(self):
        path = self.write_json("prop.json", cli_make_prop())
        real_open = open
        calls = []

        def counting(*args, **kwargs):
            calls.append(args[0])
            return real_open(*args, **kwargs)

        with mock.patch("metaexec.proposal.open", counting, create=True):
            P.load_proposal(path)
        self.assertEqual(len(calls), 1)

    def test_reformatting_changes_sha(self):
        path = self.write_json("prop.json", cli_make_prop())
        sha1 = P.load_proposal(path)[1]
        self.write_json("prop.json", cli_make_prop())
        with open(path, "a", encoding="utf-8") as f:
            f.write("\n")
        self.assertNotEqual(P.load_proposal(path)[1], sha1)

    def test_dry_run_prints_confirmation_lines(self):
        path = self.write_json("prop.json", cli_make_prop())
        sha = hashlib.sha256(self.file_bytes(path)).hexdigest()
        self.assertEqual(self.run_cli("apply", path), 0)
        self.assertIn("sha256: " + sha, self.stdout)
        self.assertIn("автор: bot", self.stdout)
        self.assertIn("задача: HON-42", self.stdout)
        self.assertIn("приёмка: не проверялась: нет --paperclip-key-file", self.stdout)
        self.assertNotIn("принял:", self.stdout)
        self.assertIn("файл: " + path, self.stdout)

    def test_live_without_hash_refused_before_token_and_network(self):
        path = self.write_json("prop.json", cli_make_prop())
        self.assertEqual(self.run_cli("apply", path, "--live", token=False), 3)
        self.assertIn("--hash", self.stderr)
        self.assertEqual(self.opener.requests, [])
        self.assertEqual(self.meta.objs["1001"]["name"], "Camp A")

    def test_live_wrong_hash_refused(self):
        path = self.write_json("prop.json", cli_make_prop())
        self.assertEqual(self.run_cli("apply", path, "--live", "--hash", "0" * 64), 3)
        self.assertIn("не совпадает", self.stderr)
        self.assertEqual(self.posts(), [])
        self.assertEqual(self.meta.objs["1001"]["name"], "Camp A")

    def test_live_right_hash_writes(self):
        path = self.write_json("prop.json", cli_make_prop())
        sha = hashlib.sha256(self.file_bytes(path)).hexdigest()
        self.assertEqual(self.run_live(path), 0)
        self.assertEqual(self.meta.objs["1001"]["name"], "Camp A2")

    def test_file_swapped_after_dry_run_refused(self):
        path = self.write_json("prop.json", cli_make_prop())
        sha = hashlib.sha256(self.file_bytes(path)).hexdigest()
        self.assertEqual(self.run_cli("apply", path), 0)
        swapped = cli_make_prop()
        swapped["actions"][0]["to"] = "Zzz"
        self.write_json("prop.json", swapped)
        self.assertEqual(self.run_cli("apply", path, "--live", "--hash", sha), 3)
        self.assertIn("не совпадает", self.stderr)
        self.assertEqual(self.posts(), [])
        self.assertEqual(self.meta.objs["1001"]["name"], "Camp A")


# ---------- пункт 9: имена ----------

class Fix9(Base):
    def test_bad_chars_detects_forbidden_categories(self):
        N = _names()
        for s in ("a\u200bb", "a\u202eb", "a\u2028b", "a\u2029b", "a\tb", "a\u00a0b",
                  "a\ue000b", "a\u0378b", "a\ud800b"):
            with self.subTest(s=repr(s)):
                self.assertTrue(N.bad_chars(s))

    def test_bad_chars_allows_plain_names(self):
        N = _names()
        for s in ("Demo Dir", "Демо Дир", "a  b", "Camp-1_x"):
            with self.subTest(s=s):
                self.assertFalse(N.bad_chars(s))

    def test_norm(self):
        N = _names()
        self.assertEqual(N.norm("  Demo\u00a0\u00a0DIR\u200b "), "demo dir")
        self.assertEqual(N.norm("Ｄｅｍｏ Dir"), "demo dir")
        self.assertEqual(N.norm("A\u2028B"), "a b")

    def test_similar_true(self):
        N = _names()
        for prot, cand in (("Demo Dir", "Demo Dir old"), ("Demo Dir", "Demo\u00a0Dir"),
                           ("Demo Dir", "Dеmо Dir"), ("Demo Dir", "DEMO-DIR"),
                           ("Demo Dir", "Dem0 D1r"), ("Demo Dir", "DemoDir"),
                           ("Demo Dir", "Demo_Dir"), ("Demo Dir", "XX | Demo | Dir 2"),
                           ("Demo Dir", "Demo\u2800Dir"), ("Bravo Demo", "Bravo Demo2")):
            with self.subTest(prot=prot, cand=cand):
                self.assertTrue(N.similar(prot, cand))

    def test_similar_false(self):
        N = _names()
        for prot, cand in (("Demo Dir", "Demo grp"), ("Demo Dir", "Bravo Demo"),
                           ("Camp A", "Camp B"), ("Demo Dir", "Deom Dir"),
                           ("Demo Dir", "Demo Grp"), ("Demo Dir", "Demo Dr"),
                           ("Demo Dir", "Demo Digital"), ("Demo Dir", "Demo Direct"),
                           ("Demo Dir", "Demo Di"), ("Demo Dir", "Main Dir"),
                           ("Demo Dir", "Demo"), ("Demo Dir", "Mess Alpha Demo Interests"),
                           ("Demo Dir", "Demo Dirr"), ("Dir Demo", "Demo x Dir"),
                           ("Bravo Demo", "Bravo Alpha Demo"),
                           ("Bravo Demo", "Demo Bravo Broad"),
                           ("Bravo Demo", "Traffic Demo")):
            with self.subTest(prot=prot, cand=cand):
                self.assertFalse(N.similar(prot, cand))

    def test_proposal_bad_chars_refused(self):
        cases = [
            make_prop([create_campaign("Sale\u200b")])[0],
            make_prop([rename("1001", "Camp A", "Demo Dir\u200b\u202e")])[0],
            make_prop([create_adset("Set\u00a0X")])[0],
            make_prop([copy_adset("Copy\u2028X")])[0],
            make_prop([rename()], author="bot\u200b")[0],
            make_prop([rename()], accepted_by="team\u200blead")[0],
        ]
        for prop in cases:
            with self.subTest(prop=prop["actions"]):
                with self.assertRaises(Refusal):
                    P.validate_proposal(prop)

    def test_proposal_from_keeps_nbsp_and_cf_but_not_cc(self):
        P.validate_proposal(make_prop([rename("1001", "Camp\u00a0A", "Camp A2")])[0])
        P.validate_proposal(make_prop([rename("1001", "Camp\u200b A", "Camp A2")])[0])
        with self.assertRaises(Refusal):
            P.validate_proposal(make_prop([rename("1001", "Camp\tA", "Camp A2")])[0])

    def test_rename_to_similar_protected_refused(self):
        prop, h = make_prop([rename("1001", "Camp A", "Demo Dir 2")])
        with self.assertRaises(Refusal):
            self.apply(prop, h)
        self.assertEqual(self.meta.posts, 0)
        self.assertEqual(self.factory.calls, [])

    def test_rename_to_taken_name_refused(self):
        self.meta.add("campaign", "1003", "Sale  X", daily_budget=1)
        prop, h = make_prop([rename("1001", "Camp A", "sale x")])
        with self.assertRaisesRegex(Refusal, "занято"):
            self.apply(prop, h)
        self.assertEqual(self.meta.posts, 0)

    def test_rename_to_name_of_other_type_allowed(self):
        self.meta.add("adset", "2003", "Other2", campaign_id="1001")
        prop, h = make_prop([rename("1001", "Camp A", "Other2")])
        self.apply(prop, h)
        self.assertEqual(self.meta.objs["1001"]["name"], "Other2")

    def test_two_renames_to_same_name_refused(self):
        self.meta.add("campaign", "1003", "Other", daily_budget=1)
        prop, h = make_prop([rename("1001", "Camp A", "Same N"),
                             rename("1003", "Other", "same n")])
        with self.assertRaisesRegex(Refusal, "дубль"):
            self.apply(prop, h)
        self.assertEqual(self.factory.calls, [])

    def test_create_similar_protected_refused(self):
        prop, h = make_prop([create_campaign("Demo Dir B")])
        with self.assertRaises(Refusal):
            self.apply(prop, h)
        self.assertEqual(self.factory.calls, [])

    def test_copy_similar_protected_refused(self):
        prop, h = make_prop([copy_adset("Demo Dir copy", src="500", cid="1001")])
        with self.assertRaises(Refusal):
            self.apply(prop, h)
        self.assertEqual(self.meta.posts, 0)

    def test_create_campaign_taken_by_norm_refused(self):
        prop, h = make_prop([create_campaign("camp a")])
        with self.assertRaisesRegex(Refusal, "занято"):
            self.apply(prop, h)
        self.assertEqual(self.meta.posts, 0)

    def test_create_adset_taken_by_norm_refused(self):
        prop, h = make_prop([create_adset("group a", cid="1001")])
        with self.assertRaisesRegex(Refusal, "занято"):
            self.apply(prop, h)
        self.assertEqual(self.meta.posts, 0)


if __name__ == "__main__":
    unittest.main()
