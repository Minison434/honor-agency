"""Сквозные тесты main() с фейковым Meta API (без сети)."""

import contextlib
import io
import json
import os
import subprocess
import tempfile
import unittest
import urllib.parse
from unittest import mock
from datetime import datetime, timezone

from metaguard import main as M

TOKEN = "TOK-SECRET-424242"
NOW = datetime(2026, 12, 21, 1, 0, tzinfo=timezone.utc)  # в LA это 20.12
PERIOD_BY_RANGE = {
    ("2026-12-20", "2026-12-20"): "today",
    ("2026-12-19", "2026-12-19"): "yesterday",
    ("2026-12-13", "2026-12-19"): "last7",
    ("2026-12-06", "2026-12-12"): "prev7",
}
LEVELS = ("account", "campaign", "adset", "ad")


class FakeResp:
    def __init__(self, raw):
        self._raw = raw

    def read(self):
        return self._raw


class FakeMeta:
    """Фейковый opener: маршрутизация по пути и параметрам URL."""

    def __init__(self):
        self.calls = []
        self.accounts = {}
        self.pixel_stats = {}
        self.hook = None
        self.leak = False

    def __call__(self, req, timeout):
        url = urllib.parse.urlsplit(req.full_url)
        parts = url.path.strip("/").split("/")
        path = "/".join(parts[1:])
        params = {k: v[0] for k, v in urllib.parse.parse_qs(url.query).items()}
        self.calls.append((req.get_method(), path, params))
        body = self._route(path, params)
        return FakeResp(json.dumps(body, ensure_ascii=False).encode("utf-8"))

    def _page(self, rows, params):
        if "after" in params:
            return {"data": []}
        page = {"data": list(rows or [])}
        if self.leak:
            page["paging"] = {"cursors": {"after": "AFTER1"},
                              "next": f"https://graph.facebook.com/v23.0/x?access_token={TOKEN}"}
        return page

    def _route(self, path, params):
        if self.hook is not None:
            err = self.hook(path, params)
            if err is not None:
                return {"error": err}
        act, _, rest = path.partition("/")
        if not act.startswith("act_"):
            return self._page(self.pixel_stats.get(act), params)
        acc = self.accounts.get(act)
        if acc is None:
            return {"error": {"code": 100, "message": "unknown"}}
        if rest == "":
            return acc["info"]
        if rest == "campaigns":
            return self._page(acc["campaigns"], params)
        if rest == "adsets":
            return self._page(acc["adsets"], params)
        if rest == "adspixels":
            return self._page([{"id": pid} for pid in acc.get("adspixels", [])], params)
        if rest == "ads":
            if "DISAPPROVED" in params.get("effective_status", ""):
                return self._page(acc["bad_ads"], params)
            return self._page(acc["ads"], params)
        if rest == "insights":
            if "breakdowns" in params and "time_increment" in params:
                return self._page(acc.get("age_daily"), params)
            if "time_increment" in params:
                return self._page(acc["daily"].get(params["level"]), params)
            if "breakdowns" in params:
                return self._page(acc["breakdowns"].get(params["breakdowns"]), params)
            tr = json.loads(params["time_range"])
            period = PERIOD_BY_RANGE[(tr["since"], tr["until"])]
            return self._page(acc["insights"][period].get(params["level"]), params)
        return {"error": {"code": 100, "message": "route"}}


def make_account(adset_id="as1", age_max=40, results=12, spend_last7=350.0, prev_spend=280.0,
                 currency="USD", tz="America/Los_Angeles", goal="CONVERSATIONS", promoted=None,
                 countries=("UA",)):
    adset = {
        "id": adset_id, "name": "Группа 1", "campaign_id": "c1", "effective_status": "ACTIVE",
        "optimization_goal": goal, "daily_budget": "5000", "destination_type": "MESSENGER",
        "promoted_object": promoted or {},
        "targeting": {"age_min": 18, "age_max": age_max,
                      "geo_locations": {"countries": list(countries)},
                      "publisher_platforms": ["instagram"]},
    }
    adset_rows = [{"adset_id": adset_id, "adset_name": "Группа 1", "spend": str(spend_last7),
                   "impressions": "500",
                   "actions": [{"action_type": "onsite_conversion.messaging_conversation_started_7d",
                                "value": str(results)}]}]
    insights = {}
    for period, spend in (("yesterday", 40.0), ("last7", spend_last7), ("prev7", prev_spend), ("today", 12.0)):
        insights[period] = {
            "account": [{"spend": str(spend), "impressions": "1000", "actions": []}],
            "campaign": [{"campaign_id": "c1", "campaign_name": "Камп", "spend": str(spend),
                          "impressions": "1000", "actions": []}],
            "adset": adset_rows if period == "last7" else [{"adset_id": adset_id, "spend": str(spend),
                                                            "impressions": "10", "actions": []}],
            "ad": [],
        }
    pix = [promoted["pixel_id"]] if promoted and promoted.get("pixel_id") else []
    return {
        "adspixels": pix,
        "info": {"name": "Кабинет", "currency": currency, "timezone_name": tz, "account_status": 1},
        "campaigns": [{"id": "c1", "name": "Камп", "effective_status": "ACTIVE", "daily_budget": "5000",
                       "objective": "OUTCOME_ENGAGEMENT"}],
        "adsets": [adset], "ads": [], "bad_ads": [],
        "insights": insights,
        "daily": {"account": [], "adset": []},
        "age_daily": [],
        "breakdowns": {
            "age": [{"adset_id": adset_id, "age": "18-24", "spend": "100", "impressions": "1"}],
            "country": [{"adset_id": adset_id, "country": "UA", "spend": "350", "impressions": "1"}],
            "publisher_platform,platform_position": [
                {"adset_id": adset_id, "publisher_platform": "instagram", "platform_position": "stream",
                 "spend": "350", "impressions": "1"}],
        },
    }


class RunCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = self._tmp.name
        self.token_path = os.path.join(self.dir, "meta.token")
        with open(self.token_path, "w", encoding="utf-8") as f:
            f.write(TOKEN + "\n")
        self.out = os.path.join(self.dir, "out")
        self.fake = FakeMeta()

    def tearDown(self):
        self._tmp.cleanup()

    def write_config(self, accounts, api="v23.0"):
        cfg = {"api_version": api, "accounts": accounts}
        path = os.path.join(self.dir, "config.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False)
        return path

    def acc(self, key, act, currency="USD", mode="full", timezone_cfg=None, etalons=None):
        return {"key": key, "id": act, "currency": currency, "timezone": timezone_cfg,
                "mode": mode, "etalons": etalons or {}}

    def run_main(self, cfg_path, now=NOW, out=None):
        out_buf, err_buf = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out_buf), contextlib.redirect_stderr(err_buf):
            code = M.main(["--config", cfg_path, "--token", self.token_path,
                           "--out", out or self.out],
                          opener=self.fake, now=now, sleep=lambda s: None)
        return code, out_buf.getvalue(), err_buf.getvalue()

    def day_dir(self, now=NOW):
        return os.path.join(self.out, now.strftime("%Y-%m-%d"))

    def load(self, name, now=NOW):
        with open(os.path.join(self.day_dir(now), name), encoding="utf-8") as f:
            return json.load(f)

    def text(self, name, now=NOW):
        with open(os.path.join(self.day_dir(now), name), encoding="utf-8") as f:
            return f.read()


class TokenAndGetTest(RunCase):
    def test_token_absent_everywhere_even_in_paging_and_errors(self):
        self.fake.accounts["act_A"] = make_account()
        self.fake.accounts["act_B"] = make_account(adset_id="as2")
        self.fake.leak = True

        def hook(path, params):
            if path == "act_B/campaigns":
                return {"code": 190, "message": f"Invalid OAuth access token {TOKEN}"}
            return None
        self.fake.hook = hook
        cfg = self.write_config([self.acc("a", "act_A"), self.acc("b", "act_B")])
        code, out, err = self.run_main(cfg)
        self.assertEqual(code, 1)
        self.assertNotIn(TOKEN, out)
        self.assertNotIn(TOKEN, err)
        for root, _, files in os.walk(self.out):
            for name in files:
                with open(os.path.join(root, name), encoding="utf-8") as f:
                    self.assertNotIn(TOKEN, f.read(), name)
        self.assertNotIn(TOKEN, json.dumps(self.fake.calls))  # в запросах токена нет в URL
        self.assertIn("***", self.text("guard.json") + self.text("metrics.json"))

    def test_all_requests_are_get(self):
        self.fake.accounts["act_A"] = make_account()
        cfg = self.write_config([self.acc("a", "act_A")])
        code, _, _ = self.run_main(cfg)
        self.assertEqual(code, 0)
        self.assertTrue(self.fake.calls)
        self.assertTrue(all(method == "GET" for method, _, _ in self.fake.calls))

    def test_stdout_is_one_line_with_folder_and_counts(self):
        self.fake.accounts["act_A"] = make_account()
        cfg = self.write_config([self.acc("a", "act_A")])
        _, out, _ = self.run_main(cfg)
        self.assertEqual(len(out.strip().splitlines()), 1)
        self.assertIn("2026-12-21", out)
        self.assertIn("тревог:", out)


