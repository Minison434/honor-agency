import fcntl
import io
import json
import os
import shutil
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import timedelta

from fakemeta import OUR_ID, PAGE, T0, Clock, FakeMeta, Project, conv, fmt, msg
from otvet import cli
from otvet import journal as jn
from otvet import status as st


def ago(minutes):
    return T0 - timedelta(minutes=minutes)


class EngineBase(unittest.TestCase):
    prime = True
    project_kw = {}

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="eng-", dir=os.environ.get("TMPDIR"))
        self.fake = FakeMeta().start()
        self.clock = Clock(T0)
        self.p = Project(os.path.join(self.tmp, "proj"), **self.project_kw)
        if self.prime:
            self.p.prime_enabled()

    def tearDown(self):
        self.fake.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_cli(self):
        out = io.StringIO()
        with redirect_stdout(out):
            code = cli.main(["--config", self.p.cfg, "run", "--once"],
                            now=self.clock, base=self.fake.base)
        self.out = out.getvalue()
        return code

    def salt(self):
        return jn.load_salt(self.p.data)

    def intent(self, when, person, mid, rule="analiz", sent=True):
        ph = jn.hash_id(self.salt(), person)
        mh = jn.hash_id(self.salt(), mid)
        self.p.append_raw({"event": "intent", "person": ph, "mid": mh, "rule": rule,
                           "ts": fmt(when)})
        if sent:
            self.p.append_raw({"event": "sent", "mid": mh, "ts": fmt(when)})
        return ph, mh

    def status_text(self):
        with open(os.path.join(self.p.root, "status.md"), encoding="utf-8") as f:
            return f.read()


class LiveSendTest(EngineBase):
    def test_sends_analiz_once_and_no_raw_ids_in_journal(self):
        self.fake.add(conv("c1", [msg("mid_raw_Q7", ago(10), "аналіз", who="900000000",
                                      name="someone")]))
        self.assertEqual(self.run_cli(), 0)
        posts = self.fake.posts()
        self.assertEqual(len(posts), 1)
        self.assertEqual(posts[0]["body"], {"recipient": {"id": "900000000"},
                                            "message": {"text": "ОТВЕТ ПО АНАЛИЗУ\n"}})
        self.assertEqual(posts[0]["auth"], "Bearer " + "PAGE-TOKEN-FAKE-0002")
        events = [r["event"] for r in self.p.journal()]
        self.assertIn("intent", events)
        self.assertIn("sent", events)
        text = self.p.journal_text() + self.status_text()
        for secret in ("900000000", "mid_raw_Q7", "аналіз", "someone", "example_agency"):
            self.assertNotIn(secret, text)
        self.assertEqual(oct(os.stat(os.path.join(self.p.data, "journal.jsonl")).st_mode & 0o777),
                         "0o600")

    def test_second_run_does_not_resend(self):
        self.fake.add(conv("c1", [msg("m1", ago(10), "аналіз")]))
        self.run_cli()
        self.clock.t = T0 + timedelta(minutes=1)
        self.assertEqual(self.run_cli(), 0)
        self.assertEqual(len(self.fake.posts()), 1)

    def test_status_counts_waiting_for_unclassified_newest(self):
        self.fake.add(conv("c1", [msg("m1", ago(10), "привет")]))
        self.run_cli()
        self.assertIn("ждёт человека: 1", self.status_text())
        self.assertEqual(self.fake.posts(), [])

    def test_check_ok_on_valid_project(self):
        self.p.write_text("texts/analiz.txt", "коротко\n")
        out = io.StringIO()
        with redirect_stdout(out):
            code = cli.main(["--config", self.p.cfg, "check"], now=self.clock)
        self.assertEqual(code, 0)
        self.assertIn("ok", out.getvalue())


class LiveFalseTest(EngineBase):
    def test_live_false_never_posts_and_prints_would_send(self):
        self.p.set_cfg(live=False)
        self.fake.add(conv("c1", [msg("m1", ago(10), "аналіз")]))
        self.assertEqual(self.run_cli(), 0)
        self.assertEqual(self.fake.posts(), [])
        self.assertIn("было бы отправлено: analiz ", self.out)
        events = [r["event"] for r in self.p.journal()]
        self.assertNotIn("intent", events)
        self.assertEqual(events[-1], "disabled")

    def test_live_false_long_text_warns_and_continues(self):
        self.p.set_cfg(live=False)
        self.p.write_text("texts/analiz.txt", "я" * 618)  # 1236 байт
        self.assertEqual(self.run_cli(), 0)
        self.assertIn("предупреждение: текст analiz: 1236 байт", self.out)


