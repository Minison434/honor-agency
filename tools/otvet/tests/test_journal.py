import fcntl
import json
import os
import shutil
import stat
import tempfile
import unittest
from datetime import datetime, timezone

from otvet import journal as jn
from otvet.config import Refusal

T = datetime(2026, 12, 22, 12, 0, 0, tzinfo=timezone.utc)


class JournalTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="jn-", dir=os.environ.get("TMPDIR"))
        self.data = os.path.join(self.dir, "data")

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_append_roundtrip_mode_0600(self):
        j = jn.Journal(self.data, lambda: T)
        j.append({"event": "enabled"})
        recs = j.records()
        self.assertEqual(recs[0]["event"], "enabled")
        self.assertEqual(recs[0]["ts"], "2026-12-22T12:00:00+00:00")
        self.assertEqual(stat.S_IMODE(os.stat(j.path).st_mode), 0o600)

    def test_broken_line_refused(self):
        os.makedirs(self.data)
        with open(os.path.join(self.data, jn.FILE), "w") as f:
            f.write('{"event": "enabled", "ts": "2026-12-22T12:00:00+00:00"}\n{broken\n')
        with self.assertRaises(Refusal):
            jn.Journal(self.data, lambda: T).records()

    def test_unfinished_last_line_refused(self):
        os.makedirs(self.data)
        with open(os.path.join(self.data, jn.FILE), "w") as f:
            f.write('{"event": "enabled", "ts": "2026-12-22T12:00:00+00:00"}')
        with self.assertRaises(Refusal):
            jn.Journal(self.data, lambda: T).records()

    def test_unknown_event_refused(self):
        os.makedirs(self.data)
        with open(os.path.join(self.data, jn.FILE), "w") as f:
            f.write('{"event": "hello", "ts": "2026-12-22T12:00:00+00:00"}\n')
        with self.assertRaises(Refusal):
            jn.Journal(self.data, lambda: T).records()

    def test_lock_busy_yields_false(self):
        os.makedirs(self.data)
        fd = os.open(os.path.join(self.data, jn.LOCK), os.O_RDWR | os.O_CREAT, 0o600)
        fcntl.flock(fd, fcntl.LOCK_EX)
        try:
            with jn.lock(self.data) as got:
                self.assertFalse(got)
        finally:
            os.close(fd)
        with jn.lock(self.data) as got:
            self.assertTrue(got)

    def test_salt_created_0600_and_stable(self):
        s1 = jn.load_salt(self.data)
        s2 = jn.load_salt(self.data)
        self.assertEqual(s1, s2)
        self.assertEqual(len(s1), 64)
        self.assertEqual(stat.S_IMODE(os.stat(os.path.join(self.data, jn.SALT)).st_mode), 0o600)

    def test_hash_is_16_hex_and_not_raw(self):
        h = jn.hash_id("salt", "12345")
        self.assertEqual(len(h), 16)
        self.assertNotIn("12345", h)
        self.assertNotEqual(h, jn.hash_id("other", "12345"))


if __name__ == "__main__":
    unittest.main()
