"""common: права при записи (umask 0077), создание папок, формат даты."""

import os
import stat
import tempfile
import unittest

from honor_bridge import common as C


def mode(path):
    return stat.S_IMODE(os.stat(path).st_mode)


class WriteTextTest(unittest.TestCase):
    def setUp(self):
        self._old_umask = os.umask(0o077)

    def tearDown(self):
        os.umask(self._old_umask)

    def test_creates_dirs_with_755_and_file_644(self):
        with tempfile.TemporaryDirectory() as root:
            target = os.path.join(root, "a", "b", "out.txt")
            C.write_text(target, "привет\n")
            self.assertEqual(mode(target), 0o644)
            self.assertEqual(mode(os.path.join(root, "a")), 0o755)
            self.assertEqual(mode(os.path.join(root, "a", "b")), 0o755)
            with open(target, encoding="utf-8", newline="") as fh:
                self.assertEqual(fh.read(), "привет\n")

    def test_existing_dir_mode_untouched(self):
        with tempfile.TemporaryDirectory() as root:
            existing = os.path.join(root, "keep")
            os.mkdir(existing)
            os.chmod(existing, 0o700)
            C.write_text(os.path.join(existing, "f.txt"), "x")
            self.assertEqual(mode(existing), 0o700)
            self.assertEqual(mode(os.path.join(existing, "f.txt")), 0o644)

    def test_overwrite_keeps_644_and_no_tmp_left(self):
        with tempfile.TemporaryDirectory() as root:
            target = os.path.join(root, "f.txt")
            C.write_text(target, "один")
            C.write_text(target, "два")
            with open(target, encoding="utf-8") as fh:
                self.assertEqual(fh.read(), "два")
            self.assertEqual(mode(target), 0o644)
            self.assertEqual(os.listdir(root), ["f.txt"])

    def test_newline_is_lf(self):
        with tempfile.TemporaryDirectory() as root:
            target = os.path.join(root, "f.txt")
            C.write_text(target, "a\nb\n")
            with open(target, "rb") as fh:
                self.assertEqual(fh.read(), b"a\nb\n")


class FmtDayTest(unittest.TestCase):
    def test_iso_to_ru(self):
        self.assertEqual(C.fmt_day("2026-12-21"), "21.12.2026")

    def test_bad_returned_as_is(self):
        self.assertEqual(C.fmt_day("21/12/2026"), "21/12/2026")
        self.assertEqual(C.fmt_day(""), "")
        self.assertIsNone(C.fmt_day(None))


class KyivTest(unittest.TestCase):
    def test_zone(self):
        self.assertEqual(str(C.KYIV), "Europe/Kyiv")


if __name__ == "__main__":
    unittest.main()
