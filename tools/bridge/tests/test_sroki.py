"""sroki: даты из текста, сводка сроков. Данные выдуманные."""

import unittest
from datetime import date, datetime, timezone

from honor_bridge import sroki as S

MSG = date(2026, 12, 21)


class ExtractDatesTest(unittest.TestCase):
    def test_acceptance_fixture_phrase(self):
        text = "треба прайс на кавові набори на початку грудня, а в грудні в 20-х числах, важливо"
        self.assertEqual(S.extract_dates(text, date(2026, 11, 23)), [date(2026, 12, 20)])

    def test_tens_without_month_next_month(self):
        self.assertEqual(S.extract_dates("в 20-х числах", MSG), [date(2027, 1, 20)])

    def test_tens_with_month_after(self):
        self.assertEqual(S.extract_dates("в 10-х числах, це грудня", MSG), [date(2026, 12, 10)])

    def test_word_twenties(self):
        self.assertEqual(S.extract_dates("в двадцатых числах", MSG), [date(2027, 1, 20)])

    def test_until_day_only(self):
        self.assertEqual(S.extract_dates("до 25", MSG), [date(2026, 12, 25)])
        self.assertEqual(S.extract_dates("до 10 числа", MSG), [date(2027, 1, 10)])

    def test_until_with_month(self):
        self.assertEqual(S.extract_dates("до 5 грудня", MSG), [date(2026, 12, 5)])
        self.assertEqual(S.extract_dates("до 25-го", MSG), [date(2026, 12, 25)])

    def test_until_dot_date(self):
        self.assertEqual(S.extract_dates("до 25.12", MSG), [date(2026, 12, 25)])

    def test_units_not_dates(self):
        self.assertEqual(S.extract_dates("до 5 кг", MSG), [])
        self.assertEqual(S.extract_dates("до 5 грн", MSG), [])
        self.assertEqual(S.extract_dates("до 5%", MSG), [])

    def test_range_is_not_date(self):
        self.assertEqual(S.extract_dates("з 10 до 18 години", MSG), [])
        self.assertEqual(S.extract_dates("з 10 до 18", MSG), [])
        self.assertEqual(S.extract_dates("с 9:00 до 18", MSG), [])
        self.assertEqual(S.extract_dates("від 1 до 5 клієнтів", MSG), [])

    def test_units_by_stem(self):
        for s in ("до 3 годин", "до 10 днів", "до 10 дней", "до 2 років", "до 7 хвилин",
                  "до 5 минут", "до 5 штук", "до 4 людей", "до 3 тисяч", "до 4 тис",
                  "до 3 клієнтів", "до 3 клиентов", "до 4 заявок", "до 2 лідів",
                  "до 2 лидов", "до 6 перепису", "до 3 відео", "до 3 видео",
                  "до 5 креофайлів", "до 3 фото", "до 3 варіантів", "до 3 вариантов",
                  "до 5 к", "до 5 лет"):
            self.assertEqual(S.extract_dates(s, MSG), [], s)

    def test_stems_do_not_break_real_dates(self):
        self.assertEqual(S.extract_dates("до 25 декабря", MSG), [date(2026, 12, 25)])
        self.assertEqual(S.extract_dates("до 5 січня", MSG), [date(2027, 1, 5)])
        self.assertEqual(S.extract_dates("до 25, дякую", MSG), [date(2026, 12, 25)])

    def test_invalid_date_skipped(self):
        self.assertEqual(S.extract_dates("до 31 лютого", MSG), [])

    def test_no_duplicates(self):
        self.assertEqual(S.extract_dates("до 25.12 і до 25.12", MSG), [date(2026, 12, 25)])


class BuildSrokiTest(unittest.TestCase):
    TODAY = date(2026, 12, 22)

    def test_manual_and_window(self):
        manual = [
            {"client": "Тестовый клиент", "text": "оплата", "date": "2026-12-25"},
            {"client": "Тестовый клиент", "text": "вне окна", "date": "2027-06-01"},
            {"client": "Тестовый клиент", "text": "каждый месяц", "day_of_month": 5},
            {"client": "Тестовый клиент", "text": "кривой", "date": "2026-13-45"},
            {"client": "Тестовый клиент", "text": "без даты"},
            {"text": "без клиента", "date": "2026-12-30"},
        ]
        text, items = S.build_sroki(manual, [], self.TODAY, 30)
        self.assertEqual(
            [it["date"] for it in items],
            [date(2026, 12, 25), date(2027, 1, 5)],
        )
        self.assertIn("# Сроки на 30 дней", text)
        self.assertIn("- 25.12 · Тестовый клиент · оплата", text)
        self.assertNotIn("(", text.split("- 25.12")[1].split("\n")[0])

    def test_found_messages(self):
        dt = datetime(2026, 12, 20, 10, 0, tzinfo=timezone.utc)  # по Киеву 12:00
        found = [{
            "client": "Тестовый клиент",
            "chat": "тестовый чат",
            "author": "Лана Тестова",
            "dt": dt,
            "text": "до 25.12 надо зробити, пароль: Hunter22",
        }]
        text, items = S.build_sroki([], found, self.TODAY, 30)
        self.assertEqual(len(items), 1)
        it = items[0]
        self.assertEqual(it["date"], date(2026, 12, 25))
        self.assertEqual(it["source"], "тестовый чат, Лана Тестова, 20.12")
        self.assertEqual(it["text"], "проверить: до 25.12 надо зробити, пароль: [вырезано]")
        self.assertIn("(тестовый чат, Лана Тестова, 20.12)", text)

    def test_dedupe_and_empty(self):
        manual = [
            {"client": "К", "text": "т", "date": "2026-12-23"},
            {"client": "К", "text": "т", "date": "2026-12-23"},
        ]
        text, items = S.build_sroki(manual, [], self.TODAY, 7)
        self.assertEqual(len(items), 1)
        text2, items2 = S.build_sroki([], [], self.TODAY, 7)
        self.assertEqual(items2, [])
        self.assertIn("Сроков нет.", text2)


if __name__ == "__main__":
    unittest.main()
