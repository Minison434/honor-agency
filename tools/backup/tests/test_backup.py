"""Тесты backup.py и secretscan.py. Поддельные папки в TemporaryDirectory.
Секреты в тестах собираются конкатенацией, чтобы в репо не лежало ни одного настоящего токена.
Тест с настоящим Postgres идёт только если есть /usr/lib/postgresql/18/bin (иначе skip).
"""
import contextlib
import datetime as dt
import fcntl
import gzip
import glob
import io
import json
import os
import re
import shutil
import sqlite3
import stat
import sys
import tarfile
import tempfile
import time
import unittest
import zipfile
from collections import namedtuple
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import backup  # noqa: E402
import secretscan  # noqa: E402
from backup import BackupError  # noqa: E402
from secretscan import UNVERIFIED, find_secrets, is_secret_dir, is_secret_name  # noqa: E402

PY = sys.executable
T0 = dt.datetime(2026, 12, 22, 10, 0, 0)
PG_BIN = "/usr/lib/postgresql/18/bin"
DELIM = backup.DUMP_DELIM
GB = 1024 ** 3
DiskUsage = namedtuple("DiskUsage", "total used free")

XOR_SRC = r'''
import sys
data = sys.stdin.buffer.read()
sys.stdout.buffer.write(bytes(b ^ 0x5A for b in data))
'''


def tok(*parts):
    return "".join(parts)


def mkzip(items):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, data in items:
            zf.writestr(name, data)
    return buf.getvalue()



def paperclip_dump_text(rows=3, commit=True, bad_insert=False, declared=None):
    """Дамп в формате Paperclip: куски разделены строкой DELIM, 2 таблицы, FK, sequence,
    перевод строки и кавычки в значениях."""
    pieces = [
        "-- Paperclip database backup\nBEGIN;\nSET LOCAL session_replication_role = replica;",
        '-- Table: public.projects\nDROP TABLE IF EXISTS "public"."projects";\n'
        'CREATE TABLE "public"."projects" ("id" text PRIMARY KEY, "name" text NOT NULL);',
        '-- Data for: public.projects (1 rows)\n'
        'INSERT INTO "public"."projects" ("id", "name") VALUES (\'p1\', \'Проект\');',
        'CREATE SEQUENCE "public"."issues_id_seq";',
        '-- Table: public.issues\nDROP TABLE IF EXISTS "public"."issues";\n'
        'CREATE TABLE "public"."issues" ("id" integer PRIMARY KEY DEFAULT nextval(\'public.issues_id_seq\'), '
        '"project_id" text REFERENCES "public"."projects" ("id"), "title" text);\n'
        'ALTER SEQUENCE "public"."issues_id_seq" OWNED BY "public"."issues"."id";',
        f"-- Data for: public.issues ({rows if declared is None else declared} rows)",
    ]
    for i in range(1, rows + 1):
        if bad_insert and i == 2:
            pieces.append('INSERT INTO "public"."issues" ("id", "title") VALUES (1, 2, 3, 4);')
            continue
        title = f'Строка "с кавычками" {i}\nвторая строка, апостроф \'{i}\''
        title = title.replace("'", "''")
        pieces.append('INSERT INTO "public"."issues" ("id", "project_id", "title") '
                      f"VALUES ({i}, 'p1', '{title}');")
    pieces.append(f"SELECT setval('public.issues_id_seq', {rows});")
    pieces.append("COMMIT;" if commit else "SELECT 1;")
    return "".join(p + "\n" + DELIM + "\n" for p in pieces)


