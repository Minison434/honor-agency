"""Тесты чистых функций meta_collect. Без сети."""
import os
import unittest

from datetime import datetime, timezone

from meta_collect import (
    BASE_COLUMNS,
    CLIENTS,
    ClientRun,
    OUT_ROOT,
    RETRY_CODES,
    main,
    select_clients,
    STATUSES,
    GraphError,
    activity_csv_row,
    csv_header,
    date_chunks,
    dedup_events,
    event_key,
    find_page,
    flatten_actions,
    is_recent,
    is_shrink_error,
    is_token_expired_text,
    mask_secrets,
    mask_token_in_url,
    merge_rows,
    next_limit,
    safe_id,
    since_from_events,
    status_text,
    usage_high,
)
import io
import json
import tempfile
import urllib.parse
from datetime import date, timedelta
from unittest import mock

import meta_collect as mc
from meta_collect import build_pieces, day_done, history_floor, usage_stats

# Клиенты для тестов: вымышленные, из config.example.json (CLIENTS заполняется на месте).
EXAMPLE_CONFIG = os.path.join(os.path.dirname(os.path.abspath(__file__)), "config.example.json")
mc.apply_config(*mc.load_config(EXAMPLE_CONFIG))


def _raw_row(day, ad="1"):
    return {"date_start": day, "ad_id": ad, "ad_name": "ad" + ad, "spend": "1.5", "impressions": "10"}


class FakeGraph:
    """Фейк _send: /insights с time_range и пагинацией; created_time для остального.
    script(call) -> None (штатно) или (status, body, headers) (ошибка/особый ответ)."""

    def __init__(self, rows=None, created="2026-11-30T00:00:00+0000", page_size=1000, script=None):
        self.rows = rows or {}
        self.created = created
        self.page_size = page_size
        self.script = script
        self.calls = []

    def __call__(self, req):
        assert req.data is None and req.get_method() == "GET"
        url = req.full_url
        q = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
        if "/insights" not in url:
            return 200, {"created_time": self.created}, {}
        tr = json.loads(q["time_range"][0])
        since, until = date.fromisoformat(tr["since"]), date.fromisoformat(tr["until"])
        limit = int(q["limit"][0])
        after = int(q.get("after", ["0"])[0])
        call = {"since": since, "until": until, "limit": limit, "after": after, "url": url,
                "filtering": "filtering" in q}
        self.calls.append(call)
        if self.script:
            res = self.script(call)
            if res is not None:
                return res
        flat = []
        for d in mc._days_between(since, until):
            flat.extend(self.rows.get(d.isoformat(), []))
        n = min(limit, self.page_size)
        page = flat[after:after + n]
        body = {"data": page}
        if after + len(page) < len(flat):
            nxt = "https://graph.facebook.com/v23.0/x/insights?" + urllib.parse.urlencode(
                {"time_range": q["time_range"][0], "limit": limit, "after": after + len(page),
                 "access_token": "SECRETTOKEN"})
            body["paging"] = {"next": nxt}
        return 200, body, {}


def gerr(code):
    return (400, {"error": {"code": code, "message": "boom"}}, {})


class ChunkedBase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.run = ClientRun("9primers", CLIENTS["9primers"], "TOKEN", act="act_000000000000001")
        self.run.meta_dir = os.path.join(tmp.name, "meta")
        os.makedirs(self.run.meta_dir)
        self.days_dir = os.path.join(self.run.meta_dir, "insights", "days")
        self.sleep = self._patch("meta_collect.time.sleep")
        self.graph = FakeGraph()
        self.send = self._patch("meta_collect._send", side_effect=self.graph)
        self.post = self._patch("meta_collect.api_post_async_report")
        self.async_run = self._patch("meta_collect.run_async_insights")

    def _patch(self, target, **kw):
        p = mock.patch(target, **kw)
        m = p.start()
        self.addCleanup(p.stop)
        return m

    def set_graph(self, **kw):
        self.graph = FakeGraph(**kw)
        self.send.side_effect = self.graph

    def day_file(self, day):
        return os.path.join(self.days_dir, day + ".json")

    def run_chunked(self, today):
        mc.collect_insights_chunked(self.run, today)
        self.post.assert_not_called()
        self.async_run.assert_not_called()

    def csv_path(self):
        return os.path.join(self.run.meta_dir, "insights", "ad_daily.csv")

    def coverage(self):
        with open(os.path.join(self.run.meta_dir, "insights", "coverage.json"), encoding="utf-8") as f:
            return json.load(f)

    def err_texts(self):
        with open(os.path.join(self.run.meta_dir, "errors.log"), encoding="utf-8") as f:
            return f.read()

    def sent_days(self):
        out = set()
        for c in self.graph.calls:
            for d in mc._days_between(c["since"], c["until"]):
                out.add(d.isoformat())
        return out


TODAY = date(2026, 12, 3)


class HistoryFloorTest(unittest.TestCase):
    def test_37_months_back_plus_margin(self):
        self.assertEqual(history_floor(date(2026, 12, 21)), date(2023, 11, 23))

    def test_day_clipped_to_month_end(self):
        self.assertEqual(history_floor(date(2026, 3, 31)), date(2023, 3, 2))
        self.assertEqual(history_floor(date(2024, 5, 31)), date(2021, 5, 2))


class UsageStatsTest(unittest.TestCase):
    def test_max_pct_and_regain_minutes_to_seconds(self):
        headers = {
            "x-business-use-case-usage": '{"act_1": [{"call_count": 40, "total_time": 70,'
                                         ' "estimated_time_to_regain_access": 3}]}',
            "x-ad-account-usage": '{"acc_id_util_pct": 95}',
        }
        self.assertEqual(usage_stats(headers), (95.0, 180.0))

    def test_bad_json_skipped_and_empty(self):
        self.assertEqual(usage_stats({"x-app-usage": "{bad"}), (0.0, 0.0))
        self.assertEqual(usage_stats({}), (0.0, 0.0))

    def test_regain_is_max(self):
        h = {"x-app-usage": '{"call_count": 10, "estimated_time_to_regain_access": 1}',
             "x-fb-ads-insights-throttle": '{"app_id_util_pct": 5, "estimated_time_to_regain_access": 7}'}
        self.assertEqual(usage_stats(h), (10.0, 420.0))


class DayDoneTest(unittest.TestCase):
    def test_rules(self):
        day = date(2026, 11, 1)
        self.assertFalse(day_done(day, None, TODAY))
        self.assertTrue(day_done(day, TODAY, TODAY))
        self.assertFalse(day_done(day, date(2026, 11, 20), date(2026, 12, 3)))
        self.assertTrue(day_done(day, date(2026, 12, 1), date(2026, 12, 3)))


class BuildPiecesTest(unittest.TestCase):
    def test_contiguous_split_newest_first(self):
        days = [date(2026, 12, 1) + timedelta(days=i) for i in range(10)]
        self.assertEqual(build_pieces(days),
                         [("2026-12-04", "2026-12-10"), ("2026-12-01", "2026-12-03")])

    def test_gap_breaks_piece(self):
        days = [date(2026, 12, 1), date(2026, 12, 2), date(2026, 12, 5)]
        self.assertEqual(build_pieces(days), [("2026-12-05", "2026-12-05"), ("2026-12-01", "2026-12-02")])

    def test_empty(self):
        self.assertEqual(build_pieces([]), [])


