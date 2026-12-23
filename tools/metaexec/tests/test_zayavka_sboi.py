"""ТЗ раздел 4 — сбои: падение после записи учёта, битая/оборванная строка очереди, диск полон,
доставка падает N раз, пороги слепоты (2 ч / 6 ч), «Восстановилось», без TypeError в _finish.

Через публичные пути: run_once, настоящая команда доставки (скрипт), FakePaperclip, FakeMeta."""
import errno
import glob
import os
from datetime import timedelta
from unittest import mock

from metaexec import autoqueue as AQ
from metaexec.journal import Journal
from tests.zayavka_base import ZarBase
from tests.test_executor import NOW

H = timedelta(hours=1)
QUEUE = "auto.queue.jsonl"
FLAKY = """import os, sys
counter = sys.argv[3]
n = int(open(counter).read()) if os.path.exists(counter) else 0
open(counter, 'w').write(str(n + 1))
if n < int(sys.argv[4]):
    sys.exit(1)
with open(sys.argv[1], 'a', encoding='utf-8') as f:
    f.write(sys.stdin.read().replace('\\n', ' | ') + '\\n')
"""


def crash_on_nth_append(n):
    """Journal.append падает (нет места) на n-м вызове; остальные записи идут как обычно."""
    orig = Journal.append
    cnt = {"k": 0}

    def app(self, rec):
        cnt["k"] += 1
        if cnt["k"] == n:
            raise OSError(errno.ENOSPC, "нет места на диске")
        return orig(self, rec)

    return mock.patch.object(Journal, "append", app)


