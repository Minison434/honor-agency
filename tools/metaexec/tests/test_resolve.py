import contextlib
import io
import json
import os
import shutil
import tempfile
import unittest
from datetime import timedelta
from unittest import mock

from metaexec import cli
from metaexec.errors import Refusal
from metaexec.executor import resolve
from metaexec.journal import Journal
from tests.fakemeta import FakeOpener
from tests.test_cli import make_cfg as cli_make_cfg
from tests.test_executor import (ACC, NOW, Base, create_campaign, make_prop, pause,
                                 rename, world)

HASH_BAD = "0" * 64


class ResolveBase(Base):
    def resolve(self, aid="p1#1", as_="failed", reason="проверено в Ads Manager",
                h=None, now=NOW):
        return resolve(aid, as_, reason, h if h is not None else self.h,
                       self.cfg, self.journal, now, out=self.out)

    def count(self):
        return len(self.journal.records())

    def stuck_create(self, pid="p1", name="Camp X"):
        """create_campaign: объект создан и записан (created с response), дальше сбой."""
        prop, h = make_prop([create_campaign(name=name)], pid=pid)
        self.meta.fail_get_after_post()
        with self.assertRaises(Refusal):
            self.apply(prop, h)
        self.h = h
        return prop, h

    def lost_create(self, pid="p1", name="Camp X"):
        """create_campaign: обрыв до ответа, сверка дала unknown."""
        prop, h = make_prop([create_campaign(name=name)], pid=pid)
        self.meta.arm(definitive=False, applied=False)
        with self.assertRaises(Refusal):
            self.apply(prop, h)
        with self.assertRaisesRegex(Refusal, "неизвестно"):
            self.apply(prop, h, now=NOW + timedelta(minutes=11))
        self.h = h
        return prop, h

    def seed(self, aid, events, h="seedhash", pid="seed", obj_id=None, response=None,
             typ="create_campaign"):
        for ev in events:
            rec = {"ts": "2026-12-22T10:00:00+00:00", "event": ev, "action_id": aid,
                   "proposal": pid, "hash": h, "client": "acme", "account": ACC,
                   "author": "bot", "accepted_by": "teamlead", "type": typ,
                   "object": "campaign", "object_id": obj_id, "before": None,
                   "request": None, "response": response if ev == "created" else None,
                   "after": None, "note": ""}
            self.journal.append(rec)
        self.h = h

    def last(self):
        return self.journal.records()[-1]


