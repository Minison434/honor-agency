import copy
import fcntl
import os
import re
import shutil
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

from tests.fakepaperclip import COMPANY_ID, TEAMLEAD_ID
from metaexec import fixes as X
from metaexec import proposal as P
from metaexec.errors import Refusal
from metaexec.executor import _snap, apply_proposal, rollback
from metaexec.graph import Graph
from metaexec.journal import Journal
from tests.fakemeta import FakeFactory, FakeMeta, FakeOpener, etalon_keys, plan_hash_for
from tests.fakepaperclip import approve_ok

NOW = datetime(2026, 12, 22, 12, 0, tzinfo=timezone.utc)
ACC = "act_1"
ACC_W = {"bakery": "act_000000000000005", "school": "act_000000000000004",
         "bikes": "act_000000000000003", "9primers": "act_000000000000006"}


def world():
    m = FakeMeta("act_1")
    m.add("campaign", "1001", "Camp A", daily_budget=500)
    m.add("campaign", "1002", "Demo Dir", daily_budget=100)
    m.add("campaign", "1004", "Camp ABO")  # без бюджета на уровне кампании: цель для создания групп
    m.add("adset", "500", "Etalon", campaign_id="1001", daily_budget=300)
    m.add("adset", "2001", "Group A", campaign_id="1001", daily_budget=300)
    m.add("adset", "2002", "Demo grp", campaign_id="1002", daily_budget=100)
    m.add("ad", "3001", "Ad A", campaign_id="1001", adset_id="2001")
    m.add("ad", "3002", "Ad Demo", campaign_id="1002", adset_id="2002")
    m.add("campaign", "9001", "Foreign", account="act_9", daily_budget=1)
    return m


def make_cfg(data_dir, live=True, allow_budget=True, daily_limit=10, daily_create_limit=3,
             acme_protected=None, acme_caps=None):
    acme = {"account": ACC, "mode": "full",
           "protected": [{"name": "Demo Dir", "id": "1002"}] if acme_protected is None else acme_protected,
           **etalon_keys(["500"], budget=1000),
           "budget_caps": {"1001": 1000} if acme_caps is None else acme_caps,
           "preflight": {}}
    clients = {"acme": acme,
               "other": {"account": "act_2", "mode": "full", "protected": [],
                       **etalon_keys([]), "budget_caps": {}, "preflight": {}}}
    for key, acc in ACC_W.items():
        clients[key] = {"account": acc, "mode": "watch_only", "protected": [],
                        **etalon_keys([]), "budget_caps": {}, "preflight": {}}
    return {"api_version": "v23.0", "live": live, "allow_budget": allow_budget,
            "daily_limit": daily_limit, "daily_create_limit": daily_create_limit,
            "data_dir": data_dir, "approvers": ["teamlead"], "clients": clients,
            "paperclip_company_id": COMPANY_ID, "paperclip_teamlead_id": TEAMLEAD_ID}


def make_prop(actions, pid="p1", client="acme", account=ACC, author="bot",
              accepted_by="teamlead", created="2026-12-22T10:00:00+00:00",
              accepted_at="2026-12-22T11:00:00+00:00", accepted=True):
    prop = {"id": pid, "client": client, "account": account, "created": created,
            "author": author, "issue": "HON-42",
            "accepted": {"by": accepted_by, "at": accepted_at} if accepted else None,
            "reason": "тест", "expected": "тест", "actions": actions}
    return prop, P._hash(prop)


def rename(oid="1001", frm="Camp A", to="Camp A2", obj="campaign"):
    return {"type": "rename", "object": obj, "object_id": oid, "from": frm, "to": to}


def pause(oid="2001", obj="adset"):
    return {"type": "pause", "object": obj, "object_id": oid}


def budget(oid="1001", frm=500, to=600, obj="campaign"):
    return {"type": "budget", "object": obj, "object_id": oid, "from": frm, "to": to}


def create_campaign(name="Camp X"):
    return {"type": "create_campaign", "name": name, "objective": "OUTCOME_TRAFFIC"}


def create_adset(name="Set X", cid="1004", etalon="500"):
    return {"type": "create_adset", "name": name, "campaign_id": cid,
            "etalon_adset_id": etalon}


