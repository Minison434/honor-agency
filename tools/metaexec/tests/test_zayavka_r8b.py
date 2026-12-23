"""ТЗ R8B: причина отказа по сроку — то, что мешало на ПОСЛЕДНЕМ запуске; «включена» вместо «крутится»
там, где статус не читали; повторная подача закрытого номера — один ответ «подайте с новым номером».

Всё через AQ.run_once (ZarBase: настоящая команда доставки, приёмка через FakePaperclip). Окно кабинета —
00:xx UTC (window_off=False в классе причин); NOW = 12:00 UTC, первое окно — NOW+12 ч, потом каждые 24 ч.
Падает на 1ecc0e5 (до кода): старые тексты, «приёмку отозвали», ответ на повторную подачу.
"""
import os
import unittest
from datetime import timedelta

from metaexec import texts as TX
from tests.test_executor import NOW
from tests.zayavka_base import ZarBase, at_str
from tests.fakepaperclip import accept_comment

H = timedelta(hours=1)
WIN1 = NOW + timedelta(hours=12)          # первое окно (00:00 UTC следующего дня)
WIN2 = NOW + timedelta(hours=36)          # второе окно
REFUSED = "Заявка r1: не выполнена за 50 ч, причина: {}. Подайте заявку с новым номером, когда причина уйдёт."
DONE = "Заявка r1: замена сделана, новая реклама включена вместо старой."
REPEAT = "Заявка r1: по этому номеру ответ уже был, подайте с новым номером."


class ReasonBase(ZarBase):
    """Причины: окно кабинета настоящее (00:xx UTC), Meta и приёмка по расписанию."""

    def setUp(self):
        super().setUp()
        self.window_off = False
        self.put_req("r1", NOW)
        self.net_at = set()
        self.stop_at = set()

    def hook(self, t):
        if t in self.net_at:
            self.net_down()
        else:
            self.uninject()
        stop = os.path.join(self.data, "STOP")
        if t in self.stop_at:
            open(stop, "w", encoding="utf-8").close()
        elif os.path.exists(stop):
            os.remove(stop)

    def play(self, hours, pc_at=None):
        """Почасовой расписание с NOW; pc_at(t) — приёмка на запуск (по умолчанию свежая)."""
        for k in range(hours + 1):
            t = NOW + k * H
            self.hook(t)
            pc = pc_at(t) if pc_at else self.pc(t)
            self.go(t, pc=pc)
            self.assertIsNone(self.exc, repr(self.exc))
        self.uninject()
        return self.sent_r1()


class ReasonLastRun(ReasonBase):
    def test_revoked_acceptance_named(self):
        """Приёмка была 2 ч, потом её отозвали: причина — «приёмку отозвали», не «не время замены»."""
        m = self.play(50, pc_at=lambda t: self.pc(t) if t <= NOW + 2 * H else self.pc(t, comments=[]))
        self.assertEqual(m, [REFUSED.format("приёмку отозвали")])

    def test_stop_then_window_done_no_stop_named(self):
        """STOP на первом окне, дальше приёмка действует: во втором окне замена — «замена сделана»,
        «остановлено» не называем."""
        self.stop_at = {WIN1}
        m = self.play(50)
        self.assertEqual(m, [DONE])
        self.assertNotIn("остановлено", " ".join(self.sent_all()))

    def test_net_in_window_then_window_closed(self):
        """Сбой сети в окне, потом «вне окна»: назвать сбой сети, не «не время замены»."""
        self.net_at = {WIN1, WIN2}
        m = self.play(50)
        self.assertEqual(m, [REFUSED.format("сеть или сбой Meta")])

    def test_aged_acceptance_last_before_aging(self):
        """Приёмка старше 48 ч (комментарий от первого запуска): причина — последняя до старения."""
        self.net_at = {WIN1, WIN2}
        fixed = lambda t: self.pc(t, comments=[accept_comment(self.h1, at_str(NOW))])
        m = self.play(50, pc_at=fixed)
        self.assertEqual(m, [REFUSED.format("сеть или сбой Meta")])

    def test_never_accepted(self):
        """Приёмки не было ни разу: «приёмки нет»."""
        m = self.play(50, pc_at=lambda t: self.pc(t, comments=[]))
        self.assertEqual(m, [REFUSED.format("приёмки нет")])

    def test_paperclip_down(self):
        """Paperclip лежит всё время: «Paperclip не отвечает»."""
        class Down:
            def __call__(self, req, timeout):
                raise OSError("net")
        m = self.play(50, pc_at=lambda t: Down())
        self.assertEqual(m, [REFUSED.format("Paperclip не отвечает")])


