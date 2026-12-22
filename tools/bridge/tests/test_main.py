"""main: полный прогон на временных папках. Данные выдуманные, сети нет."""

import contextlib
import io
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from unittest import mock

from honor_bridge import cifry, prosby
from honor_bridge.common import write_text as real_write
from honor_bridge.main import main

RUN_PY = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "run.py")
NOW = datetime(2026, 12, 18, 7, 0, tzinfo=timezone.utc)
CLIENTS = [
    {"key": "stretch", "mode": "полное ведение"},
    {"key": "coffee", "mode": "запуск и аналитика"},
    {"key": "bikes", "mode": "запускает СММ клиента", "extra_reports": "REPORT"},
    {"key": "school", "mode": "только наблюдаем", "fb_page_transitions": True},
    {"key": "bakery", "mode": "только наблюдаем"},
    {"key": "9primers", "mode": "только наблюдаем"},
]
CHAT = (
    "**2026-12-17 10:00** — Lana: дайте звіти\n"
    "**2026-12-17 11:00** — Manager: ок, зроблю\n"
    "**2026-12-17 12:00** — Lana: треба прайс на кавові набори на початку грудня, "
    "а в грудні в 20-х числах\n"
)


def _finding(account, n=0):
    return {"account": account, "check": "spend_change", "severity": "alarm",
            "object_type": "campaign", "object_id": str(n), "object_name": f"Кампания {n}",
            "fact": "расход +50%"}


class Env:
    """Временная раскладка: metaguard-данные, inbox, state, config."""

    def __init__(self, n_findings=1):
        self.root = tempfile.mkdtemp(prefix="hb-main-")
        self.mg = os.path.join(self.root, "mg", "2026-12-17")
        os.makedirs(self.mg)
        self.inbox = os.path.join(self.root, "inbox")
        self.state = os.path.join(self.root, "state")
        self.report = os.path.join(self.root, "report.txt")
        with open(self.report, "w", encoding="utf-8") as fh:
            fh.write("Отчёт TG-реклама\n")
        findings = [_finding(c["key"], i) for c in CLIENTS for i in range(n_findings)]
        self._write(os.path.join(self.mg, "guard.json"), {"findings": findings})
        self._write(os.path.join(self.mg, "metrics.json"), {
            "collected_at": "2026-12-17T07:00:00+00:00",
            "accounts": {
                "stretch": {"currency": "UAH", "account_id": "123", "periods": {}},
                "school": {"currency": "USD", "periods": "нет данных"},
            },
        })
        with open(os.path.join(self.mg, "svodka.md"), "w", encoding="utf-8") as fh:
            fh.write("## stretch — полное ведение\n- сторож: ок\n")
        clients = []
        for c in CLIENTS:
            c = dict(c)
            if c.get("extra_reports") == "REPORT":
                c["extra_reports"] = [{"path": self.report, "name": "tgads.txt"}]
            clients.append(c)
        self.cfg = {
            "metaguard_dir": os.path.join(self.root, "mg"), "inbox_dir": self.inbox,
            "state_dir": self.state, "our_authors": ["Manager", "AGENCYHEAD"],
            "ignore_authors": ["AutoBot |Notifications|"], "lookback_hours": 48,
            "sroki_lookback_days": 45, "sroki_days": 14, "stale_hours": 26,
            "deviation_pct": 30, "sroki": [], "clients": clients,
        }
        self.chat(CLIENTS[0]["key"], CHAT)
        self.cfg_path = os.path.join(self.root, "config.json")
        self.write_config()

    def write_config(self):
        self._write(self.cfg_path, self.cfg)

    def _write(self, path, obj):
        with open(path, "w", encoding="utf-8") as fh:
            if isinstance(obj, str):
                fh.write(obj)
            else:
                json.dump(obj, fh, ensure_ascii=False)

    def chat(self, key, text, folder="Звіти"):
        d = os.path.join(self.inbox, key, "chat", folder)
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, "chat.md"), "w", encoding="utf-8") as fh:
            fh.write(text)

    def close(self):
        shutil.rmtree(self.root, ignore_errors=True)