class FailureTest(RunCase):
    def test_one_account_190_others_collected_code_1(self):
        self.fake.accounts["act_A"] = make_account()
        self.fake.accounts["act_B"] = make_account(adset_id="as2")

        def hook(path, params):
            if path == "act_B":
                return {"code": 190, "message": "token expired"}
            return None
        self.fake.hook = hook
        cfg = self.write_config([self.acc("a", "act_A"), self.acc("b", "act_B")])
        code, _, _ = self.run_main(cfg)
        self.assertEqual(code, 1)
        metrics = self.load("metrics.json")
        self.assertEqual(metrics["accounts"]["b"]["errors"][0]["section"], "account")
        self.assertEqual(metrics["accounts"]["a"]["errors"], [])
        self.assertTrue(metrics["accounts"]["a"]["adsets"])
        self.assertIsInstance(metrics["accounts"]["a"]["adsets"], list)
        snap = self.load("snapshot.json")
        self.assertIn("a", snap["accounts"])
        self.assertNotIn("b", snap["accounts"])
        svodka = self.text("svodka.md")
        self.assertIn("ТРЕВОГА: кабинет не снят", svodka)

    def test_rate_limit_skips_rest_of_this_account_only(self):
        self.fake.accounts["act_A"] = make_account()
        self.fake.accounts["act_B"] = make_account(adset_id="as2")

        def hook(path, params):
            if path == "act_A/campaigns":
                return {"code": 17, "message": "User request limit reached"}
            return None
        self.fake.hook = hook
        cfg = self.write_config([self.acc("a", "act_A"), self.acc("b", "act_B")])
        code, _, _ = self.run_main(cfg)
        self.assertEqual(code, 1)
        a_calls = [p for _, p, _ in self.fake.calls if p.startswith("act_A/")]
        self.assertTrue(a_calls)
        self.assertTrue(all(p == "act_A/campaigns" for p in a_calls))
        metrics = self.load("metrics.json")
        msgs = [e["message"] for e in metrics["accounts"]["a"]["errors"]]
        self.assertIn("User request limit reached", msgs)
        self.assertIn(M.LIMIT_MSG if hasattr(M, "LIMIT_MSG") else "пропущено из-за лимита Meta", msgs)
        self.assertEqual(metrics["accounts"]["a"]["adsets"], "нет данных")
        self.assertTrue(metrics["accounts"]["b"]["adsets"])
        self.assertEqual(metrics["accounts"]["b"]["errors"], [])


class EmptyAndConfigTest(RunCase):
    def test_empty_responses_are_no_data_not_zero(self):
        acc = make_account(results=0, spend_last7=0)
        for period in acc["insights"]:
            for lv in LEVELS:
                acc["insights"][period][lv] = []
        self.fake.accounts["act_A"] = acc
        cfg = self.write_config([self.acc("a", "act_A")])
        code, _, _ = self.run_main(cfg)
        self.assertEqual(code, 0)
        metrics = self.load("metrics.json")
        self.assertEqual(metrics["accounts"]["a"]["periods"]["last7"]["levels"]["account"], "нет данных")
        svodka = self.text("svodka.md")
        self.assertIn("Расход 13.12.2026–19.12.2026: нет данных", svodka)
        self.assertIn("Результаты за 13.12.2026–19.12.2026: нет данных.", svodka)
        self.assertIn("Сегодня 20.12.2026 (неполный день): нет данных.", svodka)

    def test_currency_and_timezone_mismatch_alarm(self):
        self.fake.accounts["act_A"] = make_account(currency="USD", tz="America/Los_Angeles")
        cfg = self.write_config([self.acc("a", "act_A", currency="EUR", timezone_cfg="Europe/Kyiv")])
        self.run_main(cfg)
        recs = [f for f in self.load("guard.json")["findings"] if f["check"] == "config"]
        sevs = {f["severity"] for f in recs}
        self.assertEqual(sevs, {"alarm"})
        self.assertEqual(len(recs), 2)

    def test_timezone_null_gives_info(self):
        self.fake.accounts["act_A"] = make_account()
        cfg = self.write_config([self.acc("a", "act_A")])
        self.run_main(cfg)
        recs = [f for f in self.load("guard.json")["findings"] if f["check"] == "config"]
        self.assertEqual([f["severity"] for f in recs], ["info"])
        self.assertIn("America/Los_Angeles", recs[0]["fact"])

    def test_dates_use_cabinet_timezone(self):
        self.fake.accounts["act_A"] = make_account()
        cfg = self.write_config([self.acc("a", "act_A")])
        self.run_main(cfg)
        m = self.load("metrics.json")["accounts"]["a"]
        self.assertEqual(m["periods"]["today"]["since"], "2026-12-20")
        self.assertEqual(m["periods"]["today"]["partial"], True)
        self.assertEqual(m["periods"]["last7"]["since"], "2026-12-13")

    def test_config_error_returns_2(self):
        bad = os.path.join(self.dir, "bad.json")
        with open(bad, "w", encoding="utf-8") as f:
            f.write("{not json")
        code, out, err = self.run_main(bad)
        self.assertEqual(code, 2)
        self.assertTrue(err.strip())