class RefusalTests(ResolveBase):
    def test_action_not_found(self):
        self.stuck_create()
        n = self.count()
        with self.assertRaisesRegex(Refusal, "не найдено"):
            self.resolve(aid="p9#1")
        self.assertEqual(self.count(), n)

    def test_as_must_be_done_or_failed(self):
        self.stuck_create()
        n = self.count()
        with self.assertRaisesRegex(Refusal, "--as"):
            self.resolve(as_="resolved_done")
        self.assertEqual(self.count(), n)

    def test_reason_empty_after_strip(self):
        self.stuck_create()
        n = self.count()
        with self.assertRaisesRegex(Refusal, "пустой"):
            self.resolve(reason="   \t ")
        self.assertEqual(self.count(), n)

    def test_reason_required(self):
        self.stuck_create()
        n = self.count()
        with self.assertRaisesRegex(Refusal, "--reason"):
            self.resolve(reason=None)
        self.assertEqual(self.count(), n)

    def test_reason_too_long(self):
        self.stuck_create()
        n = self.count()
        with self.assertRaisesRegex(Refusal, "длиннее 500"):
            self.resolve(reason="а" * 501)
        self.assertEqual(self.count(), n)

    def test_reason_500_is_ok(self):
        self.stuck_create()
        self.resolve(reason="а" * 500)
        self.assertEqual(self.last()["note"], "а" * 500)

    def test_reason_bad_chars(self):
        self.stuck_create()
        n = self.count()
        with self.assertRaisesRegex(Refusal, "запрещённые символы"):
            self.resolve(reason="ок\u200bно")
        self.assertEqual(self.count(), n)

    def test_hash_mismatch(self):
        self.stuck_create()
        n = self.count()
        with self.assertRaisesRegex(Refusal, "--hash"):
            self.resolve(h=HASH_BAD)
        self.assertEqual(self.count(), n)

    def test_done_present_refused(self):
        prop, h = make_prop([rename()])
        self.apply(prop, h)
        n = self.count()
        with self.assertRaisesRegex(Refusal, "уже завершено"):
            self.resolve(aid="p1#1", h=h)
        self.assertEqual(self.count(), n)

    def test_failed_present_refused(self):
        self.seed("p1#1", ["intent", "failed"], h="hh", pid="p1")
        n = self.count()
        with self.assertRaisesRegex(Refusal, "уже завершено"):
            self.resolve(aid="p1#1", h="hh")
        self.assertEqual(self.count(), n)

    def test_rollback_present_refused(self):
        self.seed("p1#1", ["intent", "done", "rollback_intent", "rollback_done"], h="hh",
                  pid="p1")
        n = self.count()
        with self.assertRaises(Refusal):
            self.resolve(aid="p1#1", h="hh")
        self.assertEqual(self.count(), n)

    def test_rollback_without_done_refused(self):
        self.seed("p1#1", ["intent", "rollback_intent"], h="hh", pid="p1")
        n = self.count()
        with self.assertRaisesRegex(Refusal, "откат"):
            self.resolve(aid="p1#1", h="hh")
        self.assertEqual(self.count(), n)

    def test_already_resolved_refused(self):
        self.stuck_create()
        self.resolve()
        n = self.count()
        with self.assertRaisesRegex(Refusal, "уже закрыто"):
            self.resolve()
        self.assertEqual(self.count(), n)

    def test_nothing_to_close_refused(self):
        self.seed("p1#1", ["pending_only"], h="hh", pid="p1")
        n = self.count()
        with self.assertRaisesRegex(Refusal, "закрывать нечего"):
            self.resolve(aid="p1#1", h="hh")
        self.assertEqual(self.count(), n)

    def test_not_initialized_refused(self):
        other = Journal(os.path.join(self.dir, "fresh"))
        with self.assertRaisesRegex(Refusal, "не инициализирован"):
            resolve("p1#1", "failed", "причина", "hh", self.cfg, other, NOW, out=self.out)
        self.assertFalse(os.path.exists(other.path))
        self.assertFalse(os.path.exists(other.head_path))

    def test_corrupt_head_refused(self):
        self.stuck_create()
        with open(self.journal.head_path, "w", encoding="utf-8") as f:
            json.dump({"count": 99, "last": "x"}, f)
        with self.assertRaisesRegex(Refusal, "повреждён"):
            self.resolve()

    def test_lock_busy_refused(self):
        self.stuck_create()
        n = self.count()
        from metaexec.journal import Journal  # другой экземпляр держит замок: свой повторный вход разрешён
        other = Journal(self.journal.data_dir)
        with other.lock():
            with self.assertRaisesRegex(Refusal, "занят"):
                self.resolve()
        self.assertEqual(self.count(), n)


