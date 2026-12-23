"""ТЗ R9: доставка тревог — 24 ч только на непрерывно открытую проблему с той же причиной; после gone,
«Восстановилось» или alert-close память об отправке ключа удаляется; пол 1 ч против мигания (отметка
последней отправки переживает gone); «обе включены» и «ни одна не включена» пола не имеют; смена причины
уходит сразу, auto и guard с разными формулировками не шлют по кругу; отметка из будущего — истёкшая.

Всё на уровне N.deliver: состояние — в памяти (подмена Store, json-туда-обратно), отправка — подмена
send_scrubbed (записывает время и текст). Перебор — по всем шаблонам длиной до 4 из символов z (закрыто),
a (причина A), b (причина B), шагам 10 мин, 1, 2, 12, 25 ч, ролям guard и auto отдельно, 5 суток.
Падает на cc01c70 (до кода).
"""
import itertools
import json
import os
import shutil
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

from metaexec import notify as N

NOW = datetime(2026, 12, 22, 12, 0, tzinfo=timezone.utc)
M = timedelta(minutes=1)
H = timedelta(hours=1)
D = timedelta(days=1)
KEY = "alert|r1|guard_unread"
CONF = {"command": ["unused"], "timeout_sec": 5, "budget_sec": 60}
REM = "напоминание: "
REC_A = "Восстановилось A"


class MemStore:
    """Замена N.Store: состояние в памяти, через json (как на диске)."""
    box = {}

    def __init__(self, conf, data_dir):
        self.key = data_dir

    def load(self):
        raw = MemStore.box.get(self.key)
        return json.loads(raw) if raw else {}

    def save(self, state):
        MemStore.box[self.key] = json.dumps(state, ensure_ascii=False)
        return True


def el(reason, kind="guard_unread", key=KEY, sev=1, once=False):
    e = {"key": key, "text": "тревога: " + reason, "kind": kind, "groups": ["2100"], "reason": reason,
         "sev": sev, "ts": None}
    if once:
        e["once"] = True
    return e


def cause_el(c):
    return el("причина " + c)


class Rig(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="r9-", dir=os.environ.get("TMPDIR") or None)
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.sent = []
        self.at = NOW
        self.lines = []
        MemStore.box.clear()
        for p in (mock.patch.object(N, "Store", MemStore), mock.patch.object(N, "send_scrubbed", self.fake)):
            p.start()
            self.addCleanup(p.stop)

    def fake(self, conf, text, secrets):
        self.sent.append((self.at, text))
        return True, "", False

    def run_at(self, t, els, role="auto", complete=True, resolved=None):
        self.at = t
        return N.deliver(CONF, self.dir, els, t, self.lines.append, [], resolved, role=role, complete=complete)

    def texts(self):
        return [txt for _t, txt in self.sent]

    def is_rec(self, txt):
        return txt.startswith("Восстановилось")

    def is_rem(self, txt):
        return txt.startswith(REM)


