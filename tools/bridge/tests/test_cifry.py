"""cifry: данные из metrics, запасной CSV, нет данных, деление на ноль, today, school."""

import os
import tempfile
import unittest
from datetime import date

from honor_bridge import cifry as F

TODAY = date(2026, 12, 22)
CUR = "USD"
MSG = "onsite_conversion.messaging_conversation_started_7d"
LPV = "landing_page_view"


def row(spend, impr, clicks, actions=None):
    return {"spend": spend, "impressions": impr, "inline_link_clicks": clicks,
            "actions": actions or []}


def acc(y=None, l7=None, p7=None, periods_extra=None, with_dates=True):
    def per(name, r, since, until):
        levels = {"account": [r] if r is not None else "нет данных"}
        if r is None:
            levels = {"account": "нет данных"}
        d = {"levels": levels}
        if with_dates:
            d["since"] = since
            d["until"] = until
        return d
    periods = {
        "yesterday": per("yesterday", y, "2026-12-21", "2026-12-21"),
        "last7": per("last7", l7, "2026-12-15", "2026-12-21"),
        "prev7": per("prev7", p7, "2026-12-08", "2026-12-14"),
    }
    if periods_extra:
        periods.update(periods_extra)
    return {"periods": periods}


def lines_with(text, prefix):
    return [ln for ln in text.splitlines() if ln.startswith(prefix)]


class MetricsTest(unittest.TestCase):
    def setUp(self):
        self.metrics = acc(
            y=row("10.00", "1000", "50", [{"action_type": LPV, "value": "20"},
                                           {"action_type": MSG, "value": "5"},
                                           {"action_type": "lead", "value": "2"}]),
            l7=row("70.00", "7000", "350", [{"action_type": LPV, "value": "140"},
                                             {"action_type": MSG, "value": "35"},
                                             {"action_type": "lead", "value": "14"}]),
            p7=row("35.00", "3500", "175", [{"action_type": LPV, "value": "70"}]),
        )

    def test_values_from_metrics(self):
        text, data = F.build_cifry("school", CUR, self.metrics, None, TODAY, False)
        self.assertIn("| Расход | 10.00 | 70.00 | 35.00 | +100.0% |", text)
        self.assertIn("| Показы | 1000 | 7000 | 3500 | +100.0% |", text)
        self.assertIn("| Клики по ссылке | 50 | 350 | 175 | +100.0% |", text)
        self.assertIn("| Переходы на сайт (LPV) | 20 | 140 | 70 | +100.0% |", text)
        self.assertIn("| Переписки | 5 | 35 | 0 | нет данных |", text)
        self.assertIn("| Лиды | 2 | 14 | 0 | нет данных |", text)
        self.assertNotIn("Переходы на страницу Facebook", text)

    def test_header(self):
        text, _ = F.build_cifry("school", CUR, self.metrics, None, TODAY, False)
        self.assertEqual(text.splitlines()[0], "# Цифры: school")
        self.assertIn(
            "Валюта: USD. Вчера: 21.12.2026. 7 дней: 15.12.2026–21.12.2026. "
            "Предыдущие 7: 08.12.2026–14.12.2026. Сегодняшний неполный день не входит.",
            text)
        self.assertIn("| Показатель | Вчера | 7 дней | Пред. 7 дней | Изменение |", text)

    def test_data_and_costs(self):
        _, data = F.build_cifry("school", CUR, self.metrics, None, TODAY, False)
        self.assertEqual(data["spend"]["last7"], 70.0)
        self.assertEqual(data["spend"]["prev7"], 35.0)
        self.assertEqual(data["spend"]["change"], 100.0)
        costs = data["costs"]
        self.assertEqual(costs["LPV"]["last7"], 0.5)
        self.assertEqual(costs["LPV"]["prev7"], 0.5)
        self.assertEqual(costs["LPV"]["change"], 0.0)
        self.assertEqual(costs["переписка"]["last7"], 2.0)
        self.assertIsNone(costs["переписка"]["prev7"])
        self.assertIsNone(costs["переписка"]["change"])
        self.assertEqual(costs["лид"]["last7"], 5.0)
        self.assertIsNone(costs["лид"]["prev7"])

    def test_cost_rows_in_table(self):
        text, _ = F.build_cifry("school", CUR, self.metrics, None, TODAY, False)
        self.assertIn("| Цена LPV | 0.50 | 0.50 | 0.50 | +0.0% |", text)
        self.assertIn("| Цена переписки | 2.00 | 2.00 | нет данных | нет данных |", text)
        self.assertIn("| Цена лида | 5.00 | 5.00 | нет данных | нет данных |", text)

    def test_costs_dropped_when_all_none(self):
        _, data = F.build_cifry("x", CUR, acc(), None, TODAY, False)
        self.assertEqual(data["costs"], {})

    def test_division_by_zero_gives_none(self):
        m = acc(y=row("10.00", "1000", "0", []), l7=row("0.00", "0", "0", []),
                p7=row("5.00", "10", "0", []))
        text, data = F.build_cifry("x", CUR, m, None, TODAY, False)
        self.assertIn("| Цена LPV | нет данных | нет данных | нет данных | нет данных |", text)
        self.assertEqual(data["costs"], {})
        self.assertEqual(data["spend"]["prev7"], 5.0)

    def test_spend_change_zero_prev_is_none(self):
        m = acc(y=row("1", "1", "1", []), l7=row("3.00", "1", "1", []), p7=row("0.00", "0", "0", []))
        _, data = F.build_cifry("x", CUR, m, None, TODAY, False)
        self.assertIsNone(data["spend"]["change"])


