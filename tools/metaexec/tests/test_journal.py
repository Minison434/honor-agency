import hashlib
import json
import os
import shutil
import stat
import tempfile
import unittest
from datetime import datetime, timezone
from unittest import mock

from metaexec.errors import Refusal
from metaexec.journal import Journal

ACC = "act_1"


class JournalTestBase(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.data_dir = os.path.join(self.dir, "data")
        self.j = Journal(self.data_dir)

    def raw(self, text):
        with open(self.j.path, "w", encoding="utf-8") as f:
            f.write(text)
        self.sync_head()

    def sync_head(self):
        """Голова под текущие байты файла: тест проверяет разбор строк, а не сверку головы."""
        with open(self.j.path, "rb") as f:
            data = f.read()
        lines = data.split(b"\n")[:-1]
        last = ""
        for raw in lines:  # цепочка: h_n = sha256(h_{n-1} + строка_n)
            last = hashlib.sha256(last.encode("utf-8") + raw).hexdigest()
        with open(self.j.head_path, "w", encoding="utf-8") as f:
            json.dump({"count": len(lines), "last": last}, f)

    def rec(self, **kw):
        base = {"proposal": "p1", "hash": "h", "client": "acme", "account": ACC,
                "author": "bot", "accepted_by": "teamlead", "type": "pause",
                "object": "ad", "object_id": "1", "before": None, "request": None,
                "response": None, "after": None, "note": "", "event": "intent",
                "action_id": "p1#1"}
        base.update(kw)
        return base


class BasicTests(JournalTestBase):
    def test_creates_dir_and_empty_records(self):
        self.assertTrue(os.path.isdir(self.data_dir))
        self.assertEqual(self.j.records(), [])

    def test_append_adds_ts_and_roundtrips(self):
        self.j.append(self.rec())
        recs = self.j.records()
        self.assertEqual(len(recs), 1)
        self.assertRegex(recs[0]["ts"], r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+00:00$")
        self.assertEqual(recs[0]["event"], "intent")

    def test_append_keeps_given_ts_and_one_line(self):
        self.j.append(self.rec(ts="2026-12-22T10:00:00+00:00", note="a\nb"))
        with open(self.j.path, encoding="utf-8") as f:
            lines = f.read().split("\n")
        self.assertEqual(len(lines), 2)
        self.assertEqual(lines[1], "")
        self.assertEqual(self.j.records()[0]["note"], "a\nb")
        self.assertEqual(self.j.records()[0]["ts"], "2026-12-22T10:00:00+00:00")

    def test_file_mode_0600(self):
        self.j.append(self.rec())
        mode = stat.S_IMODE(os.stat(self.j.path).st_mode)
        self.assertEqual(mode, 0o600)

    def test_fsync_called_on_append_and_dir_on_create(self):
        with mock.patch("metaexec.journal.os.fsync") as fs:
            self.j.append(self.rec())
            self.assertGreaterEqual(fs.call_count, 2)  # файл + папка при создании
            n = fs.call_count
            self.j.append(self.rec())
            # дальше: файл, head.tmp (fsync) и папка после os.replace
            self.assertEqual(fs.call_count, n + 3)

    def test_append_non_dict_refused(self):
        with self.assertRaises(Refusal):
            self.j.append(["x"])


class CorruptionTests(JournalTestBase):
    def test_garbage_line_refused(self):
        self.raw('{"a": 1}\nnot json\n')
        with self.assertRaisesRegex(Refusal, "журнал повреждён"):
            self.j.records()

    def test_non_object_line_refused(self):
        self.raw('[1, 2]\n')
        with self.assertRaisesRegex(Refusal, "журнал повреждён"):
            self.j.records()

    def test_last_line_without_newline_refused(self):
        self.raw('{"a": 1}\n{"b": 2}')
        with self.assertRaisesRegex(Refusal, "журнал повреждён"):
            self.j.records()

    def test_empty_line_refused(self):
        self.raw('{"a": 1}\n\n{"b": 2}\n')
        with self.assertRaises(Refusal):
            self.j.records()

    def test_bad_utf8_refused(self):
        with open(self.j.path, "wb") as f:
            f.write(b"\xff\xfe\n")
        self.sync_head()
        with self.assertRaises(Refusal):
            self.j.records()


class LockTests(JournalTestBase):
    def test_lock_busy_refused_then_released(self):
        with self.j.lock():
            other = Journal(self.data_dir)
            with self.assertRaisesRegex(Refusal, "занят"):
                with other.lock():
                    pass
        with other.lock():
            pass

    def test_lock_released_after_exception(self):
        with self.assertRaises(ValueError):
            with self.j.lock():
                raise ValueError("x")
        with Journal(self.data_dir).lock():
            pass


class StopTests(JournalTestBase):
    def test_no_stop(self):
        self.assertFalse(self.j.stopped("acme"))

    def test_global_stop(self):
        open(os.path.join(self.data_dir, "STOP"), "w").close()
        self.assertTrue(self.j.stopped("acme"))
        self.assertTrue(self.j.stopped("anyone"))

    def test_client_stop(self):
        open(os.path.join(self.data_dir, "STOP.acme"), "w").close()
        self.assertTrue(self.j.stopped("acme"))
        self.assertFalse(self.j.stopped("coffee"))

    def test_suspicious_client_name_counts_as_stopped(self):
        self.assertTrue(self.j.stopped("../x"))
        self.assertTrue(self.j.stopped(""))


class QueryTests(JournalTestBase):
    def test_records_for_proposal_and_status(self):
        self.j.append(self.rec(proposal="p1", action_id="p1#1", event="intent"))
        self.j.append(self.rec(proposal="p1", action_id="p1#1", event="done",
                               object_id="1"))
        self.j.append(self.rec(proposal="p2", action_id="p2#1", event="intent"))
        self.j.append(self.rec(proposal="p1", action_id="p1#2", event="intent"))
        self.j.append(self.rec(proposal="p1", action_id="p1#2", event="failed"))
        self.j.append(self.rec(proposal="p1", action_id="p1#3", event="rollback_intent"))
        self.assertEqual(len(self.j.records_for_proposal("p1")), 5)
        self.assertEqual(self.j.action_status("p1#1"), "done")
        self.assertEqual(self.j.action_status("p1#2"), "failed")
        self.assertEqual(self.j.action_status("p1#3"), None)
        self.assertEqual(self.j.action_status("nope"), None)

    def test_last_record(self):
        self.j.append(self.rec(action_id="a#1", event="intent", note="1"))
        self.j.append(self.rec(action_id="a#1", event="intent", note="2"))
        self.assertEqual(self.j.last_record("a#1", "intent")["note"], "2")
        self.assertIsNone(self.j.last_record("a#1", "done"))

    def test_owned_ids(self):
        self.j.append(self.rec(action_id="a#1", type="create_campaign",
                               event="done", object_id="111"))
        self.j.append(self.rec(action_id="a#2", type="copy_adset",
                               event="done", object_id="222"))
        self.j.append(self.rec(action_id="a#3", type="create_adset",
                               event="intent", object_id="333"))
        self.j.append(self.rec(action_id="a#4", type="pause", event="done",
                               object_id="444"))
        self.j.append(self.rec(action_id="a#5", type="create_adset", event="done",
                               account="act_9", object_id="555"))
        self.assertEqual(self.j.owned_ids(ACC), {"111", "222"})

    def test_count_today_distinct_and_utc(self):
        now = datetime(2026, 12, 22, 23, 0, tzinfo=timezone.utc)
        self.j.append(self.rec(action_id="a#1", type="create_campaign",
                               ts="2026-12-22T00:10:00+00:00"))
        self.j.append(self.rec(action_id="a#1", type="create_campaign",
                               ts="2026-12-22T00:11:00+00:00"))  # дубль того же action
        self.j.append(self.rec(action_id="a#2", type="pause",
                               ts="2026-12-22T12:00:00+00:00"))
        self.j.append(self.rec(action_id="a#3", type="pause",
                               ts="2026-12-21T23:59:59+00:00"))  # вчера
        self.j.append(self.rec(action_id="a#4", type="pause", account="act_9",
                               ts="2026-12-22T12:00:00+00:00"))
        self.j.append(self.rec(action_id="a#5", type="pause", event="done",
                               ts="2026-12-22T12:00:00+00:00"))
        self.assertEqual(self.j.count_today(ACC, now), 2)
        self.assertEqual(self.j.count_today(ACC, now, types=["create_campaign"]), 1)
        self.assertEqual(self.j.count_today(ACC, now, types=["budget"]), 0)

    def test_count_today_uses_utc_date_of_now(self):
        self.j.append(self.rec(action_id="a#1", ts="2026-12-22T00:30:00+03:00"))
        # 00:30 +03 = 21:30 UTC 21 декабря
        now = datetime(2026, 12, 22, 10, 0, tzinfo=timezone.utc)
        self.assertEqual(self.j.count_today(ACC, now), 0)

    def test_latest_after(self):
        self.assertIsNone(self.j.latest_after("1"))
        self.j.append(self.rec(event="done", object_id="1", after={"status": "ACTIVE"}))
        self.j.append(self.rec(event="rollback_done", object_id="1",
                               after={"status": "PAUSED"}))
        self.j.append(self.rec(event="done", object_id="1", after=None))
        self.j.append(self.rec(event="intent", object_id="1", after={"status": "X"}))
        self.assertEqual(self.j.latest_after("1"), {"status": "PAUSED"})
        self.assertIsNone(self.j.latest_after("2"))


if __name__ == "__main__":
    unittest.main()
