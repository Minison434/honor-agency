"""Сценарии run --once против поддельного Graph на 127.0.0.1."""

import json
import os
import shutil
import tempfile
import unittest
from datetime import timedelta

from fakemeta import (FakeMeta, Clock, Deps, START_UTC, KINDS, SYS_TOKEN, PAGE_TOKEN,
                      make_workspace, make_plan_post, approve_plan, write_private, PAGE_ID)
from posting.cli import main


class CrashError(Exception):
    pass


class PubCase(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="posting-pub-")
        self.addCleanup(shutil.rmtree, self.root, True)
        self.clock = Clock(START_UTC)           # 10:00 по Киеву
        self.meta = FakeMeta(self.clock).start()
        self.addCleanup(self.meta.stop)

    def workspace(self, posts=None, **kw):
        self.cfg_path = make_workspace(self.root, posts=posts, **kw)
        return self.cfg_path

    def run_cli(self, hook=None, **extra):
        deps = Deps(self.meta, self.clock, after_append=hook, **extra)
        code = main(["--config", self.cfg_path, "run", "--once"], deps=deps.d)
        return code, deps.text()

    def journal(self):
        p = os.path.join(self.root, "data", "journal.jsonl")
        if not os.path.exists(p):
            return []
        with open(p, encoding="utf-8") as f:
            return [json.loads(x) for x in f if x.strip()]

    def all_text(self):
        """Весь текст, который мог утечь: журнал, status.md, pause, кэш."""
        out = []
        for dp, _, files in os.walk(self.root):
            for fn in files:
                if fn.endswith(".jpg") or fn == "token":
                    continue
                with open(os.path.join(dp, fn), "rb") as f:
                    out.append(f.read().decode("utf-8", "replace"))
        return "\n".join(out)

    def assert_once(self):
        self.assertLessEqual(self.meta.pub["facebook"], 1)
        self.assertLessEqual(self.meta.pub["instagram"], 1)


class HappyPath(PubCase):
    def test_both_platforms_published_once(self):
        self.workspace()
        code, text = self.run_cli()
        self.assertEqual(code, 0, text)
        self.assertEqual(self.meta.pub, {"facebook": 1, "instagram": 1})
        events = [(r["platform"], r["event"]) for r in self.journal()]
        self.assertIn(("facebook", "done"), events)
        self.assertIn(("instagram", "done"), events)
        with open(os.path.join(self.root, "status.md"), encoding="utf-8") as f:
            status = f.read()
        self.assertIn("опубликовано", status)
        self.assertNotIn("Текст поста", status)

    def test_sent_bytes_are_checked_plan_bytes(self):
        self.workspace()
        self.run_cli()
        with open(os.path.join(self.root, "plan", "post-1.jpg"), "rb") as f:
            self.assertEqual(self.meta.received[0], f.read())

    def test_no_token_leaks_and_only_get_post(self):
        self.workspace()
        self.run_cli()
        self.assertTrue(self.meta.methods_seen() <= {"GET", "POST"})
        for _, path in self.meta.calls:
            self.assertNotIn(SYS_TOKEN, path)
            self.assertNotIn(PAGE_TOKEN, path)
        text = self.all_text()
        self.assertNotIn(SYS_TOKEN, text)
        self.assertNotIn(PAGE_TOKEN, text)


