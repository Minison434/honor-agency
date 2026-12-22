import io
import json
import os
import shutil
import tempfile
import traceback
import unittest
import urllib.error
from urllib.parse import parse_qs, urlparse

from metaexec.graph import RATE_CODES, RETRY_CODES, Graph, GraphError, read_token, scrub

TOKEN = "SECRET"
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class FakeResp:
    def __init__(self, body):
        self._body = body

    def read(self):
        return self._body


class FakeOpener:
    """Отдаёт по одному элементу очереди: dict/str/bytes -> ответ, исключение -> raise."""

    def __init__(self, items):
        self.items = list(items)
        self.calls = []

    def __call__(self, req, timeout):
        self.calls.append(req)
        item = self.items.pop(0)
        if isinstance(item, BaseException):
            raise item
        if isinstance(item, dict):
            item = json.dumps(item).encode()
        elif isinstance(item, str):
            item = item.encode()
        return FakeResp(item)


def http_error(code, body=None):
    fp = io.BytesIO(json.dumps(body).encode() if body is not None else b"")
    return urllib.error.HTTPError("https://graph.facebook.com/x", code, "err", {}, fp)


def api_error(code, message="msg", transient=False):
    return {"error": {"code": code, "message": message, "is_transient": transient}}


def make_graph(items, max_retries=5, allow_post=True):
    opener = FakeOpener(items)
    sleeps = []
    g = Graph(TOKEN, opener=opener, sleep=sleeps.append, max_retries=max_retries,
              allow_post=allow_post)
    return g, opener, sleeps


def exc_text(e):
    return "".join(traceback.format_exception(type(e), e, e.__traceback__))


class ReadTokenTests(unittest.TestCase):
    def test_read_token_first_word_and_errors(self):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        p = os.path.join(d, "t")
        with open(p, "w") as f:
            f.write("  abc  \n")
        self.assertEqual(read_token(p), "abc")
        with open(p, "w") as f:
            f.write("  \n")
        with self.assertRaises(GraphError):
            read_token(p)
        with self.assertRaises(GraphError):
            read_token(os.path.join(d, "none"))


class GetTests(unittest.TestCase):
    def test_paging_scrubbed_and_token_in_header_only(self):
        resp = {
            "data": [{"id": "1", "ads": {"paging": {
                "next": "https://graph.facebook.com/v23.0/x?access_token=SECRET",
                "cursors": {"after": "c1"}}}}],
            "paging": {"next": "https://graph.facebook.com/v23.0/y?access_token=SECRET"},
        }
        g, opener, _ = make_graph([resp], allow_post=False)
        out = g.get("act_1/ads", {"fields": "id"})
        self.assertNotIn("SECRET", json.dumps(out))
        self.assertTrue(out["paging"]["has_next"])
        self.assertNotIn(TOKEN, opener.calls[0].full_url)
        self.assertEqual(opener.calls[0].get_header("Authorization"), "Bearer SECRET")
        self.assertEqual(opener.calls[0].get_method(), "GET")

    def test_get_retries_transient_then_ok(self):
        g, opener, sleeps = make_graph([api_error(17), {"id": "1"}])
        self.assertEqual(g.get("me"), {"id": "1"})
        self.assertEqual(len(opener.calls), 2)
        self.assertEqual(len(sleeps), 1)

    def test_get_url_path_rejected(self):
        g, opener, _ = make_graph([], allow_post=False)
        with self.assertRaises(GraphError):
            g.get("https://evil.example/x")
        self.assertEqual(opener.calls, [])

    def test_get_all_three_pages(self):
        pages = [
            {"data": [{"id": 1}], "paging": {"cursors": {"after": "A"}, "next": "u"}},
            {"data": [{"id": 2}], "paging": {"cursors": {"after": "B"}, "next": "u"}},
            {"data": [{"id": 3}]},
        ]
        g, opener, _ = make_graph(pages, allow_post=False)
        params = {"limit": 25}
        out = g.get_all("act/ads", params)
        self.assertEqual([x["id"] for x in out], [1, 2, 3])
        self.assertEqual(params, {"limit": 25})
        qs = [parse_qs(urlparse(r.full_url).query) for r in opener.calls]
        self.assertEqual(qs[2]["after"], ["B"])


class PostAllowedTests(unittest.TestCase):
    def test_post_disabled_by_default_does_not_touch_opener(self):
        opener = FakeOpener([])
        g = Graph(TOKEN, opener=opener)
        with self.assertRaises(GraphError) as cm:
            g.post("act_1/campaigns", {"name": "x"})
        self.assertEqual(opener.calls, [])
        self.assertTrue(cm.exception.definitive)

    def test_post_allow_false_explicit(self):
        g, opener, _ = make_graph([{"id": "1"}], allow_post=False)
        with self.assertRaises(GraphError):
            g.post("act_1/campaigns", {"name": "x"})
        self.assertEqual(opener.calls, [])

    def test_post_success_form_body_and_header(self):
        g, opener, sleeps = make_graph([{"id": "42"}])
        out = g.post("/act_1/campaigns", {"name": "Кампания", "special_ad_categories": [],
                                          "is_active": False, "targeting": {"a": 1}})
        self.assertEqual(out, {"id": "42"})
        req = opener.calls[0]
        self.assertEqual(req.get_method(), "POST")
        self.assertEqual(req.full_url, "https://graph.facebook.com/v23.0/act_1/campaigns")
        self.assertNotIn(TOKEN, req.full_url)
        self.assertNotIn(TOKEN.encode(), req.data)
        self.assertEqual(req.get_header("Authorization"), "Bearer SECRET")
        self.assertEqual(req.get_header("Content-type"), "application/x-www-form-urlencoded")
        q = parse_qs(req.data.decode("ascii"))
        self.assertEqual(q["name"], ["Кампания"])
        self.assertEqual(q["special_ad_categories"], ["[]"])
        self.assertEqual(q["is_active"], ["false"])
        self.assertEqual(json.loads(q["targeting"][0]), {"a": 1})
        self.assertEqual(sleeps, [])

    def test_post_url_path_rejected_before_opener(self):
        g, opener, _ = make_graph([])
        with self.assertRaises(GraphError):
            g.post("https://evil.example/x", {})
        self.assertEqual(opener.calls, [])

    def test_post_none_value_refused_before_opener(self):
        g, opener, _ = make_graph([])
        with self.assertRaises(GraphError):
            g.post("act_1/x", {"a": None})
        self.assertEqual(opener.calls, [])


