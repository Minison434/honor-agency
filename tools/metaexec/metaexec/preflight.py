"""Предполётная проверка группы и её объявлений. Только чтение: GET, никакого POST.

Результат каждой проверки: ok / error / unchecked. Любой неожиданный формат
или ошибка GET даёт unchecked (или error), но никогда не ok.
"""

from datetime import timedelta
from urllib.parse import parse_qs, urlparse

from metaexec import names as N
from metaexec.errors import Refusal
from metaexec.graph import GraphError

OK = "ok"
ERROR = "error"
UNCHECKED = "unchecked"

RESULT_TEXT = {OK: "ок", ERROR: "ошибка", UNCHECKED: "не проверено"}

DEFAULT_UTM = ["utm_source", "utm_medium", "utm_campaign"]

# Тип события пикселя -> имя события в /{pixel}/stats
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

ADSET_FIELDS = ("id,account_id,name,effective_status,targeting,"
                "optimization_goal,promoted_object")
ADS_FIELDS = ("id,name,effective_status,creative{object_story_spec,asset_feed_spec,"
              "link_url,url_tags,degrees_of_freedom_spec,contextual_multi_ads,"
              "object_story_id}")

INTEREST_KEYS = ("interests", "behaviors", "work_positions", "work_employers",
                 "industries", "life_events", "education_majors", "family_statuses")
GEO_EXTRA_KEYS = ("cities", "regions", "zips", "custom_locations", "country_groups",
                  "geo_markets", "places")
AD_OK_STATUS = ("ACTIVE", "PAUSED", "ADSET_PAUSED", "CAMPAIGN_PAUSED")
AD_BAD_STATUS = ("DISAPPROVED", "WITH_ISSUES")
DAYS = 3
STORY_NOTE = "ссылка самого поста не читается (object_story_id), link_url её не заменяет"

LINK_KEYS = ("link", "link_url", "website_url", "url", "app_link", "deeplink_url")
IMAGE_KEYS = ("image_url", "picture", "thumbnail_url")
OSS_KEYS = ("page_id", "instagram_user_id", "instagram_actor_id", "link_data",
            "video_data", "template_data", "photo_data", "text_data")
TARGETING_KEYS = ("geo_locations", "excluded_geo_locations", "age_min", "age_max",
                  "age_range", "genders", "publisher_platforms", "facebook_positions",
                  "instagram_positions", "messenger_positions",
                  "audience_network_positions", "threads_positions", "device_platforms",
                  "locales", "targeting_automation", "targeting_optimization",
                  "targeting_relaxation_types", "custom_audiences",
                  "excluded_custom_audiences", "exclusions", "flexible_spec",
                  "brand_safety_content_filter_levels", "user_os", "user_device",
                  "wireless_carrier") + INTEREST_KEYS
PLATFORMS = ("facebook", "instagram", "messenger", "audience_network", "threads")
ENROLL_VALUES = ("OPT_IN", "OPT_OUT")


class _Bad(Exception):
    """Неожиданный формат данных: проверка становится unchecked."""


def _row(obj, check, result, detail):
    return {"object": obj, "check": check, "result": result, "detail": detail}


def _is_int(value):
    return isinstance(value, int) and not isinstance(value, bool)


def _digits(text):
    return isinstance(text, str) and text.isdigit()


def _ad_label(ad):
    return "ad {} {}".format(ad.get("id"), ad.get("name"))


def _names(value, where):
    """Имена из списка объектов {name: ...}. Не список/не объект → _Bad."""
    if not isinstance(value, list):
        raise _Bad("{}: не список".format(where))
    out = []
    for item in value:
        if not isinstance(item, dict) or not isinstance(item.get("name"), str):
            raise _Bad("{}: элемент без имени".format(where))
        out.append(item["name"])
    return out


# --- ссылки и UTM ---

def _edge_junk(ch):
    return ch.isspace() or N.bad_chars(ch)


def _strip_edges(s):
    """Срезает пробелы, управляющие и невидимые символы по краям строки."""
    i, j = 0, len(s)
    while i < j and _edge_junk(s[i]):
        i += 1
    while j > i and _edge_junk(s[j - 1]):
        j -= 1
    return s[i:j]