class SplitTest(unittest.TestCase):
    def test_two_days(self):
        newer, older = mc._split_range(date(2026, 12, 1), date(2026, 12, 2))
        self.assertEqual(newer, (date(2026, 12, 2), date(2026, 12, 2)))
        self.assertEqual(older, (date(2026, 12, 1), date(2026, 12, 1)))

    def test_99_days_newer_half_first(self):
        since = date(2026, 1, 1)
        newer, older = mc._split_range(since, since + timedelta(days=98))
        self.assertEqual(older, (since, since + timedelta(days=48)))
        self.assertEqual(newer, (since + timedelta(days=49), since + timedelta(days=98)))


class ChunkedFlowTest(ChunkedBase):
    def test_split_by_temp_error_down_to_single_days(self):
        self.set_graph(rows={"2026-11-30": [_raw_row("2026-11-30")], "2026-12-02": [_raw_row("2026-12-02")]},
                       script=lambda c: gerr(2) if c["since"] != c["until"] else None)
        self.run_chunked(TODAY)
        for d in ["2026-11-30", "2026-12-01", "2026-12-02", "2026-12-03"]:
            self.assertTrue(os.path.exists(self.day_file(d)), d)
        self.assertTrue(all(c["limit"] == 500 for c in self.graph.calls))
        self.assertEqual(self.run.errors, 0)
        self.assertEqual(self.coverage()["complete"], True)
        self.assertEqual(self.run.stats["insight_fetched"], 2)

    def test_single_day_lowers_limit(self):
        self.set_graph(script=lambda c: gerr(1) if c["limit"] == 500 and c["since"] == c["until"] else None)
        self.run_chunked(date(2026, 11, 30))
        lims = [c["limit"] for c in self.graph.calls]
        self.assertEqual(lims, [500, 100])
        self.sleep.assert_called_once_with(mc.SPLIT_PAUSE)
        self.assertTrue(os.path.exists(self.day_file("2026-11-30")))
        self.assertEqual(self.run.errors, 0)

    def test_single_day_skipped_after_all_limits(self):
        self.set_graph(script=lambda c: gerr(2) if c["since"] == c["until"] == date(2026, 11, 30) else None)
        self.run_chunked(date(2026, 11, 30))
        self.assertEqual([c["limit"] for c in self.graph.calls], [500, 100, 25])
        self.assertFalse(os.path.exists(self.day_file("2026-11-30")))
        self.assertIn("день пропущен", self.err_texts())
        self.assertEqual(self.coverage()["complete"], False)

    def test_max_failed_days_stops_stage(self):
        with mock.patch.object(mc, "MAX_FAILED_DAYS", 2):
            self.set_graph(script=lambda c: gerr(2))
            self.run_chunked(date(2026, 12, 3))
        self.assertIn("2 дней подряд", self.err_texts())
        # 2 пропуска дней + стоп этапа + итог "частично"
        self.assertEqual(self.run.errors, 4)

    def test_continuation_skips_ready_refetches_fresh(self):
        self.set_graph(created="2026-10-01T00:00:00+0000")
        self.run_chunked(TODAY)
        self.assertIn("2026-10-01", self.sent_days())
        self.graph.calls.clear()
        self.run_chunked(date(2026, 12, 4))
        second = self.sent_days()
        # fetched 2026-12-03: день d готов, если 2026-12-03 >= d+30, т.е. d <= 2026-11-03
        self.assertNotIn("2026-11-03", second)
        self.assertNotIn("2026-10-01", second)
        self.assertIn("2026-11-04", second)
        self.assertIn("2026-12-03", second)
        self.assertIn("2026-12-04", second)

    def test_old_day_before_fresh_run_not_requested(self):
        self.set_graph()
        self.run_chunked(TODAY)
        self.graph.calls.clear()
        self.run_chunked(TODAY)
        self.assertEqual(self.graph.calls, [])

    def test_too_old_3018_dropped_fresh_collected(self):
        cutoff = "2026-10-01"
        self.set_graph(rows={"2026-12-03": [_raw_row("2026-12-03")]}, created="2020-01-01T00:00:00+0000",
                       script=lambda c: gerr(3018) if c["since"].isoformat() < cutoff else None)
        self.run_chunked(TODAY)
        self.assertEqual(self.run.errors, 0)
        self.assertTrue(os.path.exists(self.day_file("2026-12-03")))
        self.assertTrue(os.path.exists(self.day_file("2026-10-01")))
        self.assertFalse(os.path.exists(self.day_file("2026-09-30")))
        self.assertEqual(self.coverage()["wanted_since"], "2026-10-01")
        self.assertEqual(self.coverage()["complete"], True)

    def test_partial_result_saves_csv_and_coverage(self):
        self.set_graph(rows={"2026-11-30": [_raw_row("2026-11-30")]},
                       script=lambda c: gerr(2) if c["since"] <= date(2026, 12, 2) <= c["until"] else None)
        self.run_chunked(TODAY)
        self.assertTrue(os.path.exists(self.csv_path()))
        self.assertFalse(os.path.exists(self.day_file("2026-12-02")))
        cov = self.coverage()
        self.assertEqual(cov["complete"], False)
        self.assertEqual(cov["missing"], [["2026-12-02", "2026-12-02"]])
        self.assertEqual(cov["days_total"], 4)
        self.assertEqual(cov["days_have"], 3)
        self.assertIn("частично: 1 дней не собрано, продолжит следующий запуск", self.err_texts())

    def test_csv_from_day_files_and_old_rows_kept_for_missing_days(self):
        os.makedirs(os.path.dirname(self.csv_path()), exist_ok=True)
        old = [{"date_start": "2026-11-29", "ad_id": "9", "ad_name": "old", "spend": "7"},
               {"date_start": "2026-11-30", "ad_id": "8", "ad_name": "stale", "spend": "0"}]
        mc.write_csv(self.csv_path(), csv_header(old), old)
        self.set_graph(rows={"2026-11-30": [_raw_row("2026-11-30", ad="2")]})
        self.run_chunked(date(2026, 11, 30))
        rows = mc.read_csv_rows(self.csv_path())
        self.assertEqual([(r["date_start"], r["ad_id"]) for r in rows],
                         [("2026-11-29", "9"), ("2026-11-30", "2")])

    def test_broken_day_file_counts_as_not_done(self):
        os.makedirs(self.days_dir, exist_ok=True)
        with open(self.day_file("2026-11-30"), "w", encoding="utf-8") as f:
            f.write("{broken")
        self.set_graph()
        self.run_chunked(date(2026, 11, 30))
        self.assertIn("2026-11-30", self.sent_days())
        self.assertEqual(self.coverage()["complete"], True)

    def test_empty_day_written_with_empty_rows(self):
        self.set_graph()
        self.run_chunked(date(2026, 11, 30))
        with open(self.day_file("2026-11-30"), encoding="utf-8") as f:
            data = json.load(f)
        self.assertEqual(data, {"fetched": "2026-11-30", "rows": []})

    def test_filtering_only_in_new_path(self):
        self.set_graph()
        self.run_chunked(date(2026, 11, 30))
        self.assertTrue(self.graph.calls)
        self.assertTrue(all(c["filtering"] for c in self.graph.calls))

    def test_pagination_and_paging_next(self):
        rows = [_raw_row("2026-11-30", ad=str(i)) for i in range(5)]
        self.set_graph(rows={"2026-11-30": rows}, page_size=2)
        self.run_chunked(date(2026, 11, 30))
        self.assertEqual(self.run.stats["insight_fetched"], 5)
        self.assertEqual(len(mc.read_csv_rows(self.csv_path())), 5)
        self.assertEqual(self.run.errors, 0)

    def test_budget_zero_stops_before_work(self):
        self.set_graph()
        with mock.patch.object(mc, "INSIGHTS_BUDGET", 0):
            self.run_chunked(TODAY)
        self.assertEqual(self.graph.calls, [])
        self.assertIn("бюджет времени", self.err_texts())
        self.assertFalse(os.path.exists(self.csv_path()))
        self.assertIsNotNone(self.coverage())