class NoNetworkCases(PubCase):
    def assert_no_calls(self):
        self.assertEqual(self.meta.calls, [])

    def test_live_false_zero_requests(self):
        self.workspace(live=False)
        code, text = self.run_cli()
        self.assertEqual(code, 0)
        self.assert_no_calls()
        self.assertIn("было бы опубликовано: post-1 facebook", text)
        self.assertIn("было бы опубликовано: post-1 instagram", text)
        self.assertFalse(os.path.exists(os.path.join(self.root, "data", "journal.jsonl")))

    def test_stop_zero_requests(self):
        self.workspace()
        open(os.path.join(self.root, "STOP"), "w").close()
        code, _ = self.run_cli()
        self.assertEqual(code, 0)
        self.assert_no_calls()

    def test_stop_in_data_dir_zero_requests(self):
        self.workspace()
        os.makedirs(os.path.join(self.root, "data"), exist_ok=True)
        open(os.path.join(self.root, "data", "STOP"), "w").close()
        self.run_cli()
        self.assert_no_calls()

    def test_pause_zero_requests(self):
        self.workspace()
        os.makedirs(os.path.join(self.root, "data"), exist_ok=True)
        until = (START_UTC + timedelta(hours=1)).isoformat()
        write_private(os.path.join(self.root, "data", "pause_until"), until)
        code, _ = self.run_cli()
        self.assertEqual(code, 0)
        self.assert_no_calls()

    def test_no_approval_zero_requests(self):
        self.workspace(approve=False)
        code, _ = self.run_cli()
        self.assertEqual(code, 1)
        self.assert_no_calls()

    def test_changed_plan_after_approval_zero_requests(self):
        self.workspace()
        p = os.path.join(self.root, "plan", "plan.json")
        with open(p, encoding="utf-8") as f:
            obj = json.load(f)
        obj["posts"][0]["time"] = "2026-12-23 11:00"
        write_private(p, json.dumps(obj))
        code, _ = self.run_cli()
        self.assertEqual(code, 1)
        self.assert_no_calls()

    def test_foreign_page_id_zero_requests(self):
        self.workspace(plan_page_id="999000000999999")
        code, _ = self.run_cli()
        self.assertEqual(code, 1)
        self.assert_no_calls()

    def test_token_bad_perms_zero_requests(self):
        self.workspace(token_mode=0o644)
        code, _ = self.run_cli()
        self.assertEqual(code, 1)
        self.assert_no_calls()


class Timing(PubCase):
    def test_late_more_than_6h_skipped(self):
        self.workspace()
        self.clock.now = START_UTC + timedelta(hours=7)
        code, text = self.run_cli()
        self.assertEqual(code, 2, text)
        self.assertEqual(self.meta.pub, {"facebook": 0, "instagram": 0})
        self.assertFalse([c for c in self.meta.calls if c[0] == "POST"])
        skipped = [r for r in self.journal() if r["event"] == "skipped"]
        self.assertEqual(len(skipped), 2)

    def test_container_late_skipped_without_requests(self):
        p1 = make_plan_post(self.root, pid="post-1", time="2026-12-23 10:00",
                            platforms=("instagram",))
        self.workspace(posts=[p1])
        self.meta.next_seq = ["IN_PROGRESS"] * 5
        code, _ = self.run_cli()
        self.assertEqual(code, 0)
        self.assertEqual(self.meta.pub["instagram"], 0)
        cid = [r["container"] for r in self.journal() if r["event"] == "container"][0]
        n = len(self.meta.calls)
        self.clock.now = START_UTC + timedelta(hours=7)
        self.meta.next_seq = ["FINISHED"]
        code, text = self.run_cli()
        self.assertEqual(code, 2, text)
        self.assertEqual(self.meta.pub["instagram"], 0)
        later = self.meta.calls[n:]
        self.assertFalse([c for c in later if c[0] == "POST"])
        self.assertFalse([c for c in later if cid in c[1].split("?")[0].split("/")])
        skipped = [r for r in self.journal() if r["event"] == "skipped"]
        self.assertEqual([(r["post"], r["platform"]) for r in skipped],
                         [("post-1", "instagram")])

    def test_three_hours_between_posts(self):
        p1 = make_plan_post(self.root, pid="post-1", time="2026-12-23 10:00")
        p2 = make_plan_post(self.root, pid="post-2", time="2026-12-23 10:30",
                            caption="Второй пост", tag="two")
        self.workspace(posts=[p1, p2])
        self.run_cli()
        self.assertEqual(self.meta.pub, {"facebook": 1, "instagram": 1})
        self.clock.now = START_UTC + timedelta(hours=1)     # 11:00 Киев
        code, text = self.run_cli()
        self.assertIn("ждём 3 часа", text)
        self.assertEqual(self.meta.pub, {"facebook": 1, "instagram": 1})
        self.clock.now = START_UTC + timedelta(hours=3)     # 13:00 Киев
        code, text = self.run_cli()
        self.assertEqual(self.meta.pub, {"facebook": 2, "instagram": 2}, text)

    def test_one_post_per_run(self):
        p1 = make_plan_post(self.root, pid="post-1", time="2026-12-23 10:00")
        p2 = make_plan_post(self.root, pid="post-2", time="2026-12-23 10:00",
                            caption="Второй пост", tag="two")
        self.workspace(posts=[p1, p2])
        self.run_cli()
        self.assertEqual(self.meta.pub, {"facebook": 1, "instagram": 1})


