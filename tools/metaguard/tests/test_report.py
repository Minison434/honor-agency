"""Сводка: одна строка автоулучшений, визиты в профиль, пометка watch_only."""

import unittest
from datetime import datetime, timezone

from metaguard import report as R

NOW = datetime(2026, 12, 21, 1, 0, tzinfo=timezone.utc)
DATES = {
    "yesterday": {"since": "2026-12-20", "until": "2026-12-20"},
    "last7": {"since": "2026-12-14", "until": "2026-12-20"},
    "prev7": {"since": "2026-12-07", "until": "2026-12-13"},
    "today": {"since": "2026-12-21", "until": "2026-12-21"},
}
L7 = "14.12.2026–20.12.2026"
MESSAGING = "onsite_conversion.messaging_conversation_started_7d"


def bundle(adsets, rows=None):
    return {"currency": "USD", "dates": DATES, "adsets": adsets,
            "insights": {"last7": {"adset": rows or []}}}


def adset(i, goal, status="ACTIVE"):
    return {"id": i, "name": f"g{i}", "effective_status": status, "optimization_goal": goal,
            "promoted_object": {}}


def svodka(findings, watch=False, action="сообщить владельцу", b=None):
    acc = {"action": action, "currency": "USD", "watch_only": watch,
           "bundle": b or bundle([]), "findings": findings}
    return R.build_svodka(NOW, {"k": acc})


class ProfileVisitTest(unittest.TestCase):
    def test_profile_only_results_by_adset_and_line(self):
        b = bundle([adset("p1", "PROFILE_VISIT")])
        res = R.results_by_adset(b)
        self.assertEqual(res[0]["label"], "визиты в профиль")
        self.assertIsNone(res[0]["results"])
        text = svodka([], b=b)
        self.assertIn(f"- Результаты за {L7}: цель: визиты в профиль, переписки Meta не считает.", text)

    def test_profile_with_other_type_appends_note(self):
        rows = [{"adset_id": "c1", "spend": "350", "impressions": "5",
                 "actions": [{"action_type": MESSAGING, "value": "12"}]}]
        b = bundle([adset("c1", "CONVERSATIONS"), adset("p1", "VISIT_INSTAGRAM_PROFILE")], rows)
        text = svodka([], b=b)
        self.assertIn(f"- Результаты за {L7} по счётчику Meta: переписки 12 (цена 29.17 USD); "
                      "цель: визиты в профиль, переписки Meta не считает.", text)
        self.assertEqual(text.count("- Результаты за"), 1)


class EnhancementsCountTest(unittest.TestCase):
    def test_alarm_line_shows_ads_count(self):
        f = {"check": "enhancements", "severity": "alarm", "object_type": "account", "object_id": "",
             "object_name": "", "fact": "включены у 3 объявлений: image_touchups — 3", "etalon": "x",
             "items": [{"id": "1"}, {"id": "2"}, {"id": "3"}]}
        text = svodka([f])
        self.assertIn("- ТРЕВОГА: автоулучшения (3): k: включены у 3 объявлений: image_touchups — 3\n", text)


class WatchOnlyTest(unittest.TestCase):
    WARN = {"check": "outside_age", "severity": "warn", "object_type": "adset", "object_id": "a1",
            "object_name": "g1", "fact": "настройку меняли 20.12.2026, разбивки по дням нет — проверить завтра",
            "etalon": "x"}

    def test_header_and_no_tomorrow_text(self):
        text = svodka([self.WARN], watch=True, action="только наблюдаем")
        self.assertIn("## k — USD — только наблюдаем", text)
        self.assertNotIn("проверить завтра", text)
        self.assertIn("разбивки по дням нет", text)

    def test_regular_account_keeps_text(self):
        text = svodka([self.WARN])
        self.assertIn("проверить завтра", text)


if __name__ == "__main__":
    unittest.main()
