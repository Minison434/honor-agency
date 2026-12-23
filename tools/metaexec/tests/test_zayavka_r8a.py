"""ТЗ R8A: у тревоги есть владелец, предел раз в сутки по отпечатку, запасное состояние в памяти,
диск по errno, без data/diskfull.stamp.

Всё через AQ.run_once / AQ.run_guard (настоящая команда alert_delivery, настоящая приёмка через
FakePaperclip) и через N.deliver там, где нужна точная проверка состояния доставки.
Падает на 1a6f493 (до кода).
"""
import builtins
import errno
import json
import os
import tempfile
from datetime import timedelta
from unittest import mock

from metaexec import autoqueue as AQ
from metaexec import config as CFG
from metaexec import notify as N
from metaexec import texts as TX
from metaexec.errors import Refusal
from metaexec.graph import GraphError
from tests import test_replace as TR
from tests.fakemeta import FakeFactory
from tests.fakepaperclip import FakePaperclip, accept_comment, good_issue
from tests.test_autoqueue import AutoBase
from tests.test_executor import NOW, make_prop

H = timedelta(hours=1)
M = timedelta(minutes=1)
D = timedelta(days=1)
SH = "cat >> {o}; echo ---- >> {o}"
GUARD_OK = "guard.ok"
ENOSPC_TXT = "Освободите место на диске."
IO_TXT = "не могу записать файл, скажите разработчику агентства."
ADS_TXT = "Сторож за рекламой сейчас не следит, проверьте её в Ads Manager."


class PC:
    """Paperclip-фейк: props[pid] = (proposal, h); add — решение приёмки в Paperclip."""

    def __init__(self):
        self.props, self.p = {}, {}

    def add(self, pid, at=None):
        p, h = self.props[pid]
        i = good_issue(p["issue"], "metaexec: %s %s" % (p["client"], pid))
        i["executionState"]["lastDecisionOutcome"] = "approved"
        i["status"] = "done"
        self.p[p["issue"]] = (i, [accept_comment(h, at.strftime("%Y-%m-%dT%H:%M:%S.000Z"))] if at else [])

    def __call__(self, req, timeout):
        issue = next(iter(self.p))
        return FakePaperclip(*self.p[issue])(req, timeout)


def dead_factory(allow):
    class B:
        def get(s, *x, **k):
            raise GraphError(None, "net")
        get_all = post = get
    return B()


class R8Base(AutoBase):
    def setUp(self):
        super().setUp()
        self.out = os.path.join(self.dir, "sent.txt")
        self.fb = os.path.join(self.dir, "fallback")
        self.lines = []

    def conf(self):
        c = self.cfg()
        c["alert_delivery"] = {"command": ["/bin/sh", "-c", SH.format(o=self.out)], "timeout_sec": 5,
                               "budget_sec": 60, "fallback_state_dir": self.fb}
        return c

    def msgs(self):
        if not os.path.exists(self.out):
            return []
        return [m.strip() for m in open(self.out, encoding="utf-8").read().split("----") if m.strip()]

    def state(self):
        with open(os.path.join(self.data, "delivery.json"), encoding="utf-8") as f:
            return json.load(f)

    def el(self, key, reason="причина один", kind="guard_none", sev=2):
        return {"key": key, "text": "тревога " + reason, "kind": kind, "groups": ["2100"], "reason": reason,
                "sev": sev, "ts": None}

    def dv(self, t, elements, role="auto", complete=True, resolved=None):
        return N.deliver(self.conf()["alert_delivery"], self.data, elements, t, self.lines.append, [],
                         resolved, role=role, complete=complete)

    def aqp(self, now, pc=None, factory=None):
        self.lines = []
        return AQ.run_once(self.conf(), self.token, self.key, paperclip_opener=pc or PC(), opener=self.opener,
                           now=now, out=self.lines.append, clock=self.ft.clock_for(now - timedelta(seconds=self.ft.t)),
                           sleep=self.ft.sleep, graph_factory=factory or FakeFactory(self.meta))

    def gd(self, now, factory=None):
        self.lines = []
        return AQ.run_guard(self.conf(), self.token, self.opener, now=now, out=self.lines.append,
                            sleep=self.ft.sleep, graph_factory=factory or FakeFactory(self.meta))

    def mk(self, pc, pid, gid, t):
        p, h = make_prop([TR.rep_action(gid)], pid=pid)
        self.put(pid + ".json", {"id": pid, "kind": "replace", "proposal": p}, mtime=t.timestamp() - 60)
        pc.props[pid] = (p, h)