class TimezoneAliasTest(RunCase):
    def test_old_meta_name_matches_new_config_name(self):
        self.fake.accounts["act_A"] = make_account(tz="Europe/Kiev")
        cfg = self.write_config([self.acc("a", "act_A", timezone_cfg="Europe/Kyiv")])
        self.run_main(cfg)
        recs = [f for f in self.load("guard.json")["findings"] if f["check"] == "config"]
        self.assertEqual(recs, [])
        m = self.load("metrics.json")["accounts"]["a"]
        self.assertEqual(m["timezone"], "Europe/Kiev")

    def test_unknown_timezone_does_not_drop_account(self):
        # 20.12 20:00 UTC = 20.12 12:00 в LA: фикстура Meta знает только даты LA
        now = datetime(2026, 12, 20, 20, 0, tzinfo=timezone.utc)
        self.fake.accounts["act_A"] = make_account(tz="Mars/Base")
        cfg = self.write_config([self.acc("a", "act_A", timezone_cfg="Mars/Base")])
        code, _, _ = self.run_main(cfg, now=now)
        self.assertEqual(code, 0)
        recs = [f for f in self.load("guard.json", now=now)["findings"] if f["check"] == "config"]
        self.assertEqual([f["severity"] for f in recs], ["warn"])
        self.assertIn("пояс кабинета Mars/Base неизвестен, даты посчитаны по UTC", recs[0]["fact"])
        m = self.load("metrics.json", now=now)["accounts"]["a"]
        self.assertEqual(m["periods"]["today"]["since"], "2026-12-20")
        self.assertFalse([e for e in m["errors"] if e["section"] == "account"])


class SecondDayTest(RunCase):
    def test_settings_change_seen_reorder_not(self):
        day1 = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)
        self.fake.accounts["act_A"] = make_account(age_max=40, countries=("UA", "PL"))
        cfg = self.write_config([self.acc("a", "act_A")])
        self.run_main(cfg, now=day1, out=self.out)
        self.assertEqual(self.run_main(cfg, now=day1, out=self.out)[0], 0)
        first = [f for f in self.load("guard.json", now=day1)["findings"] if f["check"] == "settings_changed"]
        self.assertEqual([f["severity"] for f in first], ["info"])

        self.fake.accounts["act_A"] = make_account(age_max=45, countries=("PL", "UA"))
        self.run_main(cfg, now=NOW, out=self.out)
        second = [f for f in self.load("guard.json")["findings"] if f["check"] == "settings_changed"]
        self.assertEqual(len(second), 1)
        self.assertIn("age_max", second[0]["fact"])
        self.assertIn("40", second[0]["fact"])
        self.assertIn("45", second[0]["fact"])


class SvodkaTest(RunCase):
    def test_svodka_lines_count_currency_dates_no_advice(self):
        self.fake.accounts["act_A"] = make_account(results=12, spend_last7=350.0, prev_spend=280.0)
        self.fake.accounts["act_B"] = make_account(adset_id="as2", currency="EUR")
        self.fake.accounts["act_C"] = make_account(adset_id="as3")

        def hook(path, params):
            if path == "act_C":
                return {"code": 190, "message": "bad"}
            return None
        self.fake.hook = hook
        cfg = self.write_config([
            self.acc("a", "act_A"), self.acc("b", "act_B", currency="EUR", mode="observe"),
            self.acc("c", "act_C")])
        self.run_main(cfg)
        svodka = self.text("svodka.md")
        self.assertTrue(svodka.startswith("# Сводка по кабинетам, снято 21.12.2026 01:00 UTC"))
        blocks = svodka.split("\n## ")
        self.assertEqual(len(blocks), 4)
        for block in blocks[1:]:
            lines = [ln for ln in block.splitlines() if ln.startswith("- ")]
            self.assertTrue(3 <= len(lines) <= 6, block)
        self.assertIn("## a — USD — чинить нам", svodka)
        self.assertIn("## b — EUR — сообщить владельцу", svodka)
        self.assertIn("Расход 13.12.2026–19.12.2026: 350.00 USD (прошлые 7 дней 06.12.2026–12.12.2026: 280.00 USD, +25.0%). Вчера 19.12.2026: 40.00 USD.", svodka)
        self.assertIn("Результаты за 13.12.2026–19.12.2026 по счётчику Meta: переписки 12 (цена 29.17 USD).", svodka)
        self.assertIn("Сегодня 20.12.2026 (неполный день): 12.00 USD.", svodka)
        self.assertNotIn("выключ", svodka.lower())
        self.assertNotIn("отключ", svodka.lower())
        c_block = svodka.split("## c —")[1]
        self.assertIn("- ТРЕВОГА: кабинет не снят:", c_block)

    def test_zero_results_no_price(self):
        self.fake.accounts["act_A"] = make_account(results=0)
        cfg = self.write_config([self.acc("a", "act_A")])
        self.run_main(cfg)
        svodka = self.text("svodka.md")
        self.assertIn("переписки 0 (цена не считается)", svodka)

    def test_results_by_adset_pure(self):
        from metaguard import report as R
        bundle = {"adsets": [{"id": "x", "name": "n", "effective_status": "ACTIVE",
                              "optimization_goal": "OFFSITE_CONVERSIONS",
                              "promoted_object": {"custom_event_type": "PURCHASE", "pixel_id": "p"}}],
                  "insights": {"last7": {"adset": [{"adset_id": "x", "spend": "10",
                                                    "actions": [{"action_type": "offsite_conversion.fb_pixel_purchase",
                                                                 "value": "2"}]}]}}}
        res = R.results_by_adset(bundle)
        self.assertEqual(res[0]["label"], "покупки с пикселя")
        self.assertEqual(res[0]["results"], 2)
        self.assertEqual(res[0]["cost"], 5)
        bundle["adsets"][0]["optimization_goal"] = "UNKNOWN_GOAL"
        self.assertIsNone(R.results_by_adset(bundle)[0]["results"])


