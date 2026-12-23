import os
import shutil
import stat
import tempfile
import unittest

from fakemeta import PAGE, PAGE_TOKEN, USER_TOKEN, FakeMeta, conv, msg, T0
from otvet.config import Refusal
from otvet.graph import Graph, GraphError, read_token


class GraphTest(unittest.TestCase):
    def setUp(self):
        self.fake = FakeMeta().start()
        self.g = Graph(USER_TOKEN, "v27.0", PAGE, base=self.fake.base, timeout=5)
        self.g.use_page_token(PAGE_TOKEN)
        self.dir = tempfile.mkdtemp(prefix="gr-", dir=os.environ.get("TMPDIR"))

    def tearDown(self):
        self.fake.stop()
        shutil.rmtree(self.dir, ignore_errors=True)

    def kind_of(self, behaviour):
        self.fake.behaviour = [behaviour]
        with self.assertRaises(GraphError) as cm:
            self.g.send_message("111", "текст")
        return cm.exception

    def test_rate_codes(self):
        self.assertEqual(self.kind_of("429").kind, "rate")
        self.assertEqual(self.kind_of("613").kind, "rate")
        self.assertEqual(self.kind_of("rate_hdr").retry_minutes, 30)

    def test_window_subcode_is_definitive_not_denied(self):
        e = self.kind_of("10w")
        self.assertEqual(e.kind, "definitive")
        self.assertEqual(e.subcode, 2534022)

    def test_denied_codes(self):
        self.assertEqual(self.kind_of("10").kind, "denied")
        self.assertEqual(self.kind_of("200e").kind, "denied")
        self.assertEqual(self.kind_of("3").kind, "denied")

    def test_token_code(self):
        self.assertEqual(self.kind_of("190").kind, "token")

    def test_other_4xx_definitive(self):
        self.assertEqual(self.kind_of("400x").kind, "definitive")

    def test_ambiguous_cases(self):
        for beh in ("code1", "e500", "nonjson", "drop_before", "drop_after"):
            with self.subTest(beh=beh):
                self.assertEqual(self.kind_of(beh).kind, "ambiguous")

    def test_redirect_not_followed(self):
        self.assertEqual(self.kind_of("302").kind, "ambiguous")
        self.assertEqual(len(self.fake.posts()), 1)
        self.assertFalse(any("elsewhere" in r["path"] for r in self.fake.requests))

    def test_post_never_retried(self):
        self.fake.behaviour = ["drop_after"]
        with self.assertRaises(GraphError):
            self.g.send_message("111", "текст")
        self.assertEqual(len(self.fake.posts()), 1)

    def test_token_only_in_authorization_header(self):
        self.g.send_message("111", "текст")
        req = self.fake.requests[-1]
        self.assertEqual(req["auth"], "Bearer " + PAGE_TOKEN)
        self.assertNotIn(PAGE_TOKEN, req["raw_url"])
        self.assertNotIn(PAGE_TOKEN, str(req["body"]))
        self.g.get(PAGE, {"fields": "access_token"})
        self.assertNotIn(PAGE_TOKEN, self.fake.requests[-1]["raw_url"])
        self.assertNotIn(PAGE_TOKEN, self.fake.requests[-1]["raw_url"].lower())

    def test_send_body_shape(self):
        self.g.send_message("111", "текст")
        self.assertEqual(self.fake.requests[-1]["body"],
                         {"recipient": {"id": "111"}, "message": {"text": "текст"}})

    def test_disallowed_paths_refused_before_network(self):
        before = len(self.fake.requests)
        for path in ("me/conversations", PAGE + "/messages/extra", "../x", "1/2", PAGE + "/feed"):
            with self.subTest(path=path), self.assertRaises(ValueError):
                self.g.get(path)
        with self.assertRaises(ValueError):
            self.g.post(PAGE + "/feed", {})
        with self.assertRaises(ValueError):
            self.g.get_conversation("bad id!")
        self.assertEqual(len(self.fake.requests), before)

    def test_pagination_max_five_pages_and_cursor_only(self):
        for i in range(7):
            self.fake.add(conv("c%d" % i, [msg("m%d" % i, T0, "x")]))
        self.fake.page_size = 1
        convs = self.g.list_conversations()
        self.assertEqual(len(convs), 5)
        lists = [r for r in self.fake.requests if r["path"] == PAGE + "/conversations"]
        self.assertEqual(len(lists), 5)
        self.assertEqual([r["query"].get("after") for r in lists], [None, "1", "2", "3", "4"])
        self.assertEqual(lists[0]["query"]["platform"], "instagram")
        self.assertFalse(any("never-requested" in r["raw_url"] for r in self.fake.requests))

    def test_read_token_perms(self):
        path = os.path.join(self.dir, "token")
        with open(path, "w") as f:
            f.write("TOK\n")
        os.chmod(path, 0o644)
        with self.assertRaises(Refusal):
            read_token(path)
        os.chmod(path, 0o600)
        self.assertEqual(read_token(path), "TOK")


if __name__ == "__main__":
    unittest.main()