def copy_adset(name="Copy X", src="500", cid="1004"):
    return {"type": "copy_adset", "name": name, "source_adset_id": src, "campaign_id": cid}


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.data_dir = os.path.join(self.dir, "data")
        self.journal = Journal(self.data_dir)
        self.journal.init()
        self.meta = world()
        self.factory = FakeFactory(self.meta)
        self.cfg = make_cfg(self.data_dir)
        self.lines = []
        self.out = self.lines.append

    def apply(self, prop, h, live=True, now=NOW, cfg=None, approve=approve_ok,
              plan_hash="auto", clock=None):
        cfg = cfg or self.cfg
        if plan_hash == "auto":
            plan_hash = plan_hash_for(prop, h, cfg, self.journal, self.factory, now) if live else None
        return apply_proposal(prop, h, cfg, self.journal, self.factory,
                              live, now, out=self.out, approve=approve, plan_hash=plan_hash,
                              clock=clock)

    def rollback(self, aid, live=True, now=NOW, cfg=None, approve=approve_ok,
                 plan_hash="auto", clock=None):
        """plan_hash='auto' для любого отката: хэш из dry-run (А), приёмка approve_ok."""
        cfg = cfg or self.cfg
        if live and plan_hash == "auto":
            plan_hash = self.rb_plan_hash(aid, now, cfg)
        return rollback(aid, cfg, self.journal, self.factory, live, now, out=self.out,
                        approve=approve, plan_hash=plan_hash, clock=clock)

    def rb_plan_hash(self, aid, now, cfg):
        lines = []
        rollback(aid, cfg, self.journal, self.factory, False, now, out=lines.append)
        prefix = "план отката sha256: "
        return next(x[len(prefix):] for x in lines if x.startswith(prefix))

    def seed_owned(self, oid, typ="create_adset", account=ACC, client="acme"):
        self.journal.append({"ts": "2026-12-01T10:00:00+00:00", "event": "done",
                             "action_id": "old#1", "proposal": "old", "hash": "h",
                             "client": client, "account": account, "author": "bot",
                             "accepted_by": "teamlead", "type": typ, "object": "adset",
                             "object_id": oid, "before": None, "request": None,
                             "response": None, "after": None, "note": ""})

    def events(self, aid):
        return [r for r in self.journal.records() if r.get("action_id") == aid]

    def names(self, name):
        """Id объектов с базовым именем (без метки « [mx ...]»)."""
        return [k for k, v in self.meta.objs.items()
                if re.sub(r" \[mx [^\]]*\]$", "", v.get("name") or "") == name]

    def mk(self, h, aid="p1#1"):
        return " [mx {} {}]".format(aid, h[:8])

    def applied(self, actions, pid="p1"):
        prop, h = make_prop(actions, pid=pid)
        self.apply(prop, h)
        return prop, h


