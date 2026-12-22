"""Тупики: ручной разбор → unknown, двойные пробелы, сверка 10 минут, цепочка журнала,
journal-repair, защита по id и область уникальности имён. Тесты этого фикса."""

import hashlib
import json
import os
import unittest
from datetime import timedelta

from metaexec import proposal as P
from metaexec.errors import Refusal
from metaexec import executor as EX
from metaexec.executor import _Run
from metaexec.graph import GraphError
from tests.fakemeta import FakeMeta, etalon_keys
from tests.test_executor import (ACC, NOW, Base, copy_adset, create_adset, create_campaign,
                                 make_prop, rename)
from tests.fakepaperclip import approve_denied


class NoGet(FakeMeta):
    """Чтение созданного объекта падает с заданным кодом."""

    code = None

    def get(self, path, params=None):
        raise GraphError(self.code, "сбой чтения")


class NoPause(FakeMeta):
    """POST status=PAUSED падает не определённо."""

    def post(self, path, params=None):
        if params and params.get("status") == "PAUSED":
            raise GraphError(None, "сеть", definitive=False)
        return super().post(path, params)


def _events(journal, aid):
    return [r.get("event") for r in journal.records() if r.get("action_id") == aid]


def _append_intent_created(journal, ph, aid="p1#1", oid="7010"):
    base = {"proposal": "p1", "hash": ph, "client": "acme", "account": ACC, "author": "bot",
            "accepted_by": "teamlead", "type": "create_campaign", "action_id": aid}
    journal.append(dict(base, event="intent", object="campaign", object_id=None,
                        request={"path": ACC + "/campaigns", "params": {}}, before=None,
                        response=None, after=None, ts=NOW.isoformat()))
    journal.append(dict(base, event="created", object="campaign", object_id=oid,
                        request={"path": ACC + "/campaigns", "params": {}},
                        response={"id": oid}, after=None, before=None, ts=NOW.isoformat()))


# ---------- пункт 1: ручной разбор пишет unknown ----------

class ResumeUnknownTests(Base):
    def _ctx(self, act, graph=None):
        prop, ph = make_prop([act])
        run = _Run(prop, ph, self.journal, graph or self.meta, NOW, self.out, True)
        base = run.base("p1#1", act["type"])
        return run, base

    def test_name_changed_by_hand_is_unknown_without_post(self):
        act = create_campaign()
        run, base = self._ctx(act)
        self.meta.add("campaign", "7001", "Human name", status="PAUSED")
        with self.assertRaisesRegex(Refusal, "неизвестно"):
            run.resume(base, act, "7001", {"path": "x", "params": {}}, None)
        self.assertEqual(_events(self.journal, "p1#1"), ["unknown"])
        self.assertEqual(self.meta.posts, 0)

    def test_campaign_changed_by_hand_is_unknown(self):
        act = create_adset(name="Set X", cid="1001")
        run, base = self._ctx(act)
        self.meta.add("adset", "8001", "Set X" + run.mark(base), campaign_id="1002",
                      status="PAUSED")
        with self.assertRaisesRegex(Refusal, "неизвестно"):
            run.resume(base, act, "8001", {"path": "x", "params": {}}, None)
        self.assertEqual(_events(self.journal, "p1#1"), ["unknown"])
        self.assertEqual(self.meta.posts, 0)

    def test_archived_is_unknown_without_post(self):
        act = create_campaign()
        run, base = self._ctx(act)
        self.meta.add("campaign", "7002", "Camp X" + run.mark(base), status="ARCHIVED")
        with self.assertRaisesRegex(Refusal, "неизвестно"):
            run.resume(base, act, "7002", {"path": "x", "params": {}}, None)
        self.assertEqual(_events(self.journal, "p1#1"), ["unknown"])
        # Пауза идёт первой (статус не PAUSED), потом статус ARCHIVED виден по снимку до паузы.
        self.assertEqual(self.meta.posts, 1)

    def test_object_gone_is_unknown(self):
        act = create_campaign()
        run, base = self._ctx(act)
        # Объекта нет: GET упал, паузу не поставить = громкая строка, записи нет.
        with self.assertRaisesRegex(Refusal, "ПРОВЕРЬ РУКАМИ: кампания 7999"):
            run.resume(base, act, "7999", {"path": "x", "params": {}}, None)
        self.assertEqual(_events(self.journal, "p1#1"), [])

    def test_get_error_pauses_first_and_alarms_when_read_fails(self):
        act = create_campaign()
        for code in (None, 17):
            with self.subTest(code=code):
                graph = NoGet("act_1")
                graph.code = code
                run, base = self._ctx(act, graph=graph)
                with self.assertRaisesRegex(Refusal, "ПРОВЕРЬ РУКАМИ: кампания 7003"):
                    run.resume(base, act, "7003", {"path": "x", "params": {}}, None)
                self.assertEqual(self.journal.records(), [])

    def test_not_paused_is_paused_then_failed(self):
        act = create_campaign()
        run, base = self._ctx(act)
        self.meta.add("campaign", "7003", "Camp X" + run.mark(base), status="ACTIVE")
        with self.assertRaisesRegex(Refusal, "не на паузе"):
            run.resume(base, act, "7003", {"path": "x", "params": {}}, None)
        self.assertEqual(self.meta.objs["7003"]["status"], "PAUSED")
        self.assertEqual(_events(self.journal, "p1#1"), ["failed"])

    def test_pause_post_failed_is_unknown(self):
        act = create_campaign()
        prop, ph = make_prop([act])
        meta = NoPause("act_1")
        run = _Run(prop, ph, self.journal, meta, NOW, self.out, True)
        base = run.base("p1#1", act["type"])
        meta.add("campaign", "7004", "Camp X" + run.mark(base), status="ACTIVE")
        with self.assertRaisesRegex(Refusal, "ПРОВЕРЬ РУКАМИ: кампания 7004"):
            run.resume(base, act, "7004", {"path": "x", "params": {}}, None)
        self.assertEqual(_events(self.journal, "p1#1"), [])

    def test_clean_object_is_done(self):
        act = create_campaign()
        run, base = self._ctx(act)
        self.meta.add("campaign", "7005", "Camp X" + run.mark(base), status="PAUSED")
        self.assertEqual(run.resume(base, act, "7005", {"path": "x", "params": {}}, None), 1)
        self.assertEqual(_events(self.journal, "p1#1"), ["done"])


