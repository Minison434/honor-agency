"""svodka: сборка segodnya.md, лимит 40 строк. Данные выдуманные."""

import unittest
from unittest import mock
from datetime import date, datetime, timedelta, timezone

from honor_bridge import svodka as S

NOW = datetime(2026, 12, 18, 7, 0, tzinfo=timezone.utc)
TODAY = date(2026, 12, 18)


def item(status="НОВАЯ", check="pixel_no_events", name="Группа А", fact="нет событий"):
    return {"status": status, "check": check, "name": name, "fact": fact, "severity": "alarm",
            "since": TODAY}


def req(text="дайте звіти", minute=0, author="Lana", chat="Звіти"):
    return {"dt": datetime(2026, 12, 17, 10, minute, tzinfo=timezone.utc),
            "chat": chat, "author": author, "text": text, "voice_only": False}


def client(key="stretch", mode="полное ведение", items=(), requests=(), data=None):
    return {"key": key, "mode": mode, "items": list(items), "requests": list(requests),
            "data": data}


def build(clients=(), errors=(), stale=(), sroki_items=(), deviation=30):
    return S.build_svodka(NOW, TODAY, list(clients), list(errors), list(stale),
                          list(sroki_items), deviation)


class SvodkaTest(unittest.TestCase):
    def test_header_uses_kyiv_time(self):
        lines = build().splitlines()
        self.assertEqual(lines[0], "# Сегодня 18.12.2026 (время Киев, собрано 09:00)")

    def test_client_without_news_is_one_line(self):
        lines = build([client(key="bakery", mode="только наблюдаем")]).splitlines()
        self.assertIn("## bakery — только наблюдаем: без новостей", lines)

    def test_new_alarm_line(self):
        lines = build([client(items=[item()])]).splitlines()
        self.assertIn("- новая: пиксель: нет нужных событий · Группа А: нет событий", lines)

    def test_new_alarm_cut_and_limit(self):
        checks = ["pixel_no_events", "advantage", "enhancements", "spend_change", "no_impressions"]
        items = [item(check=c, name="Г" * 300, fact="x") for c in checks]
        out = build([client(items=items)]).splitlines()
        self.assertTrue(all(len(line) <= 160 for line in out))
        self.assertEqual(sum(line.startswith("- новая:") for line in out), 3)
        self.assertIn("- ещё новых: 2", out)

    def test_new_alarm_groups_by_check(self):
        items = [item(check="advantage", name="a1", fact="f1"),
                 item(check="advantage", name="a2", fact="f2"),
                 item(check="enhancements", name="e1", fact="fe")]
        out = build([client(items=items)]).splitlines()
        self.assertIn("- новая: advantage+ аудитория (2): a1: f1", out)
        self.assertIn("- новая: автоулучшения · e1: fe", out)
        self.assertFalse(any("ещё новых" in l for l in out))

    def test_new_alarm_disapproved_always_shown(self):
        items = [item(check="collect", name="c"), item(check="config", name="k"),
                 item(check="pixel_no_events", name="p"), item(check="disapproved", name="d1", fact="x"),
                 item(check="disapproved", name="d2", fact="y")]
        out = build([client(items=items)]).splitlines()
        self.assertIn("- новая: отклонённые объявления (2): d1: x", out)
        self.assertFalse(any("пиксель" in l for l in out))
        self.assertIn("- ещё новых: 1", out)

    def test_new_alarm_seven_items_disapproved_last(self):
        items = ([item(check="advantage", name=f"a{i}", fact="f") for i in range(2)]
                 + [item(check="enhancements", name="e", fact="f")]
                 + [item(check="disapproved", name=f"d{i}", fact="f") for i in range(4)])
        self.assertEqual(len(items), 7)
        out = build([client(items=items)]).splitlines()
        self.assertIn("- новая: отклонённые объявления (4): d0: f", out)
        self.assertIn("- новая: advantage+ аудитория (2): a0: f", out)
        self.assertIn("- новая: автоулучшения · e: f", out)
        self.assertFalse(any("ещё новых" in l for l in out))

    def test_continuing_count(self):
        out = build([client(items=[item(status="ПРОДОЛЖАЕТСЯ"), item(status="ПРОДОЛЖАЕТСЯ")])])
        self.assertIn("- продолжаются: 2", out.splitlines())

    def test_own_requests_summary_no_texts_in_block(self):
        reqs = [dict(req(text="дайте звіти", minute=0), status="waiting", wait_hours=5),
                dict(req(text="треба звіт", minute=5), status="waiting", wait_hours=4),
                dict(req(text="нужен отчёт", minute=10), status="after")]
        lines = build([client(requests=reqs)]).splitlines()
        self.assertIn("## Ждёт ответа: 2", lines)
        self.assertIn("- 5 ч · stretch · Звіти · Lana: дайте звіти", lines)
        self.assertIn("- просьбы: ждут ответа 2 (см. выше), остальные 1", lines)
        self.assertFalse(any(line.startswith("  - ") for line in lines))
        self.assertFalse(any("нужен отчёт" in line for line in lines))

    def test_request_text_cut_to_100(self):
        r = dict(req(text="дайте " + "а" * 200), status="waiting", wait_hours=1)
        out = build([client(requests=[r])])
        line = [l for l in out.splitlines() if "Lana:" in l][0]
        self.assertLessEqual(len(line.split("Lana: ", 1)[1]), 100)

    def test_deviation_line(self):
        data = {"spend": {"change": 45.0}, "costs": {"переписка": {"change": -35.0},
                                                     "LPV": {"change": 5.0}}}
        out = build([client(data=data)]).splitlines()
        self.assertIn("- отклонение за 7 дней: расход +45%, цена переписка -35%", out)

    def test_deviation_below_threshold_is_silent(self):
        data = {"spend": {"change": 10.0}, "costs": {}}
        self.assertIn("## stretch — полное ведение: без новостей", build([client(data=data)]).splitlines())

    def test_sroki_three_days_only(self):
        sroki_items = [
            {"date": date(2026, 12, 20), "client": "stretch", "text": "проверить: звіт"},
            {"date": date(2026, 12, 30), "client": "bikes", "text": "далеко"},
        ]
        out = build(sroki_items=sroki_items).splitlines()
        self.assertIn("## Сроки на 3 дня", out)
        self.assertIn("- 20.12 · stretch · проверить: звіт", out)
        self.assertFalse(any("далеко" in line for line in out))

    def test_sroki_empty(self):
        self.assertIn("- нет", build().splitlines())

    def test_errors_max_five(self):
        out = build(errors=[f"k{i}: cifry: RuntimeError" for i in range(7)]).splitlines()
        self.assertIn("## Ошибки сбора", out)
        self.assertIn("- ещё 2", out)
        self.assertEqual(sum(line.startswith("- k") for line in out), 5)

    def test_stale_section(self):
        out = build(stale=["metaguard: 30 ч назад"]).splitlines()
        self.assertIn("## Старые данные", out)
        self.assertIn("- metaguard: 30 ч назад", out)

    def test_no_blank_lines(self):
        out = build([client(items=[item()])], errors=["e: cifry: X"]).splitlines()
        self.assertNotIn("", out)

    def test_cap_40_lines_with_six_busy_clients(self):
        clients = []
        for i in range(6):
            clients.append(client(
                key=f"c{i}", mode="режим",
                items=[item(name=f"g{j}") for j in range(5)],
                requests=[req(minute=j) for j in range(5)],
                data={"spend": {"change": 99.0}, "costs": {}},
            ))
        out = build(clients, errors=[f"e{i}: cifry: X" for i in range(5)],
                    stale=["metaguard: 30 ч назад", "переписка: 40 ч назад"])
        lines = out.splitlines()
        self.assertLessEqual(len(lines), 40)
        self.assertTrue(out.endswith("\n"))

    def _six_busy(self):
        clients = []
        for i in range(6):
            clients.append(client(
                key=f"c{i}", mode="режим",
                items=[item(name=f"g{j}") for j in range(5)],
                requests=[req(text=f"дайте {j}", minute=j) for j in range(5)],
                data={"spend": {"change": 99.0}, "costs": {}},
            ))
        sroki = [{"date": TODAY + timedelta(days=i % 4), "client": f"k{i}", "text": f"срок {i}"}
                 for i in range(10)]
        return clients, sroki

    def test_compact_stage_six_clients_fit_and_headers_kept(self):
        clients, sroki = self._six_busy()
        out = build(clients, errors=[f"e{i}: cifry: X" for i in range(5)],
                    stale=["metaguard: 30 ч назад", "переписка: 40 ч назад", "lpv: 50 ч назад"],
                    sroki_items=sroki).splitlines()
        self.assertLessEqual(len(out), 40)
        self.assertFalse(any("обрезано" in line for line in out))
        for i in range(6):
            heads = [l for l in out if l.startswith(f"## c{i} ")]
            self.assertEqual(len(heads), 1, i)
            self.assertEqual(heads[0], f"## c{i} — режим: новых тревог 5, просьб 5")
        self.assertIn("- ещё 5 (см. sroki.md)", out)
        self.assertEqual(sum(l == "- просьбы: остальные 5" for l in out), 6)
        self.assertIn("- остальные просьбы (наши писали после или ответили): 30", out)
        self.assertEqual(sum(l.startswith("- отклонение") for l in out), 6)

    def test_compact_without_request_lines_when_still_too_long(self):
        clients, sroki = self._six_busy()
        stale = [f"s{i}: 30 ч назад" for i in range(10)]
        out = build(clients, errors=[f"e{i}: cifry: X" for i in range(5)],
                    stale=stale, sroki_items=sroki).splitlines()
        self.assertLessEqual(len(out), 40)
        self.assertFalse(any(l.startswith("  - ") for l in out))
        for i in range(6):
            self.assertTrue(any(l.startswith(f"## c{i} ") for l in out), i)

    def test_wait_section_six_clients_thirty_waiting_fit(self):
        clients = []
        for i in range(6):
            reqs = [dict(req(text=f"дайте {i}-{j}", minute=i * 5 + j), status="waiting",
                         wait_hours=50 - i * 5 - j, idx=i * 5 + j) for j in range(5)]
            clients.append(client(
                key=f"c{i}", mode="режим",
                items=[item(name=f"g{j}") for j in range(5)],
                requests=reqs,
                data={"spend": {"change": 99.0}, "costs": {}},
            ))
        out = build(clients, errors=[f"e{i}: cifry: X" for i in range(5)],
                    stale=["metaguard: 30 ч назад", "переписка: 40 ч назад"]).splitlines()
        self.assertLessEqual(len(out), 40)
        self.assertIn("## Ждёт ответа: 30", out)
        self.assertIn("- и ещё 22, см. prosby.md", out)
        self.assertEqual(sum("Lana: дайте" in l for l in out), 8)
        # свежие первыми: показаны самые свежие (c5, 21-25 ч) и часть c4, старые c0 — в «и ещё»
        for j in range(5):
            self.assertIn(f"- {21 + j} ч · c5 · Звіти · Lana: дайте 5-{4 - j}", out)
        self.assertFalse(any("дайте 0-" in l for l in out))
        for i in range(6):
            self.assertEqual(sum(l.startswith(f"## c{i} — режим") for l in out), 1, i)

    def test_compact_block_zero_parts_omitted(self):
        compact = S.STAGES[2]
        only_new = S._client_lines(client(items=[item(), item()]), compact, 30)
        self.assertEqual([t for t, _ in only_new], ["## stretch — полное ведение: новых тревог 2"])
        only_dev = S._client_lines(
            client(data={"spend": {"change": 50.0}, "costs": {}}), compact, 30)
        self.assertEqual([t for t, _ in only_dev], ["## stretch — полное ведение",
                                                    "- отклонение за 7 дней: расход +50%"])
        empty = S._client_lines(client(key="bakery", mode="только наблюдаем"), compact, 30)
        self.assertEqual([t for t, _ in empty], ["## bakery — только наблюдаем: без новостей"])

    def test_sroki_block_max_five_then_rest(self):
        sroki = [{"date": TODAY + timedelta(days=1), "client": "k", "text": f"срок {i}"}
                 for i in range(8)]
        out = build(sroki_items=sroki).splitlines()
        self.assertEqual(sum(l.startswith("- 19.12 · k") for l in out), 5)
        self.assertIn("- ещё 3 (см. sroki.md)", out)

    def test_cap_reduces_before_truncating(self):
        clients = [client(key=f"c{i}", items=[item(name=f"g{j}") for j in range(3)],
                          requests=[req(minute=j) for j in range(2)]) for i in range(6)]
        lines = build(clients).splitlines()
        self.assertLessEqual(len(lines), 40)
        self.assertFalse(any("обрезано" in line for line in lines))
        self.assertTrue(all(any(l.startswith(f"## c{i} ") for l in lines) for i in range(6)))