class RefusalTests(Base):
    def assertNoCall(self):
        self.assertEqual(self.factory.calls, [])
        self.assertEqual(self.meta.posts, 0)

    def test_watch_only_refused_before_factory(self):
        for client, acc in ACC_W.items():
            with self.subTest(client=client):
                prop, h = make_prop([rename()], client=client, account=acc)
                with self.assertRaises(Refusal):
                    self.apply(prop, h)
        self.assertNoCall()

    def test_unknown_client(self):
        prop, h = make_prop([rename()], client="nobody")
        with self.assertRaises(Refusal):
            self.apply(prop, h)
        self.assertNoCall()

    def test_foreign_account(self):
        prop, h = make_prop([rename()], account="act_2")
        with self.assertRaises(Refusal):
            self.apply(prop, h)
        self.assertNoCall()

    def test_live_needs_cfg_live(self):
        prop, h = make_prop([rename()])
        cfg = make_cfg(self.data_dir, live=False)
        with self.assertRaises(Refusal):
            self.apply(prop, h, cfg=cfg)
        self.assertNoCall()

    def test_stop_global(self):
        open(os.path.join(self.data_dir, "STOP"), "w").close()
        prop, h = make_prop([rename()])
        with self.assertRaises(Refusal):
            self.apply(prop, h)
        self.assertNoCall()

    def test_stop_client(self):
        open(os.path.join(self.data_dir, "STOP.acme"), "w").close()
        prop, h = make_prop([rename()])
        with self.assertRaises(Refusal):
            self.apply(prop, h)
        self.assertNoCall()

    def test_forbidden_types(self):
        for typ in ("activate", "delete"):
            with self.subTest(typ=typ):
                prop, h = make_prop([{"type": typ, "object": "campaign", "object_id": "1001"}])
                with self.assertRaises(Refusal):
                    self.apply(prop, h)
        self.assertNoCall()

    def test_extra_field(self):
        act = rename()
        act["extra"] = 1
        prop, h = make_prop([act])
        with self.assertRaises(Refusal):
            self.apply(prop, h)
        self.assertNoCall()

    def test_pause_not_owned(self):
        prop, h = make_prop([pause("2001")])
        with self.assertRaises(Refusal):
            self.apply(prop, h)
        self.assertNoCall()

    def test_protected_by_name(self):
        prop, h = make_prop([rename("1002", "Demo Dir", "X")])
        with self.assertRaises(Refusal):
            self.apply(prop, h)
        self.assertEqual(self.meta.posts, 0)

    def test_protected_children_by_name(self):
        for act in (rename("2002", "Demo grp", "X", obj="adset"),
                    rename("3002", "Ad Demo", "X", obj="ad")):
            with self.subTest(oid=act["object_id"]):
                prop, h = make_prop([act])
                with self.assertRaises(Refusal):
                    self.apply(prop, h)
        self.assertEqual(self.meta.posts, 0)

    def test_protected_by_id_direct(self):
        cfg = make_cfg(self.data_dir, acme_protected=[{"name": "Camp A", "id": "1001"}])
        prop, h = make_prop([rename("1001")])
        with self.assertRaises(Refusal):
            self.apply(prop, h, cfg=cfg)
        self.assertNoCall()

    def test_protected_by_id_children(self):
        cfg = make_cfg(self.data_dir, acme_protected=[{"name": "Camp A", "id": "1001"}])
        prop, h = make_prop([rename("2001", "Group A", "X", obj="adset")])
        with self.assertRaises(Refusal):
            self.apply(prop, h, cfg=cfg)
        self.assertEqual(self.meta.posts, 0)

    def test_protected_name_not_found(self):
        cfg = make_cfg(self.data_dir, acme_protected=[{"name": "Nope", "id": ""}])
        prop, h = make_prop([rename()])
        with self.assertRaisesRegex(Refusal, "не найден"):
            self.apply(prop, h, live=False, cfg=cfg)
        self.assertEqual(self.meta.posts, 0)

    def test_protected_id_not_found(self):
        cfg = make_cfg(self.data_dir, acme_protected=[{"name": "X", "id": "7777"}])
        prop, h = make_prop([rename()])
        with self.assertRaisesRegex(Refusal, "7777"):
            self.apply(prop, h, cfg=cfg)
        self.assertEqual(self.meta.posts, 0)

    def test_etalon_not_in_list(self):
        prop, h = make_prop([create_adset(etalon="2001")])
        with self.assertRaises(Refusal):
            self.apply(prop, h)
        self.assertNoCall()

    def test_copy_source_not_in_list(self):
        prop, h = make_prop([copy_adset(src="2001")])
        with self.assertRaises(Refusal):
            self.apply(prop, h)
        self.assertNoCall()

    def test_budget_disabled(self):
        cfg = make_cfg(self.data_dir, allow_budget=False)
        prop, h = make_prop([budget()])
        with self.assertRaises(Refusal):
            self.apply(prop, h, cfg=cfg)
        self.assertNoCall()

    def test_budget_without_cap(self):
        prop, h = make_prop([budget("2001", 300, 330, obj="adset")])
        with self.assertRaises(Refusal):
            self.apply(prop, h)
        self.assertNoCall()

    def test_budget_over_cap(self):
        prop, h = make_prop([budget("1001", 500, 1100)])
        with self.assertRaises(Refusal):
            self.apply(prop, h)
        self.assertNoCall()

    def test_budget_over_20_percent(self):
        prop, h = make_prop([budget("1001", 500, 650)])
        with self.assertRaises(Refusal):
            self.apply(prop, h)
        self.assertNoCall()

    def test_daily_limit(self):
        cfg = make_cfg(self.data_dir, daily_limit=1)
        prop, h = make_prop([rename(), create_campaign()])
        with self.assertRaises(Refusal):
            self.apply(prop, h, cfg=cfg)
        self.assertEqual(self.factory.calls, [])
        self.assertEqual(self.meta.posts, 0)
        self.assertEqual(self.journal.records(), [])

    def test_daily_create_limit(self):
        cfg = make_cfg(self.data_dir, daily_create_limit=0)
        prop, h = make_prop([create_campaign()])
        with self.assertRaises(Refusal):
            self.apply(prop, h, cfg=cfg)
        self.assertNoCall()

    def test_name_taken(self):
        prop, h = make_prop([create_campaign("Camp A")])
        with self.assertRaisesRegex(Refusal, "занято"):
            self.apply(prop, h)
        self.assertEqual(self.meta.posts, 0)

    def test_object_of_other_account(self):
        prop, h = make_prop([rename("9001", "Foreign", "X")])
        with self.assertRaises(Refusal):
            self.apply(prop, h)
        self.assertEqual(self.meta.posts, 0)

    def test_rename_from_mismatch(self):
        prop, h = make_prop([rename("1001", "Wrong", "X")])
        with self.assertRaises(Refusal):
            self.apply(prop, h)
        self.assertEqual(self.meta.posts, 0)

    def test_pause_already_paused(self):
        self.seed_owned("2001")
        self.meta.objs["2001"]["status"] = "PAUSED"
        prop, h = make_prop([pause("2001")])
        with self.assertRaisesRegex(Refusal, "уже на паузе"):
            self.apply(prop, h)
        self.assertEqual(self.meta.posts, 0)

    def test_budget_from_mismatch(self):
        prop, h = make_prop([budget("1001", 400, 450)])
        with self.assertRaises(Refusal):
            self.apply(prop, h)
        self.assertEqual(self.meta.posts, 0)

    def test_etalon_lifetime_budget(self):
        self.meta.objs["500"]["lifetime_budget"] = "100"
        prop, h = make_prop([create_adset()])
        with self.assertRaises(Refusal):
            self.apply(prop, h)
        self.assertEqual(self.meta.posts, 0)

    def test_changed_file_same_id(self):
        self.applied([rename()])
        prop2, h2 = make_prop([rename(to="Other")])
        with self.assertRaisesRegex(Refusal, "хэш"):
            self.apply(prop2, h2)

    def test_failed_blocks_rerun(self):
        self.meta.arm(definitive=True, applied=False)
        prop, h = make_prop([rename()])
        with self.assertRaises(Refusal):
            self.apply(prop, h)
        self.assertEqual([r["event"] for r in self.events("p1#1")], ["intent", "failed"])
        with self.assertRaisesRegex(Refusal, "failed"):
            self.apply(prop, h)

    def test_journal_locked(self):
        holder = os.open(os.path.join(self.data_dir, "lock"), os.O_RDWR | os.O_CREAT, 0o600)
        self.addCleanup(os.close, holder)
        fcntl.flock(holder, fcntl.LOCK_EX)
        prop, h = make_prop([rename()])
        with self.assertRaisesRegex(Refusal, "занят"):
            self.apply(prop, h)
        self.assertNoCall()


