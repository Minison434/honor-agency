"""rev10 П.3, П.4, П.5, П.7 (доделки а, б, в): тексты тревог и разбора по факту, без сырых причин.

Тексты — чистые функции (texts.py, aqueue.reason_text, autoqueue.review_state/_opened_before/_refusal_raw).
Причины — настоящие строки из кода (autoqueue._read_once/_sverka/_pause_own, SROK_TEXT, _bad_status).
"""
import contextlib
import errno
import os
import tempfile
import unittest
from datetime import timedelta
from unittest import mock

from metaexec import aqueue as AQUEUE
from metaexec import autoqueue as AQ
from metaexec import executor as E
from metaexec import replace as R
from metaexec import texts as TX
from metaexec.graph import GraphError
from metaexec.journal import Journal
from tests.test_executor import NOW
from tests.zayavka_base import ZarBase

FORBIDDEN = ("outcome", "defer", "ledger", "targeting", "HON-", "замок", "процесс", "pid", "auto.seen",
             ".jsonl", "Traceback", "смотрите файл", "Проверьте процесс", "Meta ещё проверяет")


def _all_texts():
    yield TX.done("r1")
    for st in TX.REVIEW_STATES:
        yield TX.review_fact("r1", st)
    yield TX.rolled("r1")
    yield TX.refused_deadline("r1", TX.reason_phrase("вне окна"))
    yield TX.refused_week("r1", "01.01.2027")
    yield TX.refused_removed("r1")
    yield TX.refused_accept("r1")
    yield TX.refused_unreadable("r1")
    yield TX.refused_repeat("r1")
    yield TX.refused_other("r1")
    yield TX.overdue("r1")
    yield TX.ledger_broken()
    yield TX.disk_full()
    yield TX.journal_broken()
    yield TX.nometa_alarm("01.01 10:00", TX.meta_cause(190))
    yield TX.recovered()
    yield TX.recovered_alert("r1")
    for kind in list(TX.ALERT_KIND) + list(TX.REQUEST_KINDS) + ["sverka", "both_active", "guard_none",
                                                              "auto_lock", "paperclip"]:
        yield TX.alert("r1", kind, "обе группы ACTIVE: старая 1 и новая 2; пауза новой не сделана: live не true")
    yield TX.paperclip_key("01.01 10:00")
    yield TX.auto_refused()


