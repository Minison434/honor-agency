"""Чистые проверки метаданных кабинета Meta.

Без сети, файлов и времени. Вход — bundle одного кабинета (ТЗ задачи 2).
Каждая проверка возвращает list[dict]: check, severity, object_type,
object_id, object_name, fact, etalon.
"""

import json
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

RANK = {"alarm": 0, "warn": 1, "info": 2}
TOL = 1e-9
SHARE_LIMIT = 0.05
SPEND_LIMIT = 0.5
FREQ_LIMIT = 3
MIN_SPEND_DAYS = 4
NOTE_TXT = "эталон не задан, сравнение с настройкой группы"
ACTIVE = ("ACTIVE", "WITH_ISSUES")
ISSUE_STATUSES = ("ACTIVE", "WITH_ISSUES")
PIXEL_GOALS = ("OFFSITE_CONVERSIONS", "VALUE")
DROP_KEYS = {"image_url", "picture", "thumbnail_url"}
SETTING_FIELDS = (
    "name", "effective_status", "daily_budget", "lifetime_budget", "objective",
    "optimization_goal", "destination_type", "promoted_object", "targeting",
)
FEAT_LABEL = {"contextual_multi_ads": "multi-advertiser ads"}
GEO_LIST_KEYS = ("cities", "regions", "zips", "custom_locations")

AGE_BUCKETS = {
    "13-17": (13, 17),
    "18-24": (18, 24),
    "25-34": (25, 34),
    "35-44": (35, 44),
    "45-54": (45, 54),
    "55-64": (55, 64),
    "65+": (65, None),
}

PIXEL_EVENTS = {
    "LEAD": "Lead",
    "PURCHASE": "Purchase",
    "COMPLETE_REGISTRATION": "CompleteRegistration",
    "ADD_TO_CART": "AddToCart",
    "INITIATED_CHECKOUT": "InitiateCheckout",
    "CONTENT_VIEW": "ViewContent",
    "ADD_PAYMENT_INFO": "AddPaymentInfo",
    "ADD_TO_WISHLIST": "AddToWishlist",
    "SEARCH": "Search",
    "CONTACT": "Contact",
    "SUBSCRIBE": "Subscribe",
    "START_TRIAL": "StartTrial",
    "SCHEDULE": "Schedule",
    "SUBMIT_APPLICATION": "SubmitApplication",
    "FIND_LOCATION": "FindLocation",
    "DONATE": "Donate",
    "CUSTOMIZE_PRODUCT": "CustomizeProduct",
}

PLACEMENT_MAP = {
    ("facebook", "feed"): "feed",
    ("facebook", "facebook_stories"): "story",
    ("facebook", "facebook_reels"): "facebook_reels",
    ("facebook", "facebook_reels_overlay"): "facebook_reels_overlay",
    ("facebook", "marketplace"): "marketplace",
    ("facebook", "video_feeds"): "video_feeds",
    ("facebook", "right_hand_column"): "right_hand_column",
    ("facebook", "search"): "search",
    ("facebook", "instream_video"): "instream_video",
    ("facebook", "facebook_profile_feed"): "profile_feed",
    ("facebook", "facebook_notification"): "notification",
    ("instagram", "feed"): "stream",
    ("instagram", "instagram_stories"): "story",
    ("instagram", "instagram_reels"): "reels",
    ("instagram", "instagram_explore"): "explore",
    ("instagram", "instagram_explore_grid_home"): "explore_home",
    ("instagram", "instagram_profile_feed"): "profile_feed",
    ("instagram", "instagram_search"): "ig_search",
    ("instagram", "instagram_profile_reels"): "profile_reels",
    ("audience_network", "an_classic"): "classic",
    ("audience_network", "rewarded_video"): "rewarded_video",
    ("messenger", "messenger_stories"): "story",
}


# ---------- общие помощники ----------

def _num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return 0.0


def _sum(rows, field):
    return sum(_num(r.get(field)) for r in (rows or []) if isinstance(r, dict))


def _money(x, cur):
    return f"{x:.2f} {cur}"


def _pct(x):
    s = f"{x * 100:.1f}"
    if s.endswith(".0"):
        s = s[:-2]
    return s + "%"


def _spct(x):
    s = f"{x * 100:+.1f}"
    if s.endswith(".0"):
        s = s[:-2]
    return s + "%"


def _d(s):
    try:
        y, m, d = str(s).split("-")
        return f"{d}.{m}.{y}"
    except ValueError:
        return str(s)


