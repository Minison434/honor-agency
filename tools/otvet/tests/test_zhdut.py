import fcntl
import io
import json
import os
import shutil
import stat
import tempfile
import unittest
import urllib.request
from contextlib import redirect_stderr, redirect_stdout
from datetime import timedelta

from fakemeta import OUR_ID, OUR_NAME, PAGE, T0, Clock, FakeMeta, Project, conv, fmt, msg
from otvet import cli
from otvet import zhdut
from otvet.zhdut import ReadOnlyGraph


def C(cid, msgs, link=None, updated=None):
    c = conv(cid, msgs)
    if link is not None:
        c["link"] = link
    if updated is not None:
        c["updated_time"] = fmt(updated)
    return c


def ago(**kw):
    return T0 - timedelta(**kw)


def att(mid, t, who, name, **extra):
    m = msg(mid, t, "", who=who, name=name)
    m.update(extra)
    return m


class ZBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="zh-", dir=os.environ.get("TMPDIR"))
        self.fake = FakeMeta().start()
        self.clock = Clock(T0)
        self.p = Project(os.path.join(self.tmp, "proj"))

    def tearDown(self):
        self.fake.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)
        self.assertEqual(self.fake.posts(), [], "zhdut не должен слать POST")
        self.assertTrue(all(r["method"] == "GET" for r in self.fake.requests))

    def run_zh(self, outbox=None):
        out = io.StringIO()
        err = io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = zhdut.run(self.p.cfg, self.clock, self.fake.base, outbox)
        return code, out.getvalue(), err.getvalue()

    def data(self, name):
        return os.path.join(self.p.data, name)

    def out_json(self):
        with open(self.data("zhdut-out.json"), encoding="utf-8") as f:
            return json.load(f)

    def state(self):
        with open(self.data("zhdut.json"), encoding="utf-8") as f:
            return json.load(f)

    def conv_requests(self):
        return [r for r in self.fake.requests if r["path"] == PAGE + "/conversations"]

    def assertError(self, code, out, err):
        self.assertEqual(code, 2)
        self.assertEqual(out, "")
        self.assertTrue(err.startswith("не смог прочитать Meta: "), err)
        self.assertFalse(os.path.exists(self.data("denied")))