class ResolveWriteTests(ResolveBase):
    def test_unknown_writes_one_resolved_line(self):
        self.lost_create()
        n = self.count()
        posts = self.meta.posts
        self.lines.clear()
        self.resolve(as_="failed", reason="  нет объекта в кабинете  ")
        self.assertEqual(self.count(), n + 1)
        rec = self.last()
        self.assertEqual(rec["event"], "resolved_failed")
        self.assertEqual(rec["action_id"], "p1#1")
        self.assertEqual(rec["proposal"], "p1")
        self.assertEqual(rec["hash"], self.h)
        self.assertEqual(rec["client"], "acme")
        self.assertEqual(rec["account"], ACC)
        self.assertEqual(rec["type"], "create_campaign")
        self.assertEqual(rec["object"], "campaign")
        self.assertIsNone(rec["object_id"])
        self.assertIsNone(rec["request"])
        self.assertIsNone(rec["response"])
        self.assertIsNone(rec["before"])
        self.assertIsNone(rec["after"])
        self.assertEqual(rec["note"], "нет объекта в кабинете")
        self.assertTrue(rec["ts"])
        self.assertTrue(rec["os_user"])
        self.assertIsNone(rec["sudo_user"])
        self.assertIn("закрыто p1#1: resolved_failed", self.lines[0])
        self.assertIn("НЕ наш", self.lines[-1])
        self.assertEqual(self.meta.posts, posts)

    def test_unknown_allowed_even_with_created(self):
        self.seed("p1#1", ["intent", "created"], h="hh", pid="p1", obj_id="4446")
        self.seed("p1#1", ["unknown"], h="hh", pid="p1", obj_id="4446")
        self.resolve(aid="p1#1", as_="failed", h="hh")
        self.assertEqual(self.last()["event"], "resolved_failed")
        self.assertEqual(self.last()["object_id"], "4446")
        self.assertIn("НЕ наш", self.lines[-1])

    def test_old_records_untouched(self):
        self.lost_create()
        with open(self.journal.path, "rb") as f:
            before = f.read()
        self.resolve()
        with open(self.journal.path, "rb") as f:
            after = f.read()
        self.assertTrue(after.startswith(before))

    def test_sudo_user_recorded(self):
        self.lost_create()
        with mock.patch.dict(os.environ, {"SUDO_USER": "alice"}):
            self.resolve()
        self.assertEqual(self.last()["sudo_user"], "alice")

    def test_done_event_name(self):
        self.lost_create()
        self.resolve(as_="done")
        self.assertEqual(self.last()["event"], "resolved_done")

    def test_intent_only_resolved_and_output(self):
        prop, h = make_prop([create_campaign()])
        self.meta.arm(definitive=False, applied=False)
        with self.assertRaises(Refusal):
            self.apply(prop, h)
        self.h = h
        self.resolve(as_="done")
        self.assertEqual(self.last()["event"], "resolved_done")
        self.assertIn("НЕ наш", self.lines[-1])

    def test_created_with_response_output_says_ours(self):
        self.stuck_create()
        self.resolve(as_="done")
        self.assertIn("наш", self.lines[-1])
        self.assertNotIn("НЕ наш", self.lines[-1])
        self.assertEqual(self.last()["object_id"], self.journal.last_record("p1#1", "created")["object_id"])

    def test_no_network_no_graph(self):
        self.stuck_create()
        factory_calls = len(self.factory.calls)
        posts = self.meta.posts
        self.resolve(as_="done")
        self.assertEqual(len(self.factory.calls), factory_calls)
        self.assertEqual(self.meta.posts, posts)