class Dedup(PubCase):
    def test_same_image_and_caption_is_blocked(self):
        p1 = make_plan_post(self.root, pid="post-1", time="2026-12-23 10:00")
        p2 = dict(p1, id="post-2", time="2026-12-23 13:00")
        self.workspace(posts=[p1, p2])
        self.run_cli()
        self.clock.now = START_UTC + timedelta(hours=3)
        code, text = self.run_cli()
        self.assertEqual(code, 2, text)
        self.assertEqual(self.meta.pub, {"facebook": 1, "instagram": 1})
        blocked = [r for r in self.journal() if r["event"] == "blocked" and r["post"] == "post-2"]
        self.assertEqual(len(blocked), 2)
        self.assertTrue(all(r["reason"] == "дубль" for r in blocked))

    def test_pre_search_found_blocks(self):
        self.workspace()
        self.meta.feed.append({"id": PAGE_ID + "_1", "message": "Текст поста #тест @кто",
                               "created_time": "2026-12-20T10:00:00+0000"})
        self.meta.media.append({"id": "7000001", "caption": "Текст поста #тест @кто",
                                "timestamp": "2026-12-20T10:00:00+0000"})
        code, text = self.run_cli()
        self.assertEqual(code, 2, text)
        self.assertEqual(self.meta.pub, {"facebook": 0, "instagram": 0})
        reasons = [r.get("reason") for r in self.journal() if r["event"] == "blocked"]
        self.assertEqual(reasons, ["уже есть на странице", "уже есть на странице"])

    def test_pre_search_old_post_not_blocking(self):
        self.workspace()
        self.meta.feed.append({"id": PAGE_ID + "_1", "message": "Текст поста #тест @кто",
                               "created_time": "2026-10-01T10:00:00+0000"})
        self.run_cli()
        self.assertEqual(self.meta.pub, {"facebook": 1, "instagram": 1})


