"""Замечания независимой проверки: П3 защищённые родители, П4 срок, П6 откат переименования,
П8 пути, Д-A/Д-B откаты и создание. Правки targeting здесь не записываются (см. test_manual)."""

import contextlib
import copy
import hashlib
import io
import os
import re
import sys
from unittest import mock
from datetime import timedelta

from metaexec import cli
from metaexec import fixes as X
from metaexec.errors import Refusal
from metaexec.executor import AGE_EXPANSION_MSG, _protected_set
from metaexec.graph import GraphError
from metaexec.journal import CREATE_TYPES
from tests import test_cli as TC
from tests.fakepaperclip import FakePaperclip
from tests.test_approval import OwnerTTY, TTYStdin, TTYStdout
from tests.test_config import ConfigTestBase, base_cfg
from tests.test_executor import (ACC, NOW, budget, copy_adset, create_adset, create_campaign,
                                make_prop, pause, rename)
from tests.test_fixes import ADSET, BASE, CASES, EXP, FixBase, act


class ReviewBase(FixBase):
    def ok_t(self, typ):
        c = CASES[typ]
        self.fresh_case(c)
        prop, h = self.case_prop([c["action"]])
        return c, prop, h


class ReviewP3Tests(ReviewBase):
    def protect(self, *items):
        self.cfg["clients"]["acme"]["protected"] = [{"name": n, "id": i} for n, i in items]

    def test_p3_protected_ad_blocks_parents(self):
        self.protect(("Ad A", "3001"))
        prop, h = make_prop([rename("2001", "Group A", "Group B", obj="adset")])
        with self.assertRaisesRegex(Refusal, "содержит защищённый объект, действие запрещено"):
            self.apply(prop, h)
        prop, h = make_prop([rename("1001", "Camp A", "Camp B")])
        with self.assertRaisesRegex(Refusal, "содержит защищённый объект, действие запрещено"):
            self.apply(prop, h)
        self.assertEqual(self.meta.posts, 0)

    def test_p3_neighbours_not_protected(self):
        self.protect(("Ad A", "3001"))
        prop, h = make_prop([rename("2001", "Group A", "Group B", obj="adset")])
        with self.assertRaisesRegex(Refusal, "содержит защищённый объект"):
            self.apply(prop, h)  # родитель защищённого объявления
        prop, h = make_prop([rename("1004", "Camp ABO", "Camp ABO2")], pid="p2")
        self.assertEqual(self.apply(prop, h), 1)  # соседняя кампания без защищённых потомков
        prop, h = make_prop([rename("2002", "Demo grp", "Demo grp2", obj="adset")], pid="p3")
        self.assertEqual(self.apply(prop, h), 1)  # соседняя группа в другой кампании

    def test_p3_protected_group_blocks_campaign(self):
        self.protect(("Group A", "2001"))
        prop, h = make_prop([rename("1001", "Camp A", "Camp B")])
        with self.assertRaisesRegex(Refusal, "содержит защищённый объект, действие запрещено"):
            self.apply(prop, h)
        self.assertEqual(self.meta.posts, 0)

    def test_p3_rollback_refused_when_child_protected_later(self):
        prop, h = make_prop([rename("2001", "Group A", "Group B", obj="adset")])
        self.apply(prop, h)
        self.protect(("Ad A", "3001"))
        posts = self.meta.posts
        with self.assertRaisesRegex(Refusal, "содержит защищённый объект, действие запрещено"):
            self.rollback("p1#1")
        self.assertEqual(self.meta.posts, posts)

    def test_p3_parents_set_filled_without_protecting_them(self):
        self.protect(("Ad A", "3001"))
        parents = set()
        prot = _protected_set(self.factory(False), ACC, self.cfg["clients"]["acme"],
                              out=self.out, live=False, parents=parents)
        self.assertEqual(prot, {"3001"})
        self.assertEqual(parents, {"2001", "1001"})

    def test_p3_unreadable_children_refused(self):
        self.protect(("Ad A", "3001"))
        del self.meta.objs["3001"]["adset_id"]
        with self.assertRaisesRegex(Refusal, "не удалось прочитать"):
            _protected_set(self.factory(False), ACC, self.cfg["clients"]["acme"],
                           out=self.out, live=False, parents=set())
        self.meta.objs["3001"]["adset_id"] = "2001"
        orig = self.meta.get_all

        def broken(path, params=None):
            if path.endswith("/ads"):
                raise GraphError(100, "сбой чтения")
            return orig(path, params)
        self.meta.get_all = broken
        with self.assertRaisesRegex(Refusal, "ошибка чтения"):
            _protected_set(self.factory(False), ACC, self.cfg["clients"]["acme"],
                           out=self.out, live=False, parents=set())


