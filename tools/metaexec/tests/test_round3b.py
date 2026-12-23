"""ТЗ round3b: открытая тревога не стопорит запуск (код 2), тревога замены открывает replace_alert_open
и alert-close убирает файл, окно не занимает max_per_run и идёт по времени подачи, неизвестный исход
POST активации — РАЗБОР без отката, паузим только свою копию, день перевода часов, WITH_ISSUES.
Пункты 4, 6, 7, 8, WITH_ISSUES падают и на 50a348c, и на 92ee223."""
import os
from datetime import datetime, timedelta, timezone
from unittest import mock

from metaexec import autoqueue as AQ
from metaexec import executor as E
from metaexec import replace as R
from metaexec.errors import Refusal
from metaexec.graph import GraphError
from metaexec.journal import Journal
from tests.fakemeta import FakeFactory, FakeGraph, FakeMeta
from tests.fakepaperclip import FakePaperclip, good_comments, good_issue
from tests.test_autoqueue import AutoBase
from tests.test_executor import NOW, make_prop
from tests.test_replace import ReplaceBase, rep_action


def _accept_ok(self, prop, ph):
    return "teamlead"


def _open_alert_record(journal, results, pid="old"):
    base = {"action_id": pid + "#1", "proposal": pid, "hash": "x", "client": "acme",
            "account": "act_1", "author": "a", "accepted_by": "teamlead", "type": R.TYPE}
    req = {"kind": "sverka", "groups": ["2100"], "results_dir": results}
    journal.append(E._record(base, NOW, AQ.ALERT_OPEN, "adset", "2100", None, req, None, None,
                             "тест открытой тревоги"))


# ---------- A: открытая тревога не останавливает запуск ----------

class OpenAlertTests(AutoBase):
    def test_open_alert_postpones_new_request_of_same_cabinet(self):
        """Открытая тревога кабинета: новая заявка того же кабинета ОТЛОЖЕНА, POST нет, в seen её нет."""
        _open_alert_record(self.journal, self.res)
        obj, h = self.req_obj("r1")
        self.put("r1.json", obj)
        pc = FakePaperclip(issue=good_issue(description="metaexec: acme r1"),
                           comments=good_comments(h))
        n = len(self.posts())
        rc = self.run_aq(pc=pc)
        self.assertEqual(rc, 2, self.lines)
        self.assertIn("r1: ОТЛОЖЕНО", self.lines)
        self.assertIn("ВЛАДЕЛЬЦУ: old", self.lines)
        self.assertEqual(len(self.posts()), n)
        self.assertEqual(self.events("r1#1"), [])
        self.assertNotIn("r1", [k[0] for k in self.seen()])

    def test_config_refusal_with_open_alert_is_code_2(self):
        _open_alert_record(self.journal, self.res)
        c = self.cfg()
        c["allow_replace"] = False
        rc = self.run_aq(cfg=c)
        self.assertEqual(rc, 2, self.lines)
        self.assertIn("ВЛАДЕЛЬЦУ: old", self.lines)


# ---------- B: тревога замены открывает replace_alert_open, alert-close убирает файл ----------

class ReplaceAlarmAlertTests(AutoBase):
    def test_replace_alarm_opens_alert_and_close_removes_file(self):
        self.meta.rules.append((lambda p, pr: pr.get("status") == "ACTIVE"
                                and self.meta.kind.get(p) == "adset" and p != "2100",
                                "def_before"))
        self.meta.rules.append((lambda p, pr: p == "2100" and pr.get("status") == "ACTIVE",
                                "silent"))
        obj, h = self.req_obj("r1")
        self.put("r1.json", obj)
        pc = FakePaperclip(issue=good_issue(description="metaexec: acme r1"),
                           comments=good_comments(h))
        rc = self.run_aq(pc=pc)
        self.assertEqual(rc, 2, self.lines)
        self.assertIn("replace_alarm", self.events())
        self.assertIn("replace_alert_open", self.events())
        path = os.path.join(self.res, "OWNER-ALERT-r1.md")
        self.assertTrue(os.path.exists(path))
        with self.assertRaises(Refusal):  # без confirm_off (Meta не прочитана) не закрывается
            AQ.close_alert(self.journal, NOW, "r1#1", "проверено руками")
        self.assertTrue(os.path.exists(path))
        AQ.close_alert(self.journal, NOW, "r1#1", "проверено руками", confirm_off=True)
        self.assertFalse(os.path.exists(path))


# ---------- 4: окно не занимает max_per_run, порядок по времени подачи ----------

class _TwoCabinets:
    """Граф двух кабинетов: путь уходит в FakeGraph того кабинета, которому принадлежит объект или сам кабинет."""

    def __init__(self, metas, allow_post):
        self.graphs = [FakeGraph(m, allow_post) for m in metas]

    def _pick(self, path):
        key = str(path).partition("/")[0]
        for g in self.graphs:
            if key == g.meta.account or key in g.meta.objs:
                return g
        return self.graphs[0]

    def get(self, path, params=None):
        return self._pick(path).get(path, params)

    def get_all(self, path, params=None):
        return self._pick(path).get_all(path, params)

    def post(self, path, params=None):
        return self._pick(path).post(path, params)