class DeliverOwnerTests(R8Base):
    def test_gone_set_only_by_owner_that_checked(self):
        t0 = NOW
        self.dv(t0, [self.el("k1")], role="auto")
        self.assertEqual(self.state()["k1"].get("owners"), ["auto"])
        self.dv(t0 + H, [], role="guard", complete=True)  # guard не владелец ключа: gone не ставит
        self.assertFalse(self.state()["k1"].get("gone"))
        self.dv(t0 + H, [], role="auto", complete=False)  # владелец, но запуск не закончил проверку
        self.assertFalse(self.state()["k1"].get("gone"))
        self.dv(t0 + H, [], role="auto", complete=True)   # владелец и проверил
        self.assertTrue(self.state()["k1"].get("gone"))

    def test_first_message_always_goes(self):
        self.dv(NOW, [self.el("k1")])
        self.assertEqual(len(self.msgs()), 1)

    def test_new_key_and_new_fingerprint_go_at_once(self):
        self.dv(NOW, [self.el("k1")])
        self.dv(NOW + H, [self.el("k2")])
        self.assertEqual(len(self.msgs()), 2)
        self.dv(NOW + 2 * H, [self.el("k1", reason="другая причина")])
        self.assertEqual(len(self.msgs()), 3)

    def test_same_cause_open_alarm_reminds_once_a_day(self):
        """R9: тот же отпечаток, тревога открыта — не чаще раза в сутки (напоминание), отдельной истории нет."""
        self.dv(NOW, [self.el("k1")])
        self.dv(NOW + H, [self.el("k1")])
        self.assertEqual(len(self.msgs()), 1, "открытая тревога с той же причиной раньше суток не шлём")
        self.dv(NOW + 25 * H, [self.el("k1")])
        self.assertEqual(len(self.msgs()), 2)
        self.assertTrue(self.msgs()[1].startswith("напоминание: "), self.msgs())
        self.assertNotIn("_fp", self.state())

    def test_recovered_then_reopen_waits_hour_then_goes(self):
        """R9: мигание — пол 1 ч после «Восстановилось» (не сутки); отметка часа — от «Восстановилось»."""
        self.dv(NOW, [self.el("k1")])
        self.dv(NOW + H, [], resolved={"k1": "Восстановилось"})
        self.assertEqual(len(self.msgs()), 2)
        self.dv(NOW + H + 30 * M, [self.el("k1")])          # переоткрыли через 30 мин: придержано
        self.assertEqual(len(self.msgs()), 2)
        self.dv(NOW + 2 * H, [self.el("k1")])               # час прошёл, открыто: уходит
        self.assertEqual(len(self.msgs()), 3)
        self.assertFalse(self.msgs()[2].startswith("напоминание: "), self.msgs())

    def test_recovered_needs_delivered_and_checked_run(self):
        self.dv(NOW, [self.el("k1")], role="guard")
        self.dv(NOW + H, [], role="auto", complete=False, resolved={"k1": "Восстановилось"})
        self.assertEqual(len(self.msgs()), 1, "запуск не закончил проверку: «Восстановилось» не шлём")
        self.dv(NOW + 2 * H, [], role="auto", complete=True, resolved={"k2": "Восстановилось"})
        self.assertEqual(len(self.msgs()), 1, "k2 никому не сообщали: «Восстановилось» не шлём")
        self.dv(NOW + 3 * H, [], role="auto", complete=True, resolved={"k1": "Восстановилось"})
        self.assertEqual(len(self.msgs()), 2)


class FallbackTests(R8Base):
    def bad_data_writes(self):
        real = builtins.open

        def opener(f, mode="r", *a, **k):
            if str(f).startswith(self.data) and any(c in mode for c in "wa+"):
                raise OSError(errno.ENOSPC, "No space")
            return real(f, mode, *a, **k)
        return mock.patch("builtins.open", opener)

    def test_fallback_used_when_data_dir_unwritable(self):
        with self.bad_data_writes():
            self.dv(NOW, [self.el("k1")])
            self.dv(NOW + H, [self.el("k1")])
        self.assertEqual(len(self.msgs()), 1)
        files = os.listdir(self.fb)
        self.assertEqual(len(files), 1)
        self.assertTrue(files[0].startswith("delivery-"))
        self.assertEqual(os.stat(self.fb).st_mode & 0o077, 0)
        self.assertFalse(os.path.exists(os.path.join(self.data, "delivery.json")))

    def test_fallback_symlink_refused(self):
        other = os.path.join(self.dir, "other")
        os.mkdir(other)
        os.symlink(other, self.fb)
        with self.bad_data_writes():
            self.dv(NOW.replace(hour=10), [self.el("k1")])
        self.assertEqual(self.msgs(), [], "ссылка вместо папки: не используем, в 10 UTC молчим")
        self.assertEqual(os.listdir(other), [])

    def test_fallback_foreign_perms_refused(self):
        os.mkdir(self.fb, 0o755)
        os.chmod(self.fb, 0o755)
        with self.bad_data_writes():
            self.dv(NOW.replace(hour=10), [self.el("k1")])
        self.assertEqual(self.msgs(), [], "права с group/other: не используем")

    def test_both_unavailable_only_at_09_and_21(self):
        blocker = os.path.join(self.dir, "afile")
        open(blocker, "w").close()
        self.fb = os.path.join(blocker, "sub")  # mkdir не выйдет
        with self.bad_data_writes():
            self.dv(NOW.replace(hour=10), [self.el("k1")])
            self.assertEqual(self.msgs(), [])
            self.dv(NOW.replace(hour=21), [self.el("k1")])
            self.assertEqual(len(self.msgs()), 1)
            self.dv(NOW.replace(hour=12), [self.el("k2")])
            self.assertEqual(len(self.msgs()), 1)
            self.dv(NOW.replace(hour=9), [self.el("k2")])
            self.assertEqual(len(self.msgs()), 2)

    def test_fallback_state_path_is_hashed_by_data_dir(self):
        with self.bad_data_writes():
            self.dv(NOW, [self.el("k1")])
        name = os.listdir(self.fb)[0]
        other_data = os.path.join(self.dir, "data2")
        os.mkdir(other_data)
        with self.bad_data_writes():
            N.deliver(self.conf()["alert_delivery"], other_data, [self.el("k1")], NOW + H, self.lines.append,
                      [], None, role="auto", complete=True)
        self.assertEqual(len(os.listdir(self.fb)), 2)
        self.assertNotEqual(name, [f for f in os.listdir(self.fb) if f != name][0])

    def test_config_accepts_absolute_fallback_only(self):
        ok = CFG._validate_delivery({"command": ["x"], "fallback_state_dir": "/dev/shm/x"})
        self.assertEqual(ok["fallback_state_dir"], "/dev/shm/x")
        with self.assertRaises(Refusal):
            CFG._validate_delivery({"command": ["x"], "fallback_state_dir": "relative"})


