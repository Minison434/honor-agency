import contextlib
import hashlib
import io
import json
import os
import re
import sys
import shutil
import tempfile
import unittest
from datetime import datetime, timezone
from unittest import mock

from metaexec import cli
from metaexec.journal import Journal
from tests.fakemeta import FakeMeta, FakeOpener, etalon_keys
from tests.fakepaperclip import (COMPANY_ID, TEAMLEAD_ID, FakePaperclip, accept_comment,
                                 good_comments)

NOW = datetime(2026, 12, 22, 12, 0, tzinfo=timezone.utc)
ACC = "act_1"
TOKEN = "EAATESTSECRETTOKEN0123456789"
PC_KEY = "PCKEY-SECRET-777"


def make_cfg(live=False):
    client = {"account": ACC, "mode": "full", "protected": [], **etalon_keys([]),
              "budget_caps": {}, "preflight": {}}
    obs = dict(client, mode="watch_only", account="act_2")
    return {"api_version": "v23.0", "live": live, "allow_budget": False,
            "daily_limit": 10, "daily_create_limit": 3, "data_dir": "data",
            "approvers": ["teamlead"],
            "paperclip_company_id": COMPANY_ID, "paperclip_teamlead_id": TEAMLEAD_ID,
            "clients": {"acme": client, "obs": obs}}


def make_prop(client="acme", pid="p1", acc=ACC):
    return {"id": pid, "client": client, "account": acc,
            "created": "2026-12-22T10:00:00+00:00", "author": "bot", "issue": "HON-42",
            "accepted": {"by": "teamlead", "at": "2026-12-22T11:00:00+00:00"},
            "reason": "тест", "expected": "тест",
            "actions": [{"type": "rename", "object": "campaign", "object_id": "1001",
                         "from": "Camp A", "to": "Camp A2"}]}