class EffectTests(ResolveBase):
    def test_new_proposal_allowed_after_resolve(self):
        self.stuck_create(pid="p1")
        prop2, h2 = make_prop([create_campaign(name="Other")], pid="p2")
        with self.assertRaisesRegex(Refusal, "сначала доведите p1#1"):
            self.apply(prop2, h2)
        self.resolve(as_="failed")
        done = self.apply(prop2, h2)
        self.assertEqual(done, 1)
        self.assertEqual(len(self.names("Other")), 1)

    def test_same_file_refused_after_resolve_without_network(self):
        prop, h = self.stuck_create(pid="p1")
        self.resolve(as_="failed")
        posts = self.meta.posts
        calls = len(self.factory.calls)
        with self.assertRaisesRegex(Refusal, "закрыто вручную"):
            self.apply(prop, h)
        self.assertEqual(self.meta.posts, posts)
        self.assertEqual(len(self.factory.calls), calls)

    def test_rollback_refused_after_resolve_no_post(self):
        self.seed("p1#1", ["intent", "done", "resolved_done"], h="hh", pid="p1",
                  obj_id="1001")
        posts = self.meta.posts
        with self.assertRaisesRegex(Refusal, "закрыто вручную"):
            self.rollback("p1#1")
        self.assertEqual(self.meta.posts, posts)

    def test_rollback_refused_after_resolved_failed_no_post(self):
        self.lost_create()
        self.resolve(as_="failed")
        posts = self.meta.posts
        with self.assertRaisesRegex(Refusal, "закрыто вручную"):
            self.rollback("p1#1")
        self.assertEqual(self.meta.posts, posts)

    def test_pause_refused_for_resolved_without_response(self):
        self.meta.add("campaign", "4444", "Camp Q", status="ACTIVE")
        self.seed("p9#1", ["intent", "created"], h="hh", pid="p9", obj_id="4444")
        self.resolve(aid="p9#1", as_="failed", h="hh")
        prop, h = make_prop([pause(oid="4444", obj="campaign")], pid="p10")
        posts = self.meta.posts
        with self.assertRaisesRegex(Refusal, "созданных нами"):
            self.apply(prop, h)
        self.assertEqual(self.meta.posts, posts)

    def test_pause_refused_for_resolved_from_unknown(self):
        self.meta.add("campaign", "4445", "Camp R", status="ACTIVE")
        self.seed("p9#1", ["intent", "unknown"], h="hh", pid="p9", obj_id="4445")
        self.resolve(aid="p9#1", as_="done", h="hh")
        prop, h = make_prop([pause(oid="4445", obj="campaign")], pid="p10")
        with self.assertRaisesRegex(Refusal, "созданных нами"):
            self.apply(prop, h)

    def test_pause_allowed_for_resolved_with_response(self):
        prop, h = make_prop([create_campaign(name="Camp Y")], pid="p1")
        self.meta.fail_get_after_post()
        with self.assertRaises(Refusal):
            self.apply(prop, h)
        self.h = h
        nid = self.journal.last_record("p1#1", "created")["object_id"]
        self.resolve(as_="done")
        self.meta.objs[nid]["status"] = "ACTIVE"
        prop2, h2 = make_prop([pause(oid=nid, obj="campaign")], pid="p2")
        self.assertEqual(self.apply(prop2, h2), 1)
        self.assertEqual(self.meta.objs[nid]["status"], "PAUSED")


class CliResolveTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.meta = world()
        self.opener = FakeOpener(self.meta)
        self.data_dir = os.path.join(self.dir, "data")
        cfg = cli_make_cfg()
        cfg["data_dir"] = self.data_dir
        self.cfg_path = os.path.join(self.dir, "config.json")
        with open(self.cfg_path, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False)
        self.journal = Journal(self.data_dir)
        self.journal.init()
        self.journal.append({"ts": "2026-12-22T10:00:00+00:00", "event": "intent",
                             "action_id": "p1#1", "proposal": "p1", "hash": "hh",
                             "client": "acme", "account": ACC, "author": "bot",
                             "accepted_by": "teamlead", "type": "create_campaign",
                             "object": "campaign", "object_id": None, "before": None,
                             "request": None, "response": None, "after": None, "note": ""})

    def run_cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        argv = ["--config", self.cfg_path] + list(args)
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(argv, opener=self.opener, now=NOW)
        return code, out.getvalue(), err.getvalue()

    def test_cli_resolve_no_token_no_network(self):
        code, out, _ = self.run_cli("resolve", "p1#1", "--as", "failed",
                                    "--reason", "проверено", "--hash", "hh")
        self.assertEqual(code, 0)
        self.assertEqual(self.opener.requests, [])
        self.assertEqual(self.journal.records()[-1]["event"], "resolved_failed")

    def test_cli_resolve_refusal_exit_3(self):
        code, _, err = self.run_cli("resolve", "p1#1", "--as", "failed",
                                    "--reason", "проверено", "--hash", "bad")
        self.assertEqual(code, 3)
        self.assertIn("отказ", err)
        self.assertEqual(self.opener.requests, [])

    def test_cli_resolve_reason_required(self):
        code, _, _ = self.run_cli("resolve", "p1#1", "--as", "failed", "--hash", "hh")
        self.assertEqual(code, 3)
        self.assertEqual(self.journal.records()[-1]["event"], "intent")


if __name__ == "__main__":
    unittest.main()