class WindowQueueTests(AutoBase):
    def _second_cabinet(self):
        """Кабинет act_2 с часовым поясом 00:00 местного в 12:00 UTC (act_1 — 07:00 местного, см. тест)."""
        m2 = FakeMeta("act_2")
        m2.tz = "Etc/GMT-12"
        m2.meta_view = True
        m2.add("campaign", "1006", "Camp R2")
        m2.add("adset", "2200", "Replace grp 2", campaign_id="1006", daily_budget=300)
        m2.add("ad", "3200", "Ad R3", campaign_id="1006", adset_id="2200")
        m2.objs["3200"]["creative"] = {"id": "c3", "effective_object_story_id": "s3"}
        m2.add("ad", "3201", "Ad R4", campaign_id="1006", adset_id="2200", status="PAUSED")
        m2.objs["3201"]["creative"] = {"id": "c4", "effective_object_story_id": "s4"}
        return m2

    def _run_two(self, cfg, m2):
        """Запуск авто-очереди с двумя кабинетами; сам _window_problem не подменяем."""
        self.lines = []
        self.meta.tz = "Etc/GMT+5"  # act_1: 07:00 местного — вне окна
        return AQ.run_once(cfg, self.token, self.key, paperclip_opener=FakePaperclip(),
                           opener=self.opener, now=NOW, out=self.lines.append,
                           clock=self.ft.clock_for(NOW), sleep=self.ft.sleep,
                           graph_factory=lambda allow_post: _TwoCabinets([self.meta, m2], allow_post))

    def test_out_of_window_earlier_request_waits_and_later_one_runs(self):
        """Раньше поданная заявка (кабинет act_1) вне окна, позже поданная (кабинет act_2) в окне:
        max_per_run=1, выполняется вторая, первая остаётся ждать. Имена обратны времени подачи."""
        c = self.cfg()
        c["auto_clients"] = ["acme", "other"]
        m2 = self._second_cabinet()
        o1, _ = self.req_obj("b1")
        p2, _ = make_prop([rep_action(oid="2200")], pid="a2", client="other", account="act_2")
        self.put("b1.json", o1, mtime=(NOW - timedelta(hours=2)).timestamp())
        self.put("a2.json", {"id": "a2", "kind": "replace", "proposal": p2},
                 mtime=(NOW - timedelta(hours=1)).timestamp())
        with mock.patch.object(AQ._Ctx, "accept", _accept_ok):
            rc = self._run_two(c, m2)
        self.assertEqual(rc, 0, self.lines)
        self.assertIn("b1: ОТЛОЖЕНО", self.lines)
        self.assertIn("a2: ГОТОВО", self.lines)
        self.assertEqual(self.events("b1#1"), [])
        self.assertEqual(self.events("a2#1")[-1], "replace_done")


# ---------- 6: неизвестный исход POST активации — не откат ----------

class ActivationUnknownTests(ReplaceBase):
    def _activation_error(self, code, http, definitive=True, rollback=False):
        orig = self.meta.post

        def post(path, params=None):
            if ((params or {}).get("status") == "ACTIVE" and path != "2100"
                    and self.meta.kind.get(path) == "adset"):
                e = GraphError(code, "ошибка Graph (тест)", definitive=definitive)
                e.http = http
                raise e
            return orig(path, params)

        self.meta.post = post
        rc = self.run_r()
        if rollback:  # явный отказ и чистое состояние: старая возвращена
            self.assertEqual(rc, 1, self.lines)
            self.assertEqual(self.events()[-1], "replace_rolled_back")
            self.assertEqual(self.status("2100"), "ACTIVE")
            return
        self.assertEqual(rc, 1, self.lines)
        self.assertEqual(self.events()[-1], "replace_review")
        self.assertNotIn("replace_rolled_back", self.events())
        self.assertEqual(self.status("2100"), "PAUSED")

    def test_http_429_is_unknown_not_reject(self):
        self._activation_error(None, 429)

    def test_http_500_is_unknown_not_reject(self):
        self._activation_error(None, 500)

    def test_meta_rate_code_17_is_unknown_not_reject(self):
        self._activation_error(17, None)

    def test_meta_code_613_is_unknown_not_reject(self):
        self._activation_error(613, None)

    def test_explicit_reject_still_rolls_back(self):
        self._activation_error(100, 400, rollback=True)


# ---------- 7: паузим только свою копию ----------