class TextsTests(unittest.TestCase):
    def alert(self, kind, reason):
        return TX.alert("r1", kind, reason, ["1", "2"])

    def test_no_forbidden_words_in_any_owner_text(self):
        for t in _all_texts():
            for w in FORBIDDEN:
                self.assertNotIn(w, t, t)
            self.assertNotIn("\n", t)

    def test_sverka_budget_mismatch_says_budget(self):
        t = self.alert("sverka", "новая группа 2200 расходится с ожидаемым: daily_budget; пауза новой не нужна")
        self.assertIn("бюджет новой группы не совпал", t)
        self.assertNotIn("обе", t)

    def test_both_on_new_paused(self):
        t = self.alert("both_active", "обе группы ACTIVE: старая 2100 и новая 2200; новая 2200 поставлена на паузу")
        self.assertIn("включена старая реклама, новая не включена", t)
        self.assertNotIn("крутится", t)

    def test_both_on_pause_not_done(self):
        t = self.alert("both_active", "обе группы ACTIVE: старая 2100 и новая 2200; пауза новой не сделана: live не true")
        self.assertIn("включены обе: старая и новая", t)
        self.assertIn("Выключите лишнюю", t)

    def test_composite_keeps_dangerous_fact(self):
        reason = ("новая группа 2200 расходится с ожидаемым: daily_budget; обе группы ACTIVE: старая 2100 и новая 2200; "
                  "пауза новой не сделана: группа 2200 или её кампания защищена")
        t = self.alert("sverka", reason)
        self.assertIn("включены обе", t)
        self.assertIn("бюджет новой группы", t)
        self.assertIn("Выключите лишнюю", t)

    def test_srok_text(self):
        t = self.alert("srok", AQ.SROK_TEXT.format("5m"))
        self.assertIn("проверка после замены не прошла в срок", t)

    def test_guard_none_three_causes(self):
        self.assertIn("не видит ни одной включённой группы",
                      self.alert("guard_none", "ни одна группа не крутится: старая 1 PAUSED"))
        self.assertIn("кабинет в Meta отключён или есть долг",
                      self.alert("guard_none", "кабинет отключён/долг: account_status=2"))
        self.assertIn("лимит расходов кабинета исчерпан",
                      self.alert("guard_none", "лимит расходов кабинета исчерпан (amount_spent 5, spend_cap 4)"))

    def test_guard_states(self):
        self.assertIn("Meta отклонила рекламу", self.alert("guard_rejected", "отклонено Meta: 2100"))
        self.assertIn("Идут ли показы, проверьте в Ads Manager.", self.alert("guard_unread", "Meta не прочитана: 500"))
        self.assertIn("проверяет новую рекламу дольше 30 минут", self.alert("guard_review", "на проверке у Meta"))
        self.assertIn("не обновила рекламу после паузы", self.alert("guard_settle", "Meta не обновила объявления"))

    def test_other_kinds_have_own_phrase(self):
        self.assertIn("замена по заявке остановилась на полпути", self.alert("replace_alarm", "x"))
        self.assertIn("расходы группы достигли лимита", self.alert("spend_cap", "100"))
        self.assertIn("бюджет группы поменяли вручную", self.alert("human_budget", "бюджет поменял человек"))
        self.assertIn("ни одна реклама", self.alert("none_active", "x"))
        self.assertIn("сторож не смог проверить рекламу", self.alert("error", "ValueError"))
        self.assertIn("Meta не отдаёт данные", self.alert("fail", "x"))
        self.assertIn("нет свежих данных из Meta", self.alert("stale", "x"))

    def test_request_kinds_start_with_zayavka(self):
        self.assertTrue(TX.alert("r1", "denied").startswith("Заявка r1: Paperclip отклонил приёмку"))
        self.assertTrue(TX.alert("r1", "no_accept").startswith("Заявка r1: приёмки по заявке ещё нет"))

    def test_system_texts_without_internal_names(self):
        self.assertIn("разработчику агентства", TX.alert("x", "auto_lock"))
        self.assertIn("разработчику агентства", TX.alert("x", "paperclip"))
        self.assertIn("разработчику агентства", TX.paperclip_key("01.01 10:00"))
        self.assertIn("разработчику агентства", TX.journal_broken())
        self.assertIn("разработчику агентства", TX.auto_refused())
        self.assertIn("заявки целы", TX.auto_refused())

    def test_fallback_and_accepted_texts(self):
        self.assertEqual(TX.reason_phrase("какой-то незнакомый текст"), TX.FALLBACK)
        self.assertEqual(TX.ACCEPTED_NO_REASON, "замену выполнить не удалось, скажите разработчику агентства")


class ReviewTextTests(unittest.TestCase):
    """П.4: РАЗБОР по факту — пять состояний и «прочитать не удалось»."""

    def test_five_states(self):
        self.assertIn("включена старая реклама, новая не включена", TX.review_fact("r1", "old"))
        self.assertIn("новая реклама включена вместо старой", TX.review_fact("r1", "new"))
        self.assertIn("ни одна реклама не включена, показы сейчас не идут", TX.review_fact("r1", "none"))
        self.assertIn("включены обе: старая и новая", TX.review_fact("r1", "both"))
        self.assertIn("не отдала данные", TX.review_fact("r1", "unread"))
        self.assertNotIn("ещё проверяет", "".join(TX.review_fact("r1", s) for s in TX.REVIEW_STATES))

    def test_state_keys(self):
        self.assertEqual(TX.REVIEW_STATES, frozenset({"old", "new", "none", "both", "unread"}))

    def test_unknown_state_is_unread(self):
        self.assertEqual(TX.review_fact("r1", "что-то"), TX.review_fact("r1", "unread"))

    def _graph(self, statuses):
        class G:
            def get(self_inner, oid, params=None):
                st = statuses.get(str(oid))
                if st is None:
                    raise RuntimeError("нет группы")
                return {"id": str(oid), "account_id": "123", E.TYPE_MARK["adset"]: "LINK_CLICKS", "status": st}
        return G()

    def test_review_state_reads_both_groups(self):
        cases = {("ACTIVE", "PAUSED"): "old", ("PAUSED", "ACTIVE"): "new", ("PAUSED", "PAUSED"): "none",
                 ("ACTIVE", "ACTIVE"): "both"}
        for (old_st, new_st), want in cases.items():
            g = self._graph({"2100": old_st, "2200": new_st})
            self.assertEqual(AQ.review_state(g, "act_123", "2100", "2200"), want, (old_st, new_st))

    def test_review_state_unread_when_read_fails(self):
        g = self._graph({"2100": "ACTIVE"})  # 2200 не отдаётся
        self.assertEqual(AQ.review_state(g, "act_123", "2100", "2200"), "unread")

    def test_review_state_is_get_only(self):
        calls = []

        class G:
            def get(self_inner, oid, params=None):
                calls.append(oid)
                return {"id": str(oid), "account_id": "123", E.TYPE_MARK["adset"]: "x", "status": "PAUSED"}
        AQ.review_state(G(), "act_123", "2100", "2200")
        self.assertEqual(calls, ["2100", "2200"])