class PixelAndBudgetTest(RunCase):
    def test_pixel_stats_summed_and_budget_amount(self):
        acc = make_account(goal="OFFSITE_CONVERSIONS", promoted={"pixel_id": "px1", "custom_event_type": "LEAD"})
        self.fake.accounts["act_A"] = acc
        self.fake.pixel_stats["px1"] = [
            {"data": [{"value": "Lead", "count": "2"}, {"value": "PageView", "count": 5}]},
            {"data": [{"value": "Lead", "count": 1}]},
        ]
        cfg = self.write_config([self.acc("a", "act_A")])
        self.run_main(cfg)
        m = self.load("metrics.json")["accounts"]["a"]
        self.assertEqual(m["pixel_events"]["px1"], {"Lead": 3, "PageView": 5})
        self.assertEqual(m["adsets"][0]["daily_budget_amount"], 50.0)
        self.assertIsNone(m["adsets"][0]["lifetime_budget_amount"])
        self.assertNotIn("creative", (m["ads"] if isinstance(m["ads"], list) and m["ads"] else [{}])[0])

    def test_pixel_error_gives_none_no_data(self):
        acc = make_account(goal="OFFSITE_CONVERSIONS", promoted={"pixel_id": "px2", "custom_event_type": "LEAD"})
        self.fake.accounts["act_A"] = acc

        def hook(path, params):
            if path == "px2/stats":
                return {"code": 100, "message": "no"}
            return None
        self.fake.hook = hook
        cfg = self.write_config([self.acc("a", "act_A")])
        self.run_main(cfg)
        m = self.load("metrics.json")["accounts"]["a"]
        self.assertEqual(m["pixel_events"]["px2"], "нет данных")


class UncheckedNoteAndOrderTest(RunCase):
    def _unchecked_account(self):
        acc = make_account(goal="OFFSITE_CONVERSIONS", promoted={"pixel_id": "p1", "custom_event_type": "OTHER"})
        acc["ads"] = [{"id": "ad1", "name": "Объявление", "adset_id": "as1", "campaign_id": "c1",
                       "effective_status": "ACTIVE", "creative": {"object_story_spec": {}}, "issues_info": []}]
        return acc

    def test_svodka_unchecked_note_and_block_size(self):
        self.fake.accounts["act_A"] = self._unchecked_account()
        cfg = self.write_config([self.acc("a", "act_A")])
        self.run_main(cfg)
        svodka = self.text("svodka.md")
        block = svodka.split("## a —")[1]
        self.assertIn("Не проверено: неизвестно: автоулучшения", block)
        self.assertIn("событие не сопоставлено, не проверено (тип: OTHER) (групп: 1)", block)
        bullets = [ln for ln in block.split("\n") if ln.startswith("- ")]
        self.assertTrue(3 <= len(bullets) <= 6, bullets)

    def test_daily_four_levels_in_order(self):
        self.fake.accounts["act_A"] = make_account()
        cfg = self.write_config([self.acc("a", "act_A")])
        self.run_main(cfg)
        daily_levels = [params["level"] for _, p, params in self.fake.calls
                        if p == "act_A/insights" and "time_increment" in params and "breakdowns" not in params]
        self.assertEqual(daily_levels, ["account", "campaign", "adset", "ad"])
        metrics = self.load("metrics.json")
        self.assertEqual(list(metrics["accounts"]["a"]["daily"]), ["account", "campaign", "adset", "ad"])

    def test_age_daily_request_sent_per_day(self):
        self.fake.accounts["act_A"] = make_account()
        cfg = self.write_config([self.acc("a", "act_A")])
        self.run_main(cfg)
        per_day = [params for _, p, params in self.fake.calls
                   if p == "act_A/insights" and params.get("breakdowns") == "age"]
        self.assertEqual(len(per_day), 2)
        day = [params for params in per_day if "time_increment" in params]
        self.assertEqual(len(day), 1)
        self.assertEqual(day[0]["level"], "adset")
        self.assertEqual(day[0]["time_increment"], "1")

    def test_rate_limit_on_ad_level_keeps_earlier_sections(self):
        self.fake.accounts["act_A"] = make_account()

        def hook(path, params):
            if path == "act_A/insights" and params.get("level") == "ad":
                return {"code": 17, "message": "User request limit reached"}
            return None
        self.fake.hook = hook
        cfg = self.write_config([self.acc("a", "act_A")])
        code, _, _ = self.run_main(cfg)
        self.assertEqual(code, 1)
        metrics = self.load("metrics.json")
        a = metrics["accounts"]["a"]
        self.assertIsInstance(a["adsets"], list)
        self.assertIsInstance(a["breakdowns"]["age"], list)
        self.assertIsInstance(a["breakdowns"]["country"], list)
        self.assertEqual(sorted(a["daily"]), sorted(["account", "campaign", "adset", "ad"]))
        self.assertEqual(a["daily"]["ad"], "нет данных")
        msgs = [e["message"] for e in a["errors"]]
        self.assertIn("User request limit reached", msgs)
        calls = [(p, params) for _, p, params in self.fake.calls if p.startswith("act_A/")]
        bd_idx = next(i for i, (_, prm) in enumerate(calls) if "breakdowns" in prm)
        ad_idx = next(i for i, (_, prm) in enumerate(calls) if prm.get("level") == "ad")
        self.assertLess(bd_idx, ad_idx)