class DryRunTests(Base):
    def dry(self, actions, seed=False):
        if seed:
            self.seed_owned("2001")
        objs = copy.deepcopy(self.meta.objs)
        before = self.journal.records()
        prop, h = make_prop(actions)
        n = self.apply(prop, h, live=False)
        self.assertEqual(n, len(actions))
        self.assertEqual(self.meta.post_attempts, 0)
        self.assertEqual(self.factory.calls, [False])
        self.assertEqual(self.journal.records(), before)
        self.assertEqual(self.meta.objs, objs)
        self.assertTrue(self.lines)

    def test_rename(self):
        self.dry([rename()])

    def test_pause(self):
        self.dry([pause("2001")], seed=True)

    def test_budget(self):
        self.dry([budget()])

    def test_create_campaign(self):
        self.dry([create_campaign()])

    def test_create_adset(self):
        self.dry([create_adset()])

    def test_copy_adset(self):
        self.dry([copy_adset()])

    def test_dry_run_plans_reconcile_without_writes(self):
        self.meta.arm(definitive=False, applied=False)
        prop, h = make_prop([rename()])
        with self.assertRaises(Refusal):
            self.apply(prop, h)
        before = self.journal.records()
        attempts = self.meta.post_attempts
        n = self.apply(prop, h, live=False)
        self.assertEqual(n, 1)
        self.assertEqual(self.journal.records(), before)
        self.assertEqual(self.meta.post_attempts, attempts)


class SuccessTests(Base):
    def test_rename(self):
        prop, h = make_prop([rename()])
        self.assertEqual(self.apply(prop, h), 1)
        self.assertEqual(self.meta.objs["1001"]["name"], "Camp A2")
        evs = self.events("p1#1")
        self.assertEqual([r["event"] for r in evs], ["intent", "done"])
        done = evs[-1]
        self.assertEqual(done["before"]["name"], "Camp A")
        self.assertEqual(done["after"]["name"], "Camp A2")
        self.assertEqual(done["hash"], h)
        self.assertEqual(done["client"], "acme")
        self.assertEqual(done["accepted_by"], "teamlead")
        self.assertEqual(self.meta.posts, 1)

    def test_pause(self):
        self.seed_owned("2001")
        prop, h = make_prop([pause("2001")])
        self.assertEqual(self.apply(prop, h), 1)
        self.assertEqual(self.meta.objs["2001"]["status"], "PAUSED")

    def test_budget(self):
        prop, h = make_prop([budget()])
        self.assertEqual(self.apply(prop, h), 1)
        self.assertEqual(self.meta.objs["1001"]["daily_budget"], "600")

    def test_budget_exactly_20_percent(self):
        prop, h = make_prop([budget("1001", 500, 600)])
        self.assertEqual(self.apply(prop, h), 1)

    def test_create_campaign(self):
        prop, h = make_prop([create_campaign()])
        self.assertEqual(self.apply(prop, h), 1)
        nid = self.names("Camp X")
        self.assertEqual(len(nid), 1)
        obj = self.meta.objs[nid[0]]
        self.assertEqual(obj["status"], "PAUSED")
        done = self.events("p1#1")[-1]
        self.assertEqual(done["event"], "done")
        self.assertEqual(done["object_id"], nid[0])

    def test_create_adset(self):
        prop, h = make_prop([create_adset()])
        self.assertEqual(self.apply(prop, h), 1)
        nid = self.names("Set X")
        self.assertEqual(len(nid), 1)
        obj = self.meta.objs[nid[0]]
        self.assertEqual(obj["campaign_id"], "1004")
        self.assertEqual(obj["status"], "PAUSED")
        self.assertEqual(obj["daily_budget"], "300")
        self.assertEqual(obj["targeting"], self.meta.objs["500"]["targeting"])

    def test_copy_adset(self):
        prop, h = make_prop([copy_adset()])
        self.assertEqual(self.apply(prop, h), 1)
        nid = self.names("Copy X")
        self.assertEqual(len(nid), 1)
        obj = self.meta.objs[nid[0]]
        self.assertEqual(obj["campaign_id"], "1004")
        self.assertEqual(obj["status"], "PAUSED")
        self.assertEqual(self.meta.objs[nid[0]]["name"], "Copy X" + self.mk(h))

    def test_multi_action_returns_count(self):
        prop, h = make_prop([rename(), budget(), create_campaign()])
        self.assertEqual(self.apply(prop, h), 3)

    def test_rerun_refused_when_done(self):
        prop, h = self.applied([rename()])
        with self.assertRaisesRegex(Refusal, "уже исполнено"):
            self.apply(prop, h)
        self.assertEqual(self.meta.posts, 1)