class DiskTests(R8Base):
    def disk_run(self, err, now=NOW):
        with mock.patch.object(AQ, "_run", side_effect=OSError(err, "No space")):
            return self.aqp(now)

    def test_enospc_and_edquot_text(self):
        self.disk_run(errno.ENOSPC)
        self.assertTrue(any(ENOSPC_TXT in m for m in self.msgs()), self.msgs())
        self.disk_run(errno.EDQUOT, NOW + 30 * D)
        self.assertTrue(any(ENOSPC_TXT in m for m in self.msgs()[-1:]), self.msgs())

    def test_eacces_erofs_other_text(self):
        self.disk_run(errno.EACCES)
        self.assertTrue(any(IO_TXT in m for m in self.msgs()), self.msgs())
        self.assertFalse(any(ENOSPC_TXT in m for m in self.msgs()), self.msgs())

    def test_ads_phrase_only_when_guard_not_watching(self):
        with open(os.path.join(self.data, GUARD_OK), "w") as f:
            f.write(NOW.isoformat() + "\n")
        self.disk_run(errno.ENOSPC, NOW)
        self.assertFalse(any(ADS_TXT in m for m in self.msgs()), "guard.ok свежий: фразы про рекламу нет")
        os.remove(os.path.join(self.data, GUARD_OK))
        self.disk_run(errno.ENOSPC, NOW + H)
        self.assertTrue(any(ADS_TXT in m for m in self.msgs()), "пульса guard нет: фраза должна быть")

    def test_disk_no_more_than_three_in_48h(self):
        for k in range(48):
            self.disk_run(errno.ENOSPC, NOW + k * H)
        self.assertGreaterEqual(len(self.msgs()), 1)
        self.assertLessEqual(len(self.msgs()), 3, self.msgs()[:3])

    def test_no_diskfull_stamp_after_healthy_run(self):
        self.aqp(NOW)
        self.assertFalse(os.path.exists(os.path.join(self.data, "diskfull.stamp")))


class RepeatTests(R8Base):
    def one(self):
        pc = PC()
        self.mk(pc, "r1", "2100", NOW)
        pc.add("r1", None)
        return pc

    def test_nometa_72h_with_guard_cron_at_most_four(self):
        pc = self.one()
        for k in range(72):
            t = NOW + k * H
            self.aqp(t, pc, dead_factory)
            self.gd(t + 5 * M, dead_factory)
        m = self.msgs()
        self.assertGreaterEqual(len(m), 1, "не замолчать")
        self.assertLessEqual(len(m), 4, [x[:60] for x in m])

    def test_refusal_72h_with_guard_cron_at_most_four(self):
        pc = self.one()
        self.aqp(NOW, pc)
        with open(os.path.join(self.data, "auto.seen"), "a", encoding="utf-8") as f:
            f.write("{broken\n")
        self.mk(pc, "r2", "5001", NOW)
        for k in range(1, 72):
            t = NOW + k * H
            self.aqp(t, pc)
            self.gd(t + 5 * M)
        refusal = [x for x in self.msgs() if "новые замены не запускаются" in x]
        self.assertGreaterEqual(len(refusal), 1)
        self.assertLessEqual(len(refusal), 4, [x[:60] for x in refusal])
