"""ТЗ раздел 1 (тексты) — правило текста для КАЖДОГО доставляемого сообщения.

Собираем сообщения разных видов (исход, тревога по паре, системные, «Восстановилось») из настоящих
запусков и проверяем: не больше 2 строк; нет слов outcome, defer, ledger, targeting, «HON-»;
начало — «Заявка <id>: », «Реклама по заявке <id>: », «Автомат: » или «Восстановилось: ».
Префикс «напоминание: » перед текстом допускается (повтор того же сообщения)."""
import os
import re
from datetime import timedelta

from tests.zayavka_base import ZarBase
from tests.test_executor import NOW

H = timedelta(hours=1)
FORBIDDEN = re.compile(r"outcome|defer|ledger|targeting|HON-", re.IGNORECASE)
START = re.compile(r"^(Заявка \S+: |Реклама по заявке \S+: |Автомат: |Восстановилось: )")
REMIND = re.compile(r"^напоминание: ", re.IGNORECASE)


def text_problems(msg):
    out = []
    if len(msg.split(" | ")) > 2:
        out.append("больше 2 строк")
    if FORBIDDEN.search(msg):
        out.append("запрещённое слово")
    body = REMIND.sub("", msg)
    if not START.match(body):
        out.append("нет начала «Заявка / Реклама по заявке / Автомат / Восстановилось»")
    return out


class TekstyTests(ZarBase):
    def check_all(self, label):
        msgs = self.sent_all()
        self.assertTrue(msgs, label + ": ни одного сообщения, проверять нечего")
        bad = [(m[:160], text_problems(m)) for m in msgs if text_problems(m)]
        self.assertEqual(bad, [], label + ": сообщения не по правилу текста")

    def test_no_accept_messages(self):
        self.put_r1(NOW)
        for k in range(0, 60):
            self.go(NOW + k * H, pc=self.pc(NOW + k * H, comments=[]))
        self.check_all("нет приёмки")

    def test_paperclip_down_messages(self):
        self.put_r1(NOW)
        for k in range(0, 60):
            self.go(NOW + k * H, pc=self.pc(NOW + k * H, status=500))
        self.check_all("Paperclip лежит")

    def test_refused_and_removed_messages(self):
        self.put_r1(NOW)
        pc = self.pc(NOW)
        pc.issue["executionState"]["lastDecisionOutcome"] = "rejected"
        self.go(NOW, pc=pc)
        self.check_all("отказ приёмки")

    def test_removed_file_message(self):
        self.put_r1(NOW)
        self.go(NOW, pc=self.pc(NOW, comments=[]))
        os.remove(os.path.join(self.req, "r1.json"))
        self.go(NOW + H, pc=self.pc(NOW + H, comments=[]))
        self.check_all("файл убран")

    def test_done_message(self):
        self.put_r1(NOW)
        self.go(NOW, pc=self.pc(NOW))
        self.go(NOW + H, pc=self.pc(NOW + H, comments=[]))
        self.check_all("замена сделана")

    def test_meta_blind_and_recovered_messages(self):
        self.put_r1(NOW)
        self.inject(2)
        for m in range(0, 4 * 60, 30):
            self.go(NOW + timedelta(minutes=m), pc=self.pc(NOW))
        self.uninject()
        for m in range(241, 300, 30):
            self.go(NOW + timedelta(minutes=m), pc=self.pc(NOW))
        self.check_all("слепота Meta и восстановление")

    def test_weekly_wait_message(self):
        self.put_r1(NOW)
        self.inject(100)
        for k in range(0, 60):
            self.go(NOW + k * H, pc=self.pc(NOW + k * H))
        self.uninject()
        self.check_all("код 100")

    def test_system_disk_message(self):
        from tests.test_zayavka_sboi import crash_on_nth_append
        self.put_r1(NOW)
        with crash_on_nth_append(1):
            self.go(NOW, pc=self.pc(NOW))
        self.go(NOW + H, pc=self.pc(NOW + H))
        self.check_all("диск полон")
