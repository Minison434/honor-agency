"""Проба замены (metaexec.probe) на fakemeta: успех, без объявлений, предохранители, чужой путь."""
import contextlib
import io
import os
import shutil
import tempfile
import unittest
from unittest import mock

import json

from metaexec import probe as PB
from metaexec import replace as R
from metaexec.errors import Refusal
from tests.fakemeta import FakeFactory
from tests.test_config import base_cfg
from tests.test_replace import FakeTime, rworld

ACC = "act_1"
CAMP = "1005"
ADSET = "2100"
TOKEN = "EAATESTSECRETTOKEN0123456789"


def tmeta(name="TEST Probe", status="PAUSED", ads=True):
    m = rworld()
    m.objs[CAMP]["name"] = name
    m.objs[CAMP]["status"] = status
    m.objs[CAMP]["effective_status"] = status
    if not ads:
        for oid in [o for o in list(m.objs) if m.kind[o] == "ad" and
                    m.objs[o].get("adset_id") == ADSET]:
            del m.objs[oid]
            del m.kind[oid]
    return m


class ProbeBase(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.token = os.path.join(self.dir, "token.txt")
        with open(self.token, "w", encoding="utf-8") as f:
            f.write(TOKEN + "\n")
        self.work = os.path.join(self.dir, "work")
        self.real_data = os.path.join(self.dir, "real-data")
        self.cfg_path = self.write_real_config()

    def write_real_config(self, test_accounts=(ACC,), protected_ids=()):
        cfg = base_cfg()
        cfg["data_dir"] = self.real_data
        cfg["test_accounts"] = list(test_accounts)
        cfg["clients"]["acme"]["protected"] = [{"name": "Adset {}".format(i), "id": str(i)}
                                              for i in protected_ids]
        path = os.path.join(self.dir, "config.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(cfg, f)
        return path

    def run_probe(self, meta, adset=ADSET, campaign=CAMP):
        factory = FakeFactory(meta)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = PB.run_probe(self.cfg_path, self.token, ACC, campaign, adset, self.work,
                                graph_factory=factory, sleep=FakeTime().sleep, now=PB.datetime(
                                    2026, 12, 22, 12, 0, tzinfo=PB.timezone.utc))
        with open(os.path.join(self.work, PB.LOG_NAME), encoding="utf-8") as f:
            log = f.read()
        return code, log

    def posts(self, meta):
        return [c for c in meta.calls if c[0] == "POST"]


class CrashAfterCopyJournal(PB._ProbeJournal):
    """Сбой (не обрыв) сразу после записи replace_copied: проверка отката по журналу."""

    def append(self, rec):
        super().append(rec)
        if rec.get("type") == R.TYPE and rec.get("event") == "replace_copied":
            raise RuntimeError("сбой после копии")


class CopyCrashTests(ProbeBase):
    def test_crash_after_copy_rolls_back_copy_and_keeps_old_status(self):
        meta = tmeta()
        with mock.patch.object(PB, "_ProbeJournal", CrashAfterCopyJournal):
            code, log = self.run_probe(meta)
        self.assertEqual(code, 1, log)
        self.assertIn("ИТОГ: FAIL: внутренняя ошибка: RuntimeError", log)
        new = [o for o in meta.objs if meta.kind[o] == "adset"
               and meta.objs[o].get("source_adset_id") == ADSET]
        self.assertEqual(len(new), 1)
        self.assertEqual(meta.objs[new[0]]["status"], "PAUSED")
        self.assertEqual(meta.objs[ADSET]["status"], "ACTIVE")  # исходный status
        self.assertEqual(meta.objs[CAMP]["status"], "PAUSED")


class SuccessTests(ProbeBase):
    def test_replace_path_ok_and_rollback(self):
        meta = tmeta()
        code, log = self.run_probe(meta)
        self.assertEqual(code, 0, log)
        self.assertIn("ИТОГ: OK", log)
        self.assertNotIn("TOKEN", log)
        self.assertNotIn(TOKEN, log)
        self.assertIn("прогон run1", log)
        self.assertIn("прогон run2", log)
        self.assertIn("обрыв имитирован", log)
        self.assertIn("attribution_spec", log)
        new = [o for o in meta.objs if meta.kind[o] == "adset"
               and meta.objs[o].get("source_adset_id") == ADSET]
        self.assertEqual(len(new), 2)  # по копии на прогон, обе на паузе
        for n in new:
            self.assertEqual(meta.objs[n]["status"], "PAUSED")
        self.assertEqual(meta.objs[ADSET]["status"], "ACTIVE")  # исходный status
        self.assertEqual(meta.objs[CAMP]["status"], "PAUSED")   # кампания не писалась
        for c in self.posts(meta):
            self.assertNotEqual(c[1], CAMP)

    def test_no_ads_refused_before_any_post(self):
        meta = tmeta(ads=False)
        code, log = self.run_probe(meta)
        self.assertEqual(code, 1, log)
        self.assertIn("нет объявлений", log)
        self.assertEqual(self.posts(meta), [])


class GuardTests(ProbeBase):
    def test_campaign_not_test_is_zero_posts(self):
        meta = tmeta(name="Camp R")
        code, log = self.run_probe(meta)
        self.assertEqual(code, 1)
        self.assertIn("ИТОГ: FAIL", log)
        self.assertEqual(self.posts(meta), [])

    def test_campaign_not_paused_is_zero_posts(self):
        meta = tmeta(status="ACTIVE")
        code, log = self.run_probe(meta)
        self.assertEqual(code, 1)
        self.assertEqual(self.posts(meta), [])

    def test_foreign_group_path_refused(self):
        meta = tmeta()
        meta.add("adset", "7777", "Other", campaign_id="1001", daily_budget=300)
        guard = PB.Guard(FakeFactory(meta)(True), ACC, CAMP)
        gg = PB.GuardedGraph(FakeFactory(meta)(True), guard)
        with self.assertRaises(Refusal):
            gg.post("7777", {"status": "ACTIVE"})
        self.assertEqual(self.posts(meta), [])

    def test_campaign_and_account_paths_refused(self):
        meta = tmeta()
        guard = PB.Guard(FakeFactory(meta)(True), ACC, CAMP)
        gg = PB.GuardedGraph(FakeFactory(meta)(True), guard)
        for path in (CAMP, "act_1", "5001/ads/x"):
            with self.assertRaises(Refusal):
                gg.post(path, {"status": "ACTIVE"})
        self.assertEqual(self.posts(meta), [])

    def test_copies_path_of_own_group_allowed(self):
        meta = tmeta()
        guard = PB.Guard(FakeFactory(meta)(True), ACC, CAMP)
        gg = PB.GuardedGraph(FakeFactory(meta)(True), guard)
        guard.guard_post(ADSET + "/copies", {"campaign_id": CAMP})
        with self.assertRaises(Refusal):
            guard.guard_post(ADSET + "/copies", {"campaign_id": "1001"})
        self.assertIsNotNone(gg)

    def test_bad_args_refused_without_workdir(self):
        with self.assertRaises(Refusal):
            PB.run_probe(self.cfg_path, self.token, "acc_1", CAMP, ADSET, self.work)
        self.assertFalse(os.path.exists(self.work))

    def test_workdir_must_be_new_empty(self):
        os.mkdir(self.work)
        with open(os.path.join(self.work, "x"), "w", encoding="utf-8") as f:
            f.write("x")
        with self.assertRaises(Refusal):
            PB.run_probe(self.cfg_path, self.token, ACC, CAMP, ADSET, self.work)


class ConfigGateTests(ProbeBase):
    def test_account_not_in_test_accounts_refused_before_token_and_network(self):
        self.cfg_path = self.write_real_config(test_accounts=())
        missing_token = os.path.join(self.dir, "no-such-token.txt")
        with self.assertRaises(Refusal) as cm:
            PB.run_probe(self.cfg_path, missing_token, ACC, CAMP, ADSET, self.work)
        self.assertIn("test_accounts", str(cm.exception))
        self.assertFalse(os.path.exists(self.work))

    def test_stop_file_of_real_data_dir_zero_posts(self):
        meta = tmeta()
        os.makedirs(self.real_data)
        with open(os.path.join(self.real_data, "STOP"), "w", encoding="utf-8") as f:
            f.write("stop")
        code, log = self.run_probe(meta, campaign=CAMP)
        self.assertEqual(code, 1, log)
        self.assertIn("STOP-файл", log)
        self.assertEqual(self.posts(meta), [])

    def test_protected_group_from_real_config_is_not_touched(self):
        self.cfg_path = self.write_real_config(protected_ids=[ADSET])
        meta = tmeta()
        code, log = self.run_probe(meta)
        self.assertEqual(code, 1, log)
        self.assertEqual(self.posts(meta), [])

    def test_campaign_lost_after_activation_pauses_only_own_new(self):
        class G:
            def __init__(self):
                self.camp, self.posts = "PAUSED", []

            def get(self, path, params=None):
                if path == CAMP:
                    return {"id": CAMP, "account_id": "1", "name": "TEST c", "status": self.camp}
                return {"id": path, "account_id": "1", "campaign_id": CAMP, "name": "g"}

            def post(self, path, params=None):
                self.posts.append(path)
                if path == "2101":
                    self.camp = "ACTIVE"
                return {"success": True}

        g = G()
        gg = PB.GuardedGraph(g, PB.Guard(g, ACC, CAMP))
        with self.assertRaises(PB.CampaignLost):
            gg.post("2101", {"status": "ACTIVE"})
        self.assertEqual(g.posts, ["2101"])

    def test_campaign_lost_allows_only_own_new_pause(self):
        meta = tmeta()
        guard = PB.Guard(FakeFactory(meta)(True), ACC, CAMP)
        meta.add("adset", "2101", "Own new", campaign_id=CAMP, daily_budget=300)
        meta.objs[CAMP]["status"] = "ACTIVE"
        guard.own_new = "2101"
        with self.assertRaises(PB.CampaignLost):
            guard.guard_post(ADSET, {"status": "ACTIVE"})
        with self.assertRaises(PB.CampaignLost):
            guard.guard_post(ADSET, {"status": "PAUSED"})  # чужая группа: не разрешено
        guard.guard_post("2101", {"status": "PAUSED"})  # своя новая: пауза разрешена
        with self.assertRaises(PB.CampaignLost):
            guard.guard_post("2101", {"status": "ACTIVE"})
        self.assertEqual(self.posts(meta), [])


if __name__ == "__main__":
    unittest.main()