class AcceptanceStaleTests(Base):
    def setUp(self):
        super().setUp()
        self.prop, self.h = make_prop([create_campaign()])
        _append_intent_created(self.journal, self.h)
        self.late = NOW + timedelta(hours=49)

    def test_dry_run_writes_nothing(self):
        self.apply(self.prop, self.h, live=False, now=self.late,
                   approve=approve_denied("приёмка старше 48 часов"))
        self.assertIn("приёмка: НЕ пройдена: приёмка старше 48 часов", self.lines)
        self.assertEqual(_events(self.journal, "p1#1"), ["intent", "created"])

    def test_live_writes_unknown_and_refuses(self):
        with self.assertRaisesRegex(Refusal, "ручной разбор"):
            self.apply(self.prop, self.h, live=True, now=self.late,
                       approve=approve_denied("приёмка старше 48 часов"))
        self.assertEqual(_events(self.journal, "p1#1"), ["intent", "created", "unknown"])
        self.assertEqual(self.meta.posts, 0)

    def test_no_pending_keeps_plain_refusal(self):
        prop, h = make_prop([create_campaign("Other Q")], pid="p7")
        with self.assertRaisesRegex(Refusal, "старше 48 часов"):
            self.apply(prop, h, live=True, now=self.late,
                       approve=approve_denied("приёмка старше 48 часов"))
        self.assertEqual(_events(self.journal, "p1#1"), ["intent", "created"])


class ResolveHintTests(Base):
    def test_hint_mentions_resolve(self):
        _append_intent_created(self.journal, "x" * 64, aid="p1#1")
        prop, h = make_prop([create_campaign("Other Y")], pid="p2")
        with self.assertRaisesRegex(Refusal, "resolve p1#1"):
            self.apply(prop, h)


# ---------- пункт 2: двойные пробелы в новых именах ----------