class SboiTests(ZarBase):
    def r1_msgs(self):
        return self.sent_r1()

    def queue_path(self):
        return os.path.join(self.data, QUEUE)

    # --- падение после каждой записи учёта
    def crash_after_write(self, n):
        self.put_r1(NOW)
        with crash_on_nth_append(n):
            self.go(NOW, pc=self.pc(NOW))
        for k in range(1, 6):
            self.go(NOW + k * H, pc=self.pc(NOW + k * H))
        self.assertEqual(len(self.r1_msgs()), 1,
                         "падение на записи {}: нужно ровно одно «Заявка r1:», есть {}: {}".format(
                             n, len(self.r1_msgs()), self.sent_all()))

    # --- битая и оборванная строка очереди
    def test_broken_line_file_moved_and_message_sent(self):
        self.put_r1(NOW)
        with open(self.queue_path(), "w", encoding="utf-8") as f:
            f.write('{"id": "x", "bad\n')
        self.go(NOW, pc=self.pc(NOW, comments=[]))
        self.assertTrue(glob.glob(self.queue_path() + ".bad-*"), "битый файл не ушёл в *.bad-*")
        self.assertTrue(any(m.startswith("Автомат:") or "_ledger" in m for m in self.sent_all()),
                        "нет сообщения о битой строке: " + repr(self.sent_all()))

    def test_torn_tail_keeps_whole_lines(self):
        h = self.put_r1(NOW)
        good = '{"id": "r1", "sha": "%s", "state": "seen"}\n' % h
        with open(self.queue_path(), "w", encoding="utf-8") as f:
            f.write(good + '{"id": "r1", "sha": "tru')
        self.go(NOW, pc=self.pc(NOW, comments=[]))
        with open(self.queue_path(), encoding="utf-8") as f:
            text = f.read()
        self.assertIn(good.strip(), text, "целая строка потеряна")
        self.assertTrue(any(m.startswith("Автомат:") or "_ledger" in m for m in self.sent_all()),
                        "нет сообщения об оборванной строке: " + repr(self.sent_all()))

    # --- диск полон
    def test_disk_full_sends_system_message_no_typeerror(self):
        self.put_r1(NOW)
        with crash_on_nth_append(1):
            self.go(NOW, pc=self.pc(NOW))
        self.go(NOW + H, pc=self.pc(NOW + H))
        self.assertIsNone(self.exc, "диск полон: запуск упал: {!r}".format(self.exc))
        self.assertTrue(any(m.startswith("Автомат:") for m in self.sent_all()),
                        "диск полон без сообщения «Автомат:»: " + repr(self.sent_all()))

    # --- доставка падает N раз, потом ушла ровно раз
    def test_delivery_fails_three_times_then_sent_once(self):
        with open(self.script, "w", encoding="utf-8") as f:
            f.write(FLAKY)
        counter = os.path.join(self.dir, "counter.txt")
        self.put_r1(NOW)
        cfg = self.cfg()
        cfg["alert_delivery"] = {"command": ["python3", self.script, self.log, "x", counter, "3"],
                                 "timeout_sec": 5}
        self.go(NOW, pc=self.pc(NOW), cfg=cfg)
        for k in range(1, 12):
            self.go(NOW + k * H, pc=self.pc(NOW + k * H), cfg=cfg)
        self.assertEqual(len(self.r1_msgs()), 1,
                         "доставка: нужна одна успешная отправка, есть {}: {}".format(
                             len(self.r1_msgs()), self.sent_all()))

    # --- пороги слепоты
    def test_meta_blind_quiet_under_two_hours(self):
        self.put_r1(NOW)
        self.inject(2)
        for m in (0, 30, 60, 90, 119):
            self.go(NOW + m * timedelta(minutes=1), pc=self.pc(NOW))
        self.uninject()
        self.assertEqual(self.sent_all(), [], "слепота Meta: тревога раньше 2 ч: {}".format(self.sent_all()))

    def test_meta_blind_alarm_at_two_hours(self):
        self.put_r1(NOW)
        self.inject(2)
        for m in (0, 30, 60, 90, 120, 121):
            self.go(NOW + m * timedelta(minutes=1), pc=self.pc(NOW))
        self.uninject()
        self.assertTrue(any("Реклама по заявке r1" in m or "Автомат" in m for m in self.sent_all()),
                        "слепота Meta дольше 2 ч без тревоги: {}".format(self.sent_all()))

    def test_key_unreadable_quiet_under_six_hours(self):
        self.put_r1(NOW)
        self.key = os.path.join(self.dir, "missing.key")
        for m in range(0, 6 * 60, 60):
            self.go(NOW + timedelta(minutes=m), pc=self.pc(NOW))
        self.assertEqual(self.sent_all(), [], "ключ Paperclip: тревога раньше 6 ч: {}".format(self.sent_all()))

    def test_key_unreadable_alarm_at_six_hours(self):
        self.put_r1(NOW)
        self.key = os.path.join(self.dir, "missing.key")
        for m in range(0, 7 * 60 + 1, 60):
            self.go(NOW + timedelta(minutes=m), pc=self.pc(NOW))
        self.assertTrue(self.sent_all(), "ключ Paperclip нечитаем 7 ч без тревоги")

    # --- «Восстановилось» только после доставленной тревоги и успешного чтения
    def test_recovered_sent_once_after_alarm(self):
        self.put_r1(NOW)
        self.inject(2)
        for m in range(0, 3 * 60 + 1, 30):
            self.go(NOW + timedelta(minutes=m), pc=self.pc(NOW))
        before = len(self.sent_all())
        self.uninject()
        for m in range(181, 260, 30):
            self.go(NOW + timedelta(minutes=m), pc=self.pc(NOW))
        rec = [m for m in self.sent_all() if m.startswith("Восстановилось")]
        self.assertGreaterEqual(before, 1, "тревоги не было")
        self.assertEqual(len(rec), 1, "«Восстановилось» должно прийти один раз: {}".format(self.sent_all()))

    def test_recovered_not_sent_without_alarm(self):
        self.put_r1(NOW)
        self.inject(2)
        self.go(NOW, pc=self.pc(NOW))
        self.uninject()
        self.go(NOW + 10 * H, pc=self.pc(NOW + 10 * H))
        self.assertEqual([m for m in self.sent_all() if m.startswith("Восстановилось")], [],
                         "«Восстановилось» без доставленной тревоги: {}".format(self.sent_all()))


def _mk_crash(n):
    def test(self):
        self.crash_after_write(n)
    test.__doc__ = "падение на записи учёта №{}".format(n)
    return test


for _n in range(1, 6):
    setattr(SboiTests, "test_crash_after_write_{}".format(_n), _mk_crash(_n))


# --- дыры тишины (ТЗ п.А): исход уже в журнале, ТРЕВОГА без текста, нечитаемый файл
QUEUE_NAME = "auto.queue.jsonl"


def _strip_lines(path, pred):
    """Убираем из файла строки, для которых pred(строка) истинна (имитация падения до записи)."""
    if not os.path.exists(path):
        return
    with open(path, encoding="utf-8") as f:
        lines = f.read().splitlines(True)
    with open(path, "w", encoding="utf-8") as f:
        f.writelines(x for x in lines if not pred(x))


