import fcntl
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import asr_new  # noqa: E402

NOW = 1_800_000_000.0
DAY = 86400


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="asr-test-")
        self.inbox = os.path.join(self.tmp, "inbox")
        self.asr = os.path.join(self.inbox, "_asr")
        self.cache = os.path.join(self.tmp, "cache")
        self.lock = os.path.join(self.tmp, "lock")
        os.makedirs(self.asr)
        os.makedirs(self.cache)
        self.calls = []

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def media(self, chat, name, age_days=1.0, top="honor1"):
        d = os.path.join(self.inbox, top, "telegram", chat, "media")
        os.makedirs(d, exist_ok=True)
        p = os.path.join(d, name)
        with open(p, "wb") as f:
            f.write(b"x")
        t = NOW - age_days * DAY
        os.utime(p, (t, t))
        return p

    def ok_transcriber(self, path):
        self.calls.append(path)
        return "[ru 1.0] текст " + os.path.basename(path)

    def factory(self, fn=None):
        made = []

        def f():
            made.append(1)
            return fn or self.ok_transcriber

        f.made = made
        return f

    def run_process(self, factory, max_minutes=20, clock=time.monotonic):
        logs = []
        st = asr_new.process(self.inbox, self.cache, max_minutes, factory,
                             now=NOW, clock=clock, log=logs.append)
        return st, logs


class SelectTests(Base):
    def test_selects_audio_only_with_numeric_id(self):
        self.media("Иван Тестов", "101_voice.oga")
        self.media("Иван Тестов", "102_a.ogg")
        self.media("chat-42", "103_b.mp3")
        self.media("chat-42", "104_c.M4A")
        self.media("chat-42", "105_note.txt")
        self.media("chat-42", "abc_x.oga")
        self.media("chat-42", "noundersc.oga")
        self.media("chat-42", "106.oga")
        items = asr_new.collect_items(self.inbox, 14, NOW)
        got = sorted((i.chat, i.msg_id) for i in items)
        self.assertEqual(sorted(got), sorted([("Иван Тестов", "101"), ("Иван Тестов", "102"),
                               ("chat-42", "103"), ("chat-42", "104")]))

    def test_old_files_excluded(self):
        self.media("c", "1_a.oga", age_days=15)
        self.media("c", "2_a.oga", age_days=13)
        items = asr_new.collect_items(self.inbox, 14, NOW)
        self.assertEqual([i.msg_id for i in items], ["2"])

    def test_same_id_takes_newest_file(self):
        self.media("c", "7_a.oga", age_days=3)
        self.media("c", "7_b.ogg", age_days=1)
        items = asr_new.collect_items(self.inbox, 14, NOW)
        self.assertEqual(len(items), 1)
        self.assertTrue(items[0].path.endswith("7_b.ogg"))

    def test_order_newest_first(self):
        self.media("a", "1_x.oga", age_days=5)
        self.media("b", "2_x.oga", age_days=1)
        self.media("a", "3_x.oga", age_days=3)
        items = asr_new.collect_items(self.inbox, 14, NOW)
        self.assertEqual([i.msg_id for i in items], ["2", "3", "1"])