class DoubleSpaceTests(unittest.TestCase):
    def _check(self, act, ok=False):
        prop, _ = make_prop([act])
        if ok:
            P.validate_proposal(prop)
        else:
            with self.assertRaisesRegex(Refusal, "двойн"):
                P.validate_proposal(prop)

    def test_rename_to_double_space_refused(self):
        self._check(rename("1001", "Camp A", "Camp  A2"))

    def test_create_names_double_space_refused(self):
        self._check(create_campaign("X  Y"))
        self._check(create_adset("Set  X"))
        self._check(copy_adset("Copy  X"))

    def test_from_double_space_not_touched(self):
        self._check(rename("1001", "Camp  A", "Camp A2"), ok=True)


# ---------- пункт 3: сверка создания ждёт 10 минут ----------

class ReconcileWaitTests(Base):
    def test_no_object_within_ten_minutes_waits(self):
        prop, h = make_prop([create_campaign()])
        self.meta.arm(definitive=False, applied=False)
        with self.assertRaises(Refusal):
            self.apply(prop, h)
        with self.assertRaisesRegex(Refusal, "10 минут"):
            self.apply(prop, h, now=NOW + timedelta(minutes=5))
        self.assertNotIn("unknown", _events(self.journal, "p1#1"))
        with self.assertRaisesRegex(Refusal, "неизвестно"):
            self.apply(prop, h, now=NOW + timedelta(minutes=11))
        self.assertEqual(_events(self.journal, "p1#1")[-1], "unknown")
        self.assertEqual(self.meta.posts, 1)


# ---------- пункт 4: цепочка журнала и journal-repair ----------

class ChainTests(Base):
    def test_head_is_full_chain(self):
        self.journal.append({"event": "a", "n": 1})
        self.journal.append({"event": "b", "n": 2})
        with open(self.journal.path, "rb") as f:
            lines = f.read().split(b"\n")[:-1]
        h1 = hashlib.sha256(lines[0]).hexdigest()
        h2 = hashlib.sha256(h1.encode() + lines[1]).hexdigest()
        with open(self.journal.head_path, encoding="utf-8") as f:
            head = json.load(f)
        self.assertEqual(head, {"count": 2, "last": h2})

    def test_middle_line_edit_refused(self):
        for n in (1, 2, 3):
            self.journal.append({"event": "a", "n": n})
        with open(self.journal.path, "rb") as f:
            data = f.read()
        bad = data.replace(b'"n": 2', b'"n": 9').replace(b'"n":2', b'"n":9')
        self.assertNotEqual(bad, data)
        with open(self.journal.path, "wb") as f:
            f.write(bad)
        with self.assertRaisesRegex(Refusal, "повреждён"):
            self.journal.records()


class RepairTests(Base):
    def setUp(self):
        super().setUp()
        self.journal.append({"event": "a", "n": 1})
        self.journal.append({"event": "b", "n": 2})

    def _extra(self, obj=None, raw=None):
        data = raw if raw is not None else (json.dumps(obj or {"event": "intent", "n": 3})
                                            + "\n").encode("utf-8")
        with open(self.journal.path, "ab") as f:
            f.write(data)

    def _head_bytes(self):
        with open(self.journal.head_path, "rb") as f:
            return f.read()

    def test_one_extra_line_repaired(self):
        self._extra()
        EX.journal_repair("разбор: лишняя строка после сбоя", self.journal, NOW, out=self.out)
        recs = self.journal.records()
        self.assertEqual(len(recs), 4)
        self.assertEqual(recs[-1]["event"], "journal_repair")
        self.assertEqual(recs[-1]["note"], "разбор: лишняя строка после сбоя")
        self.assertTrue(any('"n": 3' in line or '"n":3' in line for line in self.lines))

    def test_nothing_to_repair_refused(self):
        before = self._head_bytes()
        with self.assertRaisesRegex(Refusal, "нечего"):
            EX.journal_repair("разбор", self.journal, NOW)
        self.assertEqual(self._head_bytes(), before)

    def test_two_extra_lines_refused(self):
        before = self._head_bytes()
        self._extra()
        self._extra()
        with self.assertRaisesRegex(Refusal, "лишних строк"):
            EX.journal_repair("разбор", self.journal, NOW)
        self.assertEqual(self._head_bytes(), before)

    def test_partial_line_repaired_since_fix678(self):
        # пункт 10 (fix678_10): оборванный хвост отрезается, раньше был отказ
        before = self._head_bytes()
        self._extra(raw=b'{"event": "inte')
        EX.journal_repair("разбор", self.journal, NOW, out=self.out)
        self.assertNotEqual(self._head_bytes(), before)  # в head записана ремонтная строка
        recs = self.journal.records()
        self.assertEqual([r["event"] for r in recs], ["a", "b", "journal_repair"])

    def test_changed_middle_refused(self):
        with open(self.journal.path, "rb") as f:
            data = f.read()
        with open(self.journal.path, "wb") as f:
            f.write(data.replace(b'"n": 1', b'"n": 7'))
        self._extra()
        before = self._head_bytes()
        with self.assertRaisesRegex(Refusal, "правка"):
            EX.journal_repair("разбор", self.journal, NOW)
        self.assertEqual(self._head_bytes(), before)

    def test_bad_reason_refused(self):
        before = self._head_bytes()
        self._extra()
        for reason in ("", "   ", "a\u200bb", "x" * 501):
            with self.subTest(reason=reason[:10]):
                with self.assertRaises(Refusal):
                    EX.journal_repair(reason, self.journal, NOW)
        self.assertEqual(self._head_bytes(), before)

    def test_no_head_refused(self):
        os.remove(self.journal.head_path)
        self._extra()
        with self.assertRaises(Refusal):
            EX.journal_repair("разбор", self.journal, NOW)