def _walk(node, out, reasons, photo=False):
    """Рекурсивно собирает ссылки: значения LINK_KEYS и любые строки, начинающиеся с http.
    Картинки (IMAGE_KEYS и url прямо в photo_data) пропускаются.
    Нестроковое значение ключа ссылки → причина unchecked."""
    if isinstance(node, dict):
        for key, val in node.items():
            if key in IMAGE_KEYS or (photo and key == "url"):
                continue
            if key in LINK_KEYS and val is not None and val != "":
                if isinstance(val, str):
                    out.append(val)
                else:
                    reasons.append("ссылка «{}» неожиданного типа {}".format(
                        key, type(val).__name__))
                    _walk(val, out, reasons)
                continue
            _walk(val, out, reasons, photo=(key == "photo_data"))
    elif isinstance(node, list):
        for item in node:
            _walk(item, out, reasons)
    elif isinstance(node, str):
        if _strip_edges(node)[:4].lower() == "http":
            out.append(node)


def _collect_links(creative):
    """Все ссылки объявления и причины, почему сбор неполный. Не объект → _Bad."""
    if not isinstance(creative, dict):
        raise _Bad("creative: не объект")
    links, reasons = [], []
    oss = creative.get("object_story_spec")
    afs = creative.get("asset_feed_spec")
    if oss is None and afs is None:
        reasons.append("нет object_story_spec и asset_feed_spec")
    if oss is not None:
        if not isinstance(oss, dict):
            raise _Bad("object_story_spec: не объект")
        for key in oss:
            if key not in OSS_KEYS:
                reasons.append("неизвестный ключ object_story_spec: {}".format(key))
        _walk(oss, links, reasons)
    if afs is not None:
        if not isinstance(afs, dict):
            raise _Bad("asset_feed_spec: не объект")
        _walk(afs, links, reasons)
    _walk({"link_url": creative.get("link_url")}, links, reasons)
    return links, reasons


def _utm_names(expect):
    utm = expect.get("utm")
    if utm is None:
        return list(DEFAULT_UTM)
    return list(utm)


def _netloc(link):
    rest = link.split("://", 1)[1] if "://" in link else link
    return rest.split("/", 1)[0].split("?", 1)[0].split("#", 1)[0]


def _suspicious(link):
    """Причина, по которой ссылку нельзя разобрать однозначно, иначе None."""
    if "\\" in link:
        return "обратный слэш"
    if not link.isascii():
        return "не-ASCII символ"
    if any(ord(c) < 33 or ord(c) == 127 for c in link):
        return "пробел или управляющий символ"
    netloc = _netloc(link)
    if "@" in netloc:
        return "@ в адресе сервера"
    if "%" in netloc:
        return "% в адресе сервера"
    return None


def _unsafe_path(path):
    """Сегмент «..» или «%2e»/«%2f» (без учёта регистра) в пути."""
    for seg in path.split("/"):
        low = seg.lower()
        if seg == ".." or "%2e" in low or "%2f" in low:
            return True
    return False


def _link_verdict(link, domain, path):
    """None = ссылка в порядке; иначе (ERROR|UNCHECKED, пояснение)."""
    try:
        parsed = urlparse(_strip_edges(link))
        host = parsed.hostname
    except ValueError:
        return (ERROR, "ссылка не разбирается")
    problems = []
    if parsed.scheme.lower() not in ("http", "https"):
        problems.append("схема не http/https")
    if host is None or host not in (domain, "www." + domain):
        problems.append("домен {} не {}".format(host or "не определён", domain))
    if path is not None:
        base = path.rstrip("/")
        p = parsed.path
        if not (p == base or p.startswith(base + "/")):
            problems.append("путь «{}» не начинается с «{}»".format(p, path))
    if problems:
        return (ERROR, "; ".join(problems))
    if _unsafe_path(parsed.path):
        return (UNCHECKED, "в пути сегмент «..» или %2e/%2f")
    why = _suspicious(link)
    if why:
        return (UNCHECKED, why)
    return None


