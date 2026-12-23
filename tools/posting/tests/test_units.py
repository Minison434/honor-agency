"""Модули без сети: jpeg, config, plan, journal, graph (ошибки и классы)."""

import json
import os
import shutil
import tempfile
import threading
import unittest
import urllib.error
from datetime import datetime, timezone

from fakemeta import (FakeMeta, Clock, make_jpeg, write_private, make_workspace, START_UTC,
                      SYS_TOKEN, PAGE_ID, IG_ID)
from posting.config import Refusal, load_config
from posting.graph import Graph, GraphError, read_token, clean, pause_minutes
from posting.jpeg import JpegError, parse_jpeg
from posting.journal import Journal, lock
from posting.plan import load_plan, approval_state, _check_instagram


def jpeg_with_marker(marker, comps=3):
    data = bytearray(make_jpeg(1080, 1350, comps=comps))
    # заменить SOF0 (C0) на нужный маркер
    i = data.index(b"\xff\xc0")
    data[i + 1] = marker
    return bytes(data)


class TmpCase(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="posting-t-")
        self.addCleanup(shutil.rmtree, self.root, True)


class JpegTests(unittest.TestCase):
    def test_valid(self):
        self.assertEqual(parse_jpeg(make_jpeg(1080, 1350)), (1080, 1350))

    def test_no_eoi(self):
        with self.assertRaises(JpegError):
            parse_jpeg(make_jpeg(100, 100)[:-2])

    def test_sof2_ok(self):
        self.assertEqual(parse_jpeg(jpeg_with_marker(0xC2)), (1080, 1350))

    def test_sof3_refused(self):
        with self.assertRaises(JpegError):
            parse_jpeg(jpeg_with_marker(0xC3))

    def test_cmyk_refused(self):
        with self.assertRaises(JpegError):
            parse_jpeg(make_jpeg(100, 100, comps=4))

    def test_mpo_refused(self):
        mpo = b"\xff\xe2" + (len(b"MPF\x00") + 2).to_bytes(2, "big") + b"MPF\x00"
        with self.assertRaises(JpegError):
            parse_jpeg(b"\xff\xd8" + mpo + make_jpeg(100, 100)[2:])

    def test_not_jpeg(self):
        with self.assertRaises(JpegError):
            parse_jpeg(b"PNG....")


class ConfigTests(TmpCase):
    def write(self, **over):
        cfg = {"live": False, "api_version": "v27.0", "token_file": "token", "plan_dir": "plan",
               "data_dir": "data", "page_id": "", "ig_user_id": "", "ig_image_source": "page_photo",
               "base_url": ""}
        cfg.update(over)
        p = os.path.join(self.root, "config.json")
        with open(p, "w", encoding="utf-8") as f:
            f.write(json.dumps(cfg))
        return p

    def test_valid_relative_paths(self):
        cfg = load_config(self.write(page_id="123"))
        self.assertEqual(cfg.plan_dir, os.path.join(self.root, "plan"))
        self.assertFalse(cfg.live)

    def test_unknown_key(self):
        with self.assertRaises(Refusal):
            load_config(self.write(extra=1))

    def test_duplicate_key(self):
        p = os.path.join(self.root, "config.json")
        with open(p, "w", encoding="utf-8") as f:
            f.write('{"live": false, "live": true, "api_version": "v27.0", "token_file": "t", '
                    '"plan_dir": "p", "data_dir": "d", "page_id": "", "ig_user_id": "", '
                    '"ig_image_source": "page_photo", "base_url": ""}')
        with self.assertRaises(Refusal):
            load_config(p)

    def test_live_not_bool(self):
        with self.assertRaises(Refusal):
            load_config(self.write(live="yes"))

    def test_id_not_digits(self):
        with self.assertRaises(Refusal):
            load_config(self.write(page_id="12a"))

    def test_base_url_must_be_https(self):
        with self.assertRaises(Refusal):
            load_config(self.write(base_url="http://x.invalid/p"))

    def test_base_url_required_for_base_source(self):
        with self.assertRaises(Refusal):
            load_config(self.write(ig_image_source="base_url"))