class ReviewP4Tests(ReviewBase):
    def one_off(self):
        self.cfg["clients"]["acme"].update(type="one_off", access_until="2026-12-22T13:00:00+00:00",
                                          token_file="tok.txt")

    def test_p4_expiry_between_two_posts(self):
        self.one_off()
        t = [NOW]
        orig = self.meta.post

        def post(path, params=None):
            r = orig(path, params)
            t[0] = NOW + timedelta(hours=2)
            return r
        self.meta.post = post
        prop, h = make_prop([rename("1001", "Camp A", "Camp A2"),
                             rename("1004", "Camp ABO", "Camp ABO2")])
        with self.assertRaisesRegex(Refusal, "доступ по разовому заказу закончился"):
            self.apply(prop, h, clock=lambda: t[0])
        self.assertEqual(self.meta.posts, 1)

    def test_p4_expiry_between_read_and_post(self):
        self.one_off()
        t = [NOW]
        orig = self.meta.get

        def get(path, params=None):
            r = orig(path, params)
            t[0] = NOW + timedelta(hours=2)
            return r
        self.meta.get = get
        prop, h = make_prop([rename("1001", "Camp A", "Camp A2")])
        with self.assertRaisesRegex(Refusal, "запись запрещена"):
            self.apply(prop, h, clock=lambda: t[0])
        self.assertEqual(self.meta.posts, 0)


class ReviewP8Tests(ConfigTestBase):
    def two_one_off(self, tf1, tf2):
        cfg = base_cfg()
        for key, acc, tf in (("o1", "act_3", tf1), ("o2", "act_4", tf2)):
            c = copy.deepcopy(cfg["clients"]["acme"])
            c.update(account=acc, type="one_off", access_until="2026-12-23T00:00:00+00:00",
                     token_file=tf)
            cfg["clients"][key] = c
        return cfg

    def test_p8_symlink_to_same_token_refused(self):
        from metaexec.config import load_config
        self.write("tok", name="tok1.txt")
        self.write("tok", name="tok2.txt")
        cfg = load_config(self.write(self.two_one_off("tok1.txt", "tok2.txt")))  # разные файлы
        self.assertEqual(cfg["clients"]["o1"]["type"], "one_off")
        real = os.path.join(self.dir, "tok1.txt")
        os.remove(os.path.join(self.dir, "tok2.txt"))
        os.symlink(real, os.path.join(self.dir, "tok2.txt"))  # симлинк на тот же файл
        with self.assertRaisesRegex(Refusal, "совпадает"):
            load_config(self.write(self.two_one_off("tok1.txt", "tok2.txt")))


def owner_ok(prop, sha, now):
    """Приёмка владельцем в тестах отката (А, С): как --owner-ok с верно введённым хэшем."""
    return "owner:test"


ALL_ROLLBACK_CASES = ([rename()], [budget()], [create_campaign()], [create_adset()],
                      [copy_adset()])


