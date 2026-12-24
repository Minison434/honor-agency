#!/usr/bin/env python3
"""Тесты bot.py. Telegram и claude подменены заглушками."""
import json
import os
import re
import shutil
import tempfile
import threading
import time
import unittest
from unittest import mock
import unittest.mock

import bot as B

TOKEN = "123456:ABCDEFGHIJKLMNOPQRSTUVWXYZabcdef"


class FakeAPI:
    def __init__(self):
        self.sent = []
        self.actions = []
        self.updates = []
        self.get_updates_errors = []
        self.file_info = {}
        self.blobs = {}

    def get_updates(self, offset, timeout):
        if self.get_updates_errors:
            raise self.get_updates_errors.pop(0)
        return self.updates

    def send_message(self, chat_id, text):
        self.sent.append((chat_id, text))

    def send_chat_action(self, chat_id, action):
        self.actions.append(action)

    def get_file(self, file_id):
        return self.file_info[file_id]

    def download(self, file_path, max_bytes):
        return self.blobs[file_path]


class FakeRunner:
    def __init__(self, results=None):
        self.results = list(results or [])
        self.calls = []
        self.delay = 0

    def run(self, prompt, session_id=None):
        self.calls.append((prompt, session_id))
        if self.delay:
            time.sleep(self.delay)
        if self.results:
            return self.results.pop(0)
        return {"ok": True, "text": "ok", "session_id": "s1"}

    def stop(self):
        return False


def upd(uid, sender, text=None, chat_type="private", **extra):
    msg = {"chat": {"id": sender, "type": chat_type}, "from": {"id": sender}}
    if text is not None:
        msg["text"] = text
    msg.update(extra)
    return {"update_id": uid, "message": msg}