class PlanTests(TmpCase):
    def setUp(self):
        super().setUp()
        self.cfg_path = make_workspace(self.root, live=False)
        self.cfg = load_config(self.cfg_path)

    def plan_path(self):
        return os.path.join(self.root, "plan", "plan.json")

    def edit_plan(self, fn):
        with open(self.plan_path(), encoding="utf-8") as f:
            obj = json.load(f)
        fn(obj)
        write_private(self.plan_path(), json.dumps(obj, ensure_ascii=False))

    def test_valid(self):
        plan = load_plan(self.cfg)
        self.assertEqual(len(plan.posts), 1)
        self.assertEqual((plan.posts[0].width, plan.posts[0].height), (1080, 1350))

    def test_page_id_mismatch(self):
        self.edit_plan(lambda o: o.update(facebook_page_id="999"))
        with self.assertRaises(Refusal):
            load_plan(self.cfg)

    def test_changed_image_byte(self):
        img = os.path.join(self.root, "plan", "post-1.jpg")
        with open(img, "rb") as f:
            data = bytearray(f.read())
        data[-5] ^= 0x01
        with open(img, "wb") as f:
            f.write(bytes(data))
        with self.assertRaises(Refusal):
            load_plan(self.cfg)

    def test_changed_caption(self):
        self.edit_plan(lambda o: o["posts"][0].update(caption="другой текст"))
        with self.assertRaises(Refusal):
            load_plan(self.cfg)

    def test_symlink_file_refused(self):
        real = os.path.join(self.root, "plan", "post-1.jpg")
        link_dir = os.path.join(self.root, "elsewhere")
        os.makedirs(link_dir)
        target = os.path.join(link_dir, "x.jpg")
        shutil.copy(real, target)
        os.remove(real)
        os.symlink(target, real)
        with self.assertRaises(Refusal):
            load_plan(self.cfg)

    def test_path_in_file_name_refused(self):
        self.edit_plan(lambda o: o["posts"][0].update(file="../post-1.jpg"))
        with self.assertRaises(Refusal):
            load_plan(self.cfg)

    def test_instagram_hashtags_limit(self):
        with self.assertRaises(Refusal):
            _check_instagram("#a " * 31, 1080, 1350, "p")

    def test_instagram_width_and_ratio(self):
        with self.assertRaises(Refusal):
            _check_instagram("x", 300, 300, "p")
        _check_instagram("x", 1080, 1000, "p")      # 1.08 — в пределах
        with self.assertRaises(Refusal):
            _check_instagram("x", 1080, 1500, "p")  # 0.72 < 0.8
        with self.assertRaises(Refusal):
            _check_instagram("x", 1440, 500, "p")   # 2.88 > 1.91

    def test_approval_states(self):
        plan = load_plan(self.cfg)
        self.assertEqual(approval_state(self.cfg, plan)[0], "ok")
        self.edit_plan(lambda o: o.update(instagram_id="100000000000002"))
        plan2 = load_plan(self.cfg)
        self.assertEqual(approval_state(self.cfg, plan2)[0], "mismatch")
        os.remove(os.path.join(self.root, "plan", "approve.json"))
        self.assertEqual(approval_state(self.cfg, plan2)[0], "none")


class JournalTests(TmpCase):
    def clock(self):
        return datetime(2026, 12, 23, 8, 0, tzinfo=timezone.utc)

    def test_append_and_read(self):
        j = Journal(self.root, now=self.clock)
        j.append({"post": "p", "platform": "facebook", "event": "intent"})
        recs = j.records()
        self.assertEqual(len(recs), 1)
        self.assertIn("ts", recs[0])

    def test_broken_last_line_refused(self):
        j = Journal(self.root, now=self.clock)
        j.append({"post": "p", "platform": "facebook", "event": "intent"})
        with open(j.path, "ab") as f:
            f.write(b'{"event": "done"')
        with self.assertRaises(Refusal):
            j.records()

    def test_broken_middle_line_refused(self):
        j = Journal(self.root, now=self.clock)
        with open(j.path, "wb") as f:
            f.write(b"garbage\n" + b'{"event": "done"}\n')
        with self.assertRaises(Refusal):
            j.records()

    def test_lock_busy_quiet(self):
        with lock(self.root) as got1:
            self.assertTrue(got1)
            with lock(self.root) as got2:
                self.assertFalse(got2)


