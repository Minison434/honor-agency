"""Ручной план и сверка правок, которые инструмент в Meta не пишет: targeting и enhancements_off.

Инструмент только читает Meta (GET). Правку вносит человек в Ads Manager по инструкции из plan,
затем manual check сверяет живое состояние с планом. Откат такой правки тоже руками.
События журнала: manual_plan, manual_match, manual_review, manual_closed, manual_back.
"""

from collections import Counter
from datetime import datetime, timedelta

from metaexec import fixes as X
from metaexec import names as N
from metaexec.approval import Denied, Unavailable
from metaexec.config import access_expired, get_client
from metaexec.errors import Refusal
from metaexec.executor import (AGE_EXPANSION_MSG, REASON_MAX, _check_now, _default_clock,
                               _need_ids, _protected_set, _read, _record, _snap, is_manual)

EVENTS = ("manual_plan", "manual_match", "manual_review", "manual_closed", "manual_back")
STATE_EVENTS = ("manual_match", "manual_review", "manual_closed", "manual_back")
ENH_FIELDS = ("id,account_id,name,adset_id,"
              "creative{id,degrees_of_freedom_spec,contextual_multi_ads}")
SETTING_KEYS = ("status", "daily_budget", "lifetime_budget", "start_time", "end_time",
                "adset_schedule", "optimization_goal")
SETTING_FIELDS = ",".join(SETTING_KEYS)
NO_SETTINGS = "настройки на момент плана не записаны"
GEO_LISTS = ("cities", "regions")
ID_KEYS = ("interests", "behaviors")
AUD_KEYS = ("custom_audiences", "excluded_custom_audiences", "exclusions")
CMA = "contextual_multi_ads"
WAIT, REVIEW, MATCH, CLOSED, BACK = "ЖДЁТ", "РАЗБОР", "СОВПАЛО", "ЗАКРЫТО", "ВОЗВРАЩЕНО"
STATE_OF = {None: WAIT, "manual_review": REVIEW, "manual_match": MATCH,
            "manual_closed": CLOSED, "manual_back": BACK}
ALARM = "ТРЕВОГА: группа {} — в Meta advantage_audience=1, в плане он не 1; выключите в Ads Manager"
UNDONE = "ещё не сделано"
NO_DATA = "данных нет — проверьте глазами"
NAME_NOTE_RU = "название в интерфейсе может отличаться"
NAME_NOTE_UK = "назва в інтерфейсі може відрізнятися"
WARN_TARGETING = "ВНИМАНИЕ: правка targeting может сбросить обучение группы"


# ---------- помощники ----------

def _is_one(value):
    return value == "1" or (isinstance(value, int) and not isinstance(value, bool) and value == 1)


def _adv_value(targeting):
    auto = targeting.get("targeting_automation") if isinstance(targeting, dict) else None
    return auto.get("advantage_audience") if isinstance(auto, dict) else None


def _adv_audience_off(act):
    """audience_expansion_off с ключом advantage_audience в from (1 или null)."""
    if act["type"] != "audience_expansion_off" or not isinstance(act.get("from"), dict):
        return False
    return "advantage_audience" in act["from"]


def _enh_included(creative):
    """Включённые улучшения: ключи creative_features_spec с OPT_IN и contextual_multi_ads при OPT_IN."""
    out = []
    dof = creative.get("degrees_of_freedom_spec") if isinstance(creative, dict) else None
    cfs = dof.get("creative_features_spec") if isinstance(dof, dict) else None
    for key, val in (cfs or {}).items():
        if isinstance(val, dict) and val.get("enroll_status") == "OPT_IN":
            out.append(key)
    cma = creative.get(CMA) if isinstance(creative, dict) else None
    if isinstance(cma, dict) and cma.get("enroll_status") == "OPT_IN":
        out.append(CMA)
    return sorted(out)


def _enh_off_ok(creative, keys, included):
    """Совпало: для каждого ключа из плана явный OPT_OUT, ни одного OPT_IN, creative_features_spec непуст."""
    dof = creative.get("degrees_of_freedom_spec") if isinstance(creative, dict) else None
    cfs = dof.get("creative_features_spec") if isinstance(dof, dict) else None
    if not isinstance(cfs, dict) or not cfs or included:
        return False
    for key in keys:
        if key == CMA:
            val = creative.get(CMA)
        else:
            val = cfs.get(key)
        if not isinstance(val, dict) or val.get("enroll_status") != "OPT_OUT":
            return False
    return True