class UncheckedTest(unittest.TestCase):
    def test_unchecked_line_and_header_with_path(self):
        c = dict(client(items=[item()]), out="/srv/x/guard/", unchecked=["просьбы: PermissionError"])
        lines = build([c]).splitlines()
        i = lines.index("## stretch — полное ведение · файлы: /srv/x/guard/")
        self.assertEqual(lines[i + 1], "- НЕ ПРОВЕРЕНО: просьбы: PermissionError")
        self.assertFalse(any("без новостей" in line for line in lines))

    def test_without_news_path_in_header(self):
        c = dict(client(key="bakery", mode="только наблюдаем"), out="/srv/x/bakery/")
        self.assertIn("## bakery — только наблюдаем: без новостей · файлы: /srv/x/bakery/",
                      build([c]).splitlines())

    def test_unclear_tag_added_after_cut(self):
        r = dict(req(text="д" * 200), unclear=True, status="waiting", wait_hours=1)
        line = [l for l in build([client(requests=[r])]).splitlines() if "Lana" in l][0]
        self.assertTrue(line.endswith("[проект уточнить]"))

    def test_voice_only_not_request_and_counted(self):
        v = dict(req(text="[голосовое, текста нет]"), voice_only=True)
        lines = build([client(requests=[v, v])]).splitlines()
        self.assertIn("- голосовых без текста: 2 (см. prosby.md)", lines)
        self.assertFalse(any("просьб" in l for l in lines))

    def test_many_clients_keep_headers_and_unchecked(self):
        clients = []
        for i in range(6):
            c = client(key=f"k{i}", mode="m", items=[item(name=str(j)) for j in range(5)],
                       requests=[req(text="дайте " + str(j), minute=j) for j in range(5)],
                       data={"spend": {"change": 50.0}, "costs": {}})
            clients.append(dict(c, out=f"/x/k{i}/", unchecked=["просьбы: X", "запись cifry.md: E"]))
        errors = [f"k{i}: x: E" for i in range(9)]
        stale = [f"кабинет k{i}: 30 ч назад" for i in range(6)]
        sroki = [{"date": TODAY + timedelta(days=1), "client": "k0", "text": f"t{i}"} for i in range(6)]
        lines = build(clients, errors, stale, sroki, 30).splitlines()
        self.assertLessEqual(len(lines), 40)
        for i in range(6):
            self.assertTrue(any(l.startswith(f"## k{i} — m") and l.endswith(f"· файлы: /x/k{i}/")
                                for l in lines), i)
        nots = [l for l in lines if l.startswith("- НЕ ПРОВЕРЕНО: ")]
        self.assertEqual(nots, ["- НЕ ПРОВЕРЕНО: просьбы: X; запись cifry.md: E"] * 6)


