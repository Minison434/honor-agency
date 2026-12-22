"""guard: новые / продолжаются / ушли / не проверены, повтор за день, сводка."""

import copy
import unittest

from honor_bridge import guard as G

CLIENT = "school"
DAY = "2026-12-21"
PREV = "2026-12-20"


def fnd(check="advantage", sev="alarm", obj_type="adset", obj_id="111",
        name="Группа А", fact="advantage+ включён", account=CLIENT):
    return {"check": check, "severity": sev, "object_type": obj_type,
            "object_id": obj_id, "object_name": name, "fact": fact, "account": account}


def key_of(f):
    return G.finding_key(f)


def state_with(day, findings_list, since="2026-12-18"):
    """Состояние с одной записью за день для клиента."""
    rec = {}
    for f in findings_list:
        rec[G.finding_key(f)] = {"since": since, "check": f["check"], "severity": f["severity"],
                                 "name": f["object_name"], "fact": f["fact"]}
    return {CLIENT: {day: rec}}


class FindingKeyTest(unittest.TestCase):
    def test_key_ignores_numbers_in_fact(self):
        a = fnd(check="no_impressions", fact="3 объявления без показов")
        b = fnd(check="no_impressions", fact="5 объявлений без показов")
        self.assertEqual(key_of(a), key_of(b))
        self.assertEqual(key_of(a), "no_impressions|adset|111")

    def test_collect_key_has_section(self):
        f = fnd(check="collect", obj_type="account", obj_id="act_1",
                fact="не удалось получить insights: таймаут 30 с")
        self.assertEqual(key_of(f), "collect|account|act_1|insights")


