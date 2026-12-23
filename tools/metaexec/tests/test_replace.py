"""Замена группы (replace): успех, отказы, РАЗБОР, ТРЕВОГА, обрыв на каждом шаге."""
import copy
import os
import shutil
import tempfile
import unittest
from datetime import timedelta

from metaexec import executor as E
from metaexec import fixes as X
from metaexec import manual as MN
from metaexec import proposal as P
from metaexec import replace as R
from metaexec.errors import Refusal
from metaexec.executor import apply_proposal, rollback, resolve
from metaexec.graph import GraphError
from metaexec.journal import Journal
from tests.fakemeta import FakeFactory, FakeMeta
from tests.fakepaperclip import approve_ok
from tests.test_executor import ACC, NOW, make_cfg, make_prop, pause, world

NOW2 = NOW + timedelta(minutes=11)  # повтор: прошло больше 10 минут после записи копии
SEQ = ["replace_start", "replace_copy_intent", "replace_copied", "replace_targeting_intent",
       "replace_ad_status_intent", "replace_verified", "replace_pause_old_intent",
       "replace_old_paused", "replace_activate_intent", "replace_done"]


class Died(BaseException):
    """Имитация смерти процесса: не Exception, его никто не ловит."""


class FakeTime:
    """Часы и пауза для теста: пауза двигает часы, реального ожидания нет."""

    def __init__(self):
        self.t = 0.0
        self.slept = []

    def clock_for(self, now):
        return lambda: now + timedelta(seconds=self.t)

    def sleep(self, sec):
        self.t += sec
        self.slept.append(sec)


class CrashJournal(Journal):
    """Журнал, который падает на n-й записи: before — запись не попала, after — попала."""

    def __init__(self, data_dir, n=None, when=None):
        super().__init__(data_dir)
        self.w = 0
        self.n, self.when = n, when

    def append(self, rec):
        self.w += 1
        if self.n == self.w and self.when == "before":
            raise Died("журнал: до записи")
        super().append(rec)
        if self.n == self.w and self.when == "after":
            raise Died("журнал: после записи")


class TMeta(FakeMeta):
    """FakeMeta с ручками: падение POST до и после записи, сбои по правилу, проверка инварианта."""

    def __init__(self, account="act_1"):
        super().__init__(account)
        self.n = 0
        self.die_n, self.when = None, None
        self.rules = []          # [(предикат(path, params), режим)]; режим: err_before | err_after | silent | функция
        self.violations = []     # случаи «обе группы ACTIVE» после POST

    def post(self, path, params=None):
        params = dict(params or {})
        self.n += 1
        if self.die_n == self.n and self.when == "before":
            raise Died("POST до записи")
        mode = None
        for i, (pred, m) in enumerate(self.rules):
            if pred(path, params):
                mode = m
                del self.rules[i]
                break
        if mode == "def_before":
            raise GraphError(100, "отклонено Meta", definitive=True)
        if mode == "err_before":
            raise GraphError(2, "сбой до записи", definitive=False)
        if mode == "silent":
            self._watch()
            return {"success": True}
        if callable(mode):
            res = mode(self, path, params)
        else:
            res = super().post(path, params)
        self._watch()
        if mode == "err_after":
            raise GraphError(2, "сбой после записи", definitive=False)
        if self.die_n == self.n and self.when == "after":
            raise Died("POST после записи")
        return res

    def _watch(self):
        active = [o for o, obj in self.objs.items() if self.kind[o] == "adset"
                  and obj.get("campaign_id") == "1005" and obj.get("status") == "ACTIVE"]
        if len(active) >= 2:
            self.violations.append(list(active))


def rworld():
    """Кабинет из test_executor плюс кампания 1005 с группой 2100 (2 объявления) для замены."""
    base = world()
    m = TMeta()
    m.__dict__.update(base.__dict__)
    m.add("campaign", "1005", "Camp R")
    m.add("adset", "2100", "Replace grp", campaign_id="1005", daily_budget=300)
    m.meta_view = True  # GET дописывает targeting, как Meta
    m.add("ad", "3100", "Ad R1", campaign_id="1005", adset_id="2100")
    m.objs["3100"]["creative"] = {"id": "c1", "effective_object_story_id": "s1"}
    m.add("ad", "3101", "Ad R2", campaign_id="1005", adset_id="2100", status="PAUSED")
    m.objs["3101"]["creative"] = {"id": "c2", "effective_object_story_id": "s2"}
    return m


def rep_action(oid="2100", to=None):
    return {"type": "replace_adset", "object": "adset", "object_id": oid,
            "fix": {"type": "targeting_age", "from": {"age_min": 18, "age_max": 65},
                    "to": to or {"age_min": 25, "age_max": 45}}}