def _period(b, key):
    dates = ((b or {}).get("dates") or {}).get(key) or {}
    since, until = dates.get("since"), dates.get("until")
    if not since or not until:
        return "даты не заданы"
    return f"{_d(since)}–{_d(until)}"


def _cur(b):
    return (b or {}).get("currency") or ""


def _insight_rows(b, period, level):
    per = ((b or {}).get("insights") or {}).get(period) or {}
    return per.get(level)


def _rows_for(rows, field, oid):
    return [r for r in (rows or []) if isinstance(r, dict) and r.get(field) == oid]


def _active_list(items, statuses=ACTIVE):
    return [x for x in (items or []) if isinstance(x, dict) and x.get("effective_status") in statuses]


def _breakdown(b, name):
    return ((b or {}).get("breakdowns") or {}).get(name)


def _last7_dates(b):
    d = ((b or {}).get("dates") or {}).get("last7") or {}
    try:
        return date.fromisoformat(d["since"]), date.fromisoformat(d["until"])
    except (KeyError, TypeError, ValueError):
        return None


def _edit_date(a, b):
    """Дата последней правки группы в поясе кабинета (updated_time), или None."""
    ut = a.get("updated_time")
    if not isinstance(ut, str):
        return None
    try:
        dt = datetime.fromisoformat(ut)
    except ValueError:
        return None
    name = (b or {}).get("tz_effective")
    if name and dt.tzinfo is not None:
        try:
            dt = dt.astimezone(ZoneInfo(name))
        except Exception:  # noqa: BLE001 - пояс не нашёлся: берём пояс из строки
            pass
    return dt.date()


def _edit_inside(a, b):
    """Дата правки, если она внутри last7 (с начала периода и позже), иначе None."""
    ed = _edit_date(a, b)
    l7 = _last7_dates(b)
    if ed is None or l7 is None:
        return None
    return ed if ed >= l7[0] else None


def _with_note(fact, etalon, note):
    if note:
        return f"{fact}; {NOTE_TXT}", f"{etalon}; {NOTE_TXT}"
    return fact, etalon


def _rec(check, sev, otype, oid, oname, fact, etalon):
    return {
        "check": check, "severity": sev, "object_type": otype,
        "object_id": oid, "object_name": oname, "fact": fact, "etalon": etalon,
    }


def _eff_hi(hi):
    if hi is None or hi >= 65:
        return None
    return hi


def _age_text(lo, hi):
    if lo is None and hi is None:
        return "любой"
    if lo is None:
        return f"до {hi}"
    if hi is None:
        return f"{lo}+"
    return f"{lo}–{hi}"


def _age_range(t):
    ar = t.get("age_range")
    if isinstance(ar, (list, tuple)) and len(ar) == 2:
        lo, hi = ar
        if all(isinstance(x, (int, float)) and not isinstance(x, bool) for x in (lo, hi)):
            return lo, hi
    return None


def _bucket_cls(name, lo, hi):
    """Класс корзины относительно эталона (hi уже эффективный): in/out/part/None."""
    if name not in AGE_BUCKETS:
        return None
    blo, bhi = AGE_BUCKETS[name]
    lo_eff = 0 if lo is None else lo
    if bhi is not None and bhi < lo_eff:
        return "out"
    if hi is not None and blo > hi:
        return "out"
    if blo >= lo_eff and (hi is None or (bhi is not None and bhi <= hi)):
        return "in"
    return "part"


def _tally(rows, classify):
    """Возвращает (весь расход, расход вне, {частичные корзины: расход})."""
    tot, out, part = 0.0, 0.0, {}
    for r in rows or []:
        s = _num(r.get("spend"))
        tot += s
        c = classify(r)
        if c == "out":
            out += s
        elif c == "part":
            key = r.get("age")
            part[key] = part.get(key, 0.0) + s
    return tot, out, part


def _issue_text(issues):
    if not issues:
        return ""
    if isinstance(issues, dict):
        issues = [issues]
    parts = []
    for it in issues:
        if not isinstance(it, dict):
            continue
        text = " — ".join(x for x in (it.get("error_summary") or "", it.get("error_message") or "") if x)
        if text:
            parts.append(text)
    return "; ".join(parts) or "issues_info не пуст"


# ---------- 1. advantage+ / жёсткий возраст ----------