class ReasonPriorityTests(unittest.TestCase):
    """П.6а доделка а: «не время замены» не затирает серьёзную помеху; доделка б: приёмка без помехи."""

    def rs(self, *recs):
        return [dict(r, k=AQUEUE.REASON, id="r1", sha="S") for r in recs]

    def test_weak_does_not_override_strong_written_before(self):
        recs = self.rs({"cat": "blocker", "text": "Meta не читается"}, {"cat": "blocker", "text": TX.WEAK_REASON})
        self.assertEqual(AQUEUE.reason_text(recs, "r1", "S"), "Meta не читается")

    def test_weak_alone_is_shown(self):
        recs = self.rs({"cat": "blocker", "text": TX.WEAK_REASON})
        self.assertEqual(AQUEUE.reason_text(recs, "r1", "S"), TX.WEAK_REASON)

    def test_strong_after_weak_wins(self):
        recs = self.rs({"cat": "blocker", "text": TX.WEAK_REASON}, {"cat": "blocker", "text": "выключено"})
        self.assertEqual(AQUEUE.reason_text(recs, "r1", "S"), "выключено")

    def test_accepted_without_reason_text(self):
        recs = self.rs({"cat": "accepted", "text": ""})
        self.assertEqual(AQUEUE.reason_text(recs, "r1", "S"), TX.ACCEPTED_NO_REASON)


class DiskAndRefusalTests(unittest.TestCase):
    """П.6а доделка в (полный диск: старые тревоги раз в сутки, новые сразу) и П.5 (сырая причина в файл)."""


H = timedelta(hours=1)
NEW_ID = "5001"  # id копии, которую фейк Meta выдаёт первой


def _crash_on_nth_append(n):
    """Журнал: запись номер n падает с ENOSPC (как в test_zayavka_sboi)."""
    orig = Journal.append
    cnt = {"k": 0}

    def app(self, rec):
        cnt["k"] += 1
        if cnt["k"] == n:
            raise OSError(errno.ENOSPC, "нет места на диске")
        return orig(self, rec)

    return mock.patch.object(Journal, "append", app)


def _full_disk():
    """Полный диск: записи журнала, учёта заявок и файла блокировки падают с ENOSPC."""
    def app(self, rec):
        raise OSError(errno.ENOSPC, "нет места на диске")

    def write_fail(*a, **k):
        raise OSError(errno.ENOSPC, "нет места на диске")

    st = contextlib.ExitStack()
    st.enter_context(mock.patch.object(Journal, "append", app))
    st.enter_context(mock.patch.object(AQUEUE, "append", write_fail))
    st.enter_context(mock.patch.object(AQ, "_write_lock_info", write_fail))
    return st