class BuildGuardTest(unittest.TestCase):
    def test_new_alarm(self):
        state = {}
        text, items = G.build_guard(CLIENT, [fnd()], True, DAY, state, "")
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["status"], "НОВАЯ")
        self.assertEqual(items[0]["since"], DAY)
        self.assertIn("## Новые", text)
        self.assertIn("- НОВАЯ · ТРЕВОГА · advantage+ аудитория · Группа А: advantage+ включён", text)
        self.assertEqual(state[CLIENT][DAY][key_of(fnd())]["since"], DAY)
        self.assertNotIn("## Продолжаются", text)

    def test_warn_word(self):
        text, _ = G.build_guard(CLIENT, [fnd(sev="warn", check="frequency", fact="частота 4")],
                                True, DAY, {}, "")
        self.assertIn("· ВНИМАНИЕ · высокая частота ·", text)

    def test_continues_keeps_since(self):
        f = fnd()
        state = state_with(PREV, [f], since="2026-12-18")
        text, items = G.build_guard(CLIENT, [f], True, DAY, state, "")
        self.assertEqual(items[0]["status"], "ПРОДОЛЖАЕТСЯ")
        self.assertEqual(items[0]["since"], "2026-12-18")
        self.assertIn("## Продолжаются", text)
        self.assertIn("- ПРОДОЛЖАЕТСЯ с 18.12.2026 · ТРЕВОГА · advantage+ аудитория", text)
        self.assertEqual(state[CLIENT][DAY][key_of(f)]["since"], "2026-12-18")

    def test_continues_ignores_number_change(self):
        old = fnd(check="no_impressions", fact="3 объявления без показов")
        new = fnd(check="no_impressions", fact="5 объявлений без показов")
        state = state_with(PREV, [old], since="2026-12-19")
        _, items = G.build_guard(CLIENT, [new], True, DAY, state, "")
        self.assertEqual(items[0]["status"], "ПРОДОЛЖАЕТСЯ")
        self.assertEqual(items[0]["fact"], "5 объявлений без показов")

    def test_gone_when_checked(self):
        old = fnd()
        state = state_with(PREV, [old])
        text, items = G.build_guard(CLIENT, [], True, DAY, state, "")
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["status"], "УШЛА")
        self.assertIn("## Ушли", text)
        self.assertIn("- УШЛА · ТРЕВОГА · advantage+ аудитория · Группа А", text)
        self.assertNotIn(key_of(old), state[CLIENT][DAY])

    def test_not_checked_when_metrics_missing(self):
        old = fnd()
        state = state_with(PREV, [old], since="2026-12-18")
        text, items = G.build_guard(CLIENT, [], False, DAY, state, "")
        self.assertEqual(items[0]["status"], "НЕ ПРОВЕРЕНА")
        self.assertEqual(items[0]["since"], "2026-12-18")
        self.assertIn("## Не проверены", text)
        self.assertNotIn("## Ушли", text)
        self.assertIn(key_of(old), state[CLIENT][DAY])

    def test_collect_error_gives_not_checked(self):
        old = fnd(check="issues", obj_type="ad", obj_id="9", name="Объявление 9", fact="отклонено")
        state = state_with(PREV, [old], since="2026-12-15")
        collect = fnd(check="collect", obj_type="account", obj_id="act_1",
                      name="act_1", fact="не удалось получить insights: 500")
        text, items = G.build_guard(CLIENT, [collect], True, DAY, state, "")
        statuses = {it["check"]: it["status"] for it in items}
        self.assertEqual(statuses["issues"], "НЕ ПРОВЕРЕНА")
        self.assertEqual(statuses["collect"], "НОВАЯ")
        self.assertIn("- НЕ ПРОВЕРЕНА с 15.12.2026 · ТРЕВОГА · проблемы объектов · Объявление 9: отклонено",
                      text)
        self.assertIn(key_of(old), state[CLIENT][DAY])
        self.assertEqual(state[CLIENT][DAY][key_of(old)]["since"], "2026-12-15")

    def test_rerun_same_day_same_text(self):
        f = fnd()
        state = state_with(PREV, [f], since="2026-12-18")
        text1, _ = G.build_guard(CLIENT, [f], True, DAY, state, "")
        snapshot = copy.deepcopy(state)
        text2, _ = G.build_guard(CLIENT, [f], True, DAY, state, "")
        self.assertEqual(text1, text2)
        self.assertEqual(state[CLIENT][DAY], snapshot[CLIENT][DAY])

    def test_rerun_same_day_after_gone_keeps_text(self):
        old = fnd()
        state = state_with(PREV, [old])
        text1, _ = G.build_guard(CLIENT, [], True, DAY, state, "")
        text2, _ = G.build_guard(CLIENT, [], True, DAY, state, "")
        self.assertEqual(text1, text2)

    def test_merge_same_key(self):
        a = fnd(sev="warn", fact="первый факт")
        b = fnd(sev="alarm", fact="второй факт")
        _, items = G.build_guard(CLIENT, [a, b], True, DAY, {}, "")
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["severity"], "alarm")
        self.assertEqual(items[0]["fact"], "первый факт; второй факт")

    def test_filters_account_and_info(self):
        other = fnd(account="stretch")
        info = fnd(sev="info", obj_id="222")
        _, items = G.build_guard(CLIENT, [other, info], True, DAY, {}, "")
        self.assertEqual(items, [])

    def test_empty_text(self):
        text, items = G.build_guard(CLIENT, [], True, DAY, {}, "")
        self.assertEqual(items, [])
        self.assertIn("Тревог нет.", text)
        self.assertIn("# Тревоги: school (данные сторожа 21.12.2026)", text)

    def test_newlines_replaced(self):
        f = fnd(fact="строка один\nстрока два")
        text, _ = G.build_guard(CLIENT, [f], True, DAY, {}, "")
        self.assertIn("строка один строка два", text)

    def test_svodka_section(self):
        svodka = ("# Сводка\n\n## stretch — ок\nтекст А\n\n"
                  "## school — сводка\n\nСтрока 1\nСтрока 2\n\n## bakery — другое\nТекст Б\n")
        text, _ = G.build_guard(CLIENT, [], True, DAY, {}, svodka)
        self.assertTrue(text.endswith("## Из сводки сторожа\nСтрока 1\nСтрока 2\n"))
        self.assertNotIn("Текст Б", text)
        self.assertNotIn("текст А", text)

    def test_no_svodka_section_when_absent(self):
        text, _ = G.build_guard(CLIENT, [], True, DAY, {}, "## другой —\nx\n")
        self.assertNotIn("Из сводки сторожа", text)

    def test_keeps_30_days(self):
        state = {CLIENT: {}}
        for i in range(35):
            day = f"2026-11-{i + 1:02d}" if i < 30 else f"2026-12-{i - 29:02d}"
            state[CLIENT][day] = {}
        G.build_guard(CLIENT, [], True, DAY, state, "")
        self.assertEqual(len(state[CLIENT]), 30)
        self.assertIn(DAY, state[CLIENT])
        self.assertNotIn("2026-11-01", state[CLIENT])


if __name__ == "__main__":
    unittest.main()