class RateLimitTest(ChunkedBase):
    def test_short_wait_then_retry_same_piece(self):
        busy = {"x-business-use-case-usage": '{"a": [{"call_count": 99, "estimated_time_to_regain_access": 1}]}'}
        state = {"n": 0}

        def script(c):
            state["n"] += 1
            if state["n"] == 1:
                return 400, {"error": {"code": 4, "message": "limit"}}, busy
            return None

        self.set_graph(script=script)
        self.run_chunked(date(2026, 11, 30))
        self.sleep.assert_any_call(mc.RATE_PAUSE)
        self.assertEqual(state["n"], 2)
        self.assertEqual(self.run.errors, 0)
        self.assertTrue(os.path.exists(self.day_file("2026-11-30")))

    def test_long_wait_stops_and_nothing_saved_for_piece(self):
        long_busy = {"x-app-usage": '{"call_count": 100, "estimated_time_to_regain_access": 30}'}
        self.set_graph(script=lambda c: (400, {"error": {"code": 17, "message": "x"}}, long_busy))
        self.run_chunked(date(2026, 11, 30))
        self.assertIn("лимит Meta, продолжит следующий запуск", self.err_texts())
        self.assertFalse(os.path.exists(self.day_file("2026-11-30")))
        self.assertEqual(self.coverage()["complete"], False)
        self.sleep.assert_not_called()

    def test_high_usage_last_page_saved_then_stop(self):
        high = {"x-app-usage": '{"call_count": 95, "estimated_time_to_regain_access": 30}'}
        self.set_graph(rows={"2026-11-30": [_raw_row("2026-11-30")]},
                       script=lambda c: (200, {"data": [_raw_row("2026-11-30")]}, high))
        self.run_chunked(date(2026, 11, 30))
        self.assertTrue(os.path.exists(self.day_file("2026-11-30")))
        self.assertIn("лимит Meta, продолжит следующий запуск", self.err_texts())

    def test_high_usage_with_next_page_not_saved(self):
        high = {"x-app-usage": '{"call_count": 95, "estimated_time_to_regain_access": 30}'}
        rows = [_raw_row("2026-11-30", ad=str(i)) for i in range(3)]
        self.set_graph(rows={"2026-11-30": rows}, page_size=1)
        orig = self.graph

        def send(req):
            status, body, _ = orig(req)
            return status, body, dict(high)

        self.send.side_effect = send
        # страница с высоким usage и next -> стоп, кусок не сохранён
        self.run_chunked(date(2026, 11, 30))
        self.assertFalse(os.path.exists(self.day_file("2026-11-30")))
        self.assertIn("лимит Meta", self.err_texts())


class Code80000AndLogScrubTest(ChunkedBase):
    def test_80000_sleeps_and_retries_same_piece(self):
        busy = {"x-business-use-case-usage": '{"a": [{"call_count": 99, "estimated_time_to_regain_access": 1}]}'}
        state = {"n": 0}

        def script(c):
            state["n"] += 1
            if state["n"] == 1:
                return 400, {"error": {"code": 80000, "message": "ads limit"}}, busy
            return None

        self.set_graph(rows={"2026-11-30": [_raw_row("2026-11-30")]}, script=script)
        self.run_chunked(date(2026, 11, 30))
        self.sleep.assert_any_call(mc.RATE_PAUSE)
        self.assertEqual(state["n"], 2)
        self.assertEqual(self.graph.calls[0]["since"], self.graph.calls[1]["since"])
        self.assertEqual(self.graph.calls[0]["until"], self.graph.calls[1]["until"])
        self.assertEqual(self.run.errors, 0)
        self.assertTrue(os.path.exists(self.day_file("2026-11-30")))

    def test_temp_error_log_scrubbed_of_token_and_secret(self):
        self.run.token = "RUNTOKEN999"
        state = {"n": 0}

        def script(c):
            state["n"] += 1
            if state["n"] == 1:
                raise OSError("connect failed access_token=SECRET123 and RUNTOKEN999 end")
            return None

        self.set_graph(rows={"2026-11-30": [_raw_row("2026-11-30")]}, script=script)
        with self.assertLogs("meta_collect", level="WARNING") as cm:
            self.run_chunked(TODAY)
        logged = "\n".join(cm.output)
        self.assertIn("делю пополам", logged)
        self.assertNotIn("SECRET123", logged)
        self.assertNotIn("RUNTOKEN999", logged)


class BudgetAndNoPostTest(ChunkedBase):
    def test_no_post_or_async_on_chunked_path(self):
        self.set_graph(rows={"2026-11-30": [_raw_row("2026-11-30")]})
        self.run_chunked(date(2026, 12, 3))
        self.post.assert_not_called()
        self.async_run.assert_not_called()