class StopTest(EngineBase):
    def test_stop_in_data_before_run_no_network_and_disabled(self):
        open(os.path.join(self.p.data, "STOP"), "w").close()
        self.assertEqual(self.run_cli(), 0)
        self.assertEqual(self.fake.requests, [])
        self.assertEqual(self.p.journal()[-1]["event"], "disabled")

    def test_stop_in_config_dir_no_network(self):
        open(os.path.join(self.p.root, "STOP"), "w").close()
        self.assertEqual(self.run_cli(), 0)
        self.assertEqual(self.fake.requests, [])

    def test_stop_appears_before_post(self):
        self.fake.add(conv("c1", [msg("m1", ago(10), "аналіз")]))

        def hook(srv, method, rest):
            if method == "GET" and rest == "c1":
                open(os.path.join(self.p.root, "STOP"), "w").close()
        self.fake.hook = hook
        self.assertEqual(self.run_cli(), 0)
        self.assertEqual(self.fake.posts(), [])
        self.assertEqual(self.p.journal()[-1]["event"], "disabled")


class FilterTest(EngineBase):
    def test_test_only_blocks_other_person(self):
        self.p.set_cfg(test_only=["999"])
        self.fake.add(conv("c1", [msg("m1", ago(10), "аналіз", who="111")]))
        self.run_cli()
        self.assertEqual(self.fake.posts(), [])

    def test_test_only_allows_listed_person(self):
        self.p.set_cfg(test_only=["111"])
        self.fake.add(conv("c1", [msg("m1", ago(10), "аналіз", who="111")]))
        self.run_cli()
        self.assertEqual(len(self.fake.posts()), 1)

    def test_enable_moment_skips_old_messages(self):
        self.prime = False
        self.p = Project(os.path.join(self.tmp, "proj2"))
        self.fake.add(conv("c1", [msg("m1", ago(10), "аналіз")]))
        self.assertEqual(self.run_cli(), 0)
        self.assertEqual(self.fake.posts(), [])
        self.assertEqual(self.p.journal()[-1]["event"], "enabled")
        self.fake.add(conv("c2", [msg("m2", ago(-0.5), "аналіз", who="222")]))
        self.clock.t = T0 + timedelta(minutes=1)
        self.run_cli()
        self.assertEqual(len(self.fake.posts()), 1)

    def test_age_limit_23h(self):
        self.fake.add(conv("c1", [msg("old", ago(23 * 60 + 1), "аналіз")]))
        self.fake.add(conv("c2", [msg("ok", ago(22 * 60 + 59), "аналіз", who="222")]))
        self.run_cli()
        self.assertEqual(len(self.fake.posts()), 1)
        self.assertEqual(self.fake.posts()[0]["body"]["recipient"]["id"], "222")
        self.assertNotIn("c1", [r["path"] for r in self.fake.gets_conv()])

    def test_our_later_outgoing_blocks_before_fetch(self):
        self.fake.add(conv("c1", [msg("m1", ago(10), "аналіз"),
                                  msg("o1", ago(5), "ok", ours=True)]))
        self.run_cli()
        self.assertEqual(self.fake.posts(), [])
        self.assertEqual(self.fake.gets_conv(), [])

    def test_newer_unclassified_blocks_before_fetch(self):
        self.fake.add(conv("c1", [msg("m1", ago(10), "аналіз"),
                                  msg("m2", ago(5), "привет")]))
        self.run_cli()
        self.assertEqual(self.fake.posts(), [])
        self.assertEqual(self.fake.gets_conv(), [])

    def test_disabled_rule_never_answers(self):
        self.fake.add(conv("c1", [msg("m1", ago(10), "ліміт")]))
        self.run_cli()
        self.assertEqual(self.fake.posts(), [])

    def test_skip_word_never_answers(self):
        self.fake.add(conv("c1", [msg("m1", ago(10), "аналіз не")]))
        self.run_cli()
        self.assertEqual(self.fake.posts(), [])

    def test_max_words_never_answers(self):
        self.fake.add(conv("c1", [msg("m1", ago(10), "аналіз а б в г")]))
        self.run_cli()
        self.assertEqual(self.fake.posts(), [])


