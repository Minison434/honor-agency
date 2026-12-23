"""Очередь заявок агентов (metaexec/inbox.py): только GET, строгая схема, файлы, повторы, лимиты."""

import ast
import contextlib
import copy
import fcntl
import hashlib
import io
import json
import os
import shutil
import tempfile
import unittest
import urllib.error
from datetime import timedelta
from unittest import mock

from metaexec import cli
from metaexec import inbox as IB
from metaexec import manual as MN
from metaexec.config import load_config
from metaexec.errors import Refusal
from metaexec.graph import Graph, ReadGraph
from metaexec.journal import Journal
from metaexec.manual import EXPIRE_REASON
from tests.fakemeta import FakeMeta, FakeOpener
from tests.fakepaperclip import FakePaperclip, accept_comment
from tests.test_cli import NOW, TOKEN, make_cfg
from tests.test_cli import make_prop as cli_make_prop
from tests.test_fixes import ADSET, BASE

INBOX_PATH = os.path.join(os.path.dirname(IB.__file__), "inbox.py")
AGE_ACTION = [{"type": "targeting_age", "object": "adset", "object_id": "2001",
               "from": {"age_min": 18, "age_max": 65}, "to": {"age_min": 25, "age_max": 45}}]


class RecOpener:
    """Обёртка над FakeOpener: пишет все запросы и может отдать ошибку лимита Meta на GET."""

    def __init__(self, inner):
        self.inner = inner
        self.limit = False
        self.methods = []

    def __call__(self, req, timeout):
        self.methods.append(req.get_method())
        if self.limit:
            body = json.dumps({"error": {"code": 4, "message": "Too many calls"}}).encode()
            raise urllib.error.HTTPError(req.full_url, 400, "error", {}, io.BytesIO(body))
        return self.inner(req, timeout)