def check_advantage(b):
    out = []
    age_rows = _breakdown(b, "age")
    period = _period(b, "last7")
    cur = _cur(b)
    for a in _active_list(b.get("adsets")):
        aid, name = a.get("id"), a.get("name")
        t = a.get("targeting") or {}
        ta = t.get("targeting_automation") or {}
        adv = ta.get("advantage_audience") == 1
        rng = _age_range(t)
        age_max = t.get("age_max")
        soft = rng is not None and (age_max is None or age_max >= 65) and rng[1] < 65
        if not (adv or soft):
            continue
        parts = []
        v = ta.get("advantage_audience")
        if adv:
            parts.append("advantage_audience=1")
        elif v is not None:
            parts.append(f"advantage_audience={v}")
        else:
            parts.append("advantage_audience не задан")
        if rng is not None:
            parts.append(f"age_range {rng[0]}–{rng[1]}")
        else:
            parts.append("age_range не задан")
        parts.append(f"жёсткий age_max {age_max}" if age_max is not None else "age_max не задан")
        if rng is not None:
            if age_rows is None:
                parts.append("расход по возрастам: нет данных")
            else:
                rows = _rows_for(age_rows, "adset_id", aid)
                lo, hi = rng
                hi_eff = _eff_hi(hi)
                tot, outs, _ = _tally(rows, lambda r: _bucket_cls(r.get("age"), lo, hi_eff))
                if tot > 0:
                    parts.append(
                        f"расход вне {lo}–{hi}: {_pct(outs / tot)} "
                        f"({_money(outs, cur)} из {_money(tot, cur)}) за {period}"
                    )
                else:
                    parts.append("расход по возрастам: нет данных")
        fact = "; ".join(parts)
        ed = _edit_inside(a, b)
        if ed is not None:
            fact += f"; настройку меняли {_d(ed.isoformat())}, цифра за весь период"
        out.append(_rec("advantage", "alarm", "adset", aid, name, fact,
                        "advantage_audience выключен; age_max задан и меньше 65"))
    return out


# ---------- 2. выход из эталона: возраст, гео, площадки ----------

def _settings_age(t):
    rng = _age_range(t)
    if rng is not None:
        return rng
    lo = t.get("age_min")
    hi = t.get("age_max")
    return (18 if lo is None else lo), (65 if hi is None else hi)


def _settings_countries(t):
    geo = t.get("geo_locations") or {}
    if geo.get("country_groups"):
        return None
    countries = list(geo.get("countries") or [])
    for key in GEO_LIST_KEYS:
        for item in geo.get(key) or []:
            if isinstance(item, dict) and item.get("country"):
                countries.append(item["country"])
    seen = []
    for c in countries:
        if c not in seen:
            seen.append(c)
    return seen or None


def _settings_platforms(t):
    pubs = t.get("publisher_platforms")
    if not pubs:
        return None
    return {p: list(t.get(f"{p}_positions") or []) for p in pubs}


def _dim_records(aid, aname, check, fact_ref, etalon_ref, tot, out, part, unrec, period, cur, note):
    if tot <= 0:
        return []
    share = out / tot
    pshare = sum(part.values()) / tot
    extra = ("; позиция не распознана: " + ", ".join(sorted(unrec))) if unrec else ""
    part_txt = ", ".join(f"{k} — {_money(v, cur)}" for k, v in part.items())
    if share > SHARE_LIMIT + TOL:
        sev = "warn" if note else "alarm"
        fact = f"расход вне {fact_ref}: {_pct(share)} ({_money(out, cur)} из {_money(tot, cur)}) за {period}"
        if part:
            fact += f"; частично: {part_txt}, не считается"
        fact += extra
    elif part and pshare > SHARE_LIMIT + TOL:
        sev = "info"
        fact = (f"нарушения нет; частично: {part_txt}, не считается "
                f"({_pct(pshare)} расхода) за {period}")
    else:
        return []
    etalon = etalon_ref
    if note:
        fact += "; эталон не задан, сравнение с настройкой группы"
        etalon += "; эталон не задан, сравнение с настройкой группы"
    return [_rec(check, sev, "adset", aid, aname, fact, etalon)]