def _check_ad_links(ad, expect):
    """Проверки 1 (ссылка) и 2 (UTM) для одного объявления."""
    creative = ad.get("creative")
    rows = []
    try:
        links, reasons = _collect_links(creative)
    except _Bad as e:
        rows.append(("ссылка", UNCHECKED, str(e)))
        rows.append(("UTM", UNCHECKED, str(e)))
        return rows
    if not links:
        why = "; ".join(["ссылок нет"] + reasons)
        rows.append(("ссылка", UNCHECKED, why))
        rows.append(("UTM", UNCHECKED, why))
        return rows

    listing = ", ".join(links)
    story = creative.get("object_story_id") or creative.get("effective_object_story_id")
    errors, unchecked = [], list(reasons)
    domain = expect.get("domain")
    path = expect.get("path")
    if not isinstance(domain, str) or not domain:
        unchecked.append("нет ожидаемого домена в конфиге")
    elif path is not None and not isinstance(path, str):
        unchecked.append("preflight.path: не строка")
    else:
        domain = domain.lower()
        for link in links:
            verdict = _link_verdict(link, domain, path)
            if verdict is None:
                continue
            kind, msg = verdict
            if kind == ERROR:
                errors.append("{}: {}".format(link, msg))
            else:
                unchecked.append("{}: {}".format(link, msg))
    if errors:
        rows.append(("ссылка", ERROR, "; ".join(errors)))
    elif story:
        unchecked.insert(0, STORY_NOTE)
        rows.append(("ссылка", UNCHECKED, "; ".join(unchecked) + "; ссылки: " + listing))
    elif unchecked:
        rows.append(("ссылка", UNCHECKED, "; ".join(unchecked) + "; ссылки: " + listing))
    else:
        rows.append(("ссылка", OK, "все ссылки: " + listing))

    utm = _utm_names(expect)
    if not utm:
        rows.append(("UTM", UNCHECKED, "в конфиге пустой список utm"))
        return rows
    tags = creative.get("url_tags") if isinstance(creative, dict) else None
    if tags is not None and not isinstance(tags, str):
        rows.append(("UTM", UNCHECKED, "url_tags: не строка"))
        return rows
    tag_q = parse_qs(tags or "", keep_blank_values=True)
    missing_all = []
    for link in links:
        q = parse_qs(urlparse(link).query, keep_blank_values=True)
        for name in utm:
            in_link = any(v.strip() for v in q.get(name, []))
            in_tags = any(v.strip() for v in tag_q.get(name, []))
            if not (in_link or in_tags):
                missing_all.append("{} нет в {}".format(name, link))
    if missing_all:
        rows.append(("UTM", ERROR, "; ".join(missing_all)))
    elif story:
        rows.append(("UTM", UNCHECKED, STORY_NOTE))
    elif reasons:
        rows.append(("UTM", UNCHECKED, "ссылки собраны не полностью: " + "; ".join(reasons)))
    else:
        rows.append(("UTM", OK, "есть: " + ", ".join(utm)))
    return rows


def _check_ad_enhancements(ad):
    creative = ad.get("creative")
    if not isinstance(creative, dict):
        return _row(None, "автоулучшения", UNCHECKED, "creative не объект")
    dof = creative.get("degrees_of_freedom_spec")
    cfs = dof.get("creative_features_spec") if isinstance(dof, dict) else None
    cma = creative.get("contextual_multi_ads")
    opt_in, unknown = [], []
    if isinstance(cfs, dict):
        if not cfs:
            unknown.append("creative_features_spec пустой")
        for name, val in cfs.items():
            status = val.get("enroll_status") if isinstance(val, dict) else None
            if status == "OPT_IN":
                opt_in.append(name)
            elif status not in ENROLL_VALUES:
                unknown.append("{}: статус {!r}".format(name, status))
    else:
        unknown.append("creative_features_spec отсутствует или не объект")
    if isinstance(cma, dict):
        status = cma.get("enroll_status")
        if status == "OPT_IN":
            opt_in.append("contextual_multi_ads")
        elif status not in ENROLL_VALUES:
            unknown.append("contextual_multi_ads: статус {!r}".format(status))
    else:
        unknown.append("contextual_multi_ads отсутствует или не объект")
    if opt_in:
        return ("автоулучшения", ERROR, "включены: " + ", ".join(opt_in))
    if unknown:
        return ("автоулучшения", UNCHECKED, "нет данных: " + "; ".join(unknown))
    return ("автоулучшения", OK, "все автоулучшения OPT_OUT")