def _read_ad(graph, account, oid, strict):
    ad = _read(graph.get, oid, {"fields": ENH_FIELDS})
    if not isinstance(ad, dict) or str(ad.get("id")) != oid:
        if strict:
            raise Refusal("объявление {} не вернулось из Graph".format(oid))
        return {}
    if str(ad.get("account_id")) != account[len("act_"):]:
        raise Refusal("объявление {} не принадлежит кабинету {}".format(oid, account))
    creative = ad.get("creative")
    if strict and not isinstance(creative, dict):
        raise Refusal("объявление {}: нет creative в ответе Graph".format(oid))
    return ad


def _state(rs):
    """Состояние по записям одного action_id: ЖДЁТ, РАЗБОР, СОВПАЛО, ЗАКРЫТО, ВОЗВРАЩЕНО."""
    plans = [i for i, r in enumerate(rs) if r.get("event") == "manual_plan"]
    if not plans:
        return None
    last = None
    for r in rs[plans[0] + 1:]:
        if r.get("event") in STATE_EVENTS:
            last = r.get("event")
    return STATE_OF[last]


def _plan_rec(rs):
    return next((r for r in rs if r.get("event") == "manual_plan"), None)


def _open_plans(recs):
    """action_id -> object_id незакрытых manual-планов (состояние ЖДЁТ или РАЗБОР)."""
    by = {}
    for r in recs:
        if r.get("event") in EVENTS and r.get("action_id"):
            by.setdefault(r["action_id"], []).append(r)
    out = {}
    for aid, rs in by.items():
        if _state(rs) in (WAIT, REVIEW):
            out[aid] = _plan_rec(rs).get("object_id")
    return out


def _base(plan_rec):
    keys = ("action_id", "proposal", "hash", "client", "account", "author", "accepted_by", "type")
    return {k: plan_rec.get(k) for k in keys}


def _append(journal, now, base, event, kind, oid, before, request, after, note="", response=None):
    journal.append(_record(base, now, event, kind, oid, before, request, response, after, note))


def _changed_keys(before, expected):
    return {k for k in set(before) | set(expected)
            if X.canon(before.get(k)) != X.canon(expected.get(k))}


def _review_out(out, aid, before, expected, live):
    out("РАЗБОР {}:".format(aid))
    out("before: {}".format(X.canon(before)))
    out("expected: {}".format(X.canon(expected)))
    out("сейчас: {}".format(X.canon(live)))
    keys = _changed_keys(before, expected)
    target_ok = isinstance(live, dict) and all(
        X.same(expected.get(k), live.get(k)) for k in keys)
    out("целевая часть совпала: {}".format("да" if target_ok else "нет"))
    others = [line for line in X.diff(expected, live)
              if line.split(":", 1)[0].split(".", 1)[0] not in keys]
    out("остальные отличия:")
    for line in others or ["нет"]:
        out("  " + line)


def _close_reason(reason):
    if not isinstance(reason, str):
        raise Refusal("manual check --close: нужен --reason")
    text = reason.strip()
    if not text:
        raise Refusal("manual check --close: --reason пустой")
    if len(text) > REASON_MAX:
        raise Refusal("manual check --close: --reason длиннее {} символов".format(REASON_MAX))
    if N.bad_chars(text):
        raise Refusal("manual check --close: в --reason запрещённые символы")
    return text


def _settings(graph, group):
    """Настройки группы: для before['settings'] при плане и для сверки при check."""
    snap = _read(graph.get, group, {"fields": SETTING_FIELDS})
    if not isinstance(snap, dict):
        raise Refusal("группа {} не вернулась из Graph (настройки)".format(group))
    return {k: snap.get(k) for k in SETTING_KEYS}


def _shown(value):
    if value is None:
        return "нет"
    if isinstance(value, (dict, list)):
        return X.canon(value)
    return str(value)


def _settings_now(plan_rec, graph, group):
    """None: в плане настройки не записаны; иначе список отличий от плана (пустой = как в плане)."""
    saved = (plan_rec.get("before") or {}).get("settings")
    if not isinstance(saved, dict):
        return None
    now = _settings(graph, group)
    return ["{} {} -> {}".format(k, _shown(saved.get(k)), _shown(now.get(k)))
            for k in SETTING_KEYS if X.canon(saved.get(k)) != X.canon(now.get(k))]


def _changed(aid, diffs):
    return "{}: настройки совпали, но изменилось ещё: {}".format(aid, "; ".join(diffs))


def _settings_out(out, diffs):
    if diffs is None:
        out(NO_SETTINGS)
    elif diffs:
        out("настройки изменились с плана: " + "; ".join(diffs))


