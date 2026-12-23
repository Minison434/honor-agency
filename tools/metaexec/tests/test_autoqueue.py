"""Авто-очередь замен: выключена по умолчанию, ЖДЁТ без записей, итоги, обрыв без файла, возраст, тревога."""
import ast
import fcntl
import hashlib
import io
import json
import os
import shutil
import tempfile
import unittest
import contextlib
from datetime import timedelta

from metaexec import autoqueue as AQ
from metaexec import cli
from metaexec import executor as E
from metaexec import inbox as IB
from metaexec import proposal as P
from metaexec import replace as R
from metaexec.config import load_config
from metaexec.errors import Refusal
from metaexec.journal import Journal
from tests.fakemeta import FakeFactory, FakeOpener
from tests.fakepaperclip import FakePaperclip, good_comments, good_issue
from tests.fakepaperclip import approve_ok
from tests.test_executor import NOW, make_cfg, make_prop
from tests.test_replace import Died, EventCrashJournal, FakeTime, rep_action, rworld

AUTO_PATH = AQ.__file__
INBOX_PATH = IB.__file__
TOKEN = "EAATESTSECRETTOKEN0123456789"
KEY = "pc-key-000000000abcdef"


class AutoBase(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.data = os.path.join(self.dir, "data")
        self.req = os.path.join(self.dir, "auto-requests")
        self.res = os.path.join(self.dir, "auto-results")
        for d in (self.data, self.req, self.res):
            os.mkdir(d)
        self.journal = Journal(self.data)
        self.journal.init()
        self.meta = rworld()
        self.opener = FakeOpener(self.meta)
        self.key = os.path.join(self.dir, "pc.key")
        with open(self.key, "w", encoding="utf-8") as f:
            f.write(KEY + "\n")
        self.token = os.path.join(self.dir, "token.txt")
        with open(self.token, "w", encoding="utf-8") as f:
            f.write(TOKEN + "\n")
        self.ft = FakeTime()
        self.lines = []
        R.write_alive(self.data, NOW)  # отметка авто-очереди: нужна новой замене с live (ТЗ round3a)

    def cfg(self, **kw):
        c = make_cfg(self.data)
        c["allow_replace"] = True
        c["auto_clients"] = ["acme"]
        c["auto_queue"] = {"requests_dir": self.req, "results_dir": self.res, "max_per_run": 1}
        c.update(kw)
        return c

    def req_obj(self, pid="r1", **kw):
        prop, h = make_prop([rep_action()], pid=pid)
        return {"id": pid, "kind": "replace", "proposal": prop}, h

    def put(self, name, obj, mtime=None):
        path = os.path.join(self.req, name)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(obj, f, ensure_ascii=False)
        if mtime is not None:
            os.utime(path, (mtime, mtime))
        return path

    def run_aq(self, cfg=None, pc=None, now=NOW):
        self.lines = []
        return AQ.run_once(cfg or self.cfg(), self.token, self.key,
                           paperclip_opener=pc if pc is not None else FakePaperclip(),
                           opener=self.opener, now=now, out=self.lines.append,
                           clock=self.ft.clock_for(now), sleep=self.ft.sleep,
                           graph_factory=FakeFactory(self.meta))

    def posts(self):
        return [c for c in self.meta.calls if c[0] == "POST"]

    def copies(self):
        return sorted(o for o, obj in self.meta.objs.items() if self.meta.kind[o] == "adset"
                      and obj.get("source_adset_id") == "2100")

    def events(self, aid="r1#1"):
        return [r["event"] for r in self.journal.records() if r.get("action_id") == aid]

    def result_md(self, stem):
        with open(os.path.join(self.res, stem + ".md"), encoding="utf-8") as f:
            return f.read()

    def seen(self):
        return IB._read_seen(os.path.join(self.data, AQ.SEEN_NAME))


class OffTests(AutoBase):
    def test_no_block_refused_before_token_and_network(self):
        c = self.cfg()
        del c["auto_queue"]
        self.put("r1.json", self.req_obj()[0])
        with self.assertRaises(Refusal):
            self.run_aq(cfg=c)
        self.assertEqual(self.opener.requests, [])

    def test_allow_replace_off_refused(self):
        # ТЗ заявка-не-молчит: без allow_replace запуск не падает отказом конфигурации (иначе заявка
        # молча висит); заявка учтена в очереди, замены нет, срок 50 ч закроет её сообщением
        c = self.cfg(allow_replace=False)
        self.put("r1.json", self.req_obj()[0])
        rc = self.run_aq(cfg=c)
        self.assertEqual(rc, 0, self.lines)
        self.assertIn("замены выключены (allow_replace не true): новые заявки не берутся", self.lines)
        self.assertEqual(self.opener.requests, [])
        self.assertEqual(os.listdir(self.res), [])

    def test_main_refuses_without_block(self):
        c = self.cfg()
        del c["auto_queue"]
        path = os.path.join(self.dir, "config.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(c, f, ensure_ascii=False)
        out, err = io.StringIO(), io.StringIO()
        pc = FakePaperclip()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(["--config", path, "--token-file", self.token, "auto-queue", "--once",
                             "--paperclip-key-file", self.key], opener=self.opener, now=NOW,
                            paperclip_opener=pc)
        self.assertEqual(code, 3)
        self.assertEqual(self.opener.requests, [])
        self.assertEqual(pc.requests, [])


class WaitTests(AutoBase):
    def test_no_acceptance_writes_nothing_and_waits(self):
        obj, h = self.req_obj()
        self.put("r1.json", obj)
        rc = self.run_aq(pc=FakePaperclip(issue=good_issue(description="metaexec: acme r1"),
                                          comments=[]))
        self.assertEqual(rc, 0)
        self.assertEqual(self.posts(), [])
        self.assertEqual(self.events(), [])
        self.assertEqual(self.seen(), {})
        self.assertIn("r1: ЖДЁТ ПРИЁМКИ", self.lines)
        self.assertIn("принято sha256:" + h, self.result_md("r1"))
        self.assertTrue(os.path.exists(os.path.join(self.req, "r1.json")))

    def test_paperclip_unavailable_waits(self):
        obj, h = self.req_obj()
        self.put("r1.json", obj)
        rc = self.run_aq(pc=FakePaperclip(status=500))
        self.assertEqual(rc, 0)
        self.assertEqual(self.posts(), [])
        self.assertEqual(self.events(), [])
        self.assertIn("r1: ЖДЁТ ПРИЁМКИ", self.lines)

    def test_waiting_does_not_use_max_per_run(self):
        a_obj, _ = self.req_obj("a1")
        b_obj, b_h = self.req_obj("b2")
        self.put("a1.json", a_obj)
        self.put("b2.json", b_obj)
        pc = FakePaperclip(issue=good_issue(description="metaexec: acme b2"),
                           comments=good_comments(b_h))
        rc = self.run_aq(pc=pc)
        self.assertEqual(rc, 0, self.lines)
        self.assertIn("a1: ЖДЁТ ПРИЁМКИ", self.lines)
        self.assertIn("b2: ГОТОВО", self.lines)
        self.assertEqual(len(self.copies()), 1)


class HappyTests(AutoBase):
    def test_accepted_runs_replace_and_second_run_is_noop(self):
        obj, h = self.req_obj()
        self.put("r1.json", obj)
        pc = FakePaperclip(issue=good_issue(description="metaexec: acme r1"),
                           comments=good_comments(h))
        rc = self.run_aq(pc=pc)
        self.assertEqual(rc, 0, self.lines)
        self.assertEqual(self.events()[-1], "replace_done")
        self.assertEqual(self.meta.objs["2100"]["status"], "PAUSED")
        self.assertIn("r1: ГОТОВО", self.lines)
        self.assertIn("статус: ГОТОВО", self.result_md("r1"))
        with open(os.path.join(self.req, "r1.json"), "rb") as f:
            file_sha = hashlib.sha256(f.read()).hexdigest()
        self.assertIn(("r1", file_sha), self.seen())
        n = len(self.posts())
        self.lines = []
        self.run_aq(pc=pc)
        self.assertEqual(len(self.posts()), n)
        self.assertEqual(self.lines, [])

    def test_resume_without_request_file_finishes_replace(self):
        obj, h = self.req_obj()
        prop = obj["proposal"]
        jr = EventCrashJournal(self.data, "replace_copied")
        with self.assertRaises(Died):
            R.run(prop, h, self.cfg(), jr, FakeFactory(self.meta), True, NOW,
                  out=lambda x: None, approve=approve_ok, clock=self.ft.clock_for(NOW),
                  sleep=self.ft.sleep)
        self.assertFalse(os.path.exists(os.path.join(self.req, "r1.json")))
        rc = self.run_aq()
        self.assertEqual(rc, 2, self.lines)  # РАЗБОР: код 2 в запуске, где записан (ТЗ раздел 2, п. 6)
        # повтор без файла по новому правилу не включает и не копирует: итог — РАЗБОР
        self.assertEqual(self.events()[-1], "replace_review")
        self.assertNotIn("r1: ГОТОВО", self.lines)
        self.assertEqual(self.meta.objs["2100"]["status"], "ACTIVE")
        self.assertEqual([c for c in self.meta.calls if c[0] == "POST"
                          and c[2].get("status") == "ACTIVE" and c[1] != "2100"
                          and self.meta.kind.get(c[1]) == "adset"], [])

    def test_old_file_mtime_not_a_deadline(self):
        """Срок 50 ч идёт от первого запуска (T0), время файла не считается: файл с mtime 8 суток назад
        и свежей приёмкой — замена идёт (п. A4 части 2)."""
        obj, h = self.req_obj()
        old = (NOW - timedelta(days=8)).timestamp()
        self.put("r1.json", obj, mtime=old)
        rc = self.run_aq(pc=FakePaperclip(issue=good_issue(description="metaexec: acme r1"),
                                          comments=good_comments(h)))
        self.assertNotIn("r1: ОТКАЗ", self.lines)
        self.assertGreater(len(self.posts()), 0, "замена не пошла по старому mtime: " + repr(self.lines))
        self.assertTrue(any(k[0] == "r1" for k in self.seen()))

    def test_wrong_schema_refused(self):
        obj, _ = self.req_obj()
        obj["kind"] = "plan"
        self.put("r1.json", obj)
        self.run_aq()
        self.assertIn("r1: ОТКАЗ", self.lines)
        self.assertEqual(self.posts(), [])

    def test_id_must_match_file_name(self):
        obj, _ = self.req_obj("r1")
        self.put("other.json", obj)
        self.run_aq()
        self.assertIn("other: ОТКАЗ", self.lines)
        self.assertEqual(self.posts(), [])

    def test_lock_busy_exits_zero(self):
        fd = os.open(os.path.join(self.data, AQ.LOCK_NAME), os.O_RDWR | os.O_CREAT, 0o600)
        self.addCleanup(os.close, fd)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        self.put("r1.json", self.req_obj()[0])
        self.assertEqual(self.run_aq(), 0)
        self.assertTrue(any("занят" in x for x in self.lines))
        self.assertEqual(self.opener.requests, [])


class ModuleRuleTests(unittest.TestCase):
    def test_inbox_still_has_no_post_and_no_replace(self):
        with open(INBOX_PATH, encoding="utf-8") as f:
            tree = ast.parse(f.read())
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                self.assertNotIn("replace", node.module or "")
                self.assertNotIn("autoqueue", node.module or "")
                self.assertNotIn("post", {a.name for a in node.names})
            if isinstance(node, ast.Import):
                for a in node.names:
                    self.assertNotIn("replace", a.name)

    def test_parse_request_rules(self):
        obj = {"id": "r1", "kind": "replace", "proposal": make_prop([rep_action()], pid="r1")[0]}
        raw = json.dumps(obj).encode("utf-8")
        self.assertIsNone(AQ.parse_request(raw, "r1")[1])
        extra = dict(obj, extra=1)
        self.assertIsNotNone(AQ.parse_request(json.dumps(extra).encode(), "r1")[1])
        self.assertIsNotNone(AQ.parse_request(raw, "r2")[1])
        bad = dict(obj, kind="apply")
        self.assertIsNotNone(AQ.parse_request(json.dumps(bad).encode(), "r1")[1])


class ConfigBlockTests(AutoBase):
    def write(self, c):
        path = os.path.join(self.dir, "config.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(c, f, ensure_ascii=False)
        return path

    def test_valid_block_loads(self):
        cfg = load_config(self.write(self.cfg()))
        self.assertEqual(cfg["auto_queue"]["max_per_run"], 1)

    def test_absent_block_is_none(self):
        c = self.cfg()
        del c["auto_queue"]
        self.assertNotIn("auto_queue", load_config(self.write(c)))

    def test_nested_in_data_refused(self):
        c = self.cfg()
        c["auto_queue"]["requests_dir"] = self.data
        with self.assertRaises(Refusal):
            load_config(self.write(c))

    def test_same_as_queue_refused(self):
        qreq = os.path.join(self.dir, "q-req")
        qres = os.path.join(self.dir, "q-res")
        os.mkdir(qreq)
        os.mkdir(qres)
        c = self.cfg()
        c["queue"] = {"requests_dir": qreq, "results_dir": qres, "max_per_run": 1,
                      "max_graph_requests": 10}
        c["auto_queue"]["requests_dir"] = qreq
        with self.assertRaises(Refusal):
            load_config(self.write(c))

    def test_unknown_key_refused(self):
        c = self.cfg()
        c["auto_queue"]["extra"] = 1
        with self.assertRaises(Refusal):
            load_config(self.write(c))

    def test_cli_parser_requires_once_and_key(self):
        p = cli.build_parser()
        with self.assertRaises(SystemExit):
            p.parse_args(["--config", "c", "auto-queue", "--paperclip-key-file", "k"])
        with self.assertRaises(SystemExit):
            p.parse_args(["--config", "c", "auto-queue", "--once"])
        args = p.parse_args(["--config", "c", "auto-queue", "--once", "--paperclip-key-file", "k"])
        self.assertEqual(args.cmd, "auto-queue")


class ReplaceOffTests(AutoBase):
    def test_unfinished_resumed_new_request_not_taken(self):
        obj, h = self.req_obj()
        prop = obj["proposal"]
        jr = EventCrashJournal(self.data, "replace_old_paused")
        with self.assertRaises(Died):
            R.run(prop, h, self.cfg(), jr, FakeFactory(self.meta), True, NOW,
                  out=lambda x: None, approve=approve_ok, clock=self.ft.clock_for(NOW),
                  sleep=self.ft.sleep)
        self.assertEqual(self.meta.objs["2100"]["status"], "PAUSED")
        copies_before = self.copies()
        self.assertEqual(len(copies_before), 1)
        self.put("r2.json", self.req_obj(pid="r2")[0])
        rc = self.run_aq(cfg=self.cfg(allow_replace=False))
        self.assertEqual(rc, 2, self.lines)  # ни одна не крутится: тревога guard_none
        self.assertEqual([a["kind"] for a in AQ.list_alerts(self.journal, self.data)], ["guard_none"])
        # повтор не включает: старая остаётся на паузе, копия тоже (РАЗБОР)
        self.assertEqual(self.meta.objs["2100"]["status"], "PAUSED")
        new = self.copies()
        self.assertEqual(len(new), 1)
        self.assertEqual(self.meta.objs[new[0]]["status"], "PAUSED")
        self.assertIn("замены выключены (allow_replace не true): новые заявки не берутся",
                      self.lines)
        self.assertFalse(os.path.exists(os.path.join(self.res, "r2.md")))
        self.assertFalse(os.path.exists(os.path.join(self.res, "r2.json")))
        self.assertEqual([r for r in self.journal.records() if r.get("action_id") == "r2#1"], [])
        self.assertNotIn("r2", [k[0] for k in self.seen()])


class WatchTests(AutoBase):
    """Отложенные сверки (5 мин, 1 ч, 24 ч), тревога владельцу, работа при выключенных заменах."""

    def done_replace(self):
        obj, h = self.req_obj()
        self.put("r1.json", obj)
        pc = FakePaperclip(issue=good_issue(description="metaexec: acme r1"),
                           comments=good_comments(h))
        self.assertEqual(self.run_aq(pc=pc), 0, self.lines)
        done = [r for r in self.journal.records() if r.get("event") == "replace_done"][-1]
        return E._ts_of(done), R._new_id(
            [r for r in self.journal.records() if r.get("action_id") == "r1#1"])

    def marks(self, aid="r1#1"):
        return [(r.get("request") or {}).get("mark") for r in self.journal.records()
                if r.get("action_id") == aid and r.get("event") == "replace_recheck"]

    def crash_after_pause_old(self):
        obj, h = self.req_obj()
        prop = obj["proposal"]
        jr = EventCrashJournal(self.data, "replace_old_paused")
        with self.assertRaises(Died):
            R.run(prop, h, self.cfg(), jr, FakeFactory(self.meta), True, NOW,
                  out=lambda x: None, approve=approve_ok, clock=self.ft.clock_for(NOW),
                  sleep=self.ft.sleep)
        rec = [r for r in self.journal.records() if r.get("event") == "replace_pause_old_intent"][-1]
        return E._ts_of(rec)

    def test_marks_once_and_one_check_closes_all_due(self):
        t0, new = self.done_replace()
        n = len(self.posts())
        self.run_aq(now=t0 + timedelta(minutes=4))
        self.assertEqual(self.marks(), [])
        self.run_aq(now=t0 + timedelta(minutes=5))
        self.assertEqual(self.marks(), ["5m"])
        self.run_aq(now=t0 + timedelta(minutes=6))
        self.assertEqual(self.marks(), ["5m"])
        self.run_aq(now=t0 + timedelta(hours=25))  # 1 ч и 24 ч пропущены: одна сверка их закрывает
        self.assertEqual(self.marks(), ["5m", "1h", "24h"])
        self.assertEqual(len(self.posts()), n)  # без расхождения сверка ничего не пишет в Meta
        self.assertEqual(self.meta.objs[new]["status"], "ACTIVE")

    def test_mismatch_only_alerts_never_pauses(self):
        """ТЗ round3a: расхождение после done (старая PAUSED) — только тревога, новая не выключается."""
        t0, new = self.done_replace()
        self.meta.objs[new]["daily_budget"] = 999
        rc = self.run_aq(now=t0 + timedelta(minutes=5))
        self.assertEqual(rc, 2, self.lines)
        self.assertEqual(self.meta.objs[new]["status"], "ACTIVE")
        self.assertEqual(self.meta.objs["2100"]["status"], "PAUSED")
        self.assertIn("replace_alert_open", self.events())
        self.assertIn("ВЛАДЕЛЬЦУ: r1", self.lines)
        self.assertIn("статус: РАЗБОР", self.result_md("r1-sverka-5m"))

    def test_both_active_pauses_new_and_reviews(self):
        t0, new = self.done_replace()
        self.meta.objs["2100"]["status"] = "ACTIVE"
        self.run_aq(now=t0 + timedelta(minutes=5))
        self.assertEqual(self.meta.objs[new]["status"], "PAUSED")
        self.assertEqual(self.meta.objs["2100"]["status"], "ACTIVE")
        self.assertIn("replace_review", self.events())

    def test_new_turned_off_by_human_only_marks(self):
        t0, new = self.done_replace()
        self.meta.objs[new]["status"] = "PAUSED"
        self.meta.objs[new]["daily_budget"] = 999
        n = len(self.posts())
        rc = self.run_aq(now=t0 + timedelta(minutes=5))
        self.assertEqual(rc, 2, self.lines)  # ни одна не крутится: тревога guard_none
        self.assertEqual([a["kind"] for a in AQ.list_alerts(self.journal, self.data)], ["guard_none"])
        self.assertEqual(self.marks(), ["5m"])
        self.assertEqual(len(self.posts()), n)
        self.assertNotIn("replace_review", self.events())

    def test_read_error_no_mark(self):
        t0, _ = self.done_replace()
        self.lines = []
        AQ.run_once(self.cfg(), None, self.key, paperclip_opener=FakePaperclip(),
                    opener=self.opener, now=t0 + timedelta(minutes=5), out=self.lines.append,
                    clock=self.ft.clock_for(t0), sleep=self.ft.sleep,
                    graph_factory=None)  # без --token-file фабрика отказывает: метку не ставим
        self.assertEqual(self.marks(), [])
        self.assertTrue(any("повторю" in x for x in self.lines), self.lines)

    def test_checks_run_with_replace_disabled(self):
        t0, _ = self.done_replace()
        rc = self.run_aq(cfg=self.cfg(allow_replace=False), now=t0 + timedelta(minutes=5))
        self.assertEqual(rc, 0, self.lines)
        self.assertEqual(self.marks(), ["5m"])

    def test_owner_alert_blocks_runs_until_closed(self):
        t0 = self.crash_after_pause_old()
        rc = self.run_aq(now=t0 + timedelta(minutes=10))
        self.assertEqual(rc, 2, self.lines)  # тревога сразу на первом запуске
        self.assertIn("ВЛАДЕЛЬЦУ: r1", self.lines)
        path = os.path.join(self.res, "OWNER-ALERT-r1.md")
        self.assertTrue(os.path.exists(path))
        self.assertEqual(self.events()[-1], "replace_alert_open")
        n = len(self.posts())
        self.lines = []
        rc = self.run_aq(now=t0 + timedelta(hours=1))
        self.assertEqual(rc, 2, self.lines)  # тревога открыта: каждый запуск 2
        self.assertIn("ВЛАДЕЛЬЦУ: r1", self.lines)
        self.assertEqual(len(self.posts()), n)
        with self.assertRaises(Refusal):  # без confirm_off не закрывается
            AQ.close_alert(self.journal, t0 + timedelta(hours=2), "r1#1", "проверил в Ads Manager")
        AQ.close_alert(self.journal, t0 + timedelta(hours=2), "r1#1", "проверил в Ads Manager",
                       confirm_off=True)
        self.lines = []
        rc = self.run_aq(now=t0 + timedelta(hours=3))
        self.assertEqual(rc, 0, self.lines)
        self.assertNotIn("ВЛАДЕЛЬЦУ: r1", self.lines)
        self.assertEqual(len(self.posts()), n)

    def test_owner_both_active_old_start_no_pause_alert(self):
        t0 = self.crash_after_pause_old()
        self.meta.objs["2100"]["status"] = "ACTIVE"
        new = self.copies()[0]
        self.meta.objs[new]["status"] = "ACTIVE"
        rc = self.run_aq(now=t0 + timedelta(hours=2))
        self.assertEqual(rc, 2, self.lines)
        self.assertEqual(self.meta.objs[new]["status"], "ACTIVE")
        self.assertIn("ВЛАДЕЛЬЦУ: r1", self.lines)

    def test_one_active_no_alert(self):
        t0 = self.crash_after_pause_old()
        self.meta.objs["2100"]["status"] = "ACTIVE"
        self.meta.objs["2100"]["effective_status"] = "ACTIVE"
        rc = self.run_aq(now=t0 + timedelta(hours=1))
        # замена дошла до РАЗБОРа: исход записан, код 2 в этом запуске; тревожного файла по паре нет
        self.assertEqual(rc, 2, self.lines)
        self.assertFalse(os.path.exists(os.path.join(self.res, "OWNER-ALERT-r1.md")))


if __name__ == "__main__":
    unittest.main()