class RepeatSubmission(ZarBase):
    """Повторная подача закрытого номера: один ответ, замены нет; старый файл на месте — молчит."""

    def setUp(self):
        super().setUp()
        self.put_req("r1", NOW)

    def test_resubmit_after_done_one_answer(self):
        self.go(NOW)
        self.assertEqual(self.sent_r1(), [DONE])
        posts = len(self.posts())
        os.remove(os.path.join(self.req, "r1.json"))
        self.go(NOW + H)
        self.put_req("r1", NOW + 2 * H)
        self.go(NOW + 2 * H)
        self.go(NOW + 3 * H)
        self.assertEqual(self.sent_r1(), [DONE, REPEAT])
        self.assertEqual(len(self.posts()), posts)

    def test_old_file_72h_silent(self):
        self.go(NOW)
        for k in range(1, 72):
            self.go(NOW + k * H)
        self.assertEqual(self.sent_r1(), [DONE])

    def test_seen_only_done_first_pass_silent(self):
        """Закрытие есть только в auto.seen (учёта нет): первый проход молча запоминает файл."""
        self.go(NOW)
        os.remove(os.path.join(self.data, "auto.queue.jsonl"))
        self.go(NOW + H)
        self.go(NOW + 2 * H)
        self.assertEqual(self.sent_r1(), [DONE])


class Texts(unittest.TestCase):
    def test_done_text(self):
        self.assertEqual(TX.done("r1"), DONE)

    def test_rolled_text(self):
        self.assertEqual(TX.rolled("r1"), "Заявка r1: замену отменили, старая реклама включена как была. "
                                          "Подайте заявку с новым номером.")

    def test_review_old_and_new_formulations(self):
        self.assertEqual(TX.review_fact("r1", "old"), "Заявка r1: замена не доведена, включена старая реклама, "
                                                      "новая не включена. Идут ли показы, проверьте в Ads Manager.")
        self.assertIn("новая реклама включена вместо старой", TX.review_fact("r1", "new"))

    def test_review_unread_no_krutitsya(self):
        self.assertNotIn("крутится", TX.review_fact("r1", "unread"))

    def test_review_none_alarm_says_no_shows(self):
        """Открыта тревога «ни одна не крутится»: итог не говорит «идут ли показы»."""
        t = TX.review_fact("r1", "old", none_alarm=True)
        self.assertIn("показы сейчас не идут", t)
        self.assertNotIn("Идут ли показы", t)

    def test_none_active_and_pair_no_krutitsya(self):
        self.assertNotIn("крутится", TX.alert("r1", "none_active"))
        self.assertIn("показы сейчас не идут", TX.alert("r1", "none_active"))
        pair = TX.alert("r1", "sverka", "обе группы ACTIVE: старая 2100 и новая 5001; "
                                         "новая 5001 поставлена на паузу")
        self.assertIn("включена старая реклама, новая не включена", pair)
        self.assertNotIn("крутится", pair)

    def test_guard_none_keeps_word_when_read(self):
        """guard_none читает effective_status: «не крутится» допустимо."""
        self.assertIn("не крутится ни одна реклама",
                      TX.alert("r1", "guard_none", "ни одна группа не крутится: старая 2100 PAUSED"))

    def test_no_zanovo_anywhere(self):
        samples = [TX.rolled("r1"), TX.refused_deadline("r1", "приёмки нет"), TX.refused_week("r1", "01.01.2027"),
                   TX.refused_removed("r1"), TX.refused_accept("r1"), TX.refused_unreadable("r1"),
                   TX.refused_repeat("r1"), TX.refused_other("r1")]
        samples += [TX.alert("r1", k, "x") for k in list(TX.ALERT_KIND) + list(TX.REQUEST_KINDS)]
        for s in samples:
            self.assertNotIn("заново", s, s)


if __name__ == "__main__":
    unittest.main()