class InterruptTests(Base):
    def interrupted(self, actions, applied, skip=0):
        prop, h = make_prop(actions)
        self.meta.arm(definitive=False, applied=applied, skip=skip)
        with self.assertRaises(Refusal):
            self.apply(prop, h)
        return prop, h

    def test_rename_lost_before(self):
        prop, h = self.interrupted([rename()], applied=False)
        self.assertEqual([r["event"] for r in self.events("p1#1")], ["intent"])
        self.assertEqual(self.meta.objs["1001"]["name"], "Camp A")
        self.assertEqual(self.apply(prop, h), 1)
        self.assertEqual(self.meta.objs["1001"]["name"], "Camp A2")
        self.assertEqual([r["event"] for r in self.events("p1#1")], ["intent", "intent", "done"])

    def test_rename_lost_after(self):
        prop, h = self.interrupted([rename()], applied=True)
        self.assertEqual(self.meta.objs["1001"]["name"], "Camp A2")
        with self.assertRaisesRegex(Refusal, "неизвестно"):
            self.apply(prop, h)
        self.assertEqual(self.meta.posts, 1)
        self.assertEqual(self.events("p1#1")[-1]["event"], "unknown")

    def test_rename_after_get_fails(self):
        prop, h = make_prop([rename()])
        self.meta.fail_get_after_post()
        with self.assertRaises(Refusal):
            self.apply(prop, h)
        self.assertEqual([r["event"] for r in self.events("p1#1")], ["intent"])
        self.assertEqual(self.meta.objs["1001"]["name"], "Camp A2")
        # имя уже целевое: наша ли правка, неизвестно — rollback и повтор невозможны
        with self.assertRaisesRegex(Refusal, "неизвестно"):
            self.apply(prop, h)
        self.assertEqual(self.events("p1#1")[-1]["event"], "unknown")
        self.assertEqual(self.meta.posts, 1)

    def fresh(self, n):
        """Новый журнал и мир для очередного subTest."""
        self.data_dir = os.path.join(self.dir, "run{}".format(n))
        self.journal = Journal(self.data_dir)
        self.journal.init()
        self.meta = world()
        self.factory = FakeFactory(self.meta)
        self.cfg = make_cfg(self.data_dir)
        self.seed_owned("2001")

    def test_pause_lost_before_and_after(self):
        for n, applied in enumerate((False, True)):
            with self.subTest(applied=applied):
                self.fresh(n)
                prop, h = self.interrupted([pause("2001")], applied=applied)
                if applied:
                    with self.assertRaisesRegex(Refusal, "неизвестно"):
                        self.apply(prop, h)
                    self.assertEqual(self.events("p1#1")[-1]["event"], "unknown")
                else:
                    self.assertEqual(self.apply(prop, h), 1)
                self.assertEqual(self.meta.objs["2001"]["status"], "PAUSED")

    def test_budget_lost_before_and_after(self):
        for n, applied in enumerate((False, True), 10):
            with self.subTest(applied=applied):
                self.fresh(n)
                prop, h = self.interrupted([budget()], applied=applied)
                if applied:
                    with self.assertRaisesRegex(Refusal, "неизвестно"):
                        self.apply(prop, h)
                    self.assertEqual(self.events("p1#1")[-1]["event"], "unknown")
                else:
                    self.assertEqual(self.apply(prop, h), 1)
                self.assertEqual(self.meta.objs["1001"]["daily_budget"], "600")

    def test_create_campaign_lost_after_then_rerun_now(self):
        prop, h = self.interrupted([create_campaign()], applied=True)
        self.assertEqual(self.apply(prop, h), 1)
        self.assertEqual(len(self.names("Camp X")), 1)
        self.assertEqual(self.meta.posts, 1)
        self.assertEqual(self.events("p1#1")[-1]["note"], "сверка")
        self.assertEqual(self.meta.objs[self.names("Camp X")[0]]["name"],
                         "Camp X" + self.mk(h))

    def test_create_campaign_lost_before_is_unknown_no_repeat(self):
        prop, h = self.interrupted([create_campaign()], applied=False)
        with self.assertRaisesRegex(Refusal, "неизвестно"):
            self.apply(prop, h, now=NOW + timedelta(minutes=11))
        self.assertEqual(self.events("p1#1")[-1]["event"], "unknown")
        self.assertEqual(self.names("Camp X"), [])
        posts = self.meta.posts
        with self.assertRaisesRegex(Refusal, "неизвестно"):
            self.apply(prop, h, now=NOW + timedelta(minutes=11))
        self.assertEqual(self.meta.posts, posts)

    def test_create_adset_lost_after(self):
        prop, h = self.interrupted([create_adset()], applied=True)
        self.assertEqual(self.apply(prop, h), 1)
        self.assertEqual(len(self.names("Set X")), 1)
        self.assertEqual(self.meta.posts, 1)

    def test_copy_lost_before_is_unknown_no_repeat(self):
        prop, h = self.interrupted([copy_adset()], applied=False)
        with self.assertRaisesRegex(Refusal, "неизвестно"):
            self.apply(prop, h, now=NOW + timedelta(minutes=11))
        self.assertEqual(self.events("p1#1")[-1]["event"], "unknown")
        self.assertEqual(self.names("Copy X"), [])
        self.assertEqual(self.meta.posts, 1)

    def test_copy_lost_after_first_post_renames_on_rerun(self):
        prop, h = self.interrupted([copy_adset()], applied=True)
        self.assertEqual(self.apply(prop, h), 1)
        self.assertEqual(len(self.names("Copy X")), 1)
        self.assertEqual(self.meta.posts, 2)

    def test_copy_rename_step_lost_then_rerun(self):
        prop, h = self.interrupted([copy_adset()], applied=False, skip=1)
        self.assertEqual(self.apply(prop, h), 1)
        self.assertEqual(len(self.names("Copy X")), 1)
        nid = self.names("Copy X")[0]
        self.assertEqual(self.meta.objs[nid]["name"], "Copy X" + self.mk(h))

    def test_definitive_before_refuses_rerun(self):
        self.meta.arm(definitive=True, applied=False)
        prop, h = make_prop([rename()])
        with self.assertRaises(Refusal):
            self.apply(prop, h)
        self.assertEqual(self.meta.objs["1001"]["name"], "Camp A")
        with self.assertRaisesRegex(Refusal, "failed"):
            self.apply(prop, h)