def _age_after_edit(a, b, edit, ref, tot, outs, note, base, classify):
    """Возраст при правке группы внутри периода и доле за весь период > 5%."""
    aid, aname = a.get("id"), a.get("name")
    cur = _cur(b)
    lp = _period(b, "last7")
    ed = _d(edit.isoformat())
    share_all = _pct(outs / tot)
    l7 = _last7_dates(b)
    until = l7[1] if l7 else None

    def rec(sev, fact):
        fact, etalon = _with_note(fact, f"возраст {ref}", note)
        return [_rec("outside_age", sev, "adset", aid, aname, fact, etalon)]

    age_daily = _breakdown(b, "age_daily")
    if age_daily is None:
        if not base:
            return rec("warn", f"настройку меняли {ed}, разбивки по дням нет — проверить завтра")
        r = dict(base[0])
        r["severity"] = "warn"
        r["fact"] += f"; настройку меняли {ed}, разбивки по дням нет — проверить завтра"
        return [r]
    if until is None or edit >= until:
        return rec("warn", f"настройку меняли {ed}, полных дней после неё ещё нет — проверить завтра; "
                           f"за весь период {lp} вне {ref}: {share_all}")
    d1 = _d((edit + timedelta(days=1)).isoformat())
    d2 = _d(until.isoformat())
    rows = [r for r in _rows_for(age_daily, "adset_id", aid)
            if edit.isoformat() < str(r.get("date_start", "")) <= until.isoformat()]
    tot_a, out_a, _ = _tally(rows, classify)
    if tot_a <= 0:
        return rec("info", f"настройку меняли {ed}, после неё расхода нет")
    sh = out_a / tot_a
    if sh > SHARE_LIMIT + TOL:
        sev = "warn" if note else "alarm"
        return rec(sev, f"настройку меняли {ed}, после неё ({d1}–{d2}) расход вне {ref}: {_pct(sh)} "
                        f"({_money(out_a, cur)} из {_money(tot_a, cur)})")
    return rec("info", f"настройку меняли {ed}, после неё ({d1}–{d2}) расход вне {ref}: {_pct(sh)}; "
                       f"за весь период {share_all}")


def check_outside(b, etalons):
    etalons = etalons or {}
    cur = _cur(b)
    period = _period(b, "last7")
    age_rows_all = _breakdown(b, "age")
    country_rows_all = _breakdown(b, "country")
    platform_rows_all = _breakdown(b, "platform")
    out = []
    for a in _active_list(b.get("adsets")):
        aid, aname = a.get("id"), a.get("name")
        et = etalons.get(aid) or {}
        t = a.get("targeting") or {}

        # возраст
        if age_rows_all is not None:
            if "age_min" in et or "age_max" in et:
                lo, hi, note = et.get("age_min"), et.get("age_max"), False
            else:
                lo, hi = _settings_age(t)
                note = True
            hi_eff = _eff_hi(hi)
            rows = _rows_for(age_rows_all, "adset_id", aid)
            tot, outs, part = _tally(rows, lambda r: _bucket_cls(r.get("age"), lo, hi_eff))
            ref = _age_text(lo, hi_eff)
            base = _dim_records(aid, aname, "outside_age", ref, f"возраст {ref}",
                                tot, outs, part, set(), period, cur, note)
            edit = _edit_inside(a, b)
            if edit is not None and tot > 0 and outs / tot > SHARE_LIMIT + TOL:
                out += _age_after_edit(a, b, edit, ref, tot, outs, note, base,
                                       lambda r, lo=lo, hi_eff=hi_eff: _bucket_cls(r.get("age"), lo, hi_eff))
            else:
                out += base

        # гео
        if country_rows_all is not None:
            if "countries" in et:
                countries, note = list(et.get("countries") or []), False
            else:
                countries, note = _settings_countries(t), True
            if countries is not None:
                rows = _rows_for(country_rows_all, "adset_id", aid)

                def geo_cls(r, countries=countries):
                    c = r.get("country")
                    if c == "unknown" or c in countries:
                        return None if c == "unknown" else "in"
                    return "out"

                tot, outs, part = _tally(rows, geo_cls)
                ref = ", ".join(countries) or "нет"
                out += _dim_records(aid, aname, "outside_geo", f"стран {ref}", f"страны {ref}",
                                    tot, outs, part, set(), period, cur, note)

        # площадки
        if platform_rows_all is not None:
            if "platforms" in et:
                plats, note = dict(et.get("platforms") or {}), False
            else:
                plats, note = _settings_platforms(t), True
            if plats is not None:
                rows = _rows_for(platform_rows_all, "adset_id", aid)
                unrec = set()

                def plat_cls(r, plats=plats, unrec=unrec):
                    p, pos = r.get("publisher_platform"), r.get("platform_position")
                    if p in (None, "", "unknown"):
                        return None
                    if p not in plats:
                        return "out"
                    allowed = plats.get(p) or []
                    if not allowed:
                        return "in"
                    mapped = PLACEMENT_MAP.get((p, pos))
                    if mapped is None:
                        unrec.add(f"{p}/{pos}")
                        return None
                    return "in" if mapped in allowed else "out"

                tot, outs, part = _tally(rows, plat_cls)
                ref = "; ".join(f"{p}: {', '.join(pos) if pos else 'все позиции'}"
                                for p, pos in plats.items()) or "нет площадок"
                out += _dim_records(aid, aname, "outside_platform", f"площадок {ref}",
                                    f"площадки {ref}", tot, outs, part, unrec, period, cur, note)
    return out


