"""Пункты А и Б: битый auto.seen и отказ очереди не молчат; «Восстановилось» после автозакрытия сторожем.
Через публичный путь: run_once, настоящая команда доставки (scripts в ZarBase)."""
import os
from datetime import timedelta

import sys

from metaexec import autoqueue as AQ
from tests.test_storozh import FakeFactory, StorozhBase
from tests.zayavka_base import DELIVERY_SCRIPT, ZarBase
from tests.test_executor import NOW

H = timedelta(hours=1)
MIN = timedelta(minutes=1)


class MolchanieA(ZarBase):
    def seen_path(self):
        return os.path.join(self.data, AQ.SEEN_NAME)

    def test_corrupt_seen_tells_owner_once(self):
        self.put_r1(NOW)
        with open(self.seen_path(), "w", encoding="utf-8") as f:
            f.write("{bad\n")
        for m in range(0, 3 * 60 + 1, 60):
            self.go(NOW + m * MIN, pc=self.pc(NOW))
        msgs = [m for m in self.sent_all() if m.startswith("Автомат:")]
        self.assertEqual(len(msgs), 1, "битый auto.seen молча: " + repr(self.sent_all()))
        self.assertNotIn("auto.seen", msgs[0])  # П.5: сырая причина — в файл результата, не владельцу

    def test_after_repair_queue_goes_on(self):
        self.put_r1(NOW)
        with open(self.seen_path(), "w", encoding="utf-8") as f:
            f.write("{bad\n")
        self.go(NOW, pc=self.pc(NOW))
        os.remove(self.seen_path())
        self.go(NOW + H, pc=self.pc(NOW + H))
        self.assertIsNone(self.exc, repr(self.exc))
        self.assertTrue(any(m.startswith("Заявка r1:") for m in self.sent_all()),
                        "после починки очередь не пошла: " + repr(self.sent_all()))

    def test_unreadable_requests_dir_tells_owner(self):
        self.put_r1(NOW)
        cfg = self.cfg_d()
        cfg["auto_queue"]["requests_dir"] = os.path.join(self.dir, "no-such-dir")
        self.go(NOW, cfg=cfg, pc=self.pc(NOW))
        self.assertTrue(any(m.startswith("Автомат:") for m in self.sent_all()),
                        "сбой чтения заявок молча: " + repr(self.sent_all()))


class MolchanieB(StorozhBase):
    """Сторож сам закрыл guard_unread (Meta прочитана, реклама крутится): «Восстановилось» один раз,
    и только если тревога до этого была доставлена."""

    def cfg(self, **kw):
        c = super().cfg(**kw)
        cmd = [sys.executable, "-c", "import sys; sys.exit(1)"] if getattr(self, "broken", False) \
            else [sys.executable, self.script, self.log]
        c["alert_delivery"] = {"command": cmd, "timeout_sec": 5}
        return c

    def setUp(self):
        super().setUp()
        self.script = os.path.join(self.dir, "deliver.py")
        self.log = os.path.join(self.dir, "sent.txt")
        with open(self.script, "w", encoding="utf-8") as f:
            f.write(DELIVERY_SCRIPT)

    def sent_all(self):
        if not os.path.exists(self.log):
            return []
        with open(self.log, encoding="utf-8") as f:
            return f.read().splitlines()

    def kinds(self):
        return [a["kind"] for a in AQ.list_alerts(self.journal, self.data, self.res)]

    def done(self):
        h = self.put_r1()
        self.assertEqual(self.run_aq(pc=self.pc(h)), 0, self.lines)
        return h

    def test_self_close_recovered_once(self):
        self.fresh()
        self.done()
        self.meta.net = True
        for i in (1, 61, 122):
            self.run_aq(now=NOW + timedelta(minutes=i))
        self.assertTrue(self.sent_all(), "тревога не доставлена")
        self.meta.net = False
        self.run_aq(now=NOW + timedelta(minutes=125))
        self.run_aq(now=NOW + timedelta(minutes=130))
        self.assertEqual(self.kinds(), [], self.lines)
        rec = [m for m in self.sent_all() if m.startswith("Восстановилось") and "заявки r1" in m]
        self.assertEqual(len(rec), 1, self.sent_all())

    def test_manual_close_sends_nothing(self):
        self.fresh()
        self.done()
        self.meta.net = True
        for i in (1, 61, 122):
            self.run_aq(now=NOW + timedelta(minutes=i))
        self.assertEqual(self.kinds(), ["guard_unread"], self.lines)
        self.meta.net = False
        aid = AQ.list_alerts(self.journal, self.data, self.res)[0]["action_id"]
        AQ.close_alert(self.journal, NOW + timedelta(minutes=130), aid, "проверил вручную", cfg=self.cfg(),
                       factory=FakeFactory(self.meta), confirm_off=True)
        self.run_aq(now=NOW + timedelta(minutes=135))
        self.assertEqual(self.kinds(), [], self.lines)
        self.assertEqual([m for m in self.sent_all() if "заявки r1" in m and m.startswith("Восстановилось")], [])

    def test_not_delivered_alarm_no_recovered(self):
        self.fresh()
        self.done()
        self.broken = True  # доставка падает: тревога не доходит до владельца
        self.meta.net = True
        for i in (1, 61, 122):
            self.run_aq(now=NOW + timedelta(minutes=i))
        self.assertEqual(self.kinds(), ["guard_unread"], self.lines)
        self.broken = False
        self.meta.net = False
        self.run_aq(now=NOW + timedelta(minutes=125))
        self.assertEqual(self.kinds(), [], self.lines)
        self.assertEqual([m for m in self.sent_all() if "заявки r1" in m and m.startswith("Восстановилось")],
                         [], self.sent_all())

    def test_guard_run_closes_then_auto_adds_nothing(self):
        self.fresh()
        self.done()
        self.meta.net = True
        for i in (1, 61, 122):
            self.run_aq(now=NOW + timedelta(minutes=i))
        self.meta.net = False
        AQ.run_guard(self.cfg(), self.token, self.opener, now=NOW + timedelta(minutes=125),
                     out=self.lines.append)
        self.assertEqual(self.kinds(), [], self.lines)
        self.run_aq(now=NOW + timedelta(minutes=130))
        rec = [m for m in self.sent_all() if m.startswith("Восстановилось") and "заявки r1" in m]
        self.assertEqual(len(rec), 1, self.sent_all())