class CliBase(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.meta = FakeMeta("act_1")
        self.meta.add("campaign", "1001", "Camp A", daily_budget=500)
        self.meta.add("adset", "2001", "Group A", campaign_id="1001", daily_budget=300)
        self.opener = FakeOpener(self.meta)
        self.token = os.path.join(self.dir, "token.txt")
        with open(self.token, "w", encoding="utf-8") as f:
            f.write(TOKEN + "\n")
        self.key = os.path.join(self.dir, "paperclip.key")
        with open(self.key, "w", encoding="utf-8") as f:
            f.write(PC_KEY + "\n")
        self.write_cfg(make_cfg())
        Journal(os.path.join(self.dir, "data")).init()

    def write_cfg(self, cfg):
        self.cfg_path = os.path.join(self.dir, "config.json")
        with open(self.cfg_path, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False)

    def write_json(self, name, obj):
        path = os.path.join(self.dir, name)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(obj, f, ensure_ascii=False)
        return path

    def run_cli(self, *args, token=True, now=NOW, pc=None):
        argv = ["--config", self.cfg_path]
        if token:
            argv += ["--token-file", self.token]
        argv += list(args)
        # по умолчанию Paperclip пустой: приёмка не пройдена, сеть не трогаем
        self.pc = pc if pc is not None else FakePaperclip()
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(argv, opener=self.opener, now=now, paperclip_opener=self.pc)
        self.stdout, self.stderr = out.getvalue(), err.getvalue()
        return code

    def run_live(self, path):
        """Живой apply с приёмкой через поддельный Paperclip (принято sha файла)."""
        sha = self.sha_of(path)
        plan = ""
        with open(path, encoding="utf-8") as f:
            creates = any(a["type"] in ("create_campaign", "create_adset", "copy_adset")
                          for a in json.load(f)["actions"])
        if creates and self.run_cli("apply", path) == 0:  # dry-run: план sha256 для --plan-hash
            for line in self.stdout.splitlines():
                if line.startswith("план sha256: "):
                    plan = line[len("план sha256: "):]
        # Для создания и копирования строка приёмки несёт план из dry-run.
        body = "принято sha256:{} plan:{}".format(sha, plan) if plan else None
        pc = FakePaperclip(comments=[accept_comment(sha, body=body)])
        args = ["--plan-hash", plan] if plan else []
        return self.run_cli("apply", path, "--live", "--hash", sha, *args,
                            "--paperclip-key-file", self.key, pc=pc)

    def posts(self):
        return [c for c in self.opener.requests if c[0] == "POST"]

    def sha_of(self, path):
        with open(path, "rb") as f:
            return hashlib.sha256(f.read()).hexdigest()


class ApplyTests(CliBase):
    def test_dry_run_no_post(self):
        path = self.write_json("prop.json", make_prop())
        self.assertEqual(self.run_cli("apply", path), 0)
        self.assertEqual(self.posts(), [])
        self.assertEqual(self.meta.objs["1001"]["name"], "Camp A")
        self.assertIn("план", self.stdout)

    def test_live_with_live_false_refused(self):
        path = self.write_json("prop.json", make_prop())
        opener_calls = len(self.opener.requests)
        self.assertEqual(self.run_live(path), 3)
        self.assertIn("отказ:", self.stderr)
        self.assertEqual(len(self.opener.requests), opener_calls)

    def test_watch_only_apply_refused_without_token_read(self):
        self.write_cfg(make_cfg(live=True))
        path = self.write_json("prop.json", make_prop(client="obs", acc="act_2"))
        argv_token = os.path.join(self.dir, "no-such-token.txt")
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(["--config", self.cfg_path, "--token-file", argv_token,
                             "apply", path, "--live", "--hash", self.sha_of(path)],
                            opener=self.opener, now=NOW)
        self.assertEqual(code, 3)
        self.assertIn("watch_only", err.getvalue())
        self.assertNotIn("no-such-token", err.getvalue())
        self.assertEqual(self.opener.requests, [])

    def test_unknown_client_refused_before_token(self):
        path = self.write_json("prop.json", make_prop(client="nope"))
        missing = os.path.join(self.dir, "no-such-token.txt")
        err = io.StringIO()
        with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
            code = cli.main(["--config", self.cfg_path, "--token-file", missing,
                             "apply", path], opener=self.opener, now=NOW)
        self.assertEqual(code, 3)
        self.assertIn("неизвестный клиент", err.getvalue())

    def test_live_apply_writes_and_token_not_printed(self):
        self.write_cfg(make_cfg(live=True))
        path = self.write_json("prop.json", make_prop())
        self.assertEqual(self.run_live(path), 0)
        self.assertEqual(self.meta.objs["1001"]["name"], "Camp A2")
        self.assertEqual(len(self.posts()), 1)
        self.assertNotIn(TOKEN, self.stdout + self.stderr)
        self.assertNotIn(PC_KEY, self.stdout + self.stderr)
        with open(os.path.join(self.dir, "data", "journal.jsonl"), encoding="utf-8") as f:
            self.assertIn('"accepted_by": "paperclip:HON-42:c-accept-1"', f.read())

    def test_missing_token_file_is_refusal(self):
        path = self.write_json("prop.json", make_prop())
        self.assertEqual(self.run_cli("apply", path, token=False), 3)
        self.assertIn("--token-file", self.stderr)


class CopyAdsetCliTests(CliBase):
    """copy_adset через настоящий Graph и CLI: FakeOpener разбирает вложенные поля формы."""

    def test_live_copy_adset_creates_one_marked_paused_copy(self):
        cfg = make_cfg(live=True)
        cfg["clients"]["acme"].update(etalon_keys(["2001"], budget=1000))
        self.write_cfg(cfg)
        self.meta.objs["1001"]["daily_budget"] = None  # копия: без бюджета на уровне кампании
        prop = make_prop()
        prop["actions"] = [{"type": "copy_adset", "name": "Group A copy",
                            "source_adset_id": "2001", "campaign_id": "1001"}]
        path = self.write_json("prop.json", prop)
        self.assertEqual(self.run_live(path), 0)
        mark = " [mx p1#1 {}]".format(self.sha_of(path)[:8])
        copies = [k for k, v in self.meta.objs.items()
                  if self.meta.kind[k] == "adset" and k != "2001"]
        self.assertEqual(len(copies), 1)
        obj = self.meta.objs[copies[0]]
        self.assertEqual(obj["name"], "Group A copy" + mark)
        self.assertEqual(obj["status"], "PAUSED")
        self.assertEqual(obj["campaign_id"], "1001")
        self.assertEqual(len(self.posts()), 2)


class _OwnerTTY:
    """Терминал владельца для --owner-ok: читает одну строку (как tests.test_approval.OwnerTTY)."""

    def __init__(self, line):
        self.line = line

    def isatty(self):
        return True

    def readline(self):
        return self.line


class _TTYStdin(io.StringIO):
    def isatty(self):
        return True


class RollbackTests(CliBase):
    def test_rollback_dry_run_writes_nothing(self):
        self.write_cfg(make_cfg(live=True))
        path = self.write_json("prop.json", make_prop())
        self.assertEqual(self.run_live(path), 0)
        posts = len(self.posts())
        self.assertEqual(self.run_cli("rollback", "p1#1"), 0)
        self.assertEqual(len(self.posts()), posts)
        self.assertEqual(self.meta.objs["1001"]["name"], "Camp A2")

    def test_rollback_live_restores_name(self):
        cfg = make_cfg(live=True)
        cfg["approvers"] = ["teamlead", "owner"]  # А: откат в live = --plan-hash и --owner-ok
        self.write_cfg(cfg)
        path = self.write_json("prop.json", make_prop())
        self.run_live(path)
        self.assertEqual(self.run_cli("rollback", "p1#1"), 0)
        h = re.search(r"план отката sha256: ([0-9a-f]{64})", self.stdout).group(1)
        out, err = _TTYStdin(), io.StringIO()  # --owner-ok требует tty на stdin и stdout
        argv = ["--config", self.cfg_path, "--token-file", self.token, "rollback", "p1#1",
                "--live", "--plan-hash", h, "--owner-ok"]
        with mock.patch.object(sys, "stdin", _TTYStdin()), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(argv, opener=self.opener, now=NOW, paperclip_opener=FakePaperclip(),
                            tty=_OwnerTTY(h + "\n"))
        self.assertEqual(code, 0, err.getvalue())
        self.assertEqual(self.meta.objs["1001"]["name"], "Camp A")


class PreflightTests(CliBase):
    def test_watch_only_preflight_only_get(self):
        self.meta.add("campaign", "1101", "Obs camp", account="act_2", daily_budget=1)
        self.meta.add("adset", "2101", "Obs grp", account="act_2", campaign_id="1101")
        code = self.run_cli("preflight", "--client", "obs", "--adset", "2101")
        self.assertIn(code, (0, 1, 2))
        self.assertTrue(self.opener.requests)
        self.assertTrue(all(m == "GET" for m, _ in self.opener.requests))

    def test_unknown_client_before_token(self):
        missing = os.path.join(self.dir, "no-such-token.txt")
        err = io.StringIO()
        with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
            code = cli.main(["--config", self.cfg_path, "--token-file", missing,
                             "preflight", "--client", "nope", "--adset", "2001"],
                            opener=self.opener, now=NOW)
        self.assertEqual(code, 3)
        self.assertIn("неизвестный клиент", err.getvalue())

    def test_bad_expect_refused(self):
        path = self.write_json("expect.json", {"domain": "x", "lol": 1})
        self.assertEqual(self.run_cli("preflight", "--client", "acme", "--adset", "2001",
                                      "--expect", path), 3)
        self.assertIn("лишние ключи", self.stderr)


class SverkaTests(CliBase):
    def write_csv(self, rows):
        path = os.path.join(self.dir, "act.csv")
        with open(path, "w", encoding="utf-8", newline="") as f:
            f.write("event_time,event_type,object_id,actor_name\n")
            for r in rows:
                f.write(r + "\n")
        return path

    def test_empty_is_zero(self):
        path = self.write_csv([])
        self.assertEqual(self.run_cli("sverka", "--client", "acme", "--activities", path,
                                      token=False), 0)

    def test_outside_journal_is_one(self):
        path = self.write_csv(["2026-12-22T10:00:00+0000,update,1001,Vasya"])
        self.assertEqual(self.run_cli("sverka", "--client", "acme", "--activities", path,
                                      token=False), 1)
        self.assertIn("1001", self.stdout)

    def test_no_network_no_token(self):
        path = self.write_csv([])
        with mock.patch.object(cli, "_graph_factory", side_effect=AssertionError):
            self.assertEqual(self.run_cli("sverka", "--client", "acme", "--activities", path,
                                          token=False), 0)
        self.assertEqual(self.opener.requests, [])


class ErrorTests(CliBase):
    def test_unexpected_exception_hides_message(self):
        path = self.write_json("prop.json", make_prop())
        with mock.patch.object(cli, "_run_write", side_effect=RuntimeError("секрет-сообщение")):
            code = self.run_cli("apply", path)
        self.assertEqual(code, 3)
        self.assertEqual(self.stderr, "внутренняя ошибка: RuntimeError\n")
        self.assertNotIn("Traceback", self.stderr)

    def test_argparse_error_is_three(self):
        self.assertEqual(self.run_cli("bogus", token=False), 3)

    def test_no_token_in_output_on_refusal(self):
        path = self.write_json("prop.json", make_prop())
        self.run_live(path)
        self.assertNotIn(TOKEN, self.stdout + self.stderr)


if __name__ == "__main__":
    unittest.main()