def _check_ad_status(ad):
    st = ad.get("effective_status")
    if st in AD_BAD_STATUS:
        return ("статус объявления", ERROR, "статус {}".format(st))
    if st in AD_OK_STATUS:
        return ("статус объявления", OK, "статус {}".format(st))
    return ("статус объявления", UNCHECKED, "статус {}".format(st))


def _ad_rows(ad, expect):
    label = _ad_label(ad)
    rows = [_row(label, check, res, det) for check, res, det in _check_ad_links(ad, expect)]
    rows.append(_row(label, *_check_ad_enhancements(ad)))
    rows.append(_row(label, *_check_ad_status(ad)))
    return rows


# --- группа ---

def _check_an(targeting):
    if "publisher_platforms" not in targeting:
        return ("Audience Network", ERROR,
                "publisher_platforms не задан: автоплейсмент включает Audience Network")
    pp = targeting["publisher_platforms"]
    if not isinstance(pp, list):
        return ("Audience Network", UNCHECKED, "publisher_platforms: не список")
    if "audience_network" in pp:
        return ("Audience Network", ERROR, "включён: " + ", ".join(str(p) for p in pp))
    if not pp:
        return ("Audience Network", UNCHECKED, "publisher_platforms пустой")
    unknown = [str(p) for p in pp if p not in PLATFORMS]
    if unknown:
        return ("Audience Network", UNCHECKED, "неизвестные площадки: " + ", ".join(unknown))
    return ("Audience Network", OK, "площадки: " + ", ".join(pp))


def _collect_names(value):
    """Все строки name во вложенных объектах (для неизвестных ключей таргетинга)."""
    out = []
    if isinstance(value, dict):
        for key, val in value.items():
            if key == "name" and isinstance(val, str):
                out.append(val)
            else:
                out += _collect_names(val)
    elif isinstance(value, list):
        for item in value:
            out += _collect_names(item)
    return out


def _interest_names(targeting):
    """Возвращает (имена интересов, неизвестные ключи). Битый формат → _Bad."""
    names, unknown = [], []
    flex = targeting.get("flexible_spec")
    if flex is not None:
        if not isinstance(flex, list):
            raise _Bad("flexible_spec: не список")
        for block in flex:
            if not isinstance(block, dict):
                raise _Bad("flexible_spec: элемент не объект")
            for key, val in block.items():
                if key in INTEREST_KEYS:
                    names += _names(val, "flexible_spec." + key)
                else:
                    unknown.append("flexible_spec." + key)
                    names += _collect_names(val)
    for key, val in targeting.items():
        if key in INTEREST_KEYS:
            names += _names(val, key)
        elif key not in TARGETING_KEYS:
            unknown.append(key)
            names += _collect_names(val)
    return names, unknown


def _check_interests(targeting, expect):
    try:
        names, unknown = _interest_names(targeting)
    except _Bad as e:
        return ("интересы", UNCHECKED, "неожиданный формат: " + str(e))
    raw_banned = expect.get("banned_interests") or []
    if not isinstance(raw_banned, list) or not all(isinstance(b, str) for b in raw_banned):
        return ("интересы", UNCHECKED, "banned_interests: неожиданный формат")
    banned = [b.strip() for b in raw_banned if b.strip()]
    listing = ", ".join(names)
    hits = []
    for name in names:
        for word in banned:
            if word.casefold() in name.casefold():
                hits.append("«{}» содержит «{}»".format(name, word))
    if hits:
        return ("интересы", ERROR, "; ".join(hits) + "; все интересы: " + listing)
    if unknown:
        return ("интересы", UNCHECKED,
                "неизвестные ключи таргетинга: " + ", ".join(unknown)
                + "; интересы: " + (listing or "нет"))
    if not names:
        if banned:
            return ("интересы", OK, "интересов нет")
        return ("интересы", UNCHECKED, "интересов нет, запрещённый список не задан")
    if not banned:
        return ("интересы", UNCHECKED,
                "запрещённый список не задан в конфиге; интересы: " + listing)
    return ("интересы", OK, "интересы: " + listing)