class ProcessTests(Base):
    def test_transcribes_and_writes_output(self):
        self.media("Иван Тестов", "101_voice.oga")
        f = self.factory()
        st, _ = self.run_process(f)
        out = os.path.join(self.asr, "Иван Тестов", "101.txt")
        self.assertEqual(st.done, 1)
        self.assertEqual(f.made, [1])
        with open(out, "rb") as fh:
            self.assertEqual(fh.read().decode("utf-8"), "[ru 1.0] текст 101_voice.oga\n")
        self.assertEqual(os.stat(out).st_mode & 0o777, 0o644)
        self.assertEqual(os.stat(os.path.join(self.asr, "Иван Тестов")).st_mode & 0o777, 0o755)

    def test_order_of_processing_newest_first(self):
        self.media("a", "1_x.oga", age_days=5)
        self.media("b", "2_x.oga", age_days=1)
        self.run_process(self.factory())
        self.assertEqual([os.path.basename(p) for p in self.calls], ["2_x.oga", "1_x.oga"])

    def test_skips_existing_output_without_loading_model(self):
        self.media("c", "5_a.oga")
        os.makedirs(os.path.join(self.asr, "c"))
        with open(os.path.join(self.asr, "c", "5.txt"), "w") as fh:
            fh.write("готово\n")
        f = self.factory()
        st, _ = self.run_process(f)
        self.assertEqual(st.skipped_done, 1)
        self.assertEqual(self.calls, [])
        self.assertEqual(f.made, [])

    def test_copies_from_cache_without_transcribing(self):
        self.media("c", "9_a.oga")
        with open(os.path.join(self.cache, "9.txt"), "w", encoding="utf-8") as fh:
            fh.write("[ru 4.0] из кеша\n")
        f = self.factory()
        st, _ = self.run_process(f)
        self.assertEqual(st.copied, 1)
        self.assertEqual(self.calls, [])
        self.assertEqual(f.made, [])
        with open(os.path.join(self.asr, "c", "9.txt"), encoding="utf-8") as fh:
            self.assertEqual(fh.read(), "[ru 4.0] из кеша\n")

    def test_no_model_load_when_nothing_to_do(self):
        f = self.factory()
        st, _ = self.run_process(f)
        self.assertEqual(f.made, [])
        self.assertEqual(st.done, 0)

    def test_time_limit_stops_new_files(self):
        for i in range(5):
            self.media("c", f"{i + 1}_a.oga", age_days=i + 1)
        t = {"v": 0.0}

        def clock():
            v = t["v"]
            t["v"] += 30.0
            return v

        st, _ = self.run_process(self.factory(), max_minutes=1, clock=clock)
        self.assertEqual(st.done, 1)
        self.assertTrue(st.limit_hit)
        self.assertEqual(len(self.calls), 1)

    def test_error_counter_stops_after_three(self):
        self.media("c", "3_a.oga")

        def bad(path):
            raise ValueError("boom secret text")

        for _ in range(3):
            st, _ = self.run_process(self.factory(bad))
            self.assertEqual(st.failed, 1)
        err = os.path.join(self.asr, "c", "3.err")
        with open(err, encoding="utf-8") as fh:
            lines = fh.read().splitlines()
        self.assertEqual(lines, ["ValueError"] * 3)
        self.assertNotIn("secret", open(err, encoding="utf-8").read())

        calls = []
        f = self.factory(lambda p: calls.append(p) or "x")
        st, _ = self.run_process(f)
        self.assertEqual(st.skipped_err, 1)
        self.assertEqual(calls, [])
        self.assertEqual(f.made, [])

    def test_one_failing_file_does_not_stop_others(self):
        self.media("c", "1_a.oga", age_days=1)
        self.media("c", "2_a.oga", age_days=2)

        def fn(path):
            if "2_a" in path:
                raise RuntimeError("x")
            return "[ru 1.0] ok"

        st, logs = self.run_process(self.factory(fn))
        self.assertEqual(st.done, 1)
        self.assertEqual(st.failed, 1)
        self.assertTrue(os.path.isfile(os.path.join(self.asr, "c", "1.txt")))
        self.assertEqual(st.err_ids, [("2", "RuntimeError")])

    def test_atomic_write_no_partial_output(self):
        self.media("c", "4_a.oga")
        with mock.patch("asr_new.os.replace", side_effect=OSError("disk")):
            st, _ = self.run_process(self.factory())
        self.assertEqual(st.failed, 1)
        self.assertFalse(os.path.exists(os.path.join(self.asr, "c", "4.txt")))
        leftovers = [n for n in os.listdir(os.path.join(self.asr, "c")) if n.endswith(".tmp")]
        self.assertEqual(leftovers, [])

    def test_log_has_no_text(self):
        self.media("c", "8_a.oga")
        _, logs = self.run_process(self.factory(lambda p: "[ru 1.0] СЕКРЕТНЫЙ ТЕКСТ"))
        joined = "\n".join(logs)
        self.assertNotIn("СЕКРЕТНЫЙ", joined)
        self.assertIn("ok 8", joined)


class FormatTests(unittest.TestCase):
    def test_format_line_one_line(self):
        self.assertEqual(asr_new.format_line("ru", 3.25, " привет \n  мир "), "[ru 3.2] привет мир")

    def test_format_line_empty_text(self):
        self.assertEqual(asr_new.format_line("uk", 0.0, ""), "[uk 0.0] ")


class MainTests(Base):
    def test_no_asr_dir_exit_2_and_not_created(self):
        inbox = os.path.join(self.tmp, "no-asr")
        os.makedirs(inbox)
        rc = asr_new.main(["--inbox", inbox, "--lock", self.lock])
        self.assertEqual(rc, 2)
        self.assertFalse(os.path.exists(os.path.join(inbox, "_asr")))

    def test_lock_busy_skips_work(self):
        self.media("c", "1_a.oga")
        fh = open(self.lock, "a+")
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            with mock.patch("asr_new.make_transcriber") as mt:
                rc = asr_new.main(["--inbox", self.inbox, "--lock", self.lock,
                                   "--cache-dir", self.cache])
            self.assertEqual(rc, 0)
            mt.assert_not_called()
            self.assertFalse(os.path.exists(os.path.join(self.asr, "c", "1.txt")))
        finally:
            fh.close()

    def test_lock_released_after_run(self):
        with asr_new.single_instance(self.lock):
            pass
        with asr_new.single_instance(self.lock):
            pass

    def test_lock_is_exclusive(self):
        with asr_new.single_instance(self.lock):
            with self.assertRaises(asr_new.LockBusy):
                with asr_new.single_instance(self.lock):
                    pass

    def test_main_runs_with_stub_transcriber(self):
        self.media("c", "11_a.oga")
        with mock.patch("asr_new.make_transcriber", return_value=self.ok_transcriber):
            rc = asr_new.main(["--inbox", self.inbox, "--lock", self.lock,
                               "--cache-dir", self.cache])
        self.assertEqual(rc, 0)
        self.assertTrue(os.path.isfile(os.path.join(self.asr, "c", "11.txt")))


class ImportTests(unittest.TestCase):
    def test_import_is_lazy(self):
        code = ("import sys; sys.path.insert(0, %r); import asr_new; "
                "bad=[m for m in ('numpy','faster_whisper') if m in sys.modules]; "
                "sys.exit(1 if bad else 0)") % os.path.dirname(os.path.abspath(asr_new.__file__))
        r = subprocess.run([sys.executable, "-c", code])
        self.assertEqual(r.returncode, 0)

    def test_decode_missing_file_raises_decode_error(self):
        with self.assertRaises(asr_new.DecodeError):
            asr_new.decode_audio("/nonexistent/file.oga")


if __name__ == "__main__":
    unittest.main()