class PostNoRetryTests(unittest.TestCase):
    def assertOneCall(self, item, definitive, code=None):
        g, opener, sleeps = make_graph([item, {"id": "never"}])
        with self.assertRaises(GraphError) as cm:
            g.post("act_1/x", {"a": "b"})
        self.assertEqual(len(opener.calls), 1, "POST должен уйти один раз")
        self.assertEqual(sleeps, [])
        self.assertIs(cm.exception.definitive, definitive)
        if code is not None:
            self.assertEqual(cm.exception.code, code)
        return cm.exception

    def test_network_and_timeout_not_definitive(self):
        self.assertOneCall(urllib.error.URLError("x"), False)
        self.assertOneCall(TimeoutError("t"), False)
        self.assertOneCall(ConnectionError("c"), False)

    def test_unexpected_exception_not_definitive(self):
        self.assertOneCall(RuntimeError("boom"), False)

    def test_bad_json_not_definitive(self):
        self.assertOneCall("not json", False)

    def test_retry_codes_not_definitive(self):
        for code in (1, 2):
            with self.subTest(code=code):
                self.assertOneCall(api_error(code), False, code)
        self.assertOneCall(api_error(999, transient=True), False, 999)

    def test_rate_codes_definitive(self):
        for code in (4, 17, 80004):
            with self.subTest(code=code):
                self.assertOneCall(api_error(code), True, code)

    def test_other_api_error_definitive(self):
        self.assertOneCall(api_error(100), True, 100)
        self.assertOneCall(api_error(190), True, 190)

    def test_http_5xx_not_definitive(self):
        self.assertOneCall(http_error(500), False)
        self.assertOneCall(http_error(503, api_error(100)), False)

    def test_http_4xx_definitive(self):
        self.assertOneCall(http_error(400), True)
        self.assertOneCall(http_error(403, api_error(200)), True, 200)
        self.assertOneCall(http_error(400, api_error(2)), False, 2)

    def test_error_in_200_body_definitive_by_code(self):
        self.assertOneCall(api_error(100), True, 100)

    def test_rate_and_retry_sets_are_as_spec(self):
        self.assertEqual(RETRY_CODES, {1, 2, 4, 17, 80004})
        self.assertEqual(RATE_CODES, {4, 17, 80004})


class PostSecrecyTests(unittest.TestCase):
    def test_token_not_in_error_message_traceback_or_response(self):
        items = [api_error(100, message="bad token SECRET in SECRET")]
        g, _, _ = make_graph(items)
        with self.assertRaises(GraphError) as cm:
            g.post("act_1/x", {"a": "b"})
        e = cm.exception
        self.assertNotIn(TOKEN, e.message)
        self.assertNotIn(TOKEN, str(e))
        self.assertNotIn(TOKEN, exc_text(e))
        self.assertIsNone(e.__cause__)
        self.assertIsNone(e.__context__)

    def test_token_not_in_network_error_text(self):
        g, _, _ = make_graph([urllib.error.URLError("https://x?access_token=SECRET")])
        with self.assertRaises(GraphError) as cm:
            g.post("act_1/x", {"a": "b"})
        self.assertNotIn(TOKEN, exc_text(cm.exception))
        self.assertIsNone(cm.exception.__context__)

    def test_token_scrubbed_in_success_response_and_paging(self):
        resp = {"id": "9", "note": "SECRET",
                "paging": {"next": "https://x?access_token=SECRET",
                           "previous": "https://x?before=SECRET",
                           "cursors": {"after": "c"}}}
        g, _, _ = make_graph([resp])
        out = g.post("act_1/x", {"a": "b"})
        text = json.dumps(out)
        self.assertNotIn("SECRET", text)
        self.assertNotIn("next", out["paging"])
        self.assertNotIn("previous", out["paging"])
        self.assertTrue(out["paging"]["has_next"])

    def test_scrub_plain(self):
        obj = {"SECRET": "value SECRET here", "list": ["a SECRET", {"k": "SECRET"}]}
        self.assertEqual(scrub(obj, TOKEN),
                         {"***": "value *** here", "list": ["a ***", {"k": "***"}]})

    def test_post_error_with_token_in_http_body(self):
        g, _, _ = make_graph([http_error(400, api_error(100, "SECRET here"))])
        with self.assertRaises(GraphError) as cm:
            g.post("act_1/x", {"a": "b"})
        self.assertNotIn(TOKEN, exc_text(cm.exception))


class PureGraphTests(unittest.TestCase):
    def test_no_write_methods_outside_post(self):
        with open(os.path.join(ROOT, "metaexec", "graph.py"), encoding="utf-8") as f:
            text = f.read()
        self.assertEqual(text.count('method="POST"'), 1)
        self.assertNotIn('method="PUT"', text)
        self.assertNotIn('method="DELETE"', text)


if __name__ == "__main__":
    unittest.main()