def _id_moves(before, ad, creative):
    """Группа или креатив объявления не те, что в плане. Пусто = совпадают (или в плане не записано)."""
    moved = []
    want_ad = before.get("adset_id")
    now_ad = ad.get("adset_id")
    if want_ad is not None and str(now_ad or "") != str(want_ad):
        moved.append("группа объявления другая: было {}, стало {}".format(
            want_ad, now_ad or "не получено"))
    want_cr = before.get("creative_id")
    now_cr = creative.get("id")
    if want_cr is not None and str(now_cr or "") != str(want_cr):
        moved.append("креатив в объявлении новый: было {}, стало {} (Ads Manager мог создать "
                     "новый при выключении улучшений); «совпало» автоматически не ставлю, "
                     "проверьте глазами".format(want_cr, now_cr or "не получено"))
    return moved


def _moved_out(out, aid, moved):
    out("РАЗБОР {}:".format(aid))
    for line in moved:
        out("  " + line)


def _id_check(recs, pid, sha):
    """id предложения занят: любая не-manual запись, либо manual_* с другим хэшем файла = отказ."""
    for r in recs:
        if r.get("proposal") != pid:
            continue
        if not is_manual(r):
            raise Refusal("предложение {}: id занят (в журнале есть {}), нужен новый id".format(
                pid, r.get("event")))
        if r.get("hash") != sha:
            raise Refusal("предложение {}: id занят manual-записями с другим хэшем файла, "
                          "нужен новый id".format(pid))


def _walk_ids(node, out):
    """interests и behaviors на любой глубине (в том числе внутри flexible_spec)."""
    if isinstance(node, dict):
        for key, val in node.items():
            if key in ID_KEYS and isinstance(val, list):
                for x in val:
                    if isinstance(x, dict) and "id" in x:
                        out.append(("id", str(x["id"]), x.get("name")))
            _walk_ids(val, out)
    elif isinstance(node, list):
        for x in node:
            _walk_ids(x, out)


def _live_items(targeting):
    """[(вид, значение, имя)]: города и регионы (key), интересы и аудитории (id) живого targeting."""
    items = []
    if not isinstance(targeting, dict):
        return items
    geo = targeting.get("geo_locations")
    if isinstance(geo, dict):
        for key in GEO_LISTS:
            for x in geo.get(key) or []:
                if isinstance(x, dict) and "key" in x:
                    items.append(("key", str(x["key"]), x.get("name")))
    _walk_ids(targeting, items)
    for key in AUD_KEYS:
        for x in targeting.get(key) or []:
            if isinstance(x, dict) and "id" in x:
                items.append(("id", str(x["id"]), x.get("name")))
    out, seen = [], set()
    for item in items:
        if (item[0], item[1]) not in seen:
            seen.add((item[0], item[1]))
            out.append(item)
    return out


def _label(item, uk):
    kind, ident, name = item
    if name:
        return "{} ({} {})".format(name, "key" if kind == "key" else "id", ident)
    word = "ключ" if kind == "key" else "id"
    if uk:
        return "ім'я не отримано, звірити {} {}".format(word, ident)
    return "имя не получено, сверить {} {}".format(word, ident)


def _labels(items, uk):
    return "; ".join(_label(i, uk) for i in items) or "нет"


def _now_block(live, uk):
    """Блок «Сейчас в группе, не менять» (для правок targeting)."""
    head = "Зараз у групі, не змінювати:" if uk else "Сейчас в группе, не менять:"
    lines = ["  - " + _label(i, uk) for i in _live_items(live)] or ["  нет"]
    return [head] + lines


# ---------- инструкция человеку ----------

