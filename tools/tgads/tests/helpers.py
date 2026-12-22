"""Общие билдеры для тестов правил и журнала."""
from datetime import datetime
from zoneinfo import ZoneInfo

KYIV = ZoneInfo("Europe/Kyiv")
NOW = datetime(2026, 12, 22, 12, 0, tzinfo=KYIV)
FRESH_TS = "2026-12-22T11:50:00+02:00"
SINCE = "2026-12-21T00:00:00+02:00"


def ad_cfg(name, base_views=10000, base_actions=10, deposited=600, since=SINCE):
    return {
        "name": name,
        "base_views": base_views,
        "base_actions": base_actions,
        "deposited_cents": deposited,
        "money_in_since": since,
    }


def make_config(ads=None, **over):
    cfg = {
        "base_url": "https://ads.telegram.org",
        "cabinet": "demo_cabinet",
        "live": False,
        "headless": True,
        "cap_cents": 6000,
        "add_only_below_cents": None,
        "add_cents": 600,
        "spend_threshold_cents": 600,
        "max_price_cents": 400,
        "low_balance_cents": 3000,
        "verify_tolerance_cents": 50,
        "stale_hours": 24,
        "timezone": "Europe/Kyiv",
        "observe": [12, 13],
        "ads": ads if ads is not None else {"47": ad_cfg("Demo / 1 / v 1 / all")},
    }
    cfg.update(over)
    return cfg


def row(ad_id=47, name="Demo / 1 / v 1 / all", views=12000, actions=10,
        remaining=0, status="Active", cpm=76, daily=None):
    return {
        "ad_id": ad_id,
        "name": name,
        "link": "t.me/x",
        "views": views,
        "actions": actions,
        "cpm_cents": cpm,
        "remaining_cents": remaining,
        "daily_cents": daily,
        "goal": "UA",
        "status": status,
        "date": "1 Jan 26 10:00",
    }


def snap(rows, balance=10000, ts=FRESH_TS):
    return {"ts": ts, "balance_cents": balance, "ads": rows}


def op(op_id, ad_id, phase, ts, action="add", amount=600, **extra):
    rec = {"op_id": op_id, "ad_id": ad_id, "action": action, "phase": phase,
           "ts": ts, "amount_cents": amount, "before": None, "after": None, "reason": ""}
    rec.update(extra)
    return rec


def add_done(op_id, ad_id, ts, amount=600):
    """Полная add-операция: intent + done."""
    return [op(op_id, ad_id, "intent", ts, amount=amount),
            op(op_id, ad_id, "done", ts, amount=amount)]


def decision(result, ad_id):
    for d in result["decisions"]:
        if d["ad_id"] == ad_id:
            return d
    raise AssertionError(f"нет решения для ad {ad_id}")