class CapsTest(EngineBase):
    def test_same_person_rule_24h_blocks(self):
        self.intent(ago(120), "111", "old1", sent=True)
        self.fake.add(conv("c1", [msg("m1", ago(10), "аналіз", who="111")]))
        self.run_cli()
        self.assertEqual(self.fake.posts(), [])

    def test_other_person_same_rule_not_blocked(self):
        self.intent(ago(120), "111", "old1", sent=True)
        self.fake.add(conv("c1", [msg("m1", ago(10), "аналіз", who="222")]))
        self.run_cli()
        self.assertEqual(len(self.fake.posts()), 1)

    def test_hourly_cap_blocks(self):
        self.p.set_cfg(max_per_hour=1)
        self.intent(ago(10), "333", "old2", sent=False)
        self.fake.add(conv("c1", [msg("m1", ago(10), "аналіз", who="111")]))
        self.run_cli()
        self.assertEqual(self.fake.posts(), [])

    def test_daily_cap_blocks(self):
        self.p.set_cfg(max_per_day=1)
        self.intent(ago(5 * 60), "333", "old3", sent=True)
        self.fake.add(conv("c1", [msg("m1", ago(10), "аналіз", who="111")]))
        self.run_cli()
        self.assertEqual(self.fake.posts(), [])

    def test_mid_already_intent_blocks(self):
        self.intent(ago(120), "222", "m1", sent=False)
        self.fake.add(conv("c1", [msg("m1", ago(10), "аналіз", who="111")]))
        self.run_cli()
        self.assertEqual(self.fake.posts(), [])

    def test_ambiguous_is_never_resent(self):
        self.fake.behaviour = ["e500"]
        self.fake.add(conv("c1", [msg("m1", ago(10), "аналіз")]))
        self.run_cli()
        self.clock.t = T0 + timedelta(minutes=1)
        self.run_cli()
        self.assertEqual(len(self.fake.posts()), 1)
        self.assertIn("unknown", [r["event"] for r in self.p.journal()])
        self.assertIn("нужен человек: 1", self.status_text())

    def test_token_error_exit_1_and_intent_blocks_next_run(self):
        self.fake.behaviour = ["190"]
        self.fake.add(conv("c1", [msg("m1", ago(10), "аналіз")]))
        self.assertEqual(self.run_cli(), 1)
        self.clock.t = T0 + timedelta(minutes=1)
        self.assertEqual(self.run_cli(), 0)
        self.assertEqual(len(self.fake.posts()), 1)

    def test_intent_written_before_post(self):
        seen = {}

        def hook(srv, method, rest):
            if method == "POST":
                seen["journal"] = self.p.journal_text()
        self.fake.hook = hook
        self.fake.add(conv("c1", [msg("m1", ago(10), "аналіз")]))
        self.run_cli()
        self.assertIn('"event": "intent"', seen.get("journal", ""))

    def test_recheck_newer_incoming_after_fetch_blocks_send(self):
        def hook(srv, method, rest):
            if method == "GET" and rest == "c1":
                srv.convs["c1"]["messages"]["data"].append(msg("m2", ago(1), "привет"))
        self.fake.hook = hook
        self.fake.add(conv("c1", [msg("m1", ago(10), "аналіз")]))
        self.run_cli()
        self.assertEqual(self.fake.posts(), [])

    def test_recheck_our_newer_after_fetch_blocks_send(self):
        def hook(srv, method, rest):
            if method == "GET" and rest == "c1":
                srv.convs["c1"]["messages"]["data"].append(msg("o2", ago(1), "ok", ours=True))
        self.fake.hook = hook
        self.fake.add(conv("c1", [msg("m1", ago(10), "аналіз")]))
        self.run_cli()
        self.assertEqual(self.fake.posts(), [])

    def test_recheck_age_uses_current_clock(self):
        def hook(srv, method, rest):
            if method == "GET" and rest == "c1":
                self.clock.t = T0 + timedelta(hours=23)
        self.fake.hook = hook
        self.fake.add(conv("c1", [msg("m1", ago(10), "аналіз")]))
        self.run_cli()
        self.assertEqual(self.fake.posts(), [])