class RuleTests(Rig):
    def test_gone_then_same_cause_is_new_alarm_without_reminder_prefix(self):
        self.run_at(NOW, [cause_el("A")])
        self.run_at(NOW + 2 * H, [], role="auto", complete=True)           # владелец проверил: пропала
        self.run_at(NOW + 3 * H, [cause_el("A")])
        self.assertEqual(len(self.sent), 2, self.texts())
        self.assertFalse(self.is_rem(self.texts()[1]), "после gone это новая тревога, не напоминание")

    def test_reminder_only_for_continuously_open_problem_after_24h(self):
        self.run_at(NOW, [cause_el("A")])
        self.run_at(NOW + 23 * H, [cause_el("A")])
        self.assertEqual(len(self.sent), 1)
        self.run_at(NOW + 24 * H, [cause_el("A")])
        self.assertEqual(len(self.sent), 2)
        self.assertTrue(self.is_rem(self.texts()[1]), self.texts())

    def test_recovered_is_not_delayed_and_counts_into_the_hour(self):
        self.run_at(NOW, [cause_el("A")])
        self.run_at(NOW + 10 * M, [], resolved={KEY: REC_A})
        self.assertEqual(len(self.sent), 2, "«Восстановилось» уходит сразу, полом не задерживается")
        self.assertTrue(self.is_rec(self.texts()[1]))
        self.run_at(NOW + 30 * M, [cause_el("A")])
        self.assertEqual(len(self.sent), 2, "переоткрыли через 20 мин после «Восстановилось»: пол 1 ч")
        self.run_at(NOW + 70 * M, [cause_el("A")])
        self.assertEqual(len(self.sent), 3, "после часа от «Восстановилось» — ушло")
        self.assertFalse(self.is_rem(self.texts()[2]))

    def test_recovered_then_reopen_after_hour_goes_at_once(self):
        self.run_at(NOW, [cause_el("A")])
        self.run_at(NOW + 10 * M, [], resolved={KEY: REC_A})
        self.run_at(NOW + 10 * M + H + M, [cause_el("A")])  # час от «Восстановилось» прошёл
        self.assertEqual(len(self.sent), 3, "суточного мигания больше нет")

    def test_held_message_is_sent_on_first_run_after_hour_if_still_open(self):
        self.run_at(NOW, [cause_el("A")])
        self.run_at(NOW + 10 * M, [], resolved={KEY: REC_A})
        self.run_at(NOW + 20 * M, [cause_el("A")])                 # в пределах часа: придержано
        self.run_at(NOW + 40 * M, [], role="auto", complete=True)  # пропала, владелец проверил
        self.run_at(NOW + 50 * M, [cause_el("A")])                 # снова, всё ещё в пределах часа
        self.assertEqual(len(self.sent), 2)
        self.run_at(NOW + 71 * M, [cause_el("A")])                 # час прошёл, проблема открыта
        self.assertEqual(len(self.sent), 3)

    def test_held_message_is_dropped_if_problem_closes_before_hour(self):
        self.run_at(NOW, [cause_el("A")])
        self.run_at(NOW + 10 * M, [], resolved={KEY: REC_A})
        self.run_at(NOW + 20 * M, [cause_el("A")])
        self.run_at(NOW + 40 * M, [], role="auto", complete=True)
        self.run_at(NOW + 3 * H, [], role="auto", complete=True)
        self.assertEqual(len(self.sent), 2, "проблема закрылась до часа: лишнего не шлём")

    def test_alert_close_forget_removes_floor_only_for_that_alert(self):
        self.run_at(NOW, [cause_el("A")])
        self.run_at(NOW + 10 * M, [], resolved={KEY: REC_A})
        self.run_at(NOW + 11 * M, [el("другая", key="alert|r2|guard_unread")])
        N.forget(CONF, self.dir, "alert|r1|")
        st = json.loads(MemStore.box[self.dir])
        self.assertNotIn(KEY, st)
        self.assertIn("alert|r2|guard_unread", st)
        self.run_at(NOW + 20 * M, [cause_el("A")])
        self.assertEqual(len(self.sent), 4, "после alert-close пола нет: сразу")

    def test_both_active_and_none_active_have_no_floor(self):
        both = el("обе группы ACTIVE: старая 1, новая 2", kind="both_active", key="alert|r1|sverka", sev=3)
        none = el("ни одна группа не крутится: старая 1 PAUSED", kind="guard_none", key="alert|r2|guard_none",
                  sev=2)
        self.run_at(NOW, [both, none])
        self.assertEqual(len(self.sent), 2)
        self.run_at(NOW + 5 * M, [], role="auto", complete=True)  # обе пропали
        self.run_at(NOW + 10 * M, [both, none])                    # и тут же снова: пола нет
        self.assertEqual(len(self.sent), 4, self.texts())
        held = el("причина A")                                     # обычная тревога: пол есть
        self.run_at(NOW + 20 * M, [held])
        self.assertEqual(len(self.sent), 5)
        self.run_at(NOW + 25 * M, [], role="auto", complete=True)
        self.run_at(NOW + 30 * M, [held])
        self.assertEqual(len(self.sent), 5, "обычная тревога в пределах часа — придержана")
        self.run_at(NOW + 81 * M, [held])
        self.assertEqual(len(self.sent), 6, "час прошёл — уходит")

    def test_cause_change_goes_at_once_and_A_B_A_each_go(self):
        self.run_at(NOW, [cause_el("A")])
        self.run_at(NOW + 10 * M, [cause_el("B")])
        self.run_at(NOW + 20 * M, [cause_el("A")])
        self.assertEqual(len(self.sent), 3, self.texts())
        self.assertIn("причина B", self.texts()[1])
        self.assertIn("причина A", self.texts()[2])

    def test_auto_and_guard_with_different_wordings_do_not_ping_pong(self):
        t = NOW
        for i in range(5 * 24 * 6):  # 5 суток, каждые 10 мин, по очереди auto (A) и guard (B)
            t = NOW + i * 10 * M
            if i % 2 == 0:
                self.run_at(t, [cause_el("A")], role="auto")
            else:
                self.run_at(t, [cause_el("B")], role="guard")
        self.assertLessEqual(len(self.sent), 2 + 5 + 1, "формулировка каждой роли не шлёт по кругу")

    def test_future_sent_at_counts_as_expired(self):
        fp = N.fingerprint("guard_unread", ["2100"], "причина A")
        future = (NOW + 2 * 365 * D).isoformat()
        MemStore.box[self.dir] = json.dumps({KEY: {"delivered": future, "seen": NOW.isoformat(), "fp": fp,
                                                   "sev": 1, "owners": ["auto"], "sent_at": future}})
        self.run_at(NOW, [cause_el("A")])
        self.assertEqual(len(self.sent), 1, "отметки из будущего истекли: сообщение уходит")
        self.run_at(NOW + H, [cause_el("A")])
        self.assertEqual(len(self.sent), 1, "после отправки обычные правила: час и сутки")

    def test_no_fp_history_key_and_unconfirmed_record_kept_for_30_days(self):
        self.run_at(NOW, [cause_el("A")])
        st = json.loads(MemStore.box[self.dir])
        self.assertNotIn("_fp", st)
        self.run_at(NOW + 3 * H, [], role="guard", complete=True)  # guard не владелец ключа: не подтвердил
        self.assertIn(KEY, json.loads(MemStore.box[self.dir]), "запись не подтверждена — не стираем по TTL")
        self.run_at(NOW + 40 * D, [], role="guard", complete=True)
        self.assertNotIn(KEY, json.loads(MemStore.box[self.dir]), "очень старая запись — чистим")

    def test_once_message_not_resent_after_absence(self):
        out = [el("исход", kind="outcome", key="outcome|r1|x", once=True)]
        self.run_at(NOW, out)
        self.run_at(NOW + 3 * H, [], role="auto", complete=True)
        self.run_at(NOW + 4 * H, out)
        self.assertEqual(len(self.sent), 1, "once: повторно не шлём")