class RollbackTests(Base):
    def test_rename(self):
        self.applied([rename()])
        self.assertIsNone(self.rollback("p1#1"))
        self.assertEqual(self.meta.objs["1001"]["name"], "Camp A")
        self.assertEqual([r["event"] for r in self.events("p1#1")],
                         ["intent", "done", "rollback_intent", "rollback_done"])

    def test_budget(self):
        self.applied([budget()])
        self.rollback("p1#1")
        self.assertEqual(self.meta.objs["1001"]["daily_budget"], "500")

    def test_create_campaign_is_renamed_and_paused(self):
        _, self.h = self.applied([create_campaign()])
        nid = self.names("Camp X")[0]
        self.rollback("p1#1")
        obj = self.meta.objs[nid]
        self.assertEqual(obj["name"], "Camp X" + self.mk(self.h) + " [отменено]")
        self.assertEqual(obj["status"], "PAUSED")

    def test_create_adset(self):
        _, self.h = self.applied([create_adset()])
        nid = self.names("Set X")[0]
        self.rollback("p1#1")
        self.assertEqual(self.meta.objs[nid]["name"], "Set X" + self.mk(self.h) + " [отменено]")
        self.assertEqual(self.meta.objs[nid]["status"], "PAUSED")

    def test_copy_adset(self):
        _, self.h = self.applied([copy_adset()])
        nid = self.names("Copy X")[0]
        self.rollback("p1#1")
        self.assertEqual(self.meta.objs[nid]["name"], "Copy X" + self.mk(self.h) + " [отменено]")
        self.assertEqual(self.meta.objs[nid]["status"], "PAUSED")

    def test_after_foreign_change_refused(self):
        self.applied([rename()])
        self.meta.objs["1001"]["name"] = "Hand edit"
        posts = self.meta.posts
        with self.assertRaisesRegex(Refusal, "изменён"):
            self.rollback("p1#1")
        self.assertEqual(self.meta.posts, posts)

    def test_pause_refused(self):
        self.seed_owned("2001")
        self.applied([pause("2001")])
        with self.assertRaisesRegex(Refusal, "запрещено"):
            self.rollback("p1#1")
        self.assertEqual(self.meta.objs["2001"]["status"], "PAUSED")

    def test_double_rollback_refused(self):
        self.applied([rename()])
        self.rollback("p1#1")
        with self.assertRaisesRegex(Refusal, "уже выполнен"):
            self.rollback("p1#1")

    def test_no_done_refused(self):
        with self.assertRaisesRegex(Refusal, "нет выполненного"):
            self.rollback("p9#1")

    def test_budget_needs_allow_budget(self):
        self.applied([budget()])
        cfg = make_cfg(self.data_dir, allow_budget=False)
        with self.assertRaises(Refusal):
            self.rollback("p1#1", cfg=cfg)
        self.assertEqual(self.meta.objs["1001"]["daily_budget"], "600")

    def test_pending_rollback_repeats(self):
        self.applied([rename()])
        self.meta.arm(definitive=False, applied=False)
        with self.assertRaises(Refusal):
            self.rollback("p1#1")
        self.assertEqual([r["event"] for r in self.events("p1#1")][-1], "rollback_intent")
        self.rollback("p1#1")
        self.assertEqual(self.meta.objs["1001"]["name"], "Camp A")
        self.assertEqual([r["event"] for r in self.events("p1#1")][-1], "rollback_done")

    def test_definitive_failure_blocks_second_rollback(self):
        self.applied([rename()])
        self.meta.arm(definitive=True, applied=False)
        with self.assertRaises(Refusal):
            self.rollback("p1#1")
        self.assertEqual(self.events("p1#1")[-1]["event"], "rollback_failed")
        with self.assertRaisesRegex(Refusal, "ошибкой"):
            self.rollback("p1#1")

    def test_rollback_ignores_daily_limit(self):
        # откат не застревает из-за дневного лимита: лимит исчерпан, откат rename проходит
        cfg = make_cfg(self.data_dir, daily_limit=1)
        prop, h = make_prop([rename()])
        self.apply(prop, h, cfg=cfg)
        self.rollback("p1#1", cfg=cfg)
        self.assertEqual(self.meta.objs["1001"]["name"], "Camp A")

    def test_dry_run_writes_nothing(self):
        self.applied([rename()])
        before = self.journal.records()
        attempts = self.meta.post_attempts
        self.rollback("p1#1", live=False)
        self.assertEqual(self.meta.objs["1001"]["name"], "Camp A2")
        self.assertEqual(self.meta.post_attempts, attempts)
        self.assertEqual(self.journal.records(), before)

    def test_live_needs_cfg_live(self):
        self.applied([rename()])
        cfg = make_cfg(self.data_dir, live=False)
        with self.assertRaises(Refusal):
            self.rollback("p1#1", cfg=cfg)
        self.assertEqual(self.meta.objs["1001"]["name"], "Camp A2")