class FbTransitionsTest(unittest.TestCase):
    def test_fb_row_present_and_computed(self):
        m = acc(y=row("10", "100", "50", [{"action_type": LPV, "value": "20"}]),
                l7=row("70", "700", "350", [{"action_type": LPV, "value": "140"}]),
                p7=row("35", "350", "175", [{"action_type": LPV, "value": "70"}]))
        text, _ = F.build_cifry("school", CUR, m, None, TODAY, True)
        self.assertIn("| Переходы на страницу Facebook | 30 | 210 | 105 | +100.0% |", text)

    def test_fb_negative_is_none(self):
        m = acc(y=row("10", "100", "5", [{"action_type": LPV, "value": "20"}]),
                l7=row("70", "700", "350", [{"action_type": LPV, "value": "140"}]),
                p7=row("35", "350", "175", [{"action_type": LPV, "value": "70"}]))
        text, _ = F.build_cifry("school", CUR, m, None, TODAY, True)
        self.assertIn("| Переходы на страницу Facebook | нет данных | 210 | 105 | +100.0% |", text)


class CsvFallbackTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "stat.csv")
        head = ("date_start,spend,impressions,inline_link_clicks,"
                "a_landing_page_view,a_onsite_conversion.messaging_conversation_started_7d,a_lead\n")
        body = [
            "2026-12-07,5.00,100,10,4,1,\n",
            "2026-12-08,35.00,350,175,70,0,\n",
            "2026-12-14,10.00,100,20,8,0,1\n",
            "2026-12-15,30.00,300,40,12,2,\n",
            "2026-12-21,10.00,100,50,20,5,2\n",
        ]
        with open(self.path, "w", encoding="utf-8", newline="") as fh:
            fh.write(head + "".join(body))

    def tearDown(self):
        self.tmp.cleanup()

    def test_csv_used_when_no_metrics_row(self):
        m = acc(y=row("10.00", "100", "50", [{"action_type": LPV, "value": "20"}]))
        text, data = F.build_cifry("school", CUR, m, self.path, TODAY, False)
        # 7 дней 15–21: расход 30+10=40, LPV 12+20=32, лиды 0+2=2; пред. 7 (08–14): расход 35+10=45, LPV 70+8=78, лиды 0+1=1
        self.assertIn("| Расход | 10.00 | 40.00 | 45.00 | -11.1% |", text)
        self.assertIn("| Переходы на сайт (LPV) | 20 | 32 | 78 | -59.0% |", text)
        self.assertIn("| Лиды | 0 | 2 | 1 | +100.0% |", text)
        self.assertIn("Из CSV-выгрузки (нет строки в metrics): 7 дней, Пред. 7 дней.", text)
        self.assertEqual(data["spend"]["last7"], 40.0)
        self.assertEqual(data["spend"]["prev7"], 45.0)

    def test_csv_max_date_too_old_gives_no_data(self):
        m = acc(y=row("10.00", "100", "50", []))
        # until для 7 дней — 21.12; сделаем максимум 20.12
        with open(self.path, "w", encoding="utf-8", newline="") as fh:
            fh.write("date_start,spend,impressions,inline_link_clicks\n2026-12-20,1,1,1\n")
        text, data = F.build_cifry("school", CUR, m, self.path, TODAY, False)
        self.assertIn("| Расход | 10.00 | нет данных | нет данных | нет данных |", text)
        self.assertNotIn("Из CSV-выгрузки", text)
        self.assertIsNone(data["spend"]["last7"])

    def test_csv_period_without_rows_gives_no_data(self):
        with open(self.path, "w", encoding="utf-8", newline="") as fh:
            fh.write("date_start,spend,impressions,inline_link_clicks\n2026-12-21,1,1,1\n")
        text, _ = F.build_cifry("school", CUR, None, self.path, TODAY, False)
        # вчера (21) и 7 дней (15–21) — строка 21 есть; предыдущие 7 (08–14) — строк нет
        self.assertIn("| Расход | 1.00 | 1.00 | нет данных | нет данных |", text)
        self.assertIn("Из CSV-выгрузки (нет строки в metrics): Вчера, 7 дней.", text)

    def test_missing_csv_file(self):
        text, data = F.build_cifry("school", CUR, None, os.path.join(self.tmp.name, "none.csv"),
                                   TODAY, False)
        self.assertIn("| Расход | нет данных | нет данных | нет данных | нет данных |", text)
        self.assertNotIn("Из CSV", text)
        self.assertIsNone(data["spend"]["change"])