class SignalPriorityTest(unittest.TestCase):
    def _f(self, check, sev="alarm", obj="Кабинет", fact="факт"):
        return {"check": check, "severity": sev, "object_name": obj, "object_type": "account", "fact": fact}

    def test_pixel_alarm_in_first_three_and_hidden_named(self):
        from metaguard import report as R
        findings = [
            self._f("spend_change", fact="скачок"),
            self._f("no_impressions", fact="нет показов"),
            self._f("pixel_no_events", fact="пиксель молчит."),
            self._f("disapproved", fact="отклонено"),
            self._f("advantage", fact="advantage"),
            self._f("outside_geo", fact="гео"),
            self._f("collect", fact="сбор упал"),
            self._f("audience_network", sev="warn", fact="AN"),
        ]
        lines = R._signal_lines(findings, "a")
        self.assertEqual(len(lines), 3)
        self.assertTrue(lines[0].startswith("ТРЕВОГА: ошибка сбора"), lines[0])
        self.assertTrue(lines[1].startswith("ТРЕВОГА: пиксель: нет нужных событий"), lines[1])
        self.assertTrue(lines[2].startswith("ТРЕВОГА: отклонённые объявления"), lines[2])
        self.assertIn("; ещё: advantage+ аудитория, гео вне эталона, резкое изменение расхода, нет показов, Audience Network (см. guard.json)", lines[2])
        self.assertNotIn("ещё видов", "".join(lines))
        self.assertNotIn("ВНИМАНИЕ", "".join(lines[:3]))

    def test_no_repeated_hidden_names_and_period_before_unchecked(self):
        from metaguard import report as R
        findings = [self._f("collect"), self._f("config"), self._f("disapproved"),
                    self._f("spend_change", obj="A"), self._f("spend_change", obj="B"),
                    self._f("spend_change", sev="warn"),
                    {"check": "pixel_no_events", "severity": "info", "object_name": "g",
                     "object_type": "adset", "fact": "событие не сопоставлено"}]
        lines = R._signal_lines(findings, "a")
        self.assertIn("; ещё: резкое изменение расхода (см. guard.json). Не проверено: ", lines[2])
        self.assertEqual(lines[2].count("резкое изменение расхода"), 1)
        self.assertEqual(lines[2].count("; ещё:"), 1)

    def test_alarm_before_warn_and_collect_first(self):
        from metaguard import report as R
        findings = [self._f("advantage", sev="warn"), self._f("spend_change"),
                    self._f("collect", sev="warn")]
        lines = R._signal_lines(findings, "a")
        self.assertTrue(lines[0].startswith("ВНИМАНИЕ: ошибка сбора"), lines[0])
        self.assertTrue(lines[1].startswith("ТРЕВОГА: резкое изменение"), lines[1])
        self.assertTrue(lines[2].startswith("ВНИМАНИЕ: advantage+"), lines[2])