class TokenTests(Base):
    def test_token_not_in_journal_with_real_graph(self):
        token = "SECRET-TOKEN-XYZ-123"
        opener = FakeOpener(self.meta)
        graph = Graph(token, opener=opener, sleep=lambda s: None, allow_post=True)
        prop, h = make_prop([rename()])
        apply_proposal(prop, h, self.cfg, self.journal, lambda allow_post: graph, True,
                       NOW, out=self.out, approve=approve_ok)
        with open(self.journal.path, encoding="utf-8") as f:
            text = f.read()
        self.assertNotIn(token, text)
        self.assertIn("POST", [m for m, _ in opener.requests])
        self.assertEqual(self.meta.objs["1001"]["name"], "Camp A2")


class TypeTests(Base):
    def test_rename_campaign_on_group_id_refused(self):
        prop, h = make_prop([rename(oid="2001", obj="campaign", frm="Group A", to="G2")])
        with self.assertRaises(Refusal):
            self.apply(prop, h)
        self.assertEqual(self.meta.posts, 0)
        self.assertEqual(self.meta.objs["2001"]["name"], "Group A")

    def test_rename_group_on_campaign_id_refused(self):
        prop, h = make_prop([rename(oid="1001", obj="adset", frm="Camp A", to="C2")])
        with self.assertRaises(Refusal):
            self.apply(prop, h)
        self.assertEqual(self.meta.posts, 0)
        self.assertEqual(self.journal.records(), [])

    def test_snap_without_type_mark_refused(self):
        class Stub:
            def __init__(self, obj):
                self.obj = obj

            def get(self, path, params=None):
                return dict(self.obj)

        base = {"id": "7", "account_id": "1", "name": "x", "status": "ACTIVE"}
        cases = (("campaign", {}), ("adset", {"campaign_id": "1"}), ("ad", {"campaign_id": "1"}))
        for kind, extra in cases:
            with self.subTest(kind=kind):
                with self.assertRaisesRegex(Refusal, "не того типа"):
                    _snap(Stub(dict(base, **extra)), ACC, "7", kind)
        from metaexec.executor import _snap as snap_fn
        ok = dict(base, objective="OUTCOME_TRAFFIC")
        self.assertEqual(snap_fn(Stub(ok), ACC, "7", "campaign")["id"], "7")

    def test_rename_ad_ok(self):
        prop, h = make_prop([rename(oid="3001", obj="ad", frm="Ad A", to="Ad A2")])
        self.assertEqual(self.apply(prop, h), 1)
        self.assertEqual(self.meta.objs["3001"]["name"], "Ad A2")
        self.assertEqual(self.events("p1#1")[-1]["object"], "ad")