def _instr(aid, act, oid, name, live=None):
    """Две инструкции: по-русски и по-украински. Пункты меню не выдуманы, описан смысл.

    live: живой targeting группы (для правок targeting): имена из Meta рядом с ключами."""
    typ = act["type"]
    frm, to = act["from"], act["to"]
    block_ru = _now_block(live, False) if live is not None else []
    block_uk = _now_block(live, True) if live is not None else []
    if typ == "enhancements_off":
        keys = ", ".join(sorted(frm))
        ru_do = "выключить улучшения креатива: {}; ключи API: {}.".format(", ".join(sorted(frm)), keys)
        uk_do = "вимкнути покращення креативу: {}; ключі API: {}.".format(", ".join(sorted(frm)), keys)
        ru_want = "включённые улучшения: {} -> пусто ([]).".format(X.canon(sorted(frm)))
        uk_want = "увімкнені покращення: {} -> порожньо ([]).".format(X.canon(sorted(frm)))
        ru_open = "Откройте Ads Manager, объявление {} «{}», режим редактирования.".format(oid, name)
        uk_open = "Відкрийте Ads Manager, оголошення {} «{}», режим редагування.".format(oid, name)
    else:
        if typ == "targeting_age":
            ru_do = "возраст: поставить {}–{} (сейчас {}–{}); ключи API: age_min, age_max.".format(
                to["age_min"], to["age_max"], frm["age_min"], frm["age_max"])
            uk_do = "вік: поставити {}–{} (зараз {}–{}); ключі API: age_min, age_max.".format(
                to["age_min"], to["age_max"], frm["age_min"], frm["age_max"])
        elif typ == "placements_exclude":
            ru_do = "площадки: оставить {} (сейчас {}); ключи API: publisher_platforms.".format(
                X.canon(to), X.canon(frm) if frm is not None else "автоматические")
            uk_do = "майданчики: залишити {} (зараз {}); ключі API: publisher_platforms.".format(
                X.canon(to), X.canon(frm) if frm is not None else "автоматичні")
        elif typ == "audience_expansion_off":
            ru_do = "расширение аудитории: выключить (ключи API: {}).".format(", ".join(sorted(frm)))
            uk_do = "розширення аудиторії: вимкнути (ключі API: {}).".format(", ".join(sorted(frm)))
        else:
            names = {str(c["key"]): c.get("name") for c in _geo_cities(live)}
            kept_keys = {str(x) for x in to["cities"]}
            rm = [("key", str(k), names.get(str(k))) for k in frm["cities"]
                  if str(k) not in kept_keys]
            kept = [("key", str(k), names.get(str(k))) for k in to["cities"]]
            ru_do = ("местоположения: страны {} -> {}, города {} -> {}; ключи API: geo_locations. "
                     "Убираемые города: {}; остающиеся города: {}.").format(
                X.canon(frm["countries"]), X.canon(to["countries"]),
                X.canon(frm["cities"]), X.canon(to["cities"]),
                _labels(rm, False), _labels(kept, False))
            uk_do = ("місцезнаходження: країни {} -> {}, міста {} -> {}; ключі API: geo_locations. "
                     "Міста, що прибираються: {}; міста, що залишаються: {}.").format(
                X.canon(frm["countries"]), X.canon(to["countries"]),
                X.canon(frm["cities"]), X.canon(to["cities"]),
                _labels(rm, True), _labels(kept, True))
        ru_want = "{} -> {}.".format(X.canon(frm), X.canon(to))
        uk_want = "{} -> {}.".format(X.canon(frm), X.canon(to))
        ru_open = "Откройте Ads Manager, группа {} «{}», режим редактирования.".format(oid, name)
        uk_open = "Відкрийте Ads Manager, група {} «{}», режим редагування.".format(oid, name)
    ru = ["--- по-русски ---", ru_open, "Что изменить: " + ru_do,
          "Должно получиться (from -> to): " + ru_want, "Больше ничего не менять."] + block_ru + [
        NAME_NOTE_RU[0].upper() + NAME_NOTE_RU[1:] + ".",
        "После этого выполните: manual check {}".format(aid)]
    uk = ["--- українською ---", uk_open, "Що змінити: " + uk_do,
          "Має вийти (from -> to): " + uk_want, "Більше нічого не змінювати."] + block_uk + [
        NAME_NOTE_UK[0].upper() + NAME_NOTE_UK[1:] + ".",
        "Після цього виконайте: manual check {}".format(aid)]
    return ru + uk


def _geo_cities(live):
    geo = live.get("geo_locations") if isinstance(live, dict) else None
    cities = geo.get("cities") if isinstance(geo, dict) else None
    return [c for c in cities or [] if isinstance(c, dict) and "key" in c]


# ---------- plan ----------