class Waiting(ZBase):
    def test_plain_waiting(self):
        self.fake.add(C("c1", [msg("m1", ago(hours=1), "привет", who="111", name="ann")]))
        code, out, err = self.run_zh()
        self.assertEqual(code, 0)
        self.assertIn("ann", out)
        self.assertIn("осталось 23ч 0м", out)
        item = self.out_json()["waiting"][0]
        self.assertEqual(item["name"], "ann")
        self.assertFalse(item["hot"])
        self.assertFalse(item["urgent"])
        self.assertIsNone(item["link"])

    def test_auto_reply_before_new_message_still_waiting(self):
        self.fake.add(C("c1", [
            msg("m1", ago(hours=3), "ліміт", who="111", name="ann"),
            msg("m2", ago(hours=2), "ЛИМИТ", ours=True),
            msg("m3", ago(hours=1), "гайд", who="111", name="ann"),
        ]))
        code, out, _ = self.run_zh()
        self.assertEqual(code, 0)
        self.assertEqual([w["name"] for w in self.out_json()["waiting"]], ["ann"])

    def test_answered_not_waiting(self):
        self.fake.add(C("c1", [
            msg("m1", ago(hours=2), "привет", who="111", name="ann"),
            msg("m2", ago(hours=1), "ответ", ours=True),
        ]))
        code, out, _ = self.run_zh()
        self.assertEqual(code, 0)
        self.assertEqual(self.out_json()["waiting"], [])
        self.assertEqual(out, "")

    def test_older_than_7_days_not_waiting(self):
        self.fake.add(C("c1", [msg("m1", ago(days=8), "привет", who="111", name="ann")],
                        updated=ago(days=8)))
        code, _, _ = self.run_zh()
        self.assertEqual(code, 0)
        self.assertEqual(self.out_json()["waiting"], [])

    def test_hot_when_analiz_then_our_reply_then_question(self):
        self.fake.add(C("c1", [
            msg("m1", ago(hours=5), "аналіз", who="111", name="ann"),
            msg("m2", ago(hours=4), "ОТВЕТ", ours=True),
            msg("m3", ago(hours=3), "вопрос про сборку", who="111", name="ann"),
        ]))
        self.run_zh()
        item = self.out_json()["waiting"][0]
        self.assertTrue(item["hot"])

    def test_not_hot_bare_keyword_after_reply(self):
        self.fake.add(C("c1", [
            msg("m1", ago(hours=5), "аналіз", who="111", name="ann"),
            msg("m2", ago(hours=4), "ОТВЕТ", ours=True),
            msg("m3", ago(hours=3), "аналіз", who="111", name="ann"),
        ]))
        self.run_zh()
        item = self.out_json()["waiting"][0]
        self.assertFalse(item["hot"])

    def test_not_hot_analiz_without_our_reply_after_it(self):
        self.fake.add(C("c1", [
            msg("m1", ago(hours=5), "ОТВЕТ", ours=True),
            msg("m2", ago(hours=3), "аналіз", who="111", name="ann"),
            msg("m3", ago(hours=2), "вопрос", who="111", name="ann"),
        ]))
        self.run_zh()
        self.assertFalse(self.out_json()["waiting"][0]["hot"])

    def test_hot_first_then_left_ascending_then_expired_last(self):
        self.fake.add(C("ann", [msg("a1", ago(hours=22), "привет", who="101", name="ann")]))
        self.fake.add(C("bob", [
            msg("b1", ago(hours=16), "аналіз", who="102", name="bob"),
            msg("b2", ago(hours=15), "ОТВЕТ", ours=True),
            msg("b3", ago(hours=14), "вопрос", who="102", name="bob"),
        ]))
        self.fake.add(C("cat", [msg("c1", ago(hours=19), "привет", who="103", name="cat")]))
        self.fake.add(C("dan", [msg("d1", ago(hours=25), "привет", who="104", name="dan")]))
        self.run_zh()
        names = [w["name"] for w in self.out_json()["waiting"]]
        self.assertEqual(names, ["bob", "ann", "cat", "dan"])
        self.assertLess(self.out_json()["waiting"][3]["left_minutes"], 0)

    def test_expired_text(self):
        self.fake.add(C("c1", [msg("m1", ago(hours=25), "привет", who="111", name="ann")]))
        _, out, _ = self.run_zh()
        self.assertIn("24 ч прошли", out)

    def test_urgent_marked_and_single_reminder(self):
        self.fake.add(C("c1", [msg("m1", ago(hours=19), "привет", who="111", name="ann")]))
        _, out1, _ = self.run_zh()
        self.assertIn("ann", out1)
        self.assertNotIn("СРОЧНО", out1)
        self.clock.t = T0 + timedelta(hours=1)
        _, out2, _ = self.run_zh()
        self.assertEqual(out2, "")
        self.clock.t = T0 + timedelta(hours=2)
        _, out3, _ = self.run_zh()
        self.assertIn("СРОЧНО", out3)
        self.clock.t = T0 + timedelta(hours=2)
        _, out4, _ = self.run_zh()
        self.assertEqual(out4, "")

    def test_first_seen_urgent_never_repeats(self):
        self.fake.add(C("c1", [msg("m1", ago(hours=22), "привет", who="111", name="ann")]))
        _, out1, _ = self.run_zh()
        self.assertIn("СРОЧНО", out1)
        self.clock.t = T0 + timedelta(minutes=30)
        _, out2, _ = self.run_zh()
        self.assertEqual(out2, "")

    def test_new_message_prints_again(self):
        self.fake.add(C("c1", [msg("m1", ago(hours=2), "привет", who="111", name="ann")]))
        self.run_zh()
        self.fake.add(C("c1", [msg("m1", ago(hours=2), "привет", who="111", name="ann"),
                               msg("m2", ago(minutes=5), "ещё", who="111", name="ann")]))
        _, out, _ = self.run_zh()
        self.assertIn("ann", out)