def run(env, now=NOW):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = main(["--config", env.cfg_path], now=now)
    return code, out.getvalue(), err.getvalue()


def read(path):
    with open(path, encoding="utf-8") as fh:
        return fh.read()


class MainTest(unittest.TestCase):
    def setUp(self):
        self.env = Env()
        self.addCleanup(self.env.close)

    def test_creates_all_files(self):
        code, out, _ = run(self.env)
        self.assertEqual(code, 0, out)
        g = os.path.join(self.env.inbox, "stretch", "guard")
        for name in ("trevogi.md", "cifry.md", "prosby.md"):
            self.assertTrue(os.path.isfile(os.path.join(g, name)), name)
        self.assertTrue(os.path.isfile(os.path.join(self.env.inbox, "bikes", "guard", "tgads.txt")))
        self.assertTrue(os.path.isfile(os.path.join(self.env.inbox, "_svodka", "sroki.md")))
        self.assertTrue(os.path.isfile(os.path.join(self.env.inbox, "_svodka", "segodnya.md")))
        self.assertTrue(os.path.isfile(os.path.join(self.env.state, "state.json")))
        self.assertEqual(out, "honor-bridge: клиентов 6, ошибок 0\n")

    def test_permissions_with_strict_umask(self):
        old = os.umask(0o077)
        try:
            code, _, _ = run(self.env)
        finally:
            os.umask(old)
        self.assertEqual(code, 0)
        files = [os.path.join(self.env.inbox, "stretch", "guard", "trevogi.md"),
                 os.path.join(self.env.inbox, "_svodka", "segodnya.md"),
                 os.path.join(self.env.state, "state.json")]
        for f in files:
            self.assertEqual(stat.S_IMODE(os.stat(f).st_mode), 0o644, f)
        dirs = [os.path.join(self.env.inbox, "stretch", "guard"),
                os.path.join(self.env.inbox, "_svodka"), self.env.state]
        for d in dirs:
            self.assertEqual(stat.S_IMODE(os.stat(d).st_mode), 0o755, d)

    def test_rerun_same_day_keeps_trevogi(self):
        run(self.env)
        path = os.path.join(self.env.inbox, "stretch", "guard", "trevogi.md")
        first = read(path)
        run(self.env)
        self.assertEqual(read(path), first)
        self.assertIn("НОВАЯ", first)

    def test_one_broken_client_does_not_stop_others(self):
        real = cifry.build_cifry

        def broken(client, *args, **kwargs):
            if client == "bikes":
                raise RuntimeError("секрет не должен попасть в отчёт")
            return real(client, *args, **kwargs)

        with mock.patch("honor_bridge.main.cifry.build_cifry", side_effect=broken):
            code, out, _ = run(self.env)
        self.assertEqual(code, 1)
        self.assertEqual(out, "honor-bridge: клиентов 6, ошибок 1\n")
        seg = read(os.path.join(self.env.inbox, "_svodka", "segodnya.md"))
        self.assertIn("bikes: цифры: RuntimeError", seg)
        self.assertNotIn("секрет", seg)
        self.assertTrue(os.path.isfile(os.path.join(self.env.inbox, "school", "guard", "trevogi.md")))
        self.assertTrue(os.path.isfile(os.path.join(self.env.inbox, "stretch", "guard", "cifry.md")))

    def test_acceptance_prosby_and_sroki(self):
        run(self.env)
        pros = read(os.path.join(self.env.inbox, "stretch", "guard", "prosby.md"))
        self.assertIn("дайте звіти", pros)
        self.assertIn("треба прайс на кавові набори на початку грудня", pros)
        self.assertNotIn("Manager", pros)
        sroki = read(os.path.join(self.env.inbox, "_svodka", "sroki.md"))
        self.assertIn("20.12", sroki)

    def test_segodnya_at_most_40_lines_six_busy_clients(self):
        env = Env(n_findings=5)
        self.addCleanup(env.close)
        for c in CLIENTS:
            env.chat(c["key"], "".join(
                f"**2026-12-17 {10 + i:02d}:00** — Lana: дайте звіти {i}\n" for i in range(5)),
                folder="Звіти")
        real = cifry.build_cifry

        def broken(client, *args, **kwargs):
            if client in ("bikes", "school"):
                raise ValueError("x")
            return real(client, *args, **kwargs)

        with mock.patch("honor_bridge.main.cifry.build_cifry", side_effect=broken):
            code, _, _ = run(env)
        self.assertEqual(code, 1)
        seg = read(os.path.join(env.inbox, "_svodka", "segodnya.md")).splitlines()
        self.assertLessEqual(len(seg), 40)

    def test_bad_config_returns_2(self):
        bad = dict(self.env.cfg)
        del bad["inbox_dir"]
        self.env._write(self.env.cfg_path, bad)
        code, out, err = run(self.env)
        self.assertEqual(code, 2)
        self.assertIn("config", err)
        self.env._write(self.env.cfg_path, "{не json")
        self.assertEqual(run(self.env)[0], 2)
        self.env._write(self.env.cfg_path, {"metaguard_dir": "a", "inbox_dir": "b",
                                            "state_dir": "c", "clients": [{"key": "x"}]})
        self.assertEqual(run(self.env)[0], 2)

    def test_missing_config_arg_returns_2(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertEqual(main([], now=NOW), 2)

    def test_no_metaguard_data(self):
        shutil.rmtree(os.path.join(self.env.root, "mg"))
        code, _, _ = run(self.env)
        self.assertEqual(code, 1)
        seg = read(os.path.join(self.env.inbox, "_svodka", "segodnya.md"))
        self.assertIn("сторож: нет данных", seg)
        self.assertFalse(os.path.exists(os.path.join(self.env.inbox, "stretch", "guard", "trevogi.md")))
        self.assertTrue(os.path.isfile(os.path.join(self.env.inbox, "stretch", "guard", "cifry.md")))

    def test_broken_state_is_renamed(self):
        os.makedirs(self.env.state)
        with open(os.path.join(self.env.state, "state.json"), "w", encoding="utf-8") as fh:
            fh.write("{битый")
        code, _, _ = run(self.env)
        self.assertEqual(code, 1)
        self.assertTrue(os.path.isfile(os.path.join(self.env.state, "state.json.broken")))
        self.assertIsInstance(json.loads(read(os.path.join(self.env.state, "state.json"))), dict)

    def test_run_py_from_other_cwd(self):
        cwd = tempfile.mkdtemp(prefix="hb-cwd-")
        self.addCleanup(shutil.rmtree, cwd, True)
        res = subprocess.run([sys.executable, "-B", RUN_PY, "--config", self.env.cfg_path],
                             cwd=cwd, capture_output=True, text=True, timeout=120)
        self.assertIn(res.returncode, (0, 1), res.stderr)
        self.assertTrue(res.stdout.startswith("honor-bridge: клиентов 6"), res.stdout)
        self.assertTrue(os.path.isfile(os.path.join(self.env.inbox, "_svodka", "segodnya.md")))



def set_metrics(env, keys):
    """metrics.json: все keys есть в accounts, периоды пустые (клиент проверен)."""
    accounts = {k: {"currency": "UAH", "account_id": "1", "periods": {}} for k in keys}
    env._write(os.path.join(env.mg, "metrics.json"),
               {"collected_at": "2026-12-17T07:00:00+00:00", "accounts": accounts})


def block(lines, key):
    """Строки клиента: от его заголовка до следующего раздела «## »."""
    out, on = [], False
    for line in lines:
        if line.startswith("## "):
            on = line.startswith(f"## {key} ")
        if on:
            out.append(line)
    return out


def find(lines, text):
    return [line for line in lines if text in line]


def deny_under(prefix):
    """Замена write_text: пути под prefix дают PermissionError, остальные пишутся."""
    def fake(path, text):
        if path.startswith(prefix + os.sep):
            raise PermissionError(13, "Permission denied")
        return real_write(path, text)
    return mock.patch("honor_bridge.main.write_text", side_effect=fake)


class ErrorsTest(unittest.TestCase):
    def make(self, n_findings=0):
        self.env = Env(n_findings=n_findings)
        self.addCleanup(self.env.close)
        return self.env

    def use_clients(self, clients, keys):
        self.env.cfg["clients"] = clients
        self.env.write_config()
        set_metrics(self.env, keys)

    def seg(self):
        return read(os.path.join(self.env.inbox, "_svodka", "segodnya.md")).splitlines()

    def test_write_error_in_out_dir_keeps_data(self):
        env = self.make(n_findings=1)
        zout = os.path.join(env.root, "zout")
        self.use_clients([{"key": "stretch", "mode": "полное ведение", "out_dir": zout}],
                         ["stretch"])
        with deny_under(zout):
            code, out, _ = run(env)
        self.assertEqual(code, 1, out)
        blk = block(self.seg(), "stretch")
        self.assertEqual(blk[0], f"## stretch — полное ведение · файлы: {zout}/")
        self.assertTrue(find(blk, "НЕ ПРОВЕРЕНО: запись trevogi.md: PermissionError"))
        self.assertTrue(find(blk, "новая: резкое изменение расхода · Кампания 0"))
        self.assertTrue(find(blk, "- просьбы: ждут ответа 1 (см. выше), остальные 1"))
        self.assertFalse(find(blk, "без новостей"))
        self.assertFalse(os.path.exists(os.path.join(zout, "trevogi.md")))

    def test_chat_read_error_is_unchecked_not_empty(self):
        env = self.make(n_findings=0)
        self.use_clients([{"key": "stretch", "mode": "полное ведение"}], ["stretch"])
        with mock.patch("honor_bridge.main.prosby.parse_chat", side_effect=PermissionError(13, "x")):
            code, _, _ = run(env)
        self.assertEqual(code, 1)
        blk = block(self.seg(), "stretch")
        self.assertEqual(blk[1], "- НЕ ПРОВЕРЕНО: просьбы: PermissionError")
        self.assertFalse(find(blk, "без новостей"))

    def test_clean_empty_client_no_news_code_0(self):
        env = self.make(n_findings=0)
        self.use_clients([{"key": "bakery", "mode": "только наблюдаем"}], ["bakery"])
        code, out, _ = run(env)
        self.assertEqual(code, 0, out)
        self.assertEqual(out, "honor-bridge: клиентов 1, ошибок 0\n")
        want = os.path.join(env.inbox, "bakery", "guard") + "/"
        self.assertIn(f"## bakery — только наблюдаем: без новостей · файлы: {want}", self.seg())

    def test_missing_asr_and_voice_only_is_code_0(self):
        env = self.make(n_findings=0)
        env.chat("bakery", "**2026-12-17 10:00** — Lana: [media:voice/1234_abc.oga]\n")
        env.cfg["asr_dir"] = os.path.join(env.root, "no-asr")
        self.use_clients([{"key": "bakery", "mode": "только наблюдаем"}], ["bakery"])
        env.write_config()
        code, out, _ = run(env)
        self.assertEqual(code, 0, out)
        blk = block(self.seg(), "bakery")
        self.assertTrue(find(blk, "- голосовых без текста: 1 (см. prosby.md)"))
        self.assertFalse(find(blk, "просьбы за 48 ч"))

    def test_out_dir_paths_in_header(self):
        env = self.make(n_findings=0)
        abs_out = os.path.join(env.root, "abs")
        self.use_clients([
            {"key": "bakery", "mode": "только наблюдаем"},
            {"key": "school", "mode": "только наблюдаем", "out_dir": "custom/school"},
            {"key": "9primers", "mode": "только наблюдаем", "out_dir": abs_out},
        ], ["bakery", "school", "9primers"])
        code, out, _ = run(env)
        self.assertEqual(code, 0, out)
        seg = self.seg()
        inbox = env.inbox
        self.assertIn(f"## bakery — только наблюдаем: без новостей · файлы: "
                      f"{os.path.join(inbox, 'bakery', 'guard')}/", seg)
        school_dir = os.path.join(inbox, "custom", "school")
        self.assertIn(f"## school — только наблюдаем: без новостей · файлы: {school_dir}/", seg)
        self.assertTrue(os.path.isfile(os.path.join(school_dir, "trevogi.md")))
        self.assertIn(f"## 9primers — только наблюдаем: без новостей · файлы: {abs_out}/", seg)
        self.assertTrue(os.path.isfile(os.path.join(abs_out, "trevogi.md")))

    def test_shared_chat_extra_chats_and_keywords(self):
        env = self.make(n_findings=0)
        shared_dir = os.path.join(env.inbox, "coffee", "telegram", "smm")
        os.makedirs(shared_dir)
        shared = os.path.join(shared_dir, "chat.md")
        with open(shared, "w", encoding="utf-8") as fh:
            fh.write("**2026-12-17 10:00** — Lana: дайте звіти по кофейні\n"
                     "**2026-12-17 11:00** — Lana: треба звіт до 20.12\n")
        self.use_clients([
            {"key": "coffee", "mode": "запуск и аналитика",
             "keywords": ["кофейн", "кава", "coffee"]},
            {"key": "bikes", "mode": "запускает СММ клиента",
             "extra_chats": [shared], "keywords": ["bikes"]},
        ], ["coffee", "bikes"])
        code, out, _ = run(env)
        self.assertEqual(code, 0, out)
        seg = self.seg()
        mb, gb = block(seg, "coffee"), block(seg, "bikes")
        self.assertFalse(find(mb, "Lana:"))
        self.assertFalse(find(gb, "Lana:"))
        self.assertIn("## Ждёт ответа: 2", seg)
        line = find(seg, "дайте звіти по кофейні")
        self.assertEqual(line, ["- 21 ч · smm (coffee/bikes) · Lana: дайте звіти по кофейні"])
        self.assertEqual(find(seg, "Lana: треба звіт до 20.12"),
                         ["- 20 ч · smm (coffee/bikes) · Lana: треба звіт до 20.12 [проект уточнить]"])
        prosby_text = read(os.path.join(env.inbox, "bikes", "guard", "prosby.md"))
        self.assertIn("дайте звіти по кофейні", prosby_text)
        self.assertIn("треба звіт до 20.12", prosby_text)
        sroki = read(os.path.join(env.inbox, "_svodka", "sroki.md"))
        self.assertIn("проверить: (проект уточнить) треба звіт до 20.12", sroki)

    def test_missing_extra_chat_keeps_own_chats(self):
        env = self.make(n_findings=0)
        env.chat("bikes", "**2026-12-17 10:00** — Lana: дайте звіти\n")
        missing = os.path.join(env.root, "nope", "chat.md")
        self.use_clients([{"key": "bikes", "mode": "m", "extra_chats": [missing],
                           "keywords": ["bikes"]}], ["bikes"])
        code, _, _ = run(env)
        self.assertEqual(code, 1)
        seg = self.seg()
        blk = block(seg, "bikes")
        self.assertEqual(blk[1], "- НЕ ПРОВЕРЕНО: просьбы: FileNotFoundError")
        self.assertTrue(find(seg, "- 21 ч · bikes · Звіти · Lana: дайте звіти"))
        self.assertIn("bikes: просьбы: FileNotFoundError", "\n".join(seg))

    def test_unreadable_metaguard_dir(self):
        env = self.make(n_findings=0)
        self.use_clients([{"key": "stretch", "mode": "полное ведение"}], ["stretch"])
        real_listdir = os.listdir
        mg = env.cfg["metaguard_dir"]

        def fake(path):
            if path == mg:
                raise PermissionError(13, "x")
            return real_listdir(path)

        with mock.patch("honor_bridge.main.os.listdir", side_effect=fake):
            code, _, _ = run(env)
        self.assertEqual(code, 1)
        seg = self.seg()
        self.assertIn(f"сторож: {mg}: не читается", "\n".join(seg))
        blk = block(seg, "stretch")
        self.assertEqual(blk[1], "- НЕ ПРОВЕРЕНО: свежие данные сторожа не читаются")

    def test_six_busy_clients_unchecked_fit_40(self):
        env = self.make(n_findings=5)
        for c in env.cfg["clients"]:
            env.chat(c["key"], "".join(
                f"**2026-12-17 {10 + i:02d}:00** — Lana: дайте звіти {i}\n" for i in range(5)))
        with mock.patch("honor_bridge.main.prosby.parse_chat", side_effect=PermissionError(13, "x")):
            code, _, _ = run(env)
        self.assertEqual(code, 1)
        seg = self.seg()
        self.assertLessEqual(len(seg), 40)
        for c in env.cfg["clients"]:
            self.assertTrue(any(line.startswith(f"## {c['key']} — ") for line in seg), c["key"])
        self.assertEqual(len([line for line in seg if line.startswith("- НЕ ПРОВЕРЕНО: ")]), 6)


class WaitingDaysTest(unittest.TestCase):
    """Ключ waiting_days из config: ждущая просьба за 6 суток, отвеченная нет."""

    OLD = "**2026-12-12 10:00** — Lana: дайте старый отчёт\n"

    def setUp(self):
        self.env = Env()
        self.addCleanup(self.env.close)
        self.env.chat(CLIENTS[0]["key"], self.OLD)

    def _pros(self):
        return read(os.path.join(self.env.inbox, "stretch", "guard", "prosby.md"))

    def test_default_seven_days_takes_waiting(self):
        code, out, _ = run(self.env)
        self.assertEqual(code, 0, out)
        pros = self._pros()
        self.assertIn("дайте старый отчёт", pros)
        self.assertIn("# Просьбы: stretch (за 48 ч, ждущие ответа за 7 дн., время Киев)", pros)

    def test_config_waiting_days_three_drops_old_waiting(self):
        self.env.cfg["waiting_days"] = 3
        self.env.write_config()
        code, out, _ = run(self.env)
        self.assertEqual(code, 0, out)
        pros = self._pros()
        self.assertNotIn("дайте старый отчёт", pros)
        self.assertIn("ждущие ответа за 3 дн.", pros)


class KeepWordsTest(unittest.TestCase):
    """Ключ keep_words из config: слова, которые sanitize не вырезает."""

    def setUp(self):
        self.env = Env()
        self.addCleanup(self.env.close)
        self.old = set(prosby.KEEP_WORDS)
        self.addCleanup(self._restore)

    def _restore(self):
        prosby.KEEP_WORDS.clear()
        prosby.KEEP_WORDS.update(self.old)

    def _pros(self):
        return read(os.path.join(self.env.inbox, "stretch", "guard", "prosby.md"))

    def test_config_keep_words_filled_lowercase(self):
        self.env.cfg["keep_words"] = ["9Primers", " Bakery "]
        self.env.write_config()
        self.assertEqual(run(self.env)[0], 0)
        self.assertEqual(prosby.KEEP_WORDS, {"9primers", "bakery"})

    def test_bad_type_ignored(self):
        prosby.KEEP_WORDS.add("старое")
        self.env.cfg["keep_words"] = "9Primers"
        self.env.write_config()
        self.assertEqual(run(self.env)[0], 0)
        self.assertEqual(prosby.KEEP_WORDS, set())

    def test_main_keeps_word_from_config_in_requests(self):
        self.env.cfg["keep_words"] = ["9Primers"]
        self.env.write_config()
        self.env.chat("stretch", "**2026-12-17 10:00** — Lana: дайте звіти по 9Primers\n")
        self.assertEqual(run(self.env)[0], 0)
        self.assertIn("дайте звіти по 9Primers", self._pros())

    def test_without_config_word_is_cut_in_requests(self):
        self.env.chat("stretch", "**2026-12-17 10:00** — Lana: дайте звіти по 9Primers\n")
        self.assertEqual(run(self.env)[0], 0)
        self.assertNotIn("9Primers", self._pros())


if __name__ == "__main__":
    unittest.main()
