"""Пункты 2, 4, 8: created сразу после POST, сверка без повтора, целостность журнала.

Тесты этого фикса.
"""

import contextlib
import hashlib
import io
import json
import os
import shutil
import stat
import tempfile
import unittest
from datetime import timedelta

from metaexec import cli
from metaexec.errors import Refusal
from metaexec.executor import apply_proposal, rollback
from metaexec.journal import Journal
from tests.fakemeta import FakeFactory, FakeMeta, FakeOpener, plan_hash_for
from tests.fakepaperclip import approve_ok
from tests.test_executor import (ACC, NOW, budget, copy_adset, create_adset,
                                 create_campaign, make_cfg, make_prop, pause, rename, world)


def mk(h, aid="p1#1"):
    return " [mx {} {}]".format(aid, h[:8])


class Case(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.data_dir = os.path.join(self.dir, "data")
        self.journal = Journal(self.data_dir)
        self.journal.init()
        self.meta = world()
        self.factory = FakeFactory(self.meta)
        self.cfg = make_cfg(self.data_dir)

    def apply(self, prop, h, live=True, now=NOW):
        ph = plan_hash_for(prop, h, self.cfg, self.journal, self.factory, now) if live else None
        return apply_proposal(prop, h, self.cfg, self.journal, self.factory, live, now,
                              out=lambda s: None, approve=approve_ok, plan_hash=ph)

    def rollback(self, aid, live=True, now=NOW):
        return rollback(aid, self.cfg, self.journal, self.factory, live, now,
                        out=lambda s: None)

    def events(self, aid):
        return [r for r in self.journal.records() if r.get("action_id") == aid]

    def names(self, name):
        import re
        return [k for k, v in self.meta.objs.items()
                if re.sub(r" \[mx [^\]]*\]$", "", v.get("name") or "") == name]

    def exact(self, name):
        return [k for k, v in self.meta.objs.items() if v.get("name") == name]

    def marked(self):
        return [k for k, v in self.meta.objs.items() if " [mx " in (v.get("name") or "")]

    def seed_owned(self, oid):
        self.journal.append({"ts": "2026-12-01T10:00:00+00:00", "event": "done",
                             "action_id": "old#1", "proposal": "old", "hash": "h",
                             "client": "acme", "account": ACC, "author": "bot",
                             "accepted_by": "teamlead", "type": "create_adset",
                             "object": "adset", "object_id": oid, "before": None,
                             "request": None, "response": None, "after": None, "note": ""})

    def created_id(self, aid="p1#1"):
        return [r for r in self.events(aid) if r["event"] == "created"][-1]["object_id"]


# ---------- пункт 2: created первым делом после POST, доведение, метка ----------

class Fix2(Case):
    def test_create_campaign_name_gets_marker(self):
        prop, h = make_prop([create_campaign()])
        self.assertEqual(self.apply(prop, h), 1)
        nid = self.exact("Camp X" + mk(h))
        self.assertEqual(len(nid), 1)
        self.assertEqual(self.meta.objs[nid[0]]["status"], "PAUSED")

    def test_create_adset_and_copy_names_get_marker(self):
        prop, h = make_prop([create_adset(), copy_adset()])
        self.assertEqual(self.apply(prop, h), 2)
        self.assertEqual(len(self.names("Set X")), 1)
        self.assertEqual(self.meta.objs[self.names("Set X")[0]]["name"], "Set X" + mk(h, "p1#1"))
        self.assertEqual(self.meta.objs[self.names("Copy X")[0]]["name"],
                         "Copy X" + mk(h, "p1#2"))

    def test_created_event_is_first_after_post(self):
        prop, h = make_prop([create_campaign()])
        self.meta.fail_get_after_post()
        with self.assertRaises(Refusal):
            self.apply(prop, h)
        # GET после создания упал: сначала пауза, потом unknown (чтение так и не вышло).
        self.assertEqual([r["event"] for r in self.events("p1#1")],
                         ["intent", "created", "unknown"])
        rec = self.events("p1#1")[1]
        self.assertIn(rec["object_id"], self.meta.objs)
        self.assertEqual((rec["type"], rec["account"]), ("create_campaign", ACC))

    def test_copy_rename_error_is_refusal_not_failed_and_repeat_completes(self):
        prop, h = make_prop([copy_adset()])
        self.meta.arm(definitive=True, applied=False, skip=1)
        with self.assertRaises(Refusal):
            self.apply(prop, h)
        self.assertEqual([r["event"] for r in self.events("p1#1")], ["intent", "created"])
        self.assertEqual(self.apply(prop, h), 1)
        self.assertEqual(len(self.names("Copy X")), 1)
        self.assertEqual(self.meta.objs[self.names("Copy X")[0]]["name"], "Copy X" + mk(h))
        self.assertEqual(self.events("p1#1")[-1]["event"], "done")
        self.assertEqual(self.meta.posts, 3)  # copy, rename (сбой), rename (повтор)

    def test_other_proposal_refused_while_copy_open(self):
        prop, h = make_prop([copy_adset()])
        self.meta.arm(definitive=True, applied=False, skip=1)
        with self.assertRaises(Refusal):
            self.apply(prop, h)
        prop2, h2 = make_prop([copy_adset()], pid="p2")
        posts = self.meta.posts
        with self.assertRaisesRegex(Refusal, "сначала доведите p1#1"):
            self.apply(prop2, h2)
        self.assertEqual(self.meta.posts, posts)
        self.assertEqual(len(self.marked()), 1)

    def test_other_proposal_refused_while_campaign_open(self):
        prop, h = make_prop([create_campaign()])
        self.meta.fail_get_after_post()
        with self.assertRaises(Refusal):
            self.apply(prop, h)
        prop2, h2 = make_prop([create_campaign(name="Other")], pid="p2")
        posts = self.meta.posts
        with self.assertRaisesRegex(Refusal, "сначала доведите p1#1"):
            self.apply(prop2, h2)
        self.assertEqual(self.meta.posts, posts)

    def test_resume_not_paused_writes_failed(self):
        prop, h = make_prop([create_campaign()])
        self.meta.force_status = "ACTIVE"  # Meta создала объект активным
        with self.assertRaisesRegex(Refusal, "не на паузе"):
            self.apply(prop, h)
        nid = self.created_id()
        self.assertEqual([r["event"] for r in self.events("p1#1")],
                         ["intent", "created", "failed"])
        self.assertEqual(self.meta.objs[nid]["status"], "PAUSED")

    def test_owned_ids_counts_created(self):
        prop, h = make_prop([create_campaign()])
        self.meta.fail_get_after_post()
        with self.assertRaises(Refusal):
            self.apply(prop, h)
        self.assertIn(self.created_id(), self.journal.owned_ids(ACC))

    def test_name_taken_ignores_marker_suffix_for_adset(self):
        self.meta.add("adset", "2100", "Sale [mx p0#1 abcd1234]", campaign_id="1001")
        prop, h = make_prop([create_adset(name="Sale", cid="1001")])
        with self.assertRaisesRegex(Refusal, "занято"):
            self.apply(prop, h)
        self.assertEqual(self.meta.posts, 0)

    def test_rename_to_name_with_marker_suffix_refused(self):
        self.meta.add("campaign", "1100", "Target [mx p0#1 abcd1234]")
        prop, h = make_prop([rename(to="Target")])
        with self.assertRaisesRegex(Refusal, "занято"):
            self.apply(prop, h)
        self.assertEqual(self.meta.posts, 0)

    def test_long_name_gets_marker_in_full(self):
        long_name = "L" * 195
        prop, h = make_prop([create_campaign(name=long_name)])
        self.assertEqual(self.apply(prop, h), 1)
        self.assertEqual(len(self.exact(long_name + mk(h))), 1)


# ---------- пункт 4: сверка после обрыва ----------

class Fix4(Case):
    def test_lost_create_is_unknown_and_never_repeats(self):
        prop, h = make_prop([create_campaign()])
        self.meta.arm(definitive=False, applied=False)
        with self.assertRaises(Refusal):
            self.apply(prop, h)
        posts = self.meta.posts
        with self.assertRaisesRegex(Refusal, "неизвестно"):
            self.apply(prop, h, now=NOW + timedelta(minutes=11))
        self.assertEqual(self.meta.posts, posts)
        self.assertEqual(self.events("p1#1")[-1]["event"], "unknown")
        self.assertEqual(self.names("Camp X"), [])

    def test_foreign_same_name_object_is_not_claimed(self):
        prop, h = make_prop([create_campaign()])
        self.meta.arm(definitive=False, applied=False)
        with self.assertRaises(Refusal):
            self.apply(prop, h)
        self.meta.add("campaign", "7777", "Camp X", status="PAUSED")
        with self.assertRaisesRegex(Refusal, "неизвестно"):
            self.apply(prop, h, now=NOW + timedelta(minutes=11))
        self.assertNotIn("7777", self.journal.owned_ids(ACC))
        self.assertEqual(self.meta.objs["7777"]["name"], "Camp X")

    def test_two_objects_with_marker_unknown(self):
        prop, h = make_prop([create_campaign()])
        self.meta.arm(definitive=False, applied=True)
        with self.assertRaises(Refusal):
            self.apply(prop, h)
        self.meta.add("campaign", "7778", "Camp X" + mk(h), status="PAUSED")
        with self.assertRaisesRegex(Refusal, "неизвестно"):
            self.apply(prop, h)
        self.assertEqual(self.events("p1#1")[-1]["event"], "unknown")

    def test_candidate_not_paused_unknown(self):
        prop, h = make_prop([create_campaign()])
        self.meta.arm(definitive=False, applied=True)
        with self.assertRaises(Refusal):
            self.apply(prop, h)
        self.meta.objs[self.names("Camp X")[0]]["status"] = "ACTIVE"
        with self.assertRaisesRegex(Refusal, "неизвестно"):
            self.apply(prop, h)
        self.assertNotIn("created", [r["event"] for r in self.events("p1#1")][2:])

    def test_adset_in_other_campaign_unknown(self):
        prop, h = make_prop([create_adset()])
        self.meta.arm(definitive=False, applied=True)
        with self.assertRaises(Refusal):
            self.apply(prop, h)
        self.meta.objs[self.names("Set X")[0]]["campaign_id"] = "1002"
        with self.assertRaisesRegex(Refusal, "неизвестно"):
            self.apply(prop, h)
        self.assertEqual(self.events("p1#1")[-1]["event"], "unknown")

    def test_copy_lost_before_is_unknown(self):
        prop, h = make_prop([copy_adset()])
        self.meta.arm(definitive=False, applied=False)
        with self.assertRaises(Refusal):
            self.apply(prop, h)
        with self.assertRaisesRegex(Refusal, "неизвестно"):
            self.apply(prop, h, now=NOW + timedelta(minutes=11))
        self.assertEqual(self.meta.posts, 1)

    def test_rename_applied_then_rerun_unknown_no_done(self):
        prop, h = make_prop([rename()])
        self.meta.arm(definitive=False, applied=True)
        with self.assertRaises(Refusal):
            self.apply(prop, h)
        with self.assertRaisesRegex(Refusal, "неизвестно"):
            self.apply(prop, h)
        names = [r["event"] for r in self.events("p1#1")]
        self.assertNotIn("done", names)
        self.assertEqual(names[-1], "unknown")
        with self.assertRaisesRegex(Refusal, "неизвестно"):
            self.rollback("p1#1")
        self.assertEqual(self.meta.posts, 1)

    def test_pause_and_budget_applied_then_unknown(self):
        self.seed_owned("2001")
        prop, h = make_prop([pause("2001")])
        self.meta.arm(definitive=False, applied=True)
        with self.assertRaises(Refusal):
            self.apply(prop, h)
        with self.assertRaisesRegex(Refusal, "неизвестно"):
            self.apply(prop, h)
        prop2, h2 = make_prop([budget()], pid="p2")
        self.meta.arm(definitive=False, applied=True)
        with self.assertRaises(Refusal):
            self.apply(prop2, h2)
        with self.assertRaisesRegex(Refusal, "неизвестно"):
            self.apply(prop2, h2)
        self.assertEqual(self.events("p2#1")[-1]["event"], "unknown")

    def test_unknown_blocks_dry_run_without_network(self):
        prop, h = make_prop([create_campaign()])
        self.meta.arm(definitive=False, applied=False)
        with self.assertRaises(Refusal):
            self.apply(prop, h)
        with self.assertRaisesRegex(Refusal, "неизвестно"):
            self.apply(prop, h, now=NOW + timedelta(minutes=11))
        attempts = self.meta.post_attempts
        before = self.journal.records()
        with self.assertRaisesRegex(Refusal, "неизвестно"):
            self.apply(prop, h, live=False)
        self.assertEqual(self.meta.post_attempts, attempts)
        self.assertEqual(self.journal.records(), before)


# ---------- пункт 8: целостность журнала, init, require_initialized ----------

class Fix8(Case):
    def fresh(self):
        return Journal(os.path.join(self.dir, "fresh"))

    def head(self):
        with open(self.journal.head_path, encoding="utf-8") as f:
            return json.load(f)

    def line_rec(self, note="x"):
        return {"ts": "2026-12-22T10:00:00+00:00", "event": "intent", "note": note}

    def test_append_writes_head_with_count_and_last_hash(self):
        self.journal.append(self.line_rec())
        with open(self.journal.path, "rb") as f:
            line = f.read().split(b"\n")[0]
        self.assertEqual(self.head(), {"count": 1, "last": hashlib.sha256(line).hexdigest()})

    def test_truncated_by_line_refused(self):
        self.journal.append(self.line_rec("a"))
        self.journal.append(self.line_rec("b"))
        with open(self.journal.path, "rb") as f:
            first = f.read().split(b"\n")[0] + b"\n"
        with open(self.journal.path, "wb") as f:
            f.write(first)
        with self.assertRaisesRegex(Refusal, "повреждён"):
            self.journal.records()

    def test_emptied_file_refused(self):
        self.journal.append(self.line_rec())
        open(self.journal.path, "w").close()
        with self.assertRaisesRegex(Refusal, "повреждён"):
            self.journal.records()

    def test_line_appended_outside_refused(self):
        self.journal.append(self.line_rec())
        with open(self.journal.path, "a", encoding="utf-8") as f:
            f.write(json.dumps({"event": "done"}) + "\n")
        with self.assertRaisesRegex(Refusal, "повреждён"):
            self.journal.records()

    def test_head_deleted_refused(self):
        self.journal.append(self.line_rec())
        os.remove(self.journal.head_path)
        with self.assertRaisesRegex(Refusal, "head"):
            self.journal.records()

    def test_journal_file_deleted_refused(self):
        self.journal.append(self.line_rec())
        os.remove(self.journal.path)
        with self.assertRaisesRegex(Refusal, "повреждён"):
            self.journal.records()

    def test_head_tampered_refused(self):
        self.journal.append(self.line_rec())
        with open(self.journal.head_path, "w", encoding="utf-8") as f:
            json.dump({"count": 99, "last": "x"}, f)
        with self.assertRaisesRegex(Refusal, "повреждён"):
            self.journal.records()

    def test_init_creates_journal_and_head_0600(self):
        j = self.fresh()
        j.init()
        for path in (j.path, j.head_path):
            self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
        self.assertEqual(j.records(), [])
        self.assertEqual(json.load(open(j.head_path, encoding="utf-8")),
                         {"count": 0, "last": ""})

    def test_init_twice_refused(self):
        j = self.fresh()
        j.init()
        with self.assertRaisesRegex(Refusal, "уже есть"):
            j.init()

    def test_init_refused_when_only_head_exists(self):
        j = self.fresh()
        os.makedirs(j.data_dir, exist_ok=True)
        with open(j.head_path, "w", encoding="utf-8") as f:
            f.write("{}")
        with self.assertRaisesRegex(Refusal, "уже есть"):
            j.init()

    def test_require_initialized_refused_without_head(self):
        j = self.fresh()
        with self.assertRaisesRegex(Refusal, "не инициализирован: journal-init"):
            j.require_initialized()

    def test_live_apply_refused_on_uninitialized_before_post(self):
        j = self.fresh()
        cfg = make_cfg(j.data_dir)
        prop, h = make_prop([rename()])
        with self.assertRaisesRegex(Refusal, "не инициализирован"):
            apply_proposal(prop, h, cfg, j, self.factory, True, NOW, out=lambda s: None,
                           approve=approve_ok)
        self.assertEqual(self.meta.posts, 0)
        self.assertEqual(self.factory.calls, [])

    def test_live_rollback_refused_when_head_lost(self):
        prop, h = make_prop([rename()])
        self.apply(prop, h)
        self.assertEqual(self.meta.objs["1001"]["name"], "Camp A2")
        os.remove(self.journal.head_path)
        posts = self.meta.posts
        with self.assertRaises(Refusal):
            self.rollback("p1#1")
        self.assertEqual(self.meta.posts, posts)
        self.assertEqual(self.meta.objs["1001"]["name"], "Camp A2")

    def cli_run(self, *argv, opener=None):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = cli.main(list(argv), opener=opener, now=NOW)
        return rc, out.getvalue() + err.getvalue()

    def test_cli_journal_init_once(self):
        d = os.path.join(self.dir, "cli-data")
        cfg_path = os.path.join(self.dir, "cli-config.json")
        with open(cfg_path, "w", encoding="utf-8") as f:
            json.dump(make_cfg(d), f)
        rc, _ = self.cli_run("--config", cfg_path, "journal-init")
        self.assertEqual(rc, 0)
        self.assertTrue(os.path.exists(os.path.join(d, "journal.head")))
        rc, text = self.cli_run("--config", cfg_path, "journal-init")
        self.assertEqual(rc, 3)
        self.assertIn("повторно", text)

    def test_cli_live_apply_refused_without_journal_init(self):
        d = os.path.join(self.dir, "cli-raw")
        cfg_path = os.path.join(self.dir, "cli-raw.json")
        with open(cfg_path, "w", encoding="utf-8") as f:
            json.dump(make_cfg(d), f)
        tok = os.path.join(self.dir, "tok.txt")
        with open(tok, "w", encoding="utf-8") as f:
            f.write("TOKENTOKEN\n")
        prop, h = make_prop([rename()])
        prop_path = os.path.join(self.dir, "prop.json")
        with open(prop_path, "w", encoding="utf-8") as f:
            json.dump(prop, f)
        with open(prop_path, "rb") as f:
            sha = hashlib.sha256(f.read()).hexdigest()
        meta = FakeMeta("act_1")
        meta.add("campaign", "1001", "Camp A")
        op = FakeOpener(meta)
        rc, text = self.cli_run("--config", cfg_path, "--token-file", tok, "apply",
                                prop_path, "--live", "--hash", sha, opener=op)
        self.assertEqual(rc, 3)
        self.assertIn("не инициализирован", text)
        self.assertEqual([m for m, _ in op.requests if m == "POST"], [])


if __name__ == "__main__":
    unittest.main()