def _offline(prop, sha, cfg, journal, now):
    acts = prop["actions"]
    for n, act in enumerate(acts, 1):
        if act["type"] not in X.FIX_TYPES:
            raise Refusal("действие #{} {}: manual plan только для правок targeting и "
                          "enhancements_off; остальные действия отдельным предложением".format(
                              n, act["type"]))
        X.check_schema(act, "действие #{}".format(n))
    age = {a["object_id"] for a in acts if a["type"] == "targeting_age"}
    adv = {a["object_id"] for a in acts if _adv_audience_off(a)}
    if age & adv:
        raise Refusal(AGE_EXPANSION_MSG)
    per = Counter(a["object_id"] for a in acts if a["type"] in X.TARGETING_FIXES)
    for oid, cnt in per.items():
        if cnt > 1:
            raise Refusal("группа {}: больше одного targeting-действия в предложении; "
                          "разнесите по предложениям".format(oid))
    if journal.stopped(prop["client"]):
        raise Refusal("остановлено: есть STOP-файл")
    _id_check(journal.records(), prop["id"], sha)
    client = get_client(cfg, prop["client"])
    if prop["account"] != client["account"]:
        raise Refusal("кабинет {} не принадлежит клиенту «{}» (ожидался {})".format(
            prop["account"], prop["client"], client["account"]))
    if access_expired(prop["client"], client, now):
        raise Refusal("клиент «{}»: доступ по разовому заказу закончился {}, чтение из Meta "
                      "запрещено".format(prop["client"], client["access_until"]))
    return client


def plan(prop, sha, cfg, journal, graph_factory, now, out=print, record=False, approve=None,
         hash_given=None, clock=None):
    """План ручной правки. Без record — только GET и печать. С record — приёмка, свежий GET и
    запись manual_plan под журналом. Записи в Meta не бывает.

    clock: часы для проверки срока разового клиента после приёмки (по умолчанию от now)."""
    _check_now(now)
    if any(a.get("type") == "replace_adset" for a in prop.get("actions", []) if isinstance(a, dict)):
        raise Refusal("replace_adset: замена группы делается командой replace, не manual plan")
    clock = clock if clock is not None else _default_clock(now)
    if hash_given is not None and hash_given != sha:
        raise Refusal("--hash не совпадает с sha256 файла: файл изменён")
    client = _offline(prop, sha, cfg, journal, now)
    accepted_by = None
    if record:
        if hash_given is None:
            raise Refusal("manual plan --record: нужен --hash <sha256 файла>")
        if approve is None:
            raise Refusal("manual plan --record: нужна приёмка (--paperclip-key-file или --owner-ok)")
        try:
            accepted_by = approve(prop, sha, now)
        except (Denied, Unavailable) as err:
            raise Refusal("приёмка не пройдена: {}".format(err)) from None
    if access_expired(prop["client"], client, clock()):
        raise Refusal("клиент «{}»: доступ по разовому заказу закончился {}, чтение из Meta "
                      "запрещено".format(prop["client"], client["access_until"]))
    _need_ids(client, record)
    graph = graph_factory(False)
    account = prop["account"]
    parents = set()
    prot = _protected_set(graph, account, client, out=out, live=record, parents=parents)
    items = []
    for i, act in enumerate(prop["actions"], 1):
        aid = "{}#{}".format(prop["id"], i)
        oid = str(act["object_id"])
        where = "действие #{}".format(i)
        if oid in prot:
            raise Refusal("{}: {} {} защищён, действие запрещено".format(where, act["object"], oid))
        if oid in parents:
            raise Refusal("{}: {} {} содержит защищённый объект, действие запрещено".format(
                where, act["object"], oid))
        if act["type"] == "enhancements_off":
            ad = _read_ad(graph, account, oid, strict=True)
            included = _enh_included(ad["creative"])
            if sorted(act["from"]) != included:
                raise Refusal("{}: from не совпал с живыми включёнными улучшениями: в Meta {}, "
                              "from {}".format(where, X.canon(included),
                                               X.canon(sorted(act["from"]))))
            cid, group = ad["creative"].get("id"), ad.get("adset_id")
            if not cid:
                raise Refusal("{}: у объявления нет id креатива, план не строится".format(where))
            if not group:
                raise Refusal("{}: у объявления нет adset_id, план не строится".format(where))
            kind, live, name = "ad", ad, ad.get("name") or ""
            before = {"enhancements": included, "creative_id": str(cid),
                      "adset_id": str(group), "settings": _settings(graph, str(group))}
            expected = []
        else:
            snap = _snap(graph, account, oid, act["object"])
            live = snap.get("targeting")
            expected = X.build(act, live, snap.get("optimization_goal"), where)
            if X.same(expected, live):
                raise Refusal("{}: нечего менять, ожидаемое равно текущему".format(where))
            kind, name = act["object"], snap.get("name") or ""
            before = {"targeting": live, "settings": _settings(graph, oid)}
            for key in X.unknown_fields(live):
                out("ВНИМАНИЕ: незнакомые поля targeting (сохраняются как есть): " + key)
            out(WARN_TARGETING)
        items.append({"aid": aid, "act": act, "oid": oid, "kind": kind, "before": before,
                      "expected": expected, "name": name})
    for it in items:
        out("план {}: {} {} {}".format(it["aid"], it["act"]["type"], it["kind"], it["oid"]))
        live_t = it["before"].get("targeting")
        for line in _instr(it["aid"], it["act"], it["oid"], it["name"], live_t):
            out(line)
    if not record:
        out("предпросмотр: журнал не менялся (для записи: --record --hash ...)")
        return None
    with journal.lock():
        journal.require_initialized()
        recs = journal.records()
        _id_check(recs, prop["id"], sha)
        for it in items:
            if any(r.get("action_id") == it["aid"] and r.get("event") == "manual_plan"
                   for r in recs):
                raise Refusal("{}: manual_plan уже записан".format(it["aid"]))
            busy = [a for a, o in _open_plans(recs).items() if o == it["oid"]]
            if busy:
                raise Refusal("объект {}: незакрытый manual-план {}; закройте его: manual check "
                              "{} --close --reason ...".format(it["oid"], busy[0], busy[0]))
        for it in items:
            base = {"action_id": it["aid"], "proposal": prop["id"], "hash": sha,
                    "client": prop["client"], "account": account, "author": prop["author"],
                    "accepted_by": accepted_by, "type": it["act"]["type"]}
            _append(journal, now, base, "manual_plan", it["kind"], it["oid"], it["before"],
                    {"expected": it["expected"]}, None)
            out("записано manual_plan {}".format(it["aid"]))
    return None