class Guide(ZBase):
    def test_guide_once_with_link_and_survives_leaving_window(self):
        link = "https://ig.example/l/1"
        self.fake.add(C("c1", [msg("m1", ago(hours=2), "гайд", who="444", name="dan")],
                        link=link))
        _, out1, _ = self.run_zh()
        self.assertIn("Гайд, обещали написать:", out1)
        self.assertIn(link, out1)
        self.assertIn("22.12.2026 12:00", out1)
        g = self.out_json()["guide"]
        self.assertEqual(g, [{"name": "dan", "date": "22.12.2026 12:00", "link": link}])
        _, out2, _ = self.run_zh()
        self.assertEqual(out2, "")
        self.fake.convs.clear()
        _, out3, _ = self.run_zh()
        self.assertEqual(out3, "")
        self.assertEqual(len(self.out_json()["guide"]), 1)

    def test_guide_without_link(self):
        self.fake.add(C("c1", [msg("m1", ago(hours=2), "guide", who="444", name="dan")]))
        _, out, _ = self.run_zh()
        self.assertIn("dan", out)
        self.assertIsNone(self.out_json()["guide"][0]["link"])

    def test_delete_person_removes_and_no_readd_from_older(self):
        self.fake.add(C("c1", [
            msg("m1", ago(hours=2), "гайд", who="444", name="dan"),
            msg("m2", ago(hours=1), "привет", who="444", name="dan"),
        ]))
        self.run_zh()
        self.assertEqual(len(self.out_json()["waiting"]), 1)
        self.clock.t = ago(minutes=30)
        out = io.StringIO()
        with redirect_stdout(out):
            code = cli.main(["--config", self.p.cfg, "delete-person", "444"],
                            now=self.clock, base=self.fake.base)
        self.assertEqual(code, 0)
        self.assertEqual(self.out_json()["guide"], [])
        self.assertEqual(self.out_json()["waiting"], [])
        self.assertNotIn("444", json.dumps(self.state()))
        self.assertNotIn("dan", json.dumps(self.state()))
        self.clock.t = T0
        _, out2, _ = self.run_zh()
        self.assertEqual(out2, "")
        self.assertEqual(self.out_json()["guide"], [])
        self.fake.add(C("c1", [
            msg("m1", ago(hours=2), "гайд", who="444", name="dan"),
            msg("m3", ago(minutes=10), "гайд", who="444", name="dan"),
        ]))
        _, out3, _ = self.run_zh()
        self.assertIn("dan", out3)
        self.assertEqual(self.out_json()["guide"][0]["name"], "dan")