class ReviewEndToEnd(ZarBase):
    """П.4 сквозь run_once: итог РАЗБОР по факту чтения обеих групп. Копия создаётся ACTIVE, сверка
    расходится, замену ведёт реальный путь. Чтение статусов Meta задаём через фейк (reads)."""

    def _review(self, reads, limit=None):
        orig_get, orig_all = self.meta.get, self.meta.get_all
        seen = {"new": 0}

        def wrap(fn):
            def get(path, params=None):
                if NEW_ID not in self.meta.objs:  # до копии Meta отвечает как обычно
                    return fn(path, params)
                gid = str(path).split("?")[0].strip("/").split("/")[0]
                if gid == NEW_ID:
                    seen["new"] += 1
                    if limit is not None and seen["new"] > limit:
                        raise GraphError(None, "сеть до Meta")
                out = fn(path, params)
                if isinstance(out, dict) and str(out.get("id")) in reads:
                    st = reads[str(out["id"])]
                    out = dict(out, status=st, effective_status=st)
                return out
            return get

        self.meta.get, self.meta.get_all = wrap(orig_get), wrap(orig_all)
        self.meta.force_status = "ACTIVE"
        try:
            self.put_r1(NOW)
            for k in range(3):
                self.go(NOW + k * H, pc=self.pc(NOW + k * H))
        finally:
            self.uninject()
            self.meta.force_status = None
        self.assertIsNone(self.exc, repr(self.exc))
        return [m for m in self.sent_all() if m.startswith("Заявка r1:")]

    def test_old_running(self):
        self.assertEqual(self._review({}), [
            "Заявка r1: замена не доведена, включена старая реклама, новая не включена. "
            "Идут ли показы, проверьте в Ads Manager."])

    def test_new_running(self):
        self.assertEqual(self._review({"2100": "PAUSED", NEW_ID: "ACTIVE"}), [
            "Заявка r1: замена не доведена, показы сейчас не идут. Включите нужную в Ads Manager."])  # R8B: открыта тревога «ни одна не крутится»

    def test_none_running(self):
        self.assertEqual(self._review({"2100": "PAUSED", NEW_ID: "PAUSED"}), [
            "Заявка r1: замена не доведена, ни одна реклама не включена, показы сейчас не идут. "
            "Включите нужную в Ads Manager."])

    def test_both_running(self):
        self.assertEqual(self._review({"2100": "ACTIVE", NEW_ID: "ACTIVE"}), [
            "Заявка r1: замена не доведена, включены обе: старая и новая. Выключите лишнюю в Ads Manager."])

    def test_unread(self):
        # Meta отвечает на чтение новой группы 4 раза, дальше молчит: итог читает уже без ответа
        self.assertEqual(self._review({}, limit=4), [
            "Заявка r1: замена не доведена, Meta не отдала данные по рекламе. Что включено, проверьте в Ads Manager."])


class OverdueEndToEnd(ZarBase):
    """П.4 «замена больше 6 часов» сквозь run_once: замена начата (журнал записал), Meta молчит."""

    def _start_then_blind(self, until_k):
        """Запуск в NOW: запись журнала 3 падает (замена начата, копия записана). Далее ежечасно:
        Meta молчит до шага until_k (включительно), потом отвечает."""
        self.put_r1(NOW)
        with _crash_on_nth_append(3):
            self.go(NOW, pc=self.pc(NOW))
        msgs_by_step = {}
        for k in range(1, 13):
            t = NOW + k * H
            if k <= until_k:
                self.inject(None)
            else:
                self.uninject()
            self.go(t, pc=self.pc(t))
            self.uninject()
            msgs_by_step[k] = len(self.sent_all())
        self.assertIsNone(self.exc, repr(self.exc))
        return msgs_by_step

    def test_unfinished_replace_overdue_once(self):
        self._start_then_blind(until_k=12)
        over = [m for m in self.sent_all() if "больше 6 часов" in m]
        self.assertEqual(len(over), 1, self.sent_all())
        self.assertTrue(over[0].startswith("Заявка r1: замена идёт больше 6 часов"), over[0])
        self.assertFalse([m for m in self.sent_all() if "замена сделана" in m], self.sent_all())

    def test_outcome_in_same_run_no_overdue(self):
        # Meta молчит 5 часов, в 6-м часе (от начала замены) отвечает: итог РАЗБОР записан в этом запуске —
        # «больше 6 часов» не шлём
        self._start_then_blind(until_k=5)
        self.assertFalse([m for m in self.sent_all() if "больше 6 часов" in m], self.sent_all())
        req = [m for m in self.sent_all() if m.startswith("Заявка r1:")]
        self.assertEqual(len(req), 1, self.sent_all())
        self.assertTrue(req[0].startswith("Заявка r1: замена не доведена, включена старая реклама"), req)