class Base(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.root = os.path.realpath(self._td.name)
        self.src = os.path.join(self.root, "honor")
        self.src2 = os.path.join(self.root, "queue-src")
        self.dest = os.path.join(self.root, "dest")
        self.dbdir = os.path.join(self.root, "pg-backups")
        self.xor = os.path.join(self.root, "xor.py")
        with open(self.xor, "w", encoding="utf-8") as f:
            f.write(XOR_SRC)
        self.write(self.src, "app/main.txt", "hello")
        self.write(self.src, "data/notes.md", "notes")
        self.write(self.src2, "q/job.json", "{}")
        os.makedirs(self.dbdir)
        self.put_dump("paperclip-20261222-095500.sql.gz")

    def tearDown(self):
        self._td.cleanup()

    def write(self, base, rel, content):
        path = os.path.join(base, *rel.split("/"))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        data = content if isinstance(content, bytes) else content.encode("utf-8")
        with open(path, "wb") as f:
            f.write(data)
        return path

    def put_dump(self, name, data=None, age_s=0, **kw):
        """Кладёт дамп Paperclip (gzip). data — готовые байты (для обрезанных и пустых)."""
        path = os.path.join(self.dbdir, name)
        if data is None:
            data = gzip.compress(paperclip_dump_text(**kw).encode("utf-8"))
        with open(path, "wb") as f:
            f.write(data)
        t = time.time() - age_s
        os.utime(path, (t, t))
        return path

    def obj(self, **over):
        o = {
            "dest": self.dest,
            "sources": [{"name": "honor", "path": self.src, "optional": False},
                        {"name": "svc-queue", "path": self.src2, "optional": False}],
            "exclude": [],
            "db": {"backups_dir": self.dbdir, "max_age_hours": 3, "settle_seconds": 0},
            "pg_bin": None,
            "min_free_gb": 0,
            "free_check_paths": [],
            "second": None,
        }
        o.update(over)
        return o

    def cfg(self, **over):
        return backup.parse_config(self.obj(**over))

    def run_at(self, cfg=None, when=T0):
        return backup.run(cfg or self.cfg(), now=when)

    def snapdir(self):
        return os.path.join(self.dest, "snapshots")

    def copies(self, d=None):
        """Снимки (manifest) в папке копий, по возрастанию имени."""
        d = d or self.snapdir()
        if not os.path.isdir(d):
            return []
        return sorted(n for n in os.listdir(d) if backup.SNAP_RE.match(n))

    def archive(self, i=0):
        return os.path.join(self.snapdir(), self.copies()[i])

    def manifest(self, path):
        with gzip.open(path, "rb") as f:
            return json.loads(f.read().decode("utf-8"))

    def members(self, path):
        """Раскладка, как в восстановлении: files/<source>/<rel>, db/<имя>, manifest.json."""
        m = self.manifest(path)
        names = [e["archive"] for e in m["files"]] + ["manifest.json"]
        if m["db"] is not None:
            names.append(m["db"]["path"])
        return names

    def obj_path(self, path, arc):
        m = self.manifest(path)
        for e in m["files"]:
            if e["archive"] == arc:
                return backup._obj_path(self.dest, e["sha256"])
        if m["db"] is not None and m["db"]["path"] == arc:
            return backup._obj_path(self.dest, m["db"]["sha256"])
        raise KeyError(arc)

    def obj_bytes(self, path, arc):
        with open(self.obj_path(path, arc), "rb") as f:
            return f.read()

    def tmp_left(self):
        if not os.path.isdir(self.dest):
            return []
        return [n for n in os.listdir(self.dest) if n.startswith(".tmp-")]


class SecretScanTests(unittest.TestCase):
    def test_secret_names(self):
        for n in (".env", "prod.env", "credentials.json", "id_rsa.pub", "My-SECRET.txt",
                  "notes.keep.json", ".netrc", "x.session", "cookies.db", "a.token", "token"):
            self.assertTrue(is_secret_name(n), n)
        for n in ("readme.md", "main.py", "envelope.txt"):
            self.assertFalse(is_secret_name(n), n)

    def test_secret_dirs(self):
        for n in (".ssh", "pgdata", "Profile-1", "my-user-data", "old_sessions_x", "COOKIES_DIR", "__pycache__"):
            self.assertTrue(is_secret_dir(n), n)
        self.assertFalse(is_secret_dir("app"))

    def test_each_pattern_reports_label_not_value(self):
        cases = {
            "Meta": tok("EAA", "A" * 40),
            "Telegram": tok("000000789:", "A" * 35),
            "PEM private key": tok("-----BEGIN ", "RSA ", "PRIVATE KEY-----"),
            "Anthropic sk-ant": tok("sk-ant-", "a" * 25),
            "OpenAI sk-": tok("sk-", "b" * 40),
            "JWT": tok("eyJ", "a" * 10, ".", "eyJ", "b" * 10, ".", "c" * 10),
            "Paperclip pcp_": tok("pcp_", "a" * 24),
            "GitHub": tok("ghp_", "a" * 36),
            "Google AIza": tok("AIza", "a" * 35),
            "AWS AKIA": tok("AKIA", "A" * 16),
            "Slack": tok("xox", "b-", "1" * 20),
        }
        for label, value in cases.items():
            got = find_secrets("x.txt", ("text " + value + " more").encode())
            self.assertIn(label, got)
            self.assertNotIn(value, str(got))

    def test_zip_and_docx_contents_scanned(self):
        token = tok("ghp_", "a" * 36)
        data = mkzip([("inner.txt", token)])
        self.assertIn("GitHub", find_secrets("pack.zip", data))
        self.assertIn("GitHub", find_secrets("doc.docx", data))

    def test_tar_gz_contents_scanned(self):
        token = tok("AKIA", "A" * 16)
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w") as t:
            body = token.encode()
            ti = tarfile.TarInfo("cfg.txt")
            ti.size = len(body)
            t.addfile(ti, io.BytesIO(body))
        gz = gzip.compress(buf.getvalue())
        self.assertIn("AWS AKIA", find_secrets("bundle.tar.gz", gz))

    def test_broken_archive_is_unverified(self):
        self.assertEqual(find_secrets("bad.zip", b"PK\x03\x04garbage"), [UNVERIFIED])

    def test_archive_nested_too_deep_is_unverified(self):
        z = mkzip([("hi.txt", "hi")])
        for _ in range(3):
            z = mkzip([("next.zip", z)])
        self.assertIn(UNVERIFIED, find_secrets("deep.zip", z))

    def test_unpack_limit_is_unverified(self):
        data = mkzip([("big.txt", "x" * 5000)])
        with mock.patch.object(secretscan, "MAX_UNPACK_BYTES", 100):
            self.assertIn(UNVERIFIED, find_secrets("big.zip", data))


class RunTests(Base):
    def test_full_copy_keeps_secrets_and_marks_them(self):
        self.write(self.src, ".env", "A=1")
        self.write(self.src, "secrets/master.key", "key-material")
        self.write(self.src, ".git/config", "[core]")
        self.write(self.src, ".claude/state.txt", "x")
        self.write(self.src, "notes.txt", "token: " + tok("ghp_", "a" * 36))
        res = self.run_at()
        arc = self.archive()
        names = self.members(arc)
        for want in ("files/honor/.env", "files/honor/secrets/master.key", "files/honor/.git/config",
                     "files/honor/.claude/state.txt", "files/honor/notes.txt"):
            self.assertIn(want, names)
        m = self.manifest(arc)
        self.assertIs(m["secret"], True)
        flags = {e["path"]: e["secret"] for e in m["files"]}
        self.assertTrue(flags[".env"])
        self.assertTrue(flags["secrets/master.key"])
        self.assertTrue(flags[".git/config"])
        self.assertTrue(flags["notes.txt"])
        self.assertFalse(flags["app/main.txt"])
        self.assertGreaterEqual(res["secret_files"], 4)
        self.assertNotIn(tok("ghp_", "a" * 36), str(res))

    def test_skip_dirs_pg_version_and_wal(self):
        self.write(self.src, "node_modules/x.js", "x")
        self.write(self.src, "__pycache__/y.pyc", "y")
        self.write(self.src, "venv/bin/z", "z")
        self.write(self.src, "cluster/PG_VERSION", "18\n")
        self.write(self.src, "cluster/base/1", "pagefile")
        self.write(self.src, "app.db-wal", "junk")
        self.run_at()
        arc = self.archive()
        names = self.members(arc)
        for bad in ("files/honor/node_modules/x.js", "files/honor/__pycache__/y.pyc",
                    "files/honor/venv/bin/z", "files/honor/app.db-wal"):
            self.assertNotIn(bad, names)
        self.assertFalse([n for n in names if n.startswith("files/honor/cluster/")])
        reasons = {s["path"]: s["reason"] for s in self.manifest(arc)["skipped"]}
        self.assertIn("node_modules", reasons)
        self.assertIn("cluster", reasons)
        self.assertIn("app.db-wal", reasons)

    def test_symlink_to_outside_not_copied(self):
        outside = self.write(self.root, "outside.txt", "secret outside")
        os.symlink(outside, os.path.join(self.src, "link.txt"))
        self.run_at()
        arc = self.archive()
        self.assertNotIn("files/honor/link.txt", self.members(arc))
        reasons = {s["path"]: s["reason"] for s in self.manifest(arc)["skipped"]}
        self.assertEqual(reasons.get("link.txt"), "симлинк")

    def test_sqlite_copied_by_backup_and_wal_skipped(self):
        db = os.path.join(self.src, "app.db")
        con = sqlite3.connect(db)
        con.execute("create table t (x integer)")
        con.execute("insert into t values (42)")
        con.commit()
        con.close()
        self.write(self.src, "app.db-wal", "junk")
        self.run_at()
        arc = self.archive()
        self.assertNotIn("files/honor/app.db-wal", self.members(arc))
        out = os.path.join(self.root, "extracted.db")
        with open(out, "wb") as f:
            f.write(self.obj_bytes(arc, "files/honor/app.db"))
        con = sqlite3.connect(out)
        self.assertEqual(con.execute("select x from t").fetchall(), [(42,)])
        con.close()

    def test_optional_missing_goes_to_skipped(self):
        cfg = self.cfg(sources=[{"name": "honor", "path": self.src, "optional": False},
                                {"name": "companies", "path": os.path.join(self.root, "nope"),
                                 "optional": True}])
        self.run_at(cfg)
        reasons = {s["source"]: s["reason"] for s in self.manifest(self.archive())["skipped"]}
        self.assertEqual(reasons.get("companies"), "нет (optional)")

    def test_missing_mandatory_source_refused(self):
        with self.assertRaises(BackupError) as cm:
            self.run_at(self.cfg(sources=[{"name": "honor", "path": os.path.join(self.root, "nope"),
                                           "optional": False}]))
        self.assertIn("не найден", str(cm.exception))
        self.assertEqual(self.copies(), [])

    def test_file_source_is_copied_as_file(self):
        token_file = self.write(self.root, "meta.token", "x")
        cfg = self.cfg(sources=[{"name": "meta", "path": token_file, "optional": False}])
        self.run_at(cfg)
        arc = self.archive()
        self.assertIn("files/meta/meta.token", self.members(arc))
        flags = {e["path"]: e["secret"] for e in self.manifest(arc)["files"]}
        self.assertTrue(flags["meta.token"])

    def test_unreadable_folder_refused(self):
        self.write(self.src, "locked/x.txt", "x")
        real = os.scandir

        def fake(p="."):
            if str(p).endswith("locked"):
                raise PermissionError(13, "Permission denied", str(p))
            return real(p)

        with mock.patch("os.scandir", fake):
            with self.assertRaises(BackupError) as cm:
                self.run_at()
        self.assertIn("locked", str(cm.exception))
        self.assertEqual(self.copies(), [])
        self.assertEqual(self.tmp_left(), [])

    def test_modes_and_manifest(self):
        self.run_at()
        arc = self.archive()
        self.assertEqual(os.stat(self.dest).st_mode & 0o777, 0o700)
        self.assertEqual(os.stat(os.path.join(self.dest, "objects")).st_mode & 0o777, 0o700)
        self.assertEqual(os.stat(self.snapdir()).st_mode & 0o777, 0o700)
        self.assertEqual(os.stat(arc).st_mode & 0o777, 0o600)
        self.assertEqual(os.stat(arc + ".sha256").st_mode & 0o777, 0o600)
        m = self.manifest(arc)
        for e in m["files"]:
            p = backup._obj_path(self.dest, e["sha256"])
            self.assertEqual(os.stat(p).st_mode & 0o777, 0o600, e["path"])
            self.assertEqual(os.stat(os.path.dirname(p)).st_mode & 0o777, 0o700)
        self.assertEqual(m["files_count"], 3)
        self.assertIs(m["secret"], True)
        self.assertIn("created", m)

    def test_db_dump_in_archive_with_counts(self):
        self.run_at()
        arc = self.archive()
        m = self.manifest(arc)
        self.assertEqual(m["db"]["path"], "db/paperclip-20261222-095500.sql.gz")
        self.assertEqual(m["db"]["name"], "paperclip-20261222-095500.sql.gz")
        self.assertEqual(m["db"]["tables"], 2)
        self.assertEqual(m["db"]["issues"], 3)
        self.assertIn("mtime", m["db"])
        self.assertIn(m["db"]["path"], self.members(arc))

    def test_db_null_archive_without_db(self):
        self.run_at(self.cfg(db=None))
        arc = self.archive()
        self.assertIsNone(self.manifest(arc)["db"])
        self.assertFalse([n for n in self.members(arc) if n.startswith("db/")])

    def test_dest_inside_source_refused(self):
        with self.assertRaises(BackupError):
            self.run_at(self.cfg(dest=os.path.join(self.src, "backups")))

    def test_lock_refuses_second_run(self):
        os.makedirs(self.dest, exist_ok=True)
        fd = os.open(os.path.join(self.dest, ".backup.lock"), os.O_RDWR | os.O_CREAT, 0o600)
        fcntl.flock(fd, fcntl.LOCK_EX)
        try:
            with self.assertRaises(BackupError) as cm:
                self.run_at()
            self.assertIn("lock", str(cm.exception))
        finally:
            os.close(fd)
        self.assertEqual(self.copies(), [])

    def test_not_enough_space_refused_before_anything(self):
        with mock.patch("backup.shutil.disk_usage", return_value=DiskUsage(GB, GB, 1)):
            with self.assertRaises(BackupError) as cm:
                self.run_at(self.cfg(min_free_gb=1))
        self.assertIn("мало места", str(cm.exception))
        self.assertEqual(self.copies(), [])
        self.assertFalse(os.path.exists(self.dest))

    def test_config_old_keys_refused(self):
        for key in ("dump_cmd", "count_cmd", "second_dir"):
            o = self.obj()
            o[key] = "x"
            with self.subTest(key):
                with self.assertRaises(BackupError) as cm:
                    backup.parse_config(o)
                self.assertIn(key, str(cm.exception))
        o = self.obj()
        o["db"]["env"] = {}
        with self.assertRaises(BackupError):
            backup.parse_config(o)

    def test_config_without_db_key_refused(self):
        o = self.obj()
        del o["db"]
        with self.assertRaises(BackupError):
            backup.parse_config(o)

    def test_old_tar_gz_copies_warned_and_untouched(self):
        os.makedirs(self.dest)
        old = os.path.join(self.dest, "paperclip-20261201-100000.tar.gz")
        with open(old, "wb") as f:
            f.write(b"old format")
        res = self.run_at()
        self.assertEqual(res["legacy"], ["paperclip-20261201-100000.tar.gz"])
        with open(old, "rb") as f:
            self.assertEqual(f.read(), b"old format")
        self.assertEqual(len(self.copies()), 1)

    def test_snapshot_written_after_objects_synced(self):
        seen = {}
        real_sync = os.sync

        def spy_sync():
            seen["snap_existed_at_sync"] = bool(self.copies())
            seen["objects_at_sync"] = os.path.isdir(os.path.join(self.dest, "objects"))
            real_sync()

        with mock.patch("backup.os.sync", spy_sync):
            self.run_at()
        self.assertTrue(seen["objects_at_sync"])
        self.assertFalse(seen["snap_existed_at_sync"])
        self.assertEqual(len(self.copies()), 1)

    def test_leftover_tmp_in_snapshots_removed_at_start(self):
        self.write(os.path.join(self.dest, "snapshots"), ".tmp-dead", "junk")
        self.run_at()
        self.assertEqual([n for n in os.listdir(self.snapdir()) if n.startswith(".tmp-")], [])


    def test_unfinished_snapshot_removed_at_run_start(self):
        self.run_at(when=T0)
        stray = os.path.join(self.snapdir(), "paperclip-20261201-000000.json.gz")
        with open(self.archive(0), "rb") as f:
            data = f.read()
        with open(stray, "wb") as f:
            f.write(data)  # без .sha256: снимок, на котором выключили ПК
        self.run_at(when=T0 + dt.timedelta(days=1))
        self.assertFalse(os.path.exists(stray))
        self.assertEqual(len(self.copies()), 2)

    def test_snapshot_with_mismatched_sha_kept_at_run_start(self):
        self.run_at(when=T0)
        bad = os.path.join(self.snapdir(), "paperclip-20261201-000000.json.gz")
        with open(self.archive(0), "rb") as f:
            data = f.read()
        with open(bad, "wb") as f:
            f.write(data)
        with open(bad + ".sha256", "w", encoding="utf-8") as f:
            f.write("00" * 32 + "\n")
        self.run_at(when=T0 + dt.timedelta(days=1))
        self.assertTrue(os.path.exists(bad))
        self.assertTrue(os.path.exists(bad + ".sha256"))


class StorageTests(Base):
    def test_second_run_does_not_rewrite_unchanged_objects(self):
        self.run_at(when=T0)
        objs = sorted(glob.glob(os.path.join(self.dest, "objects", "*", "*")))
        before = {p: (os.stat(p).st_ino, os.stat(p).st_mtime_ns) for p in objs}
        self.run_at(when=T0 + dt.timedelta(days=1))
        self.assertEqual(len(self.copies()), 2)
        for p in objs:
            st = os.stat(p)
            self.assertEqual((st.st_ino, st.st_mtime_ns), before[p], p)

    def test_changed_file_gets_new_object_old_kept(self):
        self.run_at(when=T0)
        self.write(self.src, "app/main.txt", "changed!")
        self.run_at(when=T0 + dt.timedelta(days=1))
        a, b = self.copies()
        self.assertNotEqual(self.obj_path(self.snapdir() + "/" + a, "files/honor/app/main.txt"),
                            self.obj_path(self.snapdir() + "/" + b, "files/honor/app/main.txt"))

    def test_object_name_is_sha256_of_content(self):
        import hashlib
        self.run_at()
        m = self.manifest(self.archive())
        for e in m["files"]:
            p = backup._obj_path(self.dest, e["sha256"])
            self.assertEqual(os.path.basename(p), e["sha256"])
            with open(p, "rb") as f:
                self.assertEqual(hashlib.sha256(f.read()).hexdigest(), e["sha256"])


class CopyErrorTests(Base):
    def test_read_error_during_copy_stays_an_error(self):
        """Preflight прошёл, но чтение упало уже при копировании: это всё равно ошибка, копия не готова."""
        real = backup._store_file
        calls = {"n": 0}

        def broken(dest, tmpdir, path):
            calls["n"] += 1
            if calls["n"] == 2:
                raise OSError(5, "Input/output error")
            return real(dest, tmpdir, path)

        with mock.patch.object(backup, "_store_file", broken):
            with self.assertRaises(BackupError) as cm:
                self.run_at()
        self.assertIn("не могу прочитать файл", str(cm.exception))
        self.assertEqual(self.copies(), [])
        self.assertEqual(self.tmp_left(), [])


class DumpPickTests(Base):
    """Выбор целого дампа Paperclip."""

    def test_newest_unfinished_takes_previous(self):
        with open(self.put_dump("paperclip-20261222-100000.sql.gz"), "rb") as f:
            full = f.read()
        self.put_dump("paperclip-20261222-100000.sql.gz", data=full[: len(full) // 2])
        res = self.run_at()
        self.assertEqual(res["db"]["name"], "paperclip-20261222-095500.sql.gz")
        self.assertTrue(any("100000" in n for n in res["db"]["notes"]))

    def test_sibling_sql_means_not_whole(self):
        self.put_dump("paperclip-20261222-100000.sql.gz")
        self.write(self.dbdir, "paperclip-20261222-100000.sql", "half written")
        res = self.run_at()
        self.assertEqual(res["db"]["name"], "paperclip-20261222-095500.sql.gz")

    def test_no_commit_means_not_whole(self):
        self.put_dump("paperclip-20261222-100000.sql.gz", commit=False)
        res = self.run_at()
        self.assertEqual(res["db"]["name"], "paperclip-20261222-095500.sql.gz")
        self.assertTrue(any("COMMIT" in n for n in res["db"]["notes"]))

    def test_empty_dump_means_not_whole(self):
        self.put_dump("paperclip-20261222-100000.sql.gz", data=b"")
        res = self.run_at()
        self.assertEqual(res["db"]["name"], "paperclip-20261222-095500.sql.gz")

    def test_growing_during_settle_means_not_whole(self):
        newest = self.put_dump("paperclip-20261222-100000.sql.gz")
        real_sleep = time.sleep
        calls = {"n": 0}

        def grow(sec):
            calls["n"] += 1
            if calls["n"] == 1:
                with open(newest, "ab") as f:
                    f.write(b"more bytes being written")
            real_sleep(0)

        with mock.patch("backup.time.sleep", grow):
            res = self.run_at(self.cfg(db=dict(self.obj()["db"], settle_seconds=1)))
        self.assertEqual(res["db"]["name"], "paperclip-20261222-095500.sql.gz")

    def test_settle_change_reason_is_settle_check(self):
        newest = self.put_dump("paperclip-20261222-100000.sql.gz")
        real_sleep = time.sleep

        def grow(sec):
            with open(newest, "ab") as f:
                f.write(b"more bytes being written")
            real_sleep(0)

        with mock.patch("backup.time.sleep", grow):
            res = self.run_at(self.cfg(db=dict(self.obj()["db"], settle_seconds=1)))
        self.assertEqual(res["db"]["name"], "paperclip-20261222-095500.sql.gz")
        self.assertTrue(any("за время проверки" in n for n in res["db"]["notes"]), res["db"]["notes"])

    def test_change_during_copy_refused_by_final_check(self):
        newest = self.put_dump("paperclip-20261222-100000.sql.gz")
        real_copy = shutil.copyfileobj
        calls = {"n": 0}

        def grow_then_copy(fsrc, fdst, length=0):
            calls["n"] += 1
            if calls["n"] == 1:
                with open(newest, "ab") as f:
                    f.write(b"more bytes being written")
            return real_copy(fsrc, fdst, length)

        with mock.patch("backup.shutil.copyfileobj", grow_then_copy):
            res = self.run_at()
        self.assertEqual(res["db"]["name"], "paperclip-20261222-095500.sql.gz")
        self.assertTrue(any("менялся во время копирования" in n for n in res["db"]["notes"]), res["db"]["notes"])

    def test_no_final_delimiter_means_not_whole(self):
        text = paperclip_dump_text()
        cut = text[:text.rfind(DELIM)]
        self.put_dump("paperclip-20261222-100000.sql.gz", data=gzip.compress(cut.encode("utf-8")))
        res = self.run_at()
        self.assertEqual(res["db"]["name"], "paperclip-20261222-095500.sql.gz")
        self.assertTrue(any("нет разделителя" in n for n in res["db"]["notes"]), res["db"]["notes"])

    def test_old_dump_refused(self):
        self.put_dump("paperclip-20261222-100000.sql.gz", age_s=4 * 3600)
        os.remove(os.path.join(self.dbdir, "paperclip-20261222-095500.sql.gz"))
        with self.assertRaises(BackupError) as cm:
            self.run_at()
        self.assertIn("старше", str(cm.exception))
        self.assertEqual(self.copies(), [])

    def test_no_whole_dump_refused(self):
        os.remove(os.path.join(self.dbdir, "paperclip-20261222-095500.sql.gz"))
        self.put_dump("paperclip-20261222-095500.sql.gz", commit=False)
        with self.assertRaises(BackupError) as cm:
            self.run_at()
        self.assertIn("целых дампов нет", str(cm.exception))
        self.assertEqual(self.copies(), [])
        self.assertEqual(self.tmp_left(), [])

    def test_no_dump_folder_refused(self):
        with self.assertRaises(BackupError) as cm:
            self.run_at(self.cfg(db={"backups_dir": os.path.join(self.root, "none"),
                                     "max_age_hours": 3, "settle_seconds": 0}))
        self.assertIn("не найдена", str(cm.exception))


class PreflightTests(Base):
    """Проверка ДО записей: один отказ со всем списком проблем."""

    def test_all_problems_listed_before_any_write(self):
        self.write(self.src, "locked/x.txt", "x")
        self.write(self.src, "locked2/y.txt", "y")
        real = os.scandir

        def fake(p="."):
            if str(p).endswith(("locked", "locked2")):
                raise PermissionError(13, "Permission denied", str(p))
            return real(p)

        cfg = self.cfg(sources=[{"name": "honor", "path": self.src, "optional": False},
                                {"name": "gone", "path": os.path.join(self.root, "nope"), "optional": False}],
                       db={"backups_dir": os.path.join(self.root, "none"), "max_age_hours": 3,
                           "settle_seconds": 0})
        with mock.patch("os.scandir", fake):
            with self.assertRaises(BackupError) as cm:
                self.run_at(cfg)
        msg = str(cm.exception)
        self.assertIn("locked", msg)
        self.assertIn("locked2", msg)
        self.assertIn("nope", msg)
        self.assertIn("none", msg)
        self.assertIn("всего 4", msg)
        self.assertEqual(len([ln for ln in msg.splitlines() if ln.startswith("  - ")]), 4)
        self.assertFalse(os.path.exists(self.dest))

    def test_unreadable_file_listed_with_path_and_reason(self):
        bad = self.write(self.src, "app/secret.txt", "x")
        real_open = os.open

        def fake_open(p, flags, *a, **kw):
            if str(p) == bad:
                raise PermissionError(13, "Permission denied")
            return real_open(p, flags, *a, **kw)

        with mock.patch("backup.os.open", fake_open):
            with self.assertRaises(BackupError) as cm:
                self.run_at()
        msg = str(cm.exception)
        self.assertIn("secret.txt", msg)
        self.assertIn("Permission denied", msg)
        self.assertIn("всего 1", msg)
        self.assertFalse(os.path.exists(self.dest))

    def test_problem_list_is_one_line_per_path(self):
        self.write(self.src, "a/one.txt", "1")
        real_open = os.open

        def fake_open(p, flags, *a, **kw):
            if str(p).endswith(("one.txt", "notes.md")):
                raise PermissionError(13, "Permission denied")
            return real_open(p, flags, *a, **kw)

        with mock.patch("backup.os.open", fake_open):
            with self.assertRaises(BackupError) as cm:
                self.run_at()
        lines = [ln for ln in str(cm.exception).splitlines() if ln.startswith("  - ")]
        self.assertEqual(len(lines), 2)
        self.assertIn("всего 2", str(cm.exception))

    def test_clean_sources_pass_without_listing(self):
        self.run_at()
        self.assertEqual(len(self.copies()), 1)


class FreeSpaceTests(Base):
    def test_below_min_gb_refused_with_path_and_numbers(self):
        cfg = self.cfg(min_free_gb=20, free_check_paths=[self.root])
        with mock.patch("backup.shutil.disk_usage", return_value=DiskUsage(100 * GB, 90 * GB, 10 * GB)):
            with self.assertRaises(BackupError) as cm:
                self.run_at(cfg)
        msg = str(cm.exception)
        self.assertIn(self.root, msg)
        self.assertIn("свободно 10.00 ГБ, нужно не меньше 20.00 ГБ", msg)
        self.assertFalse(os.path.exists(self.dest))

    def test_missing_check_path_refused(self):
        missing = os.path.join(self.root, "mnt-c")
        with self.assertRaises(BackupError) as cm:
            self.run_at(self.cfg(free_check_paths=[missing]))
        self.assertIn(missing, str(cm.exception))
        self.assertIn("путь не найден", str(cm.exception))
        self.assertFalse(os.path.exists(self.dest))

    def test_dest_must_hold_min_plus_new_bytes(self):
        cfg = self.cfg(min_free_gb=0, db=None)
        with mock.patch("backup.shutil.disk_usage", return_value=DiskUsage(GB, GB, 5)):
            with self.assertRaises(BackupError) as cm:
                self.run_at(cfg)
        self.assertIn("новые файлы", str(cm.exception))
        self.assertFalse(os.path.exists(self.dest))

    def test_unchanged_files_do_not_count_as_new(self):
        cfg = self.cfg(min_free_gb=0, db=None)
        self.run_at(cfg, when=T0)
        with mock.patch("backup.shutil.disk_usage", return_value=DiskUsage(GB, GB, 0)):
            self.run_at(cfg, when=T0 + dt.timedelta(days=1))
            self.assertEqual(len(self.copies()), 2)
            self.write(self.src, "app/main.txt", "changed content")
            with self.assertRaises(BackupError):
                self.run_at(cfg, when=T0 + dt.timedelta(days=2))
        self.assertEqual(len(self.copies()), 2)

    def test_config_min_free_mb_refused(self):
        o = self.obj()
        o["min_free_mb"] = 500
        with self.assertRaises(BackupError) as cm:
            backup.parse_config(o)
        self.assertIn("min_free_mb", str(cm.exception))

    def test_config_min_free_gb_validated(self):
        o = self.obj(min_free_gb=-1)
        with self.assertRaises(BackupError):
            backup.parse_config(o)
        o = self.obj(free_check_paths="/")
        with self.assertRaises(BackupError):
            backup.parse_config(o)
        self.assertEqual(backup.parse_config(self.obj())["min_free_gb"], 0)
        o = self.obj()
        del o["min_free_gb"]
        self.assertEqual(backup.parse_config(o)["min_free_gb"], backup.DEFAULT_MIN_FREE_GB)

    def test_free_check_paths_default_is_root_and_c(self):
        o = self.obj()
        del o["free_check_paths"]
        self.assertEqual(backup.parse_config(o)["free_check_paths"], ["/", "/mnt/c"])


class SecondTests(Base):
    def second_dir(self):
        return os.path.join(self.root, "second")

    def test_second_without_encrypt_refused_local_kept(self):
        second = self.second_dir()
        with self.assertRaises(BackupError) as cm:
            self.run_at(self.cfg(second={"dir": second, "encrypt_cmd": None}))
        self.assertIn("без шифрования наружу не отправляю", str(cm.exception))
        self.assertEqual(len(self.copies()), 1)
        self.assertFalse(os.path.exists(second))

    def test_second_cat_refused(self):
        second = self.second_dir()
        with self.assertRaises(BackupError) as cm:
            self.run_at(self.cfg(second={"dir": second, "encrypt_cmd": ["cat"]}))
        self.assertIn("gzip", str(cm.exception))
        self.assertEqual([n for n in os.listdir(second) if not n.startswith(".")], [])
        self.assertEqual([n for n in os.listdir(second) if n.startswith(".tmp-")], [])
        self.assertEqual(len(self.copies()), 1)

    def test_second_with_real_transform_writes_enc(self):
        second = self.second_dir()
        self.run_at(self.cfg(second={"dir": second, "encrypt_cmd": [PY, "-I", self.xor]}))
        names = sorted(os.listdir(second))
        enc = [n for n in names if n.endswith(".enc")]
        base = self.copies()[0][:-len(".json.gz")]
        self.assertEqual(enc, [base + ".tar.gz.enc"])
        self.assertIn(enc[0] + ".sha256", names)
        self.assertFalse([n for n in names if n.endswith(".json.gz")])
        path = os.path.join(second, enc[0])
        self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)
        self.assertEqual(os.stat(path + ".sha256").st_mode & 0o777, 0o600)
        self.assertTrue(backup._is_good(path))
        with open(path, "rb") as f:
            raw = f.read()
        self.assertNotEqual(raw[:2], b"\x1f\x8b")
        plain = bytes(b ^ 0x5A for b in raw)
        self.assertEqual(plain[:2], b"\x1f\x8b")
        with tarfile.open(fileobj=io.BytesIO(plain), mode="r:gz") as t:
            names = t.getnames()
            self.assertEqual(t.extractfile("files/honor/app/main.txt").read(), b"hello")
        self.assertIn("files/honor/app/main.txt", names)
        self.assertIn("manifest.json", names)
        self.assertIn("db/paperclip-20261222-095500.sql.gz", names)

    def test_second_nonzero_exit_refused(self):
        second = self.second_dir()
        with self.assertRaises(BackupError) as cm:
            self.run_at(self.cfg(second={"dir": second, "encrypt_cmd": [PY, "-I", "-c", "import sys; sys.exit(3)"]}))
        self.assertIn("кодом 3", str(cm.exception))
        self.assertEqual([n for n in os.listdir(second) if n.endswith(".enc")], [])

    def test_second_empty_output_refused(self):
        second = self.second_dir()
        with self.assertRaises(BackupError) as cm:
            self.run_at(self.cfg(second={"dir": second,
                                         "encrypt_cmd": [PY, "-I", "-c", "import sys; sys.stdin.buffer.read()"]}))
        self.assertIn("пустой", str(cm.exception))
        self.assertEqual([n for n in os.listdir(second) if n.endswith(".enc")], [])

    def test_second_rotation_keeps_seven_days(self):
        second = self.second_dir()
        os.makedirs(second)
        for day in range(1, 11):
            name = f"paperclip-202612{day:02d}-100000.tar.gz.enc"
            p = os.path.join(second, name)
            with open(p, "wb") as f:
                f.write(b"enc " + name.encode())
            backup._write_sha(p)
        backup.rotate_dir(second, backup.ENC_RE)
        left = sorted(n for n in os.listdir(second) if n.endswith(".enc"))
        self.assertEqual(len(left), 7)
        self.assertIn("paperclip-20261210-100000.tar.gz.enc", left)

    def test_second_leftover_tmp_removed_at_run_start(self):
        second = self.second_dir()
        self.write(second, ".tmp-dead2/paperclip.sql", "DUMP2")
        self.write(second, ".tmp-file2", "left2")
        self.write(self.dest, ".tmp-dead/inner/paperclip.sql", "DUMP")
        self.write(self.dest, ".tmp-file", "left")
        self.run_at(self.cfg(second={"dir": second, "encrypt_cmd": [PY, "-I", self.xor]}))
        self.assertEqual(self.tmp_left(), [])
        self.assertEqual([n for n in os.listdir(second) if n.startswith(".tmp-")], [])
        self.assertEqual(len(self.copies()), 1)

    def test_second_inside_source_refused(self):
        with self.assertRaises(BackupError):
            self.run_at(self.cfg(second={"dir": os.path.join(self.src, "s"), "encrypt_cmd": None}))


class IntegrityTests(Base):
    def test_truncated_archive_not_good(self):
        self.run_at()
        arc = self.archive()
        with open(arc, "rb") as f:
            data = f.read()
        with open(arc, "wb") as f:
            f.write(data[: len(data) // 2])
        self.assertFalse(backup._is_good(arc))
        self.assertFalse(backup._snapshot_good(arc))

    def test_archive_without_sha_not_good(self):
        self.run_at()
        arc = self.archive()
        os.remove(arc + ".sha256")
        self.assertFalse(backup._is_good(arc))

    def test_interrupt_midway_leaves_no_copy(self):
        real = backup._store_file
        calls = {"n": 0}

        def flaky(dest, tmpdir, path):
            calls["n"] += 1
            if calls["n"] == 2:
                raise KeyboardInterrupt
            return real(dest, tmpdir, path)

        with mock.patch.object(backup, "_store_file", flaky):
            with self.assertRaises(KeyboardInterrupt):
                self.run_at()
        self.assertEqual(self.copies(), [])
        self.assertEqual(self.tmp_left(), [])

    def test_interrupt_before_sha_leaves_no_good_copy(self):
        def boom(_path):
            raise KeyboardInterrupt

        with mock.patch.object(backup, "_write_sha", boom):
            with self.assertRaises(KeyboardInterrupt):
                self.run_at()
        self.assertEqual(self.copies(), [])
        self.assertEqual(self.tmp_left(), [])

    def test_interrupt_keeps_previous_good_copy(self):
        self.run_at(when=T0)

        def boom(_path):
            raise KeyboardInterrupt

        with mock.patch.object(backup, "_write_sha", boom):
            with self.assertRaises(KeyboardInterrupt):
                self.run_at(when=T0 + dt.timedelta(days=1))
        good = [p for p in backup._list_archives(self.snapdir(), backup.SNAP_RE) if backup._snapshot_good(p)]
        self.assertEqual(len(good), 1)
        self.assertTrue(good[0].endswith("100000.json.gz"))


class VerifyTests(Base):
    def rewrite(self, path, fn):
        """Меняет manifest снимка и пересчитывает его sha256 (как будто это честная копия)."""
        m = self.manifest(path)
        fn(m)
        backup._write_snapshot_file(path, m)

    def tamper(self, arc, data):
        """Портит объект по имени в копии (размер не меняем, sha256 перестаёт сходиться)."""
        p = self.obj_path(arc, "files/honor/app/main.txt")
        with open(p, "wb") as f:
            f.write(data)

    def test_verify_ok_without_pg(self):
        self.run_at()
        lines = backup.verify(self.cfg())
        self.assertTrue(any("не поднималась" in x for x in lines))
        self.assertTrue(any("совпало с manifest" in x for x in lines))

    def test_verify_db_null_ok(self):
        self.run_at(self.cfg(db=None))
        lines = backup.verify(self.cfg(db=None))
        self.assertTrue(any("базы в копии нет" in x for x in lines))

    def test_verify_broken_newest_no_fallback(self):
        self.run_at(when=T0)
        self.run_at(when=T0 + dt.timedelta(days=1))
        newest = self.archive(1)
        with open(newest, "rb") as f:
            data = f.read()
        with open(newest, "wb") as f:
            f.write(data[: len(data) // 2])
        with self.assertRaises(BackupError) as cm:
            backup.verify(self.cfg())
        self.assertIn("битая", str(cm.exception))

    def test_verify_manifest_issues_mismatch(self):
        self.run_at()
        arc = self.archive()
        self.rewrite(arc, lambda m: m["db"].update(issues=1000))
        with self.assertRaises(BackupError) as cm:
            backup.verify(self.cfg())
        self.assertIn("задач", str(cm.exception))

    def test_verify_without_secret_flag_fails(self):
        self.run_at()
        arc = self.archive()
        self.rewrite(arc, lambda m: m.pop("secret"))
        with self.assertRaises(BackupError) as cm:
            backup.verify(self.cfg())
        self.assertIn("secret", str(cm.exception))

    def test_verify_tampered_object_is_seen(self):
        self.run_at()
        arc = self.archive()
        self.tamper(arc, b"HELLX")
        with self.assertRaises(BackupError) as cm:
            backup.verify(self.cfg())
        self.assertIn("sha256", str(cm.exception))
        self.assertIn("files/honor/app/main.txt", str(cm.exception))

    def test_verify_renames_bad_object_to_bad(self):
        self.run_at()
        arc = self.archive()
        p = self.obj_path(arc, "files/honor/app/main.txt")
        self.tamper(arc, b"HELLX")
        with self.assertRaises(BackupError):
            backup.verify(self.cfg())
        self.assertFalse(os.path.exists(p))
        self.assertTrue(os.path.exists(p + ".bad"))

    def test_verify_lists_all_bad_and_missing_objects(self):
        self.run_at()
        arc = self.archive()
        self.tamper(arc, b"HELLX")
        os.remove(self.obj_path(arc, "files/honor/data/notes.md"))
        with self.assertRaises(BackupError) as cm:
            backup.verify(self.cfg())
        msg = str(cm.exception)
        self.assertIn("files/honor/app/main.txt", msg)
        self.assertIn("files/honor/data/notes.md", msg)
        self.assertIn("всего 2", msg)

    def test_next_run_rewrites_renamed_object(self):
        self.run_at(when=T0)
        arc = self.archive()
        self.tamper(arc, b"HELLX")
        with self.assertRaises(BackupError):
            backup.verify(self.cfg())
        self.run_at(when=T0 + dt.timedelta(days=1))
        newest = self.archive(1)
        lines = backup.verify(self.cfg())
        self.assertTrue(any("маркер проверки записан" in x for x in lines))
        self.assertEqual(self.obj_bytes(newest, "files/honor/app/main.txt"), b"hello")

    def test_verify_extra_entry_fails_state(self):
        self.run_at()
        arc = self.archive()

        def add(m):
            extra = dict(m["files"][0])
            extra["path"] = "extra.txt"
            extra["archive"] = "files/honor/extra.txt"
            m["files"].append(extra)

        self.rewrite(arc, add)
        with self.assertRaises(BackupError) as cm:
            backup.verify(self.cfg())
        self.assertIn("состав", str(cm.exception))

    def test_verify_success_writes_marker_failure_removes_it(self):
        self.run_at()
        arc = self.archive()
        backup.verify(self.cfg())
        self.assertTrue(os.path.isfile(arc + ".ok"))
        with open(arc + ".ok", encoding="utf-8") as f:
            self.assertIn("sha256", f.read())
        self.tamper(arc, b"HELLX")
        with self.assertRaises(BackupError):
            backup.verify(self.cfg())
        self.assertFalse(os.path.exists(arc + ".ok"))

    def test_verify_marker_is_per_copy(self):
        self.run_at(when=T0)
        first = self.archive(0)
        backup.verify(self.cfg())
        self.run_at(when=T0 + dt.timedelta(days=1))
        self.assertTrue(os.path.isfile(first + ".ok"))
        self.assertFalse(os.path.exists(self.archive(1) + ".ok"))


class RotateTests(Base):
    def make_copy(self, when, kind="good"):
        name = "paperclip-" + when.strftime(backup.TIME_FMT) + ".json.gz"
        path = os.path.join(self.snapdir(), name)
        os.makedirs(self.snapdir(), exist_ok=True)
        m = {"created": when.isoformat(), "secret": True, "files_count": 0, "files": [], "skipped": [],
             "db": None}
        if kind == "good":
            backup._write_snapshot_file(path, m)
        elif kind == "nosha":
            with open(path, "wb") as f:
                f.write(gzip.compress(json.dumps(m).encode("utf-8"), mtime=0))
        elif kind == "wrong":
            backup._write_snapshot_file(path, m)
            with open(path + ".sha256", "w") as f:
                f.write("0" * 64 + "\n")
        return name

    def rotate_snaps(self, marked=True):
        return backup.rotate_dir(self.snapdir(), backup.SNAP_RE, backup._snapshot_good, marked=marked)

    def test_seven_days_four_weeks_three_months(self):
        names = {}
        day = dt.datetime(2026, 10, 20, 10)
        while day <= dt.datetime(2026, 12, 22, 10):
            names[day.date()] = self.make_copy(day)
            day += dt.timedelta(days=1)
        self.rotate_snaps()
        from datetime import date
        keep = {names[date(2026, 12, d)] for d in range(16, 23)}
        keep |= {names[date(2026, 12, 13)], names[date(2026, 12, 6)]}
        keep |= {names[date(2026, 11, 30)], names[date(2026, 10, 31)]}
        self.assertEqual(set(self.copies()), keep)

    def test_old_months_dropped_when_days_and_weeks_are_full(self):
        aug = self.make_copy(dt.datetime(2026, 8, 15, 10))
        sep = self.make_copy(dt.datetime(2026, 9, 15, 10))
        oct_ = self.make_copy(dt.datetime(2026, 10, 15, 10))
        nov = self.make_copy(dt.datetime(2026, 11, 15, 10))
        dec = [self.make_copy(dt.datetime(2026, 12, d, 10)) for d in range(9, 16)]
        removed = self.rotate_snaps(marked=False)
        self.assertEqual(sorted(removed), sorted([aug, sep]))
        self.assertEqual(set(self.copies()), set([oct_, nov] + dec))

    def test_marked_copy_is_kept(self):
        marked = self.make_copy(dt.datetime(2026, 8, 1, 10))
        open(os.path.join(self.snapdir(), marked + ".ok"), "w").close()
        self.make_copy(dt.datetime(2026, 10, 5, 10))
        self.make_copy(dt.datetime(2026, 11, 5, 10))
        for d in range(1, 11):
            self.make_copy(dt.datetime(2026, 12, d, 10))
        self.rotate_snaps(marked=True)
        self.assertIn(marked, self.copies())

    def test_marked_copy_removed_without_marker_rule(self):
        old = self.make_copy(dt.datetime(2026, 8, 1, 10))
        self.make_copy(dt.datetime(2026, 10, 5, 10))
        self.make_copy(dt.datetime(2026, 11, 5, 10))
        for d in range(1, 11):
            self.make_copy(dt.datetime(2026, 12, d, 10))
        self.rotate_snaps(marked=False)
        self.assertNotIn(old, self.copies())

    def test_bad_copies_do_not_evict_the_only_good_one(self):
        good = self.make_copy(dt.datetime(2026, 10, 1, 10))
        bad = [self.make_copy(dt.datetime(2026, 12, d, 10), kind="nosha") for d in range(1, 11)]
        bad += [self.make_copy(dt.datetime(2026, 12, d, 10), kind="wrong") for d in range(11, 21)]
        removed = self.rotate_snaps()
        self.assertEqual(removed, [])
        self.assertEqual(set(self.copies()), set([good] + bad))
        self.assertTrue(backup._snapshot_good(os.path.join(self.snapdir(), good)))


class GcTests(Base):
    def stray(self):
        sha = "ff" * 32
        d = os.path.join(self.dest, "objects", "ff")
        os.makedirs(d, exist_ok=True)
        p = os.path.join(d, sha)
        with open(p, "wb") as f:
            f.write(b"nobody refers to me")
        return p

    def test_gc_removes_unreferenced_and_keeps_referenced(self):
        self.run_at(when=T0)
        stray = self.stray()
        used = backup._obj_path(self.dest, self.manifest(self.archive())["files"][0]["sha256"])
        backup.rotate(self.cfg())
        self.assertFalse(os.path.exists(stray))
        self.assertTrue(os.path.exists(used))

    def test_gc_drops_objects_of_removed_copy(self):
        self.run_at(when=T0)
        old_snap = self.archive()
        old_obj = backup._obj_path(self.dest, self.manifest(old_snap)["files"][0]["sha256"])
        self.write(self.src, "app/main.txt", "changed!")
        self.run_at(when=T0 + dt.timedelta(days=1))
        os.remove(old_snap)
        os.remove(old_snap + ".sha256")
        out = backup.rotate(self.cfg())
        self.assertGreaterEqual(out["gc"], 1)
        self.assertFalse(os.path.exists(old_obj))
        self.assertEqual(len(self.copies()), 1)
        lines = backup.verify(self.cfg())
        self.assertTrue(any("совпало" in x for x in lines))

    def test_gc_refused_with_broken_snapshot(self):
        self.run_at(when=T0)
        self.run_at(when=T0 + dt.timedelta(days=1))
        stray = self.stray()
        os.remove(self.archive(0) + ".sha256")
        out = backup.rotate(self.cfg())
        self.assertTrue(os.path.exists(stray))
        self.assertTrue(any("НЕ чищу" in w for w in out["warn"]))
        self.assertEqual(out["gc"], 0)

    def test_gc_does_not_touch_objects_of_unreadable_snapshot_folder(self):
        self.run_at()
        stray = self.stray()
        with open(self.archive(), "wb") as f:
            f.write(b"not gzip at all")
        n, warn = backup.gc_objects(self.dest)
        self.assertEqual(n, 0)
        self.assertTrue(warn)
        self.assertTrue(os.path.exists(stray))

    def test_gc_keeps_objects_when_no_snapshot_at_all(self):
        stray = self.stray()
        n, warn = backup.gc_objects(self.dest)
        self.assertEqual(n, 0)
        self.assertTrue(any("годного снимка" in w for w in warn))
        self.assertTrue(os.path.exists(stray))


class RestoreTests(Base):
    def setUp(self):
        super().setUp()
        self.run_at()

    def test_restore_into_new_folder(self):
        target = os.path.join(self.root, "restored")
        backup.restore(self.cfg(), target)
        with open(os.path.join(target, "files", "honor", "app", "main.txt")) as f:
            self.assertEqual(f.read(), "hello")
        name = self.manifest(self.archive())["db"]["name"]
        self.assertTrue(os.path.isfile(os.path.join(target, "db", name)))
        self.assertTrue(os.path.isfile(os.path.join(target, "manifest.json")))
        self.assertEqual(os.stat(target).st_mode & 0o777, 0o700)
        self.assertEqual(os.stat(os.path.join(target, "files", "honor", "app", "main.txt")).st_mode & 0o777, 0o600)

    def test_restore_refusals(self):
        empty = os.path.join(self.root, "empty")
        os.makedirs(empty)
        full = os.path.join(self.root, "full")
        os.makedirs(full)
        with open(os.path.join(full, "x"), "w") as f:
            f.write("x")
        link = os.path.join(self.root, "lnk")
        os.symlink(empty, link)
        cases = {
            "источник": self.src,
            "внутри источника": os.path.join(self.src, "sub"),
            "родитель источника": self.root,
            "папка копий": self.dest,
            "внутри папки копий": os.path.join(self.dest, "x"),
            "корень": "/",
            "непустая папка": full,
            "симлинк": link,
        }
        for label, target in cases.items():
            with self.subTest(label):
                with self.assertRaises(BackupError):
                    backup.restore(self.cfg(), target)
        self.assertFalse(os.path.exists(os.path.join(self.src, "sub")))

    def test_restore_requires_to(self):
        with self.assertRaises(BackupError):
            backup.restore(self.cfg(), "")

    def test_restore_refuses_broken_archive_before_extract(self):
        arc = self.archive()
        with open(arc, "rb") as f:
            data = f.read()
        with open(arc, "wb") as f:
            f.write(data[: len(data) // 2])
        target = os.path.join(self.root, "restored")
        with self.assertRaises(BackupError):
            backup.restore(self.cfg(), target)
        self.assertFalse(os.path.exists(target))

    def test_restore_old_snapshot_gives_old_content(self):
        old = self.archive()
        self.write(self.src, "app/main.txt", "changed later")
        self.run_at(when=T0 + dt.timedelta(days=1))
        target = os.path.join(self.root, "restored-old")
        backup.restore(self.cfg(), target, archive=old)
        with open(os.path.join(target, "files", "honor", "app", "main.txt")) as f:
            self.assertEqual(f.read(), "hello")

    def test_restore_default_is_newest(self):
        self.write(self.src, "app/main.txt", "newest")
        self.run_at(when=T0 + dt.timedelta(days=1))
        target = os.path.join(self.root, "restored-new")
        backup.restore(self.cfg(), target)
        with open(os.path.join(target, "files", "honor", "app", "main.txt")) as f:
            self.assertEqual(f.read(), "newest")

    def test_restore_bad_object_fails_and_removes_target(self):
        arc = self.archive()
        p = backup._obj_path(self.dest, self.manifest(arc)["files"][0]["sha256"])
        with open(p, "wb") as f:
            f.write(b"HELLX")
        target = os.path.join(self.root, "restored-bad")
        with self.assertRaises(BackupError) as cm:
            backup.restore(self.cfg(), target)
        self.assertIn("sha256", str(cm.exception))
        self.assertFalse(os.path.exists(target))

    def test_restore_missing_object_refused_before_target(self):
        arc = self.archive()
        os.remove(backup._obj_path(self.dest, self.manifest(arc)["files"][0]["sha256"]))
        target = os.path.join(self.root, "restored-missing")
        with self.assertRaises(BackupError):
            backup.restore(self.cfg(), target)
        self.assertFalse(os.path.exists(target))

    def test_restore_refuses_bad_manifest_path(self):
        arc = self.archive()
        backup._write_snapshot_file(arc, dict(self.manifest(arc),
                                              files=[dict(self.manifest(arc)["files"][0],
                                                          archive="files/../../evil")] +
                                              self.manifest(arc)["files"][1:]))
        target = os.path.join(self.root, "restored-evil")
        with self.assertRaises(BackupError):
            backup.restore(self.cfg(), target)
        self.assertFalse(os.path.exists(target))


class SourceSafetyTests(Base):
    """Файл источника могут подменить симлинком или FIFO между обходом и чтением."""

    def _tmp(self):
        os.makedirs(self.dest, exist_ok=True)
        return tempfile.mkdtemp(prefix=".tmp-", dir=self.dest)

    def _sqlite_file(self, path):
        con = sqlite3.connect(path)
        con.execute("create table t (x integer)")
        con.commit()
        con.close()
        return path

    def test_store_refuses_symlink(self):
        real = self.write(self.root, "real.txt", "plain")
        link = os.path.join(self.root, "link.txt")
        os.symlink(real, link)
        with self.assertRaises(BackupError):
            backup._store_file(self.dest, self._tmp(), link)
        self.assertFalse(os.path.exists(os.path.join(self.dest, "objects")))

    def test_is_sqlite_refuses_symlink(self):
        real = self._sqlite_file(os.path.join(self.root, "real.db"))
        link = os.path.join(self.root, "link.db")
        os.symlink(real, link)
        with self.assertRaises(BackupError):
            backup._is_sqlite(link)

    def test_sqlite_copy_refuses_symlink(self):
        real = self._sqlite_file(os.path.join(self.root, "real.db"))
        link = os.path.join(self.root, "link.db")
        os.symlink(real, link)
        dst = os.path.join(self.root, "copy.db")
        with self.assertRaises(BackupError):
            backup._sqlite_copy(link, dst)
        self.assertFalse(os.path.lexists(dst))

    def test_store_refuses_fifo_without_hanging(self):
        import signal
        fifo = os.path.join(self.root, "pipe")
        os.mkfifo(fifo)

        def on_alarm(signum, frame):
            raise TimeoutError("open() на FIFO завис")

        old = signal.signal(signal.SIGALRM, on_alarm)
        signal.alarm(5)
        try:
            with self.assertRaises(BackupError):
                backup._store_file(self.dest, self._tmp(), fifo)
        finally:
            signal.alarm(0)
            signal.signal(signal.SIGALRM, old)

    def test_fifo_in_source_skipped_not_hanging(self):
        import signal
        os.mkfifo(os.path.join(self.src, "pipe"))

        def on_alarm(signum, frame):
            raise TimeoutError("скан завис на FIFO")

        old = signal.signal(signal.SIGALRM, on_alarm)
        signal.alarm(10)
        try:
            self.run_at()
        finally:
            signal.alarm(0)
            signal.signal(signal.SIGALRM, old)
        reasons = {s["path"]: s["reason"] for s in self.manifest(self.archive())["skipped"]}
        self.assertEqual(reasons.get("pipe"), "не обычный файл")


class StatusTests(Base):
    def run_status(self, cfg, now):
        return backup.status(cfg, now=now)

    def test_ok_after_verify(self):
        self.run_at(when=T0)
        backup.verify(self.cfg())
        code, line = self.run_status(self.cfg(), T0 + dt.timedelta(hours=1))
        self.assertEqual(code, 0)
        self.assertTrue(line.startswith("OK"), line)
        self.assertNotIn("\n", line)

    def test_stale_after_36_hours(self):
        self.run_at(when=T0)
        backup.verify(self.cfg())
        code, line = self.run_status(self.cfg(), T0 + dt.timedelta(hours=37))
        self.assertEqual(code, 1)
        self.assertIn("старше 36 ч", line)

    def test_exactly_36_hours_is_ok(self):
        self.run_at(when=T0)
        backup.verify(self.cfg())
        code, _ = self.run_status(self.cfg(), T0 + dt.timedelta(hours=36))
        self.assertEqual(code, 0)

    def test_no_verified_copy_is_one(self):
        self.run_at(when=T0)
        code, line = self.run_status(self.cfg(), T0 + dt.timedelta(hours=1))
        self.assertEqual(code, 1)
        self.assertIn("нет проверенной копии", line)

    def test_no_dest_is_one_and_writes_nothing(self):
        code, line = self.run_status(self.cfg(), T0)
        self.assertEqual(code, 1)
        self.assertFalse(os.path.exists(self.dest))
        self.assertNotIn("\n", line)

    def test_status_writes_nothing_and_takes_no_lock(self):
        self.run_at(when=T0)
        backup.verify(self.cfg())

        def listing():
            out = []
            for dp, dn, fn in os.walk(self.dest):
                out += [os.path.join(dp, x) for x in dn + fn]
            return sorted(out)

        before = listing()
        fd = os.open(os.path.join(self.dest, ".backup.lock"), os.O_RDWR)
        fcntl.flock(fd, fcntl.LOCK_EX)
        try:
            self.assertEqual(self.run_status(self.cfg(), T0)[0], 0)
        finally:
            os.close(fd)
        self.assertEqual(listing(), before)

    def test_cli_status_prints_exactly_one_line(self):
        cfg_path = os.path.join(self.root, "cfg.json")
        with open(cfg_path, "w", encoding="utf-8") as f:
            json.dump(self.obj(), f)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = backup.main(["--config", cfg_path, "status"])
        lines = out.getvalue().splitlines()
        self.assertEqual(code, 1)
        self.assertEqual(len(lines), 1)

    def test_cli_status_config_error_is_one_line_stdout(self):
        cfg_path = os.path.join(self.root, "bad.json")
        with open(cfg_path, "w", encoding="utf-8") as f:
            f.write("{not json")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = backup.main(["--config", cfg_path, "status"])
        self.assertEqual(code, 1)
        self.assertEqual(len(out.getvalue().splitlines()), 1)


class ConfigTests(unittest.TestCase):
    def test_agents_example_loads(self):
        cfg = backup.load_config(os.path.join(ROOT, "config.agents.example.json"))
        names = [s["name"] for s in cfg["sources"]]
        self.assertIn("paperclip-secrets", names)
        self.assertFalse([s for s in cfg["sources"] if s["name"] == "paperclip-secrets"][0]["optional"])
        self.assertTrue([s for s in cfg["sources"] if s["name"] == "paperclip-companies"][0]["optional"])
        self.assertEqual(cfg["db"]["backups_dir"].rsplit("/", 1)[-1], "backups")
        self.assertIsNone(cfg["second"])
        self.assertEqual(cfg["min_free_gb"], 20)
        self.assertEqual(cfg["free_check_paths"], ["/", "/mnt/c"])

    def test_svc_example_loads_without_db(self):
        cfg = backup.load_config(os.path.join(ROOT, "config.svc.example.json"))
        self.assertIsNone(cfg["db"])
        self.assertIsNone(cfg["pg_bin"])
        self.assertEqual(cfg["min_free_gb"], 20)
        opt = {s["name"]: s["optional"] for s in cfg["sources"]}
        self.assertTrue(opt["svc-meta-token"])
        self.assertTrue(opt["svc-paperclip-key"])
        self.assertTrue(opt["svc-ms365"])
        self.assertFalse(opt["srv-honor-inbox"])
        self.assertIn("svc-queue", opt)

    def test_second_default_is_none(self):
        o = {"dest": "/x", "sources": [{"name": "a", "path": "/y"}], "db": None}
        self.assertIsNone(backup.parse_config(o)["second"])

    def test_second_encrypt_optional(self):
        o = {"dest": "/x", "sources": [{"name": "a", "path": "/y"}], "db": None,
             "second": {"dir": "/z"}}
        cfg = backup.parse_config(o)
        self.assertEqual(cfg["second"], {"dir": "/z", "encrypt_cmd": None})


class RotateCommandTests(Base):
    def test_rotate_command_runs_under_lock(self):
        self.run_at()
        self.assertEqual(backup.rotate(self.cfg())["dest"], [])


class UnitFilesTests(unittest.TestCase):
    """systemd-юниты: разбираем файлы. НЕ УСТАНОВЛЕНО и НЕ ПРОВЕРЕНО на ПК."""

    def parse(self, path):
        sections, cur, out = {}, None, []
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                if line.startswith("["):
                    cur = line.strip("[]")
                    continue
                k, _, v = line.partition("=")
                if k == "ExecStart":
                    out.append(v)
                sections.setdefault(cur, {})[k] = v
        sections["ExecStart"] = out
        return sections

    def test_service_and_timer_for_both_users(self):
        for user in ("agents", "svc"):
            base = os.path.join(ROOT, "units", user)
            svc = self.parse(os.path.join(base, "honor-backup.service"))
            tmr = self.parse(os.path.join(base, "honor-backup.timer"))
            self.assertEqual(svc["Service"]["Type"], "oneshot")
            self.assertEqual(svc["Service"]["UMask"], "0077")
            self.assertEqual(svc["Service"]["Restart"], "on-failure")
            self.assertEqual(svc["Service"]["RestartSec"], "30min")
            self.assertEqual(svc["Unit"]["StartLimitIntervalSec"], "12h")
            self.assertEqual(svc["Unit"]["StartLimitBurst"], "6")
            self.assertEqual(len(svc["ExecStart"]), 2)
            self.assertIn("backup.py", svc["ExecStart"][0])
            self.assertTrue(svc["ExecStart"][0].endswith("--config %h/honor-backup.json run"))
            self.assertTrue(svc["ExecStart"][1].endswith("--config %h/honor-backup.json verify"))
            self.assertEqual(tmr["Timer"]["Persistent"], "true")
            self.assertEqual(tmr["Install"]["WantedBy"], "timers.target")
            self.assertRegex(tmr["Timer"]["OnCalendar"], r"^\*-\*-\* \d\d:\d\d(:00)?$")

    def test_timers_times_differ_and_not_on_half_hour(self):
        times = {}
        for user in ("agents", "svc"):
            tmr = self.parse(os.path.join(ROOT, "units", user, "honor-backup.timer"))
            hh, mm = tmr["Timer"]["OnCalendar"].split()[1].split(":")[:2]
            self.assertNotEqual(mm, "30")
            times[user] = (hh, mm)
        self.assertEqual(times["agents"], ("11", "07"))
        self.assertEqual(times["svc"], ("11", "47"))


class PgHelpersTests(unittest.TestCase):
    def test_forbidden_port_refused(self):
        with self.assertRaises(BackupError) as cm:
            backup._check_port(54329)
        self.assertIn("54329", str(cm.exception))
        backup._check_port(54330)

    def test_pg_env_strips_all_pg_vars(self):
        with mock.patch.dict(os.environ, {"PGPASSWORD": "x", "PGHOST": "y", "PGPORT": "1"}):
            env = backup._pg_env()
        self.assertFalse([k for k in env if k.upper().startswith("PG")])

    def test_error_text_masks_values(self):
        self.assertEqual(backup._mask('invalid input: "abc" (5)'), "invalid input: (...) (...)")


@unittest.skipUnless(os.path.isfile(os.path.join(PG_BIN, "initdb")), "нет Postgres 18 в /usr/lib/postgresql/18/bin")
class PgRealTests(Base):
    """Настоящий Postgres из PG_BIN. Под root verify сам уходит в nobody."""

    def cfg_pg(self, **over):
        return self.cfg(pg_bin=PG_BIN, **over)

    def test_real_pg_restores_paperclip_dump_and_counts(self):
        self.run_at()
        lines = backup.verify(self.cfg_pg())
        self.assertTrue(any("база поднята в Postgres: таблиц 2, задач 3, совпало" in x for x in lines), lines)
        leftovers = glob.glob(os.path.join(tempfile.gettempdir(), "honor-pg-*"))
        self.assertEqual(leftovers, [])

    def test_real_pg_bad_insert_fails(self):
        os.remove(os.path.join(self.dbdir, "paperclip-20261222-095500.sql.gz"))
        self.put_dump("paperclip-20261222-095500.sql.gz", bad_insert=True)
        self.run_at()
        with self.assertRaises(BackupError) as cm:
            backup.verify(self.cfg_pg())
        self.assertIn("кусок", str(cm.exception))

    def test_real_pg_count_mismatch_fails(self):
        os.remove(os.path.join(self.dbdir, "paperclip-20261222-095500.sql.gz"))
        self.put_dump("paperclip-20261222-095500.sql.gz", declared=5)
        self.run_at()
        with self.assertRaises(BackupError) as cm:
            backup.verify(self.cfg_pg())
        self.assertIn("задач", str(cm.exception))


FAKE_INITDB = """#!/bin/sh
echo "initdb $*" >> "{calls}"
d=""; prev=""
for a in "$@"; do case "$prev" in -D) d="$a";; esac; prev="$a"; done
mkdir -p "$d" && : > "$d/postgresql.conf"
"""

FAKE_PG_CTL = """#!/bin/sh
echo "pg_ctl $*" >> "{calls}"
d=""; mode=""; m=""; prev=""
for a in "$@"; do
  case "$prev" in -D) d="$a";; -m) m="$a";; esac
  case "$a" in start|stop) mode="$a";; esac
  prev="$a"
done
if [ "$mode" = start ]; then
  echo 1 > "$d/postmaster.pid"
  echo "fake start failed" >&2
  exit 1
fi
if [ "$mode" = stop ] && [ "$m" = immediate ] && [ "{stop_ok}" = yes ]; then
  rm -f "$d/postmaster.pid"
  exit 0
fi
echo "fake stop failed" >&2
exit 1
"""


class PgFakeStartTests(unittest.TestCase):
    """Поддельный pg_bin: start создаёт postmaster.pid и падает с кодом 1."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        os.chmod(self.tmp, 0o755)
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.pg_bin = os.path.join(self.tmp, "bin")
        self.calls_dir = os.path.join(self.tmp, "calls")
        os.mkdir(self.pg_bin)
        os.mkdir(self.calls_dir)
        os.chmod(self.calls_dir, 0o777)
        self.calls = os.path.join(self.calls_dir, "calls.txt")
        self.bases = []
        real_mkdtemp = tempfile.mkdtemp

        def fake_mkdtemp(*a, **kw):
            d = real_mkdtemp(dir=self.tmp, prefix=kw.get("prefix", ""))
            self.bases.append(d)
            return d

        patcher = mock.patch("backup.tempfile.mkdtemp", side_effect=fake_mkdtemp)
        patcher.start()
        self.addCleanup(patcher.stop)

    def fake_pg(self, stop_ok):
        files = {"initdb": FAKE_INITDB.format(calls=self.calls),
                 "pg_ctl": FAKE_PG_CTL.format(calls=self.calls, stop_ok="yes" if stop_ok else "no")}
        for name, body in files.items():
            p = os.path.join(self.pg_bin, name)
            with open(p, "w", encoding="utf-8") as f:
                f.write(body)
            os.chmod(p, 0o755)

    def calls_text(self):
        if not os.path.exists(self.calls):
            return ""
        with open(self.calls, encoding="utf-8") as f:
            return f.read()

    def test_start_fails_immediate_stop_then_folder_removed(self):
        self.fake_pg(stop_ok=True)
        with self.assertRaises(BackupError) as cm:
            backup._pg_check(self.pg_bin, os.path.join(self.tmp, "none.sql"), 2, 3)
        self.assertIn("pg_ctl упал", str(cm.exception))
        self.assertIn("pg_ctl -D", self.calls_text())
        self.assertIn("-m immediate", self.calls_text())
        self.assertEqual(len(self.bases), 1)
        self.assertFalse(os.path.exists(self.bases[0]))

    def test_pid_left_keeps_folder_and_original_error(self):
        self.fake_pg(stop_ok=False)
        with self.assertRaises(BackupError) as cm:
            backup._pg_check(self.pg_bin, os.path.join(self.tmp, "none.sql"), 2, 3)
        msg = str(cm.exception)
        self.assertIn("pg_ctl упал", msg)
        self.assertIn("НЕ удалена", msg)
        self.assertIn("-m immediate", self.calls_text())
        self.assertEqual(len(self.bases), 1)
        self.assertTrue(os.path.exists(os.path.join(self.bases[0], "data", "postmaster.pid")))


# ---------------------------------------------------------------- файл статуса (status_file)

class StatusFileConfigTests(unittest.TestCase):
    def cfg_obj(self, **kw):
        o = {"dest": "/x", "sources": [{"name": "a", "path": "/y"}], "db": None}
        o.update(kw)
        return o

    def test_default_is_none(self):
        self.assertIsNone(backup.parse_config(self.cfg_obj())["status_file"])

    def test_absolute_path_kept(self):
        p = "/var/lib/honor-status/agents/status.json"
        self.assertEqual(backup.parse_config(self.cfg_obj(status_file=p))["status_file"], p)

    def test_null_is_none(self):
        self.assertIsNone(backup.parse_config(self.cfg_obj(status_file=None))["status_file"])

    def test_bad_values_refused(self):
        for bad in ("rel/status.json", "", 5, ["/x/status.json"], True):
            with self.subTest(bad=bad), self.assertRaises(BackupError):
                backup.parse_config(self.cfg_obj(status_file=bad))

    def test_example_configs_have_status_file(self):
        s = backup.load_config(os.path.join(ROOT, "config.agents.example.json"))
        c = backup.load_config(os.path.join(ROOT, "config.svc.example.json"))
        self.assertEqual(s["status_file"], "/var/lib/honor-status/agents/status.json")
        self.assertEqual(c["status_file"], "/var/lib/honor-status/svc/status.json")


class StatusFileRunTests(Base):
    def sf(self):
        d = os.path.join(self.root, "st")
        os.makedirs(d, exist_ok=True)
        return os.path.join(d, "status.json")

    def read(self, p):
        with open(p, encoding="utf-8") as f:
            return json.load(f)

    def raw(self, p):
        with open(p, encoding="utf-8") as f:
            return f.read()

    def test_success_writes_status(self):
        p = self.sf()
        res = self.run_at(self.cfg(status_file=p), T0)
        st = self.read(p)
        self.assertEqual(st["copy"], res["name"])
        self.assertEqual(st["last_success"], "2026-12-22T10:00:00")
        self.assertEqual(st["last_attempt"], "2026-12-22T10:00:00")
        self.assertEqual(st["code"], 0)
        self.assertEqual(st["reason"], "копия сделана")
        self.assertIsNone(st["last_verified_copy"])
        self.assertIsNone(st["last_verified"])
        self.assertIsNone(st["verify_code"])
        self.assertEqual(set(st), set(backup.STATUS_KEYS))

    def test_sources_failure_no_paths_in_status(self):
        p = self.sf()
        secret_name = "clientkey-XQ7-123.pem"
        missing = os.path.join(self.root, "nope", secret_name)
        cfg = self.cfg(status_file=p, sources=[{"name": "honor", "path": self.src, "optional": False},
                                               {"name": "keys", "path": missing, "optional": False}])
        with self.assertRaises(BackupError):
            self.run_at(cfg, T0)
        raw = self.raw(p)
        st = json.loads(raw)
        self.assertEqual(st["code"], 1)
        self.assertEqual(st["reason"], "есть нечитаемые или отсутствующие источники")
        self.assertIsNone(st["copy"])
        self.assertNotIn(secret_name, raw)
        self.assertNotIn(self.root, raw)

    def test_space_reason(self):
        p = self.sf()
        with self.assertRaises(BackupError):
            self.run_at(self.cfg(status_file=p, min_free_gb=10 ** 9, free_check_paths=[]), T0)
        self.assertEqual(self.read(p)["reason"], "мало места")

    def test_lock_reason_keeps_last_success(self):
        p = self.sf()
        res = self.run_at(self.cfg(status_file=p), T0)
        os.makedirs(self.dest, exist_ok=True)
        fd = os.open(os.path.join(self.dest, ".backup.lock"), os.O_RDWR | os.O_CREAT, 0o600)
        fcntl.flock(fd, fcntl.LOCK_EX)
        try:
            with self.assertRaises(BackupError):
                self.run_at(self.cfg(status_file=p), T0 + dt.timedelta(hours=1))
        finally:
            os.close(fd)
        st = self.read(p)
        self.assertEqual(st["copy"], res["name"])
        self.assertEqual(st["last_success"], "2026-12-22T10:00:00")
        self.assertEqual(st["last_attempt"], "2026-12-22T11:00:00")
        self.assertEqual(st["code"], 1)
        self.assertEqual(st["reason"], "уже идёт другой запуск")

    def test_db_reason(self):
        p = self.sf()
        for n in os.listdir(self.dbdir):
            os.remove(os.path.join(self.dbdir, n))
        with self.assertRaises(BackupError):
            self.run_at(self.cfg(status_file=p), T0)
        st = self.read(p)
        self.assertEqual(st["reason"], "нет свежего целого дампа базы")
        self.assertEqual(st["code"], 1)

    def test_second_not_sent_local_copy_kept(self):
        p = self.sf()
        cfg = self.cfg(status_file=p, second={"dir": os.path.join(self.root, "second"), "encrypt_cmd": None})
        with self.assertRaises(BackupError):
            self.run_at(cfg, T0)
        st = self.read(p)
        self.assertEqual(st["copy"], self.copies()[0])
        self.assertEqual(st["last_success"], "2026-12-22T10:00:00")
        self.assertEqual(st["code"], 1)
        self.assertEqual(st["reason"], "копия сделана, во вторую папку не отправлена")

    def test_error_after_copy_keeps_copy_name(self):
        p = self.sf()
        with mock.patch.object(backup, "rotate_dir", side_effect=OSError(5, "Input/output error")):
            with self.assertRaises(OSError):
                self.run_at(self.cfg(status_file=p), T0)
        st = self.read(p)
        self.assertEqual(st["copy"], self.copies()[0])
        self.assertEqual(st["code"], 1)
        self.assertEqual(st["reason"], "копия сделана, ошибка после записи, подробности в журнале")

    def test_unexpected_error_no_text_in_status(self):
        p = self.sf()
        boom = "путь " + self.root + "/клиент-ключ.pem сломан"
        with mock.patch.object(backup, "_build_store", side_effect=RuntimeError(boom)):
            with self.assertRaises(RuntimeError):
                self.run_at(self.cfg(status_file=p), T0)
        raw = self.raw(p)
        st = json.loads(raw)
        self.assertEqual(st["code"], 1)
        self.assertEqual(st["reason"], "копия не сделана, подробности в журнале")
        self.assertNotIn(self.root, raw)
        self.assertNotIn("клиент-ключ", raw)

    def test_ctrl_c_writes_interrupted(self):
        p = self.sf()
        with mock.patch.object(backup, "_build_store", side_effect=KeyboardInterrupt()):
            with self.assertRaises(KeyboardInterrupt):
                self.run_at(self.cfg(status_file=p), T0)
        st = self.read(p)
        self.assertEqual(st["code"], 1)
        self.assertEqual(st["reason"], "прервано")

    def test_verify_fields_and_kept_on_failure(self):
        p = self.sf()
        cfg = self.cfg(status_file=p)
        res = self.run_at(cfg, T0)
        backup.verify(cfg)
        st = self.read(p)
        self.assertEqual(st["verify_code"], 0)
        self.assertEqual(st["last_verified_copy"], res["name"])
        self.assertEqual(st["last_verified"], "2026-12-22T10:00:00")
        with open(self.archive(), "wb") as f:
            f.write(b"junk")
        with self.assertRaises(BackupError):
            backup.verify(cfg)
        st2 = self.read(p)
        self.assertEqual(st2["verify_code"], 1)
        self.assertEqual(st2["last_verified_copy"], res["name"])
        self.assertEqual(st2["last_verified"], "2026-12-22T10:00:00")
        self.assertEqual(st2["copy"], res["name"])

    def test_verify_without_copies_sets_code_one(self):
        p = self.sf()
        with self.assertRaises(BackupError):
            backup.verify(self.cfg(status_file=p))
        self.assertEqual(self.read(p)["verify_code"], 1)

    def test_write_failure_is_warning_only(self):
        p = os.path.join(self.root, "missing-dir", "status.json")
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            res = self.run_at(self.cfg(status_file=p), T0)
        self.assertIn(res["name"], self.copies())
        text = err.getvalue()
        self.assertIn("предупреждение", text)
        self.assertNotIn("Traceback", text)
        self.assertNotIn(self.root, text)

    def test_replace_failure_keeps_old_file(self):
        p = self.sf()
        res1 = self.run_at(self.cfg(status_file=p), T0)
        before = self.raw(p)
        real = os.replace

        def fake(src, dst, *a, **kw):
            if os.path.abspath(dst) == p:
                raise OSError(5, "Input/output error")
            return real(src, dst, *a, **kw)

        err = io.StringIO()
        with mock.patch("backup.os.replace", side_effect=fake), contextlib.redirect_stderr(err):
            res2 = self.run_at(self.cfg(status_file=p), T0 + dt.timedelta(hours=1))
        self.assertNotEqual(res1["name"], res2["name"])
        self.assertEqual(self.raw(p), before)
        self.assertIn("предупреждение", err.getvalue())
        self.assertEqual(os.listdir(os.path.dirname(p)), ["status.json"])

    def test_mode_0644_under_umask_0077(self):
        p = self.sf()
        cfg = self.cfg(status_file=p)
        old = os.umask(0o077)
        try:
            self.run_at(cfg, T0)
            self.assertEqual(stat.S_IMODE(os.stat(p).st_mode), 0o644)
            backup.verify(cfg)
            self.assertEqual(stat.S_IMODE(os.stat(p).st_mode), 0o644)
        finally:
            os.umask(old)

    def test_no_tmp_left_in_status_folder(self):
        p = self.sf()
        cfg = self.cfg(status_file=p)
        self.run_at(cfg, T0)
        backup.verify(cfg)
        self.assertEqual(os.listdir(os.path.dirname(p)), ["status.json"])


class StatusFileReadTests(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.td = os.path.realpath(self._td.name)

    def tearDown(self):
        self._td.cleanup()

    def good(self, base):
        t = base
        iso = t.isoformat(timespec="seconds")
        copy = "paperclip-" + t.strftime("%Y%m%d-%H%M%S") + ".json.gz"
        return {"copy": copy, "last_success": iso, "last_attempt": iso, "code": 0,
                "reason": "копия сделана", "last_verified_copy": copy, "last_verified": iso,
                "verify_code": 0}

    def put(self, folder, obj=None, raw=None):
        d = os.path.join(self.td, folder)
        os.makedirs(d, exist_ok=True)
        p = os.path.join(d, "status.json")
        data = raw if raw is not None else json.dumps(obj, ensure_ascii=False).encode("utf-8")
        with open(p, "wb") as f:
            f.write(data)
        return p

    def check(self, paths, now=T0 + dt.timedelta(hours=1)):
        return backup.status_files(paths, now=now)

    def test_ok_line_starts_with_parent_name(self):
        p = self.put("agents", self.good(T0))
        code, lines = self.check([p])
        self.assertEqual(code, 0)
        self.assertEqual(len(lines), 1)
        self.assertTrue(lines[0].startswith("agents: OK"), lines[0])
        self.assertIn("paperclip-20261222-100000.json.gz", lines[0])
        self.assertNotIn(self.td, lines[0])

    def test_missing_file_code_one(self):
        p = os.path.join(self.td, "svc", "status.json")
        code, lines = self.check([p])
        self.assertEqual(code, 1)
        self.assertEqual(lines, ["svc: ПЛОХО: файла статуса нет"])

    def test_bad_json_and_not_object(self):
        for raw in (b"{nope", b"[1, 2]", b"\xff\xfe"):
            with self.subTest(raw=raw):
                p = self.put("svc", raw=raw)
                code, lines = self.check([p])
                self.assertEqual(code, 1)
                self.assertIn("битый или неверный", lines[0])

    def test_wrong_types_and_foreign_text_not_printed(self):
        cases = [{"copy": 5}, {"copy": "../../etc/passwd"}, {"copy": "paperclip-20261222-100000.json.gz\n"},
                 {"code": "0"}, {"code": True}, {"reason": "<b>взлом</b> /etc/shadow"},
                 {"last_verified": "2026-12-22T10:00:00+03:00"}, {"last_verified": "вчера"},
                 {"last_verified": 12345}, {"verify_code": 2}, {"last_success": ["x"]}]
        for over in cases:
            with self.subTest(over=over):
                obj = self.good(T0)
                obj.update(over)
                p = self.put("agents", obj)
                code, lines = self.check([p])
                self.assertEqual(code, 1)
                self.assertIn("битый или неверный", lines[0])
                for bad in ("взлом", "shadow", "passwd", "etc", "вчера"):
                    self.assertNotIn(bad, lines[0])

    def test_extra_key_ignored(self):
        obj = self.good(T0)
        obj["note"] = "ЧУЖОЙ-ТЕКСТ-123"
        p = self.put("agents", obj)
        code, lines = self.check([p])
        self.assertEqual(code, 0)
        self.assertNotIn("ЧУЖОЙ", lines[0])

    def test_no_verified_copy_code_one(self):
        obj = self.good(T0)
        obj["last_verified_copy"] = None
        obj["last_verified"] = None
        code, lines = self.check([self.put("svc", obj)])
        self.assertEqual(code, 1)
        self.assertIn("нет проверенной копии", lines[0])

    def test_stale_after_36h_and_exactly_36_ok(self):
        now = T0 + dt.timedelta(hours=40)
        code, lines = self.check([self.put("svc", self.good(now - dt.timedelta(hours=37)))], now=now)
        self.assertEqual(code, 1)
        self.assertIn("старше 36 ч", lines[0])
        code, _ = self.check([self.put("svc2", self.good(now - dt.timedelta(hours=36)))], now=now)
        self.assertEqual(code, 0)

    def test_verify_code_nonzero_code_one(self):
        obj = self.good(T0)
        obj["verify_code"] = 1
        code, lines = self.check([self.put("svc", obj)])
        self.assertEqual(code, 1)
        self.assertIn("последняя проверка не прошла", lines[0])

    def test_fresh_verified_with_failed_attempt_code_zero_with_reason(self):
        obj = self.good(T0)
        obj["code"] = 1
        obj["reason"] = "мало места"
        code, lines = self.check([self.put("agents", obj)])
        self.assertEqual(code, 0)
        self.assertTrue(lines[0].startswith("agents: OK"))
        self.assertIn("последняя попытка не удалась: мало места", lines[0])

    def test_not_regular_file_refused(self):
        d = os.path.join(self.td, "svc")
        os.makedirs(os.path.join(d, "status.json"))
        code, lines = self.check([os.path.join(d, "status.json")])
        self.assertEqual(code, 1)
        self.assertIn("битый или неверный", lines[0])

    def test_fifo_refused_without_blocking(self):
        d = os.path.join(self.td, "svc")
        os.makedirs(d)
        p = os.path.join(d, "status.json")
        os.mkfifo(p)
        code, lines = self.check([p])
        self.assertEqual(code, 1)
        self.assertIn("битый или неверный", lines[0])

    def test_symlink_refused(self):
        real = self.put("elsewhere", self.good(T0))
        d = os.path.join(self.td, "svc")
        os.makedirs(d)
        p = os.path.join(d, "status.json")
        os.symlink(real, p)
        code, lines = self.check([p])
        self.assertEqual(code, 1)
        self.assertIn("битый или неверный", lines[0])

    def test_too_big_refused(self):
        raw = b" " * (64 * 1024) + json.dumps(self.good(T0)).encode("utf-8")
        code, lines = self.check([self.put("svc", raw=raw)])
        self.assertEqual(code, 1)
        self.assertIn("битый или неверный", lines[0])

    def test_deep_nesting_refused(self):
        code, lines = self.check([self.put("svc", raw=b"[" * 100000)])
        self.assertEqual(code, 1)
        self.assertIn("битый или неверный", lines[0])

    def test_several_files_one_line_each(self):
        p1 = self.put("agents", self.good(T0))
        p2 = os.path.join(self.td, "svc", "status.json")
        code, lines = self.check([p1, p2])
        self.assertEqual(code, 1)
        self.assertEqual(len(lines), 2)
        self.assertTrue(lines[0].startswith("agents: OK"))
        self.assertEqual(lines[1], "svc: ПЛОХО: файла статуса нет")

    def test_cli_file_forms_and_no_config(self):
        now = dt.datetime.now()
        p1 = self.put("agents", self.good(now - dt.timedelta(hours=1)))
        p2 = self.put("svc", self.good(now - dt.timedelta(hours=1)))
        for argv in (["status", "--file", p1, p2], ["status", "--file", p1, "--file", p2]):
            with self.subTest(argv=argv):
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    code = backup.main(argv)
                lines = out.getvalue().splitlines()
                self.assertEqual(code, 0)
                self.assertEqual(len(lines), 2)
                self.assertTrue(lines[1].startswith("svc: OK"))

    def test_config_still_required_for_other_commands(self):
        for argv in (["run"], ["verify"], ["rotate"], ["status"]):
            with self.subTest(argv=argv), contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit):
                    backup.main(argv)


class StatusFileDocsTests(unittest.TestCase):
    def test_units_mention_status_file(self):
        for user in ("agents", "svc"):
            with open(os.path.join(ROOT, "units", user, "honor-backup.service"), encoding="utf-8") as f:
                text = f.read()
            self.assertIn("status_file", text)
            self.assertIn("/var/lib/honor-status/" + user, text)

    def test_docs_and_readme(self):
        with open(os.path.join(ROOT, "docs", "BACKUP.md"), encoding="utf-8") as f:
            doc = f.read()
        self.assertIn("status_file", doc)
        self.assertIn("status --file", doc)
        with open(os.path.join(ROOT, "README.md"), encoding="utf-8") as f:
            readme = f.read()
        self.assertIn("status_file", readme)
        self.assertIn("docs/BACKUP.md", readme)


if __name__ == "__main__":
    unittest.main()
