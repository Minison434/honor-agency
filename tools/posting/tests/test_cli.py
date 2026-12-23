"""Команды CLI: approve без tty, run без --once, check, status, коды выхода."""

import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from contextlib import redirect_stderr

from fakemeta import FakeMeta, Clock, Deps, START_UTC, make_workspace, approve_plan, sha
from posting.cli import main


class CliCase(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="posting-cli-")
        self.addCleanup(shutil.rmtree, self.root, True)
        self.clock = Clock(START_UTC)
        self.meta = FakeMeta(self.clock).start()
        self.addCleanup(self.meta.stop)

    def call(self, argv, tty=False, answer="", **extra):
        deps = Deps(self.meta, self.clock, isatty=lambda: tty,
                    input=lambda prompt="": answer, **extra)
        err = io.StringIO()
        with redirect_stderr(err):
            code = main(["--config", os.path.join(self.root, "config.json")] + argv, deps=deps.d)
        return code, deps.text(), err.getvalue()

    def plan_sha(self):
        with open(os.path.join(self.root, "plan", "plan.json"), "rb") as f:
            return sha(f.read())


class Approve(CliCase):
    def test_no_tty_refused_no_write(self):
        make_workspace(self.root, approve=False)
        code, _, err = self.call(["approve", "--by", "тест"], tty=False)
        self.assertEqual(code, 1)
        self.assertIn("tty", err)
        self.assertFalse(os.path.exists(os.path.join(self.root, "plan", "approve.json")))
        self.assertEqual(self.meta.calls, [])

    def test_tty_right_prefix_writes(self):
        make_workspace(self.root, approve=False)
        code, text, _ = self.call(["approve", "--by", "Оператор"], tty=True,
                                  answer=self.plan_sha()[:8])
        self.assertEqual(code, 0, text)
        with open(os.path.join(self.root, "plan", "approve.json"), encoding="utf-8") as f:
            rec = json.load(f)
        self.assertEqual(set(rec), {"plan_sha256", "approved_at", "approved_by"})
        self.assertEqual(rec["plan_sha256"], self.plan_sha())
        self.assertEqual(rec["approved_by"], "Оператор")

    def test_tty_wrong_prefix_no_write(self):
        make_workspace(self.root, approve=False)
        code, _, _ = self.call(["approve"], tty=True, answer="00000000")
        self.assertEqual(code, 1)
        self.assertFalse(os.path.exists(os.path.join(self.root, "plan", "approve.json")))

    def test_run_never_writes_approval(self):
        make_workspace(self.root, approve=False, live=False)
        self.call(["run", "--once"])
        self.assertFalse(os.path.exists(os.path.join(self.root, "plan", "approve.json")))


class Usage(CliCase):
    def test_run_without_once(self):
        make_workspace(self.root, live=False)
        code, _, err = self.call(["run"])
        self.assertEqual(code, 1)
        self.assertEqual(self.meta.calls, [])


class CheckAndStatus(CliCase):
    def _journal_done(self, sha256, caption_sha256):
        os.makedirs(os.path.join(self.root, "data"), exist_ok=True)
        rec = {"post": "post-1", "platform": "facebook", "event": "done", "object_id": "1",
               "sha256": sha256, "caption_sha256": caption_sha256,
               "ts": "2026-12-22T10:00:00+00:00"}
        with open(os.path.join(self.root, "data", "journal.jsonl"), "w", encoding="utf-8") as f:
            f.write(json.dumps(rec) + "\n")

    def test_check_warns_reused_id_no_write(self):
        make_workspace(self.root, live=False)
        self._journal_done("0" * 64, "1" * 64)
        path = os.path.join(self.root, "data", "journal.jsonl")
        with open(path, "rb") as f:
            before = f.read()
        code, text, _ = self.call(["check"])
        self.assertEqual(code, 0, text)
        self.assertIn("ВНИМАНИЕ: id post-1 уже использован в журнале (facebook), "
                      "этот пост не будет опубликован, дайте новый id", text)
        self.assertNotIn("(instagram)", text)
        with open(path, "rb") as f:
            self.assertEqual(f.read(), before)
        self.assertEqual(self.meta.calls, [])

    def test_check_same_hashes_no_warning(self):
        make_workspace(self.root, live=False)
        with open(os.path.join(self.root, "plan", "plan.json"), encoding="utf-8") as f:
            plan = json.load(f)
        post = plan["posts"][0]
        self._journal_done(post["sha256"], post["caption_sha256"])
        code, text, _ = self.call(["check"])
        self.assertEqual(code, 0)
        self.assertNotIn("уже использован", text)

    def test_check_unreadable_journal_reports_no_crash(self):
        make_workspace(self.root, live=False)
        os.makedirs(os.path.join(self.root, "data"), exist_ok=True)
        with open(os.path.join(self.root, "data", "journal.jsonl"), "w", encoding="utf-8") as f:
            f.write("не json\n")
        code, text, _ = self.call(["check"])
        self.assertEqual(code, 0, text)
        self.assertIn("журнал не читается, проверка повторных id не выполнена", text)
        self.assertEqual(self.meta.calls, [])

    def test_check_prints_posts_no_network(self):
        make_workspace(self.root, live=False)
        code, text, _ = self.call(["check"])
        self.assertEqual(code, 0)
        self.assertIn("post-1", text)
        self.assertIn("утверждение: есть", text)
        self.assertIn(self.plan_sha(), text)
        self.assertEqual(self.meta.calls, [])

    def test_check_mismatch_prints_actual_hash(self):
        make_workspace(self.root, live=False, approve=False)
        approve_plan(self.root, sha_override="f" * 64)
        code, text, _ = self.call(["check"])
        self.assertEqual(code, 0)
        self.assertIn("plan_sha256 фактический", text)
        self.assertIn(self.plan_sha(), text)

    def test_check_bad_plan_exit_1(self):
        make_workspace(self.root, live=False)
        p = os.path.join(self.root, "plan", "post-1.jpg")
        with open(p, "ab") as f:
            f.write(b"x")
        code, _, err = self.call(["check"])
        self.assertEqual(code, 1)

    def test_status_from_journal_no_network(self):
        make_workspace(self.root, live=False)
        self.call(["run", "--once"])
        code, text, _ = self.call(["status"])
        self.assertEqual(code, 0)
        self.assertIn("записей нет", text)
        self.assertEqual(self.meta.calls, [])

    def test_gap_warning(self):
        from fakemeta import make_plan_post
        p1 = make_plan_post(self.root, pid="post-1", time="2026-12-23 10:00")
        p2 = make_plan_post(self.root, pid="post-2", time="2026-12-23 11:00",
                            caption="Другой", tag="b")
        make_workspace(self.root, live=False, posts=[p1, p2])
        code, text, _ = self.call(["check"])
        self.assertEqual(code, 0)
        self.assertIn("ВНИМАНИЕ", text)


class ConfigErrors(CliCase):
    def test_missing_config_exit_1(self):
        code, _, err = self.call(["check"])
        self.assertEqual(code, 1)


if __name__ == "__main__":
    unittest.main()
