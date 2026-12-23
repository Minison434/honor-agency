"""Разовый клиент (type one_off): config, срок доступа, токен из config, откат после срока."""
import copy
import json
import os
import shutil
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

from metaexec import cli
from metaexec.config import load_config, require_writable
from metaexec.errors import Refusal
from metaexec.journal import Journal
from tests.test_cli import CliBase, TOKEN, make_cfg as cli_make_cfg
from tests.test_config import ConfigTestBase, base_cfg
from tests.test_executor import Base, NOW, make_prop, rename

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
UNTIL_TEXT = "2027-01-05T23:59:00+02:00"
UNTIL = datetime(2027, 1, 5, 21, 59, 0, tzinfo=timezone.utc)
ONE_OFF = {"type": "one_off", "access_until": UNTIL_TEXT}


def one_off_acme(cfg, token_file="tokens/razovy1.token"):
    cfg["clients"]["acme"].update(ONE_OFF, token_file=token_file)
    return cfg


class OneOffConfigTests(ConfigTestBase):
    def load(self, fn):
        cfg = base_cfg()
        fn(cfg)
        return load_config(self.write(cfg))

    def acme(self, cfg):
        return cfg["clients"]["acme"]

    def valid(self, cfg):
        self.acme(cfg).update(ONE_OFF, token_file="tokens/a.token")

    def test_valid_one_off_loads(self):
        cfg = self.load(self.valid)
        self.assertEqual(cfg["clients"]["acme"]["token_file"],
                         os.path.join(self.dir, "tokens", "a.token"))

    def test_absolute_token_file_kept(self):
        path = os.path.join(self.dir, "x.token")
        cfg = self.load(lambda c: self.acme(c).update(ONE_OFF, token_file=path))
        self.assertEqual(cfg["clients"]["acme"]["token_file"], path)

    def test_type_other_than_one_off_refused(self):
        def fn(c):
            self.acme(c).update(ONE_OFF, token_file="t", type="daily")
        with self.assertRaises(Refusal):
            self.load(fn)

    def test_one_off_without_access_until_refused(self):
        def fn(c):
            self.acme(c).update(type="one_off", token_file="t")
        with self.assertRaises(Refusal):
            self.load(fn)

    def test_one_off_without_token_file_refused(self):
        def fn(c):
            self.acme(c).update(type="one_off", access_until=UNTIL_TEXT)
        with self.assertRaises(Refusal):
            self.load(fn)

    def test_one_off_empty_token_file_refused(self):
        def fn(c):
            self.acme(c).update(ONE_OFF, token_file="")
        with self.assertRaises(Refusal):
            self.load(fn)

    def test_access_until_without_timezone_refused(self):
        def fn(c):
            self.acme(c).update(ONE_OFF, token_file="t", access_until="2027-01-05T23:59:00")
        with self.assertRaises(Refusal):
            self.load(fn)

    def test_access_until_garbage_refused(self):
        def fn(c):
            self.acme(c).update(ONE_OFF, token_file="t", access_until="завтра")
        with self.assertRaises(Refusal):
            self.load(fn)

    def test_access_until_without_type_refused(self):
        def fn(c):
            self.acme(c).update(access_until=UNTIL_TEXT)
        with self.assertRaises(Refusal):
            self.load(fn)

    def test_token_file_without_type_refused(self):
        def fn(c):
            self.acme(c).update(token_file="t")
        with self.assertRaises(Refusal):
            self.load(fn)

    def test_same_token_file_for_two_one_off_refused(self):
        def fn(c):
            self.acme(c).update(ONE_OFF, token_file="tokens/same.token")
            wat = c["clients"]["wat"]
            wat.update(ONE_OFF, token_file="./tokens/../tokens/same.token", account="act_3")
        with self.assertRaises(Refusal):
            self.load(fn)

    def test_example_config_loads(self):
        cfg = load_config(os.path.join(ROOT, "config.razovy.example.json"))
        c = cfg["clients"]["razovy1"]
        self.assertEqual(c["type"], "one_off")
        self.assertEqual(c["access_until"], UNTIL_TEXT)
        self.assertEqual(c["token_file"], os.path.join(ROOT, "tokens", "razovy1.token"))
        self.assertEqual(c["mode"], "full")
        self.assertEqual(cfg["daily_create_limit"], 0)


class RequireWritableOneOffTests(unittest.TestCase):
    def cfg(self):
        return one_off_acme(base_cfg(), token_file="/x/t")

    def test_before_expiry_ok(self):
        self.assertEqual(require_writable(self.cfg(), "acme", "act_1", UNTIL - timedelta(seconds=1))["mode"],
                         "full")

    def test_at_expiry_refused(self):
        with self.assertRaises(Refusal) as ctx:
            require_writable(self.cfg(), "acme", "act_1", UNTIL)
        self.assertIn("закончился", str(ctx.exception))

    def test_normal_client_unaffected_by_time(self):
        self.assertEqual(require_writable(base_cfg(), "acme", "act_1", UNTIL + timedelta(days=9))["mode"],
                         "full")


