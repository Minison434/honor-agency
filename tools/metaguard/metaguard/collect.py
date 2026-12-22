"""Сбор данных по одному кабинету Meta (только GET через graph.Graph)."""

from datetime import datetime, time as dtime, timedelta
from zoneinfo import ZoneInfo

from metaguard.graph import GraphError, RATE_CODES

ACTIVE_FILTER = ["ACTIVE", "WITH_ISSUES"]
PIXEL_GOALS = ("OFFSITE_CONVERSIONS", "VALUE")
LEVELS = ("account", "campaign", "adset", "ad")
TOP_LEVELS = ("account", "campaign", "adset")
PERIODS = ("yesterday", "last7", "prev7", "today")
LIMIT_MSG = "пропущено из-за лимита Meta"
TZ_ALIASES = {
    "Europe/Kiev": "Europe/Kyiv", "Europe/Uzhgorod": "Europe/Kyiv", "Europe/Zaporozhye": "Europe/Kyiv",
    "Asia/Calcutta": "Asia/Kolkata", "Asia/Saigon": "Asia/Ho_Chi_Minh", "Asia/Katmandu": "Asia/Kathmandu",
    "Asia/Rangoon": "Asia/Yangon", "America/Buenos_Aires": "America/Argentina/Buenos_Aires",
    "America/Godthab": "America/Nuuk", "Europe/Kyiv": "Europe/Kyiv",
}

_BASE_METRICS = "spend,impressions,reach,frequency,cpm,inline_link_clicks,actions"
_LEVEL_IDS = {
    "account": "",
    "campaign": "campaign_id,campaign_name,",
    "adset": "adset_id,adset_name,",
    "ad": "ad_id,ad_name,",
}


def _fmt(d):
    return d.isoformat()


def _insight_fields(level):
    return _LEVEL_IDS[level] + _BASE_METRICS


def canon_tz(name):
    """Старое имя пояса Meta -> современное (Europe/Kiev -> Europe/Kyiv)."""
    return TZ_ALIASES.get(name, name)


class _Ctx:
    """Состояние сбора одного кабинета: ошибки и флаг лимита."""

    def __init__(self, bundle):
        self.bundle = bundle
        self.limited = False

    def run(self, name, fn):
        """Выполняет раздел; возвращает результат или None при ошибке."""
        if self.limited:
            self.bundle["errors"].append({"section": name, "message": LIMIT_MSG})
            return None
        try:
            return fn()
        except GraphError as e:
            if e.code in RATE_CODES:
                self.limited = True
            self.bundle["errors"].append({"section": name, "message": str(e.message)})
            return None
        except Exception as e:  # noqa: BLE001 - наружу только имя типа
            self.bundle["errors"].append({"section": name, "message": type(e).__name__})
            return None


def _account_failed(bundle, section, message):
    bundle["failed"] = True
    bundle["errors"].append({"section": section, "message": message})
    return bundle


