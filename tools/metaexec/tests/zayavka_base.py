"""Общая обвязка тестов «заявка не молчит» (ТЗ разделы 2–4). Не test_*: модули tests/test_zayavka_*.py.

Всё через публичные пути: AQ.run_once (авто-очередь), доставка — настоящая команда alert_delivery
(маленький python-скрипт, пишет текст в log), приёмка — FakePaperclip (без подмены accept).
Причины подаются через Meta-фейк (коды ошибок чтения группы 2100, сеть, часовой пояс, дневной лимит),
через Paperclip-фейк (лежит, нет приёмки) и через конфиг/файлы (allow_replace, STOP).

Расписание: run_once вызывается в моменты расписания; отметка авто-очереди (write_alive) пишется
перед каждым запуском, как это делает cron-обвязка.
"""
import os
import sys
import urllib.error
from datetime import timedelta

from metaexec import autoqueue as AQ
from metaexec import replace as R
from metaexec.errors import Refusal
from metaexec.graph import GraphError
from tests.fakepaperclip import FakePaperclip, accept_comment, good_issue
from tests.test_autoqueue import AutoBase
from tests.test_executor import NOW, make_prop
from tests.test_replace import rep_action
from unittest import mock

DELIVERY_SCRIPT = """import sys
with open(sys.argv[1], 'a', encoding='utf-8') as f:
    f.write(sys.stdin.read().replace('\\n', ' | ') + '\\n')
"""

HORIZON = timedelta(days=14)
DEADLINE = timedelta(hours=50)          # ТЗ: срок от первого seen
SCHEDULES = ("10min", "hour", "day_in", "day_out", "3day")
MSG_R1 = "Заявка r1:"                   # исход заявки r1 (ТЗ: «Заявка <id>: ...»)
PLAIN_CAUSES = ("meta2", "meta17", "meta100", "meta190", "meta200", "net", "pc_down", "no_accept",
                "window", "daily", "week", "open_alert", "stop", "no_allow", "internal", "alt")


WINDOW_SCHEDS = ("10min", "hour", "day_in")  # расписания, на которых запуск попадает в 00:xx UTC


def at_str(when):
    return when.strftime("%Y-%m-%dT%H:%M:%S.000Z")


def schedule_times(name, start=NOW):
    """Моменты запусков за 14 суток. Окно кабинета — 00:xx UTC (tz=UTC), вне окна — 12:00 UTC."""
    end = start + HORIZON
    out = []
    if name in ("10min", "hour"):
        step = timedelta(minutes=10) if name == "10min" else timedelta(hours=1)
        t = start
        while t < end:
            out.append(t)
            t += step
        return out
    if name == "3day":
        t = start
        while t < end:
            out.append(t)
            t += timedelta(hours=72)
        return out
    hour = 0 if name == "day_in" else 12
    minute = 10 if name == "day_in" else 0
    for d in range(0, 16):
        t = (start.replace(hour=0, minute=0) + timedelta(days=d)).replace(hour=hour, minute=minute)
        if start <= t < end:
            out.append(t)
    return out


def thin(times, start=NOW, sched="hour"):
    """Для частых расписаний (10 мин, час) после T0+50 ч — раз в 6 ч; первый запуск после срока
    сохраняется. Суточные и трёхсуточные расписания не режутся."""
    if sched not in ("10min", "hour"):
        return times
    out, after = [], False
    for t in times:
        if t < start + DEADLINE:
            out.append(t)
        elif not after:
            out.append(t)
            after = True
        elif int((t - start).total_seconds()) % (6 * 3600) == 0:
            out.append(t)
    return out


def first_after_deadline(times, start=NOW):
    for t in times:
        if t >= start + DEADLINE:
            return t
    return None


