import io
import json
import os
import shutil
import tempfile
import traceback
import unittest
import urllib.error
from urllib.parse import parse_qs, urlparse

from metaguard.graph import (RATE_CODES, RETRY_CODES, Graph, GraphError,
                             read_token, scrub)

TOKEN = "SECRET"
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class FakeResp:
    def __init__(self, body):
        self._body = body

    def read(self):
        return self._body


class FakeOpener:
    """Отдаёт по одному элементу очереди: dict/bytes -> ответ, исключение -> raise."""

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


def make_graph(items, max_retries=5):
    opener = FakeOpener(items)
    sleeps = []
    g = Graph(TOKEN, opener=opener, sleep=sleeps.append, max_retries=max_retries)
    return g, opener, sleeps


def exc_text(e):
    return "".join(traceback.format_exception(type(e), e, e.__traceback__))


class TokenScrubTests(unittest.TestCase):
    def test_paging_next_previous_removed_nested(self):
        resp = {
            "data": [{"id": "1", "ads": {"paging": {
                "next": "https://graph.facebook.com/v23.0/x?access_token=SECRET",
                "previous": "https://graph.facebook.com/v23.0/x?before=SECRET",
                "cursors": {"after": "c1"}}}}],
            "paging": {"next": "https://graph.facebook.com/v23.0/y?access_token=SECRET"},
        }
        g, _, _ = make_graph([resp])
        out = g.get("me/ads")
        text = json.dumps(out)
        self.assertNotIn("SECRET", text)
        nested = out["data"][0]["ads"]["paging"]
        self.assertNotIn("next", nested)
        self.assertNotIn("previous", nested)
        self.assertTrue(nested["has_next"])
        self.assertEqual(nested["cursors"], {"after": "c1"})
        self.assertTrue(out["paging"]["has_next"])

    def test_token_in_plain_strings_and_keys(self):
        obj = {"SECRET": "value SECRET here", "list": ["a SECRET", {"k": "SECRET"}]}
        out = scrub(obj, TOKEN)
        self.assertEqual(out, {"***": "value *** here", "list": ["a ***", {"k": "***"}]})

    def test_scrub_without_paging_keeps_no_has_next(self):
        out = scrub({"paging": {"previous": "u"}}, TOKEN)
        self.assertEqual(out, {"paging": {}})


class RequestTests(unittest.TestCase):
    def test_token_only_in_header_not_url(self):
        g, opener, _ = make_graph([{"id": "1"}])
        g.get("/me", {"fields": "id,name", "x": {"a": 1}, "y": [1, 2]})
        req = opener.calls[0]
        self.assertNotIn(TOKEN, req.full_url)
        self.assertEqual(req.get_header("Authorization"), "Bearer SECRET")
        self.assertTrue(req.full_url.startswith("https://graph.facebook.com/v23.0/me?"))
        q = parse_qs(urlparse(req.full_url).query)
        self.assertEqual(q["fields"], ["id,name"])
        self.assertEqual(json.loads(q["x"][0]), {"a": 1})
        self.assertEqual(json.loads(q["y"][0]), [1, 2])

    def test_method_get_and_no_body(self):
        g, opener, _ = make_graph([{"id": "1"}])
        g.get("me")
        req = opener.calls[0]
        self.assertEqual(req.get_method(), "GET")
        self.assertIsNone(req.data)

    def test_path_with_url_rejected(self):
        g, opener, _ = make_graph([])
        with self.assertRaises(GraphError):
            g.get("https://evil.example/x")
        self.assertEqual(opener.calls, [])

    def test_static_no_write_methods_in_package(self):
        pkg = os.path.join(ROOT, "metaguard")
        for name in os.listdir(pkg):
            if not name.endswith(".py"):
                continue
            with open(os.path.join(pkg, name), encoding="utf-8") as f:
                text = f.read()
            for bad in ("POST", "DELETE", 'method="PUT', "data="):
                self.assertNotIn(bad, text, "{} содержит {!r}".format(name, bad))