# ---------- check ----------

def check(action_id, cfg, journal, graph_factory, now, out=print, back=False, close=False,
          reason=None):
    """Сверка живого состояния с планом. Возвращает код выхода: 0 или 1 (см. cli)."""
    _check_now(now)
    if back and close:
        raise Refusal("manual check: --back и --close вместе не используются")
    text = _close_reason(reason) if close else None
    with journal.lock():
        journal.require_initialized()
        rs = [r for r in journal.records()
              if r.get("action_id") == action_id and r.get("event") in EVENTS]
        state = _state(rs)
        if state is None:
            raise Refusal("manual check: нет manual_plan для {}".format(action_id))
        plan_rec = _plan_rec(rs)
        if close and state not in (WAIT, REVIEW):
            raise Refusal("manual check --close: только из ЖДЁТ или РАЗБОР; сейчас {}".format(state))
        if back and state not in (MATCH, CLOSED):
            raise Refusal("manual check --back: только из СОВПАЛО или ЗАКРЫТО; сейчас {}".format(
                state))
        key = plan_rec["client"]
        client = get_client(cfg, key)
        if plan_rec.get("account") != client["account"]:
            raise Refusal("кабинет {} не принадлежит клиенту «{}»".format(plan_rec.get("account"),
                                                                       key))
        if access_expired(key, client, now):
            raise Refusal("клиент «{}»: доступ по разовому заказу закончился {}, чтение из Meta "
                          "запрещено".format(key, client["access_until"]))
        graph = graph_factory(False)
        args = (action_id, plan_rec, state, graph, journal, now, out)
        if plan_rec.get("type") == "enhancements_off":
            return _check_enh(*args, back=back, close=close, text=text)
        return _check_tg(*args, back=back, close=close, text=text)