class WaitSectionTest(unittest.TestCase):
    """Раздел «Ждёт ответа», дедупликация общего чата, голосовые по чату."""

    def wreq(self, text, minute=0, hours=5, chat="Звіти", author="Lana", **extra):
        r = req(text=text, minute=minute, author=author, chat=chat)
        r.update(status="waiting", wait_hours=hours, idx=minute)
        r.update(extra)
        return r

    def test_empty_section(self):
        self.assertIn("## Ждёт ответа: нет", build([client()]).splitlines())

    def test_freshest_first(self):
        a = self.wreq("треба звіт", minute=5, hours=2)
        b = self.wreq("дайте звіти", minute=0, hours=7)
        lines = build([client(requests=[a, b])]).splitlines()
        i = lines.index("## Ждёт ответа: 2")
        self.assertEqual(lines[i + 1], "- 2 ч · stretch · Звіти · Lana: треба звіт")
        self.assertEqual(lines[i + 2], "- 7 ч · stretch · Звіти · Lana: дайте звіти")

    def test_twelve_waiting_freshest_shown_oldest_hidden(self):
        # 12 ждущих разного возраста: 1 ч (самая свежая) ... 12 ч (самая старая)
        reqs = [self.wreq(f"просьба {h}", minute=h, hours=h) for h in range(1, 13)]
        lines = build([client(requests=reqs)]).splitlines()
        self.assertIn("## Ждёт ответа: 12", lines)
        self.assertIn("- 1 ч · stretch · Звіти · Lana: просьба 1", lines)
        i = lines.index("## Ждёт ответа: 12")
        self.assertEqual(lines[i + 1], "- 1 ч · stretch · Звіти · Lana: просьба 1")
        shown = [l for l in lines if "· Lana: просьба" in l]
        self.assertEqual(len(shown), S.WAIT_SHOWN)
        self.assertEqual(shown[-1], "- 8 ч · stretch · Звіти · Lana: просьба 8")
        for h in range(9, 13):
            self.assertFalse(any(f"просьба {h}" in l for l in lines))
        self.assertIn("- и ещё 4, см. prosby.md", lines)

    def test_unclear_tag_on_own(self):
        lines = build([client(requests=[self.wreq("дайте", unclear=True)])]).splitlines()
        self.assertTrue(any(l.endswith("Lana: дайте [проект уточнить]") for l in lines))

    def test_shared_one_line_and_tag_only_if_not_exactly_one_clear(self):
        common = {"src": "/in/m/chat.md", "idx": 3, "shared_with": ["coffee", "bikes"]}
        text = "дайте звіти по кофейні"
        a = self.wreq(text, minute=0, hours=21, chat="smm", **dict(common, unclear=False))
        b = self.wreq(text, minute=0, hours=21, chat="smm", **dict(common, unclear=True))
        clients = [client(key="coffee", requests=[a]), client(key="bikes", requests=[b])]
        lines = build(clients).splitlines()
        self.assertEqual([l for l in lines if text in l],
                         ["- 21 ч · smm (coffee/bikes) · Lana: дайте звіти по кофейні"])
        self.assertIn("## Ждёт ответа: 1", lines)
        self.assertFalse(any("coffee ·" in l or "bikes ·" in l for l in lines))
        c = self.wreq(text, minute=0, hours=21, chat="smm", **dict(common, unclear=True))
        d = self.wreq(text, minute=0, hours=21, chat="smm", **dict(common, unclear=True))
        lines = build([client(key="coffee", requests=[c]), client(key="bikes", requests=[d])]).splitlines()
        self.assertTrue(any(l.endswith("[проект уточнить]") and text in l for l in lines))

    def test_shared_answered_counts_once_in_rest(self):
        a = dict(req(text="дайте", minute=0), status="answered", status_at=None, idx=3,
                 src="/in/m/chat.md", shared_with=["coffee", "bikes"], unclear=False)
        b = dict(a, unclear=True)
        lines = build([client(key="coffee", requests=[a]),
                       client(key="bikes", requests=[b])]).splitlines()
        self.assertIn("## Ждёт ответа: нет", lines)
        self.assertIn("- остальные просьбы (наши писали после или ответили): 1", lines)
        self.assertIn("- просьбы в общем чате Звіти (coffee/bikes): см. prosby.md", lines)
        self.assertNotIn("- остальные просьбы (наши писали после или ответили): 2", lines)

    def test_voice_waiting_per_chat_and_shared_once(self):
        v1 = dict(req(text="[голосовое, текста нет]", minute=0), voice_only=True,
                  status="after", wait_hours=None, idx=0, src="/x/chat.md")
        v2 = dict(req(text="[голосовое, текста нет]", minute=10), voice_only=True,
                  status="waiting", wait_hours=6, idx=1, src="/x/chat.md")
        lines = build([client(requests=[v1, v2])]).splitlines()
        self.assertIn("- 6 ч · stretch · Звіти: голосовых без текста: 2", lines)
        self.assertIn("- голосовых без текста: 2 (см. prosby.md)", lines)
        sh = dict(v2, shared_with=["coffee", "bikes"])
        lines = build([client(key="coffee", requests=[sh]),
                       client(key="bikes", requests=[sh])]).splitlines()
        self.assertEqual([l for l in lines if "голосовых без текста" in l and l.startswith("- 6 ч")],
                         ["- 6 ч · Звіти (coffee/bikes): голосовых без текста: 1"])

    def test_voice_last_answered_not_waiting(self):
        v = dict(req(text="[голосовое, текста нет]", minute=0), voice_only=True,
                 status="answered", status_at=None, idx=0, src="/x/chat.md")
        lines = build([client(requests=[v])]).splitlines()
        self.assertIn("## Ждёт ответа: нет", lines)

    def test_wait_shows_eight_rows_voice_counts_in_cap(self):
        reqs = [self.wreq(f"дайте {i}", minute=i, hours=20 + i) for i in range(7)]
        voice = dict(req(text="[голосовое, текста нет]", minute=10), voice_only=True,
                     status="waiting", wait_hours=3, idx=10, src="/x/chat.md")
        voice2 = dict(voice, src="/x/other.md", chat="Другой", idx=11)
        lines = build([client(requests=reqs + [voice, voice2])]).splitlines()
        self.assertIn("## Ждёт ответа: 7", lines)
        self.assertIn("- и ещё 1, см. prosby.md", lines)
        self.assertEqual(sum("дайте" in l for l in lines), 7)
        self.assertEqual(sum(l.startswith("- 3 ч") and "голосовых" in l for l in lines), 1)

    def test_forty_cap_keeps_headers_unchecked_and_exact_rest(self):
        clients = []
        for i in range(6):
            reqs = [self.wreq(f"дайте {i}-{j}", minute=i * 5 + j, hours=50 - i * 5 - j)
                    for j in range(5)]
            clients.append(dict(client(key=f"k{i}", mode="m", items=[item(name=str(j)) for j in range(5)],
                                       requests=reqs, data={"spend": {"change": 50.0}, "costs": {}}),
                                out=f"/x/k{i}/", unchecked=["просьбы: X", "запись cifry.md: E"]))
        out = build(clients, errors=[f"k{i}: x: E" for i in range(9)],
                    stale=[f"кабинет k{i}: 30 ч назад" for i in range(6)]).splitlines()
        self.assertLessEqual(len(out), 40)
        self.assertIn("## Ждёт ответа: 30", out)
        self.assertIn("- и ещё 22, см. prosby.md", out)
        self.assertEqual(sum("Lana: дайте" in l for l in out), 8)
        for i in range(6):
            self.assertTrue(any(l.startswith(f"## k{i} — m") and l.endswith(f"· файлы: /x/k{i}/")
                                for l in out), i)
        self.assertEqual(sum(l == "- НЕ ПРОВЕРЕНО: просьбы: X; запись cifry.md: E" for l in out), 6)

    def test_hidden_count_includes_rows_dropped_by_cap(self):
        reqs = [self.wreq(f"дайте {i}", minute=i, hours=10 + i) for i in range(8)]
        with mock.patch.object(S, "MAX_LINES", 11):
            out = build([client(requests=reqs)]).splitlines()
        self.assertLessEqual(len(out), 11)
        shown = sum("Lana: дайте" in l for l in out)
        self.assertEqual(shown, 6)
        self.assertIn(f"- и ещё {8 - shown}, см. prosby.md", out)