class PagingTests(unittest.TestCase):
    def test_three_pages_with_after(self):
        pages = [
            {"data": [{"id": 1}], "paging": {"cursors": {"after": "A"}, "next": "https://x?access_token=SECRET"}},
            {"data": [{"id": 2}], "paging": {"cursors": {"after": "B"}, "next": "https://x?access_token=SECRET"}},
            {"data": [{"id": 3}]},
        ]
        g, opener, _ = make_graph(pages)
        params = {"limit": 25}
        out = g.get_all("act/ads", params)
        self.assertEqual([x["id"] for x in out], [1, 2, 3])
        self.assertEqual(params, {"limit": 25})
        qs = [parse_qs(urlparse(r.full_url).query) for r in opener.calls]
        self.assertNotIn("after", qs[0])
        self.assertEqual(qs[1]["after"], ["A"])
        self.assertEqual(qs[2]["after"], ["B"])
        for r in opener.calls:
            self.assertNotIn(TOKEN, r.full_url)

    def test_max_pages_raises(self):
        pages = [
            {"data": [{"id": 1}], "paging": {"cursors": {"after": "A"}, "next": "https://x"}},
            {"data": [{"id": 2}], "paging": {"cursors": {"after": "B"}, "next": "https://x"}},
            {"data": [{"id": 3}]},
        ]
        g, _, _ = make_graph(pages)
        with self.assertRaises(GraphError):
            g.get_all("x", max_pages=2)

    def test_max_pages_exact_ok(self):
        pages = [
            {"data": [{"id": 1}], "paging": {"cursors": {"after": "A"}, "next": "https://x"}},
            {"data": [{"id": 2}]},
        ]
        g, _, _ = make_graph(pages)
        self.assertEqual(len(g.get_all("x", max_pages=2)), 2)

    def test_empty_responses(self):
        g, _, _ = make_graph([{"data": []}, {}])
        self.assertEqual(g.get_all("x"), [])
        self.assertEqual(g.get_all("x"), [])

    def test_has_next_without_cursor_raises(self):
        g, _, _ = make_graph([{"data": [{"id": 1}], "paging": {"next": "https://x"}}])
        with self.assertRaises(GraphError):
            g.get_all("x")

    def test_limit_reduced_on_code_1(self):
        g, opener, _ = make_graph([api_error(1), api_error(1), {"data": [{"id": 1}]}],
                                  max_retries=0)
        out = g.get_all("x", {"limit": 100})
        self.assertEqual(out, [{"id": 1}])
        limits = [parse_qs(urlparse(r.full_url).query)["limit"][0] for r in opener.calls]
        self.assertEqual(limits, ["100", "50", "25"])

    def test_code_1_at_limit_25_raises(self):
        g, opener, _ = make_graph([api_error(1)], max_retries=0)
        with self.assertRaises(GraphError) as cm:
            g.get_all("x", {"limit": 25})
        self.assertEqual(cm.exception.code, 1)
        self.assertEqual(len(opener.calls), 1)