# ---------- 3. автоулучшения ----------

def check_enhancements(b):
    out = []
    if b.get("ads") is None:
        return out
    unk_feat = unk_multi = 0
    items = []
    counts = {}
    for ad in _active_list(b.get("ads")):
        aid, aname = ad.get("id"), ad.get("name")
        cr = ad.get("creative") or {}
        dof = cr.get("degrees_of_freedom_spec") or {}
        cfs = dof.get("creative_features_spec") if isinstance(dof, dict) else None
        feats = []
        if not isinstance(cfs, dict):
            unk_feat += 1
        else:
            feats += [k for k, v in cfs.items() if isinstance(v, dict) and v.get("enroll_status") == "OPT_IN"]
        cma = cr.get("contextual_multi_ads")
        if cma is None:
            unk_multi += 1
        elif isinstance(cma, dict) and cma.get("enroll_status") == "OPT_IN":
            feats.append("contextual_multi_ads")
        if feats:
            items.append({"id": aid, "name": aname, "features": feats})
            for k in feats:
                counts[k] = counts.get(k, 0) + 1
    if items:
        parts = ", ".join(f"{FEAT_LABEL.get(k, k)} — {n}" for k, n in counts.items())
        out.append(_rec("enhancements", "alarm", "account", "", "",
                        f"включены у {len(items)} объявлений: {parts}",
                        "автоулучшения выключены (OPT_OUT)"))
        out[-1]["items"] = items
    if unk_feat or unk_multi:
        out.append(_rec("enhancements", "info", "account", "", "",
                        f"неизвестно: автоулучшения у {unk_feat} объявлений, "
                        f"multi-advertiser ads у {unk_multi} объявлений (поле не пришло)",
                        "поля автоулучшений должны приходить"))
    return out


# ---------- 4. площадки и Audience Network ----------

AN_SHARE_MIN = 0.01


def check_placements(b, etalons):
    etalons = etalons or {}
    out = []
    cur = _cur(b)
    period = _period(b, "last7")
    plat_rows = _breakdown(b, "platform")
    for a in _active_list(b.get("adsets")):
        aid, aname = a.get("id"), a.get("name")
        t = a.get("targeting") or {}
        et = etalons.get(aid) or {}
        if not t.get("publisher_platforms"):
            sev = "warn" if et.get("platforms") else "info"
            out.append(_rec("placements", sev, "adset", aid, aname,
                            "площадки не заданы явно (автоплейсмент)",
                            "площадки заданы явно в targeting.publisher_platforms"))
        if plat_rows is None:
            continue
        grp = _rows_for(plat_rows, "adset_id", aid)
        an = [r for r in grp if r.get("publisher_platform") == "audience_network"]
        spend = _sum(an, "spend")
        if spend <= 0:
            continue
        total = _sum(grp, "spend")
        share = spend / total if total > 0 else 1.0
        wanted = ("audience_network" in (et.get("platforms") or {})
                  or "audience_network" in (t.get("publisher_platforms") or []))
        fact = f"Audience Network: {_money(spend, cur)} за {period}, доля {_pct(share)} расхода группы"
        if wanted:
            out.append(_rec("audience_network", "info", "adset", aid, aname,
                            fact + "; площадка разрешена эталоном/настройками",
                            "Audience Network разрешён"))
        elif share < AN_SHARE_MIN - TOL:
            out.append(_rec("audience_network", "info", "adset", aid, aname,
                            fact + "; не в эталоне и не в площадках группы",
                            "Audience Network не нужен"))
        else:
            out.append(_rec("audience_network", "alarm", "adset", aid, aname,
                            fact + "; не в эталоне и не в площадках группы",
                            "Audience Network не нужен"))
    return out


# ---------- 5. пиксель ----------