class OneOffExecutorTests(Base):
    def setUp(self):
        super().setUp()
        self.cfg = one_off_acme(self.cfg, token_file=os.path.join(self.dir, "z.token"))
        self.after = UNTIL + timedelta(seconds=1)

    def assertNoCall(self):
        self.assertEqual(self.factory.calls, [])
        self.assertEqual(self.meta.posts, 0)

    def test_expired_dry_run_refused(self):
        prop, h = make_prop([rename()])
        with self.assertRaises(Refusal):
            self.apply(prop, h, live=False, now=self.after)
        self.assertNoCall()

    def test_expired_live_refused_no_graph(self):
        prop, h = make_prop([rename()])
        with self.assertRaises(Refusal):
            self.apply(prop, h, live=True, now=self.after, plan_hash=None)
        self.assertNoCall()
        self.assertEqual(self.events("p1#1"), [])

    def test_one_second_before_expiry_rename_passes(self):
        prop, h = make_prop([rename()])
        self.apply(prop, h, live=True, now=UNTIL - timedelta(seconds=1))
        self.assertIn("done", [r.get("event") for r in self.events("p1#1")])

    def test_rollback_after_expiry_refused(self):
        prop, h = make_prop([rename()])
        self.apply(prop, h, live=True, now=NOW)
        posts = self.meta.posts
        with self.assertRaises(Refusal):
            self.rollback("p1#1", live=True, now=self.after)
        self.assertEqual(self.meta.posts, posts)
        self.assertNotIn("rollback_done", [r.get("event") for r in self.events("p1#1")])


class OneOffCliTests(CliBase):
    def setUp(self):
        super().setUp()
        cfg = cli_make_cfg()
        cfg["clients"]["acme"].update(ONE_OFF, token_file=self.token)
        self.write_cfg(cfg)
        self.path = self.write_json("prop.json", make_prop([rename()])[0])

    def test_one_off_with_token_file_flag_refused(self):
        self.assertEqual(self.run_cli("apply", self.path), 3)
        self.assertIn("--token-file", self.stderr)
        self.assertNotIn(TOKEN, self.stderr + self.stdout)

    def test_one_off_without_flag_uses_config_token(self):
        seen = []
        real = cli._graph_factory

        def spy(cfg, token_file, opener):
            seen.append(token_file)
            return real(cfg, token_file, opener)

        with mock.patch.object(cli, "_graph_factory", side_effect=spy):
            self.assertEqual(self.run_cli("apply", self.path, token=False), 0)
        self.assertEqual(seen, [self.token])

    def test_rollback_one_off_with_flag_refused(self):
        Journal(os.path.join(self.dir, "data")).append({
            "ts": "2026-12-20T10:00:00+00:00", "event": "done", "action_id": "old#1",
            "proposal": "old", "hash": "h", "client": "acme", "account": ACC_ONE,
            "author": "bot", "accepted_by": "teamlead", "type": "rename", "object": "campaign",
            "object_id": "1001", "before": None, "request": None, "response": None,
            "after": None, "note": ""})
        self.assertEqual(self.run_cli("rollback", "old#1"), 3)
        self.assertIn("--token-file", self.stderr)
        self.assertNotIn(TOKEN, self.stderr + self.stdout)


class OneOffReadAfterExpiryTests(CliBase):
    """После срока чтение из Meta закрыто; локальные sverka работает."""
    AFTER = datetime(2027, 1, 6, 12, 0, tzinfo=timezone.utc)

    def setUp(self):
        super().setUp()
        self.cfg = cli_make_cfg()
        self.cfg["clients"]["acme"].update(ONE_OFF, token_file=self.token)
        self.write_cfg(self.cfg)

    def test_preflight_after_expiry_refused_before_token_and_requests(self):
        missing = os.path.join(self.dir, "no-such-token.txt")
        self.cfg["clients"]["acme"]["token_file"] = missing
        self.write_cfg(self.cfg)
        self.assertEqual(self.run_cli("preflight", "--client", "acme", "--adset", "2001",
                                      token=False, now=self.AFTER), 3)
        self.assertIn("чтение из Meta запрещено", self.stderr)
        self.assertIn(UNTIL_TEXT, self.stderr)
        self.assertEqual(self.opener.requests, [])

    def test_preflight_after_expiry_with_token_flag_refused(self):
        self.assertEqual(self.run_cli("preflight", "--client", "acme", "--adset", "2001",
                                      token=True, now=self.AFTER), 3)
        self.assertEqual(self.opener.requests, [])
        self.assertNotIn(TOKEN, self.stderr + self.stdout)

    def test_preflight_before_expiry_passes(self):
        code = self.run_cli("preflight", "--client", "acme", "--adset", "2001", token=False)
        self.assertIn(code, (0, 1, 2))
        self.assertTrue(self.opener.requests)
        self.assertTrue(all(m == "GET" for m, _ in self.opener.requests))

    def test_sverka_after_expiry_works_without_network(self):
        path = os.path.join(self.dir, "act.csv")
        with open(path, "w", encoding="utf-8", newline="") as f:
            f.write("event_time,event_type,object_id,actor_name\n")
        with mock.patch.object(cli, "_graph_factory", side_effect=AssertionError):
            self.assertEqual(self.run_cli("sverka", "--client", "acme", "--activities", path,
                                          token=False, now=self.AFTER), 0)
        self.assertEqual(self.opener.requests, [])


ACC_ONE = "act_1"

if __name__ == "__main__":
    unittest.main()