class Failures(PubCase):
    def test_three_definitive_failures_blocked(self):
        p1 = make_plan_post(self.root, pid="post-1", time="2026-12-23 10:00",
                            platforms=("facebook",))
        self.workspace(posts=[p1])
        for _ in range(3):
            self.meta.arm("fb_photos", "http400")
        for i in range(3):
            self.clock.now = START_UTC + timedelta(minutes=10 * i)
            code, _ = self.run_cli()
            self.assertEqual(code, 0)
        self.clock.now = START_UTC + timedelta(minutes=30)
        code, text = self.run_cli()
        self.assertEqual(code, 2, text)
        self.assertEqual(self.meta.pub["facebook"], 0)
        last = [r for r in self.journal() if r["platform"] == "facebook"][-1]
        self.assertEqual((last["event"], last["reason"]), ("blocked", "3 ошибки подряд"))

    def test_streak_counts_per_post_only(self):
        pa = make_plan_post(self.root, pid="post-a", time="2026-12-23 10:00",
                            platforms=("facebook",))
        pb = make_plan_post(self.root, pid="post-b", time="2026-12-23 13:30",
                            platforms=("facebook",), caption="Второй пост", tag="two")
        self.workspace(posts=[pa, pb])
        for _ in range(3):
            self.meta.arm("fb_photos", "http400")
        for i in range(3):
            self.clock.now = START_UTC + timedelta(minutes=10 * i)
            self.run_cli()
        self.clock.now = START_UTC + timedelta(minutes=30)
        code, text = self.run_cli()
        self.assertEqual(code, 2, text)
        a_blocked = [r for r in self.journal() if r["post"] == "post-a" and r["event"] == "blocked"]
        self.assertEqual([r["reason"] for r in a_blocked], ["3 ошибки подряд"])
        self.clock.now = START_UTC + timedelta(hours=3, minutes=30)     # 13:30 Киев
        code, text = self.run_cli()
        self.assertEqual(self.meta.pub["facebook"], 1, text)
        b_events = [r["event"] for r in self.journal() if r["post"] == "post-b"]
        self.assertIn("done", b_events)
        self.assertNotIn("blocked", b_events)

    def test_rate_pause_then_resume(self):
        p1 = make_plan_post(self.root, pid="post-1", time="2026-12-23 10:00",
                            platforms=("facebook",))
        self.workspace(posts=[p1])
        self.meta.arm("fb_photos", "rate")
        code, _ = self.run_cli()
        self.assertEqual(code, 0)
        self.assertTrue(os.path.exists(os.path.join(self.root, "data", "pause_until")))
        n = len(self.meta.calls)
        code, text = self.run_cli()
        self.assertEqual(len(self.meta.calls), n)
        self.assertIn("пауза", text)
        self.clock.now = START_UTC + timedelta(minutes=31)
        self.run_cli()
        self.assertEqual(self.meta.pub["facebook"], 1)

    def test_token_rejected_exit_1(self):
        self.workspace()
        self.meta.arm("token", "token")
        code, _ = self.run_cli()
        self.assertEqual(code, 1)
        self.assertEqual(self.meta.writes(), 0)

    def test_in_progress_then_finished(self):
        p1 = make_plan_post(self.root, pid="post-1", time="2026-12-23 10:00",
                            platforms=("instagram",))
        self.workspace(posts=[p1])
        self.meta.next_seq = ["IN_PROGRESS"] * 5
        code, text = self.run_cli()
        self.assertEqual(code, 0)
        self.assertEqual(self.meta.pub["instagram"], 0)
        code, text = self.run_cli()
        self.assertEqual(self.meta.pub["instagram"], 1, text)

    def test_expired_container_new_attempt(self):
        p1 = make_plan_post(self.root, pid="post-1", time="2026-12-23 10:00",
                            platforms=("instagram",))
        self.workspace(posts=[p1])
        self.meta.next_seq = ["EXPIRED"]
        self.run_cli()
        self.assertEqual(self.meta.pub["instagram"], 0)
        self.meta.next_seq = []
        self.run_cli()
        self.assertEqual(self.meta.pub["instagram"], 1)

    def test_stop_before_post_writes_failed_stop(self):
        p1 = make_plan_post(self.root, pid="post-1", time="2026-12-23 10:00",
                            platforms=("facebook",))
        self.workspace(posts=[p1])

        def hook(rec):
            if rec["event"] == "intent":
                open(os.path.join(self.root, "STOP"), "w").close()

        code, _ = self.run_cli(hook=hook)
        self.assertEqual(code, 0)
        self.assertEqual(self.meta.writes(), 0)
        self.assertEqual(self.journal()[-1]["reason"], "stop")
        os.remove(os.path.join(self.root, "STOP"))
        self.run_cli()
        self.assertEqual(self.meta.pub["facebook"], 1)


class ReusedId(PubCase):
    def test_reused_id_not_published_and_warned(self):
        self.workspace()
        self.run_cli()
        self.assertEqual(self.meta.pub, {"facebook": 1, "instagram": 1})
        self.clock.now = START_UTC + timedelta(hours=3)
        changed = make_plan_post(self.root, pid="post-1", caption="Другой текст", tag="other")
        self.workspace(posts=[changed])
        n = len(self.meta.calls)
        code, text = self.run_cli()
        self.assertEqual(code, 0, text)
        self.assertEqual(self.meta.pub, {"facebook": 1, "instagram": 1})
        self.assertFalse([c for c in self.meta.calls[n:] if c[0] == "POST"])
        warn_fb = ("ВНИМАНИЕ: id post-1 уже использован в журнале (facebook), "
                   "этот пост не будет опубликован, дайте новый id")
        warn_ig = warn_fb.replace("(facebook)", "(instagram)")
        self.assertIn(warn_fb, text)
        self.assertIn(warn_ig, text)
        with open(os.path.join(self.root, "status.md"), encoding="utf-8") as f:
            status = f.read()
        self.assertIn("- " + warn_fb, status)
        self.assertIn("- " + warn_ig, status)