def check_pixel(b):
    events_all = b.get("pixel_events")
    if events_all is None:
        return []
    acc_pixels = b.get("account_pixels")
    ads = b.get("ads")
    out = []
    period = _period(b, "last7")
    for a in _active_list(b.get("adsets")):
        aid, aname = a.get("id"), a.get("name")
        po = a.get("promoted_object") or {}
        if a.get("optimization_goal") not in PIXEL_GOALS or not po.get("pixel_id"):
            continue
        pid = po.get("pixel_id")
        cet = po.get("custom_event_type")
        if po.get("custom_conversion_id") is not None or cet not in PIXEL_EVENTS:
            out.append(_rec("pixel_no_events", "info", "adset", aid, aname,
                            f"событие не сопоставлено, не проверено (тип: {cet or 'не задан'})",
                            "событие пикселя проверяется"))
            continue
        evs = events_all.get(pid)
        if evs is None:
            out.append(_rec("pixel_no_events", "info", "adset", aid, aname,
                            f"нет данных по пикселю {pid} за {period}",
                            "данные по пикселю получены"))
            continue
        ev_name = PIXEL_EVENTS[cet]
        missing = _num(evs.get(ev_name, 0)) <= 0
        # группа без активных объявлений: только при известном списке объявлений
        no_ads = ads is not None and not any(
            isinstance(x, dict) and x.get("adset_id") == aid for x in _active_list(ads))
        if not no_ads:
            if not missing:
                continue
            allp = ", ".join(f"{k} {v}" for k, v in evs.items()) if evs else "событий нет"
            out.append(_rec("pixel_no_events", "alarm", "adset", aid, aname,
                            f"группа учится на {cet}, пиксель {pid} за {period} поймал 0 {ev_name}; всего: {allp}",
                            f"за {period} есть события {ev_name}"))
            continue
        foreign = acc_pixels is not None and str(pid) not in {str(x) for x in acc_pixels}
        empty = not any(_num(v) > 0 for k, v in evs.items() if k != "PageView")
        if not missing and not foreign:
            continue
        notes = ["в группе нет активных объявлений"]
        if foreign:
            notes.append("пиксель не из списка пикселей кабинета")
        if missing:
            allp = ", ".join(f"{k} {v}" for k, v in evs.items()) if evs else "событий нет"
            fact = f"группа учится на {cet}, пиксель {pid} за {period} поймал 0 {ev_name}; всего: {allp}"
        else:
            fact = f"группа учится на {cet}, пиксель {pid} за {period} поймал {_num(evs.get(ev_name)):g} {ev_name}"
        sev = "warn" if (empty or foreign) else "info"
        out.append(_rec("pixel_no_events", sev, "adset", aid, aname,
                        fact + "; " + "; ".join(notes),
                        f"за {period} есть события {ev_name}"))
    return out


# ---------- 6. прочие проверки ----------

def _bounds(b, key):
    d = ((b or {}).get("dates") or {}).get(key) or {}
    return d.get("since") or "", d.get("until") or ""


def _day_stats(rows, since, until):
    """Дни с показами внутри [since, until]: (число дней, средний расход за такой день)."""
    per = {}
    for r in rows or []:
        if not isinstance(r, dict):
            continue
        ds = r.get("date_start")
        if not isinstance(ds, str) or not (since <= ds <= until):
            continue
        s_, imp = per.get(ds, (0.0, 0.0))
        per[ds] = (s_ + _num(r.get("spend")), imp + _num(r.get("impressions")))
    days = [s_ for s_, imp in per.values() if imp > 0]
    if not days:
        return 0, 0.0
    return len(days), sum(days) / len(days)


def _spend_cmp(b, otype, oid, oname, rows):
    cur = _cur(b)
    lp, pp = _period(b, "last7"), _period(b, "prev7")
    ls, le = _bounds(b, "last7")
    ps, pe = _bounds(b, "prev7")
    pn, pavg = _day_stats(rows, ps, pe)
    ln, lavg = _day_stats(rows, ls, le)
    if pn < MIN_SPEND_DAYS:
        if ln == 0:
            return []
        if otype == "campaign":
            fact = f"новая кампания: дней с показами за {pp} — {pn}, сравнивать рано"
        else:
            fact = f"мало дней для сравнения: за {pp} дней с показами — {pn}, сравнивать рано"
        return [_rec("spend_change", "info", otype, oid, oname, fact,
                     f"средний расход за день с показами за {lp}: {_money(lavg, cur)} (дней: {ln})")]
    if pavg <= 0:
        return []
    if ln == 0:
        return [_rec("spend_change", "warn", otype, oid, oname,
                     f"был расход {_money(pavg, cur)} в день, за {lp} показов нет",
                     f"расход за {lp} есть")]
    ch = (lavg - pavg) / pavg
    if abs(ch) > SPEND_LIMIT + TOL:
        return [_rec("spend_change", "alarm", otype, oid, oname,
                     f"средний расход за день с показами: {_money(lavg, cur)} за {lp} (дней: {ln}), "
                     f"было {_money(pavg, cur)} за {pp} (дней: {pn}), изменение {_spct(ch)}",
                     "изменение расхода не больше 50%")]
    return []