class ReviewDATests(ReviewBase):
    """А: приёмка и хэш плана у отката любого действия; паузу не откатывать никогда."""

    def test_d_a_every_type_dry_run_prints_hash(self):
        for actions in ALL_ROLLBACK_CASES:
            with self.subTest(typ=actions[0]["type"]):
                self.setUp()
                self.applied(actions)
                self.lines.clear()
                self.assertIsNone(self.rollback("p1#1", live=False))
                self.assertTrue(any(x.startswith("план отката sha256: ") for x in self.lines),
                                self.lines)
                self.assertTrue(any(x.startswith("откат p1#1 отправит: ") for x in self.lines),
                                self.lines)

    def test_d_a_every_type_live_needs_hash_and_owner(self):
        for actions in ALL_ROLLBACK_CASES:
            with self.subTest(typ=actions[0]["type"]):
                self.setUp()
                self.applied(actions)
                posts = self.meta.posts
                with self.assertRaisesRegex(Refusal, "plan-hash"):
                    self.rollback("p1#1", plan_hash=None, approve=owner_ok)
                with self.assertRaisesRegex(Refusal, "plan-hash"):
                    self.rollback("p1#1", plan_hash="0" * 64, approve=owner_ok)
                digest = self.rb_plan_hash("p1#1", NOW, self.cfg)
                with self.assertRaisesRegex(Refusal, "owner-ok"):
                    self.rollback("p1#1", plan_hash=digest, approve=None)
                self.assertEqual(self.meta.posts, posts)
                self.assertIsNone(self.rollback("p1#1", plan_hash=digest, approve=owner_ok))
                self.assertEqual(self.events("p1#1")[-1]["event"], "rollback_done")

    def test_d_a_no_rollback_sends_active(self):
        for actions in ALL_ROLLBACK_CASES:
            with self.subTest(typ=actions[0]["type"]):
                self.setUp()
                self.applied(actions)
                calls = len(self.meta.calls)
                self.rollback("p1#1")
                sent = [x for x in self.meta.calls[calls:] if x[0] == "POST"]
                self.assertTrue(sent)
                for x in sent:
                    self.assertNotEqual(x[2].get("status"), "ACTIVE", x)

    def test_d_a_pause_rollback_refused_even_with_hash_and_owner(self):
        self.seed_owned("2001")
        self.applied([pause("2001")])
        posts = self.meta.posts
        with self.assertRaisesRegex(Refusal, "запрещено"):
            self.rollback("p1#1", plan_hash="0" * 64, approve=owner_ok)
        self.assertEqual(self.meta.posts, posts)
        self.assertEqual(self.meta.objs["2001"]["status"], "PAUSED")

    def test_d_a_pending_rollback_needs_hash_and_counts_limit(self):
        self.applied([rename()])
        self.meta.arm(definitive=False, applied=False)
        with self.assertRaises(Refusal):
            self.rollback("p1#1")
        self.assertEqual(self.events("p1#1")[-1]["event"], "rollback_intent")
        self.assertIn(("p1#1", "rollback"), self.journal.today_keys(ACC, NOW))
        posts = self.meta.posts
        with self.assertRaisesRegex(Refusal, "plan-hash"):
            self.rollback("p1#1", plan_hash=None, approve=owner_ok)
        self.assertEqual(self.meta.posts, posts)
        self.assertIsNone(self.rollback("p1#1"))
        self.assertEqual(self.meta.objs["1001"]["name"], "Camp A")