class QueueBase(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.meta = FakeMeta("act_1")
        self.meta.add("campaign", "1001", "Camp A", daily_budget=500)
        self.meta.add("adset", "2001", "Group A", campaign_id="1001", daily_budget=300)
        self.meta.objs[ADSET]["targeting"] = copy.deepcopy(BASE)
        self.opener = RecOpener(FakeOpener(self.meta))
        self.token = os.path.join(self.dir, "token.txt")
        with open(self.token, "w", encoding="utf-8") as f:
            f.write(TOKEN + "\n")
        self.req_dir = os.path.join(self.dir, "requests")
        self.res_dir = os.path.join(self.dir, "results")
        for d in (self.req_dir, self.res_dir, os.path.join(self.dir, "data")):
            os.mkdir(d)
        self.write_cfg()
        Journal(os.path.join(self.dir, "data")).init()
        self.cfg_path = os.path.join(self.dir, "config.json")

    def write_cfg(self, queue=True, max_per_run=5, max_graph=200, extra=None):
        cfg = make_cfg()
        cfg["clients"]["old"] = dict(cfg["clients"]["acme"], account="act_3", type="one_off",
                                     access_until="2026-01-01T00:00:00+00:00",
                                     token_file="missing.txt")
        if queue:
            cfg["queue"] = {"requests_dir": "requests", "results_dir": "results",
                            "max_per_run": max_per_run, "max_graph_requests": max_graph}
        if extra:
            cfg.update(extra)
        with open(os.path.join(self.dir, "config.json"), "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False)

    def put(self, name, obj=None, text=None):
        """Заявка как у агента: во временное имя, потом переименование."""
        data = text if text is not None else json.dumps(obj, ensure_ascii=False)
        tmp = os.path.join(self.req_dir, "." + name + ".part")
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(data)
        os.rename(tmp, os.path.join(self.req_dir, name))

    def plan_req(self, rid="r1", pid="p1", actions=None, client="acme"):
        prop = cli_make_prop(client=client, pid=pid)
        prop["actions"] = copy.deepcopy(actions or AGE_ACTION)
        return {"id": rid, "kind": "plan", "proposal": prop}

    def check_req(self, rid="c1", plan_id="p1", client="acme"):
        return {"id": rid, "kind": "check", "client": client, "plan_id": plan_id}

    def queue(self, now=NOW):
        argv = ["--config", self.cfg_path, "--token-file", self.token, "queue", "--once"]
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(argv, opener=self.opener, now=now)
        return code, out.getvalue(), err.getvalue()

    def result(self, stem):
        with open(os.path.join(self.res_dir, stem + ".md"), encoding="utf-8") as f:
            md = f.read()
        with open(os.path.join(self.res_dir, stem + ".json"), encoding="utf-8") as f:
            js = json.load(f)
        return md, js

    def has_result(self, stem):
        return os.path.exists(os.path.join(self.res_dir, stem + ".md"))

    def records(self, event=None):
        recs = Journal(os.path.join(self.dir, "data")).records()
        return [r for r in recs if event is None or r.get("event") == event]

    def posts(self):
        return [m for m in self.opener.inner.meta.calls if m[0] == "POST"]

    def seen_lines(self):
        path = os.path.join(self.dir, "data", IB.SEEN_NAME)
        if not os.path.exists(path):
            return []
        with open(path, encoding="utf-8") as f:
            return [json.loads(x) for x in f if x.strip()]


class ScheduleTests(QueueBase):
    """Схема, виды заявок, первая строка, инструкции."""

    def test_plan_writes_manual_plan_with_queue_mark_and_first_line(self):
        self.put("r1.json", self.plan_req())
        code, out, _ = self.queue()
        self.assertEqual(code, 0)
        self.assertEqual(out.strip(), "r1: ЗАПИСАНО В ЖУРНАЛ")
        recs = self.records("manual_plan")
        self.assertEqual(len(recs), 1)
        self.assertEqual(recs[0]["accepted_by"], "queue")
        md, js = self.result("r1")
        first = IB.FIRST_LINE.format("HON-42")
        self.assertEqual(md.splitlines()[0], first)
        self.assertEqual(js["first_line"], first)
        self.assertIn("он пришлёт заявку check с plan_id p1", md)
        self.assertIn("Після цього повідомте агенту: він пришле заявку check з plan_id p1", md)
        self.assertNotIn("manual check", md)
        self.assertNotIn("выполните", md)
        self.assertEqual(self.posts(), [])

    def test_check_statuses_follow_the_journal(self):
        self.put("r1.json", self.plan_req())
        self.queue()
        self.put("c1.json", self.check_req())
        self.queue()
        self.assertEqual(self.result("c1")[1]["actions"][0]["status"], "ЕЩЁ НЕ СДЕЛАНО")
        self.meta.objs[ADSET]["targeting"] = dict(BASE, age_min=25, age_max=45)
        self.put("c2.json", self.check_req("c2"))
        self.queue()
        js = self.result("c2")[1]
        self.assertEqual(js["status"], "СОВПАЛО")
        self.assertEqual(js["plan_id"], "p1")
        self.assertEqual(js["client"], "acme")
        self.meta.objs[ADSET]["targeting"] = dict(BASE, age_min=20, age_max=30)
        self.put("c3.json", self.check_req("c3"))
        self.queue()
        self.assertEqual(self.result("c3")[1]["status"], "РАЗБОР")
        self.assertEqual(self.posts(), [])

    def test_closed_and_back_statuses(self):
        self.put("r1.json", self.plan_req())
        self.queue()
        factory = lambda allow_post: Graph("TOK", version="v23.0", opener=self.opener.inner,
                                           allow_post=allow_post)
        j = Journal(os.path.join(self.dir, "data"))
        cfg = load_config(self.cfg_path)
        MN.check("p1#1", cfg, j, factory, NOW, out=lambda s: None, close=True, reason="тест")
        self.put("c1.json", self.check_req())
        self.queue()
        self.assertEqual(self.result("c1")[1]["status"], "ЗАКРЫТО")

    def test_check_other_client_gets_plain_refusal(self):
        self.put("r1.json", self.plan_req())
        self.queue()
        self.put("c1.json", self.check_req(client="obs"))
        self.queue()
        md, js = self.result("c1")
        self.assertEqual(js["status"], "ОТКАЗ")
        self.assertIn(IB.NO_PLAN, md)
        self.assertNotIn("acme", md)
        self.assertNotIn("acme", json.dumps(js, ensure_ascii=False))

    def test_check_unknown_plan_refused(self):
        self.put("c1.json", self.check_req(plan_id="nope"))
        self.queue()
        self.assertIn(IB.NO_PLAN, self.result("c1")[0])

    def test_other_kinds_refused_with_reason(self):
        self.put("a1.json", {"id": "a1", "kind": "apply", "proposal": {}})
        self.queue()
        md, js = self.result("a1")
        self.assertIn("не принимается", md)
        self.assertEqual(js["status"], "ОТКАЗ")
        self.assertEqual(self.records(), [])

    def test_strict_schema(self):
        self.write_cfg(max_per_run=20)
        cases = {
            "e1": '{"id":"e1","kind":"plan","proposal":{},"extra":1}',
            "e2": '{"id":"e2","kind":"check","client":"acme"}',
            "e3": '{"id":"e3","kind":"check","client":"acme","client":"acme","plan_id":"p1"}',
            "e4": '{"id":"e9","kind":"check","client":"acme","plan_id":"p1"}',
            "e5": '[1,2]',
            "e6": '{"id":"e6","client":"acme"}',
        }
        for stem, text in cases.items():
            self.put(stem + ".json", text=text)
        self.queue()
        for stem in cases:
            with self.subTest(stem=stem):
                self.assertEqual(self.result(stem)[1]["status"], "ОТКАЗ")
        self.assertIn("повторяющийся ключ", self.result("e3")[0])
        self.assertEqual(self.records(), [])

    def test_bad_names_are_skipped_without_result(self):
        for name in (".hidden.json", "x.txt", "bad name.json", "-dash.json"):
            self.put(name, self.check_req("x"))
        code, out, _ = self.queue()
        self.assertEqual(code, 0)
        self.assertEqual(os.listdir(self.res_dir), [])
        self.assertEqual(out, "")

    def test_plan_refusal_then_no_record(self):
        bad = self.plan_req()
        bad["proposal"]["actions"] = [{"type": "rename", "object": "campaign", "object_id": "1001",
                                       "from": "Camp A", "to": "Camp B"}]
        self.put("r1.json", bad)
        self.queue()
        md, js = self.result("r1")
        self.assertEqual(js["status"], "ОТКАЗ")
        self.assertEqual(md.splitlines()[0], IB.FIRST_LINE.format("HON-42"))
        self.assertEqual(self.records(), [])

    def test_unknown_client_refused(self):
        req = self.plan_req(client="nobody")
        self.put("r1.json", req)
        self.queue()
        self.assertIn("клиент не найден в config", self.result("r1")[0])

    def test_foreign_object_refused(self):
        self.meta.add("adset", "9001", "Foreign", campaign_id="1001", account="act_2")
        self.meta.objs["9001"]["targeting"] = copy.deepcopy(BASE)
        acts = [dict(AGE_ACTION[0], object_id="9001")]
        self.put("r1.json", self.plan_req(actions=acts))
        self.queue()
        self.assertEqual(self.result("r1")[1]["status"], "ОТКАЗ")
        self.assertEqual(self.records(), [])

    def test_accepted_by_queue_is_not_acceptance(self):
        self.write_cfg(extra={"live": True})
        self.put("r1.json", self.plan_req())
        self.queue()
        prop = self.plan_req()["proposal"]
        # заявка с той же id, но инструментальным действием: отказ по занятому id (_manual_busy)
        prop["actions"] = [{"type": "rename", "object": "campaign", "object_id": "1001",
                            "from": "Camp A", "to": "Camp B"}]
        path = os.path.join(self.dir, "prop.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(prop, f, ensure_ascii=False)
        with open(path, "rb") as f:
            sha = hashlib.sha256(f.read()).hexdigest()
        key = os.path.join(self.dir, "paperclip.key")
        with open(key, "w", encoding="utf-8") as f:
            f.write("PCKEY\n")
        base_args = ["--config", self.cfg_path, "--token-file", self.token]
        for args in ([["apply", path]],
                     [["apply", path, "--live", "--hash", sha, "--paperclip-key-file", key]]):
            with self.subTest(args=args[0]):
                pc = FakePaperclip(comments=[accept_comment(sha)])
                out, err = io.StringIO(), io.StringIO()
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                    code = cli.main(base_args + args[0], opener=self.opener,
                                    now=NOW, paperclip_opener=pc)
                self.assertEqual(code, 3)
                self.assertIn("manual_*", err.getvalue())
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            code = cli.main(base_args + ["rollback", "p1#1"], opener=self.opener, now=NOW)
        self.assertEqual(code, 3)
        self.assertEqual(self.posts(), [])
        self.assertEqual(len(self.records("manual_plan")), 1)

    def test_stop_file_refuses_plan(self):
        open(os.path.join(self.dir, "data", "STOP"), "w").close()
        self.put("r1.json", self.plan_req())
        self.queue()
        self.assertIn("STOP", self.result("r1")[0])
        self.assertEqual(self.records(), [])

    def test_watch_only_plan_refused_before_network(self):
        path = os.path.join(self.dir, "config.json")
        with open(path, encoding="utf-8") as f:
            cfg = json.load(f)
        cfg["clients"]["acme"]["mode"] = "watch_only"
        with open(path, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False)
        self.put("r1.json", self.plan_req())
        self.queue()
        self.assertIn("только наблюдаем", self.result("r1")[0])
        self.assertEqual(self.opener.methods, [])
        self.assertEqual(self.records(), [])

    def test_expired_one_off_refused_before_token_and_network(self):
        req = self.plan_req(client="old")
        self.put("r1.json", req)
        self.queue()
        md = self.result("r1")[0]
        self.assertIn("доступ по разовому заказу закончился", md)
        self.assertNotIn("missing.txt", md)
        self.assertEqual(self.opener.methods, [])
        self.assertEqual(self.records(), [])

    def test_sanitize_in_result(self):
        self.meta.objs[ADSET]["name"] = (
            "Group x@example.com +380 00 000 00 00 https://ex.test/a?b=1 "
            "access_token=SECRETVAL " + TOKEN + " ```")
        self.put("r1.json", self.plan_req())
        self.queue()
        md, js = self.result("r1")
        text = md + json.dumps(js, ensure_ascii=False)
        for bad in ("x@example.com", "+380", "https://", "SECRETVAL", TOKEN, "```\n```"):
            self.assertNotIn(bad, text)
        self.assertIn("<email>", text)
        self.assertIn("<phone>", text)
        self.assertIn("<url>", text)
        self.assertIn("***", text)

    def test_clean_rules(self):
        s = IB.clean("a\u200bb\x07c x@example.org +7 000 000 00 00 http://h.h/x?access_token=Q ```x```",
                     secrets=["SEC"])
        self.assertEqual(s, "abc <email> <phone> <url> '''x'''")
        self.assertEqual(len(IB.clean("z" * 2000)), IB.MAX_LINE)
        self.assertEqual(IB.clean("tok SEC", secrets=["SEC"]), "tok ***")
        self.assertEqual(IB.clean('"""'), "'''")
        self.assertNotIn('"""', IB.clean('a"""b'))
        self.assertEqual(IB._instr_fix("После этого выполните: manual check p1#2", "p1"),
                         IB.SENT_RU.format("p1"))

    def test_result_size_is_capped(self):
        lines = ["строка " * 60] * 5000
        capped = IB._cap(lines)
        self.assertLess(sum(len(x.encode("utf-8")) for x in capped), IB.MAX_RESULT // 2)
        self.assertTrue(capped[-1].startswith("[обрезано"))


class FileTests(QueueBase):
    """Файлы заявок: симлинк, FIFO, папка, хардлинк, размер, повтор id."""

    def test_special_files_refused_and_no_fetch(self):
        os.symlink("/etc/hostname", os.path.join(self.req_dir, "sym.json"))
        os.mkfifo(os.path.join(self.req_dir, "fifo.json"))
        os.mkdir(os.path.join(self.req_dir, "dirr.json"))
        with open(os.path.join(self.req_dir, "hl1.json"), "w") as f:
            f.write("{}")
        os.link(os.path.join(self.req_dir, "hl1.json"), os.path.join(self.req_dir, "hl2.json"))
        self.put("big.json", text="x" * 65537)
        code, _, _ = self.queue()
        self.assertEqual(code, 0)
        self.assertIn("симлинк", self.result("sym")[0])
        self.assertIn("не обычный", self.result("fifo")[0])
        self.assertIn("не обычный", self.result("dirr")[0])
        self.assertIn("хардлинк", self.result("hl1")[0])
        self.assertIn("больше 64 КБ", self.result("big")[0])
        self.assertEqual(self.opener.methods, [])
        self.assertEqual(self.records(), [])

    def test_id_must_match_file_name(self):
        self.put("r2.json", self.plan_req("r3"))
        self.queue()
        self.assertIn("имени файла", self.result("r2")[0])

    def test_repeat_same_content_is_silent(self):
        self.put("r1.json", self.plan_req())
        self.queue()
        code, out, _ = self.queue()
        self.assertEqual(code, 0)
        self.assertEqual(out, "")
        self.assertEqual(len(self.records("manual_plan")), 1)

    def test_same_id_other_content_gets_povtor_file(self):
        self.put("r1.json", self.plan_req())
        self.queue()
        before = self.result("r1")
        changed = self.plan_req()
        changed["proposal"]["reason"] = "другое"
        self.put("r1.json", changed)
        self.queue()
        self.assertEqual(self.result("r1"), before)
        sha8 = hashlib.sha256(
            json.dumps(changed, ensure_ascii=False).encode()).hexdigest()[:8]
        names = os.listdir(self.res_dir)
        self.assertFalse([n for n in names if n.startswith("r1-povtor-") and n.endswith(".md")
                          and sha8 not in n])
        self.assertTrue(any(n.startswith("r1-povtor-") for n in names))
        self.assertEqual(len(self.records("manual_plan")), 1)

    def test_started_without_done_is_interrupted(self):
        req = self.plan_req()
        self.put("r1.json", req)
        with open(os.path.join(self.req_dir, "r1.json"), "rb") as f:
            raw = f.read()
        sha = hashlib.sha256(raw).hexdigest()
        with open(os.path.join(self.dir, "data", IB.SEEN_NAME), "w", encoding="utf-8") as f:
            f.write(json.dumps({"id": "r1", "sha": sha, "state": "started"}) + "\n")
        self.queue()
        self.assertIn(IB.INTERRUPTED_LINE, self.result("r1")[0])
        self.assertEqual(self.records(), [])
        self.assertEqual(self.seen_lines()[-1]["state"], "done")

    def test_lock_busy_exits_zero(self):
        fd = os.open(os.path.join(self.dir, "data", IB.LOCK_NAME), os.O_RDWR | os.O_CREAT, 0o600)
        self.addCleanup(os.close, fd)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        self.put("r1.json", self.plan_req())
        code, out, _ = self.queue()
        self.assertEqual(code, 0)
        self.assertIn("занята", out)
        self.assertFalse(self.has_result("r1"))

    def test_one_failing_request_does_not_stop_others(self):
        real = MN.plan
        self.put("a1.json", self.plan_req("a1", pid="pa"))
        self.put("b2.json", self.plan_req("b2", pid="pb"))
        with mock.patch.object(MN, "plan", side_effect=[RuntimeError("boom"), real]):
            self.queue()
        self.assertEqual(self.result("a1")[1]["lines"], ["внутренняя ошибка: RuntimeError"])
        self.assertEqual(self.result("b2")[1]["status"], "ЗАПИСАНО В ЖУРНАЛ")


class LimitTests(QueueBase):
    def test_max_per_run(self):
        self.write_cfg(max_per_run=1)
        self.put("r1.json", self.plan_req("r1", pid="p1"))
        self.put("r2.json", self.plan_req("r2", pid="p2",
                                          actions=[dict(AGE_ACTION[0], object_id="2001")]))
        self.queue()
        self.assertTrue(self.has_result("r1"))
        self.assertFalse(self.has_result("r2"))

    def test_graph_budget_first_request_refused_and_done(self):
        self.write_cfg(max_graph=1)
        self.put("r1.json", self.plan_req())
        code, out, _ = self.queue()
        self.assertEqual(code, 0)
        self.assertIn("не уместился", self.result("r1")[0])
        self.assertEqual(self.records(), [])

    def test_graph_budget_leftover_request_retried_later(self):
        self.write_cfg(max_graph=3)
        self.put("c0.json", self.check_req("c0"))  # нет плана: без сети, не тратит бюджет
        self.put("r1.json", self.plan_req())
        self.put("r2.json", self.plan_req("r2", pid="p2",
                                          actions=[dict(AGE_ACTION[0], object_id="2001")]))
        self.queue()
        self.assertFalse(self.has_result("r2"))
        self.assertIn("retry", [s["state"] for s in self.seen_lines() if s["id"] == "r2"])

    def test_meta_limit_error_retry_then_ok(self):
        self.put("r1.json", self.plan_req())
        self.opener.limit = True
        code, out, _ = self.queue()
        self.assertEqual(code, 0)
        self.assertFalse(self.has_result("r1"))
        self.assertIn("отложено", out)
        self.assertEqual(self.records(), [])
        self.opener.limit = False
        self.queue()
        self.assertEqual(self.result("r1")[1]["status"], "ЗАПИСАНО В ЖУРНАЛ")


class GetOnlyTests(QueueBase):
    def test_queue_graph_has_no_post(self):
        self.assertFalse(hasattr(ReadGraph, "post"))
        self.assertTrue(hasattr(Graph, "post"))
        g = IB.CountingGraph("t", "v23.0", IB._Budget(1))
        self.assertFalse(hasattr(g, "post"))
        self.assertIsInstance(g, ReadGraph)

    def test_all_queue_requests_are_get(self):
        self.put("r1.json", self.plan_req())
        self.put("c1.json", self.check_req())
        self.queue()
        self.assertTrue(self.opener.inner.requests)
        self.assertTrue(all(m == "GET" for m, _ in self.opener.inner.requests))
        self.assertTrue(all(m == "GET" for m in self.opener.methods))


class ImportTests(unittest.TestCase):
    def test_inbox_imports_and_text(self):
        with open(INBOX_PATH, encoding="utf-8") as f:
            src = f.read()
        tree = ast.parse(src)
        forbidden = {"Graph", "apply_proposal", "rollback", "resolve", "journal_repair"}
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                names = {a.name for a in node.names}
                self.assertFalse(names & forbidden, names)
                if node.module == "metaexec.graph":
                    self.assertTrue(names <= {"GraphError", "ReadGraph", "read_token"}, names)
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                self.assertNotIn("allow_budget", node.value)
            if isinstance(node, ast.Subscript) and isinstance(node.value, ast.Name) \
                    and node.value.id == "cfg" and isinstance(node.slice, ast.Constant):
                self.assertNotEqual(node.slice.value, "live")
        self.assertNotIn("allow_budget", src)


class ConfigTests(QueueBase):
    def load(self, queue):
        cfg = make_cfg()
        cfg["queue"] = queue
        with open(self.cfg_path, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False)
        return load_config(self.cfg_path)

    def good(self, **over):
        q = {"requests_dir": "requests", "results_dir": "results",
             "max_per_run": 3, "max_graph_requests": 50}
        q.update(over)
        return q

    def test_old_config_without_queue_loads_and_command_refuses(self):
        self.write_cfg(queue=False)
        cfg = load_config(self.cfg_path)
        self.assertNotIn("queue", cfg)
        code, _, err = self.queue()
        self.assertEqual(code, 3)
        self.assertIn("нет блока queue", err)

    def test_queue_block_is_validated(self):
        self.assertEqual(self.load(self.good())["queue"]["max_per_run"], 3)
        bad = [self.good(extra=1), self.good(max_per_run=0), self.good(max_graph_requests=True),
               self.good(requests_dir="nope"), self.good(results_dir="data"),
               self.good(results_dir="")]
        for q in bad:
            with self.subTest(q=q):
                os.makedirs(os.path.join(self.dir, "requests", "sub"), exist_ok=True)
                with self.assertRaises(Refusal):
                    self.load(q)
        with self.assertRaises(Refusal):
            self.load({k: v for k, v in self.good().items() if k != "results_dir"})

    def test_queue_dirs_must_be_distinct_and_not_nested(self):
        with self.assertRaises(Refusal):
            self.load(self.good(results_dir="requests"))
        os.makedirs(os.path.join(self.dir, "requests", "inner"))
        with self.assertRaises(Refusal):
            self.load(self.good(results_dir="requests/inner"))


class CliTests(QueueBase):
    def test_once_is_required(self):
        from metaexec.cli import build_parser
        with self.assertRaises(SystemExit):
            with contextlib.redirect_stderr(io.StringIO()):
                build_parser().parse_args(["--config", "c", "queue"])


class PlanRulesTests(QueueBase):
    def test_request_name_regex_and_size_limit(self):
        self.assertEqual(IB.REQUEST_RE.pattern, r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}\.json$")
        self.assertEqual(IB.MAX_REQUEST, 65536)


if __name__ == "__main__":
    unittest.main()


def _human_plan(journal, pid, action_id, when, client="acme"):
    """Запись manual_plan от человека (не из очереди): отмена и протухание её не трогают."""
    journal.append({"event": "manual_plan", "action_id": action_id, "proposal": pid,
                    "client": client, "accepted_by": "teamlead", "account": "act_1",
                    "object": "adset", "object_id": "2001", "type": "targeting",
                    "ts": when.isoformat()})


class CancelTests(QueueBase):
    """Заявка cancel: только журнал, без Meta и токена, только свой клиент, только ЖДЁТ."""

    def cancel_req(self, rid="x1", plan_id="p1", client="acme", reason="тест отмены"):
        return {"id": rid, "kind": "cancel", "client": client, "plan_id": plan_id, "reason": reason}

    def test_cancel_closes_wait_plan_without_http(self):
        self.put("r1.json", self.plan_req())
        self.queue()
        calls = len(self.opener.methods)
        self.put("x1.json", self.cancel_req())
        code, out, _ = self.queue()
        self.assertEqual(code, 0)
        self.assertEqual(len(self.opener.methods), calls)
        self.assertEqual(self.posts(), [])
        md, js = self.result("x1")
        self.assertEqual(js["status"], "ЗАКРЫТО")
        self.assertEqual(js["kind"], "cancel")
        self.assertIn("заявка cancel: x1", md)
        closed = self.records("manual_closed")
        self.assertEqual(len(closed), 1)
        self.assertEqual(closed[0]["note"], "тест отмены")
        self.assertEqual(closed[0]["accepted_by"], "queue")
        self.put("c1.json", self.check_req())
        self.queue()
        self.assertEqual(self.result("c1")[1]["status"], "ЗАКРЫТО")

    def test_cancel_after_close_is_ok_and_writes_nothing(self):
        self.put("r1.json", self.plan_req())
        self.queue()
        self.put("x1.json", self.cancel_req())
        self.queue()
        self.put("x2.json", self.cancel_req("x2"))
        self.queue()
        self.assertEqual(self.result("x2")[1]["status"], "ЗАКРЫТО")
        self.assertEqual(len(self.records("manual_closed")), 1)

    def test_cancel_stop_file_does_not_block(self):
        self.put("r1.json", self.plan_req())
        self.queue()
        open(os.path.join(self.dir, "data", "STOP"), "w").close()
        self.put("x1.json", self.cancel_req())
        self.queue()
        self.assertEqual(self.result("x1")[1]["status"], "ЗАКРЫТО")

    def test_human_plan_refused(self):
        _human_plan(Journal(os.path.join(self.dir, "data")), "ph", "ph#1", NOW)
        self.put("x1.json", self.cancel_req(plan_id="ph"))
        self.queue()
        md, js = self.result("x1")
        self.assertEqual(js["status"], "ОТКАЗ")
        self.assertIn(MN.NOT_QUEUE, md)
        self.assertEqual(self.records("manual_closed"), [])

    def test_other_client_refused(self):
        self.put("r1.json", self.plan_req())
        self.queue()
        self.put("x1.json", self.cancel_req(client="obs"))
        self.queue()
        md, js = self.result("x1")
        self.assertEqual(js["status"], "ОТКАЗ")
        self.assertIn(IB.NO_PLAN, md)
        self.assertNotIn("acme", json.dumps(js, ensure_ascii=False))
        self.assertEqual(self.records("manual_closed"), [])

    def test_after_match_whole_cancel_refused(self):
        self.put("r1.json", self.plan_req())
        self.queue()
        self.meta.objs[ADSET]["targeting"] = dict(BASE, age_min=25, age_max=45)
        self.put("c1.json", self.check_req())
        self.queue()
        before = len(self.records())
        self.put("x1.json", self.cancel_req())
        self.queue()
        md, js = self.result("x1")
        self.assertEqual(js["status"], "ОТКАЗ")
        self.assertIn("СОВПАЛО", md)
        self.assertEqual(len(self.records()), before)
        self.assertEqual(self.records("manual_closed"), [])

    def test_bad_reason_refused(self):
        self.put("r1.json", self.plan_req())
        self.queue()
        self.put("x1.json", self.cancel_req(reason="   "))
        self.put("x2.json", self.cancel_req("x2", reason="я" * 501))
        self.queue()
        self.assertEqual(self.result("x1")[1]["status"], "ОТКАЗ")
        self.assertEqual(self.result("x2")[1]["status"], "ОТКАЗ")
        self.assertEqual(self.records("manual_closed"), [])

    def test_new_plan_on_same_group_after_cancel(self):
        self.put("r1.json", self.plan_req())
        self.queue()
        self.put("x1.json", self.cancel_req())
        self.queue()
        self.put("r2.json", self.plan_req("r2", pid="p2"))
        self.queue()
        self.assertEqual(self.result("r2")[1]["status"], "ЗАПИСАНО В ЖУРНАЛ")
        self.assertEqual(len(self.records("manual_plan")), 2)


class ExpireTests(QueueBase):
    """Протухание: план из очереди в ЖДЁТ старше 7 дней (>= 7*24 ч) закрывается при запуске."""

    def make_plan(self, when):
        self.put("r1.json", self.plan_req())
        self.queue(now=when)

    def test_six_days_kept(self):
        self.make_plan(NOW - timedelta(days=6))
        code, out, _ = self.queue()
        self.assertEqual(out, "")
        self.assertEqual(self.records("manual_closed"), [])

    def test_seven_days_closed_with_reason_and_stdout(self):
        self.make_plan(NOW - timedelta(days=7))
        code, out, _ = self.queue()
        self.assertEqual(code, 0)
        self.assertEqual(out.splitlines(), ["p1#1: ЗАКРЫТО"])
        closed = self.records("manual_closed")
        self.assertEqual(len(closed), 1)
        self.assertEqual(closed[0]["note"], EXPIRE_REASON)
        self.put("c1.json", self.check_req())
        self.queue()
        self.assertEqual(self.result("c1")[1]["status"], "ЗАКРЫТО")

    def test_eight_days_closed(self):
        self.make_plan(NOW - timedelta(days=8))
        code, out, _ = self.queue()
        self.assertEqual(out.splitlines(), ["p1#1: ЗАКРЫТО"])
        self.assertEqual(len(self.records("manual_closed")), 1)

    def test_human_plan_not_touched(self):
        _human_plan(Journal(os.path.join(self.dir, "data")), "ph", "ph#1",
                    NOW - timedelta(days=8))
        code, out, _ = self.queue()
        self.assertEqual(out, "")
        self.assertEqual(self.records("manual_closed"), [])


class WriteErrorTests(QueueBase):
    """Ошибка записи results: ответ в queue.pending, запуск стоп (код 2), следующий запуск дописывает.
    Порядок заявок: a1 — check, b2 — cancel (журнал пишется до ошибки), c3 — plan на ту же группу."""

    def flaky(self, bad):
        real = IB._write_pair

        def write(results_dir, name, md, js):
            if name in bad:
                raise OSError("нет места на диске")
            return real(results_dir, name, md, js)
        return write

    def pending(self, name):
        pdir = os.path.join(self.dir, "data", IB.PENDING_NAME)
        return [os.path.exists(os.path.join(pdir, name + ext)) for ext in (".md", ".json")]

    def setup_failing(self):
        self.put("r1.json", self.plan_req())
        self.queue()
        self.put("a1.json", self.check_req("a1"))
        self.put("b2.json", self.cancel_req("b2"))
        self.put("c3.json", self.plan_req("c3", pid="p3"))

    def cancel_req(self, rid):
        return {"id": rid, "kind": "cancel", "client": "acme", "plan_id": "p1", "reason": "отмена"}

    def test_stop_then_next_run_recovers_without_repeat(self):
        self.setup_failing()
        with mock.patch.object(IB, "_write_pair", side_effect=self.flaky({"b2"})):
            code, out, _ = self.queue()
        self.assertEqual(code, 2)
        self.assertIn("queue.pending", out)
        self.assertTrue(self.has_result("a1"))
        self.assertFalse(self.has_result("b2"))
        self.assertFalse(self.has_result("c3"))
        self.assertEqual(self.pending("b2"), [True, True])
        self.assertEqual(self.seen_lines()[-1]["state"], "unsent")
        self.assertEqual(self.seen_lines()[-1]["id"], "b2")
        self.assertEqual(len(self.records("manual_closed")), 1)
        code, out, _ = self.queue()
        self.assertEqual(code, 0)
        self.assertEqual(self.result("b2")[1]["status"], "ЗАКРЫТО")
        self.assertEqual(self.pending("b2"), [False, False])
        self.assertEqual(self.seen_lines()[-1]["state"], "done")
        self.assertEqual(len(self.records("manual_closed")), 1)
        self.assertEqual(self.result("c3")[1]["status"], "ЗАПИСАНО В ЖУРНАЛ")
        self.assertEqual(len(self.records("manual_plan")), 2)
        self.assertEqual(self.posts(), [])

    def test_recover_fails_again_gives_code_2(self):
        self.setup_failing()
        with mock.patch.object(IB, "_write_pair", side_effect=self.flaky({"b2"})):
            self.queue()
        with mock.patch.object(IB, "_write_pair", side_effect=self.flaky({"b2"})):
            code, out, _ = self.queue()
        self.assertEqual(code, 2)
        self.assertEqual(self.pending("b2"), [True, True])
        self.assertFalse(self.has_result("c3"))
        self.assertEqual(len(self.records("manual_closed")), 1)
        code, _, _ = self.queue()
        self.assertEqual(code, 0)
        self.assertTrue(self.has_result("c3"))
        self.assertEqual(len(self.records("manual_plan")), 2)