class NoDataTest(unittest.TestCase):
    def test_all_no_data(self):
        text, data = F.build_cifry("bakery", CUR, None, None, TODAY, False)
        self.assertIn("| Расход | нет данных | нет данных | нет данных | нет данных |", text)
        self.assertIn("| Показы | нет данных | нет данных | нет данных | нет данных |", text)
        self.assertIsNone(data["spend"]["last7"])
        self.assertIsNone(data["spend"]["prev7"])
        self.assertIsNone(data["spend"]["change"])
        self.assertEqual(data["costs"], {})

    def test_periods_as_string(self):
        m = {"periods": "нет данных"}
        text, data = F.build_cifry("bakery", CUR, m, None, TODAY, False)
        self.assertIn("| Расход | нет данных | нет данных | нет данных | нет данных |", text)
        self.assertIsNone(data["spend"]["last7"])

    def test_empty_levels_list_is_no_data(self):
        m = {"periods": {"yesterday": {"since": "2026-12-21", "until": "2026-12-21",
                                       "levels": {"account": []}}}}
        text, _ = F.build_cifry("bakery", CUR, m, None, TODAY, False)
        self.assertIn("| Расход | нет данных |", text)


class DatesTest(unittest.TestCase):
    def test_default_dates_when_metrics_has_none(self):
        m = {"periods": {
            "yesterday": {"levels": {"account": [row("1", "1", "1", [])]}},
            "last7": {"levels": {"account": [row("7", "7", "7", [])]}},
            "prev7": {"levels": {"account": [row("3", "3", "3", [])]}},
        }}
        text, data = F.build_cifry("school", CUR, m, None, TODAY, False)
        self.assertIn("Вчера: 21.12.2026. 7 дней: 15.12.2026–21.12.2026. "
                      "Предыдущие 7: 08.12.2026–14.12.2026.", text)
        self.assertEqual(data["spend"]["last7"], 7.0)

    def test_today_period_not_used(self):
        m = acc(y=row("10", "1", "1", []), l7=row("70", "1", "1", []), p7=row("35", "1", "1", []),
                periods_extra={"today": {"since": "2026-12-22", "until": "2026-12-22",
                                         "levels": {"account": [row("999", "1", "1", [])]}}})
        text, data = F.build_cifry("school", CUR, m, None, TODAY, False)
        self.assertNotIn("999", text)
        self.assertEqual(data["spend"]["last7"], 70.0)


FB_LEAD = "offsite_conversion.fb_pixel_lead"
LEAD = "lead"


def with_types(m, by_type):
    m["results"] = {"by_type": by_type}
    return m