# ---------- пункт 5: защита по id, область имён ----------

class ProtectionScopeTests(Base):
    def test_existing_name_does_not_protect_when_id_given(self):
        cfg = self.cfg
        cfg["clients"]["acme"]["protected"] = [{"name": "Demo Dir", "id": "1001"}]
        prop, h = make_prop([rename("1002", "Demo Dir", "Renamed")])
        self.apply(prop, h, live=False, cfg=cfg)
        self.assertEqual(self.meta.posts, 0)
        self.assertFalse(any("найдено" in line for line in self.lines))
        self.assertTrue(any("id 1001" in line and "campaign" in line for line in self.lines),
                        self.lines)

    def test_empty_id_dry_run_prints_and_protects(self):
        cfg = self.cfg
        cfg["clients"]["acme"]["protected"] = [{"name": "Demo", "id": ""}]
        prop, h = make_prop([rename("1002", "Demo Dir", "Renamed")])
        with self.assertRaisesRegex(Refusal, "защищ"):
            self.apply(prop, h, live=False, cfg=cfg)
        self.assertTrue(any("1002" in line and "найдено" in line for line in self.lines),
                        self.lines)

    def test_child_of_protected_id_refused(self):
        prop, h = make_prop([rename("2002", "Demo grp", "X", obj="adset")])
        with self.assertRaisesRegex(Refusal, "защищ"):
            self.apply(prop, h)

    def test_new_name_similar_to_protected_refused(self):
        prop, h = make_prop([rename("1001", "Camp A", "Demo Dir")])
        with self.assertRaisesRegex(Refusal, "похоже"):
            self.apply(prop, h)

    def test_group_name_free_only_inside_campaign(self):
        self.cfg["clients"]["acme"].update(etalon_keys(["500"], budget=1000))
        self.cfg["clients"]["acme"]["protected"] = []  # кампания 1002 не защищена
        self.meta.objs["1002"]["daily_budget"] = None  # создание: без бюджета на уровне кампании
        prop, h = make_prop([create_adset("Group A", cid="1002", etalon="500")])
        self.assertEqual(self.apply(prop, h, live=False), 1)

    def test_group_name_taken_in_same_campaign_refused(self):
        self.cfg["clients"]["acme"].update(etalon_keys(["500"], budget=1000))
        self.cfg["clients"]["acme"]["protected"] = []  # кампания 1002 не защищена
        prop, h = make_prop([create_adset("Demo grp", cid="1002", etalon="500")])
        with self.assertRaisesRegex(Refusal, "занято"):
            self.apply(prop, h, live=False)

    def test_parent_unknown_refused(self):
        prop, h = make_prop([create_adset()])
        run = _Run(prop, h, self.journal, self.meta, NOW, self.out, False)
        with self.assertRaisesRegex(Refusal, "родител"):
            run.name_free("adsets", "X", parent_id=None)


if __name__ == "__main__":
    unittest.main()
