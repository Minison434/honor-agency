"""Тесты audit.py на поддельном --root. Только чтение: тесты проверяют, что дерево не меняется."""
import contextlib
import hashlib
import io
import json
import os
import re
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import audit  # noqa: E402

AGENT = "agents"
SECRET = "pcp_" + "Q7x" * 10  # вымышленный образец; в выводе его быть не должно
SECRET_TEXT = "token=" + SECRET + "\n"


class AuditTests(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.root = os.path.realpath(self._td.name)
        os.chmod(self.root, 0o755)
        self.w("etc/passwd", "root:x:0:0:root:/root:/bin/bash\n"
                             f"{AGENT}:x:1001:1001::/srv/{AGENT}:/bin/bash\n")
        self.w("etc/group", "root:x:0:\n" f"{AGENT}:x:1001:\nsudo:x:27:\nsvc:x:1002:\n")
        self.w("etc/sudoers", "root ALL=(ALL:ALL) ALL\n")
        self.w("etc/wsl.conf", "[interop]\nenabled=false\n")
        self.w(f"srv/{AGENT}/.paperclip/instances/default/config.json",
               json.dumps({"server": {"deploymentMode": "authenticated"}}))
        self.w(f"srv/{AGENT}/.paperclip/instances/default/db/pg.bin", "dbdata")
        self.w(f"srv/{AGENT}/.paperclip/instances/default/secrets/master.key", "mk")
        self.w(f"srv/{AGENT}/honor/app/main.txt", "code")
        self.w("srv/svc/keys/.keep", "")
        self.w("srv/honor-inbox/a.csv", "1;2\n")
        self.mode("srv", 0o755)
        self.mode(f"srv/{AGENT}", 0o755)
        self.mode(f"srv/{AGENT}/honor", 0o700)
        self.mode(f"srv/{AGENT}/.paperclip", 0o700)
        self.mode(f"srv/{AGENT}/.paperclip/instances/default/config.json", 0o600)
        self.mode(f"srv/{AGENT}/.paperclip/instances/default/db", 0o700)
        self.mode(f"srv/{AGENT}/.paperclip/instances/default/secrets", 0o700)
        self.mode(f"srv/{AGENT}/.paperclip/instances/default/secrets/master.key", 0o600)
        self.mode("srv/svc", 0o700)
        self.mode("srv", 0o755)
        self.mode("srv/honor-inbox", 0o755)
        self.mode("srv/honor-inbox/a.csv", 0o644)

    def tearDown(self):
        self._td.cleanup()

    def w(self, rel, content):
        path = os.path.join(self.root, *rel.split("/"))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(content)
        return path

    def mode(self, rel, m):
        os.chmod(os.path.join(self.root, *rel.split("/")), m)

    def run_audit(self, *extra):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = audit.main(["--root", self.root, "--user", AGENT, *extra], out=buf)
        return code, buf.getvalue()

    @staticmethod
    def section(text, num):
        out, on = [], False
        for line in text.splitlines():
            if re.match(r"^\d\. ", line):
                on = line.startswith(f"{num}. ")
            if on:
                out.append(line)
        return "\n".join(out)

    def tree_state(self):
        state = {}
        for dp, dns, fns in os.walk(self.root):
            for n in dns + fns:
                p = os.path.join(dp, n)
                st = os.lstat(p)
                h = ""
                if not os.path.islink(p) and os.path.isfile(p):
                    with open(p, "rb") as f:
                        h = hashlib.sha256(f.read()).hexdigest()
                state[p] = (st.st_mode, st.st_mtime_ns, st.st_size, h)
        return state

    # ---------------------------------------------------------------- ключи

    def test_key_644_visible_600_hidden_closed_parent_hides(self):
        self.w("srv/svc/keys/open.key", "x")
        self.mode("srv/svc/keys/open.key", 0o644)
        self.w("srv/svc/keys/priv.key", "x")
        self.mode("srv/svc/keys/priv.key", 0o600)
        self.w("srv/svc/closed/inner.key", "x")
        self.mode("srv/svc/closed/inner.key", 0o644)
        self.mode("srv/svc", 0o755)
        self.mode("srv/svc/keys", 0o755)
        self.mode("srv/svc/closed", 0o700)
        code, out = self.run_audit()
        sec1 = self.section(out, 1)
        self.assertIn("open.key", sec1)
        self.assertNotIn("priv.key", sec1)
        self.assertNotIn("inner.key", sec1)
        # open.key читается всеми: это проблема, код 1
        self.assertIn("ключ с чтением для всех", out)
        self.assertEqual(code, 1, out)

    def test_secret_value_never_printed(self):
        self.mode("srv/svc", 0o755)
        self.w("srv/svc/keys/notes.txt", SECRET_TEXT)
        self.mode("srv/svc/keys/notes.txt", 0o644)
        code, out = self.run_audit()
        self.assertNotIn(SECRET, out)
        self.assertNotIn("Q7xQ7x", out)
        self.assertIn("Paperclip pcp_", out)
        self.assertIn("notes.txt", self.section(out, 1))
        self.assertEqual(code, 1, out)

    # ---------------------------------------------------------------- вердикт «принято»

    def test_local_trusted_is_yes(self):
        p = f"srv/{AGENT}/.paperclip/instances/default/config.json"
        self.w(p, json.dumps({"server": {"deploymentMode": "local_trusted"}}))
        self.mode(p, 0o600)
        code, out = self.run_audit()
        self.assertIn("3. Может ли агент сам себе поставить «принято»: ДА", out)
        self.assertEqual(code, 1)

    def test_authenticated_and_all_closed_is_no_explicit_paths(self):
        # выгрузка, читаемая всеми, теперь проблема (код 1): закрываем её, чтобы тест проверял вердикт
        self.mode("srv/honor-inbox/a.csv", 0o640)
        code, out = self.run_audit()
        self.assertIn("3. Может ли агент сам себе поставить «принято»: НЕТ ЯВНЫХ ПУТЕЙ", out)
        self.assertEqual(code, 0, out)

    def test_missing_config_not_checked_and_not_zero(self):
        code, out = self.run_audit("--config", os.path.join(self.root, "nope.json"))
        self.assertIn("НЕ ПРОВЕРЕНО", out)
        self.assertNotEqual(code, 0)

    def test_sudo_group_is_yes(self):
        self.w("etc/group", "root:x:0:\n" f"{AGENT}:x:1001:\nsudo:x:27:{AGENT}\n")
        code, out = self.run_audit()
        self.assertIn("3. Может ли агент сам себе поставить «принято»: ДА", out)
        self.assertEqual(code, 1)

    def test_nopasswd_sudoers_is_yes(self):
        self.w("etc/sudoers", "root ALL=(ALL:ALL) ALL\n" f"{AGENT} ALL=(ALL) NOPASSWD: ALL\n")
        code, out = self.run_audit()
        self.assertIn("3. Может ли агент сам себе поставить «принято»: ДА", out)

    def test_no_wsl_conf_counts_as_interop_on(self):
        os.remove(os.path.join(self.root, "etc", "wsl.conf"))
        code, out = self.run_audit()
        self.assertIn("3. Может ли агент сам себе поставить «принято»: ДА", out)
        self.assertIn("вероятно, interop включён по умолчанию", out)

    # ---------------------------------------------------------------- выгрузки и запись для всех

    def test_export_readable_listed(self):
        code, out = self.run_audit()
        self.assertIn("a.csv", self.section(out, 2))
        self.assertIn("файлов 1", self.section(out, 2))

    def test_world_writable_visible(self):
        self.w("srv/honor-inbox/ww.txt", "x")
        self.mode("srv/honor-inbox/ww.txt", 0o666)
        code, out = self.run_audit()
        self.assertIn("ww.txt", self.section(out, 4))
        self.assertEqual(code, 1)

    def test_audit_changes_nothing(self):
        self.w("srv/svc/keys/open.key", "x")
        self.mode("srv/svc/keys/open.key", 0o644)
        before = self.tree_state()
        self.run_audit()
        self.run_audit("--user", "nobody-such")
        self.assertEqual(self.tree_state(), before)


    # ---------------------------------------------------------------- папки-ключи и код библиотек

    def test_folder_keys_collapsed_to_one_line(self):
        self.mode("srv/svc", 0o755)
        for i in range(5):
            self.w(f"srv/svc/app/secrets/k{i}.txt", "x")
            self.mode(f"srv/svc/app/secrets/k{i}.txt", 0o644)
        code, out = self.run_audit()
        sec1 = self.section(out, 1)
        self.assertIn("папка /srv/svc/app/secrets: читает 5 файлов", sec1)
        self.assertNotIn("k0.txt", sec1)
        self.assertIn("1. Какие ключи может прочитать пользователь агентов: 5", out)
        problems = out.split("ПРОБЛЕМЫ:")[1].split("НЕ ПРОВЕРЕНО:")[0]
        self.assertIn("папка /srv/svc/app/secrets: читает 5 файлов", problems)
        self.assertNotIn("k0.txt", problems)
        self.assertEqual(code, 1, out)

    def test_code_dir_not_read_not_key(self):
        self.mode("srv/svc", 0o755)
        self.w("srv/svc/app/node_modules/lib/token.txt", SECRET_TEXT)
        self.mode("srv/svc/app/node_modules/lib/token.txt", 0o644)
        self.w("srv/svc/app/node_modules/lib/pkg.keep.json", "{}")
        self.mode("srv/svc/app/node_modules/lib/pkg.keep.json", 0o644)
        code, out = self.run_audit()
        self.assertNotIn(SECRET, out)
        self.assertNotIn("token.txt", self.section(out, 1))
        self.assertNotIn("pkg.keep.json", self.section(out, 1))
        self.assertIn("1. Какие ключи может прочитать пользователь агентов: 0", out)
        self.assertIn("Не смотрел внутри (код библиотек и git): 1 папок", out)
        self.assertIn("/srv/svc/app/node_modules", out)
        self.assertIn("НЕ ПРОВЕРЕНО: 0", out)
        self.assertNotIn("(в) ДА", out)

    def test_code_dir_world_writable_one_line(self):
        self.mode("srv/svc", 0o755)
        for i in range(3):
            self.w(f"srv/svc/app/.venv/f{i}.py", "x")
            self.mode(f"srv/svc/app/.venv/f{i}.py", 0o666)
        code, out = self.run_audit()
        self.assertIn("папка /srv/svc/app/.venv: запись для всех: 3 объектов", out)
        self.assertNotIn("f0.py", out)
        problems = out.split("ПРОБЛЕМЫ:")[1].split("НЕ ПРОВЕРЕНО:")[0]
        self.assertIn("папка /srv/svc/app/.venv: запись для всех: 3 объектов", problems)
        self.assertEqual(code, 1, out)

    def test_export_readable_all_is_problem_line(self):
        code, out = self.run_audit()
        problems = out.split("ПРОБЛЕМЫ:")[1].split("НЕ ПРОВЕРЕНО:")[0]
        self.assertIn("выгрузки с чтением для всех: 1 файлов", problems)
        self.assertEqual(code, 1, out)

    def test_db_folder_still_gives_yes_on_db_read(self):
        self.mode(f"srv/{AGENT}/.paperclip", 0o755)
        self.mode(f"srv/{AGENT}/.paperclip/instances/default/db", 0o755)
        self.mode(f"srv/{AGENT}/.paperclip/instances/default/db/pg.bin", 0o644)
        code, out = self.run_audit()
        self.assertIn("(в) ДА — агент читает базу Paperclip или master.key", out)
        self.assertIn("pg.bin", out)
        self.assertEqual(code, 1, out)


if __name__ == "__main__":
    unittest.main()