class PriceNoteTest(unittest.TestCase):
    """Пояснение к цене: наша цена = весь расход, цена сторожа = только активные группы."""

    def setUp(self):
        # расход 20.00, переписок 4 -> наша цена переписки 5.00
        self.base = acc(l7=row("20.00", "1000", "10", [{"action_type": MSG, "value": "4"}]))

    def _note(self, by_type):
        text, _ = F.build_cifry("school", CUR, with_types(self.base, by_type), None, TODAY, False)
        return text

    def test_example_price_note(self):
        text = self._note({"переписка": {"action": MSG, "results": 4, "spend": 15.00, "cost": 3.75}})
        self.assertIn(
            "Цена переписки за 7 дней: 5.00 USD — по всему расходу кабинета (20.00). "
            "В сводке сторожа 3.75 USD — только по активным сейчас группам с этой целью "
            "(расход 15.00 из 20.00).",
            text,
        )
        # число в таблице не меняется
        self.assertIn("| Цена переписки | нет данных | 5.00 | нет данных | нет данных |", text)

    def test_note_is_under_table(self):
        text = self._note({"переписка": {"action": MSG, "results": 4, "spend": 15.00, "cost": 3.75}})
        lines = text.splitlines()
        table_idx = next(i for i, ln in enumerate(lines) if ln.startswith("| Цена LPV"))
        note_idx = next(i for i, ln in enumerate(lines) if ln.startswith("Цена переписки за 7 дней"))
        self.assertGreater(note_idx, table_idx)

    def test_equal_prices_no_note(self):
        text = self._note({"переписка": {"action": MSG, "results": 4, "spend": 20.00, "cost": 5.00}})
        self.assertNotIn("за 7 дней:", text)

    def test_within_one_cent_no_note(self):
        text = self._note({"переписка": {"action": MSG, "results": 4, "spend": 20.00, "cost": 5.01}})
        self.assertNotIn("за 7 дней:", text)

    def test_by_type_text_no_note(self):
        self.assertNotIn("за 7 дней:", self._note("нет данных"))

    def test_broken_records_no_note_no_exception(self):
        bad = [
            "строка",
            None,
            ["список"],
            {"action": MSG, "spend": 15.00},
            {"action": MSG, "spend": 15.00, "cost": None},
            {"action": MSG, "spend": 15.00, "cost": True},
            {"action": MSG, "spend": "много", "cost": 3.75},
            {"action": ["x"], "spend": 15.00, "cost": 3.75},
            {"action": "неизвестное", "spend": 15.00, "cost": 3.75},
        ]
        for rec in bad:
            with self.subTest(rec=rec):
                self.assertNotIn("за 7 дней:", self._note({"x": rec}))
        for value in ("строка", None, ["список"], 5):
            with self.subTest(by_type=value):
                self.assertNotIn("за 7 дней:", self._note(value))

    def test_fb_pixel_lead_suffix(self):
        m = acc(l7=row("20", "1000", "10", [{"action_type": LEAD, "value": "2"}]))
        by_type = {"лид пикселя": {"action": FB_LEAD, "results": 2, "spend": 10.0, "cost": 5.0}}
        text, _ = F.build_cifry("school", CUR, with_types(m, by_type), None, TODAY, False)
        self.assertIn(
            "Цена лида за 7 дней: 10.00 USD — по всему расходу кабинета (20.00). "
            "В сводке сторожа 5.00 USD — только по активным сейчас группам с этой целью "
            "(расход 10.00 из 20.00). Сторож считает лиды пикселя, здесь все лиды Meta.",
            text,
        )

    def test_lead_without_suffix(self):
        m = acc(l7=row("20", "1000", "10", [{"action_type": LEAD, "value": "2"}]))
        by_type = {"лид": {"action": LEAD, "results": 2, "spend": 10.0, "cost": 5.0}}
        text, _ = F.build_cifry("school", CUR, with_types(m, by_type), None, TODAY, False)
        self.assertIn("Цена лида за 7 дней: 10.00 USD", text)
        self.assertNotIn("пикселя", text)

    def test_data_unchanged_by_note(self):
        plain = F.build_cifry("school", CUR, self.base, None, TODAY, False)[1]
        noted = F.build_cifry("school", CUR, with_types(self.base, {
            "переписка": {"action": MSG, "results": 4, "spend": 15.00, "cost": 3.75}}),
            None, TODAY, False)[1]
        self.assertEqual(plain, noted)


if __name__ == "__main__":
    unittest.main()