class ReplaceBase(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.data_dir = os.path.join(self.dir, "data")
        self.journal = Journal(self.data_dir)
        self.journal.init()
        self.meta = rworld()
        self.factory = FakeFactory(self.meta)
        self.cfg = self.make_cfg()
        self.lines = []
        self.ft = FakeTime()
        self.prop, self.h = make_prop([rep_action()], pid="r1")
        self.alive(NOW)

    def make_cfg(self, **kw):
        cfg = make_cfg(self.data_dir, **kw)
        cfg["allow_replace"] = True
        cfg["auto_clients"] = ["acme"]
        cfg["auto_queue"] = {"requests_dir": os.path.join(self.dir, "req"),
                             "results_dir": os.path.join(self.dir, "res"), "max_per_run": 1}
        return cfg

    def alive(self, now):
        """Новая замена с live требует свежей отметки авто-очереди (ТЗ round3a)."""
        R.write_alive(self.data_dir, now)

    def run_r(self, live=True, now=NOW, cfg=None, journal=None, prop=None, h=None, clock=None,
              approve=approve_ok, factory=None):
        self.alive(now)
        return R.run(prop or self.prop, h or self.h, cfg or self.cfg, journal or self.journal,
                     factory or self.factory, live, now, out=self.lines.append,
                     approve=approve, clock=clock or self.ft.clock_for(now), sleep=self.ft.sleep)

    def events(self, aid="r1#1", journal=None):
        return [r["event"] for r in (journal or self.journal).records()
                if r.get("action_id") == aid]

    def posts(self):
        return [c for c in self.meta.calls if c[0] == "POST"]

    def copies(self):
        return sorted(o for o, obj in self.meta.objs.items() if self.meta.kind[o] == "adset"
                      and obj.get("source_adset_id") == "2100")

    def status(self, oid):
        return self.meta.objs[oid]["status"]

    def marker(self):
        return E.marker("r1#1", self.h)


class HappyTests(ReplaceBase):
    def test_success_live(self):
        rc = self.run_r()
        self.assertEqual(rc, 0, self.lines)
        self.assertEqual(self.events(), SEQ)
        new = self.copies()[0]
        self.assertEqual(self.status("2100"), "PAUSED")
        self.assertEqual(self.status(new), "ACTIVE")
        self.assertEqual(self.meta.objs[new]["targeting"]["age_min"], 25)
        self.assertEqual(self.meta.objs[new]["targeting"]["age_max"], 45)
        self.assertEqual(self.meta.objs["2100"]["targeting"]["age_max"], 65)
        self.assertEqual([c for c in self.posts() if c[1] == "2100" and "targeting" in c[2]], [])
        self.assertEqual(self.meta.violations, [])
        ads = {self.meta.objs[a]["source_ad_id"]: self.meta.objs[a]["status"]
               for a in self.meta.objs if self.meta.kind[a] == "ad"
               and self.meta.objs[a].get("adset_id") == new}
        self.assertEqual(ads, {"3100": "ACTIVE", "3101": "PAUSED"})

    def test_counts_as_day_action_and_create(self):
        from metaexec.journal import CREATE_TYPES
        self.assertEqual(self.run_r(), 0)
        self.assertEqual(len(self.journal.today_keys(ACC, NOW)), 1)
        self.assertEqual(len(self.journal.today_keys(ACC, NOW, CREATE_TYPES)), 1)

    def test_dry_run_writes_nothing(self):
        rc = self.run_r(live=False)
        self.assertEqual(rc, 0)
        self.assertEqual(self.journal.records(), [])
        self.assertEqual(self.meta.posts, 0)
        self.assertTrue(any("замена" in x for x in self.lines))

    def test_repeat_after_done_is_noop(self):
        self.assertEqual(self.run_r(), 0)
        posts = self.meta.posts
        rc = self.run_r(now=NOW2)
        self.assertEqual(rc, 0)
        self.assertEqual(self.meta.posts, posts)

    def test_resume_without_file_is_review_no_activation(self):
        """Обрыв после replace_old_paused: повтор без файла ничего не включает, итог — РАЗБОР."""
        self.journal = CrashJournal(self.data_dir, n=8, when="after")  # 8-я запись: replace_old_paused
        with self.assertRaises(Died):
            self.run_r(journal=self.journal)
        self.journal = Journal(self.data_dir)
        posts = len(self.posts())
        rc = R.resume("r1#1", self.cfg, self.journal, self.factory, True, NOW2,
                      out=self.lines.append, clock=self.ft.clock_for(NOW2), sleep=self.ft.sleep)
        self.assertEqual(rc, 1, self.lines)
        self.assertEqual(self.events()[-1], "replace_review")
        self.assertEqual([c for c in self.posts()[posts:] if c[2].get("status") == "ACTIVE"], [])
        self.assertEqual(self.status("2100"), "PAUSED")
        self.assertEqual(self.status(self.copies()[0]), "PAUSED")

class OfflineRefusalTests(ReplaceBase):
    """Отказы до токена и сети: ни одного GET и ни одной записи в журнал."""

    def assertOffline(self, **kw):
        calls = len(self.meta.calls)
        with self.assertRaises(Refusal) as cm:
            self.run_r(**kw)
        self.assertEqual(len(self.meta.calls), calls)
        return str(cm.exception)

    def test_allow_replace_off(self):
        self.cfg["allow_replace"] = False
        self.assertIn("allow_replace", self.assertOffline())

    def test_client_not_auto(self):
        self.cfg["auto_clients"] = []
        self.assertIn("auto_clients", self.assertOffline())

    def test_watch_only(self):
        self.cfg["clients"]["acme"]["mode"] = "watch_only"
        self.assertOffline()

    def test_stop_file(self):
        open(os.path.join(self.data_dir, "STOP"), "w").close()
        self.assertIn("STOP", self.assertOffline())

    def test_access_expired(self):
        c = self.cfg["clients"]["acme"]
        c.update({"type": "one_off", "access_until": "2026-12-01T00:00:00+00:00",
                  "token_file": "t"})
        self.assertOffline()

    def test_live_needs_ids(self):
        self.cfg = self.make_cfg(acme_protected=[{"name": "Foo", "id": None}])
        self.assertIn("id", self.assertOffline())

    def test_protected_direct_id(self):
        self.cfg = self.make_cfg(acme_protected=[{"name": "x", "id": "2100"}])
        self.assertIn("защищ", self.assertOffline())

    def test_id_busy(self):
        self.journal.append({"ts": "2026-12-22T10:00:00+00:00", "event": "intent",
                             "action_id": "r1#1", "proposal": "r1", "hash": "other",
                             "type": "copy_adset"})
        self.assertIn("хэшем", self.assertOffline())

    def test_seven_days_same_group(self):
        prop0, h0 = make_prop([rep_action()], pid="r0")
        self.assertEqual(self.run_r(prop=prop0, h=h0), 0)
        self.assertIn("7 дней", self.assertOffline(now=NOW2))

    def test_unfinished_other_replacement(self):
        self.journal.append({"ts": "2026-12-01T10:00:00+00:00", "event": "replace_start",
                             "action_id": "r0#1", "proposal": "r0", "hash": "h0",
                             "client": "acme", "account": ACC, "type": "replace_adset",
                             "object": "adset", "object_id": "2100", "before": None,
                             "request": None, "response": None, "after": None, "note": ""})
        self.assertIn("незавершённая", self.assertOffline())

    def test_open_manual_plan(self):
        self.journal.append({"ts": "2026-12-01T10:00:00+00:00", "event": "manual_plan",
                             "action_id": "m1#1", "proposal": "m1", "hash": "hm",
                             "client": "acme", "account": ACC, "type": "copy_adset",
                             "object": "adset", "object_id": "2100", "before": {},
                             "request": {}, "response": None, "after": None, "note": ""})
        self.assertIn("manual", self.assertOffline())

    def test_daily_limit(self):
        self.cfg["daily_limit"] = 0
        self.assertIn("daily_limit", self.assertOffline())

    def test_daily_create_limit(self):
        self.cfg["daily_create_limit"] = 0
        self.assertIn("daily_create_limit", self.assertOffline())

    def test_apply_refuses_replace(self):
        with self.assertRaises(Refusal) as cm:
            apply_proposal(self.prop, self.h, self.cfg, self.journal, self.factory, False, NOW,
                           out=self.lines.append)
        self.assertIn("replace", str(cm.exception))
        self.assertEqual(self.meta.calls, [])

    def test_apply_refuses_object_in_replacement(self):
        self.journal.append({"ts": "2026-12-01T10:00:00+00:00", "event": "replace_start",
                             "action_id": "r0#1", "proposal": "r0", "hash": "h0",
                             "client": "acme", "account": ACC, "type": "replace_adset",
                             "object": "adset", "object_id": "2100", "before": None,
                             "request": None, "response": None, "after": None, "note": ""})
        prop, h = make_prop([pause("2100")], pid="p9")
        with self.assertRaises(Refusal) as cm:
            apply_proposal(prop, h, self.cfg, self.journal, self.factory, False, NOW,
                           out=self.lines.append)
        self.assertIn("незавершённой замене", str(cm.exception))

    def test_rollback_and_resolve_refuse(self):
        self.assertEqual(self.run_r(), 0)
        with self.assertRaises(Refusal):
            rollback("r1#1", self.cfg, self.journal, self.factory, False, NOW,
                     out=self.lines.append)
        with self.assertRaises(Refusal):
            resolve("r1#1", "done", "причина", self.h, self.cfg, self.journal, NOW,
                    out=self.lines.append)

    def test_manual_plan_refuses_replace(self):
        with self.assertRaises(Refusal):
            MN.plan(self.prop, self.h, self.cfg, self.journal, self.factory, NOW,
                    out=self.lines.append)
        self.assertEqual(self.meta.calls, [])


class SnapshotRefusalTests(ReplaceBase):
    """Отказы по живому снимку: GET был, записи в Meta и в журнал нет."""

    def assertSnapRefused(self, text=None, **kw):
        with self.assertRaises(Refusal) as cm:
            self.run_r(**kw)
        self.assertEqual(self.posts(), [])
        self.assertEqual(self.journal.records(), [])
        if text:
            self.assertIn(text, str(cm.exception))

    def test_group_paused(self):
        self.meta.objs["2100"]["status"] = "PAUSED"
        self.assertSnapRefused("ACTIVE")

    def test_group_lifetime_budget(self):
        self.meta.objs["2100"]["lifetime_budget"] = "100"
        self.assertSnapRefused("lifetime")

    def test_budget_in_two_places(self):
        self.meta.objs["1005"]["daily_budget"] = "500"
        self.assertSnapRefused("ровно в одном месте")

    def test_no_budget(self):
        self.meta.objs["2100"]["daily_budget"] = None
        self.assertSnapRefused("ровно в одном месте")

    def test_no_ads(self):
        for a in [o for o in self.meta.objs if self.meta.kind[o] == "ad"]:
            del self.meta.objs[a]
            del self.meta.kind[a]
        self.assertSnapRefused("объявлений")

    def test_four_ads(self):
        for i in range(2):
            self.meta.add("ad", "310{}".format(i + 5), "x", campaign_id="1005", adset_id="2100")
            self.meta.objs["310{}".format(i + 5)]["creative"] = {"id": "c9",
                                                                 "effective_object_story_id": "s9"}
        self.meta.add("ad", "3110", "x", campaign_id="1005", adset_id="2100")
        self.meta.objs["3110"]["creative"] = {"id": "c9", "effective_object_story_id": "s9"}
        self.assertSnapRefused("объявлений")

    def test_ad_without_story(self):
        self.meta.objs["3100"]["creative"] = {"id": "c1"}
        self.assertSnapRefused("story")

    def test_unknown_targeting_field(self):
        self.meta.objs["2100"]["targeting"]["weird_key"] = 1
        self.assertSnapRefused("незнакомые")

    def test_foreign_account_group(self):
        self.meta.objs["2100"]["account_id"] = "9"
        self.assertSnapRefused("не принадлежит")

    def test_protected_campaign_parent(self):
        self.cfg = self.make_cfg(acme_protected=[{"name": "x", "id": "1005"}])
        self.assertSnapRefused("защищённое")


class RazborTests(ReplaceBase):
    """РАЗБОР: новую не включать, старую не трогать (0 POST в старую)."""

    def assertReview(self, rc):
        self.assertEqual(rc, 1, self.lines)
        self.assertIn("replace_review", self.events())
        self.assertEqual(self.status("2100"), "ACTIVE")
        self.assertEqual([c for c in self.posts() if c[1] == "2100"], [])
        self.assertEqual(self.meta.violations, [])

    def test_targeting_mismatch_after_write(self):
        self.meta.mutate_targeting = lambda t: dict(t, publisher_platforms=["facebook", "instagram"])
        rc = self.run_r()
        self.assertReview(rc)
        self.assertEqual(self.status(self.copies()[0]), "PAUSED")

    def test_copy_creative_changed(self):
        def hook(meta, src, nid):
            for o, obj in meta.objs.items():
                if meta.kind[o] == "ad" and obj.get("adset_id") == nid:
                    obj["creative"] = dict(obj["creative"], id="ZZ")
        self.meta.copy_hook = hook
        self.assertReview(self.run_r())

    def test_old_changed_before_pause(self):
        def hook(meta, src, nid):
            meta.objs[src]["name"] = "Changed by human"
        self.meta.copy_hook = hook
        self.assertReview(self.run_r())

    def test_two_copies_found(self):
        """Обрыв после записи copy_intent (до POST), потом две группы с меткой: РАЗБОР."""
        self.journal = CrashJournal(self.data_dir, n=2, when="after")
        with self.assertRaises(Died):
            self.run_r(journal=self.journal)
        self.meta.add("adset", "2201", "Replace grp" + self.marker(), campaign_id="1005",
                      daily_budget=300)
        self.meta.add("adset", "2202", "Replace grp" + self.marker(), campaign_id="1005",
                      daily_budget=300)
        rc = self.run_r(now=NOW2, journal=Journal(self.data_dir))
        self.assertEqual(rc, 1, self.lines)
        self.assertEqual(self.status("2100"), "ACTIVE")
        self.assertEqual(self.posts(), [])

    def test_copy_intent_then_repeat_reviews_without_post(self):
        self.journal = CrashJournal(self.data_dir, n=2, when="after")
        with self.assertRaises(Died):
            self.run_r(journal=self.journal)
        before = len(self.posts())
        rc = self.run_r(now=NOW + timedelta(minutes=1), journal=Journal(self.data_dir))
        self.assertEqual(rc, 1, self.lines)
        self.assertEqual(self.events()[-1], "replace_review")
        self.assertEqual(len(self.posts()), before)
        self.assertEqual(self.copies(), [])

class AlarmRollbackTests(ReplaceBase):
    def activation(self, mode):
        return (lambda p, pr: pr.get("status") == "ACTIVE" and self.meta.kind.get(p) == "adset"
                and p != "2100", mode)

    def test_activation_error_before_applied_rolls_back(self):
        """Явный отказ Meta на включение и старая как после паузы: старая возвращается в ACTIVE."""
        self.meta.rules.append(self.activation("def_before"))
        rc = self.run_r()
        self.assertEqual(rc, 1, self.lines)
        self.assertEqual(self.events()[-2:], ["replace_activate_intent", "replace_rolled_back"])
        self.assertEqual(self.status("2100"), "ACTIVE")
        self.assertEqual(self.status(self.copies()[0]), "PAUSED")
        self.assertEqual(self.meta.violations, [])

    def test_activation_error_not_definitive_is_review(self):
        """Ответ на включение потерян: старую не включаем, РАЗБОР."""
        self.meta.rules.append(self.activation("err_before"))
        rc = self.run_r()
        self.assertEqual(rc, 1, self.lines)
        self.assertEqual(self.events()[-1], "replace_review")
        self.assertEqual(self.status("2100"), "PAUSED")
        self.assertEqual(self.status(self.copies()[0]), "PAUSED")

    def test_activation_applied_then_error_is_review_new_paused(self):
        self.meta.rules.append(self.activation("err_after"))
        rc = self.run_r()
        self.assertEqual(rc, 1, self.lines)
        self.assertEqual(self.events()[-1], "replace_review")
        self.assertIn("replace_pause_new_intent", self.events())
        self.assertEqual(self.status(self.copies()[0]), "PAUSED")
        self.assertEqual(self.status("2100"), "PAUSED")

    def test_activation_silently_not_applied_is_review(self):
        self.meta.rules.append(self.activation("silent"))
        self.assertEqual(self.run_r(), 1, self.lines)
        self.assertEqual(self.events()[-1], "replace_review")
        self.assertEqual(self.status("2100"), "PAUSED")

    def test_restore_fails_is_alarm_both_paused(self):
        self.meta.rules.append(self.activation("def_before"))
        self.meta.rules.append((lambda p, pr: p == "2100" and pr.get("status") == "ACTIVE",
                                "silent"))
        rc = self.run_r()
        self.assertEqual(rc, 2, self.lines)
        self.assertTrue(any(x.startswith("ТРЕВОГА") for x in self.lines))
        self.assertIn("replace_alarm", self.events())
        self.assertEqual(self.status("2100"), "PAUSED")
        self.assertEqual(self.status(self.copies()[0]), "PAUSED")

    def test_old_changed_after_pause_is_review(self):
        def pause_then_rename(meta, path, params):
            res = FakeMeta.post(meta, path, params)
            meta.objs[path]["name"] = "Changed by human"
            return res
        self.meta.rules.append((lambda p, pr: p == "2100" and pr.get("status") == "PAUSED",
                                pause_then_rename))
        rc = self.run_r()
        self.assertEqual(rc, 1, self.lines)
        self.assertEqual(self.events()[-1], "replace_review")
        self.assertEqual(self.status("2100"), "PAUSED")
        self.assertEqual(self.status(self.copies()[0]), "PAUSED")

class ValidationTests(ReplaceBase):
    def test_two_actions_refused(self):
        prop, _ = make_prop([rep_action(), pause("2001")], pid="r2")
        with self.assertRaises(Refusal):
            P.validate_proposal(prop)

    def test_bad_fix_type_refused(self):
        act = rep_action()
        act["fix"]["type"] = "enhancements_off"
        prop, _ = make_prop([act], pid="r3")
        with self.assertRaises(Refusal):
            P.validate_proposal(prop)

    def test_extra_fix_key_refused(self):
        act = rep_action()
        act["fix"]["object"] = "adset"
        prop, _ = make_prop([act], pid="r4")
        with self.assertRaises(Refusal):
            P.validate_proposal(prop)

    def test_config_flags_validated(self):
        import json
        from metaexec.config import load_config
        base = make_cfg(os.path.join(self.dir, "d"))
        for key, val in (("allow_replace", "yes"), ("auto_clients", ["nobody"])):
            cfg = dict(base, **{key: val})
            path = os.path.join(self.dir, "c.json")
            with open(path, "w", encoding="utf-8") as f:
                json.dump(cfg, f)
            with self.subTest(key=key):
                with self.assertRaises(Refusal):
                    load_config(path)

    def test_old_config_loads_with_defaults(self):
        import json
        from metaexec.config import load_config
        path = os.path.join(self.dir, "c.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(make_cfg(os.path.join(self.dir, "d")), f)
        cfg = load_config(path)
        self.assertNotIn("allow_replace", cfg)


class CrashMatrixTests(ReplaceBase):
    """Обрыв после каждого POST (до и после записи в Meta) и после каждой записи журнала."""

    def fresh(self, n=None, when=None, meta_die=None, meta_when=None):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        data = os.path.join(d, "data")
        meta = rworld()
        meta.die_n, meta.when = meta_die, meta_when
        jr = CrashJournal(data, n=n, when=when)
        jr.init()
        return meta, jr, data

    def run_on(self, meta, jr, now, clock=None):
        factory = FakeFactory(meta)
        cfg = self.make_cfg()
        cfg["data_dir"] = jr.data_dir
        R.write_alive(jr.data_dir, now)
        return R.run(self.prop, self.h, cfg, jr, factory, True, now, out=lambda x: None,
                     approve=approve_ok, clock=clock or self.ft.clock_for(now),
                     sleep=self.ft.sleep)

    def check_final(self, meta, data, since):
        """since — индекс вызовов Meta перед повтором (None — повтора не было, это новый запуск)."""
        j = Journal(data)
        evs = [r["event"] for r in j.records() if r.get("action_id") == "r1#1"]
        self.assertEqual(meta.violations, [], "обе ACTIVE после POST")
        old_posts = [c for c in meta.calls if c[0] == "POST" and c[1] == "2100"
                     and "targeting" in c[2]]
        self.assertEqual(old_posts, [], "targeting POST в старую")
        copies = [o for o, obj in meta.objs.items() if meta.kind[o] == "adset"
                  and obj.get("source_adset_id") == "2100"]
        self.assertLessEqual(len(copies), 1)
        if since is not None:
            later = [c for c in meta.calls[since:] if c[0] == "POST"
                     and c[2].get("status") == "ACTIVE"]
            self.assertEqual(later, [], "повтор не шлёт ACTIVE")
        active = [o for o in ["2100"] + copies if meta.objs[o]["status"] == "ACTIVE"]
        self.assertLessEqual(len(active), 1, "не две ACTIVE")
        self.assertTrue({"replace_done", "replace_review", "replace_alarm",
                         "replace_rolled_back"} & set(evs), evs)

    def second_run(self, meta, data, now):
        started = any(r.get("event") == "replace_start" for r in Journal(data).records())
        since = len(meta.calls)
        self.run_on(meta, Journal(data), now)
        return since if started else None

    def test_matrix(self):
        meta, jr, data = self.fresh()
        self.assertEqual(self.run_on(meta, jr, NOW), 0)
        total_posts, total_writes = meta.n, jr.w
        self.assertGreaterEqual(total_posts, 5)
        for k in range(1, total_posts + 1):
            for when in ("before", "after"):
                with self.subTest(post=k, when=when):
                    meta, jr, data = self.fresh(meta_die=k, meta_when=when)
                    meta.when = when
                    with self.assertRaises(Died):
                        self.run_on(meta, jr, NOW)
                    meta.die_n = None
                    since = self.second_run(meta, data, NOW2)
                    self.check_final(meta, data, since)
        for k in range(1, total_writes + 1):
            for when in ("before", "after"):
                with self.subTest(write=k, when=when):
                    meta, jr, data = self.fresh(n=k, when=when)
                    with self.assertRaises(Died):
                        self.run_on(meta, jr, NOW)
                    since = self.second_run(meta, data, NOW2)
                    self.check_final(meta, data, since)

class EventCrashJournal(Journal):
    """Журнал: смерть процесса сразу после записи события ev (запись попала)."""

    def __init__(self, data_dir, ev):
        super().__init__(data_dir)
        self.ev = ev

    def append(self, rec):
        super().append(rec)
        if rec.get("type") == R.TYPE and rec.get("event") == self.ev:
            raise Died("после " + self.ev)


EXP = {"age_min": 25, "age_max": 45, "geo_locations": {"countries": ["US"],
       "location_types": ["frequently_in", "home", "recent"]},
       "excluded_geo_locations": {"cities": [{"key": "7", "country": "UA"}],
                                  "location_types": ["home", "recent"]},
       "targeting_automation": {"advantage_audience": 0}}


class MetaAddsTests(unittest.TestCase):
    """_meta_strip: разрешённые добавки снимаются, всё прочее даёт расхождение."""

    def same(self, got, exp=EXP):
        return X.same(exp, R._meta_strip(exp, got))

    def test_allowed_additions_each_alone(self):
        got = copy.deepcopy(EXP)
        got["user_age_unknown"] = False
        self.assertTrue(self.same(got))
        exp = copy.deepcopy(EXP)
        del exp["geo_locations"]["location_types"]
        self.assertTrue(self.same(copy.deepcopy(EXP), exp))  # Meta дописала location_types
        exp = copy.deepcopy(EXP)
        del exp["excluded_geo_locations"]["location_types"]
        self.assertTrue(self.same(copy.deepcopy(EXP), exp))  # excluded location_types

    def test_city_fields_allowed_when_absent_in_expected(self):
        got = copy.deepcopy(EXP)
        got["excluded_geo_locations"]["cities"][0].update(
            {"name": "Город", "region": "Регион", "region_id": "9", "country": "UA",
             "distance_unit": "mile"})
        self.assertTrue(self.same(got))

    def test_city_order_not_a_difference(self):
        exp = copy.deepcopy(EXP)
        exp["geo_locations"]["cities"] = [{"key": "1"}, {"key": "2"}]
        got = copy.deepcopy(exp)
        got["geo_locations"]["cities"] = [{"key": "2", "name": "B"}, {"key": "1", "name": "A"}]
        self.assertTrue(self.same(got, exp))

    def test_forbidden_user_age_unknown_true(self):
        got = copy.deepcopy(EXP)
        got["user_age_unknown"] = True
        self.assertFalse(self.same(got))

    def test_user_age_unknown_zero_is_not_false(self):
        got = copy.deepcopy(EXP)
        got["user_age_unknown"] = 0
        self.assertFalse(self.same(got))

    def test_user_age_unknown_in_expected_must_match(self):
        exp = dict(copy.deepcopy(EXP), user_age_unknown=True)
        got = dict(copy.deepcopy(EXP), user_age_unknown=False)
        self.assertFalse(self.same(got, exp))

    def test_unknown_addition_is_difference(self):
        got = copy.deepcopy(EXP)
        got["publisher_platforms"] = ["facebook"]
        self.assertFalse(self.same(got))

    def test_location_types_other_list_is_difference(self):
        got = copy.deepcopy(EXP)
        got["geo_locations"]["location_types"] = ["home"]
        exp = copy.deepcopy(EXP)
        del exp["geo_locations"]["location_types"]
        self.assertFalse(self.same(got, exp))

    def test_excluded_block_absent_in_expected_is_difference(self):
        exp = copy.deepcopy(EXP)
        del exp["excluded_geo_locations"]
        self.assertFalse(self.same(copy.deepcopy(EXP), exp))

    def test_city_field_in_expected_must_match(self):
        exp = copy.deepcopy(EXP)
        exp["excluded_geo_locations"]["cities"][0]["distance_unit"] = "kilometer"
        got = copy.deepcopy(EXP)
        got["excluded_geo_locations"]["cities"][0]["distance_unit"] = "mile"
        self.assertFalse(self.same(got, exp))

    def test_missing_key_from_expected_is_difference(self):
        got = copy.deepcopy(EXP)
        del got["targeting_automation"]
        self.assertFalse(self.same(got))


class MetaRefusalTests(unittest.TestCase):
    def test_no_advantage_audience(self):
        with self.assertRaises(Refusal) as cm:
            R._meta_refusals({"age_max": 45, "targeting_automation": {}}, "g")
        self.assertIn("1870227", str(cm.exception))
        with self.assertRaises(Refusal):
            R._meta_refusals({"age_max": 45}, "g")

    def test_adv_on_under_65(self):
        with self.assertRaises(Refusal) as cm:
            R._meta_refusals({"age_max": 45, "targeting_automation": {"advantage_audience": 1}},
                             "g")
        self.assertIn("1870189", str(cm.exception))

    def test_adv_on_without_age_max_refused(self):
        with self.assertRaises(Refusal):
            R._meta_refusals({"targeting_automation": {"advantage_audience": 1}}, "g")

    def test_adv_on_at_65_ok(self):
        R._meta_refusals({"age_max": 65, "targeting_automation": {"advantage_audience": 1}}, "g")

    def test_adv_off_any_age_ok(self):
        R._meta_refusals({"age_max": 45, "targeting_automation": {"advantage_audience": 0}}, "g")

    def test_radius_on_excluded_city(self):
        exp = {"age_max": 65, "targeting_automation": {"advantage_audience": 0},
               "excluded_geo_locations": {"cities": [{"key": "7", "radius": 10}]}}
        with self.assertRaises(Refusal) as cm:
            R._meta_refusals(exp, "g")
        self.assertIn("3858788", str(cm.exception))


class ReplaceMetaTests(ReplaceBase):
    def test_copy_takes_no_targeting_and_targeting_posted_whole(self):
        self.assertEqual(self.run_r(), 0, self.lines)
        new = self.copies()[0]
        copy_posts = [c for c in self.posts() if c[1] == "2100/copies"]
        self.assertEqual(len(copy_posts), 1)
        self.assertNotIn("targeting", copy_posts[0][2])
        full = [c for c in self.posts() if c[1] == new and "targeting" in c[2]]
        self.assertEqual(len(full), 1)
        self.assertEqual(full[0][2]["targeting"]["targeting_automation"],
                         {"advantage_audience": 0})

    def test_targeting_automation_dropped_by_meta_is_review(self):
        self.meta.mutate_targeting = lambda t: {k: v for k, v in t.items()
                                                if k != "targeting_automation"}
        self.assertEqual(self.run_r(), 1, self.lines)
        self.assertIn("replace_review", self.events())
        self.assertEqual(self.status("2100"), "ACTIVE")
        self.assertEqual(self.status(self.copies()[0]), "PAUSED")

    def test_no_advantage_audience_in_old_refused_offline_of_posts(self):
        self.meta.objs["2100"]["targeting"]["targeting_automation"] = {}
        with self.assertRaises(Refusal) as cm:
            self.run_r()
        self.assertIn("advantage_audience", str(cm.exception))
        self.assertEqual(self.posts(), [])
        self.assertEqual(self.journal.records(), [])

    def test_cbo_refused(self):
        self.meta.objs["1005"]["daily_budget"] = "500"
        self.meta.objs["2100"]["daily_budget"] = None
        with self.assertRaises(Refusal) as cm:
            self.run_r()
        self.assertIn("CBO", str(cm.exception))
        self.assertEqual(self.posts(), [])
        self.assertEqual(self.journal.records(), [])

    def test_attribution_missing_is_note_in_replace_start(self):
        self.meta.objs["2100"].pop("attribution_spec", None)  # Meta не отдала
        self.assertEqual(self.run_r(), 0, self.lines)
        st = [r for r in self.journal.records() if r.get("event") == "replace_start"][0]
        self.assertIn("attribution_spec", st.get("note") or "")
        self.assertTrue(any("attribution_spec" in x for x in self.lines))

    def test_in_process_then_settles(self):
        self.meta.inproc_reads = 3
        self.assertEqual(self.run_r(), 0, self.lines)
        self.assertEqual(self.events(), SEQ)
        self.assertTrue(self.ft.slept)

    def test_in_process_beyond_limit_stops_without_review(self):
        self.meta.inproc_reads = 10 ** 6
        with self.assertRaises(Refusal) as cm:
            self.run_r()
        self.assertIn("повторите позже", str(cm.exception))
        self.assertGreater(self.ft.t, R.SETTLE_LIMIT.total_seconds())
        self.assertNotIn("replace_review", self.events())
        self.assertNotIn("replace_alarm", self.events())
        self.assertEqual(self.status("2100"), "ACTIVE")
        self.assertEqual([c for c in self.posts() if c[1] == "2100" and "status" in c[2]], [])
        # повтор после обрыва не продолжает: только РАЗБОР, без включения
        self.meta.inproc_reads = 0
        rc = self.run_r(now=NOW2, journal=Journal(self.data_dir))
        self.assertEqual(rc, 1, self.lines)
        self.assertEqual(self.events()[-1], "replace_review")
        self.assertEqual([c for c in self.posts() if c[2].get("status") == "ACTIVE"], [])

    def test_pause_new_intent_before_post(self):
        def activate_then_drift(meta, path, params):
            res = FakeMeta.post(meta, path, params)
            meta.objs[path]["targeting"]["publisher_platforms"] = ["instagram"]
            return res
        self.meta.rules.append((lambda p, pr: pr.get("status") == "ACTIVE"
                                and self.meta.kind.get(p) == "adset" and p != "2100",
                                activate_then_drift))
        self.assertEqual(self.run_r(), 1, self.lines)
        self.assertIn("replace_pause_new_intent", self.events())
        self.assertEqual(self.status("2100"), "PAUSED")
        self.assertEqual(self.status(self.copies()[0]), "PAUSED")
        self.assertEqual(self.meta.violations, [])

    def crash_at(self, ev):
        self.journal = EventCrashJournal(self.data_dir, ev)
        with self.assertRaises(Died):
            self.run_r(journal=self.journal)
        self.journal = Journal(self.data_dir)

    def resume_r(self, cfg=None, now=NOW2):
        return R.resume("r1#1", cfg or self.cfg, self.journal, self.factory, True, now,
                        out=self.lines.append, clock=self.ft.clock_for(now), sleep=self.ft.sleep)

    def test_repeat_after_copy_reviews_without_writes(self):
        self.crash_at("replace_copied")
        cfg = self.make_cfg()
        cfg["allow_replace"] = False
        before = self.meta.posts
        rc = self.resume_r(cfg=cfg)
        self.assertEqual(rc, 1, self.lines)
        self.assertEqual(self.meta.posts, before)
        self.assertNotIn("replace_targeting_intent", self.events())
        self.assertEqual(self.events()[-1], "replace_review")
        self.assertEqual(self.status("2100"), "ACTIVE")
        self.assertEqual(self.status(self.copies()[0]), "PAUSED")

    def test_repeat_auto_clients_off_reviews_without_writes(self):
        self.crash_at("replace_copied")
        cfg = self.make_cfg()
        cfg["auto_clients"] = []
        before = self.meta.posts
        rc = self.resume_r(cfg=cfg)
        self.assertEqual(rc, 1, self.lines)
        self.assertEqual(self.meta.posts, before)

    def test_repeat_protected_now_reviews_without_writes(self):
        self.crash_at("replace_copied")
        cfg = self.make_cfg(acme_protected=[{"name": "x", "id": "2100"}])
        before = self.meta.posts
        rc = self.resume_r(cfg=cfg)
        self.assertEqual(rc, 1, self.lines)
        self.assertEqual(self.meta.posts, before)

    def test_repeat_after_old_pause_reviews_no_activation(self):
        self.crash_at("replace_old_paused")
        cfg = self.make_cfg()
        cfg["allow_replace"] = False
        before = len(self.posts())
        rc = self.resume_r(cfg=cfg)
        self.assertEqual(rc, 1, self.lines)
        self.assertEqual(self.events()[-1], "replace_review")
        new = self.copies()[0]
        self.assertEqual(self.status("2100"), "PAUSED")
        self.assertEqual(self.status(new), "PAUSED")
        self.assertEqual([c for c in self.posts()[before:] if c[2].get("status") == "ACTIVE"], [])

    def test_repeat_new_active_old_paused_reviews_without_post(self):
        self.crash_at("replace_old_paused")
        new = self.copies()[0]
        self.meta.objs[new]["status"] = "ACTIVE"
        cfg = self.make_cfg()
        cfg["allow_replace"] = False
        before = self.meta.posts
        rc = self.resume_r(cfg=cfg)
        self.assertEqual(rc, 1, self.lines)
        self.assertEqual(self.meta.posts, before)
        self.assertEqual(self.status("2100"), "PAUSED")

    def test_both_active_on_repeat_new_paused_review(self):
        self.crash_at("replace_old_paused")
        new = self.copies()[0]
        self.meta.objs["2100"]["status"] = "ACTIVE"
        self.meta.objs[new]["status"] = "ACTIVE"
        rc = self.resume_r()
        self.assertEqual(rc, 1, self.lines)
        self.assertEqual(self.events()[-1], "replace_review")
        self.assertIn("replace_pause_new_intent", self.events())
        self.assertEqual(self.status(new), "PAUSED")
        self.assertEqual(self.status("2100"), "ACTIVE")

class PreWriteCrashJournal(Journal):
    """Журнал: смерть процесса ДО записи события ev (POST уже ушёл, запись не попала)."""

    def __init__(self, data_dir, ev):
        super().__init__(data_dir)
        self.ev = ev

    def append(self, rec):
        if rec.get("type") == R.TYPE and rec.get("event") == self.ev:
            raise Died("до записи " + self.ev)
        super().append(rec)


class RepeatGuardGapTests(ReplaceBase):
    def test_gap_after_old_pause_post_before_record_is_review(self):
        """Обрыв между POST паузы старой и replace_old_paused: повтор только читает и ставит РАЗБОР,
        старую не возвращает и не включает."""
        self.journal = PreWriteCrashJournal(self.data_dir, "replace_old_paused")
        with self.assertRaises(Died):
            self.run_r(journal=self.journal)
        self.journal = Journal(self.data_dir)
        self.assertEqual(self.status("2100"), "PAUSED")
        self.assertNotIn("replace_old_paused", self.events())
        new = self.copies()[0]
        cfg = self.make_cfg()
        cfg["allow_replace"] = False
        before = len(self.posts())
        rc = R.resume("r1#1", cfg, self.journal, self.factory, True, NOW2,
                      out=self.lines.append, clock=self.ft.clock_for(NOW2), sleep=self.ft.sleep)
        self.assertEqual(rc, 1, self.lines)
        self.assertEqual(self.events()[-1], "replace_review")
        self.assertEqual(self.status("2100"), "PAUSED")
        self.assertEqual(self.status(new), "PAUSED")
        self.assertEqual(len(self.posts()), before)

class RuleTests(ReplaceBase):
    """Новое правило включения: ACTIVE только в запуске с подтверждённой паузой старой, окно первого
    часа, сверка копии (настройки, targeting, активность), объявления, повтор только читает."""

    def crash_at(self, ev):
        self.journal = EventCrashJournal(self.data_dir, ev)
        with self.assertRaises(Died):
            self.run_r(journal=self.journal)
        self.journal = Journal(self.data_dir)

    def resume_r(self, cfg=None, now=NOW2):
        return R.resume("r1#1", cfg or self.cfg, self.journal, self.factory, True, now,
                        out=self.lines.append, clock=self.ft.clock_for(now), sleep=self.ft.sleep)

    def _ad_pending(self, status):
        """Новые объявления после включения получают effective_status (модерация/отказ)."""
        def mode(meta, path, params):
            res = FakeMeta.post(meta, path, params)
            meta.objs[path]["effective_status"] = status
            return res
        self.meta.rules.append((lambda p, pr: self.meta.kind.get(p) == "ad"
                                and pr.get("status") == "ACTIVE", mode))

    def test_pause_old_reply_lost_never_activates(self):
        self.meta.rules.append((lambda p, pr: p == "2100" and pr.get("status") == "PAUSED",
                                "err_after"))
        rc = self.run_r()
        self.assertEqual(rc, 1, self.lines)
        self.assertEqual(self.events()[-1], "replace_review")
        self.assertNotIn("replace_activate_intent", self.events())
        self.assertEqual([c for c in self.posts() if c[2].get("status") == "ACTIVE"
                          and c[1] == self.copies()[0]], [])
        self.assertEqual(self.status(self.copies()[0]), "PAUSED")

    def test_repeat_after_hour_is_read_only(self):
        self.crash_at("replace_copied")
        new = self.copies()[0]
        self.meta.objs[new]["status"] = "ACTIVE"
        before = len(self.posts())
        rc = self.resume_r(now=NOW + timedelta(hours=2))
        self.assertEqual(rc, 1, self.lines)
        self.assertEqual(self.events()[-1], "replace_review")
        self.assertEqual(len(self.posts()), before)
        self.assertEqual(self.status(new), "ACTIVE")

    def test_activation_then_old_active_pauses_new(self):
        def act_then_old_on(meta, path, params):
            res = FakeMeta.post(meta, path, params)
            meta.objs["2100"]["status"] = "ACTIVE"
            meta.objs["2100"]["effective_status"] = "ACTIVE"
            return res
        self.meta.rules.append((lambda p, pr: pr.get("status") == "ACTIVE"
                                and self.meta.kind.get(p) == "adset" and p != "2100",
                                act_then_old_on))
        rc = self.run_r()
        self.assertEqual(rc, 1, self.lines)
        self.assertEqual(self.events()[-1], "replace_review")
        self.assertIn("replace_pause_new_intent", self.events())
        self.assertEqual(self.status(self.copies()[0]), "PAUSED")

    def test_ads_pending_review_waits_then_reviews(self):
        self._ad_pending("PENDING_REVIEW")
        rc = self.run_r()
        self.assertEqual(rc, 1, self.lines)
        self.assertEqual(self.events()[-1], "replace_review")
        self.assertNotIn("replace_pause_old_intent", self.events())
        self.assertEqual(self.status("2100"), "ACTIVE")
        self.assertGreater(self.ft.t, R.LIMIT_WAIT.total_seconds())

    def test_ads_disallowed_status_reviews_at_once(self):
        self._ad_pending("DISAPPROVED")
        rc = self.run_r()
        self.assertEqual(rc, 1, self.lines)
        self.assertNotIn("replace_pause_old_intent", self.events())
        self.assertEqual(self.status("2100"), "ACTIVE")

    def test_copy_lost_reply_found_by_signs_and_activity_done(self):
        self.meta.rules.append((lambda p, pr: p == "2100/copies", "err_after"))
        self.assertEqual(self.run_r(), 0, self.lines)
        self.assertEqual(self.events()[-1], "replace_done")
        self.assertEqual(self.status(self.copies()[0]), "ACTIVE")

    def test_copy_lost_reply_without_activity_reviews(self):
        self.meta.act_skip = True
        self.meta.rules.append((lambda p, pr: p == "2100/copies", "err_after"))
        self.assertEqual(self.run_r(), 1, self.lines)
        self.assertEqual(self.events()[-1], "replace_review")
        self.assertEqual(self.status("2100"), "ACTIVE")
        self.assertEqual(self.status(self.copies()[0]), "PAUSED")

    def test_copy_lost_reply_not_applied_reviews(self):
        self.meta.rules.append((lambda p, pr: p == "2100/copies", "err_before"))
        self.assertEqual(self.run_r(), 1, self.lines)
        self.assertEqual(self.events()[-1], "replace_review")
        self.assertEqual(self.copies(), [])

    def test_copy_lost_reply_created_before_intent_is_not_ours(self):
        def early(meta, src, nid):
            meta.objs[nid]["created_time"] = "2026-12-22T11:00:00+0000"
        self.meta.copy_hook = early
        self.meta.rules.append((lambda p, pr: p == "2100/copies", "err_after"))
        self.assertEqual(self.run_r(), 1, self.lines)
        self.assertEqual(self.events()[-1], "replace_review")

    def test_copy_response_name_without_marker_reviews(self):
        def rename(meta, src, nid):
            meta.objs[nid]["name"] = "Чужая группа"
        self.meta.copy_hook = rename
        self.assertEqual(self.run_r(), 1, self.lines)
        self.assertEqual(self.events()[-1], "replace_review")
        self.assertTrue(any("метки" in x for x in self.lines))

    def test_copy_start_time_differs_reviews(self):
        def start(meta, src, nid):
            meta.objs[nid]["start_time"] = "2027-01-01T00:00:00+0000"
        self.meta.copy_hook = start
        self.assertEqual(self.run_r(), 1, self.lines)
        self.assertEqual(self.events()[-1], "replace_review")
        self.assertTrue(any("start_time" in x for x in self.lines))

    def test_copy_targeting_differs_reviews(self):
        def tgt(meta, src, nid):
            meta.objs[nid]["targeting"] = {"age_min": 18, "age_max": 65}
        self.meta.copy_hook = tgt
        self.assertEqual(self.run_r(), 1, self.lines)
        self.assertTrue(any("targeting" in x for x in self.lines))
        self.assertNotIn("replace_targeting_intent", self.events())

    def test_stop_after_copy_refuses_before_targeting(self):
        def stop(meta, src, nid):
            open(os.path.join(self.data_dir, "STOP"), "w").close()
        self.meta.copy_hook = stop
        with self.assertRaises(Refusal):
            self.run_r()
        new = self.copies()[0]
        self.assertEqual([c for c in self.posts() if c[1] == new and "targeting" in c[2]], [])
        self.assertEqual(self.status("2100"), "ACTIVE")

    def test_old_budget_changed_after_pause_reviews(self):
        def pause_then_budget(meta, path, params):
            res = FakeMeta.post(meta, path, params)
            meta.objs["2100"]["daily_budget"] = "400"
            return res
        self.meta.rules.append((lambda p, pr: p == "2100" and pr.get("status") == "PAUSED",
                                pause_then_budget))
        self.assertEqual(self.run_r(), 1, self.lines)
        self.assertNotIn("replace_activate_intent", self.events())
        self.assertEqual(self.status(self.copies()[0]), "PAUSED")

    def test_outside_window_refused_before_anything(self):
        with self.assertRaises(Refusal) as cm:
            self.run_r(now=NOW + timedelta(hours=1))
        self.assertIn("вне окна: первый час суток кабинета", str(cm.exception))
        self.assertEqual(self.posts(), [])
        self.assertEqual(self.journal.records(), [])

    def test_outside_window_phrase_for_owner(self):
        """Старая классификация отсрочек (LATER_MARKS) удалена: владельцу — фраза по тексту отказа."""
        from metaexec import texts as TX
        with self.assertRaises(Refusal) as cm:
            self.run_r(now=NOW + timedelta(hours=1))
        self.assertEqual(TX.reason_phrase(str(cm.exception)), "не время замены")

    def test_no_timezone_refused_with_text(self):
        self.meta.tz = None
        with self.assertRaises(Refusal) as cm:
            self.run_r()
        self.assertIn("timezone_name", str(cm.exception))
        self.assertEqual(self.posts(), [])

    def test_unknown_timezone_refused(self):
        self.meta.tz = "Nowhere/Zone"
        with self.assertRaises(Refusal) as cm:
            self.run_r()
        self.assertIn("неизвестный часовой пояс", str(cm.exception))
        self.assertEqual(self.posts(), [])

    def test_window_closed_at_pause_time_reviews_old_untouched(self):
        def jump(meta, src, nid):
            self.ft.t += 7200  # копия заняла два часа: до паузы старой окно закрыто
        self.meta.copy_hook = jump
        self.assertEqual(self.run_r(), 1, self.lines)
        self.assertTrue(any("вне окна" in x for x in self.lines))
        self.assertEqual(self.status("2100"), "ACTIVE")
        self.assertEqual([c for c in self.posts() if c[1] == "2100" and "status" in c[2]], [])


if __name__ == "__main__":
    unittest.main()


class HookJournal(Journal):
    """Журнал, после записи события ev вызывает hook (без падения)."""

    def __init__(self, data_dir, ev, hook):
        super().__init__(data_dir)
        self.ev, self.hook = ev, hook

    def append(self, rec):
        super().append(rec)
        if rec.get("type") == R.TYPE and rec.get("event") == self.ev:
            self.hook()


class RepeatAndPreActivationTests(ReplaceBase):
    def test_started_run_with_file_does_not_ask_approval(self):
        """Замена уже начата: повторный запуск с файлом не спрашивает приёмку, итог — РАЗБОР."""
        self.journal = CrashJournal(self.data_dir, n=8, when="after")  # после replace_old_paused
        with self.assertRaises(Died):
            self.run_r(journal=self.journal)
        self.journal = Journal(self.data_dir)

        def boom(p, s, n):
            raise AssertionError("приёмку спросили у повтора")
        rc = self.run_r(now=NOW2, approve=boom)
        self.assertEqual(rc, 1, self.lines)
        self.assertEqual(self.events()[-1], "replace_review")
        self.assertEqual(self.status("2100"), "PAUSED")
        self.assertEqual(self.status(self.copies()[0]), "PAUSED")

    def test_old_budget_changed_before_activation_is_review(self):
        """Между паузой старой и включением новой бюджет старой поменяли: новую не включаем."""
        def change_budget():
            self.meta.objs["2100"]["daily_budget"] = 999
        self.journal = HookJournal(self.data_dir, "replace_old_paused", change_budget)
        rc = self.run_r(journal=self.journal)
        self.assertEqual(rc, 1, self.lines)
        self.assertNotIn("replace_activate_intent", self.events())
        self.assertEqual(self.events()[-1], "replace_review")
        self.assertEqual(self.status("2100"), "PAUSED")
        self.assertEqual(self.status(self.copies()[0]), "PAUSED")