class BotTest(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp()
        self.api = FakeAPI()
        self.runner = FakeRunner()
        self.sleeps = []
        self.bot = B.Bot(self.home, TOKEN, self.api, self.runner, sleep=self.sleeps.append)

    def tearDown(self):
        shutil.rmtree(self.home, ignore_errors=True)

    def owner(self, uid=42):
        self.bot.state["owner_id"] = uid
        self.bot.save_state()

    def write_pair(self, code="k3y"):
        with open(os.path.join(self.home, "pair_code"), "w", encoding="utf-8") as f:
            f.write(code + "\n")

    def sent_texts(self):
        return [t for _, t in self.api.sent]

    def queued(self):
        out = []
        while not self.bot.q.empty():
            out.append(self.bot.q.get())
        return out

    def test_foreign_sender_ignored(self):
        self.owner(42)
        self.bot.handle_update(upd(1, 7, "привет"))
        self.assertEqual(self.queued(), [])
        self.assertEqual(self.api.sent, [])

    def test_owner_text_enqueued(self):
        self.owner(42)
        self.bot.handle_update(upd(1, 42, "привет"))
        self.assertEqual(self.queued(), ["привет"])

    def test_group_ignored(self):
        self.write_pair()
        self.bot.handle_update(upd(1, 42, "/start k3y", chat_type="group"))
        self.assertIsNone(self.bot.state["owner_id"])
        self.owner(42)
        self.bot.handle_update(upd(2, 42, "привет", chat_type="supergroup"))
        self.assertEqual(self.queued(), [])

    def test_pair_ok(self):
        self.write_pair("k3y")
        self.bot.handle_update(upd(5, 42, "/start k3y"))
        self.assertEqual(self.bot.state["owner_id"], 42)
        self.assertFalse(os.path.exists(os.path.join(self.home, "pair_code")))
        self.assertEqual(self.api.sent, [(42, "На связи. Пиши, что нужно.")])
        with open(os.path.join(self.home, "state.json"), encoding="utf-8") as f:
            self.assertEqual(json.load(f)["owner_id"], 42)

    def test_pair_unpaired_others_silent(self):
        self.write_pair("k3y")
        self.bot.handle_update(upd(1, 42, "привет"))
        self.bot.handle_update(upd(2, 42, "/start"))
        self.assertIsNone(self.bot.state["owner_id"])
        self.assertEqual(self.api.sent, [])

    def test_pair_wrong_then_right(self):
        self.write_pair("k3y")
        for i in range(4):
            self.bot.handle_update(upd(i + 1, 9, "/start bad"))
        self.bot.handle_update(upd(10, 42, "/start k3y"))
        self.assertEqual(self.bot.state["owner_id"], 42)

    def test_pair_blocked_after_five(self):
        self.write_pair("k3y")
        for i in range(5):
            self.bot.handle_update(upd(i + 1, 9, "/start bad"))
        self.assertTrue(self.bot.pair_blocked)
        self.bot.handle_update(upd(10, 42, "/start k3y"))
        self.assertIsNone(self.bot.state["owner_id"])
        self.assertEqual(self.api.sent, [])

    def test_offset_saved_before_handling(self):
        self.owner(42)
        with unittest.mock.patch.object(self.bot, "handle_message", side_effect=RuntimeError("x")):
            self.bot.handle_update(upd(10, 42, "hi"))
        with open(os.path.join(self.home, "state.json"), encoding="utf-8") as f:
            self.assertEqual(json.load(f)["offset"], 11)

    def test_409_pause_30(self):
        self.api.get_updates_errors = [B.TgError(409, "conflict")]
        self.bot.poll_once()
        self.assertEqual(self.sleeps, [30])

    def test_net_backoff(self):
        self.api.get_updates_errors = [B.NetError("x") for _ in range(3)]
        for _ in range(3):
            self.bot.poll_once()
        self.assertEqual(self.sleeps, [2, 4, 8])

    def test_split_text_long(self):
        t = "а" * 9000
        chunks = B.split_text(t)
        self.assertTrue(all(len(c) <= 4000 for c in chunks))
        self.assertEqual("".join(chunks), t)

    def test_split_text_by_lines(self):
        t = "x\n" * 3000
        chunks = B.split_text(t)
        self.assertTrue(all(len(c) <= 4000 for c in chunks))
        for c in chunks:
            for line in c.split("\n"):
                self.assertIn(line, ("x", ""))

    def test_parse_stdout_with_warning(self):
        out = 'Warning: something odd\n{"type":"result","result":"Привет","session_id":"abc"}\n'
        obj = B.parse_claude_stdout(out)
        self.assertEqual(obj["result"], "Привет")
        self.assertEqual(obj["session_id"], "abc")
        self.assertIsNone(B.parse_claude_stdout("Warning only\n{\"a\": 1}\n"))

    def test_scrub_token(self):
        s = f"https://api.telegram.org/bot{TOKEN}/getUpdates failed {TOKEN}"
        out = B.sanitize(s, TOKEN)
        self.assertNotIn(TOKEN, out)
        self.assertIn("***", out)
        self.assertNotIn("ABCDEFGHIJKLMNOP", B.sanitize(f"bot{TOKEN}/x"))

    def test_safe_name(self):
        self.assertEqual(B.safe_ext("../../evil.PDF"), "pdf")
        self.assertEqual(B.safe_ext("a.b$c"), "bin")
        self.assertEqual(B.safe_ext("x.toolong"), "bin")
        self.assertEqual(B.safe_ext(None), "bin")
        self.assertRegex(B.make_file_name("pdf"), r"^\d{8}-\d{6}_[0-9a-f]{8}\.pdf$")

    def test_resume_retry_without_session(self):
        self.owner(42)
        self.bot.state["session_id"] = "old"
        self.runner.results = [
            {"ok": False, "lost_session": True},
            {"ok": True, "text": "Готово", "session_id": "new"},
        ]
        self.bot.handle_update(upd(1, 42, "привет"))
        self.bot.process_batch(self.bot.take_batch())
        self.assertEqual(self.runner.calls, [("привет", "old"), ("привет", None)])
        self.assertEqual(self.sent_texts(), ["Готово"])
        self.assertEqual(self.bot.state["session_id"], "new")

    def test_batch_combined(self):
        self.owner(42)
        for i, t in enumerate(["a", "b", "c"]):
            self.bot.handle_update(upd(i + 1, 42, t))
        batch = self.bot.take_batch()
        self.assertEqual(len(batch), 3)
        self.bot.process_batch(batch)
        self.assertEqual(len(self.runner.calls), 1)
        self.assertEqual(self.runner.calls[0][0], "a\n\nb\n\nc")

    def test_limit_message(self):
        self.owner(42)
        self.runner.results = [{"ok": False, "limit": True, "reset": "5pm (Europe/Kyiv)"}]
        self.bot.q.put("x")
        self.bot.process_batch(self.bot.take_batch())
        self.assertTrue(self.sent_texts()[0].startswith("Упёрся в лимит подписки, продолжу после сброса."))
        self.assertIn("5pm", self.sent_texts()[0])

    def test_empty_reply_is_done(self):
        self.owner(42)
        self.runner.results = [{"ok": True, "text": "", "session_id": None}]
        self.bot.process_batch(["x"])
        self.assertEqual(self.sent_texts(), ["Готово."])

    def test_long_reply_split(self):
        self.owner(42)
        self.runner.results = [{"ok": True, "text": "a" * 9000, "session_id": None}]
        self.bot.process_batch(["x"])
        self.assertEqual(len(self.sent_texts()), 3)
        self.assertTrue(all(len(t) <= 4000 for t in self.sent_texts()))

    def test_long_run_message_once(self):
        self.owner(42)
        self.bot.long_after = 0
        self.bot.typing_every = 0.01
        self.runner.delay = 0.1
        self.bot.process_batch(["x"])
        self.assertEqual(self.sent_texts().count("Делаю, это займёт пару минут."), 1)
        self.assertIn("typing", self.api.actions)

    def test_voice_saved(self):
        self.owner(42)
        self.api.file_info["vf"] = {"file_path": "voice/file_1.oga"}
        self.api.blobs["voice/file_1.oga"] = b"OggS"
        self.bot.handle_update(upd(1, 42, None, voice={"file_id": "vf", "file_size": 100}))
        part = self.queued()[0]
        self.assertTrue(part.startswith("голосовое сообщение, файл: "))
        path = part.split(": ", 1)[1]
        self.assertTrue(path.startswith(self.bot.files_dir))
        self.assertTrue(path.endswith(".oga"))
        with open(path, "rb") as f:
            self.assertEqual(f.read(), b"OggS")

    def test_big_file_refused(self):
        self.owner(42)
        self.bot.handle_update(upd(1, 42, None, document={"file_id": "d", "file_size": 21 * 1024 * 1024}))
        self.assertEqual(self.sent_texts(), [B.TOO_BIG])
        self.assertIn("больше 20 МБ", self.queued()[0])

    def test_video_saved(self):
        self.owner(42)
        self.api.file_info["v"] = {"file_path": "videos/file_2.mp4"}
        self.api.blobs["videos/file_2.mp4"] = b"mp4"
        self.bot.handle_update(upd(1, 42, None, video={"file_id": "v", "file_size": 3}))
        self.assertTrue(self.queued()[0].endswith(".mp4"))

    def test_dev_note_once(self):
        self.owner(42)
        os.makedirs(os.path.join(self.bot.home, "dev"))
        with open(os.path.join(self.bot.home, "dev", "a.txt"), "w", encoding="utf-8") as f:
            f.write("готово")
        self.bot.dev_once()
        self.bot.dev_once()
        parts = self.queued()
        self.assertEqual(len(parts), 1)
        self.assertIn("готово", parts[0])

    def test_new_and_status(self):
        self.owner(42)
        self.bot.state["session_id"] = "x"
        self.bot.handle_update(upd(1, 42, "/new"))
        self.assertIsNone(self.bot.state["session_id"])
        self.bot.handle_update(upd(2, 42, "/status"))
        self.assertEqual(self.sent_texts()[-1], "свободен, в очереди: 0")

    def test_stop_nothing_running(self):
        self.owner(42)
        self.bot.handle_update(upd(1, 42, "/stop"))
        self.assertEqual(self.sent_texts(), ["Сейчас ничего не запущено."])

    def test_outbox_sent_and_moved(self):
        self.owner(42)
        ob = self.bot.outbox_dir
        with open(os.path.join(ob, "a.txt"), "w", encoding="utf-8") as f:
            f.write("hi")
        self.bot.outbox_once()
        self.assertEqual(self.api.sent, [(42, "hi")])
        self.assertTrue(os.path.exists(os.path.join(self.bot.sent_dir, "a.txt")))
        self.assertFalse(os.path.exists(os.path.join(ob, "a.txt")))

    def test_outbox_waits_without_owner(self):
        with open(os.path.join(self.bot.outbox_dir, "a.txt"), "w", encoding="utf-8") as f:
            f.write("hi")
        self.bot.outbox_once()
        self.assertEqual(self.api.sent, [])
        self.assertTrue(os.path.exists(os.path.join(self.bot.outbox_dir, "a.txt")))

    def test_shared_outbox_sent_once_symlink_and_readonly_skipped(self):
        self.owner(42)
        sh = self.bot.shared_outbox = os.path.join(self.home, "shared")
        os.makedirs(sh)
        with open(os.path.join(sh, "b.txt"), "w", encoding="utf-8") as f:
            f.write("hey")
        os.symlink(os.path.join(self.home, "state.json"), os.path.join(sh, "l.txt"))
        with mock.patch("os.access", return_value=False):
            self.bot.outbox_once()
        self.assertEqual(self.api.sent, [])
        self.bot.outbox_once()
        self.bot.outbox_once()
        self.assertEqual(self.api.sent, [(42, "hey")])
        self.assertTrue(os.path.exists(os.path.join(sh, "sent", "b.txt")))


if __name__ == "__main__":
    unittest.main()