def _check_tg(action_id, plan_rec, state, graph, journal, now, out, back, close, text):
    account = plan_rec["account"]
    oid = plan_rec["object_id"]
    kind = plan_rec["object"]
    snap = _snap(graph, account, oid, kind)
    live = snap.get("targeting")
    before = (plan_rec.get("before") or {}).get("targeting")
    expected = (plan_rec.get("request") or {}).get("expected")
    base = _base(plan_rec)
    b_before = {"targeting": before}
    req = {"expected": expected}
    diffs = _settings_now(plan_rec, graph, oid)  # None | отличия настроек группы от плана
    if _is_one(_adv_value(live)) and not _is_one(_adv_value(expected)):
        out(ALARM.format(oid))
    if state in (WAIT, REVIEW):
        if close:
            _append(journal, now, base, "manual_closed", kind, oid, b_before, req, snap,
                    note=text, response={"diff": X.diff(expected, live)})
            out("закрыто {}: manual_closed («{}»)".format(action_id, text))
            return 0
        if isinstance(live, dict) and X.same(expected, live):
            _append(journal, now, base, "manual_match", kind, oid, b_before, req, snap,
                    note="; ".join(diffs or []))
            if diffs:
                out(_changed(action_id, diffs))
                return 1
            out("{}: состояние совпало с планом".format(action_id))
            _settings_out(out, diffs)
            return 0
        if isinstance(live, dict) and X.same(before, live):
            out("{}: {}".format(action_id, UNDONE))
            _settings_out(out, diffs)
            return 1
        diffs_review = X.diff(expected, live)
        _append(journal, now, base, "manual_review", kind, oid, b_before, req, snap,
                note="; ".join(diffs_review))
        _review_out(out, action_id, before, expected, live)
        return 1
    if back:
        if isinstance(live, dict) and X.same(before, live):
            _append(journal, now, base, "manual_back", kind, oid, b_before, req, snap,
                    note="; ".join(diffs or []))
            if diffs:
                out(_changed(action_id, diffs))
                return 1
            out("{}: возврат подтверждён: targeting как до плана".format(action_id))
            _settings_out(out, diffs)
            return 0
        out("{}: возврат не подтверждён, сейчас не как до плана:".format(action_id))
        for line in X.diff(before, live):
            out("  " + line)
        return 1
    if state == CLOSED:
        out("{}: закрыто вручную".format(action_id))
        return 0
    if state == MATCH:
        if isinstance(live, dict) and X.same(expected, live):
            if diffs:
                out(_changed(action_id, diffs))
                return 1
            out("{}: сейчас совпадает с планом".format(action_id))
            _settings_out(out, diffs)
            return 0
        out("{}: сейчас отличается от плана:".format(action_id))
        for line in X.diff(expected, live):
            out("  " + line)
        return 1
    if isinstance(live, dict) and X.same(before, live):
        if diffs:
            out(_changed(action_id, diffs))
            return 1
        out("{}: возврат подтверждён ранее".format(action_id))
        _settings_out(out, diffs)
        return 0
    out("{}: сейчас не как до плана:".format(action_id))
    for line in X.diff(before, live):
        out("  " + line)
    return 1


def _check_enh(action_id, plan_rec, state, graph, journal, now, out, back, close, text):
    account = plan_rec["account"]
    oid = plan_rec["object_id"]
    kind = plan_rec["object"]
    plan_before = plan_rec.get("before") or {}
    keys = list(plan_before.get("enhancements") or [])
    ad = _read_ad(graph, account, oid, strict=False)
    creative = ad.get("creative") if isinstance(ad.get("creative"), dict) else {}
    included = _enh_included(creative)
    moved = _id_moves(plan_before, ad, creative)  # группа или креатив поменялись с плана
    group = plan_before.get("adset_id") or ad.get("adset_id")
    diffs = _settings_now(plan_rec, graph, str(group)) if group else None
    base = _base(plan_rec)
    b_before = {"enhancements": keys}
    req = {"expected": []}
    snap = {"enhancements": included, "creative": creative}
    if state in (WAIT, REVIEW):
        if close:
            _append(journal, now, base, "manual_closed", kind, oid, b_before, req, snap, note=text)
            out("закрыто {}: manual_closed («{}»)".format(action_id, text))
            return 0
        if moved:
            _append(journal, now, base, "manual_review", kind, oid, b_before, req, snap,
                    note="; ".join(moved))
            _moved_out(out, action_id, moved)
            return 1
        if _enh_off_ok(creative, keys, included):
            _append(journal, now, base, "manual_match", kind, oid, b_before, req, snap,
                    note="; ".join(diffs or []))
            if diffs:
                out(_changed(action_id, diffs))
                return 1
            out("{}: состояние совпало с планом".format(action_id))
            _settings_out(out, diffs)
            return 0
        if sorted(included) == sorted(keys):
            out("{}: {}".format(action_id, UNDONE))
            _settings_out(out, diffs)
            return 1
        _append(journal, now, base, "manual_review", kind, oid, b_before, req, snap,
                note=NO_DATA)
        out("РАЗБОР {}: {}".format(action_id, NO_DATA))
        out("до плана включено: {}".format(X.canon(sorted(keys))))
        out("сейчас включено: {}".format(X.canon(included)))
        return 1
    if back:
        if moved:
            _append(journal, now, base, "manual_review", kind, oid, b_before, req, snap,
                    note="; ".join(moved))
            _moved_out(out, action_id, moved)
            return 1
        if sorted(included) == sorted(keys):
            _append(journal, now, base, "manual_back", kind, oid, b_before, req, snap,
                    note="; ".join(diffs or []))
            if diffs:
                out(_changed(action_id, diffs))
                return 1
            out("{}: возврат подтверждён: улучшения снова как до плана".format(action_id))
            _settings_out(out, diffs)
            return 0
        out("{}: возврат не подтверждён: сейчас включено {}, до плана было {}".format(
            action_id, X.canon(included), X.canon(sorted(keys))))
        return 1
    if state == CLOSED:
        out("{}: закрыто вручную".format(action_id))
        return 0
    if state == MATCH:
        if moved:
            out("{}: сейчас отличается от плана:".format(action_id))
            for line in moved:
                out("  " + line)
            return 1
        ok = _enh_off_ok(creative, keys, included)
        if ok and diffs:
            out(_changed(action_id, diffs))
            return 1
        out("{}: {}".format(action_id, "сейчас совпадает с планом" if ok
                            else "сейчас отличается от плана: включено {}".format(X.canon(included))))
        if ok:
            _settings_out(out, diffs)
        return 0 if ok else 1
    if moved:
        out("{}: сейчас не как до плана:".format(action_id))
        for line in moved:
            out("  " + line)
        return 1
    ok = sorted(included) == sorted(keys)
    if ok and diffs:
        out(_changed(action_id, diffs))
        return 1
    out("{}: {}".format(action_id, "возврат подтверждён ранее" if ok
                        else "сейчас включено {}".format(X.canon(included))))
    if ok:
        _settings_out(out, diffs)
    return 0 if ok else 1