def _check_pixel(adset, expect):
    po = adset.get("promoted_object")
    if not isinstance(po, dict):
        return ("пиксель и событие", ERROR, "promoted_object не задан")
    pid = po.get("pixel_id")
    cet = po.get("custom_event_type")
    if not pid or not cet:
        return ("пиксель и событие", ERROR,
                "pixel_id={} custom_event_type={}: оба обязательны".format(pid, cet))
    want_pid = expect.get("pixel_id") or None
    want_ev = expect.get("event") or None
    if want_pid is not None and str(pid) != str(want_pid):
        return ("пиксель и событие", ERROR,
                "пиксель {} не совпадает с ожидаемым {}".format(pid, want_pid))
    if want_ev is not None and cet != want_ev:
        return ("пиксель и событие", ERROR,
                "событие {} не совпадает с ожидаемым {}".format(cet, want_ev))
    if want_pid is None and want_ev is None:
        return ("пиксель и событие", UNCHECKED,
                "ожидания нет; пиксель {}, событие {}".format(pid, cet))
    if want_pid is None or want_ev is None:
        return ("пиксель и событие", UNCHECKED,
                "ожидание задано не полностью (нужны pixel_id и event); пиксель {}, событие {}"
                .format(pid, cet))
    return ("пиксель и событие", OK, "пиксель {}, событие {}".format(pid, cet))


def _count_events(items, name):
    """Сумма count по имени события. items — элементы из get_all: либо страницы
    с data[], либо сами записи {value, count}. Битый формат → _Bad."""
    total = 0
    for item in items:
        if not isinstance(item, dict):
            raise _Bad("элемент статистики не объект")
        records = item.get("data") if "data" in item else [item]
        if not isinstance(records, list):
            raise _Bad("data не список")
        for rec in records:
            if not isinstance(rec, dict) or not isinstance(rec.get("value"), str):
                raise _Bad("запись статистики без value")
            try:
                n = int(float(rec.get("count")))
            except (TypeError, ValueError):
                raise _Bad("count не число") from None
            if rec["value"] == name:
                total += n
    return total


def _check_events_3d(graph, adset, now):
    po = adset.get("promoted_object") or {}
    pid = po.get("pixel_id") if isinstance(po, dict) else None
    cet = po.get("custom_event_type") if isinstance(po, dict) else None
    if not pid or not cet:
        return ("событие за 3 дня", UNCHECKED, "нет пикселя или события в группе")
    if cet not in PIXEL_EVENTS:
        return ("событие за 3 дня", UNCHECKED, "неизвестный тип события {}".format(cet))
    if not _digits(str(pid)):
        return ("событие за 3 дня", UNCHECKED, "pixel_id не из цифр")
    name = PIXEL_EVENTS[cet]
    since = int((now - timedelta(days=DAYS)).timestamp())
    try:
        items = graph.get_all("{}/stats".format(pid),
                              {"aggregation": "event", "start_time": since})
        total = _count_events(items, name)
    except GraphError as e:
        return ("событие за 3 дня", UNCHECKED, "ошибка GET: " + str(e))
    except _Bad as e:
        return ("событие за 3 дня", UNCHECKED, "битый формат статистики: " + str(e))
    if total > 0:
        return ("событие за 3 дня", OK, "{} за {} дня: {}".format(name, DAYS, total))
    return ("событие за 3 дня", ERROR, "{} за {} дня: 0".format(name, DAYS))