class DyrySboi(ZarBase):
    def test_outcome_lost_after_done_gives_one_message(self):
        """А1: замена в журнале с итогом, исход в учёте потерян (падение до записи) — один исход, без дублей."""
        self.put_r1(NOW)
        self.go(NOW, cfg=self.cfg(), pc=self.pc(NOW))  # замена сделана, сообщения пока нет
        self.assertIsNone(self.exc, repr(self.exc))
        qpath = os.path.join(self.data, QUEUE_NAME)
        _strip_lines(qpath, lambda x: '"outcome"' in x and '"r1"' in x)
        _strip_lines(os.path.join(self.data, AQ.SEEN_NAME), lambda x: '"r1"' in x)
        self.go(NOW + H, pc=self.pc(NOW + H))
        self.go(NOW + 2 * H, pc=self.pc(NOW + 2 * H))
        self.assertIsNone(self.exc, repr(self.exc))
        self.assertEqual(len(self.sent_r1()), 1, "исход замены в журнале: надо одно сообщение: {}".format(
            self.sent_all()))
        self.assertIn("замена сделана", self.sent_r1()[0])

    def test_alarm_outcome_closes_request_without_text(self):
        """А2: ТРЕВОГА закрывает заявку записью исхода без текста; сообщением служит тревога журнала."""
        from metaexec import replace as RR
        from tests.test_executor import NOW as N0  # noqa: F401 — одни и те же часы

        def fake_run(prop, ph, cfg, journal, factory, allow, now, **kw):
            base = {"action_id": "r1#1", "proposal": "r1", "hash": ph, "client": "acme", "account": "act_1",
                    "author": "bot", "type": RR.TYPE, "object": "adset", "object_id": "2100"}
            journal.append(dict(base, event="replace_start", ts=now.isoformat()))
            journal.append(dict(base, event="replace_alarm", ts=now.isoformat()))
            return RR.EXIT_ALARM

        self.put_r1(NOW)
        with mock.patch.object(RR, "run", side_effect=fake_run):
            self.go(NOW, pc=self.pc(NOW))
        self.assertIsNone(self.exc, repr(self.exc))
        self.assertEqual(self.sent_r1(), [], "ТРЕВОГА не должна давать текст «Заявка r1:»: {}".format(
            self.sent_all()))
        from metaexec import aqueue as AQUEUE
        self.assertEqual(AQUEUE.waiting(self.data), [], "заявка с ТРЕВОГОЙ висит открытой в учёте")

    def test_unreadable_file_gives_one_message(self):
        """А3 / п.3: файл заявки больше 64 КБ — исход и ровно одно «Заявка r1: не выполнена, ...»."""
        self.put_r1(NOW)  # приёмка берётся из заявки r1 (h1), файл потом портим
        with open(os.path.join(self.req, "r1.json"), "w", encoding="utf-8") as f:
            f.write("x" * 70000)
        self.go(NOW, pc=self.pc(NOW))
        self.go(NOW + H, pc=self.pc(NOW + H))
        self.go(NOW + 2 * H, pc=self.pc(NOW + 2 * H))
        self.assertIsNone(self.exc, repr(self.exc))
        msgs = self.sent_r1()
        self.assertEqual(len(msgs), 1, "нечитаемый файл: надо одно сообщение: {}".format(self.sent_all()))
        self.assertTrue(msgs[0].startswith("Заявка r1: не выполнена, "), msgs[0])

    def test_blind_alarm_names_token_cause(self):
        """п.11: код 190 — «токен или права» в тексте тревоги Meta."""
        self.put_r1(NOW)
        self.inject(190)
        self.go(NOW, pc=self.pc(NOW))
        self.go(NOW + timedelta(minutes=121), pc=self.pc(NOW))
        self.uninject()
        msgs = [m for m in self.sent_all() if m.startswith("Автомат:")]
        self.assertEqual(len(msgs), 1, self.sent_all())
        self.assertIn("токен или права", msgs[0])

    def test_blind_alarm_names_network_cause(self):
        """п.11: без кода (сеть) — «сеть или сбой Meta»."""
        self.put_r1(NOW)
        self.net_down()
        self.go(NOW, pc=self.pc(NOW))
        self.go(NOW + timedelta(minutes=121), pc=self.pc(NOW))
        self.uninject()
        msgs = [m for m in self.sent_all() if m.startswith("Автомат:")]
        self.assertEqual(len(msgs), 1, self.sent_all())
        self.assertIn("сеть или сбой Meta", msgs[0])

    def test_refusal_with_open_requests_tells_owner(self):
        """п.8: отказ запуска при незакрытых заявках — владельцу «Автомат: ...», не молча."""
        self.put_r1(NOW)
        self.go(NOW, pc=self.pc(NOW, comments=[]))  # приёмки нет: заявка ждёт
        self.go(NOW + H, cfg=self.cfg_d(auto_queue=None), pc=self.pc(NOW + H, comments=[]))
        msgs = [m for m in self.sent_all() if m.startswith("Автомат: новые замены не запускаются")]
        self.assertEqual(len(msgs), 1, self.sent_all())