class RetryTests(unittest.TestCase):
    def test_retry_codes_then_success(self):
        for code in (4, 17, 80004, 1, 2):
            with self.subTest(code=code):
                g, opener, sleeps = make_graph([api_error(code), {"id": "ok"}])
                self.assertEqual(g.get("x"), {"id": "ok"})
                self.assertEqual(len(opener.calls), 2)
                self.assertEqual(sleeps, [30])

    def test_code_100_no_retry(self):
        g, opener, sleeps = make_graph([api_error(100), {"id": "ok"}])
        with self.assertRaises(GraphError) as cm:
            g.get("x")
        self.assertEqual(cm.exception.code, 100)
        self.assertEqual(len(opener.calls), 1)
        self.assertEqual(sleeps, [])

    def test_is_transient_retries(self):
        g, opener, _ = make_graph([api_error(100, transient=True), {"id": "ok"}])
        self.assertEqual(g.get("x"), {"id": "ok"})
        self.assertEqual(len(opener.calls), 2)

    def test_backoff_values_capped(self):
        items = [api_error(2)] * 6
        g, opener, sleeps = make_graph(items, max_retries=5)
        with self.assertRaises(GraphError) as cm:
            g.get("x")
        self.assertEqual(cm.exception.code, 2)
        self.assertEqual(len(opener.calls), 6)
        self.assertEqual(sleeps, [30, 60, 120, 240, 300])

    def test_network_error_retries_and_hides_text(self):
        err = urllib.error.URLError("boom https://graph.facebook.com/v23.0/me?access_token=SECRET SECRET")
        g, opener, sleeps = make_graph([err, {"id": "ok"}])
        self.assertEqual(g.get("me"), {"id": "ok"})
        self.assertEqual(sleeps, [30])

    def test_network_error_exhausted_message_clean(self):
        err = urllib.error.URLError("boom https://graph.facebook.com/v23.0/me?access_token=SECRET SECRET")
        g, opener, _ = make_graph([err], max_retries=0)
        with self.assertRaises(GraphError) as cm:
            g.get("me")
        s = str(cm.exception)
        self.assertNotIn("SECRET", s)
        self.assertNotIn("http", s)
        self.assertNotIn("SECRET", exc_text(cm.exception))

    def test_bad_json_retries(self):
        g, _, sleeps = make_graph(["not json{", {"id": "ok"}])
        self.assertEqual(g.get("x"), {"id": "ok"})
        self.assertEqual(sleeps, [30])

    def test_http_5xx_without_body_retries(self):
        g, opener, sleeps = make_graph([http_error(503), {"id": "ok"}])
        self.assertEqual(g.get("x"), {"id": "ok"})
        self.assertEqual(len(opener.calls), 2)

    def test_http_error_with_json_body(self):
        g, opener, _ = make_graph([http_error(400, api_error(100, "bad param"))])
        with self.assertRaises(GraphError) as cm:
            g.get("x")
        self.assertEqual(cm.exception.code, 100)
        self.assertEqual(cm.exception.message, "bad param")
        self.assertEqual(len(opener.calls), 1)

    def test_http_error_with_retry_body(self):
        g, _, sleeps = make_graph([http_error(500, api_error(2, transient=True)), {"id": "ok"}])
        self.assertEqual(g.get("x"), {"id": "ok"})
        self.assertEqual(sleeps, [30])

    def test_api_message_with_token_and_url_cleaned(self):
        g, _, _ = make_graph([api_error(190, "bad SECRET at https://graph.facebook.com/x?access_token=SECRET")])
        with self.assertRaises(GraphError) as cm:
            g.get("x")
        s = str(cm.exception)
        self.assertNotIn("SECRET", s)
        self.assertNotIn("https://", s)
        self.assertIn("***", s)

    def test_value_error_from_opener_hides_token(self):
        g, _, sleeps = make_graph([ValueError("Invalid header value Bearer SECRET\n")])
        with self.assertRaises(GraphError) as cm:
            g.get("x")
        self.assertEqual(str(cm.exception), "внутренняя ошибка: ValueError")
        self.assertIsNone(cm.exception.code)
        self.assertNotIn("SECRET", exc_text(cm.exception))
        self.assertEqual(sleeps, [])

    def test_rate_and_retry_constants(self):
        self.assertEqual(RETRY_CODES, {1, 2, 4, 17, 80004})
        self.assertEqual(RATE_CODES, {4, 17, 80004})


class ReadTokenTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def _write(self, text):
        p = os.path.join(self.dir, "tok")
        with open(p, "w", encoding="utf-8") as f:
            f.write(text)
        return p

    def test_first_word(self):
        self.assertEqual(read_token(self._write("  TOKEN123 extra\nline2\n")), "TOKEN123")

    def test_empty_file_no_content_leak(self):
        with self.assertRaises(GraphError) as cm:
            read_token(self._write("   \n\t"))
        self.assertEqual(cm.exception.message, "файл токена пуст")

    def test_missing_file(self):
        with self.assertRaises(GraphError) as cm:
            read_token(os.path.join(self.dir, "nope"))
        self.assertIsNone(cm.exception.code)


if __name__ == "__main__":
    unittest.main()