class ZarBase(AutoBase):
    """Заявка r1 на замену группы 2100; доставка в self.log; приёмка по умолчанию свежая."""

    def setUp(self):
        super().setUp()
        self.meta.tz = "UTC"
        self.script = os.path.join(self.dir, "deliver.py")
        self.log = os.path.join(self.dir, "sent.txt")
        with open(self.script, "w", encoding="utf-8") as f:
            f.write(DELIVERY_SCRIPT)
        self.h1 = None
        self.exc = None
        self.real_window = False
        self.opener_real = self.opener
        # окно кабинета открыто всегда, кроме причины «вне окна» (window_off=False); настоящее — R._window_problem
        self.window_off = True
        real_window = R._window_problem

        def window(graph, account, clock):
            return None if self.window_off else real_window(graph, account, clock)

        wp = mock.patch.object(R, "_window_problem", side_effect=window)
        wp.start()
        self.addCleanup(wp.stop)
        # fsync только для скорости: порядок записей и логика не меняются, сбой питания тесты не моделируют
        p = mock.patch("os.fsync", lambda fd: None)
        p.start()
        self.addCleanup(p.stop)

    # --- конфиг и доставка
    def cfg_d(self, **kw):
        c = self.cfg(**kw)
        c["alert_delivery"] = {"command": [sys.executable, self.script, self.log], "timeout_sec": 5}
        return c

    def sent_all(self):
        if not os.path.exists(self.log):
            return []
        with open(self.log, encoding="utf-8") as f:
            return f.read().splitlines()

    def sent_r1(self):
        return [s for s in self.sent_all() if s.startswith(MSG_R1)]

    # --- заявка и приёмка
    def req_pair(self, pid="r1", to=None):
        """Заявка (obj, sha). to — другой целевой возраст: другой sha (новая версия той же заявки)."""
        prop, h = make_prop([rep_action(to=to)], pid=pid)
        return {"id": pid, "kind": "replace", "proposal": prop}, h

    def put_req(self, pid, now, to=None, comments_for=None):
        obj, h = self.req_pair(pid, to)
        self.put(pid + ".json", obj, mtime=now.timestamp())
        if pid == "r1":
            self.h1 = h
        return h

    def put_r1(self, now=NOW):
        obj, h = self.req_obj("r1")
        self.put("r1.json", obj, mtime=now.timestamp())
        self.h1 = h
        return h

    def pc(self, now, comments=None, status=200, exc=None, pid="r1", h=None):
        """Paperclip-фейк. comments=None — свежая приёмка на момент now; [] — приёмки нет."""
        h = h or self.h1
        if comments is None:
            comments = [accept_comment(h, at=at_str(now))]
        return FakePaperclip(issue=good_issue(description="metaexec: acme " + pid), comments=comments,
                             status=status, exc=exc)

    # --- Meta-причины
    def inject(self, code):
        """Чтение старой группы 2100 падает с кодом Meta (как Base2.inject)."""
        orig_get, orig_all = self.meta.get, self.meta.get_all

        def get(path, params=None):
            if str(path).startswith("2100"):
                raise GraphError(code, "сбой Meta {}".format(code))
            return orig_get(path, params)

        def get_all(path, params=None):
            if str(path).startswith("2100"):
                raise GraphError(code, "сбой Meta {}".format(code))
            return orig_all(path, params)

        self.meta.get = get
        self.meta.get_all = get_all

    def uninject(self):
        self.meta.__dict__.pop("get", None)
        self.meta.__dict__.pop("get_all", None)

    def net_down(self):
        """Сеть до Meta не работает: чтение группы 2100 падает без кода ответа (как обрыв соединения)."""
        self.inject(None)

    # --- один запуск
    def go(self, now, pc=None, cfg=None):
        """Один запуск авто-очереди. Исключение запуска не глотаем молча: сохраняем в self.exc."""
        R.write_alive(self.data, now)
        self.exc = None
        try:
            return self.run_aq(cfg=cfg or self.cfg_d(), pc=pc or self.pc(now), now=now)
        except Exception as e:  # noqa: BLE001 — проверяется тестом, не глотается
            self.exc = e
            return None

    def posts_since(self, n):
        return self.posts()[n:]

    def msg_at(self):
        return len(self.sent_r1())

    # --- причины (ТЗ раздел 3): настройка перед расписанием; kw(i, t) — приёмка/конфиг для запуска i
    def setup_cause(self, cause, t0=NOW):
        """Возвращает (kw, patches): kw(i, t) -> dict для run(); patches — контексты на всё расписание."""
        patches = []
        if cause == "meta2":
            self.inject(2)
        elif cause == "meta17":
            self.inject(17)
        elif cause == "meta100":
            self.inject(100)
        elif cause == "meta190":
            self.inject(190)
        elif cause == "meta200":
            self.inject(200)
        elif cause == "net":
            self.net_down()
        elif cause == "week":
            pass  # r0 — в play(), внутри окна-обвязки
        elif cause == "stop":
            with open(os.path.join(self.data, "STOP"), "w", encoding="utf-8") as f:
                f.write("stop\n")
        elif cause == "open_alert":
            # открытая тревога в кабинете: новая замена не начинается (как в R._check_alert)
            patches.append(mock.patch.object(R, "_check_alert", side_effect=Refusal(
                "открытая тревога по замене r0 в кабинете: новые замены не начинаются, "
                "заявка ждёт (сначала alert-close)")))
        elif cause == "internal":
            orig = AQ.parse_request

            def broken(raw, stem):
                if stem == "r1":
                    raise RuntimeError("внутренняя ошибка")
                return orig(raw, stem)

            patches.append(mock.patch.object(AQ, "parse_request", side_effect=broken))
        self.window_off = cause != "window"

        def kw(i, t):
            if cause == "pc_down":
                return {"pc": self.pc(t, status=500)}
            if cause == "no_accept":
                return {"pc": self.pc(t, comments=[])}
            if cause == "daily":
                return {"cfg": self.cfg_d(daily_limit=0)}
            if cause == "no_allow":
                return {"cfg": self.cfg_d(allow_replace=False)}
            if cause == "alt":
                if i % 2 == 0:
                    self.inject(100)
                    return {"pc": self.pc(t)}
                self.uninject()
                return {"pc": self.pc(t, comments=[])}
            return {}

        return kw, patches

    def play(self, cause, sched, t0=NOW):
        """14 суток расписания sched при причине cause. Пишет в self: at_first, at_end, posts_delta,
        first_t, runs, exc. Возвращает self."""
        import contextlib
        kw, patches = self.setup_cause(cause, t0)
        with contextlib.ExitStack() as stack:
            for p in patches:
                stack.enter_context(p)
            if cause == "week":
                obj0, h0 = self.req_obj("r0")
                self.put("r0.json", obj0, mtime=(t0 - timedelta(hours=1)).timestamp())
                self.go(t0 - timedelta(hours=1), pc=self.pc(t0 - timedelta(hours=1), pid="r0", h=h0))
            self.put_r1(t0)
            posts0 = len(self.posts())
            # срок 50 ч — от первого ЗАПУСКА расписания (T0 = первый seen), не от put_req
            sched_times = schedule_times(sched, t0)
            run0 = sched_times[0]
            times = thin(sched_times, run0, sched)
            first = first_after_deadline(times, run0)
            self.first_t = first
            self.at_first = None
            self.at_start = None
            self.runs = 0
            for i, t in enumerate(times):
                extra = kw(i, t)
                self.go(t, **extra)
                self.runs += 1
                if self.exc is not None:
                    break
                if i == 0:
                    self.at_start = self.msg_at()
                if first is not None and t == first:
                    self.at_first = self.msg_at()
            self.at_end = self.msg_at()
            self.posts_delta = len(self.posts()) - posts0
        self.uninject()
        return self

    def check_outcome(self, cause, sched):
        """ТЗ раздел 3: к первому запуску после T0+50 ч есть исход; за 14 суток ровно одно «Заявка r1:»;
        замены (POST) нет, кроме окна кабинета, где замена законно идёт (ГОТОВО)."""
        where = "{}/{}".format(cause, sched)
        self.assertIsNone(self.exc, "{}: запуск упал: {!r}".format(where, self.exc))
        self.assertIsNotNone(self.first_t, "{}: расписание короче 50 ч".format(where))
        self.assertGreaterEqual(self.at_first, 1,
                                "{}: к первому запуску после T0+50 ч нет исхода «Заявка r1:»".format(where))
        if cause == "week":
            self.assertEqual(self.at_start, 1, "{}: срок 7 дней — отказ должен прийти сразу".format(where))
        self.assertEqual(self.at_end, 1, "{}: «Заявка r1:» за 14 суток {} раз, надо 1: {}".format(
            where, self.at_end, [m[:120] for m in self.sent_r1()]))
        if cause == "window" and sched in WINDOW_SCHEDS:
            self.assertGreater(self.posts_delta, 0, "{}: окно открыто, замена должна идти".format(where))
        else:
            self.assertEqual(self.posts_delta, 0, "{}: замены быть не должно, POST={}".format(where, self.posts_delta))

    def play_pc(self, sched, pcfn, t0=NOW, cfg=None):
        """Расписание sched с приёмкой pcfn(t). Пишет posts_delta, exc, at_end (ТЗ раздел 5)."""
        self.put_r1(t0)
        posts0 = len(self.posts())
        self.exc = None
        for t in thin(schedule_times(sched, t0), t0, sched):
            self.go(t, pc=pcfn(t), cfg=cfg)
            if self.exc is not None:
                break
        self.posts_delta = len(self.posts()) - posts0
        self.at_end = self.msg_at()
        return self

    def assert_no_replacement(self, where):
        self.assertIsNone(self.exc, "{}: запуск упал: {!r}".format(where, self.exc))
        self.assertEqual(self.posts_delta, 0, "{}: замены быть не должно, POST={}".format(where, self.posts_delta))
        self.assertFalse([m for m in self.sent_all() if "замена сделана" in m],
                         "{}: замена сделана без приёмки: {}".format(where, self.sent_all()))