def check_spend_change(b):
    out = []
    daily = (b or {}).get("daily") or {}
    acc_rows = daily.get("account")
    if acc_rows is not None:
        out += _spend_cmp(b, "account", "", "", acc_rows)
    camp_rows = daily.get("campaign")
    if camp_rows is not None:
        for c in _active_list(b.get("campaigns")):
            cid = c.get("id")
            out += _spend_cmp(b, "campaign", cid, c.get("name"), _rows_for(camp_rows, "campaign_id", cid))
    return out


def check_no_impressions(b):
    yday = _insight_rows(b, "yesterday", "campaign")
    if yday is None:
        return []
    l7 = _insight_rows(b, "last7", "campaign")
    yp, lp = _period(b, "yesterday"), _period(b, "last7")
    out = []
    for c in _active_list(b.get("campaigns")):
        cid, cname = c.get("id"), c.get("name")
        if _sum(_rows_for(yday, "campaign_id", cid), "impressions") > 0:
            continue
        if l7 is None:
            out.append(_rec("no_impressions", "warn", "campaign", cid, cname,
                            f"показов за {yp} нет; данных за {lp} нет", f"показы есть за {yp}"))
            continue
        imp_l = _sum(_rows_for(l7, "campaign_id", cid), "impressions")
        sev = "alarm" if imp_l <= 0 else "warn"
        out.append(_rec("no_impressions", sev, "campaign", cid, cname,
                        f"показов за {yp} нет; за {lp} показов: {int(imp_l)}",
                        f"показы есть за {yp}"))
    return out


def check_empty_adsets(b):
    if b.get("ads") is None:
        return []
    active_ids = {ad.get("adset_id") for ad in _active_list(b.get("ads"))}
    out = []
    for a in _active_list(b.get("adsets")):
        if a.get("id") not in active_ids:
            out.append(_rec("adset_no_ads", "warn", "adset", a.get("id"), a.get("name"),
                            "в активной группе нет ни одного активного объявления",
                            "есть хотя бы одно активное объявление"))
    return out


def check_disapproved(b):
    bad = b.get("bad_ads")
    if bad is None:
        return []
    adsets = b.get("adsets")
    ids = None if adsets is None else {a.get("id") for a in adsets if isinstance(a, dict)}
    out = []
    for ad in bad:
        if not isinstance(ad, dict) or ad.get("effective_status") != "DISAPPROVED":
            continue
        if ids is not None and ad.get("adset_id") not in ids:
            continue
        fact = f"объявление отклонено (DISAPPROVED), группа {ad.get('adset_id')}"
        txt = _issue_text(ad.get("issues_info"))
        if txt:
            fact += f"; {txt}"
        out.append(_rec("disapproved", "alarm", "ad", ad.get("id"), ad.get("name"),
                        fact, "объявление одобрено"))
    return out


def check_issues(b):
    out, seen = [], set()

    def add(otype, obj):
        key = (otype, obj.get("id"))
        txt = _issue_text(obj.get("issues_info"))
        if not txt or key in seen:
            return
        seen.add(key)
        out.append(_rec("issues", "warn", otype, obj.get("id"), obj.get("name"),
                        f"ошибки: {txt}", "без ошибок (issues_info пуст)"))

    for c in _active_list(b.get("campaigns"), ISSUE_STATUSES):
        add("campaign", c)
    adsets = _active_list(b.get("adsets"), ISSUE_STATUSES)
    for a in adsets:
        add("adset", a)
    for ad in b.get("ads") or []:
        if isinstance(ad, dict):
            add("ad", ad)
    if b.get("adsets") is not None:
        active_ids = {a.get("id") for a in adsets}
        for ad in b.get("bad_ads") or []:
            if isinstance(ad, dict) and ad.get("adset_id") in active_ids:
                add("ad", ad)
    return out