class OwnCopyTests(ReplaceBase):
    def _ctx(self):
        ctx = R._Ctx(self.prop, self.h, "r1#1", self.cfg, self.journal,
                     FakeFactory(self.meta)(True), None, True, NOW, self.lines.append,
                     self.ft.clock_for(NOW), "teamlead", sleep=self.ft.sleep, window=False)
        ctx.marker = E.marker("r1#1", self.h)
        ctx.camp = "1005"
        ctx.before = {"campaign_group_ids": ["2100"], "group": {}, "ads": []}
        return ctx

    def test_foreign_active_group_is_not_paused(self):
        self.meta.add("adset", "9001", "Чужая группа", campaign_id="1005", status="ACTIVE")
        ctx = self._ctx()
        ctx.write("replace_copied", "9001", request={"path": "2100/copies"})  # ответ потерян
        with self.assertRaises(R._Alarm):
            R._pause_new(ctx, "9001")
        self.assertEqual([c for c in self.posts() if c[1] == "9001"], [])
        self.assertEqual(self.status("9001"), "ACTIVE")

    def test_own_copy_from_copies_response_is_paused(self):
        self.meta.add("adset", "9002", "Копия без метки", campaign_id="1005", status="ACTIVE")
        ctx = self._ctx()
        ctx.write("replace_copied", "9002", request={"path": "2100/copies"},
                  response={"copied_adset_id": "9002"})
        R._pause_new(ctx, "9002")
        self.assertEqual(self.status("9002"), "PAUSED")


# ---------- 8: день перевода часов в часовом поясе кабинета ----------

class ClockChangeTests(ReplaceBase):
    def test_spring_change_night_0030_is_refused(self):
        """Kyiv 28.03.2027 00:30 местного (перевод в 03:00). Без проверки перевода час 0 пустил бы замену."""
        self.meta.tz = "Europe/Kyiv"
        g = FakeFactory(self.meta)(False)
        msg = R._window_problem(g, "act_1", lambda: datetime(2027, 3, 27, 22, 30, tzinfo=timezone.utc))
        self.assertIsNotNone(msg)
        self.assertIn("вне окна: день перевода часов", msg)

    def test_autumn_change_night_0030_is_refused(self):
        """Kyiv 31.10.2027 00:30 местного (перевод в 04:00, EEST). Без проверки перевода час 0 пустил бы замену."""
        self.meta.tz = "Europe/Kyiv"
        g = FakeFactory(self.meta)(False)
        msg = R._window_problem(g, "act_1", lambda: datetime(2027, 10, 30, 21, 30, tzinfo=timezone.utc))
        self.assertIsNotNone(msg)
        self.assertIn("вне окна: день перевода часов", msg)

    def test_midnight_zone_change_day_is_refused(self):
        """America/Havana 08.03.2026: переход 00:00 -> 01:00, день перевода, сейчас 12:00 местного."""
        self.meta.tz = "America/Havana"
        g = FakeFactory(self.meta)(False)
        msg = R._window_problem(g, "act_1", lambda: datetime(2026, 3, 8, 16, 0, tzinfo=timezone.utc))
        self.assertIsNotNone(msg)
        self.assertIn("вне окна: день перевода часов", msg)

    def test_midnight_transition_day_is_refused(self):
        self.meta.tz = "America/Asuncion"  # 06.10.2024: в 00:00 переход, час 00 отсутствует
        g = FakeFactory(self.meta)(False)
        msg = R._window_problem(g, "act_1", lambda: datetime(2024, 10, 6, 4, 0, tzinfo=timezone.utc))
        self.assertIn("вне окна: день перевода часов", msg)

    def test_normal_night_0030_is_allowed(self):
        """Контроль: обычный день, Kyiv 28.03.2026 00:30 местного — проходит."""
        self.meta.tz = "Europe/Kyiv"
        g = FakeFactory(self.meta)(False)
        msg = R._window_problem(g, "act_1", lambda: datetime(2026, 3, 27, 22, 30, tzinfo=timezone.utc))
        self.assertIsNone(msg)


# ---------- WITH_ISSUES ----------

class WithIssuesTests(ReplaceBase):
    def test_old_group_with_issues_refused_before_any_post(self):
        self.meta.objs["2100"]["effective_status"] = "WITH_ISSUES"
        with self.assertRaises(Refusal):
            self.run_r()
        self.assertEqual(self.posts(), [])
        self.assertEqual(self.events(), [])

    def test_new_group_with_issues_is_review_old_untouched(self):
        orig = self.meta.post

        def post(path, params=None):
            r = orig(path, params)
            if path == "2100/copies":
                self.meta.objs[str(r["copied_adset_id"])]["effective_status"] = "WITH_ISSUES"
            return r

        self.meta.post = post
        rc = self.run_r()
        self.assertEqual(rc, 1, self.lines)
        self.assertEqual(self.events()[-1], "replace_review")
        self.assertEqual(self.status("2100"), "ACTIVE")
        self.assertEqual([c for c in self.posts() if c[1] == "2100" and "status" in c[2]], [])