class Enumerate(Rig):
    """Перебор: шаблоны z/a/b длиной до 4, шаги 10 мин, 1, 2, 12, 25 ч; роли отдельно; 5 суток."""
    SLOT = H
    STEPS = (10 * M, H, 2 * H, 12 * H, 25 * H)

    def simulate(self, role, step, pattern, with_resolved):
        MemStore.box.clear()
        self.sent = []
        n = int(5 * D / step)
        prev, runs = None, []
        for k in range(1, n + 1):
            off = step * k
            sym = pattern[int(off // self.SLOT) % len(pattern)]
            cur = None if sym == "z" else sym.upper()
            els = [cause_el(cur)] if cur else []
            res = {KEY: "Восстановилось " + prev} if (prev and cur is None and with_resolved) else None
            self.run_at(NOW + off, els, role=role, complete=True, resolved=res)
            runs.append((NOW + off, cur))
            prev = cur
        return runs

    def parse(self):
        msgs = []
        for t, txt in self.sent:
            if self.is_rec(txt):
                msgs.append((t, "rec", txt.split()[-1]))
            elif self.is_rem(txt):
                msgs.append((t, "remind", txt.split("причина ")[-1][0]))
            else:
                msgs.append((t, "alarm", txt.split("причина ")[-1][0]))
        return msgs

    def check(self, runs, msgs):
        errs = []
        alarms = [(t, c) for t, kind, c in msgs if kind in ("alarm", "remind")]
        segs, i = [], 0
        while i < len(runs):  # непрерывно открытые отрезки с одной причиной
            c = runs[i][1]
            if c is None:
                i += 1
                continue
            j = i
            while j + 1 < len(runs) and runs[j + 1][1] == c:
                j += 1
            segs.append((i, j, c))
            i = j + 1
        for i, j, c in segs:  # инв. 2: одна причина, непрерывно — не чаще раза в 24 ч
            ts = sorted(t for t, cc in alarms if cc == c and runs[i][0] <= t <= runs[j][0])
            for a, b in zip(ts, ts[1:]):
                if b - a < D:
                    errs.append(("inv2", str(a), str(b)))
            for t, kind, cc in msgs:  # напоминание — только если есть отправка той же причины ≥ 24 ч назад
                if kind == "remind" and cc == c and runs[i][0] <= t <= runs[j][0]:
                    prev = [a for a in ts if a < t]
                    if not prev or t - max(prev) < D:
                        errs.append(("remind-early", str(t)))
        for k in range(1, len(runs)):  # инв. 4: смена причины, открыто — сразу
            (t, c), (_tp, cp) = runs[k], runs[k - 1]
            if c and cp and c != cp and not any(tt == t and cc == c for tt, cc in alarms):
                errs.append(("inv4", str(t)))
        for k in range(len(runs)):  # инв. 1 и 3: переоткрыли после любого сообщения — через час от него шлём
            t, c = runs[k]
            if c is None or (k > 0 and runs[k - 1][1] is not None):
                continue
            j = k
            while j + 1 < len(runs) and runs[j + 1][1] is not None:
                j += 1
            prior = [m for m in msgs if m[0] < t]
            if not prior:
                continue
            p = max(prior, key=lambda m: m[0])[0]
            first = [r for r in range(k, j + 1) if runs[r][0] >= max(t, p + H)]
            if not first:
                continue
            tt = runs[first[0]][0]
            if not any(t <= a <= tt for a, _c in alarms):
                kind = [m[1] for m in msgs if m[0] == p][-1]
                errs.append(("inv1" if kind == "rec" else "inv3", str(t), str(tt)))
        return errs

    def test_invariants_enumeration_5_days(self):
        patterns = ["".join(p) for n in range(1, 5) for p in itertools.product("zab", repeat=n)]
        started = time.monotonic()
        fails, sims = [], 0
        for role in ("guard", "auto"):
            for step in self.STEPS:
                for pat in patterns:
                    runs = self.simulate(role, step, pat, with_resolved=True)
                    sims += 1
                    errs = self.check(runs, self.parse())
                    if errs and len(fails) < 20:
                        fails.append((role, str(step), pat, errs[:2]))
        self.assertLess(time.monotonic() - started, 60, "перебор дольше 60 с")
        self.assertEqual(fails, [], "нарушены инварианты (сим: {})".format(sims))

    def test_invariants_plain_absence_without_resolved_5_days(self):
        """Закрытие без «Восстановилось» (только пропажа, владелец проверил) — те же инварианты."""
        patterns = ["".join(p) for n in range(1, 5) for p in itertools.product("zab", repeat=n)]
        fails = []
        for role in ("guard", "auto"):
            for step in (10 * M, 2 * H, 25 * H):
                for pat in patterns:
                    runs = self.simulate(role, step, pat, with_resolved=False)
                    errs = self.check(runs, self.parse())
                    if errs and len(fails) < 20:
                        fails.append((role, str(step), pat, errs[:2]))
        self.assertEqual(fails, [])


if __name__ == "__main__":
    unittest.main()