class ReviewDBTests(ReviewBase):
    """B: создание и копия рядом с защищённым потомком разрешены; изменение родителя — нет."""

    def add_child_1004(self):
        self.meta.add("adset", "2010", "Grp Z", campaign_id="1004")
        self.meta.add("ad", "3010", "Ad Z", campaign_id="1004", adset_id="2010")
        self.cfg["clients"]["acme"]["protected"] = [{"name": "Ad Z", "id": "3010"}]

    def test_d_b_create_adset_into_campaign_with_protected_ad_ok(self):
        self.add_child_1004()
        prop, h = make_prop([create_adset(cid="1004")])
        self.assertEqual(self.apply(prop, h), 1)
        self.assertEqual(len(self.names("Set X")), 1)

    def test_d_b_copy_adset_into_campaign_with_protected_ad_ok(self):
        self.add_child_1004()
        prop, h = make_prop([copy_adset(cid="1004")])
        self.assertEqual(self.apply(prop, h), 1)
        self.assertEqual(len(self.names("Copy X")), 1)

    def test_d_b_protected_child_of_etalon_does_not_block_create(self):
        self.cfg["clients"]["acme"]["protected"] = [{"name": "Ad A", "id": "3001"}]
        prop, h = make_prop([create_adset(cid="1004", etalon="500")])
        self.assertEqual(self.apply(prop, h), 1)

    def test_d_b_cbo_campaign_warning_before_refusal(self):
        self.cfg["clients"]["acme"]["protected"] = [{"name": "Ad A", "id": "3001"}]
        for make in (create_adset, copy_adset):
            with self.subTest(typ=make.__name__):
                self.setUp()
                self.cfg["clients"]["acme"]["protected"] = [{"name": "Ad A", "id": "3001"}]
                prop, h = make_prop([make(cid="1001")])
                with self.assertRaises(Refusal):
                    self.apply(prop, h, live=False)
                warn = [i for i, x in enumerate(self.lines) if x.startswith(
                    "ВНИМАНИЕ: у кампании общий бюджет: новая группа после включения человеком")]
                self.assertEqual(len(warn), 1, self.lines)
                self.assertEqual(self.meta.posts, 0)


class ReviewP6Tests(ReviewBase):
    """П6 (откат переименования): план отката, приёмка владельца, лимит, что уходит в Graph."""

    def apply_rename(self):
        prop, h = self.case_prop([rename()])
        self.apply(prop, h)

    def test_p6_dry_run_prints_hash_and_name(self):
        self.apply_rename()
        posts = self.meta.posts
        self.lines.clear()
        self.assertIsNone(self.rollback("p1#1", live=False))
        self.assertTrue(any(line.startswith("план отката sha256: ") for line in self.lines))
        self.assertTrue(any(line.startswith("откат p1#1 отправит: ") for line in self.lines))
        self.assertEqual(self.meta.posts, posts)

    def test_p6_live_needs_plan_hash_and_owner(self):
        self.apply_rename()
        digest = self.rb_plan_hash("p1#1", NOW, self.cfg)
        posts = self.meta.posts
        with self.assertRaisesRegex(Refusal, "plan-hash"):
            self.rollback("p1#1", plan_hash=None, approve=owner_ok)
        with self.assertRaisesRegex(Refusal, "plan-hash"):
            self.rollback("p1#1", plan_hash="0" * 64, approve=owner_ok)
        with self.assertRaisesRegex(Refusal, "owner-ok"):
            self.rollback("p1#1", plan_hash=digest, approve=None)
        self.assertEqual(self.meta.posts, posts)
        self.assertIsNone(self.rollback("p1#1", plan_hash=digest, approve=owner_ok))
        self.assertEqual(self.meta.objs["1001"]["name"], "Camp A")

    def test_p6_rollback_sends_only_name_from_journal(self):
        self.apply_rename()
        self.rollback("p1#1")
        post = [x for x in self.meta.calls if x[0] == "POST"][-1]
        self.assertEqual(post[1], "1001")
        self.assertEqual(post[2], {"name": "Camp A"})

    def test_p6_rollback_ignores_daily_limit(self):
        self.cfg["daily_limit"] = 1
        self.apply_rename()
        self.assertIsNone(self.rollback("p1#1"))
        self.assertEqual(self.meta.objs["1001"]["name"], "Camp A")
        self.assertEqual(self.journal.count_today(ACC, NOW), 2)
        self.assertEqual(self.journal.count_today(ACC, NOW, CREATE_TYPES), 0)


class ReviewDBParentTests(ReviewBase):
    def test_d_b_object_changes_on_parent_still_refused(self):
        prop, h = self.case_prop([rename(ADSET, "Group A", "Group A2", obj="adset")])
        self.cfg["clients"]["acme"]["protected"] = [{"name": "Ad A", "id": "3001"}]
        with self.assertRaisesRegex(Refusal, "содержит защищённый объект"):
            self.apply(prop, h)
        self.assertEqual(self.meta.posts, 0)