def _check_expansion(targeting):
    auto = targeting.get("targeting_automation")
    adv = auto.get("advantage_audience") if isinstance(auto, dict) else None
    errors = []
    if targeting.get("targeting_optimization") == "expansion_all":
        errors.append("targeting_optimization = expansion_all")
    relax = targeting.get("targeting_relaxation_types")
    if isinstance(relax, dict):
        on = [k for k, v in relax.items() if _is_int(v) and v == 1]
        if on:
            errors.append("targeting_relaxation_types: " + ", ".join(on))
    if _is_int(adv) and adv == 1:
        errors.append("advantage_audience = 1")
    if errors:
        return ("расширение аудитории", ERROR, "; ".join(errors))
    if adv is None:
        return ("расширение аудитории", UNCHECKED, "advantage_audience отсутствует")
    if _is_int(adv) and adv == 0:
        return ("расширение аудитории", OK, "advantage_audience = 0")
    return ("расширение аудитории", UNCHECKED, "advantage_audience неожиданный: {!r}".format(adv))


def _check_age(targeting, expect):
    have = {k: targeting.get(k) for k in ("age_min", "age_max")}
    fact = "факт: min {}, max {}".format(have["age_min"], have["age_max"])
    want = {k: expect[k] for k in ("age_min", "age_max") if k in expect}
    if not want:
        return ("возраст", UNCHECKED, "ожидания нет; " + fact)
    bad = ["{} = {}, ожидалось {}".format(k, have[k], v)
           for k, v in want.items() if have[k] != v]
    if bad:
        return ("возраст", ERROR, "; ".join(bad) + "; " + fact)
    return ("возраст", OK, fact)


def _check_gender(targeting, expect):
    if "genders" not in expect:
        g = targeting.get("genders")
        return ("пол", UNCHECKED, "ожидания нет; факт: {}".format(g if g else "все"))
    raw = targeting.get("genders")
    if raw is None or raw == []:
        got = frozenset()
    elif isinstance(raw, list) and all(_is_int(x) and x in (1, 2) for x in raw):
        got = frozenset(raw)
    else:
        return ("пол", UNCHECKED, "genders неожиданный: {!r}".format(raw))
    want = frozenset(expect["genders"]) if expect["genders"] else frozenset()
    # пустой список = все; {1,2} тоже = все
    if got == frozenset({1, 2}):
        got = frozenset()
    if want == frozenset({1, 2}):
        want = frozenset()
    if got != want:
        return ("пол", ERROR, "факт: {}, ожидалось: {}".format(
            sorted(got) or "все", sorted(want) or "все"))
    return ("пол", OK, "факт: {}".format(sorted(got) or "все"))


def _check_geo(targeting, expect):
    geo = targeting.get("geo_locations")
    if not isinstance(geo, dict):
        return ("гео", UNCHECKED, "geo_locations не объект")
    countries = geo.get("countries")
    fact = "факт: страны {}".format(countries)
    if "countries" not in expect:
        return ("гео", UNCHECKED, "ожидания нет; " + fact)
    if not isinstance(countries, list) or not all(isinstance(c, str) for c in countries):
        return ("гео", UNCHECKED, "countries неожиданный: {!r}".format(countries))
    extra = [k for k, v in geo.items()
             if k not in ("countries", "location_types") and v]
    if extra:
        return ("гео", ERROR, "лишние гео-ключи: " + ", ".join(sorted(extra)) + "; " + fact)
    want = set(expect["countries"])
    if set(countries) != want:
        return ("гео", ERROR, "{}; ожидалось {}".format(fact, sorted(want)))
    return ("гео", OK, fact)


def _group_rows(adset, expect, graph, now):
    label = "adset {} {}".format(adset.get("id"), adset.get("name"))
    targeting = adset.get("targeting")
    rows = []
    if not isinstance(targeting, dict):
        for check in ("Audience Network", "интересы", "расширение аудитории",
                      "возраст", "пол", "гео"):
            rows.append(_row(label, check, UNCHECKED, "targeting не объект"))
    else:
        rows.append(_row(label, *_check_an(targeting)))
        rows.append(_row(label, *_check_interests(targeting, expect)))
        rows.append(_row(label, *_check_expansion(targeting)))
        rows.append(_row(label, *_check_age(targeting, expect)))
        rows.append(_row(label, *_check_gender(targeting, expect)))
        rows.append(_row(label, *_check_geo(targeting, expect)))
    rows.append(_row(label, *_check_pixel(adset, expect)))
    rows.append(_row(label, *_check_events_3d(graph, adset, now)))
    return rows