class RoutingTest(ChunkedBase):
    def test_chunked_only_for_big_act(self):
        self.assertTrue(ClientRun("9primers", CLIENTS["9primers"], "t", act="act_000000000000001").chunked)
        self.assertTrue(ClientRun("9primers", CLIENTS["9primers"], "t").chunked)
        self.assertFalse(ClientRun("9primers", CLIENTS["9primers"], "t", act="act_000000000000002").chunked)
        self.assertFalse(ClientRun("coffee", CLIENTS["coffee"], "t").chunked)
        self.assertEqual(CLIENTS["9primers"]["chunked_acts"], ["act_000000000000001"])

    def test_collect_insights_delegates_only_when_chunked(self):
        with mock.patch("meta_collect.collect_insights_chunked") as chunked:
            mc.collect_insights(self.run, TODAY)
            chunked.assert_called_once_with(self.run, TODAY)
        coffee = ClientRun("coffee", CLIENTS["coffee"], "t")
        coffee.meta_dir = self.run.meta_dir
        with mock.patch("meta_collect.collect_insights_chunked") as chunked:
            with mock.patch("meta_collect.fetch_created_date", return_value="2026-11-30"):
                self.graph.rows = {}
                mc.collect_insights(coffee, TODAY)
            chunked.assert_not_called()

    def test_old_cabinet_old_path_no_filtering(self):
        coffee = ClientRun("coffee", CLIENTS["coffee"], "t")
        coffee.meta_dir = self.run.meta_dir
        self.set_graph(rows={})
        mc.collect_insights(coffee, TODAY)
        self.assertTrue(self.graph.calls)
        self.assertTrue(all(not c["filtering"] for c in self.graph.calls))
        self.assertFalse(os.path.exists(os.path.join(self.run.meta_dir, "insights", "days")))

    def test_stage_order(self):
        order = []

        def rec(name, ret=None):
            def f(*a, **k):
                order.append(name)
                return ret
            return f

        patches = [
            mock.patch("meta_collect.collect_structure", side_effect=rec("structure", {})),
            mock.patch("meta_collect.collect_insights", side_effect=rec("insights")),
            mock.patch("meta_collect.collect_creatives", side_effect=rec("creatives")),
            mock.patch("meta_collect.collect_activities", side_effect=rec("activities")),
            mock.patch("meta_collect.chmod_tree", side_effect=rec("chmod")),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        mc.run_client(self.run, TODAY, datetime.now(timezone.utc))
        self.assertEqual(order[:2], ["insights", "structure"])
        coffee = ClientRun("coffee", CLIENTS["coffee"], "t")
        coffee.meta_dir = self.run.meta_dir
        order.clear()
        mc.run_client(coffee, TODAY, datetime.now(timezone.utc))
        self.assertEqual(order[:2], ["structure", "insights"])


class ConstantsTest(unittest.TestCase):
    def test_constants(self):
        self.assertEqual((mc.PIECE_DAYS, mc.FIRST_DAYS, mc.MAX_MONTHS, mc.FLOOR_MARGIN_DAYS), (7, 90, 37, 2))
        self.assertEqual(mc.PAGE_LIMITS, (500, 100, 25))
        self.assertEqual((mc.SPLIT_PAUSE, mc.RATE_PAUSE, mc.MAX_RATE_WAIT, mc.MAX_RATE_RETRIES),
                         (20, 300, 900, 3))
        self.assertEqual((mc.INSIGHTS_BUDGET, mc.MAX_FAILED_DAYS), (45 * 60, 5))


class FlattenActionsTest(unittest.TestCase):
    def test_actions_and_cost_per_action(self):
        row = {
            "actions": [
                {"action_type": "link_click", "value": "10"},
                {"action_type": "offsite_conversion.fb_pixel_purchase", "value": "2"},
            ],
            "cost_per_action_type": [{"action_type": "link_click", "value": "0.5"}],
        }
        self.assertEqual(
            flatten_actions(row),
            {
                "a_link_click": "10",
                "a_offsite_conversion.fb_pixel_purchase": "2",
                "cpa_link_click": "0.5",
            },
        )

    def test_empty(self):
        self.assertEqual(flatten_actions({}), {})
        self.assertEqual(flatten_actions({"actions": None, "cost_per_action_type": []}), {})


class CsvHeaderTest(unittest.TestCase):
    def test_base_then_sorted_union(self):
        rows = [{"ad_id": "1", "a_video_view": "3"}, {"ad_id": "2", "cpa_lead": "1.2", "a_link_click": "4"}]
        header = csv_header(rows)
        self.assertEqual(header[: len(BASE_COLUMNS)], BASE_COLUMNS)
        self.assertEqual(header[len(BASE_COLUMNS):], ["a_link_click", "a_video_view", "cpa_lead"])

    def test_no_rows(self):
        self.assertEqual(csv_header([]), BASE_COLUMNS)


class MaskSecretsTest(unittest.TestCase):
    def test_card_masked(self):
        out = mask_secrets("карта 4111 1111 1111 1111 спасибо")
        self.assertNotIn("4111", out)
        self.assertIn("[номер скрыт]", out)

    def test_iban_masked(self):
        out = mask_secrets("IBAN UA00000000000000000000000001 оплата")
        self.assertNotIn("UA00000000000000000000000001", out)
        self.assertIn("[IBAN скрыт]", out)

    def test_plain_text_untouched(self):
        text = "Заказ 12345 на 500 грн, оплата в понедельник"
        self.assertEqual(mask_secrets(text), text)

    def test_empty(self):
        self.assertEqual(mask_secrets(None), "")


class MaskTokenTest(unittest.TestCase):
    def test_token_masked(self):
        url = "https://graph.facebook.com/v23.0/x?access_token=EAAB123&fields=id"
        self.assertEqual(
            mask_token_in_url(url),
            "https://graph.facebook.com/v23.0/x?access_token=***&fields=id",
        )

    def test_no_token(self):
        url = "https://graph.facebook.com/v23.0/x?fields=id"
        self.assertEqual(mask_token_in_url(url), url)


class DateChunksTest(unittest.TestCase):
    def test_single_day(self):
        self.assertEqual(date_chunks("2024-01-01", "2024-01-01"), [("2024-01-01", "2024-01-01")])

    def test_since_after_until(self):
        self.assertEqual(date_chunks("2024-02-01", "2024-01-01"), [])

    def test_182_days_split_by_90(self):
        # 2024-01-01 .. 2024-06-30 включительно = 182 дня
        chunks = date_chunks("2024-01-01", "2024-06-30")
        self.assertEqual(
            chunks,
            [
                ("2024-01-01", "2024-03-30"),
                ("2024-03-31", "2024-06-28"),
                ("2024-06-29", "2024-06-30"),
            ],
        )

    def test_contiguous_and_within_span(self):
        from datetime import date, timedelta

        chunks = date_chunks("2023-05-17", "2025-12-20")
        for (s, e), (s2, _) in zip(chunks, chunks[1:]):
            self.assertEqual(date.fromisoformat(s2), date.fromisoformat(e) + timedelta(days=1))
        for s, e in chunks:
            self.assertLessEqual((date.fromisoformat(e) - date.fromisoformat(s)).days, 89)
        self.assertEqual(chunks[0][0], "2023-05-17")
        self.assertEqual(chunks[-1][1], "2025-12-20")


class MergeRowsTest(unittest.TestCase):
    def test_incremental_drops_rows_from_cutoff(self):
        existing = [
            {"date_start": "2024-05-01", "ad_id": "1"},
            {"date_start": "2024-05-20", "ad_id": "2"},
            {"date_start": "2024-06-10", "ad_id": "3"},
        ]
        new = [
            {"date_start": "2024-06-11", "ad_id": "9"},
            {"date_start": "2024-05-20", "ad_id": "2"},
        ]
        merged = merge_rows(existing, new, "2024-05-20")
        self.assertEqual(
            [(r["date_start"], r["ad_id"]) for r in merged],
            [("2024-05-01", "1"), ("2024-05-20", "2"), ("2024-06-11", "9")],
        )

    def test_sort_by_date_then_ad_id(self):
        new = [
            {"date_start": "2024-01-02", "ad_id": "205"},
            {"date_start": "2024-01-01", "ad_id": "120"},
            {"date_start": "2024-01-01", "ad_id": "119"},
        ]
        merged = merge_rows([], new, "2024-01-01")
        self.assertEqual([r["ad_id"] for r in merged], ["119", "120", "205"])


class StatusesTest(unittest.TestCase):
    def test_deleted_not_allowed_and_list_is_common(self):
        self.assertNotIn("DELETED", STATUSES)
        self.assertIn("WITH_ISSUES", STATUSES)
        self.assertEqual(len(STATUSES), len(set(STATUSES)))


class ShrinkTest(unittest.TestCase):
    def test_next_limit_halves_min_one(self):
        self.assertEqual(next_limit(50), 25)
        self.assertEqual(next_limit(3), 1)
        self.assertEqual(next_limit(1), 1)

    def test_shrink_error_detection(self):
        self.assertTrue(is_shrink_error(GraphError("x", code=-2)))
        self.assertTrue(is_shrink_error(GraphError("1/None: Unknown error", code=1)))
        self.assertTrue(is_shrink_error(GraphError("Timeout")))
        self.assertTrue(is_shrink_error(GraphError("Please reduce the amount of data you're asking for")))
        self.assertFalse(is_shrink_error(GraphError("190/None: Invalid OAuth token", code=190)))
        self.assertFalse(is_shrink_error(ValueError("Timeout")))


class AgeFilterTest(unittest.TestCase):
    def test_recent_filter(self):
        cutoff = datetime(2025, 12, 20, tzinfo=timezone.utc)
        self.assertTrue(is_recent("2026-01-05T10:00:00+0000", cutoff))
        self.assertFalse(is_recent("2025-12-19T23:59:59+0000", cutoff))
        self.assertTrue(is_recent(None, cutoff))


def _ev(t, typ="update", oid="1", actor="A", extra=None):
    e = {"event_time": t, "event_type": typ, "object_id": oid, "actor_name": actor}
    if extra is not None:
        e["extra_data"] = extra
    return e


class ActivityTest(unittest.TestCase):
    def test_event_key_includes_extra_data(self):
        a = _ev("2026-01-05T10:00:00+0000", extra={"x": 1})
        b = _ev("2026-01-05T10:00:00+0000", extra={"x": 2})
        self.assertNotEqual(event_key(a), event_key(b))
        self.assertEqual(event_key(a), event_key(dict(a)))

    def test_dedup_keeps_first_and_order(self):
        a = _ev("2026-01-05T10:00:00+0000", oid="1")
        b = _ev("2026-01-05T11:00:00+0000", oid="2")
        out = dedup_events([a, b, dict(a), dict(b)])
        self.assertEqual(out, [a, b])

    def test_dedup_extra_data_dict_order_irrelevant(self):
        a = _ev("2026-01-05T10:00:00+0000", extra={"a": 1, "b": 2})
        b = _ev("2026-01-05T10:00:00+0000", extra={"b": 2, "a": 1})
        self.assertEqual(len(dedup_events([a, b])), 1)

    def test_since_default_when_no_events(self):
        self.assertEqual(since_from_events([], "2026-01-01"), "2026-01-01")
        self.assertEqual(since_from_events([{"event_time": "bad"}], "2026-01-01"), "2026-01-01")

    def test_since_is_max_minus_two_days(self):
        events = [
            _ev("2026-03-01T10:00:00+0000"),
            _ev("2026-03-10T08:30:00+0000"),
            _ev("2026-02-27T00:00:00+0000"),
        ]
        self.assertEqual(since_from_events(events, "2026-01-01"), "2026-03-08")

    def test_csv_row_extra_data_json_and_none(self):
        row = activity_csv_row(_ev("2026-01-05T10:00:00+0000", extra={"k": "v"}))
        self.assertEqual(row["extra_data"], '{"k":"v"}')
        self.assertEqual(row["translated_event_type"], "")
        self.assertEqual(row["event_time"], "2026-01-05T10:00:00+0000")
        self.assertEqual(activity_csv_row(_ev("2026-01-05T10:00:00+0000"))["extra_data"], "")


class TokenStatusTest(unittest.TestCase):
    def test_expired_detection(self):
        self.assertTrue(is_token_expired_text("GraphError: 190/463: Session has expired"))
        self.assertTrue(is_token_expired_text("GraphError: 190/None: Invalid OAuth access token"))
        self.assertTrue(is_token_expired_text("x: 102/467: something"))
        self.assertFalse(is_token_expired_text("GraphError: 1/None: Unknown error"))
        self.assertFalse(is_token_expired_text("GraphError: 1190/None: other"))
        self.assertFalse(is_token_expired_text("Timeout"))

    def test_status_replaces_only_own_line(self):
        old = "stretch: ok\nbakery meta: meta.token expired — старая\nother: ok\n"
        new = status_text(old, "NEW bakery meta: line")
        self.assertEqual(new, "stretch: ok\nother: ok\nNEW bakery meta: line\n")

    def test_status_removed_when_no_line(self):
        self.assertEqual(status_text("a\nbakery meta: x\n", None), "a\n")
        self.assertEqual(status_text("", None), "")

    def test_clients_config(self):
        self.assertEqual(CLIENTS["bakery"]["act"], "act_000000000000010")
        self.assertIsNone(CLIENTS["bakery"]["handle"])
        self.assertTrue(CLIENTS["bakery"]["observe_only"])
        self.assertNotIn("token_file", CLIENTS["bakery"])
        self.assertNotIn("token_file", CLIENTS["stretch"])


class MiscTest(unittest.TestCase):
    def test_safe_id(self):
        self.assertEqual(safe_id("t_12/3 4.x"), "t_12_3_4_x")

    def test_find_page_by_instagram_username_then_name(self):
        pages = [
            {"id": "1", "name": "Other", "instagram_business_account": {"username": "x"}},
            {"id": "2", "name": "Page", "instagram_business_account": {"username": "demo_stretch"}},
        ]
        self.assertEqual(find_page(pages, "demo_stretch")["id"], "2")
        self.assertEqual(find_page([{"id": "3", "name": "h"}], "h")["id"], "3")
        self.assertIsNone(find_page(pages, "nobody"))

    def test_usage_high(self):
        self.assertTrue(usage_high({"x-app-usage": '{"call_count": 95, "total_time": 10}'}))
        self.assertTrue(usage_high({"x-business-use-case-usage": '{"act_1": [{"total_time": 91}]}'}))
        self.assertFalse(usage_high({"x-app-usage": '{"call_count": 90, "total_time": 90}'}))
        self.assertFalse(usage_high({}))


class NewClientsAndOnlyTest(unittest.TestCase):
    def test_coffee_config(self):
        cfg = CLIENTS["coffee"]
        self.assertEqual(cfg["act"], "act_000000000000008")
        self.assertIsNone(cfg["handle"])
        self.assertTrue(cfg["observe_only"])
        self.assertNotIn("token_file", cfg)

    def test_9primers_config(self):
        cfg = CLIENTS["9primers"]
        self.assertEqual(cfg["act"], "act_000000000000001")
        self.assertIsNone(cfg["handle"])
        self.assertTrue(cfg["observe_only"])
        self.assertNotIn("token_file", cfg)

    def test_retry_codes_include_80004(self):
        self.assertIn(80004, RETRY_CODES)

    def test_select_clients(self):
        self.assertEqual(list(select_clients("9primers,coffee")), ["9primers", "coffee"])
        self.assertEqual(list(select_clients(None)), list(CLIENTS))
        with self.assertRaises(ValueError):
            select_clients("nobody")

    def test_main_unknown_only_returns_2(self):
        with mock.patch("meta_collect.CONFIG_FILE", EXAMPLE_CONFIG):
            self.assertEqual(main(["--only", "nobody"]), 2)


class ConfigTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = tmp.name

    def _write(self, text):
        path = os.path.join(self.tmp, "config.json")
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
        return path

    def test_example_config_loads(self):
        clients, alert = mc.load_config(EXAMPLE_CONFIG)
        self.assertEqual(set(clients), {"stretch", "school", "coffee", "bikes", "bakery", "9primers"})
        self.assertEqual(alert, "bakery")
        self.assertEqual(mc.TOKEN_ALERT_CLIENT, "bakery")
        self.assertEqual(mc.STATUS_TAG, "bakery meta:")
        self.assertEqual(clients["stretch"]["handle"], "demo_stretch")

    def test_missing_config_returns_2_and_collects_nothing(self):
        missing = os.path.join(self.tmp, "none.json")
        err = io.StringIO()
        with mock.patch("meta_collect.CONFIG_FILE", missing), \
                mock.patch("meta_collect.setup_logging") as logs, \
                mock.patch("meta_collect._send") as send, \
                mock.patch("sys.stderr", err):
            self.assertEqual(main([]), 2)
        self.assertIn(missing, err.getvalue())
        logs.assert_not_called()
        send.assert_not_called()

    def test_broken_json_config_returns_2(self):
        err = io.StringIO()
        with mock.patch("meta_collect.CONFIG_FILE", self._write("{не json")), \
                mock.patch("sys.stderr", err):
            self.assertEqual(main([]), 2)
        self.assertIn("не JSON", err.getvalue())

    def test_config_without_clients_raises(self):
        with self.assertRaises(mc.ConfigError):
            mc.load_config(self._write('{"token_alert_client": "bakery"}'))

    def test_config_without_alert_client_raises(self):
        with self.assertRaises(mc.ConfigError):
            mc.load_config(self._write('{"clients": {"bakery": {"act": "act_000000000000010"}}}'))

    def test_client_without_act_raises(self):
        with self.assertRaises(mc.ConfigError):
            mc.load_config(self._write('{"token_alert_client": "bakery", "clients": {"bakery": {}}}'))

    def test_default_paths_have_no_tilde(self):
        self.assertNotIn("~", mc.TOKEN_FILE)
        self.assertNotIn("~", mc.LOG_FILE)


class MultiActTest(unittest.TestCase):
    def test_9primers_acts(self):
        acts = CLIENTS["9primers"]["acts"]
        self.assertEqual(len(acts), 2)
        self.assertEqual(acts[0], CLIENTS["9primers"]["act"])

    def test_client_run_with_act_meta_dir(self):
        run = ClientRun("9primers", CLIENTS["9primers"], "tok", act="act_000000000000002")
        self.assertEqual(run.act, "act_000000000000002")
        self.assertEqual(run.meta_dir,
                         os.path.join(OUT_ROOT, "9primers", "meta", "act_000000000000002"))

    def test_client_without_acts_unchanged(self):
        self.assertNotIn("acts", CLIENTS["coffee"])
        run = ClientRun("coffee", CLIENTS["coffee"], "tok")
        self.assertEqual(run.act, CLIENTS["coffee"]["act"])
        self.assertEqual(run.meta_dir, os.path.join(OUT_ROOT, "coffee", "meta"))


# ---------- бюджет времени прогона (фейковые часы, без сна и сети) ----------

class _FakeClock:
    def __init__(self, t=1000.0):
        self.t = float(t)

    def monotonic(self):
        return self.t

    def advance(self, seconds):
        self.t += seconds


class BudgetBase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = tmp.name
        self.clock = _FakeClock()
        self.sleep = self._patch("meta_collect.time.sleep", side_effect=self.clock.advance)
        self._patch("meta_collect.time.monotonic", side_effect=self.clock.monotonic)
        mc.set_deadline(None)
        self.addCleanup(mc.set_deadline, None)

    def _patch(self, target, *args, **kw):
        p = mock.patch(target, *args, **kw)
        m = p.start()
        self.addCleanup(p.stop)
        return m


class BudgetConstantsTest(unittest.TestCase):
    def test_values(self):
        self.assertEqual(mc.TOTAL_BUDGET, 150 * 60)
        self.assertEqual(mc.EXIT_PARTIAL, 3)
        self.assertEqual(mc.STATUS_TAG_RUN, "meta collect:")
        self.assertFalse(issubclass(mc.OutOfTime, Exception))
        self.assertTrue(issubclass(mc.OutOfTime, BaseException))


class WaitTest(BudgetBase):
    def test_pause_not_fitting_raises_without_sleep(self):
        mc.set_deadline(self.clock.t + 50)
        with self.assertRaises(mc.OutOfTime):
            mc.wait(60, "тест")
        self.sleep.assert_not_called()

    def test_pause_fitting_sleeps(self):
        mc.set_deadline(self.clock.t + 100)
        mc.wait(60, "тест")
        self.sleep.assert_called_once_with(60)

    def test_long_pause_logged_with_reason(self):
        with self.assertLogs("meta_collect", "WARNING") as cm:
            mc.wait(60, "usage Meta выше порога")
        self.assertIn("жду 60 с: usage Meta выше порога", cm.output[0])

    def test_check_deadline(self):
        mc.set_deadline(self.clock.t)
        with self.assertRaises(mc.OutOfTime):
            mc.check_deadline()
        mc.set_deadline(None)
        mc.check_deadline()


class ApiGetUsageTest(BudgetBase):
    def setUp(self):
        super().setUp()
        self.send = self._patch("meta_collect._send")

    def test_high_usage_one_request_one_pause(self):
        self.send.return_value = (200, {"data": [1]}, {"x-app-usage": json.dumps({"call_count": 95})})
        data = mc.api_get("act_1/x", {"a": "1"}, "TOK")
        self.assertEqual(data, {"data": [1]})
        self.assertEqual(self.send.call_count, 1)
        self.sleep.assert_called_once_with(mc.RETRY_PAUSE)

    def test_throttle_error_retries_as_before(self):
        self.send.side_effect = [(200, {"error": {"code": 17, "message": "limit"}}, {}), (200, {"data": []}, {})]
        mc.api_get("x", None, "TOK")
        self.assertEqual(self.send.call_count, 2)
        self.sleep.assert_called_once_with(mc.RETRY_PAUSE * 1)

    def test_throttle_error_gives_up_after_max_retries(self):
        self.send.return_value = (200, {"error": {"code": 17, "message": "limit"}}, {})
        with self.assertRaises(GraphError):
            mc.api_get("x", None, "TOK")
        self.assertEqual(self.send.call_count, mc.MAX_RETRIES + 1)
        self.assertEqual([c.args[0] for c in self.sleep.call_args_list],
                         [mc.RETRY_PAUSE * i for i in range(1, mc.MAX_RETRIES + 1)])

    def test_no_request_after_deadline(self):
        mc.set_deadline(self.clock.t - 1)
        with self.assertRaises(mc.OutOfTime):
            mc.api_get("x", None, "TOK")
        self.send.assert_not_called()


def _act_event(i, day):
    return {"event_type": "update", "event_time": f"2026-11-{day:02d}T10:00:00+0000",
            "object_id": str(i), "actor_name": "a", "extra_data": None}


class FakeActivities:
    """Фейк api_get для activities: страница k, курсор 'c<k>'; запрос с after='c<k>' отдаёт страницу k+1.
    budget=N — N-й вызов кидает OutOfTime (до ответа)."""

    def __init__(self, pages):
        self.pages = pages
        self.calls = []
        self.budget = None
        self.raise_on = None  # (курсор, номер вызова с этим курсором, исключение)

    def __call__(self, path, params, token):
        after = (params or {}).get("after")
        if isinstance(path, str) and path.startswith("http"):
            after = urllib.parse.parse_qs(urllib.parse.urlparse(path).query).get("after", [None])[0]
        self.calls.append(after)
        if self.budget is not None and len(self.calls) == self.budget:
            raise mc.OutOfTime("тест: бюджет")
        if self.raise_on is not None:
            key, occ, exc = self.raise_on
            if after == key and self.calls.count(after) == occ:
                raise exc
        k = 0 if not after else int(after[1:]) + 1
        if k >= len(self.pages):
            return {"data": []}
        page = {"data": self.pages[k]}
        if k + 1 < len(self.pages):
            page["paging"] = {
                "cursors": {"after": f"c{k}"},
                "next": f"https://graph.facebook.com/v23.0/x/activities?after=c{k}&access_token=SECRETTOKEN",
            }
        return page


class ActivityCursorTest(BudgetBase):
    def setUp(self):
        super().setUp()
        self.run = ClientRun("9primers", CLIENTS["9primers"], "TOKEN", act="act_1")
        self.run.meta_dir = os.path.join(self.tmp, "meta")
        os.makedirs(self.run.meta_dir)
        self.fake = FakeActivities([[_act_event(2 * k, 20 - k), _act_event(2 * k + 1, 20 - k)] for k in range(5)])
        self.api = self._patch("meta_collect.api_get", side_effect=self.fake)
        self.spath = os.path.join(self.run.meta_dir, mc.ACT_STATE_FILE)
        self.jpath = os.path.join(self.run.meta_dir, "activities.jsonl")

    def ids(self):
        return [e["object_id"] for e in mc.read_jsonl(self.jpath)]

    def test_interrupt_keeps_pages_and_cursor_then_resumes(self):
        self.fake.budget = 3
        with self.assertRaises(mc.OutOfTime):
            mc.collect_activities(self.run)
        self.assertEqual(sorted(self.ids()), ["0", "1", "2", "3"])
        with open(self.spath, encoding="utf-8") as f:
            state_text = f.read()
        self.assertNotIn("TOKEN", state_text)
        self.assertEqual(json.loads(state_text)["after"], "c1")

        # следующий запуск: новое событие наверху, хвост с курсора c1
        self.fake.budget = None
        self.fake.pages[0] = [_act_event(100, 25)] + self.fake.pages[0]
        mc.collect_activities(self.run)
        self.assertIn("c1", self.fake.calls)
        self.assertFalse(os.path.exists(self.spath))
        ids = self.ids()
        self.assertEqual(len(ids), len(set(ids)))
        self.assertEqual(sorted(ids, key=int), ["0", "1", "2", "3", "4", "5", "6", "7", "8", "9", "100"])
        self.assertEqual(self.run.stats["activities"], 7)


class MainBudgetTest(BudgetBase):
    def setUp(self):
        super().setUp()
        self.slow_cost = 1000
        self.out = os.path.join(self.tmp, "out")
        self.status = os.path.join(self.tmp, "inbox_status.txt")
        tok = os.path.join(self.tmp, "tok")
        with open(tok, "w", encoding="utf-8") as f:
            f.write("TOKEN")
        cfgs = {
            "slow": {"act": "act_slow", "observe_only": True, "token_file": tok},
            "fast": {"act": "act_fast", "observe_only": True, "token_file": tok},
        }
        self._patch("meta_collect.CLIENTS", cfgs)
        conf = os.path.join(self.tmp, "config.json")
        with open(conf, "w", encoding="utf-8") as f:
            json.dump({"token_alert_client": "bakery", "clients": cfgs}, f)
        self._patch("meta_collect.CONFIG_FILE", conf)
        self._patch("meta_collect.TOKEN_ALERT_CLIENT", "bakery")
        self._patch("meta_collect.STATUS_TAG", "bakery meta:")
        self._patch("meta_collect.TOKEN_FILE", tok)
        self._patch("meta_collect.OUT_ROOT", self.out)
        self._patch("meta_collect.STATUS_FILE", self.status)
        self._patch("meta_collect.setup_logging")
        self._patch("meta_collect._send", side_effect=self.fake_send)

    def fake_send(self, req):
        url = req.full_url
        if "act_slow" in url:
            self.clock.advance(self.slow_cost)
        if "fields=created_time" in url:
            return 200, {"created_time": "2026-01-01T00:00:00+0000"}, {}
        if "/campaigns" in url:
            return 200, {"data": [{"id": "c1"}]}, {}
        return 200, {"data": []}, {}

    def test_slow_client_partial_fast_client_full_then_clean_run(self):
        with open(self.status, "w", encoding="utf-8") as f:
            f.write("2026-12-22T00:00:00+00:00 bakery meta: meta.token expired — test\n")
        rc = mc.main([])
        self.assertEqual(rc, mc.EXIT_PARTIAL)
        self.assertTrue(os.path.exists(os.path.join(self.out, "fast", "meta", "structure", "campaigns.json")))
        with open(self.status, encoding="utf-8") as f:
            text = f.read()
        self.assertIn("meta collect: не досбрано: slow (", text)
        self.assertIn("activities", text)
        self.assertIn("bakery meta: meta.token expired", text)

        self.slow_cost = 0
        rc = mc.main([])
        self.assertEqual(rc, 0)
        with open(self.status, encoding="utf-8") as f:
            text = f.read()
        self.assertNotIn("meta collect:", text)
        self.assertIn("bakery meta: meta.token expired", text)


class NonChunkedInsightsBudgetTest(BudgetBase):
    def setUp(self):
        super().setUp()
        self.run = ClientRun("coffee", CLIENTS["coffee"], "TOKEN")
        self.run.meta_dir = os.path.join(self.tmp, "meta")
        os.makedirs(self.run.meta_dir)
        self.graph = FakeGraph(created="2026-09-01T00:00:00+0000",
                               rows={d.isoformat(): [_raw_row(d.isoformat())]
                                     for d in mc._days_between(date(2026, 9, 1), TODAY)})
        self.calls_n = 0
        self.budget = None
        self._patch("meta_collect._send", side_effect=self.send)
        self.csv = os.path.join(self.run.meta_dir, "insights", "ad_daily.csv")
        self.marker = os.path.join(self.run.meta_dir, "insights", mc.BACKFILL_FILE)

    def send(self, req):
        self.calls_n += 1
        if self.budget is not None and self.calls_n > self.budget:
            raise mc.OutOfTime("тест: бюджет")
        return self.graph(req)

    def test_first_run_partial_then_backfill_finishes(self):
        self.budget = 2  # created, свежий кусок ок, старый кусок — бюджет
        with self.assertRaises(mc.OutOfTime):
            mc.collect_insights(self.run, TODAY)
        dates = {r["date_start"] for r in mc.read_csv_rows(self.csv)}
        self.assertEqual(min(dates), "2026-11-30")
        self.assertEqual(max(dates), "2026-12-03")
        with open(self.marker, encoding="utf-8") as f:
            self.assertEqual(json.load(f), {"since": "2026-09-01", "until": "2026-11-29"})

        self.budget = None
        mc.collect_insights(self.run, TODAY)
        rows = mc.read_csv_rows(self.csv)
        self.assertEqual(len(rows), 94)
        self.assertEqual(len({r["date_start"] for r in rows}), 94)
        self.assertFalse(os.path.exists(self.marker))


class StageDeadlineTest(BudgetBase):
    def test_structure_unfinished_without_requests(self):
        run = ClientRun("9primers", CLIENTS["9primers"], "TOKEN", act="act_1")
        run.meta_dir = os.path.join(self.tmp, "meta")
        os.makedirs(run.meta_dir)
        send = self._patch("meta_collect._send")
        mc.set_deadline(self.clock.t - 1)
        self.assertIsNone(mc._stage(run, "structure", mc.collect_structure, run))
        self.assertEqual(run.unfinished, ["structure"])
        send.assert_not_called()
        with open(os.path.join(run.meta_dir, "errors.log"), encoding="utf-8") as f:
            self.assertIn("не досбрано", f.read())


class ApiGetOutOfTimeOnPauseTest(BudgetBase):
    def setUp(self):
        super().setUp()
        self.send = self._patch("meta_collect._send")

    def test_high_usage_pause_out_of_time_returns_answer(self):
        self.send.return_value = (200, {"data": [1]}, {"x-app-usage": json.dumps({"call_count": 95})})
        mc.set_deadline(self.clock.t + 50)  # пауза 60 с не влезает
        self.assertEqual(mc.api_get("x", None, "TOK"), {"data": [1]})
        self.assertEqual(self.send.call_count, 1)
        self.sleep.assert_not_called()
        mc.set_deadline(self.clock.t)  # следующий запрос упадёт на check_deadline
        with self.assertRaises(mc.OutOfTime):
            mc.api_get("x", None, "TOK")
        self.assertEqual(self.send.call_count, 1)


class InsightsPartialTest(BudgetBase):
    def setUp(self):
        super().setUp()
        self.run = ClientRun("coffee", CLIENTS["coffee"], "TOKEN")
        self.run.meta_dir = os.path.join(self.tmp, "meta")
        os.makedirs(self.run.meta_dir)
        self._patch("meta_collect.fetch_created_date", return_value="2026-06-01")
        self.csv = os.path.join(self.run.meta_dir, "insights", "ad_daily.csv")
        self.marker = os.path.join(self.run.meta_dir, "insights", mc.BACKFILL_FILE)
        self.calls = []
        self.fetch = self._patch("meta_collect.fetch_insights_chunk", side_effect=self.chunk)
        self.script = {}

    def chunk(self, run, s, u):
        self.calls.append((s, u))
        n = len(self.calls)
        if n in self.script:
            raise self.script[n]
        return [_raw_row(s)]

    def test_failed_fresh_piece_not_saved_on_out_of_time(self):
        # 186 дней = 3 куска: новый (упадёт), средний (ок), старый (бюджет)
        self.script = {1: RuntimeError("сеть"), 3: mc.OutOfTime("тест: бюджет")}
        with self.assertRaises(mc.OutOfTime):
            mc.collect_insights(self.run, TODAY)
        self.assertEqual(len(self.calls), 3)
        self.assertFalse(os.path.exists(self.csv))
        self.assertFalse(os.path.exists(self.marker))

    def test_good_first_run_partial_still_saved_on_out_of_time(self):
        self.script = {3: mc.OutOfTime("тест: бюджет")}
        with self.assertRaises(mc.OutOfTime):
            mc.collect_insights(self.run, TODAY)
        self.assertTrue(os.path.exists(self.csv))
        self.assertTrue(os.path.exists(self.marker))

    def test_empty_csv_with_marker_is_incremental_then_backfill(self):
        os.makedirs(os.path.dirname(self.marker))
        with open(self.marker, "w", encoding="utf-8") as f:
            json.dump({"since": "2026-06-01", "until": "2026-08-29"}, f)
        mc.collect_insights(self.run, TODAY)
        cutoff = (TODAY - timedelta(days=mc.INCREMENT_DAYS)).isoformat()
        self.assertEqual(self.calls, [(cutoff, TODAY.isoformat()), ("2026-06-01", "2026-08-29")])
        self.assertFalse(os.path.exists(self.marker))


class ActivityGraphErrorTest(BudgetBase):
    def setUp(self):
        super().setUp()
        self.run = ClientRun("9primers", CLIENTS["9primers"], "TOKEN", act="act_1")
        self.run.meta_dir = os.path.join(self.tmp, "meta")
        os.makedirs(self.run.meta_dir)
        self.fake = FakeActivities([[_act_event(2 * k, 20 - k), _act_event(2 * k + 1, 20 - k)] for k in range(5)])
        self._patch("meta_collect.api_get", side_effect=self.fake)
        self.spath = os.path.join(self.run.meta_dir, mc.ACT_STATE_FILE)
        self.jpath = os.path.join(self.run.meta_dir, "activities.jsonl")

    def ids(self):
        return [e["object_id"] for e in mc.read_jsonl(self.jpath)]

    def state(self):
        with open(self.spath, encoding="utf-8") as f:
            return json.load(f)

    def interrupt(self):
        self.fake.budget = 3
        with self.assertRaises(mc.OutOfTime):
            mc.collect_activities(self.run)
        self.fake.budget = None
        self.fake.calls = []

    def test_normal_walk_graph_error_keeps_pages_and_cursor(self):
        self.fake.raise_on = ("c1", 1, GraphError("1/None: x", code=1))
        with self.assertRaises(GraphError):
            mc.collect_activities(self.run)
        self.assertEqual(sorted(self.ids(), key=int), ["0", "1", "2", "3"])
        self.assertEqual(self.state()["after"], "c1")

    def test_tail_page_then_graph_error_saves_new_cursor(self):
        self.interrupt()
        self.fake.raise_on = ("c2", 2, GraphError("1/None: x", code=1))
        with self.assertRaises(GraphError):
            mc.collect_activities(self.run)
        self.assertEqual(self.state()["after"], "c2")
        self.assertIn("4", self.ids())

    def test_tail_graph_error_not_rate_drops_rejected_cursor(self):
        self.interrupt()
        before = self.state()
        self.assertEqual(before["after"], "c1")
        self.fake.raise_on = ("c1", 2, GraphError("100/None: bad cursor", code=100))
        with self.assertRaises(GraphError):
            mc.collect_activities(self.run)
        st = self.state()
        self.assertNotIn("after", st)
        self.assertEqual((st["since"], st["until"]), (before["since"], before["until"]))

    def test_tail_rate_limit_keeps_cursor(self):
        self.interrupt()
        self.fake.raise_on = ("c1", 2, GraphError("17/None: limit", code=17))
        with self.assertRaises(GraphError):
            mc.collect_activities(self.run)
        self.assertEqual(self.state()["after"], "c1")


class StageGraphErrorTest(BudgetBase):
    def setUp(self):
        super().setUp()
        self.run = ClientRun("9primers", CLIENTS["9primers"], "TOKEN", act="act_1")
        self.run.meta_dir = os.path.join(self.tmp, "meta")
        os.makedirs(self.run.meta_dir)
        self.errlog = os.path.join(self.run.meta_dir, "errors.log")

    def boom(self, code):
        def fn():
            raise GraphError(f"{code}/None: лимит", code=code)
        return fn

    def test_rate_limit_marks_unfinished_with_prefix(self):
        self.assertIsNone(mc._stage(self.run, "insights", self.boom(80000)))
        self.assertEqual(self.run.unfinished, ["insights"])
        with open(self.errlog, encoding="utf-8") as f:
            self.assertIn("не досбрано: лимит Meta", f.read())

    def test_other_graph_error_not_unfinished(self):
        self.assertIsNone(mc._stage(self.run, "insights", self.boom(100)))
        self.assertEqual(self.run.unfinished, [])
        with open(self.errlog, encoding="utf-8") as f:
            text = f.read()
        self.assertNotIn("не досбрано", text)
        self.assertIn("GraphError", text)


if __name__ == "__main__":
    unittest.main()