if __name__ == "__main__":
    unittest.main()


class AsideSvodkaTest(unittest.TestCase):
    """bucket: aside/noask не идут в ждущие, счётчики и segodnya; строка «без обращения к нам» без повторов."""

    def _r(self, text, bucket=None, status="waiting", minute=0, hours=5, src=None, idx=None, chat="Звіти"):
        r = req(text=text, minute=minute, chat=chat)
        r.update(status=status, wait_hours=hours, idx=minute if idx is None else idx)
        if bucket is not None:
            r["bucket"] = bucket
        if src is not None:
            r["src"] = src
        return r

    def test_aside_not_in_waiting_and_counted(self):
        c = client(requests=[self._r("дайте звіти"), self._r("розмова", "aside", minute=5)])
        out = build([c])
        self.assertIn("## Ждёт ответа: 1", out)
        self.assertIn("- без обращения к нам: 1 (см. prosby.md)", out)
        self.assertNotIn("розмова", out)
        self.assertIn("ждут ответа 1", out)

    def test_aside_only_client_has_no_news(self):
        c = client(requests=[self._r("розмова", "aside")])
        out = build([c])
        self.assertIn("## Ждёт ответа: нет", out)
        self.assertIn("без обращения к нам: 1", out)
        self.assertIn("без новостей", out)

    def test_noask_not_shown(self):
        c = client(requests=[self._r("Поки чекаю каву", "noask")])
        out = build([c])
        self.assertNotIn("Поки чекаю", out)
        self.assertNotIn("без обращения", out)
        self.assertIn("## Ждёт ответа: нет", out)

    def test_aside_dedup_across_clients(self):
        a = client(key="school", requests=[self._r("розмова", "aside", src="/x/school_smm/chat.md", idx=3)])
        b = client(key="other", requests=[self._r("розмова", "aside", src="/x/school_smm/chat.md", idx=3)])
        out = build([a, b])
        self.assertIn("- без обращения к нам: 1 (см. prosby.md)", out)