class Text(ZBase):
    def test_masking_email_phone_and_name(self):
        self.fake.add(C("c1", [msg("m1", ago(hours=1),
                                   "пишите a.b@example.org или +380 00 000 00 00 спасибо",
                                   who="555", name="x@example.com")]))
        self.run_zh()
        item = self.out_json()["waiting"][0]
        self.assertIn("[почта]", item["preview"])
        self.assertIn("[телефон]", item["preview"])
        self.assertNotIn("@", item["preview"])
        self.assertNotIn("67 123", item["preview"])
        self.assertEqual(item["name"], "[почта]")

    def test_short_numbers_not_masked(self):
        self.fake.add(C("c1", [msg("m1", ago(hours=1), "1234 шт", who="111", name="ann")]))
        self.run_zh()
        self.assertEqual(self.out_json()["waiting"][0]["preview"], "1234 шт")

    def test_preview_80_chars_and_newlines(self):
        self.fake.add(C("c1", [msg("m1", ago(hours=1), "а" * 100 + "\nb", who="111", name="ann")]))
        self.run_zh()
        preview = self.out_json()["waiting"][0]["preview"]
        self.assertEqual(len(preview), 80)
        self.assertNotIn("\n", preview)

    def test_newline_becomes_space(self):
        self.fake.add(C("c1", [msg("m1", ago(hours=1), "строка1\nстрока2", who="111", name="ann")]))
        self.run_zh()
        self.assertEqual(self.out_json()["waiting"][0]["preview"], "строка1 строка2")

    def test_attachment_words(self):
        cases = {
            "стикер": {"attachments": {"data": [{"image_data": {"render_as_sticker": True}}]}},
            "фото": {"attachments": {"data": [{"image_data": {"url": "x"}}]}},
            "видео": {"attachments": {"data": [{"video_data": {"url": "x"}}]}},
            "голосовое": {"attachments": {"data": [{"mime_type": "audio/ogg"}]}},
            "голосовое#2": {"attachments": {"data": [{"name": "Audio.ogg"}]}},
            "репост": {"shares": {"data": [{"link": "x"}]}},
            "ответ на сторис": {"story": {"mention": {}}},
            "вложение": {"attachments": {"data": [{"file_url": "x"}]}},
        }
        msgs = []
        for i, (word, extra) in enumerate(cases.items()):
            msgs.append(C("c{}".format(i), [att("m{}".format(i), ago(hours=1), str(100 + i),
                                                "u{}".format(i), **extra)]))
        for c in msgs:
            self.fake.add(c)
        self.run_zh()
        got = {w["name"]: w["preview"] for w in self.out_json()["waiting"]}
        for i, word in enumerate(cases):
            self.assertEqual(got["u{}".format(i)], word.split("#")[0])

    def test_no_text_in_state_journal_or_stderr(self):
        self.fake.add(C("c1", [msg("m1", ago(hours=1), "СЕКРЕТНЫЙ ТЕКСТ", who="111", name="ann")]))
        code, out, err = self.run_zh()
        self.assertEqual(code, 0)
        self.assertEqual(err, "")
        for name in os.listdir(self.p.data):
            if name == "zhdut-out.json":
                continue
            with open(self.data(name), "rb") as f:
                self.assertNotIn("СЕКРЕТНЫЙ".encode("utf-8"), f.read(), name)
        self.assertFalse(os.path.exists(self.data("journal.jsonl")))

    def test_modes_600(self):
        self.fake.add(C("c1", [msg("m1", ago(hours=1), "привет", who="111", name="ann")]))
        self.run_zh()
        self.assertEqual(stat.S_IMODE(os.stat(self.data("zhdut.json")).st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(os.stat(self.data("zhdut-out.json")).st_mode), 0o600)

    def test_nothing_new_is_empty(self):
        self.fake.add(C("c1", [msg("m1", ago(hours=1), "привет", who="111", name="ann")]))
        self.run_zh()
        code, out, err = self.run_zh()
        self.assertEqual((code, out, err), (0, "", ""))

    def test_kyiv_time_in_output(self):
        self.fake.add(C("c1", [msg("m1", ago(hours=1), "привет", who="111", name="ann")]))
        self.run_zh()
        self.assertEqual(self.out_json()["waiting"][0]["time_kyiv"], "22.12.2026 13:00")

    def test_unparsed_line_shown_once_per_count(self):
        bad = C("bad", [{"id": "x1", "created_time": fmt(ago(hours=1)), "message": "hi"}])
        self.fake.add(bad)
        self.fake.add(C("c1", [msg("m1", ago(hours=1), "привет", who="111", name="ann")]))
        _, out1, _ = self.run_zh()
        self.assertIn("не разобрано диалогов: 1", out1)
        _, out2, _ = self.run_zh()
        self.assertEqual(out2, "")


class Errors(ZBase):
    def test_no_token_file(self):
        os.remove(self.p.token)
        self.assertError(*self.run_zh())

    def test_server_error_on_conversations(self):
        self.fake.conv_hook = lambda q: (500, "server error")
        self.assertError(*self.run_zh())

    def test_rate_on_conversations(self):
        self.fake.conv_hook = lambda q: (429, {"error": {"code": 4, "message": "many"}})
        self.assertError(*self.run_zh())

    def test_token_error_190(self):
        self.fake.conv_hook = lambda q: (401, {"error": {"code": 190, "message": "tok"}})
        self.assertError(*self.run_zh())

    def test_future_pause_is_error_and_not_changed(self):
        os.makedirs(self.p.data, exist_ok=True)
        with open(self.data("pause_until"), "w", encoding="utf-8") as f:
            f.write((T0 + timedelta(hours=1)).isoformat(timespec="seconds") + "\n")
        self.assertError(*self.run_zh())
        with open(self.data("pause_until"), encoding="utf-8") as f:
            self.assertEqual(f.read(), (T0 + timedelta(hours=1)).isoformat(timespec="seconds") + "\n")
        self.assertEqual(self.fake.requests, [])

    def test_empty_ig_user_id_is_error(self):
        self.p.set_cfg(ig_user_id="")
        self.assertError(*self.run_zh())

    def test_account_id_mismatch(self):
        self.fake.ig_account = {"id": "9999", "username": OUR_NAME}
        self.fake.add(C("c1", [msg("m1", ago(hours=1), "привет", who="111", name="ann")]))
        self.assertError(*self.run_zh())
        self.assertEqual(self.conv_requests(), [])

    def test_account_username_mismatch(self):
        self.fake.ig_account = {"id": OUR_ID, "username": "other_name"}
        self.fake.add(C("c1", [msg("m1", ago(hours=1), "привет", who="111", name="ann")]))
        self.assertError(*self.run_zh())
        self.assertEqual(self.conv_requests(), [])

    def test_stop_file_does_not_stop_zhdut(self):
        self.p.set_cfg(live=True)
        with open(os.path.join(self.p.root, "STOP"), "w", encoding="utf-8"):
            pass
        self.fake.add(C("c1", [msg("m1", ago(hours=1), "привет", who="111", name="ann")]))
        code, out, _ = self.run_zh()
        self.assertEqual(code, 0)
        self.assertIn("ann", out)


class Paging(ZBase):
    def test_pagination_past_5_pages(self):
        self.fake.page_size = 1
        for i in range(7):
            self.fake.add(C("c{}".format(i), [msg("m{}".format(i), ago(hours=1),
                                                 "привет", who=str(100 + i), name="u{}".format(i))]))
        code, _, _ = self.run_zh()
        self.assertEqual(code, 0)
        self.assertEqual(len(self.out_json()["waiting"]), 7)
        self.assertEqual(len(self.conv_requests()), 7)

    def test_stops_on_page_where_all_are_older_than_7_days(self):
        self.fake.page_size = 1
        self.fake.add(C("c0", [msg("m0", ago(hours=1), "привет", who="100", name="u0")]))
        self.fake.add(C("c1", [msg("m1", ago(hours=1), "привет", who="101", name="u1")]))
        self.fake.add(C("c2", [msg("m2", ago(days=9), "привет", who="102", name="u2")],
                        updated=ago(days=9)))
        self.fake.add(C("c3", [msg("m3", ago(days=9), "привет", who="103", name="u3")],
                        updated=ago(days=9)))
        code, _, _ = self.run_zh()
        self.assertEqual(code, 0)
        self.assertEqual(len(self.conv_requests()), 3)
        self.assertEqual(len(self.out_json()["waiting"]), 2)

    def test_200_pages_without_old_is_error(self):
        self.fake.page_size = 1
        for i in range(201):
            self.fake.add(C("c{:03d}".format(i), [msg("m{}".format(i), ago(hours=1),
                                                     "привет", who=str(1000 + i), name="u")]))
        self.assertError(*self.run_zh())
        self.assertEqual(len(self.conv_requests()), 200)

    def test_field_fallback_without_link(self):
        self.fake.conv_hook = lambda q: (400, {"error": {"code": 100, "message": "f"}}) \
            if "link" in q.get("fields", "") else None
        self.fake.add(C("c1", [msg("m1", ago(hours=1), "привет", who="111", name="ann")],
                        link="https://ig.example/l/1"))
        code, _, _ = self.run_zh()
        self.assertEqual(code, 0)
        self.assertNotIn("link", self.conv_requests()[-1]["query"]["fields"])

    def test_field_fallback_minimal_fields(self):
        self.fake.conv_hook = lambda q: (400, {"error": {"code": 100, "message": "f"}}) \
            if ("link" in q.get("fields", "") or "attachments" in q.get("fields", "")) else None
        self.fake.add(C("c1", [msg("m1", ago(hours=1), "привет", who="111", name="ann")]))
        code, _, _ = self.run_zh()
        self.assertEqual(code, 0)
        fields = self.conv_requests()[-1]["query"]["fields"]
        self.assertNotIn("attachments", fields)
        self.assertNotIn("link", fields)

    def test_field_fallback_all_fail_is_error(self):
        self.fake.conv_hook = lambda q: (400, {"error": {"code": 100, "message": "f"}})
        self.fake.add(C("c1", [msg("m1", ago(hours=1), "привет", who="111", name="ann")]))
        code, out, err = self.run_zh()
        self.assertEqual(code, 2)
        self.assertEqual(out, "")
        self.assertEqual(len(self.conv_requests()), 3)


class Outbox(ZBase):
    def outbox_files(self, box):
        return sorted(n for n in os.listdir(box) if n.endswith(".txt"))

    def test_outbox_file_mode_and_content(self):
        box = os.path.join(self.tmp, "outbox")
        os.makedirs(box)
        self.fake.add(C("c1", [msg("m1", ago(hours=1), "привет", who="111", name="ann")]))
        code, out, _ = self.run_zh(outbox=box)
        self.assertEqual((code, out), (0, ""))
        files = self.outbox_files(box)
        self.assertEqual(len(files), 1)
        self.assertTrue(files[0].startswith("zhdut-"))
        path = os.path.join(box, files[0])
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o640)
        with open(path, encoding="utf-8") as f:
            self.assertIn("ann", f.read())
        self.assertEqual([n for n in os.listdir(box) if not n.endswith(".txt")], [])

    def test_outbox_failure_does_not_save_state(self):
        box = os.path.join(self.tmp, "nobox")
        self.fake.add(C("c1", [msg("m1", ago(hours=1), "привет", who="111", name="ann")]))
        code, _, err = self.run_zh(outbox=box)
        self.assertEqual(code, 2)
        self.assertFalse(os.path.exists(self.data("zhdut.json")))
        os.makedirs(box)
        code, _, _ = self.run_zh(outbox=box)
        self.assertEqual(code, 0)
        self.assertEqual(len(self.outbox_files(box)), 1)

    def test_error_written_to_outbox_once(self):
        box = os.path.join(self.tmp, "outbox")
        os.makedirs(box)
        self.fake.conv_hook = lambda q: (500, "server error")
        code, out, err = self.run_zh(outbox=box)
        self.assertEqual((code, out), (2, ""))
        self.assertEqual(len(self.outbox_files(box)), 1)
        with open(os.path.join(box, self.outbox_files(box)[0]), encoding="utf-8") as f:
            self.assertTrue(f.read().startswith("не смог прочитать Meta: "))
        self.run_zh(outbox=box)
        self.assertEqual(len(self.outbox_files(box)), 1)
        self.fake.conv_hook = None
        self.fake.add(C("c1", [msg("m1", ago(hours=1), "привет", who="111", name="ann")]))
        self.assertEqual(self.run_zh(outbox=box)[0], 0)
        self.fake.conv_hook = lambda q: (500, "server error")
        self.run_zh(outbox=box)
        self.assertEqual(len(self.outbox_files(box)), 3)