def check_frequency(b):
    out = []
    period = _period(b, "last7")
    for level, otype, field, items in (
        ("campaign", "campaign", "campaign_id", _active_list(b.get("campaigns"))),
        ("adset", "adset", "adset_id", _active_list(b.get("adsets"))),
    ):
        rows = _insight_rows(b, "last7", level)
        if rows is None:
            continue
        for o in items:
            oid = o.get("id")
            freqs = [_num(r.get("frequency")) for r in _rows_for(rows, field, oid) if "frequency" in r]
            if not freqs:
                continue
            mx = max(freqs)
            if mx > FREQ_LIMIT:
                out.append(_rec("frequency", "warn", otype, oid, o.get("name"),
                                f"частота {mx:.2f} за {period} (порог {FREQ_LIMIT})",
                                f"частота не выше {FREQ_LIMIT}"))
    return out


# ---------- 7. снимки настроек ----------

def _clean(x):
    if isinstance(x, dict):
        return {k: _clean(v) for k, v in x.items() if k not in DROP_KEYS}
    if isinstance(x, list):
        items = [_clean(i) for i in x]
        return sorted(items, key=lambda i: json.dumps(i, sort_keys=True, ensure_ascii=False, default=str))
    return x


def normalize_settings(b):
    out = {}
    specs = (
        ("campaign", "campaigns", SETTING_FIELDS),
        ("adset", "adsets", SETTING_FIELDS),
        ("ad", "ads", SETTING_FIELDS + ("creative",)),
    )
    for otype, key, fields in specs:
        for o in _active_list((b or {}).get(key)):
            entry = {"type": otype, "id": o.get("id")}
            for f in fields:
                if f in o:
                    entry[f] = o[f]
            out[f"{otype}:{o.get('id')}"] = _clean(entry)
    return out


def _canon(v):
    return json.dumps(_canon_sort(v), sort_keys=True, ensure_ascii=False, default=str)


def _canon_sort(v):
    if isinstance(v, dict):
        return {k: _canon_sort(x) for k, x in v.items()}
    if isinstance(v, list):
        items = [_canon_sort(x) for x in v]
        return sorted(items, key=lambda i: json.dumps(i, sort_keys=True, ensure_ascii=False, default=str))
    return v


def _fmt_val(v, path, cur):
    if v is None:
        return "не задано"
    if path in ("daily_budget", "lifetime_budget"):
        try:
            return _money(int(v) / 100, cur)
        except (TypeError, ValueError):
            return str(v)
    if isinstance(v, (dict, list)):
        return json.dumps(_canon_sort(v), sort_keys=True, ensure_ascii=False, default=str)
    return str(v)


def _diff_dict(o, n, prefix, changes):
    for k in sorted(set(o) | set(n), key=str):
        if prefix == "" and k in ("type", "id"):
            continue
        ov, nv = o.get(k), n.get(k)
        path = f"{prefix}.{k}" if prefix else str(k)
        if isinstance(ov, dict) and isinstance(nv, dict):
            _diff_dict(ov, nv, path, changes)
        elif _canon(ov) != _canon(nv):
            changes.append((path, ov, nv))


def diff_snapshots(old, new, types_ok, currency):
    types_ok = set(types_ok or ())
    old, new = old or {}, new or {}
    out = []
    for key in sorted(set(old) | set(new)):
        o, n = old.get(key), new.get(key)
        ref = o or n
        otype = ref.get("type")
        if otype not in types_ok:
            continue
        oid = ref.get("id")
        if o is None:
            out.append(_rec("settings_changed", "info", otype, oid, n.get("name") or "",
                            "новый среди активных", "в прошлом снимке объекта не было"))
            continue
        if n is None:
            out.append(_rec("settings_changed", "warn", otype, oid, o.get("name") or "",
                            "больше не среди активных", "объект активен в прошлом снимке"))
            continue
        changes = []
        _diff_dict(o, n, "", changes)
        for path, ov, nv in changes:
            fact = f"{path}: было {_fmt_val(ov, path, currency)}, стало {_fmt_val(nv, path, currency)}"
            out.append(_rec("settings_changed", "warn", otype, oid, n.get("name") or "",
                            fact, "совпадает со снимком предыдущего запуска"))
    return out


# ---------- сводка ----------

def run_all(b, etalons):
    b = b or {}
    recs = []
    recs += check_advantage(b)
    recs += check_outside(b, etalons)
    recs += check_enhancements(b)
    recs += check_placements(b, etalons)
    recs += check_pixel(b)
    recs += check_spend_change(b)
    recs += check_no_impressions(b)
    recs += check_empty_adsets(b)
    recs += check_disapproved(b)
    recs += check_issues(b)
    recs += check_frequency(b)
    return sorted(recs, key=lambda r: RANK[r["severity"]])