# ---------- очередь: отмена и протухание планов из очереди ----------

NO_PLAN = "план не найден для этого клиента"
QUEUE_TTL = timedelta(days=7)
EXPIRE_REASON = "план из очереди протух: 7 дней без подтверждённой сверки"
NOT_QUEUE = "отмена: план не из очереди, его отменяет человек"


def _group(recs):
    """action_id -> записи manual-событий этого действия, в порядке журнала."""
    by = {}
    for r in recs:
        if r.get("event") in EVENTS and r.get("action_id"):
            by.setdefault(r["action_id"], []).append(r)
    return by


def cancel_queue_plan(journal, now, plan_id, client, reason, out=print):
    """Отмена плана из очереди: только manual_closed в журнале, Meta не трогается, токен не нужен.
    Можно, если все manual_plan плана из очереди (accepted_by=="queue") и клиент совпадает,
    и каждое действие ЖДЁТ или уже ЗАКРЫТО. Иначе Refusal и ничего не пишется.
    Возвращает id всех действий плана."""
    _check_now(now)
    with journal.lock():
        journal.require_initialized()
        recs = journal.records()
        plans = [r for r in recs if r.get("event") == "manual_plan" and r.get("proposal") == plan_id]
        if not plans or any(r.get("client") != client for r in plans):
            raise Refusal(NO_PLAN)
        if any(r.get("accepted_by") != "queue" for r in plans):
            raise Refusal(NOT_QUEUE)
        by = _group(recs)
        todo, ids = [], []
        for plan_rec in plans:
            aid = plan_rec.get("action_id")
            if not aid or aid in ids:
                continue
            ids.append(aid)
            state = _state(by.get(aid, []))
            if state == WAIT:
                todo.append((aid, plan_rec))
            elif state != CLOSED:
                raise Refusal("отмена: действие {} в состоянии {}, отмена не сделана".format(
                    aid, state))
        for aid, plan_rec in todo:
            _append(journal, now, _base(plan_rec), "manual_closed", plan_rec["object"],
                    plan_rec["object_id"], None, None, None, note=reason)
            out("закрыто {}: manual_closed («{}»)".format(aid, reason))
        return ids


def expire_queue_plans(journal, now, out=print):
    """Протухание: планы из очереди в ЖДЁТ старше 7 дней закрываются. Планы людей не трогает.
    Без инициализированного журнала — ничего не делает."""
    _check_now(now)
    with journal.lock():
        try:
            journal.require_initialized()
        except Refusal:
            return
        by = _group(journal.records())
        for aid, rs in by.items():
            plan_rec = _plan_rec(rs)
            if plan_rec is None or plan_rec.get("accepted_by") != "queue" or _state(rs) != WAIT:
                continue
            try:
                ts = datetime.fromisoformat(plan_rec["ts"])
                if ts.tzinfo is None:
                    raise ValueError("naive ts")
            except (KeyError, TypeError, ValueError):
                continue
            if now - ts < QUEUE_TTL:
                continue
            _append(journal, now, _base(plan_rec), "manual_closed", plan_rec["object"],
                    plan_rec["object_id"], None, None, None, note=EXPIRE_REASON)
            out("{}: ЗАКРЫТО".format(aid))