class Locking(ZBase):
    def test_busy_lock_quiet_exit_zero(self):
        os.makedirs(self.p.data, exist_ok=True)
        fd = os.open(self.data("zhdut.lock"), os.O_RDWR | os.O_CREAT, 0o600)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            code, out, err = self.run_zh()
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)
        self.assertEqual((code, out, err), (0, "", ""))
        self.assertEqual(self.fake.requests, [])


class ReadOnly(ZBase):
    def test_read_only_graph_raises_on_post_and_send(self):
        g = ReadOnlyGraph("tok", "v27.0", PAGE, base=self.fake.base)
        with self.assertRaises(RuntimeError):
            g.post(PAGE + "/messages", {"recipient": {"id": "1"}, "message": {"text": "x"}})
        with self.assertRaises(RuntimeError):
            g.send_message("111", "x")
        req = urllib.request.Request(self.fake.base + "/v27.0/x", data=b"{}", method="POST")
        with self.assertRaises(RuntimeError):
            g._send(req)
        self.assertEqual(self.fake.requests, [])

    def test_delete_person_without_state_is_safe(self):
        out = io.StringIO()
        with redirect_stdout(out):
            code = cli.main(["--config", self.p.cfg, "delete-person", "444"],
                            now=self.clock, base=self.fake.base)
        self.assertEqual(code, 0)
        self.assertFalse(os.path.exists(self.data("zhdut-out.json")))


if __name__ == "__main__":
    unittest.main()