def _account_digits(client_cfg):
    acc = client_cfg.get("account") if isinstance(client_cfg, dict) else None
    if not isinstance(acc, str):
        raise Refusal("клиент без account")
    return acc[4:] if acc.startswith("act_") else acc


def run_preflight(graph, client_cfg, expect, adset_id, now):
    """Проверяет группу и её объявления. Возвращает список строк (см. _row)."""
    if not _digits(str(adset_id)):
        raise Refusal("adset_id должен состоять из цифр")
    if not isinstance(expect, dict):
        expect = {}
    want_acc = _account_digits(client_cfg)

    try:
        adset = graph.get(str(adset_id), {"fields": ADSET_FIELDS})
    except GraphError as e:
        return [_row("adset {}".format(adset_id), "группа", UNCHECKED,
                     "ошибка GET: {}".format(e))]
    if not isinstance(adset, dict):
        return [_row("adset {}".format(adset_id), "группа", UNCHECKED,
                     "неожиданный ответ")]
    if str(adset.get("account_id")) != want_acc:
        raise Refusal("группа {} из кабинета {}, ожидался {}".format(
            adset_id, adset.get("account_id"), want_acc))

    rows = _group_rows(adset, expect, graph, now)
    label = "adset {} {}".format(adset.get("id"), adset.get("name"))
    try:
        ads = graph.get_all("{}/ads".format(str(adset_id)), {"fields": ADS_FIELDS})
    except GraphError as e:
        rows.append(_row(label, "объявления", UNCHECKED, "ошибка GET: {}".format(e)))
        return rows
    if not isinstance(ads, list):
        rows.append(_row(label, "объявления", UNCHECKED, "неожиданный ответ"))
        return rows
    if not ads:
        rows.append(_row(label, "объявления", ERROR, "объявлений нет"))
        return rows
    for ad in ads:
        if not isinstance(ad, dict):
            rows.append(_row(label, "объявления", UNCHECKED, "элемент не объект"))
            continue
        rows.extend(_ad_rows(ad, expect))
    return rows


def format_table(rows):
    header = ("объект", "проверка", "результат", "пояснение")
    body = [(str(r["object"]), str(r["check"]), RESULT_TEXT.get(r["result"], "не проверено"),
             str(r["detail"])) for r in rows]
    if not body:
        return "проверок нет"
    widths = [max(len(x[i]) for x in [header] + body) for i in range(3)]

    def line(cells):
        return " | ".join(cells[i].ljust(widths[i]) for i in range(3)) + " | " + cells[3]

    out = [line(header), "-+-".join("-" * w for w in widths) + "-+-" + "-" * 10]
    out += [line(c) for c in body]
    return "\n".join(out)


ENH_CHECK = "автоулучшения"
ENH_ON_PREFIX = "включены: "


def enhancements_block(rows):
    """Блок «Автоулучшения: выключить вручную» после таблицы. Пусто, если включённых и непроверенных нет."""
    enh = [r for r in rows if r["check"] == ENH_CHECK]
    on = [r for r in enh if r["result"] == ERROR]
    unknown = [r for r in enh if r["result"] == UNCHECKED]
    out = []
    if on:
        out.append("Автоулучшения: выключить вручную (названия из API)")
        for r in on:
            keys = str(r["detail"])
            if keys.startswith(ENH_ON_PREFIX):
                keys = keys[len(ENH_ON_PREFIX):]
            out.append("{}: {}".format(r["object"], keys))
    if unknown:
        if out:
            out.append("")
        out.append("Проверить вручную (данных нет)")
        for r in unknown:
            out.append("{}: {}".format(r["object"], r["detail"]))
    return "\n".join(out)


def exit_code(rows):
    if not rows:
        return 2
    results = {r["result"] for r in rows}
    if ERROR in results:
        return 1
    if UNCHECKED in results:
        return 2
    return 0