class GraphTests(TmpCase):
    def test_token_perms(self):
        p = os.path.join(self.root, "t")
        write_private(p, "abc\n")
        os.chmod(p, 0o644)
        with self.assertRaises(Refusal):
            read_token(p)
        os.chmod(p, 0o600)
        self.assertEqual(read_token(p), "abc")

    def test_clean_masks_tokens_and_urls(self):
        s = clean("bad SECRET at https://graph.facebook.com/x?a=1", ["SECRET"])
        self.assertNotIn("SECRET", s)
        self.assertNotIn("https://", s)

    def test_pause_minutes(self):
        self.assertEqual(pause_minutes(GraphError("rate", subcode=2207042)), 360)
        self.assertEqual(pause_minutes(GraphError("rate", retry_minutes=None)), 60)
        self.assertEqual(pause_minutes(GraphError("rate", retry_minutes=15)), 15)

    def test_path_rules(self):
        g = Graph("t", "v27.0", PAGE_ID, IG_ID, base="http://127.0.0.1:1")
        with self.assertRaises(ValueError):
            g.get("https://evil.invalid/x")
        with self.assertRaises(ValueError):
            g.post(PAGE_ID + "/feed")
        with self.assertRaises(ValueError):
            g.get(PAGE_ID + "/photos")

    def test_post_only_own_paths(self):
        g = Graph("t", "v27.0", PAGE_ID, IG_ID, base="http://127.0.0.1:1")
        for path in (PAGE_ID + "/photos", IG_ID + "/media", IG_ID + "/media_publish"):
            g._post_allowed(path) or self.fail(path)
        foreign = "999000000999999"
        for path in (foreign + "/photos", foreign + "/media", foreign + "/media_publish",
                     PAGE_ID + "/media", IG_ID + "/photos", PAGE_ID + "/media_publish",
                     IG_ID + "/feed", PAGE_ID + "/photos/extra"):
            with self.assertRaises(ValueError):
                g.post(path, {"x": "1"})

    def test_get_only_own_paths(self):
        g = Graph("t", "v27.0", PAGE_ID, IG_ID, base="http://127.0.0.1:1")
        for path in (PAGE_ID, PAGE_ID + "/feed", IG_ID + "/media", "7000001", "8000001"):
            self.assertTrue(g._get_allowed(path), path)
        for path in ("999000000999999/feed", "999000000999999/media", "999000000999999/photos",
                     PAGE_ID + "/media", IG_ID + "/feed", PAGE_ID + "/photos",
                     IG_ID + "/media_publish", PAGE_ID + "/feed/x", "12_34", "x"):
            with self.assertRaises(ValueError):
                g.get(path)


class GraphClassifyServerTests(unittest.TestCase):
    """Классы ошибок через поддельный сервер (настоящий urllib)."""

    def setUp(self):
        self.clock = Clock(START_UTC)
        self.meta = FakeMeta(self.clock).start()
        self.addCleanup(self.meta.stop)

    def kind_of(self, mode):
        from fakemeta import PAGE_TOKEN
        self.meta.arm("feed", mode)
        g = Graph(PAGE_TOKEN, "v27.0", PAGE_ID, IG_ID, base=self.meta.base)
        with self.assertRaises(GraphError) as cm:
            g.get(PAGE_ID + "/feed", {"fields": "message"})
        return cm.exception

    def test_rate_429(self):
        e = self.kind_of("rate")
        self.assertEqual(e.kind, "rate")
        self.assertEqual(e.retry_minutes, 30)

    def test_rate_subcode_6h(self):
        e = self.kind_of("rate6h")
        self.assertEqual((e.kind, pause_minutes(e)), ("rate", 360))

    def test_token_190(self):
        self.assertEqual(self.kind_of("token").kind, "token")

    def test_definitive_400(self):
        self.assertEqual(self.kind_of("http400").kind,
                         "definitive")

    def test_5xx_ambiguous(self):
        self.assertEqual(self.kind_of("http500").kind,
                         "ambiguous")

    def test_drop_is_ambiguous(self):
        self.assertEqual(self.kind_of("drop_before").kind,
                         "ambiguous")

    def test_redirect_refused(self):
        import http.server

        class H(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.0"

            def log_message(self, *a):
                pass

            def do_GET(self):
                self.send_response(302)
                self.send_header("Location", "http://127.0.0.1:1/elsewhere")
                self.send_header("Content-Length", "0")
                self.end_headers()

            do_POST = do_GET

        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        self.addCleanup(lambda: (srv.shutdown(), srv.server_close()))
        g = Graph("t", "v27.0", PAGE_ID, IG_ID, base="http://127.0.0.1:{}".format(srv.server_address[1]))
        with self.assertRaises(GraphError) as cm:
            g.get(PAGE_ID + "/feed")
        self.assertEqual(cm.exception.kind, "ambiguous")

    def test_post_never_retried(self):
        from fakemeta import PAGE_TOKEN
        self.meta.arm("tmp_photo", "http500")
        g = Graph(PAGE_TOKEN, "v27.0", PAGE_ID, IG_ID, base=self.meta.base)
        with self.assertRaises(GraphError):
            g.post(PAGE_ID + "/photos", {"published": "false"},
                   file=("source", "p.jpg", make_jpeg(100, 100)))
        self.assertEqual(self.meta.writes(), 1)
        self.assertNotIn(SYS_TOKEN, json.dumps(self.meta.calls))


if __name__ == "__main__":
    unittest.main()