class RepeatTests(Base):
    def test_lost_create_never_repeats(self):
        prop, h = make_prop([create_campaign()])
        self.meta.arm(definitive=False, applied=False)
        with self.assertRaises(Refusal):
            self.apply(prop, h)
        with self.assertRaisesRegex(Refusal, "неизвестно"):
            self.apply(prop, h, now=NOW + timedelta(minutes=11))
        self.assertEqual([r["event"] for r in self.events("p1#1")], ["intent", "unknown"])
        posts = self.meta.posts
        with self.assertRaisesRegex(Refusal, "неизвестно"):
            self.apply(prop, h, now=NOW + timedelta(minutes=12))
        self.assertEqual(self.meta.posts, posts)
        self.assertEqual(self.names("Camp X"), [])


class BudgetWindowTests(Base):
    def budget_done(self, pid="p1", frm=500, to=600):
        prop, h = make_prop([budget(frm=frm, to=to)], pid=pid)
        self.assertEqual(self.apply(prop, h), 1)
        return prop, h

    def test_second_budget_within_72h_refused(self):
        self.budget_done()
        posts = self.meta.posts
        prop, h = make_prop([budget(frm=600, to=650)], pid="p2",
                            accepted_at="2026-12-25T10:30:00+00:00")
        with self.assertRaisesRegex(Refusal, "72 часов"):
            self.apply(prop, h, now=datetime(2026, 12, 25, 11, 0, tzinfo=timezone.utc))
        self.assertEqual(self.meta.posts, posts)
        self.assertEqual(self.events("p2#1"), [])

    def test_second_budget_after_72h_ok(self):
        self.budget_done()
        prop, h = make_prop([budget(frm=600, to=650)], pid="p2",
                            accepted_at="2026-12-25T12:30:00+00:00")
        self.assertEqual(self.apply(prop, h, now=datetime(2026, 12, 25, 13, 0, tzinfo=timezone.utc)), 1)
        self.assertEqual(self.meta.objs["1001"]["daily_budget"], "650")

    def test_same_action_repeat_not_blocked(self):
        prop, h = make_prop([budget()])
        self.meta.arm(definitive=False, applied=False)
        with self.assertRaises(Refusal):
            self.apply(prop, h)
        self.assertEqual(self.apply(prop, h, now=NOW + timedelta(minutes=11)), 1)
        self.assertEqual(self.meta.objs["1001"]["daily_budget"], "600")

    def test_rollback_not_limited(self):
        self.budget_done()
        self.assertIsNone(self.rollback("p1#1", now=NOW + timedelta(hours=1)))
        self.assertEqual(self.meta.objs["1001"]["daily_budget"], "500")


class CreatedNotPausedTests(Base):
    def test_created_active_is_paused_and_failed(self):
        self.meta.force_status = "ACTIVE"
        prop, h = make_prop([create_campaign()])
        with self.assertRaisesRegex(Refusal, "не на паузе"):
            self.apply(prop, h)
        nid = self.names("Camp X")[0]
        self.assertIn(("POST", nid, {"status": "PAUSED"}), self.meta.calls)
        self.assertEqual(self.meta.objs[nid]["status"], "PAUSED")
        # пункт 1: первый прогон тоже пишет failed (объект переведён в PAUSED)
        self.assertEqual([r["event"] for r in self.events("p1#1")],
                         ["intent", "created", "failed"])


if __name__ == "__main__":
    unittest.main()