class AfterRunTest(RunCase):
    ARGV = ["/usr/bin/python3", "/opt/honor/honor-bridge/run.py",
            "--config", "/opt/honor/honor-bridge/config.json"]
    FORMAT_MSG = "after_run: неверный формат, пропущен"

    def _ok_cfg(self, extra=None):
        self.fake.accounts["act_A"] = make_account()
        cfg = {"api_version": "v23.0", "accounts": [self.acc("a", "act_A")]}
        cfg.update(extra or {})
        path = os.path.join(self.dir, "config.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False)
        return path

    def _failing_cfg(self, extra=None):
        self.fake.accounts["act_A"] = make_account()
        self.fake.accounts["act_B"] = make_account(adset_id="as2")

        def hook(path, params):
            if path == "act_B/campaigns":
                return {"code": 190, "message": "bad token"}
            return None
        self.fake.hook = hook
        cfg = {"api_version": "v23.0",
               "accounts": [self.acc("a", "act_A"), self.acc("b", "act_B")]}
        cfg.update(extra or {})
        path = os.path.join(self.dir, "config.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False)
        return path

    def test_hook_runs_with_argv_timeout_and_devnull_stdin(self):
        cfg = self._ok_cfg({"after_run": self.ARGV})
        with mock.patch("metaguard.main.subprocess.run", return_value=mock.Mock(returncode=0)) as run:
            code, out, err = self.run_main(cfg)
        self.assertEqual(code, 0)
        run.assert_called_once_with(self.ARGV, timeout=120, stdin=subprocess.DEVNULL)
        self.assertNotIn("after_run", err)
        self.assertEqual(len(out.strip().splitlines()), 1)

    def test_hook_runs_after_code_1(self):
        cfg = self._failing_cfg({"after_run": self.ARGV})
        with mock.patch("metaguard.main.subprocess.run", return_value=mock.Mock(returncode=0)) as run:
            code, _, _ = self.run_main(cfg)
        self.assertEqual(code, 1)
        run.assert_called_once_with(self.ARGV, timeout=120, stdin=subprocess.DEVNULL)

    def test_hook_errors_keep_exit_code_and_show_one_line(self):
        cases = [
            (mock.Mock(returncode=3), "after_run: код 3"),
            (subprocess.TimeoutExpired(self.ARGV, 120), "after_run: TimeoutExpired"),
            (FileNotFoundError("run.py"), "after_run: FileNotFoundError"),
        ]
        for effect, want in cases:
            with self.subTest(want=want):
                cfg = self._ok_cfg({"after_run": self.ARGV})
                kw = {"side_effect": effect} if isinstance(effect, BaseException) else {"return_value": effect}
                with mock.patch("metaguard.main.subprocess.run", **kw):
                    code, out, err = self.run_main(cfg)
                self.assertEqual(code, 0)
                self.assertIn(want, err)
                self.assertNotIn(TOKEN, err)
                self.assertEqual(len(out.strip().splitlines()), 1)
                self.assertTrue(os.path.exists(os.path.join(self.day_dir(), "guard.json")))

    def test_hook_error_on_code_1_keeps_1(self):
        cfg = self._failing_cfg({"after_run": self.ARGV})
        with mock.patch("metaguard.main.subprocess.run", side_effect=FileNotFoundError("x")):
            code, _, err = self.run_main(cfg)
        self.assertEqual(code, 1)
        self.assertIn("after_run: FileNotFoundError", err)

    def test_invalid_format_skipped_report_done(self):
        bad_values = ["/usr/bin/python3", [], ["/usr/bin/python3", ""], [1, 2], None]
        for i, bad in enumerate(bad_values):
            with self.subTest(bad=bad):
                self.out = os.path.join(self.dir, f"out{i}")
                cfg = self._ok_cfg({"after_run": bad})
                with mock.patch("metaguard.main.subprocess.run") as run:
                    code, out, err = self.run_main(cfg)
                self.assertEqual(code, 0)
                run.assert_not_called()
                self.assertIn(self.FORMAT_MSG, err)
                self.assertTrue(os.path.exists(os.path.join(self.day_dir(), "guard.json")))
                self.assertEqual(len(out.strip().splitlines()), 1)

    def test_no_key_no_subprocess(self):
        cfg = self._ok_cfg()
        with mock.patch("metaguard.main.subprocess.run") as run:
            code, _, err = self.run_main(cfg)
        self.assertEqual(code, 0)
        run.assert_not_called()
        self.assertNotIn("after_run", err)

    def test_code_2_does_not_run_hook(self):
        self.fake.accounts["act_A"] = make_account()
        acc = self.acc("a", "act_A")
        acc["watch_only"] = "yes"
        cfg = os.path.join(self.dir, "config.json")
        with open(cfg, "w", encoding="utf-8") as f:
            json.dump({"api_version": "v23.0", "accounts": [acc], "after_run": self.ARGV}, f)
        with mock.patch("metaguard.main.subprocess.run") as run:
            code, _, err = self.run_main(cfg)
        self.assertEqual(code, 2)
        run.assert_not_called()
        self.assertNotIn("after_run", err)


class ProjectFilesTest(unittest.TestCase):
    ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

    def test_config_json_six_accounts(self):
        with open(os.path.join(self.ROOT, "config.example.json"), encoding="utf-8") as f:
            cfg = json.load(f)
        self.assertEqual(cfg["api_version"], "v23.0")
        accs = {a["key"]: a for a in cfg["accounts"]}
        self.assertEqual(len(accs), 6)
        self.assertEqual(accs["stretch"]["id"], "act_000000000000001")
        self.assertEqual(accs["stretch"]["mode"], "full")
        self.assertEqual(accs["coffee"]["mode"], "full")
        self.assertEqual(accs["coffee"]["currency"], "USD")
        self.assertEqual(accs["school"]["currency"], "EUR")
        self.assertEqual(accs["bakery"]["currency"], "UAH")
        self.assertEqual(accs["9primers"]["currency"], "EUR")
        for k in ("bikes", "school", "bakery", "9primers"):
            self.assertEqual(accs[k]["mode"], "observe")
        for a in accs.values():
            self.assertIsNone(a["timezone"])
            self.assertEqual(a["etalons"], {})

    def test_systemd_timer_and_service(self):
        with open(os.path.join(self.ROOT, "systemd", "metaguard.timer"), encoding="utf-8") as f:
            timer = f.read()
        with open(os.path.join(self.ROOT, "systemd", "metaguard.service"), encoding="utf-8") as f:
            svc = f.read()
        self.assertIn("OnCalendar=*-*-* 07:00:00 UTC", timer)
        self.assertIn("Persistent=true", timer)
        self.assertIn("Unit=metaguard.service", timer)
        self.assertIn("User=honor", svc)
        self.assertIn("Group=honor", svc)


class PixelWatchRunTest(RunCase):
    def _acc(self, pixels, events, watch=None):
        acc = make_account(goal="OFFSITE_CONVERSIONS", promoted={"pixel_id": "px1", "custom_event_type": "LEAD"})
        acc["ads"] = []
        acc["adspixels"] = pixels
        self.fake.accounts["act_A"] = acc
        self.fake.pixel_stats["px1"] = [{"data": [{"value": k, "count": v} for k, v in events.items()]}]
        cfg_acc = self.acc("a", "act_A")
        if watch is not None:
            cfg_acc["watch_only"] = watch
        return self.write_config([cfg_acc])

    def test_foreign_pixel_warn_and_watch_only_action(self):
        cfg = self._acc(["other"], {"PageView": 5, "Purchase": 2}, watch=True)
        code, _, _ = self.run_main(cfg)
        self.assertEqual(code, 0)
        svodka = self.text("svodka.md")
        self.assertIn("## a — USD — только наблюдаем", svodka)
        self.assertIn("ВНИМАНИЕ: пиксель: нет нужных событий (1)", svodka)
        self.assertNotIn("ТРЕВОГА: пиксель", svodka)
        finds = [f for f in self.load("guard.json")["findings"] if f["check"] == "pixel_no_events"]
        self.assertEqual(len(finds), 1)
        self.assertEqual(finds[0]["severity"], "warn")
        self.assertEqual(finds[0]["action"], "только наблюдаем")
        self.assertIn("пиксель не из списка пикселей кабинета", finds[0]["fact"])

    def test_own_pixel_other_conversions_info_only(self):
        cfg = self._acc(["px1"], {"PageView": 5, "Purchase": 2})
        self.run_main(cfg)
        svodka = self.text("svodka.md")
        self.assertNotIn("пиксель: нет нужных событий", svodka)
        finds = [f for f in self.load("guard.json")["findings"] if f["check"] == "pixel_no_events"]
        self.assertEqual([f["severity"] for f in finds], ["info"])

    def test_account_pixels_error_goes_to_errors(self):
        self.fake.accounts["act_A"] = make_account()

        def hook(path, params):
            if path == "act_A/adspixels":
                return {"code": 100, "message": "no pixels"}
            return None
        self.fake.hook = hook
        cfg = self.write_config([self.acc("a", "act_A")])
        code, _, _ = self.run_main(cfg)
        self.assertEqual(code, 1)
        m = self.load("metrics.json")["accounts"]["a"]
        self.assertIn("account_pixels", [e["section"] for e in m["errors"]])

    def test_watch_only_must_be_bool(self):
        self.fake.accounts["act_A"] = make_account()
        cfg_acc = self.acc("a", "act_A")
        cfg_acc["watch_only"] = "yes"
        code, _, err = self.run_main(self.write_config([cfg_acc]))
        self.assertEqual(code, 2)
        self.assertIn("watch_only", err)


class ConfigWatchOnlyTest(unittest.TestCase):
    def test_watch_only_exactly_three(self):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(root, "config.example.json"), encoding="utf-8") as f:
            accs = {a["key"]: a for a in json.load(f)["accounts"]}
        watch = sorted(k for k, a in accs.items() if a.get("watch_only") is True)
        self.assertEqual(watch, ["9primers", "bakery", "school"])
        self.assertNotIn("watch_only", accs["bikes"])


if __name__ == "__main__":
    unittest.main()