class DiskFullEndToEnd(ZarBase):
    """П.6а доделка в сквозь run_once: полный диск — открытая тревога и сообщение о диске раз в сутки."""

    def test_open_alert_and_disk_message_once_a_day(self):
        self.put_r1(NOW)
        with _crash_on_nth_append(3):
            self.go(NOW, pc=self.pc(NOW))
        self.inject(None)
        self.go(NOW + H, pc=self.pc(NOW + H))
        self.go(NOW + 2 * H, pc=self.pc(NOW + 2 * H))  # Meta молчит два запуска: тревога открыта
        self.uninject()
        opened = [m for m in self.sent_all() if "Meta не отдаёт данные по рекламе" in m]
        self.assertEqual(len(opened), 1, self.sent_all())

        def step(t):
            n = len(self.sent_all())
            self.inject(None)
            with _full_disk():
                self.go(t, pc=self.pc(t))
            self.uninject()
            self.assertIsNone(self.exc, repr(self.exc))
            return self.sent_all()[n:]

        # R9: в NOW+H диска нет и владелец (disk — от запуска сторожа/автомата) проверил: тревога пропала,
        # память об отправке удалена; в NOW+3H она снова открыта — это новая тревога (пол 1 ч уже прошёл)
        first = step(NOW + 3 * H)
        self.assertEqual(len([m for m in first if "нет записи на диск" in m]), 1, first)
        self.assertEqual(len([m for m in self.sent_all() if "нет записи на диск" in m]), 2, self.sent_all())
        same_day = step(NOW + 4 * H)  # в тех же сутках — тишина
        self.assertEqual(same_day, [], same_day)
        next_day = step(NOW + 27 * H)  # через сутки — снова оба
        self.assertTrue(any("нет записи на диск" in m for m in next_day), next_day)  # R8A: с префиксом напоминания
        self.assertTrue(any("Meta не отдаёт данные по рекламе" in m for m in next_day), next_day)


class RefusalEndToEnd(ZarBase):
    """П.5 сквозь run_once: сырая причина отказа очереди — в файл результата, владельцу — без неё."""

    def test_raw_reason_in_file_not_for_owner(self):
        self.put_r1(NOW)
        with open(os.path.join(self.data, AQ.SEEN_NAME), "w", encoding="utf-8") as f:
            f.write("{bad\n")
        self.go(NOW, pc=self.pc(NOW))
        raw_file = os.path.join(self.res, AQ.REFUSAL_NAME)
        self.assertTrue(os.path.exists(raw_file), os.listdir(self.res))
        with open(raw_file, encoding="utf-8") as f:
            raw = f.read()
        self.assertIn("auto.seen", raw)
        msgs = [m for m in self.sent_all() if m.startswith("Автомат: новые замены не запускаются")]
        self.assertEqual(len(msgs), 1, self.sent_all())
        self.assertNotIn(raw.strip(), msgs[0])
        self.assertNotIn("auto.seen", msgs[0])
        self.assertIn(TX.auto_refused(), msgs[0])


class AlertKindsSayWhatRuns(unittest.TestCase):
    """П.1: каждая тревога по рекламе говорит, что крутится сейчас, или отсылает проверить в Ads Manager."""

    def test_every_ads_alert_says_what_runs(self):
        reasons = {"guard_none": "ни одна группа не крутится: старая 2100 PAUSED",
                   "sverka": "обе группы ACTIVE: старая 2100 и новая 2200; пауза новой не сделана: live не true",
                   "both_active": "обе группы ACTIVE: старая 2100 и новая 2200; новая 2200 поставлена на паузу"}
        for kind in list(TX.ALERT_KIND) + ["guard_none", "sverka", "both_active"]:
            t = TX.alert("r1", kind, reasons.get(kind, "x"), ["2100"])
            self.assertTrue(t.startswith("Реклама по заявке r1:"), t)
            self.assertTrue("Ads Manager" in t or "крутится" in t, (kind, t))
            self.assertLessEqual(len(t), 330, (kind, t))
            self.assertNotIn("\n", t)


if __name__ == "__main__":
    unittest.main()