class ErrorsTest(EngineBase):
    def test_lock_busy_quiet_exit_no_network(self):
        os.makedirs(self.p.data, exist_ok=True)
        fd = os.open(os.path.join(self.p.data, jn.LOCK), os.O_RDWR | os.O_CREAT, 0o600)
        fcntl.flock(fd, fcntl.LOCK_EX)
        try:
            self.fake.add(conv("c1", [msg("m1", ago(10), "аналіз")]))
            self.assertEqual(self.run_cli(), 0)
        finally:
            os.close(fd)
        self.assertEqual(self.fake.requests, [])
        self.assertEqual(self.out, "")

    def test_denied_file_blocks_without_network(self):
        with open(os.path.join(self.p.data, "denied"), "w") as f:
            f.write("x\n")
        self.fake.add(conv("c1", [msg("m1", ago(10), "аналіз")]))
        self.assertEqual(self.run_cli(), 0)
        self.assertEqual(self.fake.requests, [])
        self.assertIn("Meta не разрешает отвечать посторонним, нужна проверка приложения", self.status_text())
        self.assertIn("удалите data/denied после проверки", self.status_text())

    def test_denied_response_creates_file_and_exit_1(self):
        self.fake.behaviour = ["10"]
        self.fake.add(conv("c1", [msg("m1", ago(10), "аналіз")]))
        self.assertEqual(self.run_cli(), 1)
        self.assertTrue(os.path.exists(os.path.join(self.p.data, "denied")))
        self.assertIn("Meta не разрешает отвечать посторонним", self.out)
        self.assertIn("denied", [r["event"] for r in self.p.journal()])
        self.clock.t = T0 + timedelta(minutes=1)
        n = len(self.fake.requests)
        self.assertEqual(self.run_cli(), 0)
        self.assertEqual(len(self.fake.requests), n)

    def test_window_subcode_is_not_denied(self):
        self.fake.behaviour = ["10w"]
        self.fake.add(conv("c1", [msg("m1", ago(10), "аналіз")]))
        self.assertEqual(self.run_cli(), 0)
        self.assertFalse(os.path.exists(os.path.join(self.p.data, "denied")))
        self.assertIn("failed", [r["event"] for r in self.p.journal()])

    def test_rate_pause_then_release(self):
        self.fake.behaviour = ["429"]
        self.fake.add(conv("c1", [msg("m1", ago(10), "аналіз")]))
        self.assertEqual(self.run_cli(), 0)
        self.assertIn("rate", [r["event"] for r in self.p.journal()])
        self.assertTrue(os.path.exists(os.path.join(self.p.data, "pause_until")))
        self.clock.t = T0 + timedelta(minutes=1)
        n = len(self.fake.requests)
        self.run_cli()
        self.assertEqual(len(self.fake.requests), n)
        os.remove(os.path.join(self.p.data, "pause_until"))
        self.run_cli()
        self.assertEqual(len(self.fake.posts()), 2)

    def test_long_text_refuses_live_run_without_network(self):
        self.p.write_text("texts/analiz.txt", "я" * 618)
        self.fake.add(conv("c1", [msg("m1", ago(10), "аналіз")]))
        self.assertEqual(self.run_cli(), 1)
        self.assertIn("1236 байт", self.out)
        self.assertEqual(self.fake.requests, [])
        self.assertEqual([r["event"] for r in self.p.journal()], ["enabled"])

    def test_empty_ig_user_id_refuses_run(self):
        self.p.set_cfg(ig_user_id="")
        self.assertEqual(self.run_cli(), 1)
        self.assertIn("заполните ig_user_id", self.out)
        self.assertEqual(self.fake.requests, [])

    def test_ok_without_message_id_is_unknown_not_sent(self):
        self.fake.behaviour = ["ok_nomid"]
        self.fake.add(conv("c1", [msg("m1", ago(10), "аналіз")]))
        self.run_cli()
        self.clock.t = T0 + timedelta(minutes=1)
        self.run_cli()
        self.assertEqual(len(self.fake.posts()), 1)
        events = [r["event"] for r in self.p.journal()]
        self.assertIn("unknown", events)
        self.assertNotIn("sent", events)

    def test_malformed_conversation_counts_as_waiting(self):
        self.fake.add({"id": "c9", "messages": {"data": [{"id": "x", "message": "аналіз"}]}})
        self.run_cli()
        self.assertIn("ждёт человека: 1", self.status_text())
        self.assertEqual(self.fake.posts(), [])


class GuideTest(EngineBase):
    def setUp(self):
        super().setUp()
        self.p.write_rules(guide=True)

    def guide_lines(self):
        path = os.path.join(self.p.data, "guide_wants.jsonl")
        if not os.path.exists(path):
            return []
        with open(path, encoding="utf-8") as f:
            return [json.loads(x) for x in f.read().splitlines() if x]

    def test_guide_wants_added_once(self):
        self.fake.add(conv("c1", [msg("m1", ago(10), "гайд", who="111")]))
        self.run_cli()
        self.run_cli()
        self.assertEqual([x["igsid"] for x in self.guide_lines()], ["111"])

    def test_guide_not_added_when_trigger_older_than_forget(self):
        ph = jn.hash_id(self.salt(), "111")
        self.p.append_raw({"event": "forget", "person": ph, "ts": fmt(ago(5))})
        self.fake.add(conv("c1", [msg("m1", ago(10), "гайд", who="111")]))
        self.run_cli()
        self.assertEqual(self.guide_lines(), [])

    def test_delete_person_removes_and_forgets_without_network(self):
        path = os.path.join(self.p.data, "guide_wants.jsonl")
        with open(path, "w", encoding="utf-8") as f:
            f.write('{"igsid": "111", "ts": "x"}\n{"igsid": "222", "ts": "x"}\n')
        os.chmod(path, 0o600)
        out = io.StringIO()
        with redirect_stdout(out):
            code = cli.main(["--config", self.p.cfg, "delete-person", "111"], now=self.clock)
        self.assertEqual(code, 0)
        self.assertEqual([x["igsid"] for x in self.guide_lines()], ["222"])
        self.assertEqual(self.p.journal()[-1]["event"], "forget")
        self.assertEqual(self.fake.requests, [])


if __name__ == "__main__":
    unittest.main()