def collect_account(graph, acc, now):
    """Собирает кабинет. Возвращает (bundle, extra); extra = {"daily": {...}}."""
    bundle = {
        "account_id": acc["id"], "failed": False, "errors": [],
        "name": None, "currency": None, "timezone": None, "account_status": None,
        "tz_unknown": False, "tz_effective": None,
        "dates": {}, "campaigns": None, "adsets": None, "ads": None, "bad_ads": None,
        "insights": {}, "breakdowns": {"age": None, "country": None, "platform": None, "age_daily": None},
        "pixel_events": {}, "account_pixels": None, "daily": {},
    }
    extra = {"daily": bundle["daily"]}
    acc_id = acc["id"]

    try:
        info = graph.get(acc_id, {"fields": "name,currency,timezone_name,account_status"})
    except GraphError as e:
        return _account_failed(bundle, "account", str(e.message)), extra
    except Exception as e:  # noqa: BLE001
        return _account_failed(bundle, "account", type(e).__name__), extra
    if not isinstance(info, dict):
        return _account_failed(bundle, "account", "неожиданный формат ответа"), extra

    tz_name = info.get("timezone_name")
    canon = canon_tz(tz_name)
    try:
        tz = ZoneInfo(canon)
        tz_effective = canon
    except Exception:  # noqa: BLE001 - неизвестный или пустой пояс: считаем по UTC
        tz = ZoneInfo("UTC")
        tz_effective = "UTC"
        bundle["tz_unknown"] = True
    bundle["tz_effective"] = tz_effective

    bundle["name"] = info.get("name")
    bundle["currency"] = info.get("currency")
    bundle["timezone"] = tz_name
    bundle["account_status"] = info.get("account_status")

    today = now.astimezone(tz).date()
    yesterday = today - timedelta(days=1)
    dates = {
        "today": (today, today),
        "yesterday": (yesterday, yesterday),
        "last7": (today - timedelta(days=7), today - timedelta(days=1)),
        "prev7": (today - timedelta(days=14), today - timedelta(days=8)),
    }
    for key, (since, until) in dates.items():
        bundle["dates"][key] = {"since": _fmt(since), "until": _fmt(until)}

    def tr(key):
        return {"since": bundle["dates"][key]["since"], "until": bundle["dates"][key]["until"]}

    ctx = _Ctx(bundle)

    bundle["campaigns"] = ctx.run("campaigns", lambda: graph.get_all(
        f"{acc_id}/campaigns", {
            "fields": "id,name,effective_status,daily_budget,lifetime_budget,objective,issues_info",
            "effective_status": ACTIVE_FILTER, "limit": 200}))
    bundle["adsets"] = ctx.run("adsets", lambda: graph.get_all(
        f"{acc_id}/adsets", {
            "fields": "id,name,campaign_id,effective_status,daily_budget,lifetime_budget,"
                      "optimization_goal,destination_type,promoted_object,targeting,issues_info,updated_time",
            "effective_status": ACTIVE_FILTER, "limit": 200}))
    bundle["ads"] = ctx.run("ads", lambda: graph.get_all(
        f"{acc_id}/ads", {
            "fields": "id,name,adset_id,campaign_id,effective_status,"
                      "creative{degrees_of_freedom_spec,contextual_multi_ads,object_story_spec},issues_info",
            "effective_status": ["ACTIVE"], "limit": 100}))
    bundle["bad_ads"] = ctx.run("bad_ads", lambda: graph.get_all(
        f"{acc_id}/ads", {
            "fields": "id,name,adset_id,campaign_id,effective_status,issues_info",
            "effective_status": ["DISAPPROVED", "WITH_ISSUES"], "limit": 100}))

    def fetch_insights(period, level):
        def fetch():
            return graph.get_all(f"{acc_id}/insights", {
                "level": level, "time_range": tr(period),
                "fields": _insight_fields(level), "limit": 500})
        return ctx.run(f"insights.{period}.{level}", fetch)

    for period in PERIODS:
        bundle["insights"][period] = {}
        for level in TOP_LEVELS:
            bundle["insights"][period][level] = fetch_insights(period, level)

    def fetch_daily(level):
        def fetch():
            return graph.get_all(f"{acc_id}/insights", {
                "level": level, "time_increment": 1,
                "time_range": {"since": bundle["dates"]["prev7"]["since"],
                               "until": bundle["dates"]["last7"]["until"]},
                "fields": _insight_fields(level), "limit": 500})
        bundle["daily"][level] = ctx.run(f"daily.{level}", fetch)

    for level in ("account", "campaign", "adset"):
        fetch_daily(level)

    breakdown_specs = (
        ("age", "age", False),
        ("country", "country", False),
        ("platform", "publisher_platform,platform_position", False),
        ("age_daily", "age", True),
    )
    for name, breakdown, per_day in breakdown_specs:
        def fetch_bd(breakdown=breakdown, per_day=per_day):
            params = {"level": "adset", "time_range": tr("last7"), "breakdowns": breakdown,
                      "fields": "adset_id,adset_name,spend,impressions", "limit": 500}
            if per_day:
                params["time_increment"] = 1
            return graph.get_all(f"{acc_id}/insights", params)
        bundle["breakdowns"][name] = ctx.run(f"breakdowns.{name}", fetch_bd)

    pixel_ids = []
    for a in bundle["adsets"] or []:
        if not isinstance(a, dict):
            continue
        if a.get("effective_status") not in ACTIVE_FILTER or a.get("optimization_goal") not in PIXEL_GOALS:
            continue
        pid = (a.get("promoted_object") or {}).get("pixel_id")
        if pid and pid not in pixel_ids:
            pixel_ids.append(pid)
    since_dt = datetime.combine(dates["last7"][0], dtime(0), tzinfo=tz)
    start_time = int(since_dt.timestamp())
    for pid in pixel_ids:
        def fetch_pixel(pid=pid):
            pages = graph.get_all(f"{pid}/stats", {"aggregation": "event", "start_time": start_time})
            counts = {}
            for page in pages:
                for item in (page.get("data") or []) if isinstance(page, dict) else []:
                    if not isinstance(item, dict):
                        continue
                    name = item.get("value")
                    try:
                        n = int(float(item.get("count")))
                    except (TypeError, ValueError):
                        continue
                    counts[name] = counts.get(name, 0) + n
            return counts
        bundle["pixel_events"][pid] = ctx.run(f"pixel_events.{pid}", fetch_pixel)

    def fetch_account_pixels():
        items = graph.get_all(f"{acc_id}/adspixels", {"fields": "id", "limit": 100})
        return [str(it["id"]) for it in items if isinstance(it, dict) and it.get("id") is not None]
    bundle["account_pixels"] = ctx.run("account_pixels", fetch_account_pixels)

    for period in PERIODS:
        bundle["insights"][period]["ad"] = fetch_insights(period, "ad")

    fetch_daily("ad")

    return bundle, extra