class BaseUrl(PubCase):
    def test_base_url_fetch_matches(self):
        p1 = make_plan_post(self.root, pid="post-1", time="2026-12-23 10:00",
                            platforms=("instagram",))
        self.workspace(posts=[p1], ig_source="base_url", base_url="https://files.invalid/posts")
        with open(os.path.join(self.root, "plan", "post-1.jpg"), "rb") as f:
            img = f.read()
        urls = []

        def fetch(url):
            urls.append(url)
            return img

        code, text = self.run_cli(fetch=fetch)
        self.assertEqual(code, 0, text)
        self.assertEqual(urls, ["https://files.invalid/posts/post-1.jpg"])
        self.assertEqual(self.meta.pub["instagram"], 1)
        self.assertEqual(list(self.meta.containers.values())[0]["image_url"],
                         "https://files.invalid/posts/post-1.jpg")

    def test_base_url_swapped_file_no_container(self):
        p1 = make_plan_post(self.root, pid="post-1", time="2026-12-23 10:00",
                            platforms=("instagram",))
        self.workspace(posts=[p1], ig_source="base_url", base_url="https://files.invalid/posts")
        code, _ = self.run_cli(fetch=lambda url: b"other bytes")
        self.assertEqual(self.meta.containers, {})
        self.assertEqual(self.meta.pub["instagram"], 0)
        self.assertEqual(self.journal()[-1]["reason"], "image")


class Crashes(PubCase):
    def test_crash_after_every_journal_write(self):
        k = 1
        while True:
            sub = tempfile.mkdtemp(prefix="posting-crash-")
            self.addCleanup(shutil.rmtree, sub, True)
            self.root = sub
            self.meta.calls.clear()
            self.meta.feed.clear()
            self.meta.media.clear()
            self.meta.containers.clear()
            self.meta.photos.clear()
            self.meta.pub = {"facebook": 0, "instagram": 0}
            self.clock.now = START_UTC
            self.workspace()
            n = {"i": 0}

            def hook(rec, k=k, n=n):
                n["i"] += 1
                if n["i"] == k:
                    raise CrashError()

            crashed = False
            try:
                self.run_cli(hook=hook)
            except CrashError:
                crashed = True
            for step in range(6):
                self.clock.now = START_UTC + timedelta(minutes=10 * (step + 1))
                self.run_cli()
            with self.subTest(crash_at=k):
                self.assert_once()
            if not crashed:
                break
            k += 1
        self.assertGreater(k, 4)


class FaultPoints(PubCase):
    def test_every_request_both_drop_modes(self):
        for kind in KINDS:
            for mode in ("drop_before", "drop_after"):
                with self.subTest(kind=kind, mode=mode):
                    sub = tempfile.mkdtemp(prefix="posting-drop-")
                    self.addCleanup(shutil.rmtree, sub, True)
                    self.root = sub
                    self.meta.calls.clear()
                    self.meta.feed.clear()
                    self.meta.media.clear()
                    self.meta.containers.clear()
                    self.meta.photos.clear()
                    self.meta.pub = {"facebook": 0, "instagram": 0}
                    self.meta.faults.clear()
                    self.clock.now = START_UTC
                    self.workspace()
                    self.meta.arm(kind, mode)
                    for step in range(6):
                        self.clock.now = START_UTC + timedelta(minutes=10 * step)
                        self.run_cli()
                    self.assertEqual(self.meta.faults.get(kind, []), [], "сбой не сработал")
                    self.assert_once()


class StatusFile(PubCase):
    def test_status_has_problem_list(self):
        self.workspace()
        self.meta.feed.append({"id": PAGE_ID + "_1", "message": "Текст поста #тест @кто",
                               "created_time": "2026-12-20T10:00:00+0000"})
        self.run_cli()
        with open(os.path.join(self.root, "status.md"), encoding="utf-8") as f:
            text = f.read()
        self.assertIn("## Нужен человек", text)
        self.assertIn("уже есть на странице", text)


if __name__ == "__main__":
    unittest.main()
